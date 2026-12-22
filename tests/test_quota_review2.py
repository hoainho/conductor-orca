"""Regressions from the cross-vendor re-review of PR #5 (round 2, report router-review-r1.md). Every test drives the same
entry points dispatch uses (quota.decide/run_gate/run_alert, picker.choose, model_route.route, the proposal scripts)."""
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

from conductor_orca import model_route, picker, quota, routing
from tests.o2_fixtures import PROFILE, PROVIDERS, usage as pick_usage
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, _limit, fixture_gate, pools, usage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = "anthropic/claude-sonnet-5-6:high"
G = "openai-codex/gpt-6.2-sol:high"
F = "anthropic/claude-fable-5-2:high"
M = "minimax-code/MiniMax-M4:high"
A = "hoainho.work@example.test"
B = "hoangtam.le@example.test"


def go(p, s=None, now=NOW, role="implement", fam="claude", cur=S, t="t", **kw):
    return quota.decide(role, fam, cur, t, p, s, RULES, now, **kw)


def five(main, minimax=None, fable=None, reset=4 * DAY):
    return pools(anthropic=(main, .1, reset), codex=((A, main, reset),), devin=(("d@x", main, reset),),
                 minimax=(main if minimax is None else minimax, .1, reset),
                 fable=(main if fable is None else fable, reset))


class RotationPerRequestTest(unittest.TestCase):
    """Owner rule (Nho, 07/12 after PR #5 review): rotate when every pool that can serve the waiting work is spent."""

    def run_case(self, cur, fam, role, minimax, fable):
        _, s, _, _ = go(five(.8), cur=cur, fam=fam, role=role)
        return go(five(.6, minimax=minimax, fable=fable), s, cur=cur, fam=fam, role=role, t="next")

    def test_idle_fable_or_minimax_never_blocks_gpt_or_sonnet(self):
        for cur, fam in ((G, "gpt"), (S, "claude")):
            for minimax, fable in ((.8, .8), (.8, .6), (.6, .8)):
                with self.subTest(cur=cur, minimax=minimax, fable=fable):
                    d, _, e, _ = self.run_case(cur, fam, "implement", minimax, fable)
                    self.assertEqual((d["action"], d["virtual_day"]), ("rotate_day", 1))
                    self.assertEqual([x["subject"] for x in e], ["Xoay ngày ảo 1"])

    def test_fable_plan_also_needs_the_fable_bucket_spent(self):
        d, _, _, _ = self.run_case(F, "claude", "plan", .8, .8)
        self.assertEqual(d["virtual_day"], 0)
        d, _, _, _ = self.run_case(F, "claude", "plan", .8, .6)
        self.assertEqual((d["action"], d["virtual_day"]), ("rotate_day", 1))

    def test_minimax_counts_only_for_chore(self):
        d, _, _, _ = self.run_case(M, "minimax", "chore", .8, .8)    # MiniMax untouched: chore still runs natively
        self.assertEqual((d["action"], d["virtual_day"]), ("continue", 0))

    def test_one_rotation_per_virtual_day_across_families(self):
        _, s, _, _ = go(five(.8), cur=G, fam="gpt")
        d1, s, e1, _ = go(five(.6), s, cur=G, fam="gpt", t="g2")
        d2, s, e2, _ = go(five(.6), s, cur=S, fam="claude", t="c2")
        self.assertEqual((d1["virtual_day"], d2["virtual_day"]), (1, 1))
        self.assertEqual(([x["id"] for x in e1], e2), (["rotate:2026-12-07:1"], []))

    def test_a_missing_account_sample_is_not_evidence_for_rotation(self):
        def both(left, with_b=True):
            p = five(left)
            codex = ((A, left, 4 * DAY), (B, left, 4 * DAY)) if with_b else ((A, left, 4 * DAY),)
            p["openai-codex"] = pools(codex=codex)["openai-codex"]
            return p
        _, s, _, _ = go(both(.8), cur=G, fam="gpt")
        d, _, _, _ = go(both(.6, with_b=False), s, cur=G, fam="gpt", t="next")   # B not reported this time
        self.assertEqual(d["virtual_day"], 0)


