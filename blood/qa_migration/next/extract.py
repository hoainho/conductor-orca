import os, json, sys, tempfile, shutil, tarfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from support import verified, digest, check, git
src, deps, trusted = [Path(a).resolve(strict=True) for a in sys.argv[1:]]
pins=json.loads(trusted.read_bytes())["release"]
os.umask(0o077)
root=Path(tempfile.mkdtemp(dir="/private/tmp",prefix="qamig-release-"))
try:
    for name,key in (("toolkit.tar","archive_sha256"),("SHA256SUMS","manifest_sha256")):
        shutil.copyfile(src/name,root/name)
        check(digest(root/name)==pins[key],"wrong "+name)
    with tarfile.open(root/"toolkit.tar") as tar:
        for m in tar:
            check(m.name.split("/")[0]=="toolkit" and ".." not in m.name.split("/") and
                  (m.isdir() or m.isfile() or m.islnk()),"member type")
        tar.extractall(root,filter="data")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        kit,r=verified(Path(tmp),root/"toolkit",trusted,deps)
        check(r["verified"]["bundle_entries"]==312,"entries")
        parent=git(Path(tmp),"-C",kit,"show","-s","--format=%P","HEAD")
        check(parent==pins["parent"],"parent")
        r["parent"]=parent
        print(json.dumps(r,indent=2))
except BaseException:
    shutil.rmtree(root)
    raise
print(root,file=sys.stderr)
