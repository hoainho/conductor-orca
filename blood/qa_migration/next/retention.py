"""Scoped lifecycle checks for a verified candidate. All paths are new private fixtures."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
from qualify import trusted, Archive
import restart
from run import PINS, check, tree, same, UP, DOWN, checkout, mode
from private_service import digest, queue_service
from large import refusal


def retained(c,other):
    d=c.observations
    c.setup(True)
    c.seed()
    main=c.rev==PINS["main"]
    extra=dict(run_id="legacy-73",event_type="note") if main else {}
    c.append(dict(c.record,task="x"*1049000,item=309,dispatch="ctx_large",outcome="failed",**extra),False)
    raw=c.ledger.read_bytes()
    inode=c.ledger.stat().st_ino
    check(len(raw)>2**20 and len(raw.splitlines())==3,"large historic write")
    d.update(original_bytes=len(raw),old_rows=3,old_commit=c.rev,plain_main_note=main)
    c.verify(True)
    for label,contents in (("damaged",raw+b'{"task":'),("oversize",raw.ljust(2**24+1,b" "))):
        saved=c.root/"saved"
        c.ledger.rename(saved)
        try:
            c.ledger.write_bytes(contents)
            c.ledger.chmod(0o600)
            refusal(c,d,label)
        finally:
            saved.replace(c.ledger)
    c.prior=tree(c.state,identity=True)
    original_manifest=(c.mark/"manifest.json").read_bytes()
    check(c.installer("plan",UP,c.old,port=True)["memory"]["eligible"]==3,"large discovery")
    c.check_memory(c.installer("install",UP,c.old,port=True),3,3)
    c.continuity()
    c.verify(False)
    c.append(dict(c.record,item=310,dispatch="ctx_native",outcome="abandoned"),True)
    c.prior=tree(c.state,identity=True)
    c.wait_after_write(4)
    c.native_identity()
    check(c.installer("plan",DOWN,c.old)["verdict"]=="planned","rollback plan")
    check(c.installer("install",DOWN,c.old)["verdict"]=="rolled_back","rollback")
    c.restored()
    check((c.mark/"manifest.json").read_bytes()==original_manifest,"legacy identity")
    c.append(dict(c.record,item=311,dispatch="ctx_python",outcome="accepted"),False)
    c.prior=tree(c.state,identity=True)
    c.installer("plan",UP,c.old,port=True)
    c.check_memory(c.installer("install",UP,c.old,port=True),5,1)
    c.continuity()
    c.verify(False)
    check(c.ledger.read_bytes().startswith(raw) and c.ledger.stat().st_ino==inode and
          mode(c.ledger)==0o600,"lost prefix or identity")
    d.update(retained_rows=len(c.ledger.read_bytes().splitlines()),prefix_inode_permissions=True,
             retained_bytes=c.ledger.stat().st_size,reupgrade="verified")
    if not main:
        return
    check(c.installer("install",DOWN,c.old)["verdict"]=="rolled_back","second rollback")
    d["second_archive"]=c.archive
    before=tree(c.state,identity=True)
    marker=c.mark/".blood-main-origin"
    proof=marker.read_bytes()
    archives={p.name:tree(p,identity=True) for p in c.mark.glob(".blood-rollback-*")}
    def evidence(stage):
        same(before,tree(c.state,identity=True),stage+" state")
        check(marker.read_bytes()==proof,"retained main proof")
        for name,files in archives.items():
            same(files,tree(c.mark/name,identity=True),stage+" archive")
        d.setdefault("retained_main_proof",[]).append(stage)
    check(c.installer("uninstall",legacy=True)["verdict"]=="uninstalled","Python uninstall")
    evidence("after Python uninstall")
    fx=c.old/"tests/fixtures"
    opts=["--with-omp-rules","--policy-dir",fx/"policy","--omp-config",fx/"omp.yml"]
    c.installer("plan",*opts,port=True)
    c.check_memory(c.installer("install",*opts,port=True),5,0)
    c.verify(False)
    c.native_identity()
    evidence("fresh Blood reinstall")
    check(c.installer("uninstall")["verdict"]=="uninstalled","Blood uninstall")
    evidence("after Blood uninstall")
    fx=other/"tests/fixtures"
    for verb in ("plan","install","verify"):
        opts=[] if verb=="verify" else ["--with-omp-rules","--policy-dir",fx/"policy","--omp-config",fx/"omp.yml"]
        c.call([other/"bin/conductor-install",verb,"--target",c.target,*opts],False)
    revision=json.loads((c.mark/"manifest.json").read_bytes())["toolkit"]["commit"]
    check(revision==PINS["v9"],"v9 installer provenance")
    d["second_recorded_pin"]=revision
    c.installer("plan",UP,other,port=True)
    c.check_memory(c.installer("install",UP,other,port=True),5,0)
    c.verify(False)
    c.native_identity()
    evidence("v9 migration with retained main event")
    blocked=dict(c.record,item=312,dispatch="ctx_v9_note",**extra)
    project=tree(c.target,identity=True)
    result=subprocess.run(**c.command([c.bin/"ledger-append"],True),input=json.dumps(blocked).encode(),
                          capture_output=True,timeout=20)
    same(project,tree(c.target,identity=True),"v9 rejected ordinary note")
    check(result.returncode==2,"new v9 writer accepted main extension")
    d.update(v9_append_rejected=True,archive_count=len(archives))


def execute(base,source,deps,pins,pin,kind):
    kit,r=trusted(base,source,pins,deps)
    old=checkout(base,kit,pin,PINS[pin])
    other=checkout(base,kit,"v9 second",PINS["v9"]) if pin=="main" else None
    # ditto restores a new copy at the same canonical path.
    before=tree(old,identity=kind!="restore")
    d=r["cases"][pin]=dict(result="blocked",kind=kind)
    ready=False
    def after(n):
        if ready and kind=="restore":
            with patch.multiple(restart,NEW_NATIVE=r["release"]["installer_sha256"],
                                NEW_RECORD=r["release"]["release_record_sha256"]):
                restart.restored(c,base,n,deps/"pg",selection)
    try:
        with queue_service(base,deps/"pg",deps/"nano-brain",kit/"libexec/conductor-memory",after_shutdown=after) as (port,proc,cfg):
            d["service"]=cfg
            c=Archive(base,kit,old,pin+"-"+kind,(port,proc,True),d)
            if kind=="restore":
                c.setup(True)
                c.seed()
                c.installer("plan",UP,old,port=True)
                c.check_memory(c.installer("install",UP,old,port=True),2,2)
                c.append(dict(c.record,item=303,dispatch="ctx_prior",outcome="failed"),True)
                c.prior=tree(c.state,identity=True)
                c.wait_after_write()
                c.verify(False)
                selection=c.installer("plan","--recall","pending task")["memory"]["nearest"]
                check(selection and selection["match"]=="ledger_outcome","no selection")
            elif kind=="large":
                retained(c,other)
            else:
                raise ValueError("scope")
            ready=True
        same(before,tree(old,identity=kind!="restore"),"historical checkout")
        d["result"]="pass"
    except Exception as exc:
        d.update(result="fail",error=str(exc)[:400],trace=[(Path(t.filename).name,t.lineno)
                 for t in traceback.extract_tb(exc.__traceback__)])
    d["stopped"]="proc" in locals() and proc.returncode==0
    return r


if __name__=="__main__":
    os.umask(0o077)
    kind=sys.argv[4]
    results={}
    for pin in PINS:
        with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
            r=execute(Path(tmp),*(Path(x).resolve(strict=True) for x in sys.argv[1:4]),pin,kind)
            d=results[pin]=json.loads(json.dumps(r["cases"][pin]).replace(tmp,"$TMP"))
            print(kind,pin,d["result"],d.get("error",""),file=sys.stderr)
    r["cases"]=results
    print(json.dumps(r,sort_keys=True,indent=2))
    sys.exit(int(any(d["result"]!="pass" or not d["stopped"] for d in results.values())))
