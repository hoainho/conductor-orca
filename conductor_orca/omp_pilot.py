"""Scoped item-24 pilot runner: one writing OMP parent plus up to six read-only children, run by native `omp task`.

Authority boundary: this runs a single `omp -p` producer in its own process group, behind a reservation in
`omp_slots`. Native OMP does the spawning, model resolution, request budgets and cost cap; `ops/omp-pilot/pilot-guard.ts`
(loaded with --no-extensions) is the only policy hook and fails closed. Nothing here makes a hard runtime-wide cap:
a direct `omp`/`orca` launch that skips `omp_slots.reserve` is outside its authority.
"""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse

from . import omp_slots
from .common import load_omp_config, load_policy, load_yaml, policy_dir, provider_of

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
GUARD_SOURCE = os.path.join(ROOT, "ops", "omp-pilot", "pilot-guard.ts")
SUPPORTED_OMP = "19.1.0"
_SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._~+/=-]{16,}|"
                     r"(?i:api[_-]?key|token|secret|password)\"?\s*[:=]\s*\"?[^\s\",}]{8,})")
KILL_GRACE_S = 10


def omp_bin():
    return os.environ.get("OMP", "omp")


# ---------------------------------------------------------------- generated runtime config

def overlay_settings(plan):
    """Native 19.1 settings applied as a --config overlay. Every key was verified against `omp config list`."""
    children = plan["children"]
    budget = plan["budget"]
    return {
        "retry": {"modelFallback": False, "usageAwareFallback": False, "rateLimitWalksChain": False},
        "contextPromotion": {"enabled": False},
        "async": {"enabled": False},
        "eval": {"py": False, "js": False},
        "prewalk": {"enabled": False},
        "advisor": {"enabled": False},
        "memory": {"backend": "off"},
        "task": {
            "batch": True,
            "speculativeLaunch": False,      # speculative launches skip extension tool_call handlers
            "autoParallel": "off",
            "crossInstance": False,
            "perCallModel": "off",
            "enableEffort": False,
            "steps": False,
            "structured": False,
            "prewalk": False,
            "isolation": {"enabled": False},
            "workerThreads": 0,
            "maxRecursionDepth": 1 if children else 0,
            "maxConcurrency": max(1, len(children)),
            "maxRuntimeMs": int(budget["max_runtime_ms_per_child"]),
            "softRequestBudget": int(budget["max_requests_per_child"]),
            "softRequestBudgetNotice": True,
            "agentSoftRequestBudget": {c["agent"]: int(budget["max_requests_per_child"]) for c in children},
            "agentModelOverrides": {},
            "agentPrewalk": {}, "agentPrewalkAuto": {}, "agentAdvisor": {}, "agentAccountPools": {},
        },
    }


def agent_markdown(agent, selector, role, writes=False):
    if writes:
        return ("---\nname: %s\ndescription: Scoped writer for role %s (pilot, pinned %s).\nmodel: %s\n"
                "tools: [read, grep, glob, write]\nspawns: false\nprewalk: false\nadvisor: false\n---\n"
                "Read and write only the files named in your assignment, inside the one shared worktree; report briefly, "
                "then finish. You cannot run commands or tests, use the network, touch Git, or spawn agents.\n") % (
                    agent, role, selector, selector)
    return ("---\nname: %s\ndescription: Read-only fixture reader for role %s (pilot, pinned %s).\nmodel: %s\n"
            "tools: [read, grep, glob]\nspawns: false\nprewalk: false\nadvisor: false\n---\n"
            "Read only the files named in your assignment, report findings briefly, then finish. You cannot write, run "
            "commands, use the network or spawn agents.\n") % (agent, role, selector, selector)


def guard_policy(plan, events_path):
    return {"root": plan["worktree"], "events_path": events_path, "max_children": len(plan["children"]),
            "parent_tools": plan["parent_tools"],
            "children": {c["id"]: {"agent": c["agent"], "selector": c["selector"], "scope": c["scope"],
                                   "write": c.get("write", [])} for c in plan["children"]}}


