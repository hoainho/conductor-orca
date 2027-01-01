"""Offline macOS rehearsal. Never accepts an existing project, port or database."""
import argparse
from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parent), str(ROOT / "tests/compatibility")]
from communication import DOC, Fixture, MAIN, V9, snapshot
from queue_check import isolated_port

SPEC = json.loads((HERE / "protocol.json").read_text())
ARMS = SPEC["arms"]
T = SPEC["iterations"]
TOOLS = ("conductor-install", "report-check", "quota-alert", "quota-gate", "pick", "policy-check",
         "report-glue", "ledger-append", "alias-guard", "jev-ask", "context-pack")


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def pin(path, want):
    assert path.is_file() and not path.is_symlink() and digest(path) == want, path.name


def size(folder):
    # Logical regular-file bytes with hard links counted once. Never follow toolkit links.
    seen = set()
    total = 0
    for p in folder.rglob("*"):
        if p.is_symlink() or not p.is_file():
            continue
        st = p.stat()
        key = (st.st_dev, st.st_ino)
        if key not in seen:
            total += st.st_size
            seen.add(key)
    return total


def stats(xs):
    return {"n": len(xs), "p50": statistics.median(xs), "p95": sorted(xs)[math.ceil(.95*len(xs))-1]}


def millis(start):
    return round((time.perf_counter_ns()-start)/1e6, 6)


def check_inputs(args):
    assert V9 == SPEC["reference"] and MAIN == SPEC["historical_main"]
    for rel, want in SPEC["pins"].items():
        pin(ROOT/rel, want)
    assert re.fullmatch(r"/private/tmp/cbnb\.[a-zA-Z0-9_]{8}", str(args.prefix))
    for rel, want in SPEC["dependencies"].items():
        pin(args.prefix/rel, want)
    assert re.fullmatch("[a-f0-9]{64}", args.sha) and args.sha != SPEC["control_sha256"]
    for kit, want in [(args.control, SPEC["control_sha256"]), (args.release, args.sha)]:
        for name in TOOLS:
            pin(kit/"bin"/name, SPEC["public_launcher_sha256"])
            pin(kit/"native-bin"/name, want)
        for rel in ("libexec/conductor-memory", "conductor_orca/launch"):
            pin(kit/rel, want)
    pin(args.release/"docs/blood-upgrade.md", args.guide)
    return {str(p.relative_to(ROOT)): digest(p) for p in
            [Path(__file__).resolve(), HERE/"protocol.json", HERE.parent/"communication.py",
             HERE.parent/"queue_check.py", ROOT/"blood/PLAN.md"]}


@contextmanager
def queue(args, info):
    # The trusted launcher creates the database and chooses its own ports.
    start = time.perf_counter_ns()
    proc = subprocess.Popen(["/bin/sh", ROOT/"blood/upgrade/instance.sh", args.prefix,
                             args.release/"libexec/conductor-memory"], cwd=ROOT, text=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, start_new_session=True)
    root = Path(proc.stdout.readline().strip())
    assert re.fullmatch(r"/private/tmp/cbnb\.[a-zA-Z0-9_]{8}", str(root))
    assert root.resolve() == root and root != args.prefix and root.stat().st_uid == os.getuid()
    try:
        deadline = time.monotonic()+50
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                port = isolated_port(root, args.release, False)
                break
            except (AssertionError, OSError, ValueError):
                time.sleep(.15)
        else:
            raise RuntimeError(f"private service not ready in {root}")
        info.update(prepare_to_healthy_ms=millis(start), database_start_bytes=size(root/"db"))
        yield root, port
        info.update(database_end_bytes=size(root/"db"))
        for name in ("brain", "provider"):
            pid = int((root/f"{name}.pid").read_text())
            rss = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "rss="], text=True)
            info[name+"_end_rss_kib"] = int(rss.strip())
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=30)
        assert not (root/"db/postmaster.pid").exists(), f"check private cluster {root}"
        for name in ("brain", "provider"):
            if (root/f"{name}.pid").is_file():
                try:
                    os.kill(int((root/f"{name}.pid").read_text()), 0)
                except ProcessLookupError:
                    continue
                raise RuntimeError(f"private service still active in {root}")
        info["stopped"] = True
        shutil.rmtree(root)


