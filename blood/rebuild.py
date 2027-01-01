"""Clean-room, offline Darwin rebuild. Only durable source, v9 Git and the verified release are inputs."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build import BASE, ROOT, SHA256


def rebuild(archive):
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream,"sha256").hexdigest()!=SHA256:
            sys.exit("wrong Blood compiler archive")
    scratch=ROOT/".scratch"
    if scratch.is_symlink():
        sys.exit("refusing symlinked scratch")
    scratch.mkdir(exist_ok=True)
    base=Path(tempfile.mkdtemp(prefix="rebuild-",dir=scratch))
    fresh=base/"source"
    env=dict(HOME=str(base),TMPDIR=str(base),PATH="/usr/bin:/bin:/usr/sbin:/sbin",
             GIT_ALLOW_PROTOCOL="file",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_OPTIONAL_LOCKS="0")
    subprocess.run(["git","clone","--no-local","-q","--no-checkout","--single-branch",ROOT,fresh],env=env,check=True)
    subprocess.run(["git","checkout","--detach","-q",BASE],cwd=fresh,env=env,check=True)
    assert not (fresh/".scratch").exists()
    for folder in ("blood","tests/compatibility"):
        shutil.copytree(ROOT/folder,fresh/folder,ignore=shutil.ignore_patterns("__pycache__","*.pyc","independent","vertical"))
    (fresh/".scratch").mkdir()
    shutil.copyfile(archive,fresh/".scratch/blood.tar.gz")
    def run(tool,*args):
        return Path(subprocess.check_output([sys.executable,"-IB",fresh/"blood"/tool,*args],
                                            cwd=fresh,env=env,text=True).strip())
    independent=run("standalone_build.py")
    candidate=run("integrate.py",independent)
    print(independent)
    print(candidate)


if __name__=="__main__":
    rebuild(Path(sys.argv[1]).resolve())
