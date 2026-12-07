import json
import os
import stat
import tempfile
import unittest

from conductor_orca import quota
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, clone, pools, usage

SONNET = "anthropic/claude-sonnet-5-5:high"
SOL = "openai-codex/gpt-6.2-sol:high"


LAST = {}


def decide(current=SONNET, family="claude", role="implement", task="T1", p=None, state=None, now=NOW, **kw):
    """quota.decide returns (decision, state, events, detail); keep the detail aside so tests read like the contract."""
    decision, state, events, LAST["detail"] = quota.decide(
        role, family, current, task, p if p is not None else pools(), state, RULES, now, **kw)
    return decision, state, events


def spent(state, pool, fraction):
    """State whose day for `pool` started `fraction` higher than now (so used_today == fraction)."""
    state = clone(state)
    state["pools"][pool]["day_start_left"] += fraction
    return state


class ParseUsageTest(unittest.TestCase):
    def test_reads_every_bucket_per_pool_and_ignores_xai(self):
        p = pools()
        self.assertEqual(set(p), {"anthropic", "anthropic-fable", "openai-codex", "devin", "minimax-code"})
        self.assertAlmostEqual(p["anthropic"]["left"], 0.97)
        self.assertAlmostEqual(p["anthropic"]["window_5h_used"], 0.17)
        self.assertAlmostEqual(p["anthropic-fable"]["left"], 1.0)
        self.assertAlmostEqual(p["anthropic-fable"]["window_5h_used"], 0.17)  # 5h window is shared with anthropic
        self.assertAlmostEqual(p["minimax-code"]["left"], 0.44)
        self.assertAlmostEqual(p["minimax-code"]["window_5h_used"], 0.0)
        self.assertIsNone(p["devin"]["window_5h_used"])
        self.assertAlmostEqual(p["anthropic"]["reset_at"], NOW + 6.5 * DAY)

    def test_codex_and_devin_are_read_per_account_in_owner_order(self):
        p = pools(codex=(("hoangtam.le@x.test", 0.2, 3 * DAY), ("hoainho.work@x.test", 0.6, 4 * DAY)))
        self.assertEqual([a["label"] for a in p["openai-codex"]["accounts"]], ["A", "B"])
        self.assertEqual([a["left"] for a in p["openai-codex"]["accounts"]], [0.6, 0.2])
        self.assertAlmostEqual(p["openai-codex"]["left"], 0.4)  # pool fraction = mean of accounts
        self.assertEqual(len(p["devin"]["accounts"]), 2)
        self.assertAlmostEqual(p["devin"]["left"], 0.99)

    def test_account_emails_never_reach_the_parsed_pools(self):
        self.assertNotIn("@", json.dumps(pools()))


