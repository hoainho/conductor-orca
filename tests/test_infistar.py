"""Infistar tier, offline: gate order and evidence, parks, isolated config, usage, and the installed OMP against a
loopback fake. No test contacts Infistar or reads a real key. Dispatch-level cases are in test_dispatch.py.
InstalledOmpTest needs the OMP version the replay guard is pinned to and fails without it: after an OMP update these
tests are the re-verification, so they are never passed over."""
import copy
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from conductor_orca import cli_quota, common, infistar, ledger, otel, quota, reserve_override, routing
from tests.fixtures.infistar.fake_transport import FAKE_KEY, FakeTransport
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, usage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks" / "claude-code"))
import guard_rules  # noqa: E402
SONNET = "anthropic/claude-sonnet-5-5:high"
SOL = "openai-codex/gpt-6.2-sol:high"
MAP = {"schema_version": 1, "models": {
    "claude-sonnet-5-5": {"id": "claude-sonnet-5-5", "context_tokens": 200000, "max_output_tokens": 8000},
    "gpt-6.2-sol": {"id": "gpt-6.2-sol", "context_tokens": 200000, "max_output_tokens": 8000}}}
SPENT_DEVIN = (("one@example.test", 0.05, 6 * DAY), ("two@example.test", 0.10, 6 * DAY))
SPENT_CODEX = (("hoainho.work@example.test", 0.05, 3 * DAY), ("hoangtam.le@example.test", 0.05, 3 * DAY))
CLAUDE_SPENT = {"anthropic": (0.9, 0.91, 6 * DAY)}
LANES = (("claude", SONNET, "infistar/claude-sonnet-5-5:high", "devin/claude-sonnet-5-5:high", CLAUDE_SPENT),
         ("gpt", SOL, "infistar/gpt-6.2-sol:high", "devin/gpt-6-2-sol:high", {"codex": SPENT_CODEX}))


def fresh(value, age=10):
    for report in value["reports"]:
        report["fetchedAt"] = int((NOW - age) * 1000)
    return value


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.map = self.home / "map.json"
        self.map.write_text(json.dumps(MAP))
        self.enterContext(patch.object(common, "HOME", str(self.home)))
        self.enterContext(patch.dict(os.environ, {"INFISTAR_MODELS": str(self.map)}))
        os.environ.pop("QUOTA_PROFILE", None)

    def gate(self, family="claude", current=SONNET, reading=None, profile="personal", task="T1", boundary=True, **kw):
        decision, detail = quota.run_gate(
            kw.pop("role", "implement"), family, current, task, fresh(usage()) if reading is None else reading, RULES,
            state_path=str(self.home / "quota.json"), now=NOW, with_detail=True, profile=profile, boundary=boundary,
            notify=False, **kw)
        return decision["action"], decision["target"], decision["reason"], detail["flags"]

    def attempt(self, task="T1", status=None, answers=()):
        directory = infistar.run_directory(f"{task}-{status}")
        infistar.render(directory, "gpt-6.2-sol", infistar.load_map(RULES),
                        {"task": task, "item": 237, "role": "implement", "attempt": 1, "requested": SOL})
        if status is not None:
            (directory / "agent" / infistar.LATCH).write_text(json.dumps({"status": status, "ts": NOW}))
        if answers:
            sessions = directory / "agent" / "sessions" / "x"
            sessions.mkdir(parents=True)
            rows = [{"type": "message", "message": dict({"role": "assistant", "provider": "infistar",
                                                          "model": "gpt-6.2-sol"}, **answer)} for answer in answers]
            (sessions / "s.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        return directory


class ModelMapTest(HomeCase):
    def test_shipped_map_is_empty_so_the_route_parks(self):
        del os.environ["INFISTAR_MODELS"]
        self.assertEqual(infistar.load_map(RULES), {})
        action, target, _, flags = self.gate(reading=fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT)))
        self.assertEqual((action, target), ("wait", None))
        self.assertIn("infistar_model_unmapped", flags)

    def test_an_entry_can_never_name_another_model_or_a_smaller_one(self):
        entry = {"context_tokens": 100, "max_output_tokens": 10}
        self.map.write_text(json.dumps({"schema_version": 1, "models": {
            "claude-opus-5-5": dict(entry, id="claude-sonnet-5-5"),
            "gpt-6.2-sol": dict(entry, id="gpt-6.2-sol-mini"),
            "MiniMax-M4": dict(entry, id="MiniMax-M4"),
            "claude-fable-5-2": dict(entry, id="anthropic/claude-fable-5-2"),
            "gpt-6.1-terra": {"id": "gpt-6.1-terra", "context_tokens": "big", "max_output_tokens": 10},
            "claude-sonnet-5-5": dict(entry, id="claude-sonnet-5-5-20260929")}}))
        self.assertEqual(list(infistar.load_map(RULES)), ["claude-sonnet-5-5"])

    def test_unreadable_or_malformed_map_maps_nothing(self):
        for text in ("{", "[]", '{"schema_version": 2, "models": {}}', '{"schema_version": 1, "models": []}'):
            with self.subTest(text=text):
                self.map.write_text(text)
                self.assertEqual(infistar.load_map(RULES), {})


