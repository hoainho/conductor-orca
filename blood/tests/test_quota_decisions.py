"""Run with BLOOD_TOOLKIT=<standalone build> python3 -IB blood/tests/test_quota_decisions.py -v."""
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
