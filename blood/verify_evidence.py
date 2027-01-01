"""Check the recorded comparisons against source, raw trials and run counts, offline."""
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(HERE))
from standalone_build import COMMANDS

if not __debug__:
    sys.exit("Evidence checks require assertions enabled")


def load(name):
    return json.loads((HERE/"independent"/(name+".json")).read_text())


def pair(row,count):
    for side in ("v9","candidate"):
        data=row[side]
        raw=sorted(data["raw_ms"])
        assert len(raw)==count and raw[0]>0
        for p in (50,90,95):
            assert data[f"p{p}"]==raw[math.ceil(count*p/100)-1]


def verify():
    m=load("manifest")
    assert subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()==m["reference"]
    subprocess.run(["git","diff","--exit-code",m["reference"]],cwd=ROOT,check=True)
    for path,digest in m["source_sha256"].items():
        assert hashlib.sha256((ROOT/path).read_bytes()).hexdigest()==digest,path
    binaries=m["commands"]
    assert len(binaries)==24
    assert set(COMMANDS)=={k for k,v in binaries.items() if not v["embedded_python"]}
    for k in COMMANDS:
        assert binaries[k]["linked"]==["/usr/lib/libSystem.B.dylib"]
    assert (HERE/"independent/isolated.txt").read_bytes()==(HERE/"independent/public.txt").read_bytes()
    for name,command in [("pick","pick"),("alert-stub","quota-alert"),("report","report-check"),("report-git","report-check")]:
        row=load(name)
        assert row["launch"]=="public"
        assert row.get("executable_sha256",row.get("sha256"))==binaries[command]["sha256"]
        pair(row,31 if name=="report-git" else 201)
    for name,count in [("paired",7),("paths",9)]:
        rows=load(name)["cases"]
        assert len(rows)==count
        for row in rows.values():
            pair(row,31)
    for state in ("original","expanded","final"):
        snapshots=load("snapshot-"+state)
        assert set(snapshots)=={"disabled","foreground","default"}
        for mode,runs in snapshots.items():
            assert len(runs)==6
            print(state,mode,{side:sum(row[side]=="ok" for row in runs) for side in ("v9","candidate")})
    r=load("regressions")
    assert r["v9"]["selected"]==r["candidate"]["selected"]==1555
    print("Regression results",r["candidate"]["totals"],"differences",r["differences"])
    print("Additional mismatches",[k for k,v in load("boundaries").items() if not v["match"]])
    print("Verified recorded sources, runtime split and sample distributions, without rerunning commands")


if __name__=="__main__":
    verify()
