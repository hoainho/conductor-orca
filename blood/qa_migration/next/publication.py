"""Serial, bounded publication exercise. Accept only a pinned integrated archive."""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback

sys.path.insert(0,str(Path(__file__).resolve().parent))
from support import Observed, verified
from limits import bank, typed, wire, make, TYPES, TOPICS, MAX
from pairs import restart
from private_service import api, digest, sandbox, environment, queue_service
from run import PINS, UP, DOWN, check, checkout, git, sha, tree, same, mode

MODEL="apple-en-512-r1"
BUILD="3098341a59d2b6a2170088ad27839026aba8deac"
BUILDS={BUILD:("8e93b16ec3e8738db0c1bc6f26a0081738dfcb43",312),
        "fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a":("04a1533ac26f512947a8756982cf908f1eb1de95",326),
        "32cf07a131a00e4d087d0f2dce284fbbb2ef9821":("1204f1a8867b04873090257f215105e8b8a716fb",321),
        "9d712b80add528def0fa15ec51761e6c4a6ab5fb":("55d2f6a3206b2f5c8d9d42f8770c726e143c83a7",316)}
MIB=2**20
EDGES={f"edge-{pin}-{ending}":pin for pin in PINS for ending in ("lf","tail")}


def H(s):
    return sha(s.encode())


def keys(c):
    expected={}
    for line in c.ledger.read_bytes().splitlines():
        if not line.strip():
            continue
        row=json.loads(line)
        if "worktree_path" in row:
            continue
        outcome=row["outcome"]
        summary=f"Task outcome. The implement task was {outcome}."
        key=H("orca-ledger.jsonl\n"+sha(wire(row))+"\n"+summary)
        expected[key]=(outcome,summary)
    for name,(kind,_) in TYPES.items():
        if (c.state/name).exists():
            for topic in TOPICS:
                expected[H(name+"\n"+H(kind+"\n"+topic))]=(topic,None)
    return expected


def sql(c,query):
    n=c.instance
    check(n.parent==Path("/private/tmp") and (n/"db/postmaster.pid").exists() and
          int((n/"port").read_text())==c.port,"wrong private db")
    cmd=sandbox(n,f'(allow network-outbound (remote unix-socket (subpath "{n}")))')+[
        c.pg/"bin/psql","-XAtq","-v","ON_ERROR_STOP=1","-h",n,"-d","postgres","-c",
        "BEGIN READ ONLY; SET LOCAL statement_timeout='15s'; "+query+"; COMMIT"]
    proc=subprocess.run(cmd,env=environment(n),cwd=n,capture_output=True,timeout=20,text=True)
    check(proc.returncode==0,"SQL "+proc.stderr[-220:])
    return proc.stdout.strip()


def inventory(c,detail=False):
    check(re.fullmatch("[0-9a-f]{64}",c.ws),"workspace")
    query=f""" FROM document_views d LEFT JOIN chunks ch ON ch.document_id=d.id
      AND ch.workspace_hash=d.workspace_hash LEFT JOIN embeddings e ON e.chunk_id=ch.id
      LEFT JOIN embedding_vectors v ON v.id=e.vector_id
      WHERE d.workspace_hash='{c.ws}' AND d.collection='conductor_summary'"""
    data=sql(c,"SELECT json_build_array(count(*),count(distinct d.source_path),count(distinct d.id),"
              "count(distinct ch.id),count(distinct e.id),count(distinct v.id),count(v.embedding))"+query)
    m=dict(zip(("rows","paths","documents","chunks","mappings","vector_blobs","embedded"),json.loads(data)))
    m["local"]=len(c.vector_files()) if c.index.exists() else 0
    m["pg_bytes"]=int(sql(c,"SELECT pg_database_size(current_database())"))
    if detail:
        rows=sql(c,"SELECT json_build_array(d.source_path,d.content,d.id,ch.id,e.id,v.id,vector_dims(v.embedding))"
                 +query+" ORDER BY d.source_path")
        m["mapping_sha256"]=H(rows)
        expected=keys(c)
        seen=set()
        for line in rows.splitlines():
            path,summary,doc,chunk,mapping,vector,dims=json.loads(line)
            key=path.rsplit("/",1)[-1]
            check(key in expected and key not in seen and path=="session://conductor/"+c.ws+"/legacy/"+key,"server source")
            topic,body=expected[key]
            check((summary==body if body else topic in summary) and dims==768,"wrong server content or dimension")
            check(all(v is not None for v in (doc,chunk,mapping,vector)),"missing active mapping")
            seen.add(key)
            data=json.loads((c.index/H(MODEL+"\n"+c.ws+"\n"+key)).read_bytes())
            check(data["content_hash"]==H(summary) and data["model"]==MODEL,"local content binding")
        check(seen==set(expected),"server coverage")
        m["matched_paths_and_content"]=len(seen)
    return m


