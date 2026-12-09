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


def weekly(cid, left, *, reset=END, at=NOW, limit=WEEK):
    return {"provider": "devin", "fetchedAt": int(at * 1000), "metadata": {"credentialId": cid},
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

    def decide(self, *, now=NOW):
        return quota.run_gate("implement", "gpt", DEVIN, "T", self.raw, RULES, now=now,
                              state_path=self.root / "state.json", dry_run=True, notify=False, with_detail=True)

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
