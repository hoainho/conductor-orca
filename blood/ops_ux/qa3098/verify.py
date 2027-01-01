"""QA only. Reuse existing regression cases against the exact provisional archive."""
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

ROOT=Path("/private/tmp/cbuninstall.SgDvDvmf/frozen")
REV="3098341a59d2b6a2170088ad27839026aba8deac"
TREE="2133add669a9f1e54aa43879b2722523a1aa98ec"
PARENT="8e93b16ec3e8738db0c1bc6f26a0081738dfcb43"
BASE="844e5a0427026e605097df9c1ef7f3b1f6049fee"
SUM="948c1cdf76647764791af745f781a6850a997a48d1812021c5a030f4568707ca"
TAR="f31f9a90d3adcfb2e8f15a79aecd9422094cd0e04b459df5b51969b869e31f4c"
NATIVE="6d792a5b10b8d22dba3d781f64bf246581902037e2f18ac2a18fa2160b4abe67"
SHIM="1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9"
GUIDE="0140d8f060f0aadc1131bf24d281a54b87306ff712c42f86446aa9dcff06de4f"
RELEASE="deef1994f09ceac9c8183588006aa2e23688d8f91d4552b8f3341d2c17065b08"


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
    assert len(names)==312 and "toolkit.tar" in names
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
    print("PASS 312/312",REV,TREE,PARENT,"base",BASE)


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
    frozen_run.OUT=harness.QA/"comparison/final-3098341a.json"
    mode=sys.argv[1]
    if mode in ("check","dedicated"):
        frozen_run.FrozenBench=Untimed if mode=="check" else Dedicated
        frozen_run.run(mode=="dedicated")
        if mode=="dedicated":
            subprocess.run([sys.executable,"-IB",harness.QA/"comparison/score.py",frozen_run.OUT],check=True)
        return 0
    harness.audit()
    if mode in ("bare","upgraded"):
        return bare.exercise(fx,bare.run if mode=="bare" else bare.upgraded)
    if mode=="restore":
        import recovery
        life.run=recovery.run
        return fx.main(mode)
    if mode in ("protocol","queue","guide","negative","busy"):
        return fx.main(mode)
    if mode in ("origins","faults","newline","controls","boundaries"):
        import scenarios
        return bare.exercise(fx,getattr(scenarios,mode))
    raise SystemExit("unknown suite")


if __name__=="__main__":
    raise SystemExit(main())
