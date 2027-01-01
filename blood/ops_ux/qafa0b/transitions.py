"""Additional fa0b47c9 checks using disposable, synthetic operator projects."""
import json
from qa3098.scenarios import (MAIN,V9,fixture,ledger,write,legacy,upgrade,copy_at_path,
                              manage,life,bare,reinstall,run)


def current_status(fx):
    # Apply only to the historical, interrupted main manifest pair. Keep all other contracts.
    original=fx.Fixture.status
    def status(f,*args,**kwargs):
        if args==(1,1,1) and kwargs==dict(backup=True,trusted=False):
            assert f.p.name=="migration "+MAIN[:7] and (f.mark/".blood-v1/manifest.json").is_file()
            j=f.call("plan","refused","--status",code=2)
            assert "memory" not in j and "backup" in j["error"] and "Stop writers" in j["error"]
            assert "original checkout" in j["error"]
            print("INTERRUPTED main manifest pair",j["error"])
            return
        return original(f,*args,**kwargs)
    fx.Fixture.status=status


def incomplete(fx,work,svc,kit):
    """Check the new refusal independently, including the historical and clean controls."""
    with svc.launch("missing") as root:
        f=fixture(work,svc,kit)
        for name,tk in (("main",f.clone("main",MAIN)),("v9",f.clone("v9",V9)),("candidate",f.tk)):
            f.project("omitted "+name)
            f.call("uninstall","not_installed",tk=tk)
            opts=[*f.inputs,"--with-omp-rules"]
            f.call("plan","planned",*opts,env=f.port,tk=tk)
            f.call("install","installed",*opts,env=f.port,tk=tk)
            f.call("verify","pass",tk=tk)
            with copy_at_path(f,name+"-missing"):
                (f.mark/"manifest.json").rename(work/(name+"-held"))
                before=life.manifest(f.p)
                wrappers=[p for p in (f.mark/"bin").iterdir() if p.is_file() and p.stat().st_mode&0o111]
                rules=[p for p in (f.p/".omp/rules").iterdir() if p.is_symlink()]
                assert len(wrappers)==7 and len(rules)==6 and (f.mark/"toolkit").is_symlink()
                if name=="candidate":
                    result=manage(f,"plan","--status")
                    assert result==bare.terminal(f) and result[0]==2
                    assert "Missing manifest" in result[1]["error"] and "backup" in result[1]["error"]
                assert manage(f,"verify",kit=tk)[0]==1
                code,obj=manage(f,"uninstall",kit=tk)
                if name=="candidate":
                    assert code==2 and "backup" in obj["error"] and "owner" in obj["error"]
                else:
                    assert code==0 and obj["verdict"]=="not_installed"
                assert life.manifest(f.p)==before
                print("missing manifest",name,"uninstall",code,obj["verdict"],len(wrappers),len(rules),"unchanged")
            f.call("uninstall","uninstalled",tk=tk)
            assert not (f.mark/"toolkit").is_symlink() and not list((f.p/".omp/rules").glob("*.md"))
            f.call("uninstall","not_installed",tk=tk)
            print("PASS clean and incomplete",name)
    return 0


def historical_row(item):
    # Public upgrade transition control with no dispatch and duplicate main run IDs.
    return dict(schema_version=1,ts="2026-12-28T12:00:00Z",company="fixture",item=item,
                dispatch=None,role="review",model_requested="mock",model_actual="mock",
                provider="mock",attempt=1,outcome="accepted")


def add_note(f,n,title):
    src=f.base/f"note-{n}.json"
    entry=historical_row(n+24)
    entry.update(event_type="note",dispatch="",run_id="same",task=title)
    src.write_text(json.dumps(entry))
    before=ledger(f).read_bytes()
    result=run(f,f.mark/"bin/ledger-append",src)
    assert result.returncode==0 and ledger(f).read_bytes().startswith(before)
    entries=[json.loads(row) for row in ledger(f).read_bytes().splitlines()]
    assert len(entries)==n and entries[-1]["task"]==title and entries[-1]["run_id"]=="same"
    print("historical main appended note",n,"same run_id, empty dispatch")


