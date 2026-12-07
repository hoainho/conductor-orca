#!/usr/bin/env python3
"""Claude Code hook entry point for the conductor guard.

    conductor_guard.py pre    PreToolUse : block with a reason (JSON permissionDecision=deny, exit 0)
    conductor_guard.py post   PostToolUse: flag what the pre-checks cannot see (JSON decision=block, exit 0)

Every block/flag also appends a line to the flag ledger (see flag_writer.py). Unparseable input or an internal error
fails CLOSED for `pre` (exit 2, stderr shown to Claude); set CONDUCTOR_GUARD_FAIL_OPEN=1 to fail open instead.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import flag_writer  # noqa: E402
import guard_rules  # noqa: E402

MODES = {"pre": "PreToolUse", "post": "PostToolUse"}


def _record(finding, payload, mode, env):
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    row = {"flag": finding["flag"], "rule": finding["rule"], "decision": "deny" if mode == "pre" else "flag",
           "hook_event": MODES[mode], "tool": payload.get("tool_name"), "session_id": payload.get("session_id"),
           "cwd": payload.get("cwd"), "reason": finding["reason"]}
    if finding.get("path"):
        row["path"] = finding["path"]
    if finding.get("paths"):
        row["paths"] = finding["paths"][:50]
    if isinstance(tool_input.get("command"), str):
        row["command"] = tool_input["command"]
    elif tool_input.get("file_path"):
        row["target"] = tool_input["file_path"]
    return row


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
        findings = guard_rules.evaluate_pre(payload, env) if mode == "pre" else guard_rules.evaluate_post(payload, env)
        if mode == "post" and findings:
            findings = _unseen(findings, payload, env)
    except Exception as exc:  # noqa: BLE001 - a guard must never crash into "allow" by accident
        print("conductor guard (%s) internal error: %s: %s" % (mode, type(exc).__name__, exc), file=stderr)
        if fail_open:
            return 0
        return 2 if mode == "pre" else 1
    if not findings:
        return 0
    for finding in findings:
        try:
            flag_writer.append_flag(_record(finding, payload, mode, env), env=env)
        except OSError as exc:
            print("conductor guard: could not write the flag ledger (%s); the decision still applies" % exc, file=stderr)
    reason = "\n".join(f["reason"] for f in findings)
    if mode == "pre":
        body = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}
    else:
        body = {"decision": "block", "reason": reason}
    stdout.write(json.dumps(body, ensure_ascii=False) + "\n")
    return 0


def _unseen(findings, payload, env):
    out = []
    for finding in findings:
        keys = finding.get("keys") or [finding["flag"] + "|" + finding.get("path", "")]
        fresh = flag_writer.unseen(payload.get("session_id"), keys, env=env)
        if fresh:
            out.append(finding)
    return out


if __name__ == "__main__":
    sys.exit(main())
