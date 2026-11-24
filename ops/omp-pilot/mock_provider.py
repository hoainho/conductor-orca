#!/usr/bin/env python3
"""Offline OpenAI-compatible chat server that plays a scripted parent and scripted children (stdlib only).

Script JSON: {"parent": {"task": <task tool arguments>, "final_finish": "stop"|"length", "http_error": <status>},
              "children": {"<child id>": [{"name": tool, "args": {...}}, ...]}}
`final_finish` is the finish_reason of the parent's own final text answer; `http_error` makes the parent's own request fail.
A child is recognised by the marker `[[<id>]]` inside its assignment. After its scripted calls it answers with text.
Every request is appended to the log as JSON before it is answered: seq, model, advertised tool names, the tool call it was
answered with and the usage it will report. After the answer is written (or the client went away) the outcome is appended
to the sidecar `<log>.delivery` as {"seq", "delivered"}: this is the independent whole-tree request evidence the runner reads.
"""
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_MARKER = re.compile(r"\[\[([A-Za-z0-9_.-]+)\]\]")


def make_handler(script, log_path):
    lock = threading.Lock()
    counter = [0]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body, content_type="application/json"):
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send(200, json.dumps({"data": []}).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
            messages = body.get("messages") or []
            tools = [t["function"]["name"] for t in body.get("tools") or []]
            text = json.dumps(messages)
            marker = _MARKER.findall(text)
            child = marker[-1] if marker and "task" not in tools else None
            answered = sum(1 for m in messages if m.get("role") == "tool")
            call = None
            if child and child in script.get("children", {}):
                steps = script["children"][child]
                call = steps[answered] if answered < len(steps) else None
            elif "task" in tools and answered == 0:
                call = {"name": "task", "args": script["parent"]["task"]}
            usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
            with lock, open(log_path, "a") as f:
                counter[0] += 1
                seq = counter[0]
                first = messages[0].get("content") if messages else ""
                first = first if isinstance(first, str) else json.dumps(first)
                f.write(json.dumps({"seq": seq, "model": body.get("model"), "tools": tools, "child": child,
                                    "call": call and call["name"], "purpose": first[:120],
                                    "prompt_tokens": usage["prompt_tokens"],
                                    "completion_tokens": usage["completion_tokens"]}) + "\n")

            def chunk(delta, finish=None):
                return "data: %s\n\n" % json.dumps({"id": "m", "object": "chat.completion.chunk", "created": 1,
                                                    "model": body.get("model"),
                                                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

            out = []
            parent_turn = child is None and bool(tools)
            if parent_turn and script.get("parent", {}).get("http_error"):
                body_text = json.dumps({"error": {"message": "scripted failure", "type": "invalid_request_error"}}).encode()
                self._send(int(script["parent"]["http_error"]), body_text)
                with lock, open(log_path + ".delivery", "a") as f:
                    f.write(json.dumps({"seq": seq, "delivered": False}) + "\n")      # no completion was served
                return
            if call:
                out.append(chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_%d" % answered, "type": "function",
                                                                       "function": {"name": call["name"], "arguments": json.dumps(call["args"])}}]}))
                out.append(chunk({}, "tool_calls"))
            else:
                out.append(chunk({"role": "assistant", "content": "report from %s" % (child or "parent")}))
                out.append(chunk({}, script.get("parent", {}).get("final_finish", "stop") if parent_turn else "stop"))
            out.append("data: %s\n\n" % json.dumps({"id": "m", "object": "chat.completion.chunk", "created": 1,
                                                    "model": body.get("model"), "choices": [], "usage": usage}))
            out.append("data: [DONE]\n\n")
            delivered = True
            try:
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for part in out:
                    self.wfile.write(part.encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                delivered = False         # the client aborted an auxiliary request; that is not a server fault
            with lock, open(log_path + ".delivery", "a") as f:
                f.write(json.dumps({"seq": seq, "delivered": delivered}) + "\n")

    return Handler


def serve(port, script, log_path):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(script, log_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


if __name__ == "__main__":
    with open(sys.argv[2]) as handle:
        script = json.load(handle)
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), make_handler(script, sys.argv[3])).serve_forever()
