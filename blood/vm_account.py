"""Positive account smoke. Requires an already isolated disposable macOS guest and a fresh snapshot per side."""
import hashlib,json,os,platform,pwd,re,shutil,stat,subprocess,sys,tempfile
from pathlib import Path

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from dispatch_cases import ROOT,FAKE,put,usage,make_db,DAY,NOW

def run(kit,side):
    if sys.flags.optimize or not sys.flags.isolated or os.getuid()==0 or os.getuid()!=os.geteuid():
        sys.exit("Use python3 -IB as a normal disposable guest user")
    person=pwd.getpwuid(os.getuid())
    if platform.machine()!='arm64' or platform.system()!='Darwin' or person.pw_name!='conductorfixture' or person.pw_dir!='/Users/conductorfixture':
        sys.exit("Requires an explicitly authorized disposable conductorfixture guest. No actions taken.")
    if os.environ.get('CONDUCTOR_DISPOSABLE_VM')!='blank-guest-offline' or side not in ('v9','public','native'):
        sys.exit("Missing disposable guest attestation or variant")
    os.umask(0o077)
    account=Path(person.pw_dir)
    assert account.resolve()==account and account.stat().st_uid==os.getuid()
    state=account/'.conductor'
    if os.path.lexists(state):sys.exit('Reset the disposable VM to its clean snapshot. Reuse refused.')
    manifest=json.loads((HERE/'faults/manifest.json').read_text())
    assert subprocess.check_output(['/usr/bin/git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()==manifest['reference']
    subprocess.run(['/usr/bin/git','diff','--exit-code','HEAD','--','bin','conductor_orca','config','schemas'],cwd=ROOT,check=True)
    with tempfile.TemporaryDirectory(prefix='cbvm-',dir='/private/tmp') as name:
        tmp=Path(name)
        tool=tmp/'toolkit'
        for folder in ['bin','config','schemas','conductor_orca']+([] if side=='v9' else ['native-bin']):
            shutil.copytree((ROOT if side=='v9' else kit)/folder,tool/folder,ignore=shutil.ignore_patterns('__pycache__'))
        if side!='v9':
            for key,info in manifest['commands'].items():
                for sub,field in [('bin','public_launcher'),('native-bin','sha256')]:
                    assert hashlib.file_digest((tool/sub/key).open('rb'),'sha256').hexdigest()==info[field]
        h=tmp/'redirected'
        h.mkdir()
        (h/'.conductor').mkdir()
        sentinel=h/'.conductor/route-decisions.jsonl'
        put(sentinel,'invalid sentinel')
        project=tmp/'project'
        project.mkdir()
        fake=tmp/'tools'
        fake.mkdir()
        (fake/'git').symlink_to('/usr/bin/git')
        if side=='v9':(fake/'python3').symlink_to(sys.executable)
        else:put(fake/'python3','#!/bin/sh\n[ "$1" = "$CONDUCTOR" ] && [ "$2" = judge ] || exit 81\nexec "$@"\n',0o500)
        env=dict(HOME=str(h),TMPDIR=str(h),PATH=str(fake),POLICY_DIR=str(h/'policy'),OMP_CONFIG=str(h/'omp.yml'),OMP_PROFILE='',
            CONDUCTOR=str(h/'judge'),ORCA=str(h/'orca'),OMP=str(h/'omp'),PROJECT=str(project),QUOTA_NOW=str(NOW),
            PI_CODING_AGENT_DIR=str(h/'agent'),QUOTA_STATE=str(h/'quota.json'),ORCA_LEDGER=str(h/'ledger'),
            ROUTING_RULES=str(tool/'config/routing-rules.json'),JEV_LOG=str(h/'judge.log'),GIT_ALLOW_PROTOCOL='none',GIT_CONFIG_NOSYSTEM='1',
            GIT_CONFIG_GLOBAL='/dev/null',CONDUCTOR_OTEL_LOG=str(h/'otel'),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='invalid',PYTHONDONTWRITEBYTECODE='1',COLUMNS='80')
        shutil.copytree(ROOT/'tests/fixtures/policy',h/'policy')
        shutil.copy2(ROOT/'tests/fixtures/omp.yml',h/'omp.yml')
        for rel in ['profiles/personal.json','providers.json']:
            p=h/'policy'/rel
            obj=json.loads(p.read_text())
            if rel.startswith('profiles'):obj['repos']=[dict(orca_repo='id:fixture',name='fixture',tests={})]
            else:obj['jev']=dict(decides=['model_route'])
            put(p,obj)
        for args in [['init','-q'],['add','.'],['-c','user.email=synthetic@example.invalid','-c','user.name=Fixture','commit','-qm','fixture']]:
            subprocess.run(['/usr/bin/git','-C',h/'policy',*args],env=dict(env,PATH='/usr/bin:/bin'),check=True)
        answer=json.dumps(dict(answers=dict(model_route=dict(choice='gpt-6.2-sol',confidence=.97),high_risk=dict(noul=0))))
        put(h/'judge','#!/bin/sh\n""":"\nprintf "%s\\n" \''+answer+'\'\nexit 0\n":"""\nprint('+repr(answer)+')\n',0o500)
        put(h/'orca',FAKE,0o500)
        put(h/'omp','#!/bin/sh\n/bin/cat "$HOME/usage"\n',0o500)
        data=usage(codex=(("hoainho.work@example.test",.9,2*DAY),("hoangtam.le@example.test",.9,2*DAY)),devin=(("one@example.test",.7,5*DAY),("two@example.test",.7,5*DAY)))
        put(h/'usage',data)
        make_db(h/'agent',raw=data)
        put(h/'task',dict(id='T',role='implement',tier='M',tags=['backend'],scope=['src/unit.txt']))
        put(h/'spec','Original assignment.\n')
        policy=f'''(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))
        (allow file-read* (literal "{account}") (subpath "{state}"))
        (deny file-write*)(allow file-write* (subpath "{h}") (subpath "{state}") (literal "/dev/null"))
        (deny process-exec (subpath "/Applications/Orca.app") (literal "/bin/ps") (literal "/usr/sbin/lsof"))'''
        if side!='v9':
            policy+=f'''(deny file-read* (regex #"[Pp]ython") (regex #"[.]py[co]?$"))
              (deny process-exec (regex #"[Pp]ython"))
              (allow file-read* process-exec (literal "{fake}/python3"))'''
        # No account state is ever removed by this helper. Revert the VM snapshot.
        state.mkdir(mode=0o700)
        def clean(s):
            s=re.sub(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}','<uuid>',s)
            return s.replace(str(tmp),'<tmp>')
        def invoke(name,*args):
            cmd=tool/('native-bin' if side=='native' else 'bin')/name
            proc=subprocess.run(['/usr/bin/sandbox-exec','-p',policy,cmd,*args],cwd=project,env=env,capture_output=True,timeout=20)
            return dict(code=proc.returncode,out=clean(proc.stdout.decode()),err=clean(proc.stderr.decode()))
        launch=invoke('dispatch','--profile','personal','--item','12','--task-json',h/'task','--spec-file',h/'spec','--repo','id:fixture','--worktree','id:fixture::'+str(project))
        assert launch['code']==0,launch
        assert sentinel.read_text()=='invalid sentinel' and (state/'route-decisions.jsonl').is_file()
        assert len((h/'ledger').read_text().splitlines())==1
        assert len(list(state.glob('claude-dispatch/*/scratch')))==1
        paths={clean(str(p.relative_to(state))):oct(stat.S_IMODE(p.stat().st_mode)) for p in state.rglob('*')}
        assert all(v=='0o700' for k,v in paths.items() if k.endswith('/scratch'))
        (state/'route-decisions.jsonl').write_text('{broken\n')
        refused=invoke('model-route','--profile','personal','--item','12','--task',h/'task')
        assert refused['code']!=0,refused
        print(json.dumps(dict(launch=launch,refused=refused,paths=paths,calls=clean((h/'calls').read_text()),unchanged_sentinel=True),sort_keys=True,indent=2))
if __name__=='__main__':run(Path(sys.argv[1]).resolve(),sys.argv[2])
