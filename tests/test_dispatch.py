import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from conductor_orca import quota
from tests.quota_fixtures import DAY, NOW, RULES, pools, usage

ROOT = Path(__file__).resolve().parents[1]
WT = "fixture::/some worktree"
SHA = "a" * 40
SONNET = "anthropic/claude-sonnet-5-5:high"
SOL = "openai-codex/gpt-6.2-sol:high"

JUDGE = '''
import json, os, sys
assert sys.argv[1] == "judge"
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
state = json.loads(args["--state"])
print(json.dumps({"answers": {"model_route": {"choice": state["default"],
    "confidence": float(os.environ.get("FAKE_CONFIDENCE", "0.97"))}, "high_risk": {"noul": 0}}}))
'''

ORCA = '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
verb = args[1]
if verb not in {"worker-start", "worker-show", "worker-stop", "dispatch-show", "show", "send"}:
    sys.exit(9)
meta = {key: value for key, value in os.environ.items() if key.startswith("CONDUCTOR_DISPATCH_")}
with open(os.environ["CALLS"], "a") as handle:
    print(json.dumps(dict(args=args, meta=meta, spec=sys.stdin.read() if "--spec-file" in args else None)), file=handle)
assert "--environment" in args and args[args.index("--environment") + 1] == "local" if verb != "send" else True
if verb == "worker-start":
    opt = lambda flag: args[args.index(flag) + 1]
    assert not ("--task" in args and "--spec-file" in args)
    assert not ("--repo" in args and opt("--worktree") not in ("new-child", "new-top-level"))
    d = "ctx_new" if "--retry-of" in args else "ctx_old"
    receipt = {"dispatch": {"id": d, "taskId": "task_orca", "runId": "run_test"},
        "worker": {"startOptions": {"launch": {"effective": {"agent": opt("--agent"), "model": opt("--model")}}}}}
    print(json.dumps({"ok": True, "result": receipt}))
elif verb == "worker-show":
    stopped = Path(os.environ["STOPPED"]).exists()
    receipt = {"dispatch": {"id": "ctx_old", "taskId": "task_orca", "runId": "run_test",
        "capabilityRevokedAt": "stopped-at" if stopped else None, "hostScope": {"kind": "local"}},
        "worker": {"worktreeId": "fixture::/some worktree"},
        "projection": {"liveness": {"verdict": "exited" if stopped else "live", "source": "execution_host"}}}
    print(json.dumps({"ok": True, "result": receipt}))
elif verb == "dispatch-show":
    print(json.dumps({"ok": True, "result": {"dispatch": {"id": os.environ.get("FAKE_LATEST", "ctx_old")}}}))
elif verb == "show":
    selector = args[args.index("--worktree") + 1]
    wt = "fixture::/some worktree" if selector != "name:wrong" else "fixture::/wrong"
    print(json.dumps({"ok": True, "result": {"worktree": {"id": wt, "head": "a" * 40, "repoId": "fixture"}}}))
elif verb == "worker-stop":
    if os.environ.get("FAKE_STOP") == "fail":
        print(json.dumps({"ok": False, "error": {"code": "stop_unknown"}}))
        sys.exit(1)
    if os.environ.get("FAKE_STOP") != "unproven":
        Path(os.environ["STOPPED"]).touch()
    print(json.dumps({"ok": True, "result": {"dispatchId": "ctx_old", "state": "stopped", "processAction": "closed_agent_terminal"}}))
