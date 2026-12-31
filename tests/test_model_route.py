import json
import os
import tempfile
import unittest

from conductor_orca import jev, model_route, quota

RULES = quota.load_rules()
POLICY = {"jev": {"min_confidence": 0.7,
                  "decides": ["lane", "role", "model_route"],
                  "never_decides": ["acceptance", "merge", "high-risk", "provider policy"]}}
BASE_TASK = {"id": "T-route", "role": "implement", "tier": "M", "tags": ["backend"],
             "summary": "fix the retry loop", "send_backs": 0}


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
        self.assertEqual(set(q["model_route"]["criteria"]), {"gpt-6.2-sol", "claude-sonnet-5-6", "claude-opus-5-6"})
        self.assertEqual(q["high_risk"]["type"], "noul")
        self.assertEqual(seen[0]["purpose"], "model_route")
        self.assertEqual(seen[0]["state"]["default"], "gpt-6.2-sol")

    def test_clean_decision_does_not_escalate(self):
        got = self.route()
        self.assertEqual((got["choice"], got["confidence"], got["escalate_to"]), ("gpt-6.2-sol", 0.9, None))
        self.assertEqual(got["selector"], "openai-codex/gpt-6.2-sol:high")
        self.assertEqual(got["risk_flags"], [])
        self.assertEqual(model_route.exit_code(got), 0)

    def assertEscalates(self, got, reason):
        self.assertEqual(got["escalate_to"], "owner")
        self.assertIn(reason, got["escalation_reasons"])
        self.assertEqual(model_route.exit_code(got), model_route.EXIT_ESCALATE)

    def assertRefused(self, got, reason):
        self.assertIsNone(got["escalate_to"])
        self.assertIn(reason, got["refusal_reasons"])
        self.assertEqual(model_route.exit_code(got), 2)

    def test_auto_default_on_low_confidence(self):
        got = self.route(confidence=0.69)
        self.assertEqual(model_route.exit_code(got), 0)
        self.assertTrue(got["auto_default"])
        self.assertEqual(got["auto_default_reasons"], ["low_confidence"])
        self.assertEqual(got["jev_choice"], "gpt-6.2-sol")
        self.assertEqual(got["selector"], "openai-codex/gpt-6.2-sol:high")
        self.assertFalse(self.route(confidence=0.7).get("auto_default", False))

    def test_high_risk_by_tag_or_by_jev(self):
        self.assertEscalates(self.route(task={"tags": ["backend", "auth"]}), "high_risk")
        self.assertEscalates(self.route(task={"high_risk": True}), "high_risk")
        self.assertEscalates(self.route(risk=0.8), "high_risk")

    def test_auto_default_never_masks_high_risk(self):
        got = self.route(confidence=0.64, risk=0.8)
        self.assertEqual(model_route.exit_code(got), model_route.EXIT_ESCALATE)
        self.assertIn("high_risk", got["risk_flags"])
        self.assertEqual(got["escalate_to"], "owner")
        self.assertFalse(got.get("auto_default", False))

    def test_cross_family_review_impossible(self):
        got = self.route(task={"role": "review", "tags": [], "writer_model": None}, choice="gpt-6.3-astra")
        self.assertRefused(got, "cross_family_impossible")

    def test_same_family_recommendation_uses_independent_table_default(self):
        got = self.route(task={"role": "review", "tags": [], "writer_model": "anthropic/claude-sonnet-5-6:high"},
                         choice="claude-opus-5-6")  # Jev picked the writer's own family
        self.assertEqual(model_route.exit_code(got), 0)
        self.assertEqual(got["choice"], "gpt-6.3-astra")
        self.assertTrue(got["auto_default"])

    def test_context_over_pool_limit(self):
        got = self.route(task={"context_tokens": 1100000})
        self.assertEqual(model_route.exit_code(got), 11)
        self.assertIsNone(got["escalate_to"])
        self.assertIn("context_over_pool_limit", got["refusal_reasons"])
        self.assertIn("needs_split", got["risk_flags"])
        self.assertEqual(model_route.exit_code(self.route(task={"context_tokens": 300000,
                                                               "native_pool_available": False})), 0)

    def test_budget_exceeded_refuses_but_quota_hint_does_not_block_live_gate(self):
        self.assertRefused(self.route(task={"budget_exceeded": True}), "budget_exceeded")
        self.assertEqual(model_route.exit_code(self.route(task={"pools_low": True})), 0)

    def test_owner_only_tags_are_not_technical_routes(self):
        for tag in ("new_permission", "prod", "waive_review"):
            with self.subTest(tag=tag):
                got = self.route(task={"tags": [tag]}, confidence=0.64)
                self.assertEscalates(got, tag)
                self.assertEqual(got["escalate_to"], "owner")
                self.assertFalse(got.get("auto_default", False))

    def test_history_keeps_owner_risk_flags_but_never_a_review_waiver(self):
        old = {"id": "T-old", "role": "review", "writer_model": "anthropic/claude-sonnet-5-6:high",
               "tags": ["waive_review", "prod", "security"]}
        model_route.route(old, RULES, POLICY, ask=fake_ask(), log_path=self.log, profile="p", item=1)
        for task in ({}, {"id": "T-new", "role": "review"}, {"id": "T-old", "role": "review"}):
            with self.subTest(task=task):
                self.assertEqual(model_route.OWNER_FLAGS & model_route.audit_history(task, "p", 1, self.log)[1],
                                 {"prod", "high_risk"})
        flags = model_route.audit_history(old, "p", 1, self.log)[1]
        self.assertIn("waive_review", flags)        # this task asks for it itself
        for profile, item in (("p", 2), ("q", 1)):
            with self.subTest(profile=profile, item=item):
                self.assertEqual(model_route.audit_history(old, profile, item, self.log)[:2], (None, {"waive_review"}))

    def test_new_permission_history_matches_lineage_or_id_or_current_task_tag(self):
        source = dict(BASE_TASK, id="T-source", lineage="shared", tags=["new_permission"])
        model_route.route(source, RULES, POLICY, ask=fake_ask(), log_path=self.log, profile="p", item=1)
        for scope, change, code in (
            ("other lineage", {"id": "T-peer", "lineage": "other"}, 0),
            ("same lineage", {"id": "T-peer", "lineage": "shared"}, 4),
            ("same id", {"id": "T-source", "lineage": "other"}, 4),
            ("own tag", {"id": "T-peer", "lineage": "other", "tags": ["new_permission"]}, 4),
        ):
            with self.subTest(scope=scope):
                got = model_route.route(dict(BASE_TASK, **change), RULES, POLICY, ask=fake_ask(),
                                        log_path=self.log, profile="p", item=1, persist=code == 0)
                self.assertEqual(model_route.exit_code(got), code, got)
                if code == 0:
                    with open(self.log) as handle:
                        row = [json.loads(line) for line in handle][-1]
                    self.assertEqual(row.get("history_flags_not_inherited"), ["new_permission"])
                    self.assertNotIn("new_permission", row["risk_flags"])
                else:
                    self.assertEscalates(got, "new_permission")
                    self.assertNotIn("history_flags_not_inherited", got)

    def test_new_permission_history_identityless_legacy_row_applies_item_wide(self):
        source = {"role": "implement", "tier": "M", "tags": ["new_permission"]}
        model_route.route(source, RULES, POLICY, ask=fake_ask(), log_path=self.log, profile="p", item=1)
        got = model_route.route(BASE_TASK, RULES, POLICY, ask=fake_ask(), log_path=self.log, profile="p", item=1)
        self.assertEscalates(got, "new_permission")
        self.assertNotIn("history_flags_not_inherited", got)

    def test_new_permission_history_applies_to_identityless_current_task(self):
        source = dict(BASE_TASK, lineage="source", tags=["new_permission"])
        model_route.route(source, RULES, POLICY, ask=fake_ask(), log_path=self.log, profile="p", item=1)
        for identity in ({}, {"id": 5}, {"id": ["x"]}, {"id": "  "}):
            with self.subTest(identity=identity):
                got = model_route.route({"role": "implement", **identity}, RULES, POLICY, ask=fake_ask(),
                                        log_path=self.log, profile="p", item=1, persist=False)
                self.assertEscalates(got, "new_permission")
                self.assertNotIn("history_flags_not_inherited", got)

    def test_new_permission_history_applies_without_valid_audited_id(self):
        for invalid_id in (5, ["x"], "  "):
            with self.subTest(invalid_id=invalid_id):
                self.set_route_history({"role": "implement", "id": invalid_id}, ["new_permission"])
                got = model_route.route(BASE_TASK, RULES, POLICY, ask=fake_ask(), log_path=self.log,
                                        profile="p", item=1, persist=False)
                self.assertEscalates(got, "new_permission")

    def set_route_history(self, task, flags):
        row = dict(schema=1, question="model_route", profile="p", item=1, task=task, role=task["role"],
                   risk_flags=flags)
        with open(self.log, "w", encoding="utf-8") as handle:
            print(json.dumps(row), file=handle)

    def test_malformed_audited_lineage_does_not_refuse_routing(self):
        for lineage, flags in (("", []), (None, ["new_permission"]), (7, ["new_permission"])):
            with self.subTest(lineage=lineage, flags=flags):
                self.set_route_history({"role": "review", "id": "other", "lineage": lineage}, flags)
                got = model_route.route(BASE_TASK, RULES, POLICY, ask=fake_ask(), log_path=self.log,
                                        profile="p", item=1, persist=False)
                if flags:
                    self.assertEscalates(got, "new_permission")
                else:
                    self.assertEqual(model_route.exit_code(got), 0)

    def test_auto_default_on_deviation_from_rule_table(self):
        got = self.route(choice="claude-sonnet-5-6")
        self.assertEqual(model_route.exit_code(got), 0)
        self.assertTrue(got["auto_default"])
        self.assertEqual(got["auto_default_reasons"], ["deviates_from_table"])
        self.assertEqual((got["choice"], got["jev_choice"]), ("gpt-6.2-sol", "claude-sonnet-5-6"))

    def test_auto_default_uses_opus_after_two_send_backs(self):
        got = self.route(task={"send_backs": 2}, choice="gpt-6.2-sol")
        self.assertEqual(model_route.exit_code(got), 0)
        self.assertTrue(got["auto_default"])
        self.assertIn("sent_back_twice", got["auto_default_reasons"])
        self.assertEqual((got["selector"], got["jev_choice"]), ("anthropic/claude-opus-5-6:high", "gpt-6.2-sol"))

    def test_jev_failure_refuses_instead_of_requesting_owner_approval(self):
        got = self.route(error="System One HTTP 500")
        self.assertRefused(got, "jev_unavailable")
        self.assertEqual((got["choice"], got["confidence"]), ("gpt-6.2-sol", None))

    def test_choice_outside_the_options_is_not_used(self):
        got = self.route(choice="grok-5")
        self.assertRefused(got, "invalid_choice")
        self.assertEqual(got["choice"], "gpt-6.2-sol")

    def test_policy_must_list_model_route_in_jev_decides(self):
        policy = {"jev": dict(POLICY["jev"], decides=["lane"])}
        self.assertRefused(self.route(policy=policy), "jev_not_authorized_by_policy")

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
        self.assertEqual([x["escalate_to"] for x in lines], [None, None, None])
        self.assertEqual(lines[2]["refusal_reasons"], ["jev_unavailable"])
        self.assertEqual(lines[1]["auto_default_reasons"], ["low_confidence"])
        for line in lines:
            self.assertEqual(line["question"], "model_route")
            self.assertIn("ts", line)
            self.assertIn("task", line)


if __name__ == "__main__":
    unittest.main()
