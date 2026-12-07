"""Bot entry point for a locally supervised, quota-gated Orca dispatch."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import uuid

from . import common, ledger, quota, routing

BIN = Path(__file__).resolve().parents[1] / "bin"
WAIT, EXHAUSTED = 5, 6


class DispatchError(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def _run(cmd, spec=None, env=None):
    return subprocess.run(cmd, input=spec, stdin=subprocess.DEVNULL if spec is None else None,
                          stdout=subprocess.PIPE, text=True, env=env)


def _local(group, verb, *args):
    return [os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca", group, verb,
            "--environment", "local", *args, "--json", *(["--full"] if group == "orchestration" else [])]


def _orca_result(result):
    if result.returncode:
        if result.stdout:
            print(result.stdout, end="", file=sys.stderr)
        raise DispatchError("Orca refused or did not confirm the command; inspect its receipt before retrying", 7)
    try:
        value = json.loads(result.stdout)
    except ValueError as exc:
        raise DispatchError("Orca returned no readable receipt; do not retry blindly", 7) from exc
    if not isinstance(value, dict) or not value.get("ok") or not isinstance(value.get("result"), dict):
        raise DispatchError("Orca returned no confirmed result; do not retry blindly", 7)
    return value["result"]


def _show(group, verb, *args):
    return _orca_result(_run(_local(group, verb, *args)))


def _route(args):
    cmd = [BIN / "model-route", "--profile", args.profile, "--item", str(args.item), "--task", args.task_json]
    if args.dry_run:
        # model-route currently always audits the decision and Jev call. A preview
        # asks the same question but does not persist either log or emit telemetry.
        with tempfile.TemporaryDirectory(prefix="dispatch-route-") as folder:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", ROUTE_LOG=f"{folder}/route", JEV_LOG=f"{folder}/judge",
                       CONDUCTOR_OTEL_LOG=f"{folder}/otel", OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="disabled")
            result = _run(cmd, env=env)
    else:
        result = _run(cmd)
    if result.returncode:
        if result.stdout:
            print(result.stdout, end="")
        if result.returncode == 4:
            raise DispatchError("model-route escalated to Nho; no worker started", 4)
        raise DispatchError("model-route failed", result.returncode)
    return json.loads(result.stdout)


def _quota(role, family, current, task, context, *, boundary=False, dry_run=False):
    cmd = [BIN / "quota-gate", "--role", role, "--family", family, "--current", current, "--task", task]
    if context is not None:
        cmd += ["--context-tokens", str(context)]
    if boundary:
        cmd += ["--boundary"]
    if dry_run:
        cmd += ["--dry-run"]
    result = _run(cmd, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1") if dry_run else None)
    if result.returncode:
        raise DispatchError("quota-gate failed", result.returncode)
    decision = json.loads(result.stdout)
    if (decision["schema"], decision["role"], decision["family"], decision["current"]) != (1, role, family, current):
        raise DispatchError("quota-gate returned a decision for a different route")
    action = decision["action"]
    if action in ("wait", "exhausted"):
        resets = ", ".join(f"{name}={pool['reset_at'] or 'unknown'}" for name, pool in decision["pools"].items())
        raise DispatchError(f"quota {action}: {decision['reason']}; weekly reset: {resets or 'unknown'}",
                            WAIT if action == "wait" else EXHAUSTED)
    if action not in ("continue", "handoff", "rotate_day") or (action == "handoff" and not decision["target"]):
        raise DispatchError("quota-gate returned no runnable selector")
    return decision["target"] or current, decision["reason"]


def _harness(selector):
    if not re.fullmatch(r"[a-z0-9-]+/[A-Za-z0-9._-]+:[a-z0-9-]+", selector):
        raise DispatchError("expected a provider/model:level selector")
    provider, model = selector.split("/", 1)
    if provider == "anthropic" and model.startswith("claude-"):
        return "claude", model.split(":", 1)[0]
    if provider in ("openai-codex", "devin", "minimax-code"):
        return "omp", selector
    raise DispatchError(f"unsupported subscription provider: {provider}")


def _profile(profile, selected):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", profile):
        raise DispatchError("invalid profile name")
    path = Path(common.policy_dir()) / "profiles" / (profile + ".json")
    value = common.load_json(path)
    if value.get("status") != "active" or common.provider_of(selected) not in (value.get("providers_allowed") or ()):
        raise DispatchError(f"profile {profile} does not allow {common.provider_of(selected)}")
    return value["bot"]


def _checkpoint_path(checkpoint_id):
    return Path(common.ledger_path()).resolve().parent / "checkpoints" / (str(uuid.UUID(checkpoint_id)) + ".md")


def _checkpoint_spec(spec, path):
    return f"""{spec.rstrip()}