class Bench(Fixture):
    def __init__(self, base, port, args, data):
        args.baseline, args.native, args.toolkit = False, None, args.release
        super().__init__(base, SimpleNamespace(server_port=port, calls=[]), args)
        self.rows = data["samples"]
        self.kits = {"v9": self.clone("oracle", V9), "control": self.clone("historical", V9),
                     "release": self.tk}
        self.main = self.clone("main", MAIN)
        # Give the native arms the same v9 fixture files and public command names.
        for arm, src in (("control", args.control), ("release", args.release)):
            kit = self.kits[arm]
            exe = kit/"native-bin/conductor-install"
            if arm == "control":
                exe.parent.mkdir()
                shutil.copy2(src/"native-bin/conductor-install", exe)
            for tool in TOOLS:
                shutil.copy2(src/"bin"/tool, kit/"bin"/tool)
            for rel in [*("native-bin/"+name for name in TOOLS), "conductor_orca/launch",
                        "libexec/conductor-memory"]:
                path = kit/rel
                path.parent.mkdir(exist_ok=True)
                if not path.exists():
                    os.link(exe, path)
                pin(path, SPEC["control_sha256"] if arm == "control" else args.sha)
        for name in ("omp.yml", "task-spec.yaml", "worker-report.json", "ledger-record.json",
                     "bin/fake-orca", "bin/fake-omp", "bin/fake-conductor", "policy/aliases.json",
                     "policy/providers.json", "policy/profiles/personal.json"):
            assert len({digest(kit/"tests/fixtures"/name) for kit in self.kits.values()}) == 1, name
        self.fx = self.kits["v9"]/"tests/fixtures"
        self.inputs = ["--policy-dir", self.fx/"policy", "--omp-config", self.fx/"omp.yml"]
        data["fixture_sha256"] = {str(p.relative_to(self.fx)): digest(p) for p in [
            self.fx/"omp.yml", self.fx/"task-spec.yaml", self.fx/"worker-report.json",
            self.fx/"ledger-record.json", *sorted((self.fx/"bin").glob("fake-*")),
            *sorted((self.fx/"policy").rglob("*.json"))]}
        data["installer_sha256"] = {arm: digest(kit/("bin" if arm=="v9" else "native-bin")/"conductor-install")
                                    for arm, kit in self.kits.items()}
        assert data["installer_sha256"]["v9"] == "a01d6901ace54cdda7a54cd919b7b14318f0b0c346009107b2f1f1ecd87ebb69"
        self.measured = False
        self.round = 0
        self.data = data

    def run(self, argv, code=0, env=None, usage=False):
        usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.perf_counter_ns()
        result = super().run(argv, code, env, usage)
        wall = millis(start)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        self.last = dict(wall_ms=wall, cpu_ms=round(1000*((after.ru_utime-usage_before.ru_utime) +
                         (after.ru_stime-usage_before.ru_stime)), 6), exit=code, stdout_bytes=len(result.encode()))
        return result

    def save(self, arm, case, **extra):
        if self.measured:
            self.rows.append(dict(arm=arm, case=case, iteration=self.round, **self.last, **extra))

    def command(self, arm, case, cmd, verdict, *flags, code=0, kit=None, env=None):
        reply = self.call(cmd, verdict, *flags, code=code, tk=kit or self.kits[arm], env=env)
        self.save(arm, case)
        return reply

    def iterations(self, n, sides=ARMS):
        warm = T["warmup"] if self.data["dedicated"] else 0
        for i in range(-warm, n):
            self.measured = i >= 0
            self.round = i
            offset = i % len(sides)
            yield sides[offset:]+sides[:offset]

    def setup_cases(self, n):
        for sides in self.iterations(n):
            for arm in sides:
                self.project(f"setup {arm} {self.round}")
                env = self.port if arm == "release" else {}
                before = self.command(arm, "plan", "plan", "planned", *self.inputs, env=env)
                assert not self.mark.exists()
                result = self.command(arm, "fresh", "install", "installed", *self.inputs, env=env)
                if arm == "release":
                    assert before["memory"]["server_embedded"] is None
                    assert result["memory"]["server_check"] == "vsearch"
                else:
                    assert "memory" not in result and not (self.mark/".blood-index").exists()
                self.command(arm, "verify", "verify", "pass")
                self.command(arm, "repeat", "install", "unchanged", *self.inputs, env=env)
                if self.measured:
                    self.data["disk"].append(dict(arm=arm, iteration=self.round, fresh_bytes=size(self.mark)))
                self.command(arm, "uninstall", "uninstall", "uninstalled")
                assert not (self.mark/"manifest.json").exists()

    def migration(self, n):
        for sides in self.iterations(n, ["main", "v9"]):
            for name in sides:
                old = self.main if name=="main" else self.kits["v9"]
                self.project(f"migration {name} {self.round}")
                self.call("install", "installed", *self.inputs, tk=old)
                self.state.mkdir()
                (self.state/"documents.jsonl").write_text(json.dumps(DOC)+"\n")
                before = snapshot(self.state)
                prefix = "from-"+name+"-"
                def step(label, *args, **kw):
                    return self.command("release", prefix+label, *args, **kw)
                step("historical-verify", "verify", "pass", kit=old)
                step("plan", "plan", "planned", "--upgrade-from", old, env=self.port)
                installed = step("upgrade", "install", "installed", "--upgrade-from", old, env=self.port)
                mem = installed["memory"]
                assert all(mem[k] == 1 for k in ("eligible","indexed","local_vectors","server_embedded","embedded"))
                step("verify", "verify", "pass")
                assert before == snapshot(self.state)
                if self.measured:
                    self.data["disk"].append(dict(arm="release", origin=name, iteration=self.round,
                        index_bytes=size(self.mark/".blood-index"), backup_bytes=size(self.mark/".blood-v1"),
                        installed_bytes=size(self.mark), documents=mem["indexed"], vectors=mem["embedded"]))
                (self.state/"retained.txt").write_text("synthetic post-switch state")
                before = snapshot(self.state)
                profile = self.profile
                self.profile = self.offline(profile)
                try:
                    step("rollback-plan", "plan", "planned", "--rollback-to", old)
                    step("rollback", "install", "rolled_back", "--rollback-to", old)
                    step("restored-verify", "verify", "pass", kit=old)
                finally:
                    self.profile = profile
                assert before == snapshot(self.state)
                self.call("uninstall", "uninstalled", tk=old)
                assert before == snapshot(self.state)

    def workloads(self, n, picks):
        import run as compat
        home = self.base/"workload"
        home.mkdir()
        child = compat.setup(home)
        child.update(DELIVERY="ok", WORKERS="0")
        compat.write(home/"usage.json", compat.usage(.8))
        expected = json.loads((ROOT/"tests/compatibility/expected.json").read_text())
        # A tracked diff in an independent local clone, without staging or committing anything.
        tree = self.clone("git fixture", V9)
        paths = sorted((tree/"tests").glob("test_*.py"))[:32]
        assert len(paths) == 32
        for file in paths:
            with file.open("a") as stream:
                stream.write("\n# synthetic coverage note\n")
        spec = (home/"task.yaml").read_text()
        (home/"git.yaml").write_text(spec[:spec.index("files_in_scope:")] +
            'files_in_scope: ["tests/**/*.py"]\n' + spec[spec.index("criteria:"):])
        compat.write(home/"git.json", dict(json.loads((home/"report.json").read_text()),
                     files_changed=[str(p.relative_to(tree)) for p in paths]))
        index = digest(tree/".git/index")
        initial = compat.snapshot(home)
        self.data["workload_sha256"] = {p.name:digest(p) for p in home.iterdir() if p.is_file()}
        bins = {}
        for arm in ARMS:
            self.project("ordinary "+arm)
            self.call("install", "installed", *self.inputs, tk=self.kits[arm],
                      env=self.port if arm=="release" else {})
            bins[arm] = self.mark/"bin"
        cases = [k for k in SPEC["paired"] if k != "installed-append"]
        for case in cases:
            key = case.removeprefix("installed-")
            reference = None
            for sides in self.iterations(picks if key=="pick" else n):
                for arm in sides:
                    folder = bins[arm] if case.startswith("installed-") else self.kits[arm]/"bin"
                    env = {**self.env, **child}
                    if key == "report-git":
                        argv = ["report-check", "git.json", "git.yaml", "--worktree", tree, "--base", "HEAD"]
                        env["PATH"] = self.env["PATH"]
                    elif key == "startup":
                        argv = ["report-check","--help"]
                    else:
                        argv = expected[key]["argv"]
                    log = home/"calls.jsonl"
                    log.unlink(missing_ok=True)
                    # The compatibility doubles read synthetic data relative to cwd.
                    base, self.base = self.base, home
                    try:
                        text = self.run([folder/argv[0], *argv[1:]], env=env)
                    finally:
                        self.base = base
                    self.save(arm, case)
                    calls = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
                    assert initial == compat.snapshot(home), (arm, case, "unexpected write")
                    if key in ("startup","report-git"):
                        if key == "report-git":
                            assert json.loads(text)["verdict"]=="pass" and digest(tree/".git/index")==index
                        if reference is None:
                            reference = text
                        assert text == reference and text
                    else:
                        oracle = expected[key]
                        assert text.replace(str(home), "<home>")==oracle["stdout"], (arm, case, "stdout")
                        assert calls==oracle["calls"] and oracle["exit"]==0 and not oracle["state"], (arm, case)
        # Each append sees the same empty starting state and one fresh workspace.
        # The measured CLI cost excludes the subsequent wait for server confirmation.
        for sides in self.iterations(n):
            for arm in sides:
                self.project(f"append {arm} {self.round}")
                self.call("install", "installed", *self.inputs, tk=self.kits[arm],
                          env=self.port if arm=="release" else {})
                start = time.perf_counter_ns()
                self.run([self.mark/"bin/ledger-append", self.fx/"ledger-record.json"])
                self.save(arm, "installed-append")
                lines = (self.state/"orca-ledger.jsonl").read_text().splitlines()
                assert len(lines)==1 and json.loads(lines[0])["outcome"]=="accepted"
                if arm == "release":
                    self.await_recall(start)
                    self.command(arm, "status", "plan", "ready", "--status")
                    hit = self.command(arm, "recall", "plan", "ready", "--recall", "task outcome")
                    assert hit["memory"]["nearest"]["trusted"] is False
                    assert lines == (self.state/"orca-ledger.jsonl").read_text().splitlines()

    def await_recall(self, start):
        probes = 0
        while millis(start)<15000:
            # Avoid contending for the maintenance lock while the child starts.
            time.sleep(.1)
            probes += 1
            exe = self.tk/"bin/conductor-install"
            p = subprocess.run(["/usr/bin/sandbox-exec", "-p", self.profile, exe, "plan",
                "--target", self.p, "--recall", "task outcome"], env=self.env, cwd=self.base,
                timeout=15, stdin=subprocess.DEVNULL, capture_output=True)
            body = json.loads(p.stdout)
            assert not p.stderr
            if p.returncode==2 and "busy" in body.get("error",""):
                continue
            if p.returncode==1 and body["verdict"]=="attention":
                continue
            mem = body["memory"]
            assert p.returncode==0 and body["verdict"]=="ready" and mem["server_check"]=="vsearch"
            assert all(mem[k]==1 for k in ("eligible","indexed","embedded","server_embedded","local_vectors"))
            assert mem["nearest"]["trusted"] is False
            elapsed = millis(start)
            assert elapsed <= 15000
            self.last = {"wall_ms":elapsed,"exit":0}
            self.save("release", "append-to-recall", probes=probes)
            return
        raise TimeoutError("append did not become searchable within 15 s")

    def offline(self, profile):
        # Remove the specific loopback exception. An extra blanket deny can
        # leave the more specific rule in effect on Darwin.
        start = profile.index("(allow network-outbound")
        end = profile.index("\n", start)
        denied = profile[:start]+profile[end:]
        assert "(deny network*)" in denied and "allow network" not in denied
        return denied

    def recovery(self, n):
        for _ in self.iterations(n, ["release"]):
            self.project(f"interruption {self.round}")
            profile = self.profile
            self.profile += f'(deny file-write-create (literal "{self.mark}/bin"))'
            try:
                failed = self.command("release", "interrupted", "install", "interrupted",
                                      *self.inputs, env=self.port, code=5)
                assert "uninstall" in failed["recovery"]
            finally:
                self.profile = profile
            assert json.loads((self.mark/"manifest.json").read_text())["status"]=="pending"
            for cmd, verdict in (("uninstall","uninstalled"), ("plan","planned"),
                                 ("install","installed"), ("verify","pass")):
                flags = self.inputs if cmd in ("plan","install") else []
                self.command("release","recover-"+cmd,cmd,verdict,*flags,env=self.port)
            before = snapshot(self.p)
            self.profile = self.offline(profile)
            try:
                self.command("release", "outage", "plan", "missing_prerequisite", "--status", code=3)
            finally:
                self.profile = profile
            self.command("release", "restored", "plan", "ready", "--status")
            assert before == snapshot(self.p)
            # One private listener accepts the TCP handshake but deliberately never replies.
            self.project(f"timeout {self.round}")
            with socket.socket() as sink:
                sink.bind(("127.0.0.1", 0))
                sink.listen(8)
                port = sink.getsockname()[1]
                self.profile += f'(allow network-outbound (remote ip "localhost:{port}"))'
                try:
                    self.command("release","timeout","plan","missing_prerequisite",*self.inputs,
                                 env={"CONDUCTOR_MEMORY_PORT":str(port)},code=3)
                    assert self.last["wall_ms"] >= 500 and not self.mark.exists()
                finally:
                    self.profile = profile
            self.command("release","timeout-retry","plan","planned",*self.inputs,env=self.port)


