"""Replay original assertions after accounting for the reviewed launcher line and its digest."""
import hashlib
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
import install_cases
sys.path.insert(0,str(install_cases.ROOT))
from conductor_orca.install import TOOLS, _wrapper

raw_snapshot=install_cases.snapshot
old=b'exec python3 -B "$D/../toolkit/conductor_orca/launch.py"'
new=b'exec "$D/../toolkit/conductor_orca/launch"'
verified=set()


def digest(data):
    return hashlib.sha256(data).hexdigest().encode()


def controlled(project):
    tree=raw_snapshot(project)
    manifest=".conductor-orca/manifest.json"
    if manifest not in tree:
        return tree
    mode,body=tree[manifest]
    for name in TOOLS:
        path=".conductor-orca/bin/"+name
        original=_wrapper(name)
        assert original.count(old)==1
        native=original.replace(old,new)
        if path in tree and tree[path][1].startswith(native):
            assert digest(native) in body
            perm,value=tree[path]
            tree[path]=perm,original+value[len(native):]
            verified.add(name)
        body=body.replace(digest(native),digest(original))
    tree[manifest]=mode,body
    return tree


if __name__=="__main__":
    os.umask(0o077)
    install_cases.snapshot=controlled
    install_cases.main(Path(sys.argv[1]).resolve())
    assert verified==set(TOOLS)
    print("Verified exact native wrapper template and manifest digest",sorted(verified))
