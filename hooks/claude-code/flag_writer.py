"""Append-only JSONL writer for guard flags (test_weakening, file_out_of_scope, ...).

Default file: ~/.conductor/hook-flags.jsonl. In production the path may only come from CONDUCTOR_HOOK_FLAGS if it
stays under <HOME>/.conductor: the final component is opened with O_NOFOLLOW, parent directories must not be symlinks
that leave the root, files are private (0600/0700) and must be regular files owned by the current user. Tests inject a
path through the `path=` argument (any location) or a fake HOME.
This is a flag stream, not the Orca ledger (~/.conductor/orca-ledger.jsonl has a strict per-dispatch schema);
the handoff/ledger step folds these lines into the `flags` of the matching ledger line by task/dispatch id.
The same confinement covers the small state files kept next to the flag file (PostToolUse de-duplication, baseline).
"""
import datetime
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile

SCHEMA_VERSION = 1
MAX_COMMAND = 300
SEEN_LIMIT = 500
_SECRETS = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"\b(?:gh[oprsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"), "[REDACTED]"),
    (re.compile(r"(?i)\b(token|api[_-]?key|secret|password|passwd)(\s*[=:]\s*)[^\s'\"]{6,}"), r"\1\2[REDACTED]"),
)


class FlagPathError(OSError):
    pass


def _home(env):
    return env.get("HOME") or os.path.expanduser("~")


def flags_path(env=None):
    env = os.environ if env is None else env
    return env.get("CONDUCTOR_HOOK_FLAGS") or os.path.join(_home(env), ".conductor", "hook-flags.jsonl")


def allowed_root(env=None):
    env = os.environ if env is None else env
    return os.path.join(os.path.abspath(_home(env)), ".conductor")


def redact(text):
    for regex, repl in _SECRETS:
        text = regex.sub(repl, text)
    return text


def _confine(path, env, explicit):
    """Return the absolute path after making sure it may be used; create the parent directory privately."""
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if explicit:
        os.makedirs(parent, exist_ok=True)
        return path
    root = allowed_root(env)
    if not path.startswith(root + os.sep):
        raise FlagPathError("flag path %s is outside the allowed root %s" % (path, root))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    real_root, real_parent = os.path.realpath(root), os.path.realpath(parent)
    if not (real_parent == real_root or real_parent.startswith(real_root + os.sep)):
        raise FlagPathError("flag directory %s resolves outside %s" % (parent, root))
    return os.path.join(real_parent, os.path.basename(path))


def _open(path, flags, mode=0o600):
    fd = os.open(path, flags | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), mode)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        os.close(fd)
        raise FlagPathError("%s is not a regular file owned by the current user" % path)
    return fd


def append_flag(record, path=None, env=None):
    """Append one flag line; returns the written record. Raises OSError when the file cannot be written."""
    env = os.environ if env is None else env
    target = _confine(path or flags_path(env), env, explicit=path is not None)
    row = {"schema_version": SCHEMA_VERSION, "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    row.update(record)
    for key, var in (("task", "CONDUCTOR_TASK_ID"), ("dispatch", "CONDUCTOR_DISPATCH_ID"), ("company", "CONDUCTOR_COMPANY"), ("item", "CONDUCTOR_ITEM")):
        if key not in row and env.get(var):
            row[key] = env[var]
    for key, value in list(row.items()):
        if isinstance(value, str):
            row[key] = redact(value)
    if isinstance(row.get("command"), str) and len(row["command"]) > MAX_COMMAND:
        row["command"] = row["command"][:MAX_COMMAND] + "..."
    line = (json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    fd = _open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line)
        os.fsync(fd)
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return row


# ---- small JSON state files next to the flag file (same confinement)
def _state_file(env, path, suffix):
    env = os.environ if env is None else env
    target = _confine((path or flags_path(env)) + suffix, env, explicit=path is not None)
    if os.path.islink(target):
        raise FlagPathError("%s is a symlink" % target)
    return target


def _load(target):
    try:
        fd = _open(target, os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding="utf-8") as handle:
        try:
            return json.load(handle)
        except ValueError:
            return None


def _store(target, data):
    fd, tmp = tempfile.mkstemp(prefix=".state-", dir=os.path.dirname(target))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def session_token(session_id):
    return hashlib.sha256((session_id or "-").encode("utf-8")).hexdigest()[:16]


def load_state(name, env=None, path=None):
    return _load(_state_file(env, path, "." + name + ".json"))


def save_state(name, data, env=None, path=None):
    target = _state_file(env, path, "." + name + ".json")
    lock = _open(target + ".lock", os.O_WRONLY | os.O_CREAT)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _store(target, data)
    finally:
        os.close(lock)


def peek_unseen(session_id, keys, env=None, path=None):
    """Keys not yet reported for this session. Nothing is recorded until mark_seen()."""
    state = load_state("seen", env, path) or {}
    seen = state.get(session_id or "-", [])
    return [k for k in keys if k not in seen]


def mark_seen(session_id, keys, env=None, path=None):
    target = _state_file(env, path, ".seen.json")
    lock = _open(target + ".lock", os.O_WRONLY | os.O_CREAT)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _load(target) or {}
        seen = state.get(session_id or "-", [])
        state[session_id or "-"] = (seen + [k for k in keys if k not in seen])[-SEEN_LIMIT:]
        while len(state) > 50:
            state.pop(next(iter(state)))
        _store(target, state)
    finally:
        os.close(lock)
