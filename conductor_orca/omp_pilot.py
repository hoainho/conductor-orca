"""Scoped item-24 pilot runner: one writing OMP parent plus up to six children (read-only readers, or implementers with
disjoint write paths) on one shared worktree, run by native `omp task`.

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
MAX_PHASES = 4                  # sequential phases of one task; the task still has at most omp_slots.MAX_CHILDREN children
CUMULATIVE_USD_CEILING = 10     # same ceiling as one plan's max_cost_usd, applied to the sum of a task's phases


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


def preflight_models(plan, run=None, env=None):
    """Every pinned selector must exist and carry a non-zero catalog price, or --max-cost cannot bind it. `env` is the
    environment the producer will launch with, so the catalog checked is the one it will actually use."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env))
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
    """-> dict of parent messages and task results from the `--mode json` stream. Unparseable lines are counted. The first
    terminal row per child is kept; a repeated id is recorded in `duplicates` (replayed or conflicting evidence)."""
    parent, results, duplicates, bad = [], {}, [], 0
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
                        if row["id"] in results:
                            duplicates.append(row["id"])
                        else:
                            results[row["id"]] = row
    return {"parent": parent, "results": results, "duplicates": sorted(set(duplicates)), "bad_lines": bad, "agent_ended": ended}


def endpoint_summary(path, offset=0):
    """Summarise a loopback fixture endpoint's own request log (JSON lines from ops/omp-pilot/mock_provider.py) from byte
    `offset`, with the delivery outcomes it appended to the sidecar `<path>.delivery`. This is independent of the
    producer's stream: it counts every request the endpoint received, including tool-less auxiliary ones, repeated
    sequence numbers (replayed evidence) and requests the client abandoned. A request with no recorded delivery
    outcome is `undelivered`, never assumed served."""
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    delivery = {}
    try:
        with open(path + ".delivery", errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("delivered"), bool):
                    delivery[row.get("seq")] = row["delivered"]
    except OSError:
        pass
    seen, summary = set(), {"requests": 0, "auxiliary": 0, "aborted": 0, "undelivered": 0, "duplicates": 0, "bad_lines": 0,
                            "input_tokens": 0, "output_tokens": 0, "by_model": {}, "source": "loopback endpoint log",
                            "sha256": hashlib.sha256(data).hexdigest()}
    for line in data.decode(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            summary["bad_lines"] += 1
            continue
        seq = row.get("seq") if isinstance(row, dict) else None
        if not isinstance(seq, int) or isinstance(seq, bool):
            summary["bad_lines"] += 1
            continue
        if seq in seen:
            summary["duplicates"] += 1
            continue
        seen.add(seq)
        summary["requests"] += 1
        if not row.get("tools"):
            summary["auxiliary"] += 1
        summary["by_model"][str(row.get("model"))] = summary["by_model"].get(str(row.get("model")), 0) + 1
        outcome = delivery.get(seq)
        if outcome is True:
            summary["input_tokens"] += int(row.get("prompt_tokens") or 0)
            summary["output_tokens"] += int(row.get("completion_tokens") or 0)
        elif outcome is False:
            summary["aborted"] += 1
        else:
            summary["undelivered"] += 1
    return summary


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


def _token_reconciliation(stream_tokens, endpoint, stream_requests):
    """Compare stream token totals with the endpoint's delivered totals only where both measure the same thing: every
    endpoint request attributed to a stream row (same count), all of them delivered exactly once with no torn records, and a
    stream without a cache split (the endpoint's prompt_tokens carries none, so cached tokens cannot be lined up with it).
    Anything else is `not_comparable`, never `matched`; equal request counts alone prove nothing about tokens."""
    if endpoint is None:
        return {"status": "unavailable", "reason": "no independent endpoint evidence", "stream_tokens": stream_tokens,
                "endpoint_tokens": None}
    endpoint_tokens = {"input": endpoint["input_tokens"], "output": endpoint["output_tokens"]}
    result = {"stream_tokens": stream_tokens, "endpoint_tokens": endpoint_tokens}
    blockers = []
    if endpoint["requests"] != stream_requests:
        blockers.append("%d endpoint request(s) against %d stream-attributed" % (endpoint["requests"], stream_requests))
    for field, label in (("aborted", "aborted"), ("undelivered", "undelivered"), ("duplicates", "duplicate"), ("bad_lines", "unparseable")):
        if endpoint[field]:
            blockers.append("%d %s endpoint record(s)" % (endpoint[field], label))
    if stream_tokens["cache_read"] or stream_tokens["cache_write"]:
        blockers.append("the stream splits cache read/write tokens (%d/%d) that the endpoint's prompt_tokens does not, so the "
                        "units differ" % (stream_tokens["cache_read"], stream_tokens["cache_write"]))
    if blockers:
        return dict(result, status="not_comparable", reason="; ".join(blockers))
    if (stream_tokens["input"], stream_tokens["output"]) != (endpoint_tokens["input"], endpoint_tokens["output"]):
        return dict(result, status="mismatch", reason="stream input/output %d/%d against endpoint-delivered %d/%d over %d matching requests" % (
            stream_tokens["input"], stream_tokens["output"], endpoint_tokens["input"], endpoint_tokens["output"], stream_requests))
    return dict(result, status="matched", reason=None)


def build_evidence(plan, parsed, guard_events, exit_info, group_empty, elapsed_s, endpoint=None, group_cleanup="none"):
    """Settlement evidence plus accounting. Three different things are kept apart: `stream` (what the producer's own stream
    attributes to a message/child row), `catalog_estimate_usd` (omp catalog price x those stream tokens: an estimate, not
    a bill) and `whole_tree` (requests the independent endpoint log saw). Anything the stream cannot attribute makes the
    accounting partial and no actual spend is reported."""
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
    stream_requests = len(parsed["parent"]) + child_requests
    partial = []
    if not complete:
        partial.append("a message or child result carries no cost total")
    if not parsed["parent"] or not parsed["agent_ended"]:
        partial.append("the parent stream is missing or did not end cleanly")
    if parsed["bad_lines"]:
        partial.append("%d unparseable stream lines" % parsed["bad_lines"])
    if parsed.get("duplicates"):
        partial.append("duplicate terminal result for child %s: replayed or conflicting evidence is not summed" % parsed["duplicates"])
    aborted = sorted(k for k, v in parsed["results"].items() if v.get("aborted"))
    if aborted:
        partial.append("aborted children %s: in-flight requests are not fully measured" % aborted)
    missing = sorted(set(e.get("spawnKey") for e in guard_events if e.get("ev") == "spawn_allowed") - set(parsed["results"]))
    if missing:
        partial.append("spawned children without a result row: %s" % missing)
    whole = {"status": "unknown", "source": None, "scope": "producer process tree only"}
    if endpoint is None:
        whole["reasons"] = ["no independent endpoint request evidence"]
        partial.append("no independent endpoint evidence: tool-less auxiliary, aborted and duplicate requests of the process "
                       "tree cannot be attributed to a stream row, so the whole-tree total is unknown")
    else:
        reasons = []
        if endpoint["aborted"]:
            reasons.append("%d aborted request(s): usage of abandoned in-flight work is not measured" % endpoint["aborted"])
        if endpoint["undelivered"]:
            reasons.append("%d undelivered request record(s) without a delivery outcome" % endpoint["undelivered"])
        if endpoint["duplicates"]:
            reasons.append("%d duplicate request record(s): replayed endpoint evidence" % endpoint["duplicates"])
        if endpoint["bad_lines"]:
            reasons.append("%d unparseable endpoint log line(s)" % endpoint["bad_lines"])
        unattributed = max(0, endpoint["requests"] - stream_requests)
        if endpoint["requests"] < stream_requests:
            reasons.append("fewer endpoint requests (%d) than the stream claims (%d): conflicting evidence" % (
                endpoint["requests"], stream_requests))
        whole.update(status="complete" if not reasons else "partial", source=endpoint["source"], reasons=reasons,
                     requests=endpoint["requests"], auxiliary=endpoint["auxiliary"], aborted=endpoint["aborted"],
                     duplicates=endpoint["duplicates"], unattributed_requests=unattributed,
                     input_tokens=endpoint["input_tokens"], output_tokens=endpoint["output_tokens"],
                     by_model=endpoint["by_model"], endpoint_log_sha256=endpoint["sha256"])
        partial += ["whole tree: " + r for r in reasons]
        if unattributed:
            partial.append("%d endpoint requests were served but only %d stream-attributed: %d unattributed "
                           "(%d tool-less auxiliary request(s) carry no stream cost)" % (
                               endpoint["requests"], stream_requests, unattributed, endpoint["auxiliary"]))
    reconciliation = _token_reconciliation(_add(parent_tokens, child_tokens), endpoint, stream_requests)
    if reconciliation["status"] in ("mismatch", "not_comparable"):
        partial.append("token reconciliation not established (%s): %s" % (reconciliation["status"], reconciliation["reason"]))
    observed = round(parent_cost + child_cost, 6)
    # An actual is a billed amount. Nothing here observes billing: the stream prices tokens at catalog rates and the endpoint
    # log counts requests and delivered tokens, so no path in this runner may report `actual_usd` and the store charges the
    # reserved worst case instead. Matching request counts or tokens make the estimate better supported, never billed.
    return {"producer_exit": exit_info, "group_empty": group_empty, "group_cleanup": group_cleanup, "spawned": spawned,
            "children": children, "parent_models": parent_models, "actual_usd": None,
            "execution": {"parent_messages": len(parsed["parent"]), "parent_stream_ended": bool(parsed["agent_ended"])},
            "accounting": {"complete": not partial, "partial_reasons": partial,
                           "whole_tree": whole,
                           "token_reconciliation": reconciliation,
                           "billing": {"status": "no independent billing evidence", "actual_usd": None},
                           "excluded_scope": ["enclosing outer Orca actor: its requests and spend are not measured here",
                                              "provider-side billing and quota: not observed by this runner"],
                           "stream": {"requests": stream_requests, "parent_requests": len(parsed["parent"]),
                                      "child_requests": child_requests,
                                      "tokens": _add(parent_tokens, child_tokens)},
                           "catalog_estimate_usd": observed if complete else None,
                           "usd_lower_bound_observed": observed,
                           "elapsed_s": round(elapsed_s, 3), "parent_requests": len(parsed["parent"]),
                           "child_requests": child_requests, "parent_tokens": parent_tokens,
                           "child_tokens": child_tokens,
                           "usd_basis": "omp catalog price x stream tokens: an estimate, not a bill, not an actual, not a whole-tree "
                                        "total and not a shared hard cap; actual_usd stays null without independent billing evidence",
                           "denied": denied, "stream_bad_lines": parsed["bad_lines"]}}


# ---------------------------------------------------------------- run

def _group_empty(pgid):
    """True: no member remains. False: a member remains. None: the group could not be observed (never read as empty)."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return None
    return False


def _kill_group(pgid, proc):
    """Terminate the producer's own process group and return whether it is verifiably empty: True, False (a member
    survived SIGKILL) or None (cannot observe). Only the group this runner created is ever signalled (pgid is the
    launched leader's pid, never the runner's own group) and only while a member is observed to remain; a group that is
    unobservable at the start is never signalled blindly. After a signal, a transient observation failure (a zombie
    member reads as EPERM on macOS until its parent reaps it) is polled out within the grace period."""
    if pgid != proc.pid or pgid <= 1 or pgid == os.getpgrp():
        return None
    state = _group_empty(pgid)
    if state is not False:
        return state
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return True
        except OSError:
            pass                                  # not signalled: the wait below only observes
        deadline = time.monotonic() + KILL_GRACE_S
        while time.monotonic() < deadline:
            proc.poll()                           # reap the leader so a zombie never reads as a live member
            if _group_empty(pgid) is True:
                return True
            time.sleep(0.05)
    proc.poll()
    return _group_empty(pgid)


def execution_outcome(plan, evidence, interrupted=None):
    """Did the producer actually do the work? -> {"succeeded": bool, "problems": [...]}. Settlement only proves the
    processes are gone and capacity is free; this reads the verified results: producer exit 0, a parent stream that
    recorded a model turn and ended, and every planned child spawned with a terminal result that exited 0 and was not
    aborted or on a fallback model. A plan with no children legitimately has none to check. Anything missing is a failure,
    never assumed fine."""
    problems = []
    if interrupted:
        problems.append("interrupted: %s" % interrupted)
    code = (evidence.get("producer_exit") or {}).get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        problems.append("producer exit status is missing")
    elif code != 0:
        problems.append("producer exited %d" % code)
    execution = evidence.get("execution") or {}
    if not execution.get("parent_messages"):
        problems.append("the parent stream recorded no model turn")
    if not execution.get("parent_stream_ended"):
        problems.append("the parent stream did not end cleanly")
    spawned = evidence.get("spawned") or []
    results = evidence.get("children") or {}
    for child in plan["children"]:
        row = results.get(child["id"])
        if child["id"] not in spawned:
            problems.append("planned child %s was never spawned" % child["id"])
        elif not isinstance(row, dict):
            problems.append("planned child %s has no result" % child["id"])
        elif row.get("exit_code") != 0 or isinstance(row.get("exit_code"), bool):
            problems.append("child %s exited %r" % (child["id"], row.get("exit_code")))
        elif row.get("aborted"):
            problems.append("child %s was aborted" % child["id"])
        elif row.get("fallback"):
            problems.append("child %s ran a fallback model" % child["id"])
    return {"succeeded": not problems, "problems": problems}


WAIT_SLACK_S = 30
EXECUTION_FAILED = 5            # CLI exit: the reservation settled but the producer's work did not succeed


def run_pilot(plan, *, conn, run_dir, prompt, limits, pool_usd, observe, external_heavy=None, preflight=True,
              clock=time.time, wait_s=None, fixture_agent_dir=None, endpoint_log=None, endpoint_offset=0, writer_token=None):
    """Reserve -> run the one producer -> settle on evidence. Returns the report dict; raises before spawning.
    Paid mode stays blocked: only plans whose every provider is a loopback fixture (models.yml in `fixture_agent_dir`)
    may run, and that same directory is exported to the producer as PI_CODING_AGENT_DIR so the checked configuration is the
    launched one. `endpoint_log` (the fixture endpoint's own request log, read from byte `endpoint_offset`) is the only
    source of whole-tree request evidence; without it the whole tree is reported unknown."""
    blockers = paid_blockers(plan, fixture_agent_dir)
    if blockers:
        raise PaidBlocked("paid mode is blocked: " + "; ".join(blockers))
    audit_write_scopes(plan)
    env = dict(os.environ, NO_COLOR="1")
    if fixture_agent_dir:
        env["PI_CODING_AGENT_DIR"] = os.path.realpath(fixture_agent_dir)
    if preflight:
        preflight_models(plan, env=env)
    os.makedirs(run_dir, exist_ok=True)
    paths = write_runtime(plan, run_dir)
    env["OMP_PILOT_POLICY"] = paths["policy"]
    reservation = omp_slots.reserve(conn, plan, limits=limits, observe=observe, pool_usd=pool_usd,
                                    external_heavy=external_heavy, writer_token=writer_token)
    if reservation["reused"]:
        raise omp_slots.ReservationConflict("cohort already reserved as %s; settle or reconcile it first" % reservation["reservation_id"])
    rid, token = reservation["reservation_id"], reservation["token"]
    started = clock()
    interrupted, cancel, terminated = None, None, False
    with open(paths["stream"] + ".raw", "wb") as out, open(paths["stderr"] + ".raw", "wb") as err:
        try:
            proc = subprocess.Popen(omp_argv(plan, paths, prompt), cwd=plan["worktree"], stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=err, start_new_session=True, env=env)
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
                terminated = True
                _kill_group(pgid, proc)
    # A member can outlive its leader (a helper the producer left behind). Escalate only when one is observed to remain;
    # an unobservable group is never signalled and keeps the slot.
    group = _group_empty(pgid)
    if group is False:
        terminated = True
        group = _kill_group(pgid, proc)
    cleanup = ("unverified" if group is None else "survived" if group is False else "terminated" if terminated else "none")
    elapsed = clock() - started
    for name in ("stream", "stderr"):
        with open(paths[name] + ".raw", errors="replace") as src, open(paths[name], "w") as dst:
            dst.write(redact(src.read()))
        os.remove(paths[name] + ".raw")
    parsed = parse_stream(paths["stream"])
    exit_info = {"pid": proc.pid, "code": proc.returncode}
    endpoint = endpoint_summary(endpoint_log, endpoint_offset) if endpoint_log else None
    evidence = build_evidence(plan, parsed, read_guard_events(paths["guard_events"]), exit_info, group, elapsed,
                              endpoint=endpoint, group_cleanup=cleanup)
    if interrupted == "wall-clock timeout":
        # A timeout is ambiguous about what the children were doing: keep the lease for reconciliation.
        omp_slots.mark_unsettled(conn, rid, "producer wall-clock timeout")
        settlement = {"reservation_id": rid, "settled": False, "already": False, "problems": ["producer wall-clock timeout"]}
    else:
        settlement = omp_slots.settle(conn, rid, evidence)
    execution = execution_outcome(plan, evidence, interrupted)
    report = {"schema_version": 1, "reservation_id": rid, "plan_sha256": omp_slots.plan_hash(plan),
              "omp_argv": [a for a in omp_argv(plan, paths, "<prompt>")], "interrupted": interrupted,
              "settlement": settlement, "evidence": evidence, "execution": execution,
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


def validate_phases(plans):
    """A task's sequential phases: one task, one canonical worktree, one enclosing dispatch; at most MAX_PHASES phases,
    omp_slots.MAX_CHILDREN children and CUMULATIVE_USD_CEILING worst-case dollars in total. Write ownership may overlap
    ACROSS phases only because the parent runner proves phase N settled before phase N+1 reserves; inside one phase
    overlapping write scopes remain refused by `validate_plan`. Plans must already be validated."""
    if not plans:
        raise omp_slots.PlanError("a phased run needs at least one phase")
    if len(plans) > MAX_PHASES:
        raise omp_slots.PlanError("%d phases exceed the cap of %d" % (len(plans), MAX_PHASES))
    first = plans[0]
    for plan in plans[1:]:
        for key, label in (("worktree", "worktree"), ("task_id", "task"), ("parent_dispatch", "dispatch"), ("host", "host")):
            if plan[key] != first[key]:
                raise omp_slots.PlanError("phases must name the same %s (%r vs %r)" % (label, first[key], plan[key]))
    ids, agent_pin = [], {}
    for plan in plans:
        for child in plan["children"]:
            if child["id"] in ids:
                raise omp_slots.PlanError("child id %s repeats across phases" % child["id"])
            ids.append(child["id"])
            if agent_pin.setdefault(child["agent"], child["selector"]) != child["selector"]:
                raise omp_slots.PlanError("agent %s is pinned to two different selectors across phases" % child["agent"])
    if len(ids) > omp_slots.MAX_CHILDREN:
        raise omp_slots.PlanError("%d children across phases exceed the cap of %d" % (len(ids), omp_slots.MAX_CHILDREN))
    total = sum(omp_slots.worst_case_usd(plan) for plan in plans)
    if total > CUMULATIVE_USD_CEILING + 1e-9:
        raise omp_slots.PlanError("cumulative worst case %.2f USD across phases exceeds the ceiling of %s" % (
            total, CUMULATIVE_USD_CEILING))


def _phase_hook(after_phase, index, report):
    """-> (stop reason or None, hook record). A hook that returns false or raises stops the sequence; a raise is recorded
    instead of escaping, so the caller still gets every phase that did run and an honest incomplete outcome."""
    try:
        keep_going = after_phase(index, report)
    except Exception as exc:                  # KeyboardInterrupt/SystemExit still propagate (the runner releases on the way out)
        return ("the parent hook raised after phase %d: %s: %s" % (index, type(exc).__name__, exc),
                {"result": "raised", "error": "%s: %s" % (type(exc).__name__, exc)})
    if not keep_going:
        return "stopped by the parent after phase %d" % index, {"result": "stopped"}
    return None, {"result": "continue"}


def run_phases(plans, *, conn, run_dir, prompt, limits, pool_usd, observe, after_phase=None, external_heavy=None, **run_kw):
    """Parent-scheduled sequential phases of one task on one shared worktree (the overlap queue/handoff OMP 19.1.0 has no
    native hook for). The task claims one writer lease on the canonical worktree before the first phase and holds it
    through every producer phase AND the parent's integration/Git/test hook between phases (the hook is the one place the
    parent itself writes); it is released only when no reservation of that worktree remains open, so a failed, timed-out
    or unobservable phase keeps ownership while a producer or helper may still be live. Provider, budget and member
    settlement stay separate: phase N+1 is reserved only after phase N settled (producer exited, group verified empty).

    Lifecycle settlement is not success. A phase advances, and `after_phase(index, report)` (integration, Git, acceptance
    tests: never a child) runs, only when the phase settled AND `report["execution"]["succeeded"]` (producer exit 0, every
    planned child spawned and exited 0, a parent stream that ended). The hook must return true to continue; false or a
    raise stops the sequence. Returns {"phases": [{"index", "status": settled|failed|unsettled|not_run, ...}],
    "completed": bool, "writer_lease": {...}}: `completed` is true only when every phase ran, executed successfully and
    the hook (if any) approved each one."""
    validate_phases(plans)
    prompts = list(prompt) if isinstance(prompt, (list, tuple)) else [prompt] * len(plans)
    if len(prompts) != len(plans):
        raise omp_slots.PlanError("%d prompts for %d phases" % (len(prompts), len(plans)))
    first = plans[0]
    lease = omp_slots.claim_writer(conn, first["task_id"], first["worktree"], first["parent_dispatch"], host=first["host"])
    phases, halt = [], None
    try:
        for index, plan in enumerate(plans):
            if halt:
                phases.append({"index": index, "status": "not_run", "reason": halt})
                continue
            phase_kw = dict(run_kw)
            if phase_kw.get("endpoint_log") and os.path.exists(phase_kw["endpoint_log"]):
                phase_kw["endpoint_offset"] = os.path.getsize(phase_kw["endpoint_log"])     # only this phase's requests
            report = run_pilot(plan, conn=conn, run_dir=os.path.join(run_dir, "phase-%d" % index), prompt=prompts[index],
                               limits=limits, pool_usd=pool_usd, observe=observe, external_heavy=external_heavy,
                               writer_token=lease["token"], **phase_kw)
            entry = {"index": index, "report": report}
            phases.append(entry)
            if not report["settlement"]["settled"]:
                entry["status"] = "unsettled"
                halt = "previous phase is not settled (phase %d); no later phase may write" % index
            elif not report["execution"]["succeeded"]:
                entry["status"] = "failed"
                halt = "phase %d settled but did not execute successfully: %s" % (index, "; ".join(report["execution"]["problems"]))
            else:
                entry["status"] = "settled"
                if after_phase is not None:
                    halt, entry["hook"] = _phase_hook(after_phase, index, report)
    finally:
        released = _release_task_writer(conn, lease)
    return {"phases": phases, "completed": all(p["status"] == "settled" for p in phases) and halt is None,
            "writer_lease": released}


def _release_task_writer(conn, lease):
    """Release the task's writer lease unless a reservation of its worktree is still open or the store cannot be read: in
    both cases ownership is kept and the reason reported (never raised over the original outcome)."""
    try:
        outcome = omp_slots.release_writer(conn, lease["lease_id"], lease["token"])
    except omp_slots.SlotError as exc:
        outcome = {"released": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
    return dict(outcome, lease_id=lease["lease_id"])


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
    """`--corroborate` takes one JSON record per worker: {dispatch, selector, incarnation, source, observed_at_ms}. It is
    bound to that dispatch, its execution incarnation and a fresh observation at classification time."""
    out = {}
    for item in values or []:
        try:
            claim = json.loads(item)
        except ValueError:
            raise omp_slots.PlanError("--corroborate expects one JSON record, got %r" % item[:60])
        problem = omp_slots.corroboration_shape_problem(claim)
        if problem:
            raise omp_slots.PlanError("--corroborate: %s" % problem)
        if claim["dispatch"] in out:
            raise omp_slots.PlanError("--corroborate names dispatch %s twice" % claim["dispatch"])
        out[claim["dispatch"]] = claim
    return out


CORROBORATE_HELP = ("JSON {dispatch, selector, incarnation, source, observed_at_ms}: a provider claim for a live worker with no "
                    "exact model, bound to its dispatch, execution incarnation and a fresh observation")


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
        p.add_argument("--corroborate", action="append", help=CORROBORATE_HELP)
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
    release = sub.add_parser("release-writer", help="operator recovery: release a task writer lease orphaned by a crashed "
                             "runner; refused while any reservation of its worktree is open")
    release.add_argument("lease_id")
    inventory = sub.add_parser("inventory", help="read-only: caller's CLI visibility versus the strict all-Run inventory")
    inventory.add_argument("--corroborate", action="append", help=CORROBORATE_HELP)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "inventory":
            report = omp_slots.inventory_diagnostic(load_omp_config(args.omp_config), corroborated=_corroborations(args.corroborate))
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["inventory"]["complete"] else 3
        if args.cmd == "status":
            conn = omp_slots.connect(args.db)
            rows = [dict(r) for r in conn.execute(
                "SELECT id, task_id, parent_dispatch, state, heavy, worst_case_usd, actual_usd FROM reservations ORDER BY created_at")]
            body = {"reservations": rows}
            try:
                body["open_members"] = omp_slots.open_members(conn)
                body["writer_leases"] = omp_slots.writer_leases(conn)
            except omp_slots.OccupancyUnknown as exc:        # a malformed store is reported, never read as empty
                body.update(open_members=None, writer_leases=None, persistence_error=str(exc))
            print(json.dumps(body, indent=2, default=str))
            return 0 if "persistence_error" not in body else 3
        if args.cmd == "release-writer":
            result = omp_slots.release_writer(omp_slots.connect(args.db), args.lease_id)
            print(json.dumps(result, indent=2))
            return 0 if result["released"] else 3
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
        print(json.dumps({k: report[k] for k in ("reservation_id", "settlement", "execution", "report_path")}, indent=2))
        if not report["settlement"]["settled"]:
            return 3
        return 0 if report["execution"]["succeeded"] else EXECUTION_FAILED   # settled is not successful
    except (omp_slots.SlotError, OSError, ValueError, KeyError) as exc:
        code = getattr(exc, "exit_code", 2)
        print(json.dumps({"verdict": "error", "error": "%s: %s" % (type(exc).__name__, exc), "exit": code}), file=sys.stderr)
        return code


if __name__ == "__main__":
    sys.exit(main())
