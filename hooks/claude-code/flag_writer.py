"""Append-only JSONL writer for guard flags (test_weakening, file_out_of_scope, ...).

Default file: ~/.conductor/hook-flags.jsonl. In production the path may only come from CONDUCTOR_HOOK_FLAGS if it
stays under <HOME>/.conductor: the final component is opened with O_NOFOLLOW, parent directories must not be symlinks
that leave the root, files are private (0600/0700) and must be regular files owned by the current user. Tests inject a
path through the `path=` argument (any location) or a fake HOME.
This is a flag stream, not the Orca ledger (~/.conductor/orca-ledger.jsonl has a strict per-dispatch schema);
the handoff/ledger step folds these lines into the `flags` of the matching ledger line by task/dispatch id.
The same confinement covers the small state files kept next to the flag file (PostToolUse de-duplication, baseline).
"""
from contextlib import contextmanager
import datetime
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat

SCHEMA_VERSION = 1
MAX_COMMAND = 300
SEEN_LIMIT = 500
SCOPE_HISTORY = "scope-warned|"
SCOPE_FINDING = "file_out_of_scope|"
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


def _wrap(exc, what):
    """ELOOP/ENOTDIR on an O_NOFOLLOW|O_DIRECTORY open mean a symlink or a non-directory is in the way."""
    if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
        return FlagPathError("%s is a symlink or not a directory" % what)
    return exc


def _dir_fd(parent, env, explicit):
    """Open `parent` and return a directory fd. Production: walk <HOME>/.conductor/... one component at a time with
    O_NOFOLLOW, creating missing parts 0700, and check owner and permissions on every opened directory."""
    parent = os.path.abspath(parent)
    if explicit:
        os.makedirs(parent, exist_ok=True)
        return os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    home = os.path.abspath(_home(env))
    rel = os.path.relpath(parent, home)
    parts = rel.split(os.sep)
    if parts[0] != ".conductor" or ".." in parts:
        raise FlagPathError("flag path %s is outside the allowed root %s" % (parent, allowed_root(env)))
    fd = os.open(os.path.realpath(home), os.O_RDONLY | os.O_DIRECTORY)  # the home directory itself is the trust anchor
    try:
        for name in parts:
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise _wrap(exc, os.path.join(home, name))
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise FlagPathError("%s must be owned by the current user and not writable by group/others" % name)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_file(dirfd, name, flags):
    fd = None
    for attempt in range(8):
        try:
            fd = os.open(name, flags | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600, dir_fd=dirfd)
            break
        except FileNotFoundError:
            # macOS can report ENOENT for O_CREAT|O_NOFOLLOW while another process creates the same file: retry
            if not flags & os.O_CREAT or attempt == 7:
                raise
        except OSError as exc:
            raise _wrap(exc, name)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
        os.close(fd)
        raise FlagPathError("%s is not a single-link regular file owned by the current user" % name)
    if info.st_mode & 0o077:
        os.fchmod(fd, 0o600)
    return fd


