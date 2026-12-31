import calendar
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
from threading import Thread
import time
from types import SimpleNamespace
import unicodedata
import unittest
import uuid
from unittest.mock import patch

from conductor_orca import dispatch, model_route, observer, quota, route_decision
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, fixture_gate, make_db, pools, usage, weekly_only_codex_usage

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
SONNET = "anthropic/claude-sonnet-5-6:high"
SOL = "openai-codex/gpt-6.2-sol:high"
HAIKU = "devin/claude-haiku-5-5:high"
ASTRA62 = "openai-codex/gpt-6.2-astra:high"
ASTRA63 = "openai-codex/gpt-6.3-astra:high"
DEVIN_ASTRA = "devin/gpt-6-3-astra:high"    # ordinary lane: native Astra would be the owner-pinned one
FABLE = "anthropic/claude-fable-5-2:high"
REVIEW_LANE = "review-astra63-owner"
IMPLEMENT_LANE = "implement-astra63-owner"
EXACT = "openai-codex/gpt-6.3-astra:xhigh"
EXACT_REPO = "id:fc043228-cefc-47c3-86de-3db824d632d2"
EXACT_TASK = "pf-formula-creatures-p22"
ROUTE_CLI = ROOT / "tests/route_cli_fixture.py"

OMP = '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
home = Path(os.environ["HOME"])
if args == ["usage", "--json"]:
    print((home / "usage.json").read_text())
elif args == ["--offline", "models", "openai-codex", "--no-extensions", "--json"]:
    if (home / "FAKE_BAD_OMP_PROFILE").exists():
        sys.exit(2)
    ids = ["gpt-6.2-sol"]
    if not (home / "FAKE_MISSING_ASTRA63").exists():
        ids.append("gpt-6.3-astra")
    print(json.dumps({"models": [{"provider": "openai-codex", "id": model} for model in ids]}))
elif args == ["--offline", "models", "devin", "--no-extensions", "--json"]:
    print(json.dumps({"models": [{"provider": "devin", "id": "claude-sonnet-5-6"}]}))
elif args[:3] == ["config", "list", "--json"]:
    settings = json.loads(Path(args[-1]).read_text())
    print(json.dumps({key: {"value": value} for key, value in {
        "autoResume": settings["autoResume"],
        **{f"{group}.{key}": value for group, values in settings.items() if isinstance(values, dict)
           for key, value in values.items()}
    }.items()}))
else:
    sys.exit(2)
'''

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
if args == ["status", "--environment", "local", "--json"]:
    with open(os.environ["CALLS"], "a") as handle:
        print(json.dumps(dict(args=args, spec=None)), file=handle)
    capabilities = [] if os.environ.get("FAKE_NO_HELPER_CAPABILITY") else ["orchestration.worker-stop-helpers.v1"]
    runtime_id = os.environ.get("FAKE_STATUS_RUNTIME", "fixture-runtime")
    print(json.dumps({"ok": True, "result": {"target": {"kind": "local"}, "runtime": {
        "runtimeId": runtime_id, "reachable": True, "capabilities": capabilities}}, "_meta": {"runtimeId": runtime_id}}))
    sys.exit(0)
if args[:3] == ["bot", "item", "show"]:
    paged = os.environ.get("FAKE_DELEGATION_PAGE")
    assert args[4:6] == ["--environment", "local"] and args[-1] == "--json"
    assert len(args) == 7 or paged and len(args) == 9 and args[6] == "--after"
    mode = os.environ.get("FAKE_ITEM_EVENT", "owner")
    number = int(args[3])
    if delay := os.environ.get("FAKE_OWNER_DELAY"):
        import time
        time.sleep(float(delay))
    if (edited := Path(os.environ["CALLS"]).with_name("edit-owner-after")).exists():
        mode = "edited" if edited.stat().st_size else mode
        edited.write_text("next read is edited")
    with open(os.environ["OWNER_CALLS"], "a") as handle:
        print(json.dumps(number), file=handle)
    event = {"id": "event_42", "actor": {"kind": "bot" if mode == "bot" else "owner"},
             "kind": "status" if mode == "status" else "commented",
             "data": {"text": "Edited owner comment" if mode == "edited" else
                      os.environ.get("FAKE_OWNER_TEXT", "Run this task on Claude Sonnet.")}}
    if mode == "cli-error":
        print(json.dumps({"ok": False, "error": {"code": "permission_denied"}}))
        sys.exit(1)
    events = json.loads(os.environ["FAKE_OWNER_EVENTS"]) if "FAKE_OWNER_EVENTS" in os.environ else [
        event, dict(event, id="event_43"), dict(event, id="e6532"), dict(event, id="e6571"), dict(event, id="e3641")]
    if "FAKE_DELEGATION_EVENTS" in os.environ:
        events = json.loads(os.environ["FAKE_DELEGATION_EVENTS"]).get(str(number), [])
        calls = Path(os.environ["CALLS"])
        if number == 12 and os.environ.get("FAKE_RETIME_QUESTION") and calls.is_file() and any(
                json.loads(line)["args"][:2] == ["worktree", "create"] for line in calls.read_text().splitlines()):
            events[0]["at"] -= 1
        late_answer = os.environ.get("FAKE_DELEGATION_LATE_ANSWER")
        if number == 12 and late_answer and calls.is_file() and any(
                json.loads(line)["args"][:2] == late_answer.split() for line in calls.read_text().splitlines()):
            events.append({"id": "e14499", "kind": "commented", "actor": {"kind": "owner"},
                           "data": {"text": "Hold this run."}, "at": 2000000})
    if mode == "edited":
        events = [dict(entry, data=dict(entry["data"], text="Edited owner comment")) for entry in events]
    if os.environ.get("FAKE_STANDING_OWNER_ITEM", str(number)) != str(number):
        events = [entry for entry in events if entry["id"] not in ("e3641", "e16159")]
    result = {"item": {"number": number + (mode == "wrong-item")}, "events": [] if mode == "missing" else events}
    if fixture := os.environ.get("FAKE_DELIVERY_ITEM"):
        status = json.loads(fixture).get(str(number), "in_progress")
        calls = Path(os.environ["CALLS"])
        late = os.environ.get("FAKE_DELIVERY_AFTER_CREATE")
        if late and calls.is_file() and any(
                json.loads(line)["args"][:2] == ["worktree", "create"] for line in calls.read_text().splitlines()):
            status = json.loads(late).get(str(number), status)
        if status == "unreadable":
            print("not JSON")
            sys.exit(0)
        if status is not None:
            result["item"]["status"] = status
    if paged and number == 12 and len(events) > 1:
        if "--after" in args:
            assert args[7] == events[0]["id"]
            result["events"] = events[1:] if paged in ("valid", "wrong-cursor") else []
        else:
            result.update(events=events[:1], nextCursor=events[-1 if paged == "wrong-cursor" else 0]["id"])
    print(json.dumps({"ok": True, "result": result}))
    sys.exit(0)
verb = args[1]
if verb not in {"worker-start", "worker-show", "worker-stop", "worker-list", "dispatch-show", "show", "send", "create",
                "list", "wait", "close"}:
    sys.exit(9)
with open(os.environ["CALLS"], "a") as handle:
    print(json.dumps(dict(args=args, spec=sys.stdin.read() if "--spec-file" in args else None)), file=handle)
assert "--environment" in args and args[args.index("--environment") + 1] == "local" if verb != "send" else True
if verb == "worker-start" and os.environ.get("FAKE_CHECK_SCRATCH"):
    spec = json.loads(Path(os.environ["CALLS"]).read_text().splitlines()[-1])["spec"]
    scratch, = [Path(path) for path in spec.split("`") if path.endswith("/scratch") and path.startswith("/")]
    assert scratch.is_dir() and scratch.stat().st_mode & 0o777 == 0o700
if args[0] == "terminal":
    import shlex
    opt = lambda flag: args[args.index(flag) + 1]
    wt = os.environ["FAKE_NEW_WORKTREE"]
    handle = "term_fixture"
    terminal = {"handle": handle, "processId": 424242, "worktreeId": wt, "worktreePath": wt.partition("::")[2],
                "incarnationId": "fixture-incarnation", "executionHostId": "local",
                "connected": True, "orphaned": False, "agentIdentity": "omp"}
    mode = os.environ.get("FAKE_EXACT_TERMINAL")
    if verb == "list":
        result = {"terminals": [{"handle": "term_unrelated"}] if mode == "busy" else [], "truncated": False}
    elif verb == "create":
        assert opt("--worktree") == "id:" + wt
        command = shlex.split(opt("--command"))
        conf = Path(command[command.index("--config") + 1])
        assert conf.is_file() and conf.stat().st_mode & 0o777 == 0o400
        result = {"terminal": terminal}
    else:
        assert opt("--terminal") == handle
        if verb == "wait":
            result = {"wait": {"handle": handle, "satisfied": True, "status": "running"}}
        elif verb == "show":
            if mode == "wrong-incarnation":
                terminal["incarnationId"] = "another-terminal"
            if mode == "no-omp":
                terminal["agentIdentity"] = None
            result = {"terminal": terminal}
        elif verb == "close":
            assert (mode == "no-omp" or os.environ.get("FAKE_DELEGATION_LATE_ANSWER") == "terminal create"
                    or os.environ.get("FIXTURE_TERMINAL_FAULT"))
            result = {"close": {"handle": handle}}
    print(json.dumps({"ok": True, "result": result}))
    sys.exit(0)
if verb == "create":
    assert args[0] == "worktree" and "--agent" not in args
    if os.environ.get("FAKE_REMOVE_DELIVERY_GRANT"):
        profile = Path(os.environ["POLICY_DIR"]) / "profiles/personal.json"
        value = json.loads(profile.read_text())
        value.pop("standing_delivery_approval")
        profile.write_text(json.dumps(value))
    if os.environ.get("FAKE_KILL_DURING_CREATE"):
        import signal
        os.kill(os.getppid(), signal.SIGTERM)
        sys.exit(0)
    wt = os.environ["FAKE_NEW_WORKTREE"]
    print(json.dumps({"ok": True, "result": {"worktree": {"id": wt, "repoId": "fixture", "hostId": "local",
                                                           "path": wt.split("::", 1)[1]}}}))
    sys.exit(0)
if verb == "list":
    assert args[0] == "agent"
    agents = [{"agent": "claude"}] if os.environ.get("FAKE_OPEN_CLAUDE") else []
    print(json.dumps({"ok": True, "result": {"agents": agents, "truncated": False}}))
    sys.exit(0)
if verb == "worker-list":
    page = "next" if "--cursor" in args else "first"
    result = json.loads(os.environ.get("FAKE_WORKER_LIST", "{}")).get(page,
        {"scope": {"source": "all"}, "workers": [], "page": {"hasMore": False, "nextCursor": None}})
    print(json.dumps({"ok": True, "result": result}))
    sys.exit(0)
if verb == "worker-start" and os.environ.get("FAKE_START_GARBLED"):
    sys.stdout.buffer.write(bytes([255]))
    sys.exit(0)
if verb == "worker-start":
    opt = lambda flag: args[args.index(flag) + 1]
    assert not ("--task" in args and "--spec-file" in args)
    assert not ("--repo" in args and opt("--worktree") not in ("new-child", "new-top-level"))
    if "--terminal" in args:
        assert opt("--terminal") == "term_fixture"
        assert all(flag not in args for flag in ("--agent", "--model", "--effort", "--worktree"))
        if "--retry-of" in args:
            assert "--spec-file" not in args and "--item" not in args
            assert (opt("--task"), opt("--run")) == ("task_orca", "run_test")
            print(json.dumps({"ok": True, "result": {"dispatchId": "ctx_native", "taskId": "task_orca",
                                                    "runId": "run_test", "state": "ready"}}))
            sys.exit(0)
        if opt("--item") == "297":
            assert list((Path(os.environ["HOME"]) / ".conductor/route-decisions").glob("*.used"))
            print(json.dumps({"ok": True, "result": {"dispatchId": "ctx_exact", "taskId": "task_exact",
                                                    "runId": "run_test", "state": "ready"}}))
            sys.exit(0)
        assert opt("--item") == "12" and os.environ.get("FIXTURE_PLAN_OMP")
        if decision := os.environ.get("FIXTURE_REVIEW_DECISION"):
            assert (Path(os.environ["HOME"]) / ".conductor/route-decisions" / f"{decision}.used").is_file()
        if os.environ.get("FAKE_START_TIMEOUT"):
            print(json.dumps({"ok": False, "error": {"code": "agent_readiness_timeout"}}))
            sys.exit(1)
        state = os.environ.get("FAKE_START_STATE", "ready")
        receipt = {"dispatchId": "ctx_plan", "taskId": "task_plan", "runId": "run_test", "state": state}
        if "FAKE_START_MODEL" in os.environ:
            receipt["launch"] = {"effective": {"agent": "omp", "model": os.environ["FAKE_START_MODEL"]}}
        if "FAKE_START_LAUNCH" in os.environ:
            receipt["launch"] = json.loads(os.environ["FAKE_START_LAUNCH"])
        receipt.update(json.loads(os.environ.get("FAKE_START_IDS", "{}")))
        print(json.dumps({"ok": json.loads(os.environ.get("FAKE_START_OK", "true")), "result": receipt}))
        sys.exit(0 if state == "ready" else 1)
    if os.environ.get("FAKE_NO_START_RECEIPT"):
        sys.exit(1)
    if "--retry-of" in args and os.environ.get("FAKE_RETRY_RACE"):
        print(json.dumps({"ok": False, "error": {"code": "task_not_startable", "effectsApplied": False}}))
        sys.exit(1)
    if os.environ.get("FAKE_START_TIMEOUT"):
        print(json.dumps({"ok": False, "error": {"code": "agent_readiness_timeout"}}))
        sys.exit(1)
    if opt("--agent") == "claude" and os.environ.get("GUARD_AT_START"):
        worktree = Path(os.environ["FAKE_NEW_WORKTREE"].split("::", 1)[1])
        settings_path = worktree / ".claude/settings.json"
        settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
        env = settings.get("env", {})
        scope = Path(env["CONDUCTOR_SCOPE_FILE"]) if "CONDUCTOR_SCOPE_FILE" in env else None
        snapshot = {"settings": settings, "scope": json.loads(scope.read_text()) if scope else None,
                    "scope_mode": scope.stat().st_mode & 0o777 if scope else None}
        Path(os.environ["GUARD_AT_START"]).write_text(json.dumps(snapshot))
        if flag := os.environ.get("FAKE_FLAG_AT_START"):
            with (Path(os.environ["HOME"]) / ".conductor/hook-flags.jsonl").open("a") as handle:
                print(json.dumps(dict(schema_version=1, task=env["CONDUCTOR_TASK_ID"],
                                      dispatch=env["CONDUCTOR_DISPATCH_ID"], flag=flag)), file=handle)
    d = "ctx_new" if "--retry-of" in args else "ctx_old"
    state = os.environ.get("FAKE_START_STATE", "ready") if d == "ctx_old" else "ready"
    effective = {"agent": opt("--agent"), "model": os.environ.get("FAKE_START_MODEL", opt("--model"))}
    receipt = {"dispatchId": d, "taskId": "task_orca", "runId": "run_test", "state": state,
        "launch": json.loads(os.environ.get("FAKE_START_LAUNCH", json.dumps({"effective": effective})))}
    worktree = opt("--worktree")
    action = {"new-child": "created_child", "new-top-level": "created_top_level"}.get(worktree)
    if action and os.environ.get("FAKE_NEW_WORKTREE"):
        receipt["effects"] = [{"kind": "worktree", "action": action, "id": os.environ["FAKE_NEW_WORKTREE"]}]
    if state == "outcome_unknown":
        receipt.update(stage="turn_start_unobserved", turnStart="unobserved")
    receipt.update(json.loads(os.environ.get("FAKE_START_IDS", "{}")))
    print(json.dumps({"ok": json.loads(os.environ.get("FAKE_START_OK", "true")), "result": receipt}))
    sys.exit(0 if state == "ready" else 1)
elif verb == "worker-show":
    if "FAKE_RELEASE_SHOW" in os.environ:
        print(json.dumps({"ok": True, "result": json.loads(os.environ["FAKE_RELEASE_SHOW"])}))
        sys.exit(0)
    if "FAKE_RECOVERY_SHOWS" in os.environ:
        shown = json.loads(os.environ["FAKE_RECOVERY_SHOWS"]).get(args[args.index("--dispatch") + 1])
        print(json.dumps({"ok": shown is not None, "result": shown}))
        sys.exit(0 if shown is not None else 1)
    stopped = Path(os.environ["STOPPED"]).exists()
    receipt = {"dispatch": {"id": "ctx_old", "taskId": "task_orca", "runId": "run_test",
        "capabilityRevokedAt": "stopped-at" if stopped else None, "hostScope": {"kind": "local"}},
        "worker": {"worktreeId": os.environ["FAKE_NEW_WORKTREE"]},
        "projection": {"liveness": {"verdict": "exited" if stopped else "live", "source": "execution_host"}}}
    print(json.dumps({"ok": True, "result": receipt}))
elif verb == "dispatch-show":
    if "FAKE_RECOVERY_DISPATCHES" in os.environ:
        task_id = args[args.index("--task") + 1]
        dispatches = json.loads(os.environ["FAKE_RECOVERY_DISPATCHES"])
        print(json.dumps({"ok": True, "result": {"dispatch": dispatches.get(task_id)}}))
        sys.exit(0)
    latest = "ctx_newer" if Path(os.environ["STOPPED"]).exists() and os.environ.get("FAKE_LATEST_AFTER_STOP") else os.environ.get("FAKE_LATEST", "ctx_old")
    print(json.dumps({"ok": True, "result": {"dispatch": {"id": latest}}}))
elif verb == "show":
    selector = args[args.index("--worktree") + 1]
    if selector.startswith("name:conductor-") and os.environ.get("FAKE_CREATE_MISSING"):
        print(json.dumps({"ok": False, "error": {"code": "selector_not_found", "data": {"selector": selector}}}))
        sys.exit(1)
    wt = os.environ["FAKE_NEW_WORKTREE"] if selector != "name:wrong" else "fixture::/wrong"
    repo, path = wt.split("::", 1)
    print(json.dumps({"ok": True, "result": {"worktree": {"id": wt, "head": "a" * 40, "repoId": repo,
        "path": path, "hostId": os.environ.get("FAKE_WORKTREE_HOST", "local")}}}))
elif verb == "worker-stop":
    if scratch := os.environ.get("FAKE_PRIVATE_AT_STOP"):
        scratch = Path(scratch)
        assert scratch.stat().st_mode & 0o777 == 0o700
        assert scratch.parent.stat().st_mode & 0o777 == 0o700
    if os.environ.get("FAKE_STOP") == "fail":
        print(json.dumps({"ok": False, "error": {"code": "stop_unknown"}}))
        sys.exit(1)
    if os.environ.get("FAKE_STOP") != "unproven":
        Path(os.environ["STOPPED"]).touch()
    if os.environ.get("FAKE_FINAL_CHECKPOINT"):
        Path(os.environ["CHECKPOINT"]).write_text(os.environ["FAKE_FINAL_CHECKPOINT"])
    receipt = json.loads(os.environ["FAKE_RELEASE_STOP"]) if "FAKE_RELEASE_STOP" in os.environ else {
        "dispatchId": "ctx_old", "state": "stopped", "processAction": "closed_agent_terminal"}
    if os.environ.get("FAKE_STOP") == "helper_live":
        receipt["helpers"] = [{"dispatchId": "ctx_helper", "state": "outcome_unknown"}]
    stop_runtime = os.environ.get("FAKE_STOP_RUNTIME", "fixture-runtime")
    print(json.dumps({"ok": True, "result": receipt, "_meta": {"runtimeId": stop_runtime}}))
elif verb == "send":
    sys.exit(1)  # model an undelivered notice without contacting Orca
'''


class WorkerStartEffortTest(unittest.TestCase):
    def test_codex_agent_receives_selected_effort(self):
        # Current Codex routes launch via OMP; exercise the Codex agent at the command boundary.
        with patch.object(dispatch, "_harness", return_value=("codex", "gpt-6.2-sol")):
            self.assert_start_effort("openai-codex/gpt-6.2-sol:xhigh", "xhigh")

    def test_selector_without_effort_receives_default(self):
        self.assert_start_effort("anthropic/claude-sonnet-5-6", "high")

    def assert_start_effort(self, selector, expected):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(dispatch, "_run", side_effect=AssertionError("dry run")):
            dispatch._start(lambda agent, model: ("--agent", agent, "--model", model),
                            {"role": "implement", "checkpoint_id": str(uuid.uuid4())}, selector, dry_run=True)
        command = shlex.split(output.getvalue().splitlines()[-1])
        self.assertEqual(command[1:3], ["orchestration", "worker-start"])
        self.assertEqual(command.count("--effort"), 1)
        self.assertEqual(command[command.index("--effort") + 1], expected)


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
        for provider in ("openai-codex", "devin", "anthropic"):
            if "plan" not in providers["providers"][provider]["allowed_roles"]:
                providers["providers"][provider]["allowed_roles"].append("plan")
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
                        PI_CODING_AGENT_DIR=str(self.root / "omp-agent"), OMP_PROFILE="",
                        ORCA=str(self.script("orca", ORCA)), CALLS=str(self.root / "calls"),
                        OWNER_CALLS=str(self.root / "owner-calls"),
                        OMP=str(self.script("omp", 'import os; from pathlib import Path; print(Path(os.environ["USAGE"]).read_text())')),
                        CONDUCTOR=str(self.script("judge", JUDGE)), USAGE=str(self.root / "usage.json"),
                        ORCA_LEDGER=str(self.root / "ledger.jsonl"), QUOTA_STATE=str(self.root / "quota.json"),
                        ROUTE_LOG=str(self.root / ".conductor/route-decisions.jsonl"), JEV_LOG=str(self.root / "judge.jsonl"),
                        CONDUCTOR_OTEL_LOG=str(self.root / "otel.log"), STOPPED=str(self.root / "stopped"),
                        CHECKPOINT=str(self.checkpoint),
                        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://invalid.test/")
        self.env.pop("CONDUCTOR_REQUIRE_OUTCOME_FROM", None)
        self.guard_worktree()
        self.write_json(self.task, {"id": "T-quota", "role": "implement", "tier": "S"})
        self.write_json(self.env["USAGE"], self.native_usage())

    def script(self, name, source):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        path.chmod(0o700)
        return path

    def write_json(self, path, value):
        if path == self.task and "scope" not in value:
            value = dict(value, scope=["src/fixture.py"])
        if "reports" in value and path == self.env["USAGE"]:
            make_db(Path(self.env["PI_CODING_AGENT_DIR"]), raw=value)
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
                self.assertIn(env["CONDUCTOR_SCRATCH_DIR"], self.records("CALLS")[-1]["spec"])

    def test_omp_launch_previews_then_creates_private_scratch_before_start(self):
        self.gpt_task()
        self.gpt_usage(codex=.9)
        self.env["FAKE_CHECK_SCRATCH"] = "1"
        root = self.root.resolve() / ".conductor/claude-dispatch"
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertRegex(preview.stdout, rf"mkdir {re.escape(str(root))}/[0-9a-f-]+/scratch \(0700\)")
        self.assertFalse(root.exists())
        self.assertFalse(self.starts())
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertNotIn("hook_context_id", row)
        scratch = root / row["checkpoint_id"] / "scratch"
        self.assertEqual(stat.S_IMODE(scratch.stat().st_mode), 0o700)
        spec = self.records("CALLS")[-1]["spec"]
        for text in (str(scratch), "7 ngày", "commit", "đính kèm", "~/.conductor/checkpoints", "~/.conductor/scratch"):
            self.assertIn(text, spec)
        self.assertTrue(spec.rstrip().endswith("NanoBrain không trả lời"))

    def test_unowned_storage_warns_once_and_does_not_block(self):
        self.gpt_task()
        self.gpt_usage(codex=.9)
        source = self.root / ".conductor/scratch/input/existing file.txt"
        source.parent.mkdir(parents=True)
        source.touch()
        allowed = f"Read `{source}` and ~/.conductor/checkpoints/{uuid.uuid4()}.md."
        self.spec.write_text(allowed)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("unowned_storage", result.stderr)
        self.assertNotIn("unowned_storage", self.records("ORCA_LEDGER")[-1])
        self.spec.write_text(allowed + "\nClone into $HOME/.conductor/scratch/output/ then build "
                             "`${HOME}/.conductor/checkpoints/nested/build result`.")
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sum("unowned_storage" in line for line in result.stderr.splitlines()), 1)
        self.assertIs(self.records("ORCA_LEDGER")[-1]["unowned_storage"], True)

    def test_unowned_storage_allows_existing_input_and_trailing_punctuation(self):
        with patch.object(dispatch.common, "HOME", str(self.root)):
            base = self.root / ".conductor/scratch/job"
            inputs = base / "input"
            inputs.mkdir(parents=True)
            (base / "report.md").touch()
            (inputs / "spec with spaces.md").touch()
            for text in ("~/.conductor/scratch/job/input", "${HOME}/.conductor/scratch/job/input/",
                         "$HOME/.conductor/scratch/job/input/not-yet-listed/subdir",
                         "“~/.conductor/scratch/job/report.md”",
                         "~/.conductor/scratch/job/report.md…", "**~/.conductor/scratch/job/report.md**",
                         "'~/.conductor/scratch/job/input/spec with spaces.md'"):
                with self.subTest(text=text):
                    self.assertFalse(dispatch._unowned_storage(text))
            for text in ("~/.conductor/scratch/other/input", "~/.conductor/scratch/job/new.md…"):
                with self.subTest(text=text):
                    self.assertTrue(dispatch._unowned_storage(text))
        nested_home = self.root / "input" / "home"
        nested_home.mkdir(parents=True)
        with patch.object(dispatch.common, "HOME", str(nested_home)):
            self.assertTrue(dispatch._unowned_storage("~/.conductor/scratch/other/input"))

    def test_independent_roles_never_request_or_receive_recall(self):
        policy = json.loads(self.providers.read_text())
        policy["roles"]["security"] = "check security"
        policy["providers"]["anthropic"]["allowed_roles"].append("security")
        self.write_json(self.providers, policy)
        calls = []

        class NanoBrainFixture(BaseHTTPRequestHandler):
            def do_POST(handler):
                calls.append(handler.path)
                handler.send_response(200)
                handler.end_headers()
                handler.wfile.write(b'{"results":[],"total":0,"query_ms":1}')
            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), NanoBrainFixture) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.env["FIXTURE_RECALL_PORT"] = str(server.server_port)
            try:
                for role in RULES["independent_roles"]:
                    with self.subTest(role=role):
                        self.write_json(self.task, {"id": f"T-{role}", "role": role, "tier": "S", "writer_model": SOL})
                        result = self.launch()
                        self.assertEqual(result.returncode, 0, result.stderr)
                        spec = self.records("CALLS")[-1]["spec"]
                        self.assertNotRegex(spec, "NanoBrain|không có kết quả cũ")
                self.assertEqual(calls, [])
            finally:
                server.shutdown()
                thread.join()

    def test_recall_is_appended_after_route_hash_and_not_repeated_on_handoff(self):
        self.gpt_task()
        self.gpt_usage(codex=.9)
        self.escalate()
        receipt = self.approved(selector=SOL)
        original = self.spec.read_bytes()
        source = f"session://conductor/{uuid.uuid4()}"
        calls = []
        timestamp = "2026-12-13T11:25:51.503018+07:00"
        payload = {"results": [{"source_path": source, "created_at": timestamp, "updated_at": timestamp,
                               "tags": ["item:12", "company:personal", "conductor_run"]}],
                   "total": 1, "query_ms": 3}

        class NanoBrainFixture(BaseHTTPRequestHandler):
            def do_POST(handler):
                body = json.loads(handler.rfile.read(int(handler.headers["Content-Length"])))
                calls.append((handler.path, body))
                response = payload if handler.path.endswith("/search") else {
                    "source_path": source, "tags": payload["results"][0]["tags"], "content": "Việc 12\nĐã chạy test."}
                handler.send_response(200)
                handler.end_headers()
                handler.wfile.write(json.dumps(response).encode())
            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), NanoBrainFixture) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.env["FIXTURE_RECALL_PORT"] = str(server.server_port)
            try:
                preview = self.launch("--decision", receipt, "--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stderr)
                self.assertEqual(calls, [])
                result = self.launch("--decision", receipt)
                self.assertEqual(result.returncode, 0, result.stderr)
                spec = self.records("CALLS")[-1]["spec"]
                self.assertIn("Kết quả trước của việc này (NanoBrain)", spec)
                self.assertTrue(spec.rstrip().endswith("Đã chạy test."))
                self.assertEqual(self.spec.read_bytes(), original)
                self.assertEqual(json.loads(self.decision_file(receipt).read_bytes())["spec_sha256"],
                                 sha256(original).hexdigest())
                self.gpt_usage(codex=0, devin=.8)
                retry = self.retry()
                self.assertEqual(retry.returncode, 0, retry.stderr)
                self.assertIsNone(self.records("CALLS")[-1]["spec"])
                self.assertEqual([path for path, _ in calls], ["/api/v1/search", "/api/v1/get"])
                _, search = calls[0]
                self.assertEqual((search["query"], search["tags"], search["group_by"]), ("12", ["item:12"], "document"))
                self.assertEqual(calls[1][1]["path"], source)
            finally:
                server.shutdown()
                thread.join()

    def outcome_predecessor(self, **overrides):
        self.env["CONDUCTOR_REQUIRE_OUTCOME_FROM"] = "2026-12-21T00:00:00Z"
        row = dict(ts="2026-12-22T00:00:00Z", company="personal", item=12, dispatch="ctx_prev",
                   dispatch_event="dispatch", role="implement", lineage="same", task="task_prev",
                   model_requested=SOL, model_launched=SOL, model_actual="unknown", provider="openai-codex",
                   attempt=1, outcome="pending")
        row.update(overrides)
        Path(self.env["ORCA_LEDGER"]).write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.env["FAKE_RECOVERY_SHOWS"] = json.dumps({"ctx_prev": {"dispatch": {
            "id": "ctx_prev", "taskId": "task_prev", "status": "completed", "completedAt": "2026-12-22T01:00:00Z"},
            "worker": {"state": "succeeded"}}})
        self.write_json(self.task, {"id": "new", "lineage": "same", "role": "implement", "tier": "S"})
        return row

    def test_new_implement_and_fix_require_result_for_ended_same_lineage(self):
        for repair in (0, 1):
            with self.subTest(repair=repair):
                self.outcome_predecessor()
                self.write_json(self.task, {"id": "new", "lineage": "same", "role": "implement",
                                            "tier": "S", "send_backs": repair})
                blocked = self.launch()
                self.assertEqual(blocked.returncode, 2, blocked.stdout + blocked.stderr)
                self.assertIn("ledger-append result --profile personal --dispatch ctx_prev", blocked.stderr)
                self.assertIn("--outcome", blocked.stderr)
                self.assertIn("--evidence", blocked.stderr)
                self.assertNotIn("worker-start", blocked.stdout)
                self.assertEqual(len(self.records("ORCA_LEDGER")), 1)
                self.assertFalse(Path(self.env["ROUTE_LOG"]).exists())

    def test_observer_exit_status_does_not_open_outcome_gate(self):
        row = self.outcome_predecessor()
        path = Path(self.env["ORCA_LEDGER"])
        with path.open("a") as handle:
            print(json.dumps(dict(row, dispatch_event=None, harness="omp", event_type="run",
                                  exit=1, run_status="failed", outcome="failed")), file=handle)
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("has no final outcome", result.stderr)

    def test_human_outcome_on_harness_row_satisfies_the_gate(self):
        row = self.outcome_predecessor()
        with Path(self.env["ORCA_LEDGER"]).open("a") as handle:
            print(json.dumps(dict(row, dispatch_event=None, harness="omp",
                                  review="accepted", outcome="accepted")), file=handle)
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("worker-start", result.stdout)

    def test_append_only_result_replacement_satisfies_the_gate(self):
        self.outcome_predecessor()
        command = [sys.executable, "-I", "-B", str(ROOT / "bin/ledger-append"), "result", "--profile",
                   "personal", "--dispatch", "ctx_prev"]
        for args in (("--outcome", "accepted", "--evidence", "owner:first"),
                     ("--replace", "2", "--outcome", "send_back", "--evidence", "review:recheck")):
            result = subprocess.run([*command, *args], env=self.env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
        before = len(self.records("CALLS"))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("worker-start", result.stdout)
        self.assertNotIn("worker-show", [c["args"][1] for c in self.records("CALLS")[before:]])

    def test_bad_ledger_rows_do_not_block_unrelated_implement(self):
        row = self.outcome_predecessor(lineage="elsewhere")
        path = Path(self.env["ORCA_LEDGER"])
        with path.open("ab") as handle:
            handle.write(b'{"broken":"\xff"}\n{broken\n')
            for bad in (dict(company="personal", dispatch=["a"], outcome="accepted"),
                        dict(row, dispatch="short", role=None),
                        dict(row, dispatch="overflow", lineage="same", ts="0001-01-01T00:00:00+05:00")):
                handle.write((json.dumps(bad) + "\n").encode())
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(json.loads(path.read_bytes().splitlines()[-1])["dispatch"], "ctx_old")
        self.assertIn("warning: skipped 5 malformed or incomplete ledger rows", result.stderr)

    def test_gate_warns_when_using_task_id_or_no_lineage(self):
        self.outcome_predecessor(lineage="old-id")
        for task, code in (({"id": "old-id"}, 2), ({"id": "new-id"}, 0), ({}, 0)):
            with self.subTest(task=task):
                self.write_json(self.task, dict(task, role="implement", tier="S"))
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn("warning: task has no explicit lineage", result.stderr)

    def test_gate_warns_when_cutoff_is_in_the_future(self):
        self.outcome_predecessor()
        self.env["CONDUCTOR_REQUIRE_OUTCOME_FROM"] = "9999-01-01"
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("warning: CONDUCTOR_REQUIRE_OUTCOME_FROM is in the future", result.stderr)
        self.assertIn("worker-start", result.stdout)

    def test_profile_outcome_cutoff_is_local_and_env_presence_wins(self):
        prior = self.outcome_predecessor()
        self.env.pop("CONDUCTOR_REQUIRE_OUTCOME_FROM")
        profile = json.loads(self.profile.read_text())
        self.write_json(self.profile.with_name("other.json"), dict(profile, company="other"))
        self.write_json(self.profile, dict(profile, require_outcome_from="2026-12-21T00:00:00Z"))
        with Path(self.env["ORCA_LEDGER"]).open("a") as handle:
            print(json.dumps(dict(prior, company="other")), file=handle)
        for name, override, code in (("personal", None, 2), ("other", None, 0),
                                     ("personal", "", 0), ("personal", "2026-12-23", 0),
                                     ("other", "2026-12-21", 2)):
            with self.subTest(profile=name, override=override):
                if override is None:
                    self.env.pop("CONDUCTOR_REQUIRE_OUTCOME_FROM", None)
                else:
                    self.env["CONDUCTOR_REQUIRE_OUTCOME_FROM"] = override
                result = self.launch("--profile", name, "--dry-run")
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                if code:
                    self.assertIn("has no final outcome", result.stderr)
                else:
                    self.assertIn("worker-start", result.stdout)

    def test_profile_outcome_cutoff_reports_invalid_effective_values(self):
        self.outcome_predecessor(lineage="unrelated")
        self.env.pop("CONDUCTOR_REQUIRE_OUTCOME_FROM")
        profile = json.loads(self.profile.read_text())
        for bad in ("2026-02-30T00:00:00Z", "", None, 42):
            with self.subTest(cutoff=bad):
                self.write_json(self.profile, dict(profile, require_outcome_from=bad))
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("profiles/personal.json: require_outcome_from must be an ISO-8601", result.stderr)
        self.env["CONDUCTOR_REQUIRE_OUTCOME_FROM"] = ""
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.env["CONDUCTOR_REQUIRE_OUTCOME_FROM"] = "bad-env"
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("CONDUCTOR_REQUIRE_OUTCOME_FROM must be an ISO-8601", result.stderr)

    def test_gate_exempts_other_lineage_company_item_pre_cutoff_final_and_review(self):
        for prior, role in (
            ({"lineage": "elsewhere"}, "implement"), ({"company": "other"}, "implement"),
            ({"item": 13}, "implement"), ({"ts": "2026-12-20T23:59:59Z"}, "implement"),
            ({"outcome": "send_back"}, "implement"), ({}, "review"),
        ):
            with self.subTest(prior=prior, role=role):
                row = self.outcome_predecessor()
                if prior.get("outcome"):
                    with Path(self.env["ORCA_LEDGER"]).open("a", encoding="utf-8") as handle:
                        print(json.dumps(dict(row, dispatch_event="core_repair_checkpoint", **prior)), file=handle)
                else:
                    self.outcome_predecessor(**prior)
                self.write_json(self.task, {"id": "new", "lineage": "same", "role": role,
                                            "tier": "S", "writer_model": SOL})
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("worker-start", result.stdout)
        self.assertNotIn("worker-show", [call["args"][1] for call in self.records("CALLS")])

    def test_gate_warns_but_allows_unavailable_status_and_allows_live_worker(self):
        self.outcome_predecessor()
        self.env["FAKE_RECOVERY_SHOWS"] = "{}"
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("warning", result.stderr)
        self.assertIn("ctx_prev", result.stderr)
        self.assertIn("worker-start", result.stdout)
        self.env["FAKE_RECOVERY_SHOWS"] = json.dumps({"ctx_prev": {"dispatch": {
            "id": "ctx_prev", "taskId": "task_prev", "status": "dispatched"}, "worker": {"state": "ready"}}})
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("warning", result.stderr)

    def test_gate_uses_last_implement_not_orphaned_quota_predecessor(self):
        row = self.outcome_predecessor()
        with Path(self.env["ORCA_LEDGER"]).open("a", encoding="utf-8") as handle:
            print(json.dumps(dict(row, ts="2026-12-22T01:00:00Z", dispatch_event="handoff",
                                  dispatch="ctx_resume", retry_of="ctx_prev", attempt=2)), file=handle)
        self.env["FAKE_RECOVERY_SHOWS"] = json.dumps({"ctx_resume": {"dispatch": {
            "id": "ctx_resume", "taskId": "task_prev", "status": "dispatched"}}})
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("warning", result.stderr)
        checks = [c["args"] for c in self.records("CALLS") if c["args"][1] == "worker-show"]
        self.assertEqual([c[c.index("--dispatch") + 1] for c in checks], ["ctx_resume"])

    def test_review_co_primary_preserves_other_family_and_records_reason(self):
        self.write_json(self.task, {"id": "T-share", "role": "review", "tier": "S", "writer_model": SOL})
        self.write_json(self.env["USAGE"], usage(anthropic=(.89, 0.1, 6 * DAY),
                                                 devin=(("one@example.test", 1, 6 * DAY),)))
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["selected"], row["reason"]), ("devin/claude-opus-5-6:high", "devin_share"))
        self.assertNotIn("independence_waived_quota", row)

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
        self.assertEqual(row["selected"], self.ASTRA_DEVIN)

    CODEX = ("hoainho.work@example.test", "hoangtam.le@example.test")

    @staticmethod
    def native_usage():
        # Native Claude has more daily headroom; keep measurable Devin fallback for 429 tests.
        return usage(devin=(("one@example.test", .32, 6 * DAY), ("two@example.test", .34, 6 * DAY)))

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

    def plan_task(self, tier="S", **extra):
        self.write_json(self.task, dict({"id": "T-plan", "role": "plan", "tier": tier}, **extra))
        self.env.update(OMP=str(self.script("omp", OMP)), FIXTURE_PLAN_OMP="1")

    def plan_usage(self, *, codex=0.8, devin=0.9, short=0.1, fetched=NOW, report_codex=True,
                   report_weekly=True, short_reset=True, devin_reset=DAY):
        raw = usage(codex=tuple((email, codex, 3 * DAY) for email in self.CODEX) if report_codex else (),
                    devin=(("one@example.test", devin, devin_reset),))
        for report in raw["reports"]:
            if report["provider"] != "openai-codex":
                continue
            if fetched is not None:
                report["fetchedAt"] = int(fetched * 1000)
            if not report_weekly:
                report["limits"].clear()
            if short is not None:
                window = {"id": "5h"}
                if short_reset:
                    window["resetsAt"] = int((NOW + HOUR) * 1000)
                report["limits"].append({"scope": {"windowId": "5h"}, "window": window,
                                         "amount": {"remainingFraction": 1 - short}})
        self.write_json(self.env["USAGE"], raw)

    def native_plan_usage(self, **change):
        """Devin sits under its weekly reserve, outside a sweep: only native Codex can serve the plan."""
        self.plan_usage(**dict({"devin": .14, "devin_reset": 4 * DAY}, **change))

    def test_scoped_plan_launches_native_astra63(self):
        for tier in ("S", "M"):
            with self.subTest(tier=tier):
                self.plan_task(tier)
                self.native_plan_usage()
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("gpt-6.3-astra", result.stdout)
                self.assertNotIn("gpt-6.2-astra", result.stdout)
                self.assertIn("reason=", result.stderr)
                self.assertEqual(self.starts(), [])
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["model_requested"], row["model_launched"]), (ASTRA63, ASTRA63))
        [create] = [c["args"] for c in self.records("CALLS") if c["args"][:2] == ["terminal", "create"]]
        argv = shlex.split(create[create.index("--command") + 1])
        self.assertEqual(argv[argv.index("--model") + 1], ASTRA63.rsplit(":", 1)[0])
        self.assertEqual(argv[argv.index("--thinking") + 1], "high")
        settings = json.loads(Path(argv[argv.index("--config") + 1]).read_bytes())
        self.assertIs(settings["retry"]["modelFallback"], False)

    def astra63_review_task(self, **extra):
        self.plan_task()
        self.write_json(self.task, dict({"id": "T-review-astra63", "role": "review", "tier": "S",
                                         "writer_model": FABLE}, **extra))
        audit = subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "model-route",
                                "--task", str(self.task), "--profile", "personal", "--item", "12"],
                               capture_output=True, text=True, env=self.env)
        self.assertIn(audit.returncode, (0, 4), audit.stderr)
        return "id:" + self.env["FAKE_NEW_WORKTREE"]

    def standing_review(self, **extra):
        self.allow_astra_roles()
        self.plan_task()
        self.plan_usage()
        self.env["FAKE_OWNER_TEXT"] = "Duyệt review Astra.\n"
        approval = {"item": 483, "event": "e3641",
                    "text_sha256": sha256(self.env["FAKE_OWNER_TEXT"].encode()).hexdigest()}
        self.env["FAKE_STANDING_OWNER_ITEM"] = str(approval["item"])
        self.set_standing_review(dict(approval, text_sha256=approval["text_sha256"].upper()))
        self.write_json(self.task, dict({"id": "standing", "role": "review", "tier": "S",
                                         "writer_model": FABLE, "high_risk": True}, **extra))
        return approval

    def set_standing_review(self, approval):
        profile = json.loads(self.profile.read_text())
        if approval is None:
            profile.pop("standing_review_approval", None)
        else:
            profile["standing_review_approval"] = approval
        self.write_json(self.profile, profile)

    def check_standing_start(self, approval):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--terminal", self.starts()[-1])
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual(row["model_launched"], ASTRA63)
        self.assertEqual((row["item"], row["standing_review_approval"]), (12, approval))
        self.assertIn("high_risk", row["risk_flags"])
        self.assertIn("high_risk", self.records("ROUTE_LOG")[-1]["risk_flags"])

    def assert_standing_refused(self, code=4, *args):
        result = self.launch(*args)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(self.starts(), [])
        self.assertFalse(any(call["args"][:2] == ["terminal", "create"] for call in self.records("CALLS")))
        return result

    def test_standing_review_from_task_on_another_item(self):
        approval = self.standing_review()
        self.check_standing_start(approval)
        self.assertEqual(self.records("OWNER_CALLS"), [approval["item"]])

    def test_standing_review_from_judge(self):
        approval = self.standing_review(high_risk=False)
        self.env.update(FAKE_HIGH_RISK="0.9", FAKE_CONFIDENCE="0.69")
        self.check_standing_start(approval)

    def test_standing_review_allows_table_deviation_note(self):
        approval = self.standing_review()
        self.env["FAKE_CHOICE"] = "claude-opus-5-6"
        self.check_standing_start(approval)
        self.assertIn("deviates_from_table", self.records("ROUTE_LOG")[-1]["escalation_reasons"])

    def test_standing_review_allows_sent_back_twice_note(self):
        self.check_standing_start(self.standing_review(send_backs=2))
        self.assertIn("sent_back_twice", self.records("ROUTE_LOG")[-1]["escalation_reasons"])

    def test_standing_review_from_history(self):
        approval = self.standing_review(high_risk=False)
        self.native_plan_usage()  # Keep the earlier write on native Sonnet.
        review = json.loads(self.task.read_text())
        self.write_json(self.task, {"id": "earlier-writer", "role": "implement", "tier": "S", "high_risk": True})
        self.assert_standing_refused()
        writer = self.launch("--decision", self.approved())
        self.assertEqual(writer.returncode, 0, writer.stdout + writer.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["item"], row["role"], row["model_launched"]), (12, "implement", SONNET))
        self.assertIn("high_risk", row["risk_flags"])
        self.write_json(self.task, dict(review, writer_model=row["model_launched"]))
        self.check_standing_start(approval)
        self.assertEqual(self.records("OWNER_CALLS")[-1], approval["item"])
        self.write_json(self.task, {"id": "next-writer", "role": "implement"})
        stopped = self.launch()
        self.assertEqual(stopped.returncode, 4, stopped.stdout + stopped.stderr)
        self.assertIn("high_risk", json.loads(stopped.stdout)["escalation_reasons"])
        self.assertEqual(len(self.starts()), 2)

    def test_standing_review_reuses_approval_and_keeps_write_gate(self):
        approval = self.standing_review()
        self.check_standing_start(approval)
        self.check_standing_start(approval)
        self.assertEqual(self.records("OWNER_CALLS"), [approval["item"]] * 2)
        self.assertEqual(len(self.starts()), 2)
        self.assertFalse((self.root / ".conductor" / "route-decisions").exists())
        self.write_json(self.task, {"id": "next-writer", "role": "implement"})
        result = self.launch()
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn("high_risk", json.loads(result.stdout)["escalation_reasons"])
        self.assertEqual(len(self.starts()), 2)

    def test_standing_review_dry_run_and_removal(self):
        approval = self.standing_review()
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn("standing_review_approval", preview.stdout + preview.stderr)
        self.assertIn(f"{approval['item']}/{approval['event']}", preview.stdout + preview.stderr)
        self.assertNotIn(approval["text_sha256"], preview.stdout + preview.stderr)
        self.assert_exact_no_start()
        self.assertFalse(Path(self.env["ROUTE_LOG"]).exists())
        self.set_standing_review(None)
        self.assert_standing_refused()

    def test_standing_review_requires_exact_role(self):
        self.standing_review()
        task = json.loads(self.task.read_text())
        for role in ("implement", "verify", "plan", "security"):
            with self.subTest(role=role):
                self.write_json(self.task, dict(task, role=role))
                result = self.assert_standing_refused(4, "--dry-run")
                self.assertEqual(json.loads(result.stdout)["escalation_reasons"], ["high_risk"])

    def test_standing_review_requires_known_non_gpt_writer(self):
        self.standing_review()
        task = json.loads(self.task.read_text())
        for writer, code in ((SOL, 4), ("claude-unknown-model", 4), ("unknown", 2), (None, 2),
                             ("gpt-6-2-sol/claude-opus-5-6", 4), ("claude-opus-5-6:gpt-6-2-sol", 4),
                             ("anthropic/claude-opus-5-6:high + openai-codex/gpt-6.2-sol:high", 4),
                             ("anthropic/claude-opus-5-6:high,openai-codex/gpt-6.2-sol:high", 4)):
            with self.subTest(writer=writer):
                candidate = dict(task, writer_model=writer)
                if writer is None:
                    del candidate["writer_model"]
                self.write_json(self.task, candidate)
                result = self.assert_standing_refused(code, "--dry-run")
                if code == 2:
                    self.assertIn("cross_family_impossible", json.loads(result.stdout)["refusal_reasons"])
        # Even when the table would choose Astra for a GPT writer, the approval cannot waive independence.
        rules = dict(RULES, independent_roles=["verify", "security"])
        self.env["ROUTING_RULES"] = str(self.root / "routing.json")
        self.write_json(self.env["ROUTING_RULES"], rules)
        self.write_json(self.task, dict(task, writer_model=SOL))
        result = self.assert_standing_refused(4, "--dry-run")
        self.assertEqual(json.loads(result.stdout)["selector"], ASTRA63)

    def test_standing_review_requires_native_astra_at_allowed_effort(self):
        self.standing_review()
        task = json.loads(self.task.read_text())
        self.write_json(self.task, dict(task, level="persistent"))
        result = self.assert_standing_refused(4, "--dry-run")
        self.assertEqual(json.loads(result.stdout)["selector"], ASTRA63.replace("high", "persistent"))
        self.write_json(self.task, task)
        rule_file = self.root / "routing.json"
        self.env["ROUTING_RULES"] = str(rule_file)
        rules = json.loads(json.dumps(RULES))
        model = rules["models"]["gpt-6.3-astra"]
        model["native"] = model["devin"]
        self.write_json(rule_file, rules)
        result = self.assert_standing_refused(4, "--dry-run")
        self.assertEqual(json.loads(result.stdout)["selector"], self.ASTRA_DEVIN)
        rules["roles"]["review"]["options"].pop("gpt-6.3-astra")
        self.write_json(rule_file, rules)
        self.write_json(self.task, dict(task, writer_model="MiniMax-M4"))
        result = self.assert_standing_refused(4, "--dry-run")
        self.assertEqual(json.loads(result.stdout)["selector"], "anthropic/claude-opus-5-6:high")

    def test_standing_review_cannot_approve_other_owner_flags(self):
        self.standing_review()
        task = json.loads(self.task.read_text())
        for flag in ("new_permission", "prod", "waive_review"):
            for high_risk in (False, True):
                with self.subTest(flag=flag, high_risk=high_risk):
                    self.write_json(self.task, dict(task, high_risk=high_risk, tags=[flag]))
                    result = self.assert_standing_refused(4, "--dry-run")
                    reasons = {flag, "high_risk"} if high_risk else {flag}
                    self.assertEqual(set(json.loads(result.stdout)["escalation_reasons"]), reasons)
        for high_risk in (False, True):
            with self.subTest(flag="repair_rounds_exhausted", high_risk=high_risk):
                self.write_json(self.task, dict(task, role="implement", send_backs=4, high_risk=high_risk))
                result = self.assert_standing_refused(4, "--dry-run")
                self.assertIn("repair_rounds_exhausted", json.loads(result.stdout)["escalation_reasons"])

    def test_standing_review_refuses_unrecognized_owner_reason(self):
        self.standing_review()
        self.env["FIXTURE_OTHER_OWNER_REASON"] = "future_owner_reason"
        result = self.assert_standing_refused()
        self.assertIn("future_owner_reason", json.loads(result.stdout)["escalation_reasons"])

    def test_standing_review_requires_valid_profile_key(self):
        self.standing_review()
        valid = json.loads(self.profile.read_text())["standing_review_approval"]
        for value in (None, [], {}, dict(valid, item="483"), dict(valid, item=483.0),
                      dict(valid, item=True), dict(valid, item=0), dict(valid, item=-1),
                      dict(valid, event="event_42"), dict(valid, event="e3641\n"),
                      dict(valid, text_sha256="x" * 64), dict(valid, text_sha256="0" * 63),
                      dict(valid, text_sha256=valid["text_sha256"] + "\n"), dict(valid, other="extra")):
            with self.subTest(approval=value):
                self.set_standing_review(value)
                self.assert_standing_refused(4, "--dry-run")
        self.assertEqual(self.records("OWNER_CALLS"), [])

    def test_standing_review_requires_event_on_configured_item(self):
        self.standing_review()
        approval = json.loads(self.profile.read_text())["standing_review_approval"]
        self.set_standing_review(dict(approval, item=13))
        self.assert_standing_refused()
        self.assertEqual(self.records("OWNER_CALLS"), [13])

    def test_standing_review_requires_live_owner_comment(self):
        approval = self.standing_review()
        for mode in ("missing", "bot", "status", "wrong-item", "edited", "cli-error"):
            with self.subTest(mode=mode):
                self.env["FAKE_ITEM_EVENT"] = mode
                self.assert_standing_refused()
        self.assertEqual(self.records("OWNER_CALLS"), [approval["item"]] * 6)
        self.env["ORCA"] = str(self.root / "orca-unavailable")
        self.assert_standing_refused()

    def test_standing_review_refuses_changed_event_after_preview(self):
        approval = self.standing_review()
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.env["FAKE_OWNER_TEXT"] = " " + self.env["FAKE_OWNER_TEXT"] + "\t"
        self.assert_standing_refused()
        self.assertEqual(self.records("OWNER_CALLS"), [approval["item"]] * 2)

    def test_standing_review_preserves_dispatch_refusals(self):
        self.standing_review()
        task = json.loads(self.task.read_text())
        self.write_json(self.task, dict(task, budget_exceeded=True))
        result = self.assert_standing_refused(2)
        self.assertIn("budget_exceeded", result.stderr)
        self.write_json(self.task, dict(task, context_tokens=1_000_001))
        result = self.assert_standing_refused(11)
        self.assertIn("needs_split", result.stderr)
        self.write_json(self.task, task)
        self.env["FAKE_CHOICE"] = "not-a-routable-choice"
        self.assertIn("invalid_choice", self.assert_standing_refused(2).stderr)
        self.env.pop("FAKE_CHOICE")
        self.env["FAKE_CONFIDENCE"] = "invalid"  # fake judge exits nonzero
        self.assertIn("jev_unavailable", self.assert_standing_refused(2).stderr)
        self.env.pop("FAKE_CONFIDENCE")
        self.assertIn("scope refused", self.assert_standing_refused(10, "--repo", "id:other").stderr)
        self.env["FAKE_WORKTREE_HOST"] = "remote"
        self.assertIn("scope refused", self.assert_standing_refused(
            10, "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"]).stderr)
        self.env.pop("FAKE_WORKTREE_HOST")
        profile = json.loads(self.profile.read_text())
        profile["providers_allowed"].remove("openai-codex")
        self.write_json(self.profile, profile)
        self.assertIn("does not allow openai-codex", self.assert_standing_refused(2).stderr)

    def test_standing_review_pins_quota_and_blocks_changed_selector(self):
        self.standing_review()
        self.plan_usage(codex=0, devin=1)
        self.assertIn("quota wait", self.assert_standing_refused(5).stderr)
        self.plan_usage()
        for target in (self.ASTRA_DEVIN, "anthropic/claude-opus-5-6:high", ASTRA63.replace("high", "low")):
            with self.subTest(target=target):
                self.env["FIXTURE_QUOTA_TARGET"] = target
                self.assert_standing_refused()
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_standing_review_cannot_handoff_to_a_fallback(self):
        self.check_standing_start(self.standing_review())
        result = self.run_bin("handoff", "--dispatch", "ctx_plan", "--task", "task_plan",
                              "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"], "--checkpoint",
                              str(self.checkpoint), "--rate-limited")
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("no alternate", result.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(any(call["args"][1] == "worker-stop" for call in self.records("CALLS")))

    def test_standing_review_refuses_missing_native_model(self):
        self.standing_review()
        (self.root / "FAKE_MISSING_ASTRA63").touch()
        result = self.assert_standing_refused(2)
        self.assertIn("model_missing", result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["dispatch_event"], "dispatch_refused")

    def test_standing_review_does_not_change_ordinary_receipt(self):
        self.standing_review()
        self.env["FAKE_ITEM_EVENT"] = "missing"
        self.assert_standing_refused()
        self.env.pop("FAKE_ITEM_EVENT")
        record = self.record_decision("--owner-ref", "e6532", selector=ASTRA63)
        self.assertEqual(record.returncode, 0, record.stderr)
        receipt = json.loads(record.stdout)["id"]
        result = self.launch("--decision", receipt)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["decision_id"], receipt)
        self.assertNotIn("standing_review_approval", row)
        self.assertTrue(self.decision_file(receipt).with_suffix(".used").exists())

    def standing_run(self, **task):
        """An owner comment on item 12 lets that item's runs in id:fixture start until a later time."""
        self.allow_astra_roles()
        self.plan_task()
        self.plan_usage()
        self.env["FAKE_OWNER_TEXT"] = "Yes, today only, invented data only"
        self.approval = {"item": 12, "event": "e3641", "repo": "id:fixture", "roles": ["plan", "implement", "review", "verify"],
                         "text_sha256": sha256(self.env["FAKE_OWNER_TEXT"].encode()).hexdigest(),
                         "until": "2999-12-31T23:59:00+07:00"}
        self.set_standing_run(self.approval)
        self.run_task = dict({"id": "part", "role": "implement", "tier": "S", "high_risk": True}, **task)
        self.write_json(self.task, self.run_task)

    def set_standing_run(self, approval):
        profile = json.loads(self.profile.read_text())
        profile.pop("standing_run_approval", None)
        if approval is not None:
            profile["standing_run_approval"] = approval
        self.write_json(self.profile, profile)

    def assert_run_approved(self, selector, **task):
        self.write_json(self.task, dict(self.run_task, **task))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"standing_run_approval=12/e3641 until {self.approval['until']}; {selector}", result.stderr)

    def assert_run_refused(self, code=4, *args, **task):
        self.write_json(self.task, dict(self.run_task, **task))
        return self.assert_standing_refused(code, *(args or ("--dry-run",)))

    def test_standing_run_starts_each_role_on_the_routed_model(self):
        self.standing_run()
        self.assert_run_approved(ASTRA63, role="plan")
        self.assert_run_approved(SONNET)
        self.assert_run_approved(SOL, tier="M", tags=["backend"])
        self.assert_run_approved("anthropic/claude-opus-5-6:high", role="review", writer_model=SOL)
        self.assert_run_approved(SONNET, role="verify", writer_model=SOL)
        self.assert_run_approved("anthropic/claude-opus-5-6:high", send_backs=2)
        for tag in ("auth", "authz", "security"):
            self.assert_run_approved(SONNET, high_risk=False, tags=[tag])
        self.assertFalse(Path(self.env["ROUTE_LOG"]).exists())

    def test_standing_run_real_starts_record_the_approval_and_keep_the_flag(self):
        self.standing_run(role="plan")
        for number in (1, 2):
            result = self.launch()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(self.starts()), number)
            row = self.records("ORCA_LEDGER")[-1]
            self.assertEqual(row["standing_run_approval"],
                             {key: self.approval[key] for key in ("item", "event", "text_sha256", "until")})
            self.assertEqual((row["model_launched"], row["route_lane"]), (ASTRA63, "plan-astra63"))
            self.assertIn("high_risk", row["risk_flags"])
        self.set_standing_run(None)
        self.write_json(self.task, dict(self.run_task, high_risk=False))
        self.assertEqual(self.launch().returncode, 4)                           # the item still carries the flag
        self.assertEqual(len(self.starts()), 2)

    def test_standing_run_reserves_its_comment_for_good(self):
        self.standing_run(role="plan")
        spent = ("--owner-ref", "e3641", "--selector", ASTRA63)
        self.write_json(self.task, dict(self.run_task, id="paid", role="review", writer_model=SOL,
                                         tags=["payments", "waive_review"]))
        self.assertEqual(self.launch().returncode, 4)
        result = self.record_decision(*spent)                                   # before the first start
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("standing_run_approval", result.stderr)
        self.write_json(self.task, self.run_task)
        self.assertEqual(self.launch().returncode, 0)
        self.write_json(self.task, dict(self.run_task, id="other", role="review", writer_model=SOL,
                                         tags=["prod", "waive_review"]))
        self.assertEqual(self.launch().returncode, 4)
        for approval in (dict(self.approval, until="2020-01-01T00:00:00+07:00"), None):
            with self.subTest(approval=approval):                               # expired, then removed
                self.set_standing_run(approval)
                result = self.record_decision(*spent)
                self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("already claimed", result.stderr)
        self.assertFalse(list((self.root / ".conductor/route-decisions").glob("*.json")))
        result = self.record_decision("--owner-ref", "event_42", "--selector", ASTRA63)
        self.assertEqual(result.returncode, 0, result.stderr)                   # another comment still works
        self.assertEqual(len(self.starts()), 1)

    def test_standing_run_and_a_receipt_never_share_a_comment(self):
        self.standing_run()
        self.set_standing_run(None)
        self.assertEqual(self.launch().returncode, 4)
        result = self.record_decision("--owner-ref", "e3641", "--selector", SONNET)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)["id"]
        self.set_standing_run(self.approval)
        self.assert_standing_refused(4)                                         # the comment is spent on the receipt
        result = self.assert_standing_refused(9, "--decision", receipt)
        self.assertIn("standing_run_approval", result.stderr)

    def test_standing_run_does_not_outlive_slow_checks(self):
        self.standing_run()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.set_standing_run(dict(self.approval, until=(now + timedelta(seconds=3)).isoformat()))
        self.env["FAKE_OWNER_DELAY"] = "4"
        self.assert_run_refused()
        self.env.pop("FAKE_OWNER_DELAY")
        self.set_standing_run(dict(self.approval, until=(now + timedelta(seconds=90)).isoformat()))
        self.assertEqual(self.launch("--dry-run").returncode, 0)
        result = self.assert_standing_refused(4)
        self.assertIn("the standing run approval ends at", result.stderr)
        self.assertEqual([row["dispatch_event"] for row in self.records("ORCA_LEDGER")], ["dispatch_refused"])

    def test_standing_run_reads_the_comment_again_before_the_start(self):
        for role in ("plan", "implement"):
            with self.subTest(role=role):
                self.standing_run(role=role)
                (self.root / "edit-owner-after").write_text("")                 # the first read passes, later ones are edited
                result = self.assert_standing_refused(4)
                self.assertIn("could not be confirmed again", result.stderr)

    def test_standing_run_closes_its_terminal_when_the_time_ends_before_worker_start(self):
        approval = {"item": 12, "event": "e3641", "text_sha256": "0" * 64, "until": "2999-12-31T23:59:00+07:00"}
        row = {"role": "implement", "item": 12, "checkpoint_id": str(uuid.uuid4()), "route_lane": "standing-run",
               "model_requested": SOL, "standing_run_approval": approval}
        terminal = {"handle": "term_a", "processId": 42, "worktreeId": "fixture::/w", "worktreePath": "/w",
                    "incarnationId": "i", "executionHostId": "local", "connected": True, "orphaned": False, "agentIdentity": "omp"}
        claim, calls = self.root / "repair-rounds" / "claim", []

        def show(group, verb, *args):
            calls.append(verb)
            return {"wait": {"handle": "term_a", "satisfied": True, "status": "running"}, "terminal": terminal}

        def run(cmd, spec=None, env=None):
            calls.append(cmd[2])
            return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "result": {"terminal": terminal}}), stderr="")

        # The time ends before the terminal is made; or while it comes up, so it is closed; or the claim cannot be bound.
        class Output(io.StringIO):
            def flush(self):
                clock[0] = min(clock)                                           # the trace itself uses up the time

        sync, closing = os.fsync, ["create", "wait", "show", "show", "close"]
        for left, clock, broken, expected in (([500, 0], [500], None, []), ([500], [500, 0], None, []),
                                              ([500, 500, 0], [500], None, closing), ([500] * 3, [500], 3, closing)):
            syncs = []

            def fsync(fd):
                syncs.append(fd)
                if len(syncs) == broken:
                    raise OSError(5, "fixture I/O error")
                sync(fd)

            message = "fixture I/O error" if broken else "ended during preparation"
            with self.subTest(left=left, clock=list(clock), broken=broken), contextlib.redirect_stdout(Output()), patch.object(
                    dispatch.os, "fsync", fsync), patch.multiple(
                    dispatch, _show=show, _run=run, _exact_running=lambda *a: True, _prepare_scratch=lambda *a, **k: None,
                    _claim_standing_run=lambda *a: None, _native_omp=lambda *a: (["omp"], {}),
                    _pinned_idle_worktree=lambda *a: contextlib.nullcontext()), patch.object(
                    dispatch.route_decision, "run_time_left", side_effect=lambda _: left.pop(0) if len(left) > 1 else min(left + clock[:1])):
                calls.clear()
                with self.assertRaisesRegex(dispatch.DispatchError, message):
                    dispatch._start(None, dict(row, repair_round=1, quota_task="part"), SOL, "brief",
                                    existing_worktree="fixture::/w", repair_path=claim)
                self.assertEqual(calls, expected)
                self.assertFalse(claim.exists())                                # the repair round is free again

    def test_standing_run_frees_the_repair_round_when_no_worker_got_the_brief(self):
        self.standing_run(tier="M", tags=["backend"], send_backs=1)
        rounds = self.root / ".conductor/repair-rounds"
        self.env["FAKE_EXACT_TERMINAL"] = "no-omp"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertEqual((self.starts(), list(rounds.iterdir())), ([], []))
        self.env.pop("FAKE_EXACT_TERMINAL")
        self.env["FAKE_START_TIMEOUT"] = "1"                                    # worker-start was called: unknown result
        self.assertEqual(self.launch().returncode, 7)
        self.assertEqual(len(list(rounds.iterdir())), 1)
        self.env.pop("FAKE_START_TIMEOUT")
        before = len(self.starts())
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("already claimed", result.stderr)
        self.assertEqual(len(self.starts()), before)

    def test_standing_run_records_one_outcome_for_an_accepted_start(self):
        self.standing_run()
        for state in ("starting", "outcome_unknown"):
            with self.subTest(state=state):
                self.env["FAKE_START_STATE"] = state
                result = self.launch()
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                attempt, started = self.records("ORCA_LEDGER")[-2:]
                self.assertEqual((attempt["dispatch_event"], started["dispatch"]), ("dispatch_attempt", "ctx_old"))
                self.assertEqual(attempt["checkpoint_id"], started["checkpoint_id"])
        self.assertFalse([row for row in self.records("ORCA_LEDGER") if row.get("dispatch_event") == "dispatch_refused"])

    def test_standing_run_keeps_the_dispatch_when_later_steps_fail(self):
        self.standing_run(send_backs=1)
        rounds, both = self.root / ".conductor/repair-rounds", ["dispatch_attempt", "dispatch"]
        for fault, events, printed, messages in (
                ("print", both, False, ["could not be printed"]),
                ("ledger", both[:1], True, ["ledger write failed: [Errno 28]"]),
                ("guard", both, True, ["cleanup failed: [Errno 5]"]),
                ("ledger+guard", both[:1], True, ["ledger write failed: [Errno 28]", "cleanup failed: [Errno 5]"])):
            for state in ("ready", "starting"):
                with self.subTest(fault=fault, state=state):
                    Path(self.env["ORCA_LEDGER"]).unlink(missing_ok=True)
                    for claim in rounds.glob("*"):
                        claim.unlink()
                    self.env.update(FIXTURE_START_FAULT=fault, FAKE_START_STATE=state)
                    result = self.launch()
                    self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                    self.assertEqual([row.get("dispatch_event") for row in self.records("ORCA_LEDGER")], events)
                    self.assertEqual('"dispatchId": "ctx_old"' in result.stdout, printed, result.stdout)
                    for message in messages:
                        self.assertIn(message, result.stderr)
                    self.assertEqual(len(list(rounds.iterdir())), 1)
                    before = len(self.starts())
                    self.env.pop("FIXTURE_START_FAULT")
                    result = self.launch()                                      # the round stays claimed
                    self.assertEqual((result.returncode, len(self.starts())), (7, before), result.stderr)
                    self.assertIn("already claimed", result.stderr)

    def test_standing_run_prints_a_receipt_it_cannot_read(self):
        self.standing_run()
        self.env["FAKE_START_STATE"] = "unknown_state"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("unknown_state", result.stdout)
        self.assertEqual([row["dispatch_event"] for row in self.records("ORCA_LEDGER")], ["dispatch_attempt", "dispatch_refused"])

    def test_standing_run_reports_another_launch_model(self):
        self.standing_run()
        self.env["FAKE_START_MODEL"] = "claude-other"
        self.assertEqual(self.launch().returncode, 7)
        self.assertEqual([row.get("dispatch_event") for row in self.records("ORCA_LEDGER")], ["dispatch_attempt", "dispatch"])

    def test_standing_run_needs_two_minutes_after_the_last_lookup(self):
        approval = {"item": 12, "event": "e3641", "text_sha256": "0" * 64, "until": "2999-12-31T23:59:00+07:00"}
        with patch.object(dispatch.route_decision, "run_approval_current", return_value=True), patch.object(
                dispatch.route_decision, "run_time_left", return_value=90), patch.object(
                dispatch.route_decision, "reserve_standing_run") as reserve, patch.object(dispatch, "_ledger_attempt") as attempt:
            with self.assertRaises(dispatch.DispatchError) as caught:
                dispatch._claim_standing_run({"standing_run_approval": approval}, SONNET)
        self.assertEqual(caught.exception.code, 4)
        reserve.assert_not_called()
        attempt.assert_not_called()

    def test_standing_run_needs_a_local_worktree_for_the_native_process(self):
        self.standing_run(tier="M", tags=["backend"])
        self.env["FAKE_WORKTREE_HOST"] = "remote"
        result = self.assert_standing_refused(10, "--worktree", "name:some worktree")
        self.assertIn("a standing run requires a local worktree", result.stderr)

    def test_standing_run_refuses_a_comment_spent_on_a_legacy_receipt(self):
        self.standing_run()
        store = self.root / ".conductor/route-decisions"
        store.mkdir(mode=0o700, parents=True)
        for suffix in ("json", "used"):
            name = "a" * 32
            record = {"schema": 1, "id": name, "item": 12, "approver": "owner", "owner_ref": "e3641"}
            path = store / f"{name}.{suffix}"
            for change, code in (({}, 4), ({"item": 13}, 0), ({"owner_ref": "e1"}, 0)):
                with self.subTest(suffix=suffix, change=change):
                    self.write_json(path, dict(record, **change))
                    path.chmod(0o600)
                    self.assertEqual(self.launch("--dry-run").returncode, code)
            path.unlink()

    def test_standing_run_remembers_dropped_tags(self):
        self.standing_run(high_risk=False)
        for name, tag in (("first", "payments"), ("second", "deploy")):
            self.write_json(self.task, dict(self.run_task, id=name, lineage=name, tags=[tag]))
            self.assertEqual(self.launch().returncode, 4)
            for change in (dict(id=name, lineage=name), dict(id=name, lineage=name, tags=["security"]),
                           dict(id=name + "-again", lineage=name)):
                with self.subTest(tag=tag, change=change):
                    self.assert_run_refused(**change)
                    self.assert_standing_refused(4)
        self.assert_run_approved(SONNET, id="sibling", lineage="sibling")       # another task of the item
        self.assert_run_refused(id="first", lineage="renamed")                  # the same task under a new lineage

    def test_standing_run_does_not_match_tasks_that_have_no_id(self):
        self.standing_run(high_risk=False)
        del self.run_task["id"]
        self.write_json(self.task, dict(self.run_task, lineage="A", tags=["payments"]))
        self.assertEqual(self.launch().returncode, 4)
        self.assert_run_refused(lineage="A", high_risk=True)
        self.assert_run_approved(SONNET, lineage="B", high_risk=True)
        self.assert_run_refused(high_risk=True)                                 # no ID or lineage now: may be the same task

    def test_standing_run_counts_tags_of_an_unknown_earlier_task(self):
        self.standing_run(high_risk=False)
        del self.run_task["id"]
        self.write_json(self.task, dict(self.run_task, tags=["payments"]))
        self.assertEqual(self.launch().returncode, 4)
        self.assert_run_refused(lineage="B", high_risk=True)

    def test_standing_run_uses_the_native_process_without_fallback(self):
        self.standing_run()
        cases = ((ASTRA63, dict(role="review", writer_model=FABLE)), (SOL, dict(role="implement", tier="M", tags=["backend"])),
                 (SOL, dict(role="verify", writer_model=FABLE)))
        for selector, task in cases:
            with self.subTest(task=task):
                self.write_json(self.task, dict(self.run_task, id="native-" + task["role"], **task))
                before = len(self.starts())
                result = self.launch()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                start = self.starts()[before]
                self.assertIn("--terminal", start)
                self.assertNotIn("--agent", start)
                attempt, row = self.records("ORCA_LEDGER")[-2:]
                self.assertEqual((attempt["dispatch_event"], attempt["checkpoint_id"]), ("dispatch_attempt", row["checkpoint_id"]))
                self.assertEqual(row["route_lane"], "standing-run")
                self.assertEqual(row["model_launched"], selector)
        (self.root / "FAKE_MISSING_ASTRA63").touch()
        before = len(self.starts())
        self.write_json(self.task, dict(self.run_task, id="missing", role="review", writer_model=FABLE))
        result = self.launch()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("model_missing", result.stderr)
        self.assertEqual(len(self.starts()), before)

    def test_standing_run_records_the_attempt_before_an_ambiguous_start(self):
        self.standing_run()
        for selector, change in ((SONNET, {}), (SOL, dict(id="backend", tier="M", tags=["backend"]))):
            with self.subTest(selector=selector):
                self.write_json(self.task, dict(self.run_task, **change))
                self.env.update(FAKE_NO_START_RECEIPT="1", FAKE_START_TIMEOUT="1")
                result = self.launch()
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                attempt, refused = self.records("ORCA_LEDGER")[-2:]
                self.assertEqual((attempt["dispatch_event"], attempt["outcome"], attempt["model_requested"]),
                                 ("dispatch_attempt", "pending", selector))
                self.assertEqual((refused["dispatch_event"], refused["reason"]), ("dispatch_refused", "launch_unconfirmed"))
                for row in (attempt, refused):
                    self.assertEqual(row["standing_run_approval"]["event"], "e3641")
                    self.assertIn("high_risk", row["risk_flags"])
                    self.assertEqual(row["checkpoint_id"], attempt["checkpoint_id"])

    def test_standing_run_covers_history_and_judge_risk(self):
        self.standing_run(role="plan", high_risk=False)
        self.env["FAKE_HIGH_RISK"] = "0.9"
        self.assert_run_approved(ASTRA63)
        self.assertEqual(self.launch().returncode, 0)
        self.env.pop("FAKE_HIGH_RISK")
        self.assert_run_approved(ASTRA63)

    def test_standing_run_leaves_unescalated_and_astra_review_routes_alone(self):
        self.standing_run(high_risk=False)
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("standing_run_approval", result.stderr)
        self.set_standing_review({key: self.approval[key] for key in ("item", "event", "text_sha256")})
        self.write_json(self.task, dict(self.run_task, high_risk=True, role="review", writer_model=FABLE))
        result = self.launch("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("standing_review_approval=12/e3641", result.stderr)
        self.assertNotIn("standing_run_approval", result.stderr)

    def test_standing_run_stops_at_the_end_time(self):
        self.standing_run()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        for delta, code in ((-1, 4), (0, 4), (3600, 0)):
            with self.subTest(delta=delta):
                self.set_standing_run(dict(self.approval, until=(now + timedelta(seconds=delta)).isoformat()))
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)

    def test_standing_run_refuses_other_item_repo_or_role(self):
        self.standing_run()
        for change in ({"item": 13}, {"repo": "id:other"}, {"roles": ["plan", "review", "verify"]}):
            with self.subTest(change=change):
                self.set_standing_run(dict(self.approval, **change))
                self.assert_run_refused()
        self.assertEqual(self.records("OWNER_CALLS"), [])
        self.set_standing_run(self.approval)
        for role in ("debug", "research", "security", "mechanical"):
            with self.subTest(role=role):
                self.assert_run_refused(role=role, writer_model=SOL)

    def test_standing_run_refuses_acts_on_data_or_live_systems(self):
        self.standing_run()
        for tag in ("data_migration", "data_deletion", "deploy", "publishing", "credentials", "payments"):
            for tags in ([tag], ["security", tag]):
                with self.subTest(tags=tags):
                    self.assert_run_refused(tags=tags)
        for tag in ("new_permission", "prod", "waive_review"):
            for high_risk in (False, True):
                with self.subTest(tag=tag, high_risk=high_risk):
                    self.assert_run_refused(tags=[tag], high_risk=high_risk)
        self.assert_run_refused(send_backs=4)
        self.write_json(self.task, self.run_task)
        self.env["FIXTURE_OTHER_OWNER_REASON"] = "future_owner_reason"
        self.assert_standing_refused()
        self.assertEqual(self.records("OWNER_CALLS"), [])

    def test_standing_run_reviews_need_a_known_writer_of_another_family(self):
        self.standing_run(role="review")
        for role, writer in ((role, writer) for role in ("review", "verify") for writer in ("claude-unknown-model", "openai-codex/gpt-6.2-sol:high + anthropic/claude-opus-5-6:high",
                       "gpt-6-2-sol/claude-opus-5-6")):
            with self.subTest(role=role, writer=writer):
                self.assert_run_refused(role=role, writer_model=writer)
        self.assert_run_refused(2)                                              # no writer: never routed
        self.env["ROUTING_RULES"] = str(self.root / "routing.json")
        self.write_json(self.env["ROUTING_RULES"], dict(RULES, independent_roles=["verify", "security"]))
        self.assert_run_refused(writer_model=SOL)                               # the table would pick a GPT reviewer

    def test_standing_run_requires_a_valid_key_and_a_live_owner_comment(self):
        self.standing_run()
        valid = self.approval
        for value in (None, [], {}, dict(valid, item="12"), dict(valid, item=12.0), dict(valid, item=True),
                      dict(valid, event="event_42"), dict(valid, event="e3641\n"), dict(valid, text_sha256="x" * 64),
                      dict(valid, repo=None), dict(valid, roles=[]), dict(valid, roles="implement"),
                      dict(valid, roles=["implement", "debug"]), dict(valid, roles=[["implement"]]), dict(valid, until=None),
                      dict(valid, until="2999-12-31"), dict(valid, until="2999-12-31T23:59:00"),
                      dict(valid, until="2999-13-31T23:59:00+07:00"), dict(valid, until="2999-12-31T23:59:00+07:99"), dict(valid, other="extra"),
                      {key: valid[key] for key in valid if key != "until"}):
            with self.subTest(approval=value):
                self.set_standing_run(value)
                self.assert_run_refused()
        self.assertEqual(self.records("OWNER_CALLS"), [])
        self.set_standing_run(valid)
        for mode in ("missing", "bot", "status", "wrong-item", "edited", "cli-error"):
            with self.subTest(mode=mode):
                self.env["FAKE_ITEM_EVENT"] = mode
                self.assert_run_refused()
        self.env.pop("FAKE_ITEM_EVENT")
        self.env["FAKE_OWNER_TEXT"] += " "
        self.assert_run_refused()
        self.env["ORCA"] = str(self.root / "orca-unavailable")
        self.assert_run_refused()

    def test_standing_run_never_changes_provider_or_model(self):
        self.standing_run(role="plan")
        for target in (self.ASTRA_DEVIN, SONNET, ASTRA63.replace("high", "low")):
            with self.subTest(target=target):
                self.env["FIXTURE_QUOTA_TARGET"] = target
                self.assert_standing_refused()
        self.env.pop("FIXTURE_QUOTA_TARGET")
        self.plan_usage(codex=0, devin=1)
        self.assertIn("quota wait", self.assert_standing_refused(5).stderr)
        self.write_json(self.task, dict(self.run_task, role="implement", tier="M", tags=["backend"]))
        for devin in (1, 0):                                                    # Devin free, then GPT out everywhere
            with self.subTest(devin=devin):
                self.plan_usage(codex=0, devin=devin)
                result = self.launch("--dry-run")
                self.assertIn(result.returncode, (5, 6), result.stdout + result.stderr)
                self.assertNotIn("auto_family_flip", result.stderr)
        self.assertEqual(self.starts(), [])

    def test_standing_run_prohibits_handoff(self):
        self.standing_run(role="plan")
        self.assertEqual(self.launch().returncode, 0)
        result = self.run_bin("handoff", "--dispatch", "ctx_plan", "--task", "task_plan",
                              "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"], "--checkpoint",
                              str(self.checkpoint), "--rate-limited")
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("standing run approval prohibits handoff", result.stderr)
        self.assertFalse(any(call["args"][1] == "worker-stop" for call in self.records("CALLS")))

    def test_owner_review_uses_normal_review_tools(self):
        worktree = self.astra63_review_task()
        self.plan_usage(devin=.14)
        normal = self.launch("--worktree", worktree, "--dry-run")
        self.assertEqual(normal.returncode, 0, normal.stdout + normal.stderr)
        worker = shlex.split(normal.stdout)
        self.assertEqual(worker[worker.index("--agent") + 1], "omp")
        model = worker[worker.index("--model") + 1].partition(":")[0]
        effort = worker[worker.index("--effort") + 1]

        selector = ASTRA63.replace(":high", ":low")
        receipt = self.approved(worktree=worktree, selector=selector)
        pinned = self.launch("--worktree", worktree, "--decision", receipt, "--selector", selector, "--dry-run")
        self.assertEqual(pinned.returncode, 0, pinned.stdout + pinned.stderr)
        create = next(shlex.split(line) for line in pinned.stdout.splitlines() if " terminal create " in line)
        command = shlex.split(create[create.index("--command") + 1])
        omp = str(Path(self.env["OMP"]).resolve())
        argv = command[command.index(omp) + 1:]
        # Orca spawns the normal review; the pinned terminal supplies the shared native
        # startup flags and fallback overlay directly, but adds no tool restrictions.
        pinned_model, _, pinned_effort = selector.partition(":")
        for flag, pinned_value, normal_value in (("--model", pinned_model, model), ("--models", pinned_model, model),
                                                ("--thinking", pinned_effort, effort)):
            index = argv.index(flag) + 1
            self.assertEqual(argv[index], pinned_value)
            argv[index] = normal_value
        self.assertEqual(argv, [
            "--config", "<run-private-directory>/omp-config.yml", "--cwd", worktree.partition("::")[2],
            "--model", model, "--thinking", effort, "--models", model, "--no-prewalk", "--no-extensions", "--offline",
        ])

    def astra63_implement_task(self, *, item=12, **extra):
        self.plan_task()
        task = dict({"id": "T-implement-astra63", "role": "implement", "tags": ["backend"],
                     "native_pool_available": True}, **extra)
        self.write_json(self.task, {key: value for key, value in task.items() if value is not None})
        audit = subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "model-route",
                                "--task", str(self.task), "--profile", "personal", "--item", str(item)],
                               capture_output=True, text=True, env=self.env)
        self.assertIn(audit.returncode, (0, 4), audit.stdout + audit.stderr)
        if not extra:
            self.assertEqual(audit.returncode, 0, audit.stdout)
            self.assertEqual(json.loads(audit.stdout)["selector"], SOL)
        self.env["FAKE_OWNER_TEXT"] = "Approve one implement run on native Astra high."
        self.native_plan_usage()
        return "id:" + self.env["FAKE_NEW_WORKTREE"]

    def astra63_implement_receipt(self):
        worktree = self.astra63_implement_task()
        receipt = self.approved(worktree=worktree, selector=ASTRA63)
        self.env["FIXTURE_REVIEW_DECISION"] = receipt  # The fake checks consumption before any pinned adoption.
        return receipt, ("--worktree", worktree, "--decision", receipt)

    def assert_implement_refused(self, result, reason, code=9):
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertIn(reason, result.stderr)
        commands = {tuple(call["args"][:2]) for call in self.records("CALLS")}
        self.assertTrue({("worktree", "create"), ("terminal", "create"), ("orchestration", "worker-start")}
                        .isdisjoint(commands), commands)

    def rewrite_implement_receipt(self, receipt, **fields):
        # Simulate an intact receipt from a build that did not enforce the rule at record time.
        path = self.decision_file(receipt)
        self.write_json(path, dict(self.receipt(receipt), **fields))
        path.with_suffix(".sha256").write_text(sha256(path.read_bytes()).hexdigest(), encoding="ascii")

    def test_owner_implement_overrides_jev_exit_zero_in_one_pinned_terminal(self):
        receipt, flags = self.astra63_implement_receipt()
        record = self.receipt(receipt)
        self.assertEqual((record["route_lane"], record["role"], record["task"], record["override_by"]),
                         (IMPLEMENT_LANE, "implement", "T-implement-astra63", "owner"))
        preview = self.launch(*flags, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn(IMPLEMENT_LANE, preview.stderr)
        self.assert_exact_no_start(receipt)
        result = self.launch(*flags)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["route_lane"], row["decision_id"], row["model_launched"], row["role"]),
                         (IMPLEMENT_LANE, receipt, ASTRA63, "implement"))
        [create] = [c["args"] for c in self.records("CALLS") if c["args"][:2] == ["terminal", "create"]]
        self.assertEqual(create[create.index("--worktree") + 1], flags[1])
        argv = shlex.split(create[create.index("--command") + 1])
        self.assertEqual(argv[argv.index("--model") + 1], ASTRA63.rsplit(":", 1)[0])
        self.assertEqual(argv[argv.index("--thinking") + 1], "high")
        settings = json.loads(Path(argv[argv.index("--config") + 1]).read_bytes())
        for key in ("modelFallback", "usageAwareFallback", "rateLimitWalksChain"):
            self.assertIs(settings["retry"][key], False)
        [adopt] = self.starts()
        self.assertIn("--terminal", adopt)
        self.assertNotIn("--model", adopt)
        self.assertTrue(self.decision_file(receipt).with_suffix(".used").exists())
        replay = self.launch(*flags)
        self.assertEqual(replay.returncode, 9, replay.stderr)
        self.assertIn("already used", replay.stderr)
        self.assertEqual(self.starts(), [adopt])

    def test_owner_implement_concurrent_replay_starts_only_one_terminal(self):
        receipt, flags = self.astra63_implement_receipt()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch(*flags), range(2)))
        self.assertEqual(sorted(r.returncode for r in results), [0, 9], [r.stderr for r in results])
        self.assertIn("already used", next(r.stderr for r in results if r.returncode == 9))
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(sum(c["args"][:2] == ["terminal", "create"] for c in self.records("CALLS")), 1)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["decision_id"], receipt)

    def test_owner_implement_requires_exact_native_high_selector(self):
        worktree = self.astra63_implement_task()
        for selector in [*(ASTRA63.replace(":high", ":" + effort) for effort in
                           ("off", "minimal", "low", "medium", "xhigh", "max", "persistent")),
                         ASTRA63.replace("6.3", "6-3"), self.ASTRA_DEVIN, "devin/" + ASTRA63.split("/")[1],
                         "other/" + ASTRA63.split("/")[1]]:
            with self.subTest(selector=selector):
                result = self.record_decision("--owner-ref", "event_42", selector=selector, worktree=worktree)
                self.assert_implement_refused(result, "exact override")
        result = self.record_decision("--owner-ref", "event_42", selector=ASTRA63.replace(":high", ":High"),
                                      worktree=worktree)
        self.assert_implement_refused(result, "expected a provider/model")
        self.approved(selector=ASTRA63, worktree=worktree)

    def test_owner_implement_refuses_non_implement_role(self):
        worktree = self.astra63_implement_task(role="debug")
        result = self.record_decision("--owner-ref", "event_42", selector=ASTRA63, worktree=worktree)
        self.assert_implement_refused(result, "exact override")

    def test_owner_implement_requires_own_ordinary_owner_comment(self):
        worktree = self.astra63_implement_task()
        bind = dict(selector=ASTRA63, worktree=worktree)
        self.assert_implement_refused(
            self.record_decision("--owner-ref", "event_42", approver="nho", **bind), "deprecated")
        self.assert_implement_refused(self.record_decision(**bind), "requires --approver owner")
        for mode, reason in (("bot", "not an owner comment"), ("status", "not an owner comment"),
                             ("missing", "not an owner comment"), ("wrong-item", "did not confirm the item")):
            with self.subTest(mode=mode):
                self.env["FAKE_ITEM_EVENT"] = mode
                self.assert_implement_refused(self.record_decision("--owner-ref", "event_42", **bind), reason)
        del self.env["FAKE_ITEM_EVENT"]
        self.env["FAKE_OWNER_TEXT"] = "approve-exact-dispatch {}"
        self.assert_implement_refused(self.record_decision("--owner-ref", "event_42", **bind),
                                      "cannot authorize an ordinary route")
        self.env["FAKE_OWNER_TEXT"] = "Approve one run."
        receipt = self.approved(**bind)
        self.env["FAKE_ITEM_EVENT"] = "edited"
        self.assert_implement_refused(self.launch("--worktree", worktree, "--decision", receipt), "event text changed")
        self.assert_exact_no_start(receipt)

    def test_owner_implement_rechecks_receipt_approver_at_start(self):
        receipt, flags = self.astra63_implement_receipt()
        self.rewrite_implement_receipt(receipt, approver="nho")
        self.assert_implement_refused(self.launch(*flags), "deprecated")
        self.assert_exact_no_start(receipt)

    def test_owner_implement_gate_event_does_not_authorize_a_launch(self):
        worktree = self.astra63_implement_task(item=487)
        self.env["FAKE_OWNER_EVENTS"] = json.dumps([
            {"id": "e14954", "actor": {"kind": "owner"}, "kind": "commented",
             "data": {"text": "Mở cổng cho Astra viết code trước"}}])
        result = self.record_decision("--owner-ref", "e14954", "--item", "487", selector=ASTRA63, worktree=worktree)
        self.assert_implement_refused(result, "approves the Astra implement gate, not a worker launch")

    def test_owner_implement_without_receipt_keeps_normal_route_and_standing_approvals(self):
        worktree = self.astra63_implement_task()
        normal = self.launch("--worktree", worktree, "--dry-run")
        self.assertEqual(normal.returncode, 0, normal.stdout + normal.stderr)
        self.assertIn(f"--model {SOL}", normal.stdout)
        self.assertNotIn(ASTRA63, normal.stdout)
        self.standing_run()
        self.astra63_implement_task(high_risk=True)
        self.approval["text_sha256"] = sha256(self.env["FAKE_OWNER_TEXT"].encode()).hexdigest()
        self.set_standing_run(self.approval)
        self.set_standing_review(dict(item=12, event="event_43", text_sha256=self.approval["text_sha256"]))
        for event, key in (("e3641", "standing_run_approval"), ("event_43", "standing_review_approval")):
            with self.subTest(standing=key):
                refused = self.record_decision("--owner-ref", event, selector=ASTRA63, worktree=worktree)
                self.assert_implement_refused(refused, key)
        self.assert_run_approved(SONNET)

    def test_owner_implement_refuses_ineligible_task_at_record_and_start(self):
        receipt, flags = self.astra63_implement_receipt()
        history = Path(self.env["ROUTE_LOG"])
        baseline = history.read_bytes()
        for changes, reason in (
                ({"id": None}, "requires a task ID"),
                ({"send_backs": 2}, "mandatory Opus"),
                ({"send_backs": 3}, "mandatory Opus"),
                ({"tags": ["backend", "waive_review"]}, "cannot waive"),
                ({"native_pool_available": False}, "native pool"),
                ({"native_pool_available": None}, "native pool"),
                ({"native_pool_available": "true"}, "native pool"),
                ({"context_tokens": 272001}, "context limit")):
            with self.subTest(changes=changes):
                history.write_bytes(baseline)
                self.astra63_implement_task(**changes)
                refused = self.record_decision("--owner-ref", "event_43", selector=ASTRA63, worktree=flags[1])
                self.assert_implement_refused(refused, reason)
                self.rewrite_implement_receipt(receipt, task_sha256=sha256(self.task.read_bytes()).hexdigest())
                self.assert_implement_refused(self.launch(*flags), reason)
        self.assert_exact_no_start(receipt)

    def test_owner_implement_accepts_first_repair_at_native_context_limit(self):
        worktree = self.astra63_implement_task(send_backs=1, context_tokens=272000)
        receipt = self.approved(selector=ASTRA63, worktree=worktree)
        launch = self.launch("--worktree", worktree, "--decision", receipt)
        self.assertEqual(launch.returncode, 0, launch.stdout + launch.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["route_lane"], row["repair_round"], row["model_launched"]), (IMPLEMENT_LANE, 1, ASTRA63))

    def test_owner_implement_refuses_new_missing_and_remote_worktrees_at_record_and_start(self):
        receipt, flags = self.astra63_implement_receipt()
        for mode in ("new-child", "new-top-level"):
            with self.subTest(worktree=mode):
                refusal = self.record_decision("--owner-ref", "event_43", selector=ASTRA63, worktree=mode)
                self.assert_implement_refused(refusal, "requires an existing local worktree")
                self.assertIn(mode, refusal.stderr)
                self.rewrite_implement_receipt(receipt, worktree=mode)
                self.assert_implement_refused(self.launch("--worktree", mode, "--decision", receipt),
                                              "requires an existing local worktree")
        self.rewrite_implement_receipt(receipt, worktree=flags[1])
        self.env["FAKE_WORKTREE_HOST"] = "remote"
        for result in (self.record_decision("--owner-ref", "event_43", selector=ASTRA63, worktree=flags[1]),
                       self.launch(*flags)):
            self.assert_implement_refused(result, "requires an existing local worktree")
        del self.env["FAKE_WORKTREE_HOST"]
        Path(flags[1].partition("::")[2]).rename(self.root / "moved-worktree")
        for result in (self.record_decision("--owner-ref", "event_43", selector=ASTRA63, worktree=flags[1]),
                       self.launch(*flags)):
            self.assert_implement_refused(result, "requires an existing local worktree")
        self.assert_exact_no_start(receipt)

    def test_owner_implement_receipt_binds_lane_brief_worktree_and_selector(self):
        receipt, flags = self.astra63_implement_receipt()
        record = self.receipt(receipt)
        self.rewrite_implement_receipt(receipt, route_lane=REVIEW_LANE)
        self.assert_implement_refused(self.launch(*flags), "mismatch: route_lane")
        self.rewrite_implement_receipt(receipt, route_lane=record["route_lane"])
        brief = self.spec.read_bytes()
        self.spec.write_bytes(brief + b"Changed brief.")
        self.assert_implement_refused(self.launch(*flags), "mismatch: spec_sha256")
        self.spec.write_bytes(brief)
        self.assert_implement_refused(self.launch(*flags, "--selector", EXACT), "mismatch: selector")
        worktree = self.root / "other-worktree"
        worktree.mkdir()
        self.env["FAKE_NEW_WORKTREE"] = f"fixture::{worktree}"
        self.assert_implement_refused(self.launch("--worktree", f"id:fixture::{worktree}", "--decision", receipt),
                                      "mismatch: worktree")
        self.assert_exact_no_start(receipt)

    def test_owner_implement_waits_without_fallback_on_short_or_unreadable_quota(self):
        receipt, flags = self.astra63_implement_receipt()
        for usage_options, reason in (({"codex": .14}, "weekly_reserve"), ({"short": .95}, "window_5h"),
                                      ({"fetched": NOW - HOUR}, "quota_unknown"),
                                      ({"report_codex": False}, "quota_unknown")):
            with self.subTest(usage_options=usage_options):
                self.plan_usage(devin=1, **usage_options)
                self.assert_implement_refused(self.launch(*flags), reason, code=5)
                self.assertFalse(self.decision_file(receipt).with_suffix(".used").exists())
        self.write_json(self.env["USAGE"], {"reports": []})
        self.assert_implement_refused(self.launch(*flags), "usage unavailable", code=5)
        self.assertFalse(self.decision_file(receipt).with_suffix(".used").exists())
        self.write_json(self.env["USAGE"], weekly_only_codex_usage())
        launch = self.launch(*flags)
        self.assertEqual(launch.returncode, 0, launch.stdout + launch.stderr)

    def test_owner_implement_rejects_changed_quota_target(self):
        receipt, flags = self.astra63_implement_receipt()
        for target in (self.ASTRA_DEVIN, SONNET, ASTRA63.replace(":high", ":low")):
            with self.subTest(target=target):
                self.env["FIXTURE_QUOTA_TARGET"] = target
                self.assert_implement_refused(self.launch(*flags), "no alternate", code=5)
        self.assert_exact_no_start(receipt)

    def test_owner_implement_refuses_a_missing_catalog_model_without_spending_receipt(self):
        receipt, flags = self.astra63_implement_receipt()
        (self.root / "FAKE_MISSING_ASTRA63").touch()
        result = self.launch(*flags)
        self.assert_implement_refused(result, "model_missing", code=2)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["dispatch_event"], row["route_lane"], row["reason"]),
                         ("dispatch_refused", IMPLEMENT_LANE, "model_missing"))
        self.assertFalse(self.decision_file(receipt).with_suffix(".used").exists())

    def test_owner_implement_handoff_never_stops_or_replaces_writer(self):
        _, flags = self.astra63_implement_receipt()
        launch = self.launch(*flags)
        self.assertEqual(launch.returncode, 0, launch.stdout + launch.stderr)
        for extra, reason in (((), "prohibits handoff"), (("--rate-limited",), "rate_limit_429")):
            result = self.run_bin("handoff", "--dispatch", "ctx_plan", "--task", "task_plan",
                                  "--worktree", flags[1], "--checkpoint", str(self.checkpoint), *extra)
            self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
            self.assertIn(reason, result.stderr)
            self.assertIn("the old worker was not stopped", result.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(any(c["args"][1] == "worker-stop" for c in self.records("CALLS")))

    def test_owner_implement_review_applies_existing_gpt_writer_independence(self):
        _, flags = self.astra63_implement_receipt()
        launch = self.launch(*flags)
        self.assertEqual(launch.returncode, 0, launch.stdout + launch.stderr)
        [writer] = self.records("ORCA_LEDGER")
        self.assertEqual(writer["model_launched"], ASTRA63)
        task = {"id": "T-followup", "lineage": writer["lineage"], "role": "review"}
        for declared in (writer["model_launched"], SOL):
            with self.subTest(declared=declared):
                self.write_json(self.task, dict(task, writer_model=declared))
                preview = self.launch("--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                self.assertIn("--agent claude --model claude-opus-5-6", preview.stdout)
                self.assertNotIn(ASTRA63, preview.stdout)
        self.write_json(self.task, task)
        refused = self.launch("--dry-run")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("cross_family_impossible", refused.stdout + refused.stderr)
        # Existing review routing trusts a supplied writer model; it does not reconcile the launch ledger.
        self.write_json(self.task, dict(task, writer_model=FABLE))
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn(ASTRA63, preview.stdout)
        self.assertEqual(len(self.starts()), 1)

    def test_owner_review_previews_and_consumes_only_at_pinned_launch(self):
        worktree = self.astra63_review_task()
        self.plan_usage(devin=1)
        record = self.record_decision("--owner-ref", "e3641", worktree=worktree, selector=ASTRA63)
        self.assertEqual(record.returncode, 0, record.stderr)
        decision = json.loads(record.stdout)
        self.assertEqual({k: decision[k] for k in ("profile", "item", "task", "role", "repo", "worktree", "selector")},
                         dict(profile="personal", item=12, task="T-review-astra63", role="review",
                              repo="id:fixture", worktree=worktree, selector=ASTRA63))
        receipt = decision["id"]
        self.env["FIXTURE_REVIEW_DECISION"] = receipt
        flags = ("--worktree", worktree, "--decision", receipt, "--selector", ASTRA63)
        preview = self.launch(*flags, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        create, adopt = [shlex.split(line) for line in preview.stdout.splitlines() if not line.startswith("mkdir ")]
        self.assertEqual(create[1:3], ["terminal", "create"])
        self.assertEqual(create[create.index("--worktree") + 1], worktree)
        argv = shlex.split(create[create.index("--command") + 1])
        self.assertEqual(argv[argv.index("--model") + 1], ASTRA63.rsplit(":", 1)[0])
        self.assertEqual(argv[argv.index("--thinking") + 1], "high")
        self.assertEqual(adopt[1:3], ["orchestration", "worker-start"])
        self.assertIn("--terminal", adopt)
        self.assertNotIn("--effort", adopt)
        self.assert_exact_no_start(receipt)

        saved = self.root / ".omp/agent/config.yml"
        saved.parent.mkdir(parents=True)
        saved.write_text("retry:\n  modelFallback: true\n")
        launched = self.launch(*flags)
        self.assertEqual(launched.returncode, 0, launched.stdout + launched.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["route_lane"], row["decision_id"], row["model_launched"]), (REVIEW_LANE, receipt, ASTRA63))
        [create] = [c["args"] for c in self.records("CALLS") if c["args"][:2] == ["terminal", "create"]]
        argv = shlex.split(create[create.index("--command") + 1])
        overlay = Path(argv[argv.index("--config") + 1])
        self.assertTrue(overlay.is_relative_to(self.root / ".conductor"))
        settings = json.loads(overlay.read_text())
        for key in ("modelFallback", "usageAwareFallback", "rateLimitWalksChain"):
            self.assertIs(settings["retry"][key], False)
        self.assertEqual(saved.read_text(), "retry:\n  modelFallback: true\n")
        self.assertTrue(self.decision_file(receipt).with_suffix(".used").exists())
        replay = self.launch(*flags)
        self.assertEqual(replay.returncode, 9, replay.stdout + replay.stderr)
        self.assertIn("already used", replay.stderr)
        limited = self.run_bin("handoff", "--dispatch", "ctx_plan", "--task", "task_plan",
                               "--worktree", worktree, "--checkpoint", str(self.checkpoint), "--rate-limited")
        self.assertEqual(limited.returncode, 5, limited.stdout + limited.stderr)
        self.assertIn("rate_limit_429", limited.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(any(c["args"][1] == "worker-stop" for c in self.records("CALLS")))

    def test_owner_review_receipt_rejects_changed_task_role_worktree_and_selector(self):
        worktree = self.astra63_review_task()
        self.plan_usage()
        receipt = self.approved(worktree=worktree, selector=ASTRA63)
        original = json.loads(self.task.read_text())
        flags = ("--worktree", worktree, "--decision", receipt)
        for changes in ({"id": "other-task"}, {"role": "verify"}, {"role": "plan"}):
            with self.subTest(changes=changes):
                self.write_json(self.task, dict(original, **changes))
                result = self.launch(*flags, "--selector", ASTRA63)
                self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.write_json(self.task, original)
        different = "fixture::" + str(self.root / "different worktree")
        self.env["FAKE_NEW_WORKTREE"] = different
        result = self.launch("--worktree", "id:" + different, "--decision", receipt, "--selector", ASTRA63)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("mismatch: worktree", result.stderr)
        self.env["FAKE_NEW_WORKTREE"] = worktree.removeprefix("id:")
        result = self.launch(*flags, "--selector", EXACT)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("mismatch: selector", result.stderr)
        self.assert_exact_no_start(receipt)

    def test_owner_review_selector_accepts_only_native_ordinary_efforts_and_owner(self):
        self.astra63_review_task()
        for effort in ("off", "minimal", "low", "medium", "high", "xhigh", "max"):
            with self.subTest(effort=effort):
                recorded = self.record_decision("--owner-ref", "e3641", "--dry-run",
                                                selector=ASTRA63.replace("high", effort))
                self.assertEqual(recorded.returncode, 0, recorded.stderr)
        for selector in (ASTRA63.replace("high", "persistent"), "devin/gpt-6-3-astra:persistent"):
            with self.subTest(selector=selector):
                self.assertEqual(self.record_decision("--owner-ref", "e3641", selector=selector).returncode, 9)
        for result in (self.record_decision(selector=ASTRA63),
                       self.record_decision("--owner-ref", "e3641", selector=ASTRA63, approver="nho")):
            self.assertEqual(result.returncode, 9, result.stderr)
        self.env["FAKE_ITEM_EVENT"] = "bot"
        result = self.record_decision("--owner-ref", "e3641", selector=ASTRA63)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("not an owner comment", result.stderr)
        self.env.update(FAKE_ITEM_EVENT="owner", FAKE_OWNER_TEXT="approve-exact-dispatch {}")
        result = self.record_decision("--owner-ref", "e3641", selector=ASTRA63)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("cannot authorize an ordinary route", result.stderr)
        self.assert_exact_no_start()

    def test_owner_review_lane_refuses_gpt_writer_and_a_waiver_uses_the_ordinary_receipt(self):
        self.astra63_review_task(writer_model=SOL)
        result = self.record_decision("--owner-ref", "e3641", selector=ASTRA63)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("another model family", result.stderr)
        # An unused waiver keeps the pin, so a receipt recorded before the upgrade still loads.
        self.astra63_review_task(tags=["waive_review"])
        self.native_plan_usage()
        pinned = self.approved("--owner-ref", "event_43", selector=ASTRA63)
        self.assertEqual(self.receipt(pinned)["route_lane"], REVIEW_LANE)
        preview = self.launch("--decision", pinned, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn(f"route_lane={REVIEW_LANE}", preview.stderr)
        self.astra63_review_task(writer_model=SOL, tags=["waive_review"])
        receipt = self.approved(selector=ASTRA63)
        self.assertNotIn("route_lane", self.receipt(receipt))
        preview = self.launch("--decision", receipt, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn(f"--agent omp --model {ASTRA63}", preview.stdout)
        self.assert_exact_no_start(receipt)

    def test_owner_review_and_exact_receipts_are_not_interchangeable(self):
        scope = self.exact_fixture()
        exact = self.exact_receipt(scope)
        exact_task, exact_worktree = json.loads(self.task.read_text()), self.env["FAKE_NEW_WORKTREE"]
        self.guard_worktree()
        worktree = self.astra63_review_task()
        self.plan_usage()
        result = self.launch("--worktree", worktree, "--decision", exact, "--selector", ASTRA63)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("mismatch", result.stderr)
        self.env["FAKE_OWNER_TEXT"] = "Approve native Codex Astra for this one fixture review."
        review = self.approved(worktree=worktree, selector=ASTRA63)
        self.env["FAKE_NEW_WORKTREE"] = exact_worktree
        self.write_json(self.task, exact_task)
        result = self.exact_launch(scope, review)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("mismatch", result.stderr)
        self.assert_exact_no_start(exact)
        self.assert_exact_no_start(review)

    def test_owner_review_waits_for_fresh_codex_and_accepts_weekly_only(self):
        self.astra63_review_task()
        receipt = self.approved(selector=ASTRA63)
        for change, reason in (({"codex": 0}, "weekly_reserve"), ({"codex": .14}, "weekly_reserve"),
                               ({"short": .85}, "window_5h"), ({"short": .96, "short_reset": False}, "window_5h"),
                               ({"fetched": NOW - HOUR}, "quota_unknown"), ({"report_codex": False}, "quota_unknown"),
                               ({"report_weekly": False}, "quota_unknown")):
            with self.subTest(change=change):
                self.plan_usage(**change)
                result = self.launch("--decision", receipt)
                self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.decision_file(receipt).with_suffix(".used").exists())
        self.write_json(self.env["USAGE"], weekly_only_codex_usage())
        preview = self.launch("--decision", receipt, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn("gpt-6.3-astra", preview.stdout)
        self.assertNotIn("gpt-6.2-astra", preview.stdout)
        self.assertEqual(self.starts(), [])

    def test_owner_review_blocks_missing_catalog_instead_of_falling_back(self):
        self.astra63_review_task()
        receipt = self.approved(selector=ASTRA63)
        self.plan_usage()
        (self.root / "FAKE_MISSING_ASTRA63").touch()
        result = self.launch("--decision", receipt)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("model_missing", result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["dispatch_event"], row["route_lane"], row["reason"]),
                         ("dispatch_refused", REVIEW_LANE, "model_missing"))
        self.assertFalse(self.decision_file(receipt).with_suffix(".used").exists())
        self.assertEqual(self.starts(), [])

    def test_review_and_security_without_decision_run_astra63_for_a_claude_writer(self):
        self.allow_astra_roles()
        for role in ("review", "security"):
            with self.subTest(role=role):
                self.astra63_review_task(role=role)
                self.native_plan_usage()
                native = self.launch("--dry-run")
                self.assertEqual(native.returncode, 0, native.stdout + native.stderr)
                self.assertIn(f"--agent omp --model {ASTRA63}", native.stdout)
                self.plan_usage(codex=0, devin_reset=4 * DAY)
                fallback = self.launch("--dry-run")
                self.assertEqual(fallback.returncode, 0, fallback.stdout + fallback.stderr)
                self.assertIn(f"--agent omp --model {self.ASTRA_DEVIN}", fallback.stdout)
                self.assertNotIn("6.2-astra", native.stdout + fallback.stdout)
        self.assertEqual(self.starts(), [])

    def test_astra62_is_refused_as_an_owner_selector(self):
        worktree = self.astra63_review_task()
        self.plan_usage()
        for selector in (ASTRA62, "devin/gpt-6.3-astra:high", "openai-codex/gpt-6-3-astra:high"):
            refused = self.record_decision("--owner-ref", "event_42", worktree=worktree, selector=selector)
            self.assertNotEqual(refused.returncode, 0, selector)
            self.assertIn("not served by the routing table", refused.stderr)
        # A receipt recorded while the table still had 6.2; the refusals above left its owner event free.
        rules = json.loads((ROOT / "config/routing-rules.json").read_text())
        self.write_json(self.root / "bad-rules.json", dict(rules, pacing=dict(rules["pacing"], devin_sweep={"floor_left": 2})))
        self.env["ROUTING_RULES"] = str(self.root / "bad-rules.json")
        invalid = self.record_decision("--owner-ref", "event_42", worktree=worktree, selector=ASTRA63)
        self.assertEqual(invalid.returncode, 2, invalid.stderr)
        self.assertNotIn("Traceback", invalid.stderr)
        rules["models"]["gpt-6.2-astra"] = dict(rules["models"]["gpt-6.3-astra"], native="openai-codex/gpt-6.2-astra",
                                                devin="devin/gpt-6-2-astra")
        rules["roles"]["review"]["options"]["gpt-6.2-astra"] = "writer is not GPT"
        self.write_json(self.root / "old-rules.json", rules)
        self.env["ROUTING_RULES"] = str(self.root / "old-rules.json")
        receipt = self.approved(worktree=worktree, selector=ASTRA62)
        del self.env["ROUTING_RULES"]
        result = self.launch("--worktree", worktree, "--decision", receipt, "--selector", ASTRA62)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("not served by the routing table", result.stderr)
        self.assert_exact_no_start(receipt)

    def test_plan_l_architecture_and_over_272k_stay_on_fable(self):
        for tier, extra in (("L", {}), ("S", {"tags": ["architecture"]}),
                            ("M", {"context_tokens": 272001})):
            with self.subTest(tier=tier, extra=extra):
                self.plan_task(tier, **extra)
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--agent claude --model claude-fable-5-2", result.stdout)

    def test_scoped_plan_uses_codex_b_with_weekly_only_reports(self):
        raw = weekly_only_codex_usage()
        raw["reports"] = [r for r in raw["reports"] if r["provider"] != "devin"]
        self.write_json(self.env["USAGE"], raw)
        for tier in ("S", "M"):
            with self.subTest(tier=tier):
                self.plan_task(tier)
                preview = self.launch("--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                self.assertIn(f"{ASTRA63} reason=scoped_{tier}_plan; quota=none", preview.stderr)
        decision, detail = fixture_gate("plan", "gpt", ASTRA63, "T-plan", raw, RULES, now=NOW,
                                        state_path=self.env["QUOTA_STATE"], dry_run=True, with_detail=True)
        self.assertEqual((decision["action"], decision["target"], detail["account"]), ("continue", None, "B"))
        self.assertEqual(self.starts(), [])

    def test_plan_without_usable_codex_quota_runs_astra63_on_devin_or_waits(self):
        self.plan_task()
        cases = (({"codex": 0}, None), ({"codex": .14}, None),      # weekly out on both pools is the GPT-out flip
                 ({"short": .96}, "window_5h"), ({"short": .96, "short_reset": False}, "window_5h"),
                 ({"fetched": NOW - HOUR}, "quota_unknown"), ({"report_codex": False}, "quota_unknown"),
                 ({"report_weekly": False}, "quota_unknown"), ({"short": 1.01}, "quota_unknown"),
                 ({"fetched": None}, "quota_unknown"))
        for change, reason in cases:
            with self.subTest(change=change):
                self.plan_usage(devin_reset=4 * DAY, **change)
                preview = self.launch("--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                self.assertIn(f"--agent omp --model {self.ASTRA_DEVIN}", preview.stdout)
                if reason:
                    self.native_plan_usage(**change)
                    result = self.launch()
                    self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
                    self.assertIn(reason, result.stderr)
                self.assertEqual(self.starts(), [])

    def test_plan_stays_native_when_policy_forbids_devin(self):
        self.plan_task()
        config = json.loads(self.profile.read_text())
        providers = json.loads(self.providers.read_text())
        role_denied = json.loads(json.dumps(providers))
        role_denied["providers"]["devin"]["allowed_roles"].remove("plan")
        for change, value, target in (("profile", dict(config, providers_allowed=["openai-codex"]), self.profile),
                                      ("role", role_denied, self.providers)):
            with self.subTest(change=change):
                self.write_json(self.profile, config)
                self.write_json(self.providers, providers)
                self.write_json(target, value)
                self.plan_usage()                                   # Devin qualifies for a sweep
                preview = self.launch("--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                self.assertIn(f"dispatch: {ASTRA63} reason=scoped_S_plan", preview.stderr)
                self.plan_usage(short=.96)
                waiting = self.launch()
                self.assertEqual(waiting.returncode, 5, waiting.stdout + waiting.stderr)
                self.assertIn("window_5h", waiting.stderr)
        self.assertEqual(self.starts(), [])

    def test_plan_on_devin_launches_as_an_ordinary_route(self):
        self.plan_task()
        self.plan_usage()                                           # Devin sweep
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["model_requested"], row["model_launched"]), (ASTRA63, self.ASTRA_DEVIN))
        self.assertNotIn("route_lane", row)

    def test_native_plan_preserves_owner_gpt_out_flip(self):
        self.plan_task()
        self.plan_usage(codex=0, devin=.11, devin_reset=4 * DAY)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["flipped_from"], row["model_launched"]), (ASTRA63, SONNET))
        self.assertTrue(row["auto_family_flip"])

    def test_native_plan_catalog_failures_are_logged_without_launch(self):
        self.plan_task()
        self.native_plan_usage()
        for flag, reason in (("FAKE_MISSING_ASTRA63", "model_missing"), ("FAKE_BAD_OMP_PROFILE", "catalog_unavailable")):
            with self.subTest(flag=flag):
                marker = self.root / flag
                marker.touch()
                result = self.launch()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(reason, result.stderr)
                row = self.records("ORCA_LEDGER")[-1]
                self.assertEqual((row["dispatch_event"], row["model_requested"], row["reason"]),
                                 ("dispatch_refused", ASTRA63, reason))
                marker.unlink()
        self.assertEqual(self.starts(), [])

    def test_native_plan_launch_failure_is_logged_and_never_retried(self):
        self.plan_task()
        self.native_plan_usage()
        self.env["FAKE_START_TIMEOUT"] = "1"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["dispatch_event"], row["model_requested"], row["reason"]),
                         ("dispatch_refused", ASTRA63, "launch_unconfirmed"))
        self.assertEqual(len(self.starts()), 1)

    def test_native_plan_mismatched_start_receipt_cannot_count_as_astra63(self):
        self.plan_task()
        self.native_plan_usage()
        self.env["FAKE_START_MODEL"] = ASTRA62
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("did not confirm the selected launch model", result.stderr)
        launch, blocked = self.records("ORCA_LEDGER")
        self.assertIsNone(launch["model_launched"])
        self.assertEqual((blocked["dispatch_event"], blocked["reason"]), ("dispatch_refused", "launch_unconfirmed"))
        self.assertEqual(len(self.starts()), 1)

    def test_plan_owner_pin_does_not_share_the_exact_approval(self):
        self.plan_task(tags=["prod"])
        self.native_plan_usage()
        self.assertEqual(self.launch().returncode, 4)
        self.env["FAKE_OWNER_TEXT"] = "approve-exact-dispatch {}"
        result = self.record_decision("--owner-ref", "event_42", selector=ASTRA63)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot authorize an ordinary route", result.stderr)
        self.env["FAKE_OWNER_TEXT"] = "Approve the scoped plan on native Astra."
        decision = self.approved(selector=ASTRA63)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["model_launched"], ASTRA63)

    def allow_astra_roles(self):
        """The owner's policy lets both providers take review and security; the fixture lists only some roles."""
        providers = json.loads(self.providers.read_text())
        for provider in ("openai-codex", "devin"):
            allowed = providers["providers"][provider]["allowed_roles"]
            allowed.extend({"review", "security"} - set(allowed))
        self.write_json(self.providers, providers)

    def test_astra63_accepts_xhigh_and_max_for_plan_review_and_security_on_both_providers(self):
        self.allow_astra_roles()
        for role in ("plan", "review", "security"):
            for effort in ("xhigh", "max"):
                with self.subTest(role=role, effort=effort):
                    native, on_devin = (base.replace(":high", ":" + effort) for base in (ASTRA63, self.ASTRA_DEVIN))
                    if role == "plan":
                        self.plan_task(level=effort)
                    else:
                        self.astra63_review_task(role=role, level=effort)
                    self.native_plan_usage()
                    preview = self.launch("--dry-run")
                    self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                    if role == "plan":                              # the pinned native terminal
                        self.assertIn(f"--model {native.partition(':')[0]} --thinking {effort}", preview.stdout)
                    else:
                        self.assertIn(f"--agent omp --model {native}", preview.stdout)
                        self.assertIn(f"--effort {effort}", preview.stdout)
                    self.plan_usage(codex=0, devin_reset=4 * DAY)
                    preview = self.launch("--dry-run")
                    self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                    self.assertIn(f"--agent omp --model {on_devin}", preview.stdout)
                    self.assertIn(f"--effort {effort}", preview.stdout)
        self.assertEqual(self.starts(), [])

    def test_astra63_xhigh_plan_launches_and_records_its_effort(self):
        self.plan_task(level="xhigh")
        for usage_of, selector in ((self.native_plan_usage, EXACT),
                                   (self.plan_usage, self.ASTRA_DEVIN.replace("high", "xhigh"))):
            with self.subTest(selector=selector):
                usage_of()
                result = self.launch()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.records("ORCA_LEDGER")[-1]["model_launched"], selector)

    def test_devin_astra63_receipts_accept_xhigh_and_max(self):
        self.allow_astra_roles()
        events = iter(("event_42", "event_43", "e3641", "e6532"))
        for role, effort in (("review", "xhigh"), ("review", "max"), ("security", "xhigh"), ("security", "max")):
            with self.subTest(role=role, effort=effort):
                self.astra63_review_task(id=f"T-{role}-{effort}", role=role)
                self.plan_usage(codex=0, devin_reset=4 * DAY)
                selector = self.ASTRA_DEVIN.replace("high", effort)
                receipt = self.approved("--owner-ref", next(events), selector=selector)
                preview = self.launch("--decision", receipt, "--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
                self.assertIn(f"--agent omp --model {selector}", preview.stdout)

    def test_astra63_effort_never_opens_other_roles(self):
        for role in ("implement", "debug", "research", "mechanical", "verify"):
            for base in (ASTRA63, self.ASTRA_DEVIN):
                for effort in ("high", "xhigh", "max"):
                    self.assertTrue(route_decision.requires_exact_lane(role, base.replace(":high", ":" + effort)))

    def test_astra62_plan_lineage_continues_on_astra63(self):
        self.plan_task(id="repair-plan", lineage="first-plan")
        self.native_plan_usage()
        for prior in (ASTRA62, "devin/gpt-6-2-astra:high"):
            with self.subTest(prior=prior):
                old = dict(dispatch_event="dispatch", company="personal", item=12, task="task_prior",
                           quota_task="first-plan", lineage="first-plan", role="plan", dispatch="ctx_prior",
                           model_requested=ASTRA62, model_launched=prior)
                Path(self.env["ORCA_LEDGER"]).write_text(json.dumps(old) + "\n")
                result = self.launch()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.records("ORCA_LEDGER")[-1]["model_launched"], ASTRA63)

    def test_with_gpt_out_a_writer_runs_on_claude_with_the_quota_evidence(self):
        self.gpt_task()
        self.gpt_usage()
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        start = self.starts()[-1]
        self.assertEqual(start[start.index("--agent") + 1], "claude")
        self.assertEqual(start[start.index("--model") + 1], "claude-sonnet-5-6")
        self.assertEqual(start.count("--effort"), 1)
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
                    self.assertIn("--agent claude --model claude-sonnet-5-6", result.stdout)
                    continue
                start = self.starts()[-1]
                self.assertEqual(start[start.index("--model") + 1], "claude-sonnet-5-6")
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
        self.assertEqual(args[args.index("--model") + 1], "devin/claude-sonnet-5-6:high")
        self.assertEqual(args.count("--effort"), 1)
        self.assertEqual(args[args.index("--effort") + 1], "high")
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

    def test_normal_claude_effort_matches_preview_and_launch(self):
        self.write_json(self.task, {"id": "T-effort", "role": "implement", "tier": "S", "level": "low"})
        worktree = "id:" + self.env["FAKE_NEW_WORKTREE"]
        preview = self.launch("--worktree", worktree, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertEqual(self.starts(), [])
        command = shlex.split(preview.stdout.splitlines()[-1])
        self.assertEqual(command[1:3], ["orchestration", "worker-start"])
        self.assertEqual(command[command.index("--agent") + 1], "claude")
        self.assertEqual(command[command.index("--model") + 1], "claude-sonnet-5-6")
        self.assertEqual(command.count("--effort"), 1)
        self.assertEqual(command[command.index("--effort") + 1], "low")
        launched = self.launch("--worktree", worktree)
        self.assertEqual(launched.returncode, 0, launched.stdout + launched.stderr)
        self.assertEqual(self.starts(), [command[1:]])
        [row] = self.records("ORCA_LEDGER")
        self.assertFalse(row.get("auto_default") or row.get("auto_family_flip") or row.get("decision_id"))

    def test_native_claude_copies_spec_and_records_dispatch(self):
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        create, call = self.records("CALLS")
        self.assertEqual(create["args"][:2], ["worktree", "create"])
        self.assertEqual(call["args"], ["orchestration", "worker-start", "--environment", "local",
            "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"], "--keep-open", "--agent", "claude", "--model",
            "claude-sonnet-5-6", "--item", "12", "--spec-file", "-", "--json", "--full", "--effort", "high"])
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
                                                               "selector": SONNET, "choice": "claude-sonnet-5-6"}))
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
        self.assertEqual(row["jev_choice"], "claude-sonnet-5-6")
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
        self.assertIn("--agent omp --model devin/claude-sonnet-5-6:high", result.stdout)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["model_launched"], "devin/claude-sonnet-5-6:high")
        self.assertTrue(row["auto_default"])
        self.assertEqual(self.records("CALLS")[-1]["args"][-2:], ["--effort", "high"])
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["show", "worker-start"])

    def test_rotated_day_uses_target_when_native_still_blocked(self):
        baseline = usage(anthropic=(.8, .91, 4 * DAY), codex=(("a@x", .8, 4 * DAY),),
                         devin=(("d@x", .8, 4 * DAY),), fable=(.8, 4 * DAY), minimax=(.8, .1, 4 * DAY))
        fixture_gate("implement", "claude", SONNET, "T-quota", baseline, RULES,
                     state_path=self.env["QUOTA_STATE"], now=NOW, notify=False)
        self.write_json(self.env["USAGE"], usage(anthropic=(.6, .91, 4 * DAY), codex=(("a@x", .6, 4 * DAY),),
                                                devin=(("d@x", .6, 4 * DAY),), fable=(.6, 4 * DAY),
                                                minimax=(.6, .1, 4 * DAY)))
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-6:high", result.stdout)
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
        self.assertEqual(call["args"].count("--effort"), 1)
        self.assertEqual(call["args"][-2:], ["--effort", "high"])
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["model_launched"], "anthropic/claude-opus-5-6:high")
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
        self.write_json(self.env["USAGE"], self.native_usage())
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
        self.assertEqual(row["model_launched"], "anthropic/claude-opus-5-6:high")
        for count, code in ((4, 4), (0, 2)):
            with self.subTest(count=count):
                self.write_json(self.task, dict(task, send_backs=count))
                stopped = self.launch()
                self.assertEqual(stopped.returncode, code, stopped.stderr)
                self.assertNotIn("worker-start", stopped.stdout)
                self.assertIn("needs-you" if code == 4 else "send_backs_decreased", stopped.stderr)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")], ["create", "worker-start"])

    def owner_repair_comment(self, *, event="event_42", actor="owner", at=None, text="Duyệt thêm một vòng"):
        event = {"id": event, "actor": {"kind": actor}, "kind": "commented",
                 "data": {"text": text, "answers": "e14516", "requestId": "fixture-request"},
                 "at": time.time_ns() // 1_000_000 + 1 if at is None else at}
        self.env["FAKE_OWNER_EVENTS"] = json.dumps([event])

    def start_repair_round(self, task, round_number):
        self.write_json(self.task, dict(task, send_backs=round_number))
        original = self.launch()
        self.assertEqual(original.returncode, 0, original.stderr)

    def audit_extended_round(self, task, number):
        self.write_json(self.task, dict(task, send_backs=number))
        refused = self.launch()
        self.assertEqual(refused.returncode, 4, refused.stderr)
        self.assertIn("repair_rounds_exhausted", json.loads(refused.stdout)["escalation_reasons"])
        return refused

    def set_standing_repair(self, approval):
        profile = json.loads(self.profile.read_text())
        profile.pop("standing_repair_approval", None)
        if approval is not None:
            profile["standing_repair_approval"] = approval
        self.write_json(self.profile, profile)

    def standing_repair(self, number=4, *, predecessor=True, max_round=5):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.repair_event_at = int((now - timedelta(days=1)).timestamp() * 1000)
        text = "Cho sửa cổng"
        self.owner_repair_comment(event="e15021", at=self.repair_event_at, text=text)
        self.repair_approval = {"item": 12, "event": "e15021", "repo": "id:fixture", "lineages": ["T-original", "other"],
                                "text_sha256": sha256(text.encode()).hexdigest(), "max_round": max_round,
                                "until": (now + timedelta(days=1)).isoformat()}
        self.set_standing_repair(self.repair_approval)
        task = {"id": "T-repair", "lineage": "T-original", "role": "implement", "tier": "S", "high_risk": True,
                "send_backs": number}
        self.write_json(self.task, task)
        if predecessor and number >= 4:
            self.seed_repair_claim(number - 1, task)
        return task

    def seed_repair_claim(self, number, task, *, item=12):
        claim = self.repair_claim(number, lineage=task["lineage"], item=item)
        claim.parent.mkdir(parents=True, exist_ok=True)
        self.write_json(claim, {"task": task["id"]})
        claim.chmod(0o600)
        return claim

    def assert_standing_repair_start(self, number):
        binding = {key: self.repair_approval[key] for key in ("item", "event", "text_sha256", "until")}
        binding["round"] = number
        before = len(self.starts())
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn(f"standing_repair_approval=12/e15021 round {number} until {binding['until']}; {self.OPUS}",
                      preview.stderr)
        self.assertIn("--agent claude --model claude-opus-5-6", preview.stdout)
        self.assertFalse(self.repair_claim(number).exists())
        self.assertEqual(len(self.starts()), before)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipt = json.loads(result.stdout.splitlines()[-1])["result"]
        self.assertEqual(receipt["standing_repair_approval"], binding)
        attempt, started = self.records("ORCA_LEDGER")[-2:]
        self.assertEqual((attempt["dispatch_event"], started["dispatch_event"]), ("dispatch_attempt", "dispatch"))
        self.assertEqual(started["model_launched"], self.OPUS)
        has_high_risk = json.loads(self.task.read_bytes()).get("high_risk", False)
        for row in (attempt, started):
            self.assertEqual(row["standing_repair_approval"], binding)
            self.assertEqual(row["repair_round"], number)
            self.assertEqual("high_risk" in row["risk_flags"], has_high_risk)
            self.assertIn("repair_rounds_exhausted", row["risk_flags"])
            self.assertNotIn("owner_ref", row)
            self.assertNotIn("decision_id", row)
        self.assertEqual(len(self.starts()), before + 1)

    def test_standing_repair_starts_round_four(self):
        self.standing_repair()
        self.assert_standing_repair_start(4)

    def test_standing_repair_starts_round_five(self):
        task = self.standing_repair(5)
        self.write_json(self.task, dict(task, high_risk=False))
        self.assert_standing_repair_start(5)

    def test_standing_repair_starts_only_named_lineages_exactly(self):
        task = self.standing_repair()
        for lineage in ("t-original", "T-original ", "T-origina\u217c", "T-original-sibling"):
            with self.subTest(lineage=lineage):
                candidate = dict(task, lineage=lineage)
                self.seed_repair_claim(3, candidate)
                self.write_json(self.task, candidate)
                self.assert_standing_refused(4, "--dry-run")
        candidate = dict(task, lineage="other")
        self.seed_repair_claim(3, candidate)
        self.write_json(self.task, candidate)
        self.assertEqual(self.launch("--dry-run").returncode, 0)

    def test_standing_repair_stops_above_configured_round(self):
        task = self.standing_repair(5, max_round=4)
        self.assert_standing_refused(4, "--dry-run")
        self.set_standing_repair(dict(self.repair_approval, max_round=5))
        self.seed_repair_claim(5, task)
        self.write_json(self.task, dict(task, send_backs=6))
        self.assert_standing_refused(4, "--dry-run")

    def test_standing_repair_requires_exact_profile_fields(self):
        self.standing_repair()
        approval = self.repair_approval
        changes = ({"item": True}, {"event": "event_42"}, {"text_sha256": "a" * 63}, {"repo": "fixture"},
                   {"lineages": "T-original"}, {"lineages": []}, {"lineages": ["T-original", " "]},
                   {"lineages": ["T-original", 7]}, {"lineages": ["T-original", "T-original"]},
                   {"lineages": ["T-original", *map(str, range(20))]}, {"max_round": 3}, {"max_round": 6},
                   {"max_round": 5.0}, {"until": "2999-12-31T23:59:00"}, {"until": "2026-02-30T23:59:00+00:00"},
                   {"until": "2999-12-31T23:59:00+00:60"}, {"extra": True})
        for value in (None, [], *({k: v for k, v in approval.items() if k != key} for key in approval),
                      *(dict(approval, **change) for change in changes)):
            with self.subTest(approval=value):
                self.set_standing_repair(value)
                self.assert_standing_refused(4, "--dry-run")

    def test_standing_repair_is_scoped_to_item_repo_role_and_positive_round(self):
        task = self.standing_repair()
        self.seed_repair_claim(3, task, item=13)
        self.assert_standing_refused(4, "--dry-run", "--item", "13")
        profile = json.loads(self.profile.read_text())
        profile["repos"].append(dict(profile["repos"][0], orca_repo="id:other"))
        self.write_json(self.profile, profile)
        self.assert_standing_refused(4, "--dry-run", "--repo", "id:other")
        for change in ({"role": "plan"}, {"send_backs": 0}):
            with self.subTest(change=change):
                self.write_json(self.task, dict(task, **change))
                self.assert_standing_refused(4, "--dry-run")

    def test_standing_repair_refuses_owner_only_flags_and_other_reasons(self):
        task = self.standing_repair()
        for tag in ("new_permission", "prod", "waive_review"):
            with self.subTest(tag=tag):
                self.write_json(self.task, dict(task, tags=[tag]))
                self.assert_standing_refused(4, "--dry-run")
        for change in ({"budget_exceeded": True}, {"context_tokens": 2_000_000}):
            with self.subTest(change=change):
                self.write_json(self.task, dict(task, **change))
                self.assert_standing_refused(4, "--dry-run")
        self.write_json(self.task, task)
        self.env["FIXTURE_OTHER_OWNER_REASON"] = "unexpected_owner_reason"
        self.assert_standing_refused()
        self.env.pop("FIXTURE_OTHER_OWNER_REASON")
        self.env["FIXTURE_ROUTE_REFUSAL"] = "budget_exceeded"
        result = self.assert_standing_refused(2)
        self.assertIn("budget_exceeded", result.stderr)

    def test_standing_repair_blocks_restricted_current_and_historical_tags(self):
        task = self.standing_repair()
        for tag in ("data_migration", "data_deletion", "deploy", "publishing", "credentials", "payments"):
            with self.subTest(tag=tag):
                self.write_json(self.task, dict(task, tags=[tag]))
                self.assert_standing_refused(4, "--dry-run")
        for match in (dict(id="old-task"), dict(lineage="old-lineage")):
            with self.subTest(match=match):
                self.write_json(self.task, dict(task, tags=["payments"], **match))
                self.assert_standing_refused()
                self.write_json(self.task, task)
                self.assert_standing_refused(4, "--dry-run")
                Path(self.env["ROUTE_LOG"]).unlink()

    def test_standing_repair_event_must_be_current_and_within_fourteen_days(self):
        self.standing_repair()
        event = datetime.fromtimestamp(self.repair_event_at / 1000, timezone.utc)
        for until, code in ((event.isoformat(), 4), ((event + timedelta(days=14)).isoformat(), 0),
                            ((event + timedelta(days=14, seconds=1)).isoformat(), 4)):
            with self.subTest(until=until):
                self.set_standing_repair(dict(self.repair_approval, until=until))
                self.assertEqual(self.launch("--dry-run").returncode, code)
        self.set_standing_repair(self.repair_approval)
        original = json.loads(self.env["FAKE_OWNER_EVENTS"])[0]
        for event in ([], [dict(original, at=None)], [dict(original, at=True)], [dict(original, at=original["at"] + 3 * DAY * 1000)],
                      [dict(original, actor={"kind": "bot"})], [dict(original, kind="status")],
                      [dict(original, data={"text": "Changed"})]):
            with self.subTest(event=event):
                self.env["FAKE_OWNER_EVENTS"] = json.dumps(event)
                self.assert_standing_refused(4, "--dry-run")
        self.env["FAKE_OWNER_EVENTS"] = json.dumps([original])
        self.env["FAKE_ITEM_EVENT"] = "wrong-item"
        self.assert_standing_refused(4, "--dry-run")

    def test_standing_repair_checks_comment_and_expiry_again_before_start(self):
        self.standing_repair()
        edit = self.root / "edit-owner-after"
        edit.touch()
        result = self.assert_standing_refused()
        self.assertIn("could not be confirmed again", result.stderr)
        self.assertFalse(self.repair_claim(4).exists())
        edit.unlink()
        Path(self.env["OWNER_CALLS"]).unlink()
        self.env["FIXTURE_OWNER_EXPIRES"] = self.repair_approval["until"]
        result = self.assert_standing_refused()
        self.assertIn("approval ends at", result.stderr)
        self.assertEqual(self.records("OWNER_CALLS"), [12, 12])
        self.assertFalse(self.repair_claim(4).exists())

    def test_standing_repair_refuses_event_spent_on_single_round_receipt(self):
        task = self.standing_repair()
        self.set_standing_repair(None)
        self.audit_extended_round(task, 4)
        click = "Duyệt thêm một vòng"
        self.owner_repair_comment(event="e15021")
        receipt = self.record_decision("--owner-ref", "e15021", selector=self.OPUS)
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        self.set_standing_repair(dict(self.repair_approval, text_sha256=sha256(click.encode()).hexdigest()))
        self.assert_standing_refused(4, "--dry-run")
        result = self.assert_standing_refused(9, "--decision", json.loads(receipt.stdout)["id"])
        self.assertIn("standing_repair_approval", result.stderr)

    def test_standing_repair_reserves_event_and_supports_single_round_clicks(self):
        task = self.standing_repair()
        refused = self.record_decision("--owner-ref", "e15021", selector=self.OPUS)
        self.assertIn("standing_repair_approval", refused.stderr)
        self.assert_standing_repair_start(4)
        self.write_json(self.task, dict(task, send_backs=5))
        self.assert_standing_repair_start(5)
        self.write_json(self.task, dict(task, send_backs=6))
        self.assertEqual(self.launch().returncode, 4)
        self.owner_repair_comment(event="e15021")
        self.set_standing_repair(None)
        refused = self.record_decision("--owner-ref", "e15021", selector=self.OPUS)
        self.assertIn("already claimed", refused.stderr)
        self.set_standing_repair(self.repair_approval)
        self.owner_repair_comment()
        decision = self.approved(selector=self.OPUS)
        started = self.launch("--decision", decision)
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["repair_round"], row["owner_ref"]), (6, "event_42"))
        self.assertNotIn("standing_repair_approval", row)

    def test_single_round_click_still_overrides_listed_standing_repair(self):
        task = self.standing_repair()
        self.set_standing_repair(None)
        self.audit_extended_round(task, 4)
        standing_event = json.loads(self.env["FAKE_OWNER_EVENTS"])[0]
        self.owner_repair_comment()
        self.env["FAKE_OWNER_EVENTS"] = json.dumps([standing_event, *json.loads(self.env["FAKE_OWNER_EVENTS"])])
        self.set_standing_repair(self.repair_approval)
        decision = self.approved(selector=self.OPUS)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["repair_round"], row["owner_ref"]), (4, "event_42"))
        self.assertNotIn("standing_repair_approval", row)

    def test_standing_repair_removal_requires_fresh_approval_next_round(self):
        task = self.standing_repair()
        self.assert_standing_repair_start(4)
        self.set_standing_repair(None)
        self.audit_extended_round(task, 5)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(self.repair_claim(5).exists())

    def test_standing_repair_requires_claimed_predecessor_on_same_task(self):
        task = self.standing_repair(predecessor=False)
        self.seed_repair_claim(2, task)
        refused = self.assert_standing_refused()
        self.assertIn("claimed predecessor", refused.stderr)
        claim = self.seed_repair_claim(3, dict(task, id="renamed"))
        refused = self.assert_standing_refused(4, "--dry-run")
        self.assertIn("same task and lineage", refused.stderr)
        claim.write_bytes(b"dispatch preflight v2\n")
        refused = self.assert_standing_refused()
        self.assertIn("still in preflight", refused.stderr)
        self.assertFalse(self.repair_claim(4).exists())

    def test_standing_repair_is_single_use_under_concurrent_starts(self):
        self.standing_repair()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch(), range(2)))
        self.assertEqual(sorted(result.returncode for result in results), [0, 7],
                         [result.stdout + result.stderr for result in results])
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(json.loads(self.repair_claim(4).read_bytes()), {"task": "T-repair"})

    def test_standing_repair_waits_for_quota_without_spending_the_round_or_switching(self):
        self.standing_repair()
        self.write_json(self.env["USAGE"], usage(anthropic=(.99, .99, 6 * DAY)))
        self.assert_standing_refused(5)
        self.write_json(self.env["USAGE"], self.native_usage())
        self.env["FIXTURE_QUOTA_TARGET"] = "devin/claude-opus-5-6:high"
        self.assert_standing_refused(5)
        self.assertFalse(self.repair_claim(4).exists())
        self.assertFalse((self.root / ".conductor/route-decisions").exists())

    def test_standing_repair_frees_preflight_but_keeps_accepted_round(self):
        self.standing_repair()
        self.env["FAKE_OPEN_CLAUDE"] = "1"
        refused = self.assert_standing_refused(2, "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"])
        self.assertIn("no open Claude agent", refused.stderr)
        self.assertFalse(self.repair_claim(4).exists())
        self.env.pop("FAKE_OPEN_CLAUDE")
        self.env["FAKE_START_STATE"] = "outcome_unknown"
        result = self.launch()
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn('"standing_repair_approval"', result.stdout)
        self.assertTrue(self.repair_claim(4).exists())
        self.assertEqual([row["dispatch_event"] for row in self.records("ORCA_LEDGER")][-2:],
                         ["dispatch_attempt", "dispatch"])
        self.assertEqual(self.launch().returncode, 7)
        self.assertEqual(len(self.starts()), 1)
        before = self.records("CALLS")
        result = self.retry("--rate-limited")
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("standing repair approval prohibits handoff", result.stderr)
        self.assertEqual(self.records("CALLS"), before)

    def test_standing_repair_and_standing_run_precedence(self):
        task = self.standing_repair(1)
        self.write_json(self.task, {key: value for key, value in task.items() if key != "id"})
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn("standing_repair_approval=12/e15021 round 1", preview.stderr)
        self.set_standing_run(dict({k: self.repair_approval[k] for k in ("item", "event", "text_sha256", "repo", "until")},
                                   roles=["implement"]))
        for number in (1, 2, 3, 4):
            with self.subTest(number=number):
                self.write_json(self.task, dict(task, send_backs=number))
                result = self.launch()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                row = self.records("ORCA_LEDGER")[-1]
                self.assertIn("standing_run_approval" if number < 4 else "standing_repair_approval", row)
                self.assertNotIn("standing_repair_approval" if number < 4 else "standing_run_approval", row)
                self.assertEqual(row["model_launched"], SONNET if number == 1 else self.OPUS)

    def set_standing_delivery(self, approval):
        profile = json.loads(self.profile.read_text())
        if approval is None:
            profile.pop("standing_delivery_approval", None)
        else:
            profile["standing_delivery_approval"] = approval
        self.write_json(self.profile, profile)

    def standing_delivery(self, number=6, *, predecessor=True, grant_item=527, **task_changes):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.delivery_event_at = now - timedelta(days=1)
        text = "Sửa cổng, không giới hạn vòng đến khi có video"
        self.owner_repair_comment(event="e16159", at=int(self.delivery_event_at.timestamp() * 1000), text=text)
        self.env["FAKE_STANDING_OWNER_ITEM"] = str(grant_item)
        self.env["FAKE_DELIVERY_ITEM"] = "{}"
        self.delivery_approval = {"item": grant_item, "event": "e16159", "items": [12, 511],
                                  "text_sha256": sha256(text.encode()).hexdigest(),
                                  "until": (now + timedelta(days=1)).isoformat()}
        self.set_standing_delivery(self.delivery_approval)
        task = {"id": "T-delivery", "lineage": "new-video-cut", "role": "implement", "tier": "S", "send_backs": number}
        task.update(task_changes)
        self.write_json(self.task, task)
        if predecessor and number:
            self.seed_delivery_round(number - 1, task)
        return task

    def seed_delivery_round(self, number, task, *, item=12, outcome="send_back", **changes):
        """A round that really ran: its claim, its launch row and, unless outcome is None, its final outcome."""
        if number:
            self.seed_repair_claim(number, task, item=item)
        row = dict(ts="2026-12-22T00:00:00Z", company="personal", item=item, dispatch=f"ctx_seed_{item}_{number}",
                   dispatch_event="dispatch", role="implement", lineage=task["lineage"], quota_task=task["id"],
                   task=f"task_seed_{item}_{number}", model_requested=SONNET, model_launched=SONNET, model_actual="unknown",
                   provider="anthropic", attempt=1, outcome="pending", **({"repair_round": number} if number else {}))
        row.update(changes)
        rows = [row]
        if outcome is not None:
            rows.append(dict(row, ts="2026-12-22T01:00:00Z", event_type="verdict", dispatch_event="result", outcome=outcome,
                             run_status="succeeded", dispatch_status="completed", completed_at="2026-12-22T00:30:00Z"))
        with open(self.env["ORCA_LEDGER"], "a", encoding="utf-8") as ledger_file:
            ledger_file.writelines(json.dumps(entry) + "\n" for entry in rows)
        return row

    def close_delivery_run(self, row):
        self.env["FAKE_RECOVERY_SHOWS"] = json.dumps({row["dispatch"]: {"dispatch": {
            "id": row["dispatch"], "taskId": row["task"], "status": "completed",
            "completedAt": datetime.now(timezone.utc).isoformat()}, "worker": {"state": "succeeded"}}})
        result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "bin/ledger-append"), "result",
                                 "--profile", "personal", "--dispatch", row["dispatch"], "--outcome", "send_back",
                                 "--evidence", "review:video-check"], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_delivery_approval_covers_later_rounds_and_other_covered_items(self):
        task = self.standing_delivery()
        before = set(self.root.rglob("*"))
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn("standing_delivery_approval=527/e16159 round 6", preview.stderr)
        self.assertIn(self.OPUS, preview.stderr)
        self.assertEqual(set(self.root.rglob("*")) - before, {Path(self.env["OWNER_CALLS"])})
        self.assertEqual(self.records("OWNER_CALLS"), [527, 12])
        self.assertEqual(self.starts(), [])
        for item, number in ((12, 6), (12, 7), (511, 120)):
            with self.subTest(item=item, round=number):
                if item == 511:
                    task = dict(task, id="video-export", lineage="another-video")
                    self.seed_delivery_round(number - 1, task, item=item)
                self.write_json(self.task, dict(task, send_backs=number))
                self.env["FAKE_START_IDS"] = json.dumps(dict(dispatchId=f"ctx_delivery_{number}"))
                result = self.launch("--item", str(item))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                expected = dict(self.delivery_approval, round=number)
                self.assertEqual(json.loads(result.stdout.splitlines()[-1])["result"]["standing_delivery_approval"], expected)
                attempt, opened = self.records("ORCA_LEDGER")[-2:]
                self.assertEqual((attempt["dispatch_event"], opened["dispatch_event"]), ("dispatch_attempt", "dispatch"))
                self.assertEqual(opened["model_launched"], self.OPUS)
                for row in (attempt, opened):
                    self.assertEqual(row["standing_delivery_approval"], expected)
                    self.assertEqual((row["item"], row["lineage"], row["repair_round"]), (item, task["lineage"], number))
                    self.assertIn("repair_rounds_exhausted", row["risk_flags"])
                    self.assertNotIn("owner_ref", row)
                    self.assertNotIn("decision_id", row)
                self.close_delivery_run(opened)
        self.assertEqual(len(self.starts()), 3)
        self.assertEqual(self.records("OWNER_CALLS")[-4:], [527, 511, 527, 511])

    def test_delivery_approval_is_for_covered_implement_repairs_with_owner_escalation_only(self):
        task = self.standing_delivery()
        self.assert_standing_refused(4, "--dry-run", "--item", "13")
        for change in ({"role": "plan"}, {"role": "review", "writer_model": SONNET, "high_risk": True},
                       {"send_backs": 0, "high_risk": True}, {"budget_exceeded": True}, {"context_tokens": 2_000_000}):
            with self.subTest(change=change):
                self.write_json(self.task, dict(task, **change))
                self.assert_standing_refused(4, "--dry-run")
        self.write_json(self.task, dict(task, send_backs=1))
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertNotIn("standing_delivery_approval", preview.stderr)
        self.seed_delivery_round(0, task)
        self.write_json(self.task, dict(task, send_backs=1, high_risk=True))
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn(f"round 1 until {self.delivery_approval['until']}; {SONNET}", preview.stderr)
        self.assertEqual(self.starts(), [])

    def test_delivery_approval_never_overrides_owner_only_flags_or_route_refusal(self):
        task = self.standing_delivery()
        for tag in ("new_permission", "prod", "waive_review"):
            with self.subTest(tag=tag):
                self.write_json(self.task, dict(task, tags=[tag]))
                self.assert_standing_refused(4)
        self.write_json(self.task, task)
        self.assert_standing_refused(4, "--dry-run")  # Inherited prod and same-lineage new_permission.
        Path(self.env["ROUTE_LOG"]).unlink()
        self.env["FIXTURE_OTHER_OWNER_REASON"] = "unexpected_owner_reason"
        self.assert_standing_refused()
        self.env.pop("FIXTURE_OTHER_OWNER_REASON")
        self.env["FIXTURE_ROUTE_REFUSAL"] = "budget_exceeded"
        self.assert_standing_refused(2)
        self.env.pop("FIXTURE_ROUTE_REFUSAL")
        self.env["FIXTURE_ROUTE_SELECTOR"] = SONNET
        self.assert_standing_refused()

    def test_delivery_approval_cannot_clear_restricted_tags_or_scope(self):
        task = self.standing_delivery()
        for tag in ("data_migration", "data_deletion", "deploy", "publishing", "credentials", "payments"):
            with self.subTest(tag=tag):
                self.write_json(self.task, dict(task, tags=[tag]))
                self.assert_standing_refused(4, "--dry-run")
        self.write_json(self.task, dict(task, id="old-task", tags=["publishing"]))
        self.assert_standing_refused()
        self.write_json(self.task, task)
        self.assert_standing_refused(4, "--dry-run")
        Path(self.env["ROUTE_LOG"]).unlink()
        self.assert_standing_refused(10, "--dry-run", "--repo", "id:other")
        self.write_json(self.task, dict(task, scope=[]))
        self.assert_standing_refused(2, "--dry-run")
        self.write_json(self.task, task)
        profile = json.loads(self.profile.read_text())
        self.write_json(self.profile, dict(profile, providers_allowed=["openai-codex"]))
        self.assert_standing_refused(2, "--dry-run")

    def test_delivery_approval_requires_verified_owner_comment_within_fourteen_days(self):
        self.standing_delivery()
        for until, expected in ((self.delivery_event_at.isoformat(), 4),
                                ((self.delivery_event_at + timedelta(days=14)).isoformat(), 0),
                                ((self.delivery_event_at + timedelta(days=14, seconds=1)).isoformat(), 4),
                                ("2026-02-30T00:00:00+00:00", 4)):
            with self.subTest(until=until):
                self.set_standing_delivery(dict(self.delivery_approval, until=until))
                result = self.launch("--dry-run")
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.set_standing_delivery(self.delivery_approval)
        [event] = json.loads(self.env["FAKE_OWNER_EVENTS"])
        for events in ([], [dict(event, actor={"kind": "bot"})], [dict(event, kind="status")],
                       [dict(event, at=None)], [dict(event, at=True)],
                       [dict(event, at=event["at"] + 3 * DAY * 1000)], [dict(event, data={"text": "Edited"})]):
            with self.subTest(events=events):
                self.env["FAKE_OWNER_EVENTS"] = json.dumps(events)
                self.assert_standing_refused(4, "--dry-run")
        self.env["FAKE_OWNER_EVENTS"] = json.dumps([event])
        self.env["FAKE_STANDING_OWNER_ITEM"] = "12"
        self.assert_standing_refused(4, "--dry-run")

    def test_delivery_approval_stops_when_key_is_removed_or_item_state_is_closed_or_unknown(self):
        self.standing_delivery()
        for status in ("done", "canceled", None, "unreadable", "unrecognized", True):
            with self.subTest(status=status):
                self.env["FAKE_DELIVERY_ITEM"] = json.dumps({"12": status})
                self.assert_standing_refused(4, "--dry-run")
        self.env["FAKE_DELIVERY_ITEM"] = json.dumps({"527": "done", "12": "waiting"})
        self.assertEqual(self.launch("--dry-run").returncode, 0)  # Only the covered item's state governs.
        self.set_standing_delivery(None)
        self.assert_standing_refused(4, "--dry-run")

    def test_delivery_approval_rechecks_item_when_setup_is_done(self):
        self.standing_delivery()
        for status in ("done", "canceled", "unreadable"):
            with self.subTest(status=status):
                self.env["FAKE_DELIVERY_AFTER_CREATE"] = json.dumps({"12": status})
                result = self.assert_standing_refused()
                self.assertIn("covered item 12", result.stderr)
                self.assertFalse(self.repair_claim(6, lineage="new-video-cut").exists())
                self.assertEqual(self.records("OWNER_CALLS")[-4:], [527, 12, 527, 12])
                Path(self.env["CALLS"]).unlink()

    def test_delivery_approval_rechecks_comment_profile_and_time_during_setup(self):
        self.standing_delivery()
        edit = self.root / "edit-owner-after"
        edit.touch()
        self.assertIn("comment could not be confirmed again", self.assert_standing_refused().stderr)
        edit.unlink()
        self.env["FAKE_REMOVE_DELIVERY_GRANT"] = "1"
        self.assertIn("removed or changed", self.assert_standing_refused().stderr)
        self.env.pop("FAKE_REMOVE_DELIVERY_GRANT")
        self.set_standing_delivery(self.delivery_approval)
        Path(self.env["OWNER_CALLS"]).unlink()
        self.env.update(FIXTURE_OWNER_EXPIRES=self.delivery_approval["until"], FIXTURE_OWNER_EXPIRES_AT_CALL="4")
        self.assertIn("ended during preparation", self.assert_standing_refused().stderr)
        self.assertFalse(self.repair_claim(6, lineage="new-video-cut").exists())

    def test_delivery_approval_needs_launch_margin(self):
        self.standing_delivery()
        self.set_standing_delivery(dict(self.delivery_approval,
                                       until=(datetime.now(timezone.utc).replace(microsecond=0)
                                              + timedelta(seconds=90)).isoformat()))
        result = self.assert_standing_refused()
        self.assertIn("standing delivery approval ends at", result.stderr)
        self.assertFalse((self.root / ".conductor/route-decisions").exists())

    def test_delivery_approval_and_owner_receipt_cannot_share_the_comment(self):
        task = self.standing_delivery(grant_item=12)
        self.set_standing_delivery(None)
        self.audit_extended_round(task, 6)
        self.owner_repair_comment(event="e16159")
        result = self.record_decision("--owner-ref", "e16159", selector=self.OPUS)
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)["id"]
        [owner] = json.loads(self.env["FAKE_OWNER_EVENTS"])
        owner["at"] = int(self.delivery_event_at.timestamp() * 1000)
        self.env["FAKE_OWNER_EVENTS"] = json.dumps([owner])
        self.set_standing_delivery(dict(self.delivery_approval, text_sha256=sha256(owner["data"]["text"].encode()).hexdigest()))
        self.assert_standing_refused(4, "--dry-run")
        result = self.assert_standing_refused(9, "--decision", receipt)
        self.assertIn("standing_delivery_approval", result.stderr)

    def test_delivery_approval_reserves_grant_on_its_own_item_after_use(self):
        self.standing_delivery()
        self.write_json(self.task, {"id": "grant-item-audit", "role": "implement", "tier": "S", "high_risk": True})
        audited = self.launch("--item", "527")
        self.assertEqual(audited.returncode, 4, audited.stderr)
        refused = self.record_decision("--item", "527", "--owner-ref", "e16159", "--dry-run")
        self.assertIn("standing_delivery_approval", refused.stderr)
        self.write_json(self.task, {"id": "T-delivery", "lineage": "new-video-cut", "role": "implement", "send_backs": 6})
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.set_standing_delivery(None)
        self.write_json(self.task, {"id": "grant-item-audit", "role": "implement", "tier": "S", "high_risk": True})
        refused = self.record_decision("--item", "527", "--owner-ref", "e16159")
        self.assertIn("already claimed", refused.stderr)

    def test_delivery_approval_checks_previous_claim_and_previous_writer_verdict(self):
        task = self.standing_delivery(predecessor=False)
        self.seed_repair_claim(5, dict(task, lineage="other-cut"))
        self.assertIn("claimed predecessor", self.assert_standing_refused(4, "--dry-run").stderr)
        claim = self.seed_repair_claim(5, dict(task, id="renamed"))
        self.assertIn("same task and lineage", self.assert_standing_refused(4, "--dry-run").stderr)
        claim.write_bytes(b"dispatch preflight v2\n")
        self.assertIn("still in preflight", self.assert_standing_refused(4, "--dry-run").stderr)
        self.seed_repair_claim(5, task)
        row = self.outcome_predecessor(lineage=task["lineage"], quota_task=task["id"], repair_round=5)
        self.env.pop("CONDUCTOR_REQUIRE_OUTCOME_FROM")
        self.write_json(self.task, task)
        refused = self.assert_standing_refused(2, "--dry-run")
        self.assertIn("ended implement dispatch ctx_prev has no final outcome", refused.stderr)
        states = json.loads(self.env["FAKE_RECOVERY_SHOWS"])
        states["ctx_prev"]["dispatch"]["status"] = "running"
        self.env["FAKE_RECOVERY_SHOWS"] = json.dumps(states)
        self.assertIn("previous writer ctx_prev is still active", self.assert_standing_refused(2).stderr)
        self.env["FAKE_RECOVERY_SHOWS"] = "{}"
        self.assertIn("Orca status unavailable", self.assert_standing_refused(2).stderr)
        self.close_delivery_run(row)
        self.assertEqual(self.launch("--dry-run").returncode, 0)
        pending = dict(row, dispatch=None, dispatch_event="dispatch_attempt")
        Path(self.env["ORCA_LEDGER"]).write_text(json.dumps(pending) + "\n", encoding="utf-8")
        self.assertIn("previous repair round 5 of lineage 'new-video-cut' has no confirmed launch",
                      self.assert_standing_refused(2, "--dry-run").stderr)

    def test_delivery_approval_needs_a_launch_of_the_previous_round_not_only_its_claim(self):
        task = self.standing_delivery(3, predecessor=False)
        self.env["FAKE_START_TIMEOUT"] = "1"
        lost = self.launch()                                    # ordinary round 3: started, but its receipt is lost
        self.assertEqual(lost.returncode, 7, lost.stdout + lost.stderr)
        self.env.pop("FAKE_START_TIMEOUT")
        self.assertTrue(self.repair_claim(3, lineage=task["lineage"]).exists())
        self.assertFalse(Path(self.env["ORCA_LEDGER"]).exists())
        self.write_json(self.task, dict(task, send_backs=4))
        for ledger_state in ("missing", "refusal row only"):
            with self.subTest(ledger=ledger_state):
                refused = self.launch()
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertIn("previous repair round 3 of lineage 'new-video-cut' has no confirmed launch", refused.stderr)
                self.assertEqual(len(self.starts()), 1)
                self.assertFalse(self.repair_claim(4, lineage=task["lineage"]).exists())
        for change in ({"item": 511}, {"lineage": "other-cut"}, {"company": "other"}, {"repair_round": 2}, {"role": "review"}):
            with self.subTest(change=change):
                Path(self.env["ORCA_LEDGER"]).unlink()
                self.seed_delivery_round(3, task, **change)
                self.assertIn("has no confirmed launch", self.launch("--dry-run").stderr)
        Path(self.env["ORCA_LEDGER"]).unlink()
        self.seed_delivery_round(3, task)
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)

    def test_delivery_approval_does_not_cover_first_work_labelled_as_a_repair(self):
        task = self.standing_delivery(0, high_risk=True)
        self.assert_standing_refused(4)
        for number in (1, 2, 3):
            with self.subTest(number=number):
                self.write_json(self.task, dict(task, id=f"T{number}", lineage=f"never-started-{number}", send_backs=number))
                refused = self.assert_standing_refused(2)
                self.assertIn(f"previous repair round {number - 1} of lineage 'never-started-{number}' has no confirmed launch",
                              refused.stderr)
                self.assertFalse(self.repair_claim(number, lineage=f"never-started-{number}").exists())
        self.write_json(self.task, dict(task, send_backs=1))
        row = self.seed_delivery_round(0, task, outcome=None)
        self.env["FAKE_RECOVERY_SHOWS"] = json.dumps({row["dispatch"]: {
            "dispatch": {"id": row["dispatch"], "taskId": row["task"], "status": "running"}}})
        self.assertIn(f"previous writer {row['dispatch']} is still active", self.assert_standing_refused(2).stderr)
        self.close_delivery_run(row)
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["standing_delivery_approval"]["round"], 1)

    def test_delivery_approval_needs_every_writer_of_the_previous_round_ended_except_a_replaced_one(self):
        task = self.standing_delivery(1, predecessor=False, high_risk=True)
        self.seed_delivery_round(0, task, outcome=None, dispatch="ctx_first")
        self.seed_delivery_round(0, task, dispatch="ctx_second", ts="2026-12-23T00:00:00Z")
        self.env["FAKE_RECOVERY_SHOWS"] = "{}"
        self.assertIn("previous dispatch ctx_first", self.assert_standing_refused(2, "--dry-run").stderr)
        Path(self.env["ORCA_LEDGER"]).unlink()
        self.seed_delivery_round(0, task, outcome=None, dispatch="ctx_first")
        self.seed_delivery_round(0, task, dispatch="ctx_second", ts="2026-12-23T00:00:00Z", dispatch_event="handoff",
                                 retry_of="ctx_first")
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)

    def test_delivery_approval_refuses_a_round_dispatched_while_the_previous_one_prepares(self):
        task = self.standing_delivery(2, high_risk=True)
        self.race_during_setup(dict(task, send_backs=3))
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        code, stderr = json.loads(Path(self.env["RACE_OUT"]).read_text())
        self.assertEqual(code, 2, stderr)
        self.assertIn("previous repair round 2 of lineage 'new-video-cut' has no confirmed launch", stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(self.repair_claim(3, lineage=task["lineage"]).exists())
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["repair_round"], 2)

    def race_during_setup(self, task):
        """Dispatch another task on item 12 while the next launch waits for its worktree."""
        later = self.root / "racing-task.json"
        later.write_text(json.dumps(dict(task, scope=["src/fixture.py"])), encoding="utf-8")
        self.env.update(REAL_ORCA=self.env["ORCA"], RACE=str(self.root / "race.json"), RACE_OUT=str(self.root / "race-out"))
        Path(self.env["RACE"]).write_text(json.dumps([
            sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "dispatch", "--profile", "personal", "--item", "12",
            "--task-json", str(later), "--spec-file", str(self.spec), "--repo", "id:fixture"]), encoding="utf-8")
        self.env["ORCA"] = str(self.script("orca-race", '''
import json, os, subprocess, sys
from pathlib import Path
race = Path(os.environ["RACE"])
if sys.argv[1:3] == ["worktree", "create"] and race.exists():
    command = json.loads(race.read_text())
    race.unlink()
    result = subprocess.run(command, capture_output=True, text=True)
    Path(os.environ["RACE_OUT"]).write_text(json.dumps([result.returncode, result.stderr]))
os.execv(sys.executable, [sys.executable, os.environ["REAL_ORCA"], *sys.argv[1:]])
'''))

    def orca_shows(self, *rows, status="running", worker="ready"):
        self.env["FAKE_RECOVERY_SHOWS"] = json.dumps({row["dispatch"]: {
            "dispatch": {"id": row["dispatch"], "taskId": row["task"], "status": status}, "worker": {"state": worker}}
            for row in rows})

    def append_ledger(self, row):
        result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "bin/ledger-append")], input=json.dumps(row),
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def launch_ordinary(self, task, number, *args):
        """A start without the grant's help, on its own worktree and with its own dispatch ID."""
        self.write_json(self.task, dict(task, send_backs=number))
        name = f"ordinary-{len(self.starts())}"
        self.env["FAKE_NEW_WORKTREE"] = f"fixture::{self.root / name}"
        subprocess.run(["git", "init", "-q", str(self.root / name)], check=True, env=dict(os.environ, GIT_ALLOW_PROTOCOL="none"))
        self.env["FAKE_START_IDS"] = json.dumps({"dispatchId": f"ctx_{name}", "taskId": f"task_{name}"})
        return self.launch(*args)

    def test_delivery_approval_needs_orca_to_confirm_the_end_behind_a_legacy_verdict(self):
        task = self.standing_delivery(6, predecessor=False)
        row = self.seed_delivery_round(5, task, outcome=None)
        self.orca_shows(row)
        self.append_ledger(dict(row, dispatch_event="core_repair_checkpoint", outcome="send_back"))
        self.assertIn(f"previous writer {row['dispatch']} is still active", self.assert_standing_refused(2).stderr)
        self.assertFalse(self.repair_claim(6, lineage=task["lineage"]).exists())
        self.env["FAKE_RECOVERY_SHOWS"] = "{}"
        self.assertIn("Orca status unavailable", self.assert_standing_refused(2).stderr)
        self.orca_shows(row, status="completed", worker="succeeded")
        started = self.launch()                                 # The old verdict format stays valid once Orca agrees.
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)

    def test_delivery_approval_stops_when_a_sibling_is_audited_with_an_owner_only_tag_during_setup(self):
        task = self.standing_delivery()
        for tag in ("data_deletion", "prod"):
            with self.subTest(tag=tag):
                Path(self.env["ROUTE_LOG"]).unlink(missing_ok=True)
                self.race_during_setup({"id": "sibling", "lineage": "sibling", "role": "implement", "tier": "S",
                                        "send_backs": 0, "tags": [tag]})
                refused = self.assert_standing_refused(4)
                self.env["ORCA"] = self.env["REAL_ORCA"]
                self.assertEqual(json.loads(Path(self.env["RACE_OUT"]).read_text())[0], 4)
                self.assertIn(tag, refused.stderr.splitlines()[-1])
                self.assertFalse(self.repair_claim(6, lineage=task["lineage"]).exists())
                self.assert_standing_refused(4, "--dry-run")

    def test_delivery_approval_waits_for_an_older_writer_that_still_runs(self):
        task = self.standing_delivery(0, predecessor=False)
        self.env["CONDUCTOR_REQUIRE_OUTCOME_FROM"] = "2026-12-01T00:00:00Z"
        opened = []
        for number in (0, 1):
            self.orca_shows(*opened)
            started = self.launch_ordinary(task, number)
            self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
            opened.append(self.records("ORCA_LEDGER")[-1])
        self.close_delivery_run(opened[1])
        self.orca_shows(opened[0])
        refused = self.launch_ordinary(dict(task, high_risk=True), 2)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn(f"previous writer {opened[0]['dispatch']} is still active", refused.stderr)
        self.assertEqual(len(self.starts()), 2)
        self.orca_shows(opened[0], status="completed", worker="succeeded")
        self.env["FAKE_START_IDS"] = json.dumps({"dispatchId": "ctx_round_2"})
        started = self.launch()                                 # Ended long ago: no new verdict is asked for round 0.
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["standing_delivery_approval"]["round"], 2)

    def test_delivery_approval_counts_an_older_claimed_round_whose_receipt_was_lost(self):
        task = self.standing_delivery(0, predecessor=False)
        self.seed_delivery_round(0, task)
        self.env["FAKE_START_TIMEOUT"] = "1"
        self.assertEqual(self.launch_ordinary(task, 1).returncode, 7)
        self.env.pop("FAKE_START_TIMEOUT")
        self.assertEqual(self.launch_ordinary(task, 2).returncode, 0)
        self.close_delivery_run(self.records("ORCA_LEDGER")[-1])
        refused = self.launch_ordinary(dict(task, high_risk=True), 3)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("claimed repair round 1 of lineage 'new-video-cut' has no confirmed launch", refused.stderr)
        self.assertEqual(len(self.starts()), 2)

    def test_delivery_approval_counts_a_first_launch_whose_receipt_was_lost(self):
        task = self.standing_delivery(0, predecessor=False)
        self.assertEqual(self.launch_ordinary(task, 0).returncode, 0)
        self.close_delivery_run(self.records("ORCA_LEDGER")[-1])
        self.env["FAKE_START_TIMEOUT"] = "1"
        self.assertEqual(self.launch_ordinary(task, 0).returncode, 7)
        self.env.pop("FAKE_START_TIMEOUT")
        lost = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((lost["dispatch_event"], lost["dispatch"], lost["outcome"]), ("dispatch_attempt", None, "pending"))
        repair = dict(task, high_risk=True)
        refused = self.launch_ordinary(repair, 1)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn(f"checkpoint_id {lost['checkpoint_id']}", refused.stderr)
        self.assertEqual(len(self.starts()), 2)
        self.assertFalse(self.repair_claim(1, lineage=task["lineage"]).exists())
        found = dict(lost, run_id="00000000-0000-4000-8000-000000000527", dispatch="ctx_found", task="task_found",
                     dispatch_event="dispatch")
        self.append_ledger(found)                               # Found in Orca: now its own end decides.
        self.orca_shows(found)
        self.assertIn("previous writer ctx_found is still active", self.launch().stderr)
        self.close_delivery_run(found)
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)

    def test_delivery_approval_accepts_a_lost_first_launch_recorded_as_never_started(self):
        task = self.standing_delivery(1, high_risk=True)
        lost = dict(self.records("ORCA_LEDGER")[0], dispatch=None, dispatch_event="dispatch_attempt", checkpoint_id="lost")
        self.append_ledger(lost)
        self.append_ledger(dict(lost, dispatch_event="dispatch_refused", outcome="failed", reason="launch_unconfirmed"))
        self.assertIn("checkpoint_id lost", self.assert_standing_refused(2, "--dry-run").stderr)
        self.append_ledger(dict(lost, dispatch_event="dispatch_refused", outcome="failed", worker_started=False))
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)

    def test_delivery_approval_counts_a_handoff_whose_receipt_was_lost(self):
        self.prepare_retry()
        self.release_fixture()
        self.standing_delivery(0, predecessor=False)            # The grant only has to name the item.
        self.env["FAKE_RETRY_RACE"] = "1"
        result = self.retry()
        self.assertEqual(result.returncode, 7, result.stderr)
        old, lost = self.records("ORCA_LEDGER")
        self.assertEqual((lost["dispatch_event"], lost["dispatch"], lost["retry_of"], lost["attempt"]),
                         ("dispatch_attempt", None, old["dispatch"], old["attempt"] + 1))
        Path(self.env["ORCA_LEDGER"]).unlink()
        task = self.standing_delivery(3, high_risk=True)
        self.write_json(self.env["USAGE"], self.native_usage())
        self.append_ledger(dict(lost, lineage=task["lineage"], repair_round=2))
        self.assertIn(f"checkpoint_id {lost['checkpoint_id']}", self.launch("--dry-run").stderr)

    def test_ordinary_first_launch_records_its_attempt_only_on_items_with_a_delivery_grant(self):
        task = self.standing_delivery(0, predecessor=False)
        for item, events in ((12, ["dispatch_attempt", "dispatch"]), (13, ["dispatch"])):
            with self.subTest(item=item):
                before = len(self.records("ORCA_LEDGER"))
                started = self.launch_ordinary(task, 0, "--item", str(item))
                self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
                self.assertEqual([row["dispatch_event"] for row in self.records("ORCA_LEDGER")[before:]], events)

    def test_premature_delivery_request_does_not_block_the_round_before_it(self):
        task = self.standing_delivery(1, high_risk=True)
        for quota in ("available", "exhausted"):
            with self.subTest(quota=quota):
                self.write_json(self.task, dict(task, send_backs=2))
                if quota == "exhausted":                        # A refusal before the predecessor check is no round either.
                    self.write_json(self.env["USAGE"], usage(anthropic=(.99, .99, 6 * DAY)))
                self.assert_standing_refused(2 if quota == "available" else 5)
                self.write_json(self.env["USAGE"], self.native_usage())
                self.assertFalse(self.repair_claim(2, lineage=task["lineage"]).exists())
                audited = [row for row in self.records("ROUTE_LOG") if row["question"] == "model_route"][-1]
                self.assertEqual(audited["task"]["send_backs"], 2)
                self.assertIn("high_risk", audited["risk_flags"])
                self.write_json(self.task, task)
                preview = self.launch("--dry-run")
                self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        self.write_json(self.task, dict(task, send_backs=0))
        self.assertIn("send_backs_decreased", self.launch("--dry-run").stderr)      # Round 1 is claimed: the floor holds.

    def test_premature_delivery_request_keeps_its_risk_and_the_floor_of_other_audits(self):
        task = self.standing_delivery(2, predecessor=False, high_risk=True)
        self.assert_standing_refused(2)
        self.write_json(self.task, {"id": "T-delivery", "lineage": "new-video-cut", "role": "implement", "tier": "S"})
        self.set_standing_delivery(None)
        asked = self.launch("--dry-run")
        self.assertEqual(asked.returncode, 4, asked.stdout + asked.stderr)          # high_risk stays with the item.
        self.write_json(self.task, task)
        self.assert_standing_refused(4)                         # The same round audited without the grant counts as before.
        self.write_json(self.task, dict(task, send_backs=1))
        self.assertIn("send_backs_decreased", self.launch("--dry-run").stderr)

    def test_delivery_approval_ends_at_the_first_close_after_the_comment(self):
        self.standing_delivery()
        [comment] = json.loads(self.env["FAKE_OWNER_EVENTS"])

        def status(number, before, after, **change):
            return dict({"id": f"e{number}", "kind": "status", "actor": {"kind": "bot"}, "at": comment["at"] + number,
                         "data": {"from": before, "to": after}}, **change)

        reopened = status(16201, "done", "in_progress")
        for closed in ("done", "canceled"):
            for paged in (None, "valid"):
                with self.subTest(closed=closed, paged=paged):
                    self.env.pop("FAKE_DELEGATION_PAGE", None)
                    if paged:
                        self.env["FAKE_DELEGATION_PAGE"] = paged
                    self.env["FAKE_OWNER_EVENTS"] = json.dumps(
                        [comment, status(16200, "in_progress", closed), dict(reopened, data={"from": closed, "to": "in_progress"})])
                    self.assert_standing_refused(4, "--dry-run")
        self.env["FAKE_DELEGATION_PAGE"] = "wrong-cursor"
        self.assert_standing_refused(4, "--dry-run")
        self.env.pop("FAKE_DELEGATION_PAGE")
        for unclear in (status(16200, "in_progress", "archived"), status(16200, "in_progress", "waiting", data=None),
                        status(16200, "in_progress", "waiting", id="unclear")):
            with self.subTest(unclear=unclear):
                self.env["FAKE_OWNER_EVENTS"] = json.dumps([comment, unclear])
                self.assert_standing_refused(4, "--dry-run")
        self.env["FAKE_OWNER_EVENTS"] = json.dumps(     # Closed and reopened before the owner agreed: the grant is newer.
            [status(16100, "in_progress", "done"), status(16101, "done", "in_progress"), comment,
             status(16200, "in_progress", "needs_you"), status(16201, "needs_you", "in_progress")])
        preview = self.launch("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)

    def test_delivery_approval_is_off_for_the_whole_item_after_a_restricted_tag(self):
        task = self.standing_delivery()
        self.seed_delivery_round(5, task, item=511)
        self.write_json(self.task, {"id": "sibling", "lineage": "sibling", "role": "implement", "tier": "S",
                                    "tags": ["data_deletion"]})
        self.assert_standing_refused(4)
        self.write_json(self.task, task)
        self.assert_standing_refused(4, "--dry-run")
        preview = self.launch("--dry-run", "--item", "511")     # Another covered item keeps the grant.
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)

    def test_delivery_approval_closes_the_native_terminal_when_the_item_is_done_after_it_opened(self):
        self.plan_task()
        self.plan_usage()
        task = self.standing_delivery(1, high_risk=True, tier="M")
        self.env.update(FAKE_DELIVERY_AFTER_CREATE=json.dumps({"12": "done"}), FIXTURE_TERMINAL_FAULT="none")
        refused = self.launch()
        self.assertEqual(refused.returncode, 4, refused.stdout + refused.stderr)
        self.assertIn("covered item 12 is done", refused.stderr)
        calls = [call["args"][:2] for call in self.records("CALLS")]
        self.assertIn(["terminal", "create"], calls)
        self.assertEqual(calls[-1], ["terminal", "close"])
        self.assertEqual(self.starts(), [])
        self.assertFalse(self.repair_claim(1, lineage=task["lineage"]).exists())
        self.env.pop("FAKE_DELIVERY_AFTER_CREATE")
        self.env.pop("FIXTURE_TERMINAL_FAULT")
        started = self.launch()
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["model_launched"], SOL)

    def test_delivery_approval_respects_quota_pinning_and_disallows_handoff(self):
        self.standing_delivery()
        self.write_json(self.env["USAGE"], usage(anthropic=(.99, .99, 6 * DAY)))
        self.assert_standing_refused(5)
        self.write_json(self.env["USAGE"], self.native_usage())
        for selector in ("devin/claude-opus-5-6:high", SONNET, SOL):
            with self.subTest(selector=selector):
                self.env["FIXTURE_QUOTA_TARGET"] = selector
                self.assert_standing_refused(5)
        self.assertFalse(self.repair_claim(6, lineage="new-video-cut").exists())
        self.assertFalse((self.root / ".conductor/route-decisions").exists())
        self.env.pop("FIXTURE_QUOTA_TARGET")
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        before = self.records("CALLS")
        result = self.retry("--rate-limited")
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("standing delivery approval prohibits handoff", result.stderr)
        self.assertEqual(self.records("CALLS"), before)

    def test_delivery_approval_respects_one_writer_round_claims_and_send_backs(self):
        task = self.standing_delivery()
        self.env["FAKE_OPEN_CLAUDE"] = "1"
        result = self.assert_standing_refused(2, "--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"])
        self.assertIn("no open Claude agent", result.stderr)
        self.assertFalse(self.repair_claim(6, lineage="new-video-cut").exists())
        self.env.pop("FAKE_OPEN_CLAUDE")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch(), range(2)))
        self.assertEqual(sorted(result.returncode for result in results), [0, 7],
                         [result.stdout + result.stderr for result in results])
        self.assertEqual(len(self.starts()), 1)
        [opened] = [row for row in self.records("ORCA_LEDGER")
                    if row.get("dispatch_event") == "dispatch" and row["repair_round"] == 6]
        self.close_delivery_run(opened)
        refused = self.launch()
        self.assertEqual(refused.returncode, 7, refused.stdout + refused.stderr)
        self.assertIn("repair round 6 already claimed", refused.stderr)
        self.seed_repair_claim(3, task)
        for number in (4, 2, 0):
            with self.subTest(number=number):
                self.write_json(self.task, dict(task, send_backs=number))
                refused = self.launch()
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertIn("send_backs_decreased", refused.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_owner_approval_extends_exactly_one_round_and_preserves_opus(self):
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement", "tier": "S"}
        opus = "anthropic/claude-opus-5-6:high"
        for number in (1, 2, 3):
            self.start_repair_round(task, number)
        self.assertEqual([(row["repair_round"], row["model_launched"]) for row in self.records("ORCA_LEDGER")],
                         [(1, SONNET), (2, opus), (3, opus)])
        refused = self.audit_extended_round(task, 4)
        self.assertIn("route-decision record --approver owner --owner-ref", refused.stderr)
        self.owner_repair_comment()
        decision = self.approved(selector=opus)
        preview = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("--agent claude --model claude-opus-5-6", preview.stdout)
        self.assertIn("--effort high", preview.stdout)
        started = self.launch("--decision", decision)
        self.assertEqual(started.returncode, 0, started.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["quota_task"], row["lineage"], row["repair_round"], row["model_launched"], row["owner_ref"]),
                         (task["id"], task["lineage"], 4, opus, "event_42"))
        self.assertEqual(self.launch("--decision", decision).returncode, 9)

        self.audit_extended_round(task, 5)
        reused = self.record_decision("--owner-ref", "event_42", selector=opus)
        self.assertEqual(reused.returncode, 2, reused.stderr)
        self.assertIn("already claimed", reused.stderr)
        self.owner_repair_comment(event="event_43")
        later = self.record_decision("--owner-ref", "event_43", selector=opus)
        self.assertEqual(later.returncode, 0, later.stderr)
        started = self.launch("--decision", json.loads(later.stdout)["id"])
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual([row["repair_round"] for row in self.records("ORCA_LEDGER")], [1, 2, 3, 4, 5])

    def test_extended_round_requires_the_exact_owner_answer(self):
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement"}
        opus = "anthropic/claude-opus-5-6:high"
        self.start_repair_round(task, 3)
        refused = self.audit_extended_round(task, 4)
        for text in ("stop", "Không. Dừng lại, đừng sửa thêm vòng nào.", "Duyệt review",
                     "Answer: Duyệt thêm một vòng", "Duyệt thêm một vòng.", "Duyệt  thêm một vòng"):
            with self.subTest(text=text):
                self.owner_repair_comment(text=text)
                result = self.record_decision("--owner-ref", "event_42", selector=opus)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Duyệt thêm một vòng", result.stderr)
        self.assertIn("Duyệt thêm một vòng", refused.stderr)
        text = " \t" + unicodedata.normalize("NFD", "Duyệt thêm một vòng") + "\n"
        self.owner_repair_comment(text=text)
        decision = self.approved(selector=opus)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)

    def audit_route(self, task, *, status):
        self.write_json(self.task, task)
        audit = subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "model-route",
                                "--task", str(self.task), "--profile", "personal", "--item", "12"],
                               capture_output=True, text=True, env=self.env)
        self.assertEqual(audit.returncode, status, audit.stdout + audit.stderr)
        return json.loads(audit.stdout)

    DESIGN = {"id": "T-design", "lineage": "L-design", "role": "plan", "tier": "S"}
    OPUS55 = "anthropic/claude-opus-5-6:high"

    def test_plan_extra_round_runs_once_on_opus_after_exact_approval(self):
        task = dict(self.DESIGN, send_backs=4)
        asked = self.audit_extended_round(self.DESIGN, 4)
        self.assertEqual(json.loads(asked.stdout)["selector"], self.OPUS55)
        self.assertIn("Duyệt thêm một vòng", asked.stderr)
        self.assertEqual(self.starts(), [])
        # An implement claim on the same lineage is a different round.
        self.seed_repair_claim(4, task)

        for text in ("stop", "Duyệt review"):
            self.owner_repair_comment(text=text)
            refused = self.record_decision("--owner-ref", "event_42", selector=self.OPUS55)
            self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
            self.assertIn("Duyệt thêm một vòng", refused.stderr)
        self.owner_repair_comment()
        for selector in (ASTRA63, "anthropic/claude-fable-5-2:high", SONNET):
            refused = self.record_decision("--owner-ref", "event_42", selector=selector)
            self.assertNotEqual(refused.returncode, 0, selector)
            self.assertIn("mandatory Opus", refused.stderr)

        decision = self.approved(selector=self.OPUS55)
        preview = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("--agent claude --model claude-opus-5-6", preview.stdout)
        self.assertEqual(self.starts(), [])
        started = self.launch("--decision", decision)
        self.assertEqual(started.returncode, 0, started.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["role"], row["quota_task"], row["lineage"], row["repair_round"], row["model_launched"],
                          row["owner_ref"]), ("plan", "T-design", "L-design", 4, self.OPUS55, "event_42"))
        self.assertEqual(self.launch("--decision", decision).returncode, 9)

        self.audit_extended_round(self.DESIGN, 5)
        reused = self.record_decision("--owner-ref", "event_42", selector=self.OPUS55)
        self.assertEqual(reused.returncode, 2, reused.stdout + reused.stderr)
        self.assertIn("already claimed", reused.stderr)
        self.owner_repair_comment(event="event_43")
        later = self.record_decision("--owner-ref", "event_43", selector=self.OPUS55)
        self.assertEqual(later.returncode, 0, later.stderr)
        started = self.launch("--decision", json.loads(later.stdout)["id"])
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual([row["repair_round"] for row in self.records("ORCA_LEDGER")], [4, 5])
        # Lowering send_backs after an approved round does not reopen the ordinary route.
        self.write_json(self.task, dict(self.DESIGN, send_backs=3))
        lowered = self.launch()
        self.assertEqual(lowered.returncode, 2, lowered.stdout + lowered.stderr)
        self.assertIn("send_backs_decreased", lowered.stderr)
        self.assertEqual(len(self.starts()), 2)

    def test_plan_extra_round_needs_an_approval_given_after_the_gate_asks(self):
        task = dict(self.DESIGN, send_backs=4)
        early = time.time_ns() // 1_000_000 - 60_000
        self.write_json(self.task, task)
        refused = self.launch()
        self.assertEqual(refused.returncode, 4, refused.stdout + refused.stderr)
        self.assertNotIn("worker-start", refused.stdout)
        self.owner_repair_comment(at=early)
        result = self.record_decision("--owner-ref", "event_42", selector=self.OPUS55)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("newer than the gate's question", result.stderr)

    def test_plan_first_governed_round_needs_no_claim_and_old_receipts_stay_refused(self):
        # A live lineage ran send_backs 4 before the gate governed plan work: no round 4 claim can exist.
        self.audit_extended_round(self.DESIGN, 5)
        self.owner_repair_comment()
        old = self.approved(selector=self.OPUS55)
        path = self.decision_file(old)
        record = json.loads(path.read_bytes())
        for key in ("task", "lineage", "repair_round", "owner_event_at", "previous_claim_mtime_ns", "role"):
            del record[key]   # the receipt the ungoverned code wrote
        self.write_json(path, record)
        path.with_suffix(".sha256").write_text(sha256(path.read_bytes()).hexdigest())
        stale = self.launch("--decision", old)
        self.assertEqual(stale.returncode, 9, stale.stdout + stale.stderr)
        self.assertIn("repair approval binding changed", stale.stderr)
        self.assertFalse(path.with_suffix(".used").exists())

        self.owner_repair_comment(event="event_43")
        fresh = self.record_decision("--owner-ref", "event_43", selector=self.OPUS55)
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        started = self.launch("--decision", json.loads(fresh.stdout)["id"])
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["repair_round"], 5)
        # Once a plan round is claimed, the next one must follow it.
        self.audit_extended_round(self.DESIGN, 7)
        self.owner_repair_comment(event="event_44")
        skipped = self.record_decision("--owner-ref", "event_44", selector=self.OPUS55)
        self.assertEqual(skipped.returncode, 2, skipped.stdout + skipped.stderr)
        self.assertIn("claimed predecessor", skipped.stderr)

    def test_plan_approval_order_is_exact_within_the_gate_second(self):
        task = dict(self.DESIGN, send_backs=4)
        self.audit_extended_round(self.DESIGN, 4)
        [row] = self.records("ROUTE_LOG")
        asked_ms = row["asked_ns"] // 1_000_000
        for at in (asked_ms - 1, asked_ms):     # earlier, and too close to tell
            with self.subTest(at=at - asked_ms):
                self.owner_repair_comment(at=at)
                refused = self.record_decision("--owner-ref", "event_42", selector=self.OPUS55)
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertIn("newer than the gate's question", refused.stderr)
        self.owner_repair_comment(at=asked_ms + 1)
        preview = self.record_decision("--owner-ref", "event_42", "--dry-run", selector=self.OPUS55)
        self.assertEqual(preview.returncode, 0, preview.stderr)

        # A question that only names its second: nothing inside that second can be proven later.
        del row["asked_ns"]
        Path(self.env["ROUTE_LOG"]).write_text(json.dumps(row) + "\n", encoding="utf-8")
        second_ms = calendar.timegm(time.strptime(row["ts"], "%Y-%m-%dT%H:%M:%SZ")) * 1000
        self.write_json(self.task, task)
        self.owner_repair_comment(at=second_ms + 999)
        refused = self.record_decision("--owner-ref", "event_42", selector=self.OPUS55)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.owner_repair_comment(at=second_ms + 1001)
        self.approved(selector=self.OPUS55)

    def test_plan_cannot_step_back_while_the_gate_question_is_unanswered(self):
        self.audit_extended_round(self.DESIGN, 5)
        self.write_json(self.task, dict(self.DESIGN, send_backs=3))
        lowered = self.launch()
        self.assertEqual(lowered.returncode, 2, lowered.stdout + lowered.stderr)
        self.assertIn("send_backs_decreased", lowered.stderr)
        self.assertEqual(self.starts(), [])
        # A round past the limit is still only asked about.
        self.audit_extended_round(self.DESIGN, 4)

    def plan_receipt(self, number, event):
        self.audit_extended_round(self.DESIGN, number)
        self.owner_repair_comment(event=event)
        recorded = self.record_decision("--owner-ref", event, selector=self.OPUS55)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        return json.loads(recorded.stdout)["id"], self.env["FAKE_OWNER_EVENTS"], self.task.read_bytes()

    def launch_plan_receipt(self, receipt):
        decision, self.env["FAKE_OWNER_EVENTS"], task = receipt
        self.task.write_bytes(task)
        return self.launch("--decision", decision)

    def test_plan_rounds_follow_the_latest_claim_even_from_receipts_recorded_before_it(self):
        for first, second, reason in ((6, 4, "send_backs_decreased"), (4, 6, "claimed predecessor")):
            with self.subTest(first=first, second=second):
                shutil.rmtree(self.root / ".conductor", ignore_errors=True)
                Path(self.env["ORCA_LEDGER"]).unlink(missing_ok=True)
                receipts = {4: self.plan_receipt(4, "event_44"), 6: self.plan_receipt(6, "event_46")}
                before = len(self.starts())
                started = self.launch_plan_receipt(receipts[first])
                self.assertEqual(started.returncode, 0, started.stderr)
                refused = self.launch_plan_receipt(receipts[second])
                self.assertEqual(refused.returncode, 9, refused.stdout + refused.stderr)
                self.assertIn(reason, refused.stderr)
                self.assertEqual(len(self.starts()), before + 1)
        # After governed round 4: not 6 again, only 5.
        self.audit_extended_round(self.DESIGN, 7)
        self.owner_repair_comment(event="event_47")
        skipped = self.record_decision("--owner-ref", "event_47", selector=self.OPUS55)
        self.assertEqual(skipped.returncode, 2, skipped.stdout + skipped.stderr)
        self.assertIn("claimed predecessor: 5", skipped.stderr)

    def test_plan_round_is_checked_and_claimed_under_one_lineage_lock(self):
        path = model_route.repair_path("personal", 12, "L-design", 4, "plan")
        lock = model_route.repair_path("personal", 12, "L-design", 0, "plan").with_suffix(".lock").name
        state = self.root / ".conductor"
        seen = []

        def verify(_):
            fd = os.open(state / "repair-rounds" / lock, os.O_RDWR)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("checked")
            finally:
                os.close(fd)

        row = {"role": "plan", "company": "personal", "item": 12, "lineage": "L-design", "repair_round": 4,
               "quota_task": "T-design"}
        with patch.object(model_route, "state_directory", return_value=state), \
                patch.object(route_decision, "verify_repair_predecessor", verify):
            with dispatch._reserve_repair(state / "repair-rounds" / path.name, row, {}):
                fd = os.open(state / "repair-rounds" / lock, os.O_RDWR)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)     # released once the claim file exists
                os.close(fd)
        self.assertEqual(seen, ["checked"])

    def test_record_refuses_an_independent_role_selector_dispatch_would_refuse(self):
        claims = self.root / ".conductor/route-decisions"
        providers = json.loads(self.providers.read_text())
        providers["providers"]["devin"]["allowed_roles"].append("security")    # the fixture policy has no GPT for it
        self.write_json(self.providers, providers)
        for role, accepted in (("review", DEVIN_ASTRA), ("verify", SOL), ("security", DEVIN_ASTRA)):
            with self.subTest(role=role):
                self.write_json(self.task, {"id": f"T-{role}", "role": role, "writer_model": SONNET, "high_risk": True})
                self.escalate()
                self.owner_repair_comment(event=f"event_{role}", text="Run it.")
                for selector, message in (("devin/claude-opus-5-6:high", "another model family"),
                                          ("openai-codex/gpt-6.1-terra:high", "not a routing-table option"),
                                          ("devin/no-such-model:high", "")):
                    before = sorted(claims.glob("owner-event-*.claim")) if claims.exists() else []
                    refused = self.record_decision("--owner-ref", f"event_{role}", selector=selector)
                    self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                    self.assertIn(message, refused.stderr)
                    self.assertEqual(sorted(claims.glob("owner-event-*.claim")), before)
                self.approved("--owner-ref", f"event_{role}", selector=accepted)

    def test_record_refuses_opus_for_a_plan_within_the_limit(self):
        self.owner_repair_comment()
        for count in (0, 3):
            with self.subTest(send_backs=count):
                task = dict(self.DESIGN, id=f"T-{count}", lineage=f"L-{count}", send_backs=count)
                audited = self.audit_route(task, status=0)["selector"]
                refused = self.record_decision("--owner-ref", "event_42", selector=self.OPUS55)
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertIn("not a routing-table option for plan", refused.stderr)
        # The refusals claimed nothing: the same event still backs a selector that dispatch accepts.
        self.approved(selector=audited)

    def test_record_refuses_what_dispatch_would_refuse_for_the_task(self):
        profile = json.loads(self.profile.read_text())
        cases = (
            ("cannot hold the task's context_tokens",
             {"id": "T-large", "role": "implement", "context_tokens": 300000}, "devin/claude-sonnet-5-6:high", None),
            ("does not allow anthropic",
             {"id": "T-provider", "role": "implement"}, SONNET, ["openai-codex", "devin"]),
            ("nonempty 'scope'", {"id": "T-scope", "role": "implement", "scope": []}, SONNET, None),
        )
        self.owner_repair_comment(text="Run it.")
        for message, task, selector, providers in cases:
            with self.subTest(message=message):
                self.write_json(self.profile, dict(profile, providers_allowed=providers) if providers else profile)
                self.write_json(self.task, task)
                self.launch()  # any outcome: this records the audited route that record requires
                refused = self.record_decision("--owner-ref", "event_42", selector=selector)
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertIn(message, refused.stderr)
        self.assertEqual(list((self.root / ".conductor/route-decisions").glob("owner-event-*.claim")), [])

    def test_extended_round_rechecks_text_of_a_preexisting_receipt(self):
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement"}
        self.start_repair_round(task, 3)
        self.audit_extended_round(task, 4)
        self.owner_repair_comment()
        decision = self.approved(selector="anthropic/claude-opus-5-6:high")
        path = self.decision_file(decision)
        record = json.loads(path.read_bytes())
        self.owner_repair_comment(text="stop", at=record["owner_event_at"])
        # Simulate the compatible on-disk receipt older versions issued for this text.
        self.write_json(path, dict(record, owner_event_text="stop", owner_event_sha256=sha256(b"stop").hexdigest()))
        path.with_suffix(".sha256").write_text(sha256(path.read_bytes()).hexdigest())
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("Duyệt thêm một vòng", result.stderr)
        self.assertFalse(path.with_suffix(".used").exists())
        self.assertEqual(len(self.starts()), 1)

    def killed_extended_round(self, *, existing):
        task = {"id": "T-repair", "lineage": "T-original", "role": "implement"}
        self.start_repair_round(task, 3)
        self.audit_extended_round(task, 4)
        self.owner_repair_comment()
        decision = self.approved(selector="anthropic/claude-opus-5-6:high")
        worktree = self.root / "round 4 workspace"
        if existing:
            subprocess.run(["git", "init", "-q", str(worktree)], check=True, env=self.env)
        else:
            self.env["FAKE_CREATE_MISSING"] = "1"
        self.env["FAKE_NEW_WORKTREE"] = f"fixture::{worktree}"
        self.env["FAKE_KILL_DURING_CREATE"] = "1"
        killed = self.launch("--decision", decision)
        del self.env["FAKE_KILL_DURING_CREATE"]
        self.assertEqual(killed.returncode, -signal.SIGTERM, killed.stderr)
        self.assertIn("worktree create", killed.stdout)
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.launch("--decision", decision).returncode, 9)
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        claim = self.repair_claim(4)
        log = self.root / "killed-dispatch.log"
        log.write_text(killed.stdout + killed.stderr)
        evidence = self.root / "no-start.json"
        self.write_json(evidence, dict(profile="personal", item=12, lineage="T-original", task="T-repair", round=4,
                                       worktree="id:" + self.env["FAKE_NEW_WORKTREE"] if existing else None,
                                       worker_start_invoked=False, dispatch_log=str(log),
                                       claim_mtime_ns=claim.stat().st_mtime_ns, proof="SIGTERM during worktree create"))
        return decision, claim, evidence

    def test_killed_extended_round_recovers_when_checkout_was_not_created(self):
        decision, claim, evidence = self.killed_extended_round(existing=False)
        task = json.loads(self.task.read_bytes())
        original_event = self.env["FAKE_OWNER_EVENTS"]
        self.audit_extended_round(task, 5)
        self.owner_repair_comment(event="event_43")
        later = self.record_decision("--owner-ref", "event_43", selector="anthropic/claude-opus-5-6:high")
        self.assertEqual(later.returncode, 2, later.stderr)
        self.assertIn("still in preflight", later.stderr)
        self.write_json(self.task, task)
        self.env["FAKE_OWNER_EVENTS"] = original_event
        self.env["FAKE_WORKER_LIST"] = json.dumps({"first": {"scope": {"source": "current-run"}}})
        refused = self.recover_claim(evidence, "--apply", round_number=4)
        self.assertEqual(refused.returncode, 7, refused.stderr)
        self.assertIn("scope is not all Runs", refused.stderr)
        self.assertTrue(claim.exists())
        del self.env["FAKE_WORKER_LIST"]
        preview = self.recover_claim(evidence, round_number=4)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["action"], "would_release")
        self.assertTrue(claim.exists())
        applied = self.recover_claim(evidence, "--apply", round_number=4)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        backup = Path(json.loads(applied.stdout)["backup"])
        self.assertEqual(backup.read_bytes(), b"dispatch preflight v2\n")
        self.assertFalse(claim.exists())
        del self.env["FAKE_CREATE_MISSING"]
        subprocess.run(["git", "init", "-q", self.root / "round 4 workspace"], check=True, env=self.env)
        started = self.launch("--decision", decision)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual([(row["dispatch_event"], row["repair_round"], row["quota_task"], row["lineage"])
                          for row in self.records("ORCA_LEDGER")],
                         [("dispatch", 3, "T-repair", "T-original"),
                          ("claim_recovery", 4, "T-repair", "T-original"),
                          ("dispatch", 4, "T-repair", "T-original")])
        self.assertEqual(len(self.starts()), 2)

    def test_killed_extended_round_recovery_requires_clean_orca_and_ledger_evidence(self):
        decision, claim, evidence = self.killed_extended_round(existing=True)
        for key, value, refusal in (
                ("FAKE_WORKTREE_HOST", "remote", "local and in scope"),
                ("FAKE_OPEN_CLAUDE", "1", "agent inventory"),
                ("FAKE_WORKER_LIST", json.dumps({"first": {"scope": {"source": "all"}, "workers": [
                    {"dispatchId": "ctx_other", "taskId": "task_other", "worktreeId": self.env["FAKE_NEW_WORKTREE"],
                     "workerState": "outcome_unknown"}], "page": {"hasMore": False}}}), "Orca lists a dispatch")):
            with self.subTest(key=key):
                self.env[key] = value
                refused = self.recover_claim(evidence, "--apply", round_number=4)
                self.assertEqual(refused.returncode, 7, refused.stderr)
                self.assertIn(refusal, refused.stderr)
                self.assertTrue(claim.exists())
                del self.env[key]
        ledger_path = Path(self.env["ORCA_LEDGER"])
        original = ledger_path.read_text()
        ledger_path.write_text(original + json.dumps(dict(self.records("ORCA_LEDGER")[0], repair_round=4)) + "\n")
        refused = self.recover_claim(evidence, "--apply", round_number=4)
        self.assertEqual(refused.returncode, 7, refused.stderr)
        self.assertIn("ledger contains a dispatch", refused.stderr)
        self.assertTrue(claim.exists())
        ledger_path.write_text(original)
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, task="renamed"))
        refused = self.recover_claim(evidence, "--task", "renamed", "--apply", round_number=4)
        self.assertEqual(refused.returncode, 9, refused.stderr)
        self.assertIn("same task and lineage", refused.stderr)
        self.assertTrue(claim.exists())
        self.write_json(evidence, proof)
        log = Path(proof["dispatch_log"])
        original_log = log.read_text()
        log.write_text(original_log + "orca orchestration worker-start --json\n")
        refused = self.recover_claim(evidence, "--apply", round_number=4)
        self.assertEqual(refused.returncode, 7, refused.stderr)
        self.assertIn("original dispatch log", refused.stderr)
        self.assertTrue(claim.exists())
        log.write_text(original_log)
        applied = self.recover_claim(evidence, "--apply", round_number=4)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        # Lost worker-start receipt: unlike killed preflight, it is never eligible for recovery.
        self.env["FAKE_NO_START_RECEIPT"] = "1"
        self.assertEqual(self.launch("--decision", decision).returncode, 7)
        self.write_json(evidence, dict(json.loads(evidence.read_bytes()), claim_mtime_ns=claim.stat().st_mtime_ns))
        refused = self.recover_claim(evidence, "--apply", round_number=4)
        self.assertEqual(refused.returncode, 7, refused.stderr)
        self.assertIn("not an unstarted preflight", refused.stderr)
        self.assertTrue(claim.exists())

    def test_extended_round_refuses_unverifiable_or_wrong_approval(self):
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement"}
        opus = "anthropic/claude-opus-5-6:high"
        self.start_repair_round(task, 3)
        self.audit_extended_round(task, 4)
        for at, actor, mode, reason in (
                (1, "owner", "owner", "newer than"),
                ("tomorrow", "owner", "owner", "timestamp"),
                (None, "bot", "owner", "not an owner comment"),
                (None, "agent", "owner", "not an owner comment"),
                (None, "owner", "wrong-item", "did not confirm the item"),
                (None, "owner", "missing", "not an owner comment"),
                (None, "owner", "cli-error", "could not verify owner approval")):
            with self.subTest(actor=actor, mode=mode, at=at):
                self.env["FAKE_ITEM_EVENT"] = mode
                self.owner_repair_comment(at=at, actor=actor)
                result = self.record_decision("--owner-ref", "event_42", selector=opus)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(reason, result.stderr)
        self.env.pop("FAKE_ITEM_EVENT")
        self.owner_repair_comment()
        for extra, kwargs, reason in (
                ((), {"selector": opus}, "requires --approver owner with --owner-ref"),
                (("--owner-ref", "event_42"), {"selector": opus, "approver": "nho"}, "deprecated"),
                (("--owner-ref", "event_42"), {"selector": SONNET}, "mandatory Opus")):
            with self.subTest(kwargs=kwargs):
                result = self.record_decision(*extra, **kwargs)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(reason, result.stderr)
        self.assertEqual([row["repair_round"] for row in self.records("ORCA_LEDGER")], [3])

    def test_extended_round_requires_preceding_claim_on_same_task_and_lineage(self):
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement"}
        opus = "anthropic/claude-opus-5-6:high"
        self.start_repair_round(task, 3)
        self.owner_repair_comment()
        for candidate, number, reason in (
                (task, 5, "next unclaimed repair round"),
                (dict(task, id="T-other", lineage="L-other"), 4, "next unclaimed repair round"),
                (dict(task, id="T-other"), 4, "same task")):
            with self.subTest(candidate=candidate, number=number):
                self.audit_extended_round(candidate, number)
                result = self.record_decision("--owner-ref", "event_42", selector=opus)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(reason, result.stderr)
        self.audit_extended_round(task, 4)
        self.approved(selector=opus)

    def test_extended_round_cannot_reuse_an_ordinary_route_event(self):
        original = self.launch()
        self.assertEqual(original.returncode, 0, original.stderr)
        self.approved()
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement"}
        self.start_repair_round(task, 3)
        self.audit_extended_round(task, 4)
        self.owner_repair_comment()
        reused = self.record_decision("--owner-ref", "event_42", selector="anthropic/claude-opus-5-6:high")
        self.assertEqual(reused.returncode, 2, reused.stderr)
        self.assertIn("already claimed", reused.stderr)

    def test_extended_round_accepts_a_legacy_claim_with_matching_launch_evidence(self):
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement"}
        self.start_repair_round(task, 3)
        [claim] = (self.root / ".conductor" / "repair-rounds").iterdir()
        original = claim.stat()
        claim.write_bytes(b"dispatch reservation v1\n")
        os.utime(claim, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.audit_extended_round(task, 4)
        self.owner_repair_comment()
        decision = self.approved(selector="anthropic/claude-opus-5-6:high")
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_extended_round_waits_without_opus_quota_and_leaves_receipt_unused(self):
        task = {"id": "T-repair", "lineage": "L-repair", "role": "implement"}
        self.start_repair_round(task, 3)
        self.audit_extended_round(task, 4)
        self.owner_repair_comment()
        decision = self.approved(selector="anthropic/claude-opus-5-6:high")
        self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY), devin=()))
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertEqual([row["repair_round"] for row in self.records("ORCA_LEDGER")], [3])
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        self.write_json(self.env["USAGE"], self.native_usage())
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stderr)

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

    def test_repair_preflight_preserves_round_and_decision_until_start(self):
        self.write_json(self.task, {"id": "T-repair", "lineage": "T-original", "role": "implement", "send_backs": 1})
        self.escalate()
        worktree = "id:" + self.env["FAKE_NEW_WORKTREE"]
        decision = self.approved(worktree=worktree)
        launch = lambda: self.launch("--decision", decision, "--worktree", worktree)
        claim = self.repair_claim()
        locks = claim.parent.parent / "claude-worktree-locks"
        locks.mkdir()
        lock = locks / sha256(os.fsencode(Path(worktree.split("::", 1)[1]).resolve())).hexdigest()
        with lock.open("wb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            refused = launch()
            self.assertEqual(refused.returncode, 7, refused.stderr)
            self.assertIn("another Claude dispatch", refused.stderr)
            self.assertNotIn("worker-start", refused.stdout)
            self.assertFalse(claim.exists())
            self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        settings = Path(worktree.split("::", 1)[1]) / ".claude/settings.json"
        settings.parent.mkdir()
        settings.write_text("not JSON")
        self.env["FAKE_OPEN_CLAUDE"] = "1"
        for reason in ("no open Claude agent", "install-claude-hooks failed"):
            with self.subTest(reason=reason):
                refused = launch()
                self.assertEqual(refused.returncode, 2, refused.stderr)
                self.assertIn(reason, refused.stderr)
                self.assertNotIn("worker-start", refused.stdout)
                self.assertFalse(claim.exists())
                self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
                self.assertEqual(self.records("ORCA_LEDGER"), [])
            self.env.pop("FAKE_OPEN_CLAUDE", None)
        settings.unlink()
        started = launch()
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn(launch().returncode, (7, 9))
        self.assertEqual([c["args"][1] for c in self.records("CALLS")].count("worker-start"), 1)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["lineage"], row["repair_round"], row["decision_id"]), ("T-original", 1, decision))

    def test_repair_start_timeout_or_unknown_keeps_nonlegacy_claim(self):
        self.write_json(self.task, {"id": "T-repair", "lineage": "T-original", "role": "implement", "send_backs": 1})
        for round_number, key, value in ((1, "FAKE_START_TIMEOUT", "1"), (2, "FAKE_START_STATE", "outcome_unknown")):
            with self.subTest(outcome=key):
                self.write_json(self.task, dict(json.loads(self.task.read_bytes()), send_backs=round_number))
                self.env[key] = value
                ambiguous = self.launch()
                self.assertEqual(ambiguous.returncode, 7, ambiguous.stderr)
                self.assertIn("worker-start", ambiguous.stdout)
                self.assertEqual(len(self.records("ORCA_LEDGER")), round_number - 1)
                self.env.pop(key)
                refused = self.launch()
                self.assertEqual(refused.returncode, 7, refused.stderr)
                self.assertIn(f"repair round {round_number} already claimed", refused.stderr)
                self.assertNotIn("worker-start", refused.stdout)
                self.assertNotEqual(self.repair_claim(round_number).read_bytes(), b"")
        self.assertEqual([c["args"][1] for c in self.records("CALLS")].count("worker-start"), 2)

    def repair_claim(self, round_number=1, *, lineage="T-original", item=12):
        key = sha256(json.dumps(["personal", item, lineage, round_number]).encode()).hexdigest()
        return self.root / ".conductor/repair-rounds" / key

    def legacy_claim(self):
        claim = self.repair_claim()
        claim.parent.mkdir(parents=True)
        claim.touch(mode=0o600)
        Path(self.env["ORCA_LEDGER"]).touch()
        self.write_json(self.task, {"id": "T-repair", "lineage": "T-original", "role": "implement", "send_backs": 1})
        worktree = "id:" + self.env["FAKE_NEW_WORKTREE"]
        log = self.root / "refused-dispatch.log"
        log.write_text(shlex.join(["orca", "agent", "list", "--environment", "local", "--worktree", worktree, "--json"])
                       + "\ndispatch: existing Claude worktree must have no open Claude agent; use a new worktree\n")
        evidence = self.root / "no-start.json"
        self.write_json(evidence, dict(profile="personal", item=12, lineage="T-original", task="T-repair", round=1,
                                       worktree=worktree, worker_start_invoked=False, dispatch_log=str(log),
                                       claim_mtime_ns=claim.stat().st_mtime_ns, proof="Original dispatch stopped at agent list"))
        return claim, evidence

    def recover_claim(self, evidence, *extra, round_number=1):
        return self.run_bin("claim-recover", "--profile", "personal", "--item", "12", "--lineage", "T-original",
                            "--task", "T-repair", "--round", str(round_number), "--evidence", str(evidence), *extra)

    def test_legacy_claim_recovery_previews_then_preserves_audit_and_allows_retry(self):
        claim, evidence = self.legacy_claim()
        original_stat = claim.stat()
        preview = self.recover_claim(evidence)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout)["action"], "would_release")
        self.assertEqual(list(claim.parent.iterdir()), [claim])
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        recovered = self.recover_claim(evidence, "--apply")
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        result = json.loads(recovered.stdout)
        self.assertEqual(result["action"], "released")
        self.assertFalse(claim.exists())
        backup = Path(result["backup"])
        self.assertEqual((backup.read_bytes(), backup.stat().st_mtime_ns), (b"", original_stat.st_mtime_ns))
        [event] = self.records("ORCA_LEDGER")
        self.assertEqual((event["dispatch_event"], event["dispatch"], event["quota_task"], event["repair_round"]),
                         ("claim_recovery", None, "T-repair", 1))
        self.assertEqual(event["evidence_sha256"], sha256(evidence.read_bytes()).hexdigest())
        self.assertNotIn("worker-start", [c["args"][1] for c in self.records("CALLS")])
        result = self.launch("--worktree", "id:" + self.env["FAKE_NEW_WORKTREE"])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_legacy_claim_recovery_ignores_two_earlier_siblings_in_the_same_worktree(self):
        claim, evidence = self.legacy_claim()
        claim_ns = 1796808219_000000000  # 2026-12-09T09:23:39Z
        os.utime(claim, ns=(claim_ns, claim_ns))
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        worktree_path = self.env["FAKE_NEW_WORKTREE"].split("::", 1)[1]
        rows = [dict(dispatch_event="dispatch", company="personal", item=12, lineage="T-original",
                     worktree_path=worktree_path, role=role, quota_task=task, dispatch=dispatch_id, ts=ts)
                for role, task, dispatch_id, ts in (
                    ("implement", "T-route-emit", "ctx_implement", "2026-12-09T09:04:07Z"),
                    ("review", "T-review", "ctx_review", "2026-12-09T09:16:14Z"),
                )]
        ledger_path = Path(self.env["ORCA_LEDGER"])
        ledger_path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        result = self.recover_claim(evidence, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["action"], "would_release")
        self.assertEqual(self.records("ORCA_LEDGER"), rows)
        self.assertEqual(list(claim.parent.iterdir()), [claim])

    def test_legacy_claim_recovery_refuses_without_proof_of_original_worktree(self):
        claim, evidence = self.legacy_claim()
        proof = json.loads(evidence.read_bytes())
        log = Path(proof["dispatch_log"])
        suffix = "\ndispatch: local preflight refusal\n"
        for reason, line in (
            ("missing record", None),
            ("different existing worktree", "orca agent list --environment local --worktree id:fixture::/wrong --json"),
            ("new-child", "orca worktree create --environment local --name conductor-fixture --repo id:fixture --json"),
            ("new-top-level", "orca worktree create --environment local --name conductor-fixture --repo id:fixture --no-parent --json"),
        ):
            with self.subTest(reason=reason):
                self.write_json(evidence, dict(proof, dispatch_log=str(log) if line else None))
                if line:
                    log.write_text(line + suffix)
                result = self.recover_claim(evidence, "--dry-run")
                self.assertEqual(result.returncode, 7, result.stderr)
                self.assertIn("original dispatch", result.stderr)
                self.assertEqual(list(claim.parent.iterdir()), [claim])
                self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_legacy_claim_recovery_fences_late_or_unverifiable_worktree_launches(self):
        claim, evidence = self.legacy_claim()
        claim_ns = 1796808219_000000000  # 2026-12-09T09:23:39Z
        os.utime(claim, ns=(claim_ns, claim_ns))
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        worktree_path = self.env["FAKE_NEW_WORKTREE"].split("::", 1)[1]
        row = dict(dispatch_event="handoff", company="personal", item="12", lineage="T-original",
                   quota_task="T-sibling", task="task_orca", dispatch="ctx_sibling",
                   worktree_path=worktree_path, ts="2026-12-09T10:23:36.999999+01:00")
        ledger_path = Path(self.env["ORCA_LEDGER"])
        for changes, code in (
            ({}, 0),  # A sibling of the same lineage (not of this round) just outside the 2s margin.
            ({"ts": "2026-12-09T09:23:37Z"}, 7),
            ({"ts": "2026-12-09T09:23:39Z"}, 7),
            ({"ts": "2026-12-09T09:24:00Z"}, 7),
            ({"ts": "2026-12-09T09:04:07"}, 7),
            ({"ts": None}, 7),
            ({"ts": "not a timestamp"}, 7),
            ({"ts": "2026-12-09T09:24:00Z", "dispatch_event": "quota_signal"}, 7),
            ({"ts": "2026-12-09T09:24:00Z", "worktree_path": "/elsewhere"}, 0),
            ({"repair_round": 2}, 0),
        ):
            with self.subTest(changes=changes):
                ledger_path.write_text(json.dumps(dict(row, **changes)) + "\n")
                result = self.recover_claim(evidence, "--dry-run")
                self.assertEqual(result.returncode, code, result.stderr)
                if code == 7:
                    self.assertIn("ledger contains a dispatch", result.stderr)
        self.assertEqual(claim.read_bytes(), b"")

    def test_legacy_claim_recovery_blocks_the_exact_repair_regardless_of_worktree_or_time(self):
        claim, evidence = self.legacy_claim()
        claim_ns = 1796808219_000000000  # 2026-12-09T09:23:39Z
        os.utime(claim, ns=(claim_ns, claim_ns))
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        # Long before the claim and in another worktree: only the repair identity can block it.
        row = dict(dispatch_event="dispatch", company="personal", item=12, dispatch="ctx_earlier", repair_round=1,
                   worktree_path="/elsewhere", ts="2026-12-01T00:00:00Z")
        ledger_path = Path(self.env["ORCA_LEDGER"])
        for changes, code in (
            ({"lineage": "T-original", "quota_task": "T-repair"}, 7),  # The exact tuple.
            ({"lineage": "T-original", "quota_task": "earlier-name"}, 7),  # Same claim key, renamed task.
            ({"lineage": "T-original"}, 7),
            ({"quota_task": "T-repair"}, 7),  # A legacy row without lineage, same task.
            ({"task": "T-repair"}, 7),  # Legacy rows before quota_task named the task in "task".
            ({"lineage": "T-other", "quota_task": "T-repair"}, 7),
            ({"lineage": "T-original", "quota_task": "T-repair", "dispatch_event": "quota_signal"}, 7),
            ({"lineage": "T-original", "quota_task": "T-repair", "item": "12"}, 7),
            ({"lineage": "T-original", "quota_task": "T-repair", "repair_round": 2}, 0),
            ({"lineage": "T-original", "quota_task": "T-repair", "item": 13}, 0),
            ({"lineage": "T-original", "quota_task": "T-repair", "company": "other"}, 0),
            ({"lineage": "T-other", "quota_task": "T-other"}, 0),
            ({"lineage": "T-original", "quota_task": "T-repair", "dispatch": None}, 0),
        ):
            with self.subTest(changes=changes):
                ledger_path.write_text(json.dumps(dict(row, **changes)) + "\n")
                result = self.recover_claim(evidence, "--dry-run")
                self.assertEqual(result.returncode, code, result.stderr)
                if code == 7:
                    self.assertIn("ledger contains a dispatch", result.stderr)
        self.assertEqual(claim.read_bytes(), b"")

    def test_legacy_claim_recovery_checks_earlier_and_later_orca_dispatches_on_all_pages(self):
        claim, evidence = self.legacy_claim()
        claim_ns = 1796808219_000000000  # 2026-12-09T09:23:39Z
        os.utime(claim, ns=(claim_ns, claim_ns))
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        first = {"dispatchId": "ctx_sibling", "taskId": "task_sibling",
                 "projection": {"workspace": {"id": self.env["FAKE_NEW_WORKTREE"]}}}
        second = dict(first, dispatchId="ctx_other", taskId="task_other")
        self.env["FAKE_WORKER_LIST"] = json.dumps({
            "first": {"scope": {"source": "all"}, "workers": [first],
                      "page": {"hasMore": True, "nextCursor": "page-two"}},
            "next": {"scope": {"source": "all"}, "workers": [second], "page": {"hasMore": False}},
        })
        old = {"id": "ctx_sibling", "task_id": "task_sibling", "created_at": "2026-12-09 09:16:14",
               "dispatched_at": "2026-12-09 09:16:15"}
        other = dict(old, id="ctx_other", task_id="task_other")
        for changes, code in (
            ({}, 0),
            ({"created_at": "2026-12-09 09:23:39"}, 7),
            ({"dispatched_at": "2026-12-09 09:23:40"}, 7),
            ({"dispatched_at": None}, 7),  # Created before the claim but not launched: it can still start after it.
            ({"created_at": None}, 7),
            ({"id": "ctx_different_attempt"}, 7),
        ):
            with self.subTest(changes=changes):
                self.env["FAKE_RECOVERY_DISPATCHES"] = json.dumps(
                    {"task_sibling": old, "task_other": dict(other, **changes)})
                result = self.recover_claim(evidence, "--dry-run")
                self.assertEqual(result.returncode, code, result.stderr)
                if code == 7:
                    self.assertIn("Orca lists a dispatch", result.stderr)
        self.assertEqual(claim.read_bytes(), b"")

    def test_legacy_claim_recovery_reads_unbound_orca_rows_unless_they_ended_before_the_claim(self):
        claim, evidence = self.legacy_claim()
        claim_ns = 1796808219_000000000  # 2026-12-09T09:23:39Z; the cutoff is 09:23:37Z.
        os.utime(claim, ns=(claim_ns, claim_ns))
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        ours = self.env["FAKE_NEW_WORKTREE"]

        def row(name, worker_state, status):  # worker-list --full: no worktree, no timestamps.
            return {"dispatchId": "ctx_" + name, "taskId": "task_" + name, "workerState": worker_state,
                    "dispatchStatus": status, "resource": None, "projection": {"workspace": None}}

        def record(name, status, completed, dispatched="2026-12-09 09:00:01"):
            return {"id": "ctx_" + name, "task_id": "task_" + name, "status": status, "created_at": "2026-12-09 09:00:00",
                    "dispatched_at": dispatched, "completed_at": completed}

        rows = {"ended": row("ended", "unsupervised", "completed"), "active": row("active", "ready", "dispatched"),
                "failed": row("failed", "failed", "failed")}
        records = {"task_ended": record("ended", "completed", "2026-12-09T09:20:00Z"),
                   "task_active": record("active", "dispatched", None),
                   "task_failed": record("failed", "failed", "2026-12-09T09:23:36.999Z")}
        shows = {}
        for listed in rows.values():
            retained = records[listed["taskId"]]
            shows[listed["dispatchId"]] = {
                "dispatch": dict(id=listed["dispatchId"], taskId=listed["taskId"], status=retained["status"],
                                 createdAt=retained["created_at"], dispatchedAt=retained["dispatched_at"]),
                "worker": dict(dispatchId=listed["dispatchId"], state=listed["workerState"]),
            }
        ended_show = shows["ctx_ended"]
        active_show = shows["ctx_active"]
        other_worker = dict(ended_show["worker"], worktreeId="fixture::/elsewhere")
        active_show["worker"]["worktreeId"] = "fixture::/elsewhere"
        ours_show = dict(active_show, worker=dict(active_show["worker"], worktreeId=ours))
        for name, changes, code, shown in (
            (None, {}, 0, ["ctx_active"]),
            ("ended", {"record": {"completed_at": "2026-12-09 09:20:00"},
                       "show": dict(ended_show, dispatch=dict(ended_show["dispatch"], completedAt="2026-12-09 09:20:00"))},
             7, ["ctx_ended"]),
            ("ended", {"record": {"completed_at": "2026-12-09 09:20:00"},
                       "show": dict(ended_show, dispatch=dict(ended_show["dispatch"], completedAt="2026-12-09T09:20:00Z"))},
             0, ["ctx_ended", "ctx_active"]),
            ("ended", {"record": {"completed_at": "2026-12-09 09:23:38"}}, 7, ["ctx_ended"]),
            ("ended", {"record": {"completed_at": None}}, 7, None),
            ("ended", {"record": {"completed_at": "yesterday"}}, 7, None),
            ("ended", {"record": {"status": "dispatched"}}, 7, None),
            ("ended", {"record": {"id": "ctx_retry"}}, 7, None),  # dispatch-show names a later attempt.
            ("ended", {"record": None}, 7, None),
            ("ended", {"record": {"dispatched_at": "2026-12-09 09:24:00"}}, 7, None),
            ("ended", {"row": {"workerState": "outcome_unknown"}}, 7, None),
            ("ended", {"row": {"workerState": "starting", "dispatchStatus": "dispatched"}}, 7, None),
            ("ended", {"row": {"dispatchStatus": "pending"}}, 7, None),
            ("ended", {"row": {"taskId": None}}, 7, None),
            ("failed", {"record": {"completed_at": None}}, 7, None),  # On the second page.
            # Not provably ended, but worker-show binds it to another worktree.
            ("ended", {"record": {"completed_at": "2026-12-09 09:30:00"},
                       "show": dict(ended_show, worker=other_worker)},
             0, ["ctx_ended", "ctx_active"]),
            ("ended", {"record": {"completed_at": "2026-12-09 09:30:00"},
                       "show": dict(ended_show, dispatch=dict(ended_show["dispatch"], id="ctx_other"), worker=other_worker)},
             7, None),
            # A dispatch created long before the claim but launched in this worktree after it.
            ("active", {"record": {"dispatched_at": "2026-12-09 09:24:00"},
                        "show": dict(active_show, worker=dict(active_show["worker"], worktreeId=None),
                                     projection={"workspace": {"id": ours}})}, 7, None),
            ("active", {"row": {"workerState": "starting"}, "show": ours_show}, 7, None),
            ("active", {"show": ours_show}, 0, ["ctx_active"]),
        ):
            with self.subTest(name=name, changes=changes):
                listed, retained, inspected = dict(rows), dict(records), dict(shows)
                if name:
                    listed[name] = dict(rows[name], **changes.get("row", {}))
                    if "record" in changes:
                        retained["task_" + name] = (None if changes["record"] is None
                                                    else dict(records["task_" + name], **changes["record"]))
                    inspected["ctx_" + name] = changes.get("show", shows["ctx_" + name])
                self.env.update(FAKE_RECOVERY_DISPATCHES=json.dumps(retained), FAKE_RECOVERY_SHOWS=json.dumps(inspected),
                                FAKE_WORKER_LIST=json.dumps({
                                    "first": {"scope": {"source": "all"}, "workers": [listed["ended"], listed["active"]],
                                              "page": {"hasMore": True, "nextCursor": "page-two"}},
                                    "next": {"scope": {"source": "all"}, "workers": [listed["failed"]],
                                             "page": {"hasMore": False}}}))
                Path(self.env["CALLS"]).write_text("")
                result = self.recover_claim(evidence, "--dry-run")
                self.assertEqual(result.returncode, code, result.stderr)
                if code == 7:
                    self.assertRegex(result.stderr, "dispatch without a verifiable worktree|Orca lists a dispatch")
                calls = [c["args"] for c in self.records("CALLS")]
                if code == 0:
                    self.assertEqual([c[1] for c in calls].count("worker-list"), 2)  # Both pages.
                if name is None:
                    self.assertEqual(json.loads(result.stdout)["orca_inventory"], {
                        "rows": 3, "skipped": ["ctx_ended", "ctx_failed"], "checked": ["ctx_active"],
                        "calls": {"worker-list": 2, "dispatch-show": 3, "worker-show": 1}})
                if shown is not None:
                    self.assertEqual([c[c.index("--dispatch") + 1] for c in calls if c[1] == "worker-show"], shown)
        self.assertEqual(claim.read_bytes(), b"")

    def test_legacy_claim_recovery_refuses_inconsistent_worker_show(self):
        claim, evidence = self.legacy_claim()
        claim_ns = 1796808219_000000000  # 2026-12-09T09:23:39Z; the cutoff is 09:23:37Z.
        os.utime(claim, ns=(claim_ns, claim_ns))
        self.write_json(evidence, dict(json.loads(evidence.read_bytes()), claim_mtime_ns=claim.stat().st_mtime_ns))
        dispatch_id, task_id = "ctx_fixture", "task_fixture"
        old = "2026-12-07 04:31:27"
        completion = "2026-12-07T04:31:27.309Z"
        ours = self.env["FAKE_NEW_WORKTREE"]
        listing = dict(dispatchId=dispatch_id, taskId=task_id, resource=None, projection={"workspace": None})
        retained = dict(id=dispatch_id, task_id=task_id, status="dispatched", created_at=old, dispatched_at=old)
        shown_dispatch = dict(id=dispatch_id, taskId=task_id, status="dispatched", createdAt=old, dispatchedAt=old)
        shown_worker = dict(dispatchId=dispatch_id, state="ready")

        for name, dispatch_changes, worker_changes, location, code in (
            ("early ready control", {}, {}, ours, 0),
            ("wrong dispatch id", {"id": "ctx_other"}, {}, "fixture::/elsewhere", 7),
            ("wrong task id", {"taskId": "task_other"}, {}, "fixture::/elsewhere", 7),
            ("missing task id", {"taskId": None}, {}, "fixture::/elsewhere", 7),
            ("wrong worker id elsewhere", {}, {"dispatchId": "ctx_other"}, "fixture::/elsewhere", 7),
            ("missing worker id", {}, {"dispatchId": None}, "fixture::/elsewhere", 7),
            ("wrong worker id unbound", {}, {"dispatchId": "ctx_other"}, None, 7),
            ("starting", {}, {"state": "starting"}, ours, 7),
            ("outcome unknown", {}, {"state": "outcome_unknown"}, ours, 7),
            ("unsettled elsewhere", {}, {"state": "starting"}, "fixture::/elsewhere", 7),
            ("missing worker state", {}, {"state": None}, ours, 7),
            ("launch at cutoff", {"dispatchedAt": "2026-12-09 09:23:37"}, {}, ours, 7),
            ("launch after cutoff", {"dispatchedAt": "2026-12-09 09:25:10"}, {}, ours, 7),
            ("no proven launch time", {"dispatchedAt": None}, {}, ours, 7),
        ):
            with self.subTest(name=name):
                listed = dict(listing, workerState="ready" if location is not None else "failed",
                              dispatchStatus="dispatched" if location is not None else "failed")
                show_dispatch = dict(shown_dispatch, **dispatch_changes)
                show_worker = dict(shown_worker, worktreeId=location)
                show_worker.update(worker_changes)
                if location is None:
                    show_dispatch.update(status="failed", completedAt=completion)
                    show_worker["state"] = "failed"
                self.env.update(FAKE_RECOVERY_DISPATCHES=json.dumps({task_id: retained} if location is not None else {}),
                                FAKE_RECOVERY_SHOWS=json.dumps({dispatch_id: {"dispatch": show_dispatch, "worker": show_worker}}),
                                FAKE_WORKER_LIST=json.dumps({"first": {"scope": {"source": "all"}, "workers": [listed],
                                                                      "page": {"hasMore": False}}}))
                Path(self.env["CALLS"]).write_text("")
                result = self.recover_claim(evidence, "--dry-run")
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn("worker-show", [call["args"][1] for call in self.records("CALLS")])
                if code == 0:
                    self.assertEqual(json.loads(result.stdout)["action"], "would_release")
        self.assertEqual(claim.read_bytes(), b"")

    def test_legacy_claim_recovery_skips_a_dispatch_that_failed_before_the_claim_without_a_worktree(self):
        claim, evidence = self.legacy_claim()
        claim_ns = 1796808219_000000000  # 2026-12-09T09:23:39Z; the cutoff is 09:23:37Z.
        os.utime(claim, ns=(claim_ns, claim_ns))
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        ours, dispatch_id = self.env["FAKE_NEW_WORKTREE"], "ctx_8ce29a77255e"
        listed = {"dispatchId": dispatch_id, "taskId": "task_8ce", "workerState": "failed", "dispatchStatus": "failed",
                  "resource": None, "projection": {"workspace": None}}
        # The live record (worker-show --json --full): createdAt and dispatchedAt are SQLite UTC without a zone,
        # completedAt is ISO-Z; Orca wrote all three at the same instant. It never got a worktree.
        shown = {"dispatch": {"id": dispatch_id, "taskId": "task_8ce", "status": "failed",
                              "createdAt": "2026-12-07 04:31:27", "dispatchedAt": "2026-12-07 04:31:27",
                              "completedAt": "2026-12-07T04:31:27.309Z"},
                 "worker": {"dispatchId": dispatch_id, "state": "failed", "worktreeId": None,
                            "startOptions": {"worktree": "new-top-level", "resolvedWorktreeId": None}},
                 "projection": {"resource": {"state": "absent", "reason": "not_materialized"}}}
        self.env["FAKE_WORKER_LIST"] = json.dumps({"first": {"scope": {"source": "all"}, "workers": [listed],
                                                             "page": {"hasMore": False}}})
        for changes, code in (
            ({}, 0),
            ({"record": None}, 0),  # dispatch-show names a later attempt of the Task.
            ({"dispatch": {"status": "completed"}}, 0),
            ({"dispatch": {"status": "cancelled"}}, 0),
            ({"dispatch": {"dispatchedAt": None}}, 0),  # Never launched.
            ({"dispatch": {"completedAt": "2026-12-09T09:23:36.999Z"}}, 0),
            ({"dispatch": {"status": "dispatched"}}, 7),
            ({"worker": {"state": "outcome_unknown"}}, 7),
            ({"worker": {"state": "starting"}}, 7),
            ({"worker": {"state": None}}, 7),
            ({"dispatch": {"completedAt": None}}, 7),
            ({"dispatch": {"completedAt": "2026-12-09T09:23:38Z"}}, 7),
            ({"dispatch": {"completedAt": "2026-12-07 04:31:27"}}, 7),  # Naive only where Orca writes SQLite time.
            ({"dispatch": {"dispatchedAt": "2026-12-09 09:24:00"}}, 7),  # Late launch from an old dispatch.
            ({"dispatch": {"createdAt": "2026-12-09 09:23:38"}}, 7),
            ({"dispatch": {"createdAt": None}}, 7),
            ({"dispatch": {"createdAt": "2026-12-07T04:31:27"}}, 7),  # Ambiguous: not Orca's SQLite form.
            ({"dispatch": {"createdAt": "2026-12-07 04:31"}}, 7),
            ({"dispatch": {"id": "ctx_other"}}, 7),
            ({"worker": {"startOptions": {"worktree": "new-top-level", "resolvedWorktreeId": "fixture::/elsewhere"}}}, 7),
            ({"resource": {"state": "exited"}}, 7),
            ({"projection": {"resource": {"state": "absent", "reason": "not_materialized", "worktreeId": None}}}, 7),
            ({"projection": {"resource": {"state": "absent", "reason": "not_materialized", "terminalId": "term_1"}}}, 7),
            ({"projection": {"resource": {"state": "absent", "reason": "not_materialized", "workspaceId": "ws_1"}}}, 7),
            ({"projection": {"resource": {"state": "active", "reason": "not_materialized"}}}, 7),
            ({"projection": {"resource": {"state": "absent", "reason": "unknown"}}}, 7),
            ({"projection": {"resource": {"state": "absent"}}}, 7),
            ({"projection": {"resource": {}}}, 7),
            ({"projection": {"resource": False}}, 7),
            ({"projection": {"workspace": {}}}, 7),
            ({"terminalResource": {"state": "absent", "reason": "not_materialized"}}, 7),
            ({"terminalResource": {"worktreeId": None}}, 7),
            ({"worker": {"worktreeId": ours}}, 7),
            ({"worker": {"worktreeId": "fixture::/elsewhere"}}, 0),  # Bound elsewhere: checked, not skipped.
        ):
            with self.subTest(changes=changes):
                show = {key: (dict(value, **changes.get(key, {})) if isinstance(value, dict) else value)
                        for key, value in shown.items()}
                show.update({key: value for key, value in changes.items() if key not in ("record", *shown)})
                record = {"id": "ctx_retry", "task_id": "task_8ce", "status": "dispatched"} if "record" in changes else None
                self.env.update(FAKE_RECOVERY_SHOWS=json.dumps({dispatch_id: show}),
                                FAKE_RECOVERY_DISPATCHES=json.dumps({"task_8ce": record}))
                Path(self.env["CALLS"]).write_text("")
                result = self.recover_claim(evidence, "--dry-run")
                self.assertEqual(result.returncode, code, result.stderr)
                calls = [c["args"][1] for c in self.records("CALLS")]
                self.assertEqual((calls.count("worker-list"), calls.count("dispatch-show"), calls.count("worker-show")),
                                 (1, 1, 1))
                if code == 7:
                    self.assertRegex(result.stderr, "dispatch without a verifiable worktree|Orca lists a dispatch")
                    continue
                skipped = [] if changes.get("worker", {}).get("worktreeId") else [dispatch_id]
                self.assertEqual(json.loads(result.stdout)["orca_inventory"], {
                    "rows": 1, "skipped": skipped, "checked": [dispatch_id],
                    "calls": {"worker-list": 1, "dispatch-show": 1, "worker-show": 1}})
        self.assertEqual(claim.read_bytes(), b"")

    def test_legacy_claim_recovery_refuses_incomplete_or_positive_launch_evidence(self):
        claim, evidence = self.legacy_claim()
        ledger_path = Path(self.env["ORCA_LEDGER"])
        orphan_at_worktree = {"projection": {"workspace": {"id": self.env["FAKE_NEW_WORKTREE"]}}}
        page = {"scope": {"source": "all"}, "workers": [], "page": {"hasMore": True, "nextCursor": "page-two"}}
        proof = evidence.read_bytes()
        for reason, env, launch, evidence_ok in (
            ("evidence", {}, None, False),
            ("agent", {"FAKE_OPEN_CLAUDE": "1"}, None, True),
            ("scope", {"FAKE_WORKER_LIST": json.dumps({"first": dict(page, scope={"source": "bound"})})}, None, True),
            ("dispatch", {"FAKE_WORKER_LIST": json.dumps({"first": page,
                "next": dict(page, workers=[orphan_at_worktree], page={"hasMore": False, "nextCursor": None})})}, None, True),
            ("ledger", {}, dict(dispatch_event="dispatch", dispatch="ctx_existing", company="personal", item=12,
                                lineage="T-original", quota_task="earlier-name", repair_round=1), True),
        ):
            with self.subTest(reason=reason):
                before = json.dumps(launch) + "\n" if launch else ""
                ledger_path.write_text(before)
                evidence.write_bytes(proof if evidence_ok else b"{}")
                self.env.update(env)
                try:
                    result = self.recover_claim(evidence, "--apply")
                finally:
                    for key in env:
                        self.env.pop(key)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(reason, result.stderr)
                self.assertEqual(claim.read_bytes(), b"")
                self.assertEqual(list(claim.parent.iterdir()), [claim])
                self.assertEqual(ledger_path.read_text(), before)
        self.assertNotIn("worker-start", [c["args"][1] for c in self.records("CALLS")])

    def test_legacy_claim_recovery_does_not_release_nonempty_claim_or_release_without_durable_audit(self):
        claim, evidence = self.legacy_claim()
        # Update the evidence timestamp too: nonempty contents alone must fence a post-invocation claim.
        claim.write_bytes(b"dispatch reservation v1\n")
        proof = json.loads(evidence.read_bytes())
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        result = self.recover_claim(evidence, "--apply")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("empty legacy claim", result.stderr)
        self.assertNotEqual(claim.read_bytes(), b"")
        claim.write_bytes(b"")
        self.write_json(evidence, dict(proof, claim_mtime_ns=claim.stat().st_mtime_ns))
        fd = os.open(claim.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            result = self.recover_claim(evidence, "--apply")
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertIn("locked", result.stderr)
        finally:
            os.close(fd)
        invalid_config = self.root / "invalid-omp.yml"
        invalid_config.write_text("modelRoles: []\n")
        self.env["OMP_CONFIG"] = str(invalid_config)
        result = self.recover_claim(evidence, "--apply")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("modelRoles", result.stderr)
        self.assertEqual(claim.read_bytes(), b"")
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        [backup] = claim.parent.glob("*.recovered-*")
        self.assertEqual(backup.stat().st_ino, claim.stat().st_ino)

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
        self.assertIn("--agent omp --model devin/claude-sonnet-5-6:high", result.stdout)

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

    def test_new_permission_history_scope_refusal_uses_current_task_identity(self):
        self.write_json(self.task, {"id": "T-old", "lineage": "first", "role": "implement",
                                    "tags": ["new_permission", "prod"]})
        self.assertEqual(self.launch().returncode, 4)
        for lineage, reasons in (("second", ["prod"]), ("first", ["new_permission", "prod"])):
            with self.subTest(lineage=lineage):
                self.write_json(self.task, {"id": "T-next", "lineage": lineage, "role": "implement"})
                stopped = self.launch("--repo", "id:other")
                self.assertEqual(stopped.returncode, 10, stopped.stderr)
                self.assertEqual(json.loads(stopped.stdout)["escalation_reasons"], reasons)
        self.assertEqual(self.starts(), [])

    def test_scope_refusal_reports_item_flags_with_malformed_task(self):
        self.write_json(self.task, {"id": "T-old", "lineage": "first", "role": "implement",
                                    "tags": ["new_permission", "prod"]})
        self.assertEqual(self.launch().returncode, 4)
        history = Path(self.env["ROUTE_LOG"]).read_bytes()
        judge = self.records("JEV_LOG")
        for raw in ('{"id":"T-next","lineage":"","role":"implement","tags":["waive_review"]}',
                    '{"id":"T-next","lineage":3,"role":"implement"}',
                    '{"id":"T-next","lineage":"second","role":"implement","tags":5}',
                    '{"id":"T-next","lineage":"second","role":"implement","tags":[5]}', '[1]', '{bad'):
            with self.subTest(raw=raw):
                self.task.write_text(raw, encoding="utf-8")
                stopped = self.launch("--repo", "id:other")
                self.assertEqual(stopped.returncode, 10, stopped.stderr)
                report = json.loads(stopped.stdout)
                self.assertEqual(report["refusal_reasons"], ["scope_refused"])
                expected = ["new_permission", "prod"]
                if "waive_review" in raw:
                    expected.append("waive_review")
                self.assertEqual(report["escalation_reasons"], expected)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records("JEV_LOG"), judge)
        self.assertEqual(Path(self.env["ROUTE_LOG"]).read_bytes(), history)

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

    def running_plan(self, **change):
        """A native plan worker in the ledger, under the ids the fake Orca reports for a running worker."""
        self.plan_task()
        self.native_plan_usage()
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["model_launched"], row["route_lane"]), (ASTRA63, "plan-astra63"))
        row = dict(row, dispatch="ctx_old", task="task_orca", **change)
        Path(self.env["ORCA_LEDGER"]).write_text(json.dumps(row) + "\n")
        self.plan_usage(codex=0, devin=.85)

    def test_native_astra63_plan_hands_off_to_devin(self):
        self.running_plan()
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["from_model"], row["model_launched"]), (ASTRA63, self.ASTRA_DEVIN))
        self.assertNotIn("route_lane", row)

    def test_stopped_devin_plan_returns_to_the_native_lane_as_a_retry(self):
        # A first native attempt leaves its overlay behind: the later native attempt must not collide with it.
        for earlier_native in (False, True):
            with self.subTest(earlier_native=earlier_native):
                self.running_plan(model_launched=self.ASTRA_DEVIN, model_requested=self.ASTRA_DEVIN,
                                  route_lane=None, attempt=2 if earlier_native else 1)
                [old] = self.records("ORCA_LEDGER")
                if not earlier_native:
                    old["checkpoint_id"] = str(uuid.uuid4())
                    Path(self.env["ORCA_LEDGER"]).write_text(json.dumps(old) + "\n")
                self.native_plan_usage()
                raw = json.loads(Path(self.env["USAGE"]).read_text())
                for report in raw["reports"]:
                    if report["provider"] == "devin":
                        report["metadata"]["overageBalanceUsd"] = -.2
                self.write_json(self.env["USAGE"], raw)
                if earlier_native:          # a terminal left open refuses the launch after the overlay is prepared
                    self.env["FAKE_EXACT_TERMINAL"] = "busy"
                    busy = self.retry("--running-credential", "101")
                    self.assertEqual(busy.returncode, 7, busy.stdout + busy.stderr)
                    self.assertIn("open terminal", busy.stderr)
                    del self.env["FAKE_EXACT_TERMINAL"]
                result = self.retry("--running-credential", "101")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                row = self.records("ORCA_LEDGER")[-1]
                self.assertEqual((row["from_model"], row["model_launched"], row["route_lane"], row["retry_of"]),
                                 (self.ASTRA_DEVIN, ASTRA63, "plan-astra63", "ctx_old"))
                scratch = self.root / ".conductor/claude-dispatch" / old["checkpoint_id"] / "scratch"
                self.assertEqual(stat.S_IMODE(scratch.stat().st_mode), 0o700)
                self.assertNotIn("hook_context_id", row)
                create = [c["args"] for c in self.records("CALLS") if c["args"][:2] == ["terminal", "create"]][-1]
                argv = shlex.split(create[create.index("--command") + 1])
                self.assertEqual(argv[argv.index("--model") + 1], ASTRA63.partition(":")[0])
                start = self.starts()[-1]
                self.assertEqual(start[start.index("--retry-of") + 1], "ctx_old")
                Path(self.env["ORCA_LEDGER"]).unlink()
                Path(self.env["STOPPED"]).unlink()

    def test_in_flight_astra62_handoff_is_refused_without_stopping_the_worker(self):
        retired = "devin/gpt-6-2-astra:high"
        for launched, extra, recorded in ((ASTRA62, (), 0), (retired, ("--running-credential", "101"), 0), (retired, (), 1)):
            with self.subTest(launched=launched, recorded=recorded):
                self.running_plan(model_launched=launched, route_lane=None)
                if recorded:        # the stop was already in the ledger before the upgrade
                    [old] = self.records("ORCA_LEDGER")
                    stop = dict(old, dispatch_event="quota_signal", provider="devin", reason="devin_seat_stopped",
                                credential_id=101, schema_version=1)
                    with open(self.env["ORCA_LEDGER"], "a") as handle:
                        handle.write(json.dumps(stop) + "\n")
                Path(self.env["USAGE"]).write_text("not json")      # a known seat stop must not stop the worker either
                result = self.retry(*extra)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("not in the routing model table", result.stderr)
                self.assertFalse(any(c["args"][1] == "worker-stop" for c in self.records("CALLS")))
                self.assertEqual(len(self.records("ORCA_LEDGER")), 1 + recorded)
                Path(self.env["ORCA_LEDGER"]).unlink()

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
        self.env["FAKE_START_MODEL"] = "claude-opus-5-6"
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
        self.env["CONDUCTOR_REQUIRE_OUTCOME_FROM"] = "2026-12-01"
        self.env["FAKE_FINAL_CHECKPOINT"] = "Updated by the old worker during stop.\n"
        preview = self.retry("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertFalse(Path(self.env["STOPPED"]).exists())
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.records("CALLS")
        stop = next(i for i, c in enumerate(calls) if c["args"][1] == "worker-stop")
        self.assertLess(stop, len(calls) - 1)
        self.assertEqual(calls[-1]["args"], ["orchestration", "worker-start", "--environment", "local",
            "--task", "task_orca", "--run", "run_test", "--retry-of", "ctx_old", "--worktree",
            "id:" + self.env["FAKE_NEW_WORKTREE"],
            "--agent", "omp", "--model", "devin/claude-sonnet-5-6:high", "--json", "--full", "--effort", "high"])
        self.assertEqual(shlex.split(preview.stdout.splitlines()[-1])[1:], calls[-1]["args"])
        [initial, retry] = self.records("ORCA_LEDGER")
        resume = self.root / "checkpoints" / (initial["checkpoint_id"] + ".md")
        self.assertIn(str(resume), calls[1]["spec"])
        self.assertEqual(resume.read_text(), self.env["FAKE_FINAL_CHECKPOINT"])
        self.assertEqual((retry["dispatch"], retry["retry_of"], retry["reason"], retry["sha"], retry["attempt"]),
                         ("ctx_new", "ctx_old", "window_5h", SHA, 2))
        self.assertNotIn("hook_context_id", retry)
        self.assertTrue(retry["auto_default"])
        self.assertEqual(retry["auto_default_reasons"], ["low_confidence"])
        self.assertEqual(retry["jev_choice"], "claude-sonnet-5-6")

    def release_fixture(self):
        shown = json.loads((ROOT / "tests/fixtures/orca-stopped-resource-release.json").read_text())
        shown["worker"]["worktreeId"] = shown["terminalResource"]["worktreeId"] = self.env["FAKE_NEW_WORKTREE"]
        shown["projection"]["workspace"]["id"] = self.env["FAKE_NEW_WORKTREE"]
        receipt = {"dispatchId": "ctx_old", "state": "stopped", "alreadySettled": True, "processAction": "none"}
        self.set_release_fixture(shown, receipt)
        return shown, receipt

    def set_release_fixture(self, shown, receipt):
        self.env.update(FAKE_RELEASE_SHOW=json.dumps(shown), FAKE_RELEASE_STOP=json.dumps(receipt))

    def assert_release_refused(self, result):
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertNotIn("worker-start", result.stdout)
        self.assertEqual([r["dispatch"] for r in self.records("ORCA_LEDGER")], ["ctx_old"])
        self.assertFalse((self.root / "checkpoints").exists())

    def test_handoff_resource_release_accepts_exact_clean_stop(self):
        self.prepare_retry()
        self.release_fixture()
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        [initial, retry] = self.records("ORCA_LEDGER")
        self.assertEqual(retry["retry_of"], initial["dispatch"])
        self.assertEqual(retry["dispatch"], "ctx_new")
        self.assertEqual((self.root / "checkpoints" / (initial["checkpoint_id"] + ".md")).read_text(),
                         self.checkpoint.read_text())

    def test_handoff_resource_release_accepts_matching_agent_terminal_residual(self):
        self.prepare_retry()
        shown, receipt = self.release_fixture()
        shown["worker"]["residualResources"] = [{
            "kind": "terminal", "role": "agent", "action": "created", "surface": "background",
            "id": shown["worker"]["agentTerminalHandle"],
        }]
        self.set_release_fixture(shown, receipt)
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        [initial, retry] = self.records("ORCA_LEDGER")
        self.assertEqual((retry["retry_of"], retry["dispatch"]), (initial["dispatch"], "ctx_new"))

    def test_handoff_resource_release_refuses_unproven_terminal_residuals(self):
        self.prepare_retry()
        shown, _ = self.release_fixture()
        agent = {"kind": "terminal", "role": "agent", "id": shown["worker"]["agentTerminalHandle"]}
        other = dict(agent, id="orca_session_id:other")
        for name, residuals, resource in (
            ("unreleased ownership", [agent], {"ownershipState": "retained"}),
            ("unreleased resource", [agent], {"releaseState": "retained"}),
            ("unrelated released resource", [agent], {"terminalHandle": other["id"]}),
            ("different handle", [other], {}),
            ("different kind", [dict(agent, kind="worktree")], {}),
            ("different role", [dict(agent, role="helper")], {}),
            ("two terminal handles", [agent, other], {}),
        ):
            with self.subTest(name=name):
                shown, receipt = self.release_fixture()
                shown["worker"]["residualResources"] = residuals
                shown["terminalResource"].update(resource)
                self.set_release_fixture(shown, receipt)
                result = self.retry()
                self.assert_release_refused(result)
                self.assertIn("did not prove the old writer's terminal release", result.stderr)

    def test_handoff_resource_release_accepts_explicit_clean_helper_stop(self):
        self.prepare_retry()
        shown, receipt = self.release_fixture()
        receipt.update(alreadySettled=False, processAction="closed_agent_terminal", helpers=[
            {"dispatchId": "ctx_helper", "creatorDispatchId": "ctx_old", "state": "stopped", "outcome": "stopped"}])
        self.set_release_fixture(shown, receipt)
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r["dispatch"] for r in self.records("ORCA_LEDGER")], ["ctx_old", "ctx_new"])

    def test_handoff_resource_release_refuses_inexact_or_conflicting_evidence(self):
        self.prepare_retry()
        for section, field, value in (
            ("terminalResource", "ownerDispatchId", "ctx_other"),
            ("terminalResource", "originDispatchId", "ctx_other"),
            ("terminalResource", "worktreeId", "fixture::/other"),
            ("terminalResource", "terminalHandle", "orca_session_id:other"),
            ("terminalResource", "ownershipState", "transferred"),
            ("terminalResource", "releaseState", "retained"),
            ("terminalResource", "releaseCompletedAt", "2026-12-07 04:31:48"),
            ("terminalResource", "releaseCompletedAt", None),
            ("terminalResource", "releaseError", "unconfirmed"),
            ("dispatch", "capabilityRevokedAt", None),
            ("dispatch", "status", "dispatched"),
            ("worker", "dispatchId", "ctx_other"),
            ("worker", "stage", "stop_requested"),
            ("worker", "residualResources", None),
            ("observation", "status", "live"),
            ("observation", "status", "unverifiable"),
            ("observation", "exactWorker", False),
            ("projection", "taskId", "task_other"),
            ("projection", "liveness", {"verdict": "live", "source": "resource_release"}),
        ):
            with self.subTest(section=section, field=field, value=value):
                shown, receipt = self.release_fixture()
                shown[section][field] = value
                self.set_release_fixture(shown, receipt)
                self.assert_release_refused(self.retry())

    def test_handoff_resource_release_refuses_handed_on_projection(self):
        self.prepare_retry()
        for terminal_state in ("retained", "released"):
            with self.subTest(terminal_state=terminal_state):
                shown, receipt = self.release_fixture()
                shown["projection"]["resource"].update(state="transferred", terminalState=terminal_state)
                self.set_release_fixture(shown, receipt)
                self.assert_release_refused(self.retry())

    def test_handoff_resource_release_refuses_unproven_helper_stop(self):
        self.prepare_retry()
        variants = (
            {"alreadySettled": None},  # partial receipt, with no helper or warning information
            {"warning": "helper stop was not confirmed"},
            {"helperWarning": "helpers not supported"},
            {"helperStopError": "unconfirmed"},
            {"helpers": None},
            {"helpers": [{"dispatchId": "ctx_helper", "state": "stopped"}]},
            {"helpers": [{"dispatchId": "ctx_helper", "state": "starting", "outcome": "starting"}]},
            {"helpers": [{"dispatchId": "ctx_helper", "state": "stopped", "outcome": "kept_open"}]},
        )
        for variant in variants:
            with self.subTest(variant=variant):
                shown, receipt = self.release_fixture()
                receipt.update(variant)
                self.set_release_fixture(shown, receipt)
                self.assert_release_refused(self.retry())

    def test_handoff_resource_release_refuses_unattested_empty_helper_list(self):
        self.prepare_retry()
        self.release_fixture()
        for key, value in (("FAKE_NO_HELPER_CAPABILITY", "1"), ("FAKE_STATUS_RUNTIME", "restarted"),
                           ("FAKE_STOP_RUNTIME", "")):
            with self.subTest(key=key), patch.dict(self.env, {key: value}):
                self.assert_release_refused(self.retry())

    def test_handoff_resource_release_refuses_successor_during_stop(self):
        self.prepare_retry()
        self.release_fixture()
        self.env["FAKE_LATEST_AFTER_STOP"] = "1"
        result = self.retry()
        self.assert_release_refused(result)
        self.assertIn("no longer the latest attempt", result.stderr)

    def test_handoff_resource_release_preserves_orcas_atomic_retry_guard(self):
        self.prepare_retry()
        self.release_fixture()
        self.env["FAKE_RETRY_RACE"] = "1"
        result = self.retry()
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("task_not_startable", result.stderr)
        self.assertEqual([r["dispatch"] for r in self.records("ORCA_LEDGER")], ["ctx_old"])
        self.assertEqual(self.records("CALLS")[-1]["args"][1], "worker-start")

    def test_handoff_resource_release_dry_run_never_stops_or_starts(self):
        self.prepare_retry()
        self.release_fixture()
        before = self.records("CALLS")
        state = Path(self.env["QUOTA_STATE"]).read_bytes()
        result = self.retry("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("worker-stop", result.stdout)
        self.assertIn("worker-start", result.stdout)
        self.assertEqual([c["args"][1] for c in self.records("CALLS")[len(before):]],
                         ["worker-show", "show", "dispatch-show"])
        self.assertEqual(Path(self.env["QUOTA_STATE"]).read_bytes(), state)
        self.assertEqual([r["dispatch"] for r in self.records("ORCA_LEDGER")], ["ctx_old"])
        self.assertFalse((self.root / "checkpoints").exists())

    def test_p11_scratch_wrong_mode_made_by_worker(self):
        self.prepare_retry()
        [initial] = self.records("ORCA_LEDGER")
        scratch = self.root / ".conductor/claude-dispatch" / initial["checkpoint_id"] / "scratch"
        evidence = scratch / "keep"
        evidence.write_text("worker evidence")
        scratch.chmod(0o755)
        scratch.parent.chmod(0o775)
        self.env["FAKE_PRIVATE_AT_STOP"] = str(scratch)
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(evidence.read_text(), "worker evidence")
        self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (scratch.parent, scratch)], [0o700, 0o700])

    def test_handoff_recreates_scratch_removed_by_sweep(self):
        self.prepare_retry()
        [initial] = self.records("ORCA_LEDGER")
        scratch = self.root / ".conductor/claude-dispatch" / initial["checkpoint_id"] / "scratch"
        shutil.rmtree(scratch)
        result = self.retry()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["checkpoint_id"], initial["checkpoint_id"])
        self.assertEqual(stat.S_IMODE(scratch.stat().st_mode), 0o700)

    def test_handoff_rejects_symlinked_storage_before_worker_stop(self):
        self.prepare_retry()
        [initial] = self.records("ORCA_LEDGER")
        directory = self.root / ".conductor/claude-dispatch" / initial["checkpoint_id"]
        outside = self.root / "outside"
        outside.mkdir(mode=0o755)
        for path in (directory / "scratch", directory):
            with self.subTest(path=path):
                moved = path.with_name("moved")
                path.rename(moved)
                path.symlink_to(outside)
                result = self.retry()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("symlink", result.stderr)
                self.assertFalse(Path(self.env["STOPPED"]).exists())
                self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o755)
                path.unlink()
                moved.rename(path)

    def test_handoff_storage_preflight_refuses_a_foreign_owner(self):
        scratch = self.root / ".conductor/claude-dispatch/run/scratch"
        scratch.mkdir(parents=True, mode=0o755)
        scratch.parent.chmod(0o755)
        lstat = Path.lstat
        for path in (scratch.parent, scratch):
            with self.subTest(path=path):
                def foreign_owner(candidate):
                    info = lstat(candidate)
                    if candidate == path:
                        return os.stat_result((*info[:4], os.geteuid() + 1, *info[5:]))
                    return info
                with patch.object(Path, "lstat", foreign_owner):
                    with self.assertRaisesRegex(dispatch.DispatchError, "owned by the current user"):
                        dispatch._prepare_scratch(scratch, True, False, preflight=True)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o755)

    def test_p20_flags_accumulate(self):
        self.env["FAKE_FLAG_AT_START"] = "test_weakening"
        self.prepare_retry()
        [initial] = self.records("ORCA_LEDGER")
        flags = self.root / ".conductor/hook-flags.jsonl"

        def hop(*args):
            result = self.retry(*args)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            rows = self.records("ORCA_LEDGER")
            newest = rows[-1]
            for i, row in enumerate(rows[:-1]):
                if row["dispatch"] == "ctx_old":
                    row["dispatch"] = f"ctx_hist{i}"
            rows[-1] = dict(newest, dispatch="ctx_old")
            Path(self.env["ORCA_LEDGER"]).write_text("".join(json.dumps(row) + "\n" for row in rows))
            Path(self.env["STOPPED"]).unlink()
            Path(self.env["QUOTA_STATE"]).unlink(missing_ok=True)
            return newest

        self.assertEqual(hop()["flags"], ["test_weakening"])
        self.env.pop("FAKE_FLAG_AT_START")
        for flag in (None, "guard_tamper"):
            with self.subTest(flag=flag):
                raw = self.native_usage()
                for report in raw["reports"]:
                    if report["provider"] == "devin":
                        report["metadata"]["overageBalanceUsd"] = -.2
                self.write_json(self.env["USAGE"], raw)
                if flag:
                    self.env["FAKE_FLAG_AT_START"] = flag
                claude = hop("--running-credential", "101")
                self.assertNotIn("flags", claude)
                self.assertEqual(claude["hook_context_id"], initial["hook_context_id"])
                self.write_json(self.env["USAGE"], usage(anthropic=(0.9, 0.91, 6 * DAY)))
                self.assertEqual(hop().get("flags", []), [flag] if flag else [])
        self.assertEqual([json.loads(line)["flag"] for line in flags.read_text().splitlines()],
                         ["test_weakening", "guard_tamper"])

    def test_handoff_back_to_claude_reuses_writable_checkpoint_and_scratch(self):
        self.prepare_retry()
        [original] = self.records("ORCA_LEDGER")
        checkpoint_id = original["checkpoint_id"]
        directory = self.root / ".conductor/claude-dispatch" / checkpoint_id
        evidence = directory / "scratch/evidence"
        evidence.write_text("keep")
        # Model a stopped Devin retry retaining the first launch's validated Claude scope.
        predecessor = dict(original, model_launched=f"devin/{SONNET.split('/', 1)[1]}", provider="devin")
        del predecessor["hook_context_id"]
        Path(self.env["ORCA_LEDGER"]).write_text(json.dumps(predecessor) + "\n")
        raw = self.native_usage()
        for report in raw["reports"]:
            if report["provider"] == "devin":
                report["metadata"]["overageBalanceUsd"] = -.2
        self.write_json(self.env["USAGE"], raw)
        scope, run = directory / "scope.json", directory / "run.json"
        scope.write_text("old")
        run.write_text("old")
        with scope.open() as old_scope, run.open() as old_run:
            result = self.retry("--running-credential", "101")
            self.assertEqual(result.returncode, 0, result.stderr)
            replacement = self.records("ORCA_LEDGER")[-1]
            self.assertEqual((replacement["model_launched"], replacement["hook_context_id"]), (SONNET, checkpoint_id))
            self.assertEqual((old_scope.read(), old_run.read()), ("old", "old"))
        self.assertEqual(evidence.read_text(), "keep")
        checkpoint = self.root.resolve() / "checkpoints" / f"{checkpoint_id}.md"
        self.assertEqual(json.loads(run.read_text()), dict(schema_version=1, dispatch_id=checkpoint_id,
                                                            checkpoint=str(checkpoint)))
        self.assertEqual(json.loads(scope.read_text())["files_in_scope"], ["src/fixture.py"])
        self.assertEqual(set(p.name for p in directory.iterdir()), {"scope.json", "run.json", "scratch"})
        settings = json.loads(Path(self.env["GUARD_AT_START"]).read_text())["settings"]
        worktree = Path(self.env["FAKE_NEW_WORKTREE"].split("::", 1)[1])
        for path in (checkpoint, evidence):
            payload = dict(cwd=str(worktree), session_id="fixture", hook_event_name="PreToolUse",
                           tool_name="Write", tool_input=dict(file_path=str(path), content="new evidence"))
            guard = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "hooks/claude-code/conductor_guard.py"), "pre"],
                                   input=json.dumps(payload), env=dict(self.env, **settings["env"]),
                                   text=True, capture_output=True)
            self.assertEqual((guard.returncode, guard.stdout), (0, ""), guard.stdout + guard.stderr)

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

    def test_handoff_warns_if_predecessor_hook_log_was_replaced_or_truncated(self):
        old = dict(hook_context_id="hook", checkpoint_id="hook", attempt=3, quota_task="task")
        flag = json.dumps(dict(schema_version=1, dispatch="hook", task="task", flag="test_weakening")) + "\n"
        for change in ("replace", "truncate"):
            with self.subTest(change=change), patch.object(dispatch.common, "HOME", str(self.root)):
                path = self.root / ".conductor/hook-flags.jsonl"
                path.parent.mkdir(mode=0o700, exist_ok=True)
                path.write_text("\n" * len(flag) + flag)
                old["hook_flags_start"] = dispatch._hook_flags_start()
                if change == "replace":
                    path.rename(path.with_suffix(".old"))
                    path.write_text("\n" * (2 * len(flag)) + flag)
                else:
                    path.write_text(flag)
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(dispatch._handoff_hook_flags(old), [])
                self.assertEqual(stderr.getvalue().splitlines(), [
                    "dispatch: could not read predecessor's Claude hook flags: hook log was replaced or truncated"
                ])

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
        self.write_json(self.env["USAGE"], self.native_usage())
        result = self.retry("--rate-limited")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--agent omp --model devin/claude-sonnet-5-6:high", result.stdout)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["reason"], "rate_limit_429")

    def test_weekly_exhausted_without_attribution_is_ledgered_without_a_blind_retry(self):
        self.prepare_retry()
        [initial] = self.records("ORCA_LEDGER")
        initial.update(model_launched="devin/claude-sonnet-5-6:high", provider="devin")
        Path(self.env["ORCA_LEDGER"]).write_text(json.dumps(initial) + "\n", encoding="utf-8")
        result = self.retry("--weekly-exhausted")
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertIn("weekly_exhausted", result.stderr)
        original, signal = self.records("ORCA_LEDGER")
        self.assertEqual((signal["dispatch"], signal["reason"], signal["outcome"]),
                         (original["dispatch"], "weekly_exhausted", "pending"))
        self.assertNotIn("credential_id", signal)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(Path(self.env["STOPPED"]).exists())

    def test_weekly_signal_redecides_and_fences_the_writer_before_trying_a_different_credential(self):
        self.gpt_task()
        self.gpt_usage(devin=.8)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        agent_dir = Path(self.env["PI_CODING_AGENT_DIR"])
        # Gate-only exclusion is not enough if OMP can pick the failing credential again.
        waiting = self.retry("--weekly-exhausted", "--credential-id", "101")
        self.assertEqual(waiting.returncode, 5, waiting.stderr)
        self.assertFalse(Path(self.env["STOPPED"]).exists())
        self.assertEqual(len(self.starts()), 1)
        make_db(agent_dir, [(101, "oauth", None), (102, "api_key", None)],
                [(101, "devin:oauth", int((NOW + DAY) * 1000))])
        result = self.retry()  # fetches the exact predecessor's already-ledgered weekly signal
        self.assertEqual(result.returncode, 0, result.stderr)
        original, signal, retry = self.records("ORCA_LEDGER")
        self.assertEqual((signal["reason"], signal["credential_id"], signal["outcome"]),
                         ("weekly_exhausted", 101, "pending"))
        self.assertEqual((retry["retry_of"], retry["reason"], retry["selected"], retry["checkpoint_id"]),
                         (original["dispatch"], "weekly_exhausted", original["selected"], original["checkpoint_id"]))
        self.assertEqual([call["args"][1] for call in self.records("CALLS")][-4:],
                         ["worker-show", "dispatch-show", "show", "worker-start"])
        self.assertTrue(Path(self.env["STOPPED"]).exists())

    def test_inflight_negative_overage_fences_before_handoff_to_healthy_native_lane(self):
        self.gpt_task()
        self.gpt_usage(devin=.8)
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        [initial] = self.records("ORCA_LEDGER")
        self.assertEqual(initial["provider"], "devin")
        raw = self.native_usage()
        for report in raw["reports"]:
            if report["provider"] == "devin":
                report["metadata"]["overageBalanceUsd"] = -.2
        self.write_json(self.env["USAGE"], raw)
        result = self.retry("--running-credential", "101")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        original, signal, retry = self.records("ORCA_LEDGER")
        self.assertEqual((signal["credential_id"], retry["retry_of"], retry["selected"]),
                         (101, original["dispatch"], SOL))
        calls = [c["args"][1] for c in self.records("CALLS")]
        self.assertIn("worker-stop", calls)
        self.assertLess(calls.index("worker-stop"), len(calls) - 1)
        self.assertEqual(calls[-1], "worker-start")

    def test_launch_reports_stale_unblocked_slots_without_flipping_or_starting(self):
        self.gpt_task()
        self.write_json(self.env["USAGE"], usage(codex=tuple((name, 0, DAY) for name in self.CODEX),
                                                 devin=(("used@example.test", 0, DAY), ("good@example.test", 1, DAY))))
        report = self.launch()
        self.assertEqual(report.returncode, 5, report.stderr)
        self.assertIn("devin_stale_credentials: 101", report.stderr)
        self.assertFalse(self.starts())
        make_db(Path(self.env["PI_CODING_AGENT_DIR"]), [(101, "oauth", None), (102, "api_key", None)],
                [(101, "devin:oauth", int((NOW + DAY) * 1000))])
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["selected"], "devin/gpt-6-2-sol:high")

    def test_launch_refuses_a_selectable_seat_at_the_sweep_entry_margin(self):
        self.gpt_task()
        self.write_json(self.env["USAGE"], usage(
            devin=(("floor@example.test", .01, DAY), ("sweep@example.test", .10, DAY))))
        result = self.launch()
        self.assertEqual(result.returncode, dispatch.WAIT, result.stderr)
        self.assertIn("dispatch: devin_stale_credentials: 101", result.stderr.splitlines())
        self.assertFalse(self.starts())

        make_db(Path(self.env["PI_CODING_AGENT_DIR"]), [(101, "oauth", None), (102, "api_key", None)],
                [(101, "devin:oauth", int((NOW + DAY) * 1000))])
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["selected"], "devin/gpt-6-2-sol:high")

    def test_launch_waits_for_selectable_devin_seat_without_a_reading(self):
        self.gpt_task()
        raw = usage(codex=tuple((name, 0, DAY) for name in self.CODEX), devin=((None, 1.0, DAY),))
        next(row for row in raw["reports"] if row["provider"] == "devin")["metadata"]["credentialId"] = 18
        self.write_json(self.env["USAGE"], raw)
        agent_dir = Path(self.env["PI_CODING_AGENT_DIR"])
        credentials = [(10, "oauth", None), (18, "api_key", None)]
        make_db(agent_dir, credentials)

        result = self.launch()
        self.assertEqual(result.returncode, dispatch.WAIT, result.stdout + result.stderr)
        self.assertIn("dispatch: devin_stale_credentials: 10", result.stderr.splitlines())
        self.assertFalse(self.starts())

        make_db(agent_dir, credentials, [(10, "devin:oauth", int((NOW + DAY) * 1000))])
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["selected"], "devin/gpt-6-2-sol:high")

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

    DELEGATE = "e91d3982-20f9-42db-8fc0-84ba99f298b4"
    ASK_BOT = "28739996-0be9-4bd8-8414-1c7677c1b4e4"

    def delegation(self, *, audit_exit=4, **task_changes):
        task = dict({"id": "T-delegated", "role": "implement", "tier": "S", "high_risk": True}, **task_changes)
        if task["id"] is None:
            del task["id"]
        self.write_json(self.task, task)
        audit = subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "model-route",
                                "--task", str(self.task), "--profile", "personal", "--item", "12"],
                               capture_output=True, text=True, env=self.env)
        self.assertEqual(audit.returncode, audit_exit, audit.stdout + audit.stderr)
        self.delegated_selector = json.loads(audit.stdout)["selector"]
        grant = {"id": "e14413", "kind": "commented", "actor": {"kind": "owner"},
                 "at": 1000, "data": {"text": "Nho Mini can answer after 15 minutes.\n"}}
        self.grant = {"item": 487, "event": grant["id"], "text_sha256": sha256(grant["data"]["text"].encode()).hexdigest(),
                      "bot_id": self.DELEGATE, "wait_minutes": 15}
        self.set_delegation(self.grant)
        self.question = {"id": "e14420", "kind": "commented", "at": 10000,
                         "actor": {"kind": "bot", "botId": self.ASK_BOT},
                         "data": {"text": "Can we run?", "ask": {"questions": [{"prompt": "Can we run?"}]}}}
        self.approval = {"id": "e14421", "kind": "commented", "at": self.question["at"] + 900000,
                         "actor": {"kind": "bot", "botId": self.DELEGATE},
                         "data": {"text": "  " + self.delegated_text() + "\n"}}
        self.events = {"487": [grant, self.approval], "12": [self.question]}

    def set_delegation(self, value):
        profile = json.loads(self.profile.read_text())
        if value is None:
            profile.pop("delegated_approval")
        else:
            profile["delegated_approval"] = value
        self.write_json(self.profile, profile)

    def delegated_text(self, **changes):
        task = json.loads(self.task.read_bytes())
        fields = dict(profile="personal", item=12, repo="id:fixture", worktree="new-child",
                      task=task.get("id"), role=task["role"], selector=self.delegated_selector,
                      task_sha256=sha256(self.task.read_bytes()).hexdigest(),
                      spec_sha256=sha256(self.spec.read_bytes()).hexdigest(), question=self.question["id"])
        return "approve-delegated " + json.dumps(dict(fields, **changes), sort_keys=True, separators=(",", ":"))

    def delegated_record(self, *extra, selector=None, approver="delegate", question=None):
        self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
        question_arg = ("--question-ref", question or self.question["id"]) if approver == "delegate" else ()
        return self.record_decision("--owner-ref", self.approval["id"], *question_arg, *extra,
                                    selector=selector or self.delegated_selector, approver=approver)

    def delegated_receipt(self):
        result = self.delegated_record()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)["id"]

    def assert_delegated_refused(self, reason, *extra, **opts):
        result = self.delegated_record(*extra, **opts)
        self.assertIn(result.returncode, (2, 9), result.stdout + result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertEqual(self.starts(), [])
        return result

    def delegated_owner_event(self, kind="commented"):
        return {"id": "e14422", "kind": kind, "at": self.question["at"] + 1000,
                "actor": {"kind": "owner"}, "data": {"text": "Do not run."}}

    def test_delegate_starts_at_exactly_fifteen_minutes_and_keeps_owner_gate(self):
        self.delegation()
        self.events["12"].insert(0, dict(self.delegated_owner_event(), id="e14419", at=9999))
        decision = self.delegated_receipt()
        record = json.loads(self.decision_file(decision).read_bytes())
        self.assertEqual(record["expires_at"] - record["issued_at"], 7200)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        for entry in (record, row):
            self.assertEqual(entry["approver"], "delegate")
            self.assertEqual(entry["delegated_approval"], self.grant)
            self.assertEqual(entry["question_ref"], self.question["id"])
            self.assertEqual(entry["approval_ref"], self.approval["id"])
            self.assertNotIn("owner_ref", entry)
            self.assertIn("high_risk", entry["risk_flags"])
        self.assertEqual(row["model_launched"], self.delegated_selector)
        next_run = self.launch()
        self.assertEqual(next_run.returncode, 4, next_run.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_delegate_refuses_at_fourteen_minutes_fifty_nine_seconds(self):
        self.delegation()
        self.approval["at"] -= 1000
        result = self.assert_delegated_refused("wait")
        self.assertIn(self.delegated_text(), result.stderr)

    def test_delegate_refuses_owner_answer_before_record(self):
        self.delegation()
        self.events["12"].append(self.delegated_owner_event())
        self.assert_delegated_refused("owner acted")

    def test_delegate_refuses_owner_status_change(self):
        self.delegation()
        self.events["12"].append(self.delegated_owner_event("status"))
        self.assert_delegated_refused("owner acted")

    def test_delegate_load_rechecks_lifetime(self):
        self.delegation()
        decision = self.delegated_receipt()
        expires = self.receipt(decision)["expires_at"]
        for lifetime in (0, 7201):
            with self.subTest(lifetime=lifetime):
                self.rewrite_implement_receipt(decision, issued_at=expires - lifetime)
                result = self.launch("--decision", decision, "--dry-run")
                self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
                self.assertIn("TTL cannot exceed 2 hours", result.stderr)

    def test_delegate_load_rechecks_both_event_claims(self):
        self.delegation()
        decision = self.delegated_receipt()
        for item, event, label in ((12, self.question, "question"), (487, self.approval, "delegate approval")):
            with self.subTest(event=label):
                key = sha256(f"{item}:{event['id']}".encode()).hexdigest()
                claim = self.decision_file(decision).parent / f"owner-event-{key}.claim"
                claim.write_text("0" * 32)
                result = self.launch("--decision", decision, "--dry-run")
                claim.write_text(decision)
                self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
                self.assertIn(f"{label} event claim does not match", result.stderr)

    def test_delegate_load_rejects_changed_evidence_even_after_wait(self):
        self.delegation()
        decision = self.delegated_receipt()
        self.approval["at"] += 1
        self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
        result = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("delegated approval evidence changed", result.stderr)

    def test_delegate_load_rejects_new_non_owner_risk_flag(self):
        self.delegation()
        decision = self.delegated_receipt()
        original = self.task.read_bytes()
        self.delegation(context_tokens=300000)
        self.task.write_bytes(original)
        result = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("new risk flags", result.stderr)

    def test_delegate_rejects_question_timestamp_change_after_load(self):
        self.delegation()
        decision = self.delegated_receipt()
        self.env["FAKE_RETIME_QUESTION"] = "1"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("question timestamp changed", result.stderr)
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(self.starts(), [])

    def test_delegate_refuses_new_owner_answer_when_loading_receipt(self):
        self.delegation()
        decision = self.delegated_receipt()
        self.events["12"].append(self.delegated_owner_event())
        self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("owner acted", result.stderr)
        self.assertEqual(self.records("CALLS"), [])

    def test_delegate_refuses_owner_answer_after_load_before_start(self):
        self.delegation()
        decision = self.delegated_receipt()
        self.env["FAKE_DELEGATION_LATE_ANSWER"] = "worktree create"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("owner acted", result.stderr)
        self.assertEqual(self.starts(), [])
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())

    def test_delegate_rechecks_after_omp_terminal_create_before_delivering_brief(self):
        self.plan_task()
        self.plan_usage()
        self.delegation(role="plan")
        decision = self.delegated_receipt()
        self.env["FAKE_DELEGATION_LATE_ANSWER"] = "terminal create"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("owner acted", result.stderr)
        self.assertEqual(self.starts(), [])
        self.assertIn(["terminal", "close"], [call["args"][:2] for call in self.records("CALLS")])

    def delegated_omp_repair(self):
        self.plan_task()
        self.gpt_usage(codex=.9)
        self.delegation(tier="M", send_backs=1, lineage="T-original")
        self.assertEqual(self.delegated_selector, SOL)
        decision = self.delegated_receipt()
        self.env["FIXTURE_REVIEW_DECISION"] = decision  # The fake checks consumption at terminal adoption.
        return decision

    def assert_delegated_repair_released(self, decision):
        self.assertEqual(self.starts(), [])
        self.assertIn(["terminal", "close"], [call["args"][:2] for call in self.records("CALLS")])
        self.assertEqual((self.decision_file(decision).with_suffix(".used").exists(), self.repair_claim().exists()),
                         (False, False))

    def test_delegate_omp_repair_owner_answer_frees_round_for_owner(self):
        decision = self.delegated_omp_repair()
        self.env["FAKE_DELEGATION_LATE_ANSWER"] = "terminal create"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("owner acted", result.stderr)
        self.assert_delegated_repair_released(decision)

        del self.env["FAKE_DELEGATION_LATE_ANSWER"]
        self.events["12"].append(dict(self.delegated_owner_event(), id="e14499", at=2000000, data={"text": "Hold this run."}))
        self.events["12"].append(dict(self.delegated_owner_event(), id="e14500", at=2000001, data={"text": "Run on Sol."}))
        self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
        owner = self.approved("--owner-ref", self.events["12"][-1]["id"], selector=SOL)
        result = self.launch("--decision", owner)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.starts()), 1)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["approver"], row["decision_id"], row["repair_round"]), ("owner", owner, 1))

    def test_delegate_omp_repair_unconfirmed_terminal_allows_same_receipt(self):
        decision = self.delegated_omp_repair()
        self.env["FAKE_EXACT_TERMINAL"] = "no-omp"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("did not confirm the pinned OMP process", result.stderr)
        self.assert_delegated_repair_released(decision)

        del self.env["FAKE_EXACT_TERMINAL"]
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertTrue(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(json.loads(self.repair_claim().read_bytes()), {"task": "T-delegated"})

    def test_delegate_omp_repair_closed_output_before_start_allows_same_receipt(self):
        decision = self.delegated_omp_repair()
        self.env["FIXTURE_TERMINAL_FAULT"] = "print"                            # closes after the terminal create line
        result = self.launch("--decision", decision)
        self.assertIn("terminal create", result.stdout)
        self.assertNotIn("worker-start", result.stdout)
        self.assert_delegated_repair_released(decision)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Broken pipe", result.stderr)

        del self.env["FIXTURE_TERMINAL_FAULT"]
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sum("worker-start" in line for line in result.stdout.splitlines()), 1)
        self.assertEqual(len(self.starts()), 1)
        self.assertTrue(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(json.loads(self.repair_claim().read_bytes()), {"task": "T-delegated"})

    def test_delegate_omp_repair_failed_receipt_claim_frees_round(self):
        decision = self.delegated_omp_repair()
        self.env["FIXTURE_TERMINAL_FAULT"] = "consume"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("could not reserve route decision", result.stderr)
        self.assert_delegated_repair_released(decision)

    def test_delegate_records_one_outcome_for_an_accepted_start(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):  # The fake's IDs without and with a terminal.
            for state in ("starting", "outcome_unknown"):
                with self.subTest(selector=selector, state=state):
                    self.delegated_start(selector, state)
                    self.env["FAKE_START_STATE"] = state
                    result = self.launch("--decision", self.delegated_receipt())
                    self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                    self.assertIn(f"Orca recorded {dispatch_id} ({state})", result.stderr)
                    self.assertEqual([(row["dispatch_event"], row["dispatch"], row["outcome"], row["approver"])
                                      for row in self.records("ORCA_LEDGER")],
                                     [("dispatch", dispatch_id, "pending", "delegate")])

    def delegated_repair(self, selector, case):
        """delegated_start with repair round 1 and a recorded receipt."""
        self.delegated_start(selector, case, send_backs=1, lineage="T-original")
        return self.delegated_receipt()

    def assert_delegated_repair_spent(self, decision, starts):
        self.assertTrue(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(json.loads(self.repair_claim().read_bytes()), {"task": json.loads(self.task.read_bytes())["id"]})
        self.assertEqual(len(self.starts()), starts)

    def test_delegated_run_keeps_the_dispatch_when_later_steps_fail(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):
            for fault, recorded, printed, messages in (
                    ("print", True, False, ["could not be printed"]),
                    ("ledger", False, True, ["ledger write failed: [Errno 28]"]),
                    ("guard", True, True, ["cleanup failed: [Errno 5]"]),
                    ("ledger+guard", False, True, ["ledger write failed: [Errno 28]", "cleanup failed: [Errno 5]"])):
                for state in ("ready", "starting"):
                    with self.subTest(selector=selector, fault=fault, state=state):
                        decision, before = self.delegated_repair(selector, f"{fault}-{state}"), len(self.starts())
                        self.env.update(FIXTURE_START_FAULT=fault, FAKE_START_STATE=state)
                        result = self.launch("--decision", decision)
                        del self.env["FIXTURE_START_FAULT"]
                        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                        self.assertEqual([(row["dispatch_event"], row["dispatch"], row["outcome"], row["approver"])
                                          for row in self.records("ORCA_LEDGER")],
                                         [("dispatch", dispatch_id, "pending", "delegate")] if recorded else [])
                        self.assertEqual(result.stdout.count(f'"dispatchId": "{dispatch_id}"'), int(printed), result.stdout)
                        for message in (dispatch_id, *messages):
                            self.assertIn(message, result.stderr)
                        self.assert_delegated_repair_spent(decision, before + 1)
                        again = self.launch("--decision", decision)
                        self.assertNotEqual(again.returncode, 0, again.stdout)
                        self.assert_delegated_repair_spent(decision, before + 1)

    def test_delegated_run_prints_a_clean_receipt_once(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):
            with self.subTest(selector=selector):
                decision, before = self.delegated_repair(selector, "clean"), len(self.starts())
                result = self.launch("--decision", decision)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout.count(f'"dispatchId": "{dispatch_id}"'), 1, result.stdout)
                [row] = self.records("ORCA_LEDGER")
                self.assertEqual((row["dispatch_event"], row["dispatch"], row["model_launched"]),
                                 ("dispatch", dispatch_id, selector))
                self.assert_delegated_repair_spent(decision, before + 1)

    def test_delegated_run_records_an_accepted_start_with_an_unreadable_launch_model(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):
            for launch in (["claude"], {"effective": "claude"}):
                with self.subTest(selector=selector, launch=launch):
                    decision, before = self.delegated_repair(selector, "launch"), len(self.starts())
                    self.env["FAKE_START_LAUNCH"] = json.dumps(launch)
                    result = self.launch("--decision", decision)
                    del self.env["FAKE_START_LAUNCH"]
                    self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                    self.assertIn(f"did not confirm the selected launch model for {dispatch_id}", result.stderr)
                    [row] = self.records("ORCA_LEDGER")
                    self.assertEqual((row["dispatch_event"], row["dispatch"], row["model_launched"]),
                                     ("dispatch", dispatch_id, None))
                    self.assert_delegated_repair_spent(decision, before + 1)

    def test_delegated_run_names_the_dispatch_when_the_ledger_policy_is_malformed(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):
            with self.subTest(selector=selector):
                decision, before = self.delegated_repair(selector, "policy"), len(self.starts())
                self.env["FIXTURE_START_FAULT"] = "provenance"
                result = self.launch("--decision", decision)
                del self.env["FIXTURE_START_FAULT"]
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                self.assertIn(f"Orca accepted {dispatch_id}", result.stderr)
                self.assertEqual(self.records("ORCA_LEDGER"), [])
                self.assert_delegated_repair_spent(decision, before + 1)

    def assert_delegated_start_named(self, selector, dispatch_id, case, messages, *, recorded=False, **env):
        """An accepted start followed by an unexpected error: exit 7 with the ID, the receipt, and never a refusal."""
        decision, before = self.delegated_repair(selector, case), len(self.starts())
        with patch.dict(self.env, env):
            result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        for message in (f"Orca accepted {dispatch_id}", *messages):
            self.assertIn(message, result.stderr)
        self.assertEqual(result.stdout.count(f'"dispatchId": "{dispatch_id}"'), 1, result.stdout)
        self.assertEqual([(row["dispatch_event"], row["dispatch"]) for row in self.records("ORCA_LEDGER")],
                         [("dispatch", dispatch_id)] if recorded else [])
        self.assert_delegated_repair_spent(decision, before + 1)
        return result

    def test_delegated_run_names_the_dispatch_after_any_error_in_the_ledger_step(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):
            for case, value, cause in (("index", "!!int ''", "string index out of range"),
                                       ("nesting", "[" * 550 + "]" * 550, "maximum recursion depth exceeded")):
                with self.subTest(selector=selector, case=case):
                    config = self.root / f"{case}.yml"
                    config.write_text(f"modelRoles: {{default: {value}}}\n", encoding="utf-8")
                    result = self.assert_delegated_start_named(
                        selector, dispatch_id, case, [f"ledger write failed: {cause}"], OMP_CONFIG=str(config))
                    self.assertNotIn("cleanup failed", result.stderr)
            with self.subTest(selector=selector, case="TypeError"):
                result = self.assert_delegated_start_named(
                    selector, dispatch_id, "type", ["ledger write failed: policy is not an object"],
                    FIXTURE_START_FAULT="provenance")
                self.assertNotIn("cleanup failed", result.stderr)

    def test_delegated_run_names_the_dispatch_after_any_error_in_the_cleanup(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):
            with self.subTest(selector=selector, case="cleanup"):
                result = self.assert_delegated_start_named(
                    selector, dispatch_id, "cleanup", ["cleanup failed: RuntimeError()"], recorded=True,
                    FIXTURE_START_FAULT="guard-runtime")
                self.assertNotIn("ledger write failed", result.stderr)
            with self.subTest(selector=selector, case="both"):
                self.assert_delegated_start_named(
                    selector, dispatch_id, "both", ["ledger write failed: [Errno 28]", "cleanup failed: RuntimeError()"],
                    FIXTURE_START_FAULT="ledger+guard-runtime")

    MALFORMED_STARTS = ({"FAKE_START_IDS": '{"dispatchId": " "}'}, {"FAKE_START_IDS": '{"taskId": " "}'},
                        {"FAKE_START_OK": '"false"'})

    def test_delegated_run_does_not_confirm_a_malformed_start_receipt(self):
        for selector in (SONNET, SOL):
            for env in self.MALFORMED_STARTS:
                with self.subTest(selector=selector, env=env):
                    decision, before = self.delegated_repair(selector, "malformed"), len(self.starts())
                    with patch.dict(self.env, env):
                        result = self.launch("--decision", decision)
                    self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                    self.assertIn("did not confirm a worker start", result.stderr)
                    self.assertEqual(result.stdout.count('"dispatchId": '), 1, result.stdout)
                    [row] = self.records("ORCA_LEDGER")
                    self.assertEqual((row["dispatch_event"], row["dispatch"], row["outcome"]),
                                     ("dispatch_refused", None, "failed"))
                    self.assert_delegated_repair_spent(decision, before + 1)

    def test_run_without_a_delegated_receipt_reads_the_start_receipt_as_before(self):
        for env in self.MALFORMED_STARTS:
            with self.subTest(env=env):
                Path(self.env["ORCA_LEDGER"]).unlink(missing_ok=True)
                with patch.dict(self.env, env):
                    result = self.launch()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual([row["dispatch_event"] for row in self.records("ORCA_LEDGER")], ["dispatch"])

    def test_delegated_omp_run_confirms_no_model_when_a_launch_field_is_not_an_object(self):
        for value in ([], False, "", 0):
            for launch in (value, {"effective": value}):
                with self.subTest(launch=launch):
                    decision, before = self.delegated_repair(SOL, "fields"), len(self.starts())
                    with patch.dict(self.env, FAKE_START_LAUNCH=json.dumps(launch)):
                        result = self.launch("--decision", decision)
                    self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                    self.assertIn("did not confirm the selected launch model for ctx_plan", result.stderr)
                    [row] = self.records("ORCA_LEDGER")
                    self.assertEqual((row["dispatch_event"], row["dispatch"], row["model_launched"]),
                                     ("dispatch", "ctx_plan", None))
                    self.assert_delegated_repair_spent(decision, before + 1)

    def test_delegated_omp_run_accepts_a_missing_or_null_launch_field(self):
        for env in ({}, *({"FAKE_START_LAUNCH": text} for text in ("null", "{}", '{"effective": null}'))):
            with self.subTest(env=env):
                decision = self.delegated_repair(SOL, "omitted")
                with patch.dict(self.env, env):
                    result = self.launch("--decision", decision)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                [row] = self.records("ORCA_LEDGER")
                self.assertEqual((row["dispatch"], row["model_launched"]), ("ctx_plan", SOL))

    def test_delegated_run_records_a_refusal_when_the_start_receipt_is_not_text(self):
        for selector in (SONNET, SOL):
            with self.subTest(selector=selector):
                decision, before = self.delegated_repair(selector, "garbled"), len(self.starts())
                self.env["FAKE_START_GARBLED"] = "1"
                result = self.launch("--decision", decision)
                del self.env["FAKE_START_GARBLED"]
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                self.assertIn("inspect Orca before retrying", result.stderr)
                [row] = self.records("ORCA_LEDGER")
                self.assertEqual((row["dispatch_event"], row["dispatch"], row["outcome"]), ("dispatch_refused", None, "failed"))
                self.assert_delegated_repair_spent(decision, before + 1)

    def test_delegated_run_prints_a_receipt_it_cannot_read(self):
        for selector, dispatch_id in ((SONNET, "ctx_old"), (SOL, "ctx_plan")):
            with self.subTest(selector=selector):
                decision, before = self.delegated_repair(selector, "unclear"), len(self.starts())
                self.env["FAKE_START_STATE"] = "unknown_state"
                result = self.launch("--decision", decision)
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                self.assertEqual(result.stdout.count(f'"dispatchId": "{dispatch_id}"'), 1, result.stdout)
                [row] = self.records("ORCA_LEDGER")
                self.assertEqual((row["dispatch_event"], row["dispatch"], row["outcome"]), ("dispatch_refused", None, "failed"))
                self.assert_delegated_repair_spent(decision, before + 1)

    def test_delegated_claude_keeps_receipt_and_round_when_the_hook_mark_fails(self):
        decision = self.delegated_repair(SONNET, "hooks")
        self.env["FIXTURE_HOOK_MARK_FAULT"] = "1"
        result = self.launch("--decision", decision)
        del self.env["FIXTURE_HOOK_MARK_FAULT"]
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.starts(), self.decision_file(decision).with_suffix(".used").exists(),
                          self.repair_claim().exists()), ([], False, False))
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_delegated_repair_spent(decision, 1)
        self.assertIn("hook_flags_start", self.records("ORCA_LEDGER")[-1])

    def test_delegate_records_a_refusal_for_an_unaccepted_start(self):
        for selector in (SONNET, SOL):
            with self.subTest(selector=selector):
                self.delegated_start(selector, "timeout")
                self.env["FAKE_START_TIMEOUT"] = "1"
                result = self.launch("--decision", self.delegated_receipt())
                self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
                [row] = self.records("ORCA_LEDGER")
                self.assertEqual((row["dispatch_event"], row["dispatch"], row["outcome"], row["approver"]),
                                 ("dispatch_refused", None, "failed", "delegate"))

    def delegated_start(self, selector, case, **task):
        """A fresh delegated Claude or Sol run with its own events, an empty ledger and no claimed round."""
        Path(self.env["ORCA_LEDGER"]).unlink(missing_ok=True)
        self.env.pop("FAKE_START_STATE", None)
        for state in ("route-decisions", "repair-rounds"):
            shutil.rmtree(self.root / ".conductor" / state, ignore_errors=True)
        if selector == SOL:
            self.plan_task()
            self.gpt_usage(codex=.9)
        self.delegation(id=f"T-{case}", tier="M" if selector == SOL else "S", **task)
        self.assertEqual(self.delegated_selector, selector)

    def test_delegate_omp_repair_start_timeout_keeps_receipt_and_round(self):
        decision = self.delegated_omp_repair()
        self.env["FAKE_START_TIMEOUT"] = "1"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertTrue(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(json.loads(self.repair_claim().read_bytes()), {"task": "T-delegated"})
        del self.env["FAKE_START_TIMEOUT"]
        refused = self.launch("--decision", decision)
        self.assertEqual(refused.returncode, 9, refused.stdout + refused.stderr)
        self.assertIn("already used", refused.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_delegate_omp_repair_concurrent_starts_deliver_one_brief(self):
        decision = self.delegated_omp_repair()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch("--decision", decision), range(2)))
        # A concurrent loser can encounter either the reservation or the spent receipt.
        self.assertIn(sorted(r.returncode for r in results), ([0, 7], [0, 9]), [r.stderr for r in results])
        self.assertEqual(len(self.starts()), 1)
        self.assertTrue(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(json.loads(self.repair_claim().read_bytes()), {"task": "T-delegated"})

    def test_delegate_omp_requires_local_worktree(self):
        self.plan_task()
        self.gpt_usage(codex=.9)
        self.delegation(tier="M")
        worktree = "id:" + self.env["FAKE_NEW_WORKTREE"]
        self.approval["data"]["text"] = self.delegated_text(worktree=worktree)
        recorded = self.delegated_record("--worktree", worktree)
        self.assertEqual(recorded.returncode, 0, recorded.stdout + recorded.stderr)
        decision = json.loads(recorded.stdout)["id"]
        self.env["FAKE_WORKTREE_HOST"] = "remote"
        result = self.launch("--worktree", worktree, "--decision", decision)
        self.assertEqual(result.returncode, 10, result.stdout + result.stderr)
        self.assertIn("delegated OMP run requires a local worktree", result.stderr)
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(self.starts(), [])

    def test_delegate_omp_pins_model_and_disables_in_run_fallback(self):
        self.plan_task()
        self.gpt_usage(codex=.9)
        self.delegation(tier="M")
        self.assertEqual(self.delegated_selector, SOL)
        decision = self.delegated_receipt()
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [create] = [c["args"] for c in self.records("CALLS") if c["args"][:2] == ["terminal", "create"]]
        argv = shlex.split(create[create.index("--command") + 1])
        self.assertEqual(argv[argv.index("--model") + 1], SOL.partition(":")[0])
        overlay = Path(argv[argv.index("--config") + 1])
        self.assertEqual(overlay.parent.name, "scratch")
        settings = json.loads(overlay.read_bytes())
        for key in ("modelFallback", "usageAwareFallback", "rateLimitWalksChain"):
            self.assertIs(settings["retry"][key], False)
        self.assertEqual(self.records("ORCA_LEDGER")[-1]["model_launched"], SOL)

    def test_delegate_refuses_unclear_or_ineligible_events(self):
        for case, reason in (("float time", "unclear Orca item event"), ("time reversal", "unclear Orca item event"),
                             ("wrong cursor", "unclear Orca item event page"), ("malformed ask", "unclear Orca ask"),
                             ("empty question", "unclear Orca ask"), ("non-bot question", "another bot"),
                             ("non-comment approval", "comment by the delegate bot")):
            with self.subTest(case=case):
                self.delegation()
                if case == "float time":
                    self.question["at"] = float(self.question["at"])
                elif case in ("time reversal", "wrong cursor"):
                    at = self.question["at"] + (-1 if case == "time reversal" else 1)
                    self.events["12"].append(dict(self.question, id="e14423", at=at, kind="status"))
                    if case == "wrong cursor":
                        self.env["FAKE_DELEGATION_PAGE"] = "wrong-cursor"
                elif case == "malformed ask":
                    self.question["data"]["ask"] = {"questions": "Run?"}  # No space: only the list check refuses it.
                elif case == "empty question":
                    self.question["data"]["ask"]["questions"] = [" "]
                elif case == "non-bot question":
                    self.question["actor"]["kind"] = "owner"
                else:
                    self.approval["kind"] = "status"
                self.assert_delegated_refused(reason, "--dry-run")
                self.env.pop("FAKE_DELEGATION_PAGE", None)

    GOOD_QUESTIONS = ("Run?", {"prompt": "Run?"},
                      {"prompt": "Run?", "options": [{"label": "Yes"}, {"label": "No"}], "recommended": 0},
                      *(unicodedata.normalize(form, "Ch\u1ea1y \u0111\u01b0\u1ee3c kh\u00f4ng?") for form in ("NFC", "NFD")),
                      "\u0e40\u0e23\u0e34\u0e48\u0e21\u0e44\u0e14\u0e49\u0e44\u0e2b\u0e21?", "\u2705 Run\ufe0f?", "2?")
    BAD_QUESTIONS = ({"prompt": "  "}, {"prompt": None}, {"prompt": 5}, {"prompt": ["Run?"]}, {"irrelevant": True}, {},
                     {"question": "Run?"}, "", " ", "\u200b", {"prompt": "\u200b\ufeff"}, None, 5, True, ["Run?"],
                     # No letter or number: joiner, variation selector, blank Braille, punctuation, then the Hangul fillers.
                     "\u034f", {"prompt": "\ufe0f"}, "\u2800", "?!", "\u115f", "\u1160", {"prompt": "\u3164"}, "\uffa0")

    def test_delegate_accepts_every_readable_question_shape(self):
        for question in self.GOOD_QUESTIONS:
            with self.subTest(question=question):
                self.delegated_start(SONNET, "shape")
                self.question["data"]["ask"]["questions"] = [question]
                decision = self.delegated_receipt()
                result = self.launch("--decision", decision, "--dry-run")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_delegate_refuses_an_unreadable_question_at_record(self):
        self.delegation()
        for bad in self.BAD_QUESTIONS:
            for questions in ([bad], [{"prompt": "Run?"}, bad], [bad, "Run?"]):
                with self.subTest(questions=questions):
                    self.question["data"]["ask"]["questions"] = questions
                    self.assert_delegated_refused("unclear Orca ask", "--dry-run")

    def test_delegate_refuses_an_unreadable_question_between_record_and_start(self):
        self.delegation()
        decision = self.delegated_receipt()
        for bad in self.BAD_QUESTIONS:
            for questions in ([bad], [{"prompt": "Run?"}, bad]):
                with self.subTest(questions=questions):
                    self.question["data"]["ask"]["questions"] = questions
                    self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
                    result = self.launch("--decision", decision)
                    self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
                    self.assertIn("unclear Orca ask", result.stderr)
                    self.assertEqual((self.starts(), self.decision_file(decision).with_suffix(".used").exists()), ([], False))

    def test_delegate_refuses_an_ask_outside_a_comment(self):
        self.delegation()
        self.events["12"].append(dict(self.question, id="e14423", at=self.question["at"] + 1, kind="edited"))
        self.assert_delegated_refused("unclear Orca ask")

    def test_delegate_refuses_an_unknown_actor_after_the_question(self):
        self.delegation()
        for kind in ("user", "Owner"):
            with self.subTest(kind=kind):
                self.events["12"][1:] = [dict(self.delegated_owner_event(), actor={"kind": kind})]
                self.assert_delegated_refused("unclear actor")
        self.events["12"][1:] = [dict(self.delegated_owner_event(kind), id=f"e{number}", actor={"kind": actor})
                                 for number, actor, kind in ((14422, "orca", "wait_ended"), (14423, "bot", "commented"))]
        self.delegated_receipt()                                                # the actors Orca writes today still pass

    def test_delegate_refuses_events_listed_against_their_ids(self):
        self.delegation()
        self.events["12"].insert(0, dict(self.delegated_owner_event(), at=self.question["at"]))
        self.assert_delegated_refused("unclear Orca item event")

    def test_delegate_refuses_if_newer_ask_exists(self):
        self.delegation()
        self.events["12"].append(dict(self.question, id="e14422", at=self.question["at"] + 1))
        self.assert_delegated_refused("newest ask")

    def test_delegate_refuses_its_own_question(self):
        self.delegation()
        self.question["actor"]["botId"] = self.DELEGATE
        self.assert_delegated_refused("another bot")

    def test_delegate_refuses_question_from_another_item(self):
        self.delegation()
        self.events["12"] = []
        self.events["487"].insert(1, self.question)
        self.assert_delegated_refused("newest ask")

    def test_delegate_refuses_question_without_questions(self):
        self.delegation()
        self.question["data"]["ask"]["questions"] = []
        self.assert_delegated_refused("newest ask")

    def test_delegate_refuses_approval_from_another_bot(self):
        self.delegation()
        self.approval["actor"]["botId"] = self.ASK_BOT
        self.assert_delegated_refused("delegate bot")

    def test_delegate_refuses_approval_on_dispatched_item_instead_of_grant_item(self):
        self.delegation()
        self.events["12"].append(self.events["487"].pop())
        self.assert_delegated_refused("delegate bot")

    def test_delegate_refuses_approval_with_changed_binding_field(self):
        self.delegation()
        for key, value in (("profile", "other"), ("item", 13), ("repo", "id:other"),
                           ("worktree", "new-top-level"), ("task", "other"), ("role", "verify"),
                           ("selector", SOL), ("task_sha256", "0" * 64), ("spec_sha256", "0" * 64),
                           ("question", "e14499")):
            with self.subTest(key=key):
                self.approval["data"]["text"] = self.delegated_text(**{key: value})
                result = self.assert_delegated_refused("approve-delegated")
                self.assertIn(self.delegated_text(), result.stderr)

    def test_delegate_refuses_any_other_owner_flag_alone_or_with_high_risk(self):
        for flag in ("new_permission", "prod", "waive_review"):
            for risk in (False, True):
                with self.subTest(flag=flag, high_risk=risk):
                    Path(self.env["ROUTE_LOG"]).unlink(missing_ok=True)
                    self.delegation(id=f"{flag}-{risk}", high_risk=risk, tags=[flag])
                    self.assert_delegated_refused("high_risk", "--dry-run")

    def test_delegate_refuses_each_current_restricted_tag(self):
        for tag in ("data_migration", "data_deletion", "deploy", "publishing", "credentials", "payments"):
            with self.subTest(tag=tag):
                self.delegation(id=tag, high_risk=False, tags=[tag])
                self.assert_delegated_refused(f"reserved for the owner: {tag}", "--dry-run")

    def test_delegate_refuses_restricted_tag_from_an_earlier_task_or_lineage(self):
        for old, new in (
            (dict(id="same-task", lineage="old-lineage"), dict(id="same-task", lineage="new-lineage")),
            (dict(id="before-rename", lineage="same-lineage"), dict(id="after-rename", lineage="same-lineage")),
        ):
            with self.subTest(old=old, new=new):
                self.delegation(**old, tags=["payments"])
                self.delegation(**new)
                self.assert_delegated_refused("reserved for the owner: payments", "--dry-run")

    def test_delegate_load_refuses_restricted_history_recorded_after_the_receipt(self):
        self.delegation(lineage="shared")
        decision = self.delegated_receipt()
        original = self.task.read_bytes()
        self.delegation(id="other-part", lineage="shared", tags=["credentials"])
        self.task.write_bytes(original)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("reserved for the owner: credentials", result.stderr)
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(self.starts(), [])

    def test_delegate_refuses_unreadable_audited_tags(self):
        self.delegation()
        decision = self.delegated_receipt()
        row = self.records("ROUTE_LOG")[-1]
        with Path(self.env["ROUTE_LOG"]).open("a") as handle:
            print(json.dumps(dict(row, task=dict(row["task"], tags=1))), file=handle)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("could not verify audited risk tags", result.stderr)
        self.assertEqual(self.starts(), [])
        self.question["id"], self.approval["id"] = "e14427", "e14428"
        self.approval["data"]["text"] = self.delegated_text()
        self.assert_delegated_refused("could not verify audited risk tags", "--dry-run")

    def test_delegate_accepts_auth_authz_and_security_tags(self):
        for tag in ("auth", "authz", "security"):
            with self.subTest(tag=tag):
                self.delegation(id=tag, high_risk=False, tags=[tag])
                result = self.delegated_record("--dry-run")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def delegated_independent_route(self, role, *, table_enforces=True, **task):
        # Exercise an ordinary GPT review, not the native Astra owner-review lane.
        review = dict(RULES["roles"]["review"], options={"gpt-6.2-sol": "GPT reviewer"})
        roles = dict(RULES["roles"], review=review)
        independent = [r for r in RULES["independent_roles"] if table_enforces or r != role]
        self.env["ROUTING_RULES"] = str(self.root / "independent-rules.json")
        self.write_json(self.env["ROUTING_RULES"], dict(RULES, roles=roles, independent_roles=independent))
        self.delegation(role=role, **task)
        self.assertEqual(self.delegated_selector, SOL)

    def test_delegate_refuses_same_family_writer_for_review_and_verify(self):
        for role in ("review", "verify"):
            with self.subTest(role=role):
                self.delegated_independent_route(role, table_enforces=False, writer_model=ASTRA63)
                self.assert_delegated_refused("known writer of another model family", "--dry-run")

    def test_delegate_refuses_unknown_writer_for_review_and_verify(self):
        for role in ("review", "verify"):
            for writer in ({}, {"writer_model": "claude-unknown-model"}):
                with self.subTest(role=role, writer=writer):
                    self.delegated_independent_route(role, table_enforces=False, **writer)
                    self.assert_delegated_refused("known writer of another model family", "--dry-run")

    def test_delegate_accepts_claude_writer_with_ordinary_gpt_review(self):
        self.plan_task()
        self.gpt_usage(codex=.9)
        self.delegated_independent_route("review", writer_model=FABLE)
        decision = self.delegated_receipt()
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["approver"], row["role"], row["model_launched"]), ("delegate", "review", SOL))

    def test_delegate_accepts_judged_risk_with_standing_approval_notes(self):
        self.env["FAKE_HIGH_RISK"] = "0.9"
        self.env["FAKE_CONFIDENCE"] = "0.5"
        self.delegation(high_risk=False)
        self.assertIn("low_confidence", self.records("ROUTE_LOG")[-1]["escalation_reasons"])
        self.delegated_receipt()

    def test_delegate_refuses_an_unknown_escalation_reason(self):
        self.delegation()
        log = Path(self.env["ROUTE_LOG"])
        row = self.records("ROUTE_LOG")[-1]
        log.write_text(json.dumps(dict(row, escalation_reasons=["high_risk", "unknown_reason"])) + "\n")
        self.assert_delegated_refused("high_risk")

    def test_delegate_refuses_prod_inherited_after_record(self):
        self.delegation()
        decision = self.delegated_receipt()
        log = Path(self.env["ROUTE_LOG"])
        row = self.records("ROUTE_LOG")[-1]
        with log.open("a") as handle:
            print(json.dumps(dict(row, task=dict(row["task"], id="sibling"), risk_flags=["prod"],
                                  escalation_reasons=["prod"])), file=handle)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("high_risk", result.stderr)
        self.assertEqual(self.starts(), [])

    def test_delegate_refuses_exact_task_on_ordinary_selector(self):
        self.delegation()
        scope = self.exact_fixture(level="high", selector=SOL, tier="M", high_risk=True)
        self.events["297"] = self.events.pop("12")
        self.approval["data"]["text"] = self.delegated_text(profile="pixelforge", item=297, repo=EXACT_REPO,
                                                           worktree="id:" + self.env["FAKE_NEW_WORKTREE"], selector=SOL)
        self.assert_delegated_refused("exact override requires the owner", *scope, "--dry-run", selector=SOL)

    def test_delegate_refuses_missing_task_id(self):
        self.delegation(id=None)
        self.assert_delegated_refused("requires a task ID", "--dry-run")

    def test_delegate_refuses_escalation_to_non_owner(self):
        self.delegation()
        row = self.records("ROUTE_LOG")[-1]
        with Path(self.env["ROUTE_LOG"]).open("a") as handle:
            print(json.dumps(dict(row, escalate_to="bot")), file=handle)
        self.assert_delegated_refused("only an escalated route", "--dry-run")

    def test_delegate_refuses_exit_zero_override(self):
        self.delegation(audit_exit=0, high_risk=False)
        self.assert_delegated_refused("escalated")

    def test_delegate_refuses_round_above_limit(self):
        self.delegation(send_backs=4)
        self.assert_delegated_refused("repair")

    def test_delegate_refuses_selector_other_than_audited_selector(self):
        self.delegation()
        self.approval["data"]["text"] = self.delegated_text(selector=SOL)
        self.assert_delegated_refused("audited selector", selector=SOL)

    def test_delegate_refuses_receipt_when_audited_selector_changes(self):
        self.delegation()
        decision = self.delegated_receipt()
        log = Path(self.env["ROUTE_LOG"])
        row = self.records("ROUTE_LOG")[-1]
        with log.open("a") as handle:
            print(json.dumps(dict(row, selector=SOL)), file=handle)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("audited selector", result.stderr)
        self.assertEqual(self.starts(), [])

    def test_delegate_refuses_owner_review_lane(self):
        self.delegation(role="review", writer_model=FABLE)
        self.assertEqual(self.delegated_selector, ASTRA63)
        self.assert_delegated_refused("owner review")

    def test_delegate_refuses_astra_owner_implement_lane(self):
        self.delegation(native_pool_available=True)
        self.approval["data"]["text"] = self.delegated_text(selector=ASTRA63)
        self.assert_delegated_refused("exact override requires the owner", selector=ASTRA63)

    def test_delegate_refuses_standing_repair_comment_as_grant(self):
        self.standing_repair(number=1)
        self.delegation(send_backs=1, lineage="T-original")
        self.set_delegation(dict(self.grant, item=12, event=self.repair_approval["event"],
                                 text_sha256=self.repair_approval["text_sha256"]))
        self.assert_delegated_refused("standing_repair_approval")

    def test_delegate_refuses_exact_lane(self):
        self.delegation()
        self.assert_delegated_refused("exact", selector=EXACT)

    def test_delegate_refuses_unlisted_role(self):
        self.delegation(role="security", writer_model=SOL)
        self.assert_delegated_refused("role")

    def test_delegate_refuses_missing_or_malformed_grant(self):
        self.delegation()
        for value in (None, {}, dict(self.grant, wait_minutes=14), dict(self.grant, wait_minutes=True),
                      dict(self.grant, wait_minutes=15.0), dict(self.grant, bot_id="not-a-uuid"),
                      dict(self.grant, item=True), dict(self.grant, event="event_1"),
                      dict(self.grant, text_sha256="f" * 63), dict(self.grant, extra=1)):
            with self.subTest(value=value):
                self.set_delegation(value)
                self.assert_delegated_refused("delegated_approval")

    def test_delegate_refuses_bot_grant(self):
        self.delegation()
        self.events["487"][0]["actor"] = {"kind": "bot", "botId": self.ASK_BOT}
        self.assert_delegated_refused("grant is not an owner comment")

    def test_delegate_refuses_live_grant_with_changed_text(self):
        self.delegation()
        self.events["487"][0]["data"]["text"] += "Changed."
        self.assert_delegated_refused("grant text")

    def test_delegate_refuses_revoked_grant_on_load(self):
        self.delegation()
        decision = self.delegated_receipt()
        self.set_delegation(None)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("delegated_approval", result.stderr)
        self.assertEqual(self.starts(), [])

    def test_delegate_refuses_when_orca_fails(self):
        self.delegation()
        self.env["FAKE_ITEM_EVENT"] = "cli-error"
        self.assert_delegated_refused("Orca")

    def test_delegate_reads_owner_answer_on_later_orca_page(self):
        self.delegation()
        self.env["FAKE_DELEGATION_PAGE"] = "valid"
        self.events["12"].append(self.delegated_owner_event())
        self.assert_delegated_refused("owner acted")

    def test_delegate_refuses_incomplete_orca_page(self):
        self.delegation()
        self.env["FAKE_DELEGATION_PAGE"] = "empty"
        self.events["12"].append(self.delegated_owner_event())
        self.assert_delegated_refused("unclear")

    def test_delegate_refuses_ambiguous_item_history(self):
        self.delegation()
        self.events["12"].append(dict(self.question))
        self.assert_delegated_refused("unclear")

    def test_delegate_refuses_ttl_above_two_hours(self):
        self.delegation()
        self.assert_delegated_refused("2 hours", "--ttl", "7201s")
        for ttl in ("7200s", "120m", "1s"):
            with self.subTest(ttl=ttl):
                result = self.delegated_record("--ttl", ttl, "--dry-run")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_delegate_refuses_reuse_of_question_with_new_approval(self):
        self.delegation()
        self.delegated_receipt()
        self.approval = dict(self.approval, id="e14424")
        self.events["487"].append(self.approval)
        self.assert_delegated_refused("already claimed")

    def test_delegate_refuses_reuse_of_approval_with_new_question(self):
        self.delegation()
        self.delegated_receipt()
        self.question = dict(self.question, id="e14423")
        self.events["12"].append(self.question)
        self.approval["data"]["text"] = self.delegated_text()
        self.assert_delegated_refused("already claimed")

    def test_delegate_only_one_of_two_starts_uses_the_receipt(self):
        self.delegation()
        decision = self.delegated_receipt()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch("--decision", decision), range(2)))
        self.assertEqual(sorted(result.returncode for result in results), [0, 9], [r.stderr for r in results])
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(len(self.records("ORCA_LEDGER")), 1)

    def test_delegate_waits_instead_of_switching_to_devin(self):
        self.plan_task()
        self.delegation()
        decision = self.delegated_receipt()
        self.env["FIXTURE_QUOTA_TARGET"] = "devin/claude-sonnet-5-6:high"
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("no alternate", result.stderr)
        self.assertEqual(self.starts(), [])
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())

    def test_delegate_handoff_cannot_switch_to_devin(self):
        self.delegation()
        decision = self.delegated_receipt()
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.env["FIXTURE_QUOTA_TARGET"] = "devin/claude-sonnet-5-6:high"
        result = self.retry("--rate-limited")
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertIn("no alternate", result.stderr)
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(Path(self.env["STOPPED"]).exists())

    def test_delegate_dry_run_shows_evidence_without_claiming_or_starting(self):
        self.delegation()
        result = self.delegated_record("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(result.stdout)
        self.assertEqual(record["approver"], "delegate")
        self.assertEqual(record["delegated_approval"], self.grant)
        self.assertEqual(record["question_ref"], self.question["id"])
        self.assertEqual(record["approval_ref"], self.approval["id"])
        self.assertFalse(self.decision_file("unused").parent.exists())
        decision = self.delegated_receipt()
        preview = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        for token in ("delegate", self.grant["event"], self.question["id"], self.approval["id"]):
            self.assertIn(token, preview.stderr)
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def approval_pair(self):
        self.standing_run()
        standing = self.approval
        self.delegation()
        self.events["12"].insert(0, {"id": standing["event"], "at": 9000, "kind": "commented",
                                     "actor": {"kind": "owner"}, "data": {"text": self.env["FAKE_OWNER_TEXT"]}})
        self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
        return standing

    def test_approval_pair_uses_standing_by_default_and_delegate_only_on_request(self):
        standing = self.approval_pair()
        decision = self.delegated_receipt()
        used = self.decision_file(decision).with_suffix(".used")
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        attempt, launch = self.records("ORCA_LEDGER")
        self.assertEqual((attempt["dispatch_event"], launch["dispatch_event"]), ("dispatch_attempt", "dispatch"))
        for row in (attempt, launch):
            self.assertEqual(row["standing_run_approval"]["event"], standing["event"])
            self.assertNotIn("decision_id", row)
            self.assertNotIn("delegated_approval", row)
        self.assertFalse(used.exists())
        replay = self.delegated_record()
        self.assertEqual(replay.returncode, 2, replay.stdout + replay.stderr)
        self.assertIn("already claimed", replay.stderr)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual((row["approver"], row["decision_id"]), ("delegate", decision))
        self.assertNotIn("standing_run_approval", row)
        self.assertTrue(used.exists())
        reentry = self.launch("--decision", decision)
        self.assertEqual(reentry.returncode, 9, reentry.stdout + reentry.stderr)
        self.assertIn("already used", reentry.stderr)
        self.assertEqual(len(self.starts()), 2)

    def test_approval_pair_standing_role_mismatch_only_allows_delegate(self):
        standing = self.approval_pair()
        self.set_standing_run(dict(standing, roles=["plan"]))
        self.assert_standing_refused(4)
        result = self.launch("--decision", self.delegated_receipt())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["approver"], "delegate")

    def test_approval_pair_expired_standing_approval_does_not_block_a_valid_delegate(self):
        standing = self.approval_pair()
        self.set_standing_run(dict(standing, until="2020-01-01T00:00:00+07:00"))
        self.assert_standing_refused(4, "--dry-run")
        result = self.launch("--decision", self.delegated_receipt())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual(row["approver"], "delegate")
        self.assertNotIn("standing_run_approval", row)

    def test_approval_pair_short_wait_does_not_fall_back_to_standing_on_explicit_decision(self):
        standing = self.approval_pair()
        decision = self.delegated_receipt()
        self.approval["at"] -= 1000
        self.assert_delegated_refused("wait")
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("wait", result.stderr)
        self.assertEqual(self.starts(), [])
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row = self.records("ORCA_LEDGER")[-1]
        self.assertEqual(row["standing_run_approval"]["event"], standing["event"])

    def test_approval_pair_owner_only_merge_reason_blocks_both(self):
        self.approval_pair()
        self.env["FIXTURE_OTHER_OWNER_REASON"] = "merge"
        result = self.assert_standing_refused(4)
        self.assertIn("merge", json.loads(result.stdout)["escalation_reasons"])
        # The fixture injected the owner reason into stdout; feed the same audited reason to record.
        log = Path(self.env["ROUTE_LOG"])
        row = self.records("ROUTE_LOG")[-1]
        with log.open("a") as handle:
            print(json.dumps(dict(row, escalation_reasons=["high_risk", "merge"])), file=handle)
        self.assert_delegated_refused("high_risk")
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_approval_pair_does_not_reuse_the_standing_comment_after_expiry_or_removal(self):
        standing = self.approval_pair()
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.set_delegation(dict(self.grant, item=standing["item"], event=standing["event"],
                                 text_sha256=standing["text_sha256"]))
        self.events["12"].append(self.approval)
        for current, reason in ((dict(standing, until="2020-01-01T00:00:00+07:00"), "standing_run_approval"),
                                (None, "reserved for standing runs")):
            with self.subTest(standing=current):
                self.set_standing_run(current)
                result = self.delegated_record()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_approval_pair_does_not_adopt_the_delegate_question_as_standing_approval(self):
        standing = self.approval_pair()
        decision = self.delegated_receipt()
        self.set_standing_run(dict(standing, event=self.question["id"],
                                   text_sha256=sha256(self.question["data"]["text"].encode()).hexdigest()))
        self.assert_standing_refused(4)
        result = self.assert_standing_refused(9, "--decision", decision)
        self.assertIn("standing_run_approval", result.stderr)
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())

    def test_delegate_record_refuses_standing_run_question_or_approval(self):
        standing = self.approval_pair()
        for item, event in ((12, self.question), (487, self.approval)):
            with self.subTest(item=item):
                self.set_standing_run(dict(standing, item=item, event=event["id"]))
                self.assert_delegated_refused("standing_run_approval", "--dry-run")

    def test_delegate_load_refuses_approval_reserved_for_standing_run(self):
        standing = self.approval_pair()
        decision = self.delegated_receipt()
        self.set_standing_run(dict(standing, item=487, event=self.approval["id"]))
        result = self.launch("--decision", decision, "--dry-run")
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("standing_run_approval", result.stderr)

    def test_delegate_question_ref_is_not_an_owner_option(self):
        self.delegation()
        self.events["12"].append(self.delegated_owner_event())
        self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
        result = self.record_decision("--owner-ref", self.events["12"][-1]["id"], "--question-ref", self.question["id"])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--question-ref requires --approver delegate", result.stderr)

    def test_delegate_grant_cannot_back_an_owner_receipt_at_record_or_load(self):
        self.delegation()
        self.events["12"].insert(0, self.events["487"].pop(0))
        self.env["FAKE_DELEGATION_EVENTS"] = json.dumps(self.events)
        grant = dict(self.grant, item=12)
        self.set_delegation(grant)
        result = self.record_decision("--owner-ref", grant["event"])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("delegated_approval", result.stderr)

        self.set_delegation(None)
        decision = self.approved("--owner-ref", grant["event"])
        self.set_delegation(grant)
        result = self.launch("--decision", decision)
        self.assertEqual(result.returncode, 9, result.stdout + result.stderr)
        self.assertIn("delegated_approval", result.stderr)
        self.assertFalse(self.decision_file(decision).with_suffix(".used").exists())
        self.assertEqual(self.starts(), [])

    def test_delegate_comment_does_not_count_as_owner(self):
        self.delegation()
        self.events["12"].append(self.events["487"].pop())
        self.assert_delegated_refused("not an owner comment", approver="owner")

    def approved(self, *extra, **kwargs):
        result = self.record_decision("--owner-ref", "event_42", *extra, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["id"]

    def decision_file(self, decision):
        return self.root / ".conductor" / "route-decisions" / f"{decision}.json"

    def previously_issued(self, selector, *extra, accepted):
        """A receipt for a selector that `record` now refuses, as an earlier build issued it."""
        decision = self.approved(*extra, selector=accepted)
        path = self.decision_file(decision)
        self.write_json(path, dict(json.loads(path.read_bytes()), selector=selector))
        path.with_suffix(".sha256").write_text(sha256(path.read_bytes()).hexdigest())
        return decision

    def exact_fixture(self, *, profile="pixelforge", repo=EXACT_REPO, item=297, worktree="formula-creatures",
                      task=EXACT_TASK, role="implement", level="xhigh", selector=EXACT, **task_overrides):
        self.write_json(self.profile.with_name(f"{profile}.json"), dict(
            json.loads(self.profile.read_text()), company=profile, repos=[{"orca_repo": repo}]))
        self.write_json(self.task, dict(id=task, role=role, level=level, **task_overrides))
        path = self.root / worktree
        path.mkdir(exist_ok=True)
        self.env["FAKE_NEW_WORKTREE"] = repo.removeprefix("id:") + "::" + str(path)
        omp = self.script("exact omp", '''
import json, os, sys
from pathlib import Path
if sys.argv[1] == "usage":
    assert sys.argv[2:] in (["--json"], ["--json", "--provider", "openai-codex", "--no-extensions"])
    assert "USAGE" in os.environ or sys.argv[3:] == ["--provider", "openai-codex", "--no-extensions"]
    print((Path(os.environ["HOME"]) / "usage.json").read_text())
elif sys.argv[1] == "config":
    settings = json.loads(Path(sys.argv[-1]).read_bytes()) if "--config" in sys.argv else {}
    values = {}
    for key, setting in settings.items():
        if isinstance(setting, dict):
            values.update({f"{key}.{name}": {"value": value} for name, value in setting.items()})
        else:
            values[key] = {"value": setting}
    if settings and (Path(os.environ["HOME"]) / "wrong-effort-config").exists():
        values["externalThinking"]["value"] = True
    print(json.dumps(values))
else:
    sys.exit(2)
''')
        self.env.update(OMP=str(omp), FIXTURE_EXACT_OMP_SHA=sha256(omp.read_bytes()).hexdigest())
        self.exact_agent = self.root / ".omp/profiles/pixelforge-exact-298/agent"
        self.exact_agent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.exact_agent / "agent.db")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS auth_credentials (provider TEXT PRIMARY KEY, credential_type TEXT)")
            db.execute("INSERT OR IGNORE INTO auth_credentials VALUES ('openai-codex', 'oauth')")
            db.commit()
        stable = "id:" + self.env["FAKE_NEW_WORKTREE"]
        scope = ["--profile", profile, "--item", str(item), "--repo", repo, "--worktree", stable,
                 "--spec-file", str(self.spec)]
        audit = subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "model-route",
                                "--task", str(self.task), "--profile", profile, "--item", str(item)],
                               capture_output=True, text=True, env=self.env)
        self.assertIn(audit.returncode, (0, 2, 4), audit.stderr)
        binding = dict(profile=profile, item=item, repo=repo, worktree=stable, selector=selector, task=task,
                       role=role, task_sha256=sha256(self.task.read_bytes()).hexdigest(),
                       spec_sha256=sha256(self.spec.read_bytes()).hexdigest())
        self.env["FAKE_OWNER_TEXT"] = "approve-exact-dispatch " + json.dumps(binding, sort_keys=True, separators=(",", ":"))
        return scope

    def exact_record(self, scope, *extra, selector=EXACT, event="event_42"):
        return subprocess.run([sys.executable, "-I", "-B", str(ROUTE_CLI), str(self.root), "route-decision", "record",
                               "--task", str(self.task), "--selector", selector, "--approver", "owner",
                               "--reason", "Fixture approval for one exact launch", "--owner-ref", event, *scope, *extra],
                              capture_output=True, text=True, env=self.env)

    def exact_receipt(self, scope):
        record = self.exact_record(scope)
        self.assertEqual(record.returncode, 0, record.stderr)
        return json.loads(record.stdout)["id"]

    def exact_quota(self, weekly=0.8, short=0.9, *, scoped=True, fetched=NOW):
        raw = usage(codex=(("hoainho.work@example.test", 0.8, 3 * DAY),))
        codex = raw["reports"][0]
        codex["fetchedAt"] = int(fetched * 1000)
        if scoped:
            codex["limits"].extend(
                {"scope": {"selector": EXACT, "windowId": window},
                 "window": {"id": window, "resetsAt": int((NOW + seconds) * 1000)},
                 "amount": {"remainingFraction": left}}
                for window, seconds, left in (("7d", 3 * DAY, weekly), ("5h", HOUR, short)))
        self.write_json(self.env["USAGE"], raw)

    def exact_launch(self, scope, receipt, *extra, dry_run=True):
        return self.run_bin("--task-json", str(self.task), *scope, "--decision", receipt, "--selector", EXACT,
                            *(("--dry-run",) if dry_run else ()), *extra)

    def assert_exact_no_start(self, receipt=None):
        calls = {tuple(call["args"][:2]) for call in self.records("CALLS")}
        self.assertTrue({("terminal", "create"), ("orchestration", "worker-start")}.isdisjoint(calls), calls)
        self.assertFalse(Path(self.env["ORCA_LEDGER"]).exists())
        self.assertFalse(Path(self.env["QUOTA_STATE"]).exists())
        if receipt:
            self.assertFalse(self.decision_file(receipt).with_suffix(".used").exists())

    def test_exact_override_previews_pinned_argv_and_adopts_only_owned_terminal(self):
        scope = self.exact_fixture()
        no_receipt = self.run_bin("--task-json", str(self.task), *scope, "--dry-run")
        self.assertEqual(no_receipt.returncode, 9, no_receipt.stderr)
        self.assertIn("exact owner receipt", no_receipt.stderr)
        receipt = self.exact_receipt(scope)
        self.exact_quota()
        preview = self.exact_launch(scope, receipt)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        create, adopt = [shlex.split(line) for line in preview.stdout.splitlines() if not line.startswith("mkdir ")]
        self.assertEqual(create[1:3], ["terminal", "create"])
        self.assertEqual(create[create.index("--worktree") + 1], scope[7])
        argv = shlex.split(create[create.index("--command") + 1])
        self.assertEqual(argv[argv.index("--model") + 1], EXACT.rsplit(":", 1)[0])
        self.assertEqual(argv[argv.index("--thinking") + 1], "xhigh")
        self.assertEqual(adopt[1:3], ["orchestration", "worker-start"])
        self.assertEqual(adopt[adopt.index("--terminal") + 1], "<created-terminal-handle>")
        self.assertNotIn("--effort", adopt)
        self.assert_exact_no_start(receipt)
        saved = self.root / ".omp/agent/config.yml"
        saved.parent.mkdir(parents=True)
        original = b"modelRoles:\n  default: openai-codex/gpt-6.2-sol:high\n"
        saved.write_bytes(original)
        launched = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(launched.returncode, 0, launched.stderr)
        [start] = [c for c in self.records("CALLS") if c["args"][1] == "worker-start"]
        self.assertIn("Original assignment.", start["spec"])
        [row] = self.records("ORCA_LEDGER")
        self.assertIn(row["checkpoint_id"] + ".md", start["spec"])
        scratch = self.root.resolve() / ".conductor/claude-dispatch" / row["checkpoint_id"] / "scratch"
        self.assertEqual(stat.S_IMODE(scratch.stat().st_mode), 0o700)
        self.assertIn(f"`{scratch}`", start["spec"])
        self.assertNotIn("hook_context_id", row)
        self.assertEqual((row["model_launched"], row["model_actual"], row["decision_id"]), (EXACT, "unknown", receipt))
        self.assertEqual(saved.read_bytes(), original)
        used = self.decision_file(receipt).with_suffix(".used")
        self.assertEqual(used.read_bytes(), self.decision_file(receipt).read_bytes())
        repeat = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(repeat.returncode, 9, repeat.stderr)
        self.assertIn("already used", repeat.stderr)
        self.assertEqual(self.records("ORCA_LEDGER"), [row])
        self.assertEqual([c for c in self.records("CALLS") if c["args"][1] == "worker-start"], [start])
        if os.environ.get("EXACT_OVERRIDE_TRANSCRIPT"):
            command = ["bin/dispatch", "--task-json", str(self.task), *scope, "--decision", receipt,
                       "--selector", EXACT, "--dry-run"]
            print(shlex.join(command), preview.stdout, preview.stderr, sep="\n", end="")

    def test_exact_override_refuses_unpinned_runtime_and_unsafe_terminal(self):
        scope = self.exact_fixture()
        receipt = self.exact_receipt(scope)
        self.exact_quota()
        digest = self.env["FIXTURE_EXACT_OMP_SHA"]
        self.env["FIXTURE_EXACT_OMP_SHA"] = "0" * 64
        refused = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(refused.returncode, 9, refused.stderr)
        self.assertIn("match the OMP", refused.stderr)
        self.assert_exact_no_start(receipt)
        self.env["FIXTURE_EXACT_OMP_SHA"] = digest

        with contextlib.closing(sqlite3.connect(self.exact_agent / "agent.db")) as db:
            db.execute("INSERT INTO auth_credentials VALUES ('devin', 'oauth')")
            db.commit()
            refused = self.exact_launch(scope, receipt, dry_run=False)
            self.assertEqual(refused.returncode, 9, refused.stderr)
            self.assertIn("only native Codex OAuth", refused.stderr)
            self.assert_exact_no_start(receipt)
            db.execute("DELETE FROM auth_credentials WHERE provider = 'devin'")
            db.commit()

        wrong = self.root / "wrong-effort-config"
        wrong.touch()
        refused = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(refused.returncode, 9, refused.stderr)
        self.assertIn("effective OMP setting externalThinking differs", refused.stderr)
        self.assert_exact_no_start(receipt)
        wrong.unlink()

        self.env["FAKE_EXACT_TERMINAL"] = "busy"
        refused = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(refused.returncode, 7, refused.stderr)
        self.assertIn("open terminal", refused.stderr)
        self.assert_exact_no_start(receipt)

        self.env["FAKE_EXACT_TERMINAL"] = "wrong-incarnation"
        refused = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(refused.returncode, 7, refused.stderr)
        calls = [c["args"][:2] for c in self.records("CALLS")]
        self.assertNotIn(["orchestration", "worker-start"], calls)
        self.assertNotIn(["terminal", "close"], calls)
        self.assertEqual(self.records("ORCA_LEDGER"), [])
        self.assertTrue(self.decision_file(receipt).with_suffix(".used").exists())

    def test_exact_override_closes_only_its_own_unready_terminal(self):
        scope = self.exact_fixture()
        receipt = self.exact_receipt(scope)
        self.exact_quota()
        self.env["FAKE_EXACT_TERMINAL"] = "no-omp"
        refused = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(refused.returncode, 7, refused.stderr)
        calls = [c["args"] for c in self.records("CALLS")]
        self.assertNotIn(["orchestration", "worker-start"], [args[:2] for args in calls])
        [closed] = [args for args in calls if args[:2] == ["terminal", "close"]]
        self.assertEqual(closed[closed.index("--terminal") + 1], "term_fixture")
        self.assertEqual(self.records("ORCA_LEDGER"), [])

    def test_exact_override_refuses_wrong_binding_even_for_owner(self):
        cases = (
            ({"profile": "other"}, "profile"), ({"repo": "id:other"}, "repo"),
            ({"item": 298}, "item"), ({"worktree": "other"}, "worktree"),
            ({"task": "other"}, "task"), ({"role": "review", "writer_model": SOL}, "exact owner receipt"),
            ({"level": "high"}, "effort"), ({"selector": EXACT.replace("xhigh", "max")}, "effort"),
            ({"selector": SOL}, "exact owner receipt"), ({"send_backs": 2}, "mandatory Opus"),
            ({"native_pool_available": False}, "native lane"), ({"tags": ["waive_review"]}, "writer independence"),
        )
        for override, reason in cases:
            with self.subTest(override=override):
                scope = self.exact_fixture(**override)
                record = self.exact_record(scope, selector=override.get("selector", EXACT))
                self.assertNotEqual(record.returncode, 0, record.stdout)
                self.assertIn(reason, record.stderr)
        self.assert_exact_no_start()

    def test_exact_override_requires_fresh_actor_and_text_and_refuses_replay(self):
        scope = self.exact_fixture()
        self.env["FAKE_ITEM_EVENT"] = "bot"
        refused = self.exact_record(scope)
        self.assertIn("not an owner comment", refused.stderr)
        del self.env["FAKE_ITEM_EVENT"]
        approval = self.env["FAKE_OWNER_TEXT"]
        self.env["FAKE_OWNER_TEXT"] = "Approved the gate change, not the worker."
        refused = self.exact_record(scope)
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("approve-exact-dispatch", refused.stderr)
        self.env["FAKE_OWNER_TEXT"] = approval
        for event in ("e6532", "e6571"):
            with self.subTest(event=event):
                refused = self.exact_record(scope, event=event)
                self.assertEqual(refused.returncode, 9, refused.stdout)
                self.assertIn(event, refused.stderr)
        receipt = self.exact_receipt(scope)
        refused = self.exact_record(scope)
        self.assertIn("already claimed", refused.stderr)
        self.env["FAKE_ITEM_EVENT"] = "bot"
        self.assertIn("not an owner comment", self.exact_launch(scope, receipt).stderr)
        del self.env["FAKE_ITEM_EVENT"]
        self.exact_quota()
        decision_file = self.decision_file(receipt)
        os.link(decision_file, decision_file.with_suffix(".used"))
        replay = self.exact_launch(scope, receipt)
        self.assertEqual(replay.returncode, 9, replay.stderr)
        self.assertIn("already used", replay.stderr)
        self.assert_exact_no_start()

    def test_exact_override_refuses_unproved_or_spent_selector_quota(self):
        scope = self.exact_fixture()
        receipt = self.exact_receipt(scope)
        Path(self.env["USAGE"]).unlink()
        result = self.exact_launch(scope, receipt, dry_run=False)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("quota", result.stderr)
        for reading, reason, code in (({"scoped": False}, "unknown", 3),
                                      ({"fetched": NOW - HOUR}, "unknown", 3),
                                      ({"weekly": None}, "unknown", 3),
                                      ({"weekly": 0}, "exhausted", 6),
                                      ({"short": 0}, "exhausted", 6),
                                      ({"weekly": 0.1}, "weekly_reserve", 5)):
            with self.subTest(reading=reading):
                self.exact_quota(**reading)
                result = self.exact_launch(scope, receipt, dry_run=False)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertNotIn("worker-start", result.stdout)
        self.assert_exact_no_start(receipt)

    def test_exact_override_rejects_any_substitution_and_remote_worktree(self):
        scope = self.exact_fixture()
        receipt = self.exact_receipt(scope)
        self.exact_quota()
        for selector in (SOL, SONNET, "devin/gpt-6-3-astra:xhigh", EXACT.replace("xhigh", "high"), f"{EXACT},{SOL}"):
            with self.subTest(selector=selector):
                result = self.exact_launch(scope, receipt, "--selector", selector)
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertIn("mismatch: selector", result.stderr)
        self.env["FAKE_WORKTREE_HOST"] = "remote"
        result = self.exact_launch(scope, receipt)
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertIn("local", result.stderr)
        self.assert_exact_no_start(receipt)

    def test_exact_override_is_not_a_default_or_jev_option(self):
        self.exact_fixture(level="high")
        ordinary = self.launch("--dry-run")
        self.assertEqual(ordinary.returncode, 0, ordinary.stderr)
        self.assertIn(f"--model {SOL}", ordinary.stdout)
        self.env["FAKE_CHOICE"] = "gpt-6.3-astra"
        refused = self.launch("--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn("invalid_choice", refused.stderr)
        self.assert_exact_no_start()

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
        self.write_json(self.env["USAGE"], usage())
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
        self.assertEqual((row["selected"], row["reason"]), (SONNET, "none"))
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
        for role, tags, ref, model, accepted in (("review", [], "event_42", "claude-opus-5-6", DEVIN_ASTRA),
                                                 ("verify", ["waive_review"], "event_43", "claude-sonnet-5-6", SOL)):
            with self.subTest(role=role):
                self.write_json(self.task, {"role": role, "writer_model": SONNET, "tags": tags})
                self.escalate()
                decision = self.previously_issued(f"devin/{model}:high", "--owner-ref", ref, accepted=accepted)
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
                         (SONNET, "devin/claude-sonnet-5-6:high", decision))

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
        self.assertIn("--agent claude --model claude-sonnet-5-6", native.stdout)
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
        selector = "anthropic/claude-opus-5-6:high"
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
        self.write_json(self.env["USAGE"], self.native_usage())
        launched = self.launch("--decision", decision)
        self.assertEqual(launched.returncode, 0, launched.stderr)
        _, call = self.records("CALLS")
        self.assertEqual(call["args"][1], "worker-start")
        self.assertNotIn("--retry-of", call["args"])
        self.assertEqual(call["args"].count("--effort"), 1)
        self.assertEqual(call["args"][call["args"].index("--effort") + 1], "high")
        self.assertIn("Original assignment.", call["spec"])
        [row] = self.records("ORCA_LEDGER")
        self.assertEqual((row["role"], row["model_launched"], row["independence_waived_quota"]),
                         ("review", selector, True))

    OPUS = "anthropic/claude-opus-5-6:high"
    ASTRA_DEVIN = "devin/gpt-6-3-astra:high"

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
                self.write_json(self.env["USAGE"], self.native_usage())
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
        decision = self.previously_issued("devin/claude-opus-5-6:high", "--owner-ref", "event_43", accepted=DEVIN_ASTRA)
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

    def test_owner_risk_flags_stay_sticky_after_the_tag_is_dropped(self):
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

    def test_new_permission_history_on_sibling_does_not_invalidate_owner_receipt(self):
        self.escalate()
        decision = self.approved()
        original = self.task.read_bytes()
        self.review_task("T-sibling", tags=["new_permission"])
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
