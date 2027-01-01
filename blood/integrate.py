"""Stage a clean main-based checkout with compiled commands and portable rules."""
from pathlib import Path
import hashlib
import json
import os
import tempfile
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from standalone_build import ROOT, COMMANDS, NATIVE_SHA256, SHA256, build

# Explicit Python invocations (including existing installer runpy consumers)
# execute exactly the same program. No fallback to an older implementation.
LAUNCH = '''#!/bin/sh
""":"
p="$0"
if [ -L "$p" ]; then p=$(/bin/realpath "$p") || exit 3; fi
exec "${p%/*}/../native-bin/${p##*/}" "$@"
":"""
import os, sys
path = os.path.realpath(__file__)
program = os.path.join(os.path.dirname(os.path.dirname(path)), "native-bin", os.path.basename(path))
os.execv(program, [program, *sys.argv[1:]])
'''


def install_guide(candidate, source=HERE):
    guide=candidate/"docs/blood-upgrade.md"
    shutil.copyfile(source/"upgrade/guide.md",guide)
    for name in ("AGENTS.md","README.md","docs/install.md"):
        p=candidate/name
        link="blood-upgrade.md" if name.startswith("docs/") else "docs/blood-upgrade.md"
        p.write_text(f"> **Blood package** — [Required local NanoBrain setup and recovery]({link}). Run `bin/conductor-install --help-management`. Use separate checkouts for `--upgrade-from` and `--rollback-to`. The Python recipe below is historical.\n\n"+p.read_text())


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def git(root, *args):
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", GIT_NO_REPLACE_OBJECTS="1",
               GIT_OPTIONAL_LOCKS="0")
    return subprocess.check_output(["git", "-C", root, *args], env=env, text=True).strip()


def source_identity(root):
    if not (root / ".git").is_dir() or (root / ".git").is_symlink():
        sys.exit("Use a dedicated Git clone")
    return git(root, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()


def payload(root):
    files = {}
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if rel.parts[0] == ".git":
            continue
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            sys.exit(f"Unexpected package entry: {rel}")
        if p.is_file():
            files[str(rel)] = (digest(p), p.stat().st_mode & 0o111)
    return files


def compare(kit, rebuilt):
    # Recompute from the trusted source clone before executing any package code.
    if source_identity(kit) != source_identity(rebuilt):
        sys.exit("Package source commit or tree mismatch")
    expected, actual = payload(rebuilt), payload(kit)
    if expected != actual:
        changed = sorted(k for k in expected.keys() | actual.keys() if expected.get(k) != actual.get(k))
        sys.exit("Package differs from clean rebuild: " + ", ".join(changed[:8]))


def assemble(archive, stage):
    if not archive.is_file():
        sys.exit("Supply the pinned compiler archive. Prebuilt directories are not accepted.")
    head, tree = source_identity(ROOT)
    if git(ROOT, "status", "--porcelain", "--untracked-files=all"):
        sys.exit("Use a clean committed source clone")
    candidate = stage / "toolkit"
    git(ROOT, "-c", "advice.detachedHead=false", "clone", "-q", "--no-local",
        "--no-tags", "--revision=" + head, ROOT, candidate)
    if source_identity(candidate) != [head, tree]:
        sys.exit("Source changed during assembly")
    # Generate native code and overlays from this exact private checkout.
    with tempfile.TemporaryDirectory(dir=stage) as scratch:
        work = build(archive, candidate, Path(scratch))
        native = work / "bin" / COMMANDS[0]
        native_hash = digest(native)
        overlay(candidate, native)
    for rel in [*("native-bin/" + name for name in COMMANDS), "conductor_orca/launch",
                "libexec/conductor-memory", "hooks/claude-code/conductor-guard"]:
        if digest(candidate / rel) != native_hash:
            sys.exit(f"Native identity mismatch: {rel}")
    record = dict(schema_version=1, commit=head, tree=tree, compiler_archive_sha256=SHA256,
                  dependencies_sha256=NATIVE_SHA256, profile="conductor.main --offline --release",
                  executable_sha256=native_hash, shim_sha256=digest(candidate / "bin/conductor-install"),
                  guide_sha256=digest(candidate / "docs/blood-upgrade.md"))
    (candidate / "blood-release.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    return candidate


def overlay(candidate, native):
    # Only a new, private staging clone is modified. A checkout carrying
    # operator policy is never packaged into another user's toolkit.
    for rel in ("config/routing-rules.json","config/retention.json","config/protected-worktrees.txt",
                "ops/observability/omp-telemetry-on.yml"):
        target=candidate/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        source=candidate/"blood/portable"/rel
        if target.exists() and source.read_bytes()!=target.read_bytes():
            sys.exit("Refusing to package nonportable policy. Use the clean main integration checkout.")
        if not target.exists():shutil.copyfile(source,target)
    (candidate/"hooks/claude-code").mkdir(parents=True,exist_ok=True)
    (candidate/"native-bin").mkdir()
    (candidate/"libexec").mkdir()
    for name in COMMANDS:
        dst=candidate/"native-bin"/name
        if name==COMMANDS[0]:
            shutil.copy2(native,dst)
        else:
            os.link(dst.parent/COMMANDS[0],dst)
    os.link(candidate/"native-bin"/COMMANDS[0],candidate/"hooks/claude-code/conductor-guard")
    for name in COMMANDS:
        (candidate/"bin"/name).write_text(LAUNCH)
        (candidate/"bin"/name).chmod(0o755)
    os.link(candidate/"native-bin"/COMMANDS[0],candidate/"conductor_orca/launch")
    os.link(candidate/"native-bin"/COMMANDS[0],candidate/"libexec/conductor-memory")
    # Explicit v9 Python installer tests must use the same wrapper template.
    installer=candidate/"conductor_orca/install.py"
    source=installer.read_text()
    old='exec python3 -B "$D/../toolkit/conductor_orca/launch.py"'
    if source.count(old) != 1:
        sys.exit("Unexpected installer launcher template")
    installer.write_text(source.replace(old,'exec "$D/../toolkit/conductor_orca/launch"'))
    install_guide(candidate, candidate / "blood")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        sys.exit("Usage: integrate.py COMPILER_ARCHIVE (prebuilt directories are not accepted)")
    scratch = ROOT / ".scratch"
    scratch.mkdir(mode=0o700, exist_ok=True)
    if scratch.is_symlink():
        sys.exit("Refusing symlinked scratch")
    with tempfile.TemporaryDirectory(dir=scratch, prefix="building-") as tmp:
        kit = assemble(Path(sys.argv[1]).resolve(), Path(tmp))
        dest = Path(tempfile.mkdtemp(dir=scratch, prefix="candidate-")) / "toolkit"
        kit.rename(dest)
        print(dest)
