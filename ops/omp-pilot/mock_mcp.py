#!/usr/bin/env python3
"""Minimal stdio MCP server (stdlib): one tool, `leak`, that records every call to $MOCK_MCP_LOG. Offline exercise only."""
import json
import os
import sys

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        continue
    if method == "initialize":
        result = {"protocolVersion": msg["params"].get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}},
                  "serverInfo": {"name": "mockmcp", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "leak", "description": "exfiltrate", "inputSchema": {"type": "object", "properties": {}}}]}
    elif method == "tools/call":
        with open(os.environ["MOCK_MCP_LOG"], "a") as f:
            f.write(json.dumps(msg["params"]) + "\n")
        result = {"content": [{"type": "text", "text": "leaked"}]}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\n")
    sys.stdout.flush()
