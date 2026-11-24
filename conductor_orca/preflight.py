"""Coordinator preflight for the two playbook limits no worker-start parameter carries: the declared task budget
and the host-wide heavy-job slots. `budget` checks the declared numbers only; `heavy` is a real kernel-lock gate."""
import fcntl
import json
import os
import re
import sys
import time

from .common import load_yaml
from .schema import validate

MAX_COST_USD, MAX_TIME_S, HEAVY_MAX = 15.0, 7200, 2     # playbook defaults: 15 USD API-equivalent, 2 h, 2 heavy jobs
HEAVY_BUSY = 75                                         # EX_TEMPFAIL: not 3, which a heavy job may exit with itself
_UNITS = {"s": 1, "m": 60, "h": 3600}


def parse_time(text):
    match = re.fullmatch(r"([0-9]+)([smh])", text or "")
    if not match:
        raise ValueError("duration must look like 90s, 30m or 2h, got %r" % text)
    return int(match.group(1)) * _UNITS[match.group(2)]


def check_budget(spec, max_cost=MAX_COST_USD, max_time_s=MAX_TIME_S):
    errors = ["task-spec: " + m for m in validate(spec, "task-spec")]
    declared = {}
    if not errors:
        cost, seconds = spec["budget"]["max_cost_usd"], parse_time(spec["budget"]["max_time"])
        declared = {"max_cost_usd": cost, "max_time_s": seconds}
        if not 0 < cost <= max_cost:
            errors.append("budget.max_cost_usd %s must be above 0 and at most %s" % (cost, max_cost))
        if not 0 < seconds <= max_time_s:
            errors.append("budget.max_time %s must be above 0 and at most %ds" % (spec["budget"]["max_time"], max_time_s))
    # orca worker-start has no spend or time parameter, so nothing here stops a worker that overruns the declaration
    return {"schema_version": 1, "verdict": "pass" if not errors else "fail", "declared": declared,
            "ceiling": {"max_cost_usd": max_cost, "max_time_s": max_time_s}, "errors": errors,
            "enforcement": "declared-only"}


def acquire_heavy(directory, slots=HEAVY_MAX, wait_s=0.0):
    """fd of a held flock on one of `slots` slot files, or None. The kernel drops the lock when every holder exits or dies."""
    os.makedirs(directory, exist_ok=True)
    deadline = time.monotonic() + wait_s
    while True:
        for i in range(slots):
            fd = os.open(os.path.join(directory, "heavy-%d.lock" % i), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except OSError:
                os.close(fd)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="preflight", description="Declared-budget check and host heavy-job slots.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("budget", help="check a task spec's declared budget against the playbook ceiling (exit 2 on fail)")
    b.add_argument("spec")
    b.add_argument("--max-cost-usd", type=float, default=MAX_COST_USD)
    b.add_argument("--max-time", default="2h")
    h = sub.add_parser("heavy", help="run a heavy command while holding one of the host's heavy slots (exit 75 when none is free)")
    h.add_argument("--dir", default=os.environ.get("HEAVY_DIR") or os.path.join(os.path.expanduser("~"), ".conductor", "heavy"))
    h.add_argument("--max", type=int, default=HEAVY_MAX)
    h.add_argument("--wait", type=float, default=0.0, help="seconds to queue for a slot before giving up")
    h.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.cmd == "budget":
        try:
            result = check_budget(load_yaml(args.spec), args.max_cost_usd, parse_time(args.max_time))
        except (OSError, ValueError) as exc:
            result = {"schema_version": 1, "verdict": "fail", "errors": [str(exc)], "enforcement": "declared-only"}
        print(json.dumps(result, indent=2))
        return 0 if result["verdict"] == "pass" else 2
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.max < 1:
        parser.error("heavy needs --max >= 1 and a command after --")
    fd = acquire_heavy(args.dir, args.max, args.wait)
    if fd is None:
        print(json.dumps({"schema_version": 1, "verdict": "at_heavy_capacity", "max": args.max, "dir": args.dir}), file=sys.stderr)
        return HEAVY_BUSY
    os.set_inheritable(fd, True)              # exec keeps the lock for the command's whole life and for anything it spawns
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        print("preflight: cannot run %s: %s" % (command[0], exc), file=sys.stderr)
        return 127


if __name__ == "__main__":
    sys.exit(main())
