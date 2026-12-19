"""Regressions from the cross-vendor review of PR #5 (round 1). Each test reproduces one probe of the review report
with real transitions (successive omp usage readings), never by editing the saved state."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import yaml

from conductor_orca import jev, model_route, picker, policy, quota, routing
from tests.o2_fixtures import OMP_CONFIG, PROFILE, PROVIDERS, usage as pick_usage
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, _limit, make_db, pools, usage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = "anthropic/claude-sonnet-5-5:high"
G = "openai-codex/gpt-6.2-sol:high"
M = "minimax-code/MiniMax-M4:high"
V = "devin/claude-sonnet-5-5:high"
A = "hoainho.work@example.test"
B = "hoangtam.le@example.test"


def go(p=None, s=None, now=NOW, role="implement", fam="claude", cur=S, t="t", **kw):
    return quota.decide(role, fam, cur, t, p if p is not None else pools(), s, RULES, now, **kw)


def allp(left=.8, mini=None, fable=None, reset=4 * DAY, devin=None, **kw):
    return pools(anthropic=(left, .1, reset), codex=((A, left, reset),), devin=devin or (("d@x", left, reset),),
                 minimax=(left if mini is None else mini, .1, reset), fable=(left if fable is None else fable, reset),
                 **kw)


def codex(a, ar, b, br):
    return pools(codex=((A, a, ar), (B, b, br)))


class UsageTrackingTest(unittest.TestCase):          # review item 1
    def test_one_codex_account_resetting_keeps_the_other_accounts_spend(self):
        _, s, _, _ = go(codex(.2, HOUR, .9, 4 * DAY), fam="gpt", cur=G)
        _, s, _, _ = go(codex(.16, HOUR, .7, 4 * DAY), s, fam="gpt", cur=G)
        d, s, _, _ = go(codex(1.0, 7 * DAY, .65, 4 * DAY), s, NOW + HOUR, fam="gpt", cur=G)
        self.assertAlmostEqual(d["pools"]["openai-codex"]["used_today"], .125, places=4)  # (0 + .25) / 2

    def test_a_missing_reading_does_not_erase_the_baseline(self):
        _, s, _, _ = go(allp(.8))
        _, s, _, _ = go(allp(.7), s)
        missing = allp(.7)
        del missing["anthropic"]
        _, s, _, _ = go(missing, s)
        d, _, _, _ = go(allp(.65), s)
        self.assertAlmostEqual(d["pools"]["anthropic"]["used_today"], .15, places=4)


class TriggerBoundaryTest(unittest.TestCase):        # review item 2
    def test_weekly_reserve_is_strictly_under_15_percent(self):
        d, _, _, _ = go(pools(anthropic=(.15, 0, 4 * DAY)))
        self.assertEqual((d["action"], d["reason"]), ("handoff", "daily_threshold"))  # budget 0, not weekly_reserve

    def test_devin_trouble_mid_task_never_returns_to_native(self):
        d, s, _, _ = go(rate_limited=True)
        d, s, _, _ = go(s=s, cur=d["target"], rate_limited=True)
        self.assertEqual((d["action"], d["target"], d["reason"]), ("wait", None, "rate_limit_429"))
        self.assertEqual(s["tasks"]["t"]["pool"], "devin")

    def test_codex_b_serves_before_devin_when_a_is_spent(self):
        d, _, _, x = go(codex(0, 3 * DAY, .2, 6 * DAY), fam="gpt", cur=G)
        self.assertEqual((d["action"], x["account"]), ("continue", "B"))

    def test_account_label_comes_from_identity_not_row_order(self):
        _, _, _, x = go(pools(codex=((B, .8, 2 * DAY),)), fam="gpt", cur=G)
        self.assertEqual(x["account"], "B")

    def test_5h_window_is_checked_per_account(self):
        u = usage()
        rows = [e for e in u["reports"] if e["provider"] == "openai-codex"]
        rows[0]["limits"].append(_limit("5h", "5h", .1, NOW + HOUR))   # A: 90% used
        rows[1]["limits"].append(_limit("5h", "5h", .9, NOW + HOUR))   # B: 10% used
        _, _, _, x = go(quota.parse_usage(u, RULES), fam="gpt", cur=G)
        self.assertEqual(x["account"], "B")

    def test_429_is_honoured_when_native_telemetry_is_missing(self):
        p = allp()
        del p["anthropic"]
        d, _, _, _ = go(p, rate_limited=True)
        self.assertEqual((d["action"], d["reason"]), ("handoff", "rate_limit_429"))

    def test_fable_respects_the_shared_anthropic_limit(self):
        d, _, _, _ = go(pools(anthropic=(.1, .2, 6 * DAY), fable=(.9, 6 * DAY)),
                        cur="anthropic/claude-fable-5-2:high", role="plan")
        self.assertEqual((d["action"], d["reason"]), ("handoff", "weekly_reserve"))


class SweepTest(unittest.TestCase):                  # review item 3
    def test_no_sweep_after_the_reset_has_passed(self):
        d, _, _, _ = go(pools(devin=(("d@x", .5, -HOUR),)))
        self.assertNotEqual(d["reason"], "devin_sweep")

    def test_sweep_continues_below_the_old_entry_minimum(self):
        d, s, _, _ = go(pools(devin=(("d@x", .39, 20 * HOUR),)))
        self.assertEqual(d["reason"], "devin_sweep")
        d, _, _, _ = go(pools(devin=(("d@x", .29, 19 * HOUR),)), s, NOW + HOUR, t="next")
        self.assertEqual((d["action"], d["reason"]), ("handoff", "devin_sweep"))

    def test_left_and_reset_come_from_the_same_account(self):
        d, _, _, _ = go(pools(devin=(("a@x", .01, 12 * HOUR), ("b@x", .9, 144 * HOUR))))
        self.assertEqual((d["action"], d["reason"]), ("continue", "none"))


class RotationReviewTest(unittest.TestCase):         # review item 4
    def test_untouched_minimax_and_fable_do_not_block_a_sonnet_rotation(self):
        # review round 2 / owner rule 07/12: only pools that can serve the waiting request count (was the opposite)
        _, s, _, _ = go(allp(.8))
        d, _, e, _ = go(allp(.6, mini=.8, fable=.8), s)
        self.assertEqual((d["virtual_day"], [x["subject"] for x in e]), (1, ["Xoay ngày ảo 1"]))

    def test_no_rotation_without_devin_data(self):
        _, s, _, _ = go(allp(.8))
        p = allp(.6)
        del p["devin"]
        d, _, e, _ = go(p, s)
        self.assertEqual((d["virtual_day"], e), (0, []))

    def test_rotation_also_happens_during_a_devin_sweep(self):
        dv = lambda left: (("d@x", left, 30 * HOUR),)
        _, s, _, _ = go(allp(.8, devin=dv(.9)))
        d, _, e, _ = go(allp(.6, devin=dv(.5)), s, t="new-task")   # new task: the sweep applies
        self.assertEqual((d["action"], d["virtual_day"], d["notify_nho"]), ("rotate_day", 1, True))
        self.assertEqual([x["subject"] for x in e], ["Xoay ngày ảo 1"])

    def test_a_pool_that_reset_after_rotation_counts_its_own_days(self):
        _, s, _, _ = go(allp(.8))
        d, s, _, _ = go(allp(.6), s)
        self.assertEqual(d["action"], "rotate_day")
        p = allp(.6)
        p["anthropic"] = pools(anthropic=(1.0, .0, 7 * DAY))["anthropic"]
        d, _, _, _ = go(p, s, NOW + HOUR)
        self.assertAlmostEqual(d["pools"]["anthropic"]["daily_budget"], round(.85 / 7, 4))

    def test_unknown_reset_has_no_invented_seven_day_calendar(self):
        self.assertIsNone(quota.days_to_reset(None, NOW))
        self.assertIsNone(quota.daily_budget(.9, None, NOW, .15))

    def test_exhaustion_needs_strictly_under_15_and_exits_at_15(self):
        _, s, _, x = go(allp(.15))
        self.assertFalse(x["exhaustion_mode"])
        _, s, _, x = go(allp(.14))
        self.assertTrue(x["exhaustion_mode"])
        p = allp(.14)
        p["anthropic"] = pools(anthropic=(.15, .0, 7 * DAY))["anthropic"]
        _, _, _, x = go(p, s, NOW + HOUR)
        self.assertFalse(x["exhaustion_mode"])
        self.assertEqual(x["reserve"], .15)

    def test_one_family_blocked_is_wait_not_system_exhausted(self):
        d, _, e, _ = go(pools(anthropic=(0, .1, 5 * DAY), devin=(("d@x", 0, 4 * DAY),), codex=((A, .12, 3 * DAY),)))
        self.assertEqual(d["action"], "wait")
        self.assertNotIn("Hết quota tuần", [x["subject"] for x in e])

    def test_exhausted_notice_is_once_per_period_with_a_stable_id(self):
        p = pools(anthropic=(0, .1, 5 * DAY), devin=(("d@x", 0, 4 * DAY),), codex=((A, 0, 3 * DAY),))
        d, s, e, _ = go(p)
        self.assertEqual(d["action"], "exhausted")
        ids = [x["id"] for x in e if x["subject"] == "Hết quota tuần"]
        self.assertEqual(len(ids), 1)
        _, _, e2, _ = go(p, s, t="t2")
        self.assertEqual([x for x in e2 if x["subject"] == "Hết quota tuần"], [])


class DeliveryTest(unittest.TestCase):               # review item 4 (delivery)
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "pacing.json")
        make_db(Path(self.tmp.name), [(101, "oauth", None)])
        self.enterContext(mock.patch.dict(os.environ, PI_CODING_AGENT_DIR=self.tmp.name, OMP_PROFILE=""))

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, left, ok, sent, t="t"):
        u = usage(anthropic=(left, .1, 4 * DAY), devin=(("d@x", left, 4 * DAY),), codex=((A, left, 4 * DAY),),
                  fable=(left, 4 * DAY), minimax=(left, .1, 4 * DAY))
        return quota.run_gate("implement", "claude", S, t, usage=u, rules=RULES, state_path=self.path, now=NOW,
                              sender=lambda sub, body: sent.append((sub, ok)) or ok, with_detail=True)

    def test_failed_delivery_is_retried_and_delivered_once(self):
        sent = []
        self.gate(.8, True, sent)
        _, x = self.gate(.6, False, sent)
        self.assertEqual(x["notify_pending"], ["Xoay ngày ảo 1"])
        _, x = self.gate(.6, True, sent)
        self.assertEqual(x["notify_pending"], [])
        self.gate(.6, True, sent)
        self.assertEqual(sent, [("Xoay ngày ảo 1", False), ("Xoay ngày ảo 1", True)])

    def test_concurrent_gates_deliver_one_rotation_message(self):
        sent = []
        self.gate(.8, True, sent)
        threads = [threading.Thread(target=self.gate, args=(.6, True, sent, "t%d" % i)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sent, [("Xoay ngày ảo 1", True)])


class ExhaustionConsumerTest(unittest.TestCase):    # review item 4 (ledger flag consumer)
    def choose(self, mode):
        # review round 2: the waiver also needs this call's fresh usage to prove exhaustion (all three under 15%)
        low = usage(anthropic=(.1, .1, 4 * DAY), codex=((A, .12, 4 * DAY),), devin=(("d@x", .1, 4 * DAY),))
        return picker.choose(PROFILE, "review", against="openai-codex/gpt-6.1-sol:high", providers=PROVIDERS,
                             omp_config=OMP_CONFIG, status={"blocked": []}, workers=[], conductor_running=[],
                             usage=low, quota_mode=mode)

    def test_pick_never_waives_independence_and_tests_stay_required(self):
        # round 4 (owner): pick never waives cross-vendor review itself, not even in exhaustion mode
        got = self.choose({"exhaustion_mode": True})
        self.assertEqual(got["ledger_flags"], [])
        self.assertNotEqual(got["vendor"], "openai")
        self.assertTrue(got["tests_required"])
        got = self.choose({"exhaustion_mode": False})
        self.assertEqual(got["ledger_flags"], [])
        self.assertNotEqual(got["vendor"], "openai")


class ExecutionPathTest(unittest.TestCase):          # review item 5
    def test_chore_chain_drops_candidates_whose_context_is_too_small(self):
        got = routing.default_route({"role": "chore", "context_tokens": 272001}, RULES)
        self.assertEqual(got["fallback_chain"], ["minimax-code/MiniMax-M4:high", "minimax-code/MiniMax-M3.1-Flash:high"])
        self.assertEqual(routing.default_route({"role": "chore"}, RULES)["fallback_chain"],
                         ["minimax-code/MiniMax-M4:high", "minimax-code/MiniMax-M3.1-Flash:high",
                          "devin/claude-haiku-5-5:high"])

    def test_chore_over_haiku_context_waits_instead_of_handoff(self):
        d, _, _, x = go(cur=M, fam="minimax", role="chore", context_tokens=180000, rate_limited=True)
        self.assertEqual((d["action"], d["target"]), ("wait", None))

    def test_devin_task_whose_context_grew_over_272k_waits(self):
        _, s, _, _ = go(rate_limited=True)
        d, _, _, x = go(s=s, cur=V, context_tokens=300000)
        self.assertEqual(d["action"], "wait")
        self.assertIn("needs_split", x["flags"])

    def test_unlisted_provider_is_refused(self):
        with self.assertRaises(quota.GateError):
            go(cur="other/gpt-6.2-sol:high", fam="gpt")

    def test_pick_chain_order_prefers_native_like_the_gate(self):
        omp = {"modelRoles": {"implement": G}, "retry": {"fallbackChains": {"openai-codex/gpt-6.2-sol":
                                                                          ["devin/gpt-6-2-sol:high"]}}}
        kw = dict(providers=PROVIDERS, omp_config=omp, status={"blocked": []}, workers=[], conductor_running=[],
                  usage=pick_usage(("openai-codex", .6, 1000), ("devin", .98, 2000)))
        self.assertEqual(picker.choose(PROFILE, "implement", **kw)["selector"], "devin/gpt-6-2-sol:high")
        self.assertEqual(picker.choose(PROFILE, "implement", chain_order=True, **kw)["selector"], G)


class JevFailClosedTest(unittest.TestCase):          # review item 6
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.tmp.name, "route.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def route(self, answers, policy=None):
        calls = []

        def ask(*a, **k):
            calls.append(1)
            return answers
        got = model_route.route({"role": "implement", "tags": ["backend"]}, RULES,
                                policy or {"jev": {"decides": ["model_route"], "min_confidence": .7}},
                                ask=ask, log_path=self.log)
        return got, calls

    def test_malformed_responses_refuse_without_requesting_approval(self):
        good = {"model_route": {"choice": "gpt-6.2-sol", "confidence": .9}, "high_risk": {"noul": .1}}
        bad = [{"answers": {"model_route": good["model_route"]}},
               {"answers": dict(good, model_route={"choice": "gpt-6.2-sol", "confidence": 1.2})},
               {"answers": dict(good, high_risk={"noul": float("nan")})},
               [], {"answers": []}]
        for out in bad:
            with self.subTest(out=out):
                got, _ = self.route(out)
                self.assertEqual(model_route.exit_code(got), model_route.EXIT_REFUSED)
                self.assertEqual(got["decided_by"], "rule_table")
                self.assertIsNone(got["escalate_to"])
                self.assertIn("invalid_jev_response", got["refusal_reasons"])

    def test_policy_denial_refuses_without_calling_jev(self):
        got, calls = self.route({"answers": {}}, policy={"jev": {"decides": []}})
        self.assertEqual((calls, got["decided_by"], model_route.exit_code(got)), ([], "rule_table", 2))
        self.assertIsNone(got["escalate_to"])
        self.assertIn("jev_not_authorized_by_policy", got["refusal_reasons"])

    def test_jev_ask_rejects_a_non_object_judge_output(self):
        d = tempfile.mkdtemp(dir=self.tmp.name)
        fake = os.path.join(d, "conductor.py")
        with open(fake, "w") as f:
            f.write("print('[]')\n")
        with mock.patch.dict(os.environ, {"CONDUCTOR": fake, "JEV_LOG": os.path.join(d, "j.log"),
                                          "CONDUCTOR_OTEL_LOG": os.path.join(d, "o.log"),
                                          "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://invalid.test/"}):
            with self.assertRaises(jev.JevError):
                jev.ask({"q": {"type": "noul", "instructions": "x"}})


class AlertReviewTest(unittest.TestCase):            # review item 7
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "alert.json")
        self.sent = []

    def tearDown(self):
        self.tmp.cleanup()

    def alert(self, u, ok=True):
        return quota.run_alert(u, RULES, path=self.path, now=NOW, send=True,
                               sender=lambda s, b: self.sent.append(ok) or ok)[0]

    def test_healthy_first_run_is_a_silent_baseline(self):
        self.assertEqual((self.alert(usage()), self.sent), (1, []))

    def test_failed_send_is_not_marked_delivered(self):
        self.alert(usage())
        low = usage(anthropic=(.08, .1, 4 * DAY))
        self.assertNotEqual(self.alert(low, ok=False), 0)
        self.assertEqual(self.alert(low), 0)
        self.assertEqual(self.alert(low), 1)
        self.assertEqual(self.sent, [False, True])

    def test_lost_telemetry_is_unknown_not_recovered(self):
        self.alert(usage())
        self.alert(usage(anthropic=(.08, .1, 4 * DAY)))
        loss = usage()
        loss["reports"] = [e for e in loss["reports"] if e["provider"] != "anthropic"]
        self.assertEqual(self.alert(loss), 1)
        # round 3: alert keys are stable ids ("anthropic:<id>"), the label is display only
        self.assertTrue(any(k.startswith("anthropic:") for k in quota.load_state(self.path)["low"]))

    def test_two_concurrent_runs_send_one_alert(self):
        self.alert(usage())
        low = usage(anthropic=(.10, .1, 4 * DAY))
        threads = [threading.Thread(target=self.alert, args=(low,)) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.sent, [True])

    def test_alert_success_path_makes_no_llm_call(self):
        def boom(*a, **k):
            raise AssertionError("LLM called")
        with mock.patch.object(jev, "ask", boom), mock.patch.object(subprocess, "run", boom):
            self.alert(usage())
            self.assertEqual(self.alert(usage(anthropic=(.08, .1, 4 * DAY))), 0)
        self.assertEqual(self.sent, [True])


class ProposalReviewTest(unittest.TestCase):         # review item 8
    def load(self):
        spec = importlib.util.spec_from_file_location("m", os.path.join(ROOT, "proposals", "omp_config_merge.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with open(mod.FRAGMENT) as f:
            return mod, yaml.safe_load(f)

    def test_merged_config_passes_the_products_policy_check(self):
        mod, frag = self.load()
        with open(os.path.join(ROOT, "tests", "fixtures", "omp.yml")) as f:
            config = yaml.safe_load(f)
        merged, _ = mod.merge(config, frag)
        result = policy.check_policy(os.path.join(ROOT, "tests", "fixtures", "policy"), omp_config=merged)
        self.assertEqual([e["code"] for e in result["errors"] if e["code"].startswith("minimax")], [])
        self.assertEqual(merged["retry"]["fallbackChains"]["minimax-code/MiniMax-M4"], ["devin/claude-haiku-5-5:high"])

    def test_unrelated_fallback_chains_are_kept(self):
        mod, frag = self.load()
        merged, _ = mod.merge({"retry": {"fallbackChains": {"xai-oauth/*": [], "openai-codex/*": ["x/y"]}}}, frag)
        chains = merged["retry"]["fallbackChains"]
        self.assertIn("xai-oauth/*", chains)
        self.assertNotIn("openai-codex/*", chains)

    def test_apply_steps_never_stage_the_config_in_tmp_and_check_before_swap(self):
        # review round 2: the order is proven by running the script (test_quota_review2.ProposalTest); here only that
        # the documented apply goes through that script and never stages the config in /tmp
        with open(os.path.join(ROOT, "proposals", "omp-config-2026-12.md")) as f:
            doc = f.read()
        self.assertNotIn("> /tmp/", doc)
        self.assertIn("umask 077", doc)
        self.assertIn("proposals/apply-omp-config.sh", doc)
        with open(os.path.join(ROOT, "proposals", "apply-omp-config.sh")) as f:
            script = f.read()
        self.assertLess(script.index("policy-check"), script.index("mv -f"))
        self.assertLess(script.index("config get update.auto"), script.index("mv -f"))


if __name__ == "__main__":
    unittest.main()
