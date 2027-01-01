"""Offline build from v9 reference data and the pinned compiler archive."""
import hashlib
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0,str(HERE))
from build import BASE, SHA256

COMMANDS = ("report-check","policy-check")


def prepare(work):
    src = work / "src"
    shutil.copytree(HERE / "standalone",src,dirs_exist_ok=True)
    for file in ("scope.blood","findings.blood","decision.blood"):
        # Exports are FFI roots, not normal Blood-callable functions.
        lines = (HERE / "src" / file).read_text().splitlines(keepends=True)
        (src / file).write_text("".join(line for line in lines if not line.startswith("@export(")))
    (src / "lib").mkdir(exist_ok=True)
    for package,header,archive in [("libyaml","yaml.h","libyaml.a"),("pcre2","pcre2.h","libpcre2-8.a")]:
        prefix = Path("/opt/homebrew/opt") / package
        shutil.copyfile(prefix / "include" / header,src / header)
        shutil.copyfile(prefix / "lib" / archive,src / "lib" / archive)
    with (src / "data.blood").open("w") as stream:
        print("namespace conductor",file=stream)
        for name in ("worker-report","task-spec","profile","aliases","providers"):
            path = ROOT / "schemas" / (name+".schema.json")
            text = path.read_text().replace("$","$$")
            print(f'fn {name.replace("-","_")}_schema() -> str {{ {json.dumps(text,ensure_ascii=False)} }}',file=stream)
    return src


def build(archive):
    if subprocess.check_output(["git","-C",ROOT,"rev-parse","HEAD"],text=True).strip()!=BASE:
        sys.exit("Use the pinned v9 checkout")
    with archive.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=SHA256:
            sys.exit("Compiler archive mismatch")
    scratch = ROOT / ".scratch"
    scratch.mkdir(exist_ok=True)
    if scratch.is_symlink():
        sys.exit("Refusing symlinked scratch")
    work=Path(tempfile.mkdtemp(dir=scratch,prefix="standalone-"))
    for d in ("home","tmp","bin"):
        (work / d).mkdir()
    with tarfile.open(archive) as release:
        release.extractall(work / "compiler",filter="data")
    env=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),CLANG_MODULE_CACHE_PATH=str(work/"clang"),
             BLOOD_OFFLINE="1",PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    src=prepare(work)
    compiler=work/"compiler/blood"
    out=work/"bin"/COMMANDS[0]
    for args in [["--version"],["check"],["test"],["lint"],["build","conductor.main","--offline","--release","-o",out]]:
        subprocess.run([compiler,*args],cwd=src,env=env,stdout=sys.stderr,check=True)
    for name in COMMANDS[1:]:
        os.link(out,out.with_name(name))
    print(work)


if __name__=="__main__":
    build(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/".scratch/blood.tar.gz")
