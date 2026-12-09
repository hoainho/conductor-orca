from concurrent.futures import ThreadPoolExecutor
import contextlib
import fcntl
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from conductor_orca import dispatch, observer, quota
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, pools, usage

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
SONNET = "anthropic/claude-sonnet-5-5:high"
SOL = "openai-codex/gpt-6.2-sol:high"
HAIKU = "devin/claude-haiku-5-5:high"
ROUTE_CLI = ROOT / "tests/route_cli_fixture.py"

JUDGE = '''
import json, os, sys
assert sys.argv[1] == "judge"
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
state = json.loads(args["--state"])
print(json.dumps({"answers": {"model_route": {"choice": os.environ.get("FAKE_CHOICE", state["default"]),
    "confidence": float(os.environ.get("FAKE_CONFIDENCE", "0.97"))},
    "high_risk": {"noul": float(
        (state["default"].startswith("claude") and os.environ.get("FAKE_CLAUDE_HIGH_RISK"))
        or os.environ.get("FAKE_HIGH_RISK", "0"))}}}))
'''

ORCA = '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[:3] == ["bot", "item", "show"]:
    assert args[4:] == ["--environment", "local", "--json"]
    mode = os.environ.get("FAKE_ITEM_EVENT", "owner")
    number = int(args[3])
    with open(os.environ["OWNER_CALLS"], "a") as handle:
        print(json.dumps(number), file=handle)
    event = {"id": "event_42", "actor": {"kind": "bot" if mode == "bot" else "owner"},
             "kind": "status" if mode == "status" else "commented",
             "data": {"text": "Edited owner comment" if mode == "edited" else "Run this task on Claude Sonnet."}}
    if mode == "cli-error":
        print(json.dumps({"ok": False, "error": {"code": "permission_denied"}}))
        sys.exit(1)
    print(json.dumps({"ok": True, "result": {"item": {"number": number + (mode == "wrong-item")},
                                             "events": [] if mode == "missing" else [event, dict(event, id="event_43")]}}))
    sys.exit(0)
verb = args[1]
if verb not in {"worker-start", "worker-show", "worker-stop", "dispatch-show", "show", "send", "create", "list",
                "wait"}:
    sys.exit(9)
probe = {}
if os.environ.get("FAKE_LOCK_PROBE"):   # whether a dispatch holds the worktree lock while it makes this call
    import fcntl
    from hashlib import sha256
    target = Path(os.environ["FAKE_NEW_WORKTREE"].split("::", 1)[1]).resolve()
    lock = (Path(os.environ["HOME"]) / ".conductor/claude-worktree-locks"   # the route fixture's account home
            / sha256(os.fsencode(target)).hexdigest())
    probe["locked"] = False
    if lock.exists():
        with open(lock, "rb") as held:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(held, fcntl.LOCK_UN)
            except BlockingIOError:
                probe["locked"] = True
with open(os.environ["CALLS"], "a") as handle:
    print(json.dumps(dict(args=args, spec=sys.stdin.read() if "--spec-file" in args else None, **probe)), file=handle)
assert "--environment" in args and args[args.index("--environment") + 1] == "local" if verb != "send" else True
if args[0] == "terminal" and verb in ("create", "wait"):
    if verb == "create":
        terminal = {"handle": "term_fake", "worktreeId": args[args.index("--worktree") + 1][3:],
                    "executionHostId": os.environ.get("FAKE_TERMINAL_HOST", "local")}
        print(json.dumps({"ok": True, "result": {"terminal": terminal}}))
    else:
        print(json.dumps({"ok": True, "result": {"wait": {"satisfied": not os.environ.get("FAKE_TUI_BUSY")}}}))
    sys.exit(0)
if verb == "create":
    assert args[0] == "worktree" and "--agent" not in args
    wt = os.environ["FAKE_NEW_WORKTREE"]
    print(json.dumps({"ok": True, "result": {"worktree": {"id": wt, "repoId": "fixture", "hostId": "local",
                                                           "path": wt.split("::", 1)[1]}}}))
    sys.exit(0)
if verb == "list":
    assert args[0] == "agent"
    agents = [{"agent": "claude"}] if os.environ.get("FAKE_OPEN_CLAUDE") else []
    agents = json.loads(os.environ.get("FAKE_AGENTS") or "null") or agents
    print(json.dumps({"ok": True, "result": {"agents": agents, "truncated": False}}))
    sys.exit(0)
if verb == "worker-start":
    opt = lambda flag: args[args.index(flag) + 1]
    assert not ("--task" in args and "--spec-file" in args)
    assert not ("--repo" in args and opt("--worktree") not in ("new-child", "new-top-level"))
    if os.environ.get("FAKE_NO_START_RECEIPT"):
        sys.exit(1)
    if "--terminal" in args:
        assert not {"--agent", "--model", "--effort"}.intersection(args)
    elif opt("--agent") == "claude" and os.environ.get("GUARD_AT_START"):
        worktree = Path(os.environ["FAKE_NEW_WORKTREE"].split("::", 1)[1])
        settings_path = worktree / ".claude/settings.json"
        settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
        env = settings.get("env", {})
        scope = Path(env["CONDUCTOR_SCOPE_FILE"]) if "CONDUCTOR_SCOPE_FILE" in env else None
        snapshot = {"settings": settings, "scope": json.loads(scope.read_text()) if scope else None,
                    "scope_mode": scope.stat().st_mode & 0o777 if scope else None}
        Path(os.environ["GUARD_AT_START"]).write_text(json.dumps(snapshot))
    d = "ctx_new" if "--retry-of" in args else "ctx_old"
    state = os.environ.get("FAKE_START_STATE", "ready") if d == "ctx_old" else "ready"
    effective = {} if "--terminal" in args else {
        "agent": opt("--agent"), "model": os.environ.get("FAKE_START_MODEL", opt("--model"))}
    receipt = {"dispatchId": d, "taskId": "task_orca", "runId": "run_test", "state": state,
        "launch": {"effective": effective}}
    worktree = opt("--worktree")
    action = {"new-child": "created_child", "new-top-level": "created_top_level"}.get(worktree)
    if action and os.environ.get("FAKE_NEW_WORKTREE"):
        receipt["effects"] = [{"kind": "worktree", "action": action, "id": os.environ["FAKE_NEW_WORKTREE"]}]
    if state == "outcome_unknown":
        receipt.update(stage="turn_start_unobserved", turnStart="unobserved")
    print(json.dumps({"ok": True, "result": receipt}))
    sys.exit(0 if state == "ready" else 1)
elif verb == "worker-show":
    stopped = Path(os.environ["STOPPED"]).exists()
    receipt = {"dispatch": {"id": "ctx_old", "taskId": "task_orca", "runId": "run_test",
        "capabilityRevokedAt": "stopped-at" if stopped else None, "hostScope": {"kind": "local"}},
        "worker": {"worktreeId": os.environ["FAKE_NEW_WORKTREE"]},
        "projection": {"liveness": {"verdict": "exited" if stopped else "live", "source": "execution_host"}}}
    print(json.dumps({"ok": True, "result": receipt}))
elif verb == "dispatch-show":
    latest = "ctx_newer" if Path(os.environ["STOPPED"]).exists() and os.environ.get("FAKE_LATEST_AFTER_STOP") else os.environ.get("FAKE_LATEST", "ctx_old")
    print(json.dumps({"ok": True, "result": {"dispatch": {"id": latest}}}))
elif verb == "show":
    selector = args[args.index("--worktree") + 1]
    wt = os.environ["FAKE_NEW_WORKTREE"] if selector != "name:wrong" else "fixture::/wrong"
    print(json.dumps({"ok": True, "result": {"worktree": {"id": wt, "head": "a" * 40, "repoId": "fixture",
                                                           "hostId": os.environ.get("FAKE_HOST", "local")}}}))
elif verb == "worker-stop":
    if os.environ.get("FAKE_STOP") == "fail":
        print(json.dumps({"ok": False, "error": {"code": "stop_unknown"}}))
        sys.exit(1)
    if os.environ.get("FAKE_STOP") != "unproven":
        Path(os.environ["STOPPED"]).touch()
    if os.environ.get("FAKE_FINAL_CHECKPOINT"):
        Path(os.environ["CHECKPOINT"]).write_text(os.environ["FAKE_FINAL_CHECKPOINT"])
    receipt = {"dispatchId": "ctx_old", "state": "stopped", "processAction": "closed_agent_terminal"}
    if os.environ.get("FAKE_STOP") == "helper_live":
        receipt["helpers"] = [{"dispatchId": "ctx_helper", "state": "outcome_unknown"}]
    print(json.dumps({"ok": True, "result": receipt}))
elif verb == "send":
    sys.exit(1)  # model an undelivered notice without contacting Orca
