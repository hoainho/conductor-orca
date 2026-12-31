#!/usr/bin/env python3
"""Owner-approved smoke helper: record a redacted copy of the hook payloads a real Claude Code session sends.

Wire it as a command hook for PreToolUse / PostToolUse / PostToolUseFailure in a SCRATCH worktree's .claude/settings.local.json,
run a short real session by hand, then turn the files under ~/.conductor/captures/ into fixtures. It never blocks (exit 0, no
output), writes only under <HOME>/.conductor/captures (same confinement as the flag ledger), replaces the home directory by `~`,
redacts token-like strings and truncates long strings. Not installed by install-claude-hooks.
"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import flag_writer  # noqa: E402

LIMIT = 400


def clean(value, home):
    if isinstance(value, str):
        text = flag_writer.redact(value.replace(home, "~") if home else value)
        return text if len(text) <= LIMIT else text[:LIMIT] + "...[%d chars cut]" % (len(text) - LIMIT)
    if isinstance(value, list):
        return [clean(v, home) for v in value[:50]]
    if isinstance(value, dict):
        return {k: clean(v, home) for k, v in value.items()}
    return value


def main():
    try:
        payload = json.loads(sys.stdin.read())
        home = os.path.abspath(os.environ.get("HOME") or os.path.expanduser("~"))
        body = clean(payload, home)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        name = "%s-%s-%s.json" % (stamp, payload.get("hook_event_name", "event"), payload.get("tool_name", "tool"))
        flag_writer.write_capture(name, (json.dumps(body, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - a capture helper must never break the session
        print("capture_hook: %s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
