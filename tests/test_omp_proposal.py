import importlib.util
import os
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("omp_config_merge", os.path.join(ROOT, "proposals", "omp_config_merge.py"))
merge_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(merge_mod)


def fragment():
    with open(merge_mod.FRAGMENT) as f:
        return yaml.safe_load(f)


class OmpProposalTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "tests", "fixtures", "omp.yml")) as f:
            self.config = yaml.safe_load(f)
        self.config.setdefault("modelRoles", {})["judge"] = "typesafe/jev-latest"
        self.config["update"] = {"auto": True}
        self.config["retry"] = dict(self.config.get("retry") or {}, usageReservePct=15,
                                    fallbackChains={"minimax-code/*": ["openai-codex/gpt-6.1-sol:high"]})

    def test_latest_models_per_role(self):
        merged, _ = merge_mod.merge(self.config, fragment())
        roles = merged["modelRoles"]
        self.assertEqual(roles["implement"], "openai-codex/gpt-6.2-sol:high")
        self.assertEqual(roles["review"], "openai-codex/gpt-6.2-astra:high")
        self.assertEqual(roles["mechanical"], "openai-codex/gpt-6.1-terra:xhigh")
        self.assertEqual(roles["chore"], "minimax-code/MiniMax-M4:high")
        self.assertEqual(roles["judge"], "typesafe/jev-latest")  # untouched keys stay

    def test_native_to_devin_same_model_and_chore_never_codex(self):
        merged, _ = merge_mod.merge(self.config, fragment())
        chains = merged["retry"]["fallbackChains"]
        self.assertEqual(chains["openai-codex/gpt-6.2-sol"], ["devin/gpt-6-2-sol:high"])
        self.assertEqual(chains["anthropic/claude-sonnet-5-5"], ["devin/claude-sonnet-5-5:high"])
        self.assertEqual(chains["minimax-code/MiniMax-M4"], ["devin/claude-haiku-5-5:high"])  # MiniMax never a target
        self.assertNotIn("minimax-code/*", chains)
        self.assertEqual(merged["retry"]["usageReservePct"], 15)
        self.assertEqual(merge_mod.check(merged), [])

    def test_memory_model_gets_a_same_model_fallback_without_changing_role(self):
        primary = "openai-codex/gpt-6-luna"
        self.config["modelRoles"]["memory"] = f"{primary}:high"
        merged, _ = merge_mod.merge(self.config, fragment())
        self.assertEqual(merged["modelRoles"]["memory"], f"{primary}:high")
        self.assertEqual(merged["retry"]["fallbackChains"].get(primary), ["devin/gpt-6-luna:high"])
        self.assertEqual(merge_mod.check(merged), [])

    def test_memory_fallback_replaces_a_conflicting_effort_specific_chain(self):
        chains = self.config["retry"]["fallbackChains"]
        chains["openai-codex/gpt-6-luna:high"] = ["devin/gpt-6-sol:high"]
        chains["openai-codex/gpt-5.4"] = ["devin/gpt-5-4:high"]
        merged, _ = merge_mod.merge(self.config, fragment())
        chains = merged["retry"]["fallbackChains"]
        self.assertNotIn("openai-codex/gpt-6-luna:high", chains)
        self.assertEqual(chains["openai-codex/gpt-5.4"], ["devin/gpt-5-4:high"])

    def test_update_auto_is_turned_off(self):
        merged, changes = merge_mod.merge(self.config, fragment())
        self.assertIs(merged["update"]["auto"], False)
        self.assertIn("update.auto: True -> False", changes)

    def test_check_catches_codex_chore_fallback_and_family_change(self):
        bad = {"retry": {"fallbackChains": {"minimax-code/MiniMax-M4": ["openai-codex/gpt-6.1-sol:high"],
                                            "anthropic/claude-opus-5-5": ["devin/gpt-6-2-sol:high"]}},
               "update": {"auto": True}}
        problems = merge_mod.check(bad)
        self.assertEqual(len(problems), 3)

    def test_merge_never_mutates_the_input(self):
        before = yaml.safe_dump(self.config)
        merge_mod.merge(self.config, fragment())
        self.assertEqual(yaml.safe_dump(self.config), before)


if __name__ == "__main__":
    unittest.main()
