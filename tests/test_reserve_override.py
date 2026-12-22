"""Owner-approved weekly-reserve override for review roles (item 201, event e4962)."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from conductor_orca import quota
from tests.quota_fixtures import DAY, NOW, RULES, make_db, usage

ROOT = Path(__file__).resolve().parents[1]
ASTRA = "devin/gpt-6-3-astra:high"
CODEX_ASTRA = "openai-codex/gpt-6.3-astra:high"
SOL, DEVIN_SOL = "openai-codex/gpt-6.2-sol:high", "devin/gpt-6-2-sol:high"
CODEX_OUT = (("hoainho.work@example.test", 0.0, 1.7 * DAY), ("hoangtam.le@example.test", 0.0, 2.5 * DAY))

ORCA = '''
import json, os, sys
args = sys.argv[1:]
if args[:3] != ["bot", "item", "show"]:
    sys.exit(9)
with open(os.environ["OWNER_CALLS"], "a") as handle:
    print(" ".join(args), file=handle)
mode = os.environ.get("FAKE_ITEM_EVENT", "owner")
if mode == "cli-error":
    print(json.dumps({"ok": False, "error": {"code": "permission_denied"}}))
    sys.exit(1)
if mode == "garbage":
    print("not JSON")
    sys.exit(0)
number = int(args[3])
event = {"id": "e4962", "actor": {"kind": "bot" if mode == "bot" else "owner"},
         "kind": "status" if mode == "status" else "commented", "data": {"text": "Use the Devin reserve for review"}}
result = {"item": {"number": number + (mode == "wrong-item")}, "events": [] if mode == "missing" else [event]}
if mode in ("pages", "pages-without-it", "stuck-cursor"):
    other = lambda i: {"id": "e%d" % i, "actor": {"kind": "bot"}, "kind": "status", "data": {}}
    pages = {None: [other(1), other(2)], "e2": [other(3), other(4)],
             "e4": [other(5) if mode == "pages-without-it" else event]}
    after = args[args.index("--after") + 1] if "--after" in args else None
    result["events"] = pages.get(None if mode == "stuck-cursor" else after, [])
    if result["events"] and (after != "e4" or mode == "stuck-cursor"):
        result["nextCursor"] = result["events"][-1]["id"]        # absent on the last page, as Orca does
print(json.dumps({"ok": True, "result": result}))
'''


def devin(left, left_b=None):
    return (("one@example.test", left, 5.0 * DAY), ("two@example.test", left if left_b is None else left_b, 5.0 * DAY))


def entry(**changes):
    value = {"pool": "devin", "roles": ["review", "verify", "security"], "floor": 0.0,
             "expires_at": quota.iso(NOW + 2 * DAY), "owner_item": 201, "owner_event": "e4962",
             "while_exhausted": "openai-codex"}
    value.update(changes)
    return value


class OverrideCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake = self.root / "orca"
        fake.write_text("#!%s\n%s" % (sys.executable, ORCA), encoding="utf-8")
        fake.chmod(0o700)
        self.path = self.root / "reserve-overrides.json"
        self.state = self.root / "quota.json"
        self.calls = self.root / "owner-calls"
        self.omp_agent = self.root / "omp"
        make_db(self.omp_agent, [(101, "oauth", None), (102, "oauth", None)])
        self.enterContext(patch.dict(os.environ, {
            "ORCA": str(fake), "OWNER_CALLS": str(self.calls), "RESERVE_OVERRIDES": str(self.path),
            "QUOTA_STATE": str(self.state), "QUOTA_NOW": str(NOW),
            "PI_CODING_AGENT_DIR": str(self.omp_agent), "OMP_PROFILE": ""}))

    def write(self, *entries, mode=0o600, text=None):
        self.path.write_text(json.dumps({"schema_version": 1, "entries": list(entries)}) if text is None else text,
                             encoding="utf-8")
        self.path.chmod(mode)

    def owner_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def gate(self, role="review", current=None, family="gpt", task="T-1", **kw):
        current = current or (CODEX_ASTRA if role in ("plan", "review", "security") else SOL)
        reading = {"codex": CODEX_OUT, "devin": devin(0.14)}
        reading.update(kw.pop("reading", {}))
        self.stderr = io.StringIO()
        with contextlib.redirect_stderr(self.stderr):
            return quota.run_gate(role, family, current, task, usage(**reading), RULES, notify=False, **kw)

    def assert_waits(self, decision):
        self.assertIn(decision["action"], ("wait", "exhausted"), decision)
        self.assertNotIn("reserve_override", decision)


class GateOverrideTest(OverrideCase):
    def test_without_a_file_the_reserve_holds(self):
        self.assert_waits(self.gate())
        self.assertEqual(self.owner_calls(), [])

    def test_review_roles_may_run_inside_the_reserve(self):
        self.write(entry())
        for role in ("review", "verify", "security"):
            with self.subTest(role=role):
                decision = self.gate(role=role, task="T-" + role)
                self.assertEqual((decision["action"], decision["target"]),
                                 ("handoff", DEVIN_SOL if role == "verify" else ASTRA), decision)
                self.assertEqual(decision["reserve_override"], "201/e4962")
        self.assertEqual(self.owner_calls()[0], "bot item show 201 --environment local --json")

    def test_a_mid_task_review_already_on_devin_continues(self):
        self.write(entry())
        self.gate(current=ASTRA)
        decision = self.gate(current=ASTRA)
        self.assertEqual((decision["action"], decision["reserve_override"]), ("continue", "201/e4962"), decision)

    def test_writers_never_use_it_and_are_not_even_verified(self):
        self.write(entry())
        for role in ("implement", "debug", "research", "mechanical", "plan"):
            with self.subTest(role=role):
                self.assert_waits(self.gate(role=role, task="T-" + role))
        self.assertEqual(self.owner_calls(), [])

    def test_an_override_run_leaves_nothing_for_a_later_writer(self):
        self.write(entry())
        self.assertEqual(self.gate()["reserve_override"], "201/e4962")
        saved = json.loads(self.state.read_text())
        self.assertNotIn("floors", saved)
        self.assert_waits(self.gate(role="implement", task="T-write"))

    def test_expired_role_or_pool_mismatch_is_ignored(self):
        cases = {"expired": entry(expires_at=quota.iso(NOW - 1)), "expires now": entry(expires_at=quota.iso(NOW)),
                 "other role": entry(roles=["verify"]), "other pool": entry(pool="anthropic"),
                 "unknown pool": entry(pool="devin-x")}
        for name, value in cases.items():
            with self.subTest(name):
                self.write(value)
                self.assert_waits(self.gate(task=name))

    def test_unverified_owner_event_fails_closed(self):
        self.write(entry())
        for mode in ("bot", "status", "missing", "wrong-item", "cli-error", "garbage"):
            with self.subTest(mode), patch.dict(os.environ, {"FAKE_ITEM_EVENT": mode}):
                self.assert_waits(self.gate(task=mode))
                self.assertIn("reserve override 201/e4962 ignored", self.stderr.getvalue())
        with patch.dict(os.environ, {"ORCA": str(self.root / "no-such-orca")}):
            self.assert_waits(self.gate(task="no-orca"))

    def test_malformed_entries_are_ignored_whole(self):
        bad = {"writer role listed": entry(roles=["review", "implement"]), "no roles": entry(roles=[]),
               "roles not a list": entry(roles="review"), "floor at the reserve": entry(floor=0.15),
               "negative floor": entry(floor=-0.1), "boolean floor": entry(floor=False),
               "text floor": entry(floor="0"), "naive expiry": entry(expires_at="2026-12-30T00:00:00"),
               "NaN floor": entry(floor=float("nan")), "huge floor": entry(floor=10 ** 400),
               "no expiry": {k: v for k, v in entry().items() if k != "expires_at"},
               "item not int": entry(owner_item="201"), "event shape": entry(owner_event="e4962 x"),
               "unknown key": entry(extra=1), "not an object": "devin"}
        for name, value in bad.items():
            with self.subTest(name):
                self.write(value)
                self.assert_waits(self.gate(task=name))
                self.assertIn("reserve override", self.stderr.getvalue())
        self.assertEqual(self.owner_calls(), [])

    def test_a_bad_entry_does_not_hide_a_good_one(self):
        self.write(entry(roles=["implement"]), entry())
        self.assertEqual(self.gate()["reserve_override"], "201/e4962")

    def test_untrusted_files_are_ignored(self):
        for name, kwargs in (("group readable", {"mode": 0o640}), ("world writable", {"mode": 0o602}),
                             ("not JSON", {"text": "{"}), ("wrong schema", {"text": "[]"})):
            with self.subTest(name):
                self.write(entry(), **kwargs)
                self.assert_waits(self.gate(task=name))
                self.assertIn("reserve override", self.stderr.getvalue())
        self.path.unlink()
        real = self.root / "real.json"
        self.write(entry())
        self.path.rename(real)
        self.path.symlink_to(real)
        self.assert_waits(self.gate(task="symlink"))

    def test_the_default_file_sits_next_to_the_quota_state(self):
        self.write(entry())
        with patch.dict(os.environ):
            del os.environ["RESERVE_OVERRIDES"]
            self.assertEqual(self.gate()["reserve_override"], "201/e4962")

    CLAUDE = dict(current="devin/claude-opus-5-6:high", family="claude")
    SPENT_ANTHROPIC = {"anthropic": (0.6, 0.95, 5 * DAY)}   # blocked by its 5h window, so no exhaustion mode

    def codex_reading(self, codex, five_hour=None, meta=None, weekly=True):
        reading = usage(codex=codex, devin=devin(0.14), **self.SPENT_ANTHROPIC)
        for report in reading["reports"]:
            if report["provider"] == "openai-codex":
                if not weekly:
                    report["limits"] = []
                if five_hour is not None:
                    report["limits"].append({"id": "openai-codex:5h", "scope": {"windowId": "5h"},
                                             "window": {"id": "5h"}, "amount": {"remainingFraction": 1 - five_hour}})
                report["metadata"].update(meta or {})
        return reading

    def codex_gate(self, reading, task, **kw):
        self.stderr = io.StringIO()
        with contextlib.redirect_stderr(self.stderr):
            return quota.run_gate("review", "claude", self.CLAUDE["current"], task, reading, RULES, notify=False, **kw)

    def test_codex_must_be_out_for_the_week_on_both_accounts(self):
        self.write(entry())
        a, b = "hoainho.work@example.test", "hoangtam.le@example.test"
        healthy = ((a, 0.8, 3 * DAY), (b, 0.8, 3 * DAY))
        limit = {"limitReached": True, "allowed": False}
        cases = {
            "only A reported": self.codex_reading(((a, 0.0, DAY),)),
            "only B reported": self.codex_reading(((b, 0.0, DAY),)),
            "two accounts, neither is B": self.codex_reading(((a, 0.0, DAY), ("x@example.test", 0.0, DAY))),
            "B healthy": self.codex_reading(((a, 0.0, DAY), (b, 0.8, DAY))),
            "5h window only": self.codex_reading(healthy, five_hour=0.9),
            "limit flag with weekly quota left": self.codex_reading(healthy, meta=limit),
            "limit flag without a weekly window": self.codex_reading(healthy, meta=limit, weekly=False),
            # Round 2 review, item 1: inside the 15% reserve is not out. Only an empty week is (owner 201/e4957).
            "both inside the weekly reserve": self.codex_reading(((a, 0.14, DAY), (b, 0.14, DAY))),
            "A empty, B inside the reserve": self.codex_reading(((a, 0.0, DAY), (b, 0.14, DAY))),
            "both with 1% left": self.codex_reading(((a, 0.01, DAY), (b, 0.01, DAY))),
        }
        for name, reading in cases.items():
            with self.subTest(name):
                self.state.unlink(missing_ok=True)
                self.assert_waits(self.codex_gate(reading, name))
        with self.subTest("both empty"):
            self.state.unlink(missing_ok=True)
            reading = self.codex_reading(((a, 0.0, DAY), (b, 0.0, DAY)))
            self.assertEqual(self.codex_gate(reading, "both empty").get("reserve_override"), "201/e4962")

    def devin_reading(self, second):
        """Devin one at 14%; Devin two reported by name, its weekly window shaped by `second`."""
        reading = usage(codex=CODEX_OUT, devin=devin(0.14))
        rows = [r for r in reading["reports"] if r["provider"] == "devin"]
        if second == "no limits":
            rows[1]["limits"] = []
        elif second == "5h window only":
            rows[1]["limits"] = [{"id": "devin:5h", "scope": {"windowId": "5h"}, "window": {"id": "5h"},
                                  "amount": {"remainingFraction": 0.9}}]
        elif second == "no weekly number":
            rows[1]["limits"][0]["amount"] = {}
        return reading

    def test_a_devin_account_without_a_reading_is_unknown_not_absent(self):
        # Round 2 review, item 2: a fresh state knows no Devin account, so dropping the row made one account look like
        # the whole pool. Neither the review override nor the writer flip may rest on it.
        self.write(entry())
        for second in ("no limits", "5h window only", "no weekly number"):
            reading = self.devin_reading(second)
            for role, family, current in (("review", "gpt", CODEX_ASTRA),
                                          ("implement", "gpt", "openai-codex/gpt-6.2-sol:high")):
                with self.subTest(second, role=role):
                    self.state.unlink(missing_ok=True)
                    self.stderr = io.StringIO()
                    with contextlib.redirect_stderr(self.stderr):
                        decision = quota.run_gate(role, family, current, "T-" + role, reading, RULES, notify=False)
                    self.assert_waits(decision)
                    self.assertNotIn("gpt_out", decision)
        self.state.unlink(missing_ok=True)
        measured = self.devin_reading("measured")
        self.assertEqual(self.gate(reading={"devin": devin(0.14)})["reserve_override"], "201/e4962")
        writer = quota.run_gate("implement", "gpt", "openai-codex/gpt-6.2-sol:high", "T-w", measured, RULES,
                                notify=False)
        self.assertEqual([a["credential_id"] for a in writer["gpt_out"]["devin"]], [101, 102])

    SOL = "openai-codex/gpt-6.2-sol:high"
    FLAGS = ({"limitReached": True}, {"allowed": False})

    def both_gates(self, reading, task, **kw):
        """The two decisions that may rest on "Devin is under its reserve": the review override and the writer flip."""
        self.stderr = io.StringIO()
        with contextlib.redirect_stderr(self.stderr):
            return [quota.run_gate(role, "gpt", current, "%s-%s" % (task, role), reading, RULES, notify=False, **kw)
                    for role, current in (("review", CODEX_ASTRA), ("implement", self.SOL))]

    def assert_neither(self, decisions):
        for decision in decisions:
            self.assert_waits(decision)
            self.assertNotIn("gpt_out", decision)

    def assert_both(self, decisions):
        review, writer = decisions
        self.assertEqual(review.get("reserve_override"), "201/e4962", review)
        self.assertIn("gpt_out", writer)

    def test_an_unmeasured_devin_account_stays_unknown_when_it_drops_out(self):
        # Round 3 review, item 2: B was reported once without a number; the next reading omits it altogether.
        self.write(entry())
        only_a = usage(codex=CODEX_OUT, devin=devin(0.14)[:1])
        for second in ("no limits", "5h window only", "no weekly number"):
            with self.subTest(second):
                self.state.unlink(missing_ok=True)
                self.assert_neither(self.both_gates(self.devin_reading(second), "first"))
                self.assert_neither(self.both_gates(only_a, "next"))
                self.assert_neither(self.both_gates(only_a, "later"))
                self.assert_both(self.both_gates(self.devin_reading("measured"), "back"))
                self.assertEqual(json.loads(self.state.read_text())["unmeasured"], {})

    def test_a_limit_flag_without_a_weekly_number_never_opens_the_grant(self):
        self.write(entry())
        only_a = usage(codex=CODEX_OUT, devin=devin(0.14)[:1])
        for flag in self.FLAGS:
            with self.subTest(flag):
                self.state.unlink(missing_ok=True)
                reading = self.devin_reading("no limits")
                [r for r in reading["reports"] if r["provider"] == "devin"][1]["metadata"].update(flag)
                self.assert_neither(self.both_gates(reading, "first"))
                self.assert_neither(self.both_gates(only_a, "next"))

    def test_a_devin_pool_with_no_number_at_all_is_remembered(self):
        self.write(entry())
        reading = usage(codex=CODEX_OUT, devin=devin(0.14))
        for report in reading["reports"]:
            if report["provider"] == "devin":
                report["limits"] = []
        self.both_gates(reading, "first")
        self.assert_neither(self.both_gates(usage(codex=CODEX_OUT, devin=devin(0.14)[:1]), "only A"))
        self.assert_both(self.both_gates(usage(codex=CODEX_OUT, devin=devin(0.14)), "both measured"))

    def test_missing_reading_never_ages_out_an_enabled_credential(self):
        self.write(entry(expires_at=quota.iso(NOW + 30 * DAY)))
        self.assert_neither(self.both_gates(self.devin_reading("no limits"), "first", now=NOW))
        at = NOW + 8.1 * DAY
        only_a = usage(codex=CODEX_OUT, devin=devin(0.14)[:1], now=at)
        self.assert_neither(self.both_gates(only_a, "long absent", now=at))
        make_db(self.omp_agent, [(101, "oauth", None), (102, "oauth", "retired")])
        self.assert_both(self.both_gates(only_a, "retired", now=at))

    def test_anonymous_weekly_value_cannot_identify_even_one_credential(self):
        self.write(entry())
        make_db(self.omp_agent, [(101, "oauth", None)])
        reading = usage(codex=CODEX_OUT, devin=(devin(0.14)[0],))
        row = next(r for r in reading["reports"] if r["provider"] == "devin")
        slot = row["metadata"].pop("credentialId")
        self.assert_neither(self.both_gates(reading, "unattributed"))
        row["metadata"]["credentialId"] = slot
        self.assert_both(self.both_gates(reading, "attributed"))

    def test_gpt_out_needs_codex_empty_for_the_week(self):
        sol = "openai-codex/gpt-6.2-sol:high"
        a, b = "hoainho.work@example.test", "hoangtam.le@example.test"
        for name, codex, out in (("both empty", (0.0, 0.0), True), ("both inside the reserve", (0.14, 0.14), False),
                                 ("B inside the reserve", (0.0, 0.14), False)):
            with self.subTest(name):
                self.state.unlink(missing_ok=True)
                reading = usage(codex=((a, codex[0], DAY), (b, codex[1], DAY)), devin=devin(0.11, 0.13))
                decision = quota.run_gate("implement", "gpt", sol, name, reading, RULES, notify=False)
                self.assertEqual(decision["action"], "wait", decision)
                self.assertEqual("gpt_out" in decision, out, decision)

    def test_only_the_devin_reserve_can_be_released(self):
        for pool in ("anthropic", "anthropic-fable", "minimax-code"):
            with self.subTest(pool):
                self.write(entry(pool=pool))
                self.assert_waits(self.gate(task=pool))
                self.assertIn("pool must be devin", self.stderr.getvalue())
        self.assertEqual(self.owner_calls(), [])

    def test_exactly_at_the_reserve_a_review_may_run(self):
        for name, left in (("0.15", 0.15), ("85% used", 1 - 0.85)):
            reading = {"devin": devin(left)}
            with self.subTest(name):
                self.state.unlink(missing_ok=True)
                self.path.unlink(missing_ok=True)
                self.assert_waits(self.gate(task="none", reading=reading))
                self.write(entry())
                first = self.gate(reading=reading)
                self.assertEqual((first["action"], first["target"]), ("handoff", ASTRA), first)
                self.assertEqual(first["reserve_override"], "201/e4962")
                again = self.gate(current=ASTRA, reading=reading)
                self.assertEqual((again["action"], again.get("reserve_override")), ("continue", "201/e4962"), again)
                self.assert_waits(self.gate(role="implement", task="writer", reading=reading))
                self.assert_waits(self.gate(current=ASTRA, rate_limited=True, reading=reading))

    def test_floor_is_the_lower_bound(self):
        self.write(entry(floor=0.10))
        self.assertEqual(self.gate(task="above")["reserve_override"], "201/e4962")
        self.assert_waits(self.gate(task="below", reading={"devin": devin(0.09)}))
        self.write(entry(floor=0.0))
        decision = self.gate(task="empty", reading={"devin": devin(0.0)})
        self.assert_waits(decision)

    def test_5h_window_and_429_still_block(self):
        self.write(entry())
        self.assert_waits(self.gate(current=ASTRA, rate_limited=True))
        reading = usage(codex=CODEX_OUT, devin=devin(0.14))
        for report in reading["reports"]:
            if report["provider"] == "devin":
                report["limits"].append({"id": "devin:5h", "scope": {"windowId": "5h"}, "window": {"id": "5h"},
                                         "amount": {"remainingFraction": 0.05}})
        self.assert_waits(quota.run_gate("review", "gpt", CODEX_ASTRA, "T-5h", reading, RULES, notify=False))

    def test_not_recorded_when_normal_quota_can_run_the_step(self):
        self.write(entry())
        decision = self.gate(reading={"devin": devin(0.9)})
        self.assertEqual(decision["target"], ASTRA)
        self.assertNotIn("reserve_override", decision)
        native = self.gate(task="native", reading={"codex": (("hoainho.work@example.test", 0.8, 3 * DAY),)})
        self.assertEqual((native["action"], native["target"]), ("continue", None))
        self.assertNotIn("reserve_override", native)

    def test_daily_pacing_above_the_reserve_is_unchanged(self):
        self.write(entry())
        claude = dict(current="devin/claude-opus-5-6:high", family="claude")
        self.gate(reading={"devin": devin(0.9)}, **claude)
        # Mid-task on Devin, over today's threshold but still above the weekly reserve (Codex out, so the grant is
        # live): the reserve is not what blocks, so the override must not lift anything.
        decision = self.gate(reading={"devin": devin(0.5)}, **claude)
        self.assertEqual((decision["action"], decision["reason"]), ("wait", "daily_threshold"), decision)
        self.assertNotIn("reserve_override", decision)

    def test_while_exhausted_needs_that_pool_proven_unable_to_serve(self):
        self.write(entry(while_exhausted="openai-codex"))
        claude = dict(current="devin/claude-opus-5-6:high", family="claude")
        spent = {"anthropic": (0.6, 0.95, 5 * DAY)}   # blocked by its 5h window, so no exhaustion mode
        healthy = (("hoainho.work@example.test", 0.8, 3 * DAY),)
        self.assert_waits(self.gate(task="codex-ok", reading=dict(spent, codex=healthy), **claude))
        self.assertEqual(self.gate(task="codex-out", reading=spent, **claude)["reserve_override"], "201/e4962")

    def test_the_codex_condition_is_mandatory(self):
        claude = dict(current="devin/claude-opus-5-6:high", family="claude")
        spent = {"anthropic": (0.6, 0.95, 5 * DAY)}
        cases = {"no condition": {k: v for k, v in entry().items() if k != "while_exhausted"},
                 "another pool": entry(while_exhausted="anthropic"),
                 "itself": entry(pool="openai-codex")}
        for name, value in cases.items():
            with self.subTest(name):
                self.write(value)
                self.assert_waits(self.gate(task=name, reading=spent, **claude))
        self.assertEqual(self.owner_calls(), [])

    def test_floors_written_into_the_state_file_grant_nothing(self):
        self.assert_waits(self.gate(role="implement", task="T-first"))
        for value in ({"devin": 0.0}, {"devin": 0.0, "openai-codex": 0.0}):
            saved = json.loads(self.state.read_text())
            self.state.write_text(json.dumps(dict(saved, floors=value)))
            for role in ("implement", "debug", "review"):
                with self.subTest(role=role, floors=value):
                    self.assert_waits(self.gate(role=role, task="T-" + role))
                    self.assert_waits(self.gate(role=role, task="T-dry-" + role, dry_run=True))

    def while_waiting_for_the_lock(self, action):
        enter = quota._Locked.__enter__

        def late(lock):
            action()
            return enter(lock)
        return patch.object(quota._Locked, "__enter__", late)

    def test_a_grant_that_expires_while_waiting_for_the_lock_is_not_used(self):
        self.write(entry(expires_at=quota.iso(NOW + 60)))
        with self.while_waiting_for_the_lock(lambda: os.environ.update(QUOTA_NOW=str(NOW + 61))):
            self.assert_waits(self.gate())
        self.assertEqual(self.gate(task="in-time", now=NOW)["reserve_override"], "201/e4962")

    def test_a_grant_removed_while_waiting_for_the_lock_is_not_used(self):
        self.write(entry())
        with self.while_waiting_for_the_lock(lambda: self.write()):
            self.assert_waits(self.gate())

    def test_a_grant_that_expires_during_the_owner_check_is_not_used(self):
        from conductor_orca import reserve_override
        self.write(entry(expires_at=quota.iso(NOW + 60)))
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run), patch.dict(os.environ), patch.object(
                    reserve_override, "verify_owner", lambda _: os.environ.update(QUOTA_NOW=str(NOW + 61))):
                self.assert_waits(self.gate(task="slow-%s" % dry_run, dry_run=dry_run))

    def test_reaching_a_positive_floor_stops_the_run(self):
        self.write(entry(floor=0.10))
        self.assert_waits(self.gate(task="at", reading={"devin": devin(0.10)}))
        self.assert_waits(self.gate(task="at-mid-task", current=ASTRA, reading={"devin": devin(0.10)}))
        self.assertEqual(self.gate(task="above", reading={"devin": devin(0.101)})["reserve_override"], "201/e4962")

    def test_the_owner_comment_is_found_on_a_later_page(self):
        self.write(entry())
        with patch.dict(os.environ, {"FAKE_ITEM_EVENT": "pages"}):
            self.assertEqual(self.gate().get("reserve_override"), "201/e4962")
        self.assertEqual(self.owner_calls(), ["bot item show 201 --environment local --json",
                                              "bot item show 201 --environment local --after e2 --json",
                                              "bot item show 201 --environment local --after e4 --json"])

    def test_paging_ends_when_the_event_is_not_there(self):
        self.write(entry())
        for mode, calls in (("pages-without-it", 3), ("stuck-cursor", 2)):
            with self.subTest(mode), patch.dict(os.environ, {"FAKE_ITEM_EVENT": mode}):
                before = len(self.owner_calls())
                self.assert_waits(self.gate(task=mode))
                self.assertEqual(len(self.owner_calls()) - before, calls)

    def test_route_decisions_page_too(self):
        from conductor_orca import route_decision
        with patch.dict(os.environ, {"FAKE_ITEM_EVENT": "pages"}):
            self.assertEqual(route_decision._owner_comment(201, "e4962"), "Use the Devin reserve for review")

    def test_dry_run_decides_the_same_and_writes_nothing(self):
        self.write(entry())
        self.assertEqual(self.gate(dry_run=True)["reserve_override"], "201/e4962")
        self.assertFalse(self.state.exists())

    def test_quota_gate_cli_prints_the_override(self):
        self.write(entry())
        reading = self.root / "usage.json"
        reading.write_text(json.dumps(usage(codex=CODEX_OUT, devin=devin(0.14))), encoding="utf-8")
        result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "bin/quota-gate"), "--role", "review",
                                 "--family", "gpt", "--current", CODEX_ASTRA, "--task", "T-cli", "--no-notify",
                                 "--usage-file", str(reading)], capture_output=True, text=True, env=os.environ)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["reserve_override"], "201/e4962")


class ReserveOverrideCliTest(OverrideCase):
    ADD = ("add", "--pool", "devin", "--roles", "review,verify,security", "--floor", "0.0",
           "--expires", quota.iso(NOW + 2 * DAY), "--item", "201", "--event", "e4962", "--while-exhausted", "openai-codex")

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(ROOT / "bin/reserve-override"), *args],
                              capture_output=True, text=True, env=os.environ)

    def stored(self):
        return json.loads(self.path.read_text())["entries"]

    def test_add_list_remove(self):
        added = self.run_cli(*self.ADD)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(self.stored(), [entry()])
        self.assertEqual(self.run_cli(*self.ADD).returncode, 0)
        self.assertEqual(self.stored(), [entry()], "same pool and owner event replaces, never duplicates")
        listed = self.run_cli("list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual([row["status"] for row in json.loads(listed.stdout)["entries"]], ["active"])
        with patch.dict(os.environ, {"FAKE_ITEM_EVENT": "bot"}):
            rows = json.loads(self.run_cli("list").stdout)["entries"]
            self.assertTrue(rows[0]["status"].startswith("ignored:"), rows)
        with patch.dict(os.environ, {"QUOTA_NOW": str(NOW + 3 * DAY)}):
            self.assertEqual(json.loads(self.run_cli("list").stdout)["entries"][0]["status"], "expired")
        removed = self.run_cli("remove", "--item", "201", "--event", "e4962")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(self.stored(), [])
        self.assertEqual(self.run_cli("remove", "--item", "201", "--event", "e4962").returncode, 1)

    def test_add_refuses_what_the_gate_would_ignore(self):
        for name, change in (("writer role", ("--roles", "review,implement")), ("floor", ("--floor", "0.2")),
                             ("past", ("--expires", quota.iso(NOW - 1))), ("pool", ("--pool", "nope"))):
            with self.subTest(name):
                args = list(self.ADD)
                args[args.index(change[0]) + 1] = change[1]
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(self.path.exists())
        with patch.dict(os.environ, {"FAKE_ITEM_EVENT": "bot"}):
            self.assertEqual(self.run_cli(*self.ADD).returncode, 2)
        self.assertFalse(self.path.exists())

    def test_add_requires_the_codex_condition(self):
        without = self.ADD[:self.ADD.index("--while-exhausted")]
        for args in (without, without + ("--while-exhausted", "anthropic")):
            result = self.run_cli(*args)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertFalse(self.path.exists())

    def test_add_never_overwrites_a_file_it_does_not_trust(self):
        self.write(entry(), mode=0o644)
        before = self.path.read_text()
        result = self.run_cli(*self.ADD)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.path.read_text(), before)


if __name__ == "__main__":
    unittest.main()
