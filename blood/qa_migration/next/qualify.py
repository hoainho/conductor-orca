"""Isolated adapters for the unchanged historical assertions and separate archive-aware checks."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import traceback
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import suite
from support import Observed, verified
from run import Case, TOOLS, PINS, DOWN, git, check, mode, tree, same, sha
from private_service import queue_service
from guide_check import historical_recall
from reference_lifecycle import Recipe
from integrated import user_path
from reinstall import cycle

from publication import BUILDS


def trusted(base,source,pins,deps):
    kit,r=verified(base,source,pins,deps)
    parent,entries=BUILDS[r["release"]["base_commit"]]
    check(r["verified"]["bundle_entries"]==entries,"wrong release")
    r["parent"]=git(base,"-C",kit,"show","-s","--format=%P","HEAD")
    check(r["parent"]==parent,"wrong parent")
    return kit,r


class Frozen(Case):
    """Only record diagnostics on original assertions. No writes or extra product commands."""
    def layout(self,phase):
        if not self.index.exists():
            return
        names=[p.name for p in self.index.iterdir()]
        d=dict(vectors=sum(bool(re.fullmatch("[a-f0-9]{64}",n)) for n in names),
               witnesses=sum(n.startswith(".covered-") for n in names),service=names.count("service"),
               historical_count=sum(n!="service" for n in names),receipt=(self.mark/".blood-sources").is_file())
        self.observations.setdefault("structure",{})[phase]=d

    def check_memory(self,*args,**kwargs):
        try:
            return super().check_memory(*args,**kwargs)
        finally:
            self.layout("memory")

    def wait_after_write(self,*args,**kwargs):
        try:
            return super().wait_after_write(*args,**kwargs)
        finally:
            self.layout("refresh")

    def restored(self):
        try:
            return super().restored()
        finally:
            self.layout("rollback")
            self.observations["extra_top_level"]=sorted(p.name for p in self.mark.iterdir()
                if p.name.startswith(".blood") and p.name not in (".blood-index",".blood-v1"))


class Archive(Observed):
    def installer(self,verb,*flags,**kwargs):
        down=verb=="install" and DOWN in flags and self.backup.is_dir()
        if down:
            inode=self.backup.stat().st_ino
            origin=self.mark/".blood-main-origin"
            retained=origin.read_bytes() if origin.is_file() else None
            original=(self.backup/"original").read_bytes()
            cfg=(self.backup/"config.copy").read_bytes()
            before=tree(self.state,identity=True)
            links=sorted(p.name for p in self.backup.glob("link-*"))
        result=super().installer(verb,*flags,**kwargs)
        if down and result.get("verdict")=="rolled_back":
            retired=Path(result["backup"])
            check(retired.parent==self.mark and not retired.is_symlink() and not self.backup.exists(),"archive path")
            check(retired.stat().st_ino==inode and mode(retired)==0o700,"archive identity")
            native=(retired/"manifest.json").read_bytes()
            check(retired.name==".blood-rollback-"+sha(original+native)+"-"+str(inode),"archive name")
            check((retired/"original").read_bytes()==original==(self.mark/"manifest.json").read_bytes() and
                  (retired/"config.copy").read_bytes()==cfg==(self.mark/"config.json").read_bytes(),"restored metadata")
            seal=sha(b"\n".join((original,cfg,native))).encode()
            check((retired/"seal").read_bytes()==seal,"archive seal")
            check({p.name for p in retired.iterdir()}=={"original","manifest.json","config.copy","seal","bin",
                  *links,*("old-"+n for n in TOOLS)},"unexpected archive contents")
            check({p.name for p in (retired/"bin").iterdir()}==TOOLS,"archived tools")
            for name in TOOLS:
                old=(retired/("old-"+name)).read_bytes()
                check(old==(self.bin/name).read_bytes(),"restored tool")
                modern=old.replace(b'exec python3 -B "',b'exec "').replace(b'launch.py"',b'launch"')
                check((retired/"bin"/name).read_bytes()==modern and mode(retired/"bin"/name)==0o755,"archived tool")
            check(all((retired/n).is_symlink() and str(os.readlink(retired/n)).startswith(str(self.kit)) for n in links),
                  "retired toolkit links")
            self.archive=retired.name
            if self.rev==PINS["main"]:
                receipt=self.receipt.read_bytes()
                stamp=sha(b"\n".join((self.archive.encode(),original,native,cfg,seal,receipt))).encode()
                expect=retained if retained is not None else b"\n".join((self.archive.encode(),stamp,receipt))
                check(mode(origin)==0o600 and origin.read_bytes()==expect,"main origin")
            same(before,tree(self.state,identity=True),"rollback state")
            self.observations.update(archive_inode=True,archive_wrappers=len(TOOLS),archived_links=len(links),
                                     main_origin=self.rev==PINS["main"],authoritative_state_exact=True)
        return result

    def restored(self):
        self.continuity()
        if not hasattr(self,"archive"):
            # Same-path rejection has never upgraded or made derived data.
            check(self.observations.get("upgrade")=="safely blocked" and not self.index.exists()
                  and not self.receipt.exists() and not self.backup.exists(),"unexpected unstaged state")
            same(self.original,tree(self.target,omit=(".conductor-orca/state",)),"same-path refusal")
            self.verify(True)
            check(self.legacy_only_probe(),"original executable at original path")
            self.observations["pre_switch_identity"]=True
            return
        self.covered()
        omit=["state",".blood-index",".blood-sources",self.archive]
        if self.rev==PINS["main"]:
            omit.append(".blood-main-origin")
        same(self.original,tree(self.target,omit=tuple(".conductor-orca/"+v for v in omit)),"historical files")
        self.verify(True)
        check(self.legacy_only_probe(),"legacy identity")
        self.observations.update(exact_rollback=True,historical_policy_sha256=self.historical_gate)


class Reference(Recipe,Archive):
    pass


def new_user(base,source,deps,pins):
    kit,report=trusted(base,source,pins,deps)
    with queue_service(base,deps/"pg",deps/"nano-brain",kit/"libexec/conductor-memory") as (port,proc,cfg):
        report["queue"]=cfg
        for rules in (False,True):
            for lane in ("direct","current","documented"):
                name=lane+("-rules" if rules else "-plain")
                with suite.step(report["cases"],name) as d:
                    old=kit if lane=="direct" else user_path(base,kit,PINS["main"] if lane=="documented" else report["release"]["base_commit"],name)
                    before=tree(old,identity=True)
                    case=Archive if lane=="direct" else Reference
                    c=case(base,kit,old,name+" project",(port,proc,True),d)
                    if lane=="direct":
                        if rules:
                            cycle(c,False)
                        else:
                            fx=kit/"tests/fixtures"
                            args=["--policy-dir",fx/"policy","--omp-config",fx/"omp.yml"]
                            c.installer("plan",*args,port=True)
                            check(c.installer("install",*args,port=True)["verdict"]=="installed","fresh")
                            c.verify(False)
                            c.native_identity()
                        check(c.no_python(),"verify requires Python")
                        d["package_only"]=True
                    else:
                        c.reference(rules)
                        if lane=="current":
                            c.unsupported()
                        else:
                            c.migrate()
                    same(before,tree(old,identity=True),"reference source")
    report["queue_stopped"]=proc.returncode==0
    return report


def run(base,source,deps,pins,kind,public=None):
    if kind=="new":
        return new_user(base,source,deps,pins)
    check(kind in ("frozen","adjudicated","preflight"),"unexpected group")
    overrides=dict(verified=trusted,Observed=Archive)
    if kind=="frozen":
        # Invoke the original Case assertions, including their witness handling
        # and the original guide hit requirement. Outage is an extra later probe.
        overrides.update(Observed=Frozen,abstain=historical_recall,outage=lambda c:None)
    with patch.multiple(suite,**overrides):
        return suite.run(base,source,deps,pins,public,kind=="preflight")


if __name__=="__main__":
    os.umask(0o077)
    kind=sys.argv[4]
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        r=run(Path(tmp),*(Path(x).resolve(strict=True) for x in sys.argv[1:4]),kind,
              Path(sys.argv[5]).resolve(strict=True) if len(sys.argv)>5 else None)
        r["group"]=kind
        counts=Counter(d["result"] for d in r["cases"].values())
        r["summary"]={k:counts[k] for k in ("pass","fail","blocked")}
        print(json.dumps(r,sort_keys=True,indent=2).replace(tmp,"$TMP"))
        if kind!="preflight":
            check(r.get("queue_stopped") and (kind=="new" or r.get("negative_stopped")),"shutdown not confirmed")
            sys.exit(1 if counts["fail"] else 2 if counts["blocked"] else 0)