def queue(c):
    q=api(c.port,"/api/status")
    return {k:q[k] for k in ("queue_depth","queue_pending","embedding_queue_depth","pg_status")}


def idle(c):
    for _ in range(40):
        q=queue(c)
        if q["pg_status"]=="healthy" and all(q[k]==0 for k in ("queue_depth","queue_pending","embedding_queue_depth")):
            return q
        time.sleep(.25)
    raise AssertionError("queue still active "+str(q))


class Trial(Observed):
    def covered(self,count=None):
        ids=[H(MODEL+"\n"+self.ws+"\n"+k) for k in keys(self)]
        files=["file-orca-ledger.jsonl"]+["file-"+f for f in TYPES if (self.state/f).exists()]
        body="\n".join(sorted(files+ids))
        receipt="v1\n"+self.ws+"\n"+H(self.ws+"\n"+body)+"\n"+body
        stamp=H(receipt)
        names={p.name for p in self.index.iterdir()}
        witnesses={n for n in names if re.fullmatch(r"\.covered-[a-f0-9]{64}",n)}
        log=dict(parts=len(receipt.splitlines()),bytes=len(receipt),vectors=len(ids),file_markers=len(files),
                 witnesses=len(witnesses),expected_hash=stamp,actual_hash=digest(self.receipt))
        self.observations.setdefault("receipts",[]).append(log)
        check(mode(self.index)==0o700 and not self.index.is_symlink(),"private index")
        check(self.receipt.read_text()==receipt and len(receipt)<=MIB and ".covered-"+stamp in witnesses,"source receipt")
        check(names==set(ids)|witnesses|{"service"} and (count is None or len(ids)==count),"vector coverage")
        for p in (self.receipt,*self.index.iterdir()):
            s=p.lstat()
            check(stat.S_ISREG(s.st_mode) and mode(p)==0o600 and s.st_nlink==1 and s.st_uid==os.getuid(),"private file")
            if p.name in witnesses:
                check(p.read_text()==p.name[9:],"witness")
        cfg=json.loads((self.index/"service").read_bytes())
        check(cfg["workspace"]==self.ws and int(cfg["port"])==self.saved_port,"wrong endpoint")
        log["verified"]=True

    def invoke(self,verb,*flags):
        left=self.until-time.monotonic()
        check(left>0,"wall budget exhausted")
        check(shutil.disk_usage(self.root).free>2*1024**3,"low free space")
        command=[self.kit/"bin/conductor-install",verb,"--target",self.target,*flags]
        opts=self.command(command,True,port=UP in flags)
        opts["args"]=["/usr/bin/time","-l"]+opts["args"]
        start=time.monotonic()
        item={"command":verb+" "+" ".join(str(x) for x in flags if isinstance(x,str))}
        self.observations["operations"].append(item)
        p=subprocess.Popen(**opts,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        try:
            out,err=p.communicate(timeout=min(getattr(self,"command_limit",480),left))
        except subprocess.TimeoutExpired:
            os.killpg(p.pid,signal.SIGKILL)
            p.communicate()
            item["timeout"]=True
            raise
        item.update(rc=p.returncode,sec=round(time.monotonic()-start,3))
        rss=re.search(rb"(\d+)\s+maximum resident set size",err)
        if rss:
            item["rss_bytes"]=int(rss[1])
        if DOWN in flags:
            item["warnings"]=[x for x in err.decode(errors="replace").splitlines() if x.startswith("Warning!")]
        result=json.loads(out)
        mem=result.get("memory") or {}
        item.update(verdict=result.get("verdict"),error=result.get("error"))
        item.update({k:mem[k] for k in ("eligible","embedded","indexed","local_vectors","server_embedded","server_check",
             "pending","failed","new_documents","new_vectors","deferred","pending_task_records","recall_status","selected_verified") if k in mem})
        if verb=="verify":
            item["failures"]=[v for v in result["checks"] if not v["ok"]]
        print(item,file=sys.stderr,flush=True)
        return item,mem


def setup(c,n,scope):
    c.setup(True)
    c.seed()
    rows=bank(c,3 if scope in EDGES else n,scoped=scope=="tail",controls=scope=="maximum")
    if scope in EDGES:
        # Three different old events, plus repetitions and blank physical lines.
        parts=rows[:2]+[b"",b" ",b"\t",b"\r",b" \t\r"]+[rows[2]]*(n-2)
        make(c,b"\n".join(parts)+(b"\n" if scope.endswith("-lf") else b""))
        c.observations.update(duplicates=n-3,blank_lines=5,initial_lf=c.ledger.read_bytes().count(b"\n"))
    elif scope=="maximum":
        # Run the real v9 serialized append primitive in a single isolated interpreter.
        check(c.rev==PINS["v9"],"v9 needed for append_once")
        code="""import json,sys
sys.path.insert(0,sys.argv[1])
from conductor_orca.ledger import append_once
for raw in sys.stdin.buffer:
    append_once(sys.argv[2],json.loads(raw))
"""
        p=subprocess.run(**c.command([sys.executable,"-IB","-c",code,c.old,c.ledger],False),
                         input=b"\n".join(rows[2:]),capture_output=True,timeout=120)
        check(p.returncode==0 and c.ledger.read_bytes()==b"\n".join(rows)+b"\n","genuine v9 batch")
        c.observations["append_once_count"]=n-2
    else:
        make(c,b"\n".join(rows)+(b"" if scope=="tail" else b"\n"))
    if scope=="bytes":
        make(c,c.ledger.read_bytes().rstrip(b"\n").ljust(MAX,b" "))
    if scope in ("maximum","tail","sample","bytes"):
        typed(c)
    c.prior=tree(c.state,identity=True)
    c.continuity()
    c.verify(True)
    c.observations.update(records=n,recorded_commit=c.rev,initial_bytes=c.ledger.stat().st_size,
                          initial_hash=digest(c.ledger),eligible=len(keys(c)))
    expected=(3 if scope=="tail" or scope in EDGES else n)+(48 if scope in ("maximum","tail","sample","bytes") else 0)
    check(len(keys(c))==expected,"distinct source count")
    return expected


def check_inventory(m,count):
    check(all(m[k]==count for k in ("rows","paths","documents","chunks","mappings","embedded","local")),
          "mapping totals "+str(m))


def batch(c,count,completed,*,observe_only=False):
    item,m=c.invoke("install",UP,c.old)
    item["queue"]=idle(c)
    item["inventory"]=inventory(c)
    c.continuity()
    print("database inventory",item["inventory"],file=sys.stderr,flush=True)
    new=min(512,count-completed)
    total=completed+new
    check(item["rc"]==(3 if total<count else 0),"batch exit")
    check(m["eligible"]==count and m["pending"]==count-total and m["failed"]==0 and
          m["new_vectors"]==m["new_documents"]==new and m["embedded"]==m["server_embedded"]==total,
          "batch progress")
    check_inventory(item["inventory"],total)
    if total<count:
        check("batch saved" in item["error"].lower() and m["deferred"]==count-total,"unrecognized exit 3")
        if not observe_only:
            check(c.legacy_only_probe(),"premature switch")
    return total


def health(c,count):
    item,m=c.invoke("plan","--status")
    check(item["rc"]==0 and m["pending"]==m["failed"]==0 and m["server_check"]=="vsearch" and
          m["eligible"]==m["local_vectors"]==m["server_embedded"]==m["indexed"]==m["embedded"]==count,"status")
    c.covered(count)
    item,_=c.invoke("verify")
    check(item["rc"]==0 and not item["failures"],"native verify")
    c.native_identity()
    c.continuity()


def confirm(c,count):
    health(c,count)
    d=c.observations
    before=inventory(c,True)
    d["server"]=before
    check_inventory(before,count)
    probes={"pending task":"pending","records accepted":None}
    if count in (4,514):
        probes["failed task"]="failed"
    if count==8241:
        probes.update({"failed task":"failed","abandoned task":"abandoned"})
    for phrase,outcome in probes.items():
        item,m=c.invoke("plan","--recall",phrase)
        hit=m.get("nearest")
        check(item["rc"]==0,"recall failed")
        if outcome:
            key=next(k for k,v in keys(c).items() if v[0]==outcome)
            verified=(m["server_check"]=="vsearch" and m["embedded"]==count and m["pending"]==0
                      if count==4 else m["selected_verified"])
            check(verified and hit["match"]=="ledger_outcome" and hit["trusted"] is False
                  and hit["source"]=="session://conductor/"+c.ws+"/legacy/"+key,"known event")
        else:
            check(m["recall_status"]=="ambiguous" and hit is None,"ambiguous outcome")
    snapshot=tree(c.target,identity=True)
    item,m=c.invoke("install",UP,c.old)
    check(item["rc"]==0 and item["verdict"]=="unchanged" and m["pending"]==m["new_vectors"]==m["new_documents"]==0,"rerun")
    same(snapshot,tree(c.target,identity=True),"idempotence")
    d["retry_server"]=inventory(c,True)
    check(before["mapping_sha256"]==d["retry_server"]["mapping_sha256"],"mapping drift")
    check_inventory(d["retry_server"],count)


def rejected(c):
    original=tree(c.target,identity=True)
    row=dict(c.record,item=102002,dispatch="ctx_over",outcome="failed")
    p=subprocess.run(**c.command([c.bin/"ledger-append"],True),input=wire(row),capture_output=True,timeout=30)
    c.observations["over_append"]={"rc":p.returncode,"error":p.stderr.decode()[:350]}
    same(original,tree(c.target,identity=True),"over-limit append")
    check(p.returncode==2 and b"8193" in p.stderr,"capacity refusal")
    c.observations["over_append"]["unchanged"]=True


def last_append(c):
    d=c.observations
    check(d["planned_exclusions"]["duplicates"]==8189,"wrong duplicate count")
    health(c,3)
    raw=c.ledger.read_bytes()
    added=c.append(dict(c.record,item=102001,dispatch="ctx_final",outcome="failed"),True)
    current=c.ledger.read_bytes()
    check(current==raw+(b"" if raw.endswith(b"\n") else b"\n")+wire(added)+b"\n","append bytes")
    records=sum(bool(x.strip()) for x in current.split(b"\n"))
    check(records==8193,"wrong last append count")
    previous=c.prior
    c.prior=tree(c.state,identity=True)
    for key in previous:
        check(c.prior[key]==previous[key] if key!=c.ledger.name else
              c.prior[key][:3]==previous[key][:3] and c.prior[key][-2]==previous[key][-2],"state drift")
    d.update(last_append_hash=sha(current),last_records=records,added_separator=not raw.endswith(b"\n"))
    for _ in range(60):
        item,m=c.invoke("plan","--status")
        if item["rc"]==0:
            break
        check((item["rc"]==2 and "busy" in item["error"]) or
              (item["rc"]==1 and m["pending"]>0),"last append status")
        time.sleep(1)
    check(item["rc"]==0 and m["embedded"]==4,"last append not published")
    health(c,4)
    d["before_restart"]=inventory(c,True)
    check_inventory(d["before_restart"],4)
    return 4


def observe_scheduling(c):
    """No second Conductor command or restart during either observation."""
    from values import examine, complete
    d=c.observations
    def snapshots(delay):
        start=time.monotonic()
        rows=[]
        for t in delay:
            time.sleep(max(0,start+t-time.monotonic()))
            sample=examine(c)
            sample.update(elapsed=round(time.monotonic()-start,3),local=len(c.vector_files()),
                          receipt_present=c.receipt.is_file(),
                          toolkit="legacy" if (c.mark/"toolkit").resolve()==c.old else "other")
            rows.append(sample)
        return rows
    completed=batch(c,513,0,observe_only=True)
    d["first_batch"]=inventory(c)
    initial=tree(c.target,identity=True)
    wait=d["idle_after_first_install"]=snapshots((0,10,30,60))
    same(initial,tree(c.target,identity=True),"autonomous changes after saved batch")
    check(all(v["mapping_ids"]==v["local"]==512 and v["missing_identities"]==1 and
              v["toolkit"]=="legacy" and not complete(v) and not v["queue"]["queue_pending"] and
              not v["queue"]["queue_depth"] and not v["queue"]["embedding_queue_depth"] for v in wait),"unsolicited publication")
    check(batch(c,513,completed)==513,"second install")
    d["after_manual_retry"]=examine(c)
    check(complete(d["after_manual_retry"]),"missing source on retry")
    health(c,513)
    c.append(dict(c.record,item=99100,dispatch="ctx_detached",outcome="failed"),True)
    c.prior=tree(c.state,identity=True)
    wait=d["idle_after_append"]=snapshots((0,5,15,30))
    check(complete(wait[-1]) and wait[-1]["eligible"]==wait[-1]["local"]==514,"append refresh")
    d["before_restart"]=inventory(c,True)
    check_inventory(d["before_restart"],514)
    return 514


def scenario(c,scope,n):
    d=c.observations
    provider=d["provider"]
    def live():
        return restart(n,c.pg,c.port,provider)
    count=d["eligible"]
    with live() as proc:
        c.proc=proc
        item,m=c.invoke("plan",UP,c.old)
        check(item["rc"]==0 and m["eligible"]==count and m["server_embedded"] is None,"plan")
        d["planned_exclusions"]=m["reasons"]
        try:
            if scope=="unattended":
                count=completed=observe_scheduling(c)
            else:
                completed=batch(c,count,0)
        except Exception:
            d["end_inventory"]=inventory(c)
            raise
        if scope!="unattended":
            d["first_batch"]=inventory(c)
        if scope in EDGES:
            count=completed=last_append(c)
    with live() as proc:
        c.proc=proc
        try:
            d["restart"]=inventory(c)
            check_inventory(d["restart"],completed)
            while completed<count:
                completed=batch(c,count,completed)
            if scope=="pilot":
                health(c,512)
                c.append(dict(c.record,item=520001,dispatch="ctx_next",outcome="failed"),True)
                c.prior=tree(c.state,identity=True)
                for _ in range(60):
                    item,m=c.invoke("plan","--status")
                    if item["rc"]==0:
                        break
                    check((item["rc"]==2 and "busy" in item["error"]) or
                          (item["rc"]==1 and m["pending"]>0),"append status")
                    time.sleep(1)
                count=513
                check(item["rc"]==0 and m["embedded"]==count,"513 not indexed")
            confirm(c,count)
            if scope=="maximum":
                # Also available as a read-only sidecar for an in-flight run.
                from values import examine, complete
                d["values"]=examine(c)
                check(complete(d["values"]),"maximum stored values")
            if scope=="unattended":
                from values import examine, complete
                d["after_restart_and_retry"]=examine(c)
                check(complete(d["after_restart_and_retry"]) and
                      d["before_restart"]["mapping_sha256"]==d["retry_server"]["mapping_sha256"],"restart coverage")
            if scope in ("maximum","tail","bytes") or scope in EDGES:
                rejected(c)
                health(c,count)
            if scope in EDGES:
                check(d["server"]["mapping_sha256"]==d["before_restart"]["mapping_sha256"],"restart drift")
                check(digest(c.ledger)==d["last_append_hash"],"last write drift")
            d["final_queue"]=idle(c)
            d["final_hash"]=digest(c.ledger)
        finally:
            d["end_inventory"]=inventory(c)
    rollback(c)


def rollback(c):
    d=c.observations
    d["stopped_before_rollback"]=True
    c.port=None
    c.check_backup()
    inode=c.backup.stat().st_ino
    native=(c.mark/"manifest.json").read_bytes()
    archive=".blood-rollback-"+sha((c.backup/"original").read_bytes()+native)+"-"+str(inode)
    saved=tree(c.bin)
    check(c.invoke("plan",DOWN,c.old)[0]["rc"]==0,"rollback preview")
    check(c.invoke("install",DOWN,c.old)[0]["verdict"]=="rolled_back","rollback")
    retired=c.mark/archive
    check(not c.backup.exists() and retired.stat().st_ino==inode and mode(retired)==0o700,"archive identity")
    check((retired/"manifest.json").read_bytes()==native,"wrong retired manifest")
    same(saved,tree(retired/"bin"),"retired native wrappers")
    omit=["state",".blood-index",".blood-sources",archive]
    if c.rev==PINS["main"]:
        origin=c.mark/".blood-main-origin"
        contents=[archive]+[(retired/f).read_text() for f in ("original","manifest.json","config.copy","seal")]+[c.receipt.read_text()]
        check(mode(origin)==0o600 and origin.read_text()=="\n".join([archive,H("\n".join(contents)),contents[-1]]),"main origin")
        omit.append(origin.name)
    same(c.original,tree(c.target,omit=tuple(".conductor-orca/"+f for f in omit)),"historical managed files")
    c.continuity()
    c.covered()
    c.verify(True)
    check(c.legacy_only_probe(),"legacy execution")
    d.update(exact_rollback=True,retired_native_verified=True,origin_present=c.rev==PINS["main"])
    check(digest(c.ledger)==d["final_hash"],"rollback bytes")
    d["preserved_bytes"]=c.ledger.stat().st_size


def run(base,kit,deps,trusted,scope,gate):
    private,report=verified(base,kit,trusted,deps)
    parent,entries=BUILDS[report["release"]["base_commit"]]
    check(report["verified"]["bundle_entries"]==entries and
          git(base,"-C",private,"show","-s","--format=%P","HEAD")==parent,"target")
    count=8192 if scope in EDGES else {"pilot":512,"sample":465,"maximum":8193,"tail":8193,"bytes":3,"unattended":513}[scope]
    name=EDGES.get(scope,"main" if scope in ("pilot","tail","bytes") else "v9")
    free=shutil.disk_usage(base).free
    check(free>4*1024**3,"insufficient free space")
    if scope=="maximum":
        check(len(gate)==2,"pilot and sample evidence required")
        for path,phase in zip(gate,("pilot","sample")):
            old=json.loads(path.read_bytes())
            check(old["release"]==report["release"] and old["phase"]==phase and old["result"]=="pass"
                  and old["service_stopped"] and old["elapsed_s"]<300,"calibration")
    report.update(phase=scope,free_start=free,result="blocked")
    old=checkout(base,private,name,PINS[name])
    original=tree(old,identity=True)
    pg=deps/"pg"
    d=report["cases"][name]=dict(provider=report["release"]["provider_sha256"],operations=[])
    started=time.monotonic()
    ready=False
    def run_private(n):
        if ready:
            c.instance=n
            scenario(c,scope,n)
    try:
        with queue_service(base,pg,deps/"nano-brain",private/"libexec/conductor-memory",after_shutdown=run_private) as (port,proc,cfg):
            report["service"]=cfg
            c=Trial(base,private,old,"case-"+scope,(port,proc,True),d)
            c.pg=pg
            c.until=started+5400
            setup(c,count,scope)
            ready=True
        same(original,tree(old,identity=True),"old checkout")
        report["result"]="pass"
    except Exception as exc:
        report.update(result="fail",error=str(exc)[:450],trace=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)])
        print(report["error"],report["trace"],file=sys.stderr)
    report.update(elapsed_s=round(time.monotonic()-started,2),free_end=shutil.disk_usage(base).free,
                  service_stopped="proc" in locals() and proc.returncode==0 and
                  ("c" not in locals() or not hasattr(c,"instance") or not c.instance.exists()))
    return report


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        result=run(Path(tmp),*(Path(x).resolve(strict=True) for x in sys.argv[1:4]),sys.argv[4],list(map(Path,sys.argv[5:])))
        print(json.dumps(result,indent=2,sort_keys=True).replace(tmp,"$TMP"))
        sys.exit(int(result["result"]!="pass" or not result["service_stopped"]))
