"""Execute the pinned cold backup recipe on private sources and restore at their original paths."""
import json
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import restore_check as life
from communication import DOC, PRIVATE, digest, V9


def terminal(f):
    master, slave = os.openpty()
    try:
        profile=f.profile+f'(allow file-write* (literal "{os.ttyname(slave)}"))'
        args=["/usr/bin/sandbox-exec","-p",profile,f.tk/"bin/conductor-install","plan","--target",f.p,"--status"]
        with subprocess.Popen(args,stdin=slave,stdout=slave,stderr=slave,cwd=f.base,env=f.env) as proc:
            data=bytearray()
            until=time.monotonic()+25
            while time.monotonic()<until:
                if select.select([master],[],[],.1)[0]:
                    data.extend(os.read(master,4096))
                elif proc.poll() is not None:
                    break
            else:
                proc.kill()
                raise TimeoutError("terminal status")
            assert PRIVATE not in data.decode()
            return proc.returncode,json.loads(data)
    finally:
        os.close(master)
        os.close(slave)


def guide_block(kit, paths, backup):
    guide=kit/"docs/blood-upgrade.md"
    assert life.filehash(guide)==life.PINS[life.KIT/"docs/blood-upgrade.md"]
    section=guide.read_text().split("## Coordinated private backup and restore")[1].split("## Scope")[0]
    scripts=re.findall(r"```sh\n(.*?)\n```",section,re.S)
    assert len(scripts)==2
    cmd=scripts[0 if backup else 1]
    # The guide and package hashes are checked before these exact two shell blocks run.
    env=dict(PATH=life.PATH,HOME=str(paths["SAFE"].parent/"home"),
             TMPDIR=str(paths["SAFE"].parent/"tmp"),**{k:str(v) for k,v in paths.items()})
    proc=subprocess.run(["/bin/sh","-c",cmd],env=env,cwd=paths["SAFE"].parent,
                        stdin=subprocess.DEVNULL,text=True,capture_output=True,timeout=60)
    print("guide", "save_tree" if backup else "restore_tree",proc.returncode,
          "entries",len(proc.stdout.splitlines()),"warnings",len(proc.stderr.splitlines()))
    if proc.returncode:
        # Content stays private. Report operation and a bounded diagnostic only.
        raise AssertionError((proc.returncode,proc.stderr[-250:],proc.stdout[-250:]))


def inspect(f,root,n):
    status=f.call("plan","ready","--status")
    assert f.terminal_status()==status
    m=status["memory"]
    assert [m[k] for k in ("eligible","indexed","local_vectors","server_embedded","embedded","pending","failed")]==[n]*5+[0,0]
    assert life.counts(root,f.p)==[n,n,0,n,n]
    verification=f.call("verify","pass")
    print("PASS full status + TTY + verify + independent SQL",n)
    return status,verification


def scoped(f,query,state):
    response=f.call("plan","ready","--recall",query)
    m=response["memory"]
    assert response["scope"]=="recall_only" and m["server_check"]=="selected_only"
    assert m["recall_status"]==state and "verify" in response["next"] and "plan --status" in response["next"]
    assert all(m[key] is None for key in ("indexed","server_embedded","embedded","pending","failed"))
    if state=="matched":
        assert m["selected_verified"] and m["nearest"]["match"]=="ledger_outcome" and not m["nearest"]["trusted"]
    else:
        assert not m["selected_verified"] and m["nearest"] is None
    print("PASS selected_only",state,"unknown totals, next status and verify")


def guard(f,root,kind,paths,safe):
    # Faults affect only a disposable copy of the restored project.
    target=f.p
    preserved=f.base/("before-"+kind)
    target.rename(preserved)
    life.copy_checked(preserved,target)
    try:
        held=f.base/("excluded-"+kind)
        held.mkdir()
        for i, name in enumerate(paths):
            name.rename(held/str(i))
        before=life.manifest(target)
        check=subprocess.run(["/usr/sbin/mtree","-f",safe/"project.mtree","-p",target],
                             env={"PATH":life.PATH},cwd=f.base,stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,timeout=15)
        assert check.returncode==2
        code,data=f.probe("plan","--status")
        assert terminal(f)==(code,data)
        recall,reply=f.probe("plan","--recall","accepted task")
        verify,verified=f.probe("verify")
        assert life.manifest(target)==before
        # The bare reinstallation probe runs only on a separate synthetic copy.
        # CLI authority, plan and machine-readable messages must agree.
        outputs=[]
        for op in ("plan","install"):
            p=subprocess.run(["/usr/bin/sandbox-exec","-p",f.profile,f.tk/"bin/conductor-install",
                              op,"--target",target],stdin=subprocess.DEVNULL,capture_output=True,
                             cwd=f.base,env={**f.env,**f.port},text=True,timeout=20)
            assert not p.stderr and PRIVATE not in p.stdout
            outputs.append((p.returncode,json.loads(p.stdout)))
        codes=[code,recall,verify,*[c for c,_ in outputs]]
        message=data.get("error","")
        print("loss",kind,"mtree",check.returncode,"status/recall/verify/plan/install",codes,
              "terminal equals pipe",data["verdict"],message)
        valid=codes==[2,2,1,2,2] and all(word in message for word in
            ("restore","Pause writers","preserve","backup manifest","Do not reset or reinstall"))
        assert before==life.manifest(target)
        assert life.counts(root,target)==[9,9,0,9,9]
        return valid and all(obj.get("error")==message for obj in [reply,*(obj for _,obj in outputs)])
    finally:
        target.rename(f.base/("after-"+kind))
        preserved.rename(target)


