"""QA only. Reuse existing regression cases against the exact fa0b47c9 frozen archive."""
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

ROOT=Path("/private/tmp/cb-life.71inifey/provisional")
REV="fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a"
TREE="1c86951d18da0ec3a73aa903160f57d75dcfdce1"
PARENT="04a1533ac26f512947a8756982cf908f1eb1de95"
BASE="844e5a0427026e605097df9c1ef7f3b1f6049fee"
SUM="955dbaffaf47c96764afa311190600db57d8db4c3661ec35bcc50b8ef00d4f39"
TAR="59cdae40f88d86114038d68ef5f5c638b9a82cbf9fec5a073dcf44e9084de693"
NATIVE="537dfb382e18d3880a7c424e3c9bda732834823a0db3724f420403782d9a2581"
SHIM="1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9"
GUIDE="5a781f0c58d10095871ea0f48f99e3b434fcc59aa4d0684858162c52b4bb24cd"
RELEASE="3e209aad954b83ff1b108470e87760c231cc218f318f7ea66002044106c14f62"


def unpack(folder):
    assert life.filehash(ROOT/"toolkit.tar")==TAR and not (folder/"toolkit").exists()
    subprocess.run(["/usr/bin/tar","-xpf",ROOT/"toolkit.tar"],env=fx.ENV,cwd=folder,check=True)
    validate(folder/"toolkit")
    return folder/"toolkit"


class PreserveModes:
    def __getattr__(self,name):
        return getattr(subprocess,name)

    def run(self,argv,*args,**kwargs):
        # The independent toolkit restored by combined/bare.py must keep modes as well.
        if argv[:2]==["/usr/bin/tar","-xf"]:
            assert life.filehash(argv[2])==TAR
            argv=["/usr/bin/tar","-xpf",argv[2]]
        return subprocess.run(argv,*args,**kwargs)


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
    assert len(names)==326 and "toolkit.tar" in names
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
    print("PASS 326/326",REV,TREE,PARENT,"base",BASE)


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


def ancestry():
    assert life.filehash(ROOT.parent/"private.patch")=="78d1f4ffe70f1ca7493ba759cb32da4137ad62577c3351cf234eac1198e34089"
    def read(*args):
        return subprocess.check_output(["/usr/bin/git","--no-optional-locks",*args],
            cwd=ROOT.parent/"integration",env=fx.ENV,stdin=subprocess.DEVNULL,text=True).strip()
    assert read("log","-1","--format=%H %T %P")==f"{REV} {TREE} {PARENT}"
    for base,commits,paths in ((BASE,43,197),("32cf07a131a00e4d087d0f2dce284fbbb2ef9821",12,24)):
        read("merge-base","--is-ancestor",base,REV)
        assert int(read("rev-list","--count",base+".."+REV))==commits
        assert len(read("diff","--name-only",base,REV).splitlines())==paths
        print("verified integration",base,commits,paths)


def main():
    if not __debug__ or sys.platform!="darwin" or len(sys.argv)!=2:
        raise SystemExit("Use python3 -IBu verify.py SUITE on Darwin")
    os.umask(0o077)
    ancestry()
    for key in ("ROOT","REV","TREE","BASE","SUM","TAR","NATIVE","SHIM","GUIDE","RELEASE","validate"):
        setattr(harness,key,globals()[key])
    harness.select()
    fx.unpack=unpack
    bare.subprocess=PreserveModes()
    validate(ROOT/"toolkit")
    frozen_run.OUT=harness.QA/"comparison/final-fa0b47c9.json"
    mode=sys.argv[1]
    if mode in ("check","dedicated"):
        frozen_run.FrozenBench=Untimed if mode=="check" else Dedicated
        frozen_run.run(mode=="dedicated")
        if mode=="dedicated":
            subprocess.run([sys.executable,"-IB",harness.QA/"comparison/score.py",frozen_run.OUT],check=True)
        return 0
    harness.audit()
    if mode in ("protocol-current","queue-current"):
        import transitions
        transitions.current_status(fx)
        return fx.main(mode.split("-")[0])
    if mode in ("mixed","intent","incomplete","initial"):
        import transitions
        return bare.exercise(fx,getattr(transitions,mode))
    if mode=="upgraded-original":
        return bare.exercise(fx,bare.upgraded)
    if mode in ("origins","faults","controls","boundaries-original","newline-original"):
        from qa3098 import scenarios
        return bare.exercise(fx,getattr(scenarios,mode.split("-")[0]))
    if mode in ("bare","upgraded"):
        from qa9d71 import cases
        return bare.exercise(fx,bare.run if mode=="bare" else cases.upgraded)
    if mode=="restore":
        import recovery
        life.run=recovery.run
        return fx.main(mode)
    if mode in ("protocol","queue","guide","negative","busy"):
        return fx.main(mode)
    if mode in ("fresh","publication","variants","missing","partial","after_loss"):
        from qa32cf import backfill
        return bare.exercise(fx,getattr(backfill,mode))
    if mode in ("topics","newline","boundaries","copied"):
        from qa9d71 import cases as scenarios
        return bare.exercise(fx,getattr(scenarios,mode))
    raise SystemExit("unknown suite")


if __name__=="__main__":
    raise SystemExit(main())
