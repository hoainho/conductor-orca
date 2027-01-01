"""Small controls for the reader boundary, retained alternate and matching backup guards."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from integrated import Witness
from frozen import copy_verified, INTEGRATED
from run import check, same, tree, checkout, PINS, UP, DOWN
from private_service import queue_service, verify_dependencies


def command(c,verb,*args):
    before=tree(c.target,identity=True)
    cmd=[c.kit/"bin/conductor-install",verb,"--target",c.target,*args]
    p=subprocess.run(**c.command(cmd,True,port=True),capture_output=True,timeout=45)
    r=json.loads(p.stdout)
    if verb=="plan" or p.returncode!=0:
        same(before,tree(c.target,identity=True),verb+" changed project")
    return dict(rc=p.returncode,verdict=r.get("verdict"),error=r.get("error"),
                eligible=(r.get("memory") or {}).get("eligible"))


def lines(c,variant):
    d=c.observations
    raw=c.ledger.read_bytes()
    count=8190 if variant=="limit" else 8191
    fixture=b"\n"*count+raw
    if variant=="no-final-lf":
        fixture=fixture[:-1]
    c.ledger.rename(c.root/"saved-original")
    c.ledger.write_bytes(fixture)
    c.ledger.chmod(0o600)
    c.prior=tree(c.state,identity=True)
    d.update(logical_lines=len(fixture.splitlines()),lf=fixture.count(b"\n"),nonempty_records=2)
    for verb in ("plan","install"):
        d[verb]=command(c,verb,UP,c.old)
    if variant=="limit":
        check(d["install"]["rc"]==0,"valid boundary rejected")
        c.append(dict(c.record,item=910,dispatch="ctx_boundary",outcome="failed"),True)
        c.prior=tree(c.state,identity=True)
        time.sleep(.5)
        d["status_after_append"]=command(c,"plan","--status")
        d["new_write_retained"]=c.ledger.read_bytes().startswith(fixture)
    if d["install"]["rc"]==0:
        d["rollback_plan"]=command(c,"plan",DOWN,c.old)
        if d["rollback_plan"]["rc"]==0:
            d["rollback"]=command(c,"install",DOWN,c.old)
            same(c.prior,tree(c.state,identity=True),"state at rollback")
            check(c.cfg==tree(c.mark,identity=True)["config.json"],"changed config")
            check(json.loads([line for line in c.ledger.read_bytes().splitlines() if line][1])==c.pending,"pending")
            c.verify(True)
            check(c.legacy_only_probe(),"historical launcher")
            d["exact_rollback"]=True
        check(c.ledger.read_bytes().startswith(fixture),"lost history")
    expected=0 if variant=="limit" else 2
    check(all(d[v]["rc"]==expected for v in ("plan","install")),"documented line limit")


def archive(c,kind):
    d=c.observations
    c.installer("plan",UP,c.old,port=True)
    c.check_memory(c.installer("install",UP,c.old,port=True),2,2)
    c.verify(False)
    if kind=="mismatch":
        # Model an incomplete copy in a disposable project. Never remove the original.
        for f in (c.receipt,next(c.index.glob(".covered-*"))):
            key="receipt" if f==c.receipt else "witness"
            saved=c.root/("saved-"+key)
            f.rename(saved)
            try:
                d[key]=[command(c,v) for v in ("plan","install")]
                check(all(r["rc"]==2 and "restore" in r["error"].lower() for r in d[key]),"missing "+key)
            finally:
                saved.rename(f)
        c.verify(False)
        c.continuity()
        d["intact_verify_after"]=True
    else:
        original=tree(c.backup,identity=True)
        old_inode=c.backup.stat().st_ino
        side=tree(c.index,identity=True)
        receipt=c.receipt.read_bytes()
        r=c.installer("uninstall")
        check(r["verdict"]=="uninstalled","unexpected uninstall")
        retired=c.mark/(".blood-retired-"+str(old_inode))
        check(retired.stat().st_ino==old_inode and not c.backup.exists() and not (c.mark/".blood-removing").exists(),"wrong retained alternate")
        same(original,tree(retired,identity=True),"retired contents")
        same(side,tree(c.index,identity=True),"index")
        same(c.prior,tree(c.state,identity=True),"state")
        check(receipt==c.receipt.read_bytes(),"receipt changed")
        d.update(retired_same_inode=True,retained_entries=len(original),index_receipt_and_state_unchanged=True)


if __name__=="__main__":
    os.umask(0o077)
    deps=Path(sys.argv[2])
    pg,brain=deps/"pg",deps/"nano-brain"
    report=dict(dependencies=verify_dependencies(pg,brain),cases={})
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        base=Path(tmp)
        for sub in ("home","tmp"):
            (base/sub).mkdir()
        kit,report["release"]=copy_verified(base,Path(sys.argv[1]).resolve())
        check(report["release"]["base_commit"]==INTEGRATED,"wrong package")
        with queue_service(base,pg,brain,kit/"libexec/conductor-memory") as (port,proc,cfg):
            for name,pin in PINS.items():
                old=checkout(base,kit,name,pin)
                for kind in (["limit","extra-lf","no-final-lf"] if name=="main" else [])+["mismatch","retire"]:
                    label=name+"-"+kind
                    d=report["cases"][label]={}
                    try:
                        c=Witness(base,kit,old,label,(port,proc,True),d)
                        c.setup(True)
                        c.seed()
                        if kind in ("mismatch","retire"):
                            archive(c,kind)
                        else:
                            lines(c,kind)
                        d.update(result="pass")
                    except Exception as exc:
                        d.update(result="fail",failure=str(exc)[:240])
                    print(label,d["result"],d.get("failure",""),file=sys.stderr)
        report["service_stopped"]=proc.returncode==0
        print(json.dumps(report,indent=2,sort_keys=True).replace(tmp,"$TMP"))
        sys.exit(int(any(c["result"]!="pass" for c in report["cases"].values())))