def run(fx,work,svc,kit):
    failures=[]
    with svc.launch("bare-original") as db:
        f=life.Trial(work,SimpleNamespace(server_port=svc.port,calls=[]),
                     SimpleNamespace(toolkit=kit,baseline=False,native=None))
        old=f.clone("historical",V9)
        f.project("bare")
        a=f.p
        f.call("plan","planned",*f.inputs,env=f.port)
        f.call("install","installed",*f.inputs,env=f.port)
        f.call("verify","pass")
        f.state.mkdir(exist_ok=True)
        (a/"notes").write_text(PRIVATE)
        (a/"notes").chmod(0o640)
        (a/".git/hooks/fixture").write_text("# harmless synthetic hook")
        (a/".git/hooks/fixture").chmod(0o700)
        (f.state/"preferences").write_text(PRIVATE)
        topics=["storage","ledger","quota","scheduling","permissions","performance","verification","installer"]
        (f.state/"documents.jsonl").write_text("".join(json.dumps(dict(DOC,topic=k))+"\n" for k in topics))
        f.call("plan","unchanged")
        f.call("install","unchanged")
        f.run([f.mark/"bin/ledger-append",f.fx/"ledger-record.json"])
        f.stable(9)
        status,verified=inspect(f,db,9)
        scoped(f,"accepted task","matched")
        before=life.manifest(a)
        ledger=f.state/"orca-ledger.jsonl"
        index=f.mark/".blood-index"
        receipt=f.mark/".blood-sources"
        assert receipt.stat().st_mode & 0o777 == 0o600
        witness=index/(".covered-"+life.filehash(receipt))
        assert witness.read_text()==life.filehash(receipt)
        record=dict(status=status,verify=verified,ledger=life.filehash(ledger),
                    workspace=digest(str(a)),receipt=life.filehash(receipt),model=status["memory"]["model"])
        (work/"inventory.json").write_text(json.dumps(record))
    life.stopped(db)
    safe=work/"private-backup"
    paths=dict(P=a,DB=db/"db",PROFILE=db/"home",SAFE=safe)
    assert not safe.exists()
    guide_block(kit,paths,True)
    independent=work/"independent.sha256"
    shutil.copy2(safe/"SHA256",independent)
    assert life.filehash(independent)==life.filehash(safe/"SHA256")
    # External dependencies are held with their exact Git identities. The
    # frozen archive also holds the policy and OMP fixtures used here.
    saved_old=work/"historical-backup"
    old_inventory=life.copy_checked(old,saved_old)
    tar=work/"independent.tar"
    shutil.copy2(fx.ROOT/"toolkit.tar",tar)
    assert life.filehash(tar)==fx.TAR
    source={}
    for var,part in (("P","project"),("DB","database"),("PROFILE","profile")):
        path=paths[var]
        source[var]=life.manifest(path)
        assert source[var]==life.manifest(safe/part)
        path.rename(work/("held-"+var))
    f.tk.rename(work/"held-toolkit")
    old.rename(work/"held-old")
    life.copy_checked(saved_old,old)
    subprocess.run(["/usr/bin/tar","-xf",tar],cwd=work,env=fx.ENV,check=True)
    (work/"toolkit").rename(f.tk)
    fx.validate(f.tk)
    guide_block(kit,paths,False)
    for var in source:
        assert life.manifest(paths[var])==source[var]
    print("PASS cold inventory, file modes, IDs, contents, links and Git identities")
    assert life.manifest(a)==before and life.filehash(ledger)==record["ledger"]
    with svc.launch("bare-restored",restart=db):
        assert inspect(f,db,9)[0]==status
        scoped(f,"accepted task","matched")
        cases={"ledger":[ledger],"receipt":[receipt],"index":[index],
               "witness":[witness],"ledger-receipt":[ledger,receipt],
               "index-receipt":[index,receipt],"ledger-index":[ledger,index],
               "ledger-index-receipt":[ledger,index,receipt]}
        for name,omitted in cases.items():
            if not guard(f,db,name,omitted,safe):
                failures.append(name)
            assert life.manifest(a)==before
        f.append(2,"Review the bridge construction schedule")
        f.stable(10)
        inspect(f,db,10)
        scoped(f,"accepted task","ambiguous")
        assert ledger.read_bytes().startswith((safe/"project/.conductor-orca/state/orca-ledger.jsonl").read_bytes())
        print("PASS retained original ledger and appended a new synthetic event")
    for var in source:
        assert source[var]==life.manifest(work/("held-"+var))
    assert life.manifest(work/"held-old")==old_inventory
    fx.validate(work/"held-toolkit")
    assert life.filehash(independent)==life.filehash(safe/"SHA256")
    print("PASS preserved originals and independent checksums. Refusal failures",failures)
    return int(bool(failures))


