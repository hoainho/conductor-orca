import json
import os
import stat
import tempfile
import unittest

from conductor_orca import quota, route_decision
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, clone, fixture_gate, pools, usage

SONNET = "anthropic/claude-sonnet-5-6:high"
SOL = "openai-codex/gpt-6.2-sol:high"
ASTRA63 = "openai-codex/gpt-6.3-astra:high"


LAST = {}


def decide(current=SONNET, family="claude", role="implement", task="T1", p=None, state=None, now=NOW, **kw):
    """quota.decide returns (decision, state, events, detail); keep the detail aside so tests read like the contract."""
    decision, state, events, LAST["detail"] = quota.decide(
        role, family, current, task, p if p is not None else pools(), state, RULES, now, **kw)
    return decision, state, events


def five(left, reset=4 * DAY):
    """All five rotation pools (Anthropic, Fable, Codex, MiniMax, Devin) at the same weekly `left`."""
    return pools(anthropic=(left, 0.1, reset), fable=(left, reset), codex=(("hoainho.work@x", left, reset),),
                 devin=(("d@x", left, reset),), minimax=(left, 0.1, reset))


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
        first, state, _ = decide()
        self.assertEqual(first["pools"]["anthropic"]["used_today"], 0.0)
        decision, state, _ = decide(p=pools(anthropic=(0.90, 0.2, 6.5 * DAY)), state=state)
        self.assertAlmostEqual(decision["pools"]["anthropic"]["used_today"], 0.07, places=6)
        self.assertAlmostEqual(decision["pools"]["anthropic"]["daily_budget"], round(0.82 / 7, 4))

    def test_multi_account_budget_is_mean_of_account_budgets(self):
        d, _, _ = decide(current=SOL, family="gpt")
        expected = ((0.8 - 0.15) / 4 + (0.8 - 0.15) / 4) / 2
        self.assertAlmostEqual(d["pools"]["openai-codex"]["daily_budget"], round(expected, 4))

    def test_a_new_calendar_day_resets_virtual_day_and_snapshots(self):
        _, state, _ = decide(p=five(0.8))
        d, state, _ = decide(p=five(0.6), state=state)
        self.assertEqual(d["virtual_day"], 1)                     # a real rotation first
        d, state, _ = decide(p=five(0.5), state=state, now=NOW + DAY)   # same reset, one day closer
        self.assertEqual(d["virtual_day"], 0)
        self.assertEqual(d["pools"]["anthropic"]["used_today"], 0.0)
        self.assertAlmostEqual(d["pools"]["anthropic"]["daily_budget"], round(0.35 / 3, 4))

    def test_a_weekly_reset_resnapshots_that_pool(self):
        _, state, _ = decide()
        d, state, _ = decide(p=pools(anthropic=(1.0, 0.0, 7 * DAY)), state=state, now=NOW + HOUR)
        self.assertEqual(d["pools"]["anthropic"]["used_today"], 0.0)
        self.assertAlmostEqual(d["pools"]["anthropic"]["daily_budget"], round(0.85 / 7, 4))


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
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "window_5h", "devin/claude-sonnet-5-6:high"))
        d, _, _ = decide(p=pools(anthropic=(0.9, 0.84, 6 * DAY)))
        self.assertEqual(d["action"], "continue")

    def test_minimax_5h_window_is_a_trigger_too(self):
        d, _, _ = decide(current="minimax-code/MiniMax-M4:high", family="minimax", role="chore",
                         p=pools(minimax=(0.5, 0.9, 5 * DAY)))
        self.assertEqual((d["action"], d["reason"]), ("handoff", "window_5h"))
        self.assertEqual(d["target"], "devin/claude-haiku-5-5:high")  # chore chain end; never Codex

    def test_daily_threshold_hands_off(self):
        first, state, _ = decide()
        budget = first["pools"]["anthropic"]["daily_budget"]           # 0.82 / 7
        d, _, _ = decide(p=pools(anthropic=(0.97 - budget - 0.001, 0.17, 6.5 * DAY)), state=state)
        self.assertEqual((d["action"], d["reason"]), ("handoff", "daily_threshold"))
        d, _, _ = decide(p=pools(anthropic=(0.97 - budget + 0.01, 0.17, 6.5 * DAY)), state=state)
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

    def test_native_plan_uses_only_a_verified_floor_above_zero_and_below_reserve(self):
        # Inject the already verified grant at the pure boundary. The current owner policy does not issue plan grants.
        grant = {"openai-codex": {"floor": .05, "while_exhausted": "anthropic",
                                 "owner_item": 201, "owner_event": "fixture"}}
        for left, grants, rate_limited, expected in ((.08, None, False, "wait"),
                                                     (.08, grant, False, "continue"),
                                                     (.05, grant, False, "wait"),
                                                     (.32, grant, True, "wait")):
            with self.subTest(left=left, grant=bool(grants), rate_limited=rate_limited):
                reading = pools(anthropic=(0, .1, 4 * DAY),
                                codex=(("hoainho.work@x.test", 0, 3 * DAY), ("hoangtam.le@x.test", left, 3 * DAY)),
                                devin=(("one@x.test", 0, 5 * DAY),))
                reading["openai-codex"]["accounts"][1]["window_5h_used"] = .1
                d, _, _ = decide(current=ASTRA63, family="gpt", role="plan", p=reading,
                                 grants=grants, rate_limited=rate_limited)
                self.assertEqual((d["action"], d["target"]), (expected, None), d)
                if expected == "continue":
                    self.assertEqual(d["reserve_override"], "201/fixture")
                elif rate_limited:
                    self.assertEqual(d["reason"], "rate_limit_429")

    def test_astra63_quota_is_answered_only_for_its_roles(self):
        # The exact #297 lane (role implement) has its own check and no Devin target.
        self.assertEqual(tuple(RULES["models"]["gpt-6.3-astra"]["roles"]), route_decision.ASTRA_ROLES)
        for effort in ("high", "xhigh", "max"):
            current = "openai-codex/gpt-6.3-astra:" + effort
            for role in route_decision.ASTRA_ROLES:
                d, _, _ = decide(current=current, family="gpt", role=role, rate_limited=True)
                self.assertEqual(d["target"], "devin/gpt-6-3-astra:" + effort)
            for role in ("implement", "debug", "research", "mechanical", "verify"):
                with self.subTest(role=role, effort=effort), self.assertRaisesRegex(quota.GateError, "serves only"):
                    decide(current=current, family="gpt", role=role, rate_limited=True)

    def test_only_plans_and_owner_pins_need_a_fresh_codex_reading(self):
        # Codex is not reported and Devin is spent: a review keeps the usual "unknown stays native" rule.
        for role, pinned, action, reason in (("review", False, "continue", "none"), ("security", False, "continue", "none"),
                                             ("review", True, "wait", "codex_quota_unknown"),
                                             ("plan", False, "wait", "codex_quota_unknown")):
            with self.subTest(role=role, pinned=pinned):
                reading = pools(devin=(("one@x.test", 0, 5 * DAY),))
                del reading["openai-codex"]
                d, _, _ = decide(current=ASTRA63, family="gpt", role=role, p=reading, pin_current=pinned)
                self.assertEqual((d["action"], d["reason"]), (action, reason), d)

    def test_rate_limit_429_hands_off(self):
        d, _, _ = decide(rate_limited=True)
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "rate_limit_429", "devin/claude-sonnet-5-6:high"))

    def test_fable_uses_its_own_weekly_bucket(self):
        fable = "anthropic/claude-fable-5-2:high"
        d, _, _ = decide(current=fable, role="plan", p=pools(fable=(0.1, 6 * DAY)))
        self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "weekly_reserve", "devin/claude-fable-5-2:high"))
        # review round 1: Fable must also respect the shared Anthropic limit (was asserted the other way)
        d, _, _ = decide(current=fable, role="plan", p=pools(anthropic=(0.1, 0.2, 6 * DAY), fable=(0.9, 6 * DAY)))
        self.assertEqual((d["action"], d["reason"]), ("handoff", "weekly_reserve"))
        d, _, _ = decide(current=fable, role="plan", p=pools(anthropic=(0.9, 0.2, 6 * DAY), fable=(0.9, 6 * DAY)))
        self.assertEqual(d["action"], "continue")

    def test_pinned_devin_boundary_paces_only_devin_and_uses_the_sweep_entry_margin(self):
        selector = "devin/claude-opus-5-6:high"
        raw = usage(devin=(("seat@example.test", .60, 4 * DAY),))
        raw["reports"] = [row for row in raw["reports"] if row["provider"] != "anthropic"]
        with tempfile.TemporaryDirectory() as home:
            opts = dict(now=NOW, state_path=os.path.join(home, "gate.json"), dry_run=True, with_detail=True,
                        context_tokens=150000, boundary=True, notify=False, allow_devin_share=False)
            args = ("review", "claude", selector, "T-review")
            unpinned, detail = fixture_gate(*args, raw, RULES, **opts)
            self.assertEqual((unpinned["action"], unpinned["target"]), ("continue", "anthropic/claude-opus-5-6:high"))
            self.assertIn("native_quota_unknown", detail["flags"])
            pinned, detail = fixture_gate(*args, raw, RULES, pin_current=True, **opts)
            self.assertEqual((pinned["action"], pinned["target"]), ("continue", None))
            self.assertEqual(pinned["pools"]["devin"]["left"], .60)
            self.assertNotIn("needs_split", detail["flags"])
            over_limit, detail = fixture_gate(*args, raw, RULES, pin_current=True,
                                              **dict(opts, context_tokens=272001))
            self.assertEqual((over_limit["action"], over_limit["target"]), ("wait", None))
            self.assertIn("needs_split", detail["flags"])

            raw = usage(devin=(("seat@example.test", .01, DAY),))
            admission, _ = fixture_gate(*args, raw, RULES, pin_current=True, **opts)
            self.assertEqual((admission["action"], admission["reason"], admission["target"]),
                             ("wait", "weekly_reserve", None))
            running, _ = fixture_gate(*args, raw, RULES, pin_current=True, **dict(opts, boundary=False))
            self.assertEqual((running["action"], running["reason"], running["target"]),
                             ("continue", "devin_sweep", None))

    def test_pinned_devin_cannot_rotate_into_an_ineligible_credential_selection(self):
        selector = "devin/claude-opus-5-6:high"
        with tempfile.TemporaryDirectory() as home:
            opts = dict(now=NOW, state_path=os.path.join(home, "gate.json"), with_detail=True, boundary=True,
                        pin_current=True, notify=False)
            args = ("review", "claude", selector, "T-review")
            start = usage(devin=(("stopped@example.test", 0, 4 * DAY), ("healthy@example.test", .90, 4 * DAY)))
            fixture_gate(*args, start, RULES, **opts)
            spent = usage(devin=(("stopped@example.test", 0, 4 * DAY), ("healthy@example.test", .60, 4 * DAY)))
            verdict, _ = fixture_gate(*args, spent, RULES, **opts)
            self.assertEqual((verdict["action"], verdict["reason"], verdict["virtual_day"]),
                             ("wait", "daily_threshold", 0))
            self.assertEqual(verdict["devin_stale_credentials"], [101])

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

    def test_mid_task_devin_trouble_waits_and_never_returns_to_native(self):
        # review round 1: the old assertion (hand back to native mid-task) contradicted the owner rule
        d, state, _ = decide(rate_limited=True)
        d, _, _ = decide(current=d["target"], state=state, rate_limited=True)
        self.assertEqual((d["action"], d["target"], d["reason"]), ("wait", None, "rate_limit_429"))

    def test_handoff_never_changes_family(self):
        d, _, _ = decide(current=SOL, family="gpt",
                         p=pools(codex=(("a@x", 0.0, 3 * DAY),), devin=(("d@x", 0.05, 4 * DAY),)))
        self.assertEqual(d["action"], "wait")
        self.assertIsNone(d["target"])

    def test_context_over_devin_limit_stays_native_and_is_flagged(self):
        _, state, _ = decide()
        d, _, _ = decide(p=pools(anthropic=(0.47, 0.17, 6.5 * DAY)), state=state, context_tokens=300000)
        # the only pool that can serve 300K (native) is spent: per the owner rule a virtual day opens, still native
        self.assertEqual((d["action"], d["reason"], d["target"]), ("rotate_day", "virtual_day", None))
        self.assertIn("context_over_devin_limit", LAST["detail"]["flags"])
        d, _, _ = decide(p=pools(anthropic=(0.9, 0.9, 6 * DAY)), context_tokens=300000)
        self.assertEqual((d["action"], d["reason"]), ("wait", "window_5h"))
        self.assertIn("context_over_devin_limit", LAST["detail"]["flags"])


