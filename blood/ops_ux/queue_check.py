"""Operator checks against a new, isolated blood/upgrade/instance.sh fixture only."""
import argparse
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from communication import DOC, MAIN, V9, Fixture, digest, snapshot


def request(port, endpoint, **body):
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        if body:
            connection.request("POST", endpoint, json.dumps(body), {"Content-Type": "application/json"})
        else:
            connection.request("GET", endpoint)
        reply = connection.getresponse()
        assert reply.status == 200, (endpoint, reply.status)
        return json.loads(reply.read(65536))
    finally:
        connection.close()


def isolated_port(root, toolkit, negative):
    assert root.resolve() == root and re.fullmatch(r"/private/tmp/cbnb\.[A-Za-z0-9]{8}", str(root))
    assert (root / "db/postmaster.pid").is_file() and (root / "db/PG_VERSION").read_text().strip() == "16"
    assert "listen_addresses=''" in (root / "db/postgresql.conf").read_text()
    assert sha256((root / "nano-brain").read_bytes()).hexdigest() == (
        "40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae")
    assert (root / "libexec/conductor-memory").read_bytes() == (toolkit / "native-bin/conductor-install").read_bytes()
    port = int((root / "port").read_text())
    assert port > 1024 and int((root / "provider.port").read_text()) != port
    log = (root / "brain.log").read_text()
    assert f'"addr":"127.0.0.1:{port}"' in log and ("serve_only mode enabled" in log) == negative
    assert negative or "embed-queue" in log
    health, info = request(port, "/health"), request(port, "/api/status")
    assert health["ready"] and health["version"] == "v2026.12.1504"
    assert info["pg_status"] == "healthy" and info["active_provider"] == "ollama"
    assert (info["queue_capacity"] == 0) == negative
    print("isolated service", root, "queue capacity", info["queue_capacity"])
    return port


def check(f, port, negative):
    f.project("queue fixture")
    if negative:
        for sub in ("plan", "install"):
            error = f.call(sub, "missing_prerequisite", *f.inputs, env=f.port, code=3)
            assert "queue" in error["error"] and not f.mark.exists()
        return
    plan = f.call("plan", "planned", *f.inputs, env=f.port)
    assert plan["memory"]["server_embedded"] is None
    f.call("install", "installed", *f.inputs, env=f.port)
    f.call("verify", "pass")
    f.status(0, 0, 0)
    f.state.mkdir()
    (f.state / "documents.jsonl").write_text(json.dumps(DOC) + "\n")
    before = snapshot(f.state)
    f.status(1, 0, 0)
    f.verify_memory_failure()
    f.call("plan", "unchanged")
    result = f.call("install", "unchanged")
    assert result["memory"]["server_embedded"] == result["memory"]["local_vectors"] == 1
    memory = f.status(1, 1, 1, recall=True)
    assert f.terminal_status() == f.call("plan", "ready", "--status")
    f.call("verify", "pass")
    workspace = digest(str(f.p))
    path = memory["nearest"]["source"]
    assert path.startswith(f"session://conductor/{workspace}/legacy/")
    doc = request(port, "/api/v1/get", workspace=workspace, path=path)
    assert doc["content"] == memory["nearest"]["summary"]
    hits = request(port, "/api/v1/vsearch", workspace=workspace, scope="workspace",
                   query=doc["content"], tags=["source_" + path.rsplit("/", 1)[1]], max_results=5)
    assert any(h["workspace_hash"] == workspace and h["document_id"] == doc["id"]
               and h["source_path"] == path and h["collection"] == "conductor_summary"
               and h["snippet"] == doc["content"] and h["score"] >= .99 for h in hits["results"])
    print("vsearch confirmed one matching document and local vector, pending 1 -> 0")
    f.call("uninstall", "uninstalled")
    f.call("install", "installed", *f.inputs)
    f.call("verify", "pass")
    f.call("uninstall", "uninstalled")
    assert snapshot(f.state) == before


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("toolkit", type=Path)
    parser.add_argument("instance", type=Path)
    parser.add_argument("--serve-only", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("assertions must be enabled")
    port = isolated_port(args.instance, args.toolkit, args.serve_only)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="ops-queue-") as tmp:
        args.native, args.baseline = None, False
        f = Fixture(Path(tmp), SimpleNamespace(server_port=port, calls=[]), args)
        check(f, port, args.serve_only)
        if not args.serve_only:
            for rev in (V9, MAIN):
                f.migration(rev)
        print("PASS", f.count, "closed-stdin calls, terminal checks", int(not args.serve_only))


if __name__ == "__main__":
    main()
