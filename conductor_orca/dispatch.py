"""Bot entry point for a locally supervised, quota-gated Orca dispatch."""
import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import uuid

from . import common, infistar, ledger, model_route, quota, route_decision, routing

BIN = Path(__file__).resolve().parents[1] / "bin"
CLAUDE_WRITERS = frozenset(("implement", "debug", "mechanical", "chore"))
NO_USAGE, ESCALATE, WAIT, EXHAUSTED = 3, 4, 5, 6


class DispatchError(Exception):
    def __init__(self, message, code=2, gpt_out=None, route=None, output=None):
        super().__init__(message)
        self.code = code
        self.gpt_out = gpt_out      # quota-gate's evidence that a waiting GPT writer step has no GPT quota this week
        self.route = route          # the model-route answer behind a needs_split
        self.output = output        # printed on stdout when the error ends the run


def _run(cmd, spec=None, env=None):
    return subprocess.run(cmd, input=spec, stdin=subprocess.DEVNULL if spec is None else None,
                          stdout=subprocess.PIPE, text=True, env=env)


def _local(group, verb, *args):
    return [os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca", group, verb,
            "--environment", "local", *args, "--json", *(["--full"] if group == "orchestration" else [])]


def _orca_result(result, *, start=False):
    # --full exits 1 even when Orca holds the task or hasn't observed its turn yet.
    if result.returncode and not (start and result.returncode == 1):
        if result.stdout:
            print(result.stdout, end="", file=sys.stderr)
        raise DispatchError("Orca refused or did not confirm the command; inspect its receipt before retrying", 7)
    try:
        value = json.loads(result.stdout)
    except ValueError as exc:
        raise DispatchError("Orca returned no readable receipt; do not retry blindly", 7) from exc
    if not isinstance(value, dict) or not value.get("ok") or not isinstance(value.get("result"), dict):
        if result.stdout:
            print(result.stdout, end="", file=sys.stderr)
        raise DispatchError("Orca returned no confirmed result; do not retry blindly", 7)
    return value["result"]


def _show(group, verb, *args):
    return _orca_result(_run(_local(group, verb, *args)))


def _route_policy():
    try:
        return common.load_json(Path(common.policy_dir()) / "providers.json")
    except (OSError, ValueError):
        return {}