class ThresholdMathTest(unittest.TestCase):
    def test_days_to_reset_rounds_up_and_never_drops_below_one(self):
        self.assertEqual(quota.days_to_reset(NOW + 6.5 * DAY, NOW), 7)
        self.assertEqual(quota.days_to_reset(NOW + 6.5 * DAY, NOW, virtual_day=2), 5)
        self.assertEqual(quota.days_to_reset(NOW + 2 * HOUR, NOW, virtual_day=3), 1)
        self.assertEqual(quota.days_to_reset(NOW - HOUR, NOW), 1)

    def test_daily_budget_is_left_minus_reserve_over_days_to_reset(self):
        self.assertAlmostEqual(quota.daily_budget(0.97, NOW + 6.5 * DAY, NOW, 0.15), (0.97 - 0.15) / 7)
        self.assertAlmostEqual(quota.daily_budget(0.97, NOW + 6.5 * DAY, NOW, 0.15, virtual_day=1), (0.97 - 0.15) / 6)
        self.assertAlmostEqual(quota.daily_budget(0.90, NOW + 5 * DAY, NOW, 0.15), 0.15)  # owner's example: 15%/day
        self.assertEqual(quota.daily_budget(0.10, NOW + 5 * DAY, NOW, 0.15), 0.0)
        self.assertAlmostEqual(quota.daily_budget(0.10, NOW + 5 * DAY, NOW, 0.0), 0.02)

    def test_used_today_is_tracked_from_the_day_start_snapshot(self):
        _, state, _ = decide()
        self.assertEqual(state["pools"]["anthropic"]["day_start_left"], 0.97)
        decision, state, _ = decide(p=pools(anthropic=(0.90, 0.2, 6.5 * DAY)), state=state)
        self.assertAlmostEqual(decision["pools"]["anthropic"]["used_today"], 0.07, places=6)
        self.assertAlmostEqual(decision["pools"]["anthropic"]["daily_budget"], round(0.82 / 7, 4))

    def test_multi_account_budget_is_mean_of_account_budgets(self):
        _, state, _ = decide(current=SOL, family="gpt")
        expected = ((0.8 - 0.15) / 4 + (0.8 - 0.15) / 4) / 2
        self.assertAlmostEqual(state["pools"]["openai-codex"]["daily_budget"], expected)

    def test_a_new_calendar_day_resets_virtual_day_and_snapshots(self):
        _, state, _ = decide()
        state["virtual_day"] = 3
        _, state, _ = decide(p=pools(anthropic=(0.80, 0.2, 5.5 * DAY)), state=state, now=NOW + DAY)
        self.assertEqual(state["virtual_day"], 0)
        self.assertEqual(state["pools"]["anthropic"]["day_start_left"], 0.80)

    def test_a_weekly_reset_resnapshots_that_pool(self):
        _, state, _ = decide()
        _, state, _ = decide(p=pools(anthropic=(1.0, 0.0, 7 * DAY + HOUR)), state=state, now=NOW + HOUR)
        self.assertEqual(state["pools"]["anthropic"]["day_start_left"], 1.0)