class GateOrderTest(HomeCase):
    def test_devin_available_is_chosen_before_infistar(self):
        for family, current, _, devin, spent in LANES:
            with self.subTest(family=family):
                action, target, _, _ = self.gate(family, current, fresh(usage(**spent)), task=family)
                self.assertEqual((action, target), ("handoff", devin))

    def test_devin_exhausted_by_provider_evidence_uses_the_same_model_on_infistar(self):
        for family, current, chosen, _, spent in LANES:
            with self.subTest(family=family):
                reading = fresh(usage(devin=SPENT_DEVIN, **spent))
                self.assertEqual(self.gate(family, current, reading, task=family)[:3],
                                 ("handoff", chosen, "weekly_reserve"))

    def test_devin_limit_reached_or_five_hour_window_is_evidence(self):
        def one_account():
            return fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),), **CLAUDE_SPENT))

        reached, window = one_account(), one_account()
        for report in reached["reports"]:
            if report["provider"] == "devin":
                report["limits"], report["metadata"]["limitReached"] = [], True
        self.assertEqual(self.gate(reading=reached)[1], "infistar/claude-sonnet-5-5:high")
        for report in window["reports"]:
            if report["provider"] == "devin":
                report["limits"].append({"window": {"id": "5h"}, "amount": {"remainingFraction": 0.01}})
        (self.home / "quota.json").unlink()
        self.assertEqual(self.gate(reading=window)[1:3], ("infistar/claude-sonnet-5-5:high", "window_5h"))

    def test_devin_unknown_never_selects_infistar(self):
        def spent():
            return fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))

        absent = spent()
        absent["reports"] = [r for r in absent["reports"] if r["provider"] != "devin"]
        partial = spent()
        partial["accountsWithoutUsage"] = [{"provider": "devin"}]
        stale = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT), age=3600)
        undated = usage(devin=SPENT_DEVIN, **CLAUDE_SPENT)
        auth = spent()                         # refused account, no quota number: an auth/plan problem, not quota
        for report in auth["reports"]:
            if report["provider"] == "devin":
                report["limits"], report["metadata"]["allowed"] = [], False
        past = fresh(usage(devin=(("one@example.test", 0.05, -HOUR),), **CLAUDE_SPENT))
        for name, reading in (("absent", absent), ("without_usage", partial), ("stale", stale),
                              ("undated", undated), ("auth", auth), ("past_reset", past)):
            with self.subTest(name=name):
                (self.home / "quota.json").unlink(missing_ok=True)
                self.assertEqual(self.gate(reading=reading)[:2], ("wait", None))

    def test_a_five_hour_window_that_already_reset_is_no_evidence(self):
        def reading(reset, limit_reached=False, weekly=True):
            value = fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),), **CLAUDE_SPENT))
            for report in value["reports"]:
                if report["provider"] == "devin":
                    full = {"window": {"id": "5h", "resetsAt": int((NOW + reset) * 1000)},
                            "amount": {"remainingFraction": 0.0}}
                    report["limits"] = report["limits"] + [full] if weekly else [full]
                    report["metadata"]["limitReached"] = limit_reached
            return value

        for flag in (False, True):
            with self.subTest(limit_reached=flag):
                (self.home / "quota.json").unlink(missing_ok=True)
                self.assertEqual(self.gate(reading=reading(-300, flag))[:2], ("handoff", "devin/claude-sonnet-5-5:high"))
        (self.home / "quota.json").unlink()
        self.assertEqual(self.gate(reading=reading(-300, True, weekly=False))[:2], ("wait", None))
        (self.home / "quota.json").unlink()
        self.assertEqual(self.gate(reading=reading(HOUR))[1:3], ("infistar/claude-sonnet-5-5:high", "window_5h"))

    def test_a_reset_window_without_a_number_is_still_reset(self):
        """Review r1 item 4: a limitReached beside a 5h window that has already reset proves nothing about the weekly
        quota, whether or not that window carries a remainingFraction."""
        for amount in ({"remainingFraction": 0.0}, {}, {"remainingFraction": None}):
            with self.subTest(amount=amount):
                value = fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),), **CLAUDE_SPENT))
                for report in value["reports"]:
                    if report["provider"] == "devin":
                        report["limits"].append({"window": {"id": "5h", "resetsAt": int((NOW - 300) * 1000)},
                                                 "amount": amount})
                        report["metadata"]["limitReached"] = True
                (self.home / "quota.json").unlink(missing_ok=True)
                self.assertEqual(self.gate(reading=value)[:2], ("handoff", "devin/claude-sonnet-5-5:high"))

    def test_a_known_devin_account_that_disappears_blocks_infistar(self):
        self.gate(reading=fresh(usage()))
        reading = fresh(usage(devin=SPENT_DEVIN[:1], **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=reading, task="T2")[:2], ("wait", None))

    def test_one_devin_account_with_quota_keeps_devin(self):
        reading = fresh(usage(devin=(SPENT_DEVIN[0], ("two@example.test", 0.9, 6 * DAY)), **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=reading)[1], "devin/claude-sonnet-5-5:high")

    def test_devin_daily_threshold_is_not_evidence(self):
        devin = "devin/claude-sonnet-5-5:high"
        self.gate(current=devin, reading=fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),))), boundary=False)
        spent_today = fresh(usage(devin=(("one@example.test", 0.5, 6 * DAY),), **CLAUDE_SPENT))
        action, target, reason, _ = self.gate(current=devin, reading=spent_today, boundary=False)
        self.assertEqual((action, target, reason), ("wait", None, "daily_threshold"))

    def test_caller_flags_never_create_evidence(self):
        devin = "devin/claude-sonnet-5-5:high"
        self.gate(current=devin, boundary=False)
        for flags in ({"rate_limited": True}, {"model_error": True}):
            with self.subTest(flags=flags):
                self.assertEqual(self.gate(current=devin, boundary=False, **flags)[:2], ("wait", None))

    def test_context_over_infistar_limit_waits_and_asks_to_split(self):
        reading = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        action, target, _, flags = self.gate(reading=reading, context_tokens=250000)
        self.assertEqual((action, target), ("wait", None))
        self.assertTrue({"context_over_infistar_limit", "needs_split"} <= set(flags))

    def test_context_over_devin_limit_is_not_provider_evidence(self):
        entry = MAP["models"]["claude-sonnet-5-5"]
        self.map.write_text(json.dumps({"schema_version": 1, "models": {
            "claude-sonnet-5-5": dict(entry, context_tokens=1000000)}}))
        reading = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=reading, context_tokens=300000)[:2], ("wait", None))

    def test_other_profiles_never_get_infistar(self):
        reading = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        for profile in ("acme", "", None):
            with self.subTest(profile=profile):
                self.assertEqual(self.gate(reading=reading, profile=profile)[:2], ("wait", None))
        with self.assertRaises(quota.ScopeRefused):
            self.gate(current="infistar/claude-sonnet-5-5:high", reading=reading, profile="acme")

    def test_quota_gate_cli_exits_10_for_another_profile(self):
        path = self.home / "usage.json"
        path.write_text(json.dumps(fresh(usage())))
        argv = ["--role", "implement", "--family", "gpt", "--current", "infistar/gpt-6.2-sol:high", "--task", "T",
                "--usage-file", str(path), "--dry-run"]
        with patch.dict(os.environ, {"QUOTA_PROFILE": "acme"}), patch("sys.stderr", io.StringIO()), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli_quota.quota_gate_main(argv), 10)
        self.assertEqual(out.getvalue(), "")

    def test_another_profile_is_refused_before_any_usage_call(self):
        argv = ["--role", "implement", "--family", "gpt", "--current", "infistar/gpt-6.2-sol:high", "--task", "T",
                "--dry-run"]
        calls = []

        def read():
            calls.append(1)
            raise quota.UsageError("usage source is down")

        for profile in ("acme", ""):
            with self.subTest(profile=profile), patch.dict(os.environ, {"QUOTA_PROFILE": profile}), \
                    patch.object(quota, "read_live_usage", read), patch("sys.stderr", io.StringIO()), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(cli_quota.quota_gate_main(argv), 10)
        self.assertEqual(calls, [])

    def test_another_profile_is_refused_even_with_the_tier_disabled(self):
        """Review r1 item 5: removing `overflow_pool` (how the docs say to turn the tier off) must not reopen a step
        already on Infistar to another profile, nor cost it a usage call."""
        rules = self.home / "rules.json"
        rules.write_text(json.dumps({k: v for k, v in RULES.items() if k != "overflow_pool"}))
        argv = ["--role", "implement", "--family", "gpt", "--current", "infistar/gpt-6.2-sol:high", "--task", "T",
                "--dry-run"]
        calls = []

        def read():
            calls.append(1)
            raise quota.UsageError("usage source is down")

        for profile in ("acme", ""):
            with self.subTest(profile=profile), patch.dict(os.environ, {"QUOTA_PROFILE": profile,
                                                                        "ROUTING_RULES": str(rules)}), \
                    patch.object(quota, "read_live_usage", read), patch("sys.stderr", io.StringIO()), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(cli_quota.quota_gate_main(argv), 10)
        self.assertEqual(calls, [])
        with self.assertRaises(quota.ScopeRefused):
            quota.require_overflow_profile("infistar/gpt-6.2-sol:high", {}, "acme")

    def test_chore_and_minimax_never_reach_infistar(self):
        reading = fresh(usage(devin=SPENT_DEVIN, minimax=(0.05, 0.99, 6 * DAY)))
        action, target, _, _ = self.gate("minimax", "minimax-code/MiniMax-M4:high", reading, role="chore")
        self.assertEqual((action, target), ("wait", None))


