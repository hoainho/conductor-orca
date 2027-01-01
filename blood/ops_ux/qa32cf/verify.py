"""QA only. Reuse existing regression cases against the exact 32cf07a1 frozen archive."""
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

ROOT=Path("/private/tmp/cb-backfill.JKvgQiGj/frozen")
REV="32cf07a131a00e4d087d0f2dce284fbbb2ef9821"
TREE="7507aef50f734c1d3c548a0404d295cb0e07b467"
PARENT="1204f1a8867b04873090257f215105e8b8a716fb"
BASE="844e5a0427026e605097df9c1ef7f3b1f6049fee"
SUM="f38babbb6f5ad3abd372248b9e35a45a1c4a3d5f6dc8ec6f2a45db3ca766f4fb"
TAR="f2b0a5b4e136ace71c6bc6878848e73f58f4a75d8ab137c5d4adfc7db5a819ea"
NATIVE="014501c776ffd0e1b8e7fc6092642965309928c83ad01d2ae184e48ec1ec9e3c"
SHIM="1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9"
GUIDE="e8e4bc2a31c7cd175e9dc7205f7466e98380f22c4810acd5d6a0366d2b9555ba"
RELEASE="be6036e3dc05802281a60ce799db7b1eb06b228bafe0c25dc57dd583f575554b"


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
    assert len(names)==321 and "toolkit.tar" in names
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
    print("PASS 321/321",REV,TREE,PARENT,"base",BASE)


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
    fx.unpack=unpack
    bare.subprocess=PreserveModes()
    validate(ROOT/"toolkit")
    frozen_run.OUT=harness.QA/"comparison/final-32cf07a1.json"
    mode=sys.argv[1]
    if mode in ("check","dedicated"):
        frozen_run.FrozenBench=Untimed if mode=="check" else Dedicated
        frozen_run.run(mode=="dedicated")
        if mode=="dedicated":
            subprocess.run([sys.executable,"-IB",harness.QA/"comparison/score.py",frozen_run.OUT],check=True)
        return 0
    harness.audit()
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
        import backfill
        return bare.exercise(fx,getattr(backfill,mode))
    if mode in ("topics","newline","boundaries","copied"):
        from qa9d71 import cases as scenarios
        return bare.exercise(fx,getattr(scenarios,mode))
    raise SystemExit("unknown suite")


if __name__=="__main__":
    raise SystemExit(main())
