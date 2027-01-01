#!/usr/bin/env python3
"""Record the synthetic invocation. Never delegate to a real tool."""
import json
import os
from pathlib import Path
import sys

tool, *args = [Path(sys.argv[0]).name, *sys.argv[1:]]
call = {"tool": tool, "args": args}
if tool == "git" and args == ["-C", str(Path.cwd() / "policy"), "rev-parse", "HEAD"]:
    args[1] = "<home>/policy"
if tool == "orca" and args[:2] == ["orchestration", "send"]:
    index = args.index("--body-file") + 1
    body = Path(args[index]).resolve()
    if body.parent != Path.cwd():
        raise RuntimeError("body outside fixture")
    call["body"] = body.read_text()
    args[index] = "<body-file>"
    call["in_flight"] = json.loads(Path("alert.json").read_text())["in_flight"]
with open("calls.jsonl", "a") as stream:
    print(json.dumps(call), file=stream)
if tool == "omp" and args == ["usage", "--json"]:
    print(Path("usage.json").read_text())
elif tool == "git" and args == ["-C", "<home>/policy", "rev-parse", "HEAD"]:
    print("a" * 40)
elif tool == "conductor.py" and args == ["status", "--json"]:
    print('{"blocked":[],"running":[]}')
elif tool == "orca" and args[:2] == ["orchestration", "worker-list"]:
    print(json.dumps({"result": {"workers": [{"status": "running"}] * int(os.environ["WORKERS"])}}))
elif "in_flight" in call:
    outcome = os.environ["DELIVERY"]
    print({"ok": '{"ok":true}', "reject": '{"ok":false}', "unknown": "unreadable"}[outcome])
    sys.exit(0 if outcome == "ok" else 1)
else:
    sys.exit("unexpected fixture call")