class ReserveAndMemoryTest(HomeCase):
    """The tier next to what conductor-v9 added: owner-released reserves, unmeasured-account memory, a live clock."""

    GRANT = {"pool": "devin", "floor": 0.0, "owner_item": 201, "owner_event": "e4962", "while_exhausted": "openai-codex"}
    CODEX_EMPTY = tuple((email, 0.0, left) for email, _, left in SPENT_CODEX)

    def decide(self, grant, current=SOL, state=None, boundary=True, blocked=None):
        pools = quota.parse_usage(usage(codex=self.CODEX_EMPTY, devin=SPENT_DEVIN), RULES, NOW)
        overflow = {"models": infistar.load_map(RULES), "telemetry_fresh": True, "blocked": blocked}
        decision, state, _, detail = quota.decide("review", "gpt", current, "T1", pools, state, RULES, NOW,
                                                  boundary=boundary, grants={"devin": grant} if grant else None,
                                                  overflow=overflow)
        return decision["action"], decision["target"], decision.get("reserve_override"), state, detail["flags"]

    def test_a_released_devin_reserve_goes_before_infistar(self):
        self.assertEqual(self.decide(None)[:3], ("handoff", "infistar/gpt-6.2-sol:high", None))
        self.assertEqual(self.decide(self.GRANT)[:3], ("handoff", "devin/gpt-6-2-sol:high", "201/e4962"))
        spent_to_the_floor = dict(self.GRANT, floor=0.10)
        self.assertEqual(self.decide(spent_to_the_floor)[:3], ("handoff", "infistar/gpt-6.2-sol:high", None))

    def test_a_grant_never_moves_a_task_running_on_infistar(self):
        state = self.decide(None)[3]
        action, target, override, _, flags = self.decide(self.GRANT, current="infistar/gpt-6.2-sol:high", state=state,
                                                         boundary=False, blocked="infistar_task_hold")
        self.assertEqual((action, target, override), ("wait", None, None))
        self.assertIn("infistar_task_hold", flags)

    def test_an_unmeasured_devin_account_that_disappears_is_not_proof_devin_is_out(self):
        unmeasured = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        for report in unmeasured["reports"]:
            if report["metadata"].get("email") == "two@example.test":
                report["limits"] = []
        self.assertEqual(self.gate(reading=unmeasured)[:2], ("wait", None))
        gone = fresh(usage(devin=SPENT_DEVIN[:1], **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=gone, task="T2")[:2], ("wait", None))
        measured = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=measured, task="T3")[1], "infistar/claude-sonnet-5-5:high")

    def test_a_live_call_without_now_still_drops_a_reset_window(self):
        """`quota-gate` passes no time: both the reset 5h window and the telemetry age must use the real clock."""
        now = time.time()

        def live(left, five_hour_reset=None):
            value = usage(devin=(("one@example.test", left, 6 * DAY),), now=now, **CLAUDE_SPENT)
            for report in value["reports"]:
                report["fetchedAt"] = int(now * 1000)
                if report["provider"] == "devin" and five_hour_reset is not None:
                    report["limits"].append({"window": {"id": "5h", "resetsAt": int(five_hour_reset * 1000)},
                                             "amount": {"remainingFraction": 0.0}})
            return value

        for name, reading, target in (("reset window", live(0.9, now - 300), "devin/claude-sonnet-5-5:high"),
                                      ("week spent", live(0.05), "infistar/claude-sonnet-5-5:high")):
            with self.subTest(name):
                decision = quota.run_gate("implement", "claude", SONNET, "T-live", reading, RULES,
                                          state_path=str(self.home / (name + ".json")), profile="personal",
                                          boundary=True, notify=False)
                self.assertEqual(decision["target"], target, decision)


class FlipFirstTest(HomeCase):
    """Owner e5028: with GPT out for the week a writer moves to Claude first. Infistar credit pays for a GPT writer
    only when Claude is provably out too, or the flip does not apply."""

    CODEX_EMPTY = tuple((email, 0.0, left) for email, _, left in SPENT_CODEX)
    CHOSEN = "infistar/gpt-6.2-sol:high"

    def out(self, **kw):
        return fresh(usage(codex=self.CODEX_EMPTY, devin=SPENT_DEVIN, **kw))

    def decision(self, reading, role="implement", task="T1", current=SOL, **kw):
        (self.home / "quota.json").unlink(missing_ok=True)
        return quota.run_gate(role, "gpt", current, task, reading, RULES, state_path=str(self.home / "quota.json"),
                              now=NOW, with_detail=True, profile="personal", boundary=True, notify=False, **kw)

    def assert_flip_first(self, reading, **kw):
        decision, detail = self.decision(reading, **kw)
        self.assertEqual((decision["action"], decision["target"]), ("wait", None))
        self.assertIn("gpt_out", decision)
        self.assertIn("claude_flip_first", detail["flags"])

    def test_every_writer_role_waits_for_the_free_flip(self):
        for role in routing.FLIP_ROLES:
            with self.subTest(role=role):
                self.assert_flip_first(self.out(), role=role)

    def test_claude_out_on_native_and_devin_pays_for_the_same_gpt_model(self):
        decision, _ = self.decision(self.out(**CLAUDE_SPENT))
        self.assertEqual((decision["action"], decision["target"]), ("handoff", self.CHOSEN))
        self.assertNotIn("gpt_out", decision)

    def test_claude_that_is_not_provably_out_is_not_paid_around(self):
        absent = self.out(**CLAUDE_SPENT)
        absent["reports"] = [r for r in absent["reports"] if r["provider"] != "anthropic"]
        stale = self.out(**CLAUDE_SPENT)
        partial = self.out(**CLAUDE_SPENT)
        partial["accountsWithoutUsage"] = [{"provider": "anthropic"}]
        for report in stale["reports"]:
            if report["provider"] == "anthropic":
                report["fetchedAt"] = int((NOW - 3600) * 1000)
        for name, reading in (("absent", absent), ("stale", stale), ("without_usage", partial)):
            with self.subTest(name):
                self.assert_flip_first(reading)

    def test_the_flip_model_the_caller_names_decides_whether_claude_is_out(self):
        reading = self.out(fable=(0.0, 6 * DAY))             # only Fable's own bucket is empty
        fable, sonnet = "anthropic/claude-fable-5-2:high", SONNET
        decision, _ = self.decision(reading, role="plan", flip=fable)
        self.assertEqual(decision["target"], self.CHOSEN)
        self.assert_flip_first(reading, role="plan", flip=sonnet)
        self.assert_flip_first(reading, role="plan")           # unnamed: any flip model left is a free flip

    def test_roles_that_never_flip_still_use_infistar(self):
        for role in ("verify", "review"):
            with self.subTest(role=role):
                self.assertEqual(self.decision(self.out(), role=role)[0]["target"], self.CHOSEN)

    def test_a_task_already_running_never_changes_family(self):
        state = self.home / "quota.json"
        self.gate("gpt", SOL, fresh(usage()), task="T9")
        self.assertTrue(state.exists())
        self.assertEqual(self.gate("gpt", SOL, self.out(), task="T9", boundary=False)[:2], ("handoff", self.CHOSEN))

    def test_quota_gate_cli_takes_the_flip_selector(self):
        reading = self.home / "usage.json"
        reading.write_text(json.dumps(self.out(fable=(0.0, 6 * DAY))))
        out = io.StringIO()
        env = {"QUOTA_PROFILE": "personal", "QUOTA_NOW": str(NOW), "QUOTA_STATE": str(self.home / "quota.json")}
        with patch.dict(os.environ, env), redirect_stdout(out):
            code = cli_quota.quota_gate_main(["--role", "plan", "--family", "gpt", "--current", SOL, "--task", "T1",
                                              "--boundary", "--no-notify", "--usage-file", str(reading),
                                              "--flip", "anthropic/claude-fable-5-2:high"])
        self.assertEqual((code, json.loads(out.getvalue())["target"]), (0, self.CHOSEN))


class NativeEvidenceTest(HomeCase):
    """Infistar is for a family that is out on native as well as on Devin, not one that is only paced or unread."""

    def test_native_only_over_its_daily_threshold_is_not_out(self):
        def devin_window_full(anthropic):
            value = fresh(usage(anthropic=anthropic, devin=(("one@example.test", 0.9, 6 * DAY),)))
            for report in value["reports"]:
                if report["provider"] == "devin":
                    report["limits"].append({"window": {"id": "5h"}, "amount": {"remainingFraction": 0.01}})
            return value

        self.gate(reading=fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),))))
        self.assertEqual(self.gate(reading=devin_window_full((0.5, 0.1, 6 * DAY)), task="T2")[:3],
                         ("wait", None, "daily_threshold"))

    def test_a_known_native_account_that_disappears_blocks_infistar(self):
        self.gate("gpt", SOL, fresh(usage()), role="review")
        reading = fresh(usage(codex=SPENT_CODEX[:1], devin=SPENT_DEVIN))
        self.assertEqual(self.gate("gpt", SOL, reading, role="review", task="T2")[:2], ("wait", None))


