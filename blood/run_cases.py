"""observer-run process, journal, environment, isolation and quota fixtures."""
import contextlib, io, json, os, shutil, sqlite3, subprocess, sys, tempfile, time, signal
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import ROOT, Standalone
ID="5c2b960a-b4c0-42c6-89ab-f47fdf245cf1"
SCRIPT=r'''#!/bin/sh
set -e
echo child-out
echo child-err >&2
[ "$1" = --session-id ] && [ "$2" = "$CONDUCTOR_OBSERVER_RUN_ID" ]
test -s "$CONDUCTOR_OBSERVER_SEEN"
if [ "$3" = --config ]; then
  test -s "$4"
  shift 4
else
  shift 2
fi
{ printf '%s\n' "$@"; /usr/bin/env | /usr/bin/grep -E '^(NO_PROXY|no_proxy|OTEL_|CONDUCTOR_PROFILE|CLAUDE_CODE_)' | /usr/bin/sort; } > "$HOME/call"
case "$MODE" in
  signal) kill -TERM $$ ;;
  forward|meter) trap 'exit 17' TERM; echo yes > "$HOME/ready"; while :; do /bin/sleep 0.02; done ;;
  fail) exit 35 ;;
esac
'''
def setup(home,mode,claude,kind):
    home.mkdir()
    journal=home/"seen"
    ledger=home/"ledger"
    if mode=="seen-dir": journal.mkdir()
    if mode=="ledger-dir": ledger.mkdir()
    if mode=="duplicate": journal.write_text(json.dumps(dict(run_id=ID))+"\n")
    if mode=="again": ledger.write_text(json.dumps(dict(run_id=ID))+"\n")
    child=home/"child"
    if mode!="missing":
        child.write_text(SCRIPT)
        child.chmod(0o600 if mode=="permission" else 0o500)
    path=home/("projects/repo" if claude else "custom")/((ID if claude else "prefix"+ID)+".jsonl")
    path.parent.mkdir(parents=True)
    messages=[]
    def message(model,**kw):
        messages.append(json.dumps(dict(type="assistant" if claude else "message",message=dict(role="assistant",model=model,**kw))))
    if claude:
        message("one",id="A",usage={"input_tokens":50})
        message("two",id="B",usage={"output_tokens":5,"cache_creation_input_tokens":10})
        message("one",id="A",usage={"input_tokens":9,"output_tokens":True})
    else:
        message("first",provider="codex",credentialId=4,usage={"input":12,"output":-1})
        message("invalid model",usage={"output":500})
        message("devin/test",provider="devin",credentialId=12,usage={"cacheRead":13,"output":11},
                stopReason="error" if mode=="weekly" else "done",errorMessage="FAILED_PRECONDITION: weekly usage quota exhausted")
    if mode=="bad": path.write_bytes(b'\xff')
    elif mode!="empty":
        path.write_text("bad row\n"+"\n".join(messages)+"\n")
        (path.parent/"foreign.jsonl").write_text(messages[0])
    env=dict(HOME=str(home),OMP_CONFIG=str(home/"none"),POLICY_DIR=str(home/"policy"),ORCA_LEDGER=str(ledger),
        CLAUDE_CONFIG_DIR=str(home),CONDUCTOR_OBSERVER_SEEN=str(journal),MODE=mode,LANG="C",COLUMNS="80",
        OTEL_EXPORTER_OTLP_HEADERS="remove",OTEL_EXPORTER_OTLP_TRACES_CERTIFICATE="remove",
        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://invalid.invalid",NO_PROXY="example.invalid",PATH="/usr/bin:/bin",
        PI_CODING_AGENT_DIR=str(home),QUOTA_NOW="1830000000",OMP=str(home/"fake-usage"))
    if mode=="meter":
        with sqlite3.connect(home/"agent.db") as db:
            db.executescript("""CREATE TABLE auth_credentials(id INT,provider TEXT,credential_type TEXT,disabled_cause TEXT);
            CREATE TABLE auth_credential_blocks(credential_id INT,provider_key TEXT,blocked_until_ms INT);
            INSERT INTO auth_credentials VALUES(12,'devin','oauth',null),(15,'devin','oauth',null);""")
        seat=dict(provider="devin",fetchedAt=1829999999000,metadata=dict(accountId="seat-z",credentialIds=[12,15],credentialId=15),
                  limits=[dict(id="devin:quota:weekly",amount={"remainingFraction":0},window={"id":"7d","resetsAt":1830050000000})])
        (home/"reports").write_text(json.dumps(dict(reports=[seat])))
        tool=home/"fake-usage"
        tool.write_text('#!/bin/sh\necho "$@" > "$HOME/usage"\n/bin/cat "$HOME/reports"\n')
        tool.chmod(0o500)
    args=["--bot","bot","--task","task","--item","item","--profile","test","--role","writer","--account","a",
          "--model-requested","devin/test" if mode=="meter" else "model","--harness","claude" if claude else "omp",
          "--attempt","2","--virtual-day","1","--retry-of","attempt1","--dispatch","d"]
    if mode!="uuid": args+=["--run-id",ID]
    if kind: args+=kind
    if mode!="no-command":
        args+=["--",str(child),"--session-dir",str(path.parent),"x y"]
        if mode=="resume": args+=["--resume=old"]
        args+=["--","--resume"]
    return env,args

