"""Separate contract for future migration runs. Read trusted pins from outside the kit."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
QA = HERE.parent
sys.path.insert(0, str(QA))
from integrated import Witness
from package_check import verify_bundle
from private_service import digest, verify_dependencies
from run import PINS, check, git, mode, sha, tree, same


def verified(base, kit, trusted, deps):
    """Reject cross-build or unpinned inputs before running a staged program."""
    for sub in ("home", "tmp"):
        (base / sub).mkdir()
    info = json.loads(trusted.read_bytes())["release"]
    for key in ("base_commit", "git_tree", "main", "manifest_sha256", "archive_sha256",
                "installer_sha256", "provider_sha256", "shim_sha256", "guide_sha256",
                "release_record_sha256"):
        check(re.fullmatch("[0-9a-f]{40}" if key in ("base_commit","git_tree","main")
                           else "[0-9a-f]{64}", info[key]), "untrusted format " + key)
    check(info["main"] == PINS["main"], "unexpected main")
    check(info["provider_sha256"] == info["installer_sha256"], "wrong matching provider")
    check(digest(kit.parent / "toolkit.tar") == info["archive_sha256"], "wrong archive")
    identity = {}
    verify_bundle(kit, identity, info["manifest_sha256"])
    files = {}
    for path in kit.rglob("*"):
        check(not path.is_symlink() and (path.is_dir() or path.is_file()), "unexpected path")
        if path.is_file():
            files[str(path.relative_to(kit))] = (digest(path), mode(path))
    for path, key in (("native-bin/conductor-install", "installer"), ("libexec/conductor-memory","provider"),
                      ("bin/conductor-install","shim"), ("docs/blood-upgrade.md","guide"),
                      ("blood-release.json","release_record")):
        check(files[path][0] == info[key + "_sha256"], "pin mismatch " + path)
    record = json.loads((kit / "blood-release.json").read_bytes())
    for k, field in (("commit","base_commit"), ("tree","git_tree"), ("guide_sha256","guide_sha256"),
                     ("shim_sha256","shim_sha256"), ("executable_sha256","installer_sha256")):
        check(record[k] == info[field], "release " + k)
    check(files["blood/upgrade/instance.sh"][0] == digest(QA.parent/"upgrade/instance.sh"), "instance drift")
    links = {}
    def copy(src, dest):
        s = os.stat(src)
        old = links.setdefault((s.st_dev, s.st_ino), dest)
        if old == dest:
            shutil.copy2(src, dest)
        else:
            os.link(old, dest)
        return dest
    dest = base/"private kit"
    shutil.copytree(kit, dest, copy_function=copy)
    for path, pair in files.items():
        check((digest(dest/path), mode(dest/path)) == pair and not (dest/path).samefile(kit/path), "copy mismatch")
    check({str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file()} == set(files), "copy file set")
    def rev(*args):
        return git(base,"-C",dest,*args)
    check(rev("rev-parse","--show-toplevel") == str(dest), "not standalone")
    check(rev("rev-parse","HEAD") == info["base_commit"] and rev("rev-parse","HEAD^{tree}") == info["git_tree"],
          "wrong Git source")
    rev("merge-base","--is-ancestor", PINS["main"], "HEAD")
    rev("fsck","--full","--no-reflogs")
    rev("diff","--cached","--quiet","HEAD")
    check((dest/"libexec/conductor-memory").samefile(dest/"native-bin/conductor-install"), "broken hard link")
    depsums = verify_dependencies(deps/"pg", deps/"nano-brain")
    return dest, dict(pins=PINS, dependencies=depsums, release={k:v for k,v in info.items()
                      if k in ("base_commit","git_tree","main") or k.endswith("_sha256") and k not in
                      ("content_modes_sha256","bundle_manifest_sha256","bundle_archive_sha256")},
                      verified=identity, cases={})


def observe(c, verb, *args, timeout=15):
    cmd = [c.kit/"bin/conductor-install",verb,"--target",c.target,*args]
    p = subprocess.run(**c.command(cmd,True,port="--upgrade-from" in args),capture_output=True,timeout=timeout)
    r = json.loads(p.stdout)
    memory = r.get("memory") or {}
    item = dict(rc=p.returncode, verdict=r.get("verdict"), error=r.get("error"))
    item.update({k:memory[k] for k in ("eligible","indexed","embedded","pending","failed","server_check",
                                       "pending_task_records") if k in memory})
    if verb == "verify":
        item["failed_checks"] = {v["name"]:v["detail"] for v in r.get("checks",[]) if not v["ok"]}
    return item, r


class Observed(Witness):
    def covered(self, count=None):
        for path in (self.receipt, *self.index.iterdir()):
            s=path.lstat()
            check(stat.S_ISREG(s.st_mode) and mode(path)==0o600 and s.st_nlink==1 and
                  s.st_uid==os.getuid(), "nonprivate index file")
        check(not self.index.is_symlink() and mode(self.index)==0o700, "unsafe index")
        super().covered(count)
        cfg=json.loads((self.index/"service").read_bytes())
        check(cfg["workspace"]==self.ws and int(cfg["port"])==self.saved_port, "wrong workspace or endpoint")
        for vec in self.vector_files():
            values=json.loads(vec.read_bytes())["vector"]
            check(len(values)==512 and all(map(math.isfinite,values)) and any(values),"invalid vector")
        self.observations["index_layout"][-1].update(private=True, current_witness_verified=True)

    def __init__(self,*args):
        super().__init__(*args)
        self.saved_port=self.port

    def poll(self, name, stable_pending=False):
        # The first read always runs, even with no vectors yet. Never replay a mutation.
        trace=self.observations.setdefault("status_reads",{})[name]=[]
        deadline=time.monotonic()+25
        pending=0
        for _ in range(40):
            left=deadline-time.monotonic()
            check(left>0,"status deadline")
            item,r=observe(self,"plan","--status",timeout=min(12,left))
            trace.append(item)
            if item["rc"]==1 and (item.get("pending") or 0)>0:
                pending+=1
                if stable_pending and pending>=3:
                    return item,r
            elif item["rc"]!=2 or "project busy" not in (item["error"] or "").lower():
                return item,r
            time.sleep(.15)
        raise AssertionError("status did not converge")

    def wait_after_write(self,expected=3):
        item,r=self.poll("append-"+str(expected))
        check(item["rc"]==0 and item.get("pending")==0,"status after append")
        self.check_memory(r,expected,0)
        self.observations["pending_after_append"]=0
        return 0