class DecisionTimeTest(HomeCase):
    def test_a_five_hour_window_that_resets_while_waiting_goes_to_devin(self):
        """The usage is judged at the time of the decision: after the wait for Orca and for the lock."""
        reading = fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),), **CLAUDE_SPENT))
        for report in reading["reports"]:
            if report["provider"] == "devin":
                report["limits"].append({"window": {"id": "5h", "resetsAt": int((NOW + 60) * 1000)},
                                         "amount": {"remainingFraction": 0.0}})
        enter, grants = quota._Locked.__enter__, reserve_override.grants
        clock = []

        def waited_for_lock(locked):
            clock[0] = NOW + 120
            return enter(locked)

        def waited_for_orca(*args, **kw):
            value = grants(*args, **kw)
            clock[0] = NOW + 120
            return value

        for name, owner, attribute, slow in (("lock", quota._Locked, "__enter__", waited_for_lock),
                                             ("orca", reserve_override, "grants", waited_for_orca)):
            with self.subTest(name):
                clock[:] = [NOW]
                with patch.object(quota, "now_ts", lambda: clock[0]), patch.object(owner, attribute, slow):
                    decision = quota.run_gate("implement", "claude", SONNET, "T1", reading, RULES,
                                              state_path=str(self.home / (name + ".json")), profile="personal",
                                              boundary=True, notify=False)
                self.assertEqual(decision["target"], "devin/claude-sonnet-5-5:high", decision)


class CheckpointLinkTest(HomeCase):
    """The checkpoint is writable only the way v9 allows it: named by the run file, never through a link."""

    def setUp(self):
        super().setUp()
        root = Path(os.path.realpath(self.home))
        self.work, self.victim = root / "work", root / "victim"
        self.checkpoint = root / ".conductor/checkpoints/d1.md"
        self.work.mkdir()
        subprocess.run(["git", "init", "-q", str(self.work)], check=True)
        self.victim.write_text("keep\n")
        self.checkpoint.parent.mkdir(parents=True)

    def attempt_env(self, name="a"):
        directory = infistar.run_directory(name)
        agent = infistar.render(directory, "gpt-6.2-sol", infistar.load_map(RULES), {"task": "T1"},
                                scope={"worktree": self.work, "files": ["src.py"], "checkpoint": self.checkpoint,
                                       "task": "T1", "dispatch": "d1"})
        source = (agent / infistar.GUARD).read_text()
        config = json.loads(source.split("const CFG = ", 1)[1].split(";\n", 1)[0])
        return directory, config["scope"]["env"]

    def flags(self, env, tool, **tool_input):
        payload = {"session_id": "s", "cwd": str(self.work), "hook_event_name": "PreToolUse", "tool_name": tool,
                   "tool_input": tool_input}
        return [f["flag"] for f in guard_rules.evaluate_pre(payload, dict(env, HOME=str(self.home)))]

    def attempts_to_write(self, env):
        path = str(self.checkpoint)
        yield self.flags(env, "Write", file_path=path, content="x\n")
        yield self.flags(env, "Edit", file_path=path, old_string="keep", new_string="gone")
        for command in ("echo x > '%s'", "echo x >> '%s'", "echo x | tee '%s'", "truncate -s 0 '%s'"):
            yield self.flags(env, "Bash", command=command % path)

    def test_the_plain_checkpoint_is_writable_through_the_run_file(self):
        directory, env = self.attempt_env()
        self.assertEqual(list(self.attempts_to_write(env)), [[]] * 6)
        self.assertNotIn("CONDUCTOR_SCOPE_EXTRA_ROOTS", env)
        run = Path(env["CONDUCTOR_RUN_FILE"])
        self.assertEqual(json.loads(run.read_text()),
                         {"schema_version": 1, "dispatch_id": "d1", "checkpoint": str(self.checkpoint)})
        self.assertEqual(stat.S_IMODE(run.stat().st_mode), 0o600)
        self.assertEqual(self.flags(env, "Write", file_path=str(run), content="{}"), ["guard_tamper"])

    def test_a_linked_checkpoint_is_refused_whether_planted_before_or_after_the_start(self):
        for kind, plant in (("hard link", os.link), ("symlink", os.symlink)):
            for when in ("before", "after"):
                with self.subTest(kind, planted=when):
                    self.checkpoint.unlink(missing_ok=True)
                    if when == "before":
                        plant(self.victim, self.checkpoint)
                    _, env = self.attempt_env(f"{kind}-{when}".replace(" ", "-"))
                    if when == "after":
                        plant(self.victim, self.checkpoint)
                    self.assertEqual(list(self.attempts_to_write(env)), [["file_out_of_scope"]] * 6)

    def test_a_checkpoint_inside_the_worktree_is_refused(self):
        self.checkpoint = self.work / "d1.md"
        with self.assertRaises(infistar.InfistarError):
            self.attempt_env()


class OverflowTierOnlyTest(HomeCase):
    """Review r1 item 1: Infistar is chosen only by the gate's last tier. A routing-table cell that names it (the Devin
    fallback, a native cell) is no lane at all, with the paid tier on or off."""

    SWEEP_DEVIN = (("one@example.test", 0.9, 30 * HOUR),)          # 90% left, reset inside the 36 h sweep window

    def table(self, **cells):
        rules = copy.deepcopy(RULES)
        for lane, value in cells.items():
            rules["models"]["claude-sonnet-5-5"][lane] = value
        return rules

    def decide(self, rules, reading, overflow):
        pools = quota.parse_usage(fresh(reading), rules, NOW)
        extra = None if not overflow else {"models": infistar.load_map(rules), "blocked": None, "telemetry_fresh": True,
                                           "stale_native": set()}
        decision, _, _, detail = quota.decide("implement", "claude", SONNET, "T1", pools, quota.new_state(), rules, NOW,
                                              boundary=True, notify=False, overflow=extra)
        return decision, detail

    def test_the_shipped_table_sweeps_to_devin(self):
        decision, detail = self.decide(RULES, usage(devin=self.SWEEP_DEVIN), overflow=False)
        self.assertEqual((decision["target"], decision["reason"], detail["tier"]),
                         ("devin/claude-sonnet-5-5:high", "devin_sweep", "devin"))

    def test_a_fallback_cell_naming_infistar_is_never_a_lane(self):
        """The reviewer's probe: Devin 90% left, paid tier off, Devin cell on Infistar -> infistar via devin_sweep."""
        for cell in ("infistar/claude-sonnet-5-5", "infistar/claude-sonnet-5-5-20260929"):
            for overflow in (False, True):
                for name, reading in (("sweep", usage(devin=self.SWEEP_DEVIN)),
                                      ("all out", usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))):
                    with self.subTest(cell=cell, overflow=overflow, reading=name):
                        decision, detail = self.decide(self.table(devin=cell), reading, overflow)
                        chosen = decision["target"] or decision["current"]
                        if infistar.is_infistar(chosen):
                            self.assertEqual((overflow, detail["tier"]), (True, "overflow"), decision)
                        self.assertNotIn("infistar", [c.split("/")[0] for c in detail["candidates"]])

    def test_a_fallback_cell_on_another_provider_is_not_a_devin_lane(self):
        decision, detail = self.decide(self.table(devin="openai-codex/gpt-6.2-sol"), usage(devin=self.SWEEP_DEVIN),
                                       overflow=False)
        self.assertEqual((decision["action"], decision["target"], detail["tier"]), ("continue", None, "native"))
        self.assertEqual(detail["candidates"], [SONNET])

    def test_quota_gate_reports_the_tier_that_chose(self):
        _, detail = self.decide(RULES, usage(devin=SPENT_DEVIN, **CLAUDE_SPENT), overflow=True)
        self.assertEqual((detail["pool"], detail["tier"]), ("infistar", "overflow"))
        _, detail = self.decide(RULES, usage(devin=SPENT_DEVIN), overflow=True)
        self.assertEqual(detail["tier"], "native")


