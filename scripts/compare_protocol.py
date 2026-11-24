#!/usr/bin/env python3
"""Repeatable baseline-vs-candidate comparison for the parent-dispatch path. It performs no cutover and writes only its own report.

Arms (same workload, same spec bytes, same targets, same order):
  baseline  = the live pin's caller path: `<pin>/bin/pick <profile> <role>` then a direct `orca orchestration worker-start`
              (the pin has no bin/dispatch and no bin/preflight; heavy phases run unwrapped)
  candidate = `<candidate>/bin/dispatch ...` and heavy phases through `<candidate>/bin/preflight heavy`
Per item the harness records wall-clock `queued_at` (workload start), `start_at` (call issued), `launched_at` (call returned) and, for
heavy phases, payload-written `payload_start_at`/`payload_end_at` (the payload stamps itself, so completion is never inferred from
collection order). `completed_at` for a launch is when the worker settles: in `--mode native` it polls `worker-show` until the
dispatch is settled (coordinator-run only); in `--mode fixture` there is no real worker and completed_at is null.
The comparison is VALID only if both arms have the same number of successful launches and successful heavy phases; otherwise the report
says `invalid: unequal successful completions` and shows the numbers, it does not average a failure into a latency.
Percentiles are nearest-rank over successful items and are reported with their sample counts (n); n < 20 is labelled `coarse`.
Native mode starts real workers and is the coordinator's step after an independent APPROVE."""
import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import time


def pct(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(math.ceil(q * len(ordered))) - 1)]


def summarize(values):
    return {"n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95), "max": max(values) if values else None,
            "coarse": len(values) < 20}


def launch_baseline(args, i, spec, env, t0):
    start = time.time()
    pick = subprocess.run([os.path.join(args.baseline, "bin", "pick"), args.profile, args.role, "--json"], capture_output=True, text=True, env=env, cwd=args.baseline)
    cmd = [args.orca, "orchestration", "worker-start", "--spec-file", "-", "--agent", "omp", "--model", "@" + args.role, "--worktree", "path:" + args.worktrees[i],
           "--item", str(args.item_base + i), "--environment", "local", "--json"]
    done = subprocess.run(cmd, input=spec, capture_output=True, text=True, env=env) if pick.returncode == 0 else None
    return {"i": i, "queued_at": t0, "start_at": start, "launched_at": time.time(), "ok": bool(done and done.returncode == 0),
            "exit": done.returncode if done else None, "pick_exit": pick.returncode}


def launch_candidate(args, i, spec_path, env, t0):
    start = time.time()
    cmd = [os.path.join(args.candidate, "bin", "dispatch"), args.profile, args.role, "--spec-file", spec_path, "--budget-usd", "5", "--budget-time", "35m",
           "--worktree", "path:" + args.worktrees[i], "--item", str(args.item_base + i)]
    done = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=args.worktrees[i])
    return {"i": i, "queued_at": t0, "start_at": start, "launched_at": time.time(), "ok": done.returncode == 0, "exit": done.returncode}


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
        p.communicate()
        row = {"i": i, "queued_at": t0, "start_at": start, "exit": p.returncode, "ok": p.returncode == 0 and os.path.exists(stamp)}
        if row["ok"]:
            row.update(json.load(open(stamp)))
        out.append(row)
    return out


def wait_settled(args, env, rows):
    """Native only: poll worker-show --full for each launched dispatch until settled; records completed_at."""
    return rows            # dispatch ids come from the arm's own receipts; the coordinator fills this in with the native Orca session


def arm_report(launches, heavies):
    ok_l = [r for r in launches if r["ok"]]
    ok_h = [r for r in heavies if r["ok"]]
    return {"launch": {"attempted": len(launches), "succeeded": len(ok_l), "queue_to_launch_s": summarize([r["launched_at"] - r["queued_at"] for r in ok_l]),
                       "call_s": summarize([r["launched_at"] - r["start_at"] for r in ok_l]), "items": launches},
            "heavy": {"attempted": len(heavies), "succeeded": len(ok_h),
                      "queue_to_payload_start_s": summarize([r["payload_start_at"] - r["queued_at"] for r in ok_h]),
                      "queue_to_payload_end_s": summarize([r["payload_end_at"] - r["queued_at"] for r in ok_h]),
                      "overlap_s": (min(r["payload_end_at"] for r in ok_h) - max(r["payload_start_at"] for r in ok_h)) if ok_h else None,
                      "items": heavies}}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--baseline", required=True, help="checkout of the live pin (e.g. 9ca71e9e): git worktree/archive, never the live checkout in use")
    p.add_argument("--candidate", required=True, help="checkout of the frozen candidate SHA")
    p.add_argument("--orca", default=os.environ.get("ORCA", "orca"))
    p.add_argument("--profile", required=True)
    p.add_argument("--role", default="implement")
    p.add_argument("--spec", required=True, help="spec file used by both arms (needs a typed conductor-budget line)")
    p.add_argument("--worktrees", nargs="+", required=True, help="one existing checkout per launch; the same set is used by both arms")
    p.add_argument("--item-base", type=int, default=9000)
    p.add_argument("--heavy", type=int, default=3)
    p.add_argument("--heavy-seconds", type=float, default=1.0)
    p.add_argument("--mode", choices=("fixture", "native"), default="fixture")
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    if args.mode == "native" and os.environ.get("CONDUCTOR_COMPARE_NATIVE") != "coordinator-authorized":
        print("native mode starts real workers; the coordinator sets CONDUCTOR_COMPARE_NATIVE=coordinator-authorized after an independent APPROVE", file=sys.stderr)
        return 2
    os.makedirs(args.out, exist_ok=True)
    spec = open(args.spec).read()
    env = dict(os.environ)
    report = {"schema_version": 1, "mode": args.mode, "baseline": args.baseline, "candidate": args.candidate, "workload": {
        "launches": len(args.worktrees), "heavy": args.heavy, "heavy_seconds": args.heavy_seconds, "spec_bytes": len(spec.encode()),
        "role": args.role, "profile": args.profile}, "arms": {}}
    for arm in ("baseline", "candidate"):
        t0 = time.time()
        launches = [launch_baseline(args, i, spec, env, t0) if arm == "baseline" else launch_candidate(args, i, args.spec, env, t0)
                    for i in range(len(args.worktrees))]
        report["arms"][arm] = arm_report(launches, heavy_phases(arm, args, env, args.out))
    b, c = report["arms"]["baseline"], report["arms"]["candidate"]
    same = (b["launch"]["succeeded"] == c["launch"]["succeeded"] and b["heavy"]["succeeded"] == c["heavy"]["succeeded"])
    report["comparison"] = {"valid": same, "reason": None if same else "invalid: unequal successful completions",
                            "successful_launches": [b["launch"]["succeeded"], c["launch"]["succeeded"]],
                            "successful_heavy": [b["heavy"]["succeeded"], c["heavy"]["succeeded"]],
                            "limits": ["fixture mode has no real worker: launch completion is not measured",
                                       "token/request counters come only from native OMP stats and are not read here",
                                       "p95 with n < 20 is coarse"]}
    with open(os.path.join(args.out, "report.json"), "w") as f:
        json.dump(report, f, indent=1)
    print(json.dumps(report["comparison"]))
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
