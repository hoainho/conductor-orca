import json
import unittest
from datetime import timedelta

from conductor_orca import scorecard as sc
from tests.health_fixtures import CFG, NOW, POLICY, FakeRun, ago, line

PREV = 24 * 7 + 5   # hours ago: inside the previous 7-day window


def accepted(item, dispatch, hours=5, **kw):
    return line(item=item, dispatch=dispatch, hours=hours, **kw)


class Metrics(unittest.TestCase):
    def setUp(self):
        self.ledger = [
            accepted(1, "a1", tests={"ci": "pass"}, context_pack_bytes=2000, tokens=1000, duration_s=600),
            accepted(2, "a2", tests={"ci": "fail"}, context_pack_bytes=1500, tokens=1200, duration_s=1200),
            accepted(3, "a3", tests={"ci": "pass"}, context_pack_bytes=1800, tokens=900, duration_s=1800),
            accepted(4, "a4", tests={"ci": "pass"}, tokens=2000, duration_s=3000, flags=["owner_touch", "test_weakening"]),
            accepted(5, "a5", tests={"ci": "pass"}, tokens=2200), accepted(6, "a6", tokens=1800),
            # item 7: first attempt sent back, second attempt accepted (1 fix round, lead time sums both attempts)
            line(item=7, dispatch="b1", attempt=1, outcome="send_back", hours=6, duration_s=500, tokens=1000),
            line(item=7, dispatch="b2", attempt=2, outcome="accepted", hours=4, duration_s=700, tokens=1100),
            line(item=8, dispatch="f1", outcome="failed"),
            line(company="playpark", item=1, dispatch="p1"),
        ]
        self.result = sc.scorecard(self.ledger, [], POLICY, CFG, NOW, 7 * 86400, use_gh=False)
        self.cur = self.result["profiles"]["personal"]["current"]

    def test_first_pass_fix_rounds_and_counts(self):
        # first attempts: a1..a6 accepted, b1 send_back, f1 failed -> 6/8
        self.assertEqual(self.cur["first_pass_acceptance"], 0.75)
        self.assertEqual(self.cur["accepted"], 7)
        self.assertEqual(self.cur["fix_rounds_avg"], round(1 / 7, 2))

    def test_test_integrity_ci_and_owner_touches(self):
        self.assertEqual(self.cur["test_weakening_flags"], 1)
        self.assertEqual(self.cur["test_integrity"], round(1 - 1 / 9, 3))
        self.assertEqual(self.cur["ci_first_try_pass"], round(4 / 5, 3))
        self.assertEqual(self.cur["owner_touches"], 1)

    def test_lead_time_chain_and_percentiles(self):
        self.assertEqual(self.cur["lead_time_p50_s"], 1200)
        self.assertEqual(round(self.cur["lead_time_p90_s"]), 2280)
        chain = sc.lead_times([r for r in self.ledger if r["item"] == 7])
        self.assertEqual(chain, [1200])
        self.assertEqual(src_percentile([1, 2, 3, 4, 5], 50), 3)
        self.assertEqual(src_percentile([10, 20], 90), 19)

    def test_cost_per_accepted_by_role_and_model(self):
        cost = self.cur["tokens_per_accepted"]["implement|openai-codex/gpt-6-astra"]
        self.assertEqual(cost["n"], 7)
        self.assertEqual(cost["mean"], round((1000 + 1200 + 900 + 2000 + 2200 + 1800 + 1100) / 7))

    def test_nano_brain_effect_needs_enough_samples(self):
        nb = self.cur["nano_brain"]
        self.assertEqual((nb["with_pack"]["n"], nb["without_pack"]["n"]), (3, 4))
        self.assertEqual(nb["with_pack"]["mean_tokens"], round((1000 + 1200 + 900) / 3, 2))
        self.assertIsNotNone(nb["delta_tokens"])
        thin = sc.window_metrics(self.ledger[:2], "personal", {}, CFG)
        self.assertIsNone(thin["nano_brain"]["delta_tokens"])

    def test_empty_profiles_say_no_data_never_zero(self):
        empty = self.result["profiles"]["smartosc"]["current"]
        self.assertIsNone(empty["first_pass_acceptance"])
        self.assertIsNone(empty["test_integrity"])
        self.assertIsNone(empty["lead_time_p50_s"])
        text = sc.render(self.result)
        self.assertIn("chưa có dữ liệu", text)
        missing = sc.scorecard(None, [], POLICY, CFG, NOW, 7 * 86400, use_gh=False)
        self.assertIn("chưa có dữ liệu", missing["note"])
        self.assertIsNone(missing["profiles"]["personal"]["current"]["first_pass_acceptance"])