def append_flag(record, path=None, env=None):
    """Append one flag line; returns the written record. Raises OSError when the file cannot be written."""
    env = os.environ if env is None else env
    target = os.path.abspath(path or flags_path(env))
    row = {"schema_version": SCHEMA_VERSION, "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    row.update(record)
    for key, var in (("task", "CONDUCTOR_TASK_ID"), ("dispatch", "CONDUCTOR_DISPATCH_ID"), ("company", "CONDUCTOR_COMPANY"), ("item", "CONDUCTOR_ITEM"),
                     ("dispatch_task", "CONDUCTOR_DISPATCH_TASK"), ("dispatch_bot", "CONDUCTOR_DISPATCH_BOT"),
                     ("dispatch_item", "CONDUCTOR_DISPATCH_ITEM"), ("dispatch_role", "CONDUCTOR_DISPATCH_ROLE")):
        if key not in row and env.get(var):
            row[key] = env[var]
    for key, value in list(row.items()):
        if isinstance(value, str):
            row[key] = redact(value)
    if isinstance(row.get("command"), str) and len(row["command"]) > MAX_COMMAND:
        row["command"] = row["command"][:MAX_COMMAND] + "..."
    line = (json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    dirfd = _dir_fd(os.path.dirname(target), env, explicit=path is not None)
    try:
        fd = _open_file(dirfd, os.path.basename(target), os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.write(fd, line)
            os.fsync(fd)
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    finally:
        os.close(dirfd)
    return row


# ---- small JSON state files next to the flag file (same confinement)
def _state_target(env, path, suffix):
    env = os.environ if env is None else env
    return os.path.abspath((path or flags_path(env)) + suffix), path is not None, env


def _read_json(dirfd, name):
    try:
        fd = _open_file(dirfd, name, os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding="utf-8") as handle:
        try:
            return json.load(handle)
        except ValueError:
            return None


def _write_json(dirfd, name, data):
    try:
        if stat.S_ISLNK(os.lstat(name, dir_fd=dirfd).st_mode):
            raise FlagPathError("%s is a symlink" % name)
    except FileNotFoundError:
        pass
    tmp = ".state-%s.tmp" % secrets.token_hex(8)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dirfd)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dirfd)
        except OSError:
            pass
        raise


class _Locked:
    def __init__(self, env, path, suffix):
        self.target, explicit, self.env = _state_target(env, path, suffix)
        self.dirfd = _dir_fd(os.path.dirname(self.target), self.env, explicit)
        self.name = os.path.basename(self.target)
        self.lock = None

    def __enter__(self):
        try:
            self.lock = _open_file(self.dirfd, self.name + ".lock", os.O_WRONLY | os.O_CREAT)
            fcntl.flock(self.lock, fcntl.LOCK_EX)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        if self.lock is not None:
            os.close(self.lock)
        os.close(self.dirfd)


def load_state(name, env=None, path=None):
    target, explicit, env = _state_target(env, path, "." + name + ".json")
    dirfd = _dir_fd(os.path.dirname(target), env, explicit)
    try:
        return _read_json(dirfd, os.path.basename(target))
    finally:
        os.close(dirfd)


@contextmanager
def edit_state(name, env=None, path=None):
    """Hold one lock across a state read, decision and replacement."""
    with _Locked(env, path, "." + name + ".json") as box:
        yield _read_json(box.dirfd, box.name), lambda data: _write_json(box.dirfd, box.name, data)


def write_capture(name, data, env=None):
    """Write a private file under <HOME>/.conductor/captures (owner smoke runs); same confinement as the ledger."""
    env = os.environ if env is None else env
    dirfd = _dir_fd(os.path.join(allowed_root(env), "captures"), env, explicit=False)
    try:
        fd = _open_file(dirfd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    finally:
        os.close(dirfd)


def session_token(session_id):
    return hashlib.sha256((session_id or "-").encode("utf-8")).hexdigest()[:16]


def peek_unseen(session_id, keys, env=None, path=None):
    """Keys not yet reported for this session. Nothing is recorded until mark_seen()."""
    state = load_state("seen", env, path) or {}
    seen = set(state.get(session_id or "-", ()))
    return [k for k in keys if k not in seen]


def scope_warnings(session_id, env=None):
    state = load_state("seen", env) or {}
    keys = state.get(session_id or "-", ())
    return {k[len(SCOPE_HISTORY):] if k.startswith(SCOPE_HISTORY) else k[len(SCOPE_FINDING):].rsplit("|", 1)[0]
            for k in keys if k.startswith((SCOPE_HISTORY, SCOPE_FINDING))}


def mark_seen(session_id, keys, env=None, path=None):
    with _Locked(env, path, ".seen.json") as box:
        state = _read_json(box.dirfd, box.name) or {}
        seen = state.get(session_id or "-", [])
        known = set(seen)
        recent = [k for k in seen if not k.startswith(SCOPE_HISTORY)]
        recent.extend(k for k in keys if k not in known)
        # Keep only the path of evicted scope findings, for later undo detection.
        history = {k for k in seen if k.startswith(SCOPE_HISTORY)}
        history.update(SCOPE_HISTORY + k[len(SCOPE_FINDING):].rsplit("|", 1)[0]
                       for k in recent[:-SEEN_LIMIT] if k.startswith(SCOPE_FINDING))
        state[session_id or "-"] = recent[-SEEN_LIMIT:] + sorted(history)
        while len(state) > 50:
            state.pop(next(iter(state)))
        _write_json(box.dirfd, box.name, state)