def write_runtime(plan, run_dir):
    """Materialise guard extension, agent files, overlay and policy under run_dir. Returns a path dict."""
    ext = os.path.join(run_dir, "ext")
    os.makedirs(os.path.join(ext, "agents"), exist_ok=True)
    shutil.copyfile(GUARD_SOURCE, os.path.join(ext, "index.ts"))
    seen = {}
    for child in plan["children"]:
        seen[child["agent"]] = (child["selector"], child["role"], bool(child.get("write")))
    for agent, (selector, role, writes) in seen.items():
        with open(os.path.join(ext, "agents", agent + ".md"), "w") as f:
            f.write(agent_markdown(agent, selector, role, writes))
    paths = {"ext": ext, "overlay": os.path.join(run_dir, "overlay.json"),
             "policy": os.path.join(run_dir, "guard-policy.json"), "guard_events": os.path.join(run_dir, "guard-events.jsonl"),
             "stream": os.path.join(run_dir, "stream.jsonl"), "stderr": os.path.join(run_dir, "stderr.txt"),
             "report": os.path.join(run_dir, "report.json")}
    with open(paths["overlay"], "w") as f:       # JSON is valid YAML; `--config` accepts it
        json.dump(overlay_settings(plan), f, indent=2)
    with open(paths["policy"], "w") as f:
        json.dump(guard_policy(plan, paths["guard_events"]), f, indent=2)
    open(paths["guard_events"], "a").close()
    return paths


def omp_argv(plan, paths, prompt):
    argv = [omp_bin(), "-p", "--mode", "json", "--no-session", "--no-extensions", "-e", paths["ext"],
            "--config", paths["overlay"], "--no-skills", "--no-rules", "--no-title",
            "--tools", ",".join(plan["parent_tools"]),
            "--model", plan["parent"]["selector"],
            "--max-cost", "%g" % plan["budget"]["max_cost_usd"],
            "--max-time", "%ds" % int(plan["budget"]["max_parent_time_s"]),
            "--cwd", plan["worktree"]]
    if plan["children"]:
        roster = "; ".join("%s -> agent %s" % (c["id"], c["agent"]) for c in plan["children"])
        argv += ["--append-system-prompt",
                 "Pilot rules: spawn children only through one task call whose items use exactly these name -> agent "
                 "pairs and no other fields than name, agent, task, solutionSpace: %s." % roster]
    return argv + [prompt]


# ---------------------------------------------------------------- preflight

class PaidBlocked(omp_slots.SlotError):
    exit_code = 4


def loopback_url(url):
    host = urllib.parse.urlparse(url).hostname if isinstance(url, str) else None
    return host in ("127.0.0.1", "localhost", "::1")


def paid_blockers(plan, fixture_agent_dir=None):
    """Reasons a plan may not use a billable provider. An empty list is only possible for synthetic loopback fixtures:
    installed OMP 19.1.0 offers no upper financial bound, so no paid path can be proven and none is invented."""
    blockers = []
    providers = {omp_slots.provider_of(plan["parent"]["selector"])} | {omp_slots.provider_of(c["selector"]) for c in plan["children"]}
    models = {}
    if fixture_agent_dir:
        try:
            models = (load_yaml(os.path.join(fixture_agent_dir, "models.yml")) or {}).get("providers") or {}
        except (OSError, ValueError, AttributeError):
            models = {}
    paid = sorted(p for p in providers if not loopback_url((models.get(p) or {}).get("baseUrl")))
    if paid:
        blockers += [
            "providers %s are not proven loopback fixtures; provider eligibility and quota are not verified by this runner" % paid,
            "no defensible whole-tree financial bound: omp --max-cost is a per-process catalog-price estimate that lets in-flight "
            "requests overshoot, and the enclosing outer actor is outside it; soft request/wall-time caps are not a dollar bound",
            "usage completeness cannot be verified: tool-less auxiliary and aborted requests are not attributable to a member"]
    return blockers


