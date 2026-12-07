#!/usr/bin/env python3
"""Claude Code hook entry point for the conductor guard.

    conductor_guard.py pre    PreToolUse : block with a reason (JSON permissionDecision=deny, exit 0)
    conductor_guard.py post   PostToolUse: flag what the pre-checks cannot see (JSON decision=block, exit 0)

Every block/flag also appends a line to the flag ledger (see flag_writer.py). Unparseable input or an internal error
fails CLOSED for `pre` (exit 2, stderr shown to Claude); set CONDUCTOR_GUARD_FAIL_OPEN=1 to fail open instead.
"""
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import flag_writer  # noqa: E402
import guard_rules  # noqa: E402

MODES = {"pre": "PreToolUse", "post": "PostToolUse"}


def _record(finding, payload, mode, env):
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    row = {"flag": finding["flag"], "rule": finding["rule"], "decision": finding.get("decision") or ("deny" if mode == "pre" else "flag"),
           "hook_event": payload.get("hook_event_name") or MODES[mode], "tool": payload.get("tool_name"), "session_id": payload.get("session_id"),
           "cwd": payload.get("cwd"), "reason": finding["reason"]}
    if finding.get("path"):
        row["path"] = finding["path"]
    if finding.get("paths"):
        row["paths"] = finding["paths"][:50]
    command = tool_input.get("command")
    if isinstance(command, str):
        # metadata only: the raw command line may carry secrets and is not needed to audit a flag
        row["command_sha256"] = hashlib.sha256(command.encode("utf-8", "replace")).hexdigest()
        row["command_len"] = len(command)
        words = command.split()
        row["command_name"] = os.path.basename(words[0]) if words else ""
    elif tool_input.get("file_path"):
        row["target"] = tool_input["file_path"]
    return row


def _advance_baseline(payload, env, snap, stderr):
    if snap is None:
        return
    try:
        flag_writer.save_state(_baseline_name(payload), snap, env=env)
    except OSError as exc:
        print("conductor guard: could not update the session baseline (%s)" % exc, file=stderr)


def _baseline_name(payload):
    return "baseline-" + flag_writer.session_token(payload.get("session_id"))


def _ensure_baseline(payload, env, stderr):
    """Snapshot the worktree right before EVERY tool call. Whatever changed since the previous call's Post snapshot happened
    between calls, by an unknown actor: it is noted (unattributed_change) and charged to no call."""
    if payload.get("tool_name") not in guard_rules.POST_TOOLS:
        return
    try:
        name = _baseline_name(payload)
        snap = guard_rules.snapshot(payload, env)
        if snap is None:
            return
        previous = flag_writer.load_state(name, env=env)
        if previous and isinstance(previous.get("digests"), dict):
            old, new = previous["digests"], snap["digests"]
            drift = sorted(p for p in set(old) | set(new) if old.get(p) != new.get(p))
            if drift:
                flag_writer.append_flag({
                    "flag": "unattributed_change", "rule": "post-check", "decision": "note", "hook_event": "PreToolUse",
                    "tool": payload.get("tool_name"), "session_id": payload.get("session_id"), "cwd": payload.get("cwd"),
                    "paths": drift[:50], "path": drift[0],
                    "reason": "%d file(s) changed between tool calls by an actor the guard cannot identify; not charged to any call" % len(drift)}, env=env)
        flag_writer.save_state(name, snap, env=env)
    except Exception as exc:  # noqa: BLE001 - a missing baseline only makes Post more conservative
        print("conductor guard: could not record the baseline (%s)" % exc, file=stderr)


def main(argv=None, stdin=None, stdout=None, stderr=None, env=None):
    argv = sys.argv[1:] if argv is None else argv
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    env = os.environ if env is None else env
    if len(argv) != 1 or argv[0] not in MODES:
        print("usage: conductor_guard.py pre|post  (hook JSON on stdin)", file=stderr)
        return 2
    mode = argv[0]
    fail_open = env.get("CONDUCTOR_GUARD_FAIL_OPEN") == "1"
    try:
        payload = json.loads(stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("hook input is not a JSON object")
        if mode == "pre":
            findings = guard_rules.evaluate_pre(payload, env)
            _ensure_baseline(payload, env, stderr)
        else:
            try:
                baseline = flag_writer.load_state(_baseline_name(payload), env=env)
            except OSError as exc:
                print("conductor guard: could not read the session baseline (%s)" % exc, file=stderr)
                baseline = None
            findings = guard_rules.evaluate_post(payload, env, baseline)
            findings, fresh_keys = _unseen(findings, payload, env, stderr)
            new_snapshot = guard_rules.snapshot(payload, env)
    except Exception as exc:  # noqa: BLE001 - a guard must never crash into "allow" by accident
        print("conductor guard (%s) internal error: %s: %s" % (mode, type(exc).__name__, exc), file=stderr)
        if fail_open:
            return 0
        return 2 if mode == "pre" else 1
    if mode == "post" and not findings:
        _advance_baseline(payload, env, new_snapshot, stderr)
        return 0
    if not findings:
        return 0
    written = True
    for finding in findings:
        try:
            flag_writer.append_flag(_record(finding, payload, mode, env), env=env)
        except OSError as exc:
            written = False
            print("conductor guard: could not write the flag ledger (%s); the decision still applies" % exc, file=stderr)
    if mode == "post" and written and fresh_keys:
        try:
            flag_writer.mark_seen(payload.get("session_id"), fresh_keys, env=env)
        except OSError as exc:
            print("conductor guard: could not record the de-duplication state (%s)" % exc, file=stderr)
    if mode == "post" and written:
        _advance_baseline(payload, env, new_snapshot, stderr)  # a finding whose flag line failed to write stays visible next time
    reason = "\n".join(f["reason"] for f in findings)
    if mode == "pre":
        verdict = "ask" if all(f.get("decision") == "ask" for f in findings) else "deny"
        body = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": verdict, "permissionDecisionReason": reason}}
    elif payload.get("hook_event_name") == "PostToolUseFailure":
        body = {"hookSpecificOutput": {"hookEventName": "PostToolUseFailure", "additionalContext": reason}}
    else:
        body = {"decision": "block", "reason": reason}
    stdout.write(json.dumps(body, ensure_ascii=False) + "\n")
    return 0


def _unseen(findings, payload, env, stderr):
    """Drop what this session already heard about. Nothing is recorded as seen until the flag line is written."""
    out, all_fresh = [], []
    for finding in findings:
        keys = finding.get("keys") or [finding["flag"] + "|" + finding.get("path", "")]
        try:
            fresh = flag_writer.peek_unseen(payload.get("session_id"), keys, env=env)
        except OSError as exc:
            print("conductor guard: could not read the de-duplication state (%s)" % exc, file=stderr)
            fresh = keys
        if fresh:
            out.append(finding)
            all_fresh += fresh
    return out, all_fresh


if __name__ == "__main__":
    sys.exit(main())