class TriggerTest(unittest.TestCase):
    def test_contract_shape(self):
        d, _, _ = decide()
        self.assertEqual(set(d), {"schema", "action", "role", "family", "current", "target", "reason", "virtual_day",
                                  "pools", "notify_nho", "ts"})
        self.assertEqual((d["schema"], d["action"], d["reason"], d["target"]), (1, "continue", "none", None))
        for row in d["pools"].values():
            self.assertEqual(set(row), {"left", "reset_at", "daily_budget", "used_today"})
            self.assertTrue(row["reset_at"].endswith("Z"))

    def test_window_5h_at_85_percent_hands_off_to_devin_same_model(self):
        d, _, _ = decide(p=pools(anthropic=(0.9, 0.85, 6 * DAY)))
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "window_5h", "devin/claude-sonnet-5-5:high"))
        d, _, _ = decide(p=pools(anthropic=(0.9, 0.84, 6 * DAY)))
        self.assertEqual(d["action"], "continue")

    def test_minimax_5h_window_is_a_trigger_too(self):
        d, _, _ = decide(current="minimax-code/MiniMax-M4:high", family="minimax", role="chore",
                         p=pools(minimax=(0.5, 0.9, 5 * DAY)))
        self.assertEqual((d["action"], d["reason"]), ("handoff", "window_5h"))
        self.assertEqual(d["target"], "devin/claude-haiku-5-5:high")  # chore chain end; never Codex

    def test_daily_threshold_hands_off(self):
        _, state, _ = decide()
        budget = state["pools"]["anthropic"]["daily_budget"]
        d, _, _ = decide(state=spent(state, "anthropic", budget))
        self.assertEqual((d["action"], d["reason"]), ("handoff", "daily_threshold"))
        d, _, _ = decide(state=spent(state, "anthropic", budget - 0.01))
        self.assertEqual(d["action"], "continue")

    def test_weekly_reserve_under_15_percent_hands_off(self):
        d, _, _ = decide(current=SOL, family="gpt",
                         p=pools(codex=(("hoainho.work@x", 0.1, 3 * DAY), ("hoangtam.le@x", 0.12, 3 * DAY))))
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "weekly_reserve", "devin/gpt-6-2-sol:high"))

    def test_codex_uses_account_b_when_a_is_spent(self):
        d, _, _ = decide(current=SOL, family="gpt",
                         p=pools(codex=(("hoainho.work@x", 0.0, 3 * DAY), ("hoangtam.le@x", 0.9, 3 * DAY))))
        self.assertEqual(d["action"], "continue")
        detail = LAST["detail"]
        self.assertEqual(detail["account"], "B")

    def test_rate_limit_429_hands_off(self):
        d, _, _ = decide(rate_limited=True)
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "rate_limit_429", "devin/claude-sonnet-5-5:high"))

    def test_fable_uses_its_own_weekly_bucket(self):
        fable = "anthropic/claude-fable-5-2:high"
        d, _, _ = decide(current=fable, role="plan", p=pools(fable=(0.1, 6 * DAY)))
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "weekly_reserve", "devin/claude-fable-5-2:high"))
        d, _, _ = decide(current=fable, role="plan", p=pools(anthropic=(0.1, 0.2, 6 * DAY), fable=(0.9, 6 * DAY)))
        self.assertEqual(d["action"], "continue")

    def test_devin_spelling_keeps_the_thinking_level(self):
        d, _, _ = decide(current="openai-codex/gpt-6.2-sol:xhigh", family="gpt", rate_limited=True)
        self.assertEqual(d["target"], "devin/gpt-6-2-sol:xhigh")

    def test_returns_to_native_only_at_a_task_boundary(self):
        d, state, _ = decide(rate_limited=True)
        self.assertEqual(d["action"], "handoff")
        devin = d["target"]
        d, state, _ = decide(current=devin, state=state)  # same task, native healthy again
        self.assertEqual((d["action"], d["target"]), ("continue", None))
        d, state, _ = decide(current=devin, task="T2", state=state)
        self.assertEqual((d["action"], d["target"], d["reason"]), ("continue", SONNET, "none"))

    def test_mid_task_devin_trouble_hands_back_to_native(self):
        d, state, _ = decide(rate_limited=True)
        d, _, _ = decide(current=d["target"], state=state, rate_limited=True)
        self.assertEqual((d["action"], d["target"], d["reason"]), ("handoff", SONNET, "rate_limit_429"))

    def test_handoff_never_changes_family(self):
        d, _, _ = decide(current=SOL, family="gpt",
                         p=pools(codex=(("a@x", 0.0, 3 * DAY),), devin=(("d@x", 0.05, 3 * DAY),)))
        self.assertEqual(d["action"], "wait")
        self.assertIsNone(d["target"])

    def test_context_over_devin_limit_stays_native_and_is_flagged(self):
        _, state, _ = decide()
        state = spent(state, "anthropic", 0.5)
        d, _, _ = decide(state=state, context_tokens=300000)
        self.assertEqual((d["action"], d["reason"], d["target"]), ("continue", "daily_threshold", None))
        self.assertIn("context_over_devin_limit", LAST["detail"]["flags"])
        d, _, _ = decide(p=pools(anthropic=(0.9, 0.9, 6 * DAY)), context_tokens=300000)
        self.assertEqual((d["action"], d["reason"]), ("wait", "window_5h"))
        self.assertIn("context_over_devin_limit", LAST["detail"]["flags"])


class DevinSweepTest(unittest.TestCase):
    def test_last_36_hours_with_over_30_percent_makes_devin_primary_for_new_tasks(self):
        p = pools(devin=(("a@x", 0.5, 30 * HOUR), ("b@x", 0.5, 30 * HOUR)))
        d, _, _ = decide(p=p)
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "devin_sweep", "devin/claude-sonnet-5-5:high"))

    def test_outside_window_or_too_little_left_keeps_native(self):
        for devin in ((("a@x", 0.5, 37 * HOUR),), (("a@x", 0.3, 30 * HOUR),)):
            with self.subTest(devin=devin):
                d, _, _ = decide(p=pools(devin=devin))
                self.assertEqual((d["action"], d["reason"]), ("continue", "none"))

    def test_sweep_never_moves_a_task_already_running_natively(self):
        _, state, _ = decide()
        d, _, _ = decide(state=state, p=pools(devin=(("a@x", 0.5, 30 * HOUR),)))
        self.assertEqual(d["action"], "continue")

    def test_sweep_does_not_apply_to_chore(self):
        d, _, _ = decide(current="minimax-code/MiniMax-M4:high", family="minimax", role="chore",
                         p=pools(devin=(("a@x", 0.9, 30 * HOUR),)))
        self.assertEqual(d["action"], "continue")