## Checkpoint and quota handoff
Before editing, read `{path}` if it exists. On a retry this is the resume brief:
re-run its last test command, compare the result, then resume at the exact next
step. Stop and report if the checkpoint or worktree does not match.

Update `{path}` outside the repo after every commit or test run. Record the
Task, acceptance criteria, branch, HEAD SHA, local WIP commit, completed steps,
exact next step, decisions and reasons, failed approaches, last test command
and result, and which model wrote which files. On a quota handoff, finish the
current step, write the checkpoint, and stop. Never start a second writer.
"""


def _start(flags, row, selected, spec=None, dry_run=False):
    agent, model = _harness(selected)
    cmd = _local("orchestration", "worker-start", *flags(agent, model))
    meta = {"CONDUCTOR_DISPATCH_" + key.upper(): str(value) for key, value in {
        "bot": row["bot"], "item": row["item"], "task": row["task"], "role": row["role"],
        "model_requested": row["model_requested"], "model_selected": selected, "model_actual": "unknown",
    }.items()}
    print(shlex.join(["env", *(f"{key}={value}" for key, value in meta.items()), *cmd]), flush=True)
    if dry_run:
        return
    result = _run(cmd, spec, dict(os.environ, **meta))
    receipt = _orca_result(result)
    print(result.stdout, end="", flush=True)
    try:
        dispatch = receipt["dispatch"]
        actual = receipt["worker"]["startOptions"]["launch"]["effective"]
        model_launched = selected if (actual.get("agent"), actual.get("model")) == (agent, model) else None
        ledger.append_record(dict(row, run_id=str(uuid.uuid4()), event_type="update", dispatch=dispatch["id"],
                                  task=dispatch["taskId"], provider=common.provider_of(selected), selected=selected,
                                  ts=datetime.now(timezone.utc).isoformat(),
                                  model_launched=model_launched, model_actual="unknown", outcome="pending"))
    except (KeyError, OSError, ValueError, ledger.LedgerError) as exc:
        raise DispatchError(f"worker start accepted; ledger write failed: {exc}; do not retry blindly", 7) from exc
    if model_launched is None:
        raise DispatchError("Orca did not confirm the selected launch model; inspect the dispatch", 7)


def _dispatch(args):
    spec = args.spec_file.read_text(encoding="utf-8")
    route = _route(args)
    rules = quota.load_rules()
    task, role, requested = route["task"], route["role"], route["selector"]
    family = rules["models"][route["choice"]]["family"]
    _harness(requested)
    checkpoint_id = str(uuid.uuid4())
    task_key = str(task.get("id") or checkpoint_id)
    selected, reason = _quota(role, family, requested, task_key, task.get("context_tokens"),
                              boundary=True, dry_run=args.dry_run)
    if selected != requested and (selected not in route["fallback_chain"] or routing.family_of(selected, rules) != family):
        raise DispatchError("quota target is not in the approved model route")
    bot = _profile(args.profile, selected)
    if args.worktree in ("new-child", "new-top-level"):
        placement = ["--worktree", args.worktree, "--repo", args.repo]
    else:
        worktree = _show("worktree", "show", "--worktree", args.worktree)["worktree"]
        repo_id = (args.repo[3:] if args.repo.startswith("id:") else
                   _show("repo", "show", "--repo", args.repo)["repo"]["id"])
        if worktree["repoId"] != repo_id:
            raise DispatchError("worktree does not belong to the requested repo")
        placement = ["--worktree", "id:" + worktree["id"]]
    row = dict(dispatch_event="dispatch", company=args.profile, item=args.item, task=task_key, bot=bot, role=role,
               model_requested=requested, quota_task=task_key, context_tokens=task.get("context_tokens"),
               checkpoint_id=checkpoint_id, attempt=1, reason=reason)
    _start(lambda agent, model: [*placement, "--agent", agent, "--model", model, "--item", str(args.item),
                                "--spec-file", "-"], row, selected, _checkpoint_spec(spec, _checkpoint_path(checkpoint_id)),
           args.dry_run)


def _old_row(dispatch):
    found = None
    with open(common.ledger_path(), encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("dispatch") == dispatch and row.get("dispatch_event") in ("dispatch", "handoff"):
                found = row
    if found is None or not found.get("model_launched"):
        raise DispatchError("no verified dispatch gate ledger row for the predecessor")
    return found


def _handoff(args):
    if not args.checkpoint.is_file():
        raise DispatchError("checkpoint must be a regular file")
    brief = args.checkpoint.read_text(encoding="utf-8")
    if not brief.strip():
        raise DispatchError("checkpoint is empty")
    old = _old_row(args.dispatch)
    predecessor = _show("orchestration", "worker-show", "--dispatch", args.dispatch)
    ctx = predecessor["dispatch"]
    worktree = _show("worktree", "show", "--worktree", args.worktree)["worktree"]
    worktree_id = worktree["id"]
    if ctx["id"] != args.dispatch or ctx["taskId"] != args.task or old["task"] != args.task:
        raise DispatchError("old dispatch does not match the requested task")
    if ctx["hostScope"]["kind"] != "local" or predecessor["worker"]["worktreeId"] != worktree_id:
        raise DispatchError("old dispatch does not own the requested local worktree")

    def require_latest():
        latest = _show("orchestration", "dispatch-show", "--task", args.task).get("dispatch")
        if not latest or latest["id"] != args.dispatch:
            raise DispatchError("old dispatch is no longer the latest attempt; no replacement started", 7)

    require_latest()
    current = old["model_launched"]
    rules = quota.load_rules()
    family = routing.family_of(current, rules)
    selected, reason = _quota(old["role"], family, current, old["quota_task"], old["context_tokens"])
    key = routing.model_key(current, rules, family)
    if (not key or family not in ("claude", "gpt") or selected == current or
            selected != routing.selector_for(key, rules, "devin", routing.level_of(current))):
        raise DispatchError("no same-model Devin handoff authorized by quota; old worker was not stopped", WAIT)
    bot = _profile(old["company"], selected)
    path = _checkpoint_path(old["checkpoint_id"])
    stop = _local("orchestration", "worker-stop", "--dispatch", args.dispatch)
    print(shlex.join(stop), flush=True)
    receipt = _orca_result(_run(stop))
    if (receipt.get("dispatchId") != args.dispatch or receipt.get("state") != "stopped" or
            receipt.get("helperWarning") or receipt.get("helperStopError") or
            any(helper.get("state") != "stopped" for helper in receipt.get("helpers", []))):
        raise DispatchError("Orca did not confirm a clean worker stop; no replacement started", 7)
    stopped = _show("orchestration", "worker-show", "--dispatch", args.dispatch)
    live = stopped["projection"]["liveness"]
    if not stopped["dispatch"].get("capabilityRevokedAt") or (live.get("verdict"), live.get("source")) != ("exited", "execution_host"):
        raise DispatchError("execution host did not prove the old writer exited; no replacement started", 7)
    require_latest()
    sha = _show("worktree", "show", "--worktree", "id:" + worktree_id)["worktree"]["head"]
    brief = args.checkpoint.read_text(encoding="utf-8")
    if not brief.strip():
        raise DispatchError("stopped worker left an empty checkpoint; no replacement started", 7)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = common.exclusive_temp(path.parent, "resume-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(brief)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)
    row = dict(dispatch_event="handoff", company=old["company"], bot=bot, item=old["item"], task=args.task,
               role=old["role"], model_requested=current, quota_task=old["quota_task"],
               context_tokens=old["context_tokens"], checkpoint_id=old["checkpoint_id"], attempt=old["attempt"] + 1,
               retry_of=args.dispatch, from_model=current, to_model=selected, reason=reason, sha=sha)
    # Orca forbids --task with --spec-file. The original spec tells the retry
    # to load the checkpoint we just installed, preserving the Task and Run.
    _start(lambda agent, model: ["--task", args.task, "--run", ctx["runId"], "--retry-of", args.dispatch,
                                "--worktree", "id:" + worktree_id, "--agent", agent, "--model", model], row, selected)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    handoff = argv[:1] == ["handoff"]
    parser = argparse.ArgumentParser(prog="dispatch handoff" if handoff else "dispatch", description=__doc__)
    parser.add_argument("--worktree", required=handoff, default="new-child")
    if handoff:
        parser.add_argument("--dispatch", required=True)
        parser.add_argument("--task", required=True)
        parser.add_argument("--checkpoint", required=True, type=Path)
    else:
        parser.add_argument("--profile", required=True)
        parser.add_argument("--item", required=True, type=int)
        parser.add_argument("--task-json", required=True)
        parser.add_argument("--spec-file", required=True, type=Path)
        parser.add_argument("--repo", required=True)
        parser.add_argument("--dry-run", action="store_true", help="ask Jev and read quota, but do not dispatch or persist state")
        parser.epilog = "For an existing task: dispatch handoff --help. Exit 4: ask Nho; 5: wait; 6: exhausted; 7: inspect Orca receipt."
    args = parser.parse_args(argv[1:] if handoff else argv)
    try:
        if not handoff and args.item < 1:
            raise DispatchError("item must be positive")
        (_handoff if handoff else _dispatch)(args)
    except (OSError, ValueError, KeyError, TypeError, quota.GateError, DispatchError) as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        return exc.code if isinstance(exc, DispatchError) else 2
    return 0
