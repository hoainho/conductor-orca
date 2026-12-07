"""Install the conductor guard hooks into ONE worktree's project-level .claude/settings.json (never the global one).

plan()   -> what would be written (no side effects)
apply()  -> write it (merge with existing settings, idempotent)
remove() -> take exactly our entries back out
"""
import json
import os
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "conductor_guard.py")
MARKER = "conductor_guard.py"
MATCHER = "Bash|Edit|Write|MultiEdit|NotebookEdit"
ENV_KEYS = ("CONDUCTOR_SCOPE_FILE", "CONDUCTOR_HOOK_FLAGS")


class InstallError(Exception):
    pass


def _command(mode):
    return "python3 -I %s %s" % (shlex.quote(GUARD), mode)


def _entry(mode):
    return {"matcher": MATCHER, "hooks": [{"type": "command", "command": _command(mode), "timeout": 30}]}


def _ours(entry):
    return any(MARKER in str(h.get("command", "")) for h in (entry.get("hooks") or []) if isinstance(h, dict))


def _target(worktree, home, local):
    home = os.path.realpath(home)
    wt = os.path.realpath(worktree)
    if not os.path.isdir(wt):
        raise InstallError("%s is not a directory" % worktree)
    if wt in (home, os.path.join(home, ".claude")):
        raise InstallError("refusing to touch the user's home/.claude (%s): hooks are installed per worktree only" % wt)
    if not os.path.exists(os.path.join(wt, ".git")):
        raise InstallError("%s is not a git worktree (no .git)" % wt)
    settings_dir = os.path.join(os.path.abspath(worktree), ".claude")
    if os.path.realpath(settings_dir) == os.path.join(home, ".claude"):
        raise InstallError("%s resolves to the user's global ~/.claude" % settings_dir)
    path = os.path.join(settings_dir, "settings.local.json" if local else "settings.json")
    if os.path.realpath(path) in (os.path.join(home, ".claude", "settings.json"), os.path.join(home, ".claude", "settings.local.json")):
        raise InstallError("%s is the user's global settings file" % path)
    return path


def _load(path):
    if not os.path.exists(path):
        return None, {}
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        data = json.loads(text) if text.strip() else {}
    except (OSError, ValueError) as exc:
        raise InstallError("cannot parse %s: %s (left untouched)" % (path, exc))
    if not isinstance(data, dict):
        raise InstallError("%s is not a JSON object (left untouched)" % path)
    return text, data


def _merged(before, scope_file, flags_path):
    after = json.loads(json.dumps(before))
    hooks = after.setdefault("hooks", {})
    for event, mode in (("PreToolUse", "pre"), ("PostToolUse", "post")):
        entries = hooks.get(event)
        entries = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
        replaced, out = False, []
        for entry in entries:
            if _ours(entry):
                if not replaced:
                    out.append(_entry(mode))
                    replaced = True
            else:
                out.append(entry)
        hooks[event] = out if replaced else out + [_entry(mode)]
    env = after.setdefault("env", {}) if (scope_file or flags_path) else after.get("env", {})
    if scope_file:
        env["CONDUCTOR_SCOPE_FILE"] = os.path.abspath(scope_file)
    if flags_path:
        env["CONDUCTOR_HOOK_FLAGS"] = os.path.abspath(flags_path)
    if not after.get("env"):
        after.pop("env", None)
    return after


def _stripped(before):
    after = json.loads(json.dumps(before))
    hooks = after.get("hooks")
    if isinstance(hooks, dict):
        for event in ("PreToolUse", "PostToolUse"):
            if isinstance(hooks.get(event), list):
                hooks[event] = [e for e in hooks[event] if not (isinstance(e, dict) and _ours(e))]
                if not hooks[event]:
                    del hooks[event]
        if not hooks:
            del after["hooks"]
    if isinstance(after.get("env"), dict):
        for key in ENV_KEYS:
            after["env"].pop(key, None)
        if not after["env"]:
            del after["env"]
    return after


def plan(worktree, home=None, scope_file=None, flags_path=None, local=False, remove=False):
    path = _target(worktree, home or os.path.expanduser("~"), local)
    text, before = _load(path)
    after = _stripped(before) if remove else _merged(before, scope_file, flags_path)
    return {"path": path, "existed": text is not None, "before": before, "after": after, "changed": after != before or (text is None and not remove)}


def _write(result):
    path, after = result["path"], result["after"]
    if not result["changed"]:
        return
    if not after and result["existed"] is not None:
        if os.path.exists(path):
            os.remove(path)
            try:
                os.rmdir(os.path.dirname(path))
            except OSError:
                pass
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(after, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(tmp, path)


def apply(worktree, home=None, scope_file=None, flags_path=None, local=False):
    result = plan(worktree, home, scope_file, flags_path, local)
    _write(result)
    return result


def remove(worktree, home=None, local=False):
    result = plan(worktree, home, local=local, remove=True)
    _write(result)
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="install-claude-hooks", description="Install the conductor guard hooks into a worktree's project-level .claude/settings.json (dry run unless --apply).")
    parser.add_argument("worktree")
    parser.add_argument("--apply", action="store_true", help="write the file (default: print what would be written)")
    parser.add_argument("--remove", action="store_true", help="take our hook entries out again")
    parser.add_argument("--scope-file", help="path of the scope file the dispatcher writes (sets CONDUCTOR_SCOPE_FILE in the project env)")
    parser.add_argument("--flags-path", help="flag ledger path (sets CONDUCTOR_HOOK_FLAGS; default ~/.conductor/hook-flags.jsonl)")
    parser.add_argument("--local", action="store_true", help="use .claude/settings.local.json (not meant to be committed) instead of settings.json")
    args = parser.parse_args(argv)
    try:
        result = plan(args.worktree, scope_file=args.scope_file, flags_path=args.flags_path, local=args.local, remove=args.remove)
        if args.apply:
            _write(result)
    except InstallError as exc:
        print("install-claude-hooks: %s" % exc, file=sys.stderr)
        return 2
    print("%s %s%s" % ("applied" if args.apply else "dry run: would write", result["path"], "" if result["changed"] else " (no change)"))
    if not args.apply:
        print(json.dumps(result["after"], indent=2, ensure_ascii=False))
        print("re-run with --apply to write it. Only this worktree is touched; ~/.claude is never read or written.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