'''


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.task = self.root / "task json"
        policy = self.root / "policy"
        shutil.copytree(ROOT / "tests/fixtures/policy", policy)
        self.providers = policy / "providers.json"
        providers = json.loads(self.providers.read_text())
        providers["roles"]["debug"] = "find a root cause"
        providers["providers"]["openai-codex"]["allowed_roles"].append("debug")
        self.write_json(self.providers, dict(providers, jev={"decides": ["model_route"]}))
        self.profile = policy / "profiles" / "personal.json"
        profile = json.loads(self.profile.read_text())
        self.write_json(self.profile, dict(profile, repos=[
            {"orca_repo": "id:fixture", "name": "fixture", "tests": {}, "nano_brain_workspace": "fixture"}]))
        git = ["git", "-C", str(policy), "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture",
               "-c", "user.email=fixture@example.test", "-c", "commit.gpgsign=false"]
        git_env = dict(os.environ, GIT_ALLOW_PROTOCOL="none")
        subprocess.run([*git, "init", "-q"], check=True, env=git_env)
        subprocess.run([*git, "commit", "--allow-empty", "-qm", "fixture"], check=True, env=git_env)
        self.spec = self.root / "spec with spaces.md"
        self.spec.write_text("Original assignment.\n", encoding="utf-8")
        self.checkpoint = self.root / "checkpoint with spaces.md"
        self.checkpoint.write_text("Next: repair one assertion.\nTest: run focused test.\n", encoding="utf-8")
        self.env = dict(os.environ, HOME=str(self.root), GIT_ALLOW_PROTOCOL="none", POLICY_DIR=str(policy),
                        OMP_CONFIG=str(ROOT / "tests/fixtures/omp.yml"), QUOTA_NOW=str(NOW),
                        ORCA=str(self.script("orca", ORCA)), CALLS=str(self.root / "calls"),
                        OWNER_CALLS=str(self.root / "owner-calls"),
                        OMP=str(self.script("omp", 'import os; from pathlib import Path; print(Path(os.environ["USAGE"]).read_text())')),
                        CONDUCTOR=str(self.script("judge", JUDGE)), USAGE=str(self.root / "usage.json"),
                        ORCA_LEDGER=str(self.root / "ledger.jsonl"), QUOTA_STATE=str(self.root / "quota.json"),
                        ROUTE_LOG=str(self.root / ".conductor/route-decisions.jsonl"), JEV_LOG=str(self.root / "judge.jsonl"),
                        CONDUCTOR_OTEL_LOG=str(self.root / "otel.log"), STOPPED=str(self.root / "stopped"),
                        CHECKPOINT=str(self.checkpoint),
                        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://invalid.test/")
        self.guard_worktree()
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tier": "S"})
        self.write_json(self.env["USAGE"], usage())

    def script(self, name, source):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        path.chmod(0o700)
        return path

    def write_json(self, path, value):
        if path == self.task and "scope" not in value:
            value = dict(value, scope=["src/fixture.py"])
        Path(path).write_text(json.dumps(value), encoding="utf-8")

    def records(self, name):
        p = Path(self.env[name])
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def run_bin(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "dispatch", *args],
                              capture_output=True, text=True, env=self.env)

    def launch(self, *extra):
        return self.run_bin("--profile", "personal", "--item", "12", "--task-json", str(self.task),
                            "--spec-file", str(self.spec), "--repo", "id:fixture", *extra)

    def retry(self, *extra):
        return self.run_bin("handoff", "--dispatch", "ctx_old", "--task", "task_orca", "--worktree",
                            "name:some worktree", "--checkpoint", str(self.checkpoint), *extra)

    def guard_worktree(self):
        worktree = self.root / "Claude worktree"
        subprocess.run(["git", "init", "-q", str(worktree)], check=True,
                       env=dict(os.environ, GIT_ALLOW_PROTOCOL="none"))
        self.env.update(FAKE_NEW_WORKTREE=f"fixture::{worktree}", GUARD_AT_START=str(self.root / "guard-at-start"))
        return worktree

    def test_claude_dispatch_installs_and_writes_scope_before_worker_start(self):
        for placement, verb in (("new-child", "create"), ("new-top-level", "create"), ("name:existing", "show")):
            with self.subTest(placement=placement), tempfile.TemporaryDirectory() as folder:
                worktree = Path(folder) / "Claude worktree"
                subprocess.run(["git", "init", "-q", str(worktree)], check=True,
                               env=dict(os.environ, GIT_ALLOW_PROTOCOL="none"))
                self.env.update(FAKE_NEW_WORKTREE=f"fixture::{worktree}", GUARD_AT_START=str(Path(folder) / "at-start"))
                scope = ["src/allowed.py", "tests/test allowed.py"]
                self.write_json(self.task, {"id": "T-scope", "role": "implement", "tier": "S", "scope": scope})
                before = len(self.records("CALLS"))
                result = self.launch("--worktree", placement)
                self.assertEqual(result.returncode, 0, result.stderr)
                commands = [c["args"] for c in self.records("CALLS")[before:]]
                self.assertEqual([command[1] for command in commands], ["show", "list", "worker-start"]
                                 if verb == "show" else ["create", "worker-start"])
                prepare, start = commands[0], commands[-1]
                if verb == "create":
                    self.assertEqual("--no-parent" in prepare, placement == "new-top-level")
                self.assertEqual(start[1], "worker-start")
                self.assertEqual(start[start.index("--worktree") + 1], "id:" + self.env["FAKE_NEW_WORKTREE"])
                observed = json.loads(Path(self.env["GUARD_AT_START"]).read_text())
                self.assertEqual(observed["scope"], {"schema_version": 1, "files_in_scope": scope})
                self.assertEqual(observed["scope_mode"], 0o600)
                self.assertIn("PreToolUse", observed["settings"]["hooks"])
                env = observed["settings"]["env"]
                self.assertEqual(env["CONDUCTOR_TASK_ID"], "T-scope")
                self.assertEqual(env["CONDUCTOR_DISPATCH_ID"], self.records("ORCA_LEDGER")[-1]["hook_context_id"])
                self.assertFalse(Path(env["CONDUCTOR_SCOPE_FILE"]).is_relative_to(worktree))
                self.assertTrue(Path(env["CONDUCTOR_SCRATCH_DIR"]).is_dir())
                self.assertFalse((worktree / ".claude/settings.local.json").exists())
                # The hook reads the writable checkpoint from the run file (ORCA_LEDGER moved it here): same as the spec.
                run = json.loads(Path(env["CONDUCTOR_RUN_FILE"]).read_text())
                self.assertEqual(stat.S_IMODE(Path(env["CONDUCTOR_RUN_FILE"]).stat().st_mode), 0o600)
                self.assertEqual(run["dispatch_id"], env["CONDUCTOR_DISPATCH_ID"])
                self.assertIn("read `%s`" % run["checkpoint"], self.records("CALLS")[-1]["spec"])
                self.assertEqual(Path(run["checkpoint"]).parent.parent, Path(self.env["ORCA_LEDGER"]).resolve().parent)

    def test_review_inside_the_devin_reserve_is_stamped_with_the_owner_override(self):
        self.write_json(self.task, {"id": "T-review", "role": "review", "tier": "S", "writer_model": SONNET})
        spent = (("hoainho.work@example.test", 0.0, 2 * DAY), ("hoangtam.le@example.test", 0.0, 2 * DAY))
        self.write_json(self.env["USAGE"], usage(codex=spent, devin=(("one@example.test", 0.14, 5 * DAY),)))
        path = self.root / "reserve-overrides.json"
        self.env["RESERVE_OVERRIDES"] = str(path)
        blocked = self.launch()
        self.assertEqual(blocked.returncode, 5, blocked.stderr)
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        path.write_text(json.dumps({"schema_version": 1, "entries": [
            {"pool": "devin", "roles": ["review"], "floor": 0.0, "expires_at": quota.iso(NOW + DAY),
             "owner_item": 201, "owner_event": "event_42", "while_exhausted": "openai-codex"}]}), encoding="utf-8")
        path.chmod(0o600)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual(row["reserve_override"], "201/event_42")
        self.assertEqual(row["selected"], "devin/gpt-6-2-astra:high")

    CODEX = ("hoainho.work@example.test", "hoangtam.le@example.test")

    def gpt_usage(self, codex=0.0, devin=0.11, codex_5h=None, accounts=CODEX, devin_two=None):
        reading = usage(codex=tuple((email, codex, 2 * DAY) for email in accounts),
                        devin=(("one@example.test", devin, 5 * DAY), ("two@example.test", devin, 5 * DAY)))
        for report in reading["reports"]:
            if codex_5h is not None and report["provider"] == "openai-codex":
                report["limits"].append({"id": "openai-codex:5h", "scope": {"windowId": "5h"}, "window": {"id": "5h"},
                                         "amount": {"remainingFraction": 1 - codex_5h}})
            if devin_two == "unmeasured" and report["metadata"].get("email") == "two@example.test":
                report["limits"] = []
        self.write_json(self.env["USAGE"], reading)

    def gpt_task(self, task="T-flip", **extra):
        self.write_json(self.task, dict({"id": task, "role": "implement", "tier": "M", "tags": ["backend"]}, **extra))

    def starts(self):
        return [c["args"] for c in self.records("CALLS") if c["args"][1] == "worker-start"]

    def test_with_gpt_out_a_writer_runs_on_claude_with_the_quota_evidence(self):
        self.gpt_task()
        self.gpt_usage()
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        start = self.starts()[-1]
        self.assertEqual(start[start.index("--agent") + 1], "claude")
        self.assertEqual(start[start.index("--model") + 1], "claude-sonnet-5-5")
        self.assertEqual(start[start.index("--effort") + 1], "high")
        row = self.records("ORCA_LEDGER")[-1]
        self.assertIs(row["auto_family_flip"], True)
        self.assertEqual((row["flipped_from"], row["selected"], row["model_requested"]), (SOL, SONNET, SONNET))
        evidence = row["quota_evidence"]
        self.assertEqual(evidence["reserve"], 0.15)
        self.assertEqual([(a["account"], a["week_left"]) for a in evidence["openai-codex"]], [("A", 0.0), ("B", 0.0)])
        self.assertEqual([a["week_left"] for a in evidence["devin"]], [0.11, 0.11])
        self.assertNotIn("@", json.dumps(evidence))

    def test_no_flip_without_weekly_proof_that_gpt_is_out(self):
        cases = {"Codex blocked only by its 5h window": dict(codex=0.8, codex_5h=0.95),
                 "Devin at the reserve": dict(devin=0.15),
                 "Codex B not reported": dict(accounts=self.CODEX[:1]),
                 # Round 2 review: inside the Codex reserve is not out, and an unmeasured Devin account is unknown.
                 "Codex inside its reserve": dict(codex=0.14),
                 "Codex with 1% left": dict(codex=0.01),
                 "a Devin account reported without a number": dict(devin_two="unmeasured")}
        for name, change in cases.items():
            with self.subTest(name):
                Path(self.env["QUOTA_STATE"]).unlink(missing_ok=True)
                self.gpt_task(task=name)
                self.gpt_usage(**change)
                result = self.launch()
                self.assertEqual(result.returncode, 5, result.stderr)
                self.assertEqual(self.records("ORCA_LEDGER"), [])
                self.assertEqual(self.starts(), [])

    def test_devin_above_the_reserve_serves_gpt_instead_of_a_flip(self):
        self.gpt_task()
        self.gpt_usage(devin=0.9)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual(row["selected"], "devin/gpt-6-2-sol:high")
        self.assertNotIn("auto_family_flip", row)

    def test_a_task_too_big_for_gpt_flips_to_a_claude_lane_that_holds_it(self):
        # Round 2 review, item 4: debug at 550K tokens is over Sol (500K) but Sonnet holds 1M. With GPT out it must
        # reach the flip instead of stopping at needs_split before quota is read. The owner's policy lets anthropic
        # take every writer role; the fixture lists only some of them.
        providers = json.loads(self.providers.read_text())
        providers["providers"]["anthropic"]["allowed_roles"].append("debug")
        self.write_json(self.providers, providers)
        for dry in (True, False):
            with self.subTest(dry_run=dry):
                Path(self.env["QUOTA_STATE"]).unlink(missing_ok=True)
                self.gpt_task(task="T-big-%s" % dry, role="debug", context_tokens=550000)
                self.gpt_usage()
                result = self.launch(*(["--dry-run"] if dry else []))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("needs_split", result.stderr)
                if dry:
                    self.assertIn("--agent claude --model claude-sonnet-5-5", result.stdout)
                    continue
                start = self.starts()[-1]
                self.assertEqual(start[start.index("--model") + 1], "claude-sonnet-5-5")
                row = self.records("ORCA_LEDGER")[-1]
                self.assertIs(row["auto_family_flip"], True)
                self.assertEqual((row["flipped_from"], row["selected"], row["context_tokens"]), (SOL, SONNET, 550000))
                self.assertEqual([a["week_left"] for a in row["quota_evidence"]["openai-codex"]], [0.0, 0.0])

    def test_a_task_too_big_for_gpt_still_needs_split_without_the_flip(self):
        providers = json.loads(self.providers.read_text())
        providers["providers"]["anthropic"]["allowed_roles"].append("debug")
        self.write_json(self.providers, providers)
        cases = {"GPT has quota": (dict(codex=1.0, devin=0.9), dict(context_tokens=550000)),
                 "Codex inside its reserve": (dict(codex=0.14), dict(context_tokens=550000)),
                 "too big for Claude too": ({}, dict(context_tokens=1200000)),
                 "a role that never flips": ({}, dict(role="verify", writer_model=SONNET, context_tokens=550000))}
        for name, (reading, task) in cases.items():
            with self.subTest(name):
                Path(self.env["QUOTA_STATE"]).unlink(missing_ok=True)
                self.gpt_task(task=name, **dict({"role": "debug"}, **task))
                self.gpt_usage(**reading)
                result = self.launch()
                self.assertEqual(result.returncode, 11, result.stdout + result.stderr)
                self.assertIn("needs_split", result.stderr)
                self.assertIn("context_over_pool_limit", json.loads(result.stdout)["refusal_reasons"])
                self.assertEqual(self.starts(), [])
                self.assertEqual(self.records("ORCA_LEDGER"), [])
                self.assertFalse(Path(self.env["QUOTA_STATE"]).exists(), "a needs_split writes no quota state")

    def assert_owner_stop(self, task, reason, *extra):
        Path(self.env["QUOTA_STATE"]).unlink(missing_ok=True)
        Path(self.env["ROUTE_LOG"]).unlink(missing_ok=True)
        self.gpt_task(**task)
        self.gpt_usage()
        result = self.launch(*extra)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn("owner", result.stderr)
        self.assertIn(reason, json.loads(result.stdout)["escalation_reasons"])
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_a_flip_for_a_task_too_big_for_gpt_still_waits_for_the_owner(self):
        # Round 3 review, item 4: needs_split carried approval_exit 4, and the flip dispatched it all the same.
        providers = json.loads(self.providers.read_text())
        providers["providers"]["anthropic"]["allowed_roles"].append("debug")
        self.write_json(self.providers, providers)
        pending = {"high_risk": {"high_risk": True}, "new_permission": {"tags": ["new_permission"]},
                   "prod": {"tags": ["prod"]}, "waive_review": {"tags": ["waive_review"]}}
        for reason, change in pending.items():
            for extra in ((), ("--dry-run",)):
                with self.subTest(reason, extra=extra):
                    self.assert_owner_stop(dict(change, role="debug", context_tokens=550000), reason, *extra)
        # Jev was never asked about a task that needed a split, so the Claude route must be scored before it starts.
        self.env["FAKE_CLAUDE_HIGH_RISK"] = "0.9"
        for extra in ((), ("--dry-run",)):
            with self.subTest("Jev scores the Claude route", extra=extra):
                self.assert_owner_stop(dict(role="debug", context_tokens=550000), "high_risk", *extra)

    def test_every_flip_rechecks_the_risk_of_the_claude_route(self):
        self.env["FAKE_CLAUDE_HIGH_RISK"] = "0.9"
        self.assert_owner_stop({}, "high_risk")
        # The owner flag is now on the item: the next run stops at it too.
        self.env["FAKE_CLAUDE_HIGH_RISK"] = "0"
        self.gpt_task()
        result = self.launch()
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertEqual(self.starts(), [])

    def test_with_gpt_out_a_review_still_needs_another_family(self):
        self.write_json(self.task, {"id": "T-review", "role": "review", "tier": "S", "writer_model": SONNET})
        self.gpt_usage()
        result = self.launch()
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertEqual(self.starts(), [])

    def test_the_next_task_goes_back_to_gpt_when_it_returns(self):
        self.gpt_task()
        self.gpt_usage()
        self.assertEqual(self.launch().returncode, 0)
        self.gpt_task(task="T-next")
        self.gpt_usage(codex=1.0, devin=0.9)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual(row["selected"], SOL)
        self.assertNotIn("auto_family_flip", row)

    def test_claude_dispatch_refuses_a_checkpoint_inside_the_worktree(self):
        worktree = self.guard_worktree()
        self.write_json(self.task, {"id": "T-scope", "role": "implement", "tier": "S", "scope": ["src/allowed.py"]})
        self.env["ORCA_LEDGER"] = str(worktree / "ledger.jsonl")
        result = self.launch()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("checkpoint", result.stderr)
        self.assertFalse(any(call["args"][:2] == ["orchestration", "worker-start"] for call in self.records("CALLS")))

    def test_claude_dispatch_aborts_after_installer_refusal(self):
        worktree = self.guard_worktree()
        self.write_json(self.task, {"id": "T-scope", "role": "implement", "tier": "S", "scope": ["src/allowed.py"]})
        settings = worktree / ".claude/settings.json"
        settings.parent.mkdir()
        settings.write_text("not JSON", encoding="utf-8")
        result = self.launch()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("install-claude-hooks", result.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create"])
        self.assertEqual(settings.read_text(), "not JSON")
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_claude_writer_refuses_missing_scope_without_creating_worktree(self):
        self.task.write_text('{"id":"T-missing","role":"implement","tier":"S"}', encoding="utf-8")
        result = self.launch()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("scope", result.stderr)
        self.assertIn("task.json", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_claude_dispatch_does_not_replace_scope_of_open_agent(self):
        worktree = self.guard_worktree()
        self.env["FAKE_OPEN_CLAUDE"] = "1"
        result = self.launch("--worktree", "name:existing")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("no open Claude agent", result.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["show", "list"])
        self.assertFalse((worktree / ".claude").exists())

    def test_omp_dispatch_does_not_require_scope_or_prepare_hooks(self):
        worktree = self.guard_worktree()
        self.task.write_text('{"id":"T-omp","role":"implement","tier":"S"}', encoding="utf-8")
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [call] = self.records("CALLS")
        args = call["args"]
        self.assertEqual(args[:2], ["orchestration", "worker-start"])
        self.assertEqual(args[args.index("--worktree") + 1], "new-child")
        self.assertEqual(args[args.index("--agent") + 1], "omp")
        self.assertEqual(args[args.index("--model") + 1], "devin/claude-sonnet-5-5:high")
        self.assertFalse((worktree / ".claude").exists())

    def test_claude_dry_run_prints_prepare_then_start_without_side_effects(self):
        worktree = self.guard_worktree()
        self.write_json(self.task, {"role": "implement", "tier": "S", "scope": ["src/allowed.py"]})
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout
        self.assertLess(output.index("worktree create"), output.index("install-claude-hooks"))
        self.assertLess(output.index("install-claude-hooks"), output.index("worker-start"))
        self.assertEqual(self.records("CALLS"), [])
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        self.assertFalse((worktree / ".claude").exists())

    def test_native_claude_copies_spec_and_records_dispatch(self):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        create, call = self.records("CALLS")
        self.assertEqual(create["args"][:2], ["worktree", "create"])
        self.assertEqual(call["args"], ["orchestration", "worker-start", "--environment", "local",
            "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"], "--keep-open", "--agent", "claude", "--model",
            "claude-sonnet-5-5", "--item", "12", "--spec-file", "-", "--json", "--full"])
        self.assertIn("Original assignment.\n", call["spec"])
        self.assertIn("after every commit or test run", call["spec"])
        self.assertIn("which model wrote which files", call["spec"])
        self.assertEqual(self.spec.read_text(), "Original assignment.\n")
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["dispatch"], row["item"], row["role"], row["model_requested"], row["model_actual"]),
                         ("ctx_old", 12, "implement", SONNET, "unknown"))
        self.assertEqual(row["model_launched"], SONNET)
        self.assertIn("policy_commit", row)

    def test_observer_attributes_new_worktree_without_counting_a_dispatch_as_a_run(self):
        worker = Path(self.env["FAKE_NEW_WORKTREE"].partition("::")[2])
        projects = self.root / "claude-projects"
        session_dir = projects / re.sub(r"[^a-zA-Z0-9-]", "-", str(worker))
        session_dir.mkdir(parents=True)
        session = session_dir / "b1605855-5d28-4efe-ad71-7a08a4016038.jsonl"
        session.write_bytes(b"\xffnot a readable transcript")
        now = int(NOW * 1_000_000_000)
        os.utime(session, ns=(now - 1, now - 1))
        args = ["--claude-projects", str(projects), "--omp-sessions", str(self.root / "omp-sessions"),
                "--ledger", self.env["ORCA_LEDGER"], "--seen", str(self.root / "seen")]

        def observe(command):
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(command(args), 0)
            return json.loads(stdout.getvalue())

        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        with patch.dict(os.environ, HOME=str(self.root)), patch.object(observer.time, "time_ns", return_value=now), \
                patch.object(observer, "_phoenix_traces", return_value=(set(), set(), 0)):
            candidate = observe(observer.scan_main)
            self.assertEqual((candidate["bot"], candidate["run_status"], candidate["dispatch"]), ("Nick", "unknown", None))
            self.assertEqual(observe(observer.check_main)["by_bot"], {
                "Nick": {"seen": 1, "traced": 0, "ledgered": 0, "native_traced": 0, "unwrapped_sessions": 1}})
            # An explicit reuse makes the directory unsafe to attribute automatically.
            result = self.launch("--worktree", "name:some worktree")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(observe(observer.scan_main)["bot"], "unknown")
        self.assertFalse((self.root / "seen").exists())

    def run_with_child_results(self, *results):
        args = ["--profile", "personal", "--item", "12", "--task-json", str(self.task),
                "--spec-file", str(self.spec), "--repo", "id:fixture"]
        with patch.dict(os.environ, self.env), patch.object(dispatch, "_run", side_effect=results), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = dispatch.main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_successful_route_exit_with_escalation_flag_still_stops(self):
        route = subprocess.CompletedProcess([], 0, json.dumps({"escalate_to": "owner",
                                                               "escalation_reasons": ["high_risk"]}))
        code, stdout, stderr = self.run_with_child_results(route)
        self.assertEqual(code, 4, stderr)
        self.assertIn("high_risk", stdout)
        self.assertIn("needs-you", stderr)

    def test_legacy_no_independent_route_does_not_request_approval(self):
        route = {"role": "review", "escalation_reasons": ["cross_family_impossible"]}
        code, stdout, stderr = self.run_with_child_results(subprocess.CompletedProcess([], 3, json.dumps(route)))
        self.assertEqual(code, 2, stderr)
        self.assertEqual(json.loads(stdout), route)
        self.assertIn("cross_family_impossible", stderr)
        self.assertNotIn("needs-you", stderr)
        self.assertNotIn("worker-start", stdout)

    def test_unexpected_upstream_exits_do_not_take_on_dispatch_meanings(self):
        route = subprocess.CompletedProcess([], 0, json.dumps({"task": {"id": "T-quota"}, "role": "implement",
                                                               "selector": SONNET, "choice": "claude-sonnet-5-5"}))
        for results in ((subprocess.CompletedProcess([], 5, ""),),
                        (route, subprocess.CompletedProcess([], 4, ""))):
            with self.subTest(results=results):
                code, stdout, stderr = self.run_with_child_results(*results)
                self.assertEqual(code, 2, stderr)
                self.assertNotIn("worker-start", stdout)

    def test_quota_usage_unavailable_does_not_start_worker(self):
        self.write_json(self.env["USAGE"], {"reports": []})
        result = self.launch()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_quota_exhausted_stops_without_messaging_nho(self):
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tier": "S", "pools_low": True})
        self.write_json(self.env["USAGE"], usage(anthropic=(0, 1, 6 * DAY), codex=(("a@x", 0, 6 * DAY),),
                                                devin=(("d@x", 0, 6 * DAY),)))
        result = self.launch()
        self.assertEqual(result.returncode, 6, result.stderr)
        self.assertIn("quota exhausted", result.stderr)
        self.assertNotIn("needs-you", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        self.assertFalse(json.loads(Path(self.env["QUOTA_STATE"]).read_text())["notices"])

    def test_low_confidence_dispatches_default_and_audits_jev_without_nho(self):
        self.env["FAKE_CONFIDENCE"] = "0.69"
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create", "worker-start"])
        [row] = self.records("ORCA_LEDGER")
        self.assertTrue(row["auto_default"])
        self.assertEqual(row["auto_default_reasons"], ["low_confidence"])
        self.assertEqual(row["jev_choice"], "claude-sonnet-5-5")
        self.assertEqual(row["model_launched"], SONNET)

    def test_low_confidence_with_high_risk_stops_and_points_to_owner(self):
        self.env.update(FAKE_CONFIDENCE="0.69", FAKE_HIGH_RISK="0.8")
        result = self.launch()
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("high_risk", json.loads(result.stdout)["risk_flags"])
        self.assertIn("needs-you", result.stderr)
        self.assertIn("--approver owner", result.stderr)
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())
        self.assertEqual(self.records("CALLS"), [])
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        self.env.pop("FAKE_HIGH_RISK")
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 4, preview.stderr)
        self.assertIn("high_risk", json.loads(preview.stdout)["escalation_reasons"])

    def test_environment_cannot_redirect_sticky_owner_history(self):
        self.env["FAKE_HIGH_RISK"] = "0.8"
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tags": ["prod"]})
        self.assertEqual(self.launch().returncode, 4)
        self.env["FAKE_HIGH_RISK"] = "0.0"
        self.write_json(self.task, {"id": "T-quota", "role": "implement"})
        self.assertEqual(self.launch("--dry-run").returncode, 4)
        elsewhere = self.root / "caller-controlled"
        self.env.update(DISPATCH_ROUTE_HISTORY=str(elsewhere / "history"), ROUTE_LOG=str(elsewhere / "route"),
                        HOME=str(elsewhere), ORCA_LEDGER=str(elsewhere / "ledger"))
        for args in ((), ("--dry-run",)):
            with self.subTest(args=args):
                result = self.launch(*args)
                self.assertEqual(result.returncode, 4, result.stderr)
                self.assertEqual(set(json.loads(result.stdout)["escalation_reasons"]), {"high_risk", "prod"})
        self.assertEqual(self.records("CALLS"), [])

    def test_permission_prod_and_review_waiver_cannot_use_nho_receipts(self):
        self.env["FAKE_CONFIDENCE"] = "0.64"
        for tag in ("new_permission", "prod", "waive_review"):
            with self.subTest(tag=tag):
                self.write_json(self.task, {"id": tag, "role": "implement", "tags": [tag]})
                result = self.launch()
                self.assertEqual(result.returncode, 4, result.stderr)
                route = json.loads(result.stdout)
                self.assertEqual(route["escalate_to"], "owner")
                self.assertIn(tag, route["risk_flags"])
                refused = self.record_decision(approver="nho")
                self.assertEqual(refused.returncode, 2, refused.stderr)
                self.assertIn("deprecated: dùng owner hoặc luật xác định", refused.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_no_independent_reviewer_is_not_fixable_by_a_routing_receipt(self):
        self.write_json(self.task, {"role": "review"})
        self.env["FAKE_CONFIDENCE"] = "0.64"
        result = self.launch()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cross_family_impossible", json.loads(result.stdout)["refusal_reasons"])
        self.assertNotIn("needs-you", result.stderr)
        refused = self.record_decision("--owner-ref", "event_42", approver="owner", selector=SOL)
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("cross_family_impossible", refused.stderr)
        self.assertEqual(self.records("OWNER_CALLS"), [])
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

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
        self.env["FAKE_CONFIDENCE"] = "0.69"
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tier": "S", "pools_low": True})
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        result = self.launch("--worktree", "name:some worktree")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-5:high", result.stdout)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["model_launched"], "devin/claude-sonnet-5-5:high")
        self.assertTrue(row["auto_default"])
        self.assertEqual(self.records("CALLS")[-1]["args"][-2:], ["--effort", "high"])
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["show", "worker-start"])

    def test_rotated_day_uses_target_when_native_still_blocked(self):
        baseline = pools(anthropic=(.8, .91, 4 * DAY), codex=(("a@x", .8, 4 * DAY),),
                         devin=(("d@x", .8, 4 * DAY),), fable=(.8, 4 * DAY), minimax=(.8, .1, 4 * DAY))
        _, state, _, _ = quota.decide("implement", "claude", SONNET, "T-quota", baseline, None, RULES, NOW)
        self.write_json(self.env["QUOTA_STATE"], state)
        self.write_json(self.env["USAGE"], usage(anthropic=(.6, .91, 4 * DAY), codex=(("a@x", .6, 4 * DAY),),
                                                devin=(("d@x", .6, 4 * DAY),), fable=(.6, 4 * DAY),
                                                minimax=(.6, .1, 4 * DAY)))
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-5:high", result.stdout)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["worker-start"])
        state = json.loads(Path(self.env["QUOTA_STATE"]).read_text())
        self.assertEqual(state["virtual_day"], 1)
        self.assertFalse(state["notices"])

    def test_two_send_backs_launch_opus_and_keep_jev_choice(self):
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "send_backs": 2, "level": "high"})
        self.env["FAKE_CHOICE"] = "gpt-6.2-sol"
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        _, call = self.records("CALLS")
        self.assertEqual(call["args"][1], "worker-start")
        self.assertEqual(call["args"][-2:], ["--effort", "high"])
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["model_launched"], "anthropic/claude-opus-5-5:high")
        self.assertTrue(row["auto_default"])
        self.assertEqual(row["auto_default_reasons"], ["deviates_from_table", "sent_back_twice"])
        self.assertEqual(row["jev_choice"], "gpt-6.2-sol")

    def test_final_repair_round_is_single_use_and_cannot_be_reset_or_exceeded(self):
        task = {"id": "T-quota", "role": "implement", "send_backs": 3}
        self.write_json(self.task, task)
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY), devin=()))
        wait = self.launch()
        self.assertEqual(wait.returncode, 5, wait.stderr)
        self.assertNotIn("needs-you", wait.stderr)
        self.write_json(self.env["USAGE"], usage())
        for _ in range(2):
            preview = self.launch("--dry-run")
            self.assertEqual(preview.returncode, 0, preview.stderr)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch(), range(2)))
        self.assertEqual(sorted(r.returncode for r in results), [0, 7], [r.stderr for r in results])
        duplicate = next(r for r in results if r.returncode == 7)
        self.assertIn("repair round 3 already claimed", duplicate.stderr)
        self.assertNotIn("needs-you", duplicate.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["repair_round"], 3)
        self.assertEqual(row["model_launched"], "anthropic/claude-opus-5-5:high")
        for count, code in ((4, 4), (0, 2)):
            with self.subTest(count=count):
                self.write_json(self.task, dict(task, send_backs=count))
                stopped = self.launch()
                self.assertEqual(stopped.returncode, code, stopped.stderr)
                self.assertNotIn("worker-start", stopped.stdout)
                self.assertIn("needs-you" if code == 4 else "send_backs_decreased", stopped.stderr)
        self.write_json(self.task, dict(task, send_backs=4))
        refused = self.record_decision("--owner-ref", "event_42", approver="owner")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("repair_rounds_exhausted", refused.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create", "worker-start"])

    def test_renamed_task_cannot_reset_or_reclaim_the_same_lineage_repair_round(self):
        task = {"id": "T-quota", "role": "implement", "send_backs": 3}
        self.write_json(self.task, task)
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stderr)
        for count, code, reason in ((0, 2, "send_backs_decreased"), (3, 7, "repair round 3 already claimed")):
            with self.subTest(count=count):
                self.write_json(self.task, dict(task, id="T-quota-renamed", lineage=task["id"], send_backs=count))
                stopped = self.launch()
                self.assertEqual(stopped.returncode, code, stopped.stderr)
                self.assertIn(reason, stopped.stderr)
                self.assertNotIn("worker-start", stopped.stdout)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create", "worker-start"])

    def test_editing_the_spec_does_not_reopen_a_claimed_round(self):
        self.write_json(self.task, {"id": "T-repair", "lineage": "T-original", "role": "implement", "send_backs": 1})
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stderr)
        self.spec.write_bytes(self.spec.read_bytes() + b" ")
        stopped = self.launch()
        self.assertEqual(stopped.returncode, 7, stopped.stderr)
        self.assertIn("repair round 1 already claimed", stopped.stderr)
        [call] = self.records("CALLS")
        args = call["args"]
        self.assertEqual(args[:2], ["orchestration", "worker-start"])
        self.assertEqual(args[args.index("--agent") + 1], "omp")

    def test_sibling_task_can_start_at_zero_and_claim_its_own_round_on_same_item(self):
        repair = {"id": "T-A", "role": "implement", "send_backs": 1}
        self.write_json(self.task, repair)
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stderr)
        sibling = {"id": "T-B", "role": "implement", "send_backs": 0}
        self.write_json(self.task, sibling)
        for args in (("--dry-run",), ()):
            with self.subTest(args=args):
                result = self.launch(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.write_json(self.task, dict(sibling, send_backs=1))
        repaired = self.launch()
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertEqual([(r["lineage"], r.get("repair_round")) for r in self.records("ORCA_LEDGER")],
                         [("T-A", 1), ("T-B", None), ("T-B", 1)])

    def test_new_dispatch_enables_sweep_even_if_quota_already_knows_task_id(self):
        _, state, _, _ = quota.decide("implement", "claude", SONNET, "T-quota", pools(), None, RULES, NOW)
        self.write_json(self.env["QUOTA_STATE"], state)
        self.write_json(self.env["USAGE"], usage(devin=(("d@x", .9, 30 * HOUR),)))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-5:high", result.stdout)

    def test_new_dispatch_rejects_worktree_in_another_repo(self):
        profile = json.loads(self.profile.read_text())
        other = dict(profile["repos"][0], name="other", orca_repo="id:other")
        self.write_json(self.profile, dict(profile, repos=profile["repos"] + [other]))
        result = self.launch("--worktree", "name:some worktree", "--repo", "id:other")
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertNotIn("needs-you", result.stderr)
        self.assertIn("does not belong to the requested repo", result.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["show"])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_auto_default_cannot_dispatch_outside_profile_scope(self):
        self.env["FAKE_CONFIDENCE"] = "0.64"
        for flag, value in (("--repo", "id:other"), ("--profile", "another-profile")):
            with self.subTest(flag=flag):
                result = self.launch(flag, value)
                self.assertEqual(result.returncode, 10, result.stderr)
                self.assertIn("scope refused", result.stderr)
                self.assertIn("correct", result.stderr)
                self.assertNotIn("needs-you", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())
        self.assertFalse(Path(self.env["ROUTE_LOG"]).exists())

    def test_scope_refusal_reports_pending_owner_gate_without_judging_or_starting(self):
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tags": ["new_permission"]})
        stopped = self.launch("--repo", "id:other")
        self.assertEqual(stopped.returncode, 10, stopped.stderr)
        self.assertTrue(stopped.stderr.startswith("dispatch: scope refused"))
        report = json.loads(stopped.stdout)
        self.assertEqual(report["refusal_reasons"], ["scope_refused"])
        self.assertIn("new_permission", report["escalation_reasons"])
        self.assertEqual(report["approval_exit"], 4)
        self.assertIn("needs-you", report["approval_instructions"])
        for key in ("JEV_LOG", "ROUTE_LOG", "QUOTA_STATE", "CALLS"):
            self.assertFalse(Path(self.env[key]).exists(), key)
        fixed = self.launch()
        self.assertEqual(fixed.returncode, 4, fixed.stderr)
        self.assertIn("needs-you", fixed.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_budget_refusal_reports_pending_owner_gate_without_masking_refusal(self):
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "budget_exceeded": True, "tags": ["prod"]})
        stopped = self.launch()
        self.assertEqual(stopped.returncode, 2, stopped.stderr)
        self.assertIn("budget_exceeded", stopped.stderr)
        report = json.loads(stopped.stdout)
        self.assertEqual(report["refusal_reasons"], ["budget_exceeded"])
        self.assertIn("prod", report["escalation_reasons"])
        self.assertEqual(report["approval_exit"], 4)
        self.assertIn("needs-you", report["approval_instructions"])
        self.assertEqual(self.records("CALLS"), [])

    def test_route_decision_cannot_authorize_another_repo(self):
        self.escalate()
        refused = self.record_decision("--repo", "id:other")
        self.assertEqual(refused.returncode, 10, refused.stderr)
        self.assertIn("is not in profile personal", refused.stderr)
        decision = self.approved("--owner-ref", "event_42", approver="owner")
        profile = json.loads(self.profile.read_text())
        self.write_json(self.profile, dict(profile, repos=[]))
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertIn("scope refused", result.stderr)
        self.assertNotIn("needs-you", result.stderr)
        self.assertEqual(self.records("OWNER_CALLS"), [12])  # record only, not dispatch
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_auto_default_cannot_launch_provider_outside_its_role(self):
        providers = json.loads(self.providers.read_text())
        providers["providers"]["anthropic"]["allowed_roles"].remove("implement")
        self.write_json(self.providers, providers)
        self.env["FAKE_CONFIDENCE"] = "0.64"
        result = self.launch()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("needs-you", result.stderr)
        self.assertIn("anthropic is not allowed for role implement", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_wait_and_exhausted_have_distinct_exit_codes_and_resets(self):
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tier": "S", "pools_low": True})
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
                self.assertNotIn("needs-you", result.stderr)
                self.assertNotIn("worker-start", result.stdout)
        self.assertEqual(self.records("CALLS"), [])

    def prepare_retry(self):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))

    def test_nonready_start_with_dispatch_receipt_is_logged_and_can_handoff(self):
        self.env["FAKE_START_STATE"] = "outcome_unknown"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("do not start it again", result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["dispatch"], row["task"], row["model_launched"], row["outcome"]),
                         ("ctx_old", "task_orca", SONNET, "pending"))
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r["dispatch"] for r in self.records("ORCA_LEDGER")], ["ctx_old", "ctx_new"])

    def test_missing_worker_start_receipt_preserves_unmapped_hook_context(self):
        worktree = self.guard_worktree()
        self.env["FAKE_NO_START_RECEIPT"] = "1"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stderr)
        env = json.loads((worktree / ".claude/settings.json").read_text())["env"]
        self.assertIn(f"Claude hook context {env['CONDUCTOR_DISPATCH_ID']} unmapped", result.stderr)
        self.assertTrue(Path(env["CONDUCTOR_SCOPE_FILE"]).is_file())
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_starting_worker_is_logged_but_failed_start_is_not(self):
        self.env["FAKE_START_STATE"] = "failed"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        self.env["FAKE_START_STATE"] = "starting"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["dispatch"], row["outcome"]), ("ctx_old", "pending"))

    def test_start_with_wrong_model_is_logged_but_not_authorized_for_handoff(self):
        self.env["FAKE_START_MODEL"] = "claude-opus-5-5"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("did not confirm the selected launch model", result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["dispatch"], "ctx_old")
        self.assertIsNone(row["model_launched"])
        result = self.retry()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("no verified dispatch gate ledger row", result.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create", "worker-start"])

    def test_handoff_fences_old_writer_then_retries_same_task_and_loads_checkpoint(self):
        self.env["FAKE_CONFIDENCE"] = "0.69"
        self.prepare_retry()
        self.env["FAKE_FINAL_CHECKPOINT"] = "Updated by the old worker during stop.\n"
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.records("CALLS")
        stop = next(i for i, c in enumerate(calls) if c["args"][1] == "worker-stop")
        self.assertLess(stop, len(calls) - 1)
        self.assertEqual(calls[-1]["args"], ["orchestration", "worker-start", "--environment", "local",
            "--task", "task_orca", "--run", "run_test", "--retry-of", "ctx_old", "--worktree",
            "id:" + self.env["FAKE_NEW_WORKTREE"],
            "--agent", "omp", "--model", "devin/claude-sonnet-5-5:high", "--json", "--full", "--effort", "high"])
        [initial, retry] = self.records("ORCA_LEDGER")
        resume = self.root / "checkpoints" / (initial["checkpoint_id"] + ".md")
        self.assertIn(str(resume), calls[1]["spec"])
        self.assertEqual(resume.read_text(), self.env["FAKE_FINAL_CHECKPOINT"])
        self.assertEqual((retry["dispatch"], retry["retry_of"], retry["reason"], retry["sha"], retry["attempt"]),
                         ("ctx_new", "ctx_old", "window_5h", SHA, 2))
        self.assertTrue(retry["auto_default"])
        self.assertEqual(retry["auto_default_reasons"], ["low_confidence"])
        self.assertEqual(retry["jev_choice"], "claude-sonnet-5-5")

    def test_handoff_folds_only_predecessor_hook_kinds(self):
        self.prepare_retry()
        [initial] = self.records("ORCA_LEDGER")
        path = self.root / ".conductor/hook-flags.jsonl"
        flag = {"schema_version": 1, "task": initial["quota_task"], "dispatch": initial["hook_context_id"],
                "flag": "test_weakening", "reason": "not exported"}
        path.write_text("bad record\n" + "".join(json.dumps(row) + "\n" for row in (
            flag, flag, dict(flag, flag="guard_tamper"), dict(flag, dispatch="other", flag="identity_tamper"),
            dict(flag, task="other", flag="file_out_of_scope"))))
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        original, replacement = self.records("ORCA_LEDGER")
        self.assertNotIn("flags", original)
        self.assertEqual(replacement["retry_of"], original["dispatch"])
        self.assertEqual(replacement["flags"], ["guard_tamper", "test_weakening"])

    def test_handoff_retry_of_preserves_predecessor_lineage_and_round(self):
        self.write_json(self.task, {"id": "T-repair-v2", "lineage": "T-original", "role": "implement", "send_backs": 2})
        self.prepare_retry()
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        initial, retry = self.records("ORCA_LEDGER")
        self.assertEqual((initial.get("lineage"), retry.get("lineage")), ("T-original", "T-original"))
        self.assertEqual((retry["repair_round"], retry["retry_of"], retry["checkpoint_id"]),
                         (2, initial["dispatch"], initial["checkpoint_id"]))
        self.assertIn("--retry-of ctx_old", result.stdout)

    def test_handoff_for_429_uses_devin_even_when_native_usage_is_healthy(self):
        self.prepare_retry()
        self.write_json(self.env["USAGE"], usage())
        result = self.retry("--rate-limited")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-5:high", result.stdout)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["reason"], "rate_limit_429")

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

    def test_handoff_checks_latest_again_after_stop(self):
        self.prepare_retry()
        self.env["FAKE_LATEST_AFTER_STOP"] = "1"
        result = self.retry()
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("no longer the latest attempt", result.stderr)
        self.assertTrue(Path(self.env["STOPPED"]).exists())
        self.assertEqual([r["dispatch"] for r in self.records("ORCA_LEDGER")], ["ctx_old"])
        self.assertNotIn("worker-start", result.stdout)
        self.assertFalse((self.root / "checkpoints").exists())

    def test_handoff_refuses_replacement_if_a_helper_may_still_be_live(self):
        self.prepare_retry()
        self.env["FAKE_STOP"] = "helper_live"
        result = self.retry()
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("did not confirm a clean worker stop", result.stderr)
        self.assertTrue(Path(self.env["STOPPED"]).exists())
        self.assertEqual([r["dispatch"] for r in self.records("ORCA_LEDGER")], ["ctx_old"])
        self.assertNotIn("worker-start", result.stdout)

    def test_handoff_refuses_a_different_task_before_stop(self):
        self.prepare_retry()
        result = self.retry("--task", "task_other")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("does not match the requested task", result.stderr)
        self.assertNotIn("worker-stop", result.stdout)
        self.assertNotIn("worker-start", result.stdout)

    def test_new_chore_uses_approved_haiku_fallback_when_minimax_is_blocked(self):
        self.write_json(self.task, {"role": "chore"})
        self.write_json(self.env["USAGE"], usage(minimax=(0.44, 0.91, 6 * DAY)))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"--agent omp --model {HAIKU}", result.stdout)

    def test_chore_devin_fallback_keeps_the_route_effort(self):
        self.write_json(self.task, {"role": "chore", "level": "medium"})
        self.write_json(self.env["USAGE"], usage(minimax=(0.44, 0.91, 6 * DAY)))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-haiku-5-5:medium", result.stdout)

    def escalate(self):
        task = json.loads(self.task.read_bytes())
        if "prod" not in task.get("tags", ()):
            task["tags"] = [*task.get("tags", ()), "prod"]
            self.write_json(self.task, task)
        result = self.launch()
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertIn("prod", json.loads(result.stdout)["escalation_reasons"])
        self.assertEqual(self.records("CALLS"), [])

    def record_decision(self, *extra, selector=SONNET, approver="owner", worktree="new-child"):
        placement = ["--worktree", worktree] if worktree is not None else []
        return subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "route-decision", "record",
                               "--task", str(self.task), "--profile", "personal", "--item", "12",
                               "--repo", "id:fixture", "--spec-file", str(self.spec), "--selector", selector,
                               "--approver", approver, "--reason", "Reviewed the escalation", *placement, *extra],
                              capture_output=True, text=True, env=self.env)

    def approved(self, *extra, **kwargs):
        result = self.record_decision("--owner-ref", "event_42", *extra, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["id"]

    def decision_file(self, decision):
        return self.root / ".conductor" / "route-decisions" / f"{decision}.json"

    def test_decision_resumes_escalation_without_asking_jev_again_and_stamps_ledger(self):
        self.escalate()
        decision = self.approved(selector=SOL)
        record = self.decision_file(decision)
        original = record.read_bytes()
        self.assertEqual(stat.S_IMODE(record.stat().st_mode), 0o600)
        self.assertEqual(json.loads(original)["expires_at"] - json.loads(original)["issued_at"], 24 * HOUR)
        result = self.launch("--decision", decision, "--selector", SOL)
        self.assertEqual(result.returncode, 0, result.stderr)
        [call] = self.records("CALLS")
        self.assertIn(SOL, call["args"])
        self.assertIn("Original assignment.", call["spec"])
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["decision_id"], row["approver"], row["model_launched"]), (decision, "owner", SOL))
        self.assertEqual(len(self.records("ROUTE_LOG")), 1)
        self.assertEqual(record.read_bytes(), original)

    def test_decision_rejects_mismatched_task_spec_profile_item_repo_and_selector(self):
        self.escalate()
        decision = self.approved()
        other_task = self.root / "edited-task.json"
        profile = json.loads(self.profile.read_text())
        profile["repos"].append(dict(profile["repos"][0], orca_repo="id:other"))
        self.write_json(self.profile, profile)
        self.write_json(self.profile.with_name("different.json"), dict(profile, company="different"))
        other_task.write_bytes(self.task.read_bytes() + b"\n")  # same JSON, different bytes
        other_spec = self.root / "edited-spec.md"
        other_spec.write_bytes(self.spec.read_bytes().replace(b"\n", b"\r\n"))
        for flag, value, field in (("--task-json", other_task, "task_sha256"),
                                   ("--spec-file", other_spec, "spec_sha256"), ("--profile", "different", "profile"),
                                   ("--item", "13", "item"), ("--repo", "id:other", "repo"),
                                   ("--selector", SOL, "selector")):
            with self.subTest(field=field):
                result = self.launch("--decision", decision, flag, str(value))
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertIn(field, result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_expired_missing_and_invalid_decisions_are_refused(self):
        self.escalate()
        decision = self.approved("--ttl", "1s")
        expiry = json.loads(self.decision_file(decision).read_text())["expires_at"]
        time.sleep(max(0, expiry - time.time()))
        for candidate, reason in ((decision, "expired"), ("0" * 32, "not found"), ("../escape", "invalid decision ID")):
            with self.subTest(reason=reason):
                result = self.launch("--decision", candidate)
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertIn(reason, result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_decision_dry_run_does_not_consume_and_concurrent_replay_starts_only_one_worker(self):
        self.escalate()
        decision = self.approved()
        preview = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("worker-start", preview.stdout)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch("--decision", decision), range(2)))
        self.assertEqual(sorted(r.returncode for r in results), [0, 9], [r.stderr for r in results])
        self.assertIn("already used", next(r.stderr for r in results if r.returncode == 9))
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create", "worker-start"])

    def test_start_with_ambiguous_outcome_consumes_decision(self):
        self.escalate()
        decision = self.approved()
        self.env["FAKE_START_STATE"] = "outcome_unknown"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 7, result.stderr)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("already used", result.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create", "worker-start"])

    def test_jev_high_risk_requires_owner_and_event_and_survives_later_lower_score(self):
        self.env["FAKE_HIGH_RISK"] = "0.8"
        self.escalate()
        self.env["FAKE_HIGH_RISK"] = "0"
        self.escalate()
        for extra in ((), ("--owner-ref", " ")):
            with self.subTest(extra=extra):
                result = self.record_decision(*extra)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("high_risk requires --approver owner with --owner-ref", result.stderr)
        decision = self.approved("--owner-ref", "event_42", approver="owner")
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertIn("high_risk", row["risk_flags"])
        self.assertEqual(row["approver"], "owner")
        create, start = [call["args"] for call in self.records("CALLS")]
        self.assertEqual(create[:2], ["worktree", "create"])
        self.assertEqual(start[:2], ["orchestration", "worker-start"])
        self.assertEqual(start[start.index("--worktree") + 1], "id:" + self.env["FAKE_NEW_WORKTREE"])
        self.assertEqual(start[-2:], ["--effort", "high"])
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        retry = self.retry()
        self.assertEqual(retry.returncode, 0, retry.stderr)
        handoff = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((handoff["decision_id"], handoff["approver"], handoff["risk_flags"]),
                         (decision, "owner", row["risk_flags"]))

    def test_decision_cannot_erase_high_risk_flag_learned_after_recording(self):
        self.escalate()
        decision = self.approved()
        self.env["FAKE_HIGH_RISK"] = "0.8"
        self.escalate()
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("high_risk", result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_record_requires_real_escalation_for_this_task_profile_and_item(self):
        self.escalate()
        self.write_json(self.task, {"id": "unrelated", "role": "implement"})
        result = self.record_decision()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("no recorded escalation", result.stderr)

    def test_decision_respects_profile_and_provider_role_before_quota(self):
        self.escalate()
        decision = self.approved(selector=SOL)
        profile = self.providers.parent / "profiles" / "personal.json"
        config = json.loads(profile.read_text())
        self.write_json(profile, dict(config, providers_allowed=["anthropic", "devin"]))
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("profile personal does not allow openai-codex", result.stderr)
        self.write_json(profile, config)
        providers = json.loads(self.providers.read_text())
        providers["providers"]["openai-codex"]["allowed_roles"].remove("implement")
        self.write_json(self.providers, providers)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("openai-codex is not allowed for role implement", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_decision_refuses_same_family_review_and_verify_even_through_devin(self):
        for role, tags, ref, model in (("review", [], "event_42", "claude-opus-5-5"),
                                        ("verify", ["waive_review"], "event_43", "claude-sonnet-5-5")):
            with self.subTest(role=role):
                self.write_json(self.task, {"role": role, "writer_model": SONNET, "tags": tags})
                self.escalate()
                decision = self.approved("--owner-ref", ref, selector=f"devin/{model}:high")
                result = self.launch("--decision", decision)
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertIn("another model family", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_decision_wait_and_exhausted_do_not_consume_before_same_model_quota_handoff(self):
        self.escalate()
        decision = self.approved()
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY), devin=()))
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn("quota wait", result.stderr)
        self.write_json(self.env["USAGE"], usage(anthropic=(0, 1, 6 * DAY), codex=(("a@x", 0, 6 * DAY),),
                                                devin=(("d@x", 0, 6 * DAY),)))
        result = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(result.returncode, 6, result.stderr)
        self.assertIn("quota exhausted", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["model_requested"], row["model_launched"], row["decision_id"]),
                         (SONNET, "devin/claude-sonnet-5-5:high", decision))

    def test_decision_rejects_quota_handoff_to_provider_that_lost_role_permission(self):
        self.escalate()
        decision = self.approved()
        providers = json.loads(self.providers.read_text())
        providers["providers"]["devin"]["allowed_roles"].remove("implement")
        self.write_json(self.providers, providers)
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("devin is not allowed for role implement", result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def audit_jev_exit_zero(self, task_id="T-quota"):
        self.write_json(self.task, {"id": task_id, "role": "implement", "tags": ["backend"]})
        result = subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "model-route",
                                 "--task", str(self.task),
                                 "--profile", "personal", "--item", "12"],
                                capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["selector"], SOL)

    def test_owner_override_jev_exit_zero_checks_quota_preflight_and_records_actual_model(self):
        self.audit_jev_exit_zero()
        worktree = "id:" + self.env["FAKE_NEW_WORKTREE"]
        decision = self.approved("--owner-ref", "event_42", "--worktree", worktree, approver="owner")
        result = self.launch("--decision", decision, "--worktree", worktree, "--selector", SONNET)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")][-3:], ["show", "list", "worker-start"])
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["model_launched"], row["override_by"], row["decision_id"]), (SONNET, "owner", decision))
        self.assertTrue(Path(self.env["QUOTA_STATE"]).exists())
        self.assertEqual(len(self.records("ROUTE_LOG")), 1)
        self.assertEqual(self.records("OWNER_CALLS"), [12, 12])

    def test_owner_override_receipt_rejects_edit_or_forged_copy(self):
        self.escalate()
        decision = self.approved()
        original = json.loads(self.decision_file(decision).read_text())
        forged = "1" * 32
        self.write_json(self.decision_file(decision), dict(original, selector=SOL))
        self.write_json(self.decision_file(forged), dict(original, id=forged, selector=SOL))
        self.decision_file(forged).chmod(0o600)
        for candidate in (decision, forged):
            with self.subTest(candidate=candidate):
                result = self.launch("--decision", candidate, "--selector", SOL)
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertIn("integrity", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_owner_override_decision_rejects_wrong_worktree_before_launch(self):
        self.escalate()
        decision = self.approved()
        result = self.launch("--decision", decision, "--worktree", "new-top-level")
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("mismatch: worktree", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_owner_override_requires_authentic_unchanged_owner_comment_at_record_and_dispatch(self):
        self.escalate()
        owner = ("--owner-ref", "event_42")
        for mode in ("bot", "missing", "status", "cli-error", "wrong-item"):
            with self.subTest(stage="record", mode=mode):
                self.env["FAKE_ITEM_EVENT"] = mode
                result = self.record_decision(*owner, approver="owner")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("owner", result.stderr)
        self.env["FAKE_ITEM_EVENT"] = "owner"
        decision = self.approved(*owner, approver="owner")
        for mode in ("bot", "missing", "status", "cli-error", "wrong-item", "edited"):
            with self.subTest(stage="dispatch", mode=mode):
                self.env["FAKE_ITEM_EVENT"] = mode
                result = self.launch("--decision", decision)
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertIn("owner", result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_owner_override_without_event_is_refused_even_for_low_risk(self):
        self.escalate()
        result = self.record_decision(approver="owner")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--owner-ref", result.stderr)

    def test_owner_receipt_cannot_bypass_a_later_refused_audit(self):
        self.audit_jev_exit_zero()
        decision = self.approved()
        self.env["FAKE_CHOICE"] = "outside-the-table"
        refused = self.launch()
        self.assertEqual(refused.returncode, 2, refused.stderr)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("invalid_choice", result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_owner_event_claim_refuses_second_record_for_same_task(self):
        self.audit_jev_exit_zero()
        decision = self.approved("--owner-ref", "event_42", approver="owner")
        result = self.record_decision("--owner-ref", "event_42", approver="owner")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("already claimed", result.stderr)
        self.assertEqual(result.stdout, "")
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_owner_event_claim_refuses_record_for_another_task_on_same_item(self):
        self.audit_jev_exit_zero()
        self.approved("--owner-ref", "event_42", approver="owner")
        self.audit_jev_exit_zero(task_id="T-other")
        result = self.record_decision("--owner-ref", "event_42", approver="owner")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("already claimed", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_owner_event_claim_allows_only_one_concurrent_record(self):
        self.audit_jev_exit_zero()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.record_decision("--owner-ref", "event_42", approver="owner"), range(2)))
        winner, refused = sorted(results, key=lambda r: r.returncode)
        self.assertEqual((winner.returncode, refused.returncode), (0, 2), [r.stderr for r in results])
        self.assertIn("already claimed", refused.stderr)
        self.assertEqual(refused.stdout, "")
        result = self.launch("--decision", json.loads(winner.stdout)["id"], "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_owner_event_claim_must_match_the_decision_at_dispatch(self):
        self.audit_jev_exit_zero()
        decision = self.approved("--owner-ref", "event_42", approver="owner")
        key = sha256(b"12:event_42").hexdigest()
        claim = self.decision_file(decision).parent / f"owner-event-{key}.claim"
        claim.unlink(missing_ok=True)
        for contents, reason in ((None, "missing"), ("0" * 32, "does not match")):
            with self.subTest(reason=reason):
                if contents is not None:
                    claim.write_text(contents, encoding="ascii")
                    claim.chmod(0o600)
                result = self.launch("--decision", decision, "--dry-run")
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertIn(f"owner event claim {reason}", result.stderr)
                self.assertNotIn("worker-start", result.stdout)

    def schema_one_receipt(self, *, used=False, expires=None):
        decision = "1" * 32
        path = self.decision_file(decision)
        path.parent.mkdir(parents=True)
        self.write_json(path, dict(schema=1, id=decision, item=12, profile="personal", repo="id:fixture",
                                   task_sha256=sha256(self.task.read_bytes()).hexdigest(),
                                   spec_sha256=sha256(self.spec.read_bytes()).hexdigest(), selector=SONNET,
                                   approver="owner", owner_ref="event_42", reason="Fixture legacy approval",
                                   risk_flags=["high_risk"], issued_at=1,
                                   expires_at=expires if expires is not None else int(time.time() + HOUR)))
        path.chmod(0o600)
        if used:
            os.link(path, path.with_suffix(".used"))
        return decision

    def test_schema_one_owner_event_cannot_be_claimed_again(self):
        self.audit_jev_exit_zero()
        legacy = self.schema_one_receipt(used=True, expires=2)
        path = self.decision_file(legacy)
        original = path.read_bytes()
        result = self.record_decision("--owner-ref", "event_42", approver="owner")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("already claimed", result.stderr)
        self.assertEqual(set(path.parent.iterdir()), {path, path.with_suffix(".used")})
        self.assertEqual(path.read_bytes(), original)

    def test_schema_one_used_receipt_is_refused_as_replay(self):
        decision = self.schema_one_receipt(used=True)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("already used", result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_schema_one_unused_receipt_cannot_supply_missing_worktree_binding(self):
        decision = self.schema_one_receipt()
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("schema 1 lacks", result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_route_context_runs_capacity_eligible_native_model_or_waits(self):
        self.write_json(self.task, {"role": "implement", "context_tokens": 600000})
        native = self.launch("--dry-run")
        self.assertEqual(native.returncode, 0, native.stderr)
        self.assertIn("--agent claude --model claude-sonnet-5-5", native.stdout)
        self.write_json(self.env["USAGE"], usage(anthropic=(.9, .91, 6 * DAY)))
        wait = self.launch()
        self.assertEqual(wait.returncode, 5, wait.stderr)
        self.assertNotIn("needs-you", wait.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_route_context_needs_split_when_only_same_family_would_fit(self):
        self.write_json(self.task, {"role": "review", "writer_model": SONNET, "context_tokens": 300000})
        result = self.launch()
        self.assertEqual(result.returncode, 11, result.stderr)
        self.assertIn("needs_split", result.stderr)
        self.assertIsNone(json.loads(result.stdout)["escalate_to"])
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())

    def test_review_waiver_requires_owner_and_launches_a_fresh_review_after_quota(self):
        selector = "anthropic/claude-opus-5-5:high"
        self.write_json(self.task, {"role": "review", "writer_model": SONNET, "tags": ["waive_review"],
                                    "context_tokens": 300000})
        stopped = self.launch()
        self.assertEqual(stopped.returncode, 4, stopped.stderr)
        self.assertEqual(json.loads(stopped.stdout)["escalate_to"], "owner")
        record = self.record_decision("--owner-ref", "event_42", "--worktree", "new-child", selector=selector,
                                      approver="owner")
        self.assertEqual(record.returncode, 0, record.stderr)
        decision = json.loads(record.stdout)["id"]
        self.write_json(self.env["USAGE"], usage(anthropic=(.9, .91, 6 * DAY)))
        wait = self.launch("--decision", decision)
        self.assertEqual(wait.returncode, 5, wait.stderr)
        self.assertEqual(self.records("CALLS"), [])
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        self.write_json(self.env["USAGE"], usage())
        launched = self.launch("--decision", decision)
        self.assertEqual(launched.returncode, 0, launched.stderr)
        _, call = self.records("CALLS")
        self.assertEqual(call["args"][1], "worker-start")
        self.assertNotIn("--retry-of", call["args"])
        self.assertIn("Original assignment.", call["spec"])
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["role"], row["model_launched"], row["independence_waived_quota"]),
                         ("review", selector, True))

    OPUS = "anthropic/claude-opus-5-5:high"
    ASTRA_DEVIN = "devin/gpt-6-2-astra:high"

    def review_task(self, task="T-review", writer=SONNET, **extra):
        value = dict({"id": task, "role": "review", "tier": "S"}, **extra)
        if writer is not None:
            value["writer_model"] = writer
        self.write_json(self.task, value)

    def launched_waiver(self, task="T-old-review"):
        """An earlier review whose same-family waiver the owner approved, then used: item 239's history."""
        self.review_task(task, tags=["waive_review"])
        self.assertEqual(self.launch().returncode, 4)
        decision = self.approved(selector=self.OPUS)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)
        return decision

    def test_an_earlier_waiver_does_not_gate_a_later_cross_family_review(self):
        for earlier, current in (("T-old-review", "T-review"), ("T-same", "T-same")):
            with self.subTest(earlier=earlier, current=current):
                shutil.rmtree(self.root / ".conductor", ignore_errors=True)
                Path(self.env["ORCA_LEDGER"]).unlink(missing_ok=True)
                self.write_json(self.env["USAGE"], usage())
                self.launched_waiver(earlier)
                history = Path(self.env["ROUTE_LOG"]).read_bytes()
                self.review_task(current)
                self.gpt_usage(codex=0.0, devin=0.9)
                preview = self.launch("--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                self.assertIn(f"--agent omp --model {self.ASTRA_DEVIN}", preview.stdout)
                self.assertEqual(Path(self.env["ROUTE_LOG"]).read_bytes(), history)
                result = self.launch()
                self.assertEqual(result.returncode, 0, result.stderr)
                row = self.records("ORCA_LEDGER")[-1]
                self.assertEqual(row["selected"], self.ASTRA_DEVIN)
                self.assertNotIn("independence_waived_quota", row)
                self.assertNotIn("decision_id", row)
                self.assertNotIn("waive_review", row["risk_flags"])
                self.assertTrue(Path(self.env["ROUTE_LOG"]).read_bytes().startswith(history))

    def test_rows_that_already_inherited_a_waiver_stay_in_the_log_and_stop_nothing(self):
        # Builds before this rule copied the waiver onto every later row of the item, the current task's included.
        self.review_task()
        self.assertEqual(self.launch().returncode, 0)
        log = Path(self.env["ROUTE_LOG"])
        inherited = dict(self.records("ROUTE_LOG")[-1], risk_flags=["waive_review"], escalate_to="owner",
                         escalation_reasons=["waive_review"])
        with log.open("a", encoding="utf-8") as handle:
            print(json.dumps(inherited), file=handle)
        history = log.read_bytes()
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(log.read_bytes().startswith(history))

    def test_an_old_waiver_never_lets_a_review_skip_independence(self):
        used = self.launched_waiver()
        starts = len(self.starts())
        for writer in (None, "mystery-model"):
            with self.subTest(writer=writer):
                self.review_task(writer=writer)
                result = self.launch()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("cross_family_impossible", result.stderr)
        self.review_task()
        self.assertEqual(self.launch("--decision", used).returncode, 9)
        self.audit_current_task()
        decision = self.approved("--owner-ref", "event_43", selector="devin/claude-opus-5-5:high")
        refused = self.launch("--decision", decision)
        self.assertEqual(refused.returncode, 9, refused.stderr)
        self.assertIn("another model family", refused.stderr)
        self.assertEqual(len(self.starts()), starts)

    def audit_current_task(self):
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "model-route", "--profile",
                        "personal", "--item", "12", "--task", str(self.task)], check=True, capture_output=True,
                       env=self.env)

    def test_a_new_waiver_or_high_risk_tag_still_needs_the_owner_after_an_approved_one(self):
        used = self.launched_waiver()
        starts = len(self.starts())
        for change, reason in (({"tags": ["waive_review"]}, "waive_review"), ({"high_risk": True}, "high_risk"),
                               ({"tags": ["security"]}, "high_risk")):
            with self.subTest(change=change):
                self.review_task("T-new", **change)
                result = self.launch()
                self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
                self.assertIn(reason, json.loads(result.stdout)["escalation_reasons"])
                replay = self.launch("--decision", used)
                self.assertEqual(replay.returncode, 9, replay.stderr)
        self.assertEqual(len(self.starts()), starts)

    def test_owner_risk_flags_of_the_item_stay_sticky_after_the_tag_is_dropped(self):
        for tags, flag in ((["security"], "high_risk"), (["prod"], "prod"), (["new_permission"], "new_permission")):
            with self.subTest(flag=flag):
                shutil.rmtree(self.root / ".conductor", ignore_errors=True)
                self.review_task(tags=tags)
                self.assertEqual(self.launch().returncode, 4)
                self.review_task()
                result = self.launch()
                self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["escalation_reasons"], [flag])
        self.assertEqual(self.starts(), [])

    def test_a_sibling_waiver_request_does_not_void_an_unused_receipt(self):
        self.escalate()
        decision = self.approved()
        original = self.task.read_bytes()
        self.review_task("T-sibling", tags=["waive_review"])
        self.assertEqual(self.launch().returncode, 4)
        self.task.write_bytes(original)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)

    def append_route_row(self, **changes):
        with open(self.env["ROUTE_LOG"], "a", encoding="utf-8") as handle:
            print(json.dumps(dict(self.records("ROUTE_LOG")[-1], **changes)), file=handle)

    def inherit_waiver(self, *flags):
        """The row an earlier build wrote for the current task after another task of the item asked for a waiver."""
        reasons = sorted([*flags, "waive_review"])
        self.append_route_row(risk_flags=reasons, escalate_to="owner", escalation_reasons=reasons)

    def receipt(self, decision):
        return json.loads(self.decision_file(decision).read_bytes())

    def test_a_receipt_recorded_over_an_inherited_waiver_survives_a_clean_audit(self):
        self.audit_jev_exit_zero()
        self.inherit_waiver()
        history = Path(self.env["ROUTE_LOG"]).read_bytes()
        decision = self.approved()
        self.assertEqual((self.receipt(decision)["override_by"], self.receipt(decision)["risk_flags"]), ("owner", []))
        self.assertEqual(self.launch("--decision", decision, "--dry-run").returncode, 0)
        self.audit_jev_exit_zero()
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(Path(self.env["ROUTE_LOG"]).read_bytes().startswith(history))

    def test_an_inherited_waiver_row_does_not_void_an_earlier_receipt(self):
        self.audit_jev_exit_zero()
        decision = self.approved()
        self.inherit_waiver()
        history = Path(self.env["ROUTE_LOG"]).read_bytes()
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(self.env["ROUTE_LOG"]).read_bytes(), history)

    def test_a_receipt_an_earlier_build_recorded_over_an_inherited_waiver_still_launches(self):
        # "prod": a sibling added a real risk after the copied row and before that build recorded the receipt.
        for audit_again, sibling in ((False, []), (True, []), (False, ["prod"])):
            with self.subTest(audit_again=audit_again, sibling=sibling):
                shutil.rmtree(self.root / ".conductor", ignore_errors=True)
                self.audit_jev_exit_zero()
                self.inherit_waiver()
                if sibling:
                    row = self.records("ROUTE_LOG")[-1]
                    self.append_route_row(task=dict(row["task"], id="T-sibling"), risk_flags=sibling,
                                          escalation_reasons=sibling)
                decision = self.approved()
                # That build read the copied row as an escalation: no override_by, and the waiver among the flags.
                record = dict(self.receipt(decision), risk_flags=[*sibling, "waive_review"])
                record.pop("override_by", None)
                path = self.decision_file(decision)
                path.write_text(json.dumps(record) + "\n", encoding="utf-8")
                path.with_suffix(".sha256").write_text(sha256(path.read_bytes()).hexdigest(), encoding="ascii")
                if audit_again:
                    self.audit_jev_exit_zero()
                result = self.launch("--decision", decision)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_receipt_for_an_escalation_is_refused_when_the_route_no_longer_escalates(self):
        self.escalate()
        decision = self.approved()
        self.append_route_row(escalate_to=None, escalation_reasons=[])
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("Jev route status changed", result.stderr)
        self.assertEqual(self.starts(), [])

    def test_a_real_risk_beside_an_inherited_waiver_stays_an_escalation(self):
        for flag in ("high_risk", "prod", "new_permission"):
            with self.subTest(flag=flag):
                shutil.rmtree(self.root / ".conductor", ignore_errors=True)
                self.audit_jev_exit_zero()
                self.inherit_waiver(flag)
                decision = self.approved()
                self.assertNotIn("override_by", self.receipt(decision))
                self.assertEqual(self.receipt(decision)["risk_flags"], [flag])
                result = self.launch("--decision", decision)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_receipt_over_an_inherited_waiver_is_refused_once_the_route_really_escalates(self):
        self.audit_jev_exit_zero()
        self.inherit_waiver()
        decision = self.approved()
        self.append_route_row(risk_flags=["high_risk"], escalate_to="owner", escalation_reasons=["high_risk"])
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("Jev route status changed", result.stderr)
        self.assertEqual(self.starts(), [])

    def test_record_missing_worktree_refuses_before_checking_or_claiming_comment(self):
        self.audit_jev_exit_zero()
        result = self.record_decision("--owner-ref", "event_42", worktree=None)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--worktree", result.stderr)
        self.assertEqual(self.records("OWNER_CALLS"), [])
        self.assertFalse(self.decision_file("unused").parent.exists())

    def test_record_dry_run_verifies_owner_and_prints_binding_without_claim(self):
        self.audit_jev_exit_zero()
        worktree = "id:" + self.env["FAKE_NEW_WORKTREE"]
        flags = ("--owner-ref", "event_42", "--worktree", worktree)
        self.env["FAKE_ITEM_EVENT"] = "bot"
        invalid = self.record_decision(*flags, "--dry-run", approver="owner")
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assertIn("not an owner comment", invalid.stderr)
        self.env["FAKE_ITEM_EVENT"] = "owner"
        preview = self.record_decision(*flags, "--dry-run", approver="owner")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        binding = {"task_sha256": sha256(self.task.read_bytes()).hexdigest(),
                   "spec_sha256": sha256(self.spec.read_bytes()).hexdigest(), "profile": "personal",
                   "item": 12, "repo": "id:fixture", "worktree": worktree, "selector": SONNET,
                   "approver": "owner", "owner_ref": "event_42"}
        self.assertEqual(json.loads(preview.stdout), dict(binding, dry_run=True))
        self.assertEqual(self.records("OWNER_CALLS"), [12, 12])
        self.assertFalse(self.decision_file("unused").parent.exists())
        result = self.record_decision(*flags, approver="owner")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out, dict(binding, id=out["id"]))
        receipt = json.loads(self.decision_file(out["id"]).read_text())
        self.assertEqual(out, {key: receipt[key] for key in out})
        duplicate = self.record_decision(*flags, "--dry-run", approver="owner")
        self.assertEqual(duplicate.returncode, 2, duplicate.stderr)
        self.assertIn("already claimed", duplicate.stderr)

    def test_route_decision_nho_is_deprecated(self):
        self.audit_jev_exit_zero()
        result = self.record_decision("--worktree", "new-child", approver="nho")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("deprecated: dùng owner hoặc luật xác định", result.stderr)
        self.assertFalse(self.decision_file("unused").parent.exists())


INFISTAR_OMP = '''
import os, sys
from pathlib import Path
if "--version" in sys.argv:
    print(os.environ.get("FAKE_OMP_VERSION", "omp/19.4.7"))
