"""Foreground heavy phases (install, build, e2e, mutation) run immediately: no slot, no queue, no count.
`preflight heavy` consults the measured pressure gate for the host resource, then runs the command and returns its exit status.
Only a measured condition delays a phase (exit 75 `resource_pressure`, or a wait up to --wait), and only phases on that resource."""
import argparse
import json
import math
import re
import signal
import subprocess
import sys
import time

from . import pressure

BUSY = 75                                   # EX_TEMPFAIL: delayed by measured pressure; the receipt says why
MAX_WAIT_S = 3600.0
_OWNER = re.compile(r"^[A-Za-z0-9._:#@/-]{1,64}$")
RECEIPT = "CONDUCTOR_HEAVY "


def _receipt(**fields):
    print(RECEIPT + json.dumps(dict({"schema_version": 1}, **fields)), file=sys.stderr, flush=True)


def _wait_arg(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 <= value <= MAX_WAIT_S else None


def run(argv, prog="preflight heavy", reader=None):
    parser = argparse.ArgumentParser(prog=prog, allow_abbrev=False, description="Run one foreground heavy command now, unless measured host pressure says to delay it.")
    parser.add_argument("--owner", required=True, help="label for the receipt, e.g. nick:item-12")
    parser.add_argument("--task", default="")
    parser.add_argument("--wait", default="0", help="seconds to re-measure and wait while pressure is measured, 0..3600 (default 0 = report at once)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    wait_s = _wait_arg(args.wait)
    if not command or wait_s is None or not _OWNER.match(args.owner) or len(args.task) > 128:
        parser.error("needs a command after --, --wait finite in 0..%d, and a valid --owner" % MAX_WAIT_S)
    deadline = time.monotonic() + wait_s
    while True:
        verdict = pressure.gate("heavy", "host", reader=reader)
        if not verdict["gated"]:
            break
        if time.monotonic() >= deadline:
            _receipt(verdict="resource_pressure", owner=args.owner, task=args.task, reasons=verdict["reasons"], evidence=verdict["evidence"])
            return BUSY
        time.sleep(min(5.0, max(0.5, deadline - time.monotonic())))
    _receipt(verdict="started", owner=args.owner, task=args.task, measured=verdict["evidence"]["host"].get("measured"))
    try:
        child = subprocess.Popen(command)
    except OSError as exc:
        _receipt(verdict="tool_error", error="cannot run %s: %s" % (command[0], exc))
        return 127 if isinstance(exc, FileNotFoundError) else 126
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda signum, frame: child.send_signal(signum))
    code = child.wait()
    code = 128 - code if code < 0 else code
    _receipt(verdict="payload_exit", exit=code, owner=args.owner, task=args.task)
    return code
