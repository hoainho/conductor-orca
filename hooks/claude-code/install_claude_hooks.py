"""Install the conductor guard hooks into ONE worktree's project-level .claude/settings.json (never the global one).

plan()   -> what would change (no side effects)
apply()  -> do it: merge into the existing settings, remember the original so `remove` can restore it byte for byte
remove() -> undo: restore the original bytes when nothing else changed since, otherwise strip only our own entries

Safety rules: the target must be the git top level of the given worktree; `.claude` and the settings file must be real
entries inside it (no symlinks that leave it); writes go through an exclusive temp file plus rename; nothing outside the
worktree's `.claude/` is written, and ~/.claude is never read or written. Install state (the original file, env values we
replaced) lives in `.claude/conductor-guard.<settings|settings.local>.state.json`, one per target file.
"""
import base64
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "conductor_guard.py")
SCRIPT = "conductor_guard.py"
MATCHER = "Bash|Edit|Write|MultiEdit|NotebookEdit"
TOOL_EVENTS = (("PreToolUse", "pre"), ("PostToolUse", "post"), ("PostToolUseFailure", "post"))
EVENTS = TOOL_EVENTS + (("PostToolBatch", "post"), ("UserPromptSubmit", "post"), ("Stop", "post"))
DISPATCH_ENV = ("CONDUCTOR_SCRATCH_DIR", "CONDUCTOR_TASK_ID", "CONDUCTOR_DISPATCH_ID",
                "CONDUCTOR_SCOPE_REQUIRED", "CONDUCTOR_SCOPE_MODE", "CONDUCTOR_RUN_FILE")


class InstallError(Exception):
    pass


def _command(mode):
    return "python3 -I %s %s" % (shlex.quote(GUARD), mode)


def _handler(event, mode):
    handler = {"type": "command", "command": _command(mode), "timeout": 30}
    if event == "PreToolUse":
        handler["onFailure"] = "block"  # a guard that cannot start must not silently allow the call (Claude Code >= 2.1.295)
    return handler


def _group(event, mode):
    group = {"hooks": [_handler(event, mode)]}
    if (event, mode) in TOOL_EVENTS:
        group["matcher"] = MATCHER
    return group


def _current_commands():
    return {_command("pre"), _command("post")}


def _is_ours(handler, ours=None):
    """A handler is ours only if its command is exactly one we installed (this checkout's, or one recorded in the install
    state); a look-alike at another path, even with the same file name, belongs to the user."""
    if not isinstance(handler, dict) or not isinstance(handler.get("command"), str):
        return False
    return handler["command"] in (ours if ours is not None else _current_commands())


def _group_ours(group, ours=None):
    return isinstance(group, dict) and any(_is_ours(h, ours) for h in (group.get("hooks") or []))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _dumps(data):
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


