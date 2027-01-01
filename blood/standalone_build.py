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

COMMANDS = ("report-check","policy-check","new-profile","alias-guard","install-pre-push","quota-alert","pick","ledger-append","reserve-override","jev-ask","ledger-span","observer-scan","session-report","observer-check","install-claude-hooks","report-glue","model-route","observer-run","conductor-install","quota-gate","route-decision","disk-gc","dispatch","context-pack")


def prepare(work):
    src = work / "src"
    shutil.copytree(HERE / "standalone",src,dirs_exist_ok=True)
    shutil.copyfile(HERE/"ops_ux/ops_status.blood",src/"ops_status.blood")
    for file in (HERE/"memory").glob("*.blood"):
        shutil.copyfile(file,src/file.name)
    for file in (HERE/"dispatch").glob("*.blood"):
        shutil.copyfile(file,src/file.name)
    for file in (HERE/"guard").glob("*.blood"):
        if file.name!="driver.blood":
            shutil.copyfile(file,src/file.name)
    shutil.copyfile(HERE/"receipts/receipt_storage.blood",src/"receipt_storage.blood")
    for file in ("scope.blood","findings.blood","local.blood"):
        # Exports are FFI roots, not normal Blood-callable functions.
        lines = (HERE / "src" / file).read_text().splitlines(keepends=True)
        if file == "local.blood":
            lines = [lines[0], *lines[lines.index(next(line for line in lines if line.startswith("priv fn host_end"))):]]
            lines = lines[:next(i for i,line in enumerate(lines) if line.startswith("test "))]
        (src / file).write_text("".join(line.removeprefix("pub ") for line in lines if not line.startswith("@export(")))
    (src / "lib").mkdir(exist_ok=True)
    for package,header,archive in [("libyaml","yaml.h","libyaml.a"),("pcre2","pcre2.h","libpcre2-8.a")]:
        prefix = Path("/opt/homebrew/opt") / package
        shutil.copyfile(prefix / "include" / header,src / header)
        shutil.copyfile(prefix / "lib" / archive,src / "lib" / archive)
    with (src / "data.blood").open("w") as stream:
        print("namespace conductor",file=stream)
        from glue_data import export
        export(stream)
        for name in ("worker-report","task-spec","profile","aliases","providers","ledger-line","install-manifest"):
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
    (work/"config").mkdir()
    shutil.copy2(ROOT/"config/routing-rules.json",work/"config/routing-rules.json")
    shutil.copy2(ROOT/"config/protected-worktrees.txt",work/"config/protected-worktrees.txt")
    shutil.copy2(ROOT/"config/retention.json",work/"config/retention.json")
    (work/"ops/observability").mkdir(parents=True)
    shutil.copyfile(ROOT/"ops/observability/omp-telemetry-on.yml",work/"ops/observability/omp-telemetry-on.yml")
    src=prepare(work)
    compiler=work/"compiler/blood"
    out=work/"bin"/COMMANDS[0]
    for args in [["--version"],["check"],["test"],["lint"],["build","conductor.main","--offline","--release","-o",out]]:
        subprocess.run([compiler,*args],cwd=src,env=env,stdout=sys.stderr,check=True)
    for name in (*COMMANDS[1:],"launch"):
        os.link(out,out.with_name(name))
    (work/"hooks/claude-code").mkdir(parents=True)
    os.link(out,work/"hooks/claude-code/conductor-guard")
    (work/"libexec").mkdir()
    os.link(out,work/"libexec/conductor-memory")
    print(work)


if __name__=="__main__":
    build(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/".scratch/blood.tar.gz")
