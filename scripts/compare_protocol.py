#!/usr/bin/env python3
"""Repeatable baseline-vs-candidate comparison for the parent-dispatch path. It performs no cutover and writes only its own report.

Arms run one after the other on the SAME intended jobs (one job per --worktrees entry, in order); the second arm starts only after
every worker of the first has reached a successful terminal state, so no arm ever launches onto a checkout the other still holds:
  baseline  = the live pin's caller path: `<pin>/bin/pick <profile> <role>` then a direct `orca orchestration worker-start --json`
              (the pin has no bin/dispatch and no bin/preflight; heavy phases run unwrapped)
  candidate = `<candidate>/bin/dispatch ...` and heavy phases through `<candidate>/bin/preflight heavy`
Treatment differences are recorded, not hidden: both arms are given the same spec file, but the candidate's dispatcher appends its
trusted heavy-job directive; the candidate is passed the typed budget declared in the spec file (`--budget-usd/--budget-time` override
only when the file has none).

A job counts only with evidence, never from a process exit status alone:
  1. the start output is parsed as the installed structured receipt (baseline: `worker-start` envelope; candidate: the dispatch
     receipt). A missing/blank dispatch or task id, `ok:false`, a state other than `ready`, an unobserved turn, a non-zero exit or
     a missing envelope is `launch_failed`/`missing_id`/`ambiguous`, never a launch;
  2. the dispatch is then observed with `worker-show --full` until Orca reports a terminal projection (bounded by --settle-timeout and
     --call-timeout). Success requires projection.outcome=succeeded, stage.dispatch=completed, dispatch.status=completed with a
     parseable completedAt, the receipt's own dispatch/task ids, and a workspace that is the job's checkout. `failed`,
     any other outcome, `in_progress` at the deadline (`unsettled_timeout`) and unparseable evidence are never successes;
  3. timestamps are ordered and bound to that evidence: queued_at <= start_at <= launched_at <= observed_at (local wall clock), the
     dispatch's own createdAt within the call window and its completedAt between createdAt and observed_at (Orca stamps whole
     seconds, so TOLERANCE_S is allowed). completed_at is Orca's `completedAt`, never the time the start call returned.
The comparison is VALID only if both arms completed exactly the same non-empty intended job set (identity = job index + canonical
checkout), each with one launch attempt and one distinct dispatch (no dispatch is shared between jobs or arms), and the requested
heavy phases succeeded in both. Equal counts of different jobs, duplicates, 0/0, failures, ambiguity and timeouts are invalid.
Raw start output and the last show record of every job are kept under <out>/<arm>/job-<i>/ with their sha256 in the report, also
for failures; if an arm does not settle, the next arm is not started and the report says which checkouts may still be in use.
Percentiles are nearest-rank over successful jobs, reported with n; n < 20 is labelled `coarse`.
Endpoints: `--mode native` talks to the installed Orca and needs CONDUCTOR_COMPARE_NATIVE=coordinator-authorized (the coordinator's
step after an independent APPROVE). `--mode fixture` is for disposable stand-in executables only and needs
CONDUCTOR_COMPARE_FIXTURE=disposable-endpoints; the report names the mode. Request/token counters are not read here."""
import argparse
import calendar
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time

TOLERANCE_S = 1.0                    # Orca timestamps are whole seconds
BUDGET = re.compile(r"^conductor-budget: max_cost_usd=(\d{1,6}(?:\.\d{1,4})?) max_time=(\d{1,6}[smh])$", re.M)
SUCCESS = "completed"


def pct(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(math.ceil(q * len(ordered))) - 1)]


def summarize(values):
    return {"n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95), "max": max(values) if values else None,
            "coarse": len(values) < 20}


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def orca_ts(text):
    """Epoch seconds of an Orca timestamp ('2026-11-24 16:08:35' or ISO), UTC; None if absent or unparseable."""
    if not isinstance(text, str):
        return None
    found = re.match(r"^(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d):(\d\d)", text)
    return float(calendar.timegm(tuple(int(x) for x in found.groups()) + (0, 0, 0))) if found else None


def same_dir(a, b):
    try:
        return bool(a and b) and os.path.samefile(a, b)
    except OSError:
        return False


