"""Offline crosswalk. Never use the older public or supplemental evidence for another build."""
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from support import QA
from run import check, PINS, CASES
from source_checks import SCENARIOS
from frozen import INTEGRATED
from public_pin import PR10

CHILD = ("normal","rules","in_place","historical_id")
PUBLIC = ("original","different_path","missing","substituted_v9")


def slots():
    for pin in PINS:
        for name in CASES:
            if name=="queue_required":
                continue
            yield f"queue/{pin}/{name}"
            if name in CHILD:
                yield f"queue/{pin}/{name}/verify_no_python"
        for name in ("missing_service","queue_required"):
            yield f"negative/{pin}/{name}"
        yield f"guide/{pin}"
        for rule in ("legacy","fresh"):
            yield f"reinstall/{pin}/{rule}"
        for fault in SCENARIOS:
            yield f"sources/{pin}/{fault}"
    for arrangement in PUBLIC:
        yield f"public/{arrangement}"


def crosswalk():
    trusted=json.loads((QA/"provenance-4ccf502d.json").read_bytes())["release"]
    check(trusted["base_commit"]==INTEGRATED,"release")
    raw={}
    for tag in ("queue","negative","sources","guide","reinstall","public","history-final","witness-guide"):
        d=raw[tag]=json.loads((QA/f"{tag}-4ccf502d.json").read_bytes())
        check(all(d["release"][k]==trusted[k] for k in ("base_commit","git_tree","manifest_sha256",
              "archive_sha256","installer_sha256","provider_sha256","release_record_sha256")),"mixed build")
    earlier={tag:json.loads((QA/f"{tag}-61b118af.json").read_bytes())["cases"] for tag in ("queue","guide")}
    # Historical slots include children emitted conditionally. Never synthesize a raw result.
    check(set(earlier["queue"])=={s[6:] for s in slots() if s.startswith("queue/")},"slot drift")
    rows=[]
    for slot in slots():
        tag,pin,*rest=slot.split("/")
        key=("-" if tag in ("sources","reinstall") else "/").join([pin,*rest])
        entry=raw[tag]
        if tag=="public":
            check(entry["recorded_commit"]==PR10 and entry["public_tree"]=="c3ed2d7f9bac3911c1d751c38b0bc50518f9913b"
                  and entry["historical_verify_after"] and entry["safe_refusal"]=="pass","PR provenance")
            ref="" if pin=="original" else "extra_controls/"+pin
            cur=entry if pin=="original" else entry["extra_controls"][pin]
            check(all(cur[v]["rc"]==2 for v in ("plan","install")),"PR refusal")
            verdict=entry["result"]
        else:
            cur=entry["cases"].get(key)
            ref="cases/"+key
            verdict=cur["result"] if cur else "blocked"
        result=verdict
        why="original check passed"
        more=""
        query=""
        if verdict!="pass":
            check(tag in ("queue","guide","reinstall"),"unexpected failure")
            extra="history-final" if tag=="queue" else "witness-guide"
            parent=pin+"/"+("guide" if tag=="guide" else rest[0])
            evidence=raw[extra]["cases"][parent]
            result=evidence["result"]
            more=extra+"-4ccf502d.json#cases/"+parent
            if verdict=="blocked":
                check(rest[-1]=="verify_no_python" and cur is None,"unexpected block")
                ref="cases/"+parent+" (child absent)"
                check(evidence["no_python_verify_rc"]==0 and not evidence["failures"],"denial failed")
                why="unreached child, separately executed"
                more+="/no_python_verify_rc"
            else:
                error=cur["error"]
                if error in ("unexpected refreshed index","index files"):
                    why="witness counted as vector"
                    check(any(x["witnesses"]>0 and x["other_files"]==1 for x in evidence["index_layout"]),"layout")
                elif "project busy" in error:
                    why="premature status during refresh"
                    check(evidence["pending_after_append"]==0,"refresh")
                elif ".blood-sources" in error:
                    why="retained source receipt"
                    check(evidence["exact_rollback"],"rollback")
                else:
                    raise AssertionError(error)
            if tag=="guide" or key in (pin+"/normal",pin+"/rules"):
                prior=earlier[tag][key]
                check(prior["nearest_present"] is False and prior["recall_status"]=="no_informative_match",
                      "prior query drift")
                if tag=="guide":
                    check(evidence["nearest_present"] is False and evidence["recall_status"]=="no_informative_match",
                          "unexpected topic match")
                    query="project recovery MISS, no topic, old hit assertion fails"
                else:
                    check(evidence["recall_status"]=="matched" and evidence["match"]=="ledger_outcome","pending miss")
                    query="pending task HIT, unique outcome"
        rows.append((slot,verdict,tag+"-4ccf502d.json#"+ref,why,result,more,query))
    check(len(rows)==len(set(slots()))==58,"wrong total")
    check(Counter(row[1] for row in rows)=={"pass":30,"fail":20,"blocked":8},"totals changed")
    check(sum(bool(row[-1]) for row in rows)==6 and sum(bool(row[-2]) for row in rows)==28,"coverage")
    check(all(row[4]=="pass" for row in rows),"supplemental failure")
    return rows


if __name__=="__main__":
    print("# Original slots and independent evidence for 4ccf502d\n")
    print("All paths below are relative to the parent QA folder. After #, use the cases object and the exact remaining key, including slashes. A blank second receipt means the first one is sufficient. All six query parents stopped before recall in this frozen run. The query column reports the separate probes. On 61b118af all six missed. The revised column combines independent receipts. It does not override the original results.\n")
    print("| Slot | Frozen | Source | Explanation | Revised contract | Supplemental source | Query |")
    print("|---|---|---|---|---|---|---|")
    for row in crosswalk():
        print("| "+" | ".join(row)+" |")
