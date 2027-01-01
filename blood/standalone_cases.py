"""Paired process comparisons. No Python installation is readable by the Blood child."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tests/compatibility"),str(ROOT/"blood")]
import run as fixture
import git_cases
from standalone_build import COMMANDS

class Standalone:
    def __init__(self,work,base):
        self.base=base
        self.bin=base/"bin"
        self.bin.mkdir()
        for name in COMMANDS:
            shutil.copyfile(work/"bin"/name,self.bin/name)
            (self.bin/name).chmod(0o755)
            dependencies=subprocess.check_output(["otool","-L",self.bin/name],text=True)
            assert "python" not in dependencies.lower()
        (self.bin/"git").symlink_to("/usr/bin/git")
        self.profile='''(version 1)(allow default)
            (deny network*)
            (deny file-write*)
            (allow file-write* (literal "/dev/null"))
            (deny file-read* (subpath "/Users") (subpath "/Library/Frameworks/Python.framework")
                  (regex #"[Pp]ython") (regex #"\\.py[co]$"))
            (deny process-exec (regex #"[Pp]ython") (subpath "/Applications/Orca.app"))'''
        for program in (sys.executable,"/usr/bin/python3"):
            result=subprocess.run(["/usr/bin/sandbox-exec","-p",self.profile,program,"-I","-S","-c","pass"],
                                  cwd=base,env={"PATH":str(self.bin)},capture_output=True)
            assert result.returncode and b"permitted" in result.stderr,result
        print("no Python child or runtime library access, no network, bin links",dependencies.splitlines()[1:])

    def __call__(self,home,env,argv,write=False):
        profile=self.profile
        if write:
            profile+=f'(allow file-write* (subpath {json.dumps(str(home))}))'
        return subprocess.run(["/usr/bin/sandbox-exec","-p",profile,self.bin/argv[0],*argv[1:]],
                    cwd=home,env=dict(env,PATH=str(self.bin)),capture_output=True,stdin=subprocess.DEVNULL,timeout=15)


def reference(home,env,argv):
    return subprocess.run([sys.executable,"-I","-B",ROOT/"bin"/argv[0],*argv[1:]],cwd=home,env=env,
                          capture_output=True,stdin=subprocess.DEVNULL,timeout=15)


def compare(home,env,runner,args):
    before=fixture.snapshot(home)
    a=reference(home,env,args)
    after=fixture.snapshot(home)
    assert after==before,args
    b=runner(home,env,args)
    assert fixture.snapshot(home)==after,args
    for key in ("stderr","stdout","returncode"):
        x,y=getattr(a,key),getattr(b,key)
        assert x==y,(args,key,x,y)
    return a


def exercise(runner,home):
    env=fixture.setup(home)
    env["COLUMNS"]="160"
    for name in COMMANDS:
        for args in [["--help"],["--fixture-invalid-option"]]:
            compare(home,env,runner,[name,*args])
    for args in [[],["--json"],["--j"]]: compare(home,env,runner,["policy-check",*args])
    expected=json.loads((fixture.HERE/"expected.json").read_text())
    hits=0
    for label,row in expected.items():
        if row["argv"][0]!="report-check":continue
        r=compare(home,env,runner,row["argv"])
        assert (r.returncode,r.stdout.decode(),r.stderr.decode())==(row["exit"],row["stdout"],row["stderr"]),label
        hits+=1
    print("frozen report observations",hits)
    assert hits==13
    git_cases.exercise(None,runner)


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="standalone ",dir="/private/tmp") as tmp:
        base=Path(tmp)
        home=base/"case"
        home.mkdir()
        exercise(Standalone(Path(sys.argv[1]).resolve(),base),home)