def audit_write_scopes(plan):
    """Fail closed before launch: a write scope must be free of symlinks (in its existing ancestors and below)."""
    root = plan["worktree"]
    for child in plan["children"]:
        for rel in child.get("write", []):
            target = os.path.normpath(os.path.join(root, rel))
            existing = target
            while not os.path.lexists(existing):
                existing = os.path.dirname(existing)
            if os.path.realpath(existing) != existing:
                raise omp_slots.PlanError("write scope %s of %s passes through a symlink" % (rel, child["id"]))
            if os.path.isdir(target):
                for base, dirs, files in os.walk(target):
                    for name in dirs + files:
                        if os.path.islink(os.path.join(base, name)):
                            raise omp_slots.PlanError("write scope %s of %s contains a symlink (%s)" % (rel, child["id"], name))


def preflight_models(plan, run=None):
    """Every pinned selector must exist and carry a non-zero catalog price, or --max-cost cannot bind it."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=120))
    result = run([omp_bin(), "models", "--json", "--no-extensions"])
    if result.returncode:
        raise omp_slots.SlotError("omp models failed: %s" % result.stderr.strip()[:200])
    try:
        catalog = json.loads(result.stdout).get("models") or []
    except ValueError as exc:
        raise omp_slots.SlotError("omp models returned invalid JSON: %s" % exc)
    priced = {"%s/%s" % (m.get("provider"), m.get("id")): m.get("cost") or {} for m in catalog if isinstance(m, dict)}
    version = run([omp_bin(), "--version"])
    if SUPPORTED_OMP not in (version.stdout or ""):
        raise omp_slots.SlotError("omp %s is required; found %r" % (SUPPORTED_OMP, (version.stdout or "").strip()))
    members = [plan["parent"]["selector"]] + [c["selector"] for c in plan["children"]]
    for selector in members:
        cost = priced.get(selector.split(":", 1)[0])
        if cost is None:
            raise omp_slots.SlotError("model %s is not in the omp catalog" % selector)
        if not (cost.get("input") or cost.get("output")):
            raise omp_slots.SlotError("model %s has no catalog price: --max-cost cannot bound it" % selector)


# ---------------------------------------------------------------- evidence

def redact(text):
    return _SECRET.sub("[REDACTED]", text)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def _tokens(usage):
    usage = usage or {}
    return {"input": int(usage.get("input") or 0), "cache_read": int(usage.get("cacheRead") or 0),
            "cache_write": int(usage.get("cacheWrite") or 0), "output": int(usage.get("output") or 0)}


def _add(a, b):
    return {k: a[k] + b[k] for k in a}


def parse_stream(path):
    """-> dict of parent messages and task results from the `--mode json` stream. Unparseable lines are counted."""
    parent, results, bad = [], {}, 0
    ended = False
    with open(path, errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                bad += 1
                continue
            kind = event.get("type")
            if kind == "message_end" and (event.get("message") or {}).get("role") == "assistant":
                parent.append(event["message"])
            elif kind == "agent_end":
                ended = True
            elif kind == "tool_execution_end" and event.get("toolName") == "task":
                for row in ((event.get("result") or {}).get("details") or {}).get("results") or []:
                    if isinstance(row, dict) and isinstance(row.get("id"), str):
                        results[row["id"]] = row
    return {"parent": parent, "results": results, "bad_lines": bad, "agent_ended": ended}


def read_guard_events(path):
    rows = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    rows.append({"ev": "unparseable"})
    except OSError:
        pass
    return rows


def build_evidence(plan, parsed, guard_events, exit_info, group_empty, elapsed_s):
    parent_models = sorted({"%s/%s" % (m.get("provider"), m.get("model")) for m in parsed["parent"]})
    parent_tokens = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
    parent_cost, complete = 0.0, True
    for message in parsed["parent"]:
        parent_tokens = _add(parent_tokens, _tokens(message.get("usage")))
        total = ((message.get("usage") or {}).get("cost") or {}).get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            parent_cost += total
        else:
            complete = False
    children, child_tokens, child_cost, child_requests = {}, {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}, 0.0, 0
    for child_id, row in parsed["results"].items():
        usage = row.get("usage") or {}
        cost = (usage.get("cost") or {}).get("total")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            child_cost += cost
        else:
            complete = False
        child_tokens = _add(child_tokens, _tokens(usage))
        child_requests += int(row.get("requests") or 0)
        children[child_id] = {"exit_code": row.get("exitCode"), "agent": row.get("agent"),
                              "resolved_model": row.get("resolvedModelIdentity"),
                              "fallback": bool(row.get("resolvedModelIsFallback")), "aborted": bool(row.get("aborted")),
                              "requests": row.get("requests"), "duration_ms": row.get("durationMs"),
                              "tokens": _tokens(usage), "cost_usd": cost}
    spawned = [e.get("spawnKey") for e in guard_events if e.get("ev") == "spawn_allowed"]
    denied = [{k: e.get(k) for k in ("ev", "tool", "child", "spawnKey", "reason")}
              for e in guard_events if str(e.get("ev", "")).endswith("denied")]
    partial = []
    if not complete:
        partial.append("a message or child result carries no cost total")
    if not parsed["parent"] or not parsed["agent_ended"]:
        partial.append("the parent stream is missing or did not end cleanly")
    if parsed["bad_lines"]:
        partial.append("%d unparseable stream lines" % parsed["bad_lines"])
    aborted = sorted(k for k, v in parsed["results"].items() if v.get("aborted"))
    if aborted:
        partial.append("aborted children %s: in-flight requests are not fully measured" % aborted)
    missing = sorted(set(e.get("spawnKey") for e in guard_events if e.get("ev") == "spawn_allowed") - set(parsed["results"]))
    if missing:
        partial.append("spawned children without a result row: %s" % missing)
    actual = round(parent_cost + child_cost, 6) if not partial else None
    return {"producer_exit": exit_info, "group_empty": group_empty, "spawned": spawned, "children": children,
            "parent_models": parent_models, "actual_usd": actual,
            "accounting": {"complete": not partial, "partial_reasons": partial,
                           "usd_lower_bound_observed": round(parent_cost + child_cost, 6),
                           "elapsed_s": round(elapsed_s, 3), "parent_requests": len(parsed["parent"]),
                           "child_requests": child_requests, "parent_tokens": parent_tokens,
                           "child_tokens": child_tokens, "usd_api_equivalent": actual,
                           "usd_basis": "omp catalog price x observed tokens; not a bill and not a shared hard cap",
                           "denied": denied, "stream_bad_lines": parsed["bad_lines"]}}


# ---------------------------------------------------------------- run

def _kill_group(pgid, proc):
    for sig, wait in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, KILL_GRACE_S)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            break
        try:
            proc.wait(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            continue


def _group_empty(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


WAIT_SLACK_S = 30


def run_pilot(plan, *, conn, run_dir, prompt, limits, pool_usd, observe, external_heavy=None, preflight=True,
              clock=time.time, wait_s=None, fixture_agent_dir=None):
    """Reserve -> run the one producer -> settle on evidence. Returns the report dict; raises before spawning.
    Paid mode stays blocked: only plans whose every provider is a loopback fixture (models.yml in `fixture_agent_dir`)
    may run."""
    blockers = paid_blockers(plan, fixture_agent_dir)
    if blockers:
        raise PaidBlocked("paid mode is blocked: " + "; ".join(blockers))
    audit_write_scopes(plan)
    if preflight:
        preflight_models(plan)
    os.makedirs(run_dir, exist_ok=True)
    paths = write_runtime(plan, run_dir)
    reservation = omp_slots.reserve(conn, plan, limits=limits, observe=observe, pool_usd=pool_usd,
                                    external_heavy=external_heavy)
    if reservation["reused"]:
        raise omp_slots.ReservationConflict("cohort already reserved as %s; settle or reconcile it first" % reservation["reservation_id"])
    rid, token = reservation["reservation_id"], reservation["token"]
    started = clock()
    interrupted, cancel = None, None
    with open(paths["stream"] + ".raw", "wb") as out, open(paths["stderr"] + ".raw", "wb") as err:
        try:
            proc = subprocess.Popen(omp_argv(plan, paths, prompt), cwd=plan["worktree"], stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=err, start_new_session=True,
                                    env=dict(os.environ, OMP_PILOT_POLICY=paths["policy"], NO_COLOR="1"))
        except OSError:
            omp_slots.release_unstarted(conn, rid, token)
            raise
        pgid = proc.pid
        try:
            omp_slots.record_producer(conn, rid, proc.pid, omp_slots.process_start(proc.pid))
        except BaseException:
            _kill_group(pgid, proc)               # never leave an unbound producer running
            omp_slots.mark_unsettled(conn, rid, "producer started but could not be bound to its reservation")
            raise
        try:
            proc.wait(timeout=plan["budget"]["max_parent_time_s"] + WAIT_SLACK_S if wait_s is None else wait_s)
        except subprocess.TimeoutExpired:
            interrupted = "wall-clock timeout"
        except BaseException as exc:               # KeyboardInterrupt / SystemExit: cancellation
            interrupted, cancel = "cancelled: %s" % type(exc).__name__, exc
        finally:
            if proc.returncode is None:
                _kill_group(pgid, proc)
    elapsed = clock() - started
    for name in ("stream", "stderr"):
        with open(paths[name] + ".raw", errors="replace") as src, open(paths[name], "w") as dst:
            dst.write(redact(src.read()))
        os.remove(paths[name] + ".raw")
    parsed = parse_stream(paths["stream"])
    exit_info = {"pid": proc.pid, "code": proc.returncode}
    evidence = build_evidence(plan, parsed, read_guard_events(paths["guard_events"]), exit_info, _group_empty(pgid), elapsed)
    if interrupted == "wall-clock timeout":
        # A timeout is ambiguous about what the children were doing: keep the lease for reconciliation.
        omp_slots.mark_unsettled(conn, rid, "producer wall-clock timeout")
        settlement = {"reservation_id": rid, "settled": False, "already": False, "problems": ["producer wall-clock timeout"]}
    else:
        settlement = omp_slots.settle(conn, rid, evidence)
    report = {"schema_version": 1, "reservation_id": rid, "plan_sha256": omp_slots.plan_hash(plan),
              "omp_argv": [a for a in omp_argv(plan, paths, "<prompt>")], "interrupted": interrupted,
              "settlement": settlement, "evidence": evidence,
              "artifacts": {name: {"path": paths[name], "sha256": sha256_file(paths[name])}
                            for name in ("stream", "stderr", "guard_events", "overlay", "policy")},
              "limits": {"enforced": ["native --max-cost (in-flight requests may overshoot)", "native --max-time",
                                      "native task.agentSoftRequestBudget (force-stop at 1.5x)", "task.maxRuntimeMs",
                                      "guard tool/model/scope policy"],
                         "not_enforced": ["runtime-wide cap over launches that bypass omp_slots.reserve",
                                          "shared cross-process dollar cap"]}}
    with open(paths["report"], "w") as f:
        json.dump(report, f, indent=2, sort_keys=True)
    report["report_path"] = paths["report"]
    if cancel is not None:
        raise cancel
    return report


# ---------------------------------------------------------------- CLI

def _load_plan(path, args):
    with open(path) as f:
        plan = json.load(f)
    policy = load_policy(args.policy_dir or policy_dir())
    if args.profile not in policy["profiles"]:
        raise omp_slots.PlanError("unknown profile %r" % args.profile)
    omp_config = load_omp_config(args.omp_config)
    omp_slots.validate_plan(plan, providers=policy["providers"], profile=policy["profiles"][args.profile],
                            omp_config=omp_config)
    return plan, policy, omp_config


def _corroborations(values):
    out = {}
    for item in values or []:
        dispatch, sep, selector = item.partition("=")
        if not sep or not omp_slots._ID.match(dispatch) or not omp_slots._SELECTOR.match(selector):
            raise omp_slots.PlanError("--corroborate expects <dispatch>=<provider/model>, got %r" % item)
        out[dispatch] = selector
    return out


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="omp-pilot", description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="personal")
    parser.add_argument("--policy-dir")
    parser.add_argument("--omp-config")
    parser.add_argument("--db")
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check-plan")
    check.add_argument("plan")
    for name in ("reserve", "run"):
        p = sub.add_parser(name)
        p.add_argument("plan")
        p.add_argument("--pool-usd", type=float, required=True, help="shared concurrent worst-case USD pool")
        p.add_argument("--corroborate", action="append", help="<dispatch>=<provider/model> for an observed worker with no model")
        p.add_argument("--external-heavy", type=int)
        if name == "run":
            p.add_argument("--prompt-file", required=True)
            p.add_argument("--run-dir", required=True)
            p.add_argument("--skip-preflight", action="store_true")
    settle = sub.add_parser("settle")
    settle.add_argument("reservation_id")
    settle.add_argument("evidence")
    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            conn = omp_slots.connect(args.db)
            rows = [dict(r) for r in conn.execute(
                "SELECT id, task_id, parent_dispatch, state, heavy, worst_case_usd, actual_usd FROM reservations ORDER BY created_at")]
            print(json.dumps({"reservations": rows, "open_members": omp_slots.open_members(conn)}, indent=2, default=str))
            return 0
        if args.cmd == "settle":
            conn = omp_slots.connect(args.db)
            with open(args.evidence) as f:
                loaded = json.load(f)
            result = omp_slots.settle(conn, args.reservation_id, loaded.get("evidence", loaded))
            print(json.dumps(result, indent=2))
            return 0 if result["settled"] else 3
        plan, policy, omp_config = _load_plan(args.plan, args)
        if args.cmd == "check-plan":
            print(json.dumps({"verdict": "valid", "plan_sha256": omp_slots.plan_hash(plan),
                              "members": len(omp_slots.plan_members(plan))}))
            return 0
        conn = omp_slots.connect(args.db)
        observe = omp_slots.make_observer(omp_config, corroborated=_corroborations(args.corroborate))
        limits = policy["providers"].get("limits") or {}
        if args.cmd == "reserve":
            print(json.dumps(omp_slots.reserve(conn, plan, limits=limits, observe=observe, pool_usd=args.pool_usd,
                                               external_heavy=args.external_heavy), indent=2))
            return 0
        with open(args.prompt_file) as f:
            prompt = f.read()
        report = run_pilot(plan, conn=conn, run_dir=args.run_dir, prompt=prompt, limits=limits, pool_usd=args.pool_usd,
                           observe=observe, external_heavy=args.external_heavy, preflight=not args.skip_preflight)
        print(json.dumps({k: report[k] for k in ("reservation_id", "settlement", "report_path")}, indent=2))
        return 0 if report["settlement"]["settled"] else 3
    except (omp_slots.SlotError, OSError, ValueError, KeyError) as exc:
        code = getattr(exc, "exit_code", 2)
        print(json.dumps({"verdict": "error", "error": "%s: %s" % (type(exc).__name__, exc), "exit": code}), file=sys.stderr)
        return code


if __name__ == "__main__":
    sys.exit(main())
