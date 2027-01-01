"""Only synthetic projects. Reboot the same isolated DB, provider and queue after final writes."""
import contextlib
import json
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
import traceback

sys.path.insert(0,str(Path(__file__).resolve().parent))
from support import Observed, observe, verified
from run import PINS, UP, DOWN, check, checkout, same, tree, sha
from private_service import queue_service, sandbox, child, api, digest, BRAIN_SHA


@contextlib.contextmanager
def restart(n, pg, port, provider_sha):
    local=int((n/"provider.port").read_text())
    check(local!=port and int((n/"port").read_text())==port,"port changed")
    check(digest(n/"libexec/conductor-memory")==provider_sha and digest(n/"nano-brain")==BRAIN_SHA,
          "private binary mismatch")
    check(not (n/"db/postmaster.pid").exists() and "listen_addresses=''" in
          (n/"db/postgresql.conf").read_text(),"PG shutdown or binding")
    unix=f'(allow network-bind network-inbound (local unix-socket (subpath "{n}")))(allow network-outbound (remote unix-socket (subpath "{n}")))'
    restricted=f'(deny file-read* (subpath "/private/tmp"))(allow file-read* (subpath "{n}"))'
    def listen(p):
        return f'(allow network-bind network-inbound (local ip "localhost:{p}"))'
    def provider_ready(_):
        try:
            with socket.create_connection(("127.0.0.1",local),timeout=.3):
                return True
        except OSError:
            return False
    bind=restricted+listen(port)+f'(allow network-outbound (remote ip "localhost:{local}") (remote unix-socket (subpath "{n}")))'
    with child(sandbox(n,unix)+[pg/"bin/postgres","-D",n/"db"],n,n/"restart.pg",
               lambda text:"ready to accept connections" in text,signal.SIGINT) as db, \
         child(sandbox(n,restricted+listen(local))+[n/"libexec/conductor-memory","serve-embeddings",str(local)],
               n,n/"restart.embed",provider_ready,signal.SIGTERM) as provider, \
         child(sandbox(n,bind)+[n/"nano-brain","serve"],n,n/"restart.brain",
               lambda t:f'"addr":"127.0.0.1:{port}"' in t,signal.SIGTERM) as brain:
        status=api(port,"/api/status")
        check(api(port,"/health")["ready"] and status["queue_capacity"]>0 and
              status["pg_status"]=="healthy" and status["active_provider"]=="ollama","restart unhealthy")
        yield brain
    check(all(x.poll() is not None for x in (db,provider,brain)),"live process")


def fail(d,exc):
    d.setdefault("errors",[]).append(dict(error=str(exc)[:300],line=traceback.extract_tb(exc.__traceback__)[-1].lineno))
    d["result"]="fail"


def assess(c,phase):
    d=c.observations
    expected=d["expected_health"]
    item,r=c.poll(phase,stable_pending=expected=="pending")
    # Keep the verify result even when status is out of range or pending.
    before=tree(c.target,identity=True)
    v,_=observe(c,"verify")
    d[phase]=dict(status=item,verify=v)
    same(before,tree(c.target,identity=True),"verify")
    c.continuity()
    c.covered(4 if expected=="ready" else 3)
    if expected=="ready":
        check(item["rc"]==0 and item["eligible"]==item["embedded"]==item["indexed"]==4
              and item["pending"]==item["failed"]==0 and item["server_check"]=="vsearch"
              and v["rc"]==0 and not v["failed_checks"],"unhealthy at valid limit")
    else:
        if expected=="pending":
            check(item["rc"]==1 and item["pending"]==1 and item["eligible"]==4 and
                  item["embedded"]==3,"pending control did not expose outstanding row")
        else:
            check(item["rc"]==2 and "8192" in (item["error"] or ""),"oversized status")
        check(v["rc"]==1 and set(v["failed_checks"])=={"nano_brain"},"verify overstated readiness")
    c.native_identity()


