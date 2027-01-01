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

DATA=HERE/"services"
def load(name):
    return json.loads((DATA/(name+".json")).read_text())


def main():
    m=load("manifest")
    assert subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()==m["reference"]
    subprocess.run(["git","diff","--exit-code",m["reference"]],cwd=ROOT,check=True)
    for path,digest in m["source_sha256"].items():
        assert hashlib.sha256((ROOT/path).read_bytes()).hexdigest()==digest,path
    binaries=m["commands"]
    again=load("rebuild2")
    assert again["commands"]==binaries
    print("Both clean builds match for all 24 commands and launcher digests")
    assert len(binaries)==24 and len(COMMANDS)==20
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
    for name,count in [("paired",7),("paths",13),("installed",7),("service-cost",4)]:
        rows=load(name)["cases"]
        assert len(rows)==count
        for key,row in rows.items():
            report(name+" "+key,row,31)
    for mode,runs in load("snapshot").items():
        assert len(runs)==6
        print(mode,{side:sum(row[side]=="ok" for row in runs) for side in ("v9","candidate")})
    for name in ("release","account"):
        record=load(name)
        a,b=record["v9"],record["candidate"]
        assert a["selected"]==b["selected"]==1555
        assert len(record["differences"])==(336 if name=="release" else 0)
        if name=="account":
            assert a["id_status_sha256"]==b["id_status_sha256"]
        print(name,"v9",a["totals"],"candidate",b["totals"],"distinct changes",len(record["differences"]))
    receipts=load("receipts")
    assert receipts["v9"]==receipts["blood"] and len(receipts["v9"])==16
    for race in ("reserve-six","locked-six","atomic-six"):
        assert [row[0] for row in receipts["blood"][race][0]]==[0,2,2,2,2,2]
    print("Storage-only receipt checks",len(receipts["blood"]),"with three six-way races")
    installed=load("installed-external")
    assert installed["v9"]==installed["blood"] and len(installed["blood"])==10
    helpers=load("no-provider")
    assert helpers["direct"]==helpers["public"] and set(helpers["public"]["help"])==set(COMMANDS)
    assert helpers["public"]["pick"]["code"]==2 and helpers["public"]["jev-ask"]["code"]==1
    print("Installed trusted Python integrations",len(installed["blood"]),"help paths per side without any shim",len(COMMANDS))
    external=load("external_cases")
    assert len(external)==10
    assert all(external["original"][key]["match"] for key in ("nonexec_answer","nonexec_computed","nonexec_error"))
    print("Original raw edge differences",[k for k,v in external["original"].items() if not v["match"]])
    for side in ("direct","public"):
        diagnostics=load("diagnostic_cases")[side]
        yaml,paths=diagnostics["yaml"],diagnostics["ordered"]
        assert len(yaml)==12 and all(v["match"] for v in yaml.values())
        assert len(paths)==16 and all(sorted(v["v9"])==sorted(v["blood"]) for v in paths)
        print(side,"exact YAML stderr",sum(r["raw_same"] for r in yaml.values()),"/ 12, exact path order",sum(r["raw_same"] for r in paths),"/ 16")
        for name,count in (("run_cases",24),("meter",1),("guard",5)):
            d=load(name)
            assert len(d["v9"])==count and d[side]==d["v9"],(name,side)
        d=load("installer_service_cases")
        assert len(d["verified"])==7 and len(d["rows"][side])==22
        assert all(row["code"]==d["rows"]["v9"][k]["code"] for k,row in d["rows"][side].items())
        assert side+" 46 / 46 failed []" in (DATA/"glue_cases.txt").read_text()
    assert "blood 46 " in (DATA/"route.txt").read_text() and (DATA/"route.txt").read_text().rstrip().endswith("[]")
    assert "blood 16 " in (DATA/"flags.txt").read_text()
    print("Checked hashes, stored outcomes, nearest-rank percentiles and counts. This does not replay commands.")

if __name__=="__main__":
    main()
