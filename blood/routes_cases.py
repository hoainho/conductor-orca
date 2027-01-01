"""Isolated, paired checks for all seven installed commands, plus direct context-pack."""
import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone, ROOT, fixture

TOOLS=("policy-check","pick","alias-guard","report-check","context-pack","jev-ask","ledger-append")


class Requests(BaseHTTPRequestHandler):
    def log_message(self,*a): pass

    def do_GET(self):
        req=urllib.parse.urlsplit(self.path)
        body=json.loads(self.rfile.read(int(self.headers.get("content-length","0"))) or b"null")
        self.server.calls.append([self.command,self.path,body])
        mode=self.server.mode
        status=200
        if req.path=="/api/v1/workspaces":
            result={"workspaces":[] if mode=="absent" else
                    [{"name":"sample","hash":"fixture","doc_count":25,"root_path":"/fixture"}]}
        elif req.path=="/api/v1/search":
            session="session_context" in body["tags"]
            prefix="past" if session else "guide"
            result={"results":[dict(title=f"{prefix} {i}",source_path=f"{prefix}/{i}",snippet="Session sync: ignored\n  example  text")
                               for i in range(4)] if mode!="empty" else []}
            if mode=="malformed":
                status=503
                result=None
        elif req.path=="/api/v1/symbols":
            result={"symbols":[dict(source_path="/fixture/src/some code.ts",name="entry",signature="abc",kind="fn")]}
        elif req.path=="/api/v1/graph/impact":
            result={"impacted":["tests/run",{"more":"value"}]}
        else:
            status=404
            result=None
        data=json.dumps(result).encode() if result else b"not JSON"
        self.send_response(status)
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    do_POST=do_GET


@contextlib.contextmanager
def service():
    with HTTPServer(("127.0.0.1",0),Requests) as server:
        server.mode="hits"
        server.calls=[]
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try: yield server
        finally:
            server.shutdown()
            thread.join()


def fake_tools(home):
    # Same executable is called by Python in v9 and directly by the candidate.
    judge=home/"judge"
    judge.write_text('''#!/bin/sh
""":"
if [ "$1" = status ]; then echo '{"running":[],"blocked":[]}'; exit 0; fi
printf '%s\\n' "$@" >> args
if [ -e refuse ]; then echo 'synthetic refusal' >&2; exit 4; fi
exec /bin/cat answer
":"""
import sys, pathlib
if sys.argv[1]=="status": print('{"running":[],"blocked":[]}')
else:
    with open("args","a") as stream: print(*sys.argv[1:],sep="\\n",file=stream)
    if pathlib.Path("refuse").exists(): sys.exit("synthetic refusal")
    print(open("answer").read())
''')
    judge.chmod(0o700)
    (home/"answer").write_text(json.dumps({"answers":{"h"+str(i):{"score":i%3} for i in range(6)},"_latency_s":0.2}))
    (home/"usage").write_text(json.dumps(fixture.usage(.75)))
    for name,body in [("workers","echo '{\"workers\":[]}'"),("usage-tool","exec /bin/cat usage")]:
        p=home/name
        p.write_text("#!/bin/sh\n"+body+"\n")
        p.chmod(0o700)
    return dict(CONDUCTOR=str(judge),ORCA=str(home/"workers"),OMP=str(home/"usage-tool"))