def start(c,lines,lf,waiting):
    d=c.observations
    c.setup(True)
    c.seed()
    c.append(dict(c.record,item=712,dispatch="ctx_third",outcome="failed"),False)
    first,second,third=c.ledger.read_bytes().splitlines(keepends=True)
    raw=first+second+b"\n"*(lines-3)+(third if lf else third[:-1])
    if lines!=3:
        c.ledger.rename(c.root/"original")
        c.ledger.write_bytes(raw)
        c.ledger.chmod(0o600)
    c.prior=tree(c.state,identity=True)
    c.continuity()
    c.verify(True)
    d.update(lines=len(raw.splitlines()),lf=raw.count(b"\n"),historical_records=3,recorded_commit=c.rev)
    before=tree(c.target,identity=True)
    for verb in ("plan","install"):
        d[verb],_=observe(c,verb,UP,c.old)
        if verb=="plan" or d[verb]["rc"]!=0:
            same(before,tree(c.target,identity=True),"change on "+verb)
    if d["install"]["rc"]==0:
        waiting.append(c)
        c.continuity()
        c.covered(3)
    if lines>8192:
        check(all(d[v]["rc"]==2 and "8192" in (d[v]["error"] or "") for v in ("plan","install")),
              "accepted over 8192 logical lines")
        c.verify(True)
        check(c.legacy_only_probe(),"changed on refusal")
        d.update(unchanged=True,result="pass")
        return
    check(all(d[v]["rc"]==0 and d[v]["eligible"]==3 for v in ("plan","install")),"rejected in-range input")
    c.verify(False)
    c.check_backup()
    c.native_identity()
    # Separate fault control. The appender and detached child cannot reach any endpoint.
    # No network restriction is lifted on any historical command.
    port=c.port
    try:
        if lines==3:
            c.port=None
        row=c.append(dict(c.record,item=713,dispatch="ctx_last",outcome="abandoned"),True)
    finally:
        c.port=port
    after=c.ledger.read_bytes()
    check(len(after.splitlines())==lines+1 and json.loads(after.splitlines()[-1])==row,"wrong last row")
    c.prior=tree(c.state,identity=True)
    health="pending" if lines==3 else "ready" if lines==8191 else "over"
    d.update(append_rc=0,bytes_retained=after.startswith(raw),lines_after=lines+1,
             expected_health=health,last_write_sha256=sha(after))
    assess(c,"after_append")


def finish(c):
    d=c.observations
    c.port=None
    c.continuity()
    d["rollback_plan"],_=observe(c,"plan",DOWN,c.old)
    check(d["rollback_plan"]["rc"]==0,"rollback plan")
    d["rollback"],_=observe(c,"install",DOWN,c.old)
    check(d["rollback"]["rc"]==0 and d["rollback"]["verdict"]=="rolled_back","rollback failed")
    c.restored()
    if "last_write_sha256" in d:
        check(digest(c.ledger)==d["last_write_sha256"],"lost post-upgrade data")
        d["exact_last_write_after_rollback"]=True
    if not d.get("errors"):
        check("after_restart" in d,"restart missing")
        d["result"]="pass"


def exercise(base,kit,deps,report,name,pin):
    old=checkout(base,kit,name,pin)
    original=tree(old,identity=True)
    waiting=[]
    pg=deps/"pg"
    def post(n):
        with restart(n,pg,port,report["release"]["provider_sha256"]) as new:
            for c in waiting:
                c.proc=new
                if "last_write_sha256" not in c.observations:
                    continue
                try:
                    check(digest(c.ledger)==c.observations["last_write_sha256"],"changed during restart")
                    assess(c,"after_restart")
                except Exception as exc:
                    fail(c.observations,exc)
        for c in waiting:
            try:
                finish(c)
            except Exception as exc:
                fail(c.observations,exc)
    with queue_service(base,pg,deps/"nano-brain",kit/"libexec/conductor-memory",after_shutdown=post) as (port,proc,cfg):
        for lines,lf in [(i,end) for i in (8191,8192,8193) for end in (True,False)]+[(3,True)]:
            label=name+"-"+(f"{lines}-"+("lf" if lf else "no-lf") if lines!=3 else "offline-writer")
            d=report["cases"][label]={}
            try:
                c=Observed(base,kit,old,label,(port,proc,True),d)
                start(c,lines,lf,waiting)
            except Exception as exc:
                fail(d,exc)
    check(proc.returncode==0,"service stop")
    same(original,tree(old,identity=True),"historical checkout")
    report.setdefault("services",{})[name]=dict(cfg,stopped=True,restart_stopped=True)
    for label,d in report["cases"].items():
        if label.startswith(name+"-"):
            print(label,d.get("result"),d.get("errors",""),file=sys.stderr)


if __name__=="__main__":
    os.umask(0o077)
    kit,deps,trusted=[Path(a).resolve(strict=True) for a in sys.argv[1:]]
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        base=Path(tmp)
        private,report=verified(base,kit,trusted,deps)
        for name,pin in PINS.items():
            exercise(base,private,deps,report,name,pin)
        print(json.dumps(report,indent=2,sort_keys=True).replace(tmp,"$TMP"))
        sys.exit(int(any(d.get("result")!="pass" for d in report["cases"].values())))
