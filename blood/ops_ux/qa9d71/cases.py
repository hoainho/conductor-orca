"""9d712b80 only. Exercise public operator commands in private fixtures."""
from qa3098.scenarios import (MAIN,V9,fixture,ledger,write,legacy,upgrade,copy_at_path,
                              manage,life,bare,reinstall,event,run,PRIVATE)
from communication import DOC
import json
import os
import subprocess
import select
import shutil
from pathlib import Path


def topics(fx,work,svc,kit):
    with svc.launch("topics") as root:
        f=fixture(work,svc,kit)
        f.project("typed")
        reinstall(f,f.tk)
        f.state.mkdir()
        (f.state/"documents.jsonl").write_text(json.dumps(DOC)+"\n")
        f.call("install","unchanged")
        bare.inspect(f,root,1)
        for term in ("How should storage work","Storage requirements","Storage","Document storage requirements",
                     "Storage hard drive capacity and filesystem usage","Storage policy","Project recovery"):
            m=f.call("plan","ready","--recall",term)["memory"]
            print("topic",term,m["recall_status"],bool(m["nearest"]))
    return 0


def tty_rollback(f,sub,old):
    master,slave=os.openpty()
    try:
        profile=f.profile+f'(allow file-write* (literal "{os.ttyname(slave)}"))'
        p=subprocess.run(["/usr/bin/sandbox-exec","-p",profile,f.tk/"bin/conductor-install",
                          sub,"--target",f.p,"--rollback-to",old],stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=slave,env=f.env,cwd=f.base,timeout=40)
        assert p.returncode==0
        note=os.read(master,4096).decode().strip() if select.select([master],[],[],0)[0] else ""
        assert PRIVATE not in note and PRIVATE.encode() not in p.stdout
        print("terminal stderr",sub,note or "(empty)")
        return json.loads(p.stdout),note
    finally:
        os.close(slave)
        os.close(master)


def newline(fx,work,svc,kit):
    guide=(kit/"docs/blood-upgrade.md").read_text()
    probe='tail -c 1 "$P/.conductor-orca/state/orca-ledger.jsonl" | od -An -tx1'
    assert probe in guide and "Scripts must check the separator independently" in guide
    with svc.launch("terminal") as root:
        f=fixture(work,svc,kit)
        for name,rev in (("main",MAIN),("v9",V9)):
            old=f.clone(name,rev)
            for lf in (True,False):
                label=f"{name}-lf-{lf}"
                f.project(label)
                legacy(f,old)
                write(f,1)
                if not lf:
                    ledger(f).write_bytes(ledger(f).read_bytes()[:-1])
                data=ledger(f).read_bytes()
                assert data.endswith(b"\n")==lf and json.loads(data)["item"]=="garden-1"
                upgrade(f,old)
                assert ledger(f).read_bytes()==data
                original=life.manifest(f.p)
                print("CASE",label)
                with copy_at_path(f,"tty-"+label):
                    for sub,verdict in (("plan","planned"),("install","rolled_back")):
                        obj,note=tty_rollback(f,sub,old)
                        assert obj["verdict"]==verdict and obj["state"]=="reuse"
                        if name=="main" and not lf:
                            assert all(term in note for term in ("final LF","Python main 844e5a04",
                                "join two JSON records","Keep writers paused","private backup","owner","docs/blood-upgrade.md"))
                        else:
                            assert not note
                    f.call("verify","pass",tk=old)
                    assert ledger(f).read_bytes()==data
                    last=run(f,"/bin/sh","-c",probe.replace('"$P/',f'"{f.p}/'))
                    assert last.returncode==0 and not last.stderr
                    byte=last.stdout.strip()
                    assert byte==("0a" if lf else "7d")
                    print("guide byte",byte,"operator stops before writes",name=="main" and not lf)
                assert life.manifest(f.p)==original
                # Keep the piped contract separate. Any old-writer behavior is
                # tested by the original independent disposable-copy suite.
                for sub,verdict in (("plan","planned"),("install","rolled_back")):
                    code,body=manage(f,sub,"--rollback-to",old)
                    assert code==0 and body["verdict"]==verdict
                    assert set(body)=={"schema_version","command","target","verdict","backup",
                                       "from","to","actions","state","memory"}
                assert ledger(f).read_bytes()==data
                f.call("verify","pass",tk=old)
                print("PASS terminal and machine guidance",label)
    return 0


from types import SimpleNamespace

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
        bare.inspect(f,root,1)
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
        assert bare.terminal(f)[0]==2
        f.call("verify","fail",code=1)
        assert life.manifest(held)==saved and life.counts(root,f.p)==[1,1,0,1,1]
        f.p.rename(work/"damaged")
        life.copy_checked(held,f.p)
        f.call("verify","pass")
        alternate=f.mark/".blood-v1"
        archive=f.mark/f".blood-retired-{alternate.stat().st_ino}"
        alt=life.manifest(alternate)
        saved_manifest=life.manifest(f.mark)["manifest.json"]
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
        retired=life.manifest(archive)
        assert retired.pop("removed-manifest")==saved_manifest
        assert retired==alt and life.manifest(f.state)==state
        print("PASS exact original alternate plus byte-identical removed-manifest")
        assert life.manifest(index)==idx and life.filehash(receipt)==record
        assert life.manifest(held)==saved
        print("PASS upgraded triple loss, interrupted removal, archived alternate and preserved state, receipt and index")
    return 0


