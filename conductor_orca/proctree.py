"""Ownership of a wrapped command's process tree, by identity (pid + start time), never by name or host-wide scan.

A process counts as owned if the wrapper saw it as a descendant of the payload it started (ppid chain at a snapshot) or
if its environment carries the wrapper's per-run token (inherited, so a helper that starts its own session and is
re-parented to init is still found). Ownership is remembered as (pid, start-time) so a recycled pid is never mistaken for it, and
survives re-parenting: a helper that starts its own session and is later orphaned stays recorded. Signals go only to
recorded identities that still verify. Limit: a process that is created and detaches between two snapshots is never
seen unless it keeps the inherited token; the wrapper polls every POLL_S. Detached/manual jobs, and helpers that scrub their
environment before detaching, are out of scope by design."""
import os
import signal
import subprocess

POLL_S = 0.25


class SnapshotError(Exception):
    pass


def snapshot():
    """{pid: (ppid, pgid, state, started)} for every process, from one `ps` call. Raises SnapshotError."""
    try:
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat=,lstart="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SnapshotError("ps failed: %s" % exc)
    if done.returncode:
        raise SnapshotError("ps exited %d" % done.returncode)
    table = {}
    for line in done.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) == 5 and parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit():
            table[int(parts[0])] = (int(parts[1]), int(parts[2]), parts[3], parts[4].strip())
    if os.getpid() not in table:
        raise SnapshotError("ps output does not list this process")
    return table


def tagged(token, table):
    """Identities of processes whose environment carries `CONDUCTOR_HEAVY_TOKEN=<token>` (inherited from the wrapper, so it
    survives re-parenting and a new session). Unreadable environments are simply not matched; ppid ancestry still applies."""
    try:
        done = subprocess.run(["ps", "-axwwE", "-o", "pid=,command="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if done.returncode:
        return {}
    needle = "CONDUCTOR_HEAVY_TOKEN=%s" % token
    out = {}
    for line in done.stdout.splitlines():
        head, _, rest = line.strip().partition(" ")
        if head.isdigit() and int(head) in table and (needle + " ") in (rest + " ") and int(head) != os.getpid():
            out[int(head)] = table[int(head)][3]
    return out


def descendants(root, table):
    """Identities (pid, started) of every process whose ppid chain reaches `root`, root included when present."""
    children = {}
    for pid, (ppid, _pgid, _state, _started) in table.items():
        children.setdefault(ppid, []).append(pid)
    out, stack = {}, [root]
    while stack:
        pid = stack.pop()
        if pid in table and pid not in out:
            out[pid] = table[pid][3]
            stack.extend(children.get(pid, []))
    return out


def alive(identities, table):
    """The recorded {pid: started} entries that still exist with the same start time and are not zombies."""
    return {pid: started for pid, started in identities.items()
            if pid in table and table[pid][3] == started and not table[pid][2].startswith("Z")}


def protected(table):
        """pids that must never be signalled by a wrapper: itself, its ancestors (the caller's shell/terminal), init."""
        out, pid = {0, 1, os.getpid()}, os.getpid()
        while pid in table and table[pid][0] not in out and table[pid][0] > 1:
            pid = table[pid][0]
            out.add(pid)
        return out


def signal_owned(identities, table, signum):
    """Send `signum` to each recorded identity that still verifies (same pid and start time in `table`, not the wrapper, an
    ancestor of it or init). Never a process group or host-wide signal. Returns the pids signalled."""
    sent, skip = [], protected(table)
    for pid in alive(identities, table):
        if pid in skip:
            continue
        try:
            os.kill(pid, signum)
            sent.append(pid)
        except OSError:
            pass
    return sent


STOP = signal.SIGTERM
KILL = signal.SIGKILL
