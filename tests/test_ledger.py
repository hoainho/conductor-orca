import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from conductor_orca import ledger
from tests.o2_fixtures import OMP_CONFIG


RECORD = {
    "ts": "2026-11-23T12:00:00Z", "company": "personal", "item": "1", "dispatch": "d1",
    "role": "implement", "model_requested": "@implement", "model_actual": "devin/claude-sonnet-5-6:high",
    "provider": "devin", "attempt": 1, "outcome": "accepted",
}


class LedgerAppendTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.policy = os.path.join(self.d, "policy")
        os.makedirs(self.policy)
        with open(os.path.join(self.policy, "playbook.md"), "w") as f:
            f.write("# Company bot playbook (v7, 2026-11-23)\n")
        subprocess.run(["git", "init", "-q", "-b", "main", self.policy], check=True)
        subprocess.run(["git", "-C", self.policy, "add", "."], check=True)
        subprocess.run(["git", "-C", self.policy, "-c", "user.name=Test", "-c", "user.email=t@t",
                        "commit", "-qm", "policy"], check=True)
        self.path = os.path.join(self.d, "out", "ledger.jsonl")

    def test_stamps_provenance_validates_and_appends_one_line(self):
        out = ledger.append_record(RECORD, self.path, self.policy, OMP_CONFIG)
        self.assertEqual(out["schema_version"], 1)
        self.assertEqual(out["playbook_version"], "v7")
        self.assertEqual(len(out["policy_commit"]), 40)
        self.assertEqual(len(out["model_roles_hash"]), 64)
        with open(self.path) as f:
            self.assertEqual(json.loads(f.read()), out)

    def test_invalid_record_is_not_appended(self):
        bad = dict(RECORD)
        bad.pop("outcome")
        with self.assertRaises(ledger.LedgerError):
            ledger.append_record(bad, self.path, self.policy, OMP_CONFIG)
        self.assertFalse(os.path.exists(self.path))


class LedgerResultTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "ledger.jsonl"
        self.fake = self.root / "orca"
        self.fake.write_text(f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path
assert sys.argv[1:3] == ["orchestration", "worker-show"]
assert sys.argv[sys.argv.index("--dispatch") + 1] == "ctx_1"
if barrier := os.environ.get("RESULT_BARRIER"):
    path = Path(barrier)
    (path / str(os.getpid())).touch()
    deadline = time.monotonic() + 2
    while len(list(path.iterdir())) < 2:
        if time.monotonic() >= deadline:
            sys.exit(1)
        time.sleep(0.01)
print(os.environ["WORKER_RECEIPT"])
""", encoding="utf-8")
        self.fake.chmod(0o700)
        self.pending = dict(RECORD, task="task_1", dispatch="ctx_1", lineage="unit", outcome="pending",
                            dispatch_event="dispatch", model_launched="openai-codex/gpt-test",
                            ts="2026-12-22T00:00:00Z")
        self.initial = json.dumps(self.pending) + "\n"
        self.path.write_text(self.initial, encoding="utf-8")
        self.receipt = {"ok": True, "result": {"dispatch": {"id": "ctx_1", "taskId": "task_1",
                        "status": "completed", "completedAt": "2026-12-22T01:12:00Z"},
                        "worker": {"state": "succeeded", "message": "PRIVATE_RECEIPT_MARKER"}}}
        self.repo = Path(__file__).resolve().parents[1]

    def command(self, *args):
        return [sys.executable, "-I", "-B", str(self.repo / "bin/ledger-append"), "result",
                "--profile", "personal", "--dispatch", "ctx_1", *args]

    def env(self):
        return dict(os.environ, ORCA_LEDGER=str(self.path), ORCA=str(self.fake),
                    POLICY_DIR=str(self.repo / "tests/fixtures/policy"),
                    OMP_CONFIG=str(self.repo / "tests/fixtures/omp.yml"),
                    WORKER_RECEIPT=json.dumps(self.receipt))

    def run_result(self, *args):
        return subprocess.run(self.command(*args), env=self.env(), capture_output=True, text=True, timeout=10)

    def test_requires_evidence_and_terminal_orca_state(self):
        no_evidence = self.run_result("--outcome", "accepted")
        self.assertNotEqual(no_evidence.returncode, 0)
        self.receipt["result"]["dispatch"]["status"] = "dispatched"
        live = self.run_result("--outcome", "accepted", "--evidence", "owner:e42")
        self.assertEqual(live.returncode, 2)
        self.assertEqual(self.path.read_text(), self.initial)
        self.assertNotIn("PRIVATE_RECEIPT_MARKER", live.stderr)

    def test_result_records_distinct_states_and_is_idempotent(self):
        args = ("--outcome", "send_back", "--evidence", "review:ctx_review")
        first, again = self.run_result(*args), self.run_result(*args)
        self.assertEqual((first.returncode, again.returncode), (0, 0), first.stderr + again.stderr)
        self.assertTrue(self.path.read_text().startswith(self.initial))
        before, result = (json.loads(line) for line in self.path.read_text().splitlines())
        self.assertEqual(before, self.pending)
        self.assertEqual((result["event_type"], result["dispatch_event"], result["run_status"], result["outcome"],
                          result["result_evidence"], result["completed_at"]),
                         ("verdict", "result", "succeeded", "send_back", "review:ctx_review",
                          "2026-12-22T01:12:00Z"))
        self.assertNotIn("PRIVATE_RECEIPT_MARKER", first.stdout + first.stderr + self.path.read_text())
        self.assertEqual(self.run_result("--outcome", "accepted", "--evidence", "owner:e42").returncode, 2)
        self.assertEqual(len(self.path.read_text().splitlines()), 2)

    def test_two_processes_append_a_single_final_result(self):
        cmd = self.command("--outcome", "abandoned", "--evidence", "owner:e42")
        barrier = self.root / "barrier"
        barrier.mkdir()
        env = dict(self.env(), RESULT_BARRIER=str(barrier))
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as one, \
                subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as two:
            a, b = one.communicate(timeout=10), two.communicate(timeout=10)
        self.assertEqual((one.returncode, two.returncode), (0, 0), (a, b))
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([row["outcome"] for row in rows], ["pending", "abandoned"])

    def test_observer_exit_status_does_not_prevent_recording_result(self):
        with self.path.open("a") as handle:
            print(json.dumps(dict(self.pending, dispatch_event=None, harness="omp", event_type="run",
                                  exit=-15, run_status="aborted", outcome="abandoned")), file=handle)
        result = self.run_result("--outcome", "send_back", "--evidence", "review:ctx_review")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["outcome"], "send_back")

    def test_replace_records_new_evidence_and_preserves_the_superseded_line(self):
        self.path.write_text(self.initial + '{bad json\n' + json.dumps(
            dict(self.pending, dispatch_event=None, outcome="accepted")) + "\n")
        before = self.path.read_text()
        stale = self.run_result("--replace", "2", "--outcome", "send_back", "--evidence", "review:ctx_review")
        self.assertEqual(stale.returncode, 2, stale.stderr)
        self.assertIn("line 3", stale.stderr)
        fixed = self.run_result("--replace", "3", "--outcome", "send_back", "--evidence", "review:ctx_review")
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        self.assertTrue(self.path.read_text().startswith(before))
        result = json.loads(fixed.stdout)
        self.assertEqual((result["replaces_line"], result["result_evidence"], result["outcome"]),
                         (3, "review:ctx_review", "send_back"))
        self.assertEqual(len(self.path.read_text().splitlines()), 4)
        latest = self.run_result("--outcome", "send_back", "--evidence", "review:ctx_review")
        self.assertEqual(latest.returncode, 0, latest.stderr)
        same_evidence = self.run_result("--replace", "4", "--outcome", "failed", "--evidence", "review:ctx_review")
        self.assertEqual(same_evidence.returncode, 2, same_evidence.stderr)
        self.assertIn("new evidence", same_evidence.stderr)
        self.assertEqual(len(self.path.read_text().splitlines()), 4)

    def test_concurrent_replacements_cannot_both_replace_the_same_line(self):
        first = self.run_result("--outcome", "accepted", "--evidence", "owner:old")
        self.assertEqual(first.returncode, 0, first.stderr)
        barrier = self.root / "barrier"
        barrier.mkdir()
        env = dict(self.env(), RESULT_BARRIER=str(barrier))
        common = ("--replace", "2", "--outcome", "send_back", "--evidence")
        with subprocess.Popen(self.command(*common, "review:first"), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as one, \
                subprocess.Popen(self.command(*common, "review:second"), env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True) as two:
            results = [proc.communicate(timeout=10) for proc in (one, two)]
        self.assertEqual(sorted([one.returncode, two.returncode]), [0, 2], results)
        winner, loser = (results if one.returncode == 0 else results[::-1])
        self.assertIn("line 3", loser[1])
        original, fixed = (json.loads(line) for line in self.path.read_text().splitlines()[1:])
        self.assertEqual(original, json.loads(first.stdout))
        self.assertEqual(fixed, json.loads(winner[0]))
        self.assertEqual(fixed["replaces_line"], 2)

    def test_result_starts_on_new_line_after_a_torn_tail(self):
        torn = self.initial.encode() + b'{"company":"personal","dispa'
        self.path.write_bytes(torn)
        result = self.run_result("--outcome", "accepted", "--evidence", "owner:e42")
        self.assertEqual(result.returncode, 0, result.stderr)
        content = self.path.read_bytes()
        self.assertTrue(content.startswith(torn + b"\n"))
        self.assertEqual(len(content.splitlines()), 3)
        self.assertEqual(json.loads(content.splitlines()[-1]), json.loads(result.stdout))

    def test_legacy_verdict_is_not_overwritten(self):
        with self.path.open("a", encoding="utf-8") as handle:
            print(json.dumps(dict(self.pending, dispatch_event=None, event_type="verdict",
                                  outcome="accepted", evidence="owner:e1")), file=handle)
        final = self.run_result("--outcome", "failed", "--evidence", "test:report")
        self.assertEqual(final.returncode, 2, final.stderr)
        self.assertEqual(len(self.path.read_text().splitlines()), 2)

    def test_human_outcome_on_harness_row_is_not_overwritten(self):
        with self.path.open("a", encoding="utf-8") as handle:
            print(json.dumps(dict(self.pending, dispatch_event=None, harness="omp",
                                  review="send_back", outcome="send_back")), file=handle)
        result = self.run_result("--outcome", "accepted", "--evidence", "owner:e42")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(len(self.path.read_text().splitlines()), 2)

if __name__ == "__main__":
    unittest.main()
