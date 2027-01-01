"""Public synthetic cases for the exact pinned toolkit. All failure injection is in private clones."""
import json
from pathlib import Path
import re
import shutil
from qa3098.scenarios import (MAIN,V9,fixture,ledger,write,legacy,upgrade,copy_at_path,
                              manage,life,bare,reinstall,event,run,receipt,PRIVATE)
from communication import DOC, QUERY


def variants(fx,work,svc,kit):
    with svc.launch("variants") as root:
        f=fixture(work,svc,kit)
        f.project("storage")
        reinstall(f,f.tk)
        f.state.mkdir()
        (f.state/"documents.jsonl").write_text(json.dumps(DOC)+"\n")
        f.call("plan","unchanged")
        f.call("install","unchanged")
        bare.inspect(f,root,1)
        before=life.manifest(f.p)
        failed=[]
        for term,target in [(QUERY,True),("Storage requirements",True),("Storage",True),
                ("Document storage requirements",True),("Storage hard drive capacity and filesystem usage",True),
                ("Storage policy",None),("Project recovery",False),("How should storage work?",True),
                ("What are the storage requirements?",True),("How should scheduling work",False),
                ("How should storage quotas work",None),("How should gardening work",False)]:
            m=f.call("plan","ready","--recall",term)["memory"]
            assert m["server_embedded"]==m["embedded"]==m["eligible"]==1
            hit=m["nearest"]
            assert (hit is not None)==(m["recall_status"]=="matched")
            if hit:
                assert not hit["trusted"] and "storage requirements" in hit["summary"]
            print("topic",term,m["recall_status"],"expected",target)
            if target is not None and bool(hit)!=target:
                failed.append(term)
        assert life.manifest(f.p)==before and life.counts(root,f.p)==[1,1,0,1,1]
        print("variant misses",failed)
        return int(bool(failed))


def fresh(fx,work,svc,kit):
    failures=[]
    with svc.launch("fresh-journal") as root:
        f=fixture(work,svc,kit)
        dest=work/"separate"
        dest.mkdir()
        other=fx.unpack(dest)
        f.project("fresh")
        reinstall(f,f.tk)
        write(f,1)
        f.stable(1)
        bare.inspect(f,root,1)
        (f.state/"preferences").write_text("synthetic retained file")
        (f.state/"preferences").chmod(0o640)
        m=f.mark
        journal=m/".blood-uninstall"
        manifest=m/"manifest.json"
        state=life.manifest(f.state)
        index=life.manifest(m/".blood-index")
        source=life.filehash(m/".blood-sources")

        def preserve():
            assert state==life.manifest(f.state) and index==life.manifest(m/".blood-index")
            assert life.filehash(m/".blood-sources")==source
            assert life.counts(root,f.p)==[1,1,0,1,1]

        def reject(label,allow_absent=False):
            before=life.manifest(f.p)
            print("CASE",label)
            status=manage(f,"plan","--status")
            assert status==bare.terminal(f)
            denied=manage(f,"uninstall")
            code,out=denied
            unchanged=before==life.manifest(f.p)
            print("refusal",label,status[0],code,out["verdict"],"unchanged",unchanged)
            if not (status[0]!=0 and unchanged and "retry uninstall" not in status[1].get("error","")
                    and (code==2 or (allow_absent and code==0 and out["verdict"]=="not_installed"))):
                failures.append(label)
            preserve()

        with copy_at_path(f,"pre-intent"):
            files=life.manifest(m/"bin")
            original=life.filehash(manifest)
            profile=f.profile+f'(deny file-write-create (literal "{journal}"))'
            code,out=manage(f,"uninstall",profile=profile)
            assert code==2 and not journal.exists() and "retry uninstall" not in out.get("error","")
            assert files==life.manifest(m/"bin") and original==life.filehash(manifest)
            bare.inspect(f,root,1)
            print("PASS no journal published and all managed files intact")
        with copy_at_path(f,"no-manifest-intact"):
            manifest.rename(work/"held-manifest")
            reject("intact wrappers but no manifest")
        with copy_at_path(f,"no-manifest-or-config"):
            manifest.rename(work/"held-manifest2")
            (m/"config.json").rename(work/"held-config")
            reject("intact wrappers but no manifest or config")
        for tag,leaf in (("wrapper","bin/pick"),("manifest","manifest.json"),("last",".blood-uninstall")):
            with copy_at_path(f,tag):
                print("CASE fresh interruption",tag)
                profile=f.profile+f'(deny file-write-unlink (literal "{m/leaf}"))'
                code,out=manage(f,"uninstall",profile=profile)
                assert code==2 and journal.is_file() and journal.stat().st_mode&0o777==0o600
                assert manifest.exists()==(tag!="last")
                assert "unfinished removal" in out["error"] and "same checkout" in out["error"]
                status=manage(f,"plan","--status")
                assert status[0]==2 and status==bare.terminal(f) and out["error"].endswith(status[1]["error"])
                assert manage(f,"plan")==status
                assert manage(f,"install")[0]==2
                preserve()
                for sub,args in (("plan",["--status"]),("uninstall",[])):
                    c,j=manage(f,sub,*args,kit=other)
                    assert c==2 and "retry uninstall" not in j["error"]
                with copy_at_path(f,"copied-"+tag):
                    reject("copied journal "+tag)
                with copy_at_path(f,"omitted-"+tag):
                    journal.rename(work/("held-journal-"+tag))
                    reject("missing journal "+tag,allow_absent=(tag=="last"))
                # Preserve original journal identity when exercising reversibly changed evidence.
                original=journal.read_bytes()
                try:
                    journal.write_bytes(original[:-1])
                    reject("truncated journal "+tag)
                finally:
                    journal.write_bytes(original)
                assert manage(f,"plan","--status")==status
                f.call("uninstall","uninstalled")
                assert not journal.exists() and not manifest.exists()
                preserve()
                f.call("uninstall","not_installed")
                reinstall(f,f.tk)
                bare.inspect(f,root,1)
                print("PASS in-place retry and reinstall",tag)
        preserve()
        bare.inspect(f,root,1)
        print("fresh failures",failures)
    return int(bool(failures))


