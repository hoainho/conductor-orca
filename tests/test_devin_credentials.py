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
from tests.quota_fixtures import DAY, NOW, RULES, make_db, usage

DEVIN = "devin/gpt-6-2-sol:high"
WEEK = "devin:quota:weekly"
END = NOW + 4 * DAY


def weekly(cid, left, *, reset=END, at=NOW, limit=WEEK, account=None, aliases=None):
    meta = {"credentialId": cid}
    if account is not None:
        meta["accountId"] = account
    if aliases is not None:
        meta["credentialIds"] = aliases
    return {"provider": "devin", "fetchedAt": int(at * 1000), "metadata": meta,
            "limits": [{"id": limit, "window": {"id": "7d", "resetsAt": int(reset * 1000)},
                        "amount": {"remainingFraction": left}, "status": "ok" if left else "exhausted"}]}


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

    def decide(self, *, now=NOW, **kwargs):
        return quota.run_gate("implement", "gpt", DEVIN, "T", self.raw, RULES, now=now,
                              state_path=self.root / "state.json", dry_run=True, notify=False, with_detail=True,
                              **kwargs)

    def set_reports(self, *reports):
        self.raw["reports"][-5:] = reports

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
                self.raw["reports"] = [r for r in self.raw["reports"] if r["provider"] != "devin"] + reports
                decision, _ = self.decide()
                self.assertEqual(decision["action"], "wait")
                self.assertEqual(decision["devin_stale_credentials"], [1, 2, 3, 4, 5])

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
