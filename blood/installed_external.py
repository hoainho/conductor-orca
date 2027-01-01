"""Real configured Python scripts behind installed wrappers. No network or live providers."""
from pathlib import Path
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from standalone_cases import Standalone
from installer_service_cases import fixture
from routes_cases import fake_tools


def exercise(work,candidate):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/private/tmp',prefix='installed judge ') as d:
        base=Path(d)
        with contextlib.redirect_stdout(io.StringIO()):
            runner=Standalone(work,base)
        kit,env=fixture(base,runner)
        home=base/'home'
        project=base/'project'
        install=project/'.conductor-orca'
        state=install/'state'
        judge=home/'trusted script'
        calls=home/'calls'
        env.update(fake_tools(home))
        env.update(CONDUCTOR=str(judge),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='invalid')
        profile=f'''(version 1)(allow default)(deny network*)(deny file-write*)
                (allow file-write* (subpath {json.dumps(str(project))}) (subpath {json.dumps(str(home))})
                       (subpath {json.dumps(env['TMPDIR'])}) (literal "/dev/null"))
                (deny file-read* (subpath "/Users"))(deny process-exec (subpath "/Applications/Orca.app"))'''
        def call(cmd,deny=False):
            restricted=runner.profile+f'(allow file-write* (subpath {json.dumps(str(project))}) (subpath {json.dumps(env["TMPDIR"])}))'
            return subprocess.run(['/usr/bin/sandbox-exec','-p',restricted if deny else profile,*cmd],
                 cwd=home,env=dict(env,PATH=str(runner.bin)) if deny else env,capture_output=True,timeout=15)
        rows={}
        for side in ('v9','blood'):
            if side=='blood':
                for sub in ('bin','native-bin','conductor_orca'):
                    shutil.copytree(candidate/sub,kit/sub,dirs_exist_ok=True)
            subprocess.run(['git','init','-q',project],env=env,check=True)
            r=call([kit/'bin/conductor-install','install','--target',project],side=='blood')
            assert not r.returncode,(side,r.stdout,r.stderr)
            rows[side]={}
            for name,args in [('pick',['personal','implement','--json']),('jev-ask',['--questions','{}'])]:
                for case in ('success','invalid','refused','missing','recovered'):
                    calls.unlink(missing_ok=True)
                    if state.exists():
                        for p in state.iterdir(): p.unlink()
                    judge.write_text('''import json,sys,os
with open("calls","a") as stream:print(json.dumps([sys.executable,sys.argv,oct(os.stat(__file__).st_mode & 511)]),file=stream)
if os.environ["CASE"]=="invalid":print("invalid");sys.exit()
if os.environ["CASE"]=="refused":sys.exit("synthetic refusal")
print(json.dumps({"running":[],"blocked":[]} if sys.argv[1]=="status" else {"answers":{"ok":1},"_latency_s":0.1}))
''')
                    judge.chmod(0o600)
                    if case=='missing':judge.unlink()
                    env["CASE"]=case
                    run=call([install/'bin'/name,*args])
                    event=[json.loads(s) for s in calls.read_text().splitlines()] if calls.exists() else []
                    if case=='missing': assert not event
                    else:
                        assert event and event[0][1][1]==('status' if name=='pick' else 'judge') and event[0][-1]=='0o600',(run.stdout,run.stderr)
                        assert judge.stat().st_mode & 511 == 0o600
                    if case in ('success','recovered'): assert run.returncode==0,(run.stdout,run.stderr)
                    files={}
                    for f in state.iterdir() if state.exists() else []:
                        payload=f.read_text()
                        if f.name=='judge.log':
                            payload=json.loads(payload)
                            payload.pop('ts')
                            if "error" in payload: payload.pop('latency_s')
                        if f.name=='otel.log':payload=payload.split(" ",1)[-1]
                        files[f.name]=[oct(f.stat().st_mode & 511),payload]
                    rows[side][name+'-'+case]=dict(exit=run.returncode,out=run.stdout.decode(),err=run.stderr.decode(),
                         calls=event,files=files)
            shutil.rmtree(project)
        for label,row in rows['v9'].items():
            assert row==rows['blood'][label],(label,row,rows['blood'][label])
        print(json.dumps(rows,indent=2).replace(d,'<fixture>'))

if __name__=='__main__':
    exercise(Path(sys.argv[1]),Path(sys.argv[2]))
