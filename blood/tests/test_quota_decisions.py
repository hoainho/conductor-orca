"""Run with BLOOD_TOOLKIT=<standalone build> python3 -IB blood/tests/test_quota_decisions.py -v."""
import itertools
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests/fixtures"
NOW = 1798761600
ASTRA = "openai-codex/gpt-6.3-astra:high"
SOL = "openai-codex/gpt-6.2-sol:high"
TERMS = dict(pool="devin", roles=["review"], floor=0.05, expires_at="2027-03-01T00:00:00Z",
             while_exhausted="openai-codex")
ENTRY = dict(TERMS, owner_item=7, owner_event="e42")
DENIAL = "Denied. Do not lower the reserve."
FAKE = """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[:3] == ['bot', 'item', 'show']:
    cursor = args[args.index('--after') + 1] if '--after' in args else ''
    print(json.dumps(json.loads(Path('pages').read_text())[cursor]))
elif args[:2] == ['orchestration', 'worker-list']:
    print(os.getenv('WORKERS','[]'))
elif args[:2] == ['orchestration', 'send'] and 'SENDER' in os.environ:
    sys.stdout.write(os.environ['SENDER'])
elif args == ['status', '--json']:
    print('{"blocked":[],"running":[]}')
elif args == ['usage', '--json']:
    print(Path('usage').read_text())
else:
    Path('unexpected').write_text(repr(args))
    sys.exit(99)
"""


def approval(**changes):
    return "approve-reserve-override " + json.dumps(dict(TERMS, **changes))


def event(text, eid="e42", kind="owner", at=NOW * 1000):
    return dict(id=eid, actor=dict(kind=kind), at=at, kind="commented", data=dict(text=text))


def page(*events, **options):
    return dict(ok=True, result=dict({"item": dict(number=7), "events": events}, **options))


def limit(provider, left, window="7d"):
    return dict(id="devin:quota:weekly" if provider == "devin" else provider + ":" + window,
                window=dict(id=window, resetsAt=(NOW + 5 * 86400) * 1000),
                amount=dict(remainingFraction=left, usedFraction=1 - left))


def report(provider, left, **metadata):
    return dict(provider=provider, metadata=metadata, limits=[limit(provider, left)], fetchedAt=NOW * 1000)


