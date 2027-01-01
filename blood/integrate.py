"""Assemble a standalone candidate with untouched v9 modules for reference tests only."""
from pathlib import Path
import os
import tempfile
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from standalone_build import ROOT, COMMANDS, BASE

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
    if not (ROOT/".scratch/blood.tar.gz").is_file():
        sys.exit("Stage the verified archive before this offline build")
    stage=Path(tempfile.mkdtemp(prefix="candidate-",dir=ROOT/".scratch"))
    candidate=stage/"toolkit"
    env=dict(HOME=str(stage),TMPDIR=str(stage),PATH="/usr/bin:/bin:/usr/sbin:/sbin",
             GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_ALLOW_PROTOCOL="file")
    subprocess.run(["git","clone","--no-local","--no-checkout","--single-branch","-q",ROOT,candidate],check=True,env=env)
    subprocess.run(["git","checkout","--detach","-q",BASE],cwd=candidate,check=True,env=env)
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
