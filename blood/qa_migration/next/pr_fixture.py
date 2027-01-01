"""Explicitly authorized anonymous read of only the sole public PR 10 fixture."""
import json
import os
from pathlib import Path
import sys
import shutil
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from support import QA
from public_pin import PR10, INSPECTED, public_clone
from run import git, check

if __name__=="__main__":
    os.umask(0o077)
    check(sys.argv[1:]==["--anonymous-pr10"],"explicit public fixture permission required")
    root=Path(tempfile.mkdtemp(dir="/private/tmp",prefix="qamig-pr-"))
    try:
        for sub in ("tmp","home"):
            (root/sub).mkdir()
        src=public_clone(root)
        commit=git(root,"-C",src,"rev-parse","HEAD")
        tree=git(root,"-C",src,"rev-parse","HEAD^{tree}")
        check(commit==PR10 and tree=="c3ed2d7f9bac3911c1d751c38b0bc50518f9913b","unexpected PR pin")
        for path,expected in INSPECTED.items():
            check(git(root,"-C",src,"rev-parse",commit+":"+path)==expected,"unreviewed blob "+path)
        print(json.dumps(dict(commit=commit,tree=tree,checked=INSPECTED,mode="anonymous HTTPS no checkout"),indent=2))
        print(src,file=sys.stderr)
    except BaseException:
        shutil.rmtree(root)
        raise
