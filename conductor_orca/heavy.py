"""Two host-wide heavy-job slots for foreground work (install, build, e2e, mutation).

The slots are kernel flock()s on fixed files in one canonical per-user directory; slot count and directory are not
caller options. A slot is owned by the wrapper process, and the wrapper does not exit until every process of the
payload tree it recorded (including helpers that start their own session or process group) is verified gone. If it
cannot verify that, it records those identities in a hold file and the slot stays held until they are gone. Work
started without this wrapper, detached/manual jobs and Orca's own setup hooks are not counted; see
docs/governed-entry.md."""
import fcntl
import json
import math
import os
import pwd
import re
import signal
import subprocess
import sys
import time
import uuid

from . import proctree

HEAVY_SLOTS = 2
MAX_WAIT_S = 3600.0
MAX_RUN_S = 4 * 3600.0
KILL_AFTER_S = 20.0
DRAIN_S = 60.0
UNVERIFIED = 70                             # EX_SOFTWARE: the payload tree could not be proven gone; the slot stays held
BUSY = 75                                   # EX_TEMPFAIL; only the CONDUCTOR_HEAVY receipt says whether it was this
_OWNER = re.compile(r"^[A-Za-z0-9._:#@/-]{1,64}$")
RECEIPT = "CONDUCTOR_HEAVY "


def state_dir():
    """One namespace per user for Nho and Nick: <home from the account database>/.conductor/orca-governed.
    CONDUCTOR_ORCA_STATE_DIR exists for disposable tests; the receipt says when it is in force."""
    override = os.environ.get("CONDUCTOR_ORCA_STATE_DIR")
    return override or os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".conductor", "orca-governed")


def heavy_dir():
    return os.path.join(state_dir(), "heavy")


def _open_dir():
    os.makedirs(heavy_dir(), mode=0o700, exist_ok=True)


