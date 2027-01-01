"""Build a disposable macOS arm64 candidate from the pinned v9 tree."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BASE = "39f3e3b432c0abaca352bc638798f39101717fdb"
VERSION = "0.0.29"
SHA256 = "f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86"
URL = f"https://github.com/anomalyco/blood/releases/download/v{VERSION}/blood-{VERSION}-macos-arm64.tar.gz"
NATIVE = ("report-check", "pick", "policy-check", "new-profile", "alias-guard",
          "quota-gate", "quota-alert", "model-route", "ledger-append",
          "jev-ask",
          "report-glue",
          "context-pack",
          "ledger-span",
          "observer-run",
          "observer-check",
          "observer-scan",
          "dispatch",
          "reserve-override",
          "conductor-install",
          "disk-gc",
          "session-report",
          "install-pre-push",
          "install-claude-hooks",
          "route-decision")


def build_executable(work, candidate, compiler, env):
    """Link a Blood main against this host's libpython for in-process services."""
    project = work / "command"
    shutil.copytree(HERE / "src", project)
    shutil.copytree(HERE / "native", project, dirs_exist_ok=True)
    shutil.copy2(HERE / "event.h", project)
    headers = Path(sysconfig.get_path("include")) / "Python.h"
    library = Path(sysconfig.get_config_var("LIBDIR")) / "libpython3.12.dylib"
    (project / "lib").mkdir()
    shutil.copyfile(library, project / "lib" / library.name)
    (project / "python_install.h").write_text(
        f"#define PYTHON_PROGRAM {json.dumps(sys.executable)}\n#include {json.dumps(str(headers))}\n")
    outputs = candidate / "native-bin"
    outputs.mkdir()
    binary = outputs / NATIVE[0]
    for args in (["check"], ["lint"], ["build", "conductor.main", "--release", "--offline", "-o", binary]):
        subprocess.run([compiler, *args], cwd=project, env=env, stdout=sys.stderr, check=True)
    for name in NATIVE[1:]:
        os.link(binary, outputs / name)
    # Direct execution enters Blood. Existing python -I and runpy callers
    # parse the shell prologue as a docstring and use the module ABI.
    launcher = (HERE / "native/launcher.in").read_text()
    for name in NATIVE:
        script = candidate / "bin" / name
        shebang, body = script.read_text().split("\n", 1)
        if shebang != "#!/usr/bin/env python3":
            sys.exit(f"unexpected v9 launcher for {name}")
        script.write_text(launcher.replace("@COMMAND@", name) + body)


def main():
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        sys.exit("This pin is for Darwin arm64")
    if sys.version_info[:2] != (3, 12):
        sys.exit("The executable currently embeds CPython 3.12")
    scratch = ROOT / ".scratch"
    scratch.mkdir(exist_ok=True)
    if scratch.is_symlink():
        sys.exit("Refusing symlinked scratch directory")
    archive = scratch / "blood.tar.gz"
    if not archive.exists():
        with tempfile.TemporaryDirectory(dir=scratch) as staging:
            received = Path(staging) / "release.tgz"
            subprocess.run(["/usr/bin/curl", "-qfsSL", "--proto", "=https", "--max-time", "180",
                            URL, "-o", received], check=True)
            with received.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
                    sys.exit("Download digest mismatch")
            received.rename(archive)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            sys.exit("Archive digest mismatch")
    work = Path(tempfile.mkdtemp(prefix="candidate-", dir=scratch))
    candidate = work / "toolkit"
    project = work / "src"
    shutil.copytree(HERE / "src", project)
    for folder in ("tmp", "home"):
        (work / folder).mkdir()
    env = dict(HOME=str(work / "home"), TMPDIR=str(work / "tmp"), PATH="/usr/bin:/bin:/usr/sbin:/sbin",
               BLOOD_OFFLINE="1", GIT_OPTIONAL_LOCKS="0", CLANG_MODULE_CACHE_PATH=str(work / "clang"))
    with tarfile.open(archive) as package:
        package.extractall(work / "compiler", filter="data")
    compiler = work / "compiler/blood"
    for argv in (["--version"], ["check"], ["test"], ["lint"],
                 ["build", "conductor", "--release", "--offline", "--emit", "staticlib",
                  "--emit-header", str(work / "abi.h"), "-o", str(work / "libconductor.a")]):
        subprocess.run([compiler, *argv], cwd=project, env=env, stdout=sys.stderr, check=True)
    # The installer requires its own Git metadata. No registered worktree or
    # shared .git directory, no hook from the operational checkout.
    subprocess.run(["git", "clone", "-q", "--no-local", "--no-checkout", "--single-branch",
                    str(ROOT), candidate], env=env, check=True)
    subprocess.run(["git", "checkout", "-q", "--detach", BASE], cwd=candidate, env=env, check=True)
    subprocess.run(["git", "apply", "--no-index", "--whitespace=error", HERE / "adapter.patch"],
                   cwd=candidate, env=env, check=True)
    target = candidate / "conductor_orca"
    shutil.copytree(HERE / "overlay", target, dirs_exist_ok=True)
    subprocess.run(["clang", "-O2", "-Wall", "-Werror", "-bundle", "-undefined", "dynamic_lookup",
                    "-I", sysconfig.get_path("include"), "-I", work, HERE / "bridge.c", work / "libconductor.a",
                    "-o", target / "_native.abi3.so"], env=env, check=True)
    build_executable(work, candidate, compiler, env)
    print(candidate)


if __name__ == "__main__":
    main()
