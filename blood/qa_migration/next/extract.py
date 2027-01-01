import os, json, sys, tempfile, shutil, tarfile, subprocess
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
                  (m.isdir() or m.isfile() or (m.islnk() and m.linkname.startswith("toolkit/")
                   and ".." not in m.linkname.split("/"))),"member type")
        if pins["base_commit"] in ("32cf07a131a00e4d087d0f2dce284fbbb2ef9821",
                                    "fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a"):
            subprocess.run(["/usr/bin/tar","-xpf","toolkit.tar"],cwd=root,
                           env=dict(HOME=str(root),PATH="/usr/bin:/bin",TMPDIR=str(root)),check=True)
        else:
            tar.extractall(root,filter="data")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        kit,r=verified(Path(tmp),root/"toolkit",trusted,deps)
        count={"3098341a59d2b6a2170088ad27839026aba8deac":312,
               "9d712b80add528def0fa15ec51761e6c4a6ab5fb":316,
               "32cf07a131a00e4d087d0f2dce284fbbb2ef9821":321,
               "fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a":326}[pins["base_commit"]]
        check(r["verified"]["bundle_entries"]==count,"entries")
        parent=git(Path(tmp),"-C",kit,"show","-s","--format=%P","HEAD")
        check(parent==pins["parent"],"parent")
        r["parent"]=parent
        print(json.dumps(r,indent=2))
except BaseException:
    shutil.rmtree(root)
    raise
print(root,file=sys.stderr)
