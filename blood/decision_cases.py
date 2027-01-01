"""Compare private receipt publication with a fixed synthetic account in both implementations."""
import contextlib,hashlib,json,os,re,shutil,subprocess,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from route_cases import ROOT,isolated_build

def digest(data):
    return hashlib.sha256(data).hexdigest()

def run(work,kit):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        base=Path(d)
        home=base/"case"
        home.mkdir()
        with contextlib.redirect_stdout(sys.stderr):
            runner=isolated_build(work,base,"route-decision")
        (runner.bin/"python3").unlink()
        public=base/"public"
        (public/"bin").mkdir(parents=True)
        (public/"native-bin").mkdir()
        shutil.copy2(kit/"bin/route-decision",public/"bin/route-decision")
        shutil.copy2(runner.bin/"route-decision",public/"native-bin/route-decision")
        rules=base/"rules.json"
        shutil.copy2(ROOT/"config/routing-rules.json",rules)
        env=dict(PATH="/usr/bin:/bin",HOME=str(home),POLICY_DIR=str(home),ORCA=str(home/"stub"),
                 ROUTING_RULES=str(rules),COLUMNS="80",PYTHONDONTWRITEBYTECODE="1",
                 CONDUCTOR_OTEL_LOG=str(home/"drops"),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid")
        records={}
        for name in ("owner","delegate","delegate-early","delegate-answered","delegate-bad-history","wrong-actor","wrong-text",
                     "dry-run","bad-grant","reserved","malformed","wrong-repo","bad-selector","expired",
                     "exact","non-executable","wrong-identity","no-event","legacy","partial","rejected","bad-item",
                     "bad-approver","no-task","help","help-record","empty","command","required"):
            results={}
            for mode in ("v9","direct","public"):
                shutil.rmtree(home)
                (home/"profiles").mkdir(parents=True)
                state=home/".conductor"
                state.mkdir()
                folder=state/"route-decisions"
                task=dict(id="fixture",role="implement",high_risk=True)
                sel="anthropic/claude-sonnet-5-6:high"
                spec=home/"spec"
                source=home/"task"
                source.write_text(json.dumps(task))
                spec.write_text("synthetic spec\n")
                audit=dict(schema=1,question="model_route",task=task,role="implement",selector=sel,
                           profile="personal",item=7,escalate_to="owner",risk_flags=["high_risk"],escalation_reasons=["high_risk"])
                (state/"route-decisions.jsonl").write_text("{" if name=="malformed" else json.dumps(audit)+"\n")
                if name=="delegate-bad-history":
                    with (state/"route-decisions.jsonl").open("a") as f:
                        print(json.dumps(dict(audit,task=dict(task,tags=1))),file=f)
                profile=dict(status="active",company="personal",repos=[dict(orca_repo="id:repo")])
                delegated=name.startswith("delegate") or name in ("bad-grant","wrong-text")
                actor="11111111-2222-3333-4444-555555555555"
                grant=dict(item=8,event="e1",text_sha256=digest(b"permission"),bot_id=actor,wait_minutes=15)
                if name=="bad-grant":grant["wait_minutes"]=1
                if delegated:profile["delegated_approval"]=grant
                if name=="reserved":profile["standing_run_approval"]=dict(item=7,event="e5")
                (home/"profiles/personal.json").write_text(json.dumps(profile))
                expected=dict(profile="personal",item=7,task="fixture",role="implement",selector=sel,question="e2",
                    task_sha256=digest(source.read_bytes()),spec_sha256=digest(spec.read_bytes()),repo="id:repo",worktree="new-child")
                def event(id,text,at,bot=None):
                    return dict(id=id,kind="commented",actor=dict(kind="bot",botId=bot) if bot else dict(kind="owner"),at=at,data=dict(text=text))
                ask=event("e2","approval?",2000,"00000000-2222-3333-4444-555555555555")
                ask["data"]["ask"]=dict(questions=[dict(prompt="approval?")])
                msg="approve-delegated "+json.dumps(expected,sort_keys=True,separators=(",",":"))
                events=[ask] if delegated else [event("e5","duyệt",1000,actor if name=="wrong-actor" else None)]
                if name=="delegate-answered":events.append(event("e3","no",3000))
                if name=="no-event":events=[]
                for item,items in [(7,events),(8,[event("e1","permission",1000),event("e5","wrong" if name=="wrong-text" else msg,901999 if name=="delegate-early" else 902000,actor)])]:
                    data=dict(item=dict(number=9 if name=="wrong-identity" else item),events=items,nextCursor=None)
                    (home/str(item)).write_text(json.dumps(dict(ok=True,result=data)))
                stub=home/"stub"
                stub.write_text('#!/bin/sh\necho "$@" >> "$HOME/calls"\ncase "$4" in 7|8) /bin/cat "$HOME/$4" ;; *) exit 31 ;; esac\n')
                if name!="non-executable":stub.chmod(0o500)
                if name in ("partial","legacy"):
                    folder.mkdir()
                    key="a"*32
                    (folder/(key+".used")).write_text(json.dumps(dict(id=key,schema=1,approver="owner",item=7,owner_ref="e5") if name=="legacy" else {}))
                args=["record","--task",str(source),"--profile","personal","--item","7","--repo","id:repo","--worktree","new-child",
                      "--spec-file",str(spec),"--selector",sel,"--approver","delegate" if delegated else "owner","--reason","fixture","--owner-ref","e5"]
                if delegated:args+=["--question-ref","e2"]
                args+=dict(expired=["--ttl","0s"],rejected=["--approver","nho"],**{"dry-run":["--dry-run"],
                    "bad-item":["--item","bad"],"bad-approver":["--approver","no"],"bad-selector":["--selector","bad"],
                    "wrong-repo":["--repo","id:else"],"exact":["--selector","openai-codex/gpt-6.3-astra:xhigh"]}).get(name,[])
                if name=="no-task":source.unlink()
                args={"help":["--help"],"help-record":["record","--help"],"empty":[],"command":["other"],"required":["record"]}.get(name,args)
                rows=[]
                for attempt in range(2 if name in ("owner","delegate") else 1):
                    if mode=="v9":
                        p=subprocess.run([sys.executable,"-IB",ROOT/"tests/route_cli_fixture.py",home,"route-decision",*args],capture_output=True,env=env,cwd=home,timeout=10)
                    else:
                        runner.bin=(base/"bin" if mode=="direct" else public/"bin")
                        p=runner(home,env,["route-decision",*args],True)
                    out=p.stdout.decode()
                    identity=json.loads(out).get("id") if out.startswith("{") else None
                    if identity:
                        assert re.fullmatch("[a-f0-9]{32}",identity)
                    rows.append([p.returncode,out.replace(identity or "<unused>","<receipt>"),p.stderr.decode().replace(str(home),"<home>")])
                files={}
                for f in sorted(folder.iterdir() if folder.exists() else []):
                    data=f.read_text()
                    if f.suffix==".sha256":
                        assert data==digest(f.with_suffix(".json").read_bytes())
                        data="<verified-sha256>"
                    if f.suffix==".json":
                        receipt=json.loads(data)
                        receipt["expires_at"]-=receipt.pop("issued_at")
                        data=json.dumps(receipt,sort_keys=True)
                    files[re.sub(r"^[a-f0-9]{32}[.]","<receipt>.",f.name)]=[oct(f.stat().st_mode&0o777),re.sub(r'(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])','<receipt>',data)]
                calls=home/"calls"
                results[mode]=dict(rows=rows,files=files,calls=calls.read_text() if calls.exists() else "")
            records[name]=results
        bad=[k for k,v in records.items() if v["v9"]!=v["direct"] or v["v9"]!=v["public"]]
        print(json.dumps(dict(account="fixed fixture only",count=len(records),differences=bad,cases=records),indent=2))
        assert all([r[0] for r in records[k]["v9"]["rows"]]==[0,2] for k in ("owner","delegate"))
        assert not bad,bad

if __name__=="__main__":run(*map(Path,sys.argv[1:]))
