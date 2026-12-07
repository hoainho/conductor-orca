import json
import os
import tempfile
import unittest

from conductor_orca import jev, model_route, quota

RULES = quota.load_rules()
POLICY = {"jev": {"min_confidence": 0.7,
                  "decides": ["lane", "role", "model_route"],
                  "never_decides": ["acceptance", "merge", "high-risk", "provider policy"]}}
BASE_TASK = {"role": "implement", "tier": "M", "tags": ["backend"], "summary": "fix the retry loop", "send_backs": 0}


def fake_ask(choice="gpt-6.2-sol", confidence=0.9, risk=0.1, error=None, seen=None):
    def ask(questions, state=None, profile=None, item=None, purpose=None, **kw):
        if seen is not None:
            seen.append({"questions": questions, "state": state, "purpose": purpose})
        if error:
            raise jev.JevError(error)
        return {"answers": {"model_route": {"type": "choice", "choice": choice, "confidence": confidence},
                            "high_risk": {"type": "noul", "noul": risk}}}
    return ask


class ModelRouteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.tmp.name, "route-decisions.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def route(self, task=None, policy=POLICY, **ask_kw):
        return model_route.route(dict(BASE_TASK, **(task or {})), RULES, policy, ask=fake_ask(**ask_kw),
                                 log_path=self.log)

    def test_question_is_a_conductor_judge_choice_with_criteria(self):
        seen = []
        model_route.route(BASE_TASK, RULES, POLICY, ask=fake_ask(seen=seen), log_path=self.log)
        q = seen[0]["questions"]
        self.assertEqual(set(q), {"model_route", "high_risk"})
        self.assertEqual(q["model_route"]["type"], "choice")
        self.assertEqual(set(q["model_route"]["criteria"]), {"gpt-6.2-sol", "claude-sonnet-5-5", "claude-opus-5-5"})
        self.assertEqual(q["high_risk"]["type"], "noul")
        self.assertEqual(seen[0]["purpose"], "model_route")
        self.assertEqual(seen[0]["state"]["default"], "gpt-6.2-sol")

    def test_clean_decision_does_not_escalate(self):
        got = self.route()
        self.assertEqual((got["choice"], got["confidence"], got["escalate_to_nho"]), ("gpt-6.2-sol", 0.9, False))
        self.assertEqual(got["selector"], "openai-codex/gpt-6.2-sol:high")
        self.assertEqual(got["risk_flags"], [])
        self.assertEqual(model_route.exit_code(got), 0)

    def assertEscalates(self, got, reason):
        self.assertTrue(got["escalate_to_nho"], got)
        self.assertIn(reason, got["escalation_reasons"])
        self.assertEqual(model_route.exit_code(got), model_route.EXIT_ESCALATE)

    def test_low_confidence(self):
        self.assertEscalates(self.route(confidence=0.69), "low_confidence")
        self.assertFalse(self.route(confidence=0.7)["escalate_to_nho"])

    def test_high_risk_by_tag_or_by_jev(self):
        self.assertEscalates(self.route(task={"tags": ["backend", "auth"]}), "high_risk")
        self.assertEscalates(self.route(task={"high_risk": True}), "high_risk")
        self.assertEscalates(self.route(risk=0.8), "high_risk")

    def test_cross_family_review_impossible(self):
        got = self.route(task={"role": "review", "tags": [], "writer_model": None}, choice="gpt-6.2-astra")
        self.assertEscalates(got, "cross_family_impossible")
        got = self.route(task={"role": "review", "tags": [], "writer_model": "anthropic/claude-sonnet-5-5:high"},
                         choice="claude-opus-5-5")  # Jev picked the writer's own family
        self.assertEscalates(got, "cross_family_impossible")

    def test_context_over_pool_limit(self):
        self.assertEscalates(self.route(task={"context_tokens": 600000}), "context_over_pool_limit")
        got = self.route(task={"context_tokens": 300000, "native_pool_available": False})
        self.assertEscalates(got, "context_over_pool_limit")
        self.assertFalse(self.route(task={"context_tokens": 300000})["escalate_to_nho"])

    def test_budget_exceeded_or_all_pools_low(self):
        self.assertEscalates(self.route(task={"budget_exceeded": True}), "budget_or_pools_low")
        self.assertEscalates(self.route(task={"pools_low": True}), "budget_or_pools_low")

    def test_deviation_from_rule_table(self):
        got = self.route(choice="claude-sonnet-5-5")
        self.assertEscalates(got, "deviates_from_default")
        self.assertEqual((got["choice"], got["default"]), ("claude-sonnet-5-5", "gpt-6.2-sol"))

    def test_sent_back_twice(self):
        self.assertEscalates(self.route(task={"send_backs": 2}, choice="claude-opus-5-5"), "sent_back_twice")

    def test_jev_failure_falls_back_to_the_table_and_escalates(self):
        got = self.route(error="System One HTTP 500")
        self.assertEscalates(got, "jev_unavailable")
        self.assertEqual((got["choice"], got["confidence"]), ("gpt-6.2-sol", None))

    def test_choice_outside_the_options_is_not_used(self):
        got = self.route(choice="grok-5")
        self.assertEscalates(got, "invalid_choice")
        self.assertEqual(got["choice"], "gpt-6.2-sol")

    def test_policy_must_list_model_route_in_jev_decides(self):
        policy = {"jev": dict(POLICY["jev"], decides=["lane"])}
        self.assertEscalates(self.route(policy=policy), "jev_not_authorized_by_policy")

    def test_jev_never_decides_acceptance_merge_or_provider_policy(self):
        policy = {"jev": dict(POLICY["jev"], never_decides=["model_route"])}
        with self.assertRaises(model_route.RouteRefused):
            self.route(policy=policy)
        for forbidden in ("acceptance", "merge", "provider policy"):
            with self.subTest(forbidden=forbidden), self.assertRaises(model_route.RouteRefused):
                model_route.assert_jev_may_decide(forbidden, POLICY)

    def test_every_decision_is_logged(self):
        self.route()
        self.route(confidence=0.2)
        self.route(error="down")
        with open(self.log) as f:
            lines = [json.loads(line) for line in f]
        self.assertEqual(len(lines), 3)
        self.assertEqual([x["escalate_to_nho"] for x in lines], [False, True, True])
        for line in lines:
            self.assertEqual(line["question"], "model_route")
            self.assertIn("ts", line)
            self.assertIn("task", line)


if __name__ == "__main__":
    unittest.main()
