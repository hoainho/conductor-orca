"""Read the saved synthetic receipts only. No service, mutable project or Git required."""
from collections import Counter
from pathlib import Path
import hashlib
import json
import sys

ROOT=Path(__file__).resolve().parent
LIVE={"pilot-archive":513,"sample-archive":513,"tail":51,"bytes":51,"maximum":8241,"unattended":514}
for pin in ("main","v9"):
    for ending in ("lf","tail"):
        LIVE[f"edge-{pin}-{ending}"]=4


def require(condition,reason):
    if not condition:
        raise ValueError(reason)


def load(name):
    return json.loads((ROOT/(name+".json")).read_bytes())


def identities(data):
    for line in (ROOT/"limits-baseline.sha256").read_text().splitlines():
        checksum,name=line.split("  ")
        require(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==checksum,name)
    trusted=load("pins-3098341a")["release"]
    require({**data["release"],"parent":data["parent"]}==trusted,"release or parent")
    require(data["verified"]==dict(bundle_entries=312,bundle_manifest_sha256=trusted["manifest_sha256"],
                                  bundle_archive_sha256=trusted["archive_sha256"]),"bundle")


def discovery(tag,provenance):
    report=load("limits-"+tag)
    expected=load("../provenance-4ccf502d") if tag=="4ccf502d" else provenance
    require(all(expected["release"][k]==v for k,v in report["release"].items()),"wrong release")
    require(report["pins"]==provenance["pins"] and report["dependencies"]==provenance["dependencies"],"wrong pins")
    cases=report["cases"]
    require(len(cases)==52 and report["network"]=="denied","missing controls")
    for pin,rev in provenance["pins"].items():
        setup=report["schema"][pin]
        require(setup["distinct_valid_per_bank"]==8194 and setup["recorded_commit"]==rev,"wrong schema")
        writer=report["old_writers"][pin]
        require(writer["rc"]==0 and writer["exact_output_suffix"] and writer["original_prefix"] and
                (writer["lf_inserted"],writer["lines"],writer["invalid_lines"])==
                ((False,2,1) if pin=="main" else (True,3,0)),"legacy tail")
        for shape,counts in (("dense",[512,513,8192,8193,8194]),("foreign",[8192,8193,8194]),("sparse",[8192,8193,8194])):
            for n in counts:
                for suffix in ("lf","tail"):
                    d=cases[f"{pin}-{shape}-{n}-{suffix}"]
                    require(d["lf"]==n-(suffix=="tail") and d["logical_lines"]==n,"separators")
                    require(d["records"]==(3 if shape=="sparse" else n) and
                            d["distinct_in_scope"]==(n if shape=="dense" else 3),"records")
    for key,d in cases.items():
        old=tag=="4ccf502d"
        cap=d["size"]>16777216 or (d["lf"]>8192 if old else d["records"]>8193)
        reason="reader_limit" if cap else "eligible_limit" if old and d["distinct_in_scope"]>512 else "requires_service"
        require(d["unchanged"] and d["result"]=="pass" and d["expected"]==reason,key)
        for verb in ("plan","install"):
            item=d[verb]
            require(item["observation"]==reason and item["rc"]==(3 if reason=="requires_service" else 2),key)
            if cap and not old:
                require(all(x in item["error"] for x in ("8193 nonblank","16 MiB","Pause writes","Do not truncate")),key)
    print(tag,len(cases),dict(Counter(d["expected"] for d in cases.values())))


def inventory(sample,n):
    require(all(sample[k]==n for k in ("chunks","documents","local","paths","rows","mappings","embedded")),
            "local and SQL counts differ")


def queue(sample):
    require(sample==dict(pg_status="healthy",embedding_queue_depth=0,queue_depth=0,queue_pending=0),"pending queue")