def src_percentile(values, pct):
    from conductor_orca.health_sources import percentile
    return percentile(values, pct)


class WeekOverWeek(unittest.TestCase):
    def test_deltas_against_previous_window(self):
        prev = [accepted(n, "p%d" % n, hours=PREV, tests={"ci": "pass"}) for n in range(1, 5)]
        prev += [line(item=9, dispatch="px", outcome="send_back", hours=PREV)]
        cur = [accepted(n, "c%d" % n, hours=5, tests={"ci": "fail"}) for n in range(10, 14)]
        result = sc.scorecard(prev + cur, [], POLICY, CFG, NOW, 7 * 86400, use_gh=False)
        p = result["profiles"]["personal"]
        self.assertEqual(p["previous"]["first_pass_acceptance"], 0.8)
        self.assertEqual(p["current"]["first_pass_acceptance"], 1.0)
        self.assertEqual(p["delta"]["first_pass_acceptance"], 0.2)
        self.assertEqual(p["delta"]["ci_first_try_pass"], -1.0)
        self.assertIn("(+20%)", sc.render(result))


class JevAgreement(unittest.TestCase):
    def test_agreement_with_later_outcome(self):
        ledger = [line(item=1, dispatch="a", outcome="accepted", hours=3), line(item=2, dispatch="b", outcome="send_back", hours=3),
                  line(item=3, dispatch="c", outcome="accepted", hours=3)]

        def verdict(item_no, choice, hours=5):
            return {"ts": ago(hours=hours), "profile": "personal", "item": item_no, "purpose": "verdict",
                    "answers": {"c1": {"type": "choice", "choice": choice}}}

        judge = [verdict(1, "met"), verdict(2, "met"), verdict(3, "not_met"),
                 {"ts": ago(hours=5), "profile": "personal", "item": 1, "purpose": "lane", "answers": {}},
                 {"ts": ago(hours=5), "profile": "personal", "item": 3, "purpose": "verdict", "error": "HTTP 500"}]
        out = sc.jev_agreement(judge, ledger, "personal", NOW - timedelta(days=7), NOW, CFG)
        # item1 predicted accept & accepted (agree); item2 predicted accept but sent back (disagree); item3 predicted reject but accepted
        self.assertEqual((out["pairs"], out["agreement"]), (3, round(1 / 3, 3)))
        none = sc.jev_agreement([], ledger, "personal", NOW - timedelta(days=7), NOW, CFG)
        self.assertEqual((none["pairs"], none["agreement"]), (0, None))


class EscapedDefects(unittest.TestCase):
    def gh(self, revert_rows=(), bug_rows=(), merged="2026-11-20T00:00:00Z", fail=False):
        def search(cmd):
            if fail:
                return 1, "", "gh: not logged in"
            return 0, json.dumps(list(revert_rows) if "prs" in cmd else list(bug_rows)), ""
        return FakeRun({"gh pr view": {"mergedAt": merged}, "gh search": search})

    def test_revert_or_bug_within_14_days_counts(self):
        ledger = [accepted(1, "e1", pr="o/r#5"), accepted(2, "e2", pr="o/r#6")]
        run = self.gh(bug_rows=[{"createdAt": "2026-11-22T00:00:00Z"}])
        out = sc.scorecard(ledger, [], POLICY, CFG, NOW, 7 * 86400, run=run)
        c = out["profiles"]["personal"]["current"]
        self.assertEqual((c["escaped_defects"], c["escaped_checked"]), (2, 2))
        late = self.gh(bug_rows=[{"createdAt": "2026-12-30T00:00:00Z"}])
        self.assertEqual(sc.scorecard(ledger, [], POLICY, CFG, NOW, 7 * 86400, run=late)["profiles"]["personal"]["current"]["escaped_defects"], 0)

    def test_gh_failure_is_no_data_not_zero(self):
        out = sc.scorecard([accepted(1, "e1", pr="o/r#5")], [], POLICY, CFG, NOW, 7 * 86400, run=self.gh(fail=True))
        c = out["profiles"]["personal"]["current"]
        self.assertIsNone(c["escaped_defects"])
        self.assertEqual(c["escaped_checked"], 0)

    def test_unmerged_pr_is_unknown(self):
        out = sc.scorecard([accepted(1, "e1", pr="o/r#5")], [], POLICY, CFG, NOW, 7 * 86400, run=self.gh(merged=None))
        self.assertIsNone(out["profiles"]["personal"]["current"]["escaped_defects"])


if __name__ == "__main__":
    unittest.main()