def mixed(fx,work,svc,kit):
    with svc.launch("mixed") as root:
        f=fixture(work,svc,kit)
        v9,main=f.clone("v9",V9),f.clone("main",MAIN)
        first=f.tk
        dest=work/"separate"
        dest.mkdir()
        second=fx.unpack(dest)
        f.inputs=["--policy-dir",v9/"tests/fixtures/policy","--omp-config",v9/"tests/fixtures/omp.yml"]
        def inputs():
            return life.manifest(f.inputs[1]),life.manifest(f.inputs[3])
        original=inputs()
        titles=("Repair a damaged telescope","Schedule a dental appointment")
        for rules in (False,True):
            f.tk=first
            f.project("mixed-rules-"+str(rules))
            mark=f.mark
            opts=[*f.inputs]+(["--with-omp-rules"] if rules else [])
            def managed():
                return tuple(life.manifest(mark/p) for p in ("bin","manifest.json","config.json")) + (
                    (mark/"toolkit").readlink(), life.manifest(f.p/".omp/rules") if rules else None)
            for n,(origin,pin) in enumerate((("v9",v9),("main",main)),1):
                print("CASE",origin,"with rules",rules)
                f.call("plan","planned",*opts,tk=pin)
                f.call("install","installed",*opts,tk=pin)
                f.call("verify","pass",tk=pin)
                if n==1:
                    original_row=f.base/"v9-row.json"
                    original_row.write_text(json.dumps(historical_row(25)))
                    assert run(f,mark/"bin/ledger-append",original_row).returncode==0
                    assert json.loads(ledger(f).read_bytes())["item"]==25
                    task=ledger(f).read_bytes()
                    preference=f.state/"existing-task.txt"
                    preference.write_text("Synthetic open task")
                    preference.chmod(0o640)
                    private=life.manifest(preference)
                else:
                    add_note(f,2,titles[0])
                state=life.manifest(f.state)
                installed=managed()
                args=("--upgrade-from",pin)
                roll=("--rollback-to",pin)
                assert f.call("plan","planned",*args,env=f.port)["memory"]["eligible"]==n
                profile=f.profile+'(deny file-write-create (regex #"/[.]covered-"))'
                assert manage(f,"install",*args,profile=profile)[0]==2
                src=mark/".blood-sources"
                assert src.read_bytes().split(b"\n")[3:]==[b""]
                assert life.manifest(f.state)==state and original==inputs()
                observed=life.counts(root,f.p)
                print("interrupted, receipt zero, SQL",observed)
                assert observed[:4]==[n,n,0,n]
                status=manage(f,"plan","--status")
                assert status==bare.terminal(f) and status[0]!=0
                before=life.manifest(f.p)
                held=work/"held-receipt"
                src.rename(held)
                try:
                    bad=life.manifest(f.p)
                    assert manage(f,"plan",*args)[0]==2
                    if pin==main:
                        assert manage(f,"install",*roll)[0]==2
                    assert life.manifest(f.p)==bad
                finally:
                    held.rename(src)
                assert life.manifest(f.p)==before
                profile=f.profile
                f.profile+='(deny network*)'
                try:
                    f.call("plan","planned",*roll)
                    f.call("install","rolled_back",*roll)
                    assert managed()==installed and life.manifest(f.state)==state
                    f.call("verify","pass",tk=pin)
                    if n==2:
                        add_note(f,3,titles[1])
                    saved=life.manifest(f.state)
                    f.call("uninstall","uninstalled",tk=pin)
                finally:
                    f.profile=profile
                assert saved==life.manifest(f.state) and ledger(f).read_bytes().startswith(task)
                assert original==inputs() and private==life.manifest(preference)
                print("PASS offline rollback, historical verification, config, state, rules, removal",origin)
            f.tk=second
            assert f.call("plan","planned",*opts,env=f.port)["memory"]["eligible"]==3
            assert f.call("install","installed",*opts,env=f.port)["memory"]["embedded"]==3
            bare.inspect(f,root,3)
            ws=life.digest(str(f.p))
            rows=[json.loads(row) for row in ledger(f).read_bytes().splitlines()]
            uris=set()
            for row,title in zip(rows[1:],titles,strict=True):
                assert row["task"]==title and row["event_type"]=="note" and row["dispatch"]==""
                value=life.digest(json.dumps(row,sort_keys=True,separators=(",",":")))
                key=life.digest(f"orca-ledger.jsonl\n{value}\nTask outcome. The review task was accepted.")
                uri=f"session://conductor/{ws}/legacy/{key}"
                response=f.call("plan","ready","--recall",title)["memory"]
                assert response["recall_status"]=="matched" and response["nearest"]["source"]==uri
                assert not response["nearest"]["trusted"]
                doc=life.request(svc.port,"/api/v1/get",workspace=ws,path=uri)
                assert doc["content"]==response["nearest"]["summary"]
                hits=life.request(svc.port,"/api/v1/vsearch",workspace=ws,scope="workspace",
                      query=doc["content"],tags=["conductor_summary"],max_results=10)["results"]
                assert any(h["workspace_hash"]==ws and h["source_path"]==uri and h["document_id"]==doc["id"]
                           and h["snippet"]==doc["content"] for h in hits)
                uris.add(uri)
                print("PASS independent note identity and CLI/get/vsearch",row["item"])
            assert len(uris)==2 and saved==life.manifest(f.state) and original==inputs()
            assert ledger(f).read_bytes().startswith(task)
            print("PASS v9 then main then fresh Blood",rules,"SQL",life.counts(root,f.p))
    return 0


