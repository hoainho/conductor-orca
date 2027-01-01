"""Audit the saved release receipts, preserving separate scores and flags for any issues."""
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from score import read,score
from capacity_check import discovery
from values import complete
from run import check, PINS
from publication import BUILDS, EDGES


def audit(build):
    base=read("provenance",build)
    pins=read("pins",build)["release"]
    check({**base["release"],"parent":base["parent"]}==pins,"release")
    check((base["parent"],base["verified"]["bundle_entries"])==BUILDS[pins["base_commit"]],"parent and entries")
    def result(name):
        r=read(name,build)
        check(all(r[k]==base[k] for k in ("dependencies","release","pins","verified")),name+" provenance")
        return r
    discovery(build,base)
    for name in ("frozen","adjudicated","new","large","restore"):
        r=result(name)
        cases=r["cases"]
        print(name,dict(Counter(v["result"] for v in cases.values())))
        if name in ("frozen","adjudicated","new"):
            check(r["queue_stopped"] and (name=="new" or r["negative_stopped"]),name+" shutdown")
            check(len(cases)==(6 if name=="new" else 58),name+" count")
        else:
            check(set(cases)==set(PINS) and all(d["stopped"] for d in cases.values()),name+" shutdown")
        if name!="frozen":
            for key,v in cases.items():
                if v["result"]!="pass":
                    print(key,v.get("location"),v.get("error","blocked")[:180])
    final="unattended" if build=="9d712b80" else "calibration"
    for name in ("tail","bytes",*EDGES,final):
        r=result(name)
        check(r["service_stopped"] and r["result"]=="pass",name+" "+str(r.get("error","shutdown")))
        d=next(iter(r["cases"].values()))
        check(d["exact_rollback"] and d["stopped_before_rollback"] and d["retired_native_verified"],name+" identity")
        if name==final:
            if final=="unattended":
                wait=d["idle_after_first_install"]
                check(wait[-1]["elapsed"]>=60 and all(x["mapping_ids"]==512 and x["missing_identities"]==1 and
                      x["toolkit"]=="legacy" for x in wait) and complete(d["after_manual_retry"]) and
                      complete(d["idle_after_append"][-1]),"unattended")
            else:
                check(d["no_manual_continuation"] and complete(d["after_return"]) and complete(d["after_append"][-1]),"automatic")
        else:
            check(d["over_append"]["unchanged"] and d["over_append"]["rc"]==2,"unsafe over-append")
            if name in EDGES:
                check(d["last_records"]==8193 and d["added_separator"]==name.endswith("tail")
                      and d["last_append_hash"]==d["final_hash"],name+" ledger")
            else:
                check(d["initial_hash"]==d["final_hash"],name+" ledger")
            for op in d["operations"][-2:]:
                check(not op["warnings"],name+" terminal-only warning printed to pipe")
        print(name,d["server"]["mappings"],"mappings, rollback exact")
    terminal=result("separator")
    print("initial terminal checks",dict(Counter(v["result"] for v in terminal["cases"].values())))
    if build=="9d712b80":
        extra=result("inplace")
        check(extra["queue_stopped"] and len(extra["cases"])==4 and
              all(v["result"]=="pass" for v in extra["cases"].values()),"same-path supplemental")
        terminal=result("separator-drained")
    check(len(terminal["cases"])==4 and terminal["queue_stopped"] and
          all(d["result"]=="pass" and d["unchanged_ledger"] for d in terminal["cases"].values()),"terminal")
    if build=="32cf07a1":
        for name,count in (("interrupt",513),("maximum",8241)):
            r=result(name)
            d=r["cases"]["v9"]
            check(r["result"]=="pass" and r["service_stopped"] and d["exact_rollback"],name)
            for stage in ("after_return","after_retry"):
                check(complete(d[stage]) and d[stage]["mapping_ids"]==count,name+" missing mapping")
            if name=="interrupt":
                check(d["interrupt"]["signal_exit"]==-9 and 0<d["preserved_partial_mappings"]<count,"interruption")
            else:
                check(d["no_manual_continuation"] and d["receipts"][-1]["parts"]==8249 and
                      d["over_append"]["unchanged"] and d["final_hash"]==d["initial_hash"],"maximum")
            print(name,count,"mappings",d["after_return"]["distinct_f32_values"],"stored values")
    if build=="fa0b47c9":
        for name,pin,count in (("calibration","v9",513),("main-calibration","main",561),("interrupt","v9",513)):
            r=result(name)
            d=r["cases"][pin]
            check(r["result"]=="pass" and r["service_stopped"] and d["exact_rollback"],name)
            check(d["recorded_commit"]==PINS[pin]==d["historical_follow"]["pin"] and
                  d["historical_follow"]["prefix_preserved"] and d["historical_follow"]["verified"] and
                  d["native_launcher_sha256"]==pins["installer_sha256"],name+" executable or new write")
            for stage in ("after_return","after_retry"):
                check(complete(d[stage]) and d[stage]["mapping_ids"]==count and
                      d[stage]["sorted_mappings_sha256"]==d["after_return"]["sorted_mappings_sha256"],name+" SQL")
            if name=="interrupt":
                check(d["interrupt"]["signal_exit"]==-9 and 0<d["preserved_partial_mappings"]<count,"interruption")
            else:
                check(d["no_manual_continuation"] and complete(d["restart"]) and
                      complete(d["after_append"][-1]) and d["after_append"][-1]["mapping_ids"]==count+1,name+" append")
            print(name,count,"mappings",d["after_return"]["distinct_f32_values"],"stored values, post-rollback write verified")
        r=result("mixed")
        check(r["stopped"] and r["result"]=="pass" and r["retry_unchanged"],"mixed")
        for pin,d in r["cases"].items():
            check(d["recorded"]==PINS[pin] and d["interruption"]["rc"]==2 and d["offline_rollback"] and
                  all(x["unchanged"] and x["rc"]==2 for x in d["missing_receipt"]),"interrupted "+pin)
        for stage in ("fresh","restart"):
            check(len(r[stage]["recall"])==3 and all(v["selected"]==v["expected"] for v in r[stage]["recall"])
                  and r[stage]["server"]["mappings"]==4,"mixed restart")
        print("mixed interruption, offline rollback, four restored mappings and fresh retrieval")
        trial=result("residue")
        d=trial["cases"]["v9"]
        check(trial["continuity"]=="pass" and trial["stopped"] and d["historical_verified"] and
              len(d["attempts"])==3 and all(x["rc"]==2 for x in d["attempts"]),"residue trial")
        s=d["stages"]
        check(d["stable_staging_from_last_denial"] and d["no_python_verify_rc"]==0 and
              d["recall"]=="matched" and d["repeat"]["verdict"]=="unchanged","residue continuity")
        mapping=s["verified"]["sql"]["mapping_sha256"]
        for i,label in enumerate(("before","denied-1","denied-2","denied-3","recovery","repeat","verified","offline_rollback")):
            f=s[label]
            check(f["count"]==min(3,i) and f["bytes"]==64*f["count"] and
                  all(v["matches_witness"] and v["mode"]=="0o600" for v in f["staging"].values()),"saved residue")
            if i and label!="offline_rollback":
                check(complete(f["active"]) and f["sql"]["mapping_sha256"]==mapping,"residue SQL")
        print("three observed staging remnants, 192 bytes, preserved event identities")


if __name__=="__main__":
    audit(sys.argv[1])