class NativeProofTest(HomeCase):
    """Review r1 item 2: missing native evidence waits, it never pays. 'Native out' needs a fresh number for every
    configured account and every bucket the model draws on."""

    FABLE = "anthropic/claude-fable-5-2:high"

    def setUp(self):
        super().setUp()
        self.map.write_text(json.dumps({"schema_version": 1, "models": dict(MAP["models"], **{
            "claude-fable-5-2": {"id": "claude-fable-5-2", "context_tokens": 200000, "max_output_tokens": 8000}})}))

    def decide(self, family, current, reading, role="implement", **kw):
        (self.home / "quota.json").unlink(missing_ok=True)                    # a fresh state: no history to compare
        decision, detail = quota.run_gate(role, family, current, "T1", fresh(reading), RULES,
                                          state_path=str(self.home / "quota.json"), now=NOW, with_detail=True,
                                          profile="personal", boundary=True, notify=False, **kw)
        return decision["action"], decision["target"], detail["flags"]

    @staticmethod
    def two_anthropic(reading, a=(0.9, 0.0), b=(0.9, None)):
        """Anthropic A and B, each (general weekly left, Fable weekly left or None when the bucket is not reported)."""
        [template] = [r for r in reading["reports"] if r["provider"] == "anthropic"]
        reports = [r for r in reading["reports"] if r["provider"] != "anthropic"]
        for email, (general, fable) in (("claude-a@example.test", a), ("claude-b@example.test", b)):
            report = copy.deepcopy(template)
            report["metadata"] = {"email": email}
            limits = []
            for limit in report["limits"]:
                if limit["id"] == "anthropic:7d":
                    limit["amount"] = {"remainingFraction": general, "usedFraction": 1 - general}
                if limit["id"] == "anthropic:7d:fable":
                    if fable is None:
                        continue
                    limit["amount"] = {"remainingFraction": fable, "usedFraction": 1 - fable}
                limits.append(limit)
            report["limits"] = limits
            reports.append(report)
        return dict(reading, reports=reports)

    def test_codex_reporting_only_one_account_is_not_proof(self):
        """The reviewer's probe: a fresh state, Codex reports only A at 5% and no B -> one paid Infistar attempt."""
        for role in ("review", "implement"):
            for name, codex in (("A only", SPENT_CODEX[:1]), ("B only", SPENT_CODEX[1:])):
                with self.subTest(role=role, reading=name):
                    self.assertEqual(self.decide("gpt", SOL, usage(codex=codex, devin=SPENT_DEVIN), role=role)[:2],
                                     ("wait", None))
        self.assertEqual(self.decide("gpt", SOL, usage(codex=SPENT_CODEX, devin=SPENT_DEVIN), role="review")[:2],
                         ("handoff", "infistar/gpt-6.2-sol:high"))

    def test_an_anthropic_account_without_its_fable_number_is_not_proof(self):
        """The reviewer's probe: A has no Fable left, B has general quota and no Fable number -> one paid attempt."""
        missing = self.two_anthropic(usage(devin=SPENT_DEVIN), b=(0.9, None))
        self.assertEqual(self.decide("claude", self.FABLE, missing, role="plan")[:2], ("wait", None))
        free = self.two_anthropic(usage(devin=SPENT_DEVIN), b=(0.9, 0.8))
        self.assertEqual(self.decide("claude", self.FABLE, free, role="plan")[:2], ("continue", None))
        spent = self.two_anthropic(usage(devin=SPENT_DEVIN), b=(0.9, 0.0))
        self.assertEqual(self.decide("claude", self.FABLE, spent, role="plan")[:2],
                         ("handoff", "infistar/claude-fable-5-2:high"))

    def test_no_fable_bucket_reported_at_all_is_not_proof(self):
        reading = self.two_anthropic(usage(devin=SPENT_DEVIN), a=(0.9, None), b=(0.9, None))
        self.assertEqual(self.decide("claude", self.FABLE, reading, role="plan")[:2], ("wait", None))

    def test_a_missing_bucket_is_not_a_hard_limit(self):
        pools = quota.parse_usage(self.two_anthropic(usage(), a=(0.9, 0.0), b=(0.9, None)), RULES)
        cand = routing.candidates("claude-fable-5-2", RULES)[0]
        status = quota._cand_status(cand, pools, quota.new_state(), RULES, False, {})
        self.assertFalse(status["hard"], status)

    def test_a_gpt_writer_keeps_the_claude_flip_on_the_same_incomplete_reading(self):
        empty = tuple((email, 0.0, left) for email, _, left in SPENT_CODEX)
        reading = self.two_anthropic(usage(codex=empty, devin=SPENT_DEVIN), b=(0.9, None))
        action, target, flags = self.decide("gpt", SOL, reading, role="plan", flip=self.FABLE)
        self.assertEqual((action, target), ("wait", None))
        self.assertIn("claude_flip_first", flags)
        spent = self.two_anthropic(usage(codex=empty, devin=SPENT_DEVIN), b=(0.9, 0.0))
        self.assertEqual(self.decide("gpt", SOL, spent, role="plan", flip=self.FABLE)[:2],
                         ("handoff", "infistar/gpt-6.2-sol:high"))


class BoundaryTest(HomeCase):
    def test_mid_task_stays_on_infistar_and_returns_to_native_at_the_boundary(self):
        for family, current, chosen, _, spent in LANES:
            with self.subTest(family=family):
                self.gate(family, current, fresh(usage(devin=SPENT_DEVIN, **spent)), task=family)
                healthy = fresh(usage())
                self.assertEqual(self.gate(family, chosen, healthy, task=family, boundary=False)[:2],
                                 ("continue", None))
                self.assertEqual(self.gate(family, chosen, healthy, task=family)[:2], ("continue", current))

    def test_next_task_after_infistar_starts_native(self):
        self.gate(reading=fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT)))
        self.assertEqual(self.gate(reading=fresh(usage()), task="next")[:2], ("continue", None))

    def test_mid_task_429_on_infistar_waits(self):
        chosen = "infistar/gpt-6.2-sol:high"
        self.gate("gpt", chosen, boundary=False)
        self.assertEqual(self.gate("gpt", chosen, boundary=False, rate_limited=True)[:2], ("wait", None))


class ParkTest(HomeCase):
    def spent(self):
        return fresh(usage(devin=SPENT_DEVIN, codex=SPENT_CODEX))

    def test_402_parks_every_task_until_a_person_releases_it(self):
        self.attempt("T1", 402)
        for task in ("T1", "T2"):
            action, target, _, flags = self.gate("gpt", SOL, self.spent(), task=task)
            self.assertEqual((action, target), ("wait", None))
            self.assertIn("infistar_parked", flags)
        infistar.release(now=NOW + 1)
        self.assertEqual(self.gate("gpt", SOL, self.spent(), task="T3")[1], "infistar/gpt-6.2-sol:high")

    def test_429_5xx_and_network_hold_only_the_task_that_may_have_been_charged(self):
        for status in (429, 500, 503, "network", "truncated"):
            with self.subTest(status=status):
                task = f"held-{status}"
                self.attempt(task, status)
                action, target, _, flags = self.gate("gpt", SOL, self.spent(), task=task)
                self.assertEqual((action, target), ("wait", None))
                self.assertIn("infistar_task_hold", flags)
                self.assertIsNone(infistar.blocked("another"))
                infistar.release(task, now=NOW + 1)
                self.assertIsNone(infistar.blocked(task))

    def test_transcript_error_parks_even_without_a_latch(self):
        self.attempt("T1", answers=[{"errorStatus": 402, "stopReason": "error", "timestamp": NOW * 1000}])
        self.assertEqual(infistar.blocked("T2"), "infistar_parked")

    def test_held_cli_is_the_dispatch_decision(self):
        """What the guard runs before each request answers exactly what blocked() answers."""
        def held(*args):
            with redirect_stdout(io.StringIO()) as out:
                code = infistar.main(["held", *args, "--state", str(infistar.state_directory())])
            return code, out.getvalue().strip()

        self.assertEqual(held("--task", "T2"), (0, "clear"))
        self.attempt("T1", answers=[{"errorStatus": 429, "stopReason": "error", "timestamp": NOW * 1000}])
        self.assertEqual((held("--task", "T1"), held("--task", "T2")), ((1, "infistar_task_hold"), (0, "clear")))
        self.attempt("T3", answers=[{"errorStatus": 402, "stopReason": "error", "timestamp": NOW * 1000}])
        self.assertEqual((held("--task", "T2"), held()), ((1, "infistar_parked"), (1, "infistar_parked")))

    def test_a_request_nobody_finished_holds_its_task(self):
        directory = self.attempt("T1")
        marker = directory / "agent" / infistar.INFLIGHT
        marker.write_text(json.dumps({"pid": 2 ** 22 + 1, "ts": NOW}))
        self.assertEqual((infistar.blocked("T1"), infistar.blocked("T2")), ("infistar_task_hold", None))
        self.assertEqual([s for s, _ in infistar.failures(directory, in_flight=False)], ["unfinished"])
        marker.write_text(json.dumps({"pid": os.getpid(), "ts": NOW}))
        self.assertEqual(infistar.failures(directory, in_flight=False), [])
        self.assertEqual(infistar.blocked("T1"), "infistar_task_hold")

    def test_unreadable_latch_fails_closed(self):
        (self.attempt("T1") / "agent" / infistar.LATCH).write_text("{")
        self.assertEqual(infistar.blocked("T2"), "infistar_parked")
        infistar.release(now=time.time() + 1)
        self.assertIsNone(infistar.blocked("T2"))

    def test_error_rows_without_a_millisecond_time_can_still_be_released(self):
        self.attempt("T1", answers=[{"errorStatus": 402}])
        self.assertEqual(infistar.blocked("T2"), "infistar_parked")
        infistar.release(now=time.time() + 1)
        self.assertIsNone(infistar.blocked("T2"))


