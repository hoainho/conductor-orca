import unittest

from conductor_orca import picker
from tests.o2_fixtures import OMP_CONFIG, PROFILE, PROVIDERS, clone, usage


def with_limits(providers, **limits):
    out = clone(providers)
    out.setdefault("limits", {}).update(limits)
    return out


class PickTest(unittest.TestCase):
    def choose(self, role="implement", against=None, status=None, workers=None, conductor_running=None, quota=None,
               profile=None, providers=None, omp=None, exclude_vendors=()):
        return picker.choose(
            profile or PROFILE, role, against=against, providers=providers or PROVIDERS,
            omp_config=omp or OMP_CONFIG, status=status or {"blocked": []}, workers=workers or [],
            conductor_running=conductor_running or [],
            usage=quota or usage(("devin", .5, 2000), ("openai-codex", .8, 3000),
                                 ("anthropic", .7, 1000), ("minimax-code", .9, 4000)),
            exclude_vendors=exclude_vendors,
        )

    def test_primary_is_chosen_when_healthy_even_if_a_fallback_has_more_quota(self):
        got = self.choose(quota=usage(("devin", .70, 1000), ("openai-codex", .75, 3000), ("anthropic", .9, 2000)))
        self.assertEqual(got["selector"], "devin/claude-sonnet-5-5:high")
        self.assertEqual(got["primary"], {"selector": "devin/claude-sonnet-5-5:high", "selected": True, "rule": None})
        self.assertIn("primary devin/claude-sonnet-5-5:high selected", got["reasons"][1])

    def test_fallbacks_are_walked_in_chain_order_not_by_quota(self):
        # devin blocked: the chain order is openai-codex first, then anthropic, whatever their quotas
        got = self.choose(status={"blocked": [{"provider": "devin", "expired": False}]},
                          quota=usage(("devin", .7, 1), ("openai-codex", .3, 2), ("anthropic", .9, 3)))
        self.assertEqual(got["selector"], "openai-codex/gpt-6.1-sol:high")
        self.assertEqual(got["primary"]["rule"], "blocked")
        self.assertIn("skipped by rule blocked", got["reasons"][1])

    def test_primary_skipped_at_provider_capacity(self):
        workers = [{"status": "running", "provider": "devin"}] * 2
        got = self.choose(workers=workers, providers=with_limits(PROVIDERS, max_workers_per_provider=2))
        self.assertNotEqual(got["provider"], "devin")
        self.assertEqual(got["primary"]["rule"], "capacity")

    def test_primary_skipped_when_every_account_is_under_the_reserve(self):
        got = self.choose(quota=usage(("devin", .10, 1), ("openai-codex", .6, 2), ("anthropic", .9, 3)))
        self.assertEqual(got["selector"], "openai-codex/gpt-6.1-sol:high")
        self.assertEqual(got["primary"]["rule"], "reserve")
        self.assertIn("15% reserve", got["considered"][0]["reason"])
        at_reserve = self.choose(quota=usage(("devin", .15, 1), ("openai-codex", .6, 2)))
        self.assertEqual(at_reserve["selector"], "devin/claude-sonnet-5-5:high")

    def test_reserve_comes_from_omp_config_and_one_good_account_keeps_the_primary(self):
        omp = clone(OMP_CONFIG)
        omp["retry"]["usageReservePct"] = 40
        self.assertEqual(self.choose(omp=omp, quota=usage(("devin", .30, 1), ("openai-codex", .6, 2)))["provider"], "openai-codex")
        two_accounts = {"reports": usage(("devin", .05, 1))["reports"] + usage(("devin", .8, 2))["reports"]}
        self.assertEqual(self.choose(quota=two_accounts)["provider"], "devin")

    def test_primary_excluded_by_independence_falls_to_the_next_chain_entry(self):
        got = self.choose(role="implement", against="devin/claude-opus-5-5:high")
        self.assertEqual(got["primary"]["rule"], "excluded")
        self.assertEqual(got["selector"], "openai-codex/gpt-6.1-sol:high")

    def test_quota_breaks_ties_only_inside_the_review_selector_pool(self):
        providers = clone(PROVIDERS)
        providers.setdefault("independence", {})["review_selectors"] = ["devin/claude-opus-5-5:high", "anthropic/claude-opus-5-5:high"]
        omp = clone(OMP_CONFIG)
        omp["retry"]["fallbackChains"] = {}
        got = self.choose(role="review", against="openai-codex/gpt-6-astra:high", providers=providers, omp=omp,
                          quota=usage(("devin", .4, 1), ("anthropic", .9, 2), ("openai-codex", .8, 3)))
        self.assertEqual(got["selector"], "anthropic/claude-opus-5-5:high")

    def test_independence_is_model_vendor_not_access_provider(self):
        # devin/gpt-* is OpenAI, so openai-codex/gpt-* is not independent; Claude is.
        got = self.choose(role="review", against="devin/gpt-6-2-sol:high")
        self.assertEqual(got["vendor"], "anthropic")
        rejected = {x["selector"]: x["reason"] for x in got["considered"] if not x["allowed"]}
        self.assertIn("same model vendor", rejected["openai-codex/gpt-6-astra:high"])

    def test_excluded_vendor_is_skipped_for_a_third_vendor_reviewer(self):
        first = self.choose(role="review", against="devin/gpt-6-2-sol:high")
        self.assertEqual(first["vendor"], "anthropic")
        try:
            second = self.choose(role="review", against="devin/gpt-6-2-sol:high", exclude_vendors=("anthropic",))
        except picker.NoChoiceError as exc:
            self.assertIn("excluded (earlier reviewer)", str(exc))
        else:
            self.assertNotIn(second["vendor"], ("anthropic", "openai"))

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