# ---------------------------------------------------------------- receipts
def _json(text):
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def parse_start(arm, exit_code, stdout):
    """Structured receipt -> {"ok", "status", "why", "dispatch", "task", "run"}. `status` is `started` only for an accepted start with
    both ids; otherwise launch_failed | missing_id | ambiguous."""
    out = {"ok": False, "status": "launch_failed", "why": None, "dispatch": None, "task": None, "run": None}
    data = _json(stdout)
    if data is None:
        out["why"] = "no JSON receipt on stdout (exit %s)" % exit_code
        return out
    if arm == "baseline":
        result = data.get("result") if isinstance(data.get("result"), dict) else None
        if data.get("ok") is not True or result is None:
            error = data.get("error") if isinstance(data.get("error"), dict) else {}
            info = error.get("data") if isinstance(error.get("data"), dict) else {}
            recovery = info.get("recovery") if isinstance(info.get("recovery"), dict) else {}
            unknown = recovery.get("disposition") == "outcome_unknown" or (result or {}).get("state") == "outcome_unknown"
            out["why"] = "worker-start envelope is not ok:true with a result (exit %s)%s" % (exit_code, "; the outcome is unknown" if unknown else "")
            out["status"] = "ambiguous" if unknown else "launch_failed"
            return out
        state, unobserved = result.get("state"), result.get("turnStart") == "unobserved" or result.get("stage") == "turn_start_unobserved"
        ids = (result.get("dispatchId"), result.get("taskId"), result.get("runId") or (result.get("run") or {}).get("id"))
    else:
        if data.get("verdict") != "launched" or data.get("code") != "launched":
            out["why"] = "dispatch receipt verdict %r code %r (exit %s)" % (data.get("verdict"), data.get("code"), exit_code)
            out["status"] = "ambiguous" if data.get("verdict") in ("start_outcome_unknown",) else "launch_failed"
            return out
        result = data.get("dispatch") if isinstance(data.get("dispatch"), dict) else {}
        state, unobserved = result.get("state"), bool(result.get("accepted_unobserved"))
        ids = (result.get("dispatch"), result.get("task"), result.get("run"))
    if exit_code != 0:
        out["why"] = "start exited %s although a receipt was printed" % exit_code
        return out
    out.update(dispatch=ids[0] if isinstance(ids[0], str) and ids[0].strip() else None,
               task=ids[1] if isinstance(ids[1], str) and ids[1].strip() else None,
               run=ids[2] if isinstance(ids[2], str) and ids[2].strip() else None)
    if state != "ready" or unobserved:
        out.update(status="ambiguous", why="start state %r%s is not an observed ready start" % (state, " (turn unobserved)" if unobserved else ""))
        return out
    if not out["dispatch"] or not out["task"]:
        out.update(status="missing_id", why="receipt has no dispatch id and task id")
        return out
    out.update(ok=True, status="started")
    return out


def classify_show(record, expected, checkout):
    """('success'|'failed'|'in_progress'|'invalid', why, facts) for one `worker-show --full` result object."""
    shown = record.get("dispatch") if isinstance(record.get("dispatch"), dict) else {}
    proj = record.get("projection") if isinstance(record.get("projection"), dict) else {}
    stage = proj.get("stage") if isinstance(proj.get("stage"), dict) else {}
    worker = record.get("worker") if isinstance(record.get("worker"), dict) else {}
    facts = {"outcome": proj.get("outcome"), "stage": stage, "status": shown.get("status"), "created_at": shown.get("createdAt"),
             "completed_at": shown.get("completedAt")}
    if shown.get("id") != expected["dispatch"] or proj.get("dispatchId", proj.get("id")) != expected["dispatch"]:
        return "invalid", "show record is for dispatch %r, not %s" % (shown.get("id"), expected["dispatch"]), facts
    if shown.get("taskId") != expected["task"]:
        return "invalid", "show record task %r is not the receipt's task %s" % (shown.get("taskId"), expected["task"]), facts
    outcome = proj.get("outcome")
    if outcome == "in_progress" and stage.get("dispatch") not in ("completed", "failed"):
        return "in_progress", None, facts
    if outcome == "failed" or stage.get("dispatch") == "failed":
        return "failed", "Orca reports outcome %r (%s)" % (outcome, stage.get("detail")), facts
    if outcome != "succeeded" or stage.get("dispatch") != "completed" or shown.get("status") != "completed":
        return "invalid", "outcome %r / stage %r / status %r is not a successful completion" % (outcome, stage.get("dispatch"), shown.get("status")), facts
    if orca_ts(shown.get("completedAt")) is None or orca_ts(shown.get("createdAt")) is None:
        return "invalid", "completed dispatch has no parseable createdAt/completedAt", facts
    where = str(worker.get("worktreeId") or "").split("::", 1)[-1]
    if not same_dir(where, checkout):
        return "invalid", "worker workspace %r is not the job checkout %s" % (worker.get("worktreeId"), checkout), facts
    return "success", None, facts