# ------------------------------------------------------------------ target validation
def _target(worktree, home, local):
    home_real = os.path.realpath(home)
    wt = os.path.abspath(worktree)
    wt_real = os.path.realpath(wt)
    if not os.path.isdir(wt_real):
        raise InstallError("%s is not a directory" % worktree)
    if wt_real in (home_real, os.path.join(home_real, ".claude")):
        raise InstallError("refusing to touch the user's home/.claude (%s): hooks are installed per worktree only" % wt_real)
    proc = subprocess.run(["git", "-C", wt_real, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if proc.returncode or os.path.realpath(proc.stdout.strip()) != wt_real:
        raise InstallError("%s is not the root of a git worktree" % worktree)
    directory = os.path.join(wt, ".claude")
    if os.path.lexists(directory) and (os.path.islink(directory) or os.path.realpath(directory) != os.path.join(wt_real, ".claude")):
        raise InstallError("%s is not a real directory inside the worktree (symlink?)" % directory)
    path = os.path.join(directory, "settings.local.json" if local else "settings.json")
    if os.path.lexists(path) and (os.path.islink(path) or not os.path.isfile(path)):
        raise InstallError("%s is not a regular file (symlink?)" % path)
    if os.path.realpath(path) in (os.path.join(home_real, ".claude", "settings.json"), os.path.join(home_real, ".claude", "settings.local.json")):
        raise InstallError("%s is the user's global settings file" % path)
    state = os.path.join(directory, "conductor-guard.%s.state.json" % os.path.basename(path)[:-len(".json")])
    if os.path.lexists(state) and (os.path.islink(state) or not os.path.isfile(state)):
        raise InstallError("%s is not a regular file (symlink?)" % state)
    return {"dir": directory, "path": path, "state": state, "wt_real": wt_real}


def _read_bytes(path):
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise InstallError("cannot read %s: %s" % (path, exc))


def _parse(path, data):
    if data is None:
        return {}
    try:
        value = json.loads(data.decode("utf-8")) if data.strip() else {}
    except (ValueError, UnicodeDecodeError) as exc:
        raise InstallError("cannot parse %s: %s (left untouched)" % (path, exc))
    if not isinstance(value, dict):
        raise InstallError("%s is not a JSON object (left untouched)" % path)
    return value


def _load_state(path, target_path):
    data = _read_bytes(path)
    if data is None:
        return None
    try:
        state = json.loads(data.decode("utf-8"))
        assert isinstance(state, dict) and state.get("schema") == 1
    except (ValueError, AssertionError, UnicodeDecodeError):
        raise InstallError("%s is damaged; restore the settings file by hand and delete it" % path)
    if state.get("file") != os.path.basename(target_path):
        raise InstallError("%s belongs to %s, not to %s; refusing to use it" % (path, state.get("file"), os.path.basename(target_path)))
    return state


# ------------------------------------------------------------------ merge / strip
def _merged(before, env_updates, env_prev, ours):
    after = json.loads(json.dumps(before))
    hooks = after.get("hooks")
    if not isinstance(hooks, dict):
        hooks = after["hooks"] = {}
    for event, mode in EVENTS:
        groups = hooks.get(event)
        groups = list(groups) if isinstance(groups, list) else []
        out, placed = [], False
        for group in groups:
            if _group_ours(group, ours):
                rest = [h for h in group.get("hooks") or [] if not _is_ours(h, ours)]
                if rest:
                    out.append(dict(group, hooks=rest))
                if not placed:
                    out.append(_group(event, mode))
                    placed = True
            else:
                out.append(group)
        hooks[event] = out if placed else out + [_group(event, mode)]
    if env_updates:
        env = after.get("env")
        if not isinstance(env, dict):
            env = after["env"] = {}
        for key, value in env_updates.items():
            env_prev.setdefault(key, env.get(key))
            env[key] = value
    return after


def _stripped(before, state, ours):
    after = json.loads(json.dumps(before))
    hooks = after.get("hooks")
    if isinstance(hooks, dict):
        for event, _ in EVENTS:
            groups = hooks.get(event)
            if not isinstance(groups, list):
                continue
            out = []
            for group in groups:
                if _group_ours(group, ours):
                    rest = [h for h in group["hooks"] if not _is_ours(h, ours)]
                    if rest:
                        out.append(dict(group, hooks=rest))
                else:
                    out.append(group)
            if out:
                hooks[event] = out
            else:
                del hooks[event]
        if not hooks:
            del after["hooks"]
    env = after.get("env")
    if isinstance(env, dict):
        for key, value in (state.get("env_set") or {}).items():
            if env.get(key) == value:  # still the value we wrote: give the old one back; a value the user changed is theirs
                previous = (state.get("env_prev") or {}).get(key)
                if previous is None:
                    del env[key]
                else:
                    env[key] = previous
        if not env:
            del after["env"]
    return after


def _flags_ok(flags_path, home):
    root = os.path.join(os.path.abspath(home), ".conductor")
    path = os.path.abspath(flags_path)
    if not path.startswith(root + os.sep):
        raise InstallError("--flags-path must stay under %s (got %s)" % (root, flags_path))
    return path


# ------------------------------------------------------------------ plan / apply / remove
def plan(worktree, home=None, scope_file=None, flags_path=None, local=False, remove=False, launch_env=None):
    home = home or os.path.expanduser("~")
    target = _target(worktree, home, local)
    env_updates = dict(launch_env or {})
    if scope_file:
        env_updates["CONDUCTOR_SCOPE_FILE"] = os.path.abspath(scope_file)
    if flags_path:
        env_updates["CONDUCTOR_HOOK_FLAGS"] = _flags_ok(flags_path, home)
    current = _read_bytes(target["path"])
    before = _parse(target["path"], current)
    state = _load_state(target["state"], target["path"])
    ours = set((state or {}).get("commands") or []) | _current_commands()
    result = {"path": target["path"], "state_path": target["state"], "existed": current is not None, "before": before,
              "write": None, "delete": False, "state": None, "delete_state": False, "restore_mode": None}
    if remove:
        if state is None:
            result.update(after=before, changed=False, note="not installed (no state for %s): nothing to remove" % os.path.basename(target["path"]))
            return result
        result["delete_state"] = True
        original = base64.b64decode(state["original_b64"]) if state.get("original_b64") is not None else None
        if current is not None and state.get("exact") and _sha(current) == state.get("installed_sha256"):
            result["note"] = "restored the original file byte for byte"
            result["write"], result["delete"] = original, original is None  # the mode stays what the file has NOW: rollback never widens one the user tightened
            result["after"] = _parse(target["path"], original)
        else:
            after = _stripped(before, state, ours)
            result["note"] = "settings were edited since install: removed only the guard entries and kept the other changes"
            result["after"] = after
            if not after and not state.get("existed"):
                result["delete"] = True
            else:
                result["write"] = _dumps(after) if current is not None else None
        result["changed"] = True
        return result
    env_prev = dict((state or {}).get("env_prev") or {})
    env_set = dict((state or {}).get("env_set") or {})
    after = _merged(before, env_updates, env_prev, ours)
    env_set.update(env_updates)
    data = _dumps(after)
    untouched = state is None or (current is not None and _sha(current) == state.get("installed_sha256"))
    exact = untouched if state is None else bool(state.get("exact")) and untouched
    new_state = {"schema": 1, "file": os.path.basename(target["path"]), "existed": bool(state["existed"]) if state else current is not None,
                 "original_b64": state["original_b64"] if state else (base64.b64encode(current).decode("ascii") if current is not None else None),
                 "installed_sha256": _sha(data), "exact": exact, "commands": sorted(_current_commands()),
                 "mode": state["mode"] if state else (stat.S_IMODE(os.stat(target["path"]).st_mode) if current is not None else None),
                 "env_prev": env_prev, "env_set": env_set}
    result.update(after=after, write=data, state=new_state, changed=data != current or new_state != state, note="installed")
    return result


def _atomic_write(path, data, mode):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".conductor-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _commit(result):
    if not result["changed"]:
        return
    path = result["path"]
    if result["state"] is not None:
        _atomic_write(result["state_path"], _dumps(result["state"]), 0o600)
    if result["delete"]:
        if os.path.lexists(path):
            os.remove(path)
    elif result["write"] is not None:
        mode = result.get("restore_mode")
        if mode is None and os.path.exists(path):
            mode = stat.S_IMODE(os.stat(path).st_mode)
        _atomic_write(path, result["write"], mode if mode is not None else 0o644)
    if result["delete_state"] and os.path.lexists(result["state_path"]):
        os.remove(result["state_path"])
    try:
        os.rmdir(os.path.dirname(path))  # only succeeds when we left .claude empty
    except OSError:
        pass


def apply(worktree, home=None, scope_file=None, flags_path=None, local=False):
    result = plan(worktree, home, scope_file, flags_path, local)
    _commit(result)
    return result


def remove(worktree, home=None, local=False):
    result = plan(worktree, home, local=local, remove=True)
    _commit(result)
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="install-claude-hooks", description="Install the conductor guard hooks into a worktree's project-level .claude/settings.json (dry run unless --apply).")
    parser.add_argument("worktree")
    parser.add_argument("--apply", action="store_true", help="write the file (default: print what would happen)")
    parser.add_argument("--remove", action="store_true", help="undo a previous install (restores the original file when untouched since)")
    parser.add_argument("--scope-file", help="path of the scope file the dispatcher writes (sets CONDUCTOR_SCOPE_FILE in the project env)")
    parser.add_argument("--flags-path", help="flag ledger path under ~/.conductor (sets CONDUCTOR_HOOK_FLAGS; default ~/.conductor/hook-flags.jsonl)")
    parser.add_argument("--launch-env", type=json.loads, metavar="JSON", help="Conductor's Claude dispatch environment")
    parser.add_argument("--local", action="store_true", help="use .claude/settings.local.json (not meant to be committed) instead of settings.json")
    args = parser.parse_args(argv)
    try:
        launch_env = args.launch_env
        if launch_env is not None and (not isinstance(launch_env, dict) or set(launch_env) != set(DISPATCH_ENV)
                                       or not all(isinstance(value, str) for value in launch_env.values())
                                       or not args.scope_file or args.local or args.remove):
            raise InstallError("--launch-env requires the dispatch environment and --scope-file in project settings")
        result = plan(args.worktree, scope_file=args.scope_file, flags_path=args.flags_path, local=args.local,
                      remove=args.remove, launch_env=launch_env)
        if args.apply:
            _commit(result)
    except InstallError as exc:
        print("install-claude-hooks: %s" % exc, file=sys.stderr)
        return 2
    verb = "remove" if args.remove else "write"
    print("%s %s (%s)%s" % ("applied:" if args.apply else "dry run: would %s" % verb, result["path"], result["note"], "" if result["changed"] else " [no change]"))
    if not args.apply and result["changed"]:
        print(json.dumps(result["after"], indent=2, ensure_ascii=False))
        print("re-run with --apply to do it. Only this worktree's .claude/ is touched; ~/.claude is never read or written.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
