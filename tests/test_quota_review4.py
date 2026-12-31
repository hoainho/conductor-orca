"""Regressions for the three conditions still blocking rollout after the re-review of PR #5 @c31c6a5 (round 4, owner
approved, narrow scope). Built from the reviewer's probes /private/tmp/conductor-pr5-r3.c9h3R0/boundaries.py and
cli-controls.py."""
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

from conductor_orca import picker, quota
from tests.o2_fixtures import PROFILE, PROVIDERS
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, _limit, fixture_gate, pools, usage
from tests.test_quota_review2 import A, B, F, G, M, go

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def raw(codex, anthropic=.09, devin=.10):
    return usage(anthropic=(anthropic, .05, 6 * DAY), codex=codex, devin=(("one@x", devin, 6 * DAY),))


def review(state, u):
    return picker.choose(PROFILE, "review", against=G, providers=PROVIDERS, status={}, workers=[],
                         conductor_running=[], omp_config={"modelRoles": {"review": G}}, quota_mode=state, usage=u)


class NeverSelfWaiveTest(unittest.TestCase):          # condition 1
    def test_an_old_missing_account_never_turns_into_a_waiver(self):
        s = go(quota.parse_usage(raw(((A, .12, 6 * DAY), (B, .10, 1))), RULES))[1]
        one = raw(((A, .12, 6 * DAY),))
        for secs in (1, 2 * DAY, 2 * DAY + 1):                         # boundaries.py: flipped at 172801 s
            with self.subTest(elapsed=secs):
                _, s, _, _ = go(quota.parse_usage(one, RULES), s, NOW + secs)
                got = review(s, one)
                self.assertEqual((got["vendor"] != "openai", got.get("ledger_flags", [])), (True, []))

    def test_no_eligible_cross_vendor_reviewer_escalates_to_nho_with_numbers(self):
        u = raw(((A, .12, 6 * DAY), (B, .12, 6 * DAY)), anthropic=0.0, devin=0.0)
        s = go(quota.parse_usage(u, RULES))[1]
        self.assertTrue(s["exhaustion_mode"])                           # even proven exhaustion never self-waives
        with self.assertRaises(picker.EscalateError) as ctx:
            review(s, u)
        self.assertEqual(ctx.exception.exit_code, 4)
        detail = ctx.exception.detail
        self.assertEqual(detail["needs"], "nho_decision")
        self.assertIn("openai-codex/gpt-6-astra:high", [c["selector"] for c in detail["considered"]])
        self.assertTrue(any(c["remaining"] is not None for c in detail["considered"]))

    def test_pick_cli_prints_the_escalation_and_exits_4(self):
        u = raw(((A, .12, 6 * DAY), (B, .12, 6 * DAY)), anthropic=0.0, devin=0.0)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        state_path = os.path.join(tmp, "q.json")
        fixture_gate("implement", "gpt", G, "t", u, RULES, state_path=state_path, now=NOW, sender=lambda *a: True)
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"POLICY_DIR": os.path.join(ROOT, "tests", "fixtures", "policy"),
                                          "QUOTA_STATE": state_path}), \
                mock.patch.object(picker, "live_inputs", return_value=({"blocked": []}, [], u)), \
                mock.patch.object(picker, "load_omp_config", return_value={"modelRoles": {"review": G}}), \
                redirect_stderr(err):
            rc = picker.main(["personal", "review", "--against", G, "--json"])
        self.assertEqual(rc, 4)
        out = json.loads(err.getvalue())
        self.assertEqual((out["verdict"], out["exit"]), ("escalate_to_nho", 4))

    def test_writer_route_keeps_reserve_zero_in_exhaustion_mode(self):
        u = raw(((A, .12, 4 * DAY), (B, .10, 4 * DAY)))
        s = go(quota.parse_usage(u, RULES))[1]
        got = picker.choose(PROFILE, "implement", providers=PROVIDERS, status={}, workers=[], conductor_running=[],
                            usage=u, quota_mode=s, chain_order=True,
                            omp_config={"modelRoles": {"implement": G},
                                        "retry": {"fallbackChains": {G.split(":")[0]: ["devin/gpt-6-2-sol:high"]}}})
        self.assertEqual(got["selector"], G)


