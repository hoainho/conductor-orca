import hashlib
import json
import unittest

from conductor_orca import audit
from tests.health_fixtures import NOW, FakeRun, line


def pick_ok(selector="devin/claude-opus-5-5:high", vendor="anthropic"):
    return lambda cmd: (0, json.dumps({"selector": selector, "vendor": vendor, "verdict": "selected"}), "")


def find_dispatches(want_sampled, count):
    out, n = [], 0
    while len(out) < count:
        d = "ctx_%d" % n
        if audit.sampled(d) == want_sampled:
            out.append(d)
        n += 1
    return out


class Sampling(unittest.TestCase):
    def test_deterministic_and_matches_documented_rule(self):
        for d in ("ctx_83587b35433a", "ctx_a", "x"):
            expected = int(hashlib.sha256(d.encode()).hexdigest()[:8], 16) % 5 == 0
            self.assertEqual(audit.sampled(d), expected)
            self.assertEqual(audit.sampled(d), audit.sampled(d))

    def test_rate_is_about_one_in_five(self):
        hits = sum(audit.sampled("ctx_%d" % n) for n in range(2000))
        self.assertTrue(300 < hits < 500, hits)

    def test_selection_ignores_non_delivered_and_old_lines(self):
        yes = find_dispatches(True, 2)
        no = find_dispatches(False, 2)
        ledger = [line(dispatch=yes[0], item=1), line(dispatch=yes[1], item=2, outcome="send_back"),
                  line(dispatch=no[0], item=3), line(dispatch=find_dispatches(True, 3)[2], item=4, hours=24 * 30),
                  line(dispatch=None, item=5), line(dispatch=yes[0], item=6, role="review")]
        result = audit.audit_sample(ledger, NOW, 7 * 86400, run=FakeRun({"pick": pick_ok()}))
        self.assertEqual([a["dispatch"] for a in result["audits"]], [yes[0]])
        self.assertEqual(result["delivered"], 2)
        self.assertEqual(result["skipped_without_dispatch_id"], 1)


class AuditSpec(unittest.TestCase):
    def test_spec_contents_and_third_vendor_pick_arguments(self):
        d = find_dispatches(True, 1)[0]
        ledger = [line(dispatch=d, item=7, pr="o/r#9", base_sha="aaa", head_sha="bbb", model_actual="openai-codex/gpt-6-astra"),
                  line(dispatch="rv", item=7, role="review", model_actual="devin/claude-opus-5-5"),
                  line(dispatch="vf", item=7, role="verify", model_actual="xai-oauth/grok-5")]
        run = FakeRun({"pick": pick_ok("devin/swe-2:high", "cognition")})
        spec = audit.audit_sample(ledger, NOW, 7 * 86400, run=run)["audits"][0]
        self.assertEqual(spec["diff"]["range"], "aaa..bbb")
        self.assertEqual(spec["implementer"], {"model": "openai-codex/gpt-6-astra", "vendor": "openai"})
        self.assertEqual({p["vendor"] for p in spec["previous_reviewers"]}, {"anthropic", "xai"})
        self.assertEqual(spec["reviewer_pick"]["selector"], "devin/swe-2:high")
        self.assertEqual(spec["excluded_vendors"], ["anthropic", "openai", "xai"])
        cmd = run.calls[0]
        self.assertIn("review", cmd)
        self.assertEqual(cmd[cmd.index("--against") + 1], "openai-codex/gpt-6-astra")
        self.assertEqual(sorted(cmd[i + 1] for i, c in enumerate(cmd) if c == "--exclude-vendor"), ["anthropic", "xai"])
        self.assertGreaterEqual(len(spec["criteria"]), 4)

    def test_pr_only_and_unknown_diff_are_stated_not_invented(self):
        self.assertEqual(audit.diff_range({"pr": "o/r#1"})["how"], "gh pr diff o/r#1")
        self.assertEqual(audit.diff_range({})["source"], "unknown")

    def test_pick_failure_is_reported_and_unrecognized_implementer_skips_pick(self):
        d = find_dispatches(True, 2)
        fail = lambda cmd: (2, "", json.dumps({"error": "no allowed selector"}))
        ledger = [line(dispatch=d[0], item=1), line(dispatch=d[1], item=2, model_actual="mystery-model", provider="acme")]
        run = FakeRun({"pick": fail})
        result = audit.audit_sample(ledger, NOW, 7 * 86400, run=run)
        by = {a["dispatch"]: a for a in result["audits"]}
        self.assertEqual(by[d[0]]["reviewer_pick"]["exit"], 2)
        self.assertIn("no allowed selector", by[d[0]]["reviewer_pick"]["error"])
        self.assertIn("not recognized", by[d[1]]["reviewer_pick"]["error"])
        self.assertEqual(len(run.calls), 1)
        text = audit.render(result)
        self.assertIn("KHÔNG CHỌN ĐƯỢC", text)

    def test_empty_ledger(self):
        self.assertEqual(audit.audit_sample([], NOW, 86400)["audits"], [])
        self.assertEqual(audit.audit_sample(None, NOW, 86400)["delivered"], 0)


if __name__ == "__main__":
    unittest.main()
