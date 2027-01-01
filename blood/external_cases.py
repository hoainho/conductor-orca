"""Synthetic Python integration, explicitly separate from CPython-denied core tests."""
import contextlib
import difflib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import ROOT,reference,Standalone
from routes_cases import fake_tools
import edge_cases

def child(home,env,args,exe):
    profile=f'''(version 1)(allow default)(deny network*)(deny file-write*)
        (allow file-write* (subpath {json.dumps(str(home))}) (literal "/dev/null"))
        (deny file-read* (subpath "/Users"))(deny process-exec (subpath "/Applications/Orca.app"))'''
    return subprocess.run(["/usr/bin/sandbox-exec","-p",profile,exe,*args[1:]],env=dict(env,
        PATH=str(Path(sys.executable).parent)+":/usr/bin:/bin"),cwd=home,capture_output=True,timeout=10)


class Integrations(Standalone):
    def __call__(self,home,env,args,write=False,stdin=None):
        if args[0]=="jev-ask":
            return child(home,env,args,self.bin/args[0])
        return super().__call__(home,env,args,write,stdin)

def run(work,candidate):
    os.umask(0o077)
    edge_cases.Standalone=Integrations
    edges=edge_cases.exercise(work)
    for name,row in edges.items():
        if name.startswith("nonexec"): assert row["match"],row
    results={"original":edges}
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="judge path ") as tmp:
        base=Path(tmp)
        home=base/"home"
        home.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            runner=Standalone(work,base)
        (base/"native-bin").mkdir()
        for name in ["pick","jev-ask"]:
            shutil.copy2(candidate/"native-bin"/name,base/"native-bin"/name)
            shutil.copy2(candidate/"bin"/name,runner.bin/name)
        shutil.copytree(ROOT/"tests/fixtures/policy",base/"policy")
        shutil.copy2(ROOT/"tests/fixtures/omp.yml",base/"omp.yml")
        shutil.copytree(work/"config",base/"config")
        judge=home/"trusted judge"
        env=dict(HOME=str(home),PATH="/usr/bin:/bin",COLUMNS="80",JEV_LOG=str(home/"log"),CONDUCTOR_OTEL_LOG=str(home/"otel"),
                 POLICY_DIR=str(base/"policy"),OMP_CONFIG=str(base/"omp.yml"),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid",
                 PYTHONDONTWRITEBYTECODE="1",PYTHONNOUSERSITE="1",**fake_tools(home))
        env["CONDUCTOR"]=str(judge)
        tools=[("pick",["pick","personal","implement","--json"]),("judge",["jev-ask","--questions",'{"value":"Tôi"}',
            "--profile","fixture","--item","4","--purpose","task","--state","{}","--model","unit","--timeout","2"])]
        for key,args in tools:
            original=args
            for case in (["timeout"] if key=="judge" else [])+["success","refusal","invalid","missing"]:
                args=[*original[:-1],"-3"] if case=="timeout" else original
                if case!="missing":
                    judge.write_text('''import sys,json,os
with open("calls","a") as out: print(json.dumps([sys.executable,sys.argv,oct(os.stat(__file__).st_mode&511)]),file=out)
if os.environ["CASE"]=="timeout": import time;time.sleep(2)
if os.environ["CASE"]=="refusal": sys.exit("fixture error")
if os.environ["CASE"]=="invalid": print("bad JSON");sys.exit()
print(json.dumps({"running":[],"blocked":[]} if sys.argv[1]=="status" else {"answers":{"v":42},"_latency_s":0.1}))
''')
                    judge.chmod(0o600)
                else: judge.unlink()
                env["CASE"]=case
                observations=[]
                for variant in ("v9","binary","public"):
                    for path in ["calls","log","otel"]: (home/path).unlink(missing_ok=True)
                    if variant=="v9": p=reference(home,env,args)
                    else: p=child(home,env,args,base/("native-bin" if variant=="binary" else "bin")/args[0])
                    observed={"exit":p.returncode,"stdout":p.stdout.decode(),"stderr":p.stderr.decode()}
                    if (home/"calls").exists(): observed["calls"]=json.loads((home/"calls").read_text())
                    if case!="missing":
                        assert judge.stat().st_mode&511==0o600
                        assert observed["calls"][2]=="0o600"
                    if (home/"log").exists():
                        row=json.loads((home/"log").read_text())
                        row.pop("ts")
                        if "error" in row: row.pop("latency_s")
                        observed["event"]=row
                    observations.append(observed)
                assert observations[0]==observations[1]==observations[2],(case,observations)
                results[key+"-"+case]=observations[0]
        return json.loads(json.dumps(results).replace(tmp,"<fixture>"))


if __name__=="__main__":
    print(json.dumps(run(*(Path(x).resolve() for x in sys.argv[1:])),indent=2))
