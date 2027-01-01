"""Time the real generated wrappers. Fixture creation, installation and resets are outside timings."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from compare import distribution,ROOT
from routes_cases import fake_tools,service
from standalone_cases import Standalone

def main(work,candidate,count=31,memory=None):
    os.umask(0o077)
    result={}
    with tempfile.TemporaryDirectory(prefix="wrapper trials ",dir="/private/tmp") as d,service() as server:
        base=Path(d)
        home=base/"home"
        home.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            runner=Standalone(work,base)
        fx=ROOT/"tests/fixtures"
        for name in ("task-spec.yaml","worker-report.json","ledger-record.json"):
            shutil.copyfile(fx/name,home/name)
        shutil.copytree(fx/"policy",base/"policy")
        shutil.copyfile(fx/"omp.yml",base/"omp.yml")
        (home/"spec").write_text("Worker fixture, task fixture")
        env=dict(HOME=str(home),PATH="/usr/bin:/bin",TMPDIR=d,LC_ALL="C",PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1",
                 GIT_ALLOW_PROTOCOL="file",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_OPTIONAL_LOCKS="0",
                 NANO_BRAIN_URL="http://127.0.0.1:"+str(server.server_port),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid",**fake_tools(home))
        def run(*argv):
            return subprocess.run(argv,cwd=home,env=env,check=True,capture_output=True,timeout=12)
        for args in (["init","-q"],["add","."],["-c","user.name=fixture","-c","user.email=x@example.invalid","commit","-qm","fixture"]):
            run("git","-C",base/"policy",*args)
        # Both installers see the same policy and HOME. Only the oracle PATH includes an interpreter.
        tools=base/"tools"
        tools.mkdir()
        (tools/"python3").symlink_to(sys.executable)
        (tools/"git").symlink_to("/usr/bin/git")
        paths=[]
        for version in ("v9","blood"):
            checkout=base/(version+" toolkit")
            project=base/version
            run("git","clone","--no-local","--single-branch","-q",ROOT,checkout)
            run("git","init","-q",project)
            if version=="blood":
                for folder in ["bin","native-bin","conductor_orca"]:
                    shutil.copytree(candidate/folder,checkout/folder,dirs_exist_ok=True)
            p=subprocess.run([checkout/"bin/conductor-install","install","--target",project],cwd=home,
                env=dict(env,PATH=str(tools),POLICY_DIR=str(base/"policy"),OMP_CONFIG=str(base/"omp.yml")),capture_output=True)
            assert p.returncode==0,p
            paths.append(project/".conductor-orca")
        read=['report-check --help','report-check worker-report.json task-spec.yaml','policy-check --json',
              'pick personal implement --json','ledger-append ledger-record.json','jev-ask --questions {}',
              'context-pack recall unit --task spec --item 42']
        profile=f'(version 1)(allow default)(deny network*)(allow network-outbound (remote ip "localhost:{server.server_port}"))'
        restricted=runner.profile+f'(allow network-outbound (remote ip "localhost:{server.server_port}"))(allow file-write* (subpath {json.dumps(d)}))'
        for cmd in read:
            if cmd.startswith("context-pack"):
                (base/"policy/profiles/recall.json").write_text(json.dumps(dict(company="sample",repos=[dict(name="unit",nano_brain_workspace="sample")])))
            name,*args=cmd.split()
            samples=[[],[],[]] if memory else [[],[]]
            for i in range(count+3):
                observations=[]
                for index in ([(i+k)%3 for k in range(3)] if memory else [i%2,1-i%2]):
                    j=min(index,1)
                    mark=paths[j]
                    state=mark/"state"
                    if state.exists(): shutil.rmtree(state)
                    (home/"args").unlink(missing_ok=True)
                    server.calls=[]
                    argv=["/usr/bin/sandbox-exec","-p",[profile,restricted][j],mark/"bin"/name,*args]
                    trial=dict(env,PATH=str([tools,runner.bin][j]))
                    if index==2: trial.update(memory)
                    start=time.perf_counter_ns()
                    p=subprocess.run(argv,cwd=home,capture_output=True,env=trial,timeout=15,stdin=subprocess.DEVNULL)
                    elapsed=(time.perf_counter_ns()-start)/1e6
                    assert p.returncode==0,(cmd,p)
                    effects={}
                    for file in state.glob("*"):
                        rows=[]
                        for line in file.read_text().splitlines():
                            if file.name=="otel.log":
                                rows.append(line.split(" ",1)[1])
                                continue
                            row=json.loads(line)
                            row.pop("ts",None)
                            rows.append(row)
                        effects[file.name]=[file.stat().st_mode,rows]
                    observations.append((p.stdout,p.stderr,server.calls,effects))
                    if i>=3: samples[index].append(round(elapsed,4))
                assert observations[0]==observations[1],(cmd,observations)
                if memory: assert observations[1]==observations[2],(cmd,observations)
            a,b=map(distribution,samples[:2])
            result[cmd]=dict(v9=a,candidate=b)
            if memory:result[cmd]["memory"]=distribution(samples[2])
            print(cmd,a["p50"],b["p50"],a["p95"],b["p95"],file=sys.stderr)
    return dict(pairs=count,warmups=3,launch="installed with sandbox-exec",cases=result)


if __name__=="__main__":
    print(json.dumps(main(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve()),indent=2))