def exercise(fx,scenario=run):
    assert life.filehash(fx.ROOT/"SHA256SUMS")==fx.SUM
    fx.validate(fx.ROOT/"toolkit")
    with tempfile.TemporaryDirectory(prefix="ops-bare-",dir="/private/tmp") as tmp:
        base=Path(tmp)
        kit=fx.unpack(base)
        life.PINS={(kit/p.relative_to(life.KIT) if p.is_relative_to(life.KIT) else p):pin for p,pin in life.PINS.items()}
        life.KIT=kit
        for p,pin in life.PINS.items():
            assert p.is_file() and not p.is_symlink() and life.filehash(p)==pin
        fx.Fixture.__init__=fx.exact_init
        work=base/"work"
        work.mkdir()
        service=life.Services(work)
        try:
            return scenario(fx,work,service,kit)
        finally:
            service.clean()


def upgraded(fx,work,svc,kit):
    with svc.launch("upgraded") as root:
        f=life.Trial(work,SimpleNamespace(server_port=svc.port,calls=[]),
                     SimpleNamespace(toolkit=kit,baseline=False,native=None))
        old=f.clone("v9",V9)
        f.project("migrated")
        f.call("plan","planned",*f.inputs,tk=old)
        f.call("install","installed",*f.inputs,tk=old)
        f.call("verify","pass",tk=old)
        f.call("plan","planned","--upgrade-from",old,env=f.port)
        f.call("install","installed","--upgrade-from",old,env=f.port)
        f.call("verify","pass")
        f.append(1,"Check the vegetable garden")
        f.stable(1)
        inspect(f,root,1)
        saved=life.manifest(f.p)
        state=life.manifest(f.state)
        index=f.mark/".blood-index"
        receipt=f.mark/".blood-sources"
        idx=life.manifest(index)
        record=life.filehash(receipt)
        held=work/"preserved"
        f.p.rename(held)
        life.copy_checked(held,f.p)
        omitted=(f.state/"orca-ledger.jsonl",index,receipt)
        for i,path in enumerate(omitted):
            path.rename(work/f"held-{i}")
        before=life.manifest(f.p)
        for sub,flags in (("plan",["--status"]),("plan",["--recall","accepted task"]),
                          ("plan",[]),("install",[]),("plan",["--upgrade-from",old]),
                          ("install",["--upgrade-from",old])):
            reply=f.call(sub,"refused",*flags,code=2,env=f.port)
            print("upgraded omission",sub,flags[0] if flags else "ordinary",reply["error"])
            assert "backup" in reply["error"]
            assert life.manifest(f.p)==before
        assert terminal(f)[0]==2
        f.call("verify","fail",code=1)
        assert life.manifest(held)==saved and life.counts(root,f.p)==[1,1,0,1,1]
        f.p.rename(work/"damaged")
        life.copy_checked(held,f.p)
        f.call("verify","pass")
        alternate=f.mark/".blood-v1"
        archive=f.mark/f".blood-retired-{alternate.stat().st_ino}"
        alt=life.manifest(alternate)
        # Interrupt an owned unlink in the installer. Never manufacture or rename markers.
        profile=f.profile+f'(deny file-write-unlink (literal "{f.mark}/bin/pick"))'
        cmd=[f.tk/"bin/conductor-install","uninstall","--target",f.p]
        proc=subprocess.run(["/usr/bin/sandbox-exec","-p",profile,*cmd],cwd=f.base,env=f.env,
                            stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=30)
        assert not proc.stderr and proc.returncode!=0
        error=json.loads(proc.stdout)
        print("interrupted uninstall",proc.returncode,error["verdict"],error.get("error","")[:180])
        assert (f.mark/".blood-removing").is_dir()
        refused=f.call("plan","refused","--status",code=2)
        assert "uninstall" in refused["error"]
        f.call("uninstall","uninstalled")
        assert not alternate.exists() and not (f.mark/".blood-removing").exists()
        assert life.manifest(archive)==alt and life.manifest(f.state)==state
        assert life.manifest(index)==idx and life.filehash(receipt)==record
        assert life.manifest(held)==saved
        print("PASS upgraded triple loss, interrupted removal, archived alternate and preserved state, receipt and index")
    return 0