def run(work,candidate,extra_env=None):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="project route ") as d,service() as server:
        base=Path(d)
        runner=Standalone(work,base)
        home=base/"home"
        home.mkdir()
        toolkit=base/"tool kit"
        project=base/"project"
        project.mkdir()
        fx=ROOT/"tests/fixtures"
        shutil.copytree(fx/"policy",base/"policy")
        shutil.copyfile(fx/"omp.yml",base/"omp.yml")
        for name in ("task-spec.yaml","worker-report.json","ledger-record.json"):
            shutil.copy2(fx/name,home/name)
        (home/"spec").write_text("# sample keywords\nWorker fixture, task fixture")
        extra=base/"policy/profiles/recall.json"
        extra.write_text(json.dumps(dict(company="sample",repos=[dict(name="unit",nano_brain_workspace="sample")])))
        opts=dict(POLICY_DIR=str(base/"policy"),OMP_CONFIG=str(base/"omp.yml"))
        env=dict(HOME=str(home),TMPDIR=d,PATH="/usr/bin:/bin",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",
                 GIT_ALLOW_PROTOCOL="file",GIT_OPTIONAL_LOCKS="0",GIT_TERMINAL_PROMPT="0",PYTHONDONTWRITEBYTECODE="1",
                 COLUMNS="160",OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid",LC_ALL="C",PYTHONUTF8="1",
                 NANO_BRAIN_URL="http://127.0.0.1:"+str(server.server_port),**fake_tools(home))
        profile=runner.profile+f'(allow network-outbound (remote ip "localhost:{server.server_port}"))'
        profile+=f'(allow file-write* (subpath {json.dumps(d)}))'
        tools=base/"v9-tools"
        tools.mkdir()
        (tools/"python3").symlink_to(sys.executable)
        (tools/"git").symlink_to("/usr/bin/git")
        def call(args,environment,restrict=False,input=b""):
            cmd=["/usr/bin/sandbox-exec","-p",profile,*args] if restrict else args
            return subprocess.run(cmd,cwd=home,env=environment,umask=0o022,input=input,capture_output=True,timeout=16)
        for command in [["git","clone","--no-local","--single-branch","-q",ROOT,toolkit],
                        ["git","init","-q",project]]:
            call(command,env).check_returncode()
        for args in (["init","-q"],["add","."],["-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture"]):
            call(["git","-C",base/"policy",*args],env).check_returncode()
        mark=project/".conductor-orca"
        installed=mark/"bin"
        state=mark/"state"
        original={}
        for variant in ("v9","blood"):
            native=variant=="blood"
            if native:
                for name in ("bin","native-bin","conductor_orca"):
                    shutil.copytree(candidate/name,toolkit/name,dirs_exist_ok=True)
            def install(command,expected):
                reply=call([toolkit/"bin/conductor-install",command,"--target",project],
                           dict(env,PATH=str(tools),**opts))
                assert reply.returncode==expected,(command,reply)
                return json.loads(reply.stdout)
            # Only the installer process has Python. The installed tools have no
            # Python library or executable access for any of the tests below.
            install("install",0)
            wrappers=[(installed/name).read_text() for name in TOOLS]
            assert all(('conductor_orca/launch"' in s)==native for s in wrappers)
            if native:
                assert all("python" not in s for s in wrappers)
                assert hashlib.sha256((toolkit/"conductor_orca/launch").read_bytes()).digest()==hashlib.sha256((work/"bin/launch").read_bytes()).digest()
            actual={}
            def invoke(label,*args,code=0,direct=False,delta=None,mode="hits"):
                server.calls=[]
                server.mode=mode
                log=(home/"direct-log" if direct else state/"judge.log")
                for file in [home/"args",log,home/"direct-drop",state/"otel.log"]:
                    file.unlink(missing_ok=True)
                runtime=dict(env,PATH=str(runner.bin if native else tools))
                if native and extra_env: runtime.update(extra_env)
                if direct: runtime.update(opts,JEV_LOG=str(log),CONDUCTOR_OTEL_LOG=str(home/"direct-drop"))
                if delta: runtime.update(delta)
                exe=(toolkit/"bin" if direct else installed)/args[0]
                p=call([exe,*args[1:]],runtime,native)
                assert p.returncode==code,(variant,label,p.returncode,p.stdout,p.stderr)
                events=[]
                if log.exists():
                    for line in log.read_text().splitlines():
                        row=json.loads(line)
                        row.pop("ts")
                        if "error" in row: row.pop("latency_s")
                        events.append(row)
                argv=(home/"args").read_text().splitlines() if (home/"args").exists() else []
                # Judge receives JSON documents. Preserve field order in the call list.
                argv=[json.loads(v) if v.startswith("{") else v for v in argv]
                drop=home/"direct-drop" if direct else state/"otel.log"
                drops=[line.split(" ",1)[1] for line in drop.read_text().splitlines()] if drop.exists() else []
                actual[label]=(p.returncode,p.stdout,p.stderr,server.calls,events,argv,
                               log.stat().st_mode if log.exists() else None,drops)
                if native:
                    for i,(x,y) in enumerate(zip(original[label],actual[label],strict=True)):
                        assert x==y,(label,i,str(x)[:950],str(y)[:950])
                return p
            for tool in TOOLS:
                invoke("help "+tool,tool,"--help")
                invoke("invalid "+tool,tool,"--no-such-option",code=2)
            assert not state.exists()
            extra.rename(base/"recall.tmp")
            invoke("policy","policy-check","--json")
            invoke("override","policy-check","--json",code=3,delta={"OMP_CONFIG":str(home/"missing")})
            invoke("pick","pick","personal","implement","--json")
            invoke("review","pick","personal","review","--json",code=2)
            (base/"recall.tmp").rename(extra)
            invoke("report","report-check","worker-report.json","task-spec.yaml")
            invoke("missing","report-check","missing","task-spec.yaml",code=3)
            invoke("identity","alias-guard","absent",str(project),code=3)
            invoke("pack-refused","context-pack","recall","other","--task","spec",code=2)
            assert not state.exists()
            config=mark/"config.json"
            saved=config.read_bytes()
            for n,data in enumerate([b"{}",b"{",b'{"schema_version":1,"policy_dir":"relative"}']):
                config.write_bytes(data)
                invoke(f"config-{n}","policy-check","--help",code=3)
            config.write_bytes(saved)
            state.symlink_to(home)
            invoke("linked-state","ledger-append","--help",code=3)
            invoke("explicit-path","ledger-append","--help",delta={"ORCA_LEDGER":str(home/"safe")})
            state.unlink()
            state.mkdir()
            record=state/"orca-ledger.jsonl"
            for kind in ["symlink","hardlink","fifo"]:
                if kind=="symlink": record.symlink_to(home/"safe")
                if kind=="hardlink": os.link(home/"spec",record)
                if kind=="fifo": os.mkfifo(record)
                invoke(kind,"ledger-append","--help",code=3)
                record.unlink()
            state.rmdir()
            invoke("ledger","ledger-append","ledger-record.json")
            assert record.is_file()
            actual["mode"]=state.stat().st_mode,record.stat().st_mode
            assert (state.stat().st_mode & 0o077)==(record.stat().st_mode & 0o077)==0
            if native: assert original["mode"]==actual["mode"]
            invoke("judge","jev-ask","--questions","{}")
            for direct in [False,True]:
                for mode in ("absent","empty","hits","refuse","malformed","budget"):
                    if mode=="refuse": (home/"refuse").touch()
                    args=["context-pack","recall","unit","--task","spec","--item","42"]
                    if mode in ["hits","refuse","budget"]: args.extend(["--files","src/some code.ts"])
                    if mode=="budget": args.extend(["--max-bytes","340"])
                    invoke(f"pack-{mode}-{direct}",*args,direct=direct,mode=mode)
                    (home/"refuse").unlink(missing_ok=True)
            assert len(actual["pack-hits-False"][4])==2
            assert len(actual["pack-hits-False"][3])>5
            print(variant,len(actual),"checks, HTTP calls in scored pack",len(actual["pack-hits-False"][3]))
            if not native: original=actual
            install("uninstall",0)
            assert record.is_file()
            shutil.rmtree(mark)
        print("All seven installed routes and both context-pack paths matched")


if __name__=="__main__":
    run(*(Path(p).resolve() for p in sys.argv[1:]))
