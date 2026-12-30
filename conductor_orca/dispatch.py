"""Bot entry point for a locally supervised, quota-gated Orca dispatch."""
import argparse
from contextlib import closing, contextmanager, nullcontext, suppress
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import uuid

from . import common, devin, ledger, model_route, quota, recall, route_decision, routing
from .disk_gc_references import HOME_PREFIX, PATHS

BIN = Path(__file__).resolve().parents[1] / "bin"
CLAUDE_WRITERS = frozenset(("implement", "debug", "mechanical", "chore"))
NO_USAGE, ESCALATE, WAIT, EXHAUSTED = 3, 4, 5, 6
# Fence second-resolution Orca timestamps and small wall-clock differences.
CLAIM_CLOCK_SKEW_NS = 2_000_000_000
# Orca dispatch_contexts statuses that settle an attempt, worker states that settle its worker, and
# worker states whose launch is still unresolved.
ENDED_DISPATCH = frozenset(("completed", "failed", "circuit_broken"))
SETTLED_WORKER = frozenset(("succeeded", "failed", "stopped", "abandoned", "unsupervised"))
UNSETTLED_LAUNCH = frozenset(("starting", "outcome_unknown"))
# worker-show dispatch statuses after which the attempt can no longer launch.
TERMINAL_DISPATCH = ENDED_DISPATCH | {"cancelled"}
_UNMATERIALIZED_RESOURCE = {"state": "absent", "reason": "not_materialized"}
# The macOS loopback canary asserts the executable and the overlay/argv contract.
# A version string alone does not distinguish different builds of the adapter.
_EXACT_PLATFORM = ("darwin", "arm64")
_EXACT_OMP_VERSION = "19.6.0"
_EXACT_OMP_PROFILE = "pixelforge-exact-298"
_EXACT_OMP_SHA = "7766357b8afc38f3954371b4f873aad4cab09b85c441713bada035c3ad37e453"
_EXACT_RETRY = {"enabled": False, "maxRetries": 0, "modelFallback": False, "usageAwareFallback": False,
                "rateLimitWalksChain": False, "waitForUsageReset": False}
_EXACT_MODEL, _EXACT_EFFORT = route_decision.EXACT_SELECTOR.split(":")
_EXACT_SETTINGS = {
    "retry": {**_EXACT_RETRY, "fallbackChains": {}},
    "enabledModels": [_EXACT_MODEL], "disabledProviders": ["openai"], "setupVersion": 3,
    "startup": {"setupWizard": False},
    "autoResume": False, "externalThinking": False, "magicKeywords": {"ultrathink": False},
    "plan": {"defaultOnStartup": False}, "goal": {"enabled": False},
    "compaction": {"enabled": False}, "composer": {"predictions": False}, "recap": {"enabled": False},
    "memories": {"enabled": False}, "update": {"auto": False}, "dev": {"autoqa": False},
    "providers": {"cacheWarming": "off", "openaiWebsockets": "off", "openaiResponsesWebsockets": False},
    "title": {"refreshOnReplan": False, "refreshAfterPrompts": 0}
}
_EXACT_OVERLAY = (json.dumps(_EXACT_SETTINGS, sort_keys=True, separators=(",", ":")) + "\n").encode()
_EXACT_FLAGS = ("--model", _EXACT_MODEL, "--thinking", _EXACT_EFFORT, "--models", _EXACT_MODEL,
                "--no-prewalk", "--no-extensions", "--no-tools", "--tools", "read,grep,glob,bash,edit,write",
                "--no-title", "--offline", "--no-judge", "--no-spotlight")
_EXACT_CONTRACT_SHA = "fe74999ec38220144f919904b2630ac7217a5d1cb19c76f5cd662572d43383d0"
_PLAN_LANE = "plan-astra63"
_RUN_LANE = "standing-run"      # an OMP run under standing_run_approval: the native process, so OMP cannot change its model
_RESUME_LANE = "repair-resume"
_RUN_START_MARGIN = 120         # seconds a standing run approval must still have when a start is prepared
_NATIVE_OMP_SETTINGS = {
    "retry": {"modelFallback": False, "usageAwareFallback": False, "rateLimitWalksChain": False},
    "autoResume": False, "update": {"auto": False},
}


class DispatchError(Exception):
    def __init__(self, message, code=2, gpt_out=None, route=None, output=None):
        super().__init__(message)
        self.code = code
        self.gpt_out = gpt_out      # quota-gate's evidence that a waiting GPT writer step has no GPT quota this week
        self.route = route          # the model-route answer behind a needs_split
        self.output = output        # printed on stdout when the error ends the run


class NotStarted(DispatchError):
    """A stop before worker-start: no worker has the brief, and a terminal that exists is ours to close."""


class StartAccepted(DispatchError):
    """Orca accepted the worker, but the start is not clean: inspect that dispatch, it is not a refusal."""


def _run(cmd, spec=None, env=None):
    return subprocess.run(cmd, input=spec, stdin=subprocess.DEVNULL if spec is None else None,
                          stdout=subprocess.PIPE, text=True, env=env)


def _local(group, verb, *args):
    return [os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca", group, verb,
            "--environment", "local", *args, "--json", *(["--full"] if group == "orchestration" else [])]


def _orca_result(result, *, start=False, envelope=False):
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
    return value if envelope else value["result"]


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


