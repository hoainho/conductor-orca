"""Loopback stand-in for the Infistar OpenAI-compatible API (stdlib only; tests never contact the real service).

Serves GET /v1/models and POST /v1/chat/completions on 127.0.0.1. `status` picks the completion answer (200, 402, 429,
500, ...; "drop" closes the connection without answering, "cut" ends a 200 stream before it finishes); `usage=False`
omits token usage from a successful stream. Every request is recorded as {method, path, model, key_ok, ...} - never the
Authorization value itself.
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FAKE_KEY = "fake-infistar-key-for-tests"


class FakeTransport:
    def __init__(self, models=("gpt-6.2-sol",), status=200, usage=True, key=FAKE_KEY):
        self.models, self.status, self.usage, self.key = tuple(models), status, usage, key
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

            def _send(self, status, body, content_type="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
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
                if transport.status == "drop":
                    self.close_connection = True
                    return self.connection.shutdown(socket.SHUT_RDWR)
                if transport.status not in (200, "cut"):
                    error = {"error": {"message": "scripted failure %d" % transport.status, "type": "scripted"}}
                    return self._send(transport.status, json.dumps(error).encode())
                base = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": 0, "model": model}
                chunks = [dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "content": "ok"},
                                               "finish_reason": None}]),
                          dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])]
                if transport.usage:
                    chunks.append(dict(base, choices=[], usage={"prompt_tokens": 11, "completion_tokens": 3,
                                                                "total_tokens": 14}))
                if transport.status == "cut":
                    return self._send(200, ("data: %s\n\n" % json.dumps(chunks[0])).encode(), "text/event-stream")
                body = "".join("data: %s\n\n" % json.dumps(chunk) for chunk in chunks) + "data: [DONE]\n\n"
                self._send(200, body.encode(), "text/event-stream")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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
        self.server.shutdown()
        self.server.server_close()
