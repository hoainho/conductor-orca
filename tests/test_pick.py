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

    def limited(self, **limits):
        providers = clone(PROVIDERS)
        providers["limits"] = dict(providers["limits"], **limits)
        return providers

    def test_zero_total_cap_disables_host_count_but_positive_still_refuses(self):
        crowd = [{"status": "running", "provider": "devin"}] * 4
        with self.assertRaises(picker.CapacityError):
            self.choose(workers=crowd, providers=self.limited(max_workers_total=4, max_workers_per_provider=0))
        got = self.choose(workers=crowd, providers=self.limited(max_workers_total=0, max_workers_per_provider=0))
        self.assertIn("running=4/unlimited", got["reasons"][-1])
        self.assertEqual(got["capacity"]["total"], 4)

    def test_zero_provider_cap_is_independent_of_the_total_cap(self):
        only_devin = dict(PROFILE, providers_allowed=["devin"])
        running = [{"status": "running", "provider": "devin"}] * 2
        with self.assertRaises(picker.CapacityError):
            self.choose(profile=only_devin, workers=running, providers=self.limited(max_workers_per_provider=2))
        got = self.choose(profile=only_devin, workers=running,
                          providers=self.limited(max_workers_total=3, max_workers_per_provider=0))
        self.assertEqual(got["provider"], "devin")
        with self.assertRaises(picker.CapacityError):                  # total cap is still positive and reached
            self.choose(profile=only_devin, workers=running,
                        providers=self.limited(max_workers_total=2, max_workers_per_provider=0))

    def test_zero_caps_keep_provider_blocking_quota_and_independence_rules(self):
        zero = self.limited(max_workers_total=0, max_workers_per_provider=0)
        busy = [{"status": "running", "provider": "anthropic"}] * 9
        got = self.choose(providers=zero, workers=busy, status={"blocked": [{"provider": "openai-codex", "expired": False}]},
                          quota=usage(("devin", 0, 1000), ("openai-codex", 1, 1000), ("anthropic", .2, 1000)))
        self.assertEqual(got["provider"], "anthropic")                 # busy but allowed; blocked/exhausted still skipped
        with self.assertRaises(picker.NoChoiceError):
            self.choose(providers=zero, role="review")                 # actual implementer model still required
        with self.assertRaises(picker.NoChoiceError):
            self.choose(providers=zero, status={"blocked": [{"provider": p, "expired": False}
                                                           for p in ("devin", "openai-codex", "anthropic")]})

    def test_minimax_is_only_eligible_for_chore(self):
        omp = clone(OMP_CONFIG)
        omp["modelRoles"]["implement"] = "minimax-code/MiniMax-M3.1-Flash:high"
        with self.assertRaises(picker.NoChoiceError):
            self.choose(omp=omp, profile=dict(PROFILE, providers_allowed=["minimax-code"]))

    def test_vendor_mapping_for_devin_openai_selector(self):
        self.assertEqual(picker.vendor_of("devin/gpt-6-2-sol:high"), "openai")


if __name__ == "__main__":
    unittest.main()