def summarize(result):
    buckets = defaultdict(lambda: defaultdict(list))
    for row in result["samples"]:
        buckets[row["case"]][row["arm"]].append(row["wall_ms"])
    return {case:{arm:stats(xs) for arm,xs in sides.items()} for case,sides in buckets.items()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("release", "control", "prefix", "out"):
        p.add_argument("--"+flag, required=True, type=Path)
    p.add_argument("--sha", required=True)
    p.add_argument("--guide", required=True)
    p.add_argument("--dedicated", action="store_true", help="long run only on an idle dedicated host")
    args = p.parse_args()
    if not __debug__ or sys.platform!="darwin":
        p.error("requires Darwin with assertions")
    os.umask(0o077)
    hashes = check_inputs(args)
    out = args.out.resolve()
    assert out.parent == HERE and not out.exists() and not args.out.is_symlink()
    data = dict(dedicated=args.dedicated, platform=platform.platform(), python=platform.python_version(),
                git=subprocess.check_output(["/usr/bin/git","--version"],text=True).strip(),
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), protocol=SPEC,
                implementation=hashes, release_sha256=args.sha, guide_sha256=args.guide,
                samples=[], disk=[], service={}, completed=False)
    n = T["normal"] if args.dedicated else T["smoke"]
    picks = T["pick"] if args.dedicated else n
    started = time.perf_counter_ns()
    with out.open("x") as stream:
        try:
            with queue(args, data["service"]) as (_, port), tempfile.TemporaryDirectory(
                    dir="/private/tmp",prefix="ops-compare-") as d:
                b = Bench(Path(d), port, args, data)
                for stage, run in (("setup",lambda:b.setup_cases(n)), ("paired",lambda:b.workloads(n,picks)),
                                   ("upgrade",lambda:b.migration(n)), ("recovery",lambda:b.recovery(n))):
                    data["stage"] = stage
                    print(stage, flush=True)
                    run()
                data["scratch_end_bytes"] = size(Path(d))
            data["completed"] = True
        finally:
            data["elapsed_ms"] = millis(started)
            data["summary"] = summarize(data)
            json.dump(data, stream, indent=2)
            stream.write("\n")
    print("PASS", len(data["samples"]), "measurements", out.name)


if __name__ == "__main__":
    main()
