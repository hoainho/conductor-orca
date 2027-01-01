"""Assemble a new disposable candidate from independent and remaining mixed tools."""
from pathlib import Path
import os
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


def assemble(work):
    if not (ROOT/".scratch/blood.tar.gz").is_file():
        sys.exit("Stage the verified archive before this offline build")
    candidate=Path(subprocess.check_output([sys.executable,"-IB",HERE/"build.py"],text=True).strip())
    assert candidate.parent.parent==ROOT/".scratch"
    # Bind the required Blood depth adapter at module load, once. No
    # late import in each JSON group check, no second implementation.
    glue=candidate/"conductor_orca/glue.py"
    src=glue.read_text()
    adapter="    from . import _blood\n    return _blood.depth(raw, limit)"
    assert src.count(adapter)==1
    glue.write_text(src.replace("import tempfile\n", "import tempfile\nfrom ._blood import depth as _depth\n", 1)
                    .replace(adapter, "    return _depth(raw, limit)"))
    for name in COMMANDS:
        dst=candidate/"native-bin"/name
        dst.unlink()
        if name==COMMANDS[0]:
            shutil.copy2(work/"bin"/name,dst)
        else:
            os.link(dst.parent/COMMANDS[0],dst)
    os.link(candidate/"native-bin"/COMMANDS[0],candidate/"hooks/claude-code/conductor-guard")
    for name in COMMANDS:
        (candidate/"bin"/name).write_text(LAUNCH)
    os.link(candidate/"native-bin"/COMMANDS[0],candidate/"conductor_orca/launch")
    # Generator and integrity checks share the one immutable wrapper template.
    # The interpreter is still needed by the installer itself at this stage.
    installer=candidate/"conductor_orca/install.py"
    source=installer.read_text()
    old='exec python3 -B "$D/../toolkit/conductor_orca/launch.py"'
    assert source.count(old)==1
    installer.write_text(source.replace(old,'exec "$D/../toolkit/conductor_orca/launch"'))
    print(candidate)


if __name__=="__main__":
    assemble(Path(sys.argv[1]).resolve())
