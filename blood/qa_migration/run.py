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
from private_service import api, environment, sandbox, service, queue_service, verify_dependencies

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
    # A clean release can have entirely separate history. Fetch only the
    # requested, allowlisted object into a new disposable checkout, including
    # for the recovery path. Nothing is fetched into the toolkit or workspace.
    history = os.environ.get("QA_MIGRATION_HISTORY")
    if history and commit in PINS.values():
        source = Path(history).resolve(strict=True)
        check(source.is_dir(), "historical fixture repository required")
        check(git(base, "-C", source, "rev-parse", commit + "^{commit}") == commit,
              "historical object unavailable")
        git(base, "init", "--quiet", path)
        git(base, "-C", path, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
            "--depth=1", source, commit)
    else:
        git(base, "clone", "--quiet", "--no-local", "--no-checkout", source, path)
    git(base, "-C", path, "checkout", "--quiet", "--detach", commit)
    check(git(base, "-C", path, "rev-parse", "HEAD") == commit, "checkout mismatch")
    check(not git(base, "-C", path, "status", "--porcelain"), "dirty historical tree")
    return path


def stage(base, src):
    check(git(base, "-C", src, "rev-parse", "--show-toplevel") == str(src), "expected toolkit clone")
    head = git(base, "-C", src, "rev-parse", "HEAD")
    from frozen import HEAD, INTEGRATED, copy_verified
    from package_check import HEAD as PACKAGED_HEAD
    if head in (HEAD, PACKAGED_HEAD, INTEGRATED):
        return copy_verified(base, src)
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
                     installer_sha256=fingerprint["native-bin/conductor-install"][1],
                     provider_sha256=fingerprint["libexec/conductor-memory"][1],
                     shim_sha256=fingerprint["bin/conductor-install"][1])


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
        self.port, self.proc, self.queue = server
        self.env = environment(self.root)
        self.env["GIT_ALLOW_PROTOCOL"] = "none"
        self.record = json.loads((old / "tests/fixtures/ledger-record.json").read_bytes())
        self.rev = git(base, "-C", old, "rev-parse", "HEAD")
        self.umask = 0o022 if name.endswith("-normal") else 0o077
        self.historical_gate = sha((old / "bin/policy-check").read_bytes())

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
        return dict(args=sandbox(self.root, access, native and not allow_python) + command, env=env, cwd=self.target, umask=self.umask)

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

    def setup(self, rules=False, policy_source=None):
        # Leave the toolkit's tracked policy fixture untouched. Use original recorded inputs.
        fx = (policy_source or self.old) / "tests/fixtures"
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
        self.observations["umask"] = oct(self.umask)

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
        check(mode(self.state) == 0o700 and mode(self.ledger) == 0o600, "legacy state permissions")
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
        check(self.original[MARK][:3] == tree(self.target)[MARK][:3]
              and self.original[MARK + "/bin"][:3] == tree(self.target)[MARK + "/bin"][:3],
              "directory permissions changed")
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

    def vector_files(self):
        return [p for p in self.index.iterdir() if p.name != "service"]

    def check_memory(self, reply, count, writes):
        m = reply["memory"]
        check(m["model"].startswith("apple-en-512-r") and m["pending_task_records"] == 1
              and m["indexed"] == m["embedded"] == m["eligible"] == count
              and m["new_documents"] == m["new_vectors"] == writes
              and m["pending"] == m["failed"] == m["reasons"]["unsafe_or_invalid"] == 0, str(m))
        if self.queue:
            check(m["local_vectors"] == m["server_embedded"] == count and m["server_check"] == "vsearch",
                  "unverified server embeddings")
        cfg = json.loads((self.index / "service").read_bytes())
        check(cfg["workspace"] == self.ws and int(cfg["port"]) == self.port, "unbound endpoint")
        vectors = self.vector_files()
        check(mode(self.index) == 0o700 and mode(self.index / "service") == 0o600
              and len(vectors) == count, "index files")
        for f in vectors:
            data = json.loads(f.read_bytes())["vector"]
            check(mode(f) == 0o600 and len(data) == 512 and all(map(math.isfinite, data))
                  and any(data), "vector checkpoint")
        # Independently fetch each stored document. The fixture's free text must stay local.
        scores = []
        for row in self.ledger.read_bytes().splitlines():
            r = json.loads(row)
            role = "implement" if self.queue else "project"
            summary = f"Task outcome. The {role} task was {r['outcome']}."
            if self.queue and r.get("event_type") == "update":
                summary += " Progress update."
            identity = (sha(json.dumps(r, sort_keys=True, separators=(",", ":")).encode())
                        if self.queue else r.get("run_id", sha(row)))
            key = sha(f"orca-ledger.jsonl\n{identity}\n{summary}".encode())
            path = f"session://conductor/{self.ws}/legacy/{key}"
            doc = api(self.port, "/api/v1/get", {"workspace": self.ws, "path": path})
            check(doc["workspace_hash"] == self.ws and doc["source_path"] == path and
                  doc["content"] == summary and doc["collection"] == "conductor_summary", "wrong document")
            if self.queue:
                hits = api(self.port, "/api/v1/vsearch", dict(workspace=self.ws, scope="workspace",
                           query=summary, tags=["source_" + key], max_results=5))["results"]
                check(1 <= len(hits) <= 5 and all(h["workspace_hash"] == self.ws for h in hits),
                      "missing or cross-project vector results")
                matched = [h for h in hits if h["source_path"] == path and h["document_id"] == doc["id"]
                           and h["snippet"] == summary and h["collection"] == "conductor_summary"
                           and 0.99 <= h["score"] <= 1.0001]
                check(doc["id"] and len(matched) == 1, "expected a single confirmed server embedding")
                scores.append(matched[0]["score"])
        if scores:
            self.observations.update(server_check="vsearch", server_confirmed=len(scores),
                                     minimum_cosine=min(scores))
        self.observations.update(model=m["model"], confirmed_documents=count, vectors=count)

    def restored(self):
        self.continuity()
        now = tree(self.target, omit=tuple(MARK + "/" + x for x in ("state", ".blood-index", ".blood-v1")))
        same(self.original, now, "rollback")
        self.verify(True)
        check(self.legacy_only_probe(), "legacy identity failed after rollback")
        self.observations["historical_policy_sha256"] = self.historical_gate

    def normal(self):
        self.seed()
        self.verify(True)
        check(self.legacy_only_probe(), "old control failed")
        plan = self.installer("plan", UP, self.old, port=True)
        if self.queue:
            check(plan["memory"]["server_embedded"] is None and plan["memory"]["server_check"] == "unverified",
                  "unverified dry run overstated embedding evidence")
        check(plan["verdict"] == "planned" and plan["memory"]["pending"] == 2
              and plan["backup"] == str(self.backup) and plan["state"] == "reuse", str(plan))
        result = self.installer("install", UP, self.old, port=True)
        check(result["verdict"] == "installed", "upgrade")
        self.continuity()
        self.check_backup()
        self.check_memory(result, 2, 2)
        self.verify(False)
        self.native_identity()
        self.no_python()
        status = self.installer("plan", "--status")
        check(status["verdict"] == "ready" and status["backup_present"], "status")
        recall = self.installer("plan", "--recall", "pending task")["memory"]
        hit = recall["nearest"]
        self.observations.update(recall_status=recall.get("recall_status"), nearest_present=hit is not None,
                                 match=recall.get("match") or (hit or {}).get("match"))
        self.pending_recall(recall)
        before = tree(self.target, identity=True)
        repeated = self.installer("install", UP, self.old)
        same(before, tree(self.target, identity=True), "repeat upgrade")
        check(repeated["verdict"] == "unchanged", "upgrade not idempotent")
        self.check_memory(repeated, 2, 0)
        self.observations.update(repeat="unchanged", normal_verify="pass")
        self.append(dict(self.record, item=73, dispatch="ctx_new", outcome="failed"), True)
        self.prior = tree(self.state, identity=True)
        pending = self.wait_after_write()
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
        self.check_memory(again, 4, pending + 1)
        self.continuity()
        self.check_backup()
        self.observations.update(rollback="legacy verify and append passed", repeat_rollback="unchanged")

    def pending_recall(self, recall):
        hit = recall["nearest"]
        role = "implement" if self.queue else "project"
        check(hit and hit["trusted"] is False and hit["summary"] == f"Task outcome. The {role} task was pending."
              and hit["source"].startswith(f"session://conductor/{self.ws}/legacy/"), "recall")
        self.observations["recall"] = "pending"

    def no_python(self):
        before = tree(self.target, identity=True)
        result = subprocess.run(**self.command([self.kit / "bin/conductor-install", "verify",
                                                "--target", self.target], True),
                                capture_output=True, timeout=45)
        same(before, tree(self.target, identity=True), "verify without Python")
        failures = [q["name"] + " " + q["detail"] for q in json.loads(result.stdout)["checks"] if not q["ok"]]
        self.observations.update(no_python_verify_rc=result.returncode, failures=failures)
        return result.returncode == 0 and not failures

    def legacy_only_probe(self):
        launch = self.command([self.bin / "policy-check", "--json"], False)
        launch["args"][2] += '(deny process-exec (regex #"/native-bin/") (regex #"/conductor_orca/launch$"))'
        p = subprocess.run(**launch, capture_output=True, timeout=15)
        actual = sha((self.mark / "toolkit/bin/policy-check").read_bytes())
        self.observations.setdefault("old_controls", []).append(dict(rc=p.returncode, gate_sha256=actual))
        return (p.returncode == 0 and json.loads(p.stdout)["verdict"] == "pass"
                and actual == self.historical_gate)

    def native_identity(self):
        launch = self.mark / "toolkit/conductor_orca/launch"
        actual = sha(launch.read_bytes())
        check(actual == sha((self.kit / "native-bin/conductor-install").read_bytes()),
              "wrong installed native launcher")
        check(not self.legacy_only_probe() and self.observations["old_controls"][-1]["rc"] != 0,
              "gate unexpectedly runs with native launcher denied")
        self.observations["native_launcher_sha256"] = actual

    def in_place(self):
        """Swap only private clones. Keep the real old checkout offline until rollback completes."""
        self.seed()
        self.verify(True)
        check(self.legacy_only_probe(), "historical control requires native binary")
        self.observations["old_tool_before_update"] = True
        original = self.old.with_name(self.old.name + " saved")
        staged = self.kit
        self.old.rename(original)
        staged.rename(self.old)
        self.kit = self.old
        try:
            before = tree(self.target, identity=True)
            cmd = [self.kit / "bin/conductor-install", "plan", "--target", self.target, UP, self.old]
            result = subprocess.run(**self.command(cmd, True, port=True), capture_output=True, timeout=45)
            same(before, tree(self.target, identity=True), "in-place preview")
            if result.returncode == 2:
                error = json.loads(result.stdout)["error"]
                check("checkout" in error.lower() and "path" in error.lower(), "unrelated preview refusal")
                self.refused(UP, "same_path", phrase="checkout")
                self.observations.update(upgrade="safely blocked")
            else:
                check(result.returncode == 0 and json.loads(result.stdout)["verdict"] == "planned",
                      "same path plan")
                self.switch_in_place()
        finally:
            self.old.rename(staged)
            self.kit = staged
            if self.observations.get("upgrade") == "safely blocked":
                # Do not depend on the preserved checkout. Reconstruct the exact pin at its old path
                # from local history, leaving the saved tree offline and untouched.
                checkout(staged.parent, staged, self.old.name, self.rev)
                self.observations["fresh_clone_at_recorded_path"] = True
            else:
                original.rename(self.old)
        if self.observations.get("rollback") == "safely blocked":
            return
        self.restored()
        check(self.legacy_only_probe(), "restored checkout still requires native binary")
        self.append(dict(self.record, item=90, dispatch="ctx_restored", outcome="abandoned"), False)
        self.observations.update(old_tool_after_checkout_restore=True, legacy_verify="pass",
                                 retained_lines=len(self.ledger.read_bytes().splitlines()))
        if self.observations.get("upgrade") == "safely blocked":
            self.prior = tree(self.state, identity=True)
            self.installer("plan", UP, self.old, port=True)
            reply = self.installer("install", UP, self.old, port=True)
            check(reply["verdict"] == "installed", "recovery requires working side-by-side upgrade")
            self.continuity()
            self.check_backup()
            self.check_memory(reply, 3, 3)
            self.verify(False)
            self.native_identity()
            self.no_python()
            self.append(dict(self.record, item=91, dispatch="ctx_native", outcome="failed"), True)
            self.prior = tree(self.state, identity=True)
            self.wait_after_write(4)
            check(self.installer("install", DOWN, self.old)["verdict"] == "rolled_back", "recovered rollback")
            self.restored()
            check(len(self.ledger.read_bytes().splitlines()) == 4, "post-recovery append missing")
            self.observations.update(recovered_side_by_side="verified upgrade and historical rollback",
                                     retained_lines=len(self.ledger.read_bytes().splitlines()))
            return
        check(self.observations["old_tool_before_checkout_restore"],
              "rolled_back needs the original checkout restored at its exact path for historical execution")

    def switch_in_place(self):
        reply = self.installer("install", UP, self.old, port=True)
        check(reply["verdict"] == "installed", "same path upgrade")
        self.continuity()
        self.check_memory(reply, 2, 2)
        self.verify(False)
        self.native_identity()
        self.no_python()
        self.observations["upgrade"] = "verified"
        self.append(dict(self.record, item=89, dispatch="ctx_local", outcome="failed"), True)
        self.prior = tree(self.state, identity=True)
        self.wait_after_write()
        before = tree(self.target, identity=True)
        cmd = [self.kit / "bin/conductor-install", "install", "--target", self.target, DOWN, self.old]
        result = subprocess.run(**self.command(cmd, True), capture_output=True, timeout=45)
        down = json.loads(result.stdout)
        if result.returncode in (2, 3) and down.get("error"):
            same(before, tree(self.target, identity=True), "blocked in-place rollback")
            self.verify(False)
            self.continuity()
            self.observations.update(rollback="safely blocked", reason=down["error"])
            return
        check(result.returncode == 0, "unexpected rollback exit")
        self.observations["rollback"] = down["verdict"]
        check(down["verdict"] == "rolled_back", "same path rollback")
        self.continuity()
        same(self.original, tree(self.target, omit=tuple(MARK + "/" + x for x in
            ("state", ".blood-index", ".blood-v1"))), "same path restored files")
        self.observations["old_tool_before_checkout_restore"] = self.legacy_only_probe()
        cmd = [self.kit / "bin/conductor-install", "verify", "--target", self.target]
        p = subprocess.run(**self.command(cmd, True, allow_python=True),
                           capture_output=True, timeout=45)
        self.observations["release_verify_after_rollback_rc"] = p.returncode
        self.observations["release_verify_failed_checks"] = [
            x["name"] for x in json.loads(p.stdout)["checks"] if not x["ok"]]

    def wait_after_write(self, expected=3):
        # New builds refresh in a detached child. Do not race maintenance with a writer.
        until = time.monotonic() + 10
        while len(list(self.index.iterdir())) < expected + 1 and time.monotonic() < until:
            time.sleep(.025)
        fd = os.open(self.target, os.O_RDONLY | os.O_DIRECTORY)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    check(time.monotonic() < until, "background refresh did not release project")
                    time.sleep(.025)
        finally:
            os.close(fd)
        count = len(list(self.index.iterdir())) - 1
        pending = expected - count
        check(pending in (0, 1), "unexpected refreshed index")
        reply = self.installer("plan", "--status", code=pending)
        check(reply["memory"]["pending"] == pending and reply["memory"]["embedded"] == count,
              "unreported write")
        if not pending:
            self.check_memory(reply, expected, 0)
        check(not self.queue or pending == 0, "unconfirmed queued write")
        self.observations["pending_after_append"] = pending
        return pending

    def refused(self, action, label, *, code=2, phrase=""):
        before = tree(self.target, identity=True)
        for verb in ("plan", "install"):
            reply = self.installer(verb, action, self.old, port=True, code=code)
            same(before, tree(self.target, identity=True), label)
            check(phrase in reply.get("error", "") and reply.get("verdict") in
                  ("refused", "missing_prerequisite"), f"{label} {reply}")
        self.observations[label] = reply["error"]

    def conflicts(self):
        self.seed()
        with self.ledger.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.refused(UP, "writer", phrase="active state writer")
        wrapper = self.bin / "pick"
        original = wrapper.read_bytes()
        wrapper.write_bytes(b"#!/bin/sh\ntouch CUSTOM_WAS_RUN\nexit 99\n")
        self.refused(UP, "custom_wrapper")
        wrapper.write_bytes(original)
        extra = self.bin / "custom"
        extra.write_text("preserve this\n")
        self.refused(UP, "custom_file")
        extra.unlink()
        cfg = self.mark / "config.json"
        original = cfg.read_bytes()
        cfg.write_bytes(original + b"\n")
        self.refused(UP, "edited_config")
        cfg.write_bytes(original)
        wrapper.chmod(0o777)
        self.refused(UP, "writable_wrapper")
        wrapper.chmod(0o755)
        rule = self.target / ".omp/rules/test-guard.md"
        rule.unlink()
        rule.symlink_to(self.target / "notes")
        self.refused(UP, "changed_rule")

    def missing_service(self):
        # Use no configured endpoint at all. Network denied, including loopback.
        self.port = None
        self.refused(UP, "no_endpoint", code=3, phrase="CONDUCTOR_MEMORY_PORT")
        self.verify(True)

    def queue_required(self):
        check(not self.queue and self.port, "needs a dedicated serve-only control")
        self.seed()
        before = tree(self.target, identity=True)
        codes = []
        for verb in ("plan", "install"):
            cmd = [self.kit / "bin/conductor-install", verb, "--target", self.target, UP, self.old]
            result = subprocess.run(**self.command(cmd, True, port=True), capture_output=True, timeout=45)
            reply = json.loads(result.stdout)
            codes.append(result.returncode)
            self.observations[verb] = [result.returncode, reply["verdict"], reply.get("error")]
            same(before, tree(self.target, identity=True), "serve-only control " + verb)
        check(codes == [3, 3], "serve-only incorrectly accepted")
        self.continuity()
        self.verify(True)
        check(self.legacy_only_probe(), "prerequisite failure changed execution")

    def rollback_conflicts(self):
        self.seed()
        self.installer("install", UP, self.old, port=True)
        self.append(dict(self.record, item=88, dispatch="ctx_third", outcome="failed"), True)
        self.prior = tree(self.state, identity=True)
        self.wait_after_write()
        moved = self.old.with_name(self.old.name + " offline")
        self.old.rename(moved)
        try:
            self.refused(DOWN, "missing_old")
        finally:
            moved.rename(self.old)
        old_launcher = self.old / "bin/policy-check"
        saved = old_launcher.read_bytes()
        try:
            old_launcher.write_bytes(saved + b"\n# synthetic change\n")
            self.refused(DOWN, "changed_old")
        finally:
            old_launcher.write_bytes(saved)
        protected = self.backup / "bin/policy-check"
        saved = protected.read_bytes()
        protected.write_bytes(saved + b"\n# modified backup\n")
        self.refused(DOWN, "changed_alternate")
        protected.write_bytes(saved)
        self.continuity()
        self.verify(False)
        self.installer("install", DOWN, self.old)
        self.restored()
        check(self.legacy_only_probe(), "historical policy-check unavailable")
        self.observations["after_repair"] = "historical verify and policy-check passed"

    def interrupt(self, recover):
        self.seed()
        original = (self.mark / "manifest.json").read_bytes()
        target = self.mark / "toolkit"
        # Stop the actual process during its swap, before manifest commit. No manufactured snapshots.
        cmd = [self.kit / "bin/conductor-install", "install", "--target", self.target, UP, self.old]
        with subprocess.Popen(**self.command(cmd, True, port=True), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            deadline = time.monotonic() + 15
            try:
                while child.poll() is None and time.monotonic() < deadline:
                    if os.readlink(target) == str(self.kit):
                        child.kill()
                        break
            finally:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=5)
        check(child.returncode == -9 and self.backup.is_dir() and os.readlink(target) == str(self.kit)
              and (self.mark / "manifest.json").read_bytes() == original,
              "missed the interruption window; no recovery credit")
        self.observations["interrupted"] = "SIGKILL after toolkit switch before manifest"
        self.continuity()
        self.installer("plan", recover, self.old)
        result = self.installer("install", recover, self.old)
        self.observations["recovery"] = result["verdict"]
        if recover == UP:
            check(result["verdict"] == "installed", "resume")
            self.continuity()
            self.check_backup()
            self.verify(False)
            self.check_memory(result, 2, 0)
        else:
            check(result["verdict"] == "rolled_back", "interrupted rollback")
            self.restored()
            check(self.legacy_only_probe(), "old launcher unavailable after interrupted upgrade")

    def historical_id(self):
        # Main's ledger_span.py consumes run_id without a UUID restriction.
        # v9 dispatch.py uses a UUID and event_type=update for launch records.
        main = self.rev == PINS["main"]
        row = dict(self.record, run_id="legacy-73" if main else "e1000000-0000-4000-8000-000000000073",
                   dispatch="ctx_73", outcome="pending", task="task_73")
        if not main:
            row.update(dispatch_event="dispatch", event_type="update", model_launched=row["model_actual"])
        self.append(row, False)
        before = tree(self.state, identity=True)
        reply = self.installer("install", UP, self.old, port=True)
        same(before, tree(self.state, identity=True), "real historical record")
        status = self.installer("plan", "--status")
        self.observations.update(status=status["verdict"], legacy_append="accepted", preserved=True,
                                 eligible=reply["memory"]["eligible"],
                                 excluded=reply["memory"]["reasons"]["unsafe_or_invalid"],
                                 pending_tasks=reply["memory"]["pending_task_records"])
        self.check_memory(reply, 1, 1)
        self.no_python()


