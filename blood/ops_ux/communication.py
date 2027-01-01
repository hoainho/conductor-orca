"""Exercise the public installer on private macOS fixtures. Run with python3 -IB."""
import argparse
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time
from threading import Thread

ROOT = Path(__file__).resolve().parents[2]
V9 = "39f3e3b432c0abaca352bc638798f39101717fdb"
MAIN = "844e5a0427026e605097df9c1ef7f3b1f6049fee"
PRIVATE = "CANARY_private_873"
QUERY = "How should storage work"
DOC = dict(kind="document", topic="storage", fact="requirements", approved=True)


def digest(text):
    return sha256(text.encode()).hexdigest()


class Brain(BaseHTTPRequestHandler):
    """In-memory protocol double. Embeddings still come from the native binary."""
    def log_message(self, *args):
        pass

    def respond(self, data, code=200):
        payload = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/api/status":
            return self.respond(dict(pg_status="healthy", active_provider="ollama",
                                     queue_capacity=self.server.capacity))
        assert self.path == "/health"
        self.respond(dict(ready=self.server.ready, version="v2026.12.1504"))

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
        assert PRIVATE not in raw and QUERY not in raw
        body = json.loads(raw)
        db = self.server
        db.calls.append(self.path)
        if self.path == "/api/v1/init":
            assert body == {"root_path": db.target}
            return self.respond(dict(workspace_hash=digest(db.target), **body))
        ws = body["workspace"]
        assert ws == digest(db.target)
        if self.path == "/api/v1/vsearch":
            assert body["scope"] == "workspace"
            if body["tags"] == ["conductor_summary"]:
                return self.respond({"results": []})
            matches = [doc for doc in db.docs.values() if doc["workspace"] == ws
                       and body["tags"][0] in doc["tags"]]
            assert len(matches) == 1
            doc = matches[0]
            assert body["query"] == doc["content"]
            hit = dict(workspace_hash=ws, document_id=doc["id"], source_path=doc["source_path"],
                       snippet=doc["content"], collection=doc["collection"], score=1.0)
            self.respond({"results": [] if db.hit is None else [{**hit, **db.hit}]})
            return
        if self.path == "/api/v1/write":
            assert body["collection"] == "conductor_summary"
            assert body["content"].endswith("Document summary. The storage requirements are recorded for review.")
            key = body["source_path"]
            assert key.startswith(f"session://conductor/{ws}/legacy/")
            db.docs[key] = dict(body, workspace_hash=ws, id=digest(key))
            return self.respond(dict(workspace_hash=ws, hash=digest(body["content"])), 201)
        assert self.path == "/api/v1/get"
        item = db.docs.get(body["path"])
        self.respond(item, 200 if item else 404)