def result(runner,home,stage,mode,claude,kind):
    env,args=setup(home,mode,claude,kind)
    name="observer-run"
    if stage=="v9":
        cmd=["/usr/bin/sandbox-exec","-p","(version 1)(allow default)(deny network*)",sys.executable,"-IB",ROOT/"bin"/name]
    else:
        profile=runner.profile+f'(allow file-write* (subpath {json.dumps(str(home))}))'
        cmd=["/usr/bin/sandbox-exec","-p",profile,runner.bin/name]
        env["PATH"]=str(runner.bin)
    p=subprocess.Popen(cmd+args,cwd=home,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    try:
        if mode=="forward":
            for _ in range(200):
                if (home/"ready").exists() or p.poll()!=None: break
                time.sleep(.01)
            if p.poll()==None: p.send_signal(signal.SIGTERM)
        out,err=p.communicate(timeout=42 if mode=="meter" else 5)
    finally:
        if p.poll()==None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
    data=dict(code=p.returncode,out=out.decode(),err=err.decode())
    generated=None
    for key in ["seen","ledger","call","usage",".conductor/quota-pacing.json"]:
        path=home/key
        if not path.is_file(): continue
        data[key+"-mode"]=oct(path.stat().st_mode&0o777)
        if key in ["call","usage"]:
            data[key]=path.read_text()
            if mode=="uuid":
                assert generated and "conductor.run_id="+generated in data[key]
                data[key]=data[key].replace(generated,"<uuid>")
            continue
        rows=json.loads(path.read_text()) if key.startswith(".") else [json.loads(l) for l in path.read_text().splitlines()]
        if key in ["seen","ledger"]:
            for row in rows:
                if mode=="uuid":
                    import uuid
                    assert uuid.UUID(row["run_id"]).version==4
                    if generated: assert generated==row["run_id"]
                    generated=row["run_id"]
                    row["run_id"]="<uuid>"
                if "end_ns" in row:
                    assert abs((row["end_ns"]-row["start_ns"])/1e9-row["duration_s"])<1e-8
                for k in ("ts","start_ns","end_ns","duration_s"): row.pop(k,None)
        data[key]=rows
    shutil.rmtree(home)
    return data

def run(work,candidate,slow):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="run fixture ") as d:
        base=Path(d)
        with contextlib.redirect_stdout(io.StringIO()): runner=Standalone(work,base)
        shutil.copytree(work/"ops",base/"ops")
        cases=[(m,False,[]) for m in ("ok","empty","uuid","weekly","bad","fail","missing","permission","signal","forward",
             "duplicate","again","seen-dir","ledger-dir","no-command","resume")]
        cases+=[("claude",True,[]),("claude-fail",True,["--role","UP"])]
        cases+=[(k,False,[k,v]) for k,v in [("--run-id","bad"),("--attempt","0"),("--virtual-day","x"),("--bot","bad bot"),("--profile","UP"),("--harness","bad")]]
        if slow: cases=[("meter",False,[])]
        rows={}
        for stage in ("v9","direct","public"):
            if stage=="public":
                (base/"native-bin").mkdir()
                shutil.copy2(candidate/"native-bin/observer-run",base/"native-bin/observer-run")
                shutil.copy2(candidate/"bin/observer-run",base/"bin/observer-run")
            rows[stage]={mode:result(runner,base/"case",stage,mode,claude,kind) for mode,claude,kind in cases}
        rows["differences"]={k:[m for m in rows[k] if rows[k][m]!=rows["v9"][m]] for k in ("direct","public")}
        if slow:
            for stage in ("v9","direct","public"):
                r=rows[stage]["meter"]
                assert r["ledger"][0]["reason"]=="devin_seat_stopped" and r["code"]==17
        else:
            assert rows["v9"]["ok"]["ledger"][0]["run_status"]=="succeeded" and rows["v9"]["forward"]["code"]==17
        print(json.dumps(rows,indent=2).replace(d,"<fixture>"))
        assert not any(rows["differences"].values()),rows["differences"]

if __name__=="__main__": run(Path(sys.argv[1]),Path(sys.argv[2]),"--slow" in sys.argv)
