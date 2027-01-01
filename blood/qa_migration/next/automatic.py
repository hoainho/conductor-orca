"""Measure one foreground install and a separate interrupted install. No implicit retries."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0,str(Path(__file__).resolve().parent))
from publication import (Trial, setup, inventory, check_inventory, queue, idle, health, confirm, rejected,
                         rollback, restart, sql, H, digest, tree, same, checkout, PINS, UP, check, queue_service)
from qualify import trusted
from values import examine, complete

BUILD="32cf07a131a00e4d087d0f2dce284fbbb2ef9821"
LIFECYCLE="fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a"


def observe_one(c):
    d=c.observations
    done=threading.Event()
    started=time.monotonic()
    snapshots=d["during_command"]=[]
    interval=15 if d["eligible"]>1000 else 2
    def monitor():
        while not done.wait(interval):
            try:
                x=inventory(c)
                x.update(sec=round(time.monotonic()-started,3),queue=queue(c),free=shutil.disk_usage(c.root).free)
                snapshots.append(x)
                print("in progress",x["sec"],x["mappings"],x["local"],file=sys.stderr,flush=True)
            except Exception as exc:
                d["monitor_failure"]=str(exc)[:200]
                return
    t=threading.Thread(target=monitor)
    t.start()
    try:
        result,memory=c.invoke("install",UP,c.old)
    finally:
        done.set()
        t.join()
    d["foreground"]=result
    d["numeric_progress"]={k:v for k,v in memory.items() if isinstance(v,(int,float))}
    d["after_return"]=examine(c)
    if result["rc"]!=0 or not complete(d["after_return"]):
        d["before_any_further_cli"]=[]
        for _ in range(6):
            time.sleep(10)
            d["before_any_further_cli"].append(examine(c))
        raise AssertionError("incomplete single command, no automatic foreground retry")
    check(result["verdict"]=="installed" and result["server_check"]=="vsearch" and
          result["server_embedded"]==result["local_vectors"]==result["indexed"]==result["embedded"]==d["eligible"] and
          result["pending"]==result["failed"]==0,"false or incomplete progress")
    d["no_manual_continuation"]=not d.get("interrupt")
    c.continuity()
    c.covered(d["eligible"])
    c.native_identity()


def mapping(c):
    query=f"""SELECT json_build_array(d.source_path,d.id,ch.id,e.id,e.vector_id)
      FROM document_views d JOIN chunks ch ON ch.document_id=d.id AND ch.workspace_hash=d.workspace_hash
      JOIN embeddings e ON e.chunk_id=ch.id
      WHERE d.workspace_hash='{c.ws}' AND d.collection='conductor_summary' ORDER BY d.source_path"""
    return set(sql(c,query).splitlines())


def interrupt(c):
    d=c.observations
    command=[c.kit/"bin/conductor-install","install","--target",c.target,UP,c.old]
    with subprocess.Popen(**c.command(command,True,port=True),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          start_new_session=True) as child:
        start=time.monotonic()
        try:
            while child.poll() is None and time.monotonic()-start<120:
                time.sleep(.5)
                n=inventory(c)
                if n["mappings"]>=120:
                    break
        finally:
            if child.poll() is None:
                os.killpg(child.pid,signal.SIGKILL)
            child.communicate(timeout=15)
    d["interrupt"]={"signal_exit":child.returncode,"at_sec":round(time.monotonic()-start,3),"queue":idle(c)}
    state=examine(c)
    d["interrupt"]["at_stop"]=state
    check(child.returncode==-9 and 0<state["mapping_ids"]<d["eligible"],"missed partial publication")
    c.continuity()
    check(c.legacy_only_probe(),"premature switch")
    return mapping(c)


def probe(c,phase):
    d=c.observations
    def fresh():
        return restart(c.instance,c.pg,c.port,d["provider"])
    with fresh() as p:
        c.proc=p
        item,m=c.invoke("plan",UP,c.old)
        check(item["rc"]==0 and item["eligible"]==d["eligible"] and m["server_embedded"] is None,"dry run")
        if phase=="interrupt":
            partial=interrupt(c)
        else:
            observe_one(c)
    with fresh() as p:
        c.proc=p
        d["restart"]=examine(c)
        if phase=="interrupt":
            check(partial==mapping(c),"partial server mapping changed on restart")
            item,_=c.invoke("plan",UP,c.old)
            check(item["rc"]==0,"cannot preview interrupted upgrade")
            observe_one(c)
            check(partial<=mapping(c),"replaced partial identities")
            d["preserved_partial_mappings"]=len(partial)
        else:
            check(complete(d["restart"]) and d["after_return"]["sorted_mappings_sha256"]==
                  d["restart"]["sorted_mappings_sha256"],"restart coverage")
        count=d["eligible"]
        confirm(c,count)
        if phase=="maximum":
            rejected(c)
            health(c,count)
        d["after_retry"]=examine(c)
        check(complete(d["after_retry"]) and d["after_return"]["sorted_mappings_sha256"]==
              d["after_retry"]["sorted_mappings_sha256"],"duplicate or changed mapping after retry")
        if phase in ("calibration","main-calibration"):
            c.append(dict(c.record,item=99100,dispatch="ctx_detached",outcome="failed"),True)
            c.prior=tree(c.state,identity=True)
            samples=d["after_append"]=[]
            start=time.monotonic()
            for delay in (0,5,15,30,60):
                time.sleep(max(0,start+delay-time.monotonic()))
                x=examine(c)
                x["elapsed"]=round(time.monotonic()-start,3)
                samples.append(x)
                if complete(x) and x["eligible"]==count+1 and delay>=15:
                    break
            check(complete(samples[-1]) and samples[-1]["eligible"]==count+1,"detached append incomplete")
            health(c,count+1)
        d["final_queue"]=idle(c)
        d["final_hash"]=digest(c.ledger)
    rollback(c)


def execute(base,kit,deps,pins,phase,gate=None):
    private,r=trusted(base,kit,pins,deps)
    phases={BUILD:("calibration","maximum","interrupt"),LIFECYCLE:("calibration","main-calibration","interrupt")}
    check(phase in phases[r["release"]["base_commit"]],"build or phase")
    free=shutil.disk_usage(base).free
    check(free>4*1024**3,"low space")
    if phase=="maximum":
        test=json.loads(gate.read_bytes())
        check(test["phase"]=="calibration" and test["result"]=="pass" and test["release"]==r["release"] and
              test["service_stopped"] and test["cases"]["v9"]["no_manual_continuation"] and
              test["elapsed_s"]<300 and test["cases"]["v9"]["after_return"]["mapping_ids"]==513,"calibration")
    pin="main" if phase=="main-calibration" else "v9"
    old=checkout(base,private,pin,PINS[pin])
    source=tree(old,identity=True)
    r.update(phase=phase,free_start=free,result="blocked")
    d=r["cases"][pin]=dict(provider=r["release"]["provider_sha256"],operations=[])
    pg=deps/"pg"
    ready=False
    def after(n):
        if ready:
            c.instance=n
            probe(c,phase)
            if r["release"]["base_commit"]==LIFECYCLE:
                # Only write with the restored original after an explicit separator check.
                before=c.ledger.read_bytes()
                inode=c.ledger.stat().st_ino
                check(before.endswith(b"\n"),"no final LF after rollback")
                stamped=c.append(dict(c.record,item=99101,dispatch="ctx_follow",outcome="accepted"),False)
                c.prior=tree(c.state,identity=True)
                c.continuity()
                c.verify(True)
                check(c.legacy_only_probe() and c.ledger.stat().st_ino==inode,"post-rollback identity")
                d["historical_follow"]=dict(pin=stamped["policy_commit"],rows=len(c.ledger.read_bytes().splitlines()),
                                            prefix_preserved=True,verified=True)
    start=time.monotonic()
    try:
        with queue_service(base,pg,deps/"nano-brain",private/"libexec/conductor-memory",after_shutdown=after) as (port,proc,cfg):
            r["service"]=cfg
            c=Trial(base,private,old,"single-"+phase,(port,proc,True),d)
            c.pg=pg
            c.until=start+5400
            c.command_limit=3600 if phase=="maximum" else 240
            setup(c,8193 if phase=="maximum" else 513,
                  {"maximum":"maximum","main-calibration":"sample"}.get(phase,"unattended"))
            ready=True
        same(source,tree(old,identity=True),"historical checkout changed")
        check(ready and d.get("exact_rollback") and not d.get("monitor_failure"),"incomplete observations")
        r["result"]="pass"
    except Exception as exc:
        r.update(result="fail",error=str(exc)[:390],trace=[(Path(t.filename).name,t.lineno)
                 for t in traceback.extract_tb(exc.__traceback__)])
        print(r["error"],r["trace"],file=sys.stderr)
    r.update(elapsed_s=round(time.monotonic()-start,2),free_end=shutil.disk_usage(base).free,
             service_stopped="proc" in locals() and proc.returncode==0 and
             ("c" not in locals() or not hasattr(c,"instance") or not c.instance.exists()))
    return r


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        r=execute(Path(tmp),*(Path(x).resolve(strict=True) for x in sys.argv[1:4]),sys.argv[4],
                  Path(sys.argv[5]) if len(sys.argv)>5 else None)
        print(json.dumps(r,sort_keys=True,indent=2).replace(tmp,"$TMP"))
        sys.exit(int(r["result"]!="pass" or not r["service_stopped"]))
