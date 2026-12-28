import os
import pathlib
import uuid

from tests import test_nanobrain_session_sync as fixtures


def launch(checkpoint_id, dispatch, **fields):
    return dict(company="personal", dispatch_event="dispatch", checkpoint_id=checkpoint_id,
                item=393, role="implement", outcome="pending", task="task-fixture", dispatch=dispatch,
                model_actual="unknown", model_launched="fixture-model", ts=fixtures.ts(0), **fields)


def result(dispatch, **fields):
    return {"company": "personal", "dispatch": dispatch, "dispatch_event": "result", "event_type": "verdict",
            "outcome": "send_back", "ts": fixtures.ts(2), "completed_at": fixtures.ts(1),
            "result_evidence": "test:fixture", **fields}


class ConductorCase(fixtures.CliCase):
    def setUp(self):
        super().setUp()
        self.root = self.home / ".conductor"
        self.checkpoints = self.root / "checkpoints"
        self.checkpoints.mkdir(parents=True)
        self.ledger = self.root / "orca-ledger.jsonl"
        self.conductor = {"type": "conductor", "path": str(self.root)}
        self.id = str(uuid.uuid4())
        self.note = self.checkpoints / f"{self.id}.md"
        self.key = f"session://conductor/{self.id}"

    def sync(self, *args, expect=0):
        return self.run_cli(*args, sources=[self.conductor], expect=expect)

    def doc(self, key=None):
        return self.server.docs[fixtures.WS, key or self.key]

    def test_handoff_uses_last_launch_and_only_its_own_latest_outcome(self):
        other = str(uuid.uuid4())
        rows = [launch(self.id, "dispatch-original"), result("dispatch-original", outcome="accepted"),
                {**launch(self.id, "dispatch-new", lineage="work-fixture", retry_of="dispatch-original",
                          flags=["launch-flag"]), "dispatch_event": "handoff", "outcome": "accepted"},
                result("dispatch-new", company="pixelforge", outcome="accepted"),
                {"company": "personal", "dispatch": "dispatch-new", "outcome": "accepted",
                 "event_type": "run", "harness": "omp", "exit": 0, "ts": fixtures.ts(1)},
                {**launch(other, "dispatch-historical"), "company": "pixelforge"},
                {"company": "pixelforge", "dispatch": "dispatch-historical", "outcome": "failed",
                 "ts": fixtures.ts(1)}]
        fixtures.write_jsonl(self.ledger, rows)
        self.note.write_text("Tóm tắt của ca thử bàn giao.\n", encoding="utf-8")
        self.sync()
        self.assertEqual(len(self.server.docs), 2)
        doc = self.doc()
        self.assertEqual(doc["content"].splitlines()[0], "Việc 393 · implement · chưa rõ · task-fixture")
        self.assertEqual(set(doc["tags"]), {"session_context", "conductor_run", "item:393", "company:personal",
                                           "outcome:unknown", "role:implement"})
        self.assertIn("fixture-model", doc["content"])
        self.assertIn("work-fixture", doc["content"])
        self.assertIn("dispatch-new", doc["content"])
        self.assertIn("dispatch-original", doc["content"])
        self.assertIn("launch-flag", doc["content"])
        self.assertIn("Tóm tắt của ca thử bàn giao.", doc["content"])
        self.assertIn("outcome:failed", self.doc(f"session://conductor/{other}")["tags"])

        fixtures.write_jsonl(self.ledger, rows + [result("dispatch-new", outcome="failed"),
                              result("dispatch-new", flags=["result-flag"]),
                              result("dispatch-original", outcome="failed"),
                              result("dispatch-new", outcome="pending")])
        _, report = self.sync()
        self.assertEqual(report["sources"][0]["malformed_lines"], 1)
        current = self.doc()
        self.assertEqual(self.server.writes(), 3)
        self.assertEqual(current["id"], doc["id"])
        self.assertEqual(current["content"].splitlines()[0], "Việc 393 · implement · send_back · task-fixture")
        self.assertIn("outcome:send_back", current["tags"])
        self.assertIn("result-flag", current["content"])
        for value in (fixtures.ts(0), fixtures.ts(1), "test:fixture"):
            self.assertIn(value, current["content"])

    def test_projection_removes_payload_and_preserves_middle_sha_and_pr(self):
        sha = "9f2be51c" * 5
        pr = "https://github.com/example/repo/pull/123"
        rows = [{**launch(self.id, "dispatch-projection"), "task": "task-fixture token=TASK_FIXTURE_SECRET"}]
        fixtures.write_jsonl(self.ledger, rows)
        self.note.write_text(
            "Mở đầu.\n```sh\nFENCED_FIXTURE_PAYLOAD\n```\n"
            "<tool_result>TOOL_FIXTURE_PAYLOAD</tool_result>\n"
            "password=NOTE_FIXTURE_SECRET\n"
            "https://fixture:USERINFO_FIXTURE_SECRET@example.test/path\n"
            + "công việc dài hơn. " * 200 + f"\n{sha}\n[{pr}]({pr}?query=QUERY_FIXTURE_SECRET)\n"
            + "một dòng tóm tắt dài. " * 200 + "\nKết thúc.", encoding="utf-8")
        self.sync()
        body = self.doc()["content"]
        self.assertLessEqual(len(body.encode()), 2500)
        self.assertIn("Lời worker", body)
        for value in (sha, pr, "Mở đầu.", "Kết thúc."):
            self.assertIn(value, body)
        for value in ("FIXTURE_SECRET", "FIXTURE_PAYLOAD"):
            self.assertNotIn(value, body)

    def test_unsafe_checkpoints_and_malformed_rows_do_not_block_valid_launches(self):
        outside = self.root / "outside.md"
        outside.write_text("OUTSIDE_FIXTURE", encoding="utf-8")
        self.note.symlink_to(outside)
        shared, disallowed, missing_company = (str(uuid.uuid4()) for _ in range(3))
        for checkpoint_id in (shared, disallowed, missing_company):
            (self.checkpoints / f"{checkpoint_id}.md").write_text("PRIVATE_COMPANY_FIXTURE", encoding="utf-8")
        rows = [launch(self.id, "dispatch-symlink"), launch(shared, "dispatch-shared-allowed"),
                {**launch(shared.upper(), "dispatch-shared-denied"), "company": "playpark"},
                {**launch(disallowed, "dispatch-denied"), "company": "smartosc"},
                {k: v for k, v in launch(missing_company, "dispatch-no-company").items() if k != "company"},
                launch("../outside", "dispatch-traversal"), "not a row"]
        fixtures.write_jsonl(self.ledger, rows, tail="{BROKEN\n{BROKEN")
        _, report = self.sync()
        stats = report["sources"][0]
        self.assertEqual(stats["malformed_lines"], 3)
        self.assertEqual(stats["skipped_by_reason"]["company_not_allowed"], 2)
        self.assertEqual(stats["skipped_by_reason"]["company_missing"], 1)
        self.assertEqual(stats["skipped_by_reason"]["invalid_checkpoint_id"], 1)
        self.assertEqual(stats["skipped_by_reason"]["checkpoint_company_conflict"], 1)
        self.assertEqual(stats["skipped_by_reason"]["checkpoint_unsafe"], 1)
        self.assertEqual(self.server.paths(), [self.key])
        self.assertNotIn("Lời worker", self.doc()["content"])
        self.assertNotIn("OUTSIDE_FIXTURE", self.doc()["content"])

    def test_checkpoint_directory_symlink_has_header_only(self):
        self.checkpoints.rmdir()
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / self.note.name).write_text("OUTSIDE_FIXTURE", encoding="utf-8")
        self.checkpoints.symlink_to(outside, target_is_directory=True)
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-symlink")])
        self.sync()
        self.assertNotIn("OUTSIDE_FIXTURE", self.doc()["content"])
        self.assertNotIn("Lời worker", self.doc()["content"])

    def test_checkpoint_updates_same_key_without_rewriting_unchanged_or_deleting_on_gap(self):
        row = launch(self.id, "dispatch-edit")
        fixtures.write_jsonl(self.ledger, [row])
        self.sync()
        original = self.doc()
        self.note.write_text("note A", encoding="utf-8")
        self.sync()
        check = self.note.stat()
        self.note.write_text("note B", encoding="utf-8")
        os.utime(self.note, ns=(check.st_atime_ns, check.st_mtime_ns))
        self.sync()
        self.assertIn("note B", self.doc()["content"])
        self.assertEqual(self.doc()["id"], original["id"])
        self.sync()
        self.assertEqual(self.server.writes(), 3)
        # A change to the source row must be noticed even when its visible fields match.
        fixtures.write_jsonl(self.ledger, [{**row, "attempt": 1}])
        self.sync()
        self.assertEqual(self.server.writes(), 4)
        self.ledger.unlink()
        self.sync()
        self.assertEqual(self.server.mutations(), 4)
        self.assertEqual(self.server.paths(), [self.key])

    def test_dry_run_only_reports_stats_and_old_receipts_still_skip(self):
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-preview")])
        self.note.write_text("Visible fixture. password=NOTE_FIXTURE_SECRET", encoding="utf-8")
        fixtures.write_jsonl(self.omp_root / "old.jsonl", fixtures.omp_records("old", [("user", "Old fixture.")]))
        self.run_cli(expect=0)
        previous = self.state_path.read_bytes()
        sources = [self.conductor, {"type": "omp", "path": str(self.omp_root)}]
        proc, report = self.run_cli("--dry-run", "--only", "conductor", sources=sources, expect=0)
        self.assertEqual(len(report["sources"]), 1)
        stats = report["sources"][0]
        self.assertEqual(stats["documents"], 1)
        self.assertEqual(stats["secret_filtered_documents"], 1)
        self.assertEqual(stats["total_bytes"], stats["median_bytes"])
        self.assertGreater(stats["total_bytes"], 0)
        for value in ("Visible fixture", "NOTE_FIXTURE_SECRET", self.id, "dispatch-preview", "task-fixture"):
            self.assertNotIn(value, proc.stdout + proc.stderr)
        self.assertEqual(self.state_path.read_bytes(), previous)
        self.assertEqual(len(self.server.requests), 2)
        _, live = self.run_cli(sources=sources, expect=0)
        self.assertEqual(live["sources"][1]["skipped"], 1)
        self.assertEqual(self.server.writes(), 2)
