"""Exact package selector, CLI audit and untimed controls for 4ccf502d only."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace

DIR = Path(__file__).resolve().parent
QA = DIR.parent
sys.path[:0] = [str(DIR), str(QA), str(QA/"comparison")]
import frozen_lifecycle as fx
import frozen_run
from frozen_lifecycle import life
from communication import DOC, PRIVATE, QUERY, snapshot

ROOT = Path("/private/tmp/cbrecovery.jztygdql/corrected/frozen")
REV = "4ccf502dd8efea161ee434bd1cf34797230ec6c5"
TREE = "08fb45fc3d0f540fd851b2b74aec29594a14ea90"
BASE = "844e5a0427026e605097df9c1ef7f3b1f6049fee"
SUM = "c2f383a1868e1e5f460631ece7b9d617255f5d85330fddaeef25d182f8222f18"
TAR = "45610d02d1ab50f2a02eb34fa09f5cca85f3b54a930f2f5b0b7bc73a2400362a"
NATIVE = "9c68556ed78620fedac798b9a37480b1ca4296e4077a7e17de80d22b5c7decbb"
GUIDE = "088f96ba010cf2d0935df27a82cc15f7e1cdb3e0ae2242076f270530898d0404"
SHIM = "1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9"
RELEASE = "0bb9eafad3705c1ab5a782b693c5c465f3609663650b2f9e708a860267bde3f2"


def validate(kit):
    assert life.filehash(ROOT/"SHA256SUMS") == SUM
    records = (ROOT/"SHA256SUMS").read_text().splitlines()
    names = set()
    for row in records:
        checksum, name = row.split("  ",1)
        assert name not in names
        names.add(name)
        if name=="toolkit.tar":
            assert checksum==TAR==life.filehash(ROOT/name)
        else:
            rel=Path(name).relative_to("toolkit")
            assert ".." not in rel.parts and life.filehash(kit/rel)==checksum
    assert len(names)==305 and "toolkit.tar" in names
    for rel,want in (("native-bin/conductor-install",NATIVE),("libexec/conductor-memory",NATIVE),
                     ("bin/conductor-install",SHIM),("blood-release.json",RELEASE),
                     ("docs/blood-upgrade.md",GUIDE)):
        assert "toolkit/"+rel in names and life.filehash(kit/rel)==want and not (kit/rel).is_symlink()
    data=json.loads((kit/"blood-release.json").read_bytes())
    assert [data[k] for k in ("commit","tree","executable_sha256","guide_sha256","shim_sha256")]==[REV,TREE,NATIVE,GUIDE,SHIM]
    def git(*args):
        return subprocess.check_output(["/usr/bin/git","--no-optional-locks",*args],cwd=kit,env=fx.ENV,
                                       stdin=subprocess.DEVNULL,text=True).splitlines()
    assert git("rev-parse","HEAD","HEAD^{tree}")==[REV,TREE]
    git("merge-base","--is-ancestor",BASE,"HEAD")
    print("PASS 305/305", REV, TREE, "base", BASE)


def disagreement(self, vector):
    # A local vector alone must never qualify for recall.
    key, item = self.db.docs.popitem()
    before = snapshot(self.p)
    e = self.call("plan","refused","--recall",QUERY,code=2)
    assert "matching private backup" in e["error"]
    self.verify_memory_failure()
    denied = self.call("install","refused",code=2)
    assert denied["error"]==e["error"] and not self.db.docs and before==snapshot(self.p)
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

class Updated(fx.Current):
    # Same 115 historical scripted calls plus provider controls. Vectors
    # have 64 hexadecimal names. A .covered-* file is a receipt witness.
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
        assert m["reasons"] == dict(unsafe_or_invalid=2, duplicates=1, private_or_unknown_files=1, different_project=0)
        assert m["excluded"] == 4
        self.db.ready = False
        self.call("plan", "missing_prerequisite", "--status", code=3)
        self.db.ready = True
        self.call("plan", "unchanged")
        new = self.call("install", "unchanged")["memory"]
        assert new["new_documents"] == new["new_vectors"] == 1
        self.status(1, 1, 1, recall=True)
        assert self.terminal_status() == self.call("plan", "ready", "--status")
        vectors = [p for p in (self.mark / ".blood-index").iterdir() if re.fullmatch("[a-f0-9]{64}",p.name)]
        assert (self.mark/".blood-sources").is_file() and list((self.mark/".blood-index").glob(".covered-*"))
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

def select():
    fx.Current = Updated
    fx.Fixture.disagreement = disagreement
    fx.ROOT,fx.REV,fx.TREE,fx.SUM,fx.TAR,fx.validate=ROOT,REV,TREE,SUM,TAR,validate
    life.KIT=ROOT/"toolkit"
    life.NATIVE=NATIVE
    life.PINS={p:value for p,value in life.PINS.items() if p==life.RUNNER or p.is_relative_to(life.PREFIX)}
    life.PINS.update({life.KIT/"native-bin/conductor-install":NATIVE,life.KIT/"libexec/conductor-memory":NATIVE,
                      life.KIT/"bin/conductor-install":SHIM,life.KIT/"docs/blood-upgrade.md":GUIDE,
                      life.KIT/"blood-release.json":RELEASE})
    frozen_run.OUT=QA/"comparison/final-4ccf502d.json"


class Inputs(frozen_run.FrozenBench):
    """One functional invocation per input. No warmups, timers or sample rows."""
    def iterations(self,n,sides=None):
        assert n==1
        self.measured=False
        yield sides or frozen_run.bench.ARMS

    def save(self,arm,case,**extra):
        self.checked.add((arm,case))

    def await_recall(self,start):
        assert start is None
        time.sleep(2)
        r=self.call("plan","ready","--recall","task outcome")["memory"]
        assert r["recall_status"]=="matched" and not r["nearest"]["trusted"]
        assert r["embedded"]==r["server_embedded"]==r["local_vectors"]==1

    def check(self):
        assert not self.data["dedicated"]
        self.checked=set()
        # The generic append workload passes a start marker to await_recall.
        # Supply None in place of a clock. FrozenBench.run also bypasses timing.
        frozen_run.bench.time=SimpleNamespace(perf_counter_ns=lambda:None)
        self.setup_cases(1)
        self.workloads(1,1)
        assert not self.rows
        spec=frozen_run.bench.SPEC
        for arm in spec["arms"]:
            assert all((arm,k) in self.checked for k in spec["paired"]+spec["setup"])
            print("PASS untimed",arm,len(spec["setup"]),"setup and",len(spec["paired"]),"paired commands")
        print("PASS release status and recall, zero timing rows")


def audit():
    # Store only public command names, exits and counters. No raw payloads or user paths.
    run=fx.Fixture.run
    def record(self,argv,code=0,env=None,usage=False):
        output=run(self,argv,code,env,usage)
        name=Path(argv[0]).name
        cmd=argv[1] if name=="conductor-install" else ""
        try:
            data=json.loads(output)
        except ValueError:
            data={}
        if not isinstance(data,dict):
            data={}
        memory=data.get("memory") or {}
        if isinstance(memory,dict):
            keys=("eligible","indexed","local_vectors","server_embedded","embedded","pending","failed","recall_status")
            counters={k:memory[k] for k in keys if k in memory}
        else:
            counters={}
        print("CLI",self.count,name,cmd,code,data.get("verdict","-"),json.dumps(counters,separators=(",",":")))
        return output
    fx.Fixture.run=record


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite",choices=["protocol","queue","negative","guide","busy","restore",
                                        "bare","upgraded","check","dedicated"])
    args=parser.parse_args()
    if not __debug__ or sys.platform!="darwin":
        parser.error("requires Darwin with assertions")
    os.umask(0o077)
    select()
    if args.suite in ("check","dedicated"):
        if args.suite=="check":
            frozen_run.FrozenBench=Inputs
        frozen_run.run(args.suite=="dedicated")
        if args.suite=="dedicated":
            subprocess.run([sys.executable,"-IB",QA/"comparison/score.py",frozen_run.OUT],check=True)
        return 0
    audit()
    if args.suite in ("bare","upgraded"):
        import bare
        return bare.exercise(fx,bare.run if args.suite=="bare" else bare.upgraded)
    if args.suite=="restore":
        import recovery
        life.run=recovery.run
    return fx.main(args.suite)


if __name__=="__main__":
    raise SystemExit(main())