def check_times(row):
    """None when the job's timestamps are ordered and bound to the Orca record, else the reason."""
    q, s, l, o = row["queued_at"], row["start_at"], row["launched_at"], row["observed_at"]
    created, done = orca_ts(row["evidence"]["created_at"]), orca_ts(row["evidence"]["completed_at"])
    if not (q <= s <= l <= o):
        return "local timestamps are not ordered queued<=start<=launched<=observed"
    if not (s - TOLERANCE_S <= created <= l + TOLERANCE_S):
        return "dispatch createdAt is outside the start call window"
    if not (created <= done <= o + TOLERANCE_S):
        return "completedAt is not between createdAt and the observation"
    return None


# ---------------------------------------------------------------- one arm
def _orca(args, extra):
    return [args.orca, "orchestration"] + extra + ["--environment", "local", "--json"]


def launch(args, arm, i, spec, spec_path, budget, env, t0, outdir):
    """One start attempt for job i; returns the job row (never raises on a failing endpoint)."""
    path = args.worktrees[i]
    row = {"i": i, "checkout": os.path.realpath(path), "queued_at": t0, "attempts": 1, "status": "launch_failed", "ok": False}
    os.makedirs(outdir, exist_ok=True)
    row["start_at"] = time.time()
    try:
        if arm == "baseline":
            pick = subprocess.run([os.path.join(args.baseline, "bin", "pick"), args.profile, args.role, "--json"], capture_output=True, text=True, env=env,
                                  cwd=args.baseline, timeout=args.call_timeout)
            row["pick_exit"] = pick.returncode
            if pick.returncode != 0:
                done = None
            else:
                cmd = _orca(args, ["worker-start", "--spec-file", "-", "--agent", "omp", "--model", "@" + args.role, "--worktree", "path:" + path,
                                   "--item", str(args.item_base + i)])
                done = subprocess.run(cmd, input=spec, capture_output=True, text=True, env=env, timeout=args.call_timeout)
        else:
            cmd = [os.path.join(args.candidate, "bin", "dispatch"), args.profile, args.role, "--spec-file", spec_path, "--budget-usd", budget[0],
                   "--budget-time", budget[1], "--worktree", "path:" + path, "--item", str(args.item_base + i)]
            done = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=path, timeout=args.call_timeout)
        row["launched_at"] = time.time()
    except (subprocess.TimeoutExpired, OSError) as exc:
        row.update(launched_at=time.time(), status="ambiguous", exit=None, why="start call did not complete: %s" % exc)
        return row
    if done is None:
        row.update(exit=None, why="baseline pick refused (exit %s): no worker-start was issued" % row["pick_exit"])
        return row
    for name, text in (("start.stdout", done.stdout), ("start.stderr", done.stderr)):
        with open(os.path.join(outdir, name), "w") as f:
            f.write(text)
    row["exit"] = done.returncode
    row["evidence"] = {"start_stdout": os.path.join(outdir, "start.stdout"), "start_stdout_sha256": sha(done.stdout)}
    parsed = parse_start(arm, done.returncode, done.stdout)
    row.update(status=parsed["status"], why=parsed["why"], dispatch=parsed["dispatch"], task=parsed["task"], run=parsed["run"], ok=parsed["ok"])
    return row


