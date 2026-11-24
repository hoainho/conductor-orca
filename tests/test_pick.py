import unittest

from conductor_orca import picker
from tests.o2_fixtures import OMP_CONFIG, PROFILE, PROVIDERS, clone, usage


class PickTest(unittest.TestCase):
    def choose(self, role="implement", against=None, status=None, workers=None, conductor_running=None, quota=None,
               profile=None, providers=None, omp=None):
        return picker.choose(
            profile or PROFILE, role, against=against, providers=providers or PROVIDERS,
            omp_config=omp or OMP_CONFIG, status=status or {"blocked": []}, workers=workers or [],
            conductor_running=conductor_running or [],
            usage=quota or usage(("devin", .5, 2000), ("openai-codex", .8, 3000),
                                 ("anthropic", .7, 1000), ("minimax-code", .9, 4000)),
        )

    def test_prefers_more_remaining_quota_then_earlier_reset(self):
        got = self.choose(quota=usage(("devin", .4, 1000), ("openai-codex", .8, 3000),
                                      ("anthropic", .8, 2000)))
        self.assertEqual(got["selector"], "anthropic/claude-sonnet-5-5:high")
        self.assertIn("remaining=0.800", got["reasons"][-1])

    def test_model_scoped_exhausted_meter_does_not_block_provider(self):
        q = usage(("minimax-code", .9, 1000), ("devin", .5, 1000), ("openai-codex", .5, 1000))
        q["reports"][0]["limits"].append({"scope": {"modelId": "video"}, "window": {"resetsAt": 1},
                                          "amount": {"remainingFraction": 0}})
        got = self.choose(role="chore", quota=q)
        self.assertEqual(got["provider"], "minimax-code")

    def test_preference_last_and_usage_reserve_deprioritise(self):
        prov = clone(PROVIDERS)
        prov["providers"]["anthropic"]["preference"] = "last"
        got = self.choose(providers=prov, quota=usage(("devin", .5, 1000), ("openai-codex", .6, 1000),
                                                      ("anthropic", .95, 1000)))
        self.assertNotEqual(got["provider"], "anthropic")
        omp = clone(OMP_CONFIG)
        omp.setdefault("retry", {})["usageReservePct"] = 15
        got = self.choose(omp=omp, quota=usage(("devin", .05, 1000), ("openai-codex", .1, 1000),
                                               ("anthropic", .5, 1000)))
        self.assertEqual(got["provider"], "anthropic")

    def test_independence_is_model_vendor_not_access_provider(self):
        # devin/gpt-* is OpenAI, so openai-codex/gpt-* is not independent; Claude is.
        got = self.choose(role="review", against="devin/gpt-6-2-sol:high")
        self.assertEqual(got["vendor"], "anthropic")
        rejected = {x["selector"]: x["reason"] for x in got["considered"] if not x["allowed"]}
        self.assertIn("same model vendor", rejected["openai-codex/gpt-6-astra:high"])

    def test_review_and_verify_require_actual_implementer_model(self):
        for role in ("review", "verify"):
            with self.subTest(role=role), self.assertRaisesRegex(
                    picker.NoChoiceError, "actual implementer model"):
                self.choose(role=role)

    def test_actual_implementer_model_must_be_one_recognized_selector(self):
        for against in ("devin", "devin/not-a-real-model:high",
                        "devin/gpt-6-2-sol:high,anthropic/claude-sonnet-5-5:high"):
            with self.subTest(against=against), self.assertRaisesRegex(
                    picker.NoChoiceError, "recognized actual implementer model"):
                self.choose(role="review", against=against)

    def test_blocked_and_exhausted_providers_are_skipped(self):
        got = self.choose(status={"blocked": [{"provider": "openai-codex", "expired": False}]},
                          quota=usage(("devin", 0, 1000), ("openai-codex", 1, 1000),
                                      ("anthropic", .2, 1000)))
        self.assertEqual(got["provider"], "anthropic")

    def test_total_capacity_is_exit_three_condition(self):
        with self.assertRaises(picker.CapacityError):
            self.choose(workers=[{"status": "running", "provider": "devin"}] * 4)

    def test_provider_capacity_uses_orca_plus_conductor_counts(self):
        with self.assertRaises(picker.CapacityError):
            self.choose(profile=dict(PROFILE, providers_allowed=["devin"]),
                        workers=[{"status": "running", "provider": "devin"}],
                        conductor_running=[{"provider": "devin"}])

    def test_minimax_is_only_eligible_for_chore(self):
        omp = clone(OMP_CONFIG)
        omp["modelRoles"]["implement"] = "minimax-code/MiniMax-M3.1-Flash:high"
        with self.assertRaises(picker.NoChoiceError):
            self.choose(omp=omp, profile=dict(PROFILE, providers_allowed=["minimax-code"]))

    def test_vendor_mapping_for_devin_openai_selector(self):
        self.assertEqual(picker.vendor_of("devin/gpt-6-2-sol:high"), "openai")


if __name__ == "__main__":
    unittest.main()