def live(phase,count,ref):
    raw=load(phase+"-3098341a")
    require(all(raw[k]==ref[k] for k in ("release","verified","pins","dependencies")),phase+" provenance")
    require(raw["result"]=="pass" and raw["service_stopped"] and raw["service"]["distinct_ports"],phase+" result")
    pin="v9" if phase in ("maximum","sample-archive","unattended") or phase.startswith("edge-v9") else "main"
    d=raw["cases"][pin]
    require(d["recorded_commit"]==ref["pins"][pin] and d["native_launcher_sha256"]==ref["release"]["installer_sha256"],"identity")
    require(d["old_controls"][-1]["rc"]==0 and d["exact_rollback"] and d["retired_native_verified"] and
            d["stopped_before_rollback"] and d["origin_present"]==(pin=="main"),"offline rollback")
    ops=d["operations"]
    require(ops[0]["server_embedded"] is None and ops[0]["server_check"]=="unverified","plan overclaim")
    require(ops[-1]["verdict"]=="rolled_back" and ops[-1]["rc"]==0 and ops[-2]["rc"]==0,"rollback operations")
    applied=[o for o in ops if o["command"]=="install --upgrade-from"]
    retry=applied.pop()
    require(retry["verdict"]=="unchanged" and retry["new_vectors"]==retry["new_documents"]==retry["pending"]==0,"retry")
    require(len(applied)==(d["eligible"]+511)//512,"batch count")
    for i,op in enumerate(applied):
        total=min((i+1)*512,d["eligible"])
        remaining=d["eligible"]-total
        require(op["new_vectors"]==op["new_documents"]==total-i*512 and op["pending"]==op["deferred"]==remaining and
                op["server_check"]=="vsearch" and op["embedded"]==op["server_embedded"]==op["local_vectors"]==total and
                op["failed"]==0 and op["pending_task_records"]==1,"publication count")
        require((op["rc"]==3 and "batch saved" in op["error"]) if remaining else op["rc"]==0,"continuation")
        queue(op["queue"])
        inventory(op["inventory"],total)
    inventory(d["restart"],count if phase.startswith("edge") or phase=="unattended" else min(512,d["eligible"]))
    for name in ("server","retry_server","end_inventory"):
        inventory(d[name],count)
    require(d["server"]["matched_paths_and_content"]==d["retry_server"]["matched_paths_and_content"]==count
            and d["server"]["mapping_sha256"]==d["retry_server"]["mapping_sha256"],"mapping digest")
    queue(d["final_queue"])
    require(any(o["command"]=="plan --status" and o["rc"]==0 and o["embedded"]==count and
                o["server_embedded"]==count and o["failed"]==o["pending"]==0 for o in ops),"full status")
    verifies=[o for o in ops if o["command"].strip()=="verify"]
    require(verifies and all(o["rc"]==0 and not o["failures"] for o in verifies),"verification")
    recalls={o["command"][14:]:o["recall_status"] for o in ops if o["command"].startswith("plan --recall ")}
    expected={"pending task":"matched","records accepted":"ambiguous"}
    if phase in ("maximum","unattended") or phase.startswith("edge"):
        expected["failed task"]="matched"
    if phase=="maximum":
        expected["abandoned task"]="matched"
        require(d["append_once_count"]==8191 and d["records"]==8193,"v9 workload")
        values=load("values-maximum-3098341a") if "values" not in d else d["values"]
        require(values.get("recorded_ledger_sha256",d["initial_hash"])==d["initial_hash"],"other ledger")
        require(values["distinct_f32_values"]==values["projections"]==52 and values["mapping_ids"]==8241 and
                values["minimum_cosine"]>=0.99 and values["missing_identities"]==values["missing_local"]==
                values["unexpected_or_wrong"]==values["duplicates"]==values["no_active_vector"]==0,"server values")
    require(recalls==expected,"recall "+str(recalls))
    r=d["receipts"][-1]
    require(r["verified"] and r["expected_hash"]==r["actual_hash"] and r["witnesses"]>=1 and
            r["vectors"]==count and r["parts"]==3+r["file_markers"]+count and r["bytes"]<=1048576,"receipt")
    if phase.startswith("edge"):
        require(d["last_records"]==8193 and d["added_separator"]==phase.endswith("tail") and
                d["last_append_hash"]==d["final_hash"] and d["before_restart"]["mapping_sha256"]==d["server"]["mapping_sha256"],"edge")
    elif phase=="unattended":
        before=d["idle_after_first_install"]
        after=d["idle_after_append"]
        require(before[-1]["elapsed"]>=60 and all(v["mapping_ids"]==512 and v["missing_identities"]==1
                and v["toolkit"]=="legacy" and v["local"]==512 for v in before),"first command schedule")
        require(d["after_manual_retry"]["mapping_ids"]==513 and after[-1]["mapping_ids"]==514 and
                after[-1]["sorted_mappings_sha256"]==d["after_restart_and_retry"]["sorted_mappings_sha256"],"detached refresh")
    elif phase!="pilot-archive":
        require(d["initial_hash"]==d["final_hash"] and d["preserved_bytes"]==d["initial_bytes"],"ledger retention")
    else:
        require(d["preserved_bytes"]>d["initial_bytes"] and d["eligible"]==512,"append to 513")
    if phase not in ("sample-archive","pilot-archive","unattended"):
        require(d["over_append"]["rc"]==2 and d["over_append"]["unchanged"] and len(verifies)>=2,"unsafe rejection")
    print(phase,len(applied),"batches",count,"mappings",r["parts"],"parts",r["bytes"],"receipt bytes",
          raw["elapsed_s"],"seconds",max(o["rss_bytes"] for o in ops),"peak command RSS bytes")


if __name__=="__main__":
    ref=load("provenance-3098341a")
    identities(ref)
    for tag in ("4ccf502d","3098341a"):
        discovery(tag,ref)
    for phase in sys.argv[1:] or LIVE:
        live(phase,LIVE[phase],ref)