class IdentityTest(unittest.TestCase):               # item 1
    def test_anonymous_single_bucket_keeps_its_id_when_other_rows_disappear(self):
        def raw(mm, with_codex=True):
            u = usage(minimax=(mm, .1, 4 * DAY))
            if not with_codex:
                u["reports"] = [r for r in u["reports"] if r["provider"] != "openai-codex"]
            return quota.parse_usage(u, RULES)
        _, s, _, _ = go(raw(.8))
        _, s, _, _ = go(raw(.7), s)
        d, _, _, _ = go(raw(.6, with_codex=False), s)
        self.assertAlmostEqual(d["pools"]["minimax-code"]["used_today"], .2, places=4)

    def test_several_anonymous_credentials_are_marked_ambiguous(self):
        u = usage()
        u["reports"] += [{"provider": "minimax-code", "limits": [_limit("general:7d", "7d", .5, NOW + DAY)],
                          "metadata": {}}]
        self.assertTrue(quota.parse_usage(u, RULES)["minimax-code"]["ambiguous"])


def anthropic_two_accounts(first, second):
    """Two Anthropic credentials, each (shared 7d left, Fable 7d left)."""
    u = usage()
    u["reports"] = [r for r in u["reports"] if r["provider"] != "anthropic"]
    for email, (shared, fable) in (("one@x", first), ("two@x", second)):
        u["reports"].append({"provider": "anthropic", "metadata": {"email": email}, "limits": [
            _limit("anthropic:5h", "5h", .9, NOW + HOUR), _limit("anthropic:7d", "7d", shared, NOW + 5 * DAY),
            _limit("anthropic:7d:fable", "7d", fable, NOW + 5 * DAY, tier="fable")]})
    return quota.parse_usage(u, RULES)


class TriggerTest(unittest.TestCase):                # item 2
    def test_devin_over_its_own_daily_threshold_mid_task_waits(self):
        p = pools(devin=(("d@x", .8, 4 * DAY),))
        d, s, _, _ = go(p, rate_limited=True)                    # native 429: the task moves to Devin
        self.assertEqual(d["action"], "handoff")
        d, _, _, _ = go(pools(devin=(("d@x", .6, 4 * DAY),)), s, cur=d["target"])
        self.assertEqual((d["action"], d["reason"]), ("wait", "daily_threshold"))

    def test_fable_needs_one_account_that_has_both_limits(self):
        p = anthropic_two_accounts((.90, .01), (.01, .90))
        d, _, _, x = go(p, cur=F, role="plan")
        self.assertNotEqual(d["action"], "continue")
        p = anthropic_two_accounts((.90, .01), (.80, .90))
        d, _, _, x = go(p, cur=F, role="plan")
        self.assertEqual(d["action"], "continue")


class SweepTest(unittest.TestCase):                  # item 3
    def test_latch_moves_to_another_account_when_its_account_cannot_serve(self):
        d, s, _, _ = go(pools(devin=(("a@x", .5, 30 * HOUR), ("b@x", .8, 37 * HOUR))))
        self.assertEqual(d["reason"], "devin_sweep")
        d, _, _, x = go(pools(devin=(("a@x", .01, 30 * HOUR), ("b@x", .8, 37 * HOUR))), s, NOW + 2 * HOUR, t="n")
        self.assertEqual((d["reason"], x["account"]), ("devin_sweep", "B"))

    def test_latch_ends_when_its_account_starts_a_new_period(self):
        d, s, _, _ = go(pools(devin=(("a@x", .5, 30 * HOUR),)))
        self.assertEqual(d["reason"], "devin_sweep")
        d, _, _, _ = go(pools(devin=(("a@x", 1.0, 7 * DAY),)), s, NOW + HOUR, t="n")
        self.assertNotEqual(d["reason"], "devin_sweep")


