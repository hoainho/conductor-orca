"""Bot entry point for a locally supervised, quota-gated Orca dispatch."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import uuid

from . import common, ledger, model_route, quota, route_decision, routing

BIN = Path(__file__).resolve().parents[1] / "bin"
NO_USAGE, ESCALATE, WAIT, EXHAUSTED = 3, 4, 5, 6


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


def _preview_route(args):
    task = common.load_json(Path(args.task_json))
    if not isinstance(task, dict):
        raise ValueError("task must be a JSON object")
    try:
        policy = common.load_json(Path(common.policy_dir()) / "providers.json")
    except (OSError, ValueError):
        policy = {}
    with tempfile.TemporaryDirectory(prefix="dispatch-route-") as folder:
        overrides = {"JEV_LOG": f"{folder}/judge", "CONDUCTOR_OTEL_LOG": f"{folder}/otel",
                     "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "disabled"}
        previous = {key: os.environ.get(key) for key in overrides}
        os.environ.update(overrides)
        try:
            return model_route.route(task, quota.load_rules(), policy, profile=args.profile, item=args.item, persist=False)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _route(args):
    if args.dry_run:
        route = _preview_route(args)
        status = model_route.exit_code(route)
        output = json.dumps(route, ensure_ascii=False, indent=1) + "\n"
    else:
        result = _run([sys.executable, "-I", "-B", BIN / "model-route", "--profile", args.profile, "--item",
                       str(args.item), "--task", args.task_json])
        status, output, route = result.returncode, result.stdout, None
        if status in (0, model_route.EXIT_REFUSED, ESCALATE, 3, model_route.EXIT_NEEDS_SPLIT):
            # Older model-route builds used exit 3 for an independence diagnostic.
            try:
                route = json.loads(output)
            except ValueError:
                pass
    if isinstance(route, dict):
        reasons = route.get("refusal_reasons")
        if status == 3 and route.get("role") in ("review", "verify") and (
                "cross_family_impossible" in (route.get("escalation_reasons") or ())):
            reasons = ["cross_family_impossible"]
        if status == model_route.EXIT_NEEDS_SPLIT and model_route.CONTEXT_LIMIT in (reasons or ()):
            print(output, end="")
            raise DispatchError("needs_split: no eligible route fits the task context", status)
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


def _quota(role, family, current, task, context, *, boundary=False, rate_limited=False, dry_run=False):
    cmd = [BIN / "quota-gate", "--role", role, "--family", family, "--current", current, "--task", task, "--no-notify"]
    if context is not None:
        cmd += ["--context-tokens", str(context)]
    if boundary:
        cmd += ["--boundary"]
    if rate_limited:
        cmd += ["--rate-limited"]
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
    action = decision["action"]
    if action in ("wait", "exhausted"):
        resets = ", ".join(f"{name}={pool['reset_at'] or 'unknown'}" for name, pool in decision["pools"].items())
        raise DispatchError(f"quota {action}: {decision['reason']}; weekly reset: {resets or 'unknown'}",
                            WAIT if action == "wait" else EXHAUSTED)
    if action not in ("continue", "handoff", "rotate_day") or (action == "handoff" and not decision["target"]):
        raise DispatchError("quota-gate returned no runnable selector")
    return decision["target"] or current, decision["reason"]


def _harness(selector):
    if not re.fullmatch(route_decision.SELECTOR_PATTERN, selector):
        raise DispatchError("expected a provider/model:level selector")
    provider, model = selector.split("/", 1)
    if provider == "anthropic" and model.startswith("claude-"):
        return "claude", model.split(":", 1)[0]
    if provider in ("openai-codex", "devin", "minimax-code"):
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
        return profile, ["--worktree", "id:" + existing], existing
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


def _start(flags, row, selected, spec=None, *, existing_worktree=None, dry_run=False, decision=None, repair_path=None):
    agent, model = _harness(selected)
    cmd = _local("orchestration", "worker-start", *flags(agent, model))
    # Orca Chat seeds a missing effort from its saved defaults, even for an OMP model with a :level suffix.
    if agent == "omp" or (agent == "claude" and (decision is not None or row.get("auto_default"))):
        cmd += ["--effort", routing.level_of(selected)]
    if decision is not None:
        route_decision.consume(decision, dry_run=dry_run)
    if repair_path is not None and not dry_run:
        # Keep the claim even if Orca does not confirm the outcome of the launch.
        repair_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(repair_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            _repeated_repair(row["repair_round"])
    print(shlex.join(cmd), flush=True)
    if dry_run:
        return
    result = _run(cmd, spec)
    receipt = _orca_result(result, start=True)
    print(result.stdout, end="", flush=True)
    dispatch_id, task_id, state = receipt.get("dispatchId"), receipt.get("taskId"), receipt.get("state")
    if state not in ("ready", "starting", "outcome_unknown") or not all(
            isinstance(value, str) and value for value in (dispatch_id, task_id)):
        raise DispatchError("Orca did not confirm a worker start; inspect its receipt before retrying", 7)
    effective = (receipt.get("launch") or {}).get("effective") or {}
    model_launched = selected if (effective.get("agent"), effective.get("model")) == (agent, model) else None
    worktree_id = existing_worktree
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
        raise DispatchError(f"worker start accepted; ledger write failed: {exc}; do not retry blindly", 7) from exc
    if model_launched is None:
        raise DispatchError(f"Orca did not confirm the selected launch model for {dispatch_id}; inspect the dispatch", 7)
    if state != "ready":
        raise DispatchError(f"Orca recorded {dispatch_id} ({state}); inspect it, do not start it again", 7)


def _dispatch(args):
    profile, placement, existing_worktree = _preflight(args)
    decision = None
    if args.decision is not None:
        rules = quota.load_rules()
        spec, route, decision = _approved_route(args, rules)
    else:
        spec = args.spec_file.read_bytes().decode("utf-8")
        route = _route(args)
        rules = quota.load_rules()
    task, role, requested = route["task"], route["role"], route["selector"]
    family = rules["models"][route["choice"]]["family"]
    _harness(requested)
    policy = common.load_json(Path(common.policy_dir()) / "providers.json")
    _require_provider(profile, policy, role, requested, decision)
    checkpoint_id = str(uuid.uuid4())
    task_key = str(task.get("id") or checkpoint_id)
    round_number = model_route.repair_round(task)
    repair_path = None
    if round_number:
        spec_hash = sha256(spec.encode("utf-8")).hexdigest()
        repair_path = _repair_path(args.profile, args.item, "spec:" + spec_hash, round_number)
        if os.path.lexists(repair_path):
            _repeated_repair(round_number)
        # Pre-lineage claims used the caller ID. Honour them after an upgrade, including renamed tasks.
        for row in model_route.audit_rows(args.profile, args.item, model_route.default_log_path()):
            previous = row["task"]
            if (previous.get("id") and model_route.repair_round(previous) == round_number and
                    os.path.lexists(_repair_path(args.profile, args.item, previous["id"], round_number))):
                _repeated_repair(round_number)
    selected, reason = _quota(role, family, requested, task_key, task.get("context_tokens"),
                              boundary=True, dry_run=args.dry_run)
    if selected != requested:
        if decision is not None:
            fallback = routing.selector_for(route["choice"], rules, "devin", routing.level_of(requested))
            if selected != fallback or routing.family_of(selected, rules) != family:
                raise route_decision.DecisionError("quota target is not the approved model on Devin")
        elif selected not in route["fallback_chain"] or (routing.family_of(selected, rules) != family and not (
                role == "chore" and any(entry.partition(":")[0] == selected.partition(":")[0]
                                        for entry in rules["chore_chain"]))):
            raise DispatchError("quota target is not in the approved model route")
        _require_provider(profile, policy, role, selected, decision)
    row = dict(dispatch_event="dispatch", company=args.profile, item=args.item, task=task_key, bot=profile["bot"], role=role,
               model_requested=requested, quota_task=task_key, context_tokens=task.get("context_tokens"),
               checkpoint_id=checkpoint_id, attempt=1, reason=reason)
    if round_number:
        row["repair_round"] = round_number
    if decision is not None:
        row.update(decision_id=decision["id"], approver=decision["approver"], risk_flags=decision["risk_flags"])
        row.update({key: decision[key] for key in ("override_by", "owner_ref") if decision.get(key) is not None})
        if route["independence_waived_quota"]:
            row["independence_waived_quota"] = True
    else:
        row.update({key: route[key] for key in ("auto_default", "auto_default_reasons", "jev_choice", "risk_flags")
                    if key in route})
    _start(lambda agent, model: [*placement, "--agent", agent, "--model", model, "--item", str(args.item),
                                "--spec-file", "-"], row, selected, _checkpoint_spec(spec, _checkpoint_path(checkpoint_id)),
           existing_worktree=existing_worktree, dry_run=args.dry_run, decision=decision, repair_path=repair_path)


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
        raise common.ScopeError("old dispatch does not own the requested local worktree")
    profile = common.load_active_profile(old["company"])
    common.require_profile_repo(profile, "id:" + worktree["repoId"])

    def require_latest():
        latest = _show("orchestration", "dispatch-show", "--task", args.task).get("dispatch")
        if not latest or latest["id"] != args.dispatch:
            raise DispatchError("old dispatch is no longer the latest attempt; no replacement started", 7)

    require_latest()
    current = old["model_launched"]
    rules = quota.load_rules()
    family = routing.family_of(current, rules)
    selected, reason = _quota(old["role"], family, current, old["quota_task"], old["context_tokens"],
                              rate_limited=args.rate_limited)
    key = routing.model_key(current, rules, family)
    if (not key or family not in ("claude", "gpt") or selected == current or
            selected != routing.selector_for(key, rules, "devin", routing.level_of(current))):
        raise DispatchError("no same-model Devin handoff authorized by quota; old worker was not stopped", WAIT)
    _require_provider(profile, common.load_json(Path(common.policy_dir()) / "providers.json"), old["role"], selected)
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
               context_tokens=old["context_tokens"], checkpoint_id=old["checkpoint_id"], attempt=old["attempt"] + 1,
               retry_of=args.dispatch, from_model=current, to_model=selected, reason=reason, sha=sha)
    fields = ("decision_id", "approver", "risk_flags", "override_by", "owner_ref", "auto_default", "auto_default_reasons",
              "jev_choice", "repair_round", "independence_waived_quota")
    row.update({key: old[key] for key in fields if key in old})
    # Orca forbids --task with --spec-file. The original spec tells the retry
    # to load the checkpoint we just installed, preserving the Task and Run.
    _start(lambda agent, model: ["--task", args.task, "--run", ctx["runId"], "--retry-of", args.dispatch,
                                "--worktree", "id:" + worktree_id, "--agent", agent, "--model", model], row, selected,
           existing_worktree=worktree_id)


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
        print(f"dispatch: {exc}", file=sys.stderr)
        return exc.code if isinstance(exc, DispatchError) else 2
    return 0
