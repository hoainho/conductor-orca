"""Build a disposable macOS arm64 candidate from the pinned v9 tree."""
import hashlib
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


def main():
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        sys.exit("This pin is for Darwin arm64")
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
    print(candidate)


if __name__ == "__main__":
    main()