class ExhaustionTest(unittest.TestCase):             # item 4
    def test_mode_uses_pool_quota_not_every_account(self):
        p = pools(anthropic=(.1, .1, 4 * DAY), codex=((A, 0, 4 * DAY), (B, .2, 4 * DAY)), devin=(("d@x", .1, 4 * DAY),))
        _, _, _, x = go(p)
        self.assertTrue(x["exhaustion_mode"])

    def pick_review(self, state_mode, quota_now):
        return picker.choose(PROFILE, "review", against="openai-codex/gpt-6.1-sol:high", providers=PROVIDERS,
                             omp_config={"modelRoles": {"review": "openai-codex/gpt-6-astra:high"}},
                             status={"blocked": []}, workers=[], conductor_running=[],
                             usage=quota_now, quota_mode={"exhaustion_mode": state_mode})

    def test_pick_rechecks_the_waiver_against_current_usage(self):
        healthy = usage(anthropic=(.3, .1, 4 * DAY), codex=((A, .95, 4 * DAY),), devin=(("d@x", .4, 4 * DAY),))
        got = self.pick_review(True, healthy)
        self.assertEqual(got["ledger_flags"], [])
        self.assertNotEqual(got["vendor"], "openai")
        self.assertFalse(any("openai is independent from openai" in r for r in got["reasons"]))
        low = usage(anthropic=(.1, .1, 4 * DAY), codex=((A, .12, 4 * DAY),), devin=(("d@x", .1, 4 * DAY),))
        got = self.pick_review(True, low)          # round 4 (owner): never a self-granted waiver, even when proven
        self.assertEqual(got["ledger_flags"], [])
        self.assertNotEqual(got["vendor"], "openai")
        self.assertTrue(got["tests_required"])

    def test_unknown_send_result_is_not_resent(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path, calls = os.path.join(tmp, "s.json"), []

        def lost_ack(subject, body, key):
            calls.append(key)
            return "unknown"                                      # delivered, but the ACK was lost
        u = lambda left: usage(anthropic=(left, .1, 4 * DAY), codex=((A, left, 4 * DAY),), devin=(("d@x", left, 4 * DAY),))
        fixture_gate("implement", "claude", S, "t", u(.8), RULES, state_path=path, now=NOW, sender=lost_ack)
        _, x = fixture_gate("implement", "claude", S, "t2", u(.6), RULES, state_path=path, now=NOW,
                             sender=lost_ack, with_detail=True)
        self.assertEqual(x["notify_unconfirmed"], ["Xoay ngày ảo 1"])
        fixture_gate("implement", "claude", S, "t3", u(.6), RULES, state_path=path, now=NOW, sender=lost_ack)
        self.assertEqual(calls, ["rotate:2026-12-07:1"])         # the idempotency key reached the sender, once


class CandidateTest(unittest.TestCase):              # items 5 and 6
    def test_model_route_uses_the_same_context_filtered_chain(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        ask = lambda *a, **k: {"answers": {"model_route": {"choice": "MiniMax-M4", "confidence": .9},
                                           "high_risk": {"noul": .1}}}
        pol = {"jev": {"decides": ["model_route"]}}
        got = model_route.route({"role": "chore", "context_tokens": 272001}, RULES, pol, ask=ask,
                                log_path=os.path.join(tmp, "l"))
        self.assertEqual(got["fallback_chain"], routing.default_route({"role": "chore", "context_tokens": 272001},
                                                                      RULES)["fallback_chain"])
        self.assertNotIn("devin/claude-haiku-5-5:high", got["fallback_chain"])
        got = model_route.route({"role": "chore", "context_tokens": 180000, "native_pool_available": False}, RULES,
                                pol, ask=ask, log_path=os.path.join(tmp, "l"))
        self.assertEqual(model_route.exit_code(got), 0)
        self.assertIsNone(got["escalate_to"])
        self.assertEqual(got["fallback_chain"], ["minimax-code/MiniMax-M4:high", "minimax-code/MiniMax-M3.1-Flash:high"])

    def test_chore_chain_keeps_flash_for_model_errors_and_never_codex(self):
        self.assertEqual(routing.default_route({"role": "chore"}, RULES)["fallback_chain"],
                         ["minimax-code/MiniMax-M4:high", "minimax-code/MiniMax-M3.1-Flash:high",
                          "devin/claude-haiku-5-5:high"])
        d, _, _, _ = go(pools(), cur=M, fam="minimax", role="chore", model_error=True)
        self.assertEqual((d["action"], d["target"]), ("handoff", "minimax-code/MiniMax-M3.1-Flash:high"))
        d, _, _, _ = go(pools(), cur=M, fam="minimax", role="chore", rate_limited=True)   # whole pool blocked
        self.assertEqual(d["target"], "devin/claude-haiku-5-5:high")

    def test_pick_chain_order_skips_pools_the_gate_would_skip(self):
        omp = {"modelRoles": {"implement": G}, "retry": {"fallbackChains": {"openai-codex/gpt-6.2-sol":
                                                                          ["devin/gpt-6-2-sol:high"]}}}
        got = picker.choose(PROFILE, "implement", providers=PROVIDERS, omp_config=omp, status={"blocked": []},
                            workers=[], conductor_running=[], chain_order=True,
                            usage=usage(codex=((A, .1, 4 * DAY), (B, .1, 4 * DAY)), devin=(("d@x", .9, 4 * DAY),)))
        self.assertEqual(got["selector"], "devin/gpt-6-2-sol:high")


class AlertTest(unittest.TestCase):                  # item 7
    def test_a_missing_account_keeps_its_alert(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path, sent = os.path.join(tmp, "a.json"), []
        run = lambda u: quota.run_alert(u, RULES, path=path, now=NOW, send=True,
                                        sender=lambda s, b, k=None: sent.append(b) or True)[0]
        self.assertEqual(run(usage()), 1)                                         # healthy baseline
        self.assertEqual(run(usage(codex=((A, .1, 4 * DAY), (B, .8, 4 * DAY)))), 0)
        self.assertEqual(run(usage(codex=((B, .8, 4 * DAY),))), 1)                # A not reported: unknown
        self.assertEqual(run(usage(codex=((A, .1, 4 * DAY), (B, .8, 4 * DAY)))), 1)
        self.assertEqual(len(sent), 1)


def load_merge():
    spec = importlib.util.spec_from_file_location("m", os.path.join(ROOT, "proposals", "omp_config_merge.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with open(mod.FRAGMENT) as f:
        return mod, yaml.safe_load(f)


class ProposalTest(unittest.TestCase):               # item 8
    def test_only_conflicting_chains_are_replaced_and_role_keys_resolve(self):
        mod, frag = load_merge()
        config = {"modelRoles": {"default": "openai-codex/gpt-6.2-sol:high"},
                  "retry": {"fallbackChains": {"openai-codex/gpt-6-luna": ["devin/gpt-6-luna:high"],
                                               "default": ["devin/gpt-6-2-sol:high"],
                                               "anthropic/private-model": ["devin/private-model:high"],
                                               "openai-codex/*": ["anthropic/claude-sonnet-5-6:high"]}}}
        merged, _ = mod.merge(config, frag)
        chains = merged["retry"]["fallbackChains"]
        self.assertIn("openai-codex/gpt-6-luna", chains)
        self.assertIn("default", chains)
        self.assertNotIn("openai-codex/*", chains)
        self.assertEqual(mod.check(merged), [])

    def test_merged_fixture_passes_bin_policy_check_exit_0(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        mod, frag = load_merge()
        with open(os.path.join(ROOT, "tests", "fixtures", "omp.yml")) as f:
            merged, _ = mod.merge(yaml.safe_load(f), frag)
        cfg = os.path.join(tmp, "omp.yml")
        with open(cfg, "w") as f:
            yaml.safe_dump(merged, f)
        r = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "bin", "policy-check"), "--json"],
                           capture_output=True, text=True,
                           env=dict(os.environ, OMP_CONFIG=cfg, POLICY_DIR=os.path.join(ROOT, "tests", "fixtures", "policy")))
        self.assertEqual((r.returncode, json.loads(r.stdout)["verdict"]), (0, "pass"))

    def apply(self, omp_ok):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        os.makedirs(os.path.join(home, ".omp", "agent"))
        os.makedirs(os.path.join(home, ".conductor"))
        live = os.path.join(home, ".omp", "agent", "config.yml")
        shutil.copy(os.path.join(ROOT, "tests", "fixtures", "omp.yml"), live)
        os.chmod(live, 0o600)
        with open(live) as f:
            before = f.read()
        fakebin = os.path.join(home, "bin")
        os.makedirs(fakebin)
        from tests.test_quota_review3 import FAKE_OMP    # round 3: the fake reads the agent dir like omp 19.4
        with open(os.path.join(fakebin, "omp"), "w") as f:
            f.write(FAKE_OMP if omp_ok else "#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(fakebin, "omp"), 0o755)
        r = subprocess.run(["sh", os.path.join(ROOT, "proposals", "apply-omp-config.sh")], capture_output=True,
                           text=True, env=dict(os.environ, HOME=home, PATH=fakebin + os.pathsep + os.environ["PATH"],
                                               FAKE_OMP_TRACE=os.path.join(home, "trace"),
                                               POLICY_DIR=os.path.join(ROOT, "tests", "fixtures", "policy")))
        with open(live) as f:
            after = f.read()
        return r, before, after, live

    def test_apply_checks_omp_before_the_swap_and_stops_on_failure(self):
        r, before, after, _ = self.apply(omp_ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(after, before)
        r, before, after, live = self.apply(omp_ok=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(after, before)
        self.assertEqual(stat.S_IMODE(os.stat(live).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
