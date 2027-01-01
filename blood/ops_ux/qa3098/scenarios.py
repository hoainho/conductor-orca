"""Focused CLI recovery cases. Called only by the pinned private verify.py fixture."""
from contextlib import contextmanager
from types import SimpleNamespace
import json
import shutil
import subprocess

from communication import MAIN, V9, PRIVATE
import restore_check as life
import bare


def fixture(work,svc,kit):
    return life.Trial(work,SimpleNamespace(server_port=svc.port,calls=[]),
                      SimpleNamespace(toolkit=kit,baseline=False,native=None))


def run(f,exe,*args,profile=None):
    result=subprocess.run(["/usr/bin/sandbox-exec","-p",profile or f.profile,exe,*args],
        cwd=f.base,env={**f.env,**f.port},stdin=subprocess.DEVNULL,capture_output=True,
        text=True,timeout=40)
    assert PRIVATE not in result.stdout+result.stderr
    return result


def manage(f,sub,*args,kit=None,profile=None):
    result=run(f,(kit or f.tk)/"bin/conductor-install",sub,"--target",f.p,*args,profile=profile)
    assert not result.stderr
    body=json.loads(result.stdout)
    assert body["command"]==sub and body["schema_version"]==1
    print(sub,args[0] if args else "-",result.returncode,body["verdict"],
          body.get("error",""),body.get("next",""),body.get("recovery",""))
    return result.returncode,body


def ledger(f):
    return f.state/"orca-ledger.jsonl"


def event(f,n,*,ordinary=False):
    row=json.loads((f.fx/"ledger-record.json").read_bytes())
    row.update(item=f"garden-{n}",dispatch=f"garden-run-{n}",task="Inspect the garden plants",
               ts=f"2026-12-30T10:00:0{n}Z")
    if ordinary:
        row.update(run_id=f"r{n}",event_type="garden")
    src=f.base/f"row{n}.json"
    src.write_text(json.dumps(row))
    return src


def write(f,n,ordinary=False,accepted=True):
    before=ledger(f).read_bytes() if ledger(f).exists() else b""
    proc=run(f,f.mark/"bin/ledger-append",event(f,n,ordinary=ordinary))
    after=ledger(f).read_bytes() if ledger(f).exists() else b""
    print("writer",n,"ordinary" if ordinary else "strict",proc.returncode,
          "changed",before!=after)
    if accepted:
        assert proc.returncode==0 and after.startswith(before) and after!=before
        assert len(after.splitlines())==n and json.loads(after.splitlines()[-1])["item"]==f"garden-{n}"
    else:
        assert proc.returncode!=0 and after==before


def legacy(f,old):
    f.call("plan","planned",*f.inputs,tk=old)
    f.call("install","installed",*f.inputs,tk=old)
    f.call("verify","pass",tk=old)


def upgrade(f,old):
    f.call("plan","planned","--upgrade-from",old,env=f.port)
    f.call("install","installed","--upgrade-from",old,env=f.port)
    f.call("verify","pass")


@contextmanager
def copy_at_path(f,label):
    held=f.base/("saved-"+label)
    original=life.manifest(f.p)
    f.p.rename(held)
    try:
        life.copy_checked(held,f.p)
        yield
    finally:
        assert life.manifest(held)==original
        if f.p.exists():
            f.p.rename(f.base/("used-"+label))
        held.rename(f.p)


def newline(fx,work,svc,kit):
    failures=[]
    with svc.launch("newline") as root:
        f=fixture(work,svc,kit)
        for name,rev in (("main",MAIN),("v9",V9)):
            old=f.clone(name,rev)
            for lf in (True,False):
                label=f"{name}-lf-{lf}"
                print("CASE",label)
                f.project(label)
                legacy(f,old)
                write(f,1)
                assert ledger(f).read_bytes().endswith(b"\n")
                if not lf:
                    ledger(f).write_bytes(ledger(f).read_bytes()[:-1])
                before=ledger(f).read_bytes()
                assert json.loads(before)["item"]=="garden-1"
                upgrade(f,old)
                bare.inspect(f,root,1)
                assert ledger(f).read_bytes()==before
                code,plan=manage(f,"plan","--rollback-to",old)
                if code:
                    assert not lf and code==2 and ledger(f).read_bytes()==before
                    print("REFUSED",label,plan["error"])
                    continue
                code,reply=manage(f,"install","--rollback-to",old)
                assert ledger(f).read_bytes()==before
                if code:
                    assert not lf and code==2
                    print("REFUSED",label,reply["error"])
                    continue
                assert reply["verdict"]=="rolled_back"
                f.call("verify","pass",tk=old)
                with copy_at_path(f,label):
                    result=run(f,f.mark/"bin/ledger-append",event(f,2))
                    after=ledger(f).read_bytes()
                    valid=True
                    try:
                        rows=[json.loads(s) for s in after.splitlines()]
                        valid=[r["item"] for r in rows]==["garden-1","garden-2"]
                    except (ValueError,KeyError):
                        valid=False
                    print("historical append",name,"LF",lf,"exit",result.returncode,
                          "two valid rows",valid,"joined",b"}{" in after,
                          "plan/output keys",sorted(plan),sorted(reply))
                    if not (valid and result.returncode==0 or after==before and result.returncode!=0):
                        failures.append(label)
                    assert after.startswith(before)
                assert ledger(f).read_bytes()==before
    print("newline failures",failures)
    return int(bool(failures))


