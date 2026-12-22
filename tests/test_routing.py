import json
import unittest

from conductor_orca import quota, routing
from tests.quota_fixtures import clone

RULES = quota.load_rules()


def route(role, **task):
    return routing.default_route(dict(task, role=role), RULES)


class PlanTest(unittest.TestCase):
    def test_fable_for_architecture_new_design_ambiguous_multi_service(self):
        for tag in ("architecture", "new_design", "ambiguous", "multi_service"):
            with self.subTest(tag=tag):
                got = route("plan", tier="M", tags=[tag])
                self.assertEqual((got["model"], got["selector"]), ("claude-fable-5-2", "anthropic/claude-fable-5-2:high"))

    def test_fable_for_l_tier_with_astra_reviewing_the_plan(self):
        got = route("plan", tier="L")
        self.assertEqual(got["model"], "claude-fable-5-2")
        self.assertEqual(got["plan_reviewer"], "openai-codex/gpt-6.3-astra:high")
        for level, reviewer in (("xhigh", "high"), ("max", "high"), ("low", "low")):
            self.assertEqual(route("plan", tier="L", level=level)["plan_reviewer"], "openai-codex/gpt-6.3-astra:" + reviewer)

    def test_astra_resolves_to_63_and_62_is_no_longer_offered(self):
        astra = [key for key in RULES["models"] if key.endswith("-astra")]
        self.assertEqual(astra, ["gpt-6.3-astra"])
        self.assertEqual((RULES["models"]["gpt-6.3-astra"]["native"], RULES["models"]["gpt-6.3-astra"]["devin"]),
                         ("openai-codex/gpt-6.3-astra", "devin/gpt-6-3-astra"))
        for role in ("plan", "review", "security"):
            self.assertIn("gpt-6.3-astra", RULES["roles"][role]["options"])
        self.assertNotRegex(json.dumps(RULES), r"6[.-]2-astra")
        for selector in ("openai-codex/gpt-6.2-astra:high", "devin/gpt-6-2-astra:high"):
            self.assertIsNone(routing.model_key(selector, RULES))

    def test_fable_when_context_is_over_272k(self):
        got = route("plan", tier="S", context_tokens=300000)
        self.assertEqual(got["model"], "claude-fable-5-2")
        self.assertIn("context_over_devin_limit", got["flags"])

    def test_astra_for_scoped_s_and_m(self):
        for tier in ("S", "M"):
            got = route("plan", tier=tier, tags=["scoped"])
            self.assertEqual(got["fallback_chain"], ["openai-codex/gpt-6.3-astra:high", "devin/gpt-6-3-astra:high"])
            self.assertNotIn("plan_reviewer", got)


class ImplementTest(unittest.TestCase):
    def test_sol_for_clear_spec_backend_algorithm_bugfix_and_large_context(self):
        for tags in (["clear_spec", "tests_oracle"], ["backend"], ["algorithm"], ["bugfix"]):
            with self.subTest(tags=tags):
                self.assertEqual(route("implement", tier="M", tags=tags)["model"], "gpt-6.2-sol")
        self.assertEqual(route("implement", tier="S", context_tokens=400000)["model"], "gpt-6.2-sol")

    def test_sonnet_for_routine_ui_docs_small_files(self):
        for tags in (["ui"], ["docs"], ["routine"], ["many_small_files"]):
            with self.subTest(tags=tags):
                self.assertEqual(route("implement", tier="S", tags=tags)["model"], "claude-sonnet-5-6")
        self.assertEqual(route("implement", tier="S")["model"], "claude-sonnet-5-6")

    def test_opus_for_hard_l_cross_module_or_two_send_backs(self):
        self.assertEqual(route("implement", tier="L", tags=["ambiguous"])["model"], "claude-opus-5-6")
        self.assertEqual(route("implement", tier="L", tags=["hard"])["model"], "claude-opus-5-6")
        self.assertEqual(route("implement", tier="M", tags=["cross_module_refactor"])["model"], "claude-opus-5-6")
        got = route("implement", tier="S", tags=["ui"], send_backs=2)
        self.assertEqual(got["model"], "claude-opus-5-6")
        self.assertIn("sent_back_twice", got["flags"])

    def test_plain_l_tier_defaults_to_sol(self):
        self.assertEqual(route("implement", tier="L")["model"], "gpt-6.2-sol")

    def test_fallback_is_devin_same_model(self):
        got = route("implement", tier="M", tags=["backend"])
        self.assertEqual(got["fallback_chain"], ["openai-codex/gpt-6.2-sol:high", "devin/gpt-6-2-sol:high"])