class NoEmptyVirtualDayTest(unittest.TestCase):       # condition 2
    def test_repeated_reading_at_the_reserve_never_rotates(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path, notices, results = os.path.join(tmp, "s"), [], []
        for i in range(3):                                             # cli-controls.py: rotate 1, 2, 3 before
            d = fixture_gate("implement", "gpt", G, "long-task", usage(codex=((A, .15, 4 * DAY),)), RULES,
                               state_path=path, now=NOW + i, context_tokens=300000,
                               sender=lambda s, b, k: notices.append(k) or True)
            results.append((d["action"], d["virtual_day"]))
        self.assertEqual((results, notices), ([("continue", 0)] * 3, []))

    def test_a_rotation_that_grants_budget_still_happens(self):
        five = lambda left: pools(anthropic=(left, .1, 4 * DAY), codex=((A, left, 4 * DAY),),
                                  devin=(("one@x", left, 4 * DAY),))
        _, s, _, _ = go(five(.8), cur=G, fam="gpt")
        d, _, e, _ = go(five(.6), s, NOW + 1, cur=G, fam="gpt", t="n")
        self.assertEqual((d["action"], d["virtual_day"], [x["id"] for x in e]), ("rotate_day", 1, ["rotate:2026-12-07:1"]))


def minimax_rows(rows, anonymous=True):
    u = usage()
    u["reports"] = [r for r in u["reports"] if r["provider"] != "minimax-code"]
    for i, (week, used5h) in enumerate(rows):
        limits = [_limit("general:7d", "7d", week, NOW + 4 * DAY)]
        if used5h is not None:
            limits.append(_limit("general:5h", "5h", 1 - used5h, NOW + HOUR))
        u["reports"].append({"provider": "minimax-code", "metadata": {} if anonymous else {"credentialId": i},
                             "limits": limits})
    return quota.parse_usage(u, RULES)


class SameCredentialEvidenceTest(unittest.TestCase):  # condition 3
    def test_hard_limits_are_checked_per_row_before_aggregating(self):
        for anonymous in (False, True):                                # boundaries.py: True gave continue
            with self.subTest(anonymous=anonymous):
                d, _, _, x = go(minimax_rows([(.02, .10), (.90, .95)], anonymous), role="chore", fam="minimax", cur=M)
                self.assertEqual((d["action"], x["pool"]), ("handoff", "devin"))
        d, _, _, _ = go(minimax_rows([(.02, .10), (.90, .50)]), role="chore", fam="minimax", cur=M)
        self.assertEqual(d["action"], "continue")                      # the second row passes both limits

    def test_no_usage_from_two_different_credential_sets(self):
        _, s, _, _ = go(minimax_rows([(.98, None), (.40, None), (.40, None)]), role="chore", fam="minimax", cur=M)
        d, s, _, _ = go(minimax_rows([(.40, None), (.40, None)]), s, NOW, role="chore", fam="minimax", cur=M)
        self.assertIsNone(d["pools"]["minimax-code"]["used_today"])    # was .1933 from two different sets
        self.assertEqual((d["action"], d["reason"]), ("continue", "none"))
        d, _, _, _ = go(minimax_rows([(.30, None), (.30, None)]), s, NOW + 1, role="chore", fam="minimax", cur=M)
        self.assertIsNone(d["pools"]["minimax-code"]["used_today"])    # still unknown for the rest of the day

    def test_fable_never_combines_anonymous_weekly_buckets_or_the_five_hour_window(self):
        def decide(rows):
            raw = usage()
            raw["reports"] = [r for r in raw["reports"] if r["provider"] != "anthropic"]
            for shared, fable, used in rows:
                limits = [_limit("anthropic:7d", "7d", shared, NOW + 5 * DAY),
                          _limit("anthropic:5h", "5h", 1 - used, NOW + HOUR)]
                if fable is not None:
                    limits.append(_limit("anthropic:7d:fable", "7d", fable, NOW + 5 * DAY, tier="fable"))
                raw["reports"].append({"provider": "anthropic", "metadata": {}, "limits": limits})
            d, _, _, _ = go(quota.parse_usage(raw, RULES), cur=F, role="plan")
            return d["action"], d["target"]

        for rows in (((.90, .01, .10), (.01, .90, .10)),
                     ((.90, .90, .95), (.90, .01, .10)),
                     ((.01, .90, .10), (.90, None, .10))):
            with self.subTest(rows=rows):
                self.assertEqual(decide(rows), ("handoff", "devin/claude-fable-5-2:high"))
        self.assertEqual(decide(((.90, None, .10), (.90, .90, .10))), ("continue", None))

    def test_anonymous_membership_transition_does_not_reuse_old_daily_baseline(self):
        state = None
        for step, readings in enumerate(((.98,), (.98, .40), (.40,), (.30,), (.90,))):
            d, state, _, _ = go(minimax_rows([(left, .10) for left in readings]), state, NOW + step,
                                role="chore", fam="minimax", cur=M)
            with self.subTest(readings=readings):
                self.assertEqual(d["pools"]["minimax-code"]["used_today"], None if step else 0)
                self.assertEqual(d["action"], "continue")
        d, _, _, _ = go(minimax_rows([(.85, .10)]), state, NOW + DAY, role="chore", fam="minimax", cur=M)
        self.assertEqual(d["pools"]["minimax-code"]["used_today"], 0)

    def test_weekly_exhaustion_alert_uses_weekly_evidence_only(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "a")
        low = raw(((A, .12, 6 * DAY), (B, .10, 6 * DAY)))
        healthy = raw(((A, .12, 6 * DAY), (B, .85, 7 * DAY)))
        row = next(r for r in healthy["reports"] if r["provider"] == "anthropic")
        row["limits"] = [x for x in row["limits"] if x["window"]["id"] != "5h"]
        msgs = []
        for u in (low, healthy):
            quota.run_alert(u, RULES, path=path, now=NOW, send=True, sender=lambda s, b: msgs.append(b) or True)
        self.assertFalse(quota.load_state(path)["all_low"])
        self.assertNotIn("Anthropic, Codex và Devin đều dưới ngưỡng", msgs[-1])


if __name__ == "__main__":
    unittest.main()
