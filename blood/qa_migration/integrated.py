"""Supplemental 4ccf502d cases. The established runner still counts all non-service files."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from frozen import INTEGRATED, NEW_RECORD, copy_verified
from guide_check import prepare, offline
from guide_v2 import abstain, outage
from private_service import digest, queue_service, verify_dependencies
from reference_lifecycle import Recipe
from reinstall import cycle
from run import CASES, PINS, Case, MARK, UP, DOWN, check, checkout, git, mode, same, sha, tree


class Witness(Case):
    @property
    def receipt(self):
        return self.mark/".blood-sources"

    def vector_files(self):
        return [p for p in self.index.iterdir() if re.fullmatch("[0-9a-f]{64}", p.name)]

    def covered(self, count=None):
        files = self.vector_files()
        ids = sorted(["file-orca-ledger.jsonl", *(p.name for p in files)])
        body = "\n".join(ids)
        signature = sha((self.ws + "\n" + body).encode())
        expected = f"v1\n{self.ws}\n{signature}\n{body}"
        stamp = sha(expected.encode())
        witnesses = [p for p in self.index.iterdir() if p.name.startswith(".covered-")]
        self.observations.setdefault("index_layout",[]).append(dict(vectors=len(files),witnesses=len(witnesses),
                  other_files=len(list(self.index.iterdir())) - len(files) - len(witnesses), receipt_mode=oct(mode(self.receipt))))
        check(self.receipt.read_text()==expected and mode(self.receipt)==0o600, "wrong source receipt")
        check(len(list(self.index.iterdir())) == len(files)+1+len(witnesses), "unexpected side file")
        check(count is None or count==len(files), "active vector count")
        check((self.index/(".covered-"+stamp)).read_text()==stamp, "current witness")
        for p in witnesses:
            check(p.is_file() and not p.is_symlink() and mode(p)==0o600 and
                  re.fullmatch(r"[.]covered-[a-f0-9]{64}",p.name) and p.read_text()==p.name[9:], "bad witness")

    def check_memory(self, reply, count, writes):
        self.covered(count)
        super().check_memory(reply,count,writes)

    def wait_after_write(self, expected=3):
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if len(self.vector_files())==expected and self.receipt.is_file():
                p=self.command([self.kit/"bin/conductor-install","plan","--target",self.target,"--status"],True)
                import subprocess
                proc=subprocess.run(**p,capture_output=True,timeout=45)
                r=json.loads(proc.stdout)
                if proc.returncode==0:
                    check(r["memory"]["pending"]==0 and r["memory"]["embedded"]==expected,"unconfirmed")
                    self.check_memory(r,expected,0)
                    self.observations["pending_after_append"]=0
                    return 0
                check(proc.returncode==2 and "busy" in r.get("error",""), "unexpected status")
            time.sleep(.08)
        raise AssertionError("refresh timeout")

    def restored(self):
        self.continuity()
        if self.receipt.exists():
            self.covered()
        now=tree(self.target,omit=tuple(MARK+"/"+n for n in ("state",".blood-index",".blood-v1",".blood-sources")))
        same(self.original,now,"restored managed files")
        self.verify(True)
        check(self.legacy_only_probe(),"original gate failed")
        self.observations.update(historical_policy_sha256=self.historical_gate, exact_rollback=True)

    def pending_recall(self, recall):
        super().pending_recall(recall)
        check(recall["recall_status"]=="matched" and recall["nearest"]["match"]=="ledger_outcome","unique outcome")


class Current(Recipe, Witness):
    pass


def user_path(base,kit,pin,label):
    old = base/(label+" Python")
    git(base,"-C",kit,"clone","--no-local","--no-tags","--revision="+pin,kit,old)
    check(git(base,"-C",old,"rev-parse","HEAD")==pin and not git(base,"-C",old,"status","--porcelain"),
          "wrong source clone")
    return old


def run(base,release,deps,group):
    for name in ("home","tmp"):
        (base/name).mkdir()
    kit, identity = copy_verified(base,release)
    check(identity["base_commit"]==INTEGRATED,"wrong kit")
    pg, brain=deps/"pg",deps/"nano-brain"
    report=dict(release=identity,pins=PINS,dependencies=verify_dependencies(pg,brain),cases={})
    waiting=[]
    with queue_service(base,pg,brain,kit/"libexec/conductor-memory") as (port,proc,cfg):
        report["service"]=cfg
        for name,pin in PINS.items():
            labels={"repair":["rollback_conflicts"],"history":["normal","rules","in_place","rollback_conflicts","resume","reverse","historical_id"],
                    "guide":["guide","legacy","fresh"],"new":["current","doc","direct"]}[group]
            for label in labels:
                key=name+"/"+label
                data=report["cases"][key]={}
                try:
                    old=(user_path(base,kit,PINS["main"] if label=="doc" else INTEGRATED,name+label)
                         if group=="new" else checkout(base,kit,name+label,pin))
                    source=tree(old,identity=True)
                    cls=Current if label in ("current","doc") else Witness
                    c=cls(base,kit,old,name+"-"+label,(port,proc,True),data)
                    if group in ("history","repair"):
                        rules,exercise=CASES[label]
                        policy=checkout(base,kit,name+label+" inputs",pin) if label in ("in_place","rollback_conflicts") else None
                        c.setup(rules,policy)
                        exercise(c)
                        if label=="in_place":
                            same(source,tree(old.with_name(old.name+" saved"),identity=True),"original saved checkout")
                            source=tree(old,identity=True)
                        elif label=="rollback_conflicts":
                            # Only the mtime of the file deliberately changed and then
                            # restored by the test is expected to differ after repair.
                            final=tree(old,identity=True)
                            file="bin/policy-check"
                            check(final[file][:-1]==source[file][:-1],"historical launcher changed")
                            source[file]=final[file]
                            data["launcher_restored"]=True
                    elif label=="guide":
                        prepare(c,recall_check=abstain)
                        waiting.append((c,source))
                    elif label in ("legacy","fresh"):
                        cycle(c,label=="legacy")
                    elif label=="direct":
                        if name=="main":
                            c=Witness(base,kit,kit,name+"-package-only",(port,proc,True),data)
                            cycle(c,False)
                            data["package_only"]=True
                        else:
                            fx=kit/"tests/fixtures"
                            args=["--policy-dir",fx/"policy","--omp-config",fx/"omp.yml"]
                            c.installer("plan",*args,port=True)
                            check(c.installer("install",*args,port=True)["verdict"]=="installed","fresh")
                            c.verify(False)
                            c.native_identity()
                            check(c.no_python(),"verify")
                            data["without_rules"]=True
                    else:
                        c.reference(name=="v9")
                        if label=="current":
                            c.unsupported()
                        else:
                            c.migrate()
                    same(source,tree(old,identity=True),"original checkout")
                    if label!="guide":
                        data["result"]="pass"
                except Exception as exc:
                    data.update(result="fail",error=str(exc)[:380],line=traceback.extract_tb(exc.__traceback__)[-2].lineno)
                print(key,data.get("result","awaiting shutdown"),data.get("error",""),file=sys.stderr,flush=True)
    report["service_stopped"]=proc.returncode==0
    for c,original in waiting:
        try:
            outage(c)
            offline(c)
            same(original,tree(c.old,identity=True),"offline source")
            c.observations.update(result="pass",offline_rollback=True)
        except Exception as exc:
            c.observations.update(result="fail",error=str(exc)[:360])
    check(digest(kit/"blood-release.json")==NEW_RECORD,"package drift")
    return report


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        report=run(Path(tmp),Path(sys.argv[1]).resolve(),Path(sys.argv[2]),sys.argv[3])
        print(json.dumps(report,sort_keys=True,indent=2).replace(tmp,"$TMP"))
        sys.exit(int(any(c["result"]!="pass" for c in report["cases"].values())))