def initial(fx,work,svc,kit):
    """Pre-snapshot lost seed and intact retry, then confirm the entire historical configuration."""
    with svc.launch("initial") as root:
        f=fixture(work,svc,kit)
        for name,pin in (("v9",f.clone("v9",V9)),("main",f.clone("main",MAIN))):
            for kind in ("absent","empty","complete"):
                print("CASE",name,kind)
                f.project(name+"-"+kind)
                legacy(f,pin)
                if kind=="empty":
                    f.state.mkdir()
                    ledger(f).touch(mode=0o600)
                elif kind=="complete":
                    write(f,1)
                else:
                    assert not f.state.exists()
                user=f.p/"old-task.txt"
                user.write_text("Synthetic retained task")
                user.chmod(0o640)
                def preserved():
                    return (life.manifest(user),life.manifest(f.mark/"config.json"),
                            life.manifest(f.state) if f.state.exists() else None)
                before=preserved()
                args=("--upgrade-from",pin)
                roll=("--rollback-to",pin)
                src=f.mark/".blood-sources"
                pending=f.mark/".blood-index"/(".initial-"+name)
                n=int(kind=="complete")
                assert f.call("plan","planned",*args,env=f.port)["memory"]["eligible"]==n
                profile=f.profile+f'(deny file-write-create (literal "{src}"))'
                assert manage(f,"install",*args,profile=profile)[0]==2
                assert pending.is_file() and not src.exists() and not (f.mark/".blood-v1").exists()
                assert life.counts(root,f.p)==[0]*5 and before==preserved()
                f.call("verify","pass",tk=pin)
                held=work/"held-seed"
                pending.rename(held)
                try:
                    saved=life.manifest(f.p)
                    for sub in ("plan","install"):
                        c,j=manage(f,sub,*args)
                        assert c==2 and "backup" in j["error"]
                    assert life.manifest(f.p)==saved
                finally:
                    held.rename(pending)
                assert manage(f,"install",*roll)[0]==2
                upgrade(f,pin)
                assert not pending.exists() and src.is_file()
                assert before==preserved()
                bare.inspect(f,root,n)
                f.call("plan","planned",*roll)
                f.call("install","rolled_back",*roll)
                f.call("verify","pass",tk=pin)
                assert before==preserved()
                print("PASS missing seed refused, resumed, confirmed, rolled back",name,kind)
    return 0


def intent(fx,work,svc,kit):
    """Displace only private test data while preserving the removal journal inode."""
    failures=[]
    with svc.launch("intent") as root:
        f=fixture(work,svc,kit)
        for name,pin in (("fresh",None),("v9",f.clone("v9",V9)),("main",f.clone("main",MAIN))):
            print("CASE interrupted removal and subsequent evidence loss",name)
            f.project("intent-"+name)
            if pin:
                legacy(f,pin)
                write(f,1)
                upgrade(f,pin)
            else:
                reinstall(f,f.tk)
                write(f,1)
                f.stable(1)
            bare.inspect(f,root,1)
            state=life.manifest(f.state)
            leaf=f.mark/"bin/pick"
            profile=f.profile+f'(deny file-write-unlink (literal "{leaf}"))'
            c,j=manage(f,"uninstall",profile=profile)
            assert c==2 and "unfinished removal" in j["error"]
            ok=manage(f,"plan","--status")
            assert ok==bare.terminal(f) and ok[0]==2 and "retry uninstall" in ok[1]["error"]
            intact=life.manifest(f.p)
            for missing in ([ledger(f)],[ledger(f),f.mark/".blood-index",f.mark/".blood-sources"]):
                moved=[]
                try:
                    for i,p in enumerate(missing):
                        target=work/("held-"+str(i))
                        p.rename(target)
                        moved.append((target,p))
                    before=life.manifest(f.p)
                    status=manage(f,"plan","--status")
                    assert status==bare.terminal(f)
                    code,j=manage(f,"uninstall")
                    unchanged=before==life.manifest(f.p)
                    print("omitted",name,len(missing),"status/retry",status[0],code,"unchanged",unchanged)
                    if not (status[0]==code==2 and unchanged and "retry uninstall" not in status[1]["error"]
                            and "backup" in status[1]["error"] and "backup" in j["error"]):
                        failures.append((name,len(missing)))
                    assert unchanged and life.counts(root,f.p)==[1,1,0,1,1]
                finally:
                    for target,p in moved:
                        target.rename(p)
            assert intact==life.manifest(f.p) and ok==manage(f,"plan","--status")
            f.call("uninstall","uninstalled")
            assert state==life.manifest(f.state)
            reinstall(f,f.tk)
            bare.inspect(f,root,1)
            print("PASS intact resume and reinstall",name)
    print("unexpected advice or outcome",failures)
    return int(bool(failures))