class GptOutFlipTest(unittest.TestCase):
    """Owner 238/e5028: with GPT out, writer roles take a fixed Claude model."""

    def flip(self, role, **task):
        got = routing.flip_route(dict(task, role=role), RULES)
        return got and got["model"]

    def test_writers_take_sonnet_and_opus_for_l_or_hard_work(self):
        for role in ("implement", "debug", "research", "mechanical"):
            with self.subTest(role=role):
                self.assertEqual(self.flip(role, tier="M", tags=["backend"]), "claude-sonnet-5-6")
                for task in (dict(tier="L"), dict(tags=["hard"]), dict(tags=["ambiguous"]),
                             dict(tags=["cross_module_refactor"]), dict(send_backs=2)):
                    self.assertEqual(self.flip(role, **task), "claude-opus-5-6", task)

    def test_architecture_plans_take_fable_and_plain_plans_sonnet(self):
        for task in (dict(tags=["architecture"]), dict(tags=["new_design"]), dict(tier="L"),
                     dict(context_tokens=300000)):
            self.assertEqual(self.flip("plan", **task), "claude-fable-5-2", task)
        self.assertEqual(self.flip("plan", tier="M", tags=["scoped"]), "claude-sonnet-5-6")

    def test_independent_roles_and_chores_never_flip(self):
        for role in ("review", "verify", "security", "chore"):
            self.assertIsNone(self.flip(role), role)

    def test_the_selector_keeps_the_level_and_stays_claude(self):
        got = routing.flip_route({"role": "implement", "level": "medium"}, RULES)
        self.assertEqual(got["selector"], "anthropic/claude-sonnet-5-6:medium")
        self.assertEqual(got["fallback_chain"],
                         ["anthropic/claude-sonnet-5-6:medium", "devin/claude-sonnet-5-6:medium"])


class OtherRolesTest(unittest.TestCase):
    def test_debug_research_are_sol_and_mechanical_is_terra(self):
        self.assertEqual(route("debug")["model"], "gpt-6.2-sol")
        self.assertEqual(route("research")["model"], "gpt-6.2-sol")
        self.assertEqual(route("mechanical")["selector"], "openai-codex/gpt-6.1-terra:high")

    def test_chore_chain_is_minimax_then_devin_haiku_never_codex(self):
        got = route("chore")
        self.assertEqual(got["selector"], "minimax-code/MiniMax-M4:high")
        # review round 2: Flash comes back in the role-aware gate chain (M4-specific error); the omp fallbackChains keep
        # M4 -> Haiku only, because omp chains are not role-specific and policy-check forbids MiniMax as their target
        self.assertEqual(got["fallback_chain"], ["minimax-code/MiniMax-M4:high", "minimax-code/MiniMax-M3.1-Flash:high",
                                                 "devin/claude-haiku-5-5:high"])
        self.assertFalse(any(s.startswith("openai-codex/") for s in got["fallback_chain"]))


