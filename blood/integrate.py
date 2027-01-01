"""Stage a clean main-based checkout with compiled commands and portable rules."""
from pathlib import Path
import os
import tempfile
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from standalone_build import ROOT, COMMANDS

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


def install_guide(candidate):
    guide=candidate/"docs/blood-upgrade.md"
    shutil.copyfile(HERE/"upgrade/guide.md",guide)
    for name in ("AGENTS.md","README.md","docs/install.md"):
        p=candidate/name
        link="blood-upgrade.md" if name.startswith("docs/") else "docs/blood-upgrade.md"
        p.write_text(f"> **Blood package** — [Required local NanoBrain setup and recovery]({link}). Run `bin/conductor-install --help-management`. Use separate checkouts for `--upgrade-from` and `--rollback-to`. The Python recipe below is historical.\n\n"+p.read_text())


def assemble(work):
    if not (work/"bin"/COMMANDS[0]).is_file():
        sys.exit("Supply the standalone build directory")
    scratch=ROOT/".scratch"
    if scratch.is_symlink() or not scratch.is_dir():
        sys.exit("Missing or unsafe build directory")
    stage=Path(tempfile.mkdtemp(prefix="candidate-",dir=scratch))
    candidate=stage/"toolkit"
    env=dict(HOME=str(stage),TMPDIR=str(stage),PATH="/usr/bin:/bin:/usr/sbin:/sbin",
             GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_ALLOW_PROTOCOL="file")
    subprocess.run(["git","clone","--no-local","--no-checkout","--single-branch","-q",ROOT,candidate],check=True,env=env)
    subprocess.run(["git","checkout","--detach","-q","HEAD"],cwd=candidate,check=True,env=env)
    # Only a new, private staging clone is modified. A checkout carrying
    # operator policy is never packaged into another user's toolkit.
    for rel in ("config/routing-rules.json","config/retention.json","config/protected-worktrees.txt",
                "ops/observability/omp-telemetry-on.yml"):
        target=candidate/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        source=HERE/"portable"/rel
        if target.exists() and source.read_bytes()!=target.read_bytes():
            sys.exit("Refusing to package nonportable policy. Use the clean main integration checkout.")
        if not target.exists():shutil.copyfile(source,target)
    (candidate/"hooks/claude-code").mkdir(parents=True,exist_ok=True)
    (candidate/"native-bin").mkdir()
    (candidate/"libexec").mkdir()
    for name in COMMANDS:
        dst=candidate/"native-bin"/name
        if name==COMMANDS[0]:
            shutil.copy2(work/"bin"/name,dst)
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
    assert source.count(old)==1
    installer.write_text(source.replace(old,'exec "$D/../toolkit/conductor_orca/launch"'))
    install_guide(candidate)
    print(candidate)


if __name__=="__main__":
    assemble(Path(sys.argv[1]).resolve())