def note(f,n):
    path=event(f,n,ordinary=True)
    data=json.loads(path.read_bytes())
    data.update(event_type="note",run_id="r"+str(n))
    path.write_text(json.dumps(data))
    before=ledger(f).read_bytes() if ledger(f).exists() else b""
    p=run(f,f.mark/"bin/ledger-append",path)
    assert p.returncode==0 and ledger(f).read_bytes().startswith(before)
    rows=[json.loads(row) for row in ledger(f).read_text().splitlines()]
    assert len(rows)==n and rows[-1]["run_id"]==data["run_id"] and rows[-1]["event_type"]=="note"
    print("main note appended",n)


def publication(fx,work,svc,kit):
    with svc.launch("receipt") as root:
        f=fixture(work,svc,kit)
        old=f.clone("main",MAIN)
        dest=work/"replacement"
        dest.mkdir()
        other=fx.unpack(dest)
        first=f.tk
        for label in ("pending","unconfirmed","pending-empty"):
            f.tk=first
            print("CASE",label)
            f.project(label)
            legacy(f,old)
            if label!="pending-empty":
                note(f,1)
            saved=life.manifest(f.state) if f.state.exists() else None
            args=("--upgrade-from",old)
            roll=("--rollback-to",old)
            src=f.mark/".blood-sources"
            idx=f.mark/".blood-index"
            alt=f.mark/".blood-v1"
            pending=idx/".initial-main"
            authority=f.mark/".blood-main-origin"
            f.call("plan","planned",*args,env=f.port)
            if label.startswith("pending"):
                profile=f.profile+f'(deny file-write-create (literal "{src}"))'
            else:
                profile=f.profile+f'(deny file-write-create (regex #"^{re.escape(str(idx))}/[.]covered-"))'
            code,err=manage(f,"install",*args,profile=profile)
            print("initial failure",code,"alt",alt.exists(),"receipt",src.exists(),"pending",pending.exists(),
                  "checkpoints",sum(bool(re.fullmatch("[a-f0-9]{64}",p.name)) for p in idx.iterdir()),
                  "SQL",life.counts(root,f.p))
            assert code!=0 and not authority.exists()
            assert (life.manifest(f.state) if f.state.exists() else None)==saved
            before=life.manifest(f.p)
            c,s=manage(f,"plan","--status")
            assert c!=0 and bare.terminal(f)==(c,s)
            if label.startswith("pending"):
                assert not alt.exists() and not src.exists() and pending.is_file()
                assert set(p.name for p in idx.iterdir())=={"service",".initial-main"}
                assert life.counts(root,f.p)==[0,0,0,0,0]
                empty_hash=life.filehash(pending)
                for sub in ("plan","install"):
                    assert manage(f,sub,*roll)[0]==2
                assert life.manifest(f.p)==before and life.filehash(pending)==empty_hash
                f.call("verify","pass",tk=old)
                print("PASS original Python active and premature rollback refused")
                with copy_at_path(f,label+"-damaged"):
                    pending.write_text("invalid")
                    refused=life.manifest(f.p)
                    for sub in ("plan","install"):
                        assert manage(f,sub,*args)[0]==2
                    assert life.manifest(f.p)==refused
                f.call("plan","planned",*args,env=f.port)
                f.call("install","installed",*args,env=f.port)
                assert not pending.exists() and alt.is_dir() and src.is_file()
                f.call("verify","pass")
                if label=="pending-empty":
                    assert life.filehash(src)==empty_hash and not ledger(f).exists()
                else:
                    assert receipt(f,1)!=empty_hash
                    bare.inspect(f,root,1)
                print("PASS same upgrade resumed",label)
            else:
                assert src.is_file() and not pending.exists() and alt.is_dir()
                assert src.read_bytes().endswith(b"\n") and len(src.read_text().split("\n"))==4
                assert life.counts(root,f.p)==[1,1,0,1,1]
                assert not list(idx.glob(".covered-*"))
                print("PASS zero receipt plus one checkpoint before first event confirmation")
            f.call("plan","planned",*roll)
            f.call("install","rolled_back",*roll)
            assert authority.is_file() and (f.mark/authority.read_text().splitlines()[0]).is_dir()
            f.call("verify","pass",tk=old)
            f.call("uninstall","uninstalled",tk=old)
            assert (life.manifest(f.state) if f.state.exists() else None)==saved
            reinstall(f,other)
            if label=="pending-empty":
                note(f,1)
                f.stable(1)
            bare.inspect(f,root,1)
            stored=ledger(f).read_bytes()
            assert json.loads(stored)["event_type"]=="note"
            result=f.call("plan","ready","--recall","garden plants")["memory"]
            print("note recovery after historical uninstall",label,result["recall_status"])
            assert result["recall_status"]=="matched" and not result["nearest"]["trusted"]
            initial=receipt(f,1)
            note(f,2)
            f.stable(2)
            assert receipt(f,2)!=initial and ledger(f).read_bytes().startswith(stored)
            bare.inspect(f,root,2)
            print("PASS recovered main notes, confirmed receipt, and new note",label)
    return 0


