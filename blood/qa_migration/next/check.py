"""Offline integrity and observation checks. Reads synthetic QA outputs only."""
from collections import Counter
import json
from pathlib import Path
import sys

root=Path(__file__).resolve().parent
sys.path.insert(0,str(root))
from map58 import crosswalk, slots
from support import QA, digest, check


for line in (root/"previous.sha256").read_text().splitlines():
    value,rel=line.split("  ",1)
    check(digest(QA/rel)==value,"old file changed "+rel)
rows=crosswalk()
saved=(root/"map-4ccf502d.md").read_text().splitlines()[6:]
check(saved==["| "+" | ".join(row)+" |" for row in rows],"stale mapping")
print("preserved",len((root/"previous.sha256").read_text().splitlines()),"previous files")
print("frozen",Counter(r[1] for r in rows),"reconciled",Counter(r[3] for r in rows))
print("queries",Counter(r[-1] for r in rows if r[-1]))
pre=json.loads((root/"preflight-4ccf502d.json").read_bytes())
check(pre["preflight_only"] and pre["slots"]==list(slots()) and pre["summary"]=={"not_run":58},"preflight")
d=json.loads((root/"pairs-4ccf502d.json").read_bytes())
check(d["release"]==pre["release"] and d["verified"]==pre["verified"] and
      d["dependencies"]==pre["dependencies"],"mixed builds")
trusted=json.loads((QA/"provenance-4ccf502d.json").read_bytes())
check(all(trusted["release"][k]==v for k,v in d["release"].items()) and
      d["dependencies"]==trusted["dependencies"],"wrong package or dependencies")
c=d["cases"]
check(len(c)==14,"wrong number of controls")
for pin,rev in d["pins"].items():
    service=d["services"][pin]
    check(service["stopped"] and service["restart_stopped"] and service["distinct_ports"],"shutdown")
    for n in (8191,8192,8193):
        for lf in (True,False):
            test=c[pin+"-"+str(n)+("-lf" if lf else "-no-lf")]
            check(test["lines"]==n and test["lf"]==n-1+lf and test["recorded_commit"]==rev,"wrong pair")
            check(test["plan"]["rc"]==test["install"]["rc"]==(2 if n==8193 and lf else 0),"admission")
            if n==8193:
                check((lf and test["unchanged"]) or (not lf and test["result"]=="fail"
                      and test["exact_rollback"]),"unexpected limit result")
for key,v in c.items():
    if "append_rc" not in v:
        continue
    check(v["append_rc"]==0 and v["bytes_retained"] and v["exact_last_write_after_rollback"]
          and v["exact_rollback"] and v["lines_after"]==v["lines"]+1,"continuity "+key)
    check(v["after_append"]==v["after_restart"],"restart changed health "+key)
    initial=v["status_reads"]["after_append"][0]
    check(initial["rc"]==2 and "project busy" in initial["error"],"first status "+key)
    check(all(i["private"] and i["current_witness_verified"] and i["other_files"]==1 for i in v["index_layout"]),
          "unverified checkpoint "+key)
    end=v["after_append"]
    expected={8191:(0,0),8192:(2,1),3:(1,1)}[v["lines"]]
    check((end["status"]["rc"],end["verify"]["rc"])==expected,"health "+key)
    if v["lines"]==3:
        for trace in v["status_reads"].values():
            check(sum(r.get("pending")==1 and r["rc"]==1 for r in trace)==3,"pending trace")
check(sum("append_rc" in v for v in c.values())==10,"missing writes")
print("gap controls",Counter(v["result"] for v in c.values()),"10 writes verified through restart and rollback")