class SweepRulesTest(unittest.TestCase):
    def load(self, **sweep):
        rules = clone(RULES)
        rules["pacing"]["devin_sweep"].update(sweep)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "rules.json")
            with open(path, "w") as f:
                json.dump(rules, f)
            return quota.load_rules(path)

    def test_entry_margin_and_floor_are_validated_when_rules_load(self):
        for margin in (0, 0.01, 0.5, 0.999):
            with self.subTest(margin=margin):
                self.assertEqual(self.load(entry_margin=margin)["pacing"]["devin_sweep"]["entry_margin"], margin)
        for bad in ({"entry_margin": -0.01}, {"entry_margin": 1}, {"entry_margin": 1.5}, {"entry_margin": "0.01"},
                    {"entry_margin": True}, {"entry_margin": None}, {"entry_margin": float("nan")},
                    {"floor_left": -0.01}, {"floor_left": "0"}, {"floor_left": 0.02, "entry_margin": 0.01}):
            with self.subTest(bad=bad), self.assertRaises(quota.GateError):
                self.load(**bad)


class DevinSweepTest(unittest.TestCase):
    def test_reset_window_makes_devin_primary_without_a_30_percent_entry_minimum(self):
        for left, hours in ((0.021, 20), (0.10, 20), (0.30, 20), (0.40, 36)):
            with self.subTest(left=left, hours=hours):
                d, _, _ = decide(p=pools(devin=(("a@x", left, hours * HOUR),)))
                self.assertEqual((d["action"], d["reason"], d["target"]),
                                 ("handoff", "devin_sweep", "devin/claude-sonnet-5-6:high"))

    def test_reset_window_refuses_a_funded_or_unknown_balance_below_the_reserve(self):
        for balance in (50.0, None, -.25):
            with self.subTest(balance=balance):
                d, _, _ = decide(p=pools(devin=(("a@x", .02, 20 * HOUR),), devin_balance=balance))
                self.assertNotEqual(d["reason"], "devin_sweep")
                self.assertFalse(LAST["detail"]["sweep"])
        d, _, _ = decide(p=pools(devin=(("a@x", .02, 20 * HOUR),), devin_balance=0.0))
        self.assertEqual((d["action"], d["reason"]), ("handoff", "devin_sweep"))

    def test_outside_window_retains_the_normal_reserve(self):
        d, _, _ = decide(p=pools(devin=(("a@x", 0.10, 72 * HOUR + 1),)), rate_limited=True)
        self.assertEqual((d["action"], d["reason"], d["target"]), ("wait", "rate_limit_429", None))

    def test_running_sweep_uses_included_quota_below_entry_margin_but_stops_at_zero(self):
        def reading(left):
            return pools(anthropic=(0.10, 0.1, 4 * DAY),
                         codex=(("hoainho.work@example.test", 0.10, 4 * DAY),
                                ("hoangtam.le@example.test", 0.10, 4 * DAY)),
                         devin=(("a@x", left, 20 * HOUR),))
        d, state, _ = decide(p=reading(.40))
        current = d["target"]
        for left, expected in ((.01, ("continue", "devin_sweep")), (.001, ("continue", "devin_sweep")),
                               (0, ("wait", "weekly_reserve"))):
            with self.subTest(left=left):
                d, _, _ = decide(current=current, state=state, p=reading(left))
                self.assertTrue(LAST["detail"]["exhaustion_mode"])
                self.assertEqual((d["action"], d["reason"]), expected)

    def test_sweep_preserves_the_selected_family_for_independent_roles(self):
        p = pools(devin=(("a@x", 0.10, 20 * HOUR),))
        for role in ("review", "verify", "security"):
            for current, family, target in ((SOL, "gpt", "devin/gpt-6-2-sol:high"),
                                            (SONNET, "claude", "devin/claude-sonnet-5-6:high")):
                with self.subTest(role=role, family=family):
                    d, _, _ = decide(current=current, family=family, role=role, p=p)
                    self.assertEqual((d["action"], d["reason"], d["target"]), ("handoff", "devin_sweep", target))

    def test_sweep_never_moves_a_task_already_running_natively(self):
        _, state, _ = decide()
        d, _, _ = decide(state=state, p=pools(devin=(("a@x", 0.5, 30 * HOUR),)))
        self.assertEqual(d["action"], "continue")

    def test_sweep_does_not_apply_to_chore(self):
        d, _, _ = decide(current="minimax-code/MiniMax-M4:high", family="minimax", role="chore",
                         p=pools(devin=(("a@x", 0.9, 30 * HOUR),)))
        self.assertEqual(d["action"], "continue")