def _preview_route(args, task, rules=None):
    policy = _route_policy()
    with tempfile.TemporaryDirectory(prefix="dispatch-route-") as folder:
        overrides = {"JEV_LOG": f"{folder}/judge", "CONDUCTOR_OTEL_LOG": f"{folder}/otel",
                     "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "disabled"}
        previous = {key: os.environ.get(key) for key in overrides}
        os.environ.update(overrides)
        try:
            return model_route.route(task, rules or quota.load_rules(), policy, profile=args.profile, item=args.item,
                                     persist=False)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _route(args, task_json, task):
    if args.dry_run:
        route = _preview_route(args, task)
        status = model_route.exit_code(route)
        output = json.dumps(route, ensure_ascii=False, indent=1) + "\n"
    else:
        result = _run([sys.executable, "-I", "-B", BIN / "model-route", "--profile", args.profile, "--item",
                       str(args.item), "--task", "-"], task_json)
        status, output, route = result.returncode, result.stdout, None
        if status in (0, model_route.EXIT_REFUSED, ESCALATE, 3, model_route.EXIT_NEEDS_SPLIT):
            # Older model-route builds used exit 3 for an independence diagnostic.
            try:
                route = json.loads(output)
            except ValueError:
                pass
    return _accept_route(route, status, output)


def _flip_checked_route(args, task, rules):
    """The Claude route of a GPT-out flip, judged like any route before it may start: Jev's risk score, the owner flags of
    the task and the item, and the same refusals. A task that needed a split was never scored at all."""
    flipped = routing.flip_rules(task, rules)
    if args.dry_run:
        route = _preview_route(args, task, flipped)
    else:
        route = model_route.route(task, flipped, _route_policy(), profile=args.profile, item=str(args.item))
    return _accept_route(route, model_route.exit_code(route), json.dumps(route, ensure_ascii=False, indent=1) + "\n")


def _accept_route(route, status, output):
    """The route to start, or the reason no worker may start."""
    if isinstance(route, dict):
        reasons = route.get("refusal_reasons")
        if status == 3 and route.get("role") in ("review", "verify") and (
                "cross_family_impossible" in (route.get("escalation_reasons") or ())):
            reasons = ["cross_family_impossible"]
        if status == model_route.EXIT_NEEDS_SPLIT and model_route.CONTEXT_LIMIT in (reasons or ()):
            raise DispatchError("needs_split: no eligible route fits the task context", status, route=route,
                                output=output)
        if reasons:
            print(output, end="")
            raise DispatchError("no worker started; correct route inputs or policy: " + ", ".join(reasons))
        target = route.get("escalate_to")
        if status in (0, ESCALATE) and target == "owner":
            print(output, end="")
            if model_route.REPAIR_LIMIT in (route.get("escalation_reasons") or ()):
                guidance = model_route.REPAIR_STOP
            else:
                guidance = model_route.OWNER_INSTRUCTIONS
            raise DispatchError(f"no worker started; {guidance}", ESCALATE)
    if status:
        raise DispatchError(f"model-route failed (exit {status})")
    if not isinstance(route, dict):
        raise DispatchError("model-route returned no route")
    return route


def _context_flip(split, rules):
    """A needs_split on the table's GPT route stands unless the Claude route that the GPT-out flip (owner 238/e5028)
    would take holds the context. Then the quota gate decides: only its gpt_out evidence turns the split into a flip.
    -> the GPT route to ask the gate about, or raises `split`."""
    route = split.route
    if split.code != model_route.EXIT_NEEDS_SPLIT or not isinstance(route, dict) or not isinstance(
            route.get("task"), dict) or (rules["models"].get(route.get("choice")) or {}).get("family") != "gpt":
        raise split
    flipped = routing.flip_route(route["task"], rules)
    if flipped is None or not flipped["fallback_chain"]:
        raise split
    return route


def _quota(role, family, current, task, context, *, boundary=False, rate_limited=False, dry_run=False,
           overflow=False, flip=None):
    cmd = [BIN / "quota-gate", "--role", role, "--family", family, "--current", current, "--task", task, "--no-notify"]
    if context is not None:
        cmd += ["--context-tokens", str(context)]
    if boundary:
        cmd += ["--boundary"]
    if rate_limited:
        cmd += ["--rate-limited"]
    if dry_run:
        cmd += ["--dry-run"]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1") if dry_run else dict(os.environ)
    env.pop("QUOTA_PROFILE", None)  # only this process decides who may use Infistar
    if overflow:
        env["QUOTA_PROFILE"] = infistar.PROFILE
        cmd += ["--verbose"]
        if flip:
            cmd += ["--flip", flip]
    result = _run(cmd, env=env)
    if result.returncode == common.ScopeError.exit_code:
        raise common.ScopeError("quota-gate refused this profile")
    if result.returncode == 3:
        raise DispatchError("quota usage unavailable", NO_USAGE)
    if result.returncode:
        raise DispatchError(f"quota-gate failed (exit {result.returncode})")
    decision = json.loads(result.stdout)
    if (decision["schema"], decision["role"], decision["family"], decision["current"]) != (1, role, family, current):
        raise DispatchError("quota-gate returned a decision for a different route")
    action = decision["action"]
    if action in ("wait", "exhausted"):
        resets = ", ".join(f"{name}={pool['reset_at'] or 'unknown'}" for name, pool in decision["pools"].items())
        parked = [flag for flag in (decision.get("detail") or {}).get("flags", ()) if "infistar" in flag
                  or flag == "needs_split"]
        why = f"; {', '.join(parked)}" if parked else ""
        raise DispatchError(f"quota {action}: {decision['reason']}{why}; weekly reset: {resets or 'unknown'}",
                            WAIT if action == "wait" else EXHAUSTED, decision.get("gpt_out"))
    if action not in ("continue", "handoff", "rotate_day") or (action == "handoff" and not decision["target"]):
        raise DispatchError("quota-gate returned no runnable selector")
    chosen = decision["target"] or current
    detail = decision.get("detail") or {}
    if infistar.is_infistar(chosen) and (detail.get("tier"), detail.get("pool")) != ("overflow", infistar.PROVIDER):
        # Only the gate's last tier, after native and Devin are proven out, may pay: never a table or fallback cell.
        raise DispatchError("quota-gate named Infistar outside its last tier (after native and Devin); no worker started")
    override = decision.get("reserve_override")
    return chosen, decision["reason"], {"reserve_override": override} if override else {}


def _refuse_table_infistar(args, existing):
    if existing is None:
        # Owner e5113: a worktree dispatch creates skips the open-agent check; deferred, so never start one there.
        raise DispatchError(f"Infistar does not start in a new worktree (--worktree {args.worktree}; owner "
                            "e5113): create the worktree first and pass --worktree id:<worktree-id>; "
                            "no worker started")
    raise DispatchError("Infistar is only the quota gate's last tier after native and Devin, never a routing-"
                        "table or receipt selector; no worker started")


def _harness(selector):
    if not re.fullmatch(route_decision.SELECTOR_PATTERN, selector):
        raise DispatchError("expected a provider/model:level selector")
    provider, model = selector.split("/", 1)
    if provider == "anthropic" and model.startswith("claude-"):
        return "claude", model.split(":", 1)[0]
    if provider in ("openai-codex", "devin", "minimax-code", infistar.PROVIDER):
        return "omp", selector
    raise DispatchError(f"unsupported subscription provider: {provider}")


def _require_provider(profile, policy, role, selected, decision=None):
    provider = common.provider_of(selected)
    if provider not in (profile.get("providers_allowed") or ()):
        message = f"profile {profile['company']} does not allow {provider}"
    else:
        capability = (policy.get("providers") or {}).get(provider) or {}
        allowed = capability.get("allowed_roles")
        if isinstance(allowed, list) and role in allowed:
            return
        message = f"{provider} is not allowed for role {role}"
    if decision is not None:
        raise route_decision.DecisionError(message)
    raise DispatchError(f"{message}; correct the provider policy or requested route")


def _overflow_eligible(profile, policy, role):
    """Infistar is considered only for the personal profile whose own policy also lists it for this role."""
    capability = (policy.get("providers") or {}).get(infistar.PROVIDER) or {}
    return (profile.get("company") == infistar.PROFILE and infistar.PROVIDER in (profile.get("providers_allowed") or ())
            and role in (capability.get("allowed_roles") or ()))


def _overflow_ready(selected, key, rules):
    """Everything an Infistar start needs, checked before a claim, a stop or a worktree: mapped model, the verified
    OMP and the Keychain item (its value is not read)."""
    mapping = infistar.load_map(rules)
    if selected != infistar.selector(key, mapping, routing.level_of(selected)):
        raise DispatchError("quota target is not the mapped Infistar model")
    try:
        omp = infistar.omp_binary()
    except (infistar.InfistarError, OSError, subprocess.TimeoutExpired) as exc:
        raise DispatchError(f"infistar parked: {exc}", WAIT) from exc
    if not infistar.key_present():
        raise DispatchError(f"infistar parked: no Keychain item {infistar.KEYCHAIN_SERVICE}", WAIT)
    return {"key": key, "mapping": mapping, "omp": omp}


def _preflight(args):
    if args.selector is not None and infistar.is_infistar(args.selector):
        infistar.require_profile(args.profile)
    try:
        profile = common.load_active_profile(args.profile)
        repo = args.repo if args.repo.startswith("id:") else "id:" + _show("repo", "show", "--repo", args.repo)["repo"]["id"]
        common.require_profile_repo(profile, repo)
        if args.worktree in ("new-child", "new-top-level"):
            return profile, ["--worktree", args.worktree, "--repo", repo], None
        worktree = _show("worktree", "show", "--worktree", args.worktree)["worktree"]
        if "id:" + worktree["repoId"] != repo:
            raise DispatchError("worktree does not belong to the requested repo")
        existing = worktree["id"]
        if args.decision is not None and args.worktree != "id:" + existing:
            raise DispatchError("expected the resolved worktree ID on the receipt")
        return profile, ["--worktree", "id:" + existing], worktree
    except common.ScopeError:
        raise
    except (DispatchError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise common.ScopeError(str(exc)) from exc


def _scope_owner_report(args, error):
    # Scope is still the first gate. Inspect only already-known owner flags; never call Jev or touch a receipt.
    try:
        _, history, _ = model_route.audit_history({}, args.profile, args.item)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        history = set()
    flags = model_route.OWNER_FLAGS.intersection(history)
    try:
        task_path = Path(args.task_json)
        if task_path.is_file():
            task = common.load_json(task_path)
            if isinstance(task, dict):
                flags.update(model_route.task_owner_flags(task, quota.load_rules()))
    except (OSError, ValueError):
        pass  # Bad diagnostic input cannot replace the scope refusal.
    if flags:
        print(json.dumps({"refusal_reasons": ["scope_refused"], "error": str(error), "escalate_to": None,
                          "escalation_reasons": sorted(flags), "approval_exit": ESCALATE,
                          "approval_instructions": "After correcting scope, use a valid scoped receipt or "
                                                   + model_route.OWNER_INSTRUCTIONS}))


def _approved_route(args, rules):
    try:
        task, spec, binding = route_decision.snapshot(
            args.task_json, args.spec_file, args.profile, args.item, args.repo, args.worktree)
        decision = route_decision.load(args.decision, task, binding, args.selector)
        selected, role = decision["selector"], task["role"]
        _harness(selected)
        key = routing.model_key(selected, rules)
        if not key or selected.partition(":")[0] not in (rules["models"][key]["native"], rules["models"][key].get("devin")):
            raise route_decision.DecisionError("selector is not served by the routing table")
        family = rules["models"][key]["family"]
        waived = False
        if role in rules["independent_roles"]:
            writer_family = routing.family_of(task.get("writer_model"), rules)
            waived = writer_family == family and model_route.review_waiver_requested(task)
            if not writer_family or (writer_family == family and not waived):
                raise route_decision.DecisionError(f"{role} requires another model family than the writer")
        if key not in rules["roles"][role]["options"]:
            raise route_decision.DecisionError(f"selector is not a routing-table option for {role}")
    except (DispatchError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise route_decision.DecisionError(str(exc)) from exc
    return spec, {"task": task, "role": role, "selector": selected, "choice": key, "independence_waived_quota": waived}, decision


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


def _repair_path(profile, item, lineage, round_number):
    key = sha256(json.dumps([profile, item, lineage, round_number]).encode("utf-8")).hexdigest()
    return model_route.state_directory() / "repair-rounds" / key


def _repeated_repair(round_number):
    raise DispatchError(f"repair round {round_number} already claimed; inspect its dispatch, do not start it again", 7)


def _scope_bytes(task, lane="Claude"):
    scope = task.get("scope")
    if ("scope" not in task or scope == [] and lane != "Claude") and task["role"] not in CLAUDE_WRITERS:
        scope = []  # No allowlist for a read-only task: the hook denies every write.
    elif not isinstance(scope, list) or not scope:
        raise DispatchError(f"{lane} dispatch requires a nonempty 'scope' list in task.json (the spec's files_in_scope)")
    if any(not isinstance(path, str) or not path.strip() or "\x00" in path or path in (".", "..") or
           os.path.isabs(path) or path != os.path.normpath(path) or path.startswith("../") for path in scope):
        raise DispatchError("task.json 'scope' must contain canonical repo-relative file paths")
    payload = json.dumps({"schema_version": 1, "files_in_scope": scope}).encode("utf-8") + b"\n"
    if len(payload) > 256 * 1024:
        raise DispatchError("task.json 'scope' exceeds the Claude hook's 256 KiB limit")
    return payload


def _local_worktree(placement, existing, row, dry_run):
    if existing is not None:
        worktree = existing
    else:
        mode, repo = placement[1], placement[3]
        create = _local("worktree", "create", "--name", "conductor-" + row["checkpoint_id"], "--repo", repo,
                        *(("--no-parent",) if mode == "new-top-level" else ()))
        print(shlex.join(create), flush=True)
        if dry_run:
            return "<created-worktree-id>", Path("<created-worktree-path>")
        created = _orca_result(_run(create)).get("worktree") or {}
        worktree = created.get("id", "")
        if ("id:" + created.get("repoId", "") != repo or created.get("hostId") != "local"
                or worktree != f"{created.get('repoId')}::{created.get('path')}"):
            raise DispatchError("Orca did not confirm a local worktree in the requested repo", 7)
    _, _, path = worktree.partition("::")
    if not Path(path).is_absolute():
        raise DispatchError("Orca did not confirm the worker's absolute worktree path", 7)
    return worktree, Path(path)


def _prepare_claude(path, row, scope, dry_run):
    directory = model_route.state_directory().resolve() / "claude-dispatch" / row["checkpoint_id"]
    if directory.is_relative_to(path.resolve()):
        raise DispatchError("Claude scope and scratch must be outside the worker worktree")
    scope_file, scratch, run_file = directory / "scope.json", directory / "scratch", directory / "run.json"
    # The hook lets the worker write exactly the checkpoint its spec names, wherever ORCA_LEDGER put it.
    checkpoint = _checkpoint_path(row["checkpoint_id"])
    if checkpoint.resolve().is_relative_to(path.resolve()):
        raise DispatchError("the checkpoint must be outside the worker worktree; point ORCA_LEDGER elsewhere")
    flags_path = Path(common.HOME) / ".conductor" / "hook-flags.jsonl"
    env = dict(CONDUCTOR_SCRATCH_DIR=str(scratch), CONDUCTOR_TASK_ID=row["quota_task"],
               CONDUCTOR_DISPATCH_ID=row["checkpoint_id"], CONDUCTOR_SCOPE_MODE="exact", CONDUCTOR_SCOPE_REQUIRED="1",
               CONDUCTOR_RUN_FILE=str(run_file))
    install = [sys.executable, "-I", "-B", str(BIN / "install-claude-hooks"), str(path), "--apply",
               "--scope-file", str(scope_file), "--flags-path", str(flags_path),
               "--launch-env", json.dumps(env, separators=(",", ":"))]
    print(shlex.join(install), flush=True)
    if dry_run:
        print(f"write {shlex.quote(str(scope_file))} and {shlex.quote(str(run_file))} (0600); "
              f"mkdir {shlex.quote(str(scratch))} (0700)", flush=True)
        return
    result = _run(install)
    if result.returncode:
        raise DispatchError("install-claude-hooks failed; no Claude worker started")
    directory.mkdir(mode=0o700, parents=True)
    scratch.mkdir(mode=0o700)
    run = json.dumps({"schema_version": 1, "dispatch_id": row["checkpoint_id"], "checkpoint": str(checkpoint)})
    for target, payload in ((scope_file, scope), (run_file, run.encode("utf-8") + b"\n")):
        with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(payload)
    row["hook_context_id"] = row["checkpoint_id"]


def _open_writers(receipt, any_agent, predecessor):
    """Open agents that stop a start. The Claude lane only minds other Claude sessions (they share its settings);
    Infistar minds every agent. The predecessor that a handoff has proven exited does not count."""
    if receipt.get("truncated") is not False:
        return True
    pane, process = predecessor or (None, None)
    return any((any_agent or row.get("agent") == "claude")
               and not (pane and row.get("paneKey") == pane)
               and not (process and process == "structured:%s" % row.get("orcaSessionId"))
               for row in receipt["agents"])


@contextmanager
def _idle_worktree(worktree, path, dry_run, mind="claude", predecessor=None):
    """Hold the worktree's lock from before the writer history is read until the start receipt. mind: "claude" (the
    Claude lane: other Claude sessions), "any" (Infistar: every agent) or "infistar" (any other launch, and a worktree
    dispatch just created: no check of its own). In a worktree an Infistar writer was ever started in, every launch
    minds every open agent: Orca must list none (the predecessor a handoff proved exited aside) before a second writer
    starts there. The history is read under the lock, so a first Infistar start cannot land between reading it and
    acting on it."""
    check = _local("agent", "list", "--worktree", "id:" + worktree)
    if dry_run:
        if mind != "infistar" or infistar.used_in(path):
            print(shlex.join(check), flush=True)
        yield
        return
    # Project settings apply to the whole worktree. Serialize checking and starting so
    # another dispatch cannot overwrite the active worker's scope.
    locks = model_route.state_directory() / "claude-worktree-locks"
    locks.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = locks / sha256(os.fsencode(path.resolve())).hexdigest()
    with os.fdopen(os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "wb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DispatchError("another dispatch is preparing this worktree", 7) from exc
        used = infistar.used_in(path)
        if mind != "infistar" or used:
            print(shlex.join(check), flush=True)
            if _open_writers(_orca_result(_run(check)), mind == "any" or used, predecessor):
                raise DispatchError("existing worktree must have no open agent for an Infistar worker; stop that agent "
                                    "or pass another existing worktree (Infistar takes no new one)"
                                    if mind == "any" else
                                    "an Infistar writer was started in this worktree and Orca still lists an open agent "
                                    "there; start nothing until it has stopped, or use a new worktree" if used else
                                    "existing Claude worktree must have no open Claude agent; use a new worktree")
        yield


def _infistar_terminal(worktree_id, path, row, selected, overflow, dry_run):
    """Orca's worker-start takes no environment or command for the agent, so dispatch opens the terminal itself with
    OMP pointed at this attempt's isolated agent directory, then hands the terminal to worker-start."""
    directory = infistar.run_directory(f"{row['checkpoint_id']}-{row['attempt']}-{uuid.uuid4().hex[:8]}")
    agent = directory / "agent"
    command = infistar.launch_command(agent, selected, overflow["omp"])
    create = _local("terminal", "create", "--worktree", "id:" + worktree_id,
                    "--title", "infistar " + row["checkpoint_id"][:8], "--command", command)
    print(f"write isolated OMP agent dir {shlex.quote(str(agent))} (0700, no secret)", flush=True)
    print(shlex.join(create), flush=True)
    if dry_run:
        return "<terminal-handle>", directory
    try:
        infistar.render(directory, overflow["key"], overflow["mapping"],
                        {"task": row["quota_task"], "item": row["item"], "role": row["role"], "attempt": row["attempt"],
                         "requested": row["model_requested"]},
                        scope={"worktree": path, "files": overflow["files"],
                               "checkpoint": _checkpoint_path(row["checkpoint_id"]), "task": row["quota_task"],
                               "dispatch": row["checkpoint_id"]})
    except infistar.InfistarError as exc:
        raise DispatchError(f"{exc}; no worker started") from exc
    terminal = _orca_result(_run(create)).get("terminal") or {}
    handle = terminal.get("handle")
    if not handle or terminal.get("worktreeId") != worktree_id or terminal.get("executionHostId") != "local":
        raise DispatchError("Orca did not confirm a local Infistar terminal in the worktree; no worker started", 7)
    wait = _local("terminal", "wait", "--terminal", handle, "--for", "tui-idle", "--timeout-ms", "120000")
    print(shlex.join(wait), flush=True)
    stuck = f"OMP in terminal {handle} did not become idle; no task was sent, close that terminal"
    try:
        idle = (_orca_result(_run(wait)).get("wait") or {}).get("satisfied")
    except DispatchError as exc:
        raise DispatchError(stuck, 7) from exc
    if idle is not True:
        raise DispatchError(stuck, 7)
    return handle, directory


def _start(flags, row, selected, spec=None, *, existing_worktree=None, dry_run=False, decision=None,
           repair_path=None, placement=(), claude_scope=None, overflow=None, predecessor=None):
    agent, model = _harness(selected)
    if infistar.is_infistar(selected) and (overflow is None or existing_worktree is None):
        raise DispatchError("Infistar starts only in its own terminal in an existing worktree; no worker started")
    if decision is not None:
        route_decision.consume(decision, dry_run=dry_run)
    if repair_path is not None and not dry_run:
        # Keep the claim even if Orca does not confirm the outcome of the launch.
        repair_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(repair_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            _repeated_repair(row["repair_round"])
    worktree_id = existing_worktree
    guard_worktree = nullcontext()
    if claude_scope is not None:
        worktree_id, path = _local_worktree(placement, existing_worktree, row, dry_run)
        placement = ["--worktree", "id:" + worktree_id]
        if existing_worktree is None:
            placement += ["--keep-open"]  # Orca new-worktree worker-start keeps its agent open by default.
            guard_worktree = _idle_worktree(worktree_id, path, dry_run, "infistar")   # created above: lock it too
        else:
            guard_worktree = _idle_worktree(worktree_id, path, dry_run, predecessor=predecessor)
    elif overflow is not None:
        worktree_id, path = _local_worktree(placement, existing_worktree, row, dry_run)
        if existing_worktree is None:
            placement = ["--worktree", "id:" + worktree_id]
            guard_worktree = _idle_worktree(worktree_id, path, dry_run, "infistar")
        else:
            guard_worktree = _idle_worktree(worktree_id, path, dry_run, "any", predecessor)
    elif existing_worktree is not None:
        guard_worktree = _idle_worktree(existing_worktree, Path(existing_worktree.partition("::")[2]), dry_run, "infistar",
                                        predecessor)
    run_directory = None
    with guard_worktree:
        launch = ["--agent", agent, "--model", model]
        if claude_scope is not None:
            _prepare_claude(path, row, claude_scope, dry_run)
        elif overflow is not None:
            handle, run_directory = _infistar_terminal(worktree_id, path, row, selected, overflow, dry_run)
            launch = ["--terminal", handle]
            row["model_evidence"] = "launch_command"  # Orca does not report the model of an existing terminal
        cmd = _local("orchestration", "worker-start", *placement, *flags(launch))
        # Orca Chat seeds a missing effort from its saved defaults, even for an OMP model with a :level suffix.
        if overflow is None and (agent == "omp" or (agent == "claude" and (
                decision is not None or row.get("auto_default") or row.get("auto_family_flip")))):
            cmd += ["--effort", routing.level_of(selected)]
        print(shlex.join(cmd), flush=True)
        if dry_run:
            return
        try:
            result = _run(cmd, spec)
            receipt = _orca_result(result, start=True)
            print(result.stdout, end="", flush=True)
            dispatch_id, task_id, state = receipt.get("dispatchId"), receipt.get("taskId"), receipt.get("state")
            if state not in ("ready", "starting", "outcome_unknown") or not all(
                    isinstance(value, str) and value for value in (dispatch_id, task_id)):
                raise DispatchError("Orca did not confirm a worker start; inspect its receipt before retrying", 7)
        except (DispatchError, OSError) as exc:
            if claude_scope is None:
                raise
            raise DispatchError(f"{exc}; Claude hook context {row['hook_context_id']} unmapped; "
                                "inspect Orca before retrying", 7) from exc
    effective = (receipt.get("launch") or {}).get("effective") or {}
    model_launched = selected if (effective.get("agent"), effective.get("model")) == (agent, model) else None
    if overflow is not None:
        # The launch command pins the model and the isolated config has no other; a contradicting receipt still wins.
        model_launched = selected if effective.get("model") in (None, model) else None
        try:
            infistar.attach(run_directory, dispatch_id, task_id)
        except OSError as exc:
            print(f"dispatch: could not record {dispatch_id} in {run_directory}: {exc}", file=sys.stderr)
    if worktree_id is None and model_launched:
        worktree_id = next((effect.get("id") for effect in receipt.get("effects") or ()
                            if isinstance(effect, dict) and effect.get("kind") == "worktree"
                            and effect.get("action") in ("created_child", "created_top_level")), None)
    if isinstance(worktree_id, str):
        repo, _, path = worktree_id.partition("::")
        if repo and Path(path).is_absolute():
            row.update(worktree_path=path, worktree_created=existing_worktree is None)
    try:
        ledger.append_record(dict(row, run_id=str(uuid.uuid4()), event_type="update", dispatch=dispatch_id,
                                  task=task_id, provider=common.provider_of(selected), selected=selected,
                                  ts=datetime.now(timezone.utc).isoformat(),
                                  model_launched=model_launched, model_actual="unknown", outcome="pending"))
    except (KeyError, OSError, ValueError, ledger.LedgerError) as exc:
        context = f"; Claude hook context {row['hook_context_id']} unmapped" if claude_scope is not None else ""
        raise DispatchError(f"worker start accepted; ledger write failed: {exc}{context}; do not retry blindly", 7) from exc
    if model_launched is None:
        raise DispatchError(f"Orca did not confirm the selected launch model for {dispatch_id}; inspect the dispatch", 7)
    if state != "ready":
        raise DispatchError(f"Orca recorded {dispatch_id} ({state}); inspect it, do not start it again", 7)


def _dispatch(args):
    profile, placement, existing = _preflight(args)
    existing_worktree = existing["id"] if existing is not None else None
    decision = split = None
    if args.decision is not None:
        rules = quota.load_rules()
        spec, route, decision = _approved_route(args, rules)
        task_input = route["task"]
    else:
        spec = args.spec_file.read_bytes().decode("utf-8")
        task_json = Path(args.task_json).read_text(encoding="utf-8")
        task_input = json.loads(task_json)
        if not isinstance(task_input, dict):
            raise ValueError("task must be a JSON object")
        rules = quota.load_rules()
        try:
            route = _route(args, task_json, task_input)
        except DispatchError as exc:
            split, route = exc, _context_flip(exc, rules)
    task, role, requested = route["task"], route["role"], route["selector"]
    family = rules["models"][route["choice"]]["family"]
    _harness(requested)
    if infistar.is_infistar(requested):
        # Refused before the gate: the table lanes it would ask about name Infistar, which only its last tier may choose.
        _refuse_table_infistar(args, existing)
    policy = common.load_json(Path(common.policy_dir()) / "providers.json")
    if split is None:                   # a GPT route that cannot hold the task is only asked about, never started
        _require_provider(profile, policy, role, requested, decision)
    checkpoint_id = str(uuid.uuid4())
    task_key = str(task.get("id") or checkpoint_id)
    lineage = model_route.task_lineage(task) or task_key
    round_number = model_route.repair_round(task)
    # A default lineage retains the task-ID claim format used before spec-hash claims.
    repair_path = _repair_path(args.profile, args.item, lineage, round_number) if round_number else None
    if repair_path is not None and os.path.lexists(repair_path):
        _repeated_repair(round_number)
    eligible = decision is None and _overflow_eligible(profile, policy, role)
    if eligible:
        # A task hold must still match when the same task is dispatched again: never key it on this attempt.
        task_key = model_route.task_lineage(task) or task_key
    overflow = None
    flip = {}
    try:
        # The question for a route that needs a split is asked read-only: if the answer is not a flip, nothing changed.
        claude = routing.flip_route(task, rules) if family == "gpt" else None
        selected, reason, override = _quota(role, family, requested, task_key, task.get("context_tokens"),
                                            boundary=True, dry_run=args.dry_run or split is not None, overflow=eligible,
                                            flip=claude["selector"] if claude else None)
    except DispatchError as exc:
        # Owner rule 238/e5028: GPT out for the week moves writer roles to Claude. An owner receipt names its own model,
        # and a handoff (mid-task) never changes family; the next dispatch routes from the table again. A task over the
        # GPT and Devin context limits flips too when the Claude route holds it; otherwise it still needs a split.
        # The gate waits after native and Devin, and keeps Infistar for the GPT model only when Claude is out too.
        flipped = routing.flip_route(task, rules) if exc.gpt_out and decision is None else None
        if flipped is None or not flipped["fallback_chain"]:
            if split is not None:
                raise split from None
            raise
        flip = {"auto_family_flip": True, "flipped_from": requested, "quota_evidence": exc.gpt_out}
        route = _flip_checked_route(args, task, rules)      # a pending owner approval stops here, exit 4
        requested, family = route["selector"], rules["models"][route["choice"]]["family"]
        _require_provider(profile, policy, role, requested)
        print(f"dispatch: GPT is out for the week; {role} runs on {requested} (auto_family_flip)", file=sys.stderr)
        selected, reason, override = _quota(role, family, requested, task_key, task.get("context_tokens"),
                                            boundary=True, dry_run=args.dry_run, overflow=eligible)
    else:
        if split is not None:           # the gate has no lane for a task the route cannot hold: never runnable
            raise split
    # Judged on the selector that would run, changed or not: a routing table can name Infistar from the start.
    if infistar.is_infistar(selected):
        if existing is None:
            # Owner e5113: a worktree dispatch creates skips the open-agent check; deferred, so never start one there.
            raise DispatchError(f"Infistar does not start in a new worktree (--worktree {args.worktree}; owner "
                                "e5113): create the worktree first and pass --worktree id:<worktree-id>; "
                                "no worker started")
        if infistar.is_infistar(requested):
            _refuse_table_infistar(args, existing)
        if not eligible:
            raise DispatchError("quota target is not in the approved model route")
        infistar.require_identity(profile, "id:" + existing["repoId"], existing)
        if task_key == checkpoint_id:
            raise DispatchError("Infistar needs a stable 'id' or 'lineage' in task.json, so that a failed request "
                                "holds the task; no worker started")
        files = json.loads(_scope_bytes(task_input, "Infistar"))["files_in_scope"]
        overflow = dict(_overflow_ready(selected, route["choice"], rules), files=files)
    elif selected != requested:
        if decision is not None:
            fallback = routing.selector_for(route["choice"], rules, "devin", routing.level_of(requested))
            if selected != fallback or routing.family_of(selected, rules) != family:
                raise route_decision.DecisionError("quota target is not the approved model on Devin")
        elif selected not in route["fallback_chain"] or (routing.family_of(selected, rules) != family and not (
                role == "chore" and any(entry.partition(":")[0] == selected.partition(":")[0]
                                        for entry in rules["chore_chain"]))):
            raise DispatchError("quota target is not in the approved model route")
    if selected != requested:
        _require_provider(profile, policy, role, selected, decision)
    claude_scope = _scope_bytes(task_input) if _harness(selected)[0] == "claude" else None
    if claude_scope is not None and existing is not None and existing.get("hostId") != "local":
        raise DispatchError("Claude hooks can only be installed in a local worktree")
    row = dict(dispatch_event="dispatch", company=args.profile, item=args.item, task=task_key, bot=profile["bot"], role=role,
               model_requested=requested, quota_task=task_key, lineage=lineage, context_tokens=task.get("context_tokens"),
               checkpoint_id=checkpoint_id, attempt=1, reason=reason, **override, **flip)
    if round_number:
        row["repair_round"] = round_number
    if eligible and "scope" in task_input:
        row["scope"] = task_input["scope"]  # a later handoff to Infistar applies the same list
    if decision is not None:
        row.update(decision_id=decision["id"], approver=decision["approver"], risk_flags=decision["risk_flags"])
        row.update({key: decision[key] for key in ("override_by", "owner_ref") if decision.get(key) is not None})
        if route["independence_waived_quota"]:
            row["independence_waived_quota"] = True
    else:
        row.update({key: route[key] for key in ("auto_default", "auto_default_reasons", "jev_choice", "risk_flags")
                    if key in route})
    _start(lambda launch: [*launch, "--item", str(args.item), "--spec-file", "-"],
           row, selected, _checkpoint_spec(spec, _checkpoint_path(checkpoint_id)), existing_worktree=existing_worktree,
           dry_run=args.dry_run, decision=decision, repair_path=repair_path, placement=placement,
           claude_scope=claude_scope, overflow=overflow)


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


def _handoff_hook_flags(old):
    context_id = old.get("hook_context_id")
    if not context_id:
        return []
    try:
        dir_fd = os.open(Path(common.HOME) / ".conductor", os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        try:
            info = os.fstat(dir_fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise OSError("untrusted hook-flags directory")
            fd = os.open("hook-flags.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
        with os.fdopen(fd, encoding="utf-8", errors="replace") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise OSError("untrusted hook-flags file")
            return sorted({row["flag"] for row in ledger.jsonl_records(handle)
                           if row.get("schema_version") == 1 and row.get("dispatch") == context_id
                           and row.get("task") == old["quota_task"] and isinstance(row.get("flag"), str)
                           and re.fullmatch(r"[a-z][a-z_]{0,63}", row["flag"])})
    except FileNotFoundError:
        return []
    except OSError as exc:
        print(f"dispatch: could not read Claude hook flags: {exc}", file=sys.stderr)
        return []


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
        raise common.ScopeError("old dispatch does not own the requested local worktree")
    profile = common.load_active_profile(old["company"])
    common.require_profile_repo(profile, "id:" + worktree["repoId"])

    def require_latest():
        latest = _show("orchestration", "dispatch-show", "--task", args.task).get("dispatch")
        if not latest or latest["id"] != args.dispatch:
            raise DispatchError("old dispatch is no longer the latest attempt; no replacement started", 7)

    require_latest()
    current = old["model_launched"]
    if infistar.is_infistar(current):
        infistar.require_profile(old["company"])
    rules = quota.load_rules()
    family = routing.family_of(current, rules)
    policy = common.load_json(Path(common.policy_dir()) / "providers.json")
    eligible = "decision_id" not in old and _overflow_eligible(profile, policy, old["role"])
    selected, reason, override = _quota(old["role"], family, current, old["quota_task"], old["context_tokens"],
                                        rate_limited=args.rate_limited,
                                        overflow=eligible or infistar.is_infistar(current))
    key = routing.model_key(current, rules, family)
    allowed = []
    if key:
        level = routing.level_of(current)
        allowed = [routing.selector_for(key, rules, "devin", level)]
        if eligible:
            allowed.append(infistar.selector(key, infistar.load_map(rules), level))
    if family not in ("claude", "gpt") or selected == current or selected not in allowed:
        raise DispatchError("no same-model Devin handoff authorized by quota; old worker was not stopped", WAIT)
    _require_provider(profile, policy, old["role"], selected)
    overflow = None
    exiting = (ctx.get("assigneePaneKey"), ctx.get("processIncarnation"))
    if infistar.is_infistar(selected):
        if not eligible:
            raise DispatchError("quota target is not in the approved model route; old worker was not stopped")
        infistar.require_identity(profile, "id:" + worktree["repoId"], worktree)
        if old["quota_task"] == old.get("checkpoint_id"):
            raise DispatchError("the task has no stable id or lineage, so Infistar cannot hold it; old worker was not stopped")
        files = json.loads(_scope_bytes(old, "Infistar"))["files_in_scope"]
        overflow = dict(_overflow_ready(selected, key, rules), files=files)
    if overflow is not None or infistar.used_in(worktree_id.partition("::")[2]):
        # Asked before the stop, so a second writer never costs the predecessor; asked again under the lock.
        if _open_writers(_show("agent", "list", "--worktree", "id:" + worktree_id), True, exiting):
            raise DispatchError("another agent is open in the worktree; old worker was not stopped")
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
    row = dict(dispatch_event="handoff", company=old["company"], bot=profile["bot"], item=old["item"], task=args.task,
               role=old["role"], model_requested=current, quota_task=old["quota_task"],
               lineage=old.get("lineage", old["quota_task"]),
               context_tokens=old["context_tokens"], checkpoint_id=old["checkpoint_id"], attempt=old["attempt"] + 1,
               retry_of=args.dispatch, from_model=current, to_model=selected, reason=reason, sha=sha, **override)
    fields = ("decision_id", "approver", "risk_flags", "override_by", "owner_ref", "auto_default", "auto_default_reasons",
              "jev_choice", "repair_round", "independence_waived_quota", "auto_family_flip", "flipped_from",
              "quota_evidence", "scope")
    row.update({key: old[key] for key in fields if key in old})
    if hook_flags := _handoff_hook_flags(old):
        row["flags"] = hook_flags  # These describe retry_of, not the replacement OMP process.
    # Orca forbids --task with --spec-file. The original spec tells the retry
    # to load the checkpoint we just installed, preserving the Task and Run.
    _start(lambda launch: ["--task", args.task, "--run", ctx["runId"], "--retry-of", args.dispatch,
                           "--worktree", "id:" + worktree_id, *launch], row, selected,
           existing_worktree=worktree_id, overflow=overflow, predecessor=exiting)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    handoff = argv[:1] == ["handoff"]
    parser = argparse.ArgumentParser(prog="dispatch handoff" if handoff else "dispatch", description=__doc__)
    parser.add_argument("--worktree", required=handoff, default="new-child")
    if handoff:
        parser.add_argument("--dispatch", required=True)
        parser.add_argument("--task", required=True)
        parser.add_argument("--checkpoint", required=True, type=Path)
        parser.add_argument("--rate-limited", action="store_true", help="the current provider returned 429 / usage limit")
    else:
        parser.add_argument("--profile", required=True)
        parser.add_argument("--item", required=True, type=int)
        parser.add_argument("--task-json", required=True)
        parser.add_argument("--spec-file", required=True, type=Path)
        parser.add_argument("--repo", required=True)
        parser.add_argument("--decision", help="apply an unused human decision on the audited Jev route")
        parser.add_argument("--selector", help="with --decision, assert the expected approved selector")
        parser.add_argument("--dry-run", action="store_true", help="preview without starting a worker or persisting state")
    parser.epilog = ("Exit 0: ready or successful dry run; 2: input or gate error; 3: no quota usage; "
                     "4: follow the approval diagnostic; 5: wait; 6: exhausted; "
                     "7: inspect Orca receipt, do not repeat blindly; 9: route decision refused; 10: scope refused; "
                     "11: needs_split (no route fits the task context).")
    args = parser.parse_args(argv[1:] if handoff else argv)
    if not handoff and args.selector is not None and args.decision is None:
        parser.error("--selector requires --decision")
    try:
        if not handoff and args.item < 1:
            raise DispatchError("item must be positive")
        (_handoff if handoff else _dispatch)(args)
    except route_decision.DecisionError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        return route_decision.REFUSED
    except common.ScopeError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        if not handoff:
            _scope_owner_report(args, exc)
        return exc.exit_code
    except (OSError, ValueError, KeyError, TypeError, quota.GateError, model_route.RouteRefused, DispatchError) as exc:
        if isinstance(exc, DispatchError) and exc.output:
            print(exc.output, end="")
        print(f"dispatch: {exc}", file=sys.stderr)
        return exc.code if isinstance(exc, DispatchError) else 2
    return 0