def _mutex():
    """Serializes slot scans and status probes so a probe can never make an acquirer see a false 'busy'."""
    _open_dir()
    fd = os.open(os.path.join(heavy_dir(), "heavy.mutex"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _slot_path(i):
    return os.path.join(heavy_dir(), "heavy-%d.lock" % i)


def _hold_path(i):
    return os.path.join(heavy_dir(), "heavy-%d.hold" % i)


def _hold_live(i):
    """Identities of an unverified-termination hold that are still alive (empty when none or all gone). Mutex held."""
    try:
        with open(_hold_path(i)) as f:
            record = json.load(f)
        identities = {int(pid): started for pid, started in record["identities"].items()}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}
    try:
        live = proctree.alive(identities, proctree.snapshot())
    except proctree.SnapshotError:
        return identities                      # cannot verify: the hold stands
    if not live:
        try:
            os.unlink(_hold_path(i))
        except OSError:
            pass
    return live


def _read_meta(i):
    try:
        with open(_slot_path(i)) as f:
            return json.loads(f.read() or "null") or {}
    except (OSError, ValueError):
        return {}


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def holders():
    """Held slots with their recorded owner. Call with the mutex held."""
    out = []
    for i in range(HEAVY_SLOTS):
        fd = os.open(_slot_path(i), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            leftover = _hold_live(i)
            if leftover:
                meta = _read_meta(i)
                out.append({"slot": i, "held": True, "owner": meta.get("owner"), "task": meta.get("task"), "pid": meta.get("pid"),
                            "started": meta.get("started"), "wrapper_alive": False, "unverified_termination": sorted(leftover)})
            else:
                out.append({"slot": i, "held": False})
        except OSError:
            meta = _read_meta(i)
            out.append({"slot": i, "held": True, "owner": meta.get("owner"), "task": meta.get("task"),
                        "pid": meta.get("pid"), "started": meta.get("started"), "wrapper_alive": _alive(meta.get("pid"))})
        finally:
            os.close(fd)
    return out


def status():
    mutex = _mutex()
    try:
        slots = holders()
    finally:
        os.close(mutex)
    return {"schema_version": 1, "dir": heavy_dir(), "canonical": "CONDUCTOR_ORCA_STATE_DIR" not in os.environ,
            "slots_total": HEAVY_SLOTS, "slots": slots, "limit": "counts wrapped foreground work and the process tree the wrapper recorded (nested groups included); detached/manual jobs are not seen"}


def acquire(owner, task, wait_s):
    """(fd, slot) of a held slot, or (None, holders) after waiting at most wait_s seconds."""
    deadline = time.monotonic() + wait_s
    while True:
        mutex = _mutex()
        try:
            for i in range(HEAVY_SLOTS):
                fd = os.open(_slot_path(i), os.O_RDWR | os.O_CREAT, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    os.close(fd)
                    continue
                if _hold_live(i):                       # a wrapper left an unverified tree behind: not free
                    os.close(fd)
                    continue
                meta = {"owner": owner, "task": task, "pid": os.getpid(), "started": time.time()}
                os.ftruncate(fd, 0)
                os.pwrite(fd, json.dumps(meta).encode(), 0)
                return fd, i
            seen = holders()
        finally:
            os.close(mutex)
        if time.monotonic() >= deadline:
            return None, seen
        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))


def _receipt(**fields):
    print(RECEIPT + json.dumps(dict({"schema_version": 1, "dir": heavy_dir(), "slots_total": HEAVY_SLOTS}, **fields)),
          file=sys.stderr, flush=True)


def transition_acknowledged():
    """The explicit inventory/drain/ownership record that `bin/admit transition-ack` writes; heavy and dispatch both need it."""
    try:
        with open(os.path.join(state_dir(), "transition.json")) as f:
            record = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and bool(record.get("owner")) and record.get("unwrapped_heavy") == "drained"


def _wait_arg(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 <= value <= MAX_WAIT_S else None


def _drain(identities, deadline):
    """True once none of the recorded identities is alive; False at the deadline. Unreadable ps never counts as gone."""
    while True:
        try:
            if not proctree.alive(identities, proctree.snapshot()):
                return True
        except proctree.SnapshotError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(proctree.POLL_S)


def _positive(text, ceiling):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 < value <= ceiling else None


def run(argv, prog="preflight heavy"):
    import argparse
    parser = argparse.ArgumentParser(prog=prog, allow_abbrev=False, description="Run one foreground heavy command while holding one of the 2 host heavy slots.")
    parser.add_argument("--owner", required=True, help="who holds the slot, e.g. nick:item-12 (letters, digits and . _ : # @ / -)")
    parser.add_argument("--task", default="", help="task or dispatch id the work belongs to")
    parser.add_argument("--wait", default="0", help="seconds to queue for a slot, 0..3600 (default 0 = fail at once)")
    parser.add_argument("--max-run", default=str(MAX_RUN_S), help="seconds the command may run before it is stopped (TERM, then KILL), default and ceiling 14400")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    wait_s, max_run = _wait_arg(args.wait), _positive(args.max_run, MAX_RUN_S)
    if not command or wait_s is None or max_run is None or not _OWNER.match(args.owner) or len(args.task) > 128:
        parser.error("needs a command after --, --wait finite in 0..%d, --max-run in (0..%d], and a valid --owner" % (MAX_WAIT_S, MAX_RUN_S))
    if not transition_acknowledged():
        _receipt(verdict="transition_unacknowledged", error="no transition acknowledgement: run `bin/admit transition-ack` after inventory, drain and ownership are settled")
        return 2
    try:
        proctree.snapshot()
    except proctree.SnapshotError as exc:
        _receipt(verdict="tool_error", error="cannot enumerate processes, so ownership of the command tree cannot be proven: %s" % exc)
        return 126
    fd, info = acquire(args.owner, args.task, wait_s)
    if fd is None:
        _receipt(verdict="at_heavy_capacity", owner=args.owner, holders=[h for h in info if h["held"]])
        return BUSY
    _receipt(verdict="admitted", owner=args.owner, task=args.task, slot=info)
    try:
        token = uuid.uuid4().hex
        child = subprocess.Popen(command, pass_fds=(fd,), env=dict(os.environ, CONDUCTOR_HEAVY_TOKEN=token))
    except OSError as exc:
        _receipt(verdict="tool_error", error="cannot run %s: %s" % (command[0], exc))
        return 127 if isinstance(exc, FileNotFoundError) else 126
    pending = []                                        # signals received; forwarded from the loop, not the handler

    def note(signum, frame):
        pending.append(signum)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, note)
    owned, stopped_at, killed, started = {}, None, False, time.monotonic()
    code, leftover = None, 0
    while True:
        try:
            table = proctree.snapshot()
        except proctree.SnapshotError:
            table = None
        if table is not None:
            owned.update(proctree.descendants(child.pid, table))
            owned.update(proctree.tagged(token, table))
        if code is None:
            code = child.poll()
        now = time.monotonic()
        if code is not None and stopped_at is None and table is not None and proctree.alive({p: s for p, s in owned.items() if p != child.pid}, table):
            leftover = len(proctree.alive({p: s for p, s in owned.items() if p != child.pid}, table))
            stopped_at = now
            pending.append(proctree.STOP)           # an exited payload leaves helpers behind: they are stopped, never abandoned
        if code is None and stopped_at is None and now - started >= max_run:
            stopped_at = now
            pending.append(proctree.STOP)
        while pending:
            signum = pending.pop(0)
            stopped_at = stopped_at if stopped_at is not None else now
            if table is not None:
                proctree.signal_owned(owned, table, signum)
        if stopped_at is not None and not killed and now - stopped_at >= KILL_AFTER_S and table is not None:
            proctree.signal_owned(owned, table, proctree.KILL)
            killed = True
        if code is not None and table is not None and not proctree.alive(owned, table):
            break
        if killed and now - stopped_at >= KILL_AFTER_S + DRAIN_S:
            break
        time.sleep(proctree.POLL_S)
    if code is None:
        code = child.poll()
    try:
        left = proctree.alive(owned, proctree.snapshot())
    except proctree.SnapshotError:
        left = dict(owned)
    code = 0 if code is None else (128 - code if code < 0 else code)
    if left:
        with open(_hold_path(info), "w") as f:
            json.dump({"owner": args.owner, "task": args.task, "identities": {str(p): s for p, s in left.items()}}, f)
        _receipt(verdict="termination_unverified", exit=code, owner=args.owner, task=args.task, slot=info, alive=sorted(left),
                 note="slot stays held until these recorded processes are gone")
        return UNVERIFIED
    _receipt(verdict="payload_exit", exit=code, owner=args.owner, task=args.task, slot=info,
             tree={"recorded": len(owned), "leftover_stopped": leftover, "killed": killed})
    return code