class RotationTest(unittest.TestCase):
    def test_rotates_when_every_pool_hit_its_daily_threshold(self):
        _, state, _ = decide(p=five(0.8))
        d, state, events = decide(p=five(0.6), state=state)   # 0.2 spent > (0.8 - 0.15) / 4 in all five pools
        self.assertEqual((d["action"], d["reason"], d["virtual_day"], d["notify_nho"]), ("rotate_day", "virtual_day", 1, True))
        self.assertEqual(d["target"], None)  # native has a fresh budget again: stay
        self.assertAlmostEqual(d["pools"]["anthropic"]["daily_budget"], round(quota.daily_budget(
            0.6, NOW + 4 * DAY, NOW, 0.15, virtual_day=1), 4))
        self.assertEqual([e["subject"] for e in events], ["Xoay ngày ảo 1"])

    def test_no_rotation_while_one_pool_still_has_budget(self):
        # review round 2: only pools that can serve the request count; here Devin (a Sonnet candidate) has budget
        _, state, _ = decide(p=five(0.8))
        p = five(0.6)
        p["devin"] = five(0.8)["devin"]
        d, _, events = decide(p=p, state=state)
        self.assertEqual((d["action"], d["reason"], d["virtual_day"]), ("handoff", "daily_threshold", 0))
        self.assertEqual(events, [])

    def test_rotation_sequence_until_exhaustion(self):
        """Spend each pool's whole daily budget, again and again; rotate until weekly quota is gone."""
        left = dict.fromkeys(["anthropic", "anthropic-fable", "openai-codex", "minimax-code", "devin"], 0.6)

        def current_pools():
            return pools(anthropic=(left["anthropic"], 0.1, 3.5 * DAY), fable=(left["anthropic-fable"], 3.5 * DAY),
                         codex=(("a@x", left["openai-codex"], 3.5 * DAY),),
                         minimax=(left["minimax-code"], 0.1, 3.5 * DAY),
                         devin=(("d@x", left["devin"], 3.5 * DAY),))

        d, state, _ = decide(p=current_pools())
        actions, days, subjects = [], [], []
        for _ in range(40):
            for name in left:
                left[name] = max(0.0, round(left[name] - d["pools"][name]["daily_budget"] - 0.001, 6))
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
        p = pools(anthropic=(0.1, 0.1, 3 * DAY), codex=(("a@x", 0.12, 3 * DAY),), devin=(("d@x", 0.14, 4 * DAY),))
        d, state, events = decide(p=p)
        self.assertTrue(state["exhaustion_mode"])
        self.assertEqual((d["action"], d["reason"]), ("continue", "none"))
        self.assertTrue(d["notify_nho"])
        self.assertAlmostEqual(d["pools"]["anthropic"]["daily_budget"], round(0.1 / 3, 4))
        detail = LAST["detail"]
        self.assertEqual(detail["reserve"], 0.0)
        self.assertEqual(detail["ledger_flags"], [])      # round 4 (owner): never a self-granted waiver
        self.assertTrue(detail["tests_required"])
        self.assertEqual([e["subject"] for e in events], ["Chế độ cạn quota"])

    def test_exhaustion_mode_needs_all_three_pools_low(self):
        p = pools(anthropic=(0.1, 0.1, 3 * DAY), codex=(("a@x", 0.12, 3 * DAY),), devin=(("d@x", 0.5, 4 * DAY),))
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
        d = fixture_gate("implement", "claude", SONNET, "T1", usage=raw, rules=RULES, state_path=self.path,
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
        self.assertEqual(state["schema"], quota.STATE_SCHEMA)
        self.assertEqual(state["tasks"]["T1"]["pool"], "devin")
        self.assertNotIn("@", json.dumps(state))

    def test_rotation_sends_one_status_through_the_injected_sender(self):
        five_usage = lambda left: usage(anthropic=(left, 0.1, 4 * DAY), fable=(left, 4 * DAY),
                                        codex=(("a@x", left, 4 * DAY),), devin=(("d@x", left, 4 * DAY),),
                                        minimax=(left, 0.1, 4 * DAY))
        self.run_gate(five_usage(0.8))
        d, sent = self.run_gate(five_usage(0.6))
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
        self.assertEqual((d["action"], d["reason"]), ("handoff", "devin_share"))
        with open(self.path) as f:
            self.assertEqual(json.load(f)["schema"], quota.STATE_SCHEMA)


if __name__ == "__main__":
    unittest.main()