def missing(fx,work,svc,kit):
    """Control for inherited no-manifest behavior versus an actually empty install."""
    with svc.launch("absence") as root:
        f=fixture(work,svc,kit)
        results=[]
        for name,tk in (("main",f.clone("main",MAIN)),("v9",f.clone("v9",V9)),("candidate",f.tk)):
            print("CASE absence",name)
            f.project("absence "+name)
            f.call("uninstall","not_installed",tk=tk)
            flags=[*f.inputs,"--with-omp-rules"]
            f.call("plan","planned",*flags,env=f.port,tk=tk)
            f.call("install","installed",*flags,env=f.port,tk=tk)
            f.call("verify","pass",tk=tk)
            with copy_at_path(f,name+"-omitted"):
                (f.mark/"manifest.json").rename(work/("omitted-"+name))
                before=life.manifest(f.p)
                checks=[p for p in (f.mark/"bin").iterdir() if p.is_file() and p.stat().st_mode&0o111]
                rules=[p for p in (f.p/".omp/rules").iterdir() if p.is_symlink()]
                assert len(checks)==7 and rules and (f.mark/"toolkit").is_symlink()
                if name=="candidate":
                    assert manage(f,"plan","--status")[0]==1
                status=manage(f,"verify",kit=tk)
                outcome=manage(f,"uninstall",kit=tk)
                assert life.manifest(f.p)==before
                print("missing manifest",name,"verify/uninstall",status[0],outcome[0],
                      "verdict",outcome[1]["verdict"],"remaining wrappers",len(checks),
                      "rules",len(rules),"toolkit", (f.mark/"toolkit").is_symlink(),
                      "removed",len(outcome[1].get("removed",[])),"kept",len(outcome[1].get("kept",[])))
                results.append((name,outcome[0],outcome[1]["verdict"]))
            f.call("uninstall","uninstalled",tk=tk)
            assert not (f.mark/"toolkit").is_symlink() and not list((f.p/".omp/rules").glob("*.md"))
            f.call("uninstall","not_installed",tk=tk)
            print("PASS absence after completed uninstall",name)
        print("missing manifest results",results)
        return int(results[-1][1]==0)


