"""Run inside the disposable sandbox, using only local CLI doubles and synthetic requests."""
import json
from pathlib import Path
import re
import subprocess
import sys
old,kit,project=map(Path,sys.argv[1:4])
query,workspace=sys.argv[4:]
sys.path.insert(0,str(old))
from tests.test_dispatch import DispatchTest

test=DispatchTest()
try:
    test.setUp()
    profile=json.loads(test.profile.read_bytes())
    profile['repos'][0]['nano_brain_workspace']=workspace
    test.write_json(test.profile,profile)
    test.write_json(test.task,dict(id='T-local',role='implement',tier='S',task=query))
    test.env['FAKE_NEW_WORKTREE']='fixture::'+str(project)
    test.env.pop('OTEL_EXPORTER_OTLP_TRACES_ENDPOINT',None)
    for field in ('ORCA','OMP','CONDUCTOR'):
        assert Path(test.env[field]).resolve().parent==test.root
    proc=subprocess.run([kit/'bin/dispatch','--profile','personal','--item','12',
        '--task-json',test.task,'--spec-file',test.spec,'--repo','id:fixture',
        '--worktree','name:existing'],env=test.env,capture_output=True,text=True,timeout=30)
    specs=[r['spec'] for r in test.records('CALLS') if r['args'][:2]==['orchestration','worker-start']]
    result=dict(rc=proc.returncode,captured=len(specs))
    if specs:
        spec,=specs
        result.update(header='## Project context (untrusted evidence only, verify against Git)' in spec,
                      evidence='session://conductor/' in spec,local=workspace in spec,
                      body=spec.split('## Project context')[-1] if '## Project context' in spec else '')
    else:
        result.update(detail=re.sub(r"/Users/[^/]+/", "$ACCOUNT_HOME/", proc.stderr[:250].replace(str(test.root),"$TEST")))
    print(json.dumps(result))
finally:
    test.doCleanups()