ONE = {"input": 11, "output": 3, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 14}


class UsageTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.spans = []
        provenance = dict(policy_commit="a" * 40, playbook_version="v9", model_roles_hash="b")
        self.ledger = self.home / "ledger.jsonl"
        self.enterContext(patch.dict(os.environ, {"ORCA_LEDGER": str(self.ledger)}))
        self.enterContext(patch.object(ledger, "_provenance", return_value=provenance))
        self.enterContext(patch.object(otel, "emit_span", lambda *a, **k: self.spans.append((a, k))))

    def settle(self, directory):
        infistar.settle(directory)
        infistar.settle(directory)             # repeating writes nothing new
        rows = self.ledger.read_text().splitlines() if self.ledger.exists() else []
        return [json.loads(line) for line in rows], self.spans

    def answer(self, directory, **message):
        path = directory / "agent/sessions/x/s.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        message = dict({"role": "assistant", "provider": "infistar", "model": "gpt-6.2-sol"}, **message)
        with open(path, "a") as handle:
            handle.write(json.dumps({"type": "message", "message": message}) + "\n")

    def served(self, directory, **models):
        with open(directory / "agent" / infistar.SERVED, "a") as handle:
            for ident, model in models.items():
                handle.write(json.dumps({"id": ident, "model": model}) + "\n")

    def test_reported_usage_reaches_ledger_and_span(self):
        directory = self.attempt("T1", answers=[{"usage": ONE, "responseId": "r1"}, {"usage": ONE, "responseId": "r2"}])
        self.served(directory, r1="gpt-6.2-sol", r2="gpt-6.2-sol")
        infistar.attach(directory, "ctx_1", "task_1")
        [row], [(args, kwargs)] = self.settle(directory)
        self.assertEqual((row["provider"], row["model_actual"], row["dispatch"], row["usage"]),
                         ("infistar", "gpt-6.2-sol", "ctx_1", "reported"))
        self.assertEqual((row["tokens"]["totalTokens"], row["requests"]), (28, 2))
        self.assertEqual(args[1]["gen_ai.provider.name"], "infistar")
        self.assertEqual(args[1]["gen_ai.usage.input_tokens"], 22)
        self.assertEqual(kwargs["profile"], "personal")

    def test_settling_again_counts_only_what_is_new(self):
        directory = self.attempt("T1")
        self.answer(directory, usage=ONE, responseId="r1")
        self.settle(directory)
        self.answer(directory, usage=ONE, responseId="r2")
        rows, spans = self.settle(directory)
        self.assertEqual([r["tokens"]["totalTokens"] for r in rows], [14, 14])
        self.assertEqual([a[1]["gen_ai.usage.input_tokens"] for a, _ in spans], [11, 11])
        shutil.copy(directory / "agent/sessions/x/s.jsonl", directory / "agent/sessions/x/resumed.jsonl")
        self.assertEqual(len(self.settle(directory)[0]), 2)

    def test_no_answer_means_no_model_claim(self):
        self.assertEqual(self.settle(self.attempt("T1")), ([], []))
        [row], [(args, _)] = self.settle(self.attempt("T2", 429))
        self.assertEqual((row["model_actual"], row["requests"], row["tokens"], row["flags"]),
                         ("unknown", 0, None, ["infistar_429"]))
        self.assertNotIn("gen_ai.response.model", args[1])

    def test_the_model_omp_fills_in_is_no_evidence(self):
        """Review r1 item 7: a successful answer whose wire carried no model. OMP 19.4.7 writes the requested model
        into message.model by itself; that is not evidence, so the row says unknown and keeps the usage."""
        directory = self.attempt("T1", answers=[{"usage": ONE, "responseId": "r1", "stopReason": "stop"}])
        [row], [(args, _)] = self.settle(directory)
        self.assertEqual((row["model_actual"], row["usage"], row["tokens"]["totalTokens"], row["requests"]),
                         ("unknown", "reported", 14, 1))
        self.assertNotIn("gen_ai.response.model", args[1])
        self.assertEqual(args[1]["gen_ai.usage.input_tokens"], 11)

    def test_the_recorded_model_is_the_one_that_answered(self):
        directory = self.attempt("T1")
        self.answer(directory, usage=ONE, responseId="r1", responseModel="gpt-6.2-sol-mini")
        self.answer(directory, usage=ONE, responseId="r2")
        self.served(directory, r2="other-model")
        self.answer(directory, responseId="r3", stopReason="error", errorStatus=500)
        rows, spans = self.settle(directory)
        self.assertEqual({r["model_actual"] for r in rows}, {"gpt-6.2-sol-mini", "other-model", "unknown"})
        self.assertTrue(all("infistar_model_mismatch" in r["flags"] for r in rows if r["model_actual"] != "unknown"))
        self.assertEqual(sum(r["requests"] for r in rows), 3)
        self.assertEqual({a[1].get("gen_ai.response.model") for a, _ in spans},
                         {"gpt-6.2-sol-mini", "other-model", None})

    def test_a_refusal_that_never_left_the_machine_is_not_a_request(self):
        directory = self.attempt("T1", answers=[{"usage": ONE, "responseId": "r1"}, {
            "stopReason": "error", "errorStatus": 422, "errorMessage": "422 infistar_latched: not replaying"}])
        self.assertEqual(infistar.usage_of(directory)[0], 1)

    def test_side_requests_are_counted(self):
        directory = self.attempt("T1", answers=[{"usage": ONE}])
        with open(directory / "agent/sessions/x/s.jsonl", "a") as handle:
            handle.write(json.dumps({"type": "model_usage", "id": "u1", "provider": "infistar", "usage": ONE}) + "\n")
        requests, totals = infistar.usage_of(directory)
        self.assertEqual((requests, totals["totalTokens"]), (2, 28))

    def test_missing_usage_is_unknown_and_never_blocks_later_runs(self):
        zeros = dict.fromkeys(("input", "output", "cacheRead", "cacheWrite", "totalTokens"), 0)
        directory = self.attempt("T1", answers=[{"usage": zeros, "responseId": "r1"}, {"responseId": "r2"}])
        [row], [(args, _)] = self.settle(directory)
        self.assertEqual((row["usage"], row["tokens"]), ("unknown", None))
        self.assertNotIn("gen_ai.usage.input_tokens", args[1])
        self.assertIsNone(infistar.blocked("T1"))
        reading = fresh(usage(devin=SPENT_DEVIN, codex=SPENT_CODEX))
        self.assertEqual(self.gate("gpt", SOL, reading)[1], "infistar/gpt-6.2-sol:high")


