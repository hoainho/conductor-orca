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
from time import monotonic

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import flag_writer  # noqa: E402
import guard_rules  # noqa: E402

MODES = {"pre": "PreToolUse", "post": "PostToolUse"}
TURN_BOUNDARIES = {"UserPromptSubmit", "Stop"}
CALL_TTL_SECONDS = 15 * 60  # Fallback when Claude never emits a closing event.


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


def _note_unattributed(payload, env, previous, snap, window, stderr):
    if previous is None or snap is None:
        return False
    drift, _ = guard_rules.snapshot_delta(previous, snap)
    if not drift:
        return False
    try:
        flag_writer.append_flag({
            "flag": "unattributed_change", "rule": "post-check", "decision": "note",
            "hook_event": payload.get("hook_event_name"), "session_id": payload.get("session_id"), "cwd": payload.get("cwd"),
            "paths": drift[:50], "path": drift[0],
            "reason": "%d file(s) changed %s; not charged to any call" % (len(drift), window),
        }, env=env)
    except OSError as exc:
        print("conductor guard: could not write the unattributed change to the ledger (%s)" % exc, file=stderr)
    return True


def _observe(state, payload, env, snap, dropped, stderr):
    if snap is None:
        return
    if snap["metadata_only"] and not state.get("metadata_only_noted"):
        try:
            flag_writer.append_flag({
                "flag": "snapshot_metadata_only", "rule": "post-check", "decision": "note",
                "hook_event": payload.get("hook_event_name"), "session_id": payload.get("session_id"), "cwd": payload.get("cwd"),
                "reason": "The snapshot read limit was reached. Some ordinary files are compared by metadata (size, timestamps "
                          "and inode) instead of content; tests, configs and snapshots are still hashed in full.",
            }, env=env)
            state["metadata_only_noted"] = True
        except OSError as exc:
            print("conductor guard: could not record metadata-only snapshot comparison (%s)" % exc, file=stderr)
    for path in dropped:
        del snap["files"][path]
        snap["texts"].pop(path, None)
    state["observed"] = snap


def _scope_warnings(payload, env, stderr):
    try:
        return flag_writer.scope_warnings(payload.get("session_id"), env)
    except OSError as exc:
        print("conductor guard: could not read prior scope warnings (%s)" % exc, file=stderr)
        return set()


