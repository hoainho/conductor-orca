"""Run the next 58 slots independently. No external acquisition or prior results."""
import argparse
from collections import Counter
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback

sys.path.insert(0,str(Path(__file__).resolve().parent))
from support import Observed, observe, verified
from map58 import CHILD, PUBLIC, slots
from frozen import INTEGRATED
from guide_check import prepare, offline
from guide_v2 import abstain, outage
from private_service import queue_service, service, digest
from public_pin import PR10, inspect
from reinstall import cycle
from run import CASES, PINS, UP, check, checkout, git, tree, same
from source_checks import SCENARIOS, fault, observe as inspect_fault


@contextlib.contextmanager
def step(cases,key):
    data=cases[key]={"result":"blocked"}
    try:
        yield data
        if data.get("result")!="awaiting_shutdown":
            data["result"]="pass"
    except Exception as exc:
        t=traceback.extract_tb(exc.__traceback__)[-2]
        data.update(result="fail",error=str(exc)[:350],location=Path(t.filename).name+":"+str(t.lineno))
    print(key,data["result"],file=sys.stderr,flush=True)


def source_case(c,kind,policy,other,d):
    c.setup(rules=True,policy_source=policy)
    c.seed()
    c.verify(True)
    original=tree(c.target,identity=True)
    with fault(c,kind,other) as (source,retained):
        inspect_fault(c,kind,source,retained,d)
    restored=tree(c.target,identity=True)
    if kind.endswith("_manifest"):
        for snapshot in (original,restored):
            snapshot[c.mark.name]=snapshot[c.mark.name][:-1]
    same(original,restored,"fixture repair")
    c.verify(True)
    check(c.legacy_only_probe(),"historical launcher")
    d["historical_verify_after"]=True


def historical_cases(base,kit,server,cases,waiting):
    for pin,rev in PINS.items():
        policy=checkout(base,kit,pin+" policy",rev)
        for name,(rules,exercise) in CASES.items():
            if name=="queue_required":
                continue
            key=f"queue/{pin}/{name}"
            with step(cases,key) as d:
                old=checkout(base,kit,pin+" src "+name,rev)
                source=tree(old,identity=True)
                c=Observed(base,kit,old,pin+"-"+name,server,d)
                c.setup(rules,policy if name in ("in_place","rollback_conflicts") else None)
                exercise(c)
                if name=="in_place":
                    check(d.get("recovered_side_by_side") and d.get("exact_rollback"),"recovery did not run")
                    old=old.with_name(old.name+" saved")
                if name=="rollback_conflicts":
                    path="bin/policy-check"
                    final=tree(old,identity=True)
                    check(final[path][:-1]==source[path][:-1],"historical file repair")
                    source[path]=final[path]  # mtime of our deliberate edit
                same(source,tree(old,identity=True),"old source")
            if name in CHILD:
                child=cases[key+"/verify_no_python"]={"result":"blocked","parent":key}
                if "no_python_verify_rc" in d:
                    rc=d["no_python_verify_rc"]
                    child.update(result="pass" if rc==0 and not d["failures"] else "fail",rc=rc,failures=d["failures"])
            if name in ("normal","rules"):
                d["requested_query"]="pending task"
                d["original_hit_assertion"]=("blocked" if "nearest_present" not in d else
                                              "pass" if d.get("recall")=="pending" else "fail")
        old=checkout(base,kit,pin+" source",rev)
        other=checkout(base,kit,pin+" alternative",next(v for v in PINS.values() if v!=rev))
        for kind in SCENARIOS:
            with step(cases,f"sources/{pin}/{kind}") as d:
                c=Observed(base,kit,old,pin+"-"+kind,server,d)
                source_case(c,kind,policy,other,d)
        baseline=tree(old,identity=True)
        for kind in ("fresh","legacy"):
            with step(cases,f"reinstall/{pin}/{kind}") as d:
                c=Observed(base,kit,old,pin+"-"+kind,server,d)
                cycle(c,kind=="legacy")
                same(baseline,tree(old,identity=True),"old checkout")
        key="guide/"+pin
        with step(cases,key) as d:
            c=Observed(base,kit,old,pin+"-guide",server,d)
            d.update(requested_query="project recovery",original_hit_assertion="blocked")
            def topic(case,reply):
                hit=reply["nearest"]
                d["original_hit_assertion"]=("pass" if hit and hit.get("trusted") is False and
                    hit.get("source","").startswith("session://conductor/"+case.ws+"/") else "fail")
                abstain(case,reply)
            prepare(c,recall_check=topic)
            waiting.append((key,c,baseline))
            d["result"]="awaiting_shutdown"


