import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from conductor_orca import observer, quota
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, clone, make_db, usage

SOL = "openai-codex/gpt-6.2-sol:high"
DEVIN = "devin/gpt-6-2-sol:high"
WEEK = "devin:quota:weekly"
END = NOW + 4 * DAY


def weekly(cid, left, *, reset=END, at=NOW, limit=WEEK, account=None, aliases=None, status=None, balance=0.0):
    """balance: the signed overage balance in USD (0.0, an unfunded seat, by default); None omits it (unknown)."""
    meta = {"credentialId": cid}
    if balance is not None:
        meta["overageBalanceUsd"] = balance
    if account is not None:
        meta["accountId"] = account
    if aliases is not None:
        meta["credentialIds"] = aliases
    return {"provider": "devin", "fetchedAt": int(at * 1000), "metadata": meta,
            "limits": [{"id": limit, "window": {"id": "7d", "resetsAt": None if reset is None else int(reset * 1000)},
                        "amount": {"remainingFraction": left}, "status": status or ("ok" if left else "exhausted")}]}


class DevinGateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, PI_CODING_AGENT_DIR=str(self.root), OMP_PROFILE="",
                                     ORCA_LEDGER=str(self.root / "ledger.jsonl"), QUOTA_STATE=str(self.root / "state.json")))
        self.rows = [(1, "oauth", None), (2, "oauth", None), (3, "oauth", None),
                     (4, "oauth", None), (5, "api_key", None)]
        make_db(self.root, self.rows)
        self.raw = usage(anthropic=(.60, 0, 6 * DAY), devin=(), codex=(
            ("hoainho.work@example.test", 0, 6 * DAY), ("hoangtam.le@example.test", 0, 6 * DAY)))
        self.raw["reports"].extend(weekly(cid, 0 if cid < 5 else 1) for cid in range(1, 6))

    def decide(self, *, now=NOW, current=DEVIN, rules=RULES, dry_run=True, **kwargs):
        return quota.run_gate("implement", "gpt", current, "T", self.raw, rules, now=now,
                              state_path=str(self.root / "state.json"), dry_run=dry_run, notify=False, with_detail=True,
                              **kwargs)

    def funded_sweep_rules(self, *ids):
        rules = clone(RULES)
        rules["pacing"]["devin_sweep"]["funded_balance_exempt"] = [
            {"seat": str(cid), "owner_ref": "item138:e9617", "expires": quota.iso(NOW + HOUR)}
            for cid in ids or (18,)
        ]
        return rules

    def set_reports(self, *reports):
        self.raw["reports"] = [r for r in self.raw["reports"] if r["provider"] != "devin"] + list(reports)

    def set_history(self, *rows):
        with contextlib.closing(sqlite3.connect(self.root / "agent.db")) as db, db:
            db.execute("CREATE TABLE usage_history (id INTEGER PRIMARY KEY, provider TEXT, account_key TEXT, "
                       "account_id TEXT, limit_id TEXT, recorded_at INTEGER, used_fraction REAL, resets_at INTEGER)")
            db.executemany("INSERT INTO usage_history VALUES (NULL, 'devin', ?, ?, ?, ?, ?, ?)",
                           [(key, account, WEEK, int(at * 1000), 1 - left, int(END * 1000))
                            for key, account, left, at in rows])

    def test_duplicate_aliases_share_a_fresh_seat_reading_and_count_once(self):
        self.set_reports(weekly(1, .70, account="seat-a", aliases=[1, 2, 3]),
                         weekly(4, 1, account="seat-b", aliases=[4, 5]))
        decision, detail = self.decide()
        self.assertEqual((decision["action"], detail["credential_id"]), ("continue", 1))
        self.assertNotIn("devin_stale_credentials", decision)
        self.assertEqual(decision["pools"]["devin"]["left"], .85)

    def test_account_id_disambiguates_history_rows_with_the_same_enterprise_key(self):
        self.set_reports(weekly(1, .01, account="seat-a", aliases=[1, 2, 3], limit="devin:credits:flex"),
                         weekly(4, .01, account="seat-b", aliases=[4, 5], limit="devin:credits:flex"))
        self.set_history(("enterprise:https://fixture.invalid", "seat-a", .7, NOW - 3600),
                         ("enterprise:https://fixture.invalid", "seat-b", 1, NOW - 3600))
        decision, _ = self.decide()
        self.assertEqual(decision["action"], "continue")
        self.assertNotIn("devin_stale_credentials", decision)
        self.assertEqual(decision["pools"]["devin"]["left"], .85)

    def test_account_key_can_supply_fresh_quota_if_account_id_is_absent_from_the_row(self):
        self.set_reports(weekly(1, .01, account="seat-a", aliases=[1, 2, 3, 4, 5],
                                limit="devin:credits:flex"))
        self.set_history(("account:seat-a", None, .9, NOW - 3600))
        decision, _ = self.decide()
        self.assertEqual(decision["action"], "continue")
        self.assertNotIn("devin_stale_credentials", decision)
        self.assertEqual(decision["pools"]["devin"]["left"], .9)

    def test_unbound_conflicting_or_old_evidence_does_not_authorize_a_seat(self):
        self.set_history(("account:seat-b", "seat-a", 1, NOW - 3600),
                         ("account:other", "other", 1, NOW - 3600),
                         ("account:seat-a", "seat-a", 1, NOW - 2 * 3600))
        for reports in (
            [weekly(1, 1, account="seat-a", aliases=[1, 2, 3, 4, 5], at=NOW - 2 * 3600)],
            [weekly(1, 1, account="seat-a", aliases=[1, 2, 3, 4, 5], limit="devin:credits:flex")],
            [weekly(1, 1, account="seat-a", aliases=[1, 2, 3, 4, 5]),
             weekly(1, 1, account="seat-b", aliases=[1, 2, 3, 4, 5])],
        ):
            with self.subTest(reports=reports):
                self.set_reports(*reports)
                decision, _ = self.decide()
                self.assertEqual(decision["action"], "wait")
                self.assertEqual(decision["devin_stale_credentials"], [1, 2, 3, 4, 5])

    def test_sweep_window_and_entry_margin_use_strict_per_seat_boundaries(self):
        for until, left, expected in (
            (72 * HOUR + 1, .10, None),
            (72 * HOUR, .10, DEVIN),
            (20 * HOUR, .01, None),
            (20 * HOUR, .0101, DEVIN),
        ):
            with self.subTest(until=until, left=left):
                self.set_reports(weekly(1, left, reset=NOW + until, account="seat", aliases=[1, 2, 3, 4, 5]))
                decision, _ = self.decide(current=SOL, boundary=True)
                self.assertEqual(decision["target"], expected)

    def test_sweep_below_the_reserve_needs_a_proven_zero_overage_balance(self):
        # Owner rule: never bill overage. A funded, unknown or negative balance keeps the normal 15% reserve.
        for balance, expected in ((50.0, None), (None, None), (-.25, None), (.01, None), (0.0, DEVIN), (0, DEVIN)):
            with self.subTest(balance=balance):
                self.set_reports(weekly(1, .02, reset=NOW + 20 * HOUR, account="seat", aliases=[1, 2, 3, 4, 5],
                                        balance=balance))
                decision, detail = self.decide(current=SOL, boundary=True)
                self.assertEqual(decision["target"], expected)
                self.assertEqual(detail["sweep"], expected is not None)
                if expected is None:
                    self.assertEqual(decision["action"], "wait")
                    self.assertNotEqual(decision["reason"], "devin_sweep")

    def test_owner_funded_sweep_admission_requires_exact_seat_fresh_balance_and_active_window(self):
        rules = self.funded_sweep_rules()
        for cid, seat, left, balance, until, at, allowed in (
            (18, "funded", .02, 1337, 72 * HOUR, NOW, True),
            (18, "funded", .01, 1337, 20 * HOUR, NOW, False),
            (18, "funded", .02, 1337, 72 * HOUR + 1, NOW, False),
            (18, "funded", .02, 1337, 20 * HOUR, NOW + HOUR - 1, True),
            (18, "funded", .02, 1337, 20 * HOUR, NOW + HOUR, False),
            (18, "funded", .02, None, 20 * HOUR, NOW, False),
            (18, "funded", .02, -1, 20 * HOUR, NOW, True),
            (18, "funded", .02, -1, 20 * HOUR, NOW + HOUR, False),
            (19, "funded", .02, -1, 20 * HOUR, NOW, False),
            (18, None, .02, 1337, 20 * HOUR, NOW, False),
            (19, "funded", .02, 1337, 20 * HOUR, NOW, False),
        ):
            with self.subTest(cid=cid, seat=seat, left=left, balance=balance, until=until, at=at):
                make_db(self.root, [(cid, "oauth", None)])
                self.set_reports(weekly(cid, left, reset=at + until, at=at, account=seat, balance=balance))
                decision, detail = self.decide(now=at, current=SOL, rules=rules)
                self.assertEqual((decision["action"], decision["target"], detail.get("credential_id")),
                                 ("handoff", DEVIN, cid) if allowed else ("wait", None, None))

    def test_funded_sweep_uses_fresh_signed_balances_when_history_disagrees_by_rounding(self):
        make_db(self.root, [(10, "oauth", None), (15, "oauth", None), (16, "oauth", None), (18, "oauth", None)])
        self.set_history(("account:seat18", "seat18", .11, NOW))
        reset = NOW + DAY
        self.set_reports(weekly(10, .10, reset=reset, account="seat15", aliases=[10, 15], balance=-2.57),
                         weekly(16, .10, reset=reset, account="seat16", balance=-1.63),
                         weekly(18, .11, reset=reset, account="seat18", balance=1337.0))
        decision, detail = self.decide(current=SOL, rules=self.funded_sweep_rules(15, 16, 18))
        self.assertEqual((decision["reason"], detail.get("credential_id")), ("devin_sweep", 10))
        self.assertNotIn("devin_stale_credentials", decision)

    def test_funded_sweep_never_clears_an_existing_ambiguous_weekly_stop(self):
        make_db(self.root, [(15, "oauth", None), (18, "oauth", None)])
        reset = NOW + DAY
        state = quota.new_state()
        state["devin_meter"] = {quota._devin_key("seat15"): dict(at=NOW - 1, reset=reset, balance=None, stopped=True)}
        quota.write_state(str(self.root / "state.json"), state)
        self.set_reports(weekly(15, .10, reset=reset, account="seat15", balance=-2.57),
                         weekly(18, .11, reset=reset, account="seat18", balance=1337.0))
        decision, detail = self.decide(current=SOL, rules=self.funded_sweep_rules(15, 18))
        self.assertEqual((decision["reason"], detail.get("credential_id")), ("devin_sweep", 18))
        self.assertEqual(decision.get("devin_stale_credentials"), [15])

    def test_funded_sweep_still_refuses_other_selectable_seats_under_the_reserve(self):
        make_db(self.root, [(15, "oauth", None), (16, "oauth", None), (18, "oauth", None)])
        reset = NOW + DAY
        self.set_reports(weekly(15, .12, reset=reset, account="negative", balance=-1),
                         weekly(16, .12, reset=reset, account="different-funded", balance=50),
                         weekly(18, .11, reset=reset, account="funded", balance=1337))
        decision, detail = self.decide(current=SOL, rules=self.funded_sweep_rules())
        self.assertEqual((decision["reason"], detail.get("credential_id")), ("devin_sweep", 18))
        self.assertEqual(decision.get("devin_stale_credentials"), [15, 16])

    def test_funded_sweep_running_floor_and_stops_are_bound_to_admitted_balance(self):
        make_db(self.root, [(18, "oauth", None)])
        rules = self.funded_sweep_rules()
        for stop in ("zero", "exhausted", "billed", "billed_negative", "billed_without_week"):
            with self.subTest(stop=stop):
                (self.root / "state.json").unlink(missing_ok=True)
                reset = NOW + DAY

                baseline = -2.57 if stop == "billed_negative" else 1337

                def sample(n, left, balance=baseline, status=None, limit=WEEK):
                    self.set_reports(weekly(18, left, reset=reset, at=NOW + n, account="funded",
                                            balance=balance, status=status, limit=limit))

                sample(0, .10)
                decision, _ = self.decide(current=SOL, rules=rules, dry_run=False)
                self.assertEqual(decision["reason"], "devin_sweep")
                sample(1, .001)
                decision, _ = self.decide(now=NOW + 1, running_id=18, rules=rules, dry_run=False)
                self.assertEqual((decision["action"], decision["reason"]), ("continue", "devin_sweep"))
                sample(2, 0 if stop == "zero" else .001, balance=baseline - .01 if stop.startswith("billed") else baseline,
                       status="exhausted" if stop == "exhausted" else None,
                       limit="devin:credits:flex" if stop == "billed_without_week" else WEEK)
                with patch.object(quota, "now_ts", return_value=NOW + 2), patch.object(quota, "load_rules", return_value=rules):
                    self.assertTrue(quota.observe_devin_stops(self.raw, 18))
                sample(3, .12)
                decision, _ = self.decide(now=NOW + 3, running_id=18, rules=rules)
                self.assertEqual((decision["action"], decision.get("devin_stop")), ("wait", 18))

    def test_running_funded_or_unknown_seat_keeps_the_reserve_inside_the_window(self):
        for balance, expected in ((50.0, "wait"), (None, "wait"), (0.0, "continue")):
            with self.subTest(balance=balance):
                self.set_reports(weekly(1, .05, reset=NOW + 20 * HOUR, account="seat", aliases=[1, 2, 3, 4, 5],
                                        balance=balance))
                decision, detail = self.decide(current=DEVIN, running_id=1)
                self.assertEqual(decision["action"], expected)
                self.assertEqual(detail["sweep"], expected == "continue")

    def test_funded_selectable_seat_in_the_window_is_stale_while_another_seat_sweeps(self):
        # OMP picks the login: a funded in-window seat under the reserve must not be reachable through the sweep.
        self.set_reports(weekly(1, .02, reset=NOW + 20 * HOUR, account="funded", aliases=[1, 2], balance=50.0),
                         weekly(3, .10, reset=NOW + 20 * HOUR, account="unfunded", aliases=[3, 4, 5]))
        decision, detail = self.decide(current=SOL)
        self.assertEqual((decision["reason"], detail.get("credential_id")), ("devin_sweep", 3))
        self.assertEqual(decision.get("devin_stale_credentials"), [1, 2])

    def test_negative_balance_refuses_admission_and_latches_until_weekly_reset(self):
        raw = weekly(1, .50, reset=NOW + DAY, account="seat", aliases=[1, 2, 3, 4, 5])
        raw["metadata"]["overageBalanceUsd"] = -.25
        self.set_reports(raw)

        def run(at):
            return quota.run_gate("implement", "gpt", SOL, "T", self.raw, RULES,
                                  now=at, boundary=True, notify=False)

        self.assertEqual(run(NOW)["action"], "wait")
        self.set_reports(weekly(1, .52, reset=NOW + DAY, at=NOW + 1, account="seat", aliases=[1, 2, 3, 4, 5]))
        self.assertEqual(run(NOW + 1)["action"], "wait")
        self.set_reports(weekly(1, .90, reset=NOW + 8 * DAY, at=NOW + DAY, account="seat", aliases=[1, 2, 3, 4, 5]))
        self.assertEqual(run(NOW + DAY)["target"], DEVIN)

    def test_decreased_purchased_balance_counts_as_overage_even_when_still_positive(self):
        def reading(at, balance):
            report = weekly(1, .5, reset=NOW + DAY, at=at, account="seat", aliases=[1, 2, 3, 4, 5])
            report["metadata"]["overageBalanceUsd"] = balance
            self.set_reports(report)
            return quota.run_gate("implement", "gpt", SOL, "T", self.raw, RULES, now=at,
                                  boundary=True, notify=False)

        self.assertEqual(reading(NOW, 5.0)["target"], DEVIN)
        self.assertEqual(reading(NOW + 1, 4.99)["action"], "wait")

    def test_sweep_uses_only_the_seat_with_its_own_eligible_reset_and_balance(self):
        self.set_reports(weekly(1, .10, reset=NOW + 73 * HOUR, account="outside", aliases=[1, 2]),
                         weekly(3, .10, reset=NOW + 20 * HOUR, account="inside", aliases=[3, 4, 5]))
        decision, detail = self.decide(current=SOL)
        self.assertEqual((decision["target"], decision["reason"], detail.get("credential_id")),
                         (DEVIN, "devin_sweep", 3))
        # Dispatch can't bind the chosen seat: fail closed if OMP could still select an ineligible seat.
        self.assertEqual(decision.get("devin_stale_credentials"), [1, 2])

    def test_unknown_or_stale_weekly_evidence_cannot_join_the_sweep(self):
        for reset, at in ((None, NOW), (NOW + 20 * HOUR, NOW - 2 * HOUR)):
            with self.subTest(reset=reset, at=at):
                self.set_reports(weekly(1, .40, reset=reset, at=at, account="unknown", aliases=[1, 2]),
                                 weekly(3, .10, reset=NOW + 73 * HOUR, account="outside", aliases=[3, 4, 5]))
                decision, detail = self.decide(current=SOL)
                self.assertEqual(decision["action"], "wait")
                self.assertFalse(detail["sweep"])
                self.assertEqual(decision.get("devin_stale_credentials"), [1, 2])

    def test_explicit_overage_or_exhaustion_cannot_be_rescued_by_paid_balance(self):
        for status, left in (("exhausted", 0), ("exhausted", .40), ("overage", .40)):
            with self.subTest(status=status, left=left):
                report = weekly(1, left, reset=NOW + 20 * HOUR, account="seat", aliases=[1, 2, 3, 4, 5],
                                status=status)
                report["limits"].extend(weekly(1, 1, limit="devin:credits:flex")["limits"])
                self.set_reports(report)
                decision, detail = self.decide(current=SOL)
                self.assertEqual((decision["action"], decision["target"], detail["sweep"]), ("wait", None, False))

    def test_weekly_failure_does_not_retry_while_an_alias_can_select_the_failed_seat(self):
        self.set_reports(weekly(1, .9, account="seat-a", aliases=[1, 2]),
                         weekly(3, 1, account="seat-b", aliases=[3, 4, 5]))
        self.block(1)
        decision, _ = self.decide(weekly_error=True, failed_id=1)
        self.assertNotIn("devin_retry_safe", decision)
        self.block(1, 2)
        decision, detail = self.decide(weekly_error=True, failed_id=1)
        self.assertTrue(decision.get("devin_retry_safe"))
        self.assertEqual(detail.get("credential_id"), 3)

    def block(self, *ids):
        make_db(self.root, self.rows, [(cid, "devin:oauth", int(END * 1000)) for cid in ids])

    def test_duplicate_old_oauths_do_not_mask_fresh_key_or_hide_stale_slots(self):
        decision, detail = self.decide()
        self.assertEqual(decision["action"], "continue")
        self.assertEqual(decision.get("devin_stale_credentials"), [1, 2, 3, 4])
        self.assertEqual(detail.get("credential_id"), 5)
        self.block(1, 2, 3, 4)
        decision, detail = self.decide()
        self.assertEqual(decision["action"], "continue")
        self.assertNotIn("devin_stale_credentials", decision)
        self.assertEqual(detail.get("credential_id"), 5)

    def test_unattributed_aggregate_or_paid_balance_is_not_weekly_proof(self):
        self.block(1, 2, 3, 4)
        for reading in (weekly(None, 1), weekly(5, 1, limit="devin:credits:flex"),
                        weekly(5, 1, at=NOW - 2 * 3600)):
            with self.subTest(reading=reading):
                self.raw["reports"][-1] = reading
                decision, _ = self.decide()
                self.assertEqual(decision["action"], "wait")
                self.assertNotIn("gpt_out", decision)

    def test_weekly_reset_reopens_only_the_attributed_credential_with_a_new_reading(self):
        self.block(1, 2, 3, 4)
        self.raw["reports"][-1] = weekly(5, 0)
        decision, _ = self.decide()
        self.assertEqual(decision["action"], "wait")
        self.assertIn("gpt_out", decision)
        decision, _ = self.decide(now=END + 1)
        self.assertEqual(decision["action"], "wait")
        self.assertNotIn("gpt_out", decision)
        self.raw["reports"][-2] = weekly(4, 1, at=END + 1, reset=END + 7 * DAY)
        decision, detail = self.decide(now=END + 1)
        self.assertEqual(decision["action"], "continue")
        self.assertEqual(detail.get("credential_id"), 4)
        self.assertEqual(decision.get("devin_stale_credentials"), [1, 2, 3, 5])

    def test_observer_check_emits_stale_ids_from_metadata_without_fetching_usage(self):
        # Observer reads numeric history for credential-keyed rows, not the vendor or account identity.
        with contextlib.closing(sqlite3.connect(self.root / "agent.db")) as db, db:
            db.execute("CREATE TABLE usage_history (id INTEGER PRIMARY KEY, provider TEXT, account_key TEXT, "
                       "limit_id TEXT, recorded_at INTEGER, used_fraction REAL, resets_at INTEGER, status TEXT)")
            db.executemany("INSERT INTO usage_history VALUES (?, 'devin', ?, ?, ?, ?, ?, ?)",
                           [(i, f"credential:{i}", WEEK, int(NOW * 1000), 1 if i < 5 else 0,
                             int(END * 1000), "exhausted" if i < 5 else "ok") for i in range(1, 6)])
        with patch.object(observer, "_discover", return_value={}), \
             patch.object(observer, "_phoenix_traces", return_value=(set(), set(), 0)), \
             patch.object(observer.time, "time_ns", return_value=int(NOW * 1e9)), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(observer.check_main(["--seen", str(self.root / "seen")]), 0)
        self.assertEqual(json.loads(out.getvalue()).get("devin_stale_credentials"), [1, 2, 3, 4])
