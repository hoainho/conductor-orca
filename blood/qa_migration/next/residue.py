"""Three scoped witness create denials, one successful install, one no-op, offline rollback."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import traceback

sys.path.insert(0,str(Path(__file__).resolve().parent))
from mixed import LIFECYCLE, Archive, H, receipt_for, restart, trusted, PINS, checkout, queue_service
from publication import UP, DOWN, check, same, tree, mode, digest, idle, inventory, check_inventory
from values import examine, complete


def snapshot(c,stage,online=True):
    d=c.observations["stages"][stage]={}
    files=[p for folder in (c.mark,c.index) for p in folder.glob(".sources-*")]
    stamp=H(receipt_for(c))
    info={}
    for p in files:
        s=p.lstat()
        check(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and s.st_nlink==1 and mode(p)==0o600,
              "unexpected staging metadata")
        info[str(p.relative_to(c.mark))]=dict(bytes=s.st_size,blocks=s.st_blocks,mode=oct(mode(p)),inode=s.st_ino,
              matches_witness=p.read_bytes()==stamp.encode())
    d.update(staging=info,count=len(info),bytes=sum(f["bytes"] for f in info.values()),
             allocated_bytes=sum(f["blocks"]*512 for f in info.values()),ledger=digest(c.ledger),
             receipt_sha256=digest(c.receipt) if c.receipt.exists() else None,
             witnesses=sorted(p.name for p in c.index.glob(".covered-*")),
             pending_seed=sorted(p.name for p in c.index.glob(".initial-*")),
             vectors=len(c.vector_files()) if c.index.exists() else 0)
    if online:
        d["queue"]=idle(c)
        d["sql"]=inventory(c,stage!="before")
        if stage!="before":
            d["active"]=examine(c)
    c.continuity()
    print(stage,d["count"],d["bytes"],d.get("sql",{}).get("mappings"),file=sys.stderr,flush=True)
    return d


def exercise(c,d):
    c.verify(True)
    check(c.legacy_only_probe() and len(c.ledger.read_bytes().splitlines())==2,"historical seed")
    d["expected_stamp"]=H(receipt_for(c))
    d["zero_receipt"]=H("v1\n"+c.ws+"\n"+H(c.ws+"\n")+"\n")
    snapshot(c,"before")
    d["attempts"]=[]
    for i in range(3):
        preview=c.installer("plan",UP,c.old,port=True)
        launch=c.command([c.kit/"bin/conductor-install","install","--target",c.target,UP,c.old],True,port=True)
        launch["args"][2]+='(deny file-write-create (regex #"/[.]covered-"))'
        result=subprocess.run(**launch,capture_output=True,timeout=45)
        reply=json.loads(result.stdout)
        d["attempts"].append(dict(preview=preview["verdict"],rc=result.returncode,verdict=reply.get("verdict"),
                                 error=reply.get("error")))
        snapshot(c,"denied-"+str(i+1))
        check(result.returncode==2 and ".covered-"+d["expected_stamp"] in reply["error"],"unexpected failure")
        check(c.legacy_only_probe(),"unexpected switch")
    c.installer("plan",UP,c.old,port=True)
    for label in ("recovery","repeat"):
        before=tree(c.target,identity=True)
        reply=c.installer("install",UP,c.old,port=True)
        m=reply["memory"]
        d[label]=dict(verdict=reply["verdict"],**{k:m[k] for k in
             ("new_documents","new_vectors","server_check","embedded","pending","failed")})
        snapshot(c,label)
        if label=="repeat":
            same(before,tree(c.target,identity=True),"no-op")
        check(reply["verdict"]==("installed" if label=="recovery" else "unchanged"),label)
    c.native_identity()
    status=c.installer("plan","--status")["memory"]
    d["status"]={k:status[k] for k in ("eligible","server_check","indexed","server_embedded","pending","failed")}
    check(c.no_python(),"verify")
    selected=c.installer("plan","--recall","pending task")["memory"]
    d["recall"]=selected["recall_status"]
    check(d["recall"]=="matched","pending task")
    snapshot(c,"verified")


def offline(c,d):
    c.port=None
    c.installer("plan",DOWN,c.old)
    reply=c.installer("install",DOWN,c.old)
    check(reply["verdict"]=="rolled_back","rollback")
    c.verify(True)
    check(c.legacy_only_probe(),"wrong Python executable")
    omit=tuple(".conductor-orca/"+s for s in ("state",".blood-index",".blood-sources",c.archive))
    same(c.original,tree(c.target,omit=omit),"original managed layout")
    snapshot(c,"offline_rollback",False)
    d["historical_verified"]=True
    stages=d["stages"]
    before=stages["before"]
    check(before["count"]==before["sql"]["rows"]==0,"nonempty fixture")
    for label,s in stages.items():
        check(s["ledger"]==before["ledger"],"lost events")
        if label=="before":
            continue
        if label!="offline_rollback":
            check_inventory(s["sql"],2)
            check(complete(s["active"]) and s["sql"]["mapping_sha256"]==stages["denied-1"]["sql"]["mapping_sha256"],
                  "changed active identity")
        if label.startswith("denied"):
            check(s["receipt_sha256"]==d["zero_receipt"] and not s["witnesses"],"false coverage")
        else:
            check(s["receipt_sha256"]==d["expected_stamp"] and s["witnesses"]==[".covered-"+d["expected_stamp"]],
                  "incorrect proof")
    d["stable_staging_from_last_denial"]=all(stages[k]["staging"]==stages["denied-3"]["staging"]
            for k in ("recovery","repeat","verified","offline_rollback"))
    check(d["status"]==dict(eligible=2,server_check="vsearch",indexed=2,server_embedded=2,pending=0,failed=0),
          "unconfirmed coverage")


def run(base,source,deps,pins):
    kit,r=trusted(base,source,pins,deps)
    check(r["release"]["base_commit"]==LIFECYCLE,"build")
    old=checkout(base,kit,"v9",PINS["v9"])
    prior=tree(old,identity=True)
    d=r["cases"]["v9"]=dict(stages={})
    ready=False
    def after(n):
        if not ready:
            return
        c.instance=n
        c.pg=deps/"pg"
        with restart(n,c.pg,port,r["release"]["provider_sha256"]) as brain:
            c.proc=brain
            exercise(c,d)
        offline(c,d)
    try:
        with queue_service(base,deps/"pg",deps/"nano-brain",kit/"libexec/conductor-memory",after_shutdown=after) as (port,proc,cfg):
            r["service"]=cfg
            c=Archive(base,kit,old,"residue",(port,proc,True),d)
            c.setup(True)
            c.seed()
            ready=True
        same(prior,tree(old,identity=True),"source")
        check(d["historical_verified"],"not complete")
        r["continuity"]="pass"
    except Exception as exc:
        r.update(continuity="fail",error=str(exc)[:400],trace=[(Path(t.filename).name,t.lineno)
                 for t in traceback.extract_tb(exc.__traceback__)])
    r["stopped"]="proc" in locals() and proc.returncode==0 and "c" in locals() and hasattr(c,"instance") and not c.instance.exists()
    return r


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="qamig-",dir="/private/tmp") as tmp:
        result=run(Path(tmp),*(Path(v).resolve(strict=True) for v in sys.argv[1:4]))
        print(json.dumps(result,sort_keys=True,indent=2).replace(tmp,"$TMP"))
        sys.exit(int(result["continuity"]!="pass" or not result["stopped"]))