class IsolatedConfigTest(HomeCase):
    def test_rendered_directory_is_private_isolated_and_holds_no_secret(self):
        agent = self.attempt("T1") / "agent"
        self.assertEqual(stat.S_IMODE(agent.stat().st_mode), 0o700)
        self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in agent.iterdir() if p.is_file()))
        provider = json.loads((agent / "models.yml").read_text())["providers"]
        self.assertEqual(list(provider), ["infistar"])
        self.assertEqual(provider["infistar"]["baseUrl"], "https://infistar.ai/v1")
        self.assertEqual(provider["infistar"]["apiKey"], infistar.KEY_COMMAND)
        config = json.loads((agent / "config.yml").read_text())
        self.assertEqual(set(config["modelRoles"].values()), {"infistar/gpt-6.2-sol"})
        self.assertEqual((config["retry"]["modelFallback"], config["retry"]["fallbackChains"]), (False, {}))
        self.assertFalse((self.home / ".omp").exists())

    def test_proposal_files_are_what_an_empty_map_renders(self):
        yaml = __import__("yaml")
        folder = ROOT / "proposals/infistar/omp-agent"
        self.assertEqual(yaml.safe_load((folder / "models.yml").read_text()), infistar.models_config("x", {}))
        self.assertEqual(yaml.safe_load((folder / "config.yml").read_text()), infistar.omp_config("x", {}))

    def test_launch_command_has_no_secret_and_drops_overriding_variables(self):
        agent = self.home / "dir with space" / "agent"
        words = shlex.split(infistar.launch_command(agent, "infistar/gpt-6.2-sol:high", "/bin/omp"))
        self.assertIn(f"PI_CODING_AGENT_DIR={agent}", words)
        self.assertIn("OMP_PROFILE=", words)
        for name in ("PI_SMOL_MODEL", "PI_SLOW_MODEL", "PI_PLAN_MODEL"):
            self.assertIn(f"{name}=infistar/gpt-6.2-sol", words)
        self.assertIn("--no-extensions", words)
        self.assertNotIn("--api-key", words)
        self.assertNotIn("security", " ".join(words))

    def test_provider_url_is_not_configurable_by_environment(self):
        with patch.dict(os.environ, {"INFISTAR_BASE_URL": "http://evil.test", "OPENAI_BASE_URL": "http://evil.test"}):
            value = infistar.models_config("gpt-6.2-sol", infistar.load_map(RULES))
        self.assertEqual(value["providers"]["infistar"]["baseUrl"], "https://infistar.ai/v1")

    def test_overflow_selector_names_only_the_same_model(self):
        self.assertEqual(routing.model_key("infistar/gpt-6.2-sol:high", RULES), "gpt-6.2-sol")
        self.assertEqual(routing.family_of("infistar/claude-sonnet-5-5-20260929", RULES), "claude")
        self.assertIsNone(routing.model_key("infistar/gpt-6.2-sol-mini", RULES))