def settle(args, jobs, env, outdir_of):
    """Poll worker-show for every started job until each is terminal or the arm's deadline passes. Mutates the rows."""
    waiting = [r for r in jobs if r["ok"]]
    deadline = time.monotonic() + args.settle_timeout
    while waiting:
        still = []
        for row in waiting:
            try:
                done = subprocess.run(_orca(args, ["worker-show", "--dispatch", row["dispatch"], "--full"]), capture_output=True, text=True, env=env,
                                      timeout=args.call_timeout)
                data = _json(done.stdout) if done.returncode == 0 else None
            except (subprocess.TimeoutExpired, OSError):
                data = None
            record = data.get("result") if data and data.get("ok") is True and isinstance(data.get("result"), dict) else None
            if record is None:
                still.append(row)                                     # a failed read is not an outcome: keep observing until the deadline
                row["last_read_error"] = "worker-show returned no ok:true result"
                continue
            verdict, why, facts = classify_show(record, row, row["checkout"])
            observed = time.time()
            if verdict == "in_progress":
                still.append(row)
                row["evidence_show"] = facts
                continue
            raw = json.dumps(record, indent=1, sort_keys=True)
            path = os.path.join(outdir_of(row), "show-final.json")
            with open(path, "w") as f:
                f.write(raw)
            row["observed_at"] = observed
            row["evidence"] = dict(row.get("evidence") or {}, show_final=path, show_final_sha256=sha(raw), **{k: facts[k] for k in ("created_at", "completed_at")})
            row["orca"] = facts
            if verdict == "success":
                bad = check_times(row)
                if bad:
                    row.update(ok=False, status="invalid_evidence", why=bad)
                else:
                    row.update(status=SUCCESS, completed_at=orca_ts(facts["completed_at"]), time_to_completion_s=orca_ts(facts["completed_at"]) - row["queued_at"])
            else:
                row.update(ok=False, status="failed" if verdict == "failed" else "invalid_evidence", why=why)
        waiting = still
        if waiting and time.monotonic() >= deadline:
            for row in waiting:
                row.update(ok=False, status="unsettled_timeout", why="no terminal state within %.0fs; the worker may still be running" % args.settle_timeout)
            break
        if waiting:
            time.sleep(args.poll_interval)
    for row in jobs:
        if row["ok"] and row["status"] != SUCCESS:
            row["ok"] = False
    return jobs


PAYLOAD = ("import sys,time,json; s=time.time(); time.sleep(float(sys.argv[2])); "
           "open(sys.argv[1],'w').write(json.dumps({'payload_start_at': s, 'payload_end_at': time.time()}))")


def heavy_phases(arm, args, env, outdir):
    procs, t0 = [], time.time()
    for i in range(args.heavy):
        stamp = os.path.join(outdir, "%s-heavy-%d.json" % (arm, i))
        payload = [sys.executable, "-c", PAYLOAD, stamp, str(args.heavy_seconds)]
        cmd = payload if arm == "baseline" else [os.path.join(args.candidate, "bin", "preflight"), "heavy", "--owner", "cmp:%d" % i, "--"] + payload
        procs.append((i, stamp, time.time(), subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))
    out = []
    for i, stamp, start, p in procs:
        try:
            p.communicate(timeout=args.heavy_seconds + args.call_timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            timed_out = True
        row = {"i": i, "queued_at": t0, "start_at": start, "exit": p.returncode, "ok": not timed_out and p.returncode == 0 and os.path.exists(stamp)}
        if row["ok"]:
            row.update(json.load(open(stamp)))
        out.append(row)
    return out


def arm_report(jobs, heavies, ran=True):
    ok = [r for r in jobs if r["ok"]]
    ok_h = [r for r in heavies if r["ok"]]
    counts = {}
    for r in jobs:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"ran": ran, "launch": {"attempted": len(jobs), "completed": len(ok), "by_status": counts,
                                   "queue_to_launch_s": summarize([r["launched_at"] - r["queued_at"] for r in ok]),
                                   "queue_to_completion_s": summarize([r["time_to_completion_s"] for r in ok]),
                                   "launch_to_completion_s": summarize([r["completed_at"] - r["launched_at"] for r in ok]), "items": jobs},
            "heavy": {"attempted": len(heavies), "succeeded": len(ok_h),
                      "queue_to_payload_start_s": summarize([r["payload_start_at"] - r["queued_at"] for r in ok_h]),
                      "queue_to_payload_end_s": summarize([r["payload_end_at"] - r["queued_at"] for r in ok_h]),
                      "overlap_s": (min(r["payload_end_at"] for r in ok_h) - max(r["payload_start_at"] for r in ok_h)) if ok_h else None,
                      "items": heavies}}


