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
from tests.quota_fixtures import NOW, make_db, usage

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "21de2851-f65d-4be3-bb49-31a006381ba5"


class ObserverTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.policy = Path(make_repo(self.root, "test@example.test", name="policy"))
        (self.policy / "playbook.md").write_text("# Policy (v8)\n")
        self.config = self.root / "omp.yml"
        self.config.write_text("modelRoles: {}\n")
        self.ledger = self.root / "ledger.jsonl"
        self.seen = self.root / "seen.jsonl"
        self.env = dict(os.environ, POLICY_DIR=str(self.policy), OMP_CONFIG=str(self.config),
                        ORCA_LEDGER=str(self.ledger), CONDUCTOR_OBSERVER_SEEN=str(self.seen),
                        CONDUCTOR_OTEL_LOG=str(self.root / "otel.log"),
                        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="https://blocked.invalid/v1/traces")

    def test_omp_attempt_auto_ledgers_failure_models_and_rotation(self):
        # No network or provider call. The executable produces the persisted OMP format.
        fake = self.root / "omp"
        fake.write_text(
            "#!" + sys.executable + "\n"
            "import os, sys, json\n"
            "from pathlib import Path\n"
            "a = sys.argv\n"
            "rid = a[a.index('--session-id') + 1]\n"
            "assert 'conductor.profile=personal' in os.environ['OTEL_RESOURCE_ATTRIBUTES']\n"
            "p = Path(a[a.index('--session-dir') + 1]) / ('time_' + rid + '.jsonl')\n"
            "with p.open('w') as f:\n"
            "    for model, provider, account in [('model-a', 'openai-codex', 17), ('model-b', 'devin', 22)]:\n"
            "        msg = dict(role='assistant', model=model, provider=provider, credentialId=account,\n"
            "            usage=dict(input=0, output=3, cacheRead=5), content='private transcript text')\n"
            "        print(json.dumps(dict(type='message', message=msg)), file=f)\n"
            "sys.exit(7)\n"
        )
        fake.chmod(0o700)
        run = subprocess.run([sys.executable, str(ROOT / "bin/observer-run"), "--bot", "Nick",
                              "--profile", "personal", "--item", "42", "--task", "task_42",
                              "--role", "implement", "--model-requested", "@implement",
                              "--harness", "omp", "--run-id", RUN_ID, "--virtual-day", "2",
                              "--retry-of", "ctx_previous", "--", str(fake), "--session-dir", str(self.root)],
                             env=self.env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 7, run.stderr)
        seen = json.loads(self.seen.read_text())
        row = json.loads(self.ledger.read_text())
        self.assertEqual((seen["run_id"], row["run_id"], row["bot"], row["company"], row["item"], row["task"]),
                         (RUN_ID, RUN_ID, "Nick", "personal", "42", "task_42"))
        self.assertEqual((row["exit"], row["outcome"]), (7, "pending"))
        self.assertEqual((row["run_status"], row["model_requested"], row["model_actual"], row["provider"], row["account"]),
                         ("failed", "@implement", "model-b", "devin", "22"))
        self.assertEqual(row["tokens"], {"input": 0, "output": 6, "cache_read": 10})
        self.assertEqual((row["route_switches"], row["retry_of"], row["virtual_day"]), (1, "ctx_previous", 2))
        self.assertNotIn("private transcript text", self.ledger.read_text())
        self.assertIn("OTLP span dropped", (self.root / "otel.log").read_text())

    def test_devin_weekly_precondition_is_a_quota_signal_not_a_task_failure(self):
        fake = self.root / "omp"
        fake.write_text(
            "#!" + sys.executable + "\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            "a = sys.argv\n"
            "rid = a[a.index('--session-id') + 1]\n"
            "p = Path(a[a.index('--session-dir') + 1]) / ('time_' + rid + '.jsonl')\n"
            "msg = dict(role='assistant', model='gpt-6-2-sol', provider='devin', credentialId=42, "
            "stopReason='error', errorMessage='failed_precondition: weekly usage quota has been exhausted')\n"
            "p.write_text(json.dumps(dict(type='message', message=msg)) + '\\n')\n"
            "sys.exit(7)\n"
        )
        fake.chmod(0o700)
        run = subprocess.run([sys.executable, str(ROOT / "bin/observer-run"), "--bot", "Nick",
                              "--profile", "personal", "--item", "42", "--task", "task_42",
                              "--role", "implement", "--model-requested", "devin/gpt-6-2-sol",
                              "--harness", "omp", "--dispatch", "ctx_old", "--", str(fake),
                              "--session-dir", str(self.root)], env=self.env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 7, run.stderr)
        row = json.loads(self.ledger.read_text())
        self.assertEqual((row.get("reason"), row.get("credential_id"), row["run_status"], row["outcome"]),
                         ("weekly_exhausted", 42, "quota", "pending"))
        self.assertNotIn("failed_precondition", self.ledger.read_text())

    def test_wrapped_devin_attempt_is_interrupted_on_reported_overage(self):
        raw = usage(devin=(("devin@example.test", .5, 86400),))
        next(r for r in raw["reports"] if r["provider"] == "devin")["metadata"]["overageBalanceUsd"] = -.25
        agent = self.root / "agent"
        make_db(agent, raw=raw)
        command = (
            "#!" + sys.executable + "\n"
            "import json, signal, sys\n"
            "from pathlib import Path\n"
            "a = sys.argv\n"
            "rid = a[a.index('--session-id') + 1]\n"
            "p = Path(a[a.index('--session-dir') + 1]) / ('time_' + rid + '.jsonl')\n"
            "msg = dict(role='assistant', model='gpt-6-2-sol', provider='devin', credentialId=101)\n"
            "p.write_text(json.dumps(dict(type='message', message=msg)) + '\\n')\n"
            "signal.pause()\n"
        )
        fake = self.root / "omp"
        fake.write_text(command)
        fake.chmod(0o700)
        args = ["--bot", "Nick", "--profile", "personal", "--item", "42", "--task", "task_42",
                "--role", "implement", "--model-requested", "devin/gpt-6-2-sol", "--harness", "omp",
                "--dispatch", "ctx_old", "--", str(fake), "--session-dir", str(self.root)]
        with mock.patch.dict(os.environ, self.env | {"PI_CODING_AGENT_DIR": str(agent), "OMP_PROFILE": "",
                                                   "QUOTA_STATE": str(self.root / "quota.json"), "QUOTA_NOW": str(NOW)}), \
             mock.patch.object(observer, "DEVIN_POLL_SECONDS", .05), \
             mock.patch.object(observer.quota, "read_live_usage", return_value=raw) as sample, \
             mock.patch.object(observer.ledger_span, "emit_run", return_value=True):
            self.assertEqual(observer.run_main(args), 143)
        sample.assert_called_with("devin")
        row = json.loads(self.ledger.read_text())
        self.assertEqual((row["run_status"], row["reason"], row["credential_id"], row["dispatch"]),
                         ("quota", "devin_seat_stopped", 101, "ctx_old"))

    def test_duplicate_run_key_and_metadata_in_replay(self):
        row = {"run_id": RUN_ID, "schema_version": 1, "ts": "2026-12-07T00:00:00+00:00",
               "start_ns": 1796601599000000000, "end_ns": 1796601600000000000,
               "company": "client-a", "bot": "Yara", "item": "17", "dispatch": "ctx_3",
               "task": "task_17", "role": "review", "harness": "claude",
               "model_requested": "sonnet", "model_actual": "claude-sonnet-test", "provider": "anthropic",
               "account": "slot-1", "attempt": 1, "outcome": "failed", "run_status": "failed",
               "duration_s": 1, "tokens": {"input": 0, "output": 5}, "retry_of": "ctx_2", "virtual_day": 1}
        ledger.append_record(row, path=self.ledger, policy_path=self.policy, omp_config={"modelRoles": {}})
        with self.assertRaisesRegex(ledger.DuplicateRunError, "duplicate, kept existing"):
            ledger.append_record(row, path=self.ledger, policy_path=self.policy, omp_config={"modelRoles": {}})
        self.assertEqual(len(self.ledger.read_text().splitlines()), 1)
        emitter = mock.Mock(return_value=True)
        result = ledger_span.export(str(self.ledger), "", str(self.root / "state.json"), emitter=emitter)
        self.assertEqual(result["exported"], 1)
        attrs = emitter.call_args.args[1]
        self.assertEqual((attrs["conductor.bot"], attrs["gen_ai.response.model"], attrs["gen_ai.usage.input_tokens"],
                          attrs["conductor.retry_of"], attrs["conductor.virtual_day"]),
                         ("Yara", "claude-sonnet-test", 0, "ctx_2", 1))
        self.assertEqual((emitter.call_args.kwargs["profile"], emitter.call_args.kwargs["end_ns"],
                          emitter.call_args.kwargs["status"]), ("client-a", row["end_ns"], "error"))

    def test_check_only_counts_matched_distinct_run_ids_and_does_not_write(self):
        from conductor_orca.observer import coverage

        self.seen.write_text("\n".join(json.dumps({"run_id": rid, "bot": bot, "start_ns": ts}) for rid, bot, ts in
                                        [("one", "Nick", 20), ("two", "Nick", 21), ("three", "Yara", 22),
                                         ("old", "Nick", 9)]) + "\n")
        self.ledger.write_text('{"run_id":"one"}\n{"run_id":"one"}\n{"run_id":"old"}\n')
        files = {p: p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        result = coverage(self.seen, self.ledger, {"one", "three", "old", "foreign"}, 10, 23)
        self.assertEqual(result, {"Nick": {"seen": 2, "traced": 1, "ledgered": 1, "native_traced": 0, "unwrapped_sessions": 0},
                                  "Yara": {"seen": 1, "traced": 1, "ledgered": 0, "native_traced": 0, "unwrapped_sessions": 0}})
        self.assertEqual(files, {p: p.read_bytes() for p in self.root.iterdir() if p.is_file()})

    def test_claude_dedupes_assistant_record_fragments(self):
        from conductor_orca.observer import usage_summary

        transcript = self.root / (RUN_ID + ".jsonl")
        rows = [{"type": "assistant", "message": {"id": rid, "model": "claude-test", "usage":
                 {"input_tokens": 2, "output_tokens": n, "cache_creation_input_tokens": 4}}}
                for rid, n in [("request-1", 1), ("request-1", 3), ("request-2", 2)]]
        transcript.write_text("\n".join(map(json.dumps, rows)))
        usage = usage_summary("claude", [transcript], "plan-slot")
        self.assertEqual(usage, {"model_actual": "claude-test", "provider": "anthropic", "account": "plan-slot",
                                 "tokens": {"input": 4, "output": 5, "cache_write": 8}, "route_switches": 0})

    def test_claude_attempt_auto_ledgers_final_usage_and_account(self):
        fake = self.root / "claude"
        fake.write_text(
            "#!" + sys.executable + "\n"
            "import os, sys, json\n"
            "from pathlib import Path\n"
            "a = sys.argv\n"
            "rid = a[a.index('--session-id') + 1]\n"
            "assert os.environ['CLAUDE_CODE_ENABLE_TELEMETRY'] == '1'\n"
            "assert os.environ['CLAUDE_CODE_ENHANCED_TELEMETRY_BETA'] == '1'\n"
            "assert os.environ['OTEL_LOG_ASSISTANT_RESPONSES'] == '0'\n"
            "assert 'OTEL_EXPORTER_OTLP_HEADERS' not in os.environ\n"
            "d = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects' / 'check'\n"
            "d.mkdir(parents=True)\n"
            "msg = dict(model='claude-test', id='request-1', usage={'input_tokens': 3, 'output_tokens': 2})\n"
            "(d / (rid + '.jsonl')).write_text(json.dumps(dict(type='assistant', message=msg)))\n"
        )
        fake.chmod(0o700)
        run = subprocess.run([sys.executable, str(ROOT / "bin/observer-run"), "--bot", "Vesper",
                              "--profile", "client-a", "--item", "18", "--task", "task_18",
                              "--role", "review", "--model-requested", "sonnet", "--account", "max-slot",
                              "--harness", "claude", "--", str(fake)], capture_output=True, text=True,
                             env=dict(self.env, CLAUDE_CONFIG_DIR=str(self.root), OTEL_EXPORTER_OTLP_HEADERS="fixture"))
        self.assertEqual(run.returncode, 0, run.stderr)
        row = json.loads(self.ledger.read_text())
        self.assertEqual((row["outcome"], row["run_status"], row["model_actual"], row["provider"], row["account"]),
                         ("pending", "succeeded", "claude-test", "anthropic", "max-slot"))
        self.assertEqual(row["tokens"], {"input": 3, "output": 2})