else:
    print(Path(os.environ["USAGE"]).read_text())
'''
SECURITY = '''
import json, os, sys
with open(os.environ["SECURITY_CALLS"], "a") as handle:
    print(json.dumps(sys.argv[1:]), file=handle)
print("fake-infistar-key-for-tests")
sys.exit(44 if os.environ.get("FAKE_NO_KEY") else 0)
'''
SPENT_DEVIN = (("one@example.test", 0.05, 6 * DAY), ("two@example.test", 0.10, 6 * DAY))
SPENT_CODEX = (("hoainho.work@example.test", 0.05, 3 * DAY), ("hoangtam.le@example.test", 0.05, 3 * DAY))
CLAUDE_SPENT = {"anthropic": (0.9, 0.91, 6 * DAY)}


class WriterHistoryLockTest(unittest.TestCase):
    """Review r2 item 6: a first Infistar start that lands between a native launch's reading of the worktree's writer
    history and its check must not leave two writers. The history is read while the worktree lock is held."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.worktree = self.root / "worktree"
        self.worktree.mkdir()
        self.enterContext(patch.object(dispatch.model_route, "state_directory", lambda: self.root / ".conductor"))
        self.lock = self.root / ".conductor/claude-worktree-locks" / sha256(os.fsencode(self.worktree)).hexdigest()
        self.history, self.started = [], []

    def first_infistar_start(self):
        """What a concurrent first Infistar dispatch does in this worktree: take the lock, record history, start."""
        self.lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(self.lock, "ab") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            self.history.append(self.worktree)
            self.started.append("infistar")

    def used_in(self, path):
        value = Path(path).resolve() in self.history
        self.first_infistar_start()        # lands right after this launch read the history
        return value

    def agents(self, cmd, *rest, **kw):
        agents = [{"agent": "omp", "paneKey": "term:1"}] if "infistar" in self.started else []
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"ok": True, "result": {"agents": agents,
                                                                                       "truncated": False}}), "")

    def test_a_first_infistar_start_cannot_land_between_history_and_check(self):
        for mind in ("infistar", "claude"):              # a Codex launch, a Claude launch
            with self.subTest(mind=mind):
                self.history.clear(), self.started.clear()
                with patch.object(dispatch.infistar, "used_in", self.used_in), \
                        patch.object(dispatch, "_run", self.agents), contextlib.redirect_stdout(io.StringIO()):
                    try:
                        with dispatch._idle_worktree("fixture::" + str(self.worktree), self.worktree, False, mind):
                            self.started.append("native")
                    except dispatch.DispatchError:
                        pass
                self.assertEqual(len(self.started), 1, self.started)


class QuotaTierTest(unittest.TestCase):
    """Review r1 item 1: dispatch takes an Infistar target only when the gate says its last tier chose it."""

    def gate(self, detail, target="infistar/claude-sonnet-5-5:high", current=SONNET):
        decision = {"schema": 1, "action": "handoff" if target else "continue", "role": "implement",
                    "family": "claude", "current": current, "target": target, "reason": "weekly_reserve", "pools": {}}
        if detail is not None:
            decision["detail"] = detail
        done = subprocess.CompletedProcess([], 0, stdout=json.dumps(decision))
        with patch.object(dispatch, "_run", lambda *a, **k: done):
            return dispatch._quota("implement", "claude", current, "T1", None, boundary=True, overflow=True)

    def test_an_infistar_target_from_any_other_tier_is_refused(self):
        for detail in (None, {"flags": []}, {"tier": "devin", "pool": "infistar"},
                       {"tier": "native", "pool": "infistar"}, {"tier": "overflow", "pool": "devin"}):
            with self.subTest(detail=detail):
                with self.assertRaises(dispatch.DispatchError) as caught:
                    self.gate(detail)
                self.assertIn("last tier", str(caught.exception))

    def test_a_stay_on_infistar_also_needs_the_last_tier(self):
        with self.assertRaises(dispatch.DispatchError):
            self.gate({"tier": "devin", "pool": "infistar"}, target=None, current="infistar/claude-sonnet-5-5:high")

    def test_the_last_tier_and_every_native_or_devin_lane_pass(self):
        self.assertEqual(self.gate({"tier": "overflow", "pool": "infistar"})[0], "infistar/claude-sonnet-5-5:high")
        self.assertEqual(self.gate({"tier": "devin", "pool": "devin"}, target="devin/claude-sonnet-5-5:high")[0],
                         "devin/claude-sonnet-5-5:high")
        self.assertEqual(self.gate(None, target=None)[0], SONNET)


class InfistarStartTest(unittest.TestCase):
    def test_an_infistar_selector_never_takes_the_agent_launch_or_a_new_worktree(self):
        """The last line of defence for every caller of _start: nothing is claimed, consumed or run."""
        chosen = "infistar/claude-sonnet-5-5:high"
        ready = {"key": "claude-sonnet-5-5"}
        for existing, overflow in ((None, None), ("fixture::/x", None), (None, ready)):
            with self.subTest(existing=existing, overflow=overflow):
                calls = []
                with patch.object(dispatch, "_run", lambda *a, **k: calls.append(a)), \
                        patch.object(dispatch.route_decision, "consume", lambda *a, **k: calls.append(a)), \
                        contextlib.redirect_stdout(io.StringIO()), self.assertRaises(dispatch.DispatchError):
                    dispatch._start(lambda launch: launch, {"checkpoint_id": "c"}, chosen, existing_worktree=existing,
                                    placement=["--worktree", "new-child"], overflow=overflow, decision={"id": "d"},
                                    dry_run=True)
                self.assertEqual(calls, [])


class InfistarDispatchTest(unittest.TestCase):
    """Infistar through bin/dispatch with the fake Orca: no Infistar request and no real Keychain."""
    script = DispatchTest.script
    write_json = DispatchTest.write_json
    records = DispatchTest.records
    run_bin = DispatchTest.run_bin
    launch = DispatchTest.launch
    retry = DispatchTest.retry
    guard_worktree = DispatchTest.guard_worktree

    def setUp(self):
        DispatchTest.setUp(self)
        providers = json.loads(self.providers.read_text())
        providers["providers"]["infistar"] = {"allowed_roles": ["implement", "verify", "review"]}
        self.write_json(self.providers, providers)
        self.personal = json.loads(self.profile.read_text())
        self.personal["providers_allowed"] = self.personal["providers_allowed"] + ["infistar"]
        self.write_json(self.profile, self.personal)
        mapping = self.root / "infistar-map.json"
        self.write_json(mapping, {"schema_version": 1, "models": {
            name: {"id": name, "context_tokens": 200000, "max_output_tokens": 8000}
            for name in ("claude-sonnet-5-5", "gpt-6.2-sol")}})
        self.env.update(OMP=str(self.script("omp", INFISTAR_OMP)), INFISTAR_MODELS=str(mapping),
                        INFISTAR_SECURITY=str(self.script("security", SECURITY)),
                        SECURITY_CALLS=str(self.root / "security-calls"))
        self.quota_reading(devin=SPENT_DEVIN, **CLAUDE_SPENT)
    def start(self, *extra):
        """An Infistar start needs an existing worktree (owner e5113)."""
        return self.launch("--worktree", "name:existing", *extra)

    def quota_reading(self, **kw):
        value = usage(**kw)
        for report in value["reports"]:
            report["fetchedAt"] = int(NOW * 1000)
        self.write_json(self.env["USAGE"], value)

    def verbs(self):
        return [" ".join(call["args"][:2]) for call in self.records("CALLS")]

    def attempts(self):
        return sorted((self.root / ".conductor/infistar/dispatch").glob("*"))

    def assert_no_secret(self, result):
        self.assertNotIn("fake-infistar-key", result.stdout + result.stderr)
        for path in self.root.rglob("*"):
            if path.is_file() and not path.is_symlink() and path.name != "security":
                self.assertNotIn(b"fake-infistar-key", path.read_bytes(), str(path))

    def test_claude_lane_starts_in_an_isolated_terminal(self):
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.verbs(), ["worktree show", "agent list", "terminal create", "terminal wait",
                                        "orchestration worker-start"])
        _, _, terminal, _, start = (call["args"] for call in self.records("CALLS"))
        command = terminal[terminal.index("--command") + 1]
        [attempt] = self.attempts()
        self.assertIn(f"PI_CODING_AGENT_DIR={attempt / 'agent'}", command)
        self.assertIn("--model infistar/claude-sonnet-5-5:high", command)
        self.assertEqual(start[start.index("--terminal") + 1], "term_fake")
        self.assertEqual(start[start.index("--worktree") + 1], "id:" + self.env["FAKE_NEW_WORKTREE"])
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["provider"], row["selected"], row["model_launched"], row["model_evidence"]),
                         ("infistar", "infistar/claude-sonnet-5-5:high", "infistar/claude-sonnet-5-5:high",
                          "launch_command"))
        meta = json.loads((attempt / "meta.json").read_text())
        self.assertEqual((meta["task"], meta["dispatch"], meta["model"]), ("T-quota", "ctx_old", "claude-sonnet-5-5"))
        self.assertTrue(all("-w" not in call for call in self.records("SECURITY_CALLS")))
        self.assert_no_secret(result)

    def test_claude_and_gpt_lanes_hand_off_with_the_checkpoint(self):
        lanes = (({"id": "T-claude", "role": "implement", "tier": "S"}, CLAUDE_SPENT, "claude-sonnet-5-5"),
                 ({"id": "T-gpt", "role": "implement", "tier": "M"}, {"codex": SPENT_CODEX}, "gpt-6.2-sol"))
        for task, spent, model in lanes:
            with self.subTest(model=model):
                for name in ("CALLS", "ORCA_LEDGER", "QUOTA_STATE", "STOPPED"):
                    Path(self.env[name]).unlink(missing_ok=True)
                self.write_json(self.task, task)
                self.quota_reading()
                started = self.launch()
                self.assertEqual(started.returncode, 0, started.stderr)
                self.quota_reading(devin=SPENT_DEVIN, **spent)
                result = self.retry()
                self.assertEqual(result.returncode, 0, result.stderr)
                verbs = self.verbs()
                self.assertLess(verbs.index("orchestration worker-stop"), verbs.index("terminal create"))
                self.assertEqual(verbs[-3:], ["terminal create", "terminal wait", "orchestration worker-start"])
                start = self.records("CALLS")[-1]["args"]
                self.assertEqual(start[4:14], ["--task", "task_orca", "--run", "run_test", "--retry-of", "ctx_old",
                                               "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"], "--terminal",
                                               "term_fake"])
                initial, replacement = self.records("ORCA_LEDGER")
                self.assertEqual((replacement["to_model"], replacement["reason"], replacement["attempt"],
                                  replacement["checkpoint_id"], replacement["provider"]),
                                 (f"infistar/{model}:high", "weekly_reserve", 2, initial["checkpoint_id"], "infistar"))
                resume = self.root / "checkpoints" / (initial["checkpoint_id"] + ".md")
                self.assertEqual(resume.read_text(), self.checkpoint.read_text())
                self.assert_no_secret(result)

    def test_next_task_returns_to_native(self):
        self.assertEqual(self.start().returncode, 0)
        self.quota_reading()
        self.write_json(self.task, {"id": "T-next", "role": "implement", "tier": "S"})
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent claude --model claude-sonnet-5-5", result.stdout)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["provider"], "anthropic")

    def test_devin_available_wins_and_unknown_devin_waits(self):
        self.quota_reading(**CLAUDE_SPENT)
        result = self.launch("--dry-run")
        self.assertIn("--model devin/claude-sonnet-5-5:high", result.stdout)
        self.quota_reading(devin=(), **CLAUDE_SPENT)
        result = self.launch()
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_devin_429_flag_alone_does_not_move_to_infistar(self):
        self.quota_reading(**CLAUDE_SPENT)
        self.assertEqual(self.launch().returncode, 0)
        result = self.retry("--rate-limited")
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertNotIn("orchestration worker-stop", self.verbs())
        self.assertEqual(self.attempts(), [])

    def test_each_park_reason_waits_before_any_worktree_or_terminal(self):
        empty = self.root / "empty-map.json"
        self.write_json(empty, {"schema_version": 1, "models": {}})
        cases = (("INFISTAR_MODELS", str(empty), "infistar_model_unmapped"),
                 ("FAKE_NO_KEY", "1", "no Keychain item"),
                 ("FAKE_OMP_VERSION", "omp/19.5.0", "not 19.4.7"))
        for name, value, message in cases:
            with self.subTest(name=name):
                before = self.env.get(name)
                self.env[name] = value
                Path(self.env["CALLS"]).unlink(missing_ok=True)
                result = self.start()
                self.env.pop(name) if before is None else self.env.update({name: before})
                self.assertEqual(result.returncode, 5, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.verbs(), ["worktree show"])
                self.assertEqual(self.attempts(), [])

    def test_context_over_infistar_limit_asks_to_split(self):
        self.write_json(self.task, {"id": "T-big", "role": "implement", "tier": "S", "context_tokens": 250000})
        result = self.launch()
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn("needs_split", result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_402_429_and_500_of_an_earlier_attempt_block_the_next_start(self):
        for status, flag in ((402, "infistar_parked"), (429, "infistar_task_hold"), (500, "infistar_task_hold")):
            with self.subTest(status=status):
                shutil.rmtree(self.root / ".conductor/infistar", ignore_errors=True)
                self.assertEqual(self.start().returncode, 0)
                [attempt] = self.attempts()
                (attempt / "agent/infistar-latch.json").write_text(json.dumps({"status": status, "ts": NOW}))
                before = len(self.verbs())
                result = self.start()
                self.assertEqual(result.returncode, 5, result.stderr)
                self.assertIn(flag, result.stderr)
                self.assertEqual(self.verbs()[before:], ["worktree show"])

    def test_company_profile_never_starts_or_reaches_infistar(self):
        company = dict(self.personal, company="acme")
        self.write_json(self.profile.with_name("acme.json"), company)
        acme = ["--profile", "acme", "--item", "12", "--task-json", str(self.task), "--spec-file", str(self.spec),
                "--repo", "id:fixture"]
        result = self.run_bin(*acme)
        self.assertEqual(result.returncode, 5, result.stderr)
        result = self.run_bin(*acme, "--decision", "x", "--selector", "infistar/claude-sonnet-5-5:high")
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertEqual(self.records("CALLS"), [])
        Path(self.env["ORCA_LEDGER"]).write_text(json.dumps({
            "dispatch": "ctx_old", "dispatch_event": "dispatch", "company": "acme", "task": "task_orca",
            "model_launched": "infistar/claude-sonnet-5-5:high"}) + "\n")
        result = self.retry()
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertNotIn("orchestration worker-stop", self.verbs())
        self.assertEqual((self.attempts(), self.records("SECURITY_CALLS")), ([], []))

    def test_an_open_agent_in_the_worktree_stops_the_terminal(self):
        for agent in ("claude", "omp"):
            with self.subTest(agent=agent):
                Path(self.env["CALLS"]).unlink(missing_ok=True)
                self.env["FAKE_AGENTS"] = json.dumps([{"agent": agent, "paneKey": "other:1"}])
                result = self.launch("--worktree", "name:existing")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(self.verbs(), ["worktree show", "agent list"])
                self.assertEqual((self.attempts(), self.records("ORCA_LEDGER")), ([], []))
                # The advice must be one dispatch accepts: Infistar takes no new worktree (owner e5113).
                self.assertIn("pass another existing worktree", result.stderr)
                self.assertNotIn("use a new worktree", result.stderr)

    def test_a_free_existing_worktree_is_checked_before_the_terminal(self):
        result = self.launch("--worktree", "name:existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.verbs(), ["worktree show", "agent list", "terminal create", "terminal wait",
                                        "orchestration worker-start"])

    def test_a_writer_without_scope_never_reaches_a_terminal(self):
        self.task.write_text(json.dumps({"id": "T-noscope", "role": "implement", "tier": "S"}))  # no default scope
        result = self.launch("--worktree", "name:existing")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("scope", result.stderr)
        self.assertEqual(self.verbs(), ["worktree show"])
        self.assertEqual(self.attempts(), [])

    def test_the_attempt_carries_the_task_scope_and_checkpoint(self):
        self.assertEqual(self.start().returncode, 0)
        [attempt] = self.attempts()
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(json.loads((attempt / "scope.json").read_text())["files_in_scope"], row["scope"])
        run = json.loads((attempt / "run.json").read_text())
        self.assertEqual((run["dispatch_id"], Path(run["checkpoint"]).name),
                         (row["checkpoint_id"], row["checkpoint_id"] + ".md"))
        self.assertIn(str(attempt / "run.json"), (attempt / "agent" / "infistar-guard.ts").read_text())

    def test_the_hold_follows_the_task_not_the_attempt(self):
        task = {"role": "implement", "tier": "S"}
        self.write_json(self.task, task)
        result = self.start()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("'id' or 'lineage'", result.stderr)
        self.assertEqual(self.verbs(), ["worktree show"])
        self.write_json(self.task, dict(task, lineage="L-237"))
        self.assertEqual(self.start().returncode, 0)
        [attempt] = self.attempts()
        (attempt / "agent/infistar-latch.json").write_text(json.dumps({"status": 429, "ts": NOW}))
        before = len(self.verbs())
        result = self.start()
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn("infistar_task_hold", result.stderr)
        self.assertEqual(self.verbs()[before:], ["worktree show"])

    def test_handoff_to_infistar_keeps_the_single_writer(self):
        self.quota_reading()
        self.assertEqual(self.launch().returncode, 0)
        self.quota_reading(devin=SPENT_DEVIN, **CLAUDE_SPENT)
        self.env["FAKE_AGENTS"] = json.dumps([{"agent": "omp", "paneKey": "other:1"}])
        result = self.retry()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("orchestration worker-stop", self.verbs())
        self.assertEqual(self.attempts(), [])

    def test_a_native_writer_never_joins_an_open_infistar_writer(self):
        """Review r1 item 6, the other direction: while Orca lists an agent in a worktree that an Infistar writer was
        started in, no native launch (Claude or Codex) starts there; once Orca lists none, it may."""
        self.assertEqual(self.launch("--worktree", "name:existing").returncode, 0)
        self.env["FAKE_AGENTS"] = json.dumps([{"agent": "omp", "paneKey": "term_fake:1", "orcaSessionId": "worker-a"}])
        self.quota_reading()
        for tier in ("S", "M"):
            with self.subTest(tier=tier):
                self.write_json(self.task, {"id": "native-" + tier, "role": "implement", "tier": tier,
                                            "scope": ["src.py"]})
                before = len(self.verbs())
                result = self.launch("--worktree", "name:existing")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Infistar", result.stderr)
                self.assertEqual(self.verbs()[before:], ["worktree show", "agent list"])
        self.env.pop("FAKE_AGENTS")
        before = len(self.verbs())
        result = self.launch("--worktree", "name:existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.verbs()[before:], ["worktree show", "agent list", "orchestration worker-start"])
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["provider"], "openai-codex")

    def test_the_worktree_stays_locked_from_the_writer_check_to_the_start_receipt(self):
        """Review r2 item 6: the lock is held while dispatch checks for open agents, opens the terminal, waits for it
        and starts the worker, and on a worktree it creates for a native writer, so no other dispatch can read the
        worktree's writer history in between."""
        self.env["FAKE_LOCK_PROBE"] = "1"
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(" ".join(c["args"][:2]), c["locked"]) for c in self.records("CALLS")],
                         [("worktree show", False), ("agent list", True), ("terminal create", True),
                          ("terminal wait", True), ("orchestration worker-start", True)])
        self.quota_reading()
        self.write_json(self.task, {"id": "T-claude", "role": "implement", "tier": "S"})
        before = len(self.records("CALLS"))
        fresh = self.root / "fresh worktree"
        subprocess.run(["git", "init", "-q", str(fresh)], check=True, env=dict(os.environ, GIT_ALLOW_PROTOCOL="none"))
        self.env["FAKE_NEW_WORKTREE"] = f"fixture::{fresh}"
        result = self.launch("--worktree", "new-child")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(c["args"][1], c["locked"]) for c in self.records("CALLS")[before:]],
                         [("create", False), ("worker-start", True)])

    def test_a_native_handoff_where_infistar_wrote_asks_before_the_stop(self):
        self.assertEqual(self.start().returncode, 0)             # an Infistar writer in this worktree
        self.quota_reading()
        self.write_json(self.task, {"id": "T-native", "role": "implement", "tier": "S"})
        self.assertEqual(self.launch().returncode, 0)            # then a native one, once nothing was open
        self.quota_reading(**CLAUDE_SPENT)
        self.env["FAKE_AGENTS"] = json.dumps([{"agent": "codex", "paneKey": "other:1"}])
        result = self.retry()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("orchestration worker-stop", self.verbs())
        self.env.pop("FAKE_AGENTS")
        before = len(self.verbs())
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        verbs = self.verbs()[before:]
        self.assertLess(verbs.index("agent list"), verbs.index("orchestration worker-stop"))
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["selected"], "devin/claude-sonnet-5-5:high")

    def test_a_native_writer_in_a_worktree_infistar_never_used_is_unchanged(self):
        self.env["FAKE_AGENTS"] = json.dumps([{"agent": "omp", "paneKey": "other:1"}])
        self.quota_reading()
        self.write_json(self.task, {"id": "native-M", "role": "implement", "tier": "M"})
        result = self.launch("--worktree", "name:existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.verbs(), ["worktree show", "orchestration worker-start"])

    def test_policy_that_does_not_list_infistar_keeps_waiting(self):
        self.write_json(self.profile, dict(self.personal, providers_allowed=["anthropic", "devin", "openai-codex"]))
        result = self.launch()
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_identity_needs_a_local_worktree_of_the_profile_repo(self):
        self.env["FAKE_HOST"] = "ssh:elsewhere"
        result = self.launch("--worktree", "name:existing")
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertEqual(self.verbs(), ["worktree show"])
        self.assertEqual(self.attempts(), [])

    def test_busy_or_foreign_terminal_gets_no_task(self):
        for name in ("FAKE_TUI_BUSY", "FAKE_TERMINAL_HOST"):
            with self.subTest(name=name):
                self.env[name] = "remote"
                result = self.start()
                self.env.pop(name)
                self.assertEqual(result.returncode, 7, result.stderr)
                self.assertNotIn("orchestration worker-start", self.verbs())
                self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_dry_run_prints_the_launch_and_writes_nothing(self):
        result = self.start("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("terminal create", result.stdout)
        self.assertIn("--terminal '<terminal-handle>'", result.stdout)
        self.assertEqual(self.verbs(), ["worktree show"])
        self.assertEqual(self.attempts(), [])

    def test_a_new_worktree_is_refused_for_infistar(self):
        """Owner e5113: a worktree dispatch creates skips the open-agent check, so no Infistar route may use one."""
        self.write_json(self.task, {"id": "T-new", "role": "implement", "tier": "S", "scope": ["src.py"],
                                    "send_backs": 1})
        for extra in ((), ("--worktree", "new-child"), ("--worktree", "new-top-level")):
            for dry in ((), ("--dry-run",)):
                with self.subTest(extra=extra, dry=dry):
                    result = self.launch(*extra, *dry)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("Infistar does not start in a new worktree", result.stderr)
                    self.assertIn("--worktree id:<worktree-id>", result.stderr)
                    self.assertEqual((self.records("CALLS"), self.records("ORCA_LEDGER"), self.attempts(),
                                      self.records("SECURITY_CALLS")), ([], [], [], []))
        self.assertEqual(list(self.root.rglob("repair-rounds/*")), [], "a refusal claims no repair round")
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list(self.root.rglob("repair-rounds/*"))), 1)

    def test_a_new_worktree_is_still_fine_when_the_route_is_not_infistar(self):
        self.quota_reading(**CLAUDE_SPENT)
        result = self.launch("--worktree", "new-child")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["provider"], "devin")

    def gpt_out(self, *mapped):
        """Codex A and B empty and Devin under the writer reserve: v9's weekly proof that GPT is out (238/e5028)."""
        mapping = Path(self.env["INFISTAR_MODELS"])
        entries = json.loads(mapping.read_text())["models"]
        self.write_json(mapping, {"schema_version": 1, "models": {name: entries[name] for name in mapped}})
        self.write_json(self.task, {"id": "T-gpt-out", "role": "implement", "tier": "M", "tags": ["backend"],
                                    "scope": ["src.py"]})

    def empty_codex(self, **kw):
        self.quota_reading(codex=tuple((email, 0.0, 2 * DAY) for email, _, _ in SPENT_CODEX), devin=SPENT_DEVIN, **kw)

    def test_gpt_out_flips_to_the_free_claude_lane_before_infistar_is_paid(self):
        """Owner e5028: the Claude flip comes first, even with the GPT model mapped on Infistar."""
        self.gpt_out("gpt-6.2-sol", "claude-sonnet-5-5")
        self.empty_codex()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["selected"], row["auto_family_flip"], row["flipped_from"]), (SONNET, True, SOL))
        self.assertEqual((self.attempts(), self.records("SECURITY_CALLS")), ([], []))

    def test_gpt_out_runs_the_same_model_on_infistar_only_when_claude_is_out_too(self):
        self.gpt_out("gpt-6.2-sol", "claude-sonnet-5-5")
        self.empty_codex(**CLAUDE_SPENT)
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual(row["selected"], "infistar/gpt-6.2-sol:high")
        self.assertNotIn("auto_family_flip", row)

    def test_a_devin_cell_naming_infistar_never_starts_infistar(self):
        """Review r1 item 1: Devin 90% left in its sweep window and a Devin cell on Infistar: no paid attempt."""
        rules = json.loads(Path(ROOT / "config/routing-rules.json").read_text())
        rules["models"]["claude-sonnet-5-5"]["devin"] = "infistar/claude-sonnet-5-5"
        path = self.root / "routing-rules.json"
        self.write_json(path, rules)
        self.env["ROUTING_RULES"] = str(path)
        self.write_json(self.task, {"id": "T-table", "role": "implement", "tier": "S", "send_backs": 1})
        self.quota_reading(devin=(("one@example.test", 0.9, 30 * HOUR),))
        self.start()
        self.assertEqual((self.attempts(), self.records("SECURITY_CALLS")), ([], []))
        self.assertFalse([row for row in self.records("ORCA_LEDGER") if "infistar" in str(row.get("selected"))])

    def test_codex_reporting_one_account_never_pays(self):
        """Review r1 item 2: a fresh state and Codex reporting only A (5% left), no B: wait, no paid attempt."""
        self.gpt_out("gpt-6.2-sol", "claude-sonnet-5-5")
        for codex in (SPENT_CODEX[:1], SPENT_CODEX[1:]):
            with self.subTest(codex=codex[0][0]):
                shutil.rmtree(self.root / ".conductor", ignore_errors=True)
                for name in ("SECURITY_CALLS", "ORCA_LEDGER", "QUOTA_STATE"):
                    Path(self.env[name]).unlink(missing_ok=True)
                self.quota_reading(codex=codex, devin=SPENT_DEVIN)
                result = self.start()
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn("quota wait", result.stderr)
                self.assertEqual((self.attempts(), self.records("SECURITY_CALLS")), ([], []))
                self.assertEqual(self.records("ORCA_LEDGER"), [])

    def table_names_infistar(self, native, **changes):
        """A ROUTING_RULES table whose first selector is already Infistar, so no attempt ever changes it."""
        rules = json.loads(Path(ROOT / "config/routing-rules.json").read_text())
        rules["models"]["claude-sonnet-5-5"]["native"] = native
        rules.update(changes)
        path = self.root / "routing-rules.json"
        self.write_json(path, rules)
        self.env["ROUTING_RULES"] = str(path)

    def test_a_selector_that_is_infistar_from_the_start_never_gets_a_worktree_or_an_agent_launch(self):
        self.quota_reading()
        forms = (("infistar/claude-sonnet-5-5", {}), ("infistar/claude-sonnet-5-5-20260929", {}),
                 ("infistar/claude-sonnet-5-5", {"overflow_pool": None}))
        self.write_json(self.task, {"id": "T-table", "role": "implement", "tier": "S", "send_backs": 1})
        for native, changes in forms:
            self.table_names_infistar(native, **changes)
            for extra in ((), ("--worktree", "new-child"), ("--worktree", "new-top-level")):
                for dry in ((), ("--dry-run",)):
                    with self.subTest(native=native, changes=changes, extra=extra, dry=dry):
                        result = self.launch(*extra, *dry)
                        self.assertEqual(result.returncode, 2, result.stderr)
                        self.assertIn("Infistar does not start in a new worktree", result.stderr)
                        self.assertEqual((self.records("CALLS"), self.records("ORCA_LEDGER")), ([], []))
            with self.subTest(native=native, changes=changes, worktree="existing"):
                Path(self.env["CALLS"]).unlink(missing_ok=True)
                result = self.start()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("last tier", result.stderr)
                self.assertEqual(self.verbs(), ["worktree show"])
                self.assertEqual((self.attempts(), self.records("ORCA_LEDGER")), ([], []))
                Path(self.env["CALLS"]).unlink()
        self.assertEqual(list(self.root.rglob("repair-rounds/*")), [], "a refusal claims no repair round")

    def test_gpt_out_still_flips_to_claude_when_infistar_cannot_serve_gpt(self):
        self.gpt_out("claude-sonnet-5-5")
        self.empty_codex()
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        start = self.records("CALLS")[-1]["args"]
        self.assertEqual((start[start.index("--agent") + 1], start[start.index("--effort") + 1]), ("claude", "high"))
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["selected"], row["auto_family_flip"], row["flipped_from"]), (SONNET, True, SOL))
        self.assertEqual(self.attempts(), [])

    def test_a_flipped_claude_route_may_use_infistar_and_never_a_new_worktree(self):
        self.gpt_out("claude-sonnet-5-5")
        self.empty_codex(**CLAUDE_SPENT)
        result = self.launch("--worktree", "new-child")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Infistar does not start in a new worktree", result.stderr)
        self.assertEqual((self.records("CALLS"), self.attempts()), ([], []))
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["selected"], row["auto_family_flip"], row["flipped_from"]),
                         ("infistar/claude-sonnet-5-5:high", True, SOL))
        self.assertNotIn("--effort", self.records("CALLS")[-1]["args"])

