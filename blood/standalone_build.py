"""Offline build from portable declarative inputs and a pinned compiler archive."""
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
BASE = "39f3e3b432c0abaca352bc638798f39101717fdb"
SHA256 = "f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86"

COMMANDS = ("report-check","policy-check","new-profile","alias-guard","install-pre-push","quota-alert","pick","ledger-append","reserve-override","jev-ask","ledger-span","observer-scan","session-report","observer-check","install-claude-hooks","report-glue","model-route","observer-run","conductor-install","quota-gate","route-decision","disk-gc","dispatch","context-pack")


NATIVE_SHA256={
    "yaml.h":"d5393735cb0a7f3affe718f68906f382fa98697d902f19f28b36041f96715129",
    "libyaml.a":"8a4f5d5e1fb666837ef1913d12efcc8abcb858e11b34f437e641887413dabd7a",
    "pcre2.h":"f8c5187bc3abd8e0478bf29e812355b3e3b2c6bfdaa4d7c4c044ac7ddac8636f",
    "libpcre2-8.a":"37e295c6b047ed5b580783a2f9ada7158cfe88d15f583c2294c98bf85309c62d",
}


def prepare(work, checkout):
    here = checkout / "blood"
    src = work / "src"
    shutil.copytree(here / "standalone",src,dirs_exist_ok=True)
    shutil.copyfile(here/"ops_ux/ops_status.blood",src/"ops_status.blood")
    for file in (here/"memory").glob("*.blood"):
        shutil.copyfile(file,src/file.name)
    for file in (here/"dispatch").glob("*.blood"):
        shutil.copyfile(file,src/file.name)
    for file in (here/"guard").glob("*.blood"):
        if file.name!="driver.blood":
            shutil.copyfile(file,src/file.name)
    shutil.copyfile(here/"receipts/receipt_storage.blood",src/"receipt_storage.blood")
    for file in ("scope.blood","findings.blood","local.blood"):
        # Exports are FFI roots, not normal Blood-callable functions.
        lines = (here / "src" / file).read_text().splitlines(keepends=True)
        if file == "local.blood":
            lines = [lines[0], *lines[lines.index(next(line for line in lines if line.startswith("priv fn host_end"))):]]
            lines = lines[:next(i for i,line in enumerate(lines) if line.startswith("test "))]
        (src / file).write_text("".join(line.removeprefix("pub ") for line in lines if not line.startswith("@export(")))
    (src / "lib").mkdir(exist_ok=True)
    for package,header,archive in [("libyaml","yaml.h","libyaml.a"),("pcre2","pcre2.h","libpcre2-8.a")]:
        prefix = Path(os.environ.get("BLOOD_NATIVE_PREFIX","/opt/homebrew/opt")) / package
        for original,dest in ((prefix/"include"/header,src/header),(prefix/"lib"/archive,src/"lib"/archive)):
            shutil.copyfile(original,dest)
            if hashlib.sha256(dest.read_bytes()).hexdigest()!=NATIVE_SHA256[dest.name]:
                sys.exit(f"Unverified native dependency {dest.name}. See blood/BUILD.md.")
    # Static bridge for installed-only asynchronous system Translation APIs.
    env=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),CLANG_MODULE_CACHE_PATH=str(work/"clang"),
             SWIFT_MODULE_CACHE_PATH=str(work/"clang"),PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    subprocess.run(["/usr/bin/swiftc","-parse-as-library","-O","-target","arm64-apple-macosx15.0",
                    "-emit-object",here/"upgrade/TranslationBinding.swift","-o",work/"translation.o"],env=env,check=True)
    subprocess.run(["/usr/bin/libtool","-static","-o",src/"lib/libtranslate.a",work/"translation.o"],env=env,check=True)
    with (src / "data.blood").open("w") as stream:
        print("namespace conductor",file=stream)
        params=json.loads((here/"portable/glue.json").read_text())
        literal=json.dumps(json.dumps(params,ensure_ascii=False),ensure_ascii=False).replace("$","$$")
        print(f"fn glue_constants() -> std.json.Value {{ parsed({literal}) }}",file=stream)
        for name in ("worker-report","task-spec","profile","aliases","providers","ledger-line","install-manifest"):
            root = here/"portable" if name in ("ledger-line","profile") else checkout
            path = root / "schemas" / (name+".schema.json")
            text = path.read_text().replace("$","$$")
            print(f'fn {name.replace("-","_")}_schema() -> str {{ {json.dumps(text,ensure_ascii=False)} }}',file=stream)
    return src


def build(archive, checkout=ROOT, scratch=None):
    here = checkout / "blood"
    scratch = scratch or ROOT / ".scratch"
    scratch.mkdir(exist_ok=True)
    if scratch.is_symlink():
        sys.exit("Refusing symlinked scratch")
    work=Path(tempfile.mkdtemp(dir=scratch,prefix="standalone-"))
    for d in ("home","tmp","bin"):
        (work / d).mkdir()
    # Hash and unpack the same private copy, even if the caller replaces the archive.
    pinned = work / "compiler.tar.gz"
    shutil.copyfile(archive, pinned)
    with pinned.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SHA256:
            sys.exit("Compiler archive mismatch")
        f.seek(0)
        with tarfile.open(fileobj=f) as release:
            release.extractall(work / "compiler", filter="data")
    pinned.unlink()
    env=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),CLANG_MODULE_CACHE_PATH=str(work/"clang"),
             BLOOD_OFFLINE="1",PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    for name in ("config","ops"):
        shutil.copytree(here/"portable"/name,work/name)
    src=prepare(work, checkout)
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
    return work


if __name__=="__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/".scratch/blood.tar.gz"))