def partial(fx,work,svc,kit):
    """Test preservation on incomplete main restores in a copy, with a healthy paired control."""
    with svc.launch("main-evidence") as root:
        f=fixture(work,svc,kit)
        old=f.clone("historical",MAIN)
        f.project("retained notes")
        legacy(f,old)
        note(f,1)
        upgrade(f,old)
        bare.inspect(f,root,1)
        mark=f.mark
        src=mark/".blood-sources"
        idx=mark/".blood-index"
        alt=mark/".blood-v1"
        witness=idx/(".covered-"+life.filehash(src))
        authority=mark/".blood-main-origin"
        paths={"receipt":src,"index":idx,"witness":witness,"alternate":alt,"ledger":ledger(f)}
        original=ledger(f).read_bytes()
        for key in ("receipt","index","witness","alternate","ledger","index+receipt","index+receipt+ledger"):
            print("CASE incomplete removal",key)
            with copy_at_path(f,key):
                for label in key.split("+"):
                    paths[label].rename(work/(key+"-saved-"+label))
                before=life.manifest(f.p)
                status=manage(f,"plan","--status")
                assert bare.terminal(f)==status
                verify=manage(f,"verify")
                assert life.manifest(f.p)==before
                outcome=manage(f,"uninstall")
                if outcome[0]:
                    assert life.manifest(f.p)==before
                else:
                    assert outcome[1]["verdict"]=="uninstalled" and not (mark/"manifest.json").exists()
                if "ledger" not in key:
                    assert ledger(f).read_bytes()==original
                assert life.counts(root,f.p)==[1,1,0,1,1]
                print("incomplete result",key,"status/verify/remove",status[0],verify[0],outcome[0],
                      "origin",authority.exists(),"original ledger retained",ledger(f).exists())
                if key in ("receipt","index","witness","alternate") and outcome[0]==0:
                    again=manage(f,"plan",*f.inputs)
                    print("post-removal plan",key,again[0],again[1]["verdict"])
        bare.inspect(f,root,1)
        f.call("uninstall","uninstalled")
        assert ledger(f).read_bytes()==original and authority.is_file()
        reinstall(f,f.tk)
        bare.inspect(f,root,1)
        print("PASS intact original uninstall/reinstall and main history")
    return 0


def after_loss(fx,work,svc,kit):
    """Adverse lab path only. A real operator must stop at the initial restore warning."""
    failures=[]
    with svc.launch("after-loss") as root:
        f=fixture(work,svc,kit)
        old=f.clone("main",MAIN)
        for name in ("fresh","main"):
            print("CASE retained typed document and lost ledger + receipt + index",name)
            f.project("lost "+name)
            if name=="main":
                legacy(f,old)
                note(f,1)
                (f.state/"documents.jsonl").write_text(json.dumps(DOC)+"\n")
                upgrade(f,old)
            else:
                reinstall(f,f.tk)
                write(f,1)
                f.stable(1)
                (f.state/"documents.jsonl").write_text(json.dumps(DOC)+"\n")
                f.call("plan","unchanged")
                f.call("install","unchanged")
            bare.inspect(f,root,2)
            with copy_at_path(f,name+"-triple"):
                for i,path in enumerate((ledger(f),f.mark/".blood-index",f.mark/".blood-sources")):
                    path.rename(work/(name+"-held-"+str(i)))
                before=life.manifest(f.p)
                assert manage(f,"plan","--status")[0]==2
                assert manage(f,"verify")[0]==1
                assert manage(f,"install")[0]==2
                assert before==life.manifest(f.p)
                # Negative control on this copy only. Do not recommend these steps after a refusal.
                code,resp=manage(f,"uninstall")
                if code==0 and resp["verdict"]=="uninstalled":
                    p,j=manage(f,"plan",*f.inputs)
                    if p==0:
                        i,obj=manage(f,"install",*f.inputs)
                        if i==0:
                            status=manage(f,"plan","--status")
                            assert status==bare.terminal(f)
                            verified=manage(f,"verify")
                            print("AFTER LOSS",name,"CLI status,verify",status[0],verified[0],
                                  "memory",status[1].get("memory",{}).get("embedded"),"SQL",life.counts(root,f.p),
                                  "ledger present",ledger(f).exists())
                            if status[0]==0 or verified[0]==0:
                                failures.append(name)
            assert ledger(f).exists()
            bare.inspect(f,root,2)
            print("PASS preserved full original",name)
    print("post-removal incomplete states accepted",failures)
    return int(bool(failures))