def boundaries(fx,work,svc,kit):
    """Exercise both sides of the manifest move. Never manufacture removal intent."""
    with svc.launch("journal") as root:
        f=fixture(work,svc,kit)
        old=f.clone("main",MAIN)
        dest=work/"checkout"
        dest.mkdir()
        other=fx.unpack(dest)
        f.project("journal")
        legacy(f,old)
        write(f,1,True)
        upgrade(f,old)
        mark=f.mark
        state=life.manifest(f.state)
        index=life.manifest(mark/".blood-index")
        receipt=life.filehash(mark/".blood-sources")
        original=life.manifest(mark/".blood-v1")
        live=life.manifest(mark)["manifest.json"]
        journal=mark/".blood-removing"
        moved=journal/"removed-manifest"
        def refusal(label):
            before=life.manifest(f.p)
            for sub,args in (("plan",["--status"]),("plan",[]),("install",[]),("uninstall",[])):
                code,j=manage(f,sub,*args)
                assert code==2 and "retry uninstall" not in j["error"]
                assert "owner" in j["error"] and "Preserve" in j["error"]
            assert before==life.manifest(f.p)
            print("PASS ambiguous refusal",label)
        for point,denied in (("manifest","manifest.json"),("retire",".blood-removing")):
            with copy_at_path(f,point):
                print("CASE",point)
                profile=f.profile+f'(deny file-write-unlink (literal "{mark/denied}"))'
                code,err=manage(f,"uninstall",profile=profile)
                assert code==2 and journal.is_dir()
                assert moved.exists()==(point=="retire") and (mark/"manifest.json").exists()!=moved.exists()
                assert "unfinished removal" in err["error"] and "retain backups" in err["error"]
                before=life.manifest(f.p)
                status=manage(f,"plan","--status")
                assert status==bare.terminal(f) and status[0]==2
                assert err["error"].endswith(status[1]["error"]) and "retry uninstall" in status[1]["error"]
                assert manage(f,"plan")==status
                for sub,flags in (("plan",["--status"]),("uninstall",[])):
                    code,j=manage(f,sub,*flags,kit=other)
                    assert code==2 and "retry uninstall" not in j["error"]
                assert before==life.manifest(f.p)
                if point=="retire":
                    for label in ("duplicate","reappeared","neither","mismatch"):
                        with copy_at_path(f,label):
                            if label=="duplicate":
                                shutil.copy2(moved,mark/"manifest.json")
                            if label=="reappeared":
                                (mark/"bin/pick").write_text("synthetic retained file")
                            if label=="neither":
                                moved.rename(work/"held-record")
                            if label=="mismatch":
                                moved.write_text("{}")
                            refusal(label)
                else:
                    # On an independent copy reproduce an earlier retired journal
                    # with a live manifest and no remaining config or toolkit.
                    with copy_at_path(f,"earlier"):
                        journal.rename(mark/f".blood-retired-{journal.stat().st_ino}")
                        refusal("live manifest with retired archive only")
                f.call("uninstall","uninstalled")
                archived=list(mark.glob(".blood-retired-*"))
                assert len(archived)==1 and not journal.exists() and not (mark/"manifest.json").exists()
                checked=life.manifest(archived[0])
                assert checked.pop("removed-manifest")==live and checked==original
                assert life.manifest(f.state)==state and life.manifest(mark/".blood-index")==index
                assert life.filehash(mark/".blood-sources")==receipt
                assert life.counts(root,f.p)==[1,1,0,1,1]
                print("PASS",point,"explicit advice, same-checkout retry and intact sources")
        bare.inspect(f,root,1)
    return 0


def copied(fx,work,svc,kit):
    """Distinguish retry in place from a byte-identical copy with a different inode."""
    with svc.launch("copied") as root:
        f=fixture(work,svc,kit)
        for label,rev in (("main",MAIN),("v9",V9)):
            old=f.clone(label,rev)
            f.project(label+" copy test")
            legacy(f,old)
            write(f,1,rev==MAIN)
            upgrade(f,old)
            alt=f.mark/".blood-v1"
            journal=f.mark/".blood-removing"
            origin=f.mark/".blood-main-origin"
            before=life.manifest(f.p)
            denied=f.profile+f'(deny file-write-unlink (literal "{alt}"))'
            code,error=manage(f,"uninstall",profile=denied)
            assert code==2 and "retry uninstall" not in error["error"]
            assert life.manifest(f.p)==before and alt.is_dir() and not journal.exists()
            bare.inspect(f,root,1)
            print("PASS interrupted before intent, project intact",label)
            state=life.manifest(f.state)
            denied=f.profile+f'(deny file-write-unlink (literal "{f.mark}/manifest.json"))'
            assert manage(f,"uninstall",profile=denied)[0]==2
            original=journal.stat().st_ino
            assert origin.exists()==(rev==MAIN)
            if rev==MAIN:
                assert origin.read_text().splitlines()[0]==f".blood-retired-{original}"
            with copy_at_path(f,"copy-"+label):
                assert original!=journal.stat().st_ino
                print("CASE",label,"same path and manifest, journal inode changed",origin.exists())
                baseline=life.manifest(f.p)
                status=manage(f,"plan","--status")
                assert status[0]==2 and status==bare.terminal(f)
                if rev==MAIN:
                    assert "Cannot confirm removal state" in status[1]["error"]
                    assert manage(f,"uninstall")[0]==2 and life.manifest(f.p)==baseline
                else:
                    assert "unfinished removal" in status[1]["error"]
                    f.call("uninstall","uninstalled")
                assert state==life.manifest(f.state)
            assert journal.stat().st_ino==original
            assert "unfinished removal" in manage(f,"plan","--status")[1]["error"]
            f.call("uninstall","uninstalled")
            assert state==life.manifest(f.state)
            assert life.counts(root,f.p)==[1,1,0,1,1]
            print("PASS original same-journal retry",label)
    return 0