def _track(payload, mode, env, stderr, *, paths=None):
    """Pair Pre/Post by tool ID; a shared worktree diff cannot prove authorship within an overlap."""
    event = payload.get("hook_event_name")
    batch, boundary = event == "PostToolBatch", event in TURN_BOUNDARIES
    cleanup = batch or boundary
    if not cleanup and payload.get("tool_name") not in guard_rules.POST_TOOLS:
        return []
    call_id = payload.get("tool_use_id") or ""
    name = "calls-" + flag_writer.session_token(payload.get("session_id"))
    try:
        with flag_writer.edit_state(name, env=env) as (stored, save):
            state = stored or {"calls": {}, "observed": None, "overlap": False}
            calls, previous = state["calls"], state["observed"]
            for call in calls.values():
                if call and "started" in call and call.get("before") is not None:
                    if state["overlap"] or call["before"] == previous:
                        del call["before"]
            if mode == "pre":
                now = monotonic()
                # Retire old IDs before deciding whether this call overlaps another. Untimed snapshots
                # from older installs are also stale; their lifetimes cannot be established.
                expired = [key for key, call in calls.items()
                           if call is None or "started" not in call or not 0 <= now - call["started"] < CALL_TTL_SECONDS]
                for key in expired:
                    del calls[key]
                before = previous
                if expired or not calls:
                    before, _, dropped, _ = guard_rules.snapshot(paths, env, previous)
                    window = "before open tool calls expired" if expired else "between tool calls"
                    _note_unattributed(payload, env, previous, before, window, stderr)
                    _observe(state, payload, env, before, dropped, stderr)
                if not calls:
                    state["overlap"] = False
                elif not call_id or call_id not in calls:
                    state["overlap"] = True
                if not call_id or call_id not in calls:
                    # An isolated call's baseline is `observed`; overlapping calls are
                    # never attributed. Do not serialize another copy of the snapshot.
                    calls[call_id] = {"started": now, "agent_id": payload.get("agent_id")}
                    if before is None:
                        calls[call_id]["before"] = None
                save(state)
                return []

            # A repeated Post can retry a failed ledger append, but must not re-diff later changes.
            last = state.get("last_finding")
            if not cleanup and last and call_id == last["id"]:
                return last["findings"]

            matched = call_id in calls
            orphan = False
            if cleanup:
                if boundary:
                    # A main-agent turn can end while a subagent is still running in this session.
                    agent = payload.get("agent_id")
                    finished = {key for key, call in calls.items() if (call or {}).get("agent_id") == agent}
                    window = "before %s closed the tool call window without a matching Post event" % event
                else:
                    finished = {c.get("tool_use_id") for c in payload.get("tool_calls", [])} & calls.keys()
                    window = "before the tool batch finished without a matching Post event"
                if not finished:
                    return []
                for key in finished:
                    del calls[key]
            elif state["overlap"]:
                calls.pop(call_id, None)
                window = "while tool calls overlapped"
            elif matched:
                call = calls.pop(call_id)
                before = call.get("before", previous) if call and ("started" in call or "uses_observed" in call) else call
                window = None if before is not None or not call_id else "without a usable Pre snapshot"
            elif not call_id and not calls:
                before, window = previous, None  # older payloads without a tool ID
            else:
                orphan = True
                window = "without a matching Pre snapshot"

            paths = guard_rules.Paths(payload, env)
            snap, base, dropped, against_before = guard_rules.snapshot(paths, env, previous)
            if window:
                drift = _note_unattributed(payload, env, previous or {}, snap, window, stderr)
                if orphan and calls and drift:
                    # This Post proves no overlap interval. Keep its observed drift unattributed, but
                    # let the one still-open call be checked for changes after this observation.
                    key = next(iter(calls))
                    call = calls[key]
                    if call is not None and "started" in call:
                        call.pop("before", None)
                    else:
                        calls[key] = {"uses_observed": True}
                findings = [] if snap is not None or cleanup else [guard_rules.unavailable_finding("no worktree snapshot")]
            else:
                findings = guard_rules.evaluate_post(payload, env, before, observation=(paths, snap, base, against_before),
                                                     scope_warnings=lambda: _scope_warnings(payload, env, stderr))
            if not cleanup and matched and call_id:
                state["last_finding"] = {"id": call_id, "findings": findings}
            _observe(state, payload, env, snap, dropped, stderr)
            if not calls:
                state["overlap"] = False
            save(state)
            return findings
    except OSError as exc:
        print("conductor guard: could not track tool call snapshots (%s)" % exc, file=stderr)
        return [] if mode == "pre" or cleanup else [guard_rules.unavailable_finding("tool call state is unavailable")]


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
            if payload.get("tool_name") not in guard_rules.POST_TOOLS:
                return 0
            paths = guard_rules.Paths(payload, env)
            findings = guard_rules.evaluate_pre(payload, env, paths=paths)
            if not any(f.get("decision") != "ask" for f in findings):
                _track(payload, mode, env, stderr, paths=paths)
        else:
            findings = _track(payload, mode, env, stderr)
            findings, fresh_keys = _unseen(findings, payload, env, stderr)
    except Exception as exc:  # noqa: BLE001 - a guard must never crash into "allow" by accident
        print("conductor guard (%s) internal error: %s: %s" % (mode, type(exc).__name__, exc), file=stderr)
        if fail_open:
            return 0
        return 2 if mode == "pre" else 1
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