class Decisions(unittest.TestCase):
    def setUp(self):
        self.bin = Path(os.environ["BLOOD_TOOLKIT"]).resolve() / "bin"
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake = self.root / "fake"
        fake.write_text("#!" + sys.executable + " -I\n" + FAKE)
        fake.chmod(0o700)
        self.file = self.root / "overrides"
        self.policy = shutil.copytree(FIX / "policy", self.root / "policy")
        self.env = dict(HOME=str(self.root), TMPDIR=str(self.root), PATH=os.path.dirname(sys.executable) + ":/usr/bin:/bin",
                        ORCA=str(fake), CONDUCTOR=str(fake), OMP=str(fake), POLICY_DIR=str(self.policy),
                        OMP_CONFIG=str(FIX / "omp.yml"), PI_CODING_AGENT_DIR=str(self.root),
                        QUOTA_NOW=str(NOW), QUOTA_STATE=str(self.root / "state"),
                        QUOTA_ALERT_STATE=str(self.root / "alert"), RESERVE_OVERRIDES=str(self.file))
        db = sqlite3.connect(self.root / "agent.db")
        db.executescript("""
            CREATE TABLE auth_credentials(id INTEGER PRIMARY KEY, provider TEXT, credential_type TEXT, disabled_cause TEXT);
            CREATE TABLE auth_credential_blocks(credential_id INTEGER, provider_key TEXT, blocked_until_ms INTEGER);
            INSERT INTO auth_credentials VALUES(101,'devin','oauth',NULL);
        """)
        db.close()
        self.usage()
        self.pages(page(event(approval())))

    def tearDown(self):
        self.assertFalse((self.root / "unexpected").exists())
        self.assertFalse((self.root / "state").exists())
        self.assertFalse((self.root / "state.lock").exists())
        self.assertFalse((self.root / ".conductor").exists())

    def usage(self, devin=0.08, codex=0, **meta):
        self.reports(report("openai-codex", codex), report("anthropic", 0.87),
                     report("devin", devin, credentialId=101, overageBalanceUsd=0, **meta))

    def reports(self, *rows):
        (self.root / "usage").write_text(json.dumps(dict(reports=rows)))

    def pages(self, first, **more):
        (self.root / "pages").write_text(json.dumps({"": first, **more}))

    def seed(self, *entries):
        self.file.write_text(json.dumps(dict(schema_version=1, entries=entries or [ENTRY])))
        self.file.chmod(0o600)

    def cli(self, *args):
        result = subprocess.run([self.bin / args[0], *args[1:]], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=12)
        if os.getenv("TRACE_DECISIONS"):
            print(json.dumps([self.id(), args, result.returncode, result.stdout, result.stderr]), flush=True)
        return result

    def add(self, **changes):
        t = dict(ENTRY, **changes)
        return self.cli("reserve-override", "--file", str(self.file), "add", "--pool", t["pool"],
                        "--roles", ",".join(t["roles"]), "--floor", str(t["floor"]), "--expires", t["expires_at"],
                        "--while-exhausted", t["while_exhausted"], "--item", str(t["owner_item"]), "--event", t["owner_event"])

    def status(self):
        return json.loads(self.cli("reserve-override", "list").stdout)["entries"][0]["status"]

    def gate(self, role="review", current=ASTRA):
        result = self.cli("quota-gate", "--role", role, "--family", "gpt", "--current", current, "--task", "test",
                          "--boundary", "--dry-run", "--no-notify", "--usage-file", "usage")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def waits(self, *args):
        decision = self.gate(*args)
        self.assertEqual(decision["action"], "wait", decision)
        self.assertIsNone(decision["target"])
        self.assertNotIn("reserve_override", decision)

    def observation(self, left, age=0, provider="openai-codex", short=0.9, **metadata):
        row = report(provider, left, **metadata)
        row["fetchedAt"] -= age * 1000
        if short is not None:
            row["limits"].append(limit(provider, short, "5h"))
        return row

    def verbose_gate(self, role="review", current=ASTRA, *options):
        r = self.cli("quota-gate", "--role", role, "--family", "gpt", "--current", current, "--task", "test",
                     "--boundary", "--dry-run", "--no-notify", "--usage-file", "usage", "--verbose", *options)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def check_native(self, rows, expected):
        self.reports(*rows, report("devin", 0, allowed=False), report("anthropic", 0, allowed=False))
        for role, current in [("plan", ASTRA), ("implement", SOL)]:
            for option in ["--native-only", "--pin-current"]:
                with self.subTest(role=role, option=option):
                    d = self.verbose_gate(role, current, option)
                    self.assertEqual(d["action"], "wait" if expected is None else "continue", d)
                    self.assertNotIn("reserve_override", d)
        for args, code in [((), 2), (("--chain-order",), 4)]:
            with self.subTest(picker=args):
                r = self.cli("pick", "personal", "review", "--against", "devin/claude-sonnet-5-5:high", "--json", *args)
                self.assertEqual(r.returncode, code if expected is None else 0, r.stdout + r.stderr)
                if expected is not None:
                    selected = json.loads(r.stdout)
                    self.assertEqual((selected["provider"], selected["remaining"]), ("openai-codex", expected))

    def test_overlap_denied_and_recovered(self):
        old = self.observation(.78, 2, accountId="A", credentialId=1, allowed=True)
        denied = self.observation(.80, accountId="A", credentialId=1, allowed=False)
        for rows in [(old, denied), (denied, old)]:
            self.check_native(rows, None)
            self.check_native((*rows, self.observation(.57, accountId="B", credentialId=2)), .57)
        for age in (2, 301):
            previous = dict(denied, fetchedAt=(NOW - age) * 1000)
            latest = self.observation(.66, accountId="A", credentialId=1, allowed=True)
            self.check_native((previous, latest, latest), .66)
            self.check_native((latest, previous), .66)

    def test_overlap_unordered_and_incomplete(self):
        current = self.observation(.78, accountId="A", allowed=True)
        previous = dict(current, fetchedAt=(NOW - 2) * 1000)
        for other in [dict(current, metadata=dict(accountId="A", allowed=False)),
                      self.observation(.67, accountId="A"), dict(current, fetchedAt="unknown"),
                      dict(current, fetchedAt=(NOW + 1) * 1000)]:
            with self.subTest(other=other):
                self.check_native((other, current), None)
        for limits in ([], current["limits"][1:], [limit("openai-codex", 1.1)]):
            with self.subTest(limits=limits):
                self.check_native((previous, dict(current, limits=limits)), None)
        self.check_native((current, dict(current, limits=current["limits"][::-1])), .78)

    def test_overlap_identity_and_scope(self):
        old = self.observation(.78, 2, accountId="A", credentialId=1, email="a@example.invalid")
        for identity in (dict(accountId="A", credentialId=2), dict(credentialId=1),
                         dict(email="A@example.invalid"), dict(accountKey="account:A")):
            with self.subTest(identity=identity):
                self.check_native((old, self.observation(.80, limitReached=True, **identity)), None)
        bridge = self.observation(.55, 1, credentialId=1, accountId="A")
        self.check_native((self.observation(.79, 2, credentialId=1), self.observation(.8, allowed=False, accountId="A"), bridge), None)
        scoped = self.observation(.84, accountId="A", credentialId=1)
        for entry in scoped["limits"]:
            entry["scope"] = {"selector": "openai-codex/another"}
        self.check_native((old, scoped), .78)
        denied = self.observation(.80, accountId="A", allowed=False)
        self.check_native((denied, scoped), None)
        self.reports(old, report("anthropic", .77, accountId="A", credentialId=1, allowed=False))
        self.assertEqual(self.verbose_gate("plan", ASTRA, "--native-only")["action"], "continue")

    def test_overlap_override_requires_latest_complete_readings(self):
        self.assertEqual(self.add().returncode, 0)
        grant = self.file.read_bytes()
        spent = self.observation(0, accountId="A")
        old = self.observation(.78, 2, accountId="A")
        seat = self.observation(.08, provider="devin", credentialId=101)
        previous = self.observation(.76, 2, provider="devin", credentialId=101, allowed=False)
        for rows in [(old, spent, previous, seat), (seat, previous, spent, old)]:
            self.reports(*rows, report("anthropic", .87))
            self.assertEqual(self.gate().get("reserve_override"), "7/e42")
        for conflict in [dict(spent, fetchedAt="bad"), dict(spent, limits=[]),
                         self.observation(.8, accountId="A"), dict(seat, limits=[]),
                         self.observation(.1, provider="devin", credentialId=101),
                         dict(seat, metadata=dict(credentialId=101, allowed=False))]:
            with self.subTest(conflict=conflict):
                self.reports(spent, seat, conflict, report("anthropic", .87))
                self.waits()
        scoped = self.observation(.71, accountId="B")
        for entry in scoped["limits"]:
            entry["scope"] = {"selector": "openai-codex/another"}
        self.reports(spent, seat, scoped, report("anthropic", .87))
        self.waits()
        self.reports(spent, seat, dict(scoped, metadata=dict(accountId="A")), report("anthropic", .87))
        self.assertEqual(self.gate().get("reserve_override"), "7/e42")
        self.assertEqual(self.file.read_bytes(), grant)

    def test_overlap_devin_effective_floor(self):
        with sqlite3.connect(self.root / "agent.db") as db:
            db.execute("INSERT INTO auth_credentials VALUES(102,'devin','oauth',NULL)")
        one = report("devin", .8, credentialId=101)
        for left, flags, stale in [(.7, dict(allowed=False), True), (.7, dict(limitReached=True), True),
                                   (.08, {}, True), (.15, {}, True), (.151, {}, False), (.70, {}, False)]:
            with self.subTest(left=left, flags=flags):
                two = report("devin", left, credentialId=102, **flags)
                self.reports(report("openai-codex", 0), report("anthropic", .87), one, two)
                d = self.verbose_gate()
                self.assertEqual(d["detail"]["credential_id"], 101)
                self.assertEqual(d.get("devin_stale_credentials"), [102] if stale else None)
        self.seed()
        for left in (.05, .051):
            self.reports(report("openai-codex", 0), report("anthropic", .87),
                         report("devin", .08, credentialId=101), report("devin", left, credentialId=102))
            d = self.verbose_gate()
            if left == .05:
                self.assertEqual(d["action"], "wait")
                self.assertNotIn("reserve_override", d)
            else:
                self.assertEqual(d["reserve_override"], "7/e42")
                self.assertNotIn("devin_stale_credentials", d)

    def test_overlap_shared_email_and_tied_windows(self):
        old = self.observation(.78, age=2, accountId="A", credentialId=1, email="team@example.invalid")
        other = self.observation(.85, accountId="B", credentialId=2, email="team@example.invalid", allowed=False)
        self.check_native((old, other), .78)
        bad = self.observation(.71, accountId="A", credentialId=1)
        bad["limits"].append(limit("openai-codex", .68))
        self.check_native((old, bad), None)

    def test_overlap_alert_and_freshness(self):
        current = self.observation(.68, accountId="A")
        old = self.observation(.08, 2, accountId="A")
        for rows in [(old, current), (current, old)]:
            self.reports(*rows)
            r = self.cli("quota-alert", "--print", "--usage-file", "usage")
            self.assertEqual(r.returncode, 0, r.stderr)
            alert = json.loads(r.stdout)
            self.assertEqual(list(alert["left"].values()), [.68])
            self.assertEqual(alert["low"], [])
        self.reports(current, self.observation(.05, accountId="A"))
        alert = json.loads(self.cli("quota-alert", "--print", "--usage-file", "usage").stdout)
        self.assertIn("openai-codex", alert["unknown"])
        self.assertEqual(alert["low"], [])
        # A single stale native report retains the portable role policy.
        self.reports(self.observation(.79, 301, accountId="A"), report("anthropic", .87))
        self.assertEqual(self.verbose_gate("plan", ASTRA, "--native-only")["action"], "wait")
        self.assertEqual(self.verbose_gate("implement", SOL, "--native-only")["action"], "continue")

    def test_overlap_devin_aliases_and_recovery(self):
        with sqlite3.connect(self.root / "agent.db") as db:
            db.execute("INSERT INTO auth_credentials VALUES(102,'devin','oauth',NULL)")
        self.seed()
        one = report("devin", .08, accountId="D", credentialId=101)
        two = report("devin", .08, accountId="D", credentialId=102)
        for rows in [(one, two), (two, one)]:
            self.reports(report("openai-codex", 0), report("anthropic", .87), *rows)
            d = self.gate()
            self.assertEqual(d.get("reserve_override"), "7/e42")
            self.assertNotIn("devin_stale_credentials", d)
        previous = self.observation(.08, 2, "devin", credentialId=101, accountId="D", credentialIds=[101, 102])
        denial = self.observation(.74, provider="devin", credentialId=102, allowed=False)
        for rows in [(previous, denial), (denial, previous)]:
            self.reports(report("openai-codex", 0), report("anthropic", .87), *rows)
            self.waits()

    def test_overlap_partial_history_is_not_an_exception(self):
        with sqlite3.connect(self.root / "agent.db") as db:
            db.execute("CREATE TABLE usage_history(id, provider, limit_id, account_key, used_fraction, resets_at, recorded_at)")
            db.execute("INSERT INTO usage_history VALUES(1,'devin','devin:quota:weekly','account:D',.92,?,?)",
                       ((NOW + 5 * 86400) * 1000, (NOW - 30) * 1000))
        self.seed()
        row = report("devin", .08, credentialId=101, accountId="D")
        for limits in ([], [limit("devin", .9, "5h")]):
            self.reports(report("openai-codex", 0), report("anthropic", .87), dict(row, limits=limits))
            self.waits()
        self.reports(report("openai-codex", 0), report("anthropic", .87), row)
        self.assertEqual(self.gate().get("reserve_override"), "7/e42")

    def window_pick(self, expected, chain=True):
        args = ("--chain-order",) if chain else ()
        r = self.cli("pick", "personal", "review", "--against", "devin/claude-sonnet-5-5:high", "--json", *args)
        self.assertEqual(r.returncode, (4 if chain else 2) if expected is None else 0, r.stdout + r.stderr)
        if expected is not None:
            a = json.loads(r.stdout)
            self.assertEqual((a["provider"], a["remaining"]), ("openai-codex", expected))

    def window_reports(self, *rows):
        self.reports(*rows, report("devin", 0, allowed=False), report("anthropic", 0, allowed=False))

    def test_window_order(self):
        p = "openai-codex"
        for style in ["distinct", "redundant", "scope-only"]:
            healthy = limit(p, .9, "5h")
            tight = limit(p, .04, "5h")
            if style == "distinct":
                tight["id"] = "second"
            else:
                tight["scope"] = {"windowId": "5h"}
                if style == "scope-only":
                    del tight["window"]["id"]
            for limits in itertools.permutations([limit(p, .8), healthy, tight]):
                with self.subTest(style=style, limits=limits):
                    row = report(p, .8, accountId="A", credentialId=1, allowed=True)
                    self.window_reports(dict(row, limits=limits))
                    for role, model in [("plan", ASTRA), ("implement", SOL)]:
                        for flag in ("--native-only", "--pin-current"):
                            d = self.verbose_gate(role, model, flag)
                            self.assertEqual(d["action"], "wait", d)
                            self.assertIsNone(d["target"])
                            self.assertNotIn("reserve_override", d)
                            if style == "distinct":
                                self.assertEqual(d["reason"], "window_5h")
                    self.window_pick(None)
                    # Main ranks by remaining fraction. The chain also enforces the 5h trigger.
                    self.window_pick(.04, chain=False)
                    alert = json.loads(self.cli("quota-alert", "--print", "--usage-file", "usage").stdout)
                    self.assertEqual(len(alert["window_5h_high"]), 1)

    def test_window_active_and_boundary(self):
        p = "openai-codex"
        for left, reset, blocked in [(.15, 1, True), (.151, 1, False), (.14, None, True),
                                     (.01, 0, False), (.01, -1, False)]:
            short = dict(limit(p, left, "5h"), id="second")
            if reset is None:
                del short["window"]["resetsAt"]
            else:
                short["window"]["resetsAt"] = (NOW + reset) * 1000
            for limits in itertools.permutations([limit(p, .9, "5h"), short]):
                with self.subTest(left=left, reset=reset, limits=limits):
                    self.window_reports(dict(report(p, .8, accountId="A"), limits=[limit(p, .8), *limits]))
                    d = self.verbose_gate("plan", ASTRA, "--pin-current")
                    self.assertEqual(d["action"], "wait" if blocked else "continue", d)
                    remaining = .8 if reset is not None and reset <= 0 else left
                    self.window_pick(None if blocked else remaining)
                    self.window_pick(remaining, chain=False)

    def test_window_invalid_and_independent_accounts(self):
        p = "openai-codex"
        base = self.observation(.8, accountId="A")
        for changes in [dict(amount={}), dict(amount=dict(remainingFraction=1.1)),
                        dict(window=dict(id="5h", resetsAt="bad")), dict(scope=dict(windowId="7d"))]:
            bad = dict(limit(p, .9, "5h"), id="second", **changes)
            for limits in ([bad, *base["limits"]], [*base["limits"], bad]):
                with self.subTest(limits=limits):
                    row = dict(base, limits=limits)
                    self.window_reports(row)
                    self.assertEqual(self.verbose_gate("implement", SOL, "--native-only")["action"], "wait")
                    self.window_pick(None)
                    self.window_reports(row, self.observation(.61, accountId="B"))
                    self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["action"], "continue")
                    self.window_pick(.61)

    def test_window_selector_denial(self):
        base = self.observation(.8, 2, accountId="A", credentialId=1, allowed=True)
        denied = self.observation(0, accountId="A", credentialId=1, allowed=False)
        for lim in denied["limits"]:
            lim["scope"] = {"selector": ASTRA}
        omp = self.root / "omp.yml"
        omp.write_text((FIX / "omp.yml").read_text().replace("openai-codex/gpt-6-astra:high", ASTRA))
        self.env["OMP_CONFIG"] = str(omp)
        # The independent provider policy also names a different Astra.
        self.window_reports(base, denied)
        for args in [(), ("--chain-order",)]:
            r = self.cli("pick", "personal", "review", "--against", "devin/claude-sonnet-5-5:high", "--json", *args)
            self.assertEqual(json.loads(r.stdout)["selector"], "openai-codex/gpt-6-astra:high")
        policy = self.policy / "providers.json"
        policy.write_text(policy.read_text().replace("openai-codex/gpt-6-astra:high", ASTRA))
        for rows in [(base, denied), (denied, base)]:
            with self.subTest(rows=rows):
                self.window_reports(*rows)
                for flag in ("--pin-current", "--native-only"):
                    self.assertEqual(self.verbose_gate("plan", ASTRA, flag)["action"], "wait")
                    self.assertEqual(self.verbose_gate("implement", SOL, flag)["action"], "continue")
                self.window_pick(None)
                self.window_pick(None, chain=False)
                self.window_reports(*rows, self.observation(.61, accountId="B", credentialId=2))
                self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["action"], "continue")
                self.window_pick(.61)
        self.window_reports(base, dict(denied, fetchedAt=(NOW - 301) * 1000))
        self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["action"], "continue")
        self.window_reports(denied)
        self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["action"], "wait")
        current = self.observation(.75, accountId="A", credentialId=1, allowed=True)
        for lim in current["limits"]:
            lim["scope"] = {"selector": ASTRA}
        for conflict in [denied, dict(denied, fetchedAt="unknown")]:
            self.window_reports(base, conflict, current)
            self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["action"], "wait")
        self.window_reports(base, dict(denied, fetchedAt=(NOW - 1) * 1000), current)
        self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["action"], "continue")
        self.window_reports(dict(base, metadata=dict(accountId="A", allowed=False)), current)
        self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["action"], "wait")
        current["limits"][1]["amount"] = dict(remainingFraction=.04, usedFraction=.96)
        self.window_reports(base, current)
        self.assertEqual(self.verbose_gate("plan", ASTRA, "--pin-current")["reason"], "window_5h")
        self.window_pick(None)
        self.window_pick(.04, chain=False)

    def test_window_selector_cannot_prove_exception(self):
        self.seed()
        base = self.observation(.8, 2, accountId="A")
        scoped = self.observation(0, accountId="A", allowed=False)
        for lim in scoped["limits"]:
            lim["scope"] = {"selector": ASTRA}
        seat = report("devin", .08, credentialId=101)
        self.reports(base, scoped, seat, report("anthropic", .87))
        self.waits()
        self.reports(self.observation(0, accountId="A"), seat, report("anthropic", .87))
        self.assertEqual(self.gate().get("reserve_override"), "7/e42")
        self.pages(page(event(DENIAL)))
        self.waits()

    def test_denial_reproduction(self):
        self.waits()
        self.pages(page(event(DENIAL)))
        add = self.add()
        if self.file.exists():
            self.status()
            self.gate()
        self.assertEqual(add.returncode, 2)
        self.assertFalse(self.file.exists())
        self.assertFalse((self.root / "overrides.lock").exists())

    def test_untrusted_or_ambiguous(self):
        for row in [event(DENIAL), event(""), event("Let's discuss the Devin reserve for review."),
                    event("Approved"), event("Do not " + approval()), event(approval() + " unless revoked"),
                    event(">" + approval()), event(approval(), kind="bot"), event(approval(), eid="e43"),
                    event(approval(), at=(NOW + 1) * 1000), dict(event(approval()), kind="status"),
                    event(approval(floor=0)), event(approval(roles=["verify"])), event(approval(pool="anthropic")),
                    event(approval(while_exhausted="anthropic")), event(approval(expires_at="2027-02-01T00:00:00Z")),
                    event(approval(approved=False)), event(approval(floor=False)),
                    event(approval()[:-1] + ', "floor":0.1}'), dict(event(approval()), revoked=True),
                    dict(event(approval()), actor={"kind": "owner", "botId": "hook"}),
                    event("Approve devin reserve for review at floor 0.05 until 2027-03-01T00:00:00Z while openai-codex is exhausted. No.")]:
            with self.subTest(row=row):
                self.file.unlink(missing_ok=True)
                (self.root / "overrides.lock").unlink(missing_ok=True)
                self.pages(page(row))
                self.assertEqual(self.add().returncode, 2)
                self.assertFalse(self.file.exists())
                self.assertFalse((self.root / "overrides.lock").exists())

    def test_ordinary_reserve_boundary(self):
        for left in (0.149, 0.15, 0.151):
            self.usage(left)
            d = self.gate()
            self.assertEqual(d["action"], "wait" if left <= 0.15 else "handoff")
            self.assertNotIn("reserve_override", d)

    def test_same_event_different_terms(self):
        self.seed(dict(ENTRY, floor=0), ENTRY)
        self.usage(0.04)
        self.waits()
        self.usage(0.08)
        self.assertEqual(self.gate()["reserve_override"], "7/e42")
        self.usage(0.08, allowed=False)
        self.waits()

    def test_changed_comment_after_add(self):
        self.assertEqual(self.add().returncode, 0)
        before = self.file.read_bytes()
        self.pages(page(event(DENIAL)))
        self.waits()
        self.assertTrue(self.status().startswith("ignored"))
        self.assertEqual(self.add(floor=0).returncode, 2)
        self.assertEqual(self.file.read_bytes(), before)

    def test_exhaustion_proof(self):
        self.seed()
        for age in (0, 300, 301, -1):
            row = report("openai-codex", 0)
            row["fetchedAt"] = (NOW - age) * 1000
            self.reports(row, report("anthropic", 0.87), report("devin", 0.08, credentialId=101))
            with self.subTest(age=age):
                self.assertEqual(self.gate().get("reserve_override"), "7/e42" if 0 <= age <= 300 else None)

    def test_invalid_entry_boundary(self):
        for changes in [dict(roles=["implement"]), dict(roles=["review", "review"]), dict(floor=-0.01),
                        dict(floor=0.15), dict(expires_at="2027-01-01T00:00:00Z")]:
            self.pages(page(event(approval(**changes))))
            with self.subTest(changes=changes):
                self.assertEqual(self.add(**changes).returncode, 2)
                self.assertFalse(self.file.exists())

    def test_positive_and_boundaries(self):
        self.assertEqual(self.add().returncode, 0)
        self.assertEqual(self.status(), "active")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        for left, expected in [(0.049, "wait"), (0.05, "wait"), (0.051, "override"),
                               (0.149, "override"), (0.15, "override"), (0.151, "normal")]:
            with self.subTest(left=left):
                self.usage(left)
                d = self.gate()
                self.assertEqual(d["action"], "wait" if expected == "wait" else "handoff")
                self.assertEqual(d.get("reserve_override"), "7/e42" if expected == "override" else None)
                if expected != "wait":
                    self.assertEqual(d["target"], "devin/gpt-6-3-astra:high")
        self.usage(codex=0.01)
        self.waits()
        self.usage()
        self.waits("verify", SOL)
        self.waits("implement", SOL)
        self.assertEqual(self.cli("reserve-override", "remove", "--item", "7", "--event", "e42").returncode, 0)
        self.waits()

    def test_human_and_paging(self):
        text = "Approve devin reserve for review,verify at floor 0.05 until 2027-03-01T00:00:00Z while openai-codex is exhausted."
        self.pages(page(event("Earlier", "e41", "bot"), nextCursor="e41"), e41=page(event(text)))
        self.assertEqual(self.add(roles=["review", "verify"]).returncode, 0)
        self.assertEqual(self.gate("verify", SOL)["reserve_override"], "7/e42")
        self.assertEqual(self.gate()["reserve_override"], "7/e42")

    def test_legacy_file_rechecked(self):
        self.seed()
        before = self.file.read_bytes()
        for first in [page(event(DENIAL)), page(event(approval(floor=0.1))), page(), dict(page(event(approval())), ok=False),
                      page(event(approval()), item={"number": 8}), page(event(approval()), event("Cancel", "e43")),
                      page(event(approval()), event(approval())), page(event(approval()), nextCursor="e42")]:
            with self.subTest(first=first):
                self.pages(first, e42=page(event("Revoke", "e43")))
                self.waits()
                self.assertTrue(self.status().startswith("ignored"))
                self.assertEqual(self.file.read_bytes(), before)

    def test_private_and_expired(self):
        self.seed()
        self.file.chmod(0o644)
        self.waits()
        self.seed()
        self.env["QUOTA_NOW"] = "1803859200"  # March 1, 2027 UTC
        self.assertEqual(self.status(), "expired")
        self.waits()

    def test_native_denial(self):
        for flag in (dict(allowed=False), dict(limitReached=True)):
            row = report("openai-codex", 0.82, **flag)
            row["limits"].append(limit("openai-codex", 0.90, "5h"))
            self.reports(row, report("anthropic", 0.87))
            for role, current in [("plan", ASTRA), ("implement", SOL)]:
                with self.subTest(role=role, flag=flag):
                    self.waits(role, current)

    def test_devin_denial(self):
        self.usage(0.8, allowed=False)
        self.waits()

    def test_picker_main_exhausted(self):
        self.reports(*(report(p, 0, limitReached=True) for p in ("openai-codex", "devin", "anthropic")))
        args = ("pick", "personal", "review", "--against", "devin/claude-sonnet-5-5:high", "--json")
        self.env["PICK_CONTRACT"] = "v9"
        self.assertEqual(self.cli(*args).returncode, 4)
        del self.env["PICK_CONTRACT"]
        r = self.cli(*args)
        self.assertEqual((r.returncode, json.loads(r.stderr)["verdict"]), (2, "error"))

    def test_picker_contract(self):
        self.reports(*(report(p, 0.8, limitReached=True) for p in ("openai-codex", "devin", "anthropic")))
        for args, code, verdict in [((), 2, "error"), (("--chain-order",), 4, "escalate_to_nho")]:
            with self.subTest(args=args):
                r = self.cli("pick", "personal", "review", "--against", "devin/claude-sonnet-5-5:high", "--json", *args)
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                error = json.loads(r.stderr)
                self.assertEqual((error["exit"], error["verdict"]), (code, verdict))
                self.assertEqual("detail" in error, code == 4)

    def test_lineages_limit(self):
        path = self.policy / "profiles/personal.json"
        profile = json.loads(path.read_text())
        for size, code in [(20, 0), (21, 2)]:
            profile["standing_repair_approval"] = dict(item=7, event="e42", repo="id:fixture", text_sha256="f"*64,
                lineages=[str(i) for i in range(size)], max_round=4, until="2027-02-01T00:00:00+00:00")
            path.write_text(json.dumps(profile))
            r = self.cli("policy-check", "--json")
            self.assertEqual(r.returncode, code, r.stdout + r.stderr)

    def test_capacity_and_independence(self):
        self.env["WORKERS"] = json.dumps([dict(status="running", provider="devin")] * 4)
        self.reports(*(report(p, 0) for p in ("openai-codex", "devin", "anthropic")))
        args = ("pick", "personal", "review", "--against", "devin/claude-sonnet-5-5:high", "--json")
        self.assertEqual(self.cli(*args).returncode, 3)
        self.assertEqual(self.cli(*args, "--chain-order").returncode, 4)

    def test_gate_delivery(self):
        args = ("quota-gate", "--role", "review", "--family", "gpt", "--current", ASTRA, "--task", "test",
                "--boundary", "--usage-file", "usage")
        state = self.root / "notice-state"
        self.env["QUOTA_STATE"] = str(state)
        for sender, expected in [("", "delivered"), ("{}", "unconfirmed"), ('{"ok":false}', "pending")]:
            with self.subTest(sender=sender):
                notice = dict(ts=NOW, subject="fixture", body="synthetic only", status="pending", attempts=0)
                state.write_text(json.dumps(dict(schema=2, notices=dict(example=notice))))
                self.env["SENDER"] = sender
                result = self.cli(*args)
                self.assertEqual(result.returncode, 0 if expected == "delivered" else 5)
                self.assertEqual(json.loads(result.stdout)["action"], "wait")
                stored = json.loads(state.read_text())
                self.assertEqual(stored["notices"]["example"]["status"], expected)
                self.assertNotIn("test", stored["tasks"])
                if expected == "pending":
                    self.env["SENDER"] = '{"ok":true}'
                    self.assertEqual(self.cli(*args).returncode, 0)
                    self.assertEqual(json.loads(state.read_text())["notices"]["example"]["attempts"], 2)

    def test_alert_unknown(self):
        args = ("quota-alert", "--send", "--usage-file", "usage")
        self.env["SENDER"] = "not a machine confirmation"
        self.assertEqual(self.cli(*args).returncode, 5)
        state = json.loads((self.root / "alert").read_text())
        self.assertIsNone(state["delivered"])
        self.assertTrue(state["unconfirmed"])
        del self.env["SENDER"]
        self.assertEqual(self.cli(*args).returncode, 1)

    def test_picker_retains_available_second_account(self):
        self.reports(report("openai-codex", 0.9, allowed=False), report("openai-codex", 0.57, allowed=True),
                     report("devin", 0.8, allowed=False))
        r = self.cli("pick", "personal", "review", "--against", "devin/claude-sonnet-5-5:high", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        selected = json.loads(r.stdout)
        self.assertEqual((selected["provider"], selected["remaining"]), ("openai-codex", 0.57))

    def test_scoped_multirole_grant(self):
        roles = ["review", "verify", "security"]
        self.pages(page(event(approval(roles=roles, floor=0))))
        for _ in range(2):
            self.assertEqual(self.add(roles=roles, floor=0).returncode, 0)
        self.assertEqual(len(json.loads(self.file.read_text())["entries"]), 1)
        for role, model in [("review", ASTRA), ("verify", SOL), ("security", ASTRA)]:
            self.assertEqual(self.gate(role, model).get("reserve_override"), "7/e42")
        self.assertEqual(self.cli("reserve-override", "remove", "--item", "7", "--event", "e42").returncode, 0)
        self.waits()

    def test_alert_rejection_retry(self):
        args = ("quota-alert", "--send", "--usage-file", "usage")
        self.env["SENDER"] = '{"ok":false}'
        self.assertEqual(self.cli(*args).returncode, 5)
        self.assertIsNone(json.loads((self.root / "alert").read_text())["delivered"])
        self.env["SENDER"] = '{"ok":true}'
        self.assertEqual(self.cli(*args).returncode, 0)
        self.assertEqual(self.cli(*args).returncode, 1)


if __name__ == "__main__":
    unittest.main()
