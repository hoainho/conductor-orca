#!/usr/bin/env python3
"""Black-box migration tests. No live checkout or server is a test target."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_service import api, environment, sandbox, service

PINS = dict(main="844e5a0427026e605097df9c1ef7f3b1f6049fee",
            v9="39f3e3b432c0abaca352bc638798f39101717fdb")
MARK = ".conductor-orca"
UP = "--upgrade-from"
DOWN = "--rollback-to"
TOOLS = set("policy-check pick alias-guard report-check context-pack jev-ask ledger-append".split())


def check(test, message):
    if not test:
        raise AssertionError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def mode(p):
    return stat.S_IMODE(p.lstat().st_mode)


def tree(root, *, identity=False, omit=()):
    """Do not follow links. Compare all names, contents, modes and ownership."""
    result = {}
    for p in root.rglob("*"):
        rel = str(p.relative_to(root))
        if any(rel == name or rel.startswith(name + "/") for name in omit):
            continue
        st = p.lstat()
        data = os.readlink(p) if p.is_symlink() else sha(p.read_bytes()) if p.is_file() else None
        info = (st.st_mode, st.st_uid, st.st_gid, data)
        if identity:
            info += (st.st_ino, st.st_mtime_ns)
        result[rel] = info
    return result


def same(a, b, label):
    changed = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    check(not changed, f"{label} changed {changed[:8]}")


def git(base, *args):
    return subprocess.run(["/usr/bin/git", "--no-optional-locks", *args], cwd=base,
                          env=environment(base), capture_output=True, text=True,
                          timeout=40, check=True).stdout.strip()


def checkout(base, source, name, commit):
    path = base / name
    git(base, "clone", "--quiet", "--no-local", "--no-checkout", source, path)
    git(base, "-C", path, "checkout", "--quiet", "--detach", commit)
    check(git(base, "-C", path, "rev-parse", "HEAD") == commit, "checkout mismatch")
    check(not git(base, "-C", path, "status", "--porcelain"), "dirty historical tree")
    return path


def stage(base, src):
    check(git(base, "-C", src, "rev-parse", "--show-toplevel") == str(src), "expected toolkit clone")
    head = git(base, "-C", src, "rev-parse", "HEAD")
    kit = checkout(base, src, "new kit", head)
    # Overlay the shipped working tree, including the untracked multicall binary.
    # Reconstruct hard links only between private copies.
    paths = git(base, "-C", src, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    links, fingerprint = {}, {}
    for name in sorted(paths.rstrip("\0").split("\0")):
        p, dest = src / name, kit / name
        check(not p.is_symlink() and p.is_file(), "unexpected stage entry " + name)
        st = p.stat()
        key = st.st_dev, st.st_ino
        dest.parent.mkdir(exist_ok=True, parents=True)
        if dest.exists():
            dest.unlink()
        if key in links:
            os.link(links[key], dest)
        else:
            shutil.copy2(p, dest)
            links[key] = dest
        fingerprint[name] = (mode(p), sha(p.read_bytes()))
        check(fingerprint[name] == (mode(dest), sha(dest.read_bytes())), "stage copy mismatch")
    return kit, dict(base_commit=head, files=len(fingerprint),
                     content_modes_sha256=sha(json.dumps(fingerprint, sort_keys=True).encode()),
                     installer_sha256=fingerprint["native-bin/conductor-install"][1])


class Case:
    def __init__(self, base, kit, old, name, server, observations):
        self.kit, self.old, self.observations = kit, old, observations
        self.root = base / name
        self.root.mkdir()
        for n in ("home", "tmp"):
            (self.root / n).mkdir()
        self.target = self.root / "project with spaces"
        git(self.root, "init", "-q", self.target)
        self.mark = self.target / MARK
        self.bin = self.mark / "bin"
        self.state = self.mark / "state"
        self.ledger = self.state / "orca-ledger.jsonl"
        self.index = self.mark / ".blood-index"
        self.backup = self.mark / ".blood-v1"
        self.ws = sha(str(self.target).encode())
        self.port, self.proc = server
        self.env = environment(self.root)
        self.env["GIT_ALLOW_PROTOCOL"] = "none"
        self.record = json.loads((old / "tests/fixtures/ledger-record.json").read_bytes())
        self.rev = git(base, "-C", old, "rev-parse", "HEAD")

    def command(self, command, native, port=False, extra=None, allow_python=False):
        access = ""
        env = dict(self.env, **(extra or {}))
        if native and not allow_python:
            env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        if self.port:
            check(self.proc.poll() is None, "private service exited")
            if native:
                access = f'(allow network-outbound (remote ip "localhost:{self.port}"))'
            if port:
                env["CONDUCTOR_MEMORY_PORT"] = str(self.port)
        return dict(args=sandbox(self.root, access, native and not allow_python) + command, env=env, cwd=self.target)

    def call(self, command, native, *, port=False, code=0, payload=None, extra=None, allow_python=False):
        result = subprocess.run(**self.command(command, native, port, extra, allow_python), input=payload or b"",
                                capture_output=True, timeout=45)
        check(result.returncode == code, f"{Path(command[0]).name} {command[1:3]} "
              f"expected {code}, got {result.returncode}: {(result.stderr or result.stdout)[-550:]!r}")
        return json.loads(result.stdout)

    def installer(self, verb, *flags, legacy=False, **kwargs):
        cmd = [(self.old if legacy else self.kit) / "bin/conductor-install",
               verb, "--target", self.target, *flags]
        before = tree(self.target, identity=True) if verb in ("plan", "verify") else None
        reply = self.call(cmd, not legacy, **kwargs)
        if before is not None:
            same(before, tree(self.target, identity=True), verb)
        return reply

    def append(self, row, native):
        prior = self.ledger.read_bytes() if self.ledger.exists() else b""
        value = self.call([self.bin / "ledger-append"], native, payload=json.dumps(row).encode())
        after = self.ledger.read_bytes()
        check(after.startswith(prior) and json.loads(after[len(prior):]) == value, "append changed history")
        check(all(value[k] == v for k, v in row.items()) and value["policy_commit"] == self.rev
              and value["playbook_version"] == "v1" and value["model_roles_hash"]
              and "memory_summary" not in value, "unexpected stamped record")
        return value

    def setup(self, rules=False):
        # Leave the toolkit's tracked policy fixture untouched. Use original recorded inputs.
        fx = self.old / "tests/fixtures"
        flags = ["--policy-dir", fx / "policy", "--omp-config", fx / "omp.yml"]
        if rules:
            flags.append("--with-omp-rules")
            shared = self.target / ".omp/rules"
            shared.mkdir(parents=True)
            (shared / "user.md").write_text("fixture rule\n")
        (self.target / "notes").write_text("unrelated project file\n")
        (self.root / "home/.conductor").mkdir()
        (self.root / "home/.conductor/user-note").write_text("private account sentinel\n")
        check(self.installer("install", *flags, legacy=True)["verdict"] == "installed", "old install")
        manifest = json.loads((self.mark / "manifest.json").read_bytes())
        check(manifest["toolkit"]["commit"] == self.rev and not manifest["toolkit"]["dirty"],
              "old installer did not record a pristine revision")
        check(set(p.name for p in self.bin.iterdir()) == TOOLS, "old tool set")
        self.original = tree(self.target, omit=(MARK + "/state",))
        self.cfg = tree(self.mark, identity=True)["config.json"]
        self.home = tree(self.root / "home", identity=True)

    def seed(self):
        self.append(self.record, False)
        pending = dict(self.record, dispatch="ctx_fixture", item=12, outcome="pending",
                       task="task_fixture", lineage="fixture-line", checkpoint_id="checkpoint-fixture")
        if self.rev == PINS["v9"]:
            pending.update(dispatch_event="dispatch", model_launched=pending["model_actual"],
                           quota_task=pending["task"], model_actual="unknown")
        self.pending = self.append(pending, False)
        (self.state / "private-note").write_text("opaque project data\n")
        (self.state / "private-note").chmod(0o640)
        self.call([self.bin / "jev-ask", "--questions", '{"private-fixture":"boolean"}',
                   "--profile", "personal", "--purpose", "review"], False,
                  extra={"CONDUCTOR": str(self.old / "tests/fixtures/bin/fake-conductor")})
        check("private-fixture" in (self.state / "judge.log").read_text(), "missing historical judge call")
        self.prior = tree(self.state, identity=True)
        self.observations["legacy_rows_without_memory_summary"] = 2

    def verify(self, legacy):
        reply = self.installer("verify", legacy=legacy, allow_python=True)
        check(reply.get("verdict") == "pass", "installer verification")
        check(self.call([self.bin / "policy-check", "--json"], not legacy)["verdict"] == "pass",
              "stored policy did not work")

    def continuity(self):
        same(self.prior, tree(self.state, identity=True), "authoritative state")
        same(self.home, tree(self.root / "home", identity=True), "account")
        check(self.cfg == tree(self.mark, identity=True)["config.json"], "config replaced")
        check(json.loads(self.ledger.read_bytes().splitlines()[1]) == self.pending, "pending task changed")

    def check_backup(self):
        backup = self.backup
        links = {k: v[-1] for k, v in self.original.items() if stat.S_ISLNK(v[0])}
        names = ({"original", "config.copy", "seal", "manifest.json", "bin"}
                 | {"old-" + tool for tool in TOOLS}
                 | {"link-" + Path(k).name for k in links})
        check(mode(backup) == 0o700 and {f.name for f in backup.iterdir()} == names,
              "backup not private or exceeds scope")
        check({f.name for f in (backup / "bin").iterdir()} == TOOLS, "unexpected saved wrappers")
        check(all(f.lstat().st_uid == os.getuid() for f in backup.rglob("*")), "backup ownership")
        for f in backup.iterdir():
            if not f.is_symlink() and f.is_file():
                check(mode(f) == 0o600 and f.stat().st_nlink == 1, "backup file permission " + f.name)
        for tool in TOOLS:
            key = MARK + "/bin/" + tool
            digest = self.original[key][-1]
            check(sha((backup / ("old-" + tool)).read_bytes()) == digest, "missing original " + tool)
            check(tree(backup)["bin/" + tool] == self.original[key], "wrapper backup " + tool)
            check(mode(self.bin / tool) == 0o755 and sha((self.bin / tool).read_bytes()) != digest,
                  "wrapper not switched " + tool)
        for name, key in [("original", "manifest.json"), ("manifest.json", "manifest.json"),
                          ("config.copy", "config.json")]:
            check(sha((backup / name).read_bytes()) == self.original[MARK + "/" + key][-1],
                  "backup bytes " + name)
        for rel, old in links.items():
            check(os.readlink(backup / ("link-" + Path(rel).name)) == old, "wrong alternate")
            check(os.readlink(self.target / rel) == old.replace(str(self.old), str(self.kit)),
                  "wrong active link")
        self.observations["backup_links"] = len(links)

    def check_memory(self, reply, count, writes):
        m = reply["memory"]
        check(m["model"].startswith("apple-en-512-r") and m["pending_task_records"] == 1
              and m["indexed"] == m["embedded"] == m["eligible"] == count
              and m["new_documents"] == m["new_vectors"] == writes
              and m["pending"] == m["failed"] == m["reasons"]["unsafe_or_invalid"] == 0, str(m))
        cfg = json.loads((self.index / "service").read_bytes())
        check(cfg["workspace"] == self.ws and int(cfg["port"]) == self.port, "unbound endpoint")
        vectors = [p for p in self.index.iterdir() if p.name != "service"]
        check(mode(self.index) == 0o700 and mode(self.index / "service") == 0o600
              and len(vectors) == count, "index files")
        for f in vectors:
            data = json.loads(f.read_bytes())["vector"]
            check(mode(f) == 0o600 and len(data) == 512 and all(map(math.isfinite, data))
                  and any(data), "vector checkpoint")
        # Independently fetch each stored document. The fixture's free text must stay local.
        for row in self.ledger.read_bytes().splitlines():
            r = json.loads(row)
            summary = f"Task outcome. The project task was {r['outcome']}."
            key = sha(f"orca-ledger.jsonl\n{r.get('run_id', sha(row))}\n{summary}".encode())
            path = f"session://conductor/{self.ws}/legacy/{key}"
            doc = api(self.port, "/api/v1/get", {"workspace": self.ws, "path": path})
            check(doc["workspace_hash"] == self.ws and doc["source_path"] == path and
                  doc["content"] == summary and doc["collection"] == "conductor_summary", "wrong document")
        self.observations.update(model=m["model"], confirmed_documents=count, vectors=count)

    def restored(self):
        self.continuity()
        now = tree(self.target, omit=tuple(MARK + "/" + x for x in ("state", ".blood-index", ".blood-v1")))
        same(self.original, now, "rollback")
        self.verify(True)

    def normal(self):
        self.seed()
        self.verify(True)
        plan = self.installer("plan", UP, self.old, port=True)
        check(plan["verdict"] == "planned" and plan["memory"]["pending"] == 2
              and plan["backup"] == str(self.backup) and plan["state"] == "reuse", str(plan))
        result = self.installer("install", UP, self.old, port=True)
        check(result["verdict"] == "installed", "upgrade")
        self.continuity()
        self.check_backup()
        self.check_memory(result, 2, 2)
        self.verify(False)
        status = self.installer("plan", "--status")
        check(status["verdict"] == "ready" and status["backup_present"], "status")
        hit = self.installer("plan", "--recall", "pending task")["memory"]["nearest"]
        check(hit["trusted"] is False and hit["summary"] == "Task outcome. The project task was pending."
              and hit["source"].startswith(f"session://conductor/{self.ws}/legacy/"), "recall")
        before = tree(self.target, identity=True)
        repeated = self.installer("install", UP, self.old)
        same(before, tree(self.target, identity=True), "repeat upgrade")
        check(repeated["verdict"] == "unchanged", "upgrade not idempotent")
        self.check_memory(repeated, 2, 0)
        self.observations.update(repeat="unchanged", recall="pending", normal_verify="pass")
        self.append(dict(self.record, item=73, dispatch="ctx_new", outcome="failed"), True)
        self.prior = tree(self.state, identity=True)
        status = self.installer("plan", "--status", code=1)
        check(status["verdict"] == "attention" and status["memory"]["pending"] == 1,
              "new write silently skipped")
        index_before = tree(self.index, identity=True)
        check(self.installer("plan", DOWN, self.old)["verdict"] == "planned", "rollback plan")
        check(self.installer("install", DOWN, self.old)["verdict"] == "rolled_back", "rollback")
        same(index_before, tree(self.index, identity=True), "side index after rollback")
        self.restored()
        before = tree(self.target, identity=True)
        check(self.installer("install", DOWN, self.old)["verdict"] == "unchanged", "duplicate rollback")
        same(before, tree(self.target, identity=True), "repeat rollback")
        self.append(dict(self.record, item=74, dispatch="ctx_after", outcome="abandoned"), False)
        self.prior = tree(self.state, identity=True)
        again = self.installer("install", UP, self.old)
        self.check_memory(again, 4, 2)
        self.continuity()
        self.check_backup()
        self.observations.update(rollback="legacy verify and append passed", repeat_rollback="unchanged")
