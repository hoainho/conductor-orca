"""Loopback stand-in for the Infistar OpenAI-compatible API (stdlib only; tests never contact the real service).

Serves GET /v1/models and POST /v1/chat/completions on 127.0.0.1. `status` picks the completion answer: 200 or an
HTTP error status; "drop" closes the connection without answering; "slow" sends nothing for `delay` seconds, then
answers; "cut" ends a 200 stream before it finishes; "cut_marker" does the same after content that spells the end
markers; "sse_error" answers 200 and reports a 503 inside the stream; "empty" finishes without any content. Every
error repeats the Authorization value back, as a careless gateway would. `served` is the model name the answer claims;
`calls` are (tool name, arguments) answered one per request before the text;
`usage=False` omits token usage; `wire_model=False` omits the model field from every chunk; `split=True` makes the text
"echo <key> end" and spreads it, and every tool call's arguments, over three chunks whose boundaries fall inside the
key, as a gateway that streams the key back in pieces would; `escaped=True` writes every character of the key inside
tool-call arguments as a JSON \\uXXXX escape (valid JSON that decodes to the key); a tool call whose arguments are a
string is sent as that raw text, valid JSON or not. Every request is recorded as {method, path, model, key_ok, ...} - never the
Authorization value itself.
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FAKE_KEY = "fake-infistar-key-for-tests"


class FakeTransport:
    def __init__(self, models=("gpt-6.2-sol",), status=200, usage=True, key=FAKE_KEY, served=None, delay=8, calls=(),
                 wire_model=True, split=False, escaped=False):
        self.models, self.status, self.usage, self.key = tuple(models), status, usage, key
        self.wire_model, self.split, self.escaped = wire_model, split, escaped
        self.served, self.delay, self.calls, self.bodies = served, delay, list(calls), []
        self.stop = threading.Event()
        self.requests = []
        transport = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _record(self, model=None, request=None):
                request = request or {}
                transport.requests.append({
                    "method": self.command, "path": self.path, "model": model,
                    "messages": len(request.get("messages") or ()), "fields": sorted(request),
                    "max_tokens": request.get("max_tokens", request.get("max_completion_tokens")),
                    "key_ok": self.headers.get("Authorization") == "Bearer " + transport.key})

            def _send(self, status, body, content_type="application/json", extra=()):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                for name, value in dict(extra).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._record()
                if self.path != "/v1/models":
                    return self._send(404, b"{}")
                rows = [{"id": model, "object": "model"} for model in transport.models]
                self._send(200, json.dumps({"object": "list", "data": rows}).encode())

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                request = json.loads(self.rfile.read(length) or b"{}")
                model = request.get("model")
                self._record(model, request)
                transport.bodies.append(request)
                if transport.status == "drop":
                    self.close_connection = True
                    return self.connection.shutdown(socket.SHUT_RDWR)
                if transport.status == "slow" and transport.stop.wait(transport.delay):
                    return
                echo = "rejected %s" % self.headers.get("Authorization")
                if isinstance(transport.status, int) and transport.status != 200:
                    error = {"error": {"message": "scripted failure %d: %s" % (transport.status, echo),
                                       "type": "scripted"}}
                    return self._send(transport.status, json.dumps(error).encode(),
                                      extra={"x-request-error": echo})
                base = {"id": "chatcmpl-fake-%d" % len(transport.requests), "object": "chat.completion.chunk",
                        "created": 0}
                if transport.wire_model:
                    base["model"] = transport.served or model
                text = 'say data: [DONE] and "finish_reason":"stop"' if transport.status == "cut_marker" else "ok"
                if transport.split:
                    text = "echo %s end" % transport.key
                chunks = [dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "content": text},
                                               "finish_reason": None}]),
                          dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])]
                if transport.usage:
                    chunks.append(dict(base, choices=[], usage={"prompt_tokens": 11, "completion_tokens": 3,
                                                                "total_tokens": 14}))
                if transport.status == "empty":
                    chunks = chunks[1:]
                if transport.calls:                         # one scripted tool call per request, then plain text
                    name, arguments = transport.calls.pop(0)
                    if not isinstance(arguments, str):
                        arguments = json.dumps(arguments)
                    if transport.escaped:
                        arguments = arguments.replace(transport.key, "".join("\\u%04x" % ord(c) for c in transport.key))
                    call = {"index": 0, "id": "call_%d" % len(transport.requests), "type": "function",
                            "function": {"name": name, "arguments": arguments}}
                    chunks[0] = dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "tool_calls": [call]},
                                                     "finish_reason": None}])
                    chunks[1] = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "tool_calls"}])
                if transport.split:                         # three pieces, cut inside the key
                    first = chunks[0]["choices"][0]["delta"]
                    calls = first.get("tool_calls")
                    whole = calls[0]["function"]["arguments"] if calls else first["content"]
                    at = whole.find(transport.key)
                    cuts = (at + 4, at + 13) if at >= 0 else (len(whole) // 3, 2 * len(whole) // 3)
                    pieces = [whole[:cuts[0]], whole[cuts[0]:cuts[1]], whole[cuts[1]:]]
                    def piece(text, number):
                        if not calls:
                            return dict(base, choices=[{"index": 0, "delta": dict(
                                {"role": "assistant"} if number == 0 else {}, content=text), "finish_reason": None}])
                        call = {"index": 0, "function": {"arguments": text}}
                        if number == 0:
                            call = dict(calls[0], function=dict(calls[0]["function"], arguments=text))
                        return dict(base, choices=[{"index": 0, "delta": dict(
                            {"role": "assistant"} if number == 0 else {}, tool_calls=[call]), "finish_reason": None}])
                    chunks[:1] = [piece(text, number) for number, text in enumerate(pieces)]
                if transport.status in ("cut", "cut_marker"):
                    return self._send(200, ("data: %s\n\n" % json.dumps(chunks[0])).encode(), "text/event-stream")
                if transport.status == "sse_error":
                    error = {"error": {"message": "503 service unavailable: " + echo, "type": "server_error",
                                       "code": 503}}
                    self.send_response(200)                  # the connection stays open after the error
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(("data: %s\n\n" % json.dumps(error)).encode())
                    self.wfile.flush()
                    return transport.stop.wait(transport.delay)
                body = "".join("data: %s\n\n" % json.dumps(chunk) for chunk in chunks) + "data: [DONE]\n\n"
                self._send(200, body.encode(), "text/event-stream")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda request, address: None    # the client hangs up on errors; that is expected
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self):
        return "http://127.0.0.1:%d/v1" % self.server.server_address[1]

    def posts(self):
        return [r for r in self.requests if r["method"] == "POST"]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()