'''


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        policy = self.root / "policy"
        shutil.copytree(ROOT / "tests/fixtures/policy", policy)
        self.write_json(policy / "providers.json", {"jev": {"decides": ["model_route"]}})
        git = ["git", "-C", str(policy), "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
               "-c", "user.email=fixture@example.test", "-c", "commit.gpgsign=false"]
        git_env = dict(os.environ, GIT_ALLOW_PROTOCOL="none")
        subprocess.run([*git, "init", "-q"], check=True, env=git_env)
        subprocess.run([*git, "commit", "--allow-empty", "-qm", "fixture"], check=True, env=git_env)
        self.task = self.root / "task json"
        self.spec = self.root / "spec with spaces.md"
        self.spec.write_text("Original assignment.\n", encoding="utf-8")
        self.checkpoint = self.root / "checkpoint with spaces.md"
        self.checkpoint.write_text("Next: repair one assertion.\nTest: run focused test.\n", encoding="utf-8")
        self.env = dict(os.environ, GIT_ALLOW_PROTOCOL="none", POLICY_DIR=str(policy),
                        OMP_CONFIG=str(ROOT / "tests/fixtures/omp.yml"), QUOTA_NOW=str(NOW),
                        ORCA=str(self.script("orca", ORCA)), CALLS=str(self.root / "calls"),
                        OMP=str(self.script("omp", 'import os; from pathlib import Path; print(Path(os.environ["USAGE"]).read_text())')),
                        CONDUCTOR=str(self.script("judge", JUDGE)), USAGE=str(self.root / "usage.json"),
                        ORCA_LEDGER=str(self.root / "ledger.jsonl"), QUOTA_STATE=str(self.root / "quota.json"),
                        ROUTE_LOG=str(self.root / "route.jsonl"), JEV_LOG=str(self.root / "judge.jsonl"),
                        CONDUCTOR_OTEL_LOG=str(self.root / "otel.log"), STOPPED=str(self.root / "stopped"),
                        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://invalid.test/")
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tier": "S"})
        self.write_json(self.env["USAGE"], usage())

    def script(self, name, source):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        path.chmod(0o700)
        return path

    def write_json(self, path, value):
        Path(path).write_text(json.dumps(value), encoding="utf-8")

    def records(self, name):
        p = Path(self.env[name])
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def run_bin(self, *args):
        return subprocess.run([sys.executable, "-I", str(ROOT / "bin/dispatch"), *args],
                              capture_output=True, text=True, env=self.env)

    def launch(self, *extra):
        return self.run_bin("--profile", "personal", "--item", "12", "--task-json", str(self.task),
                            "--spec-file", str(self.spec), "--repo", "id:fixture", *extra)

    def retry(self, *extra):
        return self.run_bin("handoff", "--dispatch", "ctx_old", "--task", "task_orca", "--worktree",
                            "name:some worktree", "--checkpoint", str(self.checkpoint), *extra)

    def test_native_claude_copies_spec_and_records_dispatch(self):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [call] = self.records("CALLS")
        self.assertEqual(call["args"], ["orchestration", "worker-start", "--environment", "local",
            "--worktree", "new-child", "--repo", "id:fixture", "--agent", "claude", "--model", "claude-sonnet-5-5",
            "--item", "12", "--spec-file", "-", "--json", "--full"])
        self.assertEqual(call["meta"]["CONDUCTOR_DISPATCH_BOT"], "Nick")
        self.assertEqual(call["meta"]["CONDUCTOR_DISPATCH_MODEL_REQUESTED"], SONNET)
        self.assertIn("Original assignment.\n", call["spec"])
        self.assertIn("after every commit or test run", call["spec"])
        self.assertIn("which model wrote which files", call["spec"])
        self.assertEqual(self.spec.read_text(), "Original assignment.\n")
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["dispatch"], row["item"], row["role"], row["model_requested"], row["model_actual"]),
                         ("ctx_old", 12, "implement", SONNET, "unknown"))
        self.assertEqual(row["model_launched"], SONNET)
        self.assertIn("policy_commit", row)

    def test_low_confidence_prints_escalation_without_touching_quota_or_orca(self):
        self.env["FAKE_CONFIDENCE"] = "0.69"
        result = self.launch()
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("low_confidence", result.stdout)
        self.assertIn("Nho", result.stderr)
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())
        self.assertEqual(self.records("CALLS"), [])
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_dry_run_uses_real_gate_but_no_persistent_writes_or_orca_calls(self):
        for role, expected in (("debug", SOL), ("chore", "minimax-code/MiniMax-M4:high")):
            with self.subTest(role=role):
                self.write_json(self.task, {"role": role})
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"--agent omp --model {expected}", result.stdout)
                for key in ("CALLS", "QUOTA_STATE", "ORCA_LEDGER", "JEV_LOG", "ROUTE_LOG", "CONDUCTOR_OTEL_LOG"):
                    self.assertFalse(Path(self.env[key]).exists(), key)

    def test_new_dispatch_uses_same_model_devin_in_omp(self):
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        result = self.launch("--worktree", "name:some worktree")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-5:high", result.stdout)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["model_launched"], "devin/claude-sonnet-5-5:high")

    def test_rotated_day_uses_target_when_native_still_blocked(self):
        raw = pools(anthropic=(0.9, 0.91, 6 * DAY))
        _, state, _, _ = quota.decide("implement", "claude", SONNET, "T-quota", raw, None, RULES, NOW)
        for key in RULES["pacing"]["rotation_pools"]:
            state["pools"][key]["day_start_left"] += state["pools"][key]["daily_budget"] + 0.001
        self.write_json(self.env["QUOTA_STATE"], state)
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-5:high", result.stdout)
        self.assertEqual(self.records("CALLS"), [])
        self.assertEqual(json.loads(Path(self.env["QUOTA_STATE"]).read_text())["virtual_day"], 0)

    def test_wait_and_exhausted_have_distinct_exit_codes_and_resets(self):
        for code, raw, reason in (
            (5, usage(anthropic=(0.9, 0.91, 6 * DAY), devin=()), "window_5h"),
            (6, usage(anthropic=(0, 1, 6 * DAY), codex=(("a@x", 0, 6 * DAY),),
                      devin=(("d@x", 0, 6 * DAY),)), "all_exhausted"),
        ):
            with self.subTest(reason=reason):
                self.write_json(self.env["USAGE"], raw)
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertRegex(result.stderr, r"reset.*anthropic=\d{4}-\d{2}-\d{2}T")
                self.assertNotIn("worker-start", result.stdout)
        self.assertEqual(self.records("CALLS"), [])

    def prepare_retry(self):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))

    def test_handoff_fences_old_writer_then_retries_same_task_and_loads_checkpoint(self):
        self.prepare_retry()
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.records("CALLS")
        stop = next(i for i, c in enumerate(calls) if c["args"][1] == "worker-stop")
        self.assertLess(stop, len(calls) - 1)
        self.assertEqual(calls[-1]["args"], ["orchestration", "worker-start", "--environment", "local",
            "--task", "task_orca", "--run", "run_test", "--retry-of", "ctx_old", "--worktree", "id:" + WT,
            "--agent", "omp", "--model", "devin/claude-sonnet-5-5:high", "--json", "--full"])
        [initial, retry] = self.records("ORCA_LEDGER")
        resume = self.root / "checkpoints" / (initial["checkpoint_id"] + ".md")
        self.assertIn(str(resume), calls[0]["spec"])
        self.assertEqual(resume.read_text(), self.checkpoint.read_text())
        self.assertEqual((retry["dispatch"], retry["retry_of"], retry["reason"], retry["sha"], retry["attempt"]),
                         ("ctx_new", "ctx_old", "window_5h", SHA, 2))

    def test_handoff_does_not_start_after_failed_or_unproven_stop(self):
        self.prepare_retry()
        for mode in ("fail", "unproven"):
            with self.subTest(mode=mode):
                self.env["FAKE_STOP"] = mode
                result = self.retry()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(sum(c["args"][1] == "worker-start" for c in self.records("CALLS")), 1)
                self.assertFalse((self.root / "checkpoints").exists())

    def test_handoff_refuses_different_worktree_before_stop(self):
        self.prepare_retry()
        result = self.retry("--worktree", "name:wrong")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("worktree", result.stderr)
        self.assertFalse(any(c["args"][1] == "worker-stop" for c in self.records("CALLS")))

    def test_handoff_refuses_superseded_dispatch_without_touching_checkpoint(self):
        self.prepare_retry()
        self.env["FAKE_LATEST"] = "ctx_newer"
        result = self.retry()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c["args"][1] == "worker-stop" for c in self.records("CALLS")))
        self.assertFalse((self.root / "checkpoints").exists())

    def test_new_dispatch_does_not_switch_model_family_for_quota(self):
        self.write_json(self.task, {"role": "chore"})
        self.write_json(self.env["USAGE"], usage(minimax=(0.44, 0.91, 6 * DAY)))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not in the approved model route", result.stderr)
        self.assertNotIn("worker-start", result.stdout)
