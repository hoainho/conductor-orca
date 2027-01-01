"""Verify the current runtime measurements separately from the historical twelve-command report."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(HERE))
from standalone_build import COMMANDS
from verify_evidence import pair

DATA=HERE/"runtime"
def load(name):
    return json.loads((DATA/(name+".json")).read_text())


def main():
    m=load("manifest")
    assert subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()==m["reference"]
    subprocess.run(["git","diff","--exit-code",m["reference"]],cwd=ROOT,check=True)
    for path,digest in m["source_sha256"].items():
        assert hashlib.sha256((ROOT/path).read_bytes()).hexdigest()==digest,path
    binaries=m["commands"]
    assert len(binaries)==24 and len(COMMANDS)==16
    assert set(COMMANDS)=={k for k,v in binaries.items() if not v["embedded_python"]}
    for k in COMMANDS:
        assert binaries[k]["linked"]==["/usr/lib/libSystem.B.dylib"]
    assert (DATA/"isolated.txt").read_bytes()==(DATA/"public.txt").read_bytes()
    assert "All seven installed routes" in (DATA/"checks.txt").read_text()
    print("Native commands",len(COMMANDS),"hybrid commands",sorted(set(binaries)-set(COMMANDS)))
    def report(name,row,n):
        pair(row,n)
        a,b=row["v9"],row["candidate"]
        print(name,*(f"{a[key]:.2f} to {b[key]:.2f} ({b[key]-a[key]:+.2f} ms, {(b[key]/a[key]-1)*100:+.1f}%)" for key in ("p50","p95")))
    for name,command in [("pick","pick"),("alert-stub","quota-alert"),("report","report-check"),("report-git","report-check")]:
        row=load(name)
        assert row["launch"]=="public"
        assert row.get("executable_sha256",row.get("sha256"))==binaries[command]["sha256"]
        report(name,row,31 if name=="report-git" else 201)
    for name,count in [("paired",7),("paths",13),("installed",7)]:
        rows=load(name)["cases"]
        assert len(rows)==count
        for key,row in rows.items():
            report(name+" "+key,row,31)
    for mode,runs in load("snapshot").items():
        assert len(runs)==6
        print(mode,{side:sum(row[side]=="ok" for row in runs) for side in ("v9","candidate")})
    r=load("regressions")
    assert r["v9"]["selected"]==r["candidate"]["selected"]==1555
    print("Regression results",r["candidate"]["totals"],"differences",r["differences"])
    for dataset in ("edges-before","edges-after","boundaries"):
        print(dataset,"raw differences",[k for k,v in load(dataset).items() if not v["match"]])
    reviewed=load("edges-reviewed")
    assert len(reviewed["yaml_suffix"])==4 and len(reviewed["unsupported"])==3
    assert len(reviewed["order"])==2
    print("Checked recorded hashes, samples, nearest ranks and counts. This does not replay commands.")


if __name__=="__main__":
    main()
