"""Append-only JSONL writer for guard flags (test_weakening, file_out_of_scope, ...).

Default file: ~/.conductor/hook-flags.jsonl. Override with CONDUCTOR_HOOK_FLAGS or the `path` argument (tests).
This is a flag stream, not the Orca ledger (~/.conductor/orca-ledger.jsonl has a strict per-dispatch schema);
the handoff/ledger step folds these lines into the `flags` of the matching ledger line by task/dispatch id.
"""
import datetime
import fcntl
import json
import os
import re

SCHEMA_VERSION = 1
MAX_COMMAND = 300
SEEN_LIMIT = 500
_SECRETS = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"\b(?:gh[oprsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"), "[REDACTED]"),
    (re.compile(r"(?i)\b(token|api[_-]?key|secret|password|passwd)(\s*[=:]\s*)[^\s'\"]{6,}"), r"\1\2[REDACTED]"),
)


def flags_path(env=None):
    env = os.environ if env is None else env
    return env.get("CONDUCTOR_HOOK_FLAGS") or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".conductor", "hook-flags.jsonl")


def redact(text):
    for regex, repl in _SECRETS:
        text = regex.sub(repl, text)
    return text


def append_flag(record, path=None, env=None):
    """Append one flag line; returns the written record. Raises OSError when the file cannot be written."""
    env = os.environ if env is None else env
    path = path or flags_path(env)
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
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    line = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
        fcntl.flock(handle, fcntl.LOCK_UN)
    return row


def unseen(session_id, keys, env=None, path=None):
    """Return the keys not yet reported for this session and remember them (PostToolUse de-duplication)."""
    state_path = (path or flags_path(env)) + ".seen.json"
    os.makedirs(os.path.dirname(os.path.abspath(state_path)), exist_ok=True)
    with open(state_path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(state_path, encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError):
            state = {}
        seen = state.get(session_id or "-", [])
        fresh = [k for k in keys if k not in seen]
        if fresh:
            state[session_id or "-"] = (seen + fresh)[-SEEN_LIMIT:]
            while len(state) > 50:
                state.pop(next(iter(state)))
            tmp = state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(state, handle)
            os.replace(tmp, state_path)
        fcntl.flock(lock, fcntl.LOCK_UN)
    return fresh
