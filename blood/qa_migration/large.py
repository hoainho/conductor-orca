"""Real historical writes plus explicitly synthetic boundary controls, no timing campaign."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
from integrated import Witness
from frozen import copy_verified, INTEGRATED
from run import PINS, UP, DOWN, check, checkout, same, sha, tree
from private_service import queue_service, verify_dependencies


def refusal(c, data, label, codes=(2,2)):
    before=tree(c.target,identity=True)
    observed=data[label]=[]
    for verb in ("plan","install"):
        cmd=[c.kit/"bin/conductor-install",verb,"--target",c.target,UP,c.old]
        p=subprocess.run(**c.command(cmd,True,port=True),capture_output=True,timeout=50)
        r=json.loads(p.stdout)
        observed.append(dict(rc=p.returncode,verdict=r["verdict"],error=r.get("error")))
        same(before,tree(c.target,identity=True),label+" "+verb)
    check([x["rc"] for x in observed]==list(codes),"unexpected refusal")
    check(not any(p.exists() for p in (c.index,c.receipt,c.backup)), "side effect on refusal")


def exercise(c):
    data=c.observations
    c.setup(True)
    c.seed()
    c.append(dict(c.record,task="x"*1049000,item=309,dispatch="ctx_large",outcome="failed"),False)
    raw=c.ledger.read_bytes()
    check(len(raw)>2**20 and len(raw.splitlines())==3, "no genuine large write")
    data.update(original_bytes=len(raw),real_historical_rows=3)
    c.verify(True)
    if c.rev==PINS["main"]:
        # The original valid project remains offline while damage is tested.
        small=raw.splitlines(keepends=True)[:2]
        for label,contents in (("partial_final",raw+b'{"task":'),
                               ("over_16MiB",raw+b" "*(2**24+1-len(raw))),
                               ("over_8192",b"\n"*8191+b"".join(small))):
            saved=c.root/"saved"
            c.ledger.rename(saved)
            try:
                c.ledger.write_bytes(contents)
                c.ledger.chmod(0o600)
                refusal(c,data,label)
            finally:
                saved.replace(c.ledger)
        # Exercise the same logical 8193 lines without a terminal newline. Read-only preview.
        saved=c.root/"saved"
        c.ledger.rename(saved)
        try:
            c.ledger.write_bytes(b"\n"*8191+b"".join(small).rstrip(b"\n"))
            c.ledger.chmod(0o600)
            before=tree(c.target,identity=True)
            p=subprocess.run(**c.command([c.kit/"bin/conductor-install","plan","--target",c.target,UP,c.old],True,port=True),
                             capture_output=True,timeout=45)
            same(before,tree(c.target,identity=True),"unterminated preview")
            r=json.loads(p.stdout)
            data["unterminated_8193"]=dict(rc=p.returncode,verdict=r["verdict"],error=r.get("error"),
                                             eligible=r.get("memory",{}).get("eligible"))
        finally:
            saved.replace(c.ledger)
    c.prior=tree(c.state,identity=True)
    inode=c.ledger.stat().st_ino
    orig=(c.mark/"manifest.json").read_bytes()
    check(c.installer("plan",UP,c.old,port=True)["memory"]["eligible"]==3,"unexpected import")
    r=c.installer("install",UP,c.old,port=True)
    c.check_memory(r,3,3)
    c.continuity()
    c.verify(False)
    c.append(dict(c.record,item=310,dispatch="ctx_native",outcome="abandoned"),True)
    c.prior=tree(c.state,identity=True)
    c.wait_after_write(4)
    c.native_identity()
    check(c.installer("plan",DOWN,c.old)["verdict"]=="planned","rollback preview")
    check(c.installer("install",DOWN,c.old)["verdict"]=="rolled_back","rollback")
    c.restored()
    check((c.mark/"manifest.json").read_bytes()==orig,"manifest")
    c.append(dict(c.record,item=311,dispatch="ctx_python",outcome="accepted"),False)
    check(c.ledger.read_bytes().startswith(raw) and c.ledger.stat().st_ino==inode and
          stat.S_IMODE(c.ledger.stat().st_mode)==0o600,"lost prefix or identity")
    c.prior=tree(c.state,identity=True)
    c.installer("plan",UP,c.old,port=True)
    c.check_memory(c.installer("install",UP,c.old,port=True),5,1)
    c.continuity()
    c.verify(False)
    data.update(retained_rows=len(c.ledger.read_bytes().splitlines()),prefix_inode_permissions=True,
                retained_bytes=c.ledger.stat().st_size, reupgrade="verified")


def run(base,release,deps):
    for n in ("tmp","home"):
        (base/n).mkdir()
    kit,identity=copy_verified(base,release)
    check(identity["base_commit"]==INTEGRATED,"wrong package")
    pg,brain=deps/"pg",deps/"nano-brain"
    result=dict(release=identity,dependencies=verify_dependencies(pg,brain),cases={})
    for name,pin in PINS.items():
        d=result["cases"][name]={}
        old=checkout(base,kit,name,pin)
        with queue_service(base,pg,brain,kit/"libexec/conductor-memory") as (port,proc,cfg):
            d["service"]=cfg
            c=Witness(base,kit,old,name+"-large",(port,proc,True),d)
            try:
                exercise(c)
                d.update(result="pass")
            except Exception as exc:
                d.update(result="fail",error=str(exc)[:360])
        d["service_stopped"]=proc.returncode==0
        print(name,d.get("result"),d.get("error",""),file=sys.stderr)
    return result


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        report=run(Path(tmp),Path(sys.argv[1]).resolve(),Path(sys.argv[2]))
        print(json.dumps(report,sort_keys=True,indent=2).replace(tmp,"$TMP"))
        sys.exit(int(any(d["result"]!="pass" for d in report["cases"].values())))