CASES = {
    "normal": (False, Case.normal),
    "rules": (True, Case.normal),
    "in_place": (True, Case.in_place),
    "rollback_conflicts": (True, Case.rollback_conflicts),
    "resume": (True, lambda c: c.interrupt(UP)),
    "reverse": (True, lambda c: c.interrupt(DOWN)),
    "historical_id": (False, Case.historical_id),
    "conflicts": (True, Case.conflicts),
    "missing_service": (False, Case.missing_service),
    "queue_required": (True, Case.queue_required),
}
OFFLINE = {"conflicts", "missing_service"}


def run(args, base):
    for item in ("home", "tmp"):
        (base / item).mkdir()
    kit, release = stage(base, args.release.resolve())
    check(release["installer_sha256"] == release["provider_sha256"] == args.sha256
          and release["shim_sha256"] == "1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9",
          "release identity mismatch")
    if args.guide_sha256:
        release["guide_sha256"] = sha((kit / "docs/blood-upgrade.md").read_bytes())
        check(release["guide_sha256"] == args.guide_sha256, "staged guide identity mismatch")
    report = dict(release=release, pins=PINS, cases={})
    print(release, file=sys.stderr, flush=True)
    provider = kit / "libexec/conductor-memory" if args.service == "queue" else None
    server = None, None, False
    with contextlib.ExitStack() as stack:
        if set(args.cases) - OFFLINE:
            try:
                if not args.pg or not args.brain:
                    raise RuntimeError("provide --pg and --brain for real service tests")
                instance = base / "service"
                for name in ("home", "tmp"):
                    (instance / name).mkdir(parents=True)
                report["dependency_sha256"] = verify_dependencies(args.pg, args.brain)
                manager = (queue_service(base, args.pg, args.brain, provider) if provider
                           else service(instance, args.pg, args.brain))
                port, proc, versions = stack.enter_context(manager)
                if provider:
                    check(versions["provider_sha256"] == args.sha256, "provider changed")
                server = port, proc, bool(provider)
                report["service"] = versions
            except Exception as exc:
                report["service"] = dict(blocked=type(exc).__name__)
                print(str(exc).replace(str(base), "$TMP"), file=sys.stderr)
        for name, pin in PINS.items():
            old = checkout(base, kit, name, pin)
            policy = checkout(base, kit, name + " inputs", pin)
            for label in args.cases:
                key = f"{name}/{label}"
                rules, exercise = CASES[label]
                observation = report["cases"][key] = {}
                if label not in OFFLINE and not server[0]:
                    observation["result"] = "blocked"
                    continue
                try:
                    c = Case(base, kit, old, name + "-" + label, server, observation)
                    c.setup(rules, policy if label in ("in_place", "rollback_conflicts") else None)
                    exercise(c)
                    observation["result"] = "pass"
                except Exception as exc:
                    observation.update(result="fail", error=str(exc).replace(str(base), "$TMP"),
                                       line=traceback.extract_tb(exc.__traceback__)[-2].lineno)
                print(key, observation["result"], observation.get("error", ""),
                      file=sys.stderr, flush=True)
                if "no_python_verify_rc" in observation:
                    report["cases"][key + "/verify_no_python"] = dict(
                        result="pass" if observation["no_python_verify_rc"] == 0 else "fail",
                        failures=observation["failures"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--guide-sha256", help="check the copied upgrade guide before running")
    parser.add_argument("--pg", type=Path, help="existing PostgreSQL prefix with pgvector")
    parser.add_argument("--brain", type=Path, help="pinned NanoBrain executable")
    parser.add_argument("--service", choices=["serve-only", "queue"], default="serve-only")
    parser.add_argument("--cases", nargs="+", choices=CASES,
                        default=[c for c in CASES if c != "queue_required"])
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as tmp:
        report = run(args, Path(tmp))
        summary = [c["result"] for c in report["cases"].values()]
        report["summary"] = {s: summary.count(s) for s in ("pass", "fail", "blocked")}
        print(json.dumps(report, indent=2, sort_keys=True).replace(tmp, "$TMP"))
    return 1 if "fail" in summary else 2 if "blocked" in summary else 0


if __name__ == "__main__":
    sys.exit(main())
