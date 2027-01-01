"""Run only the installer fixture's init/add/commit in private clones, varying packaged content."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from maintenance import observe, ROOT


def controls(candidate):
    result={}
    with tempfile.TemporaryDirectory(prefix="object controls ") as name:
        base=Path(name)
        repo=base/"toolkit"
        env=dict(HOME=name,TMPDIR=name,PATH="/usr/bin:/bin",GIT_CONFIG_NOSYSTEM="1",
                 GIT_CONFIG_GLOBAL="/dev/null",GIT_ALLOW_PROTOCOL="file")
        subprocess.run(["git","clone","--no-local","--single-branch","-q",ROOT,repo],check=True,env=env)
        for label,src in [("v9",None),("plus-extension","conductor_orca/_native.abi3.so"),
                          ("plus-mixed","native-bin/pick"),("plus-independent","native-bin/report-check")]:
            if src: shutil.copyfile(candidate/src,repo/"inert")
            result[label]=observe(repo,False)
        packaged=base/"packaged"
        shutil.copytree(candidate,packaged,ignore=shutil.ignore_patterns(".git","__pycache__"))
        shutil.rmtree(packaged/"native-bin")
        result["without-executables"]=observe(packaged,False)
        (packaged/"conductor_orca/_native.abi3.so").unlink()
        result["without-extension-either"]=observe(packaged,False)
        (repo/"inert").unlink()
        shutil.copyfile(candidate/"conductor_orca/glue.py",repo/"inert")
        result["v9-plus-inert-glue"]=observe(repo,False)
        (repo/"inert").unlink()
        for folder in ("bin","hooks","conductor_orca"):
            shutil.rmtree(packaged/folder)
            shutil.copytree(repo/folder,packaged/folder)
            result["restored-"+folder]=observe(packaged,False)
        for folder in ("native-bin","bin","conductor_orca","hooks"):
            if (repo/folder).exists(): shutil.rmtree(repo/folder)
            shutil.copytree(candidate/folder,repo/folder)
            result["added-"+folder]=observe(repo,False)
        shutil.copyfile(ROOT/"conductor_orca/glue.py",repo/"conductor_orca/glue.py")
        result["v9-glue-only-restored"]=observe(repo,False)
    return result


if __name__=="__main__":
    os.umask(0o077)
    print(json.dumps(controls(Path(sys.argv[1]).resolve()),indent=2))