def receipt(f,n):
    path=f.mark/".blood-sources"
    stamp=life.filehash(path)
    if n:
        witness=f.mark/".blood-index"/(".covered-"+stamp)
        assert witness.read_text()==stamp
    print("receipt generation",n,stamp)
    return stamp


def remove(f,old,second,interrupt):
    state=life.manifest(f.state) if f.state.exists() else None
    receipt_hash=life.filehash(f.mark/".blood-sources")
    idx=life.manifest(f.mark/".blood-index")
    if interrupt:
        profile=f.profile+f'(deny file-write-unlink (literal "{f.mark}/bin/pick"))'
        code,j=manage(f,"uninstall",profile=profile)
        msg=j["error"]
        assert code==2 and (f.mark/".blood-removing").is_dir()
        assert all(s in msg for s in ("unfinished removal","Keep writers paused","retain backups",
                                       "filesystem error","same checkout",'uninstall --target "$P"'))
        before=life.manifest(f.p)
        code,status=manage(f,"plan","--status")
        assert code==2 and msg.endswith(status["error"]) and bare.terminal(f)==(code,status)
        code,other=manage(f,"plan","--status",kit=second)
        assert code==2 and "retry uninstall" not in other["error"]
        assert manage(f,"uninstall",kit=second)[0]==2
        assert manage(f,"install","--rollback-to",old)[0]==2
        assert before==life.manifest(f.p)
        f.call("uninstall","uninstalled")
        assert len(list(f.mark.glob(".blood-retired-*")))==1
    else:
        args=("--rollback-to",old)
        f.call("plan","planned",*args)
        outcome=f.call("install","rolled_back",*args)
        assert len(list(f.mark.glob(".blood-rollback-*")))==1
        for sub in ("plan","install"):
            again=f.call(sub,"unchanged",*args)
            assert again["backup"]==outcome["backup"]
        f.call("verify","pass",tk=old)
        f.call("uninstall","uninstalled",tk=old)
    assert not any((f.mark/leaf).exists() for leaf in (".blood-v1",".blood-removing","manifest.json"))
    assert receipt_hash==life.filehash(f.mark/".blood-sources")
    assert idx==life.manifest(f.mark/".blood-index")
    assert (life.manifest(f.state) if f.state.exists() else None)==state


def reinstall(f,tk):
    f.tk=tk
    f.call("plan","planned",*f.inputs,env=f.port)
    f.call("install","installed",*f.inputs,env=f.port)
    f.call("verify","pass")


def origins(fx,work,svc,kit):
    with svc.launch("origins") as root:
        f=fixture(work,svc,kit)
        first=f.tk
        dest=work/"separate"
        dest.mkdir()
        second=fx.unpack(dest)
        main,v9=f.clone("main",MAIN),f.clone("v9",V9)
        for name,old,n,interrupt in (("main",main,1,True),("v9",v9,1,True),
                                     ("main",main,1,False),("v9",v9,1,False),
                                     ("empty-main",main,0,False),("empty-main",main,0,True)):
            label=name+("-resume" if interrupt else "-rollback")
            print("CASE",label)
            f.tk=first
            f.project(label)
            legacy(f,old)
            if n:
                write(f,1,old==main)
            else:
                assert not f.state.exists()
            upgrade(f,old)
            prior=receipt(f,n)
            remove(f,old,second,interrupt)
            origin=f.mark/".blood-main-origin"
            assert origin.exists()==(old==main)
            if origin.exists():
                assert (f.mark/origin.read_text().splitlines()[0]).is_dir()
            if not n:
                assert not ledger(f).exists()
            reinstall(f,second)
            if n:
                bare.inspect(f,root,n)
            else:
                m=f.call("plan","ready","--status")["memory"]
                assert m["eligible"]==0 and not ledger(f).exists()
            if old==v9:
                write(f,n+1,True,False)
            write(f,n+1,old==main)
            f.stable(n+1)
            assert receipt(f,n+1)!=prior
            bare.inspect(f,root,n+1)
            print("PASS",label,"preserved and new generation verified")
        # Retain ordinary main history through a later genuine Python v9 install.
        f.call("uninstall","uninstalled")
        legacy(f,v9)
        upgrade(f,v9)
        bare.inspect(f,root,1)
        write(f,2,True,False)
        write(f,2)
        f.stable(2)
        bare.inspect(f,root,2)
        print("PASS v9 after main reads main history and restricts writer")
    return 0
