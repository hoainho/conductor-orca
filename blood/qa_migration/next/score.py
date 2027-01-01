"""Map each independently executed frozen slot and supplemental slot without changing their scores."""
import json
from collections import Counter
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
from map58 import slots
from run import PINS, check
from public_pin import PR10
from capacity_check import discovery

def read(tag,build):
    return json.loads((ROOT/(tag+"-"+build+".json")).read_bytes())


def score(build):
    ref=read("provenance",build)
    check(ref["release"]["base_commit"].startswith(build),"wrong reference")
    check({**ref["release"],"parent":ref["parent"]}==read("pins",build)["release"],"trusted pins")
    reports=[]
    for label in ("frozen","adjudicated"):
        report=read(label,build)
        check(all(report[k]==ref[k] for k in ("release","verified","parent","dependencies","pins")),"identity")
        check(report["queue_stopped"] and report["negative_stopped"],"shutdown")
        cases=report["cases"]
        check(len(cases)==58 and set(cases)==set(slots()),"slot drift")
        counts=Counter(x["result"] for x in cases.values())
        check(report["summary"]=={s:counts[s] for s in ("pass","fail","blocked")},"wrong totals")
        reports.append(report)
    print("# Migration scores on",build)
    print()
    for r in reports:
        d=r["summary"]
        print(f'* [{r["group"]}]({r["group"]}-{build}.json) recorded {d["pass"]} passed, {d["fail"]} failed, {d["blocked"]} blocked.')
    print()
    print("Each key is under `cases` in both receipts. The right column describes the additional evidence and never changes a frozen score.")
    print()
    print("| Key | Frozen | Separate | Observation |")
    print("| --- | --- | --- | --- |")
    queries=[]
    for key in slots():
        raw,extra=(r["cases"][key] for r in reports)
        error=raw.get("error","")
        note="As asserted"
        if key.startswith("public/"):
            for obj in (raw,extra):
                check(obj["recorded_commit"]==PR10 and obj["public_tree"]=="c3ed2d7f9bac3911c1d751c38b0bc50518f9913b"
                      and obj["unchanged"] and obj["historical_verify_after"] and
                      all(obj[v]["rc"]==2 for v in ("plan","install")),"public verification")
            note="Genuine recorded PR 10, both commands refused without writes"
        elif raw["result"]=="blocked":
            note="Parent stopped before Python denial"
            if "rc" in extra:
                note+=f', separate verify exit {extra["rc"]}'
        elif raw["result"]=="fail":
            if error in ("index files","unexpected refreshed index") or "project busy" in error:
                p=raw["structure"].get("refresh") or raw["structure"]["memory"]
                check(p["historical_count"]==p["vectors"]+p["witnesses"],"missing structural evidence")
                note=f'{p["historical_count"]} counted, {p["vectors"]} vectors + {p["witnesses"]} witness'
                if "project busy" in error:
                    note+=" during refresh, status exit 2"
            elif "rollback changed" in error:
                note=", ".join("rollback archive" if n.startswith(".blood-rollback-") else n
                               for n in raw["extra_top_level"])
                if extra.get("exact_rollback"):
                    note+=", old executable confirmed"
            else:
                note=error[:110].replace("\n"," ")
        if extra["result"]!="pass":
            note+=". Supplemental "+extra.get("error",extra.get("reason","blocked"))[:100].replace("\n"," ")
        if "requested_query" in extra:
            queries.append((key,extra["requested_query"],raw.get("original_hit_assertion","blocked"),
                            extra.get("recall_status","unreached"),extra.get("original_hit_assertion","blocked")))
        print("|",key,"|",raw["result"],"|",extra["result"],"|",note.replace("|","/"),"|")
    print()
    print("## Original hit requirement")
    print()
    print("| Key | Request | Frozen hit | Separate response | Hit under original requirement |")
    print("| --- | --- | --- | --- | --- |")
    for row in queries:
        print("| "+" | ".join(row)+" |")
    check(len(queries)==6,"six query slots required")


if __name__=="__main__":
    score(sys.argv[1])
