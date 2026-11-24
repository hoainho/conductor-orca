"""Foreground heavy phases (install, build, e2e, mutation) run immediately: no slot, no queue, no count.
`preflight heavy` consults the measured pressure gate for the host resources, then runs the command, owns the process tree it
started, and returns the command's own exit status. Only a measured condition delays a phase (exit 75 `resource_pressure`).

Process ownership (no count involved): the wrapper polls the process table every proctree.POLL_S, recording as (pid, start time)
every descendant of the payload and every process carrying its per-run token, including helpers in their own session or process
group. A cancellation (INT/TERM/HUP) or the --max-run limit is forwarded only to verified recorded identities (TERM, then KILL
after KILL_AFTER_S), never to a group, the wrapper's ancestors, or any process that was not recorded. The wrapper does not
report completion while a recorded process is alive: if it cannot prove they are gone it exits 70 `termination_unverified`.
If the process table cannot be read for KILL_AFTER_S in a row, the wrapper stops its direct child and, once that child is reaped, stops
waiting and exits 70 `termination_unverified` with `observation` evidence, even if nothing was ever recorded: it cannot prove anything
is gone, and says so. A stop that has run KILL_AFTER_S + DRAIN_S without proof ends the wait the same way. Without a table only the
wrapper's own direct child (a Popen it holds, not yet reaped) is signalled; no other pid is, since ownership of anything else is unproven.
Not covered: work started without this wrapper, detached/manual jobs, helpers that scrub their environment and detach between
two polls, Orca setup hooks."""
import argparse
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import uuid

from . import pressure, proctree

BUSY = 75                                   # EX_TEMPFAIL: delayed by measured pressure; the receipt says why
UNVERIFIED = 70                             # EX_SOFTWARE: owned processes could not be proven gone
MAX_WAIT_S = 3600.0
MAX_RUN_S = 4 * 3600.0
KILL_AFTER_S = 20.0
DRAIN_S = 60.0
_OWNER = re.compile(r"^[A-Za-z0-9._:#@/-]{1,64}$")
RECEIPT = "CONDUCTOR_HEAVY "


def _receipt(**fields):
    print(RECEIPT + json.dumps(dict({"schema_version": 1}, **fields)), file=sys.stderr, flush=True)


def _bounded(text, ceiling, zero_ok):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value > ceiling or value < 0 or (value == 0 and not zero_ok):
        return None
    return value


