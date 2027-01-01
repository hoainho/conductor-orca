"""Re-execute just same-path rejection, reconstruction and side-by-side rollback."""
import json
import os
from pathlib import Path
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from qualify import Archive, trusted, suite
from run import PINS, checkout, tree, same, check
from private_service import queue_service


def run(base,source,deps,pins):
    kit,r=trusted(base,source,pins,deps)
    with queue_service(base,deps/"pg",deps/"nano-brain",kit/"libexec/conductor-memory") as (port,proc,cfg):
        r["queue"]=cfg
        for pin,rev in PINS.items():
            key=f"queue/{pin}/in_place"
            with suite.step(r["cases"],key) as d:
                old=checkout(base,kit,pin+" src in_place",rev)
                policy=checkout(base,kit,pin+" policy",rev)
                snap=tree(old,identity=True)
                c=Archive(base,kit,old,pin+"-in_place",(port,proc,True),d)
                c.setup(True,policy)
                c.in_place()
                check(d.get("recovered_side_by_side") and d.get("exact_rollback"),"missing switch")
                same(snap,tree(old.with_name(old.name+" saved"),identity=True),"saved original")
            rc=d.get("no_python_verify_rc")
            r["cases"][key+"/verify_no_python"]=dict(result="blocked" if rc is None else
                "pass" if rc==0 and not d["failures"] else "fail",rc=rc,failures=d.get("failures"))
    r["queue_stopped"]=proc.returncode==0
    return r


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as temp:
        report=run(Path(temp),*(Path(x).resolve(strict=True) for x in sys.argv[1:4]))
        print(json.dumps(report,indent=2,sort_keys=True).replace(temp,"$TMP"))
        sys.exit(int(not report["queue_stopped"] or any(d["result"]!="pass" for d in report["cases"].values())))