class RotationTest(unittest.TestCase):
    def all_spent(self, state):
        for name in RULES["pacing"]["rotation_pools"]:
            state = spent(state, name, state["pools"][name]["daily_budget"] + 0.001)
        return state

    def test_rotates_when_every_pool_hit_its_daily_threshold(self):
        _, state, _ = decide()
        sent = []
        d, state, events = decide(state=self.all_spent(state))
        self.assertEqual((d["action"], d["reason"], d["virtual_day"], d["notify_nho"]), ("rotate_day", "virtual_day", 1, True))
        self.assertEqual(d["target"], None)  # native has a fresh budget again: stay
        self.assertEqual(state["pools"]["anthropic"]["daily_budget"], quota.daily_budget(
            0.97 - 0.0, NOW + 6.5 * DAY, NOW, 0.15, virtual_day=1))
        self.assertEqual([e["subject"] for e in events], ["Xoay ngày ảo 1"])

    def test_no_rotation_while_one_pool_still_has_budget(self):
        _, state, _ = decide()
        state = spent(state, "anthropic", 1.0)
        state = spent(state, "devin", 1.0)
        d, _, events = decide(state=state)
        self.assertEqual((d["action"], d["reason"], d["virtual_day"]), ("wait", "daily_threshold", 0))
        self.assertEqual(events, [])

    def test_rotation_sequence_until_exhaustion(self):
        """Spend each pool's whole daily budget, again and again; rotate until weekly quota is gone."""
        left = {"anthropic": 0.6, "openai-codex": 0.6, "devin": 0.6}

        def current_pools():
            return pools(anthropic=(left["anthropic"], 0.1, 3.5 * DAY),
                         codex=(("a@x", left["openai-codex"], 3.5 * DAY),),
                         devin=(("d@x", left["devin"], 3.5 * DAY),))

        _, state, _ = decide(p=current_pools())
        actions, days, subjects = [], [], []
        for _ in range(40):
            for name in left:
                left[name] = max(0.0, round(left[name] - state["pools"][name]["daily_budget"] - 0.001, 6))
            d, state, events = decide(p=current_pools(), state=state)
            actions.append(d["action"])
            days.append(d["virtual_day"])
            subjects.extend(e["subject"] for e in events)
            if d["action"] == "exhausted":
                break
        rotations = [n for a, n in zip(actions, days) if a == "rotate_day"]
        self.assertGreaterEqual(len(rotations), 3)
        self.assertEqual(rotations, sorted(rotations))
        self.assertEqual(rotations[:3], [1, 2, 3])
        self.assertTrue(state["exhaustion_mode"])
        self.assertEqual(actions[-1], "exhausted")
        self.assertEqual(d["reason"], "all_exhausted")
        self.assertIn("Chế độ cạn quota", subjects)
        self.assertEqual(subjects.count("Hết quota tuần"), 1)
        self.assertEqual(sum(s.startswith("Xoay ngày ảo") for s in subjects), len(rotations))

    def test_exhaustion_mode_drops_reserve_and_waives_independence(self):
        p = pools(anthropic=(0.1, 0.1, 3 * DAY), codex=(("a@x", 0.12, 3 * DAY),), devin=(("d@x", 0.14, 3 * DAY),))
        d, state, events = decide(p=p)
        self.assertTrue(state["exhaustion_mode"])
        self.assertEqual((d["action"], d["reason"]), ("continue", "none"))
        self.assertTrue(d["notify_nho"])
        self.assertAlmostEqual(state["pools"]["anthropic"]["daily_budget"], 0.1 / 3)
        detail = LAST["detail"]
        self.assertEqual(detail["reserve"], 0.0)
        self.assertEqual(detail["ledger_flags"], ["independence_waived_quota"])
        self.assertTrue(detail["tests_required"])
        self.assertEqual([e["subject"] for e in events], ["Chế độ cạn quota"])

    def test_exhaustion_mode_needs_all_three_pools_low(self):
        p = pools(anthropic=(0.1, 0.1, 3 * DAY), codex=(("a@x", 0.12, 3 * DAY),), devin=(("d@x", 0.5, 3 * DAY),))
        d, state, _ = decide(p=p)
        self.assertFalse(state["exhaustion_mode"])
        self.assertEqual((d["action"], d["reason"]), ("handoff", "weekly_reserve"))


