"""Rehearse only synthetic, private, same-path recovery on macOS, with no live endpoint argument."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from communication import DOC, Fixture, PRIVATE, V9, digest, snapshot
from queue_check import isolated_port, request

KIT = Path("/private/tmp/cb-v2.6vVarEsF/verified-toolkit")
PREFIX = Path("/private/tmp/cbnb.Dm4ClOLZ")
RUNNER = HERE.parents[1]/"blood/upgrade/instance.sh"
BIN = PREFIX/"pg/bin"
NATIVE = "4363bb3d65a048e19447b3639995e0470268048f1db6da83159803ae664fbfe9"
PINS = {
    KIT/"bin/conductor-install": "1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9",
    KIT/"native-bin/conductor-install": NATIVE,
    KIT/"libexec/conductor-memory": NATIVE,
    KIT/"docs/blood-upgrade.md": "3a02dfc0c8bf19575c4bf439ae1b364732db97ee63f2192b925ed7f1fab8b268",
    BIN/"postgres": "f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d",
    BIN/"psql": "95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7",
    BIN/"pg_dump": "49a337014950b1bb4f0dd5d23ed76c367d52780e23938abe71a7988f0dd350d9",
    BIN/"pg_restore": "41070d1f60916c7133b46099d21ef3aa671a8045eaef2866f490ac7bff26c806",
    BIN/"pg_ctl": "6eaeec005d2136cf8ae15453eb1d307f369fac1624bdca559ff32cb605d74daf",
    BIN/"initdb": "8711aa3af4ccbde844e2a19fe15f1e0fb089b8924db10b9cf27ae5f539b1ce11",
    PREFIX/"nano-brain": "40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae",
    RUNNER: "e3d0298efaa945b476c18b10e72c20d7a0fc89cbb502a1d309e4adf5289bc606",
}
PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def filehash(p):
    return sha256(p.read_bytes()).hexdigest()


def manifest(path):
    # Include the private Git directory, modes, ownership, symlink text and contents.
    out = {}
    for p in [path, *path.rglob("*")]:
        st = p.lstat()
        link = os.readlink(p) if p.is_symlink() else None
        value = link if link is not None else filehash(p) if p.is_file() else None
        out[str(p.relative_to(path))] = (st.st_uid, st.st_gid, st.st_mode, value)
    return out


def copy_checked(src, dst):
    assert not dst.exists()
    before = manifest(src)
    shutil.copytree(src, dst, symlinks=True)
    assert before == manifest(dst) == manifest(src)
    for p in dst.rglob("*"):
        if p.is_file() and not p.is_symlink():
            assert not p.samefile(src/p.relative_to(dst))
    return before


def pg(root, program, *args):
    assert root.parent == Path("/private/tmp") and root != PREFIX
    assert (root/"db/postmaster.pid").exists()
    env = dict(HOME=str(root/"home"), TMPDIR=str(root/"tmp"), PATH=PATH, PGCONNECT_TIMEOUT="3",
               PGOPTIONS="-c default_transaction_read_only=on")
    return subprocess.check_output([BIN/program, "-h", root, "-d", "postgres", *args],
                                   cwd=root, env=env, timeout=30, text=True, stdin=subprocess.DEVNULL)


def counts(root, project):
    ws = digest(str(project))
    sql = f"""SELECT count(distinct c.document_id),count(distinct c.id),
      count(*) FILTER (WHERE c.embed_status='pending'),count(distinct e.chunk_id),count(distinct ev.id)
      FROM chunks c LEFT JOIN embeddings e ON e.chunk_id=c.id
      LEFT JOIN embedding_vectors ev ON ev.id=e.vector_id WHERE c.workspace_hash='{ws}'"""
    return list(map(int, pg(root,"psql","-X","-Atc",sql).strip().split("|")))


def dump(root, path):
    assert not path.exists()
    pg(root, "pg_dump", "-Fc", "--no-owner", "--no-privileges", "-f", path)
    assert path.stat().st_mode & 0o077 == 0 and path.stat().st_size > 0
    toc = subprocess.check_output([BIN/"pg_restore","--list",path], env={"PATH":PATH},
                                  cwd=root, text=True, stdin=subprocess.DEVNULL, timeout=15)
    assert all("TABLE DATA public "+name+" " in toc for name in ("chunks","embeddings","embedding_vectors"))
    print("dump", path.name, path.stat().st_size, filehash(path))
    return filehash(path)


def stopped(root):
    assert not (root/"db/postmaster.pid").exists()
    assert "shut down" in (root/"db.log").read_text().splitlines()[-1]
    for file in ("brain.pid","provider.pid"):
        try:
            os.kill(int((root/file).read_text()),0)
        except ProcessLookupError:
            continue
        raise RuntimeError(f"private process still running under {root}")


class Services:
    def __init__(self, work):
        self.work = work
        self.port = None
        self.roots = []

    @contextmanager
    def launch(self, name, archive=None, restart=None):
        assert filehash(RUNNER) == PINS[RUNNER]
        source = RUNNER.read_text()
        env = {"PATH":PATH}
        cmd = ["/bin/sh", RUNNER, PREFIX, KIT/"libexec/conductor-memory"]
        if archive:
            # Restore without a clean/drop step, into a freshly initialized empty database.
            assert archive.parent == self.work and archive.is_file() and not restart
            with socket.socket() as probe:
                # macOS retains closed connections in TIME_WAIT. The actual
                # listener must be gone before the saved endpoint can be reused.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", self.port))
                probe.listen(1)
            script = self.work/(name+".sh")
            line = next(line for line in source.splitlines() if line.startswith("psql -h "))
            source = source.replace(line, f'pg_restore -h "$P" -d postgres --exit-on-error '
                                    f'--single-transaction --no-owner --no-privileges "{archive}"')
            source = source.replace("port=$1\n",f"port={self.port}\n")
            script.write_text(source)
            cmd[1] = script
        if restart:
            assert restart in self.roots
            stopped(restart)
            script = self.work/(name+".sh")
            # Keep the exact cold cluster, private home and matching endpoint during restart.
            boot = source[source.index("pg_ctl -D db"):source.index("psql -h ")]
            tail = source[source.index('cd "$P/project"'):]
            script.write_text(f'set -eu\numask 077\nP="{restart}"\ncd "$P"\n'
                              'port=$(cat port)\nlocal=$(cat provider.port)\nexec >restart.log 2>&1\n'
                              + boot + tail)
            env = dict(HOME=str(restart/"home"), TMPDIR=str(restart/"tmp"), PATH=f"{BIN}:{PATH}")
            cmd = ["/bin/sh", script]
        proc = subprocess.Popen(cmd, env=env, cwd=self.work, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, text=True, start_new_session=True)
        root = restart or Path(proc.stdout.readline().strip())
        assert re.fullmatch(r"/private/tmp/cbnb\.[A-Za-z0-9]{8}", str(root)) and root != PREFIX
        assert root.resolve() == root and root.stat().st_uid == os.getuid()
        if not restart:
            assert root not in self.roots
            self.roots.append(root)
        try:
            deadline = time.monotonic()+35
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    port = isolated_port(root, KIT, False)
                    break
                except (AssertionError, OSError, ValueError):
                    time.sleep(.15)
            else:
                raise RuntimeError("service startup failure: "+(root/"start.log").read_text()[-400:])
            assert self.port is None or port == self.port
            self.port = port
            print(name, root, "ports", port, (root/"provider.port").read_text().strip())
            yield root
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=30)
            stopped(root)
            print("stopped",name)

    def clean(self):
        for root in self.roots:
            stopped(root)
            shutil.rmtree(root)


class Trial(Fixture):
    def select(self, project):
        self.p = project
        self.mark = self.p/".conductor-orca"
        self.state = self.mark/"state"
        self.db.target = str(self.p)

    def append(self, number, task):
        row = json.loads((self.fx/"ledger-record.json").read_bytes())
        row.update(item=f"recovery-{number}",dispatch=f"recovery-run-{number}",task=task,
                   ts=f"2026-12-30T10:00:0{number}Z")
        path = self.base/f"event-{number}.json"
        path.write_text(json.dumps(row))
        self.run([self.mark/"bin/ledger-append",path])
        rows = (self.state/"orca-ledger.jsonl").read_text().splitlines()
        assert len(rows)==number and json.loads(rows[-1])["task"] == task

    def probe(self, sub, *flags, concurrent=False):
        before = snapshot(self.p)
        cmd = [self.tk/"bin/conductor-install",sub,"--target",self.p,*flags]
        proc = subprocess.run(["/usr/bin/sandbox-exec","-p",self.profile,*cmd],cwd=self.base,
                              env=self.env,timeout=30,text=True,capture_output=True,stdin=subprocess.DEVNULL)
        self.count += 1
        assert not proc.stderr and PRIVATE not in proc.stdout and (concurrent or before == snapshot(self.p))
        out = json.loads(proc.stdout)
        assert out["command"] == sub and out["schema_version"] == 1
        return proc.returncode,out

    def stable(self, n):
        # Wait without a mutation. Background writes may overlap the first poll.
        time.sleep(1)
        deadline = time.monotonic()+15
        while time.monotonic()<deadline:
            code, obj = self.probe("plan","--status",concurrent=True)
            if code == 0 and obj["memory"]["embedded"] == n:
                return
            assert code in (1,2,3), (code,obj["verdict"])
            time.sleep(.3)
        raise TimeoutError("automatic refresh did not settle")

    def check(self, root, label, n, topic="storage", fact="policy"):
        out = self.call("plan","ready","--status")
        m = out["memory"]
        assert m["preprocessing"]=="apple-lexical-en1-vi-hf2" and m["stored_model_label"]=="unverified"
        assert m["server_check"] == "vsearch"
        counters = [m[k] for k in ("eligible","indexed","local_vectors","server_embedded","embedded","pending","failed")]
        assert counters == [n]*5 + [0,0], counters
        sql = counts(root,self.p)
        print(label,"status",counters,"database",sql,"duplicates",m["reasons"]["duplicates"])
        assert sql == [n,n,0,n,n]
        idx = self.mark/".blood-index"
        vectors = [p for p in idx.iterdir() if re.fullmatch("[0-9a-f]{64}", p.name)]
        assert len(vectors)==n
        for p in vectors:
            value = json.loads(p.read_bytes())
            assert value["preprocessing"]==m["preprocessing"] and len(value["vector"])==512
            assert p.stat().st_mode & 0o777 == 0o600
        assert idx.stat().st_mode & 0o777 == 0o700
        term = "Storage hard drive capacity and filesystem usage" if topic=="storage" else "Quota allowance and usage limits"
        result = self.call("plan","ready","--recall",term)["memory"]
        hit = result["nearest"]
        assert result["recall_status"]=="matched" and hit and not hit["trusted"], result["recall_status"]
        ws = digest(str(self.p))
        assert hit["source"].startswith(f"session://conductor/{ws}/legacy/")
        assert f"{topic} {fact}" in hit["summary"]
        doc = request(self.db.server_port,"/api/v1/get",workspace=ws,path=hit["source"])
        assert doc["content"] == hit["summary"]
        hits = request(self.db.server_port,"/api/v1/vsearch",workspace=ws,scope="workspace",
                       query=doc["content"],tags=["conductor_summary"],max_results=10)["results"]
        assert hits and all(h["workspace_hash"] == ws and PRIVATE not in h["snippet"] for h in hits)
        assert any(h["source_path"]==hit["source"] and h["document_id"]==doc["id"]
                   and h["snippet"]==doc["content"] and h["score"]>=.99 for h in hits)
        self.call("verify","pass")
        return hit["source"]

    def event(self, term, words):
        result = self.call("plan","ready","--recall",term)["memory"]
        hit = result["nearest"]
        assert result["recall_status"]=="matched" and hit and not hit["trusted"], result["recall_status"]
        ws = digest(str(self.p))
        assert hit["source"].startswith(f"session://conductor/{ws}/legacy/")
        assert hit["summary"].startswith("Keywords v2 · ")
        keywords = hit["summary"].split(" · ",1)[1].split(". ",1)[0].split(", ")
        assert set(words) <= set(keywords), keywords
        doc = request(self.db.server_port,"/api/v1/get",workspace=ws,path=hit["source"])
        assert doc["content"] == hit["summary"]
        hits = request(self.db.server_port,"/api/v1/vsearch",workspace=ws,scope="workspace",
                       query=" ".join(keywords),tags=["conductor_summary"],max_results=10)["results"]
        assert any(h["workspace_hash"]==ws and h["document_id"]==doc["id"]
                   and h["source_path"]==hit["source"] and h["snippet"]==doc["content"]
                   and h["score"]>=.99 for h in hits)
        print("matched ledger via CLI, get and vsearch", *words)
        return hit["source"]

    def replay(self):
        self.call("plan","unchanged")
        m = self.call("install","unchanged")["memory"]
        assert m["new_documents"]==m["new_vectors"]==0
        assert m["reasons"]["duplicates"]==1


def run(base, svc):
    failures = []
    early, prior, final = (base/(name+".dump") for name in ("early","prior","matching"))
    with svc.launch("original") as first:
        f = Trial(base,SimpleNamespace(calls=[],server_port=svc.port),
                  SimpleNamespace(baseline=False,toolkit=KIT,native=None))
        old = f.clone("old",V9)
        f.project("active")
        a = f.p
        flags = [*f.inputs,"--with-omp-rules"]
        f.call("plan","planned",*flags,tk=old)
        f.call("install","installed",*flags,tk=old)
        f.state.mkdir(exist_ok=True)
        notes = f.state/"preferences"
        notes.write_text(PRIVATE)
        hook = a/".git/hooks/fixture-hook"
        hook.write_text("# synthetic inactive hook\n")
        hook.chmod(0o700)
        extra = a/"notes.txt"
        extra.write_text("synthetic project file")
        extra.chmod(0o640)
        docs = f.state/"documents.jsonl"
        ledger = f.state/"orca-ledger.jsonl"
        docs.write_text(json.dumps(DOC)+"\n")
        f.call("verify","pass",tk=old)
        before = manifest(f.state)
        for cmd, status in (("plan","planned"),("install","installed")):
            f.call(cmd,status,"--upgrade-from",old,env=f.port)
        assert before==manifest(f.state)
        key = f.check(first,"upgraded",1,fact="requirements")
        f.project("other")
        b = f.p
        f.call("plan","planned",*f.inputs,env=f.port)
        f.call("install","installed",*f.inputs,env=f.port)
        f.state.mkdir(exist_ok=True)
        (f.state/"documents.jsonl").write_text(json.dumps(dict(DOC,topic="quota"))+"\n")
        f.call("plan","unchanged")
        f.call("install","unchanged")
        other = f.check(first,"second",1,"quota","requirements")
        assert key != other
        b_before = manifest(b)
        early_hash = dump(first,early)
        f.select(a)
        docs.write_text((json.dumps(dict(DOC,fact="policy"))+"\n")*2)
        f.call("plan","unchanged")
        update = f.call("install","unchanged")["memory"]
        assert update["new_documents"]==1 and update["new_vectors"]==1
        assert f.check(first,"updated",1)==key
        prior_hash = dump(first,prior)
        f.append(1,"Inspect the garden without fertilizer")
        f.stable(2)
        f.replay()
        assert f.check(first,"backup",2)==key
        garden = f.event("garden without fertilizer", ("garden","without","fertilizer"))
        assert garden != key
        a_before = manifest(a)
        original_ledger = ledger.read_bytes()
        final_hash = dump(first,final)
        assert manifest(a)==a_before
    # Hold the source and its database cold throughout all destructive simulations.
    db_before = manifest(first/"db")
    backup = base/"archive"
    original = base/"preserved"
    assert copy_checked(a,backup)==a_before
    a.rename(original)
    assert copy_checked(backup,a)==a_before
    for label, archive, checksum, expected in (("stale-revision",early,early_hash,2),
                                               ("missing-row",prior,prior_hash,1)):
        assert filehash(archive)==checksum
        with svc.launch(label, archive) as root:
            code, data = f.probe("plan","--status")
            verify, _ = f.probe("verify")
            print(label, "status",code,data["verdict"],"verify",verify,
                  data.get("error",data.get("next","")), "sql",counts(root,a))
            if not code or not verify:
                failures.append(label)
            else:
                assert code==expected and verify==1
                if code==1:
                    m=data["memory"]
                    assert [m[k] for k in ("eligible","local_vectors","server_embedded","pending","failed")]==[2,2,1,1,0]
                    assert "writers" in data["next"] and "verify" in data["next"]
                    recall=f.call("plan","attention","--recall","hard drive capacity",code=1)["memory"]
                    assert recall["nearest"] is None and recall["recall_status"]=="incomplete"
                else:
                    assert "restore" in data["error"]
            assert manifest(a)==a_before
    assert filehash(final)==final_hash
    with svc.launch("matching", final) as restored:
        assert f.check(restored,"restored",2)==key
        assert manifest(a)==a_before
        assert f.event("garden without fertilizer", ("garden","without","fertilizer")) == garden
        hits = request(svc.port,"/api/v1/vsearch",workspace=digest(str(b)),scope="workspace",
                       query="garden without fertilizer",tags=["conductor_summary"],max_results=10)["results"]
        assert all(h["workspace_hash"]==digest(str(b)) and h["source_path"]==other for h in hits)
        f.select(b)
        assert f.check(restored,"second-restored",1,"quota","requirements")==other
        assert manifest(b)==b_before
        f.select(a)
        checkpoint = next(p for p in (f.mark/".blood-index").iterdir()
                          if re.fullmatch("[0-9a-f]{64}",p.name))
        held_checkpoint = base/"held-checkpoint"
        checkpoint.rename(held_checkpoint)
        try:
            m = f.call("plan","attention","--status",code=1)["memory"]
            assert [m[k] for k in ("eligible","local_vectors","server_embedded","pending","failed")]==[2,1,2,1,0]
            f.verify_memory_failure()
            print("one missing local checkpoint: status 1 verify 1")
        finally:
            held_checkpoint.rename(checkpoint)
        assert manifest(a)==a_before
        # This is the restored copy only. Never move an original file during fault injection.
        held = base/"held-ledger"
        ledger.rename(held)
        try:
            code, data = f.probe("plan","--status")
            verify, _ = f.probe("verify")
            print("omitted ledger", code, data["verdict"], "verify",verify, "eligible",
                  (data.get("memory") or {}).get("eligible"), "sql", counts(restored,a),
                  data.get("diagnosis",data.get("error")))
            if code==0:
                m = data["memory"]
                assert [m[k] for k in ("eligible","local_vectors","server_embedded","pending","failed")]==[1,1,1,0,0]
                assert counts(restored,a)==[2,2,0,2,2]
                assert len([p for p in (f.mark/".blood-index").iterdir()
                            if re.fullmatch("[0-9a-f]{64}",p.name)])==2
            if code==0 or verify==0:
                failures.append("omitted-ledger")
        finally:
            held.rename(ledger)
        assert manifest(a)==a_before
        f.append(2,"Review the bridge construction schedule")
        f.stable(3)
        f.replay()
        assert f.check(restored,"append",3)==key
        bridge = f.event("bridge construction schedule", ("bridge","construction"))
        assert bridge not in (garden,key)
        assert ledger.read_bytes().startswith(original_ledger)
        after = manifest(f.state)
    with svc.launch("restarted",restart=restored):
        assert f.check(restored,"restarted",3)==key
        assert f.event("bridge construction schedule", ("bridge","construction"))==bridge
        assert f.event("garden without fertilizer", ("garden","without","fertilizer"))==garden
        assert manifest(f.state)==after
        f.select(b)
        assert f.check(restored,"second-restarted",1,"quota","requirements")==other
        assert manifest(b)==b_before
        f.select(a)
    f.profile=re.sub(r'\(allow network-outbound [^\n]+', '', f.profile)
    assert "(deny network*)" in f.profile and "allow network" not in f.profile
    error = f.call("plan","missing_prerequisite","--status",code=3)
    assert "loopback" in error["error"]
    f.verify_memory_failure()
    f.call("plan","planned","--rollback-to",old)
    f.call("install","rolled_back","--rollback-to",old)
    f.call("verify","pass",tk=old)
    assert manifest(f.state)==after
    assert notes.read_text()==PRIVATE and ledger.read_bytes().startswith(original_ledger)
    for p in (hook,extra):
        assert manifest(a)[str(p.relative_to(a))]==a_before[str(p.relative_to(a))]
    assert manifest(backup)==manifest(original)==a_before
    assert manifest(first/"db")==db_before and manifest(b)==b_before
    assert filehash(final)==final_hash
    print("offline exit 3 verify 1 rollback plan 0 rollback 0 historical verify 0, all preserved")
    print("CLI observations", f.count,"unexpected scenarios", failures)
    return failures


if __name__=="__main__":
    if sys.platform!="darwin" or not __debug__ or len(sys.argv)!=1:
        raise SystemExit("Use python3 -IBu restore_check.py on macOS without arguments")
    os.umask(0o077)
    for path, pin in PINS.items():
        assert path.is_file() and not path.is_symlink() and filehash(path)==pin,path.name
    with tempfile.TemporaryDirectory(prefix="ops-restore-",dir="/private/tmp") as temp:
        print("private root",temp)
        services=Services(Path(temp))
        try:
            problems=run(Path(temp),services)
        finally:
            services.clean()
    print("private fixtures cleaned")
    raise SystemExit(1 if problems else 0)
