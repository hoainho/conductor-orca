"""Consumer-visible regressions from the first observer review."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from conductor_orca import ledger, ledger_span, observer
from tests.fakes import make_repo

ROOT = Path(__file__).resolve().parents[1]
RUN = "21de2851-f65d-4be3-bb49-31a006381ba5"
NEXT = "7f8e802d-8385-47b0-a402-709224878805"
OTHER = "b1605855-5d28-4efe-ad71-7a08a4016038"
OLD = "a2e70593-bc02-4c83-b137-7cc46af975b4"
NOW = 1796601600_000000000
ROW = dict(schema_version=1, run_id=RUN, ts="2026-12-07T00:00:00+00:00", company="personal",
           item="1", dispatch="ctx_1", bot="Nick", task="task_1", role="implement", harness="omp",
           model_requested="@implement", model_actual="actual-model", provider="fixture", attempt=1,
           outcome="pending", run_status="succeeded", start_ns=NOW - 1_000_000_000, end_ns=NOW, duration_s=1)


class ObserverReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.policy = Path(make_repo(self.tmp, "test@example.test", name="policy"))
        (self.policy / "playbook.md").write_text("# Policy (v8)\n")
        self.omp = self.tmp / "omp.yml"
        self.omp.write_text("modelRoles: {}\n")
        self.ledger = self.tmp / "ledger.jsonl"
        self.seen = self.tmp / "seen.jsonl"
        self.env = dict(os.environ, ORCA_LEDGER=str(self.ledger), CONDUCTOR_OBSERVER_SEEN=str(self.seen),
                        POLICY_DIR=str(self.policy), OMP_CONFIG=str(self.omp))

    def append_cli(self, row):
        return subprocess.run([sys.executable, "-B", ROOT / "bin/ledger-append"], env=self.env,
                              input=json.dumps(row), capture_output=True, text=True)

    def test_harness_row_is_rejected_when_each_required_field_is_absent(self):
        for key in ("run_id", "bot", "task", "run_status", "start_ns", "end_ns", "duration_s"):
            with self.subTest(key=key):
                row = dict(ROW)
                row.pop(key)
                result = self.append_cli(row)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(key, result.stderr)
        self.assertFalse(self.ledger.exists())

    def test_replay_continues_after_incomplete_harness_row_and_handles_scalar_tokens(self):
        invalid = dict(ROW)
        del invalid["bot"]
        rows = (invalid, dict(ROW, run_id=NEXT, tokens=11))
        self.ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))
        emit = mock.Mock(return_value=True)
        result = ledger_span.export(self.ledger, "", str(self.tmp / "checkpoint.json"), emitter=emit)
        self.assertEqual((result["exported"], result["failed"]), (1, 1))
        emit.assert_called_once()
        self.assertEqual(emit.call_args.args[1]["conductor.ledger.id"], NEXT)

    def test_duplicate_fails_and_verdict_and_update_are_different_events(self):
        self.assertEqual(self.append_cli(ROW).returncode, 0)
        for attempted in (ROW, dict(ROW, outcome="accepted")):
            duplicate = self.append_cli(attempted)
            self.assertEqual(duplicate.returncode, 2, duplicate.stdout)
            self.assertIn("duplicate, kept existing", duplicate.stderr)
        follow_up = {k: v for k, v in ROW.items() if k not in ("harness", "run_status", "start_ns", "end_ns", "duration_s")}
        for event in ("verdict", "update"):
            result = self.append_cli(dict(follow_up, event_type=event, outcome="accepted", review="accept"))
            self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        self.assertEqual([(r.get("event_type", "run"), r["outcome"]) for r in rows],
                         [("run", "pending"), ("verdict", "accepted"), ("update", "accepted")])
        emit = mock.Mock(return_value=True)
        result = ledger_span.export(self.ledger, "", str(self.tmp / "checkpoint.json"), emitter=emit)
        self.assertEqual(result["exported"], 1)
        emit.assert_called_once()

    def test_unavailable_provenance_keeps_run_row_span_and_child_exit(self):
        fake = self.tmp / "omp"
        for index, (policy, config, code) in enumerate([(self.tmp / "missing-policy", self.omp, 0),
                                                       (self.policy, self.tmp / "invalid.yml", 7),
                                                       (self.policy, self.tmp / "missing.yml", 0)]):
            with self.subTest(policy=policy.name, config=config.name, code=code):
                if config.name == "invalid.yml":
                    config.write_text("modelRoles: [\n")
                fake.write_text(f"#!/bin/sh\nexit {code}\n")
                fake.chmod(0o700)
                with mock.patch.dict(os.environ, dict(self.env, POLICY_DIR=str(policy), OMP_CONFIG=str(config))), \
                        mock.patch.object(ledger_span, "emit_run", return_value=True) as emit:
                    rc = observer.run_main(["--bot", "Nick", "--profile", "personal", "--item", "1",
                                            "--task", "task_1", "--role", "implement", "--harness", "omp",
                                            "--model-requested", "@implement", "--", str(fake)])
                self.assertEqual(rc, code)
                rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
                self.assertEqual(len(rows), index + 1)
                row = rows[-1]
                self.assertEqual([row[k] for k in ("policy_commit", "playbook_version", "model_roles_hash")], [None] * 3)
                self.assertIn("provenance_unavailable", row["flags"])
                self.assertEqual(row["exit"], code)
                emit.assert_called_once_with(row)

    def _session_fixture(self):
        # The cwd encoding of a path in Claude's projects directory is distinct from OMP's encoding.
        omp_root = self.tmp / "sessions"
        claude_root = self.tmp / "projects"
        wd = self.tmp / "nick.workspace"
        omp_project = omp_root / str(wd).replace("/", "-")
        claude_project = claude_root / str(wd).replace("/", "-").replace(".", "-")
        foreign = claude_root / "-unmapped"
        for directory in (omp_project, claude_project, foreign):
            directory.mkdir(parents=True)
        for path, mtime in ((omp_project / ("2026-12-06T00-00-00_" + RUN + ".jsonl"), NOW - 1),
                           (omp_project / ("2026-12-06T00-00-00_" + NEXT + ".jsonl"), NOW - 1),
                           (foreign / (OTHER + ".jsonl"), NOW - 2),
                           (claude_project / (OLD + ".jsonl"), NOW - observer.DAY_NS - 1),
                           (claude_project / "not-a-session.jsonl", NOW - 1)):
            path.write_bytes(b"\xffprivate data that must not be read")
            os.utime(path, ns=(mtime, mtime))
        self.seen.write_text(json.dumps({"run_id": RUN, "bot": "Nick", "start_ns": NOW - 3}) + "\n")
        return ["--omp-sessions", str(omp_root), "--claude-projects", str(claude_root),
                "--bot-root", f"Nick={wd}", "--seen", str(self.seen), "--ledger", str(self.ledger)]

    def test_check_counts_unwrapped_and_detects_native_drop_despite_summary(self):
        args = self._session_fixture()
        self.ledger.write_text(json.dumps(ROW) + "\n")
        snapshot = list(self.tmp.rglob("*"))
        fake_phoenix = lambda path, _: ([{"name": "conductor-personal", "id": "id"}] if path == "projects" else [
            {"name": "conductor.ledger", "attributes": {"conductor.ledger.id": RUN},
             "context": {"trace_id": ledger_span.run_fingerprint(RUN)[:32]}},
            {"name": "chat", "attributes": {"conductor.run_id": NEXT}, "context": {"trace_id": "another"}},
            {"name": "chat", "attributes": {"conductor.run_id": NEXT}, "context": {"trace_id": "another"}},
        ])
        out = io.StringIO()
        with mock.patch.object(observer.time, "time_ns", return_value=NOW), \
                mock.patch.object(observer, "_phoenix_pages", side_effect=fake_phoenix), redirect_stdout(out):
            self.assertEqual(observer.check_main(args), 0)
        self.assertEqual(json.loads(out.getvalue())["by_bot"], {
            "Nick": dict(seen=2, traced=1, ledgered=1, native_traced=1, unwrapped_sessions=1),
            "unknown": dict(seen=1, traced=0, ledgered=0, native_traced=0, unwrapped_sessions=1),
        })
        self.assertEqual(list(self.tmp.rglob("*")), snapshot)

    def test_scanner_outputs_importable_unwrapped_rows_without_making_traces(self):
        args = self._session_fixture()
        out = io.StringIO()
        with mock.patch.object(observer.time, "time_ns", return_value=NOW), redirect_stdout(out):
            self.assertEqual(observer.scan_main(args), 0)
        self.assertFalse(self.ledger.exists())
        self.assertNotIn("private", out.getvalue())
        rows = {r["run_id"]: r for r in map(json.loads, out.getvalue().splitlines())}
        self.assertEqual({k: v["bot"] for k, v in rows.items()}, {NEXT: "Nick", OTHER: "unknown"})
        self.assertEqual({k: v["harness"] for k, v in rows.items()}, {NEXT: "omp", OTHER: "claude"})
        for row in rows.values():
            self.assertEqual((row["run_status"], row["duration_s"]), ("unknown", None))
            self.assertEqual(self.append_cli(row).returncode, 0)
        emit = mock.Mock(return_value=True)
        result = ledger_span.export(self.ledger, "", str(self.tmp / "checkpoint.json"), emitter=emit)
        self.assertEqual((result["exported"], result["skipped"]), (0, 2))
        emit.assert_not_called()
        out = io.StringIO()
        with mock.patch.object(observer.time, "time_ns", return_value=NOW), redirect_stdout(out):
            self.assertEqual(observer.scan_main(args), 0)
        self.assertEqual(out.getvalue(), "")