# ---------------------------------------------------------------- comparison
def compare(intended, arms, heavy_expected):
    """Validity of two arm reports against the one intended job set (a set of (index, checkout)). Pure; used by main and the tests."""
    reasons, identities, dispatches = [], {}, {}
    if not intended:
        reasons.append("the intended job set is empty (0 jobs cannot compare completion)")
    for name in ("baseline", "candidate"):
        arm = arms.get(name) or {}
        if not arm.get("ran"):
            reasons.append("%s arm did not run" % name)
            identities[name] = set()
            continue
        items = arm["launch"]["items"]
        keys = [(r["i"], r["checkout"]) for r in items]
        if len(set(keys)) != len(keys):
            reasons.append("%s arm has duplicate jobs" % name)
        for r in items:
            if r.get("attempts") != 1:
                reasons.append("%s job %s made %s launch attempts, expected exactly 1" % (name, r["i"], r.get("attempts")))
            if r.get("dispatch"):
                dispatches.setdefault(r["dispatch"], []).append((name, r["i"]))
            if not r["ok"] or r["status"] != SUCCESS:
                reasons.append("%s job %s is %s: %s" % (name, r["i"], r["status"], r.get("why")))
        identities[name] = {(r["i"], r["checkout"]) for r in items if r["ok"] and r["status"] == SUCCESS and r.get("dispatch")
                            and r.get("completed_at") is not None}
        if identities[name] != set(intended):
            reasons.append("%s completed %d of %d intended jobs; missing %s, unexpected %s" % (
                name, len(identities[name] & set(intended)), len(intended), sorted(set(intended) - identities[name]), sorted(identities[name] - set(intended))))
        if heavy_expected and arm["heavy"]["succeeded"] != heavy_expected:
            reasons.append("%s ran %d of %d heavy phases successfully" % (name, arm["heavy"]["succeeded"], heavy_expected))
    for dispatch, owners in dispatches.items():
        if len(owners) > 1:
            reasons.append("dispatch %s is mapped to more than one job/arm: %s" % (dispatch, owners))
    if identities["baseline"] != identities["candidate"]:
        reasons.append("the arms did not complete the same job set")
    reasons = list(dict.fromkeys(reasons))
    return {"valid": not reasons, "reason": None if not reasons else "invalid: " + "; ".join(reasons[:6]), "reasons": reasons,
            "intended_jobs": len(intended), "completed_jobs": [len(identities["baseline"]), len(identities["candidate"])],
            "successful_heavy": [(arms.get(n) or {}).get("heavy", {}).get("succeeded") for n in ("baseline", "candidate")]}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--baseline", required=True, help="checkout of the live pin (e.g. 9ca71e9e): git worktree/archive, never the live checkout in use")
    p.add_argument("--candidate", required=True, help="checkout of the frozen candidate SHA")
    p.add_argument("--orca", default=os.environ.get("ORCA", "orca"))
    p.add_argument("--profile", required=True)
    p.add_argument("--role", default="implement")
    p.add_argument("--spec", required=True, help="spec file used by both arms (needs a typed conductor-budget line, or pass --budget-usd/--budget-time)")
    p.add_argument("--budget-usd")
    p.add_argument("--budget-time")
    p.add_argument("--worktrees", nargs="+", required=True, help="one existing checkout per job; the same set is used by both arms")
    p.add_argument("--item-base", type=int, default=9000)
    p.add_argument("--heavy", type=int, default=3)
    p.add_argument("--heavy-seconds", type=float, default=1.0)
    p.add_argument("--settle-timeout", type=float, default=1800.0, help="seconds an arm may wait for its workers to reach a terminal state")
    p.add_argument("--call-timeout", type=float, default=180.0, help="seconds any single start/show/pick call may take")
    p.add_argument("--poll-interval", type=float, default=2.0)
    p.add_argument("--mode", choices=("fixture", "native"), default="fixture")
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    if args.mode == "native" and os.environ.get("CONDUCTOR_COMPARE_NATIVE") != "coordinator-authorized":
        print("native mode starts real workers; the coordinator sets CONDUCTOR_COMPARE_NATIVE=coordinator-authorized after an independent APPROVE", file=sys.stderr)
        return 2
    if args.mode == "fixture" and os.environ.get("CONDUCTOR_COMPARE_FIXTURE") != "disposable-endpoints":
        print("fixture mode is for disposable stand-in executables only; set CONDUCTOR_COMPARE_FIXTURE=disposable-endpoints to declare that", file=sys.stderr)
        return 2
    spec = open(args.spec).read()
    declared = BUDGET.findall(spec)
    budget = declared[0] if len(declared) == 1 else (args.budget_usd, args.budget_time)
    if len(declared) > 1 or not all(budget) or (len(declared) == 1 and (args.budget_usd or args.budget_time) and
                                                (args.budget_usd, args.budget_time) != (None, None) and (args.budget_usd or budget[0], args.budget_time or budget[1]) != budget):
        print("the spec needs exactly one typed conductor-budget line (or none plus --budget-usd/--budget-time); an explicit flag may not disagree with it", file=sys.stderr)
        return 2
    checkouts = [os.path.realpath(w) for w in args.worktrees]
    if len(set(checkouts)) != len(checkouts) or not all(os.path.isdir(c) for c in checkouts):
        print("--worktrees must be distinct existing directories (a duplicate job would be counted twice)", file=sys.stderr)
        return 2
    intended = {(i, c) for i, c in enumerate(checkouts)}
    os.makedirs(args.out, exist_ok=True)
    env = dict(os.environ)
    report = {"schema_version": 2, "mode": args.mode, "baseline": args.baseline, "candidate": args.candidate, "workload": {
        "jobs": [{"i": i, "checkout": c} for i, c in sorted(intended)], "heavy": args.heavy, "heavy_seconds": args.heavy_seconds,
        "spec_sha256": sha(spec), "budget": {"max_cost_usd": budget[0], "max_time": budget[1]}, "role": args.role, "profile": args.profile,
        "settle_timeout_s": args.settle_timeout},
        "treatment_differences": ["the candidate's dispatcher appends its trusted heavy-job directive to the spec; the baseline sends the file bytes",
                                  "the candidate's start goes through admission (inventory, lease, pressure gate); the baseline's direct worker-start does not"],
        "arms": {}}
    for arm in ("baseline", "candidate"):
        if arm == "candidate" and not report["arms"]["baseline"]["launch"]["completed"] == len(intended):
            report["arms"]["candidate"] = {"ran": False, "not_run": "the baseline arm did not complete every job; its checkouts may still be in use: %s" % sorted(
                {r["checkout"] for r in report["arms"]["baseline"]["launch"]["items"] if r["status"] in ("unsettled_timeout", "ambiguous")})}
            break
        t0 = time.time()
        jobs = []
        for i in range(len(args.worktrees)):
            row = launch(args, arm, i, spec, args.spec, budget, env, t0, os.path.join(args.out, arm, "job-%d" % i))
            jobs.append(row)
            if row["status"] in ("ambiguous",):
                break                                           # an outcome-unknown start: launch nothing further, observe what exists
        for i in range(len(jobs), len(args.worktrees)):
            jobs.append({"i": i, "checkout": checkouts[i], "queued_at": t0, "attempts": 0, "status": "not_attempted", "ok": False,
                         "why": "an earlier launch in this arm had an unknown outcome"})
        settle(args, jobs, env, lambda r, arm=arm: os.path.join(args.out, arm, "job-%d" % r["i"]))
        heavies = heavy_phases(arm, args, env, args.out) if all(r["ok"] for r in jobs) else []
        report["arms"][arm] = arm_report(jobs, heavies)
    report["comparison"] = compare(intended, report["arms"], args.heavy)
    report["comparison"]["limits"] = (["fixture mode talks to disposable stand-in executables only: it shows the protocol, not Orca"] if args.mode == "fixture" else
                                      ["native mode: completion is Orca's own terminal record; request/token counters are not read here"]) + ["p95 with n < 20 is coarse"]
    with open(os.path.join(args.out, "report.json"), "w") as f:
        json.dump(report, f, indent=1)
    print(json.dumps(report["comparison"]))
    return 0 if report["comparison"]["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
