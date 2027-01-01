"""Paired wall times for new public services, including subprocess startup."""
import contextlib,io,json,os,re,shutil,subprocess,sys,tempfile,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"blood"),str(ROOT)]
from compare import distribution
from route_cases import isolated_build
from tests.test_glue import REPORT

def measure(work,candidate,count=31):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="service bench ") as d:
        base=Path(d)
        home=base/"case"
        home.mkdir()
        project=base/"project"
        env=dict(HOME=str(home),TMPDIR=d,PATH=str(Path(sys.executable).parent)+":/usr/bin:/bin",
                 LANG="C",PYTHONDONTWRITEBYTECODE="1",PYTHONNOUSERSITE="1",
                 GIT_ALLOW_PROTOCOL="file",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_OPTIONAL_LOCKS="0",
                 ORCA_LEDGER=str(home/"ledger"),CONDUCTOR_OBSERVER_SEEN=str(home/"journal"),
                 OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid",CONDUCTOR_OTEL_LOG=str(home/"drop"),
                 POLICY_DIR=str(home/"policy"),OMP_CONFIG=str(home/"omp.yml"),CONDUCTOR=str(home/"judge"),
                 JEV_LOG=str(home/"judge.log"),ROUTING_RULES=str(ROOT/"config/routing-rules.json"))
        def git(*args):
            subprocess.run(["/usr/bin/git",*args],env=env,cwd=home,check=True)
        git("init","-q",project)
        kits=[]
        for j in range(2):
            tk=base/str(j)
            git("clone","--no-local","--single-branch","-q",ROOT,tk)
            (tk/"dirty").touch()
            if j:
                (tk/"native-bin").mkdir()
                for folder in ("bin","native-bin"):
                    shutil.copy2(candidate/folder/"conductor-install",tk/folder/"conductor-install")
            kits.append(tk)
        shutil.copytree(ROOT/"tests/fixtures/policy",home/"policy")
        shutil.copy2(ROOT/"tests/fixtures/omp.yml",home/"omp.yml")
        (home/"judge").write_text('print(\'{"answers":{"model_route":{"choice":"gpt-6.2-sol","confidence":0.91},"high_risk":{"noul":0.02}},"_latency_s":0.01}\')\n')
        (home/"task").write_text('{"role":"implement","id":"fixture"}')
        (home/"policy/providers.json").write_text('{"jev":{"decides":["model_route"]}}')
        with contextlib.redirect_stdout(io.StringIO()): runner=isolated_build(work,base,"model-route")
        ref=f"""import sys,pathlib
sys.path.insert(0,{str(ROOT)!r})
from conductor_orca import model_route,cli_quota
model_route.state_directory=lambda:pathlib.Path({str(home/".conductor")!r})
sys.exit(cli_quota.model_route_main())"""
        modes={"report-glue":["--in","-","--kind","worker_to_bot","--dry-run"],
               "observer-run":["--bot","agent","--item","x","--task","t","--role","writer","--profile","test","--model-requested","model",
                   "--run-id","8d95e822-5c42-461c-a6b6-eefb0a9f6041","--harness","omp","--","/usr/bin/true"],
               "conductor-install":["plan","--target",str(project),"--with-omp-rules"],
               "model-route":["--task","task","--profile","personal","--item","1"]}
        samples={k:[[],[]] for k in modes}
        for i in range(count+3):
            for name,args in modes.items():
                pair=[]
                for j in [i%2,1-i%2]:
                    audit=home/".conductor/route-decisions.jsonl"
                    files=[home/x for x in ("journal","ledger","drop","judge.log")]+[audit]
                    for p in files: p.unlink(missing_ok=True)
                    exe=[(kits[j] if name=="conductor-install" else (ROOT,candidate)[j])/"bin"/name]
                    if name=="model-route": exe=[runner.bin/name] if j else [sys.executable,"-IB","-c",ref]
                    payload=REPORT.encode() if name=="report-glue" else b""
                    start=time.perf_counter_ns()
                    r=subprocess.run([*exe,*args],env=env,cwd=home,capture_output=True,input=payload,timeout=15)
                    elapsed=(time.perf_counter_ns()-start)/1e6
                    assert r.returncode==0,(name,j,r.stdout[:250],r.stderr[:320])
                    def normalize(b):
                        return re.sub(rb'"ts": "[^"]+"',b'"ts": "<utc>"',b)
                    state={}
                    for p in files:
                        if not p.is_file():continue
                        raw=p.read_bytes()
                        if p.name in ("journal","ledger"):
                            v=json.loads(raw)
                            for key in ["start_ns","end_ns","duration_s","ts"]:v.pop(key,None)
                            raw=v
                        elif p.name=="drop":raw=raw.split(b" ",1)[-1]
                        else:raw=normalize(raw)
                        state[p.name]=(p.stat().st_mode,raw)
                    pair.append((normalize(r.stdout),r.stderr,state))
                    if i>=3:samples[name][j].append(round(elapsed,4))
                assert pair[0]==pair[1],(name,pair)
        return dict(pairs=count,warmups=3,launch="public except model-route fixture account pair",cases={
            key:dict(v9=distribution(values[0]),candidate=distribution(values[1])) for key,values in samples.items()})

if __name__=="__main__": print(json.dumps(measure(Path(sys.argv[1]),Path(sys.argv[2])),indent=2))