def snapshot(folder):
    return {p.relative_to(folder): (p.lstat().st_mode, p.lstat().st_mtime_ns,
            os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
            for p in folder.rglob("*") if ".git" not in p.relative_to(folder).parts}


class Fixture:
    def __init__(self, base, db, args):
        self.base, self.db, self.baseline = base, db, args.baseline
        self.count = 0
        for name in ("home", "tmp", "tools"):
            (base / name).mkdir()
        (base / "tools/python3").symlink_to(sys.executable)
        self.env = dict(HOME=str(base / "home"), TMPDIR=str(base / "tmp"),
                        PATH=f"{base}/tools:/usr/bin:/bin", PYTHONDONTWRITEBYTECODE="1",
                        PYTHONNOUSERSITE="1", PYTHONUTF8="1", GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="file")
        self.profile = f'''(version 1)(allow default)
            (deny file-read* (subpath "/Users"))(deny file-write*)
            (allow file-write* (literal "/dev/null")(subpath "{base}"))
            (deny network*)(allow network-outbound (remote ip "localhost:{db.server_port}"))
            (deny process-exec (subpath "/Applications/Orca.app"))'''
        self.tk = self.clone("Blood toolkit", V9, "--no-checkout")
        self.fx = self.tk / "tests/fixtures"
        self.inputs = ["--policy-dir", self.fx / "policy", "--omp-config", self.fx / "omp.yml"]
        self.port = {"CONDUCTOR_MEMORY_PORT": str(db.server_port)}
        native = args.native or args.toolkit / "native-bin/conductor-install"
        for rel in ("bin/conductor-install", "bin/quota-alert", "bin/report-glue",
                    "bin/policy-check", "config/routing-rules.json",
                    "tests/fixtures/omp.yml", "tests/fixtures/ledger-record.json",
                    "tests/fixtures/worker-report.json", "tests/fixtures/task-spec.yaml"):
            (self.tk / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(args.toolkit / rel, self.tk / rel)
        for rel in ("tests/fixtures/bin", "tests/fixtures/policy", "rules/ttsr"):
            shutil.copytree(args.toolkit / rel, self.tk / rel)
        exe = self.tk / "native-bin/conductor-install"
        exe.parent.mkdir()
        shutil.copy2(native, exe)
        for rel in ("native-bin/quota-alert", "native-bin/report-glue", "conductor_orca/launch",
                    "libexec/conductor-memory"):
            (self.tk / rel).parent.mkdir(exist_ok=True)
            os.link(exe, self.tk / rel)
        identity = sha256(exe.read_bytes()).hexdigest()
        print("native sha256", identity, flush=True)
        if self.baseline:
            assert identity == "88cfe19d67f4a5b43d110dffd6d000447a450dd5f17f423e83876ecd783e7fd5"
            print("Known prior gaps: local/server counts ambiguous, pending retry requires passing verify,"
                  " no historical checkout warning")

    def git(self, *args):
        subprocess.run(["/usr/bin/git", *args], cwd=self.base, env=self.env, check=True,
                       stdin=subprocess.DEVNULL, timeout=30)

    def clone(self, name, rev, *args):
        dest = self.base / name
        self.git("-c", "advice.detachedHead=false", "clone", "-q", "--no-local", "--depth=1",
                 f"--revision={rev}", *args, ROOT, dest)
        return dest

    def project(self, name):
        self.p = self.base / name
        self.git("init", "-q", self.p)
        self.mark = self.p / ".conductor-orca"
        self.state = self.mark / "state"
        self.db.target = str(self.p)

    def run(self, argv, code=0, env=None, usage=False):
        result = subprocess.run(["/usr/bin/sandbox-exec", "-p", self.profile, *argv],
                                cwd=self.base, env={**self.env, **(env or {})}, timeout=35,
                                capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.count += 1
        assert PRIVATE not in result.stdout + result.stderr
        assert QUERY not in result.stdout + result.stderr
        assert result.returncode == code, (argv[1], code, result.returncode, result.stderr[:200],
                                           result.stdout[-650:])
        if usage:
            assert not result.stdout and "usage:" in result.stderr
        else:
            assert not result.stderr, result.stderr[:200]
        return result.stdout

    def call(self, sub, verdict, *args, code=0, env=None, tk=None):
        before = snapshot(self.p)
        start = len(self.db.calls)
        out = self.run([(tk or self.tk) / "bin/conductor-install", sub, "--target", self.p,
                        *args], code, env)
        j = json.loads(out)
        assert out.endswith("\n") and j["command"] == sub and j["schema_version"] == 1
        assert j["verdict"] == verdict, (sub, j["verdict"], verdict)
        if sub in ("plan", "verify"):
            assert snapshot(self.p) == before
            assert set(self.db.calls[start:]) <= {"/api/v1/get", "/api/v1/vsearch"}
        if sub == "verify":
            assert j["routing"]["ready"] is False
        return j

    def status(self, total, indexed, embedded, *, backup=False, trusted=True, recall=False,
               local=None, server=None):
        ok = trusted and total == embedded
        args = ["--recall", QUERY] if recall else ["--status"]
        j = self.call("plan", "ready" if ok else "attention", *args, code=0 if ok else 1)
        m = j["memory"]
        assert j["target"] == str(self.p) and j["backup_present"] is backup
        assert [m[k] for k in ("eligible", "indexed", "embedded", "pending", "new_documents",
                               "new_vectors")] == [total, indexed, embedded, total-embedded, 0, 0]
        assert m["model"].startswith("apple-en-512-r")
        if recall and embedded:
            assert m["nearest"]["trusted"] is False and "storage" in m["nearest"]["summary"]
        else:
            assert m["nearest"] is None
        if ok:
            assert j["next"] == "verify"
        assert "state" in j["data"] and "cannot authorize" in j["data"]
        assert ("--rollback-to" in j["rollback"]) is backup
        progress = j["progress"]
        if total and self.baseline:
            assert f"{indexed} indexed and {embedded} embedded" in progress
        elif total:
            assert f"Indexed documents: {indexed}." in progress
            assert f"Pending: {total-embedded}. Failed: 0." in progress
        else:
            assert "No eligible" in progress
        if not self.baseline:
            local = embedded if local is None else local
            server = embedded if server is None else server
            assert m["server_check"] == "vsearch" and m["failed"] == 0
            assert m["local_vectors"] == local and m["server_embedded"] == server
            assert f"Server embeddings: {server}." in progress
            if total:
                assert f"Local vectors: {local}." in progress
                assert f"Confirmed on both sides: {embedded}." in progress
            if backup:
                assert "historical checkout" in j["rollback"] and "verify passes" in j["rollback"]
            elif total > embedded:
                assert "embedding queue" in j["next"]
        waiting = "incomplete" if self.baseline else "pending"
        reason = "untested" if ok else waiting if total > embedded else "integrity failed"
        assert reason in j["diagnosis"]
        if not ok:
            assert "verify" in j["next"] and "writers" in j["next"]
        return m

    def terminal_status(self):
        # Drain during execution. Darwin can block on a full terminal buffer
        # and discard unread output when the last slave closes.
        master, slave = os.openpty()
        try:
            profile = self.profile + f'(allow file-write* (literal "{os.ttyname(slave)}"))'
            cmd = ["/usr/bin/sandbox-exec", "-p", profile, self.tk / "bin/conductor-install",
                   "plan", "--target", self.p, "--status"]
            with subprocess.Popen(cmd, cwd=self.base, env=self.env, stdin=slave,
                                  stdout=slave, stderr=slave) as result:
                text = bytearray()
                deadline = time.monotonic() + 15
                while True:
                    if time.monotonic() > deadline:
                        result.kill()
                        raise TimeoutError("status did not finish without input")
                    if select.select([master], [], [], 0.1)[0]:
                        text.extend(os.read(master, 4096))
                    elif result.poll() is not None:
                        break
            j = json.loads(text)
            assert result.returncode == 0 and j["verdict"] == "ready" and j["next"] == "verify"
            assert PRIVATE not in text.decode()
            return j
        finally:
            os.close(slave)
            os.close(master)

    def verify_memory_failure(self):
        result = self.call("verify", "fail", code=1)
        failed = [r["name"] for r in result["checks"] if not r["ok"]]
        assert failed == ["nano_brain"]

    def disagreement(self, vector):
        # A local vector alone must never qualify for recall.
        key, item = self.db.docs.popitem()
        self.status(1, 0, 0, recall=True, local=1)
        self.verify_memory_failure()
        recovered = self.call("install", "unchanged")["memory"]
        assert (recovered["new_documents"], recovered["new_vectors"]) == (1, 0)
        self.db.docs[key] = dict(item, content=PRIVATE)
        error = self.call("plan", "refused", "--status", code=2)
        # The revision-aware installer catches a changed document before
        # the older scope/content check. Both must refuse without echoing it.
        assert error["error"] in {
            "NanoBrain document scope or content conflict",
            "unverified document revision; restore original inputs and review",
        }, error["error"]
        self.verify_memory_failure()
        self.db.docs[key] = item
        saved = vector.read_bytes()
        vector.write_text('{"vector":[]}')
        error = self.call("plan", "refused", "--status", code=2)
        assert "checkpoint" in error["error"], error["error"]
        self.verify_memory_failure()
        vector.write_bytes(saved)
        self.db.ready = False
        self.call("plan", "missing_prerequisite", "--status", code=3)
        self.verify_memory_failure()
        self.db.ready = True
        self.status(1, 1, 1)
        if not self.baseline:
            self.db.capacity = 0
            self.call("plan", "missing_prerequisite", "--status", code=3)
            self.db.capacity = 10
            for override in (None, {"source_path": "stale"}, {"snippet": PRIVATE},
                             {"document_id": "stale"}, {"score": 0.5}):
                self.db.hit = override
                self.status(1, 1, 0, recall=True, local=1)
            self.db.hit = {"workspace_hash": "other"}
            self.call("plan", "refused", "--status", code=2)
            self.db.hit = None
            pending = self.call("install", "missing_prerequisite", code=3)["memory"]
            assert pending["pending"] == 1 and pending["failed"] == 0
            assert pending["local_vectors"] == 1 and pending["server_embedded"] == 0
            self.db.hit = {}
            self.status(1, 1, 1, recall=True)
        print("document missing, conflict, damaged checkpoint and service unready passed")

    def fresh(self):
        self.project('project "Ω" with spaces')
        exe = self.tk / "bin/conductor-install"
        assert "usage:" in self.run([exe, "--help"])
        assert "--target" in self.run([exe, "plan", "--help"])
        help_text = self.run([exe, "--help-management"])
        for token in ("--status", "--recall", "--upgrade-from", "--rollback-to",
                          "CONDUCTOR_MEMORY_PORT", "verify"):
            assert token.lower() in help_text.lower()
        if not self.baseline:
            assert "serve-embeddings" in help_text and "serve-only" not in help_text
            assert "separate old and new checkouts" in help_text
        self.run([exe, "status", "--target", self.p], 64, usage=True)
        missing = self.call("plan", "missing_prerequisite", *self.inputs, code=3)
        assert "CONDUCTOR_MEMORY_PORT" in missing["error"]
        memory = self.call("plan", "planned", *self.inputs, env=self.port)["memory"]
        if not self.baseline:
            assert memory["server_check"] == "unverified" and memory["server_embedded"] is None
        self.call("plan", "missing_prerequisite", "--status", code=3)
        assert not self.mark.exists()
        self.call("install", "installed", *self.inputs, env=self.port)
        self.call("verify", "pass")
        self.status(0, 0, 0)
        self.state.mkdir()
        docs = self.state / "documents.jsonl"
        docs.write_text("\n".join(map(json.dumps, [DOC, DOC, dict(DOC, approved=False),
                                                    dict(DOC, text=PRIVATE)])) + "\n")
        (self.state / "private.txt").write_text(PRIVATE)
        before = snapshot(self.state)
        m = self.status(1, 0, 0)
        self.verify_memory_failure()
        assert m["reasons"] == dict(unsafe_or_invalid=2, duplicates=1, private_or_unknown_files=1)
        assert m["excluded"] == 4
        self.db.ready = False
        self.call("plan", "missing_prerequisite", "--status", code=3)
        self.db.ready = True
        self.call("plan", "unchanged")
        new = self.call("install", "unchanged")["memory"]
        assert new["new_documents"] == new["new_vectors"] == 1
        self.status(1, 1, 1, recall=True)
        assert self.terminal_status() == self.call("plan", "ready", "--status")
        vectors = [p for p in (self.mark / ".blood-index").iterdir() if p.name != "service"]
        assert len(vectors) == 1 and len(json.loads(vectors[0].read_bytes())["vector"]) == 512
        self.disagreement(vectors[0])
        # Simulate a document acknowledged before its checkpoint reached disk.
        vectors[0].rename(self.base / "held-checkpoint")
        self.status(1, 1, 0, server=1)
        self.verify_memory_failure()
        resumed = self.call("install", "unchanged")["memory"]
        assert (resumed["new_documents"], resumed["new_vectors"]) == (0, 1)
        self.status(1, 1, 1)
        self.call("plan", "refused", "--rollback-to", self.tk, code=2)
        # Force a real exit 5 on a private reinstall after its pending manifest.
        self.call("uninstall", "uninstalled")
        profile = self.profile
        path = json.dumps(str(self.mark / "bin"), ensure_ascii=False)
        self.profile += f'(deny file-write-create (literal {path}))'
        try:
            interrupted = self.call("install", "interrupted", *self.inputs, code=5)
            print("exit 5 recovery field:", interrupted["recovery"], flush=True)
            if not self.baseline:
                for term in ("uninstall", "preserve state", "exit 4", "verify"):
                    assert term in interrupted["recovery"]
        finally:
            self.profile = profile
        manifest = self.mark / "manifest.json"
        assert json.loads(manifest.read_bytes())["status"] == "pending"
        self.status(1, 1, 1, trusted=False)
        self.call("verify", "fail", code=1)
        refused = self.call("install", "refused", *self.inputs, code=2)
        if not self.baseline:
            assert "uninstall" in refused["error"] and "verify" in refused["error"]
        self.call("uninstall", "uninstalled")
        assert (self.mark / ".blood-index/service").is_file()
        self.call("install", "installed", *self.inputs)
        self.call("verify", "pass")
        edited = self.mark / "bin/pick"
        edited.write_text(PRIVATE)
        self.status(1, 1, 1, trusted=False)
        partial = self.call("uninstall", "partial", code=4)
        assert any(r["path"] == ".conductor-orca/bin/pick" and r["reason"] for r in partial["kept"])
        assert edited.read_text() == PRIVATE
        edited.rename(self.base / "held-wrapper")
        self.call("uninstall", "uninstalled")
        assert snapshot(self.state) == before
        print("fresh, status, recall, recovery, partial uninstall passed", flush=True)

    def migration(self, rev):
        old = self.clone("legacy " + rev[:7], rev)
        self.project("migration " + rev[:7])
        rules = ["--with-omp-rules"] if rev == V9 else []
        original_cli = old / "bin/conductor-install"
        assert "--status" not in self.run([original_cli, "plan", "--help"])
        self.run([original_cli, "plan", "--target", self.p, "--status"], 64, usage=True)
        self.call("plan", "planned", *self.inputs, *rules, tk=old)
        self.call("install", "installed", *self.inputs, *rules, tk=old)
        self.call("verify", "pass", tk=old)
        policy = [self.mark / "bin/policy-check", "--json"]
        original = json.loads(self.run(policy))
        assert original["verdict"] == "pass"
        self.state.mkdir()
        (self.state / "documents.jsonl").write_text(json.dumps(DOC) + "\n")
        before = snapshot(self.state)
        upgrade, rollback = ("--upgrade-from", old), ("--rollback-to", old)
        self.call("plan", "planned", *upgrade, env=self.port)
        self.call("install", "installed", *upgrade, env=self.port)
        self.call("verify", "pass")
        assert original == json.loads(self.run(policy))
        self.status(1, 1, 1, backup=True)
        self.call("plan", "refused", "--status", *upgrade, code=2)
        # Simulate the complementary pair just before the last manifest swap.
        live, other = self.mark / "manifest.json", self.mark / ".blood-v1/manifest.json"
        current = live.read_bytes()
        live.write_bytes(other.read_bytes())
        other.write_bytes(current)
        if not rules:
            self.status(1, 1, 1, backup=True, trusted=False)
        self.call("plan", "planned", *upgrade)
        self.call("install", "installed", *upgrade)
        assert live.read_bytes() == current
        self.call("verify", "pass")
        assert snapshot(self.state) == before
        (self.state / "post-upgrade.txt").write_text(PRIVATE)
        after = snapshot(self.state)
        profile = self.profile
        self.profile += "(deny network*)"
        self.call("plan", "planned", *rollback)
        self.call("install", "rolled_back", *rollback)
        self.call("verify", "pass", tk=old)
        assert original == json.loads(self.run(policy))
        self.profile = profile
        assert snapshot(self.state) == after
        assert (self.mark / ".blood-index/service").is_file()
        self.call("uninstall", "uninstalled", tk=old)
        assert snapshot(self.state) == after
        print("upgrade, interrupted switch, offline rollback passed", rev, flush=True)

    def same_path(self, rev):
        # A replacement in the original directory can leave Python wrappers
        # routing to native commands. Exercise only a disposable fixture.
        name = "same path " + rev[:7]
        old = self.clone(name, rev)
        self.project("replacement " + rev[:7])
        self.call("install", "installed", *self.inputs, tk=old)
        self.call("verify", "pass", tk=old)
        (old / "native-bin").mkdir()
        for tool in ("conductor-install", "policy-check"):
            shutil.copy2(self.tk / "bin" / tool, old / "bin" / tool)
            os.link(self.tk / "native-bin/conductor-install", old / "native-bin" / tool)
        os.link(self.tk / "native-bin/conductor-install", old / "conductor_orca/launch")
        if not self.baseline:
            before = snapshot(self.p)
            for command in ("plan", "install"):
                reply = self.call(command, "refused", "--upgrade-from", old, code=2,
                                  env=self.port, tk=old)
                assert "historical verify" in reply["error"] and "separate" in reply["error"]
            self.call("plan", "refused", "--upgrade-from", old, code=2, env=self.port)
            assert snapshot(self.p) == before
            old.rename(self.base / ("held " + name))
            restored = self.clone(name, rev)
            self.call("verify", "pass", tk=restored)
            self.call("plan", "planned", "--upgrade-from", restored, env=self.port)
            print("Same-path and mixed checkout safely refused. Historical restoration verified.")
            return
        self.call("plan", "planned", "--upgrade-from", old, env=self.port, tk=old)
        self.call("install", "installed", "--upgrade-from", old, env=self.port, tk=old)
        self.call("plan", "planned", "--rollback-to", old, tk=old)
        self.call("install", "rolled_back", "--rollback-to", old, tk=old)
        self.call("verify", "fail", code=1, tk=old)
        current = self.tk
        self.tk = old
        self.status(0, 0, 0, backup=True, trusted=False)
        self.tk = current
        native = old / "native-bin/policy-check"
        profile = self.profile + f'(deny process-exec (literal "{native}"))'
        gate = self.mark / "bin/policy-check"
        probe = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, gate, "--help"],
                               cwd=self.base, env=self.env, timeout=10, capture_output=True,
                               text=True, stdin=subprocess.DEVNULL)
        self.count += 1
        assert probe.returncode and "PermissionError" in probe.stderr and "os.execv" in probe.stderr, (probe.returncode, probe.stderr[-350:])
        old.rename(self.base / ("incomplete " + name))
        restored = self.clone(name, rev)
        self.call("verify", "pass", tk=restored)
        print("Same-path gap reproduced: rolled_back still targeted native policy-check."
              " Historical verify passed after exact checkout restoration.")

    def notices(self):
        usage = self.base / "usage.json"
        usage.write_text(json.dumps({"reports": [dict(provider="anthropic", limits=[
            dict(window=dict(id="7d"), amount=dict(remainingFraction=0.05))])]}))
        answers = []
        source = self.base / "handoff.txt"
        source.write_text("Dừng tại item-321. Chờ chủ dự án duyệt phạm vi.\nKhông tự triển khai.\n")
        for tk in (self.base / ("legacy " + V9[:7]), self.tk):
            layout = json.loads(self.run([tk / "bin/report-glue", "--kind", "worker_to_bot",
                                          "--in", source, "--dry-run", "--json"]))
            assert layout["status"] == "dry_run" and "item-321" in layout["prompt"]
            assert "Không tự triển khai" in layout["prompt"]
            args = [tk / "bin/quota-alert", "--usage-file", usage]
            state = self.base / (tk.name + ".json")
            env = dict(QUOTA_NOW="1796617909", QUOTA_ALERT_STATE=str(state))
            reading = json.loads(self.run([*args, "--print"], env=env))
            assert reading["low"] and not state.exists()
            notice = self.run(args, env=env)
            assert "thay đổi ngưỡng" in notice and "Cửa sổ 5h" in notice
            assert self.run(args, 1, env) == ""
            answers.append((layout, reading, notice))
        assert answers[0] == answers[1]
        print("v9 handoff prompt, JSON, Vietnamese notice and silent repeat matched")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("toolkit", type=Path, help="locally staged toolkit with public launchers")
    parser.add_argument("--native", type=Path, help="substitute an offline build in the fixture only")
    parser.add_argument("--baseline", action="store_true", help="audit the previous integrated release 88cfe19d with its original wording")
    args = parser.parse_args()
    if not __debug__:
        parser.error("assertions must be enabled")
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="ops-ux-") as root, \
            HTTPServer(("127.0.0.1", 0), Brain) as db:
        db.docs, db.calls, db.ready = {}, [], True
        db.hit, db.capacity = {}, 10
        thread = Thread(target=db.serve_forever, daemon=True)
        thread.start()
        try:
            fixture = Fixture(Path(root), db, args)
            fixture.fresh()
            for pin in (V9, MAIN):
                fixture.migration(pin)
                fixture.same_path(pin)
            fixture.notices()
            print(f"PASS {fixture.count} closed-stdin calls + 1 terminal status, baseline={args.baseline}")
        finally:
            db.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
