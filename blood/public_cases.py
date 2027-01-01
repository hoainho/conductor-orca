"""Replay the full no-Python suite through the public integrated shell launchers."""
import filecmp
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from standalone_cases import COMMANDS, Standalone, exercise


def public(work, candidate):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="public suite ", dir="/private/tmp") as tmp:
        base=Path(tmp)
        home=base/"case"
        home.mkdir()
        runner=Standalone(work,base)
        bins=base/"native-bin"
        bins.mkdir()
        for name in COMMANDS:
            path=runner.bin/name
            assert filecmp.cmp(candidate/"native-bin"/name,path,shallow=False),name
            path.rename(bins/name)
            shutil.copy2(candidate/"bin"/name,path)
        shutil.copytree(work/"config",base/"config")
        exercise(runner,home)


if __name__=="__main__":
    public(*(Path(p).resolve() for p in sys.argv[1:]))
