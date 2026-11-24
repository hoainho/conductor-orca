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

    def test_minimax_is_only_eligible_for_chore(self):
        omp = clone(OMP_CONFIG)
        omp["modelRoles"]["implement"] = "minimax-code/MiniMax-M3.1-Flash:high"
        with self.assertRaises(picker.NoChoiceError):
            self.choose(omp=omp, profile=dict(PROFILE, providers_allowed=["minimax-code"]))

    def test_vendor_mapping_for_devin_openai_selector(self):
        self.assertEqual(picker.vendor_of("devin/gpt-6-2-sol:high"), "openai")


def with_limits(**limits):
    providers = clone(PROVIDERS)
    providers["limits"] = dict({"max_workers_total": 8, "max_workers_per_provider": 0}, **limits)
    return providers


def live(provider, n=1, **extra):
    return [dict({"status": "running", "provider": provider}, **extra) for _ in range(n)]


class ProviderCountCapRetiredTest(unittest.TestCase):
    """max_workers_per_provider = 0 retires only the per-provider count; every other gate keeps its own reason."""
    DEVIN_ONLY = dict(PROFILE, providers_allowed=["devin"])

    def pick(self, workers=None, running=None, providers=None, role="implement", against=None, status=None,
             quota=None, profile=None):
        return picker.choose(
            profile or self.DEVIN_ONLY, role, against=against, providers=providers or with_limits(),
            omp_config=OMP_CONFIG, status=status or {"blocked": []}, workers=workers or [],
            conductor_running=running or [],
            usage=quota or usage(("devin", .5, 2000), ("openai-codex", .8, 3000), ("anthropic", .7, 1000)))

    def test_third_same_provider_worker_is_admitted_with_owner_kept_planner(self):
        planner = dict(live("devin")[0], state="ready", liveness="live", owner_kept=True)
        got = self.pick(workers=[planner, live("devin")[0]])
        self.assertEqual(got["provider"], "devin")
        self.assertIn("running=2/8, provider=2/unlimited", got["reasons"][-1])

    def test_orca_and_conductor_rows_both_count_toward_the_host_total_only(self):
        got = self.pick(workers=live("devin", 3), running=[{"provider": "devin"}] * 4)
        self.assertIn("running=7/8, provider=7/unlimited", got["reasons"][-1])

    def test_positive_cap_control_still_rejects_the_third(self):
        with self.assertRaisesRegex(picker.CapacityError, "per-provider capacity"):
            self.pick(workers=live("devin", 2), providers=with_limits(max_workers_per_provider=2))

    def test_host_total_denies_at_the_cap_whatever_the_provider_mix(self):
        with self.assertRaisesRegex(picker.CapacityError, "8/8 total"):
            self.pick(workers=live("devin", 3) + live("anthropic", 5))
        with self.assertRaisesRegex(picker.CapacityError, "8/8 total"):
            self.pick(workers=live("devin", 4), running=[{"provider": "openai-codex"}] * 4)

    def test_live_shaped_omp_rows_have_no_provider_and_count_only_toward_total(self):
        rows = [{"agent": "omp/@implement", "state": "ready", "liveness": "live"}] * 3
        got = self.pick(workers=rows)
        self.assertIn("running=3/8, provider=0/unlimited", got["reasons"][-1])

    def test_quota_exhaustion_still_denies_for_its_own_reason(self):
        with self.assertRaisesRegex(picker.NoChoiceError, "devin/claude-sonnet-5-5:high: provider quota is exhausted"):
            self.pick(workers=live("devin", 2), quota=usage(("devin", 0, 1000)))

    def test_status_block_still_denies_for_its_own_reason(self):
        with self.assertRaisesRegex(picker.NoChoiceError, "provider is blocked by conductor status"):
            self.pick(workers=live("devin", 2), status={"blocked": [{"provider": "devin", "expired": False}]})

    def test_vendor_independence_still_denies_for_its_own_reason(self):
        providers = with_limits()
        providers["independence"]["review_selectors"] = []
        omp = clone(OMP_CONFIG)
        omp["modelRoles"]["review"] = "devin/gpt-6-2-sol:high"
        with self.assertRaisesRegex(picker.NoChoiceError, "devin/gpt-6-2-sol:high: same model vendor openai as --against"):
            picker.choose(self.DEVIN_ONLY, "review", against="devin/gpt-6-2-sol:high", providers=providers,
                          omp_config=omp, status={"blocked": []}, workers=live("devin", 2), conductor_running=[],
                          usage=usage(("devin", .5, 2000)))

    def test_role_eligibility_still_denies_for_its_own_reason(self):
        providers = with_limits()
        providers["providers"]["devin"]["allowed_roles"].remove("implement")
        with self.assertRaisesRegex(picker.NoChoiceError, "allowed_roles excludes implement"):
            self.pick(workers=live("devin", 2), providers=providers)

    def test_zero_applies_to_the_count_not_to_other_providers_independence(self):
        # all three providers with room: the quota ranking, not a count, picks the winner
        got = self.pick(profile=PROFILE, workers=live("devin", 2) + live("anthropic", 2),
                          quota=usage(("devin", .9, 1000), ("openai-codex", .1, 1000), ("anthropic", .5, 1000)))
        self.assertEqual(got["provider"], "devin")

    def test_malformed_limits_fail_closed_instead_of_being_coerced(self):
        for key, value in (("max_workers_per_provider", True), ("max_workers_per_provider", -1),
                           ("max_workers_per_provider", "2"), ("max_workers_per_provider", 1.5),
                           ("max_workers_total", True), ("max_workers_total", -1), ("max_workers_total", "8")):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(picker.NoChoiceError, key):
                self.pick(providers=with_limits(**{key: value}))


if __name__ == "__main__":
    unittest.main()