def _manage(child, token, max_run, tick=proctree.POLL_S):
    """Run the loop until the payload and every recorded process are gone (or cannot be proven gone).
    Returns (exit_code, owned, evidence)."""
    pending, owned = [], {}
    events = []

    def note(signum, frame):
        pending.append(signum)

    previous = {sig: signal.signal(sig, note) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    started, stopped_at, killed, code, cause = time.monotonic(), None, False, None, None
    stop_sent = set()                                   # identities (pid, start) that already received the stop signal
    blind_since, observation = None, "ok"               # monotonic start of the current run of unreadable process tables

    def signal_child(signum, now):
        """Without a process table the only proven-owned process is the Popen child itself, while it has not been reaped."""
        if child.poll() is None:
            try:
                child.send_signal(signum)
            except OSError:
                return
            events.append({"event": "signal", "signal": signal.Signals(signum).name, "pids": [child.pid], "t": round(now - started, 2),
                           "table": "unreadable"})

    try:
        while True:
            try:
                table = proctree.snapshot()
            except proctree.SnapshotError:
                table = None
            if table is not None:
                blind_since = None
                owned.update(proctree.descendants(child.pid, table))
                owned.update(proctree.tagged(token, table))
            if code is None:
                code = child.poll()
            now = time.monotonic()
            if table is None:
                blind_since = now if blind_since is None else blind_since
                if stopped_at is None and code is None and now - blind_since >= KILL_AFTER_S:
                    pending.append(proctree.STOP)           # nothing can be observed any more: stop what we provably own, then give up
                    cause = "observation_lost"
            if code is None and stopped_at is None and now - started >= max_run:
                pending.append(proctree.STOP)
                cause = "timeout"
            elif code is not None and stopped_at is None and table is not None:
                helpers = proctree.alive({p: s for p, s in owned.items() if p != child.pid}, table)
                if helpers:
                    pending.append(proctree.STOP)
                    cause = "leftover_helpers"
                    events.append({"event": "leftover", "pids": sorted(helpers)})
            while pending:
                signum = pending.pop(0)
                cause = cause or "cancel"
                stopped_at = stopped_at if stopped_at is not None else now
                try:                                    # the table above may predate a helper spawned a moment ago: take a fresh one
                    table = proctree.snapshot()
                    owned.update(proctree.descendants(child.pid, table))
                    owned.update(proctree.tagged(token, table))
                except proctree.SnapshotError:
                    table = None
                if table is not None:
                    sent = proctree.signal_owned(owned, table, signum)
                    events.append({"event": "signal", "signal": signal.Signals(signum).name, "pids": sent, "t": round(now - started, 2)})
                    if signum != proctree.KILL:
                        stop_sent.update((pid, owned[pid]) for pid in sent)
                else:
                    signal_child(signum, now)
            if stopped_at is not None and table is not None and not killed:      # a process recorded after the stop began is stopped too
                late = {pid: st for pid, st in owned.items() if (pid, st) not in stop_sent and pid != child.pid}
                if late:
                    sent = proctree.signal_owned(late, table, proctree.STOP)
                    stop_sent.update((pid, owned[pid]) for pid in sent)
                    if sent:
                        events.append({"event": "signal", "signal": "SIGTERM", "pids": sent, "t": round(now - started, 2), "late": True})
            if stopped_at is not None and not killed and now - stopped_at >= KILL_AFTER_S:
                if table is not None:
                    sent = proctree.signal_owned(owned, table, proctree.KILL)
                    events.append({"event": "signal", "signal": "SIGKILL", "pids": sent, "t": round(now - started, 2)})
                else:
                    signal_child(proctree.KILL, now)
                killed = True
            if code is not None and table is not None and not proctree.alive(owned, table):
                break
            if stopped_at is not None and now - stopped_at >= KILL_AFTER_S + DRAIN_S:
                observation = "drain_expired"
                break
            if blind_since is not None and code is not None and now - blind_since >= KILL_AFTER_S:
                observation = "process_table_unreadable"
                break
            time.sleep(tick)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return code, owned, {"cause": cause, "killed": killed, "events": events, "observation": observation,
                         "waited_s": round(time.monotonic() - started, 3)}


def run(argv, prog="preflight heavy", reader=None):
    parser = argparse.ArgumentParser(prog=prog, allow_abbrev=False, description="Run one foreground heavy command now, unless measured host pressure says to delay it.")
    parser.add_argument("--owner", required=True, help="label for the receipt, e.g. nick:item-12")
    parser.add_argument("--task", default="")
    parser.add_argument("--wait", default="0", help="seconds to re-measure and wait while pressure is measured, 0..3600 (default 0 = report at once)")
    parser.add_argument("--max-run", default=str(MAX_RUN_S), help="seconds the command may run before it is stopped (TERM, then KILL); default and ceiling 14400")
    parser.add_argument("--route", help="access provider the phase itself calls (gates on that route's measured signals as well)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    wait_s, max_run = _bounded(args.wait, MAX_WAIT_S, True), _bounded(args.max_run, MAX_RUN_S, False)
    if not command or wait_s is None or max_run is None or not _OWNER.match(args.owner) or len(args.task) > 128 \
            or (args.route and not pressure.ROUTE.match(args.route)):
        parser.error("needs a command after --, --wait in 0..%d, --max-run in (0..%d], a valid --owner and --route" % (MAX_WAIT_S, MAX_RUN_S))
    try:
        proctree.snapshot()
    except proctree.SnapshotError as exc:
        _receipt(verdict="tool_error", error="cannot enumerate processes, so ownership of the command tree cannot be proven: %s" % exc)
        return 126
    deadline = time.monotonic() + wait_s
    while True:
        verdict = pressure.gate("heavy", args.route, reader=reader)
        if not verdict["gated"]:
            break
        if time.monotonic() >= deadline:
            _receipt(verdict="resource_pressure", owner=args.owner, task=args.task, reasons=verdict["reasons"], evidence=verdict["evidence"])
            return BUSY
        time.sleep(min(5.0, max(0.5, deadline - time.monotonic())))
    token = uuid.uuid4().hex
    _receipt(verdict="started", owner=args.owner, task=args.task, measured=verdict["evidence"]["host"].get("measured"),
             meters=verdict["evidence"]["host"].get("meters"))
    try:
        child = subprocess.Popen(command, env=dict(os.environ, CONDUCTOR_HEAVY_TOKEN=token))
    except OSError as exc:
        _receipt(verdict="tool_error", error="cannot run %s: %s" % (command[0], exc))
        return 127 if isinstance(exc, FileNotFoundError) else 126
    code, owned, evidence = _manage(child, token, max_run)
    unobserved = evidence["observation"] != "ok"
    try:
        left = proctree.alive(owned, proctree.snapshot())
    except proctree.SnapshotError:
        left, unobserved = dict(owned), True
    code = 0 if code is None else (128 - code if code < 0 else code)
    tree = {"recorded": len(owned), "recorded_pids": sorted(owned), "cause": evidence["cause"], "killed": evidence["killed"], "events": evidence["events"],
            "observation": evidence["observation"], "waited_s": evidence["waited_s"]}
    if left or unobserved:                      # an empty recorded set proves nothing when the process table could not be read
        _receipt(verdict="termination_unverified", exit=code, owner=args.owner, task=args.task, alive=sorted(left), tree=tree,
                 note="termination could not be proven (%s); only the wrapper's own direct child may have been signalled, nothing else was" %
                      ("recorded processes still present" if left else "process table unreadable or stop window expired"))
        return UNVERIFIED
    _receipt(verdict="payload_exit", exit=code, owner=args.owner, task=args.task, tree=tree)
    return code