def _route(args, task_json, task, profile, rules, repo):
    if args.dry_run:
        route = _preview_route(args, task, rules)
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
    if status == ESCALATE and (standing := route_decision.standing_review_approval(
            profile.get("standing_review_approval"), route, rules)):
        return route, standing, None
    if status == ESCALATE and (approved := route_decision.standing_run_approval(
            profile.get("standing_run_approval"), route, args.item, repo, rules, args.profile)):
        return route, None, approved
    if status == ESCALATE and (approved := route_decision.standing_repair_approval(
            profile.get("standing_repair_approval"), route, args.item, repo, rules, args.profile)):
        return route, None, approved
    return _accept_route(route, status, output), None, None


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
           weekly_error=False, failed_id=None, allow_devin_share=True, pin_current=False, running_id=None,
           native_only=False, resume=False):
    cmd = [BIN / "quota-gate", "--role", role, "--family", family, "--current", current, "--task", task, "--no-notify"]
    if resume:
        cmd += ["--verbose"]
    if context is not None:
        cmd += ["--context-tokens", str(context)]
    if boundary:
        cmd += ["--boundary"]
    if not allow_devin_share:
        cmd += ["--no-devin-share"]
    if native_only:
        cmd += ["--native-only"]
    if pin_current:
        cmd += ["--pin-current"]
    if rate_limited:
        cmd += ["--rate-limited"]
    if weekly_error:
        cmd += ["--weekly-exhausted"]
        if failed_id is not None:
            cmd += ["--credential-id", str(failed_id)]
    if running_id is not None:
        cmd += ["--running-credential", str(running_id)]
    if dry_run:
        cmd += ["--dry-run"]
    result = _run(cmd, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1") if dry_run else None)
    if result.returncode == 3:
        raise DispatchError("quota usage unavailable", NO_USAGE)
    if result.returncode:
        raise DispatchError(f"quota-gate failed (exit {result.returncode})")
    decision = json.loads(result.stdout)
    if (decision["schema"], decision["role"], decision["family"], decision["current"]) != (1, role, family, current):
        raise DispatchError("quota-gate returned a decision for a different route")
    stale = decision.get("devin_stale_credentials") or []
    if stale and all(devin.credential_id(cid) is not None for cid in stale):
        print("dispatch: devin_stale_credentials: " + ", ".join(map(str, stale)), file=sys.stderr)
    action = decision["action"]
    if running_id is not None:
        if decision.get("devin_stop") != running_id:
            raise DispatchError("running Devin credential did not report a hard stop; worker was not stopped", WAIT)
        selected = decision["target"] or current
        if action in ("wait", "exhausted") or (common.provider_of(selected) == "devin" and (
                stale or decision.get("devin_retry_safe") is not True)):
            return None, devin.SEAT_STOPPED, {}
        return selected, devin.SEAT_STOPPED, {
            key: decision[key] for key in ("reserve_override",) if key in decision
        }
    if action in ("wait", "exhausted"):
        resets = ", ".join(f"{name}={pool['reset_at'] or 'unknown'}" for name, pool in decision["pools"].items())
        raise DispatchError(f"quota {action}: {decision['reason']}; weekly reset: {resets or 'unknown'}",
                            WAIT if action == "wait" else EXHAUSTED, decision.get("gpt_out"))
    if action not in ("continue", "handoff", "rotate_day") or (action == "handoff" and not decision["target"]):
        raise DispatchError("quota-gate returned no runnable selector")
    if resume and (action != "continue" or decision["target"] not in (None, current)
                   or _field(decision, "detail", "pool") != common.provider_of(current)
                   or not _field(decision, "detail", "account")):
        raise DispatchError("quota wait: the exact native selector needs proven quota without a rotation or alternate", WAIT)
    if weekly_error and decision.get("devin_retry_safe") is not True:
        raise DispatchError("quota wait: weekly_exhausted; OMP could still select an exhausted or unproven credential",
                            WAIT)
    if stale and common.provider_of(decision["target"] or current) == "devin":
        raise DispatchError("quota wait: OMP can still select an unmeasured or ineligible Devin credential; see devin_stale_credentials",
                            WAIT)
    evidence = {key: decision[key] for key in ("reserve_override", "devin_stale_credentials") if key in decision}
    return decision["target"] or current, devin.WEEKLY_EXHAUSTED if weekly_error else decision["reason"], evidence


def _harness(selector):
    if ":" not in selector:
        selector = f"{selector}:{routing.level_of(selector)}"
    if not re.fullmatch(route_decision.SELECTOR_PATTERN, selector):
        raise DispatchError("expected a provider/model selector with optional :level")
    provider, model = selector.split("/", 1)
    if provider == "anthropic" and model.startswith("claude-"):
        return "claude", model.split(":", 1)[0]
    if provider in ("openai-codex", "devin", "minimax-code"):
        return "omp", selector
    raise DispatchError(f"unsupported subscription provider: {provider}")


def _provider_refusal(profile, policy, role, provider):
    if provider not in (profile.get("providers_allowed") or ()):
        return f"profile {profile['company']} does not allow {provider}"
    capability = (policy.get("providers") or {}).get(provider) or {}
    allowed = capability.get("allowed_roles")
    if not isinstance(allowed, list) or role not in allowed:
        return f"{provider} is not allowed for role {role}"
    return None


def _require_provider(profile, policy, role, selected, decision=None):
    if not (message := _provider_refusal(profile, policy, role, common.provider_of(selected))):
        return
    if decision is not None:
        raise route_decision.DecisionError(message)
    raise DispatchError(f"{message}; correct the provider policy or requested route")


def _preflight(args):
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
    task, flags = {}, set()
    try:
        task_path = Path(args.task_json)
        if task_path.is_file() and isinstance(candidate := common.load_json(task_path), dict):
            flags = model_route.task_owner_flags(candidate, quota.load_rules())
            model_route.task_lineage(candidate)
            task = candidate  # Only valid input can narrow the diagnostic history.
    except (OSError, ValueError):
        pass  # Bad diagnostic input cannot replace the scope refusal.
    try:
        _, history, _, _ = model_route.audit_history(task, args.profile, args.item)
        flags.update(model_route.OWNER_FLAGS.intersection(history))
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        pass
    if flags:
        print(json.dumps({"refusal_reasons": ["scope_refused"], "error": str(error), "escalate_to": None,
                          "escalation_reasons": sorted(flags), "approval_exit": ESCALATE,
                          "approval_instructions": "After correcting scope, use a valid scoped receipt or "
                                                   + model_route.OWNER_INSTRUCTIONS}))


def _approved_route(args, rules):
    try:
        task, spec, binding = route_decision.snapshot(
            args.task_json, args.spec_file, args.profile, args.item, args.repo, args.worktree)
        decision = route_decision.load(args.decision, task, binding, args.selector, rules)
        selected, role = decision["selector"], task["role"]
        _harness(selected)
        key, waived = route_decision.route_model(task, selected, decision.get("route_lane"), rules)
        if key is None:
            return spec, {"task": task, "role": role, "selector": selected, "exact_override": True}, decision
    except (DispatchError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise route_decision.DecisionError(str(exc)) from exc
    return spec, {"task": task, "role": role, "selector": selected, "choice": key, "independence_waived_quota": waived}, decision


def _checkpoint_path(checkpoint_id):
    return Path(common.ledger_path()).resolve().parent / "checkpoints" / (str(uuid.UUID(checkpoint_id)) + ".md")


def _scratch_path(checkpoint_id):
    return model_route.state_directory().resolve() / "claude-dispatch" / checkpoint_id / "scratch"


def _unowned_storage(spec):
    home = Path(common.HOME)
    state = home / ".conductor"
    checkpoints, scratch = state / "checkpoints", state / "scratch"
    for match in PATHS.finditer(spec):
        token = (match["path"] or match[0].rstrip(".!?*…“”‘’—–。！？")).replace(r"\ ", " ")
        path = Path(os.path.normpath(HOME_PREFIX.sub(lambda _: str(home), token)))
        if not (path.is_relative_to(scratch) or path.is_relative_to(checkpoints)):
            continue
        try:
            if (path.name == "input" and path.is_dir()) or (
                    "input" in path.parts and any(p.name == "input" and p.is_relative_to(state) and p.is_dir()
                                                  for p in path.parents)):
                continue
        except (OSError, ValueError):
            pass
        if not token.endswith("/"):
            if path.parent == checkpoints and re.fullmatch(
                    r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}\.md", path.name):
                continue
            try:
                if stat.S_ISREG(path.lstat().st_mode):
                    continue
            except (OSError, ValueError):
                pass
        return True
    return False


def _checkpoint_spec(spec, path, scratch, evidence):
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

## Thư mục tạm của lượt này
Đặt mọi bản clone, build, thư viện cài đặt, ảnh và log trong `{scratch}`.
`disk-gc sweep` có thể dọn dữ liệu tạm khi chính sách lưu giữ cho phép và cả thư mục
đã yên ít nhất 7 ngày. Thứ cần giữ thì commit, đính kèm vào việc hoặc ghi vào checkpoint.
Không tạo thư mục trong `~/.conductor/checkpoints` hay `~/.conductor/scratch`.
""" + evidence


def _repeated_repair(round_number):
    raise DispatchError(f"repair round {round_number} already claimed; inspect its dispatch, do not start it again", 7)


@contextmanager
def _repair_lock(directory, mode):
    # Starts may prepare different rounds in parallel; recovery needs a stable view across them.
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DispatchError("repair-round state is locked by another operation", 7) from exc
        yield fd
    finally:
        os.close(fd)


def _require_standing_repair_predecessor(row):
    try:
        route_decision.verify_standing_repair_predecessor(row)
    except route_decision.DecisionError as exc:
        raise DispatchError(f"no worker started; {exc}", ESCALATE) from exc


@contextmanager
def _plan_lineage_lock(row):
    """Plan rounds of one lineage claim one at a time: each round has its own claim file, so that file alone cannot
    stop two different rounds that were both checked before either was claimed."""
    if row["role"] != "plan":
        yield
        return
    path = model_route.repair_path(row["company"], row["item"], row["lineage"], 0, "plan").with_suffix(".lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def _reserve_repair(path, row, decision, *, dry_run=False):
    extended = path is not None and row["repair_round"] > model_route.MAX_REPAIR_ROUNDS
    standing = extended and row.get("standing_repair_approval") is not None
    if path is None or dry_run:
        if standing:
            _require_standing_repair_predecessor(row)
        yield lambda keep=True: None
        return
    retained = False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _repair_lock(path.parent, fcntl.LOCK_SH) as directory:
        if standing:
            _require_standing_repair_predecessor(row)
        with _plan_lineage_lock(row):
            if extended and not standing:
                route_decision.verify_repair_predecessor(decision)
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                _repeated_repair(row["repair_round"])
        try:
            with os.fdopen(fd, "wb") as handle:
                # Mark a reservation as preflight, then bind the task durably before launch is possible.
                handle.write(model_route.REPAIR_PREFLIGHT)
                handle.flush()
                os.fsync(handle.fileno())
                os.fsync(directory)

                def retain(keep=True):
                    nonlocal retained
                    if not keep:
                        retained = False
                        return
                    handle.seek(0)
                    handle.write((json.dumps({"task": row["quota_task"]}) + "\n").encode("utf-8"))
                    handle.truncate()
                    handle.flush()
                    os.fsync(handle.fileno())
                    retained = True

                yield retain
        finally:
            if not retained:
                path.unlink()


def _prove_original_worktree(proof, *, preflight):
    """Bind the target to the original preflight trace; only v2 preflight can recover a create."""
    error = "original dispatch log does not prove the recovery worktree and that setup stopped before worker-start"
    value = proof.get("dispatch_log")
    if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_file():
        raise DispatchError(error, 7)
    target = None
    try:
        with open(value, encoding="utf-8") as log:
            for line in log:
                try:
                    argv = shlex.split(line)
                except ValueError:
                    continue  # Not one of the command traces printed by dispatch.
                if argv[1:3] == ["orchestration", "worker-start"]:
                    raise DispatchError(error, 7)
                if argv[1:3] == ["worktree", "create"]:
                    if (not preflight or target is not None or argv[3:6] != ["--environment", "local", "--name"]
                            or argv[7:8] != ["--repo"] or argv[9:] not in (["--json"], ["--no-parent", "--json"])
                            or not re.fullmatch(r"id:[^\s:]+", argv[8])
                            or not re.fullmatch(r"conductor-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", argv[6])):
                        raise DispatchError(error, 7)
                    target = argv[8], "name:" + argv[6]
                if argv[1:3] == ["agent", "list"]:
                    worktree = proof["worktree"]
                    if (target is not None or worktree is None
                            or argv[3:] != ["--environment", "local", "--worktree", worktree, "--json"]):
                        raise DispatchError(error, 7)
                    target = worktree.split("::", 1)[0], worktree
    except (OSError, UnicodeError) as exc:
        raise DispatchError(error, 7) from exc
    if target is None:
        raise DispatchError(error, 7)
    return target


def _recovery_worktree(repo, selector, worktree):
    if selector.startswith("name:"):
        result = _run(_local("worktree", "show", "--worktree", selector))
        if result.returncode:
            try:
                reply = json.loads(result.stdout)
            except ValueError:
                reply = None
            if (worktree is None and _field(reply, "ok") is False
                    and _field(reply, "error", "code") == "selector_not_found"
                    and _field(reply, "error", "data", "selector") == selector):
                return None
        shown = _orca_result(result)
    else:
        shown = _show("worktree", "show", "--worktree", selector)
    current = shown.get("worktree") or {}
    if (worktree is None or current.get("hostId") != "local" or current.get("id") != worktree[3:]
            or current.get("repoId") != repo[3:]):
        raise DispatchError("Orca did not confirm the evidence worktree is local and in scope", 7)
    return worktree.split("::", 1)[1]


def _before_claim(value, cutoff, *, sqlite_utc=False):
    if not isinstance(value, str):
        return False
    if sqlite_utc and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
        value += "+00:00"  # Orca writes creation and launch times with SQLite datetime('now').
    try:
        at = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return False
    return at.tzinfo is not None and at < cutoff


def _field(value, *keys):
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _worktree_ids(*values):
    return {value for value in values if isinstance(value, str) and value}


def _inventory_show(inventory, verb, *args):
    inventory["calls"][verb] += 1
    return _show("orchestration", verb, *args)


def _retained_dispatch(worker, records, inventory):
    # worker-list carries no timestamps. Read the retained dispatch record of the Task (one call per Task),
    # but never substitute a different (later) attempt.
    dispatch_id, task_id = worker.get("dispatchId"), worker.get("taskId")
    if not all(isinstance(value, str) and value for value in (dispatch_id, task_id)):
        return None
    if task_id not in records:
        try:
            records[task_id] = _inventory_show(inventory, "dispatch-show", "--task", task_id).get("dispatch")
        except DispatchError:
            records[task_id] = None  # Unproven: the caller falls back to worker-show or refuses.
    record = records[task_id]
    return record if isinstance(record, dict) and (record.get("id"), record.get("task_id")) == (dispatch_id, task_id) else None


def _launched_before_claim(worker, record, cutoff):
    # A dispatch created before the claim can still start after it: require its launch time, not its creation.
    return (record is not None and worker.get("workerState") not in UNSETTLED_LAUNCH
            and _before_claim(record.get("created_at"), cutoff, sqlite_utc=True)
            and _before_claim(record.get("dispatched_at"), cutoff, sqlite_utc=True))


def _ended_before_claim(worker, record, cutoff):
    # Only a settled attempt whose retained record completed before the claim window cannot have launched in it.
    dispatched = None if record is None else record.get("dispatched_at")
    return (worker.get("dispatchStatus") in ENDED_DISPATCH and worker.get("workerState") in SETTLED_WORKER
            and record is not None and record.get("status") in ENDED_DISPATCH
            and _before_claim(record.get("created_at"), cutoff, sqlite_utc=True)
            and _before_claim(record.get("completed_at"), cutoff)
            and (dispatched is None or _before_claim(dispatched, cutoff, sqlite_utc=True)))


def _ever_bound(value):
    # Only Orca's exact unmaterialized resource marker is not a recorded binding.
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "resource" and item == _UNMATERIALIZED_RESOURCE:
                continue
            if (item is not None and (key.lower().endswith("worktreeid")
                                      or key in ("resource", "terminalResource", "workspace"))
                    or _ever_bound(item)):
                return True
        return False
    return isinstance(value, list) and any(_ever_bound(item) for item in value)


def _shown_ended_unbound(shown, dispatch, worker_state, cutoff):
    # worker-show writes createdAt/dispatchedAt with SQLite datetime('now'): UTC without a zone. Measured on live
    # ctx_8ce29a77255e: createdAt and dispatchedAt "2026-12-07 04:31:27", completedAt "2026-12-07T04:31:27.309Z",
    # one instant. Only those two fields accept that form; completedAt must carry its zone.
    status = dispatch.get("status")
    dispatched = dispatch.get("dispatchedAt")
    return (isinstance(status, str) and status in TERMINAL_DISPATCH and worker_state in SETTLED_WORKER
            and _before_claim(dispatch.get("createdAt"), cutoff, sqlite_utc=True)
            and (dispatched is None or _before_claim(dispatched, cutoff, sqlite_utc=True))
            and _before_claim(dispatch.get("completedAt"), cutoff) and not _ever_bound(shown))


def _shown_worktrees(worker, worktree_id, cutoff, inventory):
    # Returns the worktrees Orca binds the dispatch to, or None when it ended before the claim window without
    # ever getting a worktree. Anything else fails closed.
    dispatch_id, task_id = worker.get("dispatchId"), worker.get("taskId")
    error = DispatchError(f"Orca returned a dispatch without a verifiable worktree ({dispatch_id})", 7)
    if not all(isinstance(value, str) and value for value in (dispatch_id, task_id)):
        raise error
    inventory["checked"].append(dispatch_id)
    try:
        shown = _inventory_show(inventory, "worker-show", "--dispatch", dispatch_id)
    except DispatchError as exc:
        raise error from exc
    dispatch, details = shown.get("dispatch"), shown.get("worker")
    if (not isinstance(dispatch, dict) or not isinstance(details, dict)
            or (dispatch.get("id"), dispatch.get("taskId"), details.get("dispatchId"))
            != (dispatch_id, task_id, dispatch_id)):
        raise error
    state = details.get("state")
    if not isinstance(state, str) or (state != "ready" and state not in SETTLED_WORKER):
        raise error
    locations = _worktree_ids(details.get("worktreeId"), _field(shown, "projection", "workspace", "id"),
                              _field(shown, "terminalResource", "worktreeId"))
    if locations:
        # The retained record alone cannot override a late or unproven launch reported by worker-show.
        if worktree_id in locations and not (
                _before_claim(dispatch.get("createdAt"), cutoff, sqlite_utc=True)
                and _before_claim(dispatch.get("dispatchedAt"), cutoff, sqlite_utc=True)):
            raise DispatchError("Orca lists a dispatch in the recovery worktree", 7)
        return locations
    if _shown_ended_unbound(shown, dispatch, state, cutoff):
        return None
    raise error


def _no_orca_launch(worktree, cutoff):
    worktree_id = None
    if worktree is not None:
        agents = _show("agent", "list", "--worktree", worktree)
        if agents.get("truncated") is not False or not isinstance(agents.get("agents"), list) or agents["agents"]:
            raise DispatchError("agent inventory is incomplete or reports an agent in the recovery worktree", 7)
        worktree_id = worktree[3:]
    cursor, seen, records = None, set(), {}
    inventory = {"rows": 0, "skipped": [], "checked": [],
                 "calls": {"worker-list": 0, "dispatch-show": 0, "worker-show": 0}}
    while True:
        result = _inventory_show(inventory, "worker-list", "--limit", "100", *(("--cursor", cursor) if cursor else ()))
        if (result.get("scope") or {}).get("source") != "all":
            raise DispatchError("Orca worker-list scope is not all Runs; use an unbound local shell", 7)
        if (not isinstance(result.get("workers"), list) or result.get("partialHostErrors")
                or not all(isinstance(worker, dict) for worker in result["workers"])):
            raise DispatchError("Orca dispatch inventory is incomplete", 7)
        inventory["rows"] += len(result["workers"])
        for worker in result["workers"]:
            locations = _worktree_ids(worker.get("worktreeId"), _field(worker, "resource", "worktreeId"),
                                      _field(worker, "projection", "workspace", "id"))
            if not locations:
                if not _ended_before_claim(worker, _retained_dispatch(worker, records, inventory), cutoff):
                    locations = _shown_worktrees(worker, worktree_id, cutoff, inventory)
                if not locations:
                    inventory["skipped"].append(worker["dispatchId"])
                    continue
            if worktree_id in locations and not _launched_before_claim(
                    worker, _retained_dispatch(worker, records, inventory), cutoff):
                raise DispatchError("Orca lists a dispatch in the recovery worktree", 7)
        page = result.get("page") or {}
        if page.get("hasMore") is False:
            return inventory
        cursor = page.get("nextCursor")
        if page.get("hasMore") is not True or not isinstance(cursor, str) or not cursor or cursor in seen:
            raise DispatchError("Orca dispatch inventory pagination is incomplete", 7)
        seen.add(cursor)


def _no_ledger_launch(path, proof, worktree_path, cutoff):
    with open(path, encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH)
        for line in handle:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise DispatchError("ledger contains a non-object row", 7)
            same_item = row.get("company") == proof["profile"] and str(row.get("item")) == str(proof["item"])
            same_lineage = (row.get("lineage") == proof["lineage"]
                            or row.get("quota_task", row.get("task")) == proof["task"])
            # The same repair blocks at any time and in any worktree; another dispatch in this
            # worktree blocks unless it is proven earlier than the claim.
            if row.get("dispatch") and ((same_item and same_lineage and row.get("repair_round") == proof["round"]
                                         and row.get("role") != "plan")    # plan rounds have their own claims
                                        or (worktree_path is not None and row.get("worktree_path") == worktree_path
                                            and not _before_claim(row.get("ts"), cutoff))):
                raise DispatchError("ledger contains a dispatch for this repair or worktree", 7)


def _recover_claim(args):
    if not (args.round >= 1 and args.lineage.strip() and args.task.strip()):
        raise DispatchError("recovery requires a valid repair round, lineage and task")
    preflight = args.round > model_route.MAX_REPAIR_ROUNDS
    profile = common.load_active_profile(args.profile)
    binding = {key: getattr(args, key) for key in ("profile", "item", "lineage", "task", "round")}
    encoded = args.evidence.read_bytes()
    try:
        proof = json.loads(encoded)
        if (not isinstance(proof, dict) or any(type(proof.get(k)) is not type(v) or proof[k] != v for k, v in binding.items())
                or proof.get("worker_start_invoked") is not False or type(proof.get("claim_mtime_ns")) is not int
                or not isinstance(proof.get("proof"), str) or not proof["proof"].strip()):
            raise ValueError
        worktree = proof["worktree"]
        if not (preflight and worktree is None) and (
                not isinstance(worktree, str) or not re.fullmatch(r"id:[^:]+::/.*", worktree)):
            raise ValueError
    except (ValueError, KeyError) as exc:
        raise DispatchError("invalid no-start evidence: bind the exact tuple, claim mtime, local worktree and proof") from exc
    path = model_route.repair_path(args.profile, args.item, args.lineage, args.round)
    ledger_path = common.ledger_path()
    with _repair_lock(path.parent, fcntl.LOCK_EX) as directory:
        if args.round >= model_route.MAX_REPAIR_ROUNDS and os.path.lexists(
                model_route.repair_path(args.profile, args.item, args.lineage, args.round + 1)):
            raise DispatchError("cannot recover the predecessor of a claimed owner-approved repair round", 7)
        original = path.lstat()
        marker = model_route.REPAIR_PREFLIGHT if preflight else b""
        if not (stat.S_ISREG(original.st_mode) and original.st_size == len(marker)
                and original.st_uid == os.geteuid() and stat.S_IMODE(original.st_mode) == 0o600
                and original.st_mtime_ns == proof["claim_mtime_ns"]
                and (not preflight or path.read_bytes() == marker)):
            kind = "an unstarted preflight" if preflight else "the empty legacy"
            raise DispatchError(f"claim is not {kind} claim bound to the evidence", 7)
        if preflight:
            route_decision._previous_repair_claim(dict(binding, repair_round=args.round))
        repo, selector = _prove_original_worktree(proof, preflight=preflight)
        common.require_profile_repo(profile, repo)
        cutoff = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(
            microseconds=(original.st_mtime_ns - CLAIM_CLOCK_SKEW_NS) // 1000)
        worktree_path = _recovery_worktree(repo, selector, worktree)
        _no_ledger_launch(ledger_path, proof, worktree_path, cutoff)
        inventory = _no_orca_launch(worktree, cutoff)
        output = dict(binding, action="would_release", worktree=worktree, claim=str(path),
                      claim_mtime_ns=original.st_mtime_ns, evidence_sha256=sha256(encoded).hexdigest(),
                      orca_inventory=inventory)
        if args.apply:
            event_id = str(uuid.uuid4())
            backup = path.with_name(f"{path.name}.recovered-{event_id}")
            os.link(path, backup, follow_symlinks=False)  # Keep the original inode and timestamp.
            os.fsync(directory)
            target = {} if worktree is None else dict(worktree_path=worktree_path, worktree_id=worktree)
            ledger.append_record(dict(run_id=event_id, event_type="update", dispatch_event="claim_recovery",
                                      ts=datetime.now(timezone.utc).isoformat(), company=args.profile, bot=profile["bot"],
                                      item=args.item, task=args.task, quota_task=args.task, lineage=args.lineage,
                                      repair_round=args.round, dispatch=None, role="implement", model_requested="unknown",
                                      model_actual="unknown", provider="unknown", attempt=1, outcome="pending",
                                      claim_backup=str(backup), claim_mtime_ns=original.st_mtime_ns,
                                      evidence_sha256=output["evidence_sha256"], **target),
                                 path=ledger_path)
            path.unlink()
            os.fsync(directory)
            output.update(action="released", backup=str(backup), audit_event=event_id)
    print(json.dumps(output))


def _scope_bytes(task):
    scope = task.get("scope")
    if "scope" not in task and task["role"] not in CLAUDE_WRITERS:
        scope = []  # No allowlist for a read-only task: the hook denies every write.
    elif not isinstance(scope, list) or not scope:
        raise DispatchError("Claude dispatch requires a nonempty 'scope' list in task.json (the spec's files_in_scope)")
    if any(not isinstance(path, str) or not path.strip() or "\x00" in path or path in (".", "..") or
           os.path.isabs(path) or path != os.path.normpath(path) or path.startswith("../") for path in scope):
        raise DispatchError("task.json 'scope' must contain canonical repo-relative file paths")
    payload = json.dumps({"schema_version": 1, "files_in_scope": scope}).encode("utf-8") + b"\n"
    if len(payload) > 256 * 1024:
        raise DispatchError("task.json 'scope' exceeds the Claude hook's 256 KiB limit")
    return payload


def _local_worktree(placement, existing, row, dry_run, lane="Claude"):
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
            raise DispatchError(f"Orca did not confirm a local {lane} worktree in the requested repo", 7)
    _, _, path = worktree.partition("::")
    if not Path(path).is_absolute():
        raise DispatchError(f"Orca did not confirm the {lane} worker's absolute worktree path", 7)
    return worktree, Path(path)


def _prepare_scratch(scratch, reuse, dry_run, *, preflight=False):
    if dry_run and not preflight:
        print(f"mkdir {'-p ' if reuse else ''}{shlex.quote(str(scratch))} (0700)", flush=True)
        return
    parent = scratch.parent
    root = parent.parent
    for path, existing in ((root, True), (parent, reuse), (scratch, reuse)):
        if not preflight:
            path.mkdir(mode=0o700, parents=path == root, exist_ok=existing)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if preflight:
                return  # Missing directories can be made after the stop.
            raise
        if stat.S_ISLNK(info.st_mode):
            raise DispatchError(f"dispatch scratch directory must not be a symlink: {path}")
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            raise DispatchError(f"dispatch scratch directory must be a directory owned by the current user: {path}")
        if path != root and stat.S_IMODE(info.st_mode) != 0o700:
            if not reuse:
                raise DispatchError(f"dispatch scratch directory must have mode 0700: {path}")
            if not dry_run:
                os.chmod(path, 0o700, follow_symlinks=False)


def _prepare_claude(path, row, scope, scratch, dry_run):
    hook_id = row["checkpoint_id"]
    directory = scratch.parent
    if directory.is_relative_to(path.resolve()):
        raise DispatchError("Claude scope and scratch must be outside the worker worktree")
    scope_file, run_file = directory / "scope.json", directory / "run.json"
    # The hook lets the worker write exactly the checkpoint its spec names, wherever ORCA_LEDGER put it.
    checkpoint = _checkpoint_path(row["checkpoint_id"])
    if checkpoint.resolve().is_relative_to(path.resolve()):
        raise DispatchError("the checkpoint must be outside the worker worktree; point ORCA_LEDGER elsewhere")
    flags_path = Path(common.HOME) / ".conductor" / "hook-flags.jsonl"
    env = dict(CONDUCTOR_SCRATCH_DIR=str(scratch), CONDUCTOR_TASK_ID=row["quota_task"],
               CONDUCTOR_DISPATCH_ID=hook_id, CONDUCTOR_SCOPE_MODE="exact", CONDUCTOR_SCOPE_REQUIRED="1",
               CONDUCTOR_RUN_FILE=str(run_file))
    install = [sys.executable, "-I", "-B", str(BIN / "install-claude-hooks"), str(path), "--apply",
               "--scope-file", str(scope_file), "--flags-path", str(flags_path),
               "--launch-env", json.dumps(env, separators=(",", ":"))]
    print(shlex.join(install), flush=True)
    if dry_run:
        print(f"write {shlex.quote(str(scope_file))} and {shlex.quote(str(run_file))} (0600)", flush=True)
    elif _run(install).returncode:
        raise DispatchError("install-claude-hooks failed; no Claude worker started")
    _prepare_scratch(scratch, bool(row.get("retry_of")), dry_run)
    if dry_run:
        return
    run = json.dumps({"schema_version": 1, "dispatch_id": hook_id, "checkpoint": str(checkpoint)})
    for target, payload in ((scope_file, scope), (run_file, run.encode("utf-8") + b"\n")):
        fd, temp = common.exclusive_temp(directory, target.stem + "-")
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(payload)
            os.replace(temp, target)
        finally:
            Path(temp).unlink(missing_ok=True)
    row["hook_context_id"] = hook_id


@contextmanager
def _idle_claude_worktree(worktree, path, dry_run):
    check = _local("agent", "list", "--worktree", "id:" + worktree)
    print(shlex.join(check), flush=True)
    if dry_run:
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
            raise DispatchError("another Claude dispatch is preparing this worktree", 7) from exc
        receipt = _orca_result(_run(check))
        if receipt.get("truncated") is not False or any(row.get("agent") == "claude" for row in receipt["agents"]):
            raise DispatchError("existing Claude worktree must have no open Claude agent; use a new worktree")
        yield


def _exact_contract(overlay):
    return sha256(overlay + b"\0" + b"\0".join(os.fsencode(flag) for flag in _EXACT_FLAGS)).hexdigest()


def _exact_argv(omp, overlay, cwd):
    return [str(omp), "--config", str(overlay), "--cwd", str(cwd), *_EXACT_FLAGS]


def _exact_env(home=None):
    home = common.HOME if home is None else str(home)
    agent = Path(home) / ".omp/profiles" / _EXACT_OMP_PROFILE / "agent"
    return {"HOME": home, "PI_CODING_AGENT_DIR": str(agent), "OMP_PROFILE": _EXACT_OMP_PROFILE,
            "PATH": os.environ.get("PATH", os.defpath), "TERM": "xterm-256color",
            "DO_NOT_TRACK": "1", "OTEL_SDK_DISABLED": "true"}


def _exact_registry(path):
    agent = Path(_exact_env()["PI_CODING_AGENT_DIR"])
    for directory in (agent, *(p / ".omp" for p in (path, *path.parents))):
        if any(os.path.lexists(directory / name) for name in ("models.yml", "models.yaml", "models.json")):
            raise route_decision.DecisionError("exact override BLOCKED: custom OMP model registry is unproven")
        for name in ("extensions", "hooks"):
            location = directory / name
            if location.is_symlink() or (location.is_dir() and any(location.iterdir())):
                raise route_decision.DecisionError("exact override BLOCKED: OMP hooks or extensions would be bypassed")
    if (agent / "auth.json").exists():
        raise route_decision.DecisionError("exact override BLOCKED: legacy OMP credentials are unproven")
    # Credential metadata only. The exact profile must not expose another
    # provider to startup discovery; no tokens are read or transferred.
    try:
        uri = (agent / "agent.db").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            inventory = set(db.execute("SELECT DISTINCT provider, credential_type FROM auth_credentials"))
    except (OSError, sqlite3.Error) as exc:
        raise route_decision.DecisionError(f"exact override BLOCKED: credential profile {_EXACT_OMP_PROFILE} unproven") from exc
    if inventory != {("openai-codex", "oauth")}:
        raise route_decision.DecisionError(f"exact override BLOCKED: {_EXACT_OMP_PROFILE} must contain only native Codex OAuth")


def _exact_setting_mismatch(actual):
    for section, settings in _EXACT_SETTINGS.items():
        values = ((f"{section}.{key}", value) for key, value in settings.items()) if isinstance(
            settings, dict) else ((section, settings),)
        for key, expected in values:
            # OMP merges this map; the checked modelFallback and
            # usageAwareFallback switches disable every retained chain.
            if key != "retry.fallbackChains" and actual[key]["value"] != expected:
                return key
    return None


def _exact_settings(omp, path, overlay=None):
    argv = [omp, "config", "list", "--json"]
    if overlay is not None:
        argv.extend(("--config", overlay))
    try:
        result = subprocess.run(argv, cwd=path, env=_exact_env(), capture_output=True, check=True, text=True, timeout=15)
        settings = json.loads(result.stdout)
        if overlay is not None and (differing := _exact_setting_mismatch(settings)):
            raise route_decision.DecisionError(f"exact override BLOCKED: effective OMP setting {differing} differs")
        if any(settings.get(key, {}).get("value") for key in ("auth.broker.url", "extensions", "enabledExtensions")):
            raise route_decision.DecisionError("exact override BLOCKED: external OMP auth or extensions are unproven")
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as exc:
        raise route_decision.DecisionError("exact override BLOCKED: cannot prove effective OMP overlay") from exc


def _exact_runtime():
    binary = shutil.which(os.environ.get("OMP", "omp"))
    error = f"exact override BLOCKED: executable must match the OMP {_EXACT_OMP_VERSION} macOS arm64 canary"
    if not binary or (sys.platform, platform.machine()) != _EXACT_PLATFORM:
        raise route_decision.DecisionError(error)
    binary = Path(binary).resolve()
    try:
        with binary.open("rb") as handle:
            if file_digest(handle, "sha256").hexdigest() != _EXACT_OMP_SHA:
                raise route_decision.DecisionError(error)
    except OSError as exc:
        raise route_decision.DecisionError(error) from exc
    if _exact_contract(_EXACT_OVERLAY) != _EXACT_CONTRACT_SHA:
        raise route_decision.DecisionError("exact override BLOCKED: unproven OMP overlay or launch flags")
    return binary


@contextmanager
def _pinned_idle_worktree(worktree, path, lane="exact"):
    locks = model_route.state_directory() / "exact-worktree-locks"
    locks.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(locks / sha256(os.fsencode(path)).hexdigest(),
                           os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "wb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DispatchError(f"another {lane} dispatch is preparing this worktree", 7) from exc
        _require_idle_omp_worktree(worktree, lane)
        yield


def _require_idle_omp_worktree(worktree, lane):
    for group, key in (("agent", "agents"), ("terminal", "terminals")):
        listing = _show(group, "list", "--worktree", "id:" + worktree)
        if listing.get("truncated") is not False or listing.get(key) != []:
            raise DispatchError(f"{lane} worktree has an open {group} or incomplete inventory", 7)


def _exact_running(terminal_pid, argv):
    # Terminal create reports the login-shell PID, not necessarily OMP's PID.
    children = {}
    snapshot = subprocess.check_output(["/bin/ps", "-ax", "-o", "pid=,ppid="], text=True)
    for line in snapshot.splitlines():
        pid, parent = map(int, line.split())
        children.setdefault(parent, []).append(pid)
    pending = [terminal_pid]
    expected = " ".join(argv)
    while pending:
        pid = pending.pop()
        pending.extend(children.get(pid, ()))
        result = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "command="],
                                capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip() == expected:
            return True
    return False


def _same_exact_terminal(terminal, created):
    return (all(terminal.get(key) == created[key] for key in ("handle", "worktreeId", "incarnationId", "executionHostId"))
            and terminal.get("worktreePath") == created["worktreeId"].partition("::")[2]
            and terminal.get("connected") is True and terminal.get("orphaned") is False)


@contextmanager
def _exact_overlay(path, omp, checkpoint_id, dry_run):
    if dry_run:
        yield Path("<run-private-directory>/omp-config.yml")
        return
    parent = model_route.state_directory() / "exact-dispatch"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = parent / checkpoint_id
    directory.mkdir(mode=0o700)
    overlay = directory / "omp-config.yml"
    ready = False
    try:
        with os.fdopen(os.open(overlay, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), "wb") as handle:
            handle.write(_EXACT_OVERLAY)
        if _exact_contract(overlay.read_bytes()) != _EXACT_CONTRACT_SHA:
            raise route_decision.DecisionError("exact override BLOCKED: OMP overlay does not match canary")
        _exact_settings(omp, path, overlay)
        ready = True
        # Preserve the overlay if the terminal could have started, even if the
        # response is lost. OMP must never see the file disappear in a live run.
        yield overlay
    finally:
        if not ready:
            overlay.unlink(missing_ok=True)
            directory.rmdir()


def _native_omp_env():
    return {key: os.environ[key] for key in ("HOME", "PATH", "TERM", "PI_CODING_AGENT_DIR", "OMP_PROFILE",
                                            "XDG_CONFIG_HOME", "DO_NOT_TRACK", "OTEL_SDK_DISABLED") if key in os.environ}


def _native_omp(path, row, selector, dry_run, *, scratch=None, before_config=None):
    omp = shutil.which(os.environ.get("OMP", "omp"))
    if not omp:
        raise DispatchError("catalog_unavailable: OMP executable not found")
    env = _native_omp_env()
    provider, name = common.provider_of(selector), common.model_of(selector)
    try:
        result = subprocess.run([omp, "--offline", "models", provider, "--no-extensions", "--json"],
                                cwd=path, env=env, capture_output=True, check=True, text=True, timeout=15)
        models = json.loads(result.stdout)["models"]
        if not isinstance(models, list):
            raise ValueError("unrecognized catalog")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise DispatchError("catalog_unavailable: check the OMP profile and catalog") from exc
    if not any(model.get("provider") == provider and model.get("id") == name
               for model in models if isinstance(model, dict)):
        raise DispatchError(f"model_missing: {provider}/{name} unavailable in the OMP profile")
    overlay = Path("<run-private-directory>/omp-config.yml")
    if not dry_run:
        if before_config is not None:
            before_config()
        # Retries share the checkpoint ID, and an earlier preparation may have left its overlay: never reuse a directory.
        directory = scratch
        if directory is None:
            directory = model_route.state_directory() / row["route_lane"] / f"{row['checkpoint_id']}-{uuid.uuid4().hex}"
            directory.mkdir(mode=0o700, parents=True)
        overlay = directory / "omp-config.yml"
        with os.fdopen(os.open(overlay, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), "w") as handle:
            json.dump(_NATIVE_OMP_SETTINGS, handle)
        try:
            result = subprocess.run([omp, "config", "list", "--json", "--config", overlay],
                                    cwd=path, env=env, capture_output=True, check=True, text=True, timeout=15)
            actual = json.loads(result.stdout)
            for group, values in _NATIVE_OMP_SETTINGS.items():
                pairs = ((f"{group}.{key}", value) for key, value in values.items()) if isinstance(
                    values, dict) else ((group, values),)
                if any(actual[key]["value"] is not value for key, value in pairs):
                    raise ValueError("effective settings differ")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            overlay.unlink()
            if scratch is None:
                directory.rmdir()
            raise DispatchError("fallback_unproven: OMP did not load the no-downgrade overlay") from exc
    base, effort = selector.split(":")
    return [str(Path(omp).resolve()), "--config", str(overlay), "--cwd", str(path), "--model", base,
            "--thinking", effort, "--models", base, "--no-prewalk", "--no-extensions", "--offline"], env


@contextmanager
def _pinned_omp_terminal(worktree, argv, checkpoint_id, dry_run, *, env=None, lane="exact",
                         standing_run=None, before_adoption=None):
    # Pin actual argv, not the Orca model defaults. The login shell cannot add
    # provider/auth overrides to the exact process via inherited environment.
    env = _exact_env() if env is None else env
    command = shlex.join(["exec", "/usr/bin/env", "-i", *(f"{key}={value}" for key, value in env.items()), *argv])
    cmd = _local("terminal", "create", "--worktree", "id:" + worktree,
                 "--title", f"conductor-{lane}-{checkpoint_id}", "--command", command)
    print(shlex.join(cmd), flush=True)
    if dry_run:
        yield "<created-terminal-handle>"
        return
    if standing_run is not None:
        _require_run_open(standing_run)  # Last: the claim, the ledger and the trace above can all be slow.
    terminal = _orca_result(_run(cmd)).get("terminal") or {}
    handle, pid = terminal.get("handle"), terminal.get("processId")
    if (not isinstance(handle, str) or not re.fullmatch(r"term_[a-zA-Z0-9-]+", handle)
            or terminal.get("worktreeId") != worktree or terminal.get("executionHostId") != "local"
            or not terminal.get("incarnationId") or type(pid) is not int or pid <= 1):
        raise DispatchError(f"Orca did not confirm an owned {lane} terminal; inspect the create receipt", 7)
    try:
        wait = _show("terminal", "wait", "--terminal", handle, "--for", "tui-idle", "--timeout-ms", "30000").get("wait") or {}
        live = _show("terminal", "show", "--terminal", handle).get("terminal") or {}
        if (wait.get("handle") != handle or wait.get("satisfied") is not True or wait.get("status") != "running"
                or not _same_exact_terminal(live, terminal) or live.get("agentIdentity") != "omp"):
            raise DispatchError(f"Orca did not confirm the pinned OMP process in the {lane} terminal", 7)
        if not _exact_running(pid, argv):
            if lane == "exact":
                raise route_decision.DecisionError("exact override BLOCKED: the terminal process did not match the pinned OMP argv")
            raise DispatchError(f"the terminal process did not match the pinned {lane} OMP argv", 7)
        if before_adoption is not None:
            before_adoption(handle)
    except (OSError, ValueError, subprocess.SubprocessError, DispatchError, route_decision.DecisionError) as exc:
        _close_pinned_terminal(terminal, lane, exc)
        if isinstance(exc, route_decision.DecisionError):
            raise
        raise DispatchError(str(exc), 7) from exc
    # From here Orca may already supervise the terminal even if the response
    # is lost. Ownership of cleanup moves to orchestration; never close blindly.
    try:
        yield handle
    except NotStarted as exc:
        _close_pinned_terminal(terminal, lane, exc)
        raise


def _close_pinned_terminal(terminal, lane, exc):
    try:
        current = _show("terminal", "show", "--terminal", terminal["handle"]).get("terminal") or {}
        if _same_exact_terminal(current, terminal):
            _show("terminal", "close", "--terminal", terminal["handle"], "--tab")
    except (OSError, DispatchError) as cleanup:
        raise DispatchError(f"{exc}; {lane} terminal cleanup unconfirmed: {cleanup}", 7) from exc


def _ledger_attempt(row, selected, event, **fields):
    """A ledger row for a start without a confirmed dispatch; checkpoint_id links it to the later rows of the attempt."""
    ledger.append_record(dict(row, run_id=str(uuid.uuid4()), event_type="update", dispatch=None, dispatch_event=event,
                              provider=common.provider_of(selected), ts=datetime.now(timezone.utc).isoformat(),
                              model_actual="unknown", **fields))


def _require_run_time(approval, margin):
    if route_decision.run_time_left(approval) <= margin:
        kind = "repair" if "round" in approval else "run"
        raise DispatchError(f"no worker started; the standing {kind} approval ends at {approval['until']}", ESCALATE)


def _require_run_open(approval):
    if route_decision.run_time_left(approval) <= 0:
        kind = "repair" if "round" in approval else "run"
        raise NotStarted(f"no worker started; the standing {kind} approval ended during preparation")


def _echo(text):
    """Print a receipt; return the output error instead of raising it."""
    try:
        print(text, end="", flush=True)
    except OSError as exc:
        with suppress(OSError, ValueError), open(os.devnull, "wb") as null:
            os.dup2(null.fileno(), sys.stdout.fileno())  # Python flushes again at exit and would replace our exit code.
        return exc


@contextmanager
def _keep_accepted(accepted, delegated):
    """Once Orca accepted the worker, an error while leaving the guards is not a refusal."""
    try:
        yield
    except StartAccepted:
        raise
    except (Exception if delegated else (DispatchError, OSError)) as exc:
        if not accepted:
            raise
        earlier = f"{exc.__context__}; " if isinstance(exc.__context__, StartAccepted) else ""
        cause = str(exc) or repr(exc) if delegated else exc
        raise StartAccepted(f"{earlier}Orca accepted {accepted[0]}; cleanup failed: {cause}; do not start it again", 7) from exc


def _standing_approval(row):
    return row.get("standing_run_approval") or row.get("standing_repair_approval")


def _claim_standing_run(row, selected):
    """Check the approval again after the slow checks, then record the attempt before any agent process can exist."""
    approval = _standing_approval(row)
    if not route_decision.run_approval_current(approval):
        kind = "repair" if "round" in approval else "run"
        raise DispatchError(f"no worker started; the owner's standing {kind} comment could not be confirmed again", ESCALATE)
    _require_run_time(approval, _RUN_START_MARGIN)
    try:
        route_decision.reserve_standing_run(approval)
    except route_decision.DecisionError as exc:
        if "round" not in approval:
            raise
        raise DispatchError(f"no worker started; {exc}", ESCALATE) from exc
    _ledger_attempt(row, selected, "dispatch_attempt", outcome="pending")


def _start(flags, row, selected, spec=None, *, existing_worktree=None, dry_run=False, decision=None,
           repair_path=None, placement=(), claude_scope=None, exact_omp=None, retry=None, resume_guard=None):
    exact = exact_omp is not None
    delegated = decision is not None and decision["approver"] == "delegate"
    lane = row.get("route_lane")
    native_plan = lane == _PLAN_LANE and route_decision.is_native_astra_plan(row["role"], selected)
    pinned_receipt = lane in (route_decision.OWNER_REVIEW_LANE, route_decision.OWNER_IMPLEMENT_LANE) and (
        decision is not None and (decision.get("route_lane"), decision.get("role"), decision["selector"])
        == (lane, row["role"], selected))
    pinned_review = (lane == route_decision.OWNER_REVIEW_LANE and row.get("standing_review_approval") is not None
                     and selected == row["model_requested"])
    standing_run = _standing_approval(row)
    native_omp = (resume_guard is not None and lane == _RESUME_LANE) or native_plan or pinned_receipt or pinned_review or (
        lane == _RUN_LANE and standing_run is not None and selected == row["model_requested"])
    if not (exact or native_omp) and (lane is not None or route_decision.is_native_astra_plan(row["role"], selected)
                                      or route_decision.requires_exact_lane(row["role"], selected)):
        raise route_decision.DecisionError("exact override cannot be used as a normal route or fallback")
    if exact and (selected != route_decision.EXACT_SELECTOR or decision is None or
                  decision["selector"] != selected or existing_worktree is None):
        raise route_decision.DecisionError("exact override cannot be used as a normal route or fallback")
    agent, model = _harness(selected)
    if standing_run is not None and not dry_run:
        _require_run_time(standing_run, _RUN_START_MARGIN)
    if delegated and agent == "omp":
        native_omp, lane = True, lane or "delegate"
    guard_decision = route_decision.launch_lock(decision) if decision is not None and not dry_run else nullcontext()
    accepted = []
    guarded = standing_run is not None or delegated or resume_guard is not None
    start_errors = (DispatchError, OSError, subprocess.TimeoutExpired)
    if delegated:  # main() would report these as an input error, exit 2, although Orca can already have the brief.
        start_errors += (ValueError, KeyError, TypeError, AttributeError, ledger.LedgerError)

    def record():
        _record_start(row, selected, result, receipt, worktree_id, existing_worktree, claude_scope,
                      native_omp=native_omp, exact=exact, guarded=guarded, delegated=delegated)

    with _keep_accepted(accepted, delegated), _reserve_repair(repair_path, row, decision, dry_run=dry_run) as retain, guard_decision:
        worktree_id = existing_worktree
        guard_worktree = nullcontext()
        if claude_scope is not None:
            worktree_id, path = _local_worktree(placement, existing_worktree, row, dry_run)
            placement = ["--worktree", "id:" + worktree_id]
            if existing_worktree is None:
                placement += ["--keep-open"]  # Orca new-worktree worker-start keeps its agent open by default.
            else:
                guard_worktree = _idle_claude_worktree(worktree_id, path, dry_run)
        if native_omp:
            worktree_id, path = _local_worktree(placement, existing_worktree, row, dry_run, lane=lane)
            omp_cwd = Path.cwd() if dry_run and existing_worktree is None else path
            if not delegated:
                if resume_guard is None:
                    argv, env = _native_omp(omp_cwd, row, selected, dry_run)
                else:
                    argv, env = _native_omp(omp_cwd, row, selected, dry_run, before_config=resume_guard)
            if not dry_run and resume_guard is None:
                guard_worktree = _pinned_idle_worktree(worktree_id, path.resolve(), lane)
        if exact:
            path = Path(worktree_id.partition("::")[2]).resolve()
            guard_worktree = nullcontext() if dry_run else _pinned_idle_worktree(worktree_id, path)
        cmd = None
        if not (exact or native_omp):
            cmd = _local("orchestration", "worker-start", *placement, *flags(agent, model))
            # Launch with the route's effort rather than Orca's saved or implicit default.
            if agent in ("claude", "codex", "omp"):
                cmd += ["--effort", routing.level_of(selected)]
        config = _exact_overlay(path, exact_omp, row["checkpoint_id"], dry_run) if exact else nullcontext()

        def adoption_cmd(handle):
            start = _local("orchestration", "worker-start", "--terminal", handle,
                           *(retry or ("--item", str(row["item"]), "--spec-file", "-")))
            if native_omp and existing_worktree is None:
                start += ["--keep-open"]
            print(shlex.join(start), flush=True)
            return start

        with guard_worktree, config as overlay:
            scratch = _scratch_path(row["checkpoint_id"])
            if claude_scope is not None:
                if resume_guard is not None and not dry_run:
                    resume_guard()
                _prepare_claude(path, row, claude_scope, scratch, dry_run)
            else:
                _prepare_scratch(scratch, bool(row.get("retry_of")), dry_run)
            terminal = nullcontext()
            before_adoption = None
            if exact:
                terminal = _pinned_omp_terminal(worktree_id, _exact_argv(exact_omp, overlay, path),
                                                row["checkpoint_id"], dry_run)
            elif native_omp:
                if delegated:
                    argv, env = _native_omp(omp_cwd, row, selected, dry_run, scratch=scratch)

                    # The terminal has no brief yet. Spend the receipt only when Orca can adopt it.
                    def before_adoption(handle):
                        nonlocal cmd
                        cmd = adoption_cmd(handle)  # First: closed output must not cost the receipt or the round.
                        route_decision.verify_delegated_question(decision)
                        route_decision.consume(decision, dry_run=False)
                        retain()
                terminal = _pinned_omp_terminal(worktree_id, argv, row["checkpoint_id"], dry_run, env=env, lane=lane,
                                                standing_run=standing_run, before_adoption=before_adoption)
            else:
                print(shlex.join(cmd), flush=True)
            if delegated:
                if claude_scope is not None and not dry_run:
                    row["hook_flags_start"] = _hook_flags_start()  # Before the receipt is spent: a failure here starts nothing.
                route_decision.verify_delegated_question(decision)
            if decision is not None and (not native_omp or delegated and dry_run):
                route_decision.consume(decision, dry_run=dry_run)
            if standing_run is not None and not dry_run:
                _claim_standing_run(row, selected)
            if standing_run is None and not dry_run and before_adoption is None:
                retain()  # The next operation can start a process; a lost receipt must not permit replay.
            try:
                with terminal as handle:
                    try:
                        if cmd is None:  # An exact or native run whose line before_adoption has not printed.
                            cmd = adoption_cmd(handle)
                        if native_omp and decision is not None and not delegated:
                            route_decision.consume(decision, dry_run=dry_run)
                        if dry_run:
                            return
                        if claude_scope is not None and not delegated:
                            row["hook_flags_start"] = _hook_flags_start()
                        if standing_run is not None:
                            # A terminal without the brief is not a start, so the repair round is kept only from here.
                            retain()
                            _require_run_open(standing_run)
                    except (NotStarted, OSError) as exc:
                        if standing_run is None:
                            raise
                        retain(False)
                        raise exc if isinstance(exc, NotStarted) else NotStarted(f"no worker started; {exc}") from exc
                    result = _run(cmd, spec)
                envelope = _orca_result(result, start=True, envelope=True)
                receipt = envelope["result"]
                if row.get("standing_repair_approval") is not None:
                    receipt["standing_repair_approval"] = row["standing_repair_approval"]
                    result.stdout = json.dumps(envelope, ensure_ascii=False) + "\n"
                if not guarded:
                    print(result.stdout, end="", flush=True)
                dispatch_id, task_id, state = receipt.get("dispatchId"), receipt.get("taskId"), receipt.get("state")
                if resume_guard is not None and (task_id != row["task"] or receipt.get("runId") != retry[3]
                                                 or dispatch_id == row["retry_of"]):
                    raise DispatchError("Orca did not confirm the resume Task, Run and new dispatch; inspect the receipt", 7)
                if state not in ("ready", "starting", "outcome_unknown") or not all(
                        isinstance(value, str) and value for value in (dispatch_id, task_id)) or delegated and not (
                        envelope["ok"] is True and dispatch_id.strip() and task_id.strip()):
                    if guarded:
                        _echo(result.stdout)
                    raise DispatchError("Orca did not confirm a worker start; inspect its receipt before retrying", 7)
                if guarded:
                    accepted.append(dispatch_id)
                    record()  # On record before any guard or terminal cleanup can fail.
            except StartAccepted:
                raise
            except start_errors as exc:
                context = f"; Claude hook context {row['hook_context_id']} unmapped" if claude_scope is not None else ""
                raise DispatchError(f"{exc}{context}; inspect Orca before retrying", 7) from exc
    if not guarded:
        record()


def _record_start(row, selected, result, receipt, worktree_id, existing_worktree, claude_scope, *, native_omp, exact,
                  guarded, delegated):
    """Write the confirmed dispatch to the ledger, then report anything about the start that is not clean."""
    agent, model = _harness(selected)
    dispatch_id, task_id, state = receipt["dispatchId"], receipt["taskId"], receipt["state"]
    launch = receipt.get("launch") or {}
    optional_object = (dict, type(None))
    if delegated and not (isinstance(receipt.get("launch"), optional_object)
                          and isinstance(launch.get("effective"), optional_object)):
        launch = {"effective": {"agent": "unreadable"}}  # Confirms no model, but must not cost the dispatch its row.
    effective = launch.get("effective") or {}
    # Adopted terminals may omit effective launch fields. Argv proves the pin unless the receipt contradicts it.
    receipt_matches = (effective.get("agent"), effective.get("model")) == (agent, model)
    if native_omp:
        receipt_matches = (effective.get("agent") in (None, agent)
                           and effective.get("model") in (None, model, model.partition(":")[0]))
    model_launched = selected if exact or receipt_matches else None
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
    except (Exception if delegated else (KeyError, OSError, ValueError, ledger.LedgerError)) as exc:
        context = f"; Claude hook context {row['hook_context_id']} unmapped" if claude_scope is not None else ""
        if guarded:
            _echo(result.stdout)
        start = f"Orca accepted {dispatch_id}" if delegated else "worker start accepted"
        cause = str(exc) or repr(exc) if delegated else exc
        raise StartAccepted(f"{start}; ledger write failed: {cause}{context}; do not retry blindly", 7) from exc
    if guarded and (failed := _echo(result.stdout)):  # The dispatch is on record before any output.
        raise StartAccepted(f"Orca accepted {dispatch_id}; its receipt could not be printed: {failed}; do not start it again", 7)
    if model_launched is None:
        raise StartAccepted(f"Orca did not confirm the selected launch model for {dispatch_id}; inspect the dispatch", 7)
    if state != "ready":
        raise StartAccepted(f"Orca recorded {dispatch_id} ({state}); inspect it, do not start it again", 7)


def _require_predecessor_result(args, task, profile):
    # The owner sets the timestamp at rollout; historical launches stay out of the gate.
    if task.get("role") not in ledger.WRITER_ROLES:
        return
    source = "CONDUCTOR_REQUIRE_OUTCOME_FROM"
    cutoff = os.environ.get(source)
    if cutoff is None:
        if "require_outcome_from" not in profile:
            return
        cutoff = profile["require_outcome_from"]
        source = f"profiles/{args.profile}.json: require_outcome_from"
    elif not cutoff:
        return
    since = ledger.timestamp(cutoff)
    if since is None:
        raise DispatchError(f"{source} must be an ISO-8601 timestamp or date")
    if since > datetime.now(timezone.utc):
        print(f"dispatch: warning: {source} is in the future; gate inactive", file=sys.stderr)
        return
    lineage = model_route.task_lineage(task)
    if "lineage" not in task:
        fallback = "using task id" if lineage is not None else "cannot check predecessor outcomes"
        print(f"dispatch: warning: task has no explicit lineage; {fallback}", file=sys.stderr)
    if lineage is None:
        return
    latest, latest_at, done = None, since, set()
    try:
        with open(common.ledger_path(), "rb") as handle:
            for _, row in ledger.dispatch_records(handle):
                if row.get("company") != args.profile:
                    continue
                if ledger.final_outcome(row):
                    done.add(row.get("dispatch"))
                if (ledger.launch_event(row) and row["role"] in ledger.WRITER_ROLES
                        and ledger.work_key(row) == (str(args.item), lineage)
                        and (opened := ledger.timestamp(row["ts"])) >= latest_at):
                    latest, latest_at = row, opened
    except FileNotFoundError:
        return  # No launch to close on a new ledger.
    if latest is None or latest["dispatch"] in done:
        return
    state = ledger.dispatch_state(latest)
    if state is None:
        print(f"dispatch: warning: Orca status unavailable for {latest['dispatch']}; not blocking", file=sys.stderr)
    elif state.run_status is not None:
        command = shlex.join([str(BIN / "ledger-append"), "result", "--profile", args.profile,
                              "--dispatch", latest["dispatch"]])
        raise DispatchError(f"ended implement dispatch {latest['dispatch']} has no final outcome; run:\n"
                            f"{command} --outcome '<accepted|send_back|failed|abandoned>' "
                            "--evidence '<review|test|owner>:REF'")


def _dispatch(args):
    profile, placement, existing = _preflight(args)
    existing_worktree = existing["id"] if existing is not None else None
    decision = split = standing = run_approval = None
    if args.decision is not None:
        rules = quota.load_rules()
        spec, route, decision = _approved_route(args, rules)
        task_input = route["task"]
        _require_predecessor_result(args, task_input, profile)
    else:
        spec = args.spec_file.read_bytes().decode("utf-8")
        task_json = Path(args.task_json).read_text(encoding="utf-8")
        task_input = json.loads(task_json)
        if not isinstance(task_input, dict):
            raise ValueError("task must be a JSON object")
        _require_predecessor_result(args, task_input, profile)
        if route_decision.is_exact_task(task_input, args.profile, args.item):
            raise route_decision.DecisionError(f"this task requires an exact owner receipt for {route_decision.EXACT_SELECTOR}")
        rules = quota.load_rules()
        try:
            repo = "id:" + existing["repoId"] if existing is not None else placement[-1]
            route, standing, run_approval = _route(args, task_json, task_input, profile, rules, repo)
        except DispatchError as exc:
            split, route = exc, _context_flip(exc, rules)
    task, role, requested = route["task"], route["role"], route["selector"]
    agent, _ = _harness(requested)
    native_plan_requested = route_decision.is_native_astra_plan(role, requested)
    delegated = decision is not None and decision["approver"] == "delegate"
    owner_lane = decision.get("route_lane") if decision is not None else None
    owner_pinned = owner_lane in (route_decision.OWNER_REVIEW_LANE, route_decision.OWNER_IMPLEMENT_LANE)
    pinned_review = owner_lane == route_decision.OWNER_REVIEW_LANE or standing is not None
    if owner_lane == route_decision.OWNER_IMPLEMENT_LANE:
        route_decision.require_owner_implement_worktree(args.worktree, existing)
    run_lane = run_approval is not None and agent == "omp"
    repair_approval = run_approval is not None and "round" in run_approval
    if existing is not None and existing.get("hostId") != "local":
        if native_plan_requested:
            raise common.ScopeError("native plan requires a local worktree")
        if pinned_review:
            raise common.ScopeError("owner-pinned review requires a local worktree")
        if run_lane:
            raise common.ScopeError("a standing run requires a local worktree")
        if delegated and agent == "omp":
            raise common.ScopeError("delegated OMP run requires a local worktree")
    policy = common.load_json(Path(common.policy_dir()) / "providers.json")
    if split is None:                   # a GPT route that cannot hold the task is only asked about, never started
        _require_provider(profile, policy, role, requested, decision)
    checkpoint_id = str(uuid.uuid4())
    task_key = str(task.get("id") or checkpoint_id)
    lineage = model_route.task_lineage(task) or task_key
    round_number = model_route.repair_round(task)
    # A default lineage retains the task-ID claim format used before spec-hash claims.
    repair_path = model_route.repair_path(args.profile, args.item, lineage, round_number, role) if round_number else None
    if repair_path is not None and os.path.lexists(repair_path):
        _repeated_repair(round_number)

    def flags(agent, model):
        return ["--agent", agent, "--model", model, "--item", str(args.item), "--spec-file", "-"]

    def launch_spec(row):
        if _unowned_storage(spec):
            print("dispatch: unowned_storage: use the dispatch scratch directory for new files", file=sys.stderr)
            row["unowned_storage"] = True
        evidence = "" if args.dry_run or pinned_review or role in rules["independent_roles"] else recall.appendix(
            args.item, profile["company"])
        return _checkpoint_spec(spec, _checkpoint_path(checkpoint_id), _scratch_path(checkpoint_id), evidence)

    if route_decision.requires_exact_lane(role, requested) and not owner_pinned:
        if decision is None or not route.get("exact_override"):
            raise route_decision.DecisionError("exact override requires a fresh owner receipt, not a normal route")
        if (existing is None or existing.get("hostId") != "local" or
                f'{existing["repoId"]}::{existing.get("path")}' != existing_worktree):
            raise common.ScopeError("exact override requires a confirmed local worktree matching the receipt")
        exact_omp = _exact_runtime()
        exact_path = Path(existing["path"]).resolve()
        _exact_registry(exact_path)
        _exact_settings(exact_omp, exact_path)
        try:
            reason = quota.check_exact(requested, rules, omp=exact_omp, path=exact_path, env=_exact_env())
        except (quota.UsageError, OSError, KeyError, TypeError, ValueError) as exc:
            raise DispatchError(f"exact selector quota unavailable: {exc}", NO_USAGE) from exc
        if reason:
            raise DispatchError(f"exact selector quota {reason}; fallback prohibited",
                                EXHAUSTED if reason == "exhausted" else WAIT)
        row = dict(dispatch_event="dispatch", company=args.profile, item=args.item, task=task_key,
                   bot=profile["bot"], role=role, model_requested=requested, quota_task=task_key, lineage=lineage,
                   context_tokens=task.get("context_tokens"), checkpoint_id=checkpoint_id, attempt=1,
                   reason="exact_selector_quota", decision_id=decision["id"], approver=decision["approver"],
                   risk_flags=decision["risk_flags"], owner_ref=decision["owner_ref"])
        if round_number:
            row["repair_round"] = round_number
        if decision.get("override_by") is not None:
            row["override_by"] = decision["override_by"]
        _start(flags, row, requested, launch_spec(row),
               existing_worktree=existing_worktree, dry_run=args.dry_run, decision=decision,
               repair_path=repair_path, placement=placement, exact_omp=exact_omp)
        return
    family = rules["models"][route["choice"]]["family"]
    devin_allowed = _provider_refusal(profile, policy, role, "devin") is None
    pinned = owner_pinned or standing is not None or run_approval is not None or delegated
    share = decision is None and not pinned and devin_allowed
    flip = {}
    try:
        # The question for a route that needs a split is asked read-only: if the answer is not a flip, nothing changed.
        selected, reason, override = _quota(role, family, requested, task_key, task.get("context_tokens"),
                                            boundary=True, dry_run=args.dry_run or split is not None,
                                            allow_devin_share=share, pin_current=pinned,
                                            native_only=native_plan_requested and not devin_allowed)
    except DispatchError as exc:
        # Owner rule 238/e5028: GPT out for the week moves writer roles to Claude. An owner receipt names its own model,
        # and a handoff (mid-task) never changes family; the next dispatch routes from the table again. A task over the
        # GPT and Devin context limits flips too when the Claude route holds it; otherwise it still needs a split.
        flipped = routing.flip_route(task, rules) if exc.gpt_out and decision is None and not pinned else None
        if flipped is None or not flipped["fallback_chain"]:
            if split is not None:
                raise split from None
            if (native_plan_requested or owner_pinned or repair_approval) and exc.code in (NO_USAGE, EXHAUSTED):
                raise DispatchError(f"quota wait: {exc}; no alternate for {requested}", WAIT) from exc
            raise
        flip = {"auto_family_flip": True, "flipped_from": requested, "quota_evidence": exc.gpt_out}
        route = _flip_checked_route(args, task, rules)      # a pending owner approval stops here, exit 4
        requested, family = route["selector"], rules["models"][route["choice"]]["family"]
        _require_provider(profile, policy, role, requested)
        print(f"dispatch: GPT is out for the week; {role} runs on {requested} (auto_family_flip)", file=sys.stderr)
        selected, reason, override = _quota(role, family, requested, task_key, task.get("context_tokens"),
                                            boundary=True, dry_run=args.dry_run, allow_devin_share=share)
    else:
        if split is not None:           # the gate has no lane for a task the route cannot hold: never runnable
            raise split
    if selected != requested:
        if repair_approval:
            raise DispatchError(f"quota wait: no alternate for {requested}", WAIT)
        if standing is not None or run_approval is not None:
            _accept_route(route, ESCALATE, json.dumps(route, ensure_ascii=False, indent=1) + "\n")
        if owner_pinned or delegated:
            raise DispatchError(f"quota wait: no alternate for {requested}", WAIT)
        if decision is not None:
            fallback = routing.selector_for(route["choice"], rules, "devin", routing.level_of(requested))
            if selected != fallback or routing.family_of(selected, rules) != family:
                raise route_decision.DecisionError("quota target is not the approved model on Devin")
        elif selected not in route["fallback_chain"] or (routing.family_of(selected, rules) != family and not (
                role == "chore" and any(entry.partition(":")[0] == selected.partition(":")[0]
                                        for entry in rules["chore_chain"]))):
            raise DispatchError("quota target is not in the approved model route")
        _require_provider(profile, policy, role, selected, decision)
    claude_scope = _scope_bytes(task_input) if _harness(selected)[0] == "claude" else None
    if claude_scope is not None and existing is not None and existing.get("hostId") != "local":
        raise DispatchError("Claude hooks can only be installed in a local worktree")
    row = dict(dispatch_event="dispatch", company=args.profile, item=args.item, task=task_key, bot=profile["bot"], role=role,
               model_requested=requested, quota_task=task_key, lineage=lineage, context_tokens=task.get("context_tokens"),
               checkpoint_id=checkpoint_id, attempt=1, reason=reason, **override, **flip)
    if claude_scope is not None:
        row["claude_handoff_scope"] = json.loads(claude_scope)["files_in_scope"]
    elif requested.startswith("anthropic/") and (task_input.get("scope") or role not in CLAUDE_WRITERS):
        # Keep the original validated scope so an emergency return to Claude cannot bypass its hook setup.
        row["claude_handoff_scope"] = json.loads(_scope_bytes(task_input))["files_in_scope"]
    if round_number:
        row["repair_round"] = round_number
    if decision is not None:
        row.update(decision_id=decision["id"], approver=decision["approver"], risk_flags=decision["risk_flags"])
        row.update({key: decision[key] for key in ("override_by", "owner_ref", *route_decision.DELEGATE_FIELDS)
                    if decision.get(key) is not None})
        if route["independence_waived_quota"]:
            row["independence_waived_quota"] = True
    else:
        row.update({key: route[key] for key in ("auto_default", "auto_default_reasons", "jev_choice", "risk_flags")
                    if key in route})
    if standing is not None:
        row["standing_review_approval"] = standing
    if run_approval is not None:
        approval_key = "standing_repair_approval" if repair_approval else "standing_run_approval"
        row[approval_key] = run_approval
    if route_decision.is_native_astra_plan(role, selected):
        row["route_lane"] = _PLAN_LANE
    elif owner_pinned or standing is not None:
        row["route_lane"] = owner_lane or route_decision.OWNER_REVIEW_LANE
    elif run_lane:
        row["route_lane"] = _RUN_LANE
    try:
        _start(flags, row, selected, launch_spec(row), existing_worktree=existing_worktree,
               dry_run=args.dry_run, decision=decision, repair_path=repair_path, placement=placement, claude_scope=claude_scope)
    except (DispatchError, OSError) as exc:
        # A standing or delegated run whose worker Orca accepted already has its rows; a refusal would contradict them.
        accepted = (run_approval is not None or delegated) and isinstance(exc, StartAccepted)
        if (row.get("route_lane") == _PLAN_LANE or pinned) and not (args.dry_run or accepted):
            reason = str(exc).split(":", 1)[0]
            if reason not in ("catalog_unavailable", "model_missing", "fallback_unproven"):
                reason = "launch_unconfirmed"
            _ledger_attempt(dict(row, reason=reason), selected, "dispatch_refused", outcome="failed")
        raise
    if args.dry_run and run_approval is not None:
        round_note = f" round {round_number}" if repair_approval else ""
        print(f"dispatch: {approval_key}={run_approval['item']}/{run_approval['event']}{round_note} until "
              f"{run_approval['until']}; {selected}, no alternate", file=sys.stderr)
    elif args.dry_run and delegated:
        print(json.dumps({key: row[key] for key in ("approver", *route_decision.DELEGATE_FIELDS)}, sort_keys=True),
              file=sys.stderr)
    if args.dry_run and row.get("route_lane") == _PLAN_LANE:
        print(f"dispatch: {selected} reason=scoped_{str(task.get('tier') or 'M').upper()}_plan; quota={reason}; no in-run fallback",
              file=sys.stderr)
    elif args.dry_run and (owner_pinned or standing is not None):
        approval = f"; standing_review_approval={standing['item']}/{standing['event']}" if standing else ""
        print(f"dispatch: {selected} route_lane={row['route_lane']}; quota={reason}; no alternate{approval}",
              file=sys.stderr)


def _predecessor_rows(dispatch, task):
    launch = signal = None
    with open(common.ledger_path(), encoding="utf-8") as handle:
        for row in ledger.jsonl_records(handle):
            if row.get("dispatch") != dispatch:
                continue
            if row.get("dispatch_event") in ("dispatch", "handoff"):
                launch = row
            if (row.get("task") == task and row.get("schema_version") == 1 and row.get("provider") == "devin"
                    and row.get("reason") in (devin.WEEKLY_EXHAUSTED, devin.SEAT_STOPPED)
                    and (row.get("run_status") == "quota" or row.get("dispatch_event") == "quota_signal")):
                signal = row
    if launch is None or not launch.get("model_launched"):
        raise DispatchError("no verified dispatch gate ledger row for the predecessor")
    return launch, signal


def _record_weekly_signal(old, failed_id, reason=devin.WEEKLY_EXHAUSTED):
    fields = ("company", "bot", "item", "dispatch", "task", "role", "model_requested", "attempt")
    row = {field: old[field] for field in fields}
    # Repeating a handoff after a wait must not duplicate the predecessor's signal.
    key = uuid.uuid5(uuid.NAMESPACE_OID, f"{old['dispatch']}:{reason}:{failed_id}")
    row.update(run_id=str(key), ts=datetime.now(timezone.utc).isoformat(), event_type="update",
               dispatch_event="quota_signal", provider="devin", model_actual=old["model_launched"],
               reason=reason, outcome="pending")
    if failed_id is not None:
        row["credential_id"] = failed_id
    try:
        ledger.append_record(row)
    except ledger.DuplicateRunError:
        pass


@contextmanager
def _hook_flags_file():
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
        yield handle, info


def _hook_flags_start():
    # A hook may write before the Orca receipt or the dispatch ledger row exists.
    try:
        with _hook_flags_file() as (_, info):
            return [info.st_dev, info.st_ino, info.st_size]
    except FileNotFoundError:
        return []
    except OSError as exc:
        print(f"dispatch: could not mark start of Claude hook flags: {exc}", file=sys.stderr)
        return None


def _handoff_hook_flags(old):
    context_id = old.get("hook_context_id")
    if not context_id:
        return []
    # Older attempts with a unique context can still be attributed. A legacy
    # retry sharing its checkpoint UUID has no reliable start boundary.
    start = old.get("hook_flags_start", [] if old["attempt"] == 1 or context_id != old["checkpoint_id"] else None)
    if start is None:
        return []
    try:
        with _hook_flags_file() as (handle, info):
            if start:
                device, inode, offset = start
                if (device, inode) != (info.st_dev, info.st_ino) or not 0 <= offset <= info.st_size:
                    print("dispatch: could not read predecessor's Claude hook flags: hook log was replaced or truncated",
                          file=sys.stderr)
                    return []
                handle.seek(offset)
            return sorted({row["flag"] for row in ledger.jsonl_records(handle)
                           if row.get("schema_version") == 1 and row.get("dispatch") == context_id
                           and row.get("task") == old["quota_task"] and isinstance(row.get("flag"), str)
                           and re.fullmatch(r"[a-z][a-z_]{0,63}", row["flag"])})
    except FileNotFoundError:
        return []
    except OSError as exc:
        print(f"dispatch: could not read Claude hook flags: {exc}", file=sys.stderr)
        return []


def _release_after_stop_fence(completed, revoked):
    if not isinstance(completed, str) or not isinstance(revoked, str):
        return False
    try:
        fence = datetime.fromisoformat(revoked)
        release = datetime.fromisoformat(completed)
    except ValueError:
        return False
    if fence.tzinfo is None:
        return False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", completed):
        # Orca stores release completion in SQLite UTC seconds. A release in the
        # same second as revocation is ordered by the fenced stop transaction.
        return release.replace(tzinfo=timezone.utc) >= fence.replace(microsecond=0)
    return release.tzinfo is not None and release > fence


def _released_worker_exited(shown, dispatch_id, task, worktree_id):
    # Fleet liveness alone does not distinguish who owned the released terminal.
    ctx, worker, projection, resource = (shown.get(k) for k in ("dispatch", "worker", "projection", "terminalResource"))
    if not all(isinstance(record, dict) for record in (ctx, worker, projection, resource)):
        return False
    handle = worker.get("agentTerminalHandle")
    residuals = worker.get("residualResources")
    resource_id = resource.get("id")
    return (
        (ctx.get("id"), ctx.get("taskId"), _field(ctx, "hostScope", "kind"), ctx.get("status"))
        == (dispatch_id, task, "local", "failed")
        and (worker.get("dispatchId"), worker.get("worktreeId"), worker.get("state"), worker.get("stage"))
        == (dispatch_id, worktree_id, "stopped", "process_stopped")
        and _field(shown, "observation", "status") == "exited"
        and _field(shown, "observation", "exactWorker") is True
        and isinstance(handle, str) and bool(handle)
        and ("terminal" in shown and shown["terminal"] is None
             or (_field(shown, "terminal", "handle") == handle and _field(shown, "terminal", "connected") is False))
        and (resource.get("ownerDispatchId"), resource.get("originDispatchId"), resource.get("worktreeId"),
             resource.get("terminalHandle"), resource.get("ownershipState"), resource.get("releaseState"))
        == (dispatch_id, dispatch_id, worktree_id, handle, "released", "released")
        # Orca can still list the exact agent terminal after its resource is released.
        and isinstance(residuals, list)
        and all(isinstance(entry, dict) and (entry.get("kind"), entry.get("role"), entry.get("id"))
                == ("terminal", "agent", handle) for entry in residuals)
        and resource.get("retainedReason") is None and resource.get("releaseError") is None
        and _release_after_stop_fence(resource.get("releaseCompletedAt"), ctx.get("capabilityRevokedAt"))
        and (projection.get("dispatchId"), projection.get("taskId"), _field(projection, "workspace", "id"),
             _field(projection, "stage", "dispatch"), _field(projection, "stage", "worker"),
             _field(projection, "stage", "detail")) == (dispatch_id, task, worktree_id, "failed", "stopped", "process_stopped")
        and isinstance(resource_id, str) and bool(resource_id)
        and (_field(projection, "resource", "id"), _field(projection, "resource", "ownerDispatchId"),
             _field(projection, "resource", "state"), _field(projection, "resource", "releaseState"),
             _field(projection, "resource", "terminalState")) == (resource_id, dispatch_id, "released", "released", "released")
    )


def _clean_release_stop_receipt(executable, stop, helpers):
    receipt = stop["result"]
    settled, action = receipt.get("alreadySettled"), receipt.get("processAction")
    if (type(settled) is not bool or not (action == "none" or (not settled and action == "closed_agent_terminal"))
            or any(receipt.get(key) is not None for key in ("warning", "helperWarning", "helperStopError", "lastError"))
            or any(helper.get("outcome") not in ("stopped", "already_finished") or helper.get("lastError") is not None
                   or helper.get("keptOpenBy") is not None for helper in helpers)):
        return False
    # Only a provably helper-aware local host can treat an omitted list as
    # empty. Bind the advertised capability to the runtime that issued the stop.
    runtime_id = _field(stop, "_meta", "runtimeId")
    if not isinstance(runtime_id, str) or not runtime_id:
        return False
    status = _orca_result(_run([executable, "status", "--environment", "local", "--json"]))
    capabilities = _field(status, "runtime", "capabilities")
    return (_field(status, "target", "kind") == "local" and _field(status, "runtime", "reachable") is True
            and _field(status, "runtime", "runtimeId") == runtime_id and isinstance(capabilities, list)
            and "orchestration.worker-stop-helpers.v1" in capabilities)


def _require_handoff_lane(old, *, rate_limited=False, delegated=True):
    if delegated and old.get("approver") == "delegate":
        raise DispatchError("quota wait: delegated approval authorizes no alternate or handoff; old worker was not stopped", WAIT)
    if old.get("route_lane") in (route_decision.OWNER_REVIEW_LANE, route_decision.OWNER_IMPLEMENT_LANE):
        reason = "rate_limit_429" if rate_limited else f"owner-pinned {old['role']} prohibits handoff"
        raise DispatchError(f"quota wait: {reason}; no alternate; the old worker was not stopped", WAIT)
    if _standing_approval(old) is not None:
        kind = "repair" if old.get("standing_repair_approval") is not None else "run"
        raise DispatchError(f"quota wait: a standing {kind} approval prohibits handoff; the old worker was not stopped", WAIT)
    if route_decision.requires_exact_lane(old["role"], old["model_launched"]):
        raise route_decision.DecisionError("exact override prohibits handoff; the old worker was not stopped")


def _require_latest(args):
    latest = _show("orchestration", "dispatch-show", "--task", args.task).get("dispatch")
    if not latest or latest["id"] != args.dispatch:
        raise DispatchError("old dispatch is no longer the latest attempt; no replacement started", 7)


def _handoff(args):
    old, signal = _predecessor_rows(args.dispatch, args.task)
    if old.get("approver") == "delegate":
        _require_handoff_lane(old)
    runtime_check = args.running_credential is not None or (signal and signal["reason"] == devin.SEAT_STOPPED)
    if not runtime_check:
        if not args.checkpoint.is_file():
            raise DispatchError("checkpoint must be a regular file")
        if not args.checkpoint.read_text(encoding="utf-8").strip():
            raise DispatchError("checkpoint is empty")
    _require_handoff_lane(old, rate_limited=args.rate_limited, delegated=False)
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

    _require_latest(args)
    current = old["model_launched"]
    rules = quota.load_rules()
    is_devin = common.provider_of(current) == "devin"
    family = "minimax" if old["role"] == "chore" and is_devin else routing.family_of(current, rules)
    key = routing.model_key(current, rules, family)
    if key is None:         # before any quota signal: a known seat stop would otherwise stop a worker nobody can replace
        raise DispatchError(f"{current} is not in the routing model table; the old worker was not stopped")
    if (args.weekly_exhausted or args.running_credential is not None) and not is_devin:
        raise DispatchError("weekly_exhausted and running credential checks require a Devin predecessor")
    weekly_error = is_devin and (signal is not None or args.weekly_exhausted or
                                  devin.is_weekly_error(ctx.get("lastFailure")))
    recorded_id = devin.credential_id(signal.get("credential_id")) if signal else None
    if weekly_error and recorded_id is not None and args.credential_id not in (None, recorded_id):
        raise DispatchError("credential id conflicts with the predecessor's quota signal")
    failed_id = recorded_id or args.credential_id
    running_id = args.running_credential
    if signal and signal["reason"] == devin.SEAT_STOPPED:
        if running_id is not None and running_id != recorded_id:
            raise DispatchError("running credential conflicts with the predecessor's telemetry")
        running_id = recorded_id
    if running_id is not None and weekly_error:
        if failed_id not in (None, running_id):
            raise DispatchError("running credential conflicts with the predecessor's quota signal")
        failed_id = running_id
    if not args.dry_run and weekly_error and running_id is None and (signal is None or failed_id != recorded_id):
        _record_weekly_signal(old, failed_id)
    try:
        selected, reason, override = _quota(old["role"], family, current, old["quota_task"], old["context_tokens"],
                                            rate_limited=args.rate_limited and not weekly_error, dry_run=args.dry_run,
                                            weekly_error=weekly_error, failed_id=failed_id, running_id=running_id)
    except DispatchError as exc:
        if exc.code != NO_USAGE or not (running_id is not None and weekly_error):
            raise
        selected, reason, override = None, devin.SEAT_STOPPED, {}  # fence a known stop even if no route can be proved
    same_devin = routing.selector_for(key, rules, "devin", routing.level_of(current))
    claude_scope = None
    if running_id is None:
        if (family not in ("claude", "gpt") or (selected == current and not weekly_error) or
                selected != same_devin):
            raise DispatchError("no same-model Devin handoff authorized by quota; old worker was not stopped", WAIT)
        _require_provider(profile, common.load_json(Path(common.policy_dir()) / "providers.json"), old["role"], selected)
    else:
        if not args.dry_run:
            _record_weekly_signal(old, running_id, devin.SEAT_STOPPED)
        if selected:
            approved = {c["selector"] for c in routing.candidates(key, rules, old["context_tokens"] or 0,
                                                                  routing.level_of(current))}
            policy = common.load_json(Path(common.policy_dir()) / "providers.json")
            if (selected not in approved or _provider_refusal(profile, policy, old["role"], common.provider_of(selected))):
                selected = None
            elif selected.startswith("anthropic/"):
                scope = old.get("claude_handoff_scope")
                if scope is not None:
                    claude_scope = _scope_bytes(dict({"scope": scope} if scope else {}, role=old["role"]))
                else:
                    selected = None  # an existing OMP attempt does not authorize an unscoped Claude launch
    path = _checkpoint_path(old["checkpoint_id"])
    if selected is not None and not args.dry_run:
        _prepare_scratch(_scratch_path(old["checkpoint_id"]), True, False, preflight=True)
    stop = _local("orchestration", "worker-stop", "--dispatch", args.dispatch)
    print(shlex.join(stop), flush=True)
    if args.dry_run:
        print("dispatch: dry run only; replacement requires a confirmed worker and helper stop", file=sys.stderr)
        sha = worktree["head"]
    else:
        stop_result = _orca_result(_run(stop), envelope=True)
        receipt = stop_result["result"]
        helpers = receipt.get("helpers", [])
        clean_stop_error = "Orca did not confirm a clean worker stop; no replacement started"
        if (receipt.get("dispatchId") != args.dispatch or receipt.get("state") != "stopped" or
                receipt.get("helperWarning") or receipt.get("helperStopError") or not isinstance(helpers, list) or
                any(not isinstance(helper, dict) or helper.get("state") != "stopped" for helper in helpers)):
            raise DispatchError(clean_stop_error, 7)
        stopped = _show("orchestration", "worker-show", "--dispatch", args.dispatch)
        verdict = _field(stopped, "projection", "liveness", "verdict")
        source = _field(stopped, "projection", "liveness", "source")
        if source == "resource_release" and verdict == "exited":
            if not _released_worker_exited(stopped, args.dispatch, args.task, worktree_id):
                raise DispatchError("Orca did not prove the old writer's terminal release; no replacement started", 7)
            if not _clean_release_stop_receipt(stop[0], stop_result, helpers):
                raise DispatchError(clean_stop_error, 7)
        elif (verdict, source) != ("exited", "execution_host") or not _field(stopped, "dispatch", "capabilityRevokedAt"):
            raise DispatchError("execution host did not prove the old writer exited; no replacement started", 7)
        _require_latest(args)
        sha = _show("worktree", "show", "--worktree", "id:" + worktree_id)["worktree"]["head"]
        brief = args.checkpoint.read_text(encoding="utf-8") if args.checkpoint.is_file() else ""
        if not brief.strip():
            raise DispatchError("worker stopped without a valid checkpoint; no replacement started", 7)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = common.exclusive_temp(path.parent, "resume-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(brief)
            os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)
    if selected is None:
        raise DispatchError("stopped Devin seat; no authorized replacement is available; resume from the checkpoint", WAIT)
    row = dict(dispatch_event="handoff", company=old["company"], bot=profile["bot"], item=old["item"], task=args.task,
               role=old["role"], model_requested=current, quota_task=old["quota_task"],
               lineage=old.get("lineage", old["quota_task"]),
               context_tokens=old["context_tokens"], checkpoint_id=old["checkpoint_id"], attempt=old["attempt"] + 1,
               retry_of=args.dispatch, from_model=current, to_model=selected, reason=reason, sha=sha, **override)
    fields = ("decision_id", "approver", "risk_flags", "override_by", "owner_ref", "auto_default", "auto_default_reasons",
              "jev_choice", "repair_round", "independence_waived_quota", "auto_family_flip", "flipped_from",
              "quota_evidence", "claude_handoff_scope", "unowned_storage")
    row.update({key: old[key] for key in fields if key in old})
    if route_decision.is_native_astra_plan(old["role"], selected):
        row["route_lane"] = _PLAN_LANE
    if not args.dry_run and (hook_flags := _handoff_hook_flags(old)):
        row["flags"] = hook_flags  # These describe retry_of, not the replacement process.
    # Orca forbids --task with --spec-file. The original spec tells the retry
    # to load the checkpoint we just installed, preserving the Task and Run.
    retry = ["--task", args.task, "--run", ctx["runId"], "--retry-of", args.dispatch]
    _start(lambda agent, model: [*retry, "--worktree", "id:" + worktree_id, "--agent", agent, "--model", model], row, selected,
           existing_worktree=worktree_id, dry_run=args.dry_run, claude_scope=claude_scope, retry=retry)


def _resume_exited(shown):
    ctx, worker = shown["dispatch"], shown["worker"]
    if (ctx.get("status") not in ENDED_DISPATCH or not ledger.timestamp(ctx.get("capabilityRevokedAt"))
            or worker.get("state") not in SETTLED_WORKER
            or _field(shown, "projection", "liveness", "verdict") != "exited"):
        return False
    source = _field(shown, "projection", "liveness", "source")
    if source == "execution_host":
        return True
    return source == "resource_release" and _released_worker_exited(
        shown, ctx["id"], ctx["taskId"], worker.get("worktreeId"))


def _require_helpers_exited(predecessor):
    # Orca keeps helper starts in their creator's Run. worker-list gives the retained dispatch IDs;
    # worker-show gives creatorDispatchId (Task parentage and the resource's worktree are not ancestry).
    ctx = predecessor["dispatch"]
    old_id, run_id = ctx["id"], ctx["runId"]
    cursor, cursors, attempts = None, set(), {}
    error = DispatchError("Orca could not prove a complete helper inventory for the predecessor", 7)
    while True:
        result = _show("orchestration", "worker-list", "--run", run_id, "--limit", "100",
                       *(("--cursor", cursor) if cursor else ()))
        if (result.get("scope") != {"source": "flag", "run": run_id} or result.get("partialHostErrors")
                or not isinstance(result.get("workers"), list)):
            raise error
        for row in result["workers"]:
            if not isinstance(row, dict):
                raise error
            dispatch_id = row.get("dispatchId")
            if (not isinstance(dispatch_id, str) or not dispatch_id or dispatch_id in attempts
                    or row.get("runId") != run_id):
                raise error
            shown = predecessor if dispatch_id == old_id else _show("orchestration", "worker-show", "--dispatch", dispatch_id)
            record = shown.get("dispatch") or {}
            if ((record.get("id"), record.get("taskId"), record.get("runId"), _field(shown, "worker", "dispatchId"))
                    != (dispatch_id, row.get("taskId"), run_id, dispatch_id)
                    or "creatorDispatchId" not in record):
                raise error
            attempts[dispatch_id] = record["creatorDispatchId"], _resume_exited(shown)
        page = result.get("page") or {}
        cursor = page.get("nextCursor")
        if page.get("hasMore") is False and cursor is None:
            if old_id not in attempts or len(attempts) != page.get("total"):
                raise error
            break
        if page.get("hasMore") is not True or not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise error
        cursors.add(cursor)

    children = {}
    for dispatch_id, (parent, _) in attempts.items():
        if parent is not None and (not isinstance(parent, str) or parent not in attempts and dispatch_id != old_id):
            raise error
        children.setdefault(parent, []).append(dispatch_id)
    seen, pending = {old_id}, children.get(old_id, []).copy()
    while pending:
        dispatch_id = pending.pop()
        if dispatch_id in seen:
            raise error
        if not attempts[dispatch_id][1]:
            raise DispatchError(f"Orca did not prove helper {dispatch_id} exited; no replacement started", 7)
        seen.add(dispatch_id)
        pending.extend(children.get(dispatch_id, ()))


def _require_resume_checkpoint(old):
    path = _checkpoint_path(old["checkpoint_id"])
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8") as checkpoint:
            if not stat.S_ISREG(os.fstat(checkpoint.fileno()).st_mode) or not checkpoint.read().strip():
                raise ValueError
    except (OSError, ValueError) as exc:
        raise DispatchError(f"resume requires a nonempty regular checkpoint: {path}") from exc


def _resume(args):
    old, _ = _predecessor_rows(args.dispatch, args.task)
    _require_handoff_lane(old)
    role, current, round_number = old["role"], old["model_launched"], old.get("repair_round")
    if (role != "implement" or type(round_number) is not int
            or not 1 <= round_number <= model_route.MAX_REPAIR_ROUNDS):
        raise DispatchError("resume requires a claimed implement repair round within the normal limit")
    if not old.get("lineage") or not old.get("quota_task"):
        raise DispatchError("predecessor has no verified lineage or original task key")
    repair = model_route.repair_path(old["company"], old["item"], old["lineage"], round_number, role)
    if not repair.is_file():
        raise DispatchError("original repair claim is missing; no replacement started", 7)
    with (nullcontext() if args.dry_run else _repair_lock(repair.parent, fcntl.LOCK_EX)):
        with os.fdopen(os.open(repair, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8") as claim:
            if not stat.S_ISREG(os.fstat(claim.fileno()).st_mode) or json.load(claim) != {"task": old["quota_task"]}:
                raise DispatchError("original repair claim does not bind the predecessor task", 7)
        _resume_claimed(args, old, current)


def _resume_claimed(args, old, current):
    role, round_number = old["role"], old["repair_round"]
    predecessor = _show("orchestration", "worker-show", "--dispatch", args.dispatch)
    ctx = predecessor["dispatch"]
    if ((ctx.get("id"), ctx.get("taskId"), _field(predecessor, "worker", "dispatchId"), old["task"])
            != (args.dispatch, args.task, args.dispatch, args.task) or not ctx.get("runId")):
        raise DispatchError("old dispatch does not match the requested task")
    worktree = _show("worktree", "show", "--worktree", args.worktree)["worktree"]
    worktree_id, path = worktree["id"], worktree["path"]
    if (_field(ctx, "hostScope", "kind") != "local" or worktree.get("hostId") != "local"
            or not Path(path).is_absolute() or worktree_id != f'{worktree["repoId"]}::{path}'
            or _field(predecessor, "worker", "worktreeId") != worktree_id or old.get("worktree_path") != path):
        raise common.ScopeError("predecessor does not own the requested local worktree")
    profile = common.load_active_profile(old["company"])
    common.require_profile_repo(profile, "id:" + worktree["repoId"])
    if old["bot"] != profile["bot"]:
        raise common.ScopeError("predecessor does not match the active profile bot")

    _require_latest(args)
    if (ctx.get("status") != "failed" or _field(predecessor, "worker", "state") not in ("failed", "stopped", "abandoned")
            or not _resume_exited(predecessor)):
        raise DispatchError("Orca did not prove the failed predecessor exited; no replacement started", 7)
    with open(common.ledger_path(), "rb") as handle:
        verdict = ledger.resume_verdict(handle, old)
    _require_resume_checkpoint(old)

    rules = quota.load_rules()
    family, key = routing.family_of(current, rules), routing.model_key(current, rules)
    if (not key or routing.selector_for(key, rules, level=routing.level_of(current)) != current
            or old.get("provider") != common.provider_of(current)):
        raise DispatchError("predecessor did not launch a verified native selector in the current routing table")
    _require_provider(profile, common.load_json(Path(common.policy_dir()) / "providers.json"), role, current)
    identity = dict(id=old["quota_task"], lineage=old["lineage"], role=role, send_backs=round_number)
    _, historical_flags, observed, _ = model_route.audit_history(identity, old["company"], old["item"])
    owner_flags = model_route.OWNER_FLAGS & (historical_flags | set(old.get("risk_flags") or ()))
    if owner_flags or old.get("independence_waived_quota") or observed > round_number:
        raise DispatchError("resume cannot bypass owner risk flags or a higher recorded repair round", ESCALATE)

    _require_helpers_exited(predecessor)
    _require_idle_omp_worktree(worktree_id, _RESUME_LANE)
    _prepare_scratch(_scratch_path(old["checkpoint_id"]), True, True, preflight=True)
    _quota(role, family, current, old["quota_task"], old["context_tokens"], dry_run=True,
           allow_devin_share=False, pin_current=True, native_only=True, resume=True)
    claude_scope = None
    if _harness(current)[0] == "claude":
        claude_scope = _scope_bytes({"role": role, "scope": old.get("claude_handoff_scope")})
    row = {key: old[key] for key in ("company", "bot", "item", "task", "role", "quota_task", "lineage",
                                    "context_tokens", "checkpoint_id", "repair_round", "risk_flags",
                                    "decision_id", "approver", "owner_ref", "override_by", "auto_default",
                                    "auto_default_reasons", "jev_choice", "claude_handoff_scope") if key in old}
    row.update(dispatch_event="handoff", attempt=old["attempt"] + 1, sha=worktree["head"],
               retry_of=args.dispatch, model_requested=current, from_model=current, to_model=current,
               reason="same_round_" + verdict.get("failure_kind", "abandoned"), resume_evidence=verdict["result_evidence"])
    if claude_scope is None:
        row["route_lane"] = _RESUME_LANE
    retry = ["--task", args.task, "--run", ctx["runId"], "--retry-of", args.dispatch]

    def claim_resume():
        # Keep the replay fence if Orca accepts a start but its receipt is lost.
        _require_latest(args)
        _ledger_attempt(row, current, "resume_attempt", outcome="pending", resume_result=verdict["run_id"])

    _start(lambda agent, model: [*retry, "--worktree", "id:" + worktree_id, "--agent", agent, "--model", model],
           row, current, existing_worktree=worktree_id, dry_run=args.dry_run, claude_scope=claude_scope,
           retry=retry, resume_guard=claim_resume)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv[:1] in (["handoff"], ["claim-recover"], ["resume"]) else None
    handoff = mode == "handoff"
    resume = mode == "resume"
    recovery = mode == "claim-recover"
    parser = argparse.ArgumentParser(prog=f"dispatch {mode}" if mode else "dispatch", description=__doc__)
    if not recovery:
        parser.add_argument("--worktree", required=handoff or resume, default="new-child")
    if recovery:
        parser.add_argument("--profile", required=True)
        parser.add_argument("--item", required=True, type=int)
        parser.add_argument("--lineage", required=True)
        parser.add_argument("--task", required=True)
        parser.add_argument("--round", required=True, type=int)
        parser.add_argument("--evidence", required=True, type=Path)
        action = parser.add_mutually_exclusive_group()
        action.add_argument("--dry-run", action="store_true", help="check and preview recovery (default)")
        action.add_argument("--apply", action="store_true", help="archive the claim, append an audit event, then release")
    elif handoff or resume:
        parser.add_argument("--dispatch", required=True)
        parser.add_argument("--task", required=True)
        parser.add_argument("--dry-run", action="store_true", help="preview without stopping or starting a worker or persisting state")
    if handoff:
        parser.add_argument("--checkpoint", required=True, type=Path)
        errors = parser.add_mutually_exclusive_group()
        errors.add_argument("--rate-limited", action="store_true", help="the current provider returned HTTP 429")
        errors.add_argument("--weekly-exhausted", action="store_true",
                            help="the exact Devin predecessor ended on failed_precondition: weekly usage quota exhausted")
        errors.add_argument("--running-credential", type=int,
                            help="check the exact running Devin credential for exhaustion or overage before fencing")
        parser.add_argument("--credential-id", type=int, help="known credential of that failed turn (optional)")
    elif mode is None:
        parser.add_argument("--profile", required=True)
        parser.add_argument("--item", required=True, type=int)
        parser.add_argument("--task-json", required=True)
        parser.add_argument("--spec-file", required=True, type=Path)
        parser.add_argument("--repo", required=True)
        parser.add_argument("--decision", help="apply an unused approval receipt on the audited Jev route")
        parser.add_argument("--selector", help="with --decision, assert the expected approved selector")
        parser.add_argument("--dry-run", action="store_true", help="preview without starting a worker or persisting state")
    parser.epilog = ("Exit 0: ready or successful dry run; 2: input or gate error; 3: no quota usage; "
                     "4: follow the approval diagnostic; 5: wait; 6: exhausted; "
                     "7: inspect Orca receipt, do not repeat blindly; 9: route decision refused; 10: scope refused; "
                     "11: needs_split (no route fits the task context).")
    args = parser.parse_args(argv[1:] if mode else argv)
    if handoff and args.credential_id is not None and not (args.weekly_exhausted and
                                                            devin.credential_id(args.credential_id)):
        parser.error("--credential-id requires --weekly-exhausted and a positive credential id")
    if handoff and args.running_credential is not None and not devin.credential_id(args.running_credential):
        parser.error("--running-credential requires a positive credential id")
    if mode is None and args.selector is not None and args.decision is None:
        parser.error("--selector requires --decision")
    try:
        if (mode is None or recovery) and args.item < 1:
            raise DispatchError("item must be positive")
        (_recover_claim if recovery else _handoff if handoff else _resume if resume else _dispatch)(args)
    except route_decision.DecisionError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        return route_decision.REFUSED
    except common.ScopeError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        if mode is None:
            _scope_owner_report(args, exc)
        return exc.exit_code
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ledger.LedgerError, quota.GateError,
            model_route.RouteRefused, DispatchError) as exc:
        if isinstance(exc, DispatchError) and exc.output:
            print(exc.output, end="")
        print(f"dispatch: {exc}", file=sys.stderr)
        return exc.code if isinstance(exc, DispatchError) else 2
    return 0
