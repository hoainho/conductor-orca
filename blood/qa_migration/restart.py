"""Quiesce, copy per guide, restore at the same private paths, start the same isolated binaries."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import traceback

sys.path.insert(0,str(Path(__file__).resolve().parent))
from integrated import Witness
from frozen import copy_verified, INTEGRATED, NEW_NATIVE, NEW_RECORD
from run import check, same, sha, tree, checkout, PINS, UP, DOWN
from private_service import queue_service, child, digest, sandbox, environment, verify_dependencies, api, BRAIN_SHA


def backup(c,n,base):
    safe=base/"safe"
    safe.mkdir(mode=0o700)
    def call(*args):
        r=subprocess.run(args,env=environment(base),cwd=safe,stdin=subprocess.DEVNULL,
                         capture_output=True,timeout=50)
        check(r.returncode==0,Path(args[0]).name+" rc "+str(r.returncode))
        return r.stdout
    check(not (n/"db/postmaster.pid").exists(),"PG still running")
    items={"project":c.target,"database":n/"db","profile":n/"home/.nano-brain",
           "python":c.old,"native":c.kit}
    for key,path in items.items():
        m=safe/(key+".mtree")
        m.write_bytes(call("/usr/sbin/mtree","-c","-k","type,uid,gid,mode,link,sha256digest","-p",path))
        call("/usr/bin/ditto",path,safe/key)
        call("/usr/sbin/mtree","-f",m,"-p",safe/key)
    sums=safe/"SHA256"
    sums.write_bytes(call("/usr/bin/shasum","-a","256",*(x+".mtree" for x in items)))
    trusted=digest(sums)
    check(digest(sums)==trusted,"archive manifest changed")
    call("/usr/bin/shasum","-a","256","-c",sums)
    for key,path in items.items():
        m=safe/(key+".mtree")
        saved=path.with_name(path.name+"-offline")
        path.rename(saved)
        check(not path.exists() and not path.is_symlink(),"occupied restore location")
        call("/usr/sbin/mtree","-f",m,"-p",safe/key)
        call("/usr/bin/ditto",safe/key,path)
        call("/usr/sbin/mtree","-f",m,"-p",path)
        same(tree(saved),tree(path),"restored "+key)
    c.observations["verified_trees"]=list(items)
    c.cfg=tree(c.mark,identity=True)["config.json"]
    c.prior=tree(c.state,identity=True)


def restored(c,base,n,pg,selection):
    backup(c,n,base)
    port=int((n/"port").read_text())
    local=int((n/"provider.port").read_text())
    check(c.port==port and port!=local and c.ws==sha(str(c.target.resolve()).encode()),"wrong workspace")
    check(digest(n/"libexec/conductor-memory")==NEW_NATIVE and digest(n/"nano-brain")==BRAIN_SHA
          and digest(c.kit/"blood-release.json")==NEW_RECORD,"binary mismatch")
    check("listen_addresses=''" in (n/"db/postgresql.conf").read_text(),"expected socket-only PG")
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
        c.proc=brain
        check(api(port,"/health")["ready"] and api(port,"/api/status")["queue_capacity"]>0,"queue offline")
        c.continuity()
        r=c.installer("plan","--status")
        c.check_memory(r,3,0)
        c.verify(False)
        c.native_identity()
        hit=c.installer("plan","--recall","pending task")["memory"]["nearest"]
        check(hit==selection and hit["match"]=="ledger_outcome","event identity changed")
        c.observations.update(same_event_and_workspace=True, same_endpoint=True)
        c.append(dict(c.record,item=304,dispatch="ctx_restart",outcome="abandoned"),True)
        c.prior=tree(c.state,identity=True)
        c.wait_after_write(4)
        c.verify(False)
    check(all(x.poll() is not None for x in (db,provider,brain)),"children still live")
    c.observations["restart_children_stopped"]=True
    c.port=None
    c.installer("plan",DOWN,c.old)
    check(c.installer("install",DOWN,c.old)["verdict"]=="rolled_back","rollback")
    c.restored()
    c.append(dict(c.record,item=305,dispatch="ctx_legacy",outcome="accepted"),False)
    check(len(c.ledger.read_bytes().splitlines())==5,"post-restart writes")
    c.observations.update(rows=5, offline_rollback=True)


def exercise(base,release,deps,name,pin,d):
    for item in ("tmp","home"):
        (base/item).mkdir()
    kit,identity=copy_verified(base,release)
    check(identity["base_commit"]==INTEGRATED,"package")
    old=checkout(base,kit,name,pin)
    pg,brain=deps/"pg",deps/"nano-brain"
    ready=False
    def post(n):
        if ready:
            restored(c,base,n,pg,selection)
    with queue_service(base,pg,brain,kit/"libexec/conductor-memory",after_shutdown=post) as (port,proc,cfg):
        d["service"]=cfg
        c=Witness(base,kit,old,name+"-restore",(port,proc,True),d)
        c.setup(True)
        c.seed()
        c.installer("plan",UP,old,port=True)
        c.check_memory(c.installer("install",UP,old,port=True),2,2)
        c.append(dict(c.record,item=303,dispatch="ctx_prior",outcome="failed"),True)
        c.prior=tree(c.state,identity=True)
        c.wait_after_write()
        c.verify(False)
        selection=c.installer("plan","--recall","pending task")["memory"]["nearest"]
        check(selection and selection["match"]=="ledger_outcome","no selection")
        ready=True
    check(proc.returncode==0 and d["restart_children_stopped"],"service stop")
    return identity


if __name__=="__main__":
    os.umask(0o077)
    release=Path(sys.argv[1]).resolve()
    deps=Path(sys.argv[2])
    report=dict(cases={},dependencies=verify_dependencies(deps/"pg",deps/"nano-brain"))
    for name,pin in PINS.items():
        d=report["cases"][name]={}
        with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
            try:
                report["release"]=exercise(Path(tmp),release,deps,name,pin,d)
                d["result"]="pass"
            except Exception as e:
                d.update(result="fail",error=str(e).replace(tmp,"$TMP")[:280],
                         lines=[f.lineno for f in traceback.extract_tb(e.__traceback__) if f.filename==__file__])
            print(name,d["result"],d.get("error",""),file=sys.stderr)
    print(json.dumps(report,indent=2,sort_keys=True))
    sys.exit(int(any(x["result"]!="pass" for x in report["cases"].values())))
