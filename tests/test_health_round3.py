"""Third-round regressions, exercised through the digest entry points with ordinary synthetic fixtures."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

from conductor_orca import health_digest as hd
from conductor_orca import redact
from tests.health_fixtures import CFG, NOW, FakeRun, base_inputs, item, line

POLICY = {"profiles": {"personal": {"company": "personal", "status": "active", "bot": "Nick"}}}


def run_main(inputs, *argv):
    """The real daily-digest main(): argument parsing, run_digest, projection, rendering."""
    out = io.StringIO()
    with mock.patch.object(hd, "gather", return_value=inputs), mock.patch.object(hd, "load_policy", return_value=POLICY), \
            mock.patch.object(hd, "scan_profiles", return_value=POLICY["profiles"]), \
            mock.patch.object(hd, "load_config", return_value=CFG), \
            redirect_stdout(out):
        code = hd.main(list(argv))
    return code, out.getvalue()


def personal_question_inputs(question):
    return base_inputs(items={"personal": [item(5, status="needs_you", question=question)], "__nho__": []})


class QuotedCredentialValues(unittest.TestCase):
    PRE, SUF = "SYNTHETIC_PREFIX", "SYNTHETIC_SUFFIX"

    def fixtures(self):
        escaped = json.dumps({"token": self.PRE + '"' + self.SUF})
        return {
            "escaped quote in JSON": escaped,
            "escaped backslash then quote": json.dumps({"password": self.PRE + '\\"' + self.SUF}),
            "trailing backslash value": json.dumps({"api_key": self.PRE + "\\"}) + " ok",
            "JSON inside JSON": json.dumps({"payload": escaped}),
            "JSON inside JSON inside JSON": json.dumps(json.dumps({"payload": escaped})),
            "single quoted with escaped quote": "secret='%s\\'%s' tail" % (self.PRE, self.SUF),
            "double quoted with spaces": 'password="%s %s"' % (self.PRE, self.SUF),
        }

    def assert_hidden(self, text, label):
        for needle in (self.PRE, self.SUF):
            self.assertNotIn(needle, text, label)

    def test_sanitize_consumes_the_whole_quoted_value_and_is_stable_when_repeated(self):
        for label, case in self.fixtures().items():
            with self.subTest(label):
                once = redact.sanitize(case)
                self.assert_hidden(once, label)
                self.assertEqual(redact.sanitize(once), once)
                self.assertEqual(redact.sanitize(redact.sanitize(once)), once)

    def test_text_after_a_quoted_credential_is_kept(self):
        out = redact.sanitize('{"token": "a\\"b", "note": "kept"} and password=x ok')
        self.assertIn('"note": "kept"', out)
        self.assertTrue(out.endswith("ok"))

    def test_unterminated_quote_fails_closed(self):
        self.assert_hidden(redact.sanitize('token="%s %s' % (self.PRE, self.SUF)), "unterminated")

    def test_daily_digest_never_prints_the_credential_in_any_format(self):
        for label, case in self.fixtures().items():
            for argv in ((), ("--format", "plain"), ("--json",), ("--json", "--format", "plain")):
                with self.subTest(label, argv=argv):
                    code, out = run_main(personal_question_inputs(case), *argv)
                    self.assertEqual(code, 0)
                    self.assert_hidden(out, label)
                    self.assertIn("[đã ẩn]", out)

    def test_digest_error_channel_hides_escaped_credentials(self):
        err = io.StringIO()
        from contextlib import redirect_stderr
        case = self.fixtures()["escaped quote in JSON"]
        with mock.patch.object(hd, "run_digest", side_effect=ValueError(case)), redirect_stderr(err):
            self.assertEqual(hd.main([]), 2)
        self.assert_hidden(err.getvalue(), "stderr")


class L3RepairedEvidence(unittest.TestCase):
    def stage(self, ledger, items=None):
        inputs = base_inputs(items={"personal": items or [item(9)], "__nho__": []}, ledger=ledger)
        tasks, _ = hd.build_tasks(inputs, CFG, NOW, FakeRun())
        return [s for s in tasks[0]["view"]["stages"] if s["label"].startswith("Test")][0]

    def old_implement(self, **tests):
        return line(item=9, dispatch="c1", subtask="S", attempt=1, hours=4, tests=dict({"red": True, "green": True}, **tests))

    def test_newer_verifier_pass_supersedes_older_l2_and_l3_failure_of_the_same_work(self):
        ledger = [line(item=9, dispatch="p", role="plan"), self.old_implement(verify="fail", e2e="fail"),
                  line(item=9, dispatch="v1", role="verify", subtask="S", attempt=2, hours=1, tests={"verify": "pass", "e2e": "pass"})]
        test = self.stage(ledger)
        self.assertEqual(test["sym"], "☑", test)
        self.assertIn("L2✓ L3✓", test["label"])

    def test_the_same_through_the_json_entry_point(self):
        ledger = [line(item=9, dispatch="p", role="plan"), self.old_implement(verify="fail", e2e="fail"),
                  line(item=9, dispatch="v1", role="verify", subtask="S", attempt=2, hours=1, tests={"verify": "pass", "e2e": "pass"})]
        code, out = run_main(base_inputs(items={"personal": [item(9)], "__nho__": []}, ledger=ledger), "--json")
        self.assertEqual(code, 0)
        stages = json.loads(out)["tasks"][0]["stages"]
        test = [s for s in stages if s["label"].startswith("Test")][0]
        self.assertEqual(test["reason"], None)
        self.assertIn("L3✓", test["label"])

    def test_independent_failing_subtask_keeps_the_stage_red(self):
        ledger = [line(item=9, dispatch="p", role="plan"), self.old_implement(verify="fail", e2e="fail"),
                  line(item=9, dispatch="c2", subtask="T", hours=3, tests={"red": True, "green": True, "e2e": "fail"}),
                  line(item=9, dispatch="v1", role="verify", subtask="S", attempt=2, hours=1, tests={"verify": "pass", "e2e": "pass"})]
        test = self.stage(ledger)
        self.assertEqual(test["sym"], "✗")
        self.assertEqual(test["reason"], "L3 đỏ")
        self.assertIn("L2✓", test["label"])

    def test_a_genuinely_newer_l3_failure_still_fails(self):
        ledger = [line(item=9, dispatch="p", role="plan"),
                  line(item=9, dispatch="c1", subtask="S", hours=5, tests={"red": True, "green": True, "e2e": "pass"}),
                  line(item=9, dispatch="v1", role="verify", subtask="S", attempt=2, hours=1, tests={"verify": "pass", "e2e": "fail"})]
        test = self.stage(ledger)
        self.assertEqual(test["sym"], "✗")
        self.assertEqual(test["reason"], "L3 đỏ")

    def test_an_older_l3_pass_does_not_hide_a_newer_failure_of_the_same_work_on_a_later_attempt(self):
        ledger = [line(item=9, dispatch="p", role="plan"),
                  line(item=9, dispatch="c1", subtask="S", attempt=1, hours=5, tests={"red": True, "green": True, "e2e": "pass"}),
                  line(item=9, dispatch="c2", subtask="S", attempt=2, hours=2, tests={"red": True, "green": True, "e2e": "fail"})]
        self.assertEqual(self.stage(ledger)["reason"], "L3 đỏ")


if __name__ == "__main__":
    unittest.main()
