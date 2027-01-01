"""Route tests with one compile-time fixture path. Never call an account-backed route on this host."""
from collections import Counter
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).parent.resolve()))
from standalone_cases import ROOT,Standalone,snapshot

def isolated_build(work,base,name):
    runner=Standalone(work,base)
    with tempfile.TemporaryDirectory(dir=work) as d:
        folder=Path(d)
        for f in (work/"src").iterdir():
            if f.name=="lib": shutil.copytree(f,folder/"lib")
            elif f.suffix in (".blood",".h",".c"): shutil.copy2(f,folder/f.name)
        src=folder/"route_history.blood"
        text=src.read_text()
        begin=text.index("    let path=Vec.filled")
        end=text.index("\n}",begin)
        src.write_text(text[:begin]+'    "'+str(base/'case/.conductor')+'"'+text[end:])
        assert str(base).startswith("/private/tmp/") and "Codec.account_home" not in src.read_text()
        env=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),CLANG_MODULE_CACHE_PATH=str(work/"clang"),
                 BLOOD_OFFLINE="1",PATH="/usr/bin:/bin:/usr/sbin:/sbin")
        (runner.bin/name).unlink()
        subprocess.run([work/"compiler/blood","build","conductor.main","--release","--offline","-o",runner.bin/name],
                       env=env,cwd=d,check=True,stdout=sys.stderr)
    return runner

def run(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        base=Path(d)
        home=base/"case"
        home.mkdir()
        runner=isolated_build(work,base,"model-route")
        rules=base/"rules.json"
        shutil.copy2(ROOT/"config/routing-rules.json",rules)
        env=dict(PATH="/usr/bin:/bin",HOME=str(home),POLICY_DIR=str(home),CONDUCTOR=str(home/"judge"),
                 ROUTING_RULES=str(rules),JEV_LOG=str(home/"judge.log"),COLUMNS="80",PYTHONDONTWRITEBYTECODE="1",
                 CONDUCTOR_OTEL_LOG=str(home/"drops"),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid")
        ref=f"""import sys,pathlib
sys.path.insert(0,{str(ROOT)!r})
from conductor_orca import model_route,cli_quota
model_route.state_directory=lambda:pathlib.Path({str(home/".conductor")!r})
sys.exit(cli_quota.model_route_main())
"""
        queue=[]
        def add(name,task=None,choice="gpt-6.2-sol",conf=.91,risk=.02,mode="ok",policy=None,item=None,**fields):
            row=dict(role="implement",id="fixture",**{}) if task is None else task
            if isinstance(row,dict): row.update(fields)
            queue.append((name,row,choice,conf,risk,mode,policy,item or str(len(queue)+1)))
        add("default",ignored="discard")
        add("low",conf=.69)
        add("high",risk=.5)
        add("wrong",choice="absent")
        add("deviation",choice="claude-sonnet-5-6")
        add("bad-confidence",conf=2)
        add("missing-choice",choice=None)
        add("failure",mode="error")
        add("invalid",mode="bad")
        add("denied",policy={})
        add("forbidden",policy={"nevER":1,"never_decides":["model_route"]})
        add("tag",tags=["security","new_permission","prod"])
        add("waiver",role="review",writer_model="gpt-6.3-astra",tags=["waive_review"],choice="claude-opus-5-6")
        add("anonymous",role="review")
        add("waiver-unknown",role="review",tags=["waive_review"])
        add("budget",budget_exceeded=True)
        add("context",context_tokens=5000000)
        add("medium",context_tokens=300000)
        add("plan",role="plan",tier="L",tags=["architecture"],choice="claude-fable-5-2")
        add("small",tier="S",choice="claude-sonnet-5-6")
        add("hard",tier="L",tags=["ambiguous"],choice="claude-opus-5-6")
        add("negative",send_backs=-1)
        add("lineage",lineage=" ")
        add("invalid-role",role="wrong")
        add("array",task=[])
        add("bad-tags",tags="bad")
        add("bad-tag-element",tags=[1])
        add("missing-lineage",task={"role":"implement","send_backs":1})
        add("exhausted",send_backs=4)
        for key,row in json.loads(rules.read_text())["roles"].items():
            add("role-"+key,role=key,writer_model="claude-sonnet-5-6",choice=next(iter(row["options"])))
        add("prior-specific",tags=["new_permission"],item="501")
        add("sibling",id="other",item="501")
        add("restored",id="other",lineage="fixture",item="501")
        add("owner-history",tags=["prod"],item="502")
        add("owner-sticky",id="other",item="502")
        add("repair",send_backs=2,item="503")
        add("decrease",send_backs=1,item="503")
        add("damaged",mode="damaged")
        oracle=[]
        for stage in ("v9","blood"):
            shutil.rmtree(home)
            home.mkdir()
            judge=home/"judge"
            judge.write_text('''#!/bin/sh
""":"
printf '%s\\n' "$@" > calls
if [ -f fail ]; then echo 'test failure' >&2; exit 3; fi
exec /bin/cat answer
":"""
from pathlib import Path
import sys
Path("calls").write_text("\\n".join(sys.argv[1:])+"\\n")
if Path("fail").exists(): sys.exit("test failure")
print(Path("answer").read_text())
''')
            judge.chmod(0o700)
            log=home/".conductor/route-decisions.jsonl"
            counts=Counter()
            failures=[]
            for i,(name,task,choice,confidence,risk,mode,policy,item) in enumerate(queue):
                for f in ("calls","fail","judge.log","drops"): (home/f).unlink(missing_ok=True)
                if mode=="error": (home/"fail").touch()
                if mode=="damaged": log.write_text("{")
                answer=dict(answers=dict(model_route=dict(choice=choice,confidence=confidence),high_risk=dict(noul=risk)),_latency_s=.01)
                (home/"answer").write_text("oops" if mode=="bad" else json.dumps(answer))
                (home/"providers.json").write_text(json.dumps({"jev":policy if policy is not None else {"decides":["model_route"]}}))
                data=json.dumps(task).encode()
                (home/"input").write_bytes(data)
                args=["--profile","personal","--item",item,"--task","-" if i%2 else "input"]
                if stage=="v9":
                    p=subprocess.run([sys.executable,"-IB","-c",ref,*args],env=env,cwd=home,input=data,capture_output=True,timeout=10)
                else: p=runner(home,env,["model-route",*args],True,data)
                def normalize(body):
                    return re.sub(r'"ts": "[^"]+"','"ts": "<utc>"',body)
                row=[p.returncode,normalize(p.stdout.decode()),p.stderr.decode()]
                for f in (log,home/"judge.log",home/"calls",home/"drops"):
                    if not f.exists(): row.append(None); continue
                    body=normalize(f.read_text())
                    if f.name=="drops": body=body.split(" ",1)[1]
                    if f.name=="judge.log" and '"error":' in body: body=re.sub('"latency_s": [0-9.]+','"latency_s": 0',body)
                    if f==log: body=body.splitlines()[-1]
                    row.append((f.stat().st_mode,body))
                counts[p.returncode]+=1
                if stage=="v9": oracle.append(row)
                elif row!=oracle[i]:
                    failures.append(name)
                    for j,(a,b) in enumerate(zip(oracle[i],row)):
                        if a!=b:
                            offset=next((k for k,(x,y) in enumerate(zip(str(a),str(b))) if x!=y),0)
                            print(name,j,str(a)[max(0,offset-50):offset+145],"VS",str(b)[max(0,offset-50):offset+145])
            print(stage,len(queue),dict(counts),failures)
            assert not failures

if __name__=="__main__":
    run(Path(sys.argv[1]).resolve())