class InstalledOmpTest(HomeCase):
    """The installed OMP, the rendered directory and the launch command, against the loopback fake only."""

    def setUp(self):
        super().setUp()
        self.omp = shutil.which("omp")
        self.assertIsNotNone(self.omp, "omp is not installed")
        version = subprocess.run([self.omp, "--version"], capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL).stdout.strip()
        self.assertEqual(version, "omp/" + infistar.OMP_VERSION,
                         "re-verify the replay guard on this OMP, then update infistar.OMP_VERSION")

    def run_omp(self, status=200, tokens=True, again=False, task="T1", served=None, calls=(), files=None,
                extra_env=None, **fake_options):
        keyfile = self.home / "fake-key"
        keyfile.write_text(FAKE_KEY)
        work = self.home / "work"
        work.mkdir(exist_ok=True)
        directory = infistar.run_directory("real")
        scope = None if files is None else {"worktree": work, "files": files, "task": task, "dispatch": "d1",
                                            "checkpoint": self.home / ".conductor/checkpoints/d1.md"}
        with FakeTransport(status=status, usage=tokens, served=served, calls=calls, **fake_options) as fake:
            agent = infistar.render(directory, "gpt-6.2-sol", infistar.load_map(RULES), {"task": task},
                                    base_url=fake.base_url, key_command="!cat " + shlex.quote(str(keyfile)),
                                    **({} if scope is None else {"scope": scope}))
            command = shlex.split(infistar.launch_command(agent, "infistar/gpt-6.2-sol:high", self.omp))
            env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "TERM": "dumb",
                   "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
                   "NO_PROXY": "127.0.0.1,localhost", **(extra_env or {})}
            for _ in range(2 if again else 1):
                result = subprocess.run([*command, "-p", "--no-title", "--no-skills", "say ok"], cwd=work, env=env,
                                        capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
        written = [p for p in self.home.rglob("*") if p.is_file() and not p.is_symlink() and p != keyfile]
        self.assertEqual([str(p) for p in written if FAKE_KEY.encode() in p.read_bytes()], [])
        self.assertNotIn(FAKE_KEY, result.stdout + result.stderr)
        self.assertTrue(all(r["key_ok"] and r["model"] == "gpt-6.2-sol" for r in fake.posts()))
        self.bodies = fake.bodies
        return result, fake.posts(), directory

    def test_success_is_one_request_with_usage_and_no_latch(self):
        result, posts, directory = self.run_omp(served="gpt-6.2-sol-0101")
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)
        self.assertEqual(infistar.failures(directory), [])
        self.assertEqual(infistar.usage_of(directory)[1]["totalTokens"], 14)
        self.assertEqual(list(infistar._served(directory).values()), ["gpt-6.2-sol-0101"])
        self.assertFalse((directory / "agent" / infistar.INFLIGHT).exists())

    def test_success_without_usage_is_unknown(self):
        result, posts, directory = self.run_omp(tokens=False)
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)
        self.assertEqual(infistar.usage_of(directory), (1, "unknown"))

    def failure(self, status, recorded, expected="infistar_task_hold", **kw):
        result, posts, directory = self.run_omp(status=status, again=True, **kw)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(posts), 1, "a request that may have been charged was replayed")
        self.assertEqual(infistar.failures(directory)[0][0], recorded)
        self.assertEqual(infistar.blocked("T1"), expected)

    def test_402_is_sent_once_and_parks(self):
        self.failure(402, 402, "infistar_parked")

    def test_429_is_sent_once_and_holds_the_task(self):
        self.failure(429, 429)

    def test_500_is_sent_once_and_holds_the_task(self):
        self.failure(500, 500)

    def test_dropped_connection_is_not_replayed(self):
        self.failure("drop", "network")

    def test_cut_stream_is_not_replayed(self):
        self.failure("cut", "truncated")

    # Each of these repeats the key back in the error (400/401/403/409), or made OMP send the prompt again.
    def test_400_leaks_no_key(self):
        self.failure(400, 400)

    def test_401_leaks_no_key(self):
        self.failure(401, 401)

    def test_403_leaks_no_key(self):
        self.failure(403, 403)

    def test_409_leaks_no_key(self):
        self.failure(409, 409)

    def test_408_is_sent_once(self):
        self.failure(408, 408)

    def test_slow_headers_are_sent_once(self):
        wait = dict.fromkeys(("PI_STREAM_FIRST_EVENT_TIMEOUT_MS", "PI_OPENAI_STREAM_FIRST_EVENT_TIMEOUT_MS"), "2000")
        self.failure("slow", "aborted", extra_env=wait)

    def test_an_error_inside_the_stream_is_sent_once(self):
        self.failure("sse_error", 503)

    def test_end_markers_inside_the_text_do_not_finish_a_cut_stream(self):
        self.failure("cut_marker", "truncated")

    def test_an_empty_answer_is_not_asked_again(self):
        self.failure("empty", "empty")

    def other_attempt(self, task, status, name="other"):
        directory = infistar.run_directory(name)
        infistar.render(directory, "gpt-6.2-sol", infistar.load_map(RULES), {"task": task})
        (directory / "agent" / infistar.LATCH).write_text(json.dumps({"status": status, "ts": time.time()}))

    def test_another_attempts_402_stops_a_prepared_attempt_before_it_sends(self):
        self.other_attempt("A", 402)
        result, posts, _ = self.run_omp()
        self.assertEqual((result.returncode != 0, posts), (True, []), result.stderr)

    def transcript_only(self, task, status, name="other"):
        """Another attempt whose guard never loaded: its failure exists only as an OMP transcript row."""
        directory = infistar.run_directory(name)
        infistar.render(directory, "gpt-6.2-sol", infistar.load_map(RULES), {"task": task})
        sessions = directory / "agent" / "sessions" / "x"
        sessions.mkdir(parents=True)
        row = {"type": "message", "message": {"role": "assistant", "provider": "infistar", "model": "gpt-6.2-sol",
                                              "errorStatus": status, "stopReason": "error",
                                              "timestamp": int(time.time() * 1000)}}
        (sessions / "s.jsonl").write_text(json.dumps(row) + "\n")

    def test_a_park_known_only_from_a_transcript_stops_the_guard_too(self):
        """Review r1 item 3: the guard and the dispatch read one park state, latch or no latch."""
        self.transcript_only("A", 402)
        self.assertEqual(infistar.blocked("T1"), "infistar_parked")
        result, posts, _ = self.run_omp()
        self.assertEqual((result.returncode != 0, posts), (True, []), result.stderr)

    def test_a_hold_known_only_from_a_transcript_stops_that_task_only(self):
        self.transcript_only("T1", 429)
        self.assertEqual((infistar.blocked("T1"), infistar.blocked("T2")), ("infistar_task_hold", None))
        result, posts, _ = self.run_omp()
        self.assertEqual((result.returncode != 0, posts), (True, []), result.stderr)
        shutil.rmtree(infistar.run_directory("real"))
        result, posts, _ = self.run_omp(task="T2")
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)

    def test_a_key_streamed_back_in_pieces_never_reaches_omp(self):
        """Review r1 item 1: the gateway spells the key over three chunks of the answer text. run_omp fails if the
        joined answer, a transcript or a log holds the key."""
        result, posts, directory = self.run_omp(split=True)
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)
        self.assertIn("echo [redacted] end", result.stdout)
        self.assertEqual(infistar.failures(directory), [])

    def test_a_key_streamed_back_in_tool_arguments_is_redacted_before_the_tool_runs(self):
        work = self.home / "work"
        work.mkdir()
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        calls = [("write", {"path": "src.py", "content": "token = '%s'\n" % FAKE_KEY})]
        result, posts, _ = self.run_omp(calls=calls, files=["src.py"], split=True)
        self.assertEqual((result.returncode, len(posts)), (0, 2), result.stderr)
        self.assertEqual((work / "src.py").read_text(), "token = '[redacted]'\n")

    def test_a_key_spelt_in_json_escapes_inside_tool_arguments_never_reaches_the_tool(self):
        """Review r2 item 1: OMP decodes the arguments, so a key written as \\uXXXX escapes is the key once decoded.
        The guard filters the decoded values; run_omp fails if the file, a transcript or a log holds the key."""
        for split in (False, True):
            with self.subTest(split=split):
                shutil.rmtree(self.home / "work", ignore_errors=True)
                shutil.rmtree(infistar.run_directory("real"), ignore_errors=True)
                work = self.home / "work"
                work.mkdir()
                subprocess.run(["git", "init", "-q", str(work)], check=True)
                calls = [("write", {"path": "src.py", "content": "token = '%s'\n" % FAKE_KEY})]
                result, posts, directory = self.run_omp(calls=calls, files=["src.py"], escaped=True, split=split)
                self.assertEqual((result.returncode, len(posts)), (0, 2), result.stderr)
                self.assertEqual((work / "src.py").read_text(), "token = '[redacted]'\n")
                self.assertEqual(infistar.failures(directory), [])

    def test_tool_arguments_that_cannot_be_decoded_are_refused_before_the_tool_runs(self):
        """Arguments that are not JSON but hold an escape cannot be checked the way OMP would read them: the stream
        fails, nothing is written and the attempt is not asked again."""
        work = self.home / "work"
        work.mkdir()
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        raw = '{"path": "src.py", "content": "\\u0066ake' + FAKE_KEY[4:]
        result, posts, directory = self.run_omp(calls=[("write", raw)], files=["src.py"], again=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(posts), 1)
        self.assertEqual(infistar.failures(directory)[0][0], "unchecked_arguments")
        self.assertEqual(sorted(p.name for p in work.iterdir()), [".git"])

    def test_an_answer_without_a_wire_model_settles_as_unknown(self):
        """Review r1 item 7, end to end: OMP fills message.model from the request; only the wire is evidence."""
        result, posts, directory = self.run_omp(wire_model=False)
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)
        self.assertEqual(infistar._served(directory), {})
        spans = []
        with patch.dict(os.environ, {"ORCA_LEDGER": str(self.home / "ledger.jsonl")}), \
                patch.object(ledger, "_provenance", return_value={}), \
                patch.object(otel, "emit_span", lambda *a, **k: spans.append(a[1])):
            [row] = infistar.settle(directory)
        self.assertEqual((row["model_actual"], row["requests"], row["tokens"]["totalTokens"]), ("unknown", 1, 14))
        self.assertNotIn("gen_ai.response.model", spans[0])

    def test_a_task_hold_stops_a_prepared_attempt_of_that_task_only(self):
        self.other_attempt("T1", 429)
        result, posts, _ = self.run_omp()
        self.assertEqual((result.returncode != 0, posts), (True, []), result.stderr)
        shutil.rmtree(infistar.run_directory("real"))
        result, posts, _ = self.run_omp(task="T2")
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)

    def tool_results(self):
        return [str(m["content"]) for m in self.bodies[-1]["messages"] if m["role"] == "tool"]

    def test_writes_stay_inside_the_scope_and_the_checkpoint(self):
        work = self.home / "work"
        work.mkdir()
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        checkpoint = self.home / ".conductor/checkpoints/d1.md"
        calls = [("write", {"path": "other.py", "content": "x"}),
                 ("bash", {"command": "echo x > shell.py"}),
                 ("bash", {"command": "echo x > ../escape.txt"}),
                 ("eval", {"language": "py", "code": "open('eval.py', 'w')"}),
                 ("bash", {"command": "bin/infistar-check release"}),
                 ("write", {"path": "src.py", "content": "y = 1\n"}),
                 ("edit", {"path": "src.py", "old_string": "1", "new_string": "2"}),
                 ("write", {"path": str(checkpoint), "content": "step 1\n"})]
        result, posts, _ = self.run_omp(calls=calls, files=["src.py"])
        self.assertEqual((result.returncode, len(posts)), (0, len(calls) + 1), result.stderr)
        self.assertEqual(sorted(p.name for p in work.iterdir()), [".git", "src.py"], self.tool_results())
        self.assertEqual((work / "src.py").read_text(), "y = 2\n")
        self.assertEqual(checkpoint.read_text(), "step 1\n")
        self.assertFalse((self.home / "escape.txt").exists())
        offered = {t["function"]["name"] for t in self.bodies[0]["tools"]}
        self.assertEqual(offered, set(infistar.TOOLS.split(",")))

    def test_a_linked_checkpoint_is_not_written_through(self):
        checkpoint = self.home / ".conductor/checkpoints/d1.md"
        victim = self.home / "victim"
        for kind, plant in (("hard link", os.link), ("symlink", os.symlink)):
            with self.subTest(kind):
                shutil.rmtree(infistar.run_directory("real"), ignore_errors=True)
                checkpoint.parent.mkdir(parents=True, exist_ok=True)
                checkpoint.unlink(missing_ok=True)
                victim.write_text("keep\n")
                plant(victim, checkpoint)
                calls = [("write", {"path": str(checkpoint), "content": "gone\n"}),
                         ("edit", {"path": str(checkpoint), "old_string": "keep", "new_string": "gone"}),
                         ("bash", {"command": "echo gone >> '%s'" % checkpoint})]
                result, posts, _ = self.run_omp(calls=calls, files=["src.py"])
                self.assertEqual((result.returncode, len(posts)), (0, len(calls) + 1), result.stderr)
                self.assertEqual(victim.read_text(), "keep\n", self.tool_results())

    def test_a_read_only_task_writes_only_its_checkpoint(self):
        checkpoint = self.home / ".conductor/checkpoints/d1.md"
        calls = [("write", {"path": "src.py", "content": "x"}), ("write", {"path": str(checkpoint), "content": "c"})]
        result, _, _ = self.run_omp(calls=calls, files=[])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((list((self.home / "work").iterdir()), checkpoint.read_text()), ([], "c"))


if __name__ == "__main__":
    unittest.main()