class IndependenceTest(unittest.TestCase):
    def test_review_and_verify_are_always_the_other_family(self):
        cases = [("review", "anthropic/claude-sonnet-5-6:high", "gpt-6.3-astra"),
                 ("review", "devin/gpt-6-2-sol:high", "claude-opus-5-6"),
                 ("review", "openai-codex/gpt-6.2-sol:high", "claude-opus-5-6"),
                 ("verify", "devin/claude-opus-5-6:high", "gpt-6.2-sol"),
                 ("verify", "gpt-6.2-sol", "claude-sonnet-5-6"),
                 ("security", "anthropic/claude-opus-5-6:high", "gpt-6.3-astra")]
        for role, writer, expected in cases:
            with self.subTest(role=role, writer=writer):
                got = route(role, writer_model=writer)
                self.assertEqual(got["model"], expected)
                self.assertNotEqual(got["family"], routing.family_of(writer, RULES))

    def test_independent_roles_need_the_writer_model(self):
        got = route("review")
        self.assertIn("writer_unknown", got["flags"])
        self.assertIn("cross_family_impossible", got["flags"])

    def test_cross_family_impossible_is_flagged(self):
        rules = clone(RULES)
        rules["roles"]["review"]["options"] = {"gpt-6.3-astra": "only GPT available"}
        got = routing.default_route({"role": "review", "writer_model": "openai-codex/gpt-6.2-sol"}, rules)
        self.assertIn("cross_family_impossible", got["flags"])

    def test_family_of_reads_devin_spelling(self):
        self.assertEqual(routing.family_of("devin/gpt-6-2-sol:high", RULES), "gpt")
        self.assertEqual(routing.family_of("devin/claude-haiku-5-5", RULES), "claude")
        self.assertEqual(routing.family_of("minimax-code/MiniMax-M4", RULES), "minimax")
        self.assertIsNone(routing.family_of("xai/grok-5", RULES))


class ContextLimitTest(unittest.TestCase):
    def test_over_devin_272k_means_native_only(self):
        got = route("implement", tier="M", tags=["backend"], context_tokens=272001)
        self.assertIn("context_over_devin_limit", got["flags"])
        self.assertEqual(got["fallback_chain"], ["openai-codex/gpt-6.2-sol:high"])

    def test_over_model_limit_must_be_split(self):
        got = route("implement", tier="L", tags=["backend"], context_tokens=600000)
        self.assertIn("context_over_model_limit", got["flags"])
        self.assertIn("needs_split", got["flags"])

    def test_at_the_limit_is_fine(self):
        self.assertEqual(route("implement", tier="M", tags=["backend"], context_tokens=272000)["flags"], [])

    def test_unknown_role_is_refused(self):
        with self.assertRaises(routing.RouteError):
            route("merge")


class Claude56Test(unittest.TestCase):
    """Item 415: Opus/Sonnet 5.6 replace 5.5; Haiku stays 5.5 (no Haiku 5.6 exists); Fable stays 5.2."""

    def test_opus_and_sonnet_resolve_to_5_6_native_and_devin(self):
        for kind, task in (("opus", dict(tier="L", tags=["hard"])), ("sonnet", dict(tier="S", tags=["ui"]))):
            with self.subTest(kind=kind):
                got = route("implement", **task)
                self.assertEqual(got["model"], "claude-%s-5-6" % kind)
                self.assertEqual(got["selector"], "anthropic/claude-%s-5-6:high" % kind)
                self.assertEqual(got["fallback_chain"],
                                 ["anthropic/claude-%s-5-6:high" % kind, "devin/claude-%s-5-6:high" % kind])

    def test_review_of_a_gpt_writer_goes_to_opus_5_6(self):
        got = route("review", writer_model="openai-codex/gpt-6.2-sol:high")
        self.assertEqual(got["selector"], "anthropic/claude-opus-5-6:high")

    def test_opus_and_sonnet_5_5_are_no_longer_offered(self):
        import json
        text = json.dumps(RULES)
        for old in ("claude-opus-5-5", "claude-sonnet-5-5"):
            self.assertNotIn(old, text)
            with self.assertRaises(KeyError):
                routing.selector_for(old, RULES)

    def test_haiku_5_5_and_fable_5_2_are_unchanged(self):
        self.assertEqual(routing.selector_for("claude-haiku-5-5", RULES), "anthropic/claude-haiku-5-5:high")
        self.assertEqual(RULES["models"]["claude-haiku-5-5"]["devin"], "devin/claude-haiku-5-5")
        self.assertNotIn("claude-haiku-5-6", RULES["models"])
        self.assertEqual(routing.selector_for("claude-fable-5-2", RULES), "anthropic/claude-fable-5-2:high")


if __name__ == "__main__":
    unittest.main()
