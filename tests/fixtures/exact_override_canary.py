"""Opt-in macOS probe of the exact launch's pinned OMP Codex transport."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from conductor_orca import dispatch

MODEL = "gpt-6.3-astra"
SELECTOR = f"openai-codex/{MODEL}"


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.discovery.append(self.path)
        self.send_error(404)

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.completions.append([self.path, data.get("model"), (data.get("reasoning") or {}).get("effort")])
        status = self.server.status
        if status == 200:
            item = {"id": "message-id", "type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "canary-ok", "annotations": []}]}
            answer = {"id": "response-id", "object": "response", "model": MODEL, "status": "completed",
                      "output": [item], "usage": {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15}}
            events = [("response.output_item.added", {"output_index": 0, "item": {**item, "content": []}}),
                      ("response.output_text.delta", {"item_id": item["id"], "output_index": 0,
                                                      "content_index": 0, "delta": "canary-ok"}),
                      ("response.output_item.done", {"output_index": 0, "item": item}),
                      ("response.completed", {"response": answer})]
            payload = "".join("data: " + json.dumps({"type": name, **body}) + "\n\n" for name, body in events).encode()
        else:
            code = "rate_limit_exceeded" if status == 429 else "server_error"
            payload = json.dumps({"error": {"message": f"fixture-{status}", "type": code, "code": code}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream" if status == 200 else "application/json")
        self.send_header("Content-Length", str(len(payload)))
        if status == 429:
            self.send_header("Retry-After", "0")
        self.end_headers()
        self.wfile.write(payload)


def fake_codex_token():
    def segment(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    return ".".join((segment({"alg": "none"}), segment({"https://api.openai.com/auth": {
        "chatgpt_account_id": "fake-account"}, "exp": 2147483647}), "fictional"))


def run(server, status, omp, root):
    home, repo = root / "home", root / "repo"
    env = dispatch._exact_env(home)
    agent = Path(env["PI_CODING_AGENT_DIR"])
    for path in (repo, agent):
        path.mkdir(parents=True)
    env.update(XDG_CONFIG_HOME=str(home / "config"), XDG_DATA_HOME=str(home / "data"),
               XDG_CACHE_HOME=str(home / "cache"), TMPDIR=str(home), PATH="/usr/bin:/bin", LANG="en_US.UTF-8",
               GIT_ALLOW_PROTOCOL="none", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    port = server.server_port
    profile = f'(version 1)(allow default)(deny network*)(allow network-outbound (remote ip "localhost:{port}"))'
    for folder in (".omp", ".codex", ".conductor", "Library/Keychains"):
        target = json.dumps(str(Path.home().resolve() / folder))
        profile += f'(deny file-read* file-write* (subpath {target}))'
    sandbox = ["/usr/bin/sandbox-exec", "-p", profile]

    def invoke(argv, **kwargs):
        return subprocess.run([*sandbox, *argv], cwd=repo, env=env, capture_output=True, text=True, timeout=40, **kwargs)

    with socket.socket() as forbidden:
        forbidden.bind(("127.0.0.1", 0))
        forbidden.listen()
        denied = invoke([sys.executable, "-I", "-B", "-c",
                         "import socket, sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 1)",
                         str(forbidden.getsockname()[1])])
        if not denied.returncode or "PermissionError:" not in denied.stderr:
            raise RuntimeError(f"egress isolation not established: {denied.stderr}")
    invoke(["/usr/bin/git", "init", "--quiet"], check=True)
    config, overlay = agent / "config.yml", root / "overlay.yml"
    original = json.dumps({"retry": {"enabled": True, "modelFallback": True, "usageAwareFallback": True,
                                      "rateLimitWalksChain": True, "fallbackChains": {SELECTOR: ["openai/fixture-decoy"]}},
                           "modelRoles": {"default": "openai/fixture-decoy"}}).encode()
    global_config = home / ".omp/agent/config.yml"
    global_config.parent.mkdir(parents=True)
    global_config.write_bytes(original)
    config.write_bytes(original)
    (agent / "models.yml").write_text(json.dumps({"providers": {
        "openai-codex": {"api": "openai-codex-responses", "apiKey": fake_codex_token(),
                         "baseUrl": f"http://127.0.0.1:{port}/codex"},
        "openai": {"api": "openai-responses", "apiKey": "fake-decoy-credential",
                   "baseUrl": f"http://127.0.0.1:{port}/decoy", "models": [
                       {"id": "fixture-decoy", "contextWindow": 100000, "maxTokens": 4096}]}}}))
    overlay.write_bytes(dispatch._EXACT_OVERLAY)
    server.status, server.completions, server.discovery = status, [], []
    if status == 200:
        version = invoke([omp, "--version"], check=True).stdout.strip()
        if version != f"omp/{dispatch._EXACT_OMP_VERSION}":
            raise RuntimeError(f"unproven OMP version: {version}")
        result = invoke([omp, "config", "list", "--json", "--config", str(overlay)], check=True)
        if differing := dispatch._exact_setting_mismatch(json.loads(result.stdout)):
            raise RuntimeError(f"overlay not effective: {differing}")
        print(json.dumps({"omp": version, "contract": dispatch._exact_contract(overlay.read_bytes()),
                          "effective_retry": dispatch._EXACT_RETRY}), flush=True)
    result = invoke([*dispatch._exact_argv(omp, overlay, repo), "--print", "fixture only"])
    unchanged = config.read_bytes() == original and global_config.read_bytes() == original
    contacted_other = any(not path.startswith("/codex/") for path in (
        *server.discovery, *(post[0] for post in server.completions)))
    print(json.dumps({"status": status, "exit": result.returncode, "completions": server.completions,
                      "discovery": server.discovery, "configs_unchanged": unchanged,
                      "other_provider_contacted": contacted_other}), flush=True)
    expected_exit = 0 if status == 200 else 1
    max_posts = 1 if status == 200 else 6
    return (unchanged and not contacted_other and result.returncode == expected_exit
            and (status != 200 or "canary-ok" in result.stdout)
            and 1 <= len(server.completions) <= max_posts
            and all(post == ["/codex/responses", MODEL, "xhigh"] for post in server.completions))


if __name__ == "__main__":
    if sys.platform != "darwin" or len(sys.argv) != 2 or not (omp := shutil.which(sys.argv[1])):
        sys.exit("usage (macOS only): python3 -I -B tests/fixtures/exact_override_canary.py /path/to/omp")
    os.environ["OMP"] = omp
    omp = str(dispatch._exact_runtime())
    with tempfile.TemporaryDirectory(prefix="exact-override-") as temp, ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            results = [run(server, status, str(Path(omp).resolve()), Path(temp) / str(status)) for status in (200, 429, 500, 503)]
        finally:
            server.shutdown()
    sys.exit(0 if all(results) else 1)
