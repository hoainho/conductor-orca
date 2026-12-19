import tempfile
import unittest
from pathlib import Path

from tests.quota_fixtures import DAY, NOW, RULES, fixture_gate, usage
from tests.test_devin_credentials import weekly

SOL = "openai-codex/gpt-6.2-sol:high"
DEVIN_SOL = "devin/gpt-6-2-sol:high"
SONNET = "anthropic/claude-sonnet-5-5:high"


class DevinShareTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())) / "quota.json"

    def decide(self, raw, *, current=SOL, family="gpt", role="implement", rules=RULES, task="T", **kwargs):
        return fixture_gate(role, family, current, task, raw, rules, state_path=str(self.state), now=NOW,
                            notify=False, **kwargs)

    def test_larger_usable_daily_headroom_wins_and_switch_restores_native_first(self):
        raw = usage(codex=(("hoainho.work@example.test", .66, 6 * DAY),
                           ("hoangtam.le@example.test", .66, 6 * DAY)),
                    devin=tuple((f"seat-{i}@example.test", 1, 6 * DAY) for i in range(3)))
        for rules, context, expected in ((RULES, 272000, (DEVIN_SOL, "devin_share")),
                                         (RULES, 272001, (None, "none")),
                                         (dict(RULES, devin_share=False), 272000, (None, "none"))):
            with self.subTest(context=context, share=rules.get("devin_share")):
                decision = self.decide(raw, rules=rules, context_tokens=context, dry_run=True)
                self.assertEqual((decision["target"], decision["reason"]), expected)

    def test_consumed_today_rebalances_before_either_pool_hits_its_threshold(self):
        raw = usage(anthropic=(.75, 0, 4 * DAY), devin=(("devin@example.test", .75, 4 * DAY),))
        start = self.decide(raw, current=SONNET, family="claude")
        self.assertEqual((start["target"], start["reason"]), (None, "none"))  # equal budgets choose native
        raw["reports"][-2] = weekly(101, .70)
        raw["reports"][2]["limits"][1]["amount"]["remainingFraction"] = .65
        for task, expected in (("T", (None, "none")), ("T2", ("devin/claude-sonnet-5-5:high", "devin_share"))):
            decision = self.decide(raw, current=SONNET, family="claude", task=task, dry_run=True)
            self.assertEqual((decision["target"], decision["reason"]), expected)
        raw["reports"][-2] = weekly(101, .62)
        decision = self.decide(raw, current=SONNET, family="claude", task="T2", dry_run=True)
        self.assertEqual((decision["target"], decision["reason"]), (None, "none"))

    def test_devin_below_reserve_or_above_short_window_is_not_co_primary(self):
        raw = usage(anthropic=(.16, 0, 6 * DAY), devin=(("devin@example.test", .15, 4 * DAY),))
        decision = self.decide(raw, current=SONNET, family="claude", dry_run=True)
        self.assertIsNone(decision["target"])
        raw["reports"][-2] = weekly(101, 1)
        raw["reports"][-2]["limits"].append({"window": {"id": "5h"}, "amount": {"remainingFraction": .15}})
        decision = self.decide(raw, current=SONNET, family="claude", dry_run=True)
        self.assertIsNone(decision["target"])

    def test_chore_still_uses_minimax_when_both_pools_are_healthy(self):
        decision = self.decide(usage(), current="minimax-code/MiniMax-M4:high", family="minimax", role="chore",
                               dry_run=True)
        self.assertEqual((decision["target"], decision["reason"]), (None, "none"))