class NotifyTest(unittest.TestCase):
    def test_rotation_message_payload(self):
        _, state, _ = decide()
        state["virtual_day"] = 2
        subject, body = quota.rotation_message(state, pools(), NOW)
        self.assertEqual(subject, "Xoay ngày ảo 2")
        self.assertIn("Ngày ảo thứ 2", body)
        for name in ("anthropic", "openai-codex", "devin", "minimax-code"):
            self.assertIn(name, body)
        self.assertIn("97%", body)
        self.assertIn("Reset", body)
        self.assertIn("2026-12-13T16:31Z", body)  # anthropic weekly reset (NOW + 6.5 days)
        self.assertIn("Dự báo cạn", body)

    def test_send_status_command_uses_a_body_file_and_bot_nho(self):
        calls = []

        def runner(cmd, **kw):
            calls.append(cmd)
            with open(cmd[cmd.index("--body-file") + 1]) as f:
                calls.append(f.read())

            class R:
                returncode = 0
                stdout = stderr = ""
            return R()

        self.assertTrue(quota.send_status("Xoay ngày ảo 1", "nội dung", runner=runner))
        cmd, body = calls
        self.assertEqual(os.path.basename(cmd[0]), "orca")
        self.assertEqual(cmd[1:8], ["orchestration", "send", "--to", "bot:Nho", "--type", "status", "--subject"])
        self.assertEqual(cmd[8], "Xoay ngày ảo 1")
        self.assertEqual(body, "nội dung")
        self.assertFalse(os.path.exists(cmd[cmd.index("--body-file") + 1]))


class RunGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "conductor", "quota-pacing.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_gate(self, raw, **kw):
        sent = []
        d = quota.run_gate("implement", "claude", SONNET, "T1", usage=raw, rules=RULES, state_path=self.path,
                           now=kw.pop("now", NOW), sender=lambda s, b: sent.append((s, b)) or True, **kw)
        return d, sent

    def test_state_is_written_atomically_private_and_reloaded(self):
        self.run_gate(usage())
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        names = os.listdir(os.path.dirname(self.path))
        self.assertIn("quota-pacing.json", names)
        self.assertEqual([n for n in names if n.endswith(".tmp")], [])
        with open(self.path) as f:
            state = json.load(f)
        self.assertEqual(state["schema"], 1)
        self.assertEqual(state["tasks"]["T1"]["pool"], "anthropic")

    def test_rotation_sends_one_status_through_the_injected_sender(self):
        self.run_gate(usage())
        with open(self.path) as f:
            state = json.load(f)
        for name in RULES["pacing"]["rotation_pools"]:
            state["pools"][name]["day_start_left"] += state["pools"][name]["daily_budget"] + 0.01
        with open(self.path, "w") as f:
            json.dump(state, f)
        d, sent = self.run_gate(usage())
        self.assertEqual(d["action"], "rotate_day")
        self.assertEqual([s for s, _ in sent], ["Xoay ngày ảo 1"])

    def test_dry_run_writes_and_sends_nothing(self):
        d, sent = self.run_gate(usage(anthropic=(0.9, 0.9, 6 * DAY)), dry_run=True)
        self.assertEqual(d["action"], "handoff")
        self.assertFalse(os.path.exists(os.path.dirname(self.path)))
        self.assertEqual(sent, [])

    def test_corrupt_state_is_replaced_not_trusted(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            f.write("{not json")
        d, _ = self.run_gate(usage())
        self.assertEqual(d["action"], "continue")
        with open(self.path) as f:
            self.assertEqual(json.load(f)["schema"], 1)


if __name__ == "__main__":
    unittest.main()
