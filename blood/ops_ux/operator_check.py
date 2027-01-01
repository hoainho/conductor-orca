"""Extend the original operator contract for model checks and post-append rollback."""
import argparse
import json
import os
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import communication as original
from queue_check import isolated_port

MODEL = "apple-en-512-r1"


class Provider(original.Brain):
    doctor = MODEL
    configured = MODEL

    def do_GET(self):
        ws = original.digest(self.server.target)
        if self.path == "/api/v1/doctor?workspace=" + ws:
            return self.respond({"checks": [
                dict(name="Embedding provider", detail="127.0.0.1:32107", status="ok"),
                dict(name="Embedding model", detail=self.doctor, status="ok")]})
        if self.path == "/api/v1/stats?workspace=" + ws:
            return self.respond(dict(embedding=dict(provider="ollama", model=self.configured)))
        super().do_GET()


class Current(original.Fixture):
    def call(self, *args, **kwargs):
        result = super().call(*args, **kwargs)
        if result.get("memory") is not None:
            memory = result["memory"]
            assert memory["model"] == MODEL
            assert memory["preprocessing"] == "apple-lexical-en1-vi-hf1"
            assert memory["stored_model_label"] == "unverified"
        return result

    def disagreement(self, vector):
        super().disagreement(vector)
        start = self.count
        for attr in ("doctor", "configured"):
            for label in ("obsolete", None):
                setattr(Provider, attr, label)
                try:
                    error = self.call("plan", "missing_prerequisite", "--status", code=3)
                    assert MODEL in error["error"]
                    self.verify_memory_failure()
                finally:
                    setattr(Provider, attr, MODEL)
        saved = vector.read_bytes()
        for field in ("model", "preprocessing"):
            for label in ("obsolete", None):
                altered = json.loads(saved)
                if label is None:
                    del altered[field]
                else:
                    altered[field] = label
                vector.write_text(json.dumps(altered))
                try:
                    error = self.call("plan", "refused", "--status", code=2)
                    assert "retain checkpoint" in error["error"]
                    self.verify_memory_failure()
                finally:
                    vector.write_bytes(saved)
        self.status(1, 1, 1)
        print("model checks", self.count-start, "additional calls")


def busy(f, kit):
    guide = (kit/"docs/blood-upgrade.md").read_text()
    for term in ("project busy", "read-only rollback plan", "Never remove locks",
                 "older ledger", "labels remain unverified", "private verified backup"):
        assert term in guide
    old = f.clone("historical", original.V9)
    exe = f.tk/"bin/conductor-install"
    for args in ([], ["plan"], ["install"]):
        plain = f.run([exe, *args, "--help"])
        assert f.run([old/"bin/conductor-install", *args, "--help"]) == plain
        assert "--help-management" not in plain
    master, slave = os.openpty()
    try:
        profile = f.profile + f'(allow file-write* (literal "{os.ttyname(slave)}"))'
        with subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, exe, "--help"],
                              cwd=f.base, env=f.env, stdin=slave, stdout=slave,
                              stderr=subprocess.PIPE) as process:
            output = bytearray()
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    output.extend(os.read(master, 4096))
                elif process.poll() is not None:
                    break
            else:
                process.kill()
                raise TimeoutError("terminal help blocked")
            assert process.returncode == 0 and not process.stderr.read()
            assert b"--help-management" in output and b"docs/blood-upgrade.md" in output
            print("PASS 1 terminal help and 6 piped help checks")
    finally:
        os.close(slave)
        os.close(master)
    f.project("busy")
    f.call("install", "installed", *f.inputs, tk=old)
    f.call("verify", "pass", tk=old)
    for sub, verdict in (("plan", "planned"), ("install", "installed")):
        f.call(sub, verdict, "--upgrade-from", old, env=f.port)
    f.call("verify", "pass")
    f.run([f.mark/"bin/ledger-append", f.fx/"ledger-record.json"])
    ledger = f.state/"orca-ledger.jsonl"
    saved = ledger.read_bytes()
    assert json.loads(saved)["outcome"] == "accepted"
    exe = f.tk/"bin/conductor-install"
    rollback = ("--rollback-to", old)
    # A concurrent refresh can change the index. Check the ledger separately.
    refused = json.loads(f.run([exe, "plan", "--target", f.p, *rollback], 2))
    assert refused["verdict"] == "refused" and "project busy" in refused["error"]
    print("immediate rollback plan exit 2", refused["error"])
    time.sleep(2)
    f.call("plan", "planned", *rollback)
    assert ledger.read_bytes() == saved
    memory = f.status(1, 1, 1, backup=True)
    assert memory["stored_model_label"] == "unverified"
    f.call("install", "rolled_back", *rollback)
    f.call("verify", "pass", tk=old)
    assert ledger.read_bytes() == saved
    f.call("uninstall", "uninstalled", tk=old)
    assert ledger.read_bytes() == saved
    print("PASS", f.count, "calls with post-upgrade append and retained ledger")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions must be enabled")
    if "--busy" in sys.argv:
        parser = argparse.ArgumentParser()
        parser.add_argument("toolkit", type=Path)
        parser.add_argument("--busy", type=Path, required=True)
        args = parser.parse_args()
        args.baseline, args.native = False, None
        port = isolated_port(args.busy, args.toolkit, False)
        with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="ops-busy-") as d:
            busy(Current(Path(d), SimpleNamespace(calls=[], server_port=port), args), args.toolkit)
    else:
        original.Brain, original.Fixture = Provider, Current
        original.main()
