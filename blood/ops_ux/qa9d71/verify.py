"""QA only. Reuse existing regression cases against the exact 9d712b80 frozen archive."""
from pathlib import Path
import json
import os
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent/"combined")]
import check as harness
from check import life, fx, frozen_run
import bare

ROOT=Path("/private/tmp/cb-integration.JfDz92MX/frozen")
REV="9d712b80add528def0fa15ec51761e6c4a6ab5fb"
TREE="4340e99d9fa72405fc4bf10424d97b528fff9273"
PARENT="55d2f6a3206b2f5c8d9d42f8770c726e143c83a7"
BASE="844e5a0427026e605097df9c1ef7f3b1f6049fee"
SUM="1454e1377ba2a90efb718053dc6e1a851f37b4a8063a1ddc982c39b90867b7f0"
TAR="bc377c2c4da59db6fba746a2320b0fbf0aa2ced6e1d0cab5c8c6da99c9fc5a2a"
NATIVE="927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b"
SHIM="1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9"
GUIDE="cdb0c4c66d1ec8016ef45c5fa9106c25994c94385b70d545dece32f4b301758e"
RELEASE="7ebc74d8078b3fd4402abdc0d3a06e6d5192e21a2f910db597d7d0d81b11e68d"


def validate(kit):
    assert life.filehash(ROOT/"SHA256SUMS")==SUM and life.filehash(ROOT/"toolkit.tar")==TAR
    names=set()
    for row in (ROOT/"SHA256SUMS").read_text().splitlines():
        want,name=row.split("  ",1)
        assert name not in names
        names.add(name)
        if name=="toolkit.tar":
            assert want==TAR
        else:
            path=Path(name).relative_to("toolkit")
            assert ".." not in path.parts and life.filehash(kit/path)==want
    assert len(names)==316 and "toolkit.tar" in names
    for rel,want in (("blood-release.json",RELEASE),("docs/blood-upgrade.md",GUIDE),
                     ("native-bin/conductor-install",NATIVE),("libexec/conductor-memory",NATIVE),
                     ("bin/conductor-install",SHIM)):
        assert "toolkit/"+rel in names and not (kit/rel).is_symlink() and life.filehash(kit/rel)==want
    meta=json.loads((kit/"blood-release.json").read_bytes())
    assert [meta[k] for k in ("commit","tree","executable_sha256","guide_sha256","shim_sha256")]==[REV,TREE,NATIVE,GUIDE,SHIM]
    def git(*argv):
        return subprocess.check_output(["/usr/bin/git","--no-optional-locks",*argv],cwd=kit,
            env=fx.ENV,stdin=subprocess.DEVNULL,text=True).strip()
    assert git("log","-1","--format=%H %T %P")==f"{REV} {TREE} {PARENT}"
    git("merge-base","--is-ancestor",BASE,REV)
    print("PASS 316/316",REV,TREE,PARENT,"base",BASE)


class CommonInput:
    def __init__(self,*args):
        super().__init__(*args)
        frozen=self.data["frozen"]
        assert frozen["revision"]==REV and frozen["tree"]==TREE
        assert frozen["titled_sha256"]=="fab165505eed38ac7dedb28dd863459dd0ae792ca2e50b3093bdcfba107c2189"
        frozen.update(parent=PARENT,base=BASE,selector_sha256=life.filehash(Path(__file__)))
        print("external input hashes",json.dumps(self.data["fixture_sha256"],sort_keys=True))


class Untimed(CommonInput,harness.Inputs):
    def check(self):
        super().check()
        self.migration(1)
        for side in ("main","v9"):
            assert len([k for arm,k in self.checked if arm=="release" and k.startswith("from-"+side+"-")])==7
        assert not self.rows
        print("PASS seven migration steps per origin and historical uninstall, zero timing rows")


class Dedicated(CommonInput,frozen_run.FrozenBench):
    pass


def main():
    if not __debug__ or sys.platform!="darwin" or len(sys.argv)!=2:
        raise SystemExit("Use python3 -IBu verify.py SUITE on Darwin")
    os.umask(0o077)
    for key in ("ROOT","REV","TREE","BASE","SUM","TAR","NATIVE","SHIM","GUIDE","RELEASE","validate"):
        setattr(harness,key,globals()[key])
    harness.select()
    validate(ROOT/"toolkit")
    frozen_run.OUT=harness.QA/"comparison/final-9d712b80.json"
    mode=sys.argv[1]
    if mode in ("check","dedicated"):
        frozen_run.FrozenBench=Untimed if mode=="check" else Dedicated
        frozen_run.run(mode=="dedicated")
        if mode=="dedicated":
            subprocess.run([sys.executable,"-IB",harness.QA/"comparison/score.py",frozen_run.OUT],check=True)
        return 0
    harness.audit()
    if mode in ("protocol-specific","queue-specific"):
        # Keep original runs separate. Repeat all assertions with an exact topic and fact.
        harness.QUERY=fx.communication.QUERY="Storage requirements"
        mode=mode.split("-")[0]
    if mode in ("protocol-continue","queue-continue"):
        original=fx.Fixture.status
        misses=[]
        def assess(self,*args,**kwargs):
            call=self.call
            observed=[]
            def record(*a,**k):
                obj=call(*a,**k)
                observed.append(obj)
                return obj
            self.call=record
            try:
                return original(self,*args,**kwargs)
            except TypeError:
                assert kwargs.get("recall") and args==(1,1,1) and len(observed)==1
                m=observed[0]["memory"]
                assert m["nearest"] is None and m["recall_status"]=="no_informative_match"
                print("FAIL original recall",self.count,"no_informative_match, no hit")
                misses.append(self.count)
            finally:
                self.call=call
            prior=fx.communication.QUERY
            fx.communication.QUERY="Document storage requirements"
            try:
                print("EXTRA exact typed-document control")
                return original(self,*args,**kwargs)
            finally:
                fx.communication.QUERY=prior
        fx.Fixture.status=assess
        completed=fx.main(mode.split("-")[0])
        print("Original recall failures at calls including extra controls",misses)
        return completed or int(bool(misses))
    if mode=="upgraded-original":
        return bare.exercise(fx,bare.upgraded)
    if mode in ("origins","faults","controls","boundaries-original","newline-original"):
        from qa3098 import scenarios
        return bare.exercise(fx,getattr(scenarios,mode.split("-")[0]))
    if mode in ("bare","upgraded"):
        import cases
        return bare.exercise(fx,bare.run if mode=="bare" else cases.upgraded)
    if mode=="restore":
        import recovery
        life.run=recovery.run
        return fx.main(mode)
    if mode in ("protocol","queue","guide","negative","busy"):
        return fx.main(mode)
    if mode in ("topics","newline","boundaries","copied"):
        import cases as scenarios
        return bare.exercise(fx,getattr(scenarios,mode))
    raise SystemExit("unknown suite")


if __name__=="__main__":
    raise SystemExit(main())