def local_public(base,kit,server,cases,source):
    # The fixture source is an explicit, independent local repository. No network fallback.
    if source is None:
        return
    check(source.is_dir() and source.resolve() not in (kit,Path(os.environ["QA_MIGRATION_HISTORY"]).resolve()),
          "separate PR fixture required")
    old=base/"pr10"
    git(base,"init","--quiet",old)
    git(base,"-C",old,"fetch","--quiet","--no-tags","--no-write-fetch-head","--depth=1",source,PR10)
    expected="c3ed2d7f9bac3911c1d751c38b0bc50518f9913b"
    check(git(base,"-C",old,"rev-parse",PR10+"^{tree}")==expected,"PR tree")
    other=checkout(base,kit,"control pin",PINS["v9"])
    inspect(base,old,other)
    check(git(base,"-C",old,"rev-parse","HEAD")==PR10,"wrong PR checkout")
    for variant in PUBLIC:
        with step(cases,"public/"+variant) as d:
            c=Observed(base,kit,old,"public-"+variant,server,d)
            c.setup(True)
            c.seed()
            c.verify(True)
            check(c.rev==PR10,"wrong recorded revision")
            d.update(recorded_commit=c.rev,public_tree=expected)
            before=tree(c.target,identity=True)
            backup=old.with_name("offline pr")
            saved=tree(old,identity=True)
            control=tree(other,identity=True)
            moved=variant in ("missing","substituted_v9")
            target=other if variant=="different_path" else old
            if moved:
                old.rename(backup)
            try:
                if variant=="substituted_v9":
                    other.rename(old)
                for verb in ("plan","install"):
                    item,_=observe(c,verb,UP,target)
                    d[verb]=item
                    check(item["rc"]==2 and item["verdict"]=="refused" and
                          all(x in (item["error"] or "").lower() for x in
                              ("unsupported recorded revision","keep the exact original","manifest intact",
                               "never relabel","wait for a compatible release")),"unsupported advice")
                    same(before,tree(c.target,identity=True),"project")
                    same(saved,tree(backup if moved else old,identity=True),"PR source")
                    same(control,tree(old if variant=="substituted_v9" else other,identity=True),"v9 control")
                    check(variant!="missing" or not old.exists(),"source recreated")
            finally:
                if variant=="substituted_v9" and not other.exists():
                    old.rename(other)
                if moved:
                    backup.rename(old)
            c.verify(True)
            check(c.legacy_only_probe(),"old execution after rejection")
            same(before,tree(c.target,identity=True),"after refusal")
            d.update(unchanged=True,historical_verify_after=True)


def run(base,source,deps,trusted,public,preflight):
    kit,report=verified(base,source,trusted,deps)
    identities={pin:git(base,"-C",Path(os.environ["QA_MIGRATION_HISTORY"]),"rev-parse",rev+"^{commit}")
                for pin,rev in PINS.items()}
    check(identities==PINS,"historical commits unavailable")
    cases=report["cases"]
    for key in slots():
        cases[key]=dict(result="blocked",reason="not executed" if not key.startswith("public/") or public
                        else "independent offline PR 10 checkout required")
    check(len(cases)==58,"slot count")
    if public is not None:
        check(public.is_dir() and public.resolve() not in
              (source.resolve(),Path(os.environ["QA_MIGRATION_HISTORY"]).resolve()),"independent PR source")
        check(git(base,"-C",public,"rev-parse",PR10+"^{tree}")=="c3ed2d7f9bac3911c1d751c38b0bc50518f9913b",
              "wrong public tree")
    if preflight:
        report["preflight_only"]=True
        return report
    check(report["release"]["base_commit"]!=INTEGRATED,"reuse frozen results for this build")
    pg,brain=deps/"pg",deps/"nano-brain"
    waiting=[]
    try:
        with queue_service(base,pg,brain,kit/"libexec/conductor-memory") as (port,proc,cfg):
            report["queue"]=cfg
            server=(port,proc,True)
            historical_cases(base,kit,server,cases,waiting)
            try:
                local_public(base,kit,server,cases,public)
            except Exception as exc:
                report["public_setup_error"]=str(exc)[:250]
        report["queue_stopped"]=proc.returncode==0
        for key,c,source_tree in waiting:
            with step(cases,key) as d:
                d.update(c.observations)
                d["result"]="blocked"
                c.observations=d
                outage(c)
                offline(c)
                same(source_tree,tree(c.old,identity=True),"guide source")
    except Exception as exc:
        report["queue_error"]=str(exc)[:250]
    try:
        n=base/"negative"
        for sub in ("home","tmp"):
            (n/sub).mkdir(parents=True)
        with service(n,pg,brain) as (port,proc,cfg):
            report["negative"]=cfg
            for pin,rev in PINS.items():
                old=checkout(base,kit,pin+" negative",rev)
                for name in ("missing_service","queue_required"):
                    with step(cases,f"negative/{pin}/{name}") as d:
                        rules,exercise=CASES[name]
                        c=Observed(base,kit,old,"negative-"+pin+"-"+name,(port,proc,False),d)
                        c.setup(rules)
                        exercise(c)
        report["negative_stopped"]=proc.poll() is not None
    except Exception as exc:
        report["negative_error"]=str(exc)[:250]
    for d in cases.values():
        if d["result"]=="awaiting_shutdown":
            d.update(result="blocked",reason="offline rollback not reached")
    check(digest(kit/"blood-release.json")==report["release"]["release_record_sha256"],"release record drift")
    check(set(cases)==set(slots()),"wrong case IDs")
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for k in ("kit","deps","trusted"):
        parser.add_argument(k,type=Path)
    parser.add_argument("--local-pr10",type=Path)
    parser.add_argument("--preflight",action="store_true")
    args=parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        report=run(Path(tmp),args.kit.resolve(),args.deps.resolve(),args.trusted,args.local_pr10,args.preflight)
        counts=Counter(d["result"] for d in report["cases"].values())
        report["summary"]={"not_run":len(report["cases"])} if args.preflight else {
            k:counts[k] for k in ("pass","fail","blocked")}
        if args.preflight:
            report["slots"]=list(report.pop("cases"))
        print(json.dumps(report,sort_keys=True,indent=2).replace(tmp,"$TMP"))
        if not args.preflight:
            check(report.get("queue_stopped") and report.get("negative_stopped"),"shutdown not confirmed")
            sys.exit(1 if counts["fail"] else 2 if counts["blocked"] else 0)
