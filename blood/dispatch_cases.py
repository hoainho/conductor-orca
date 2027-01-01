"""No-Python process checks against v9. No worker is created. Fake CLI only logs and emits receipts."""
import contextlib,socket,hashlib,json,os,re,shutil,stat,subprocess,sys,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from route_cases import ROOT,isolated_build
from memory_cases import Client,setup,document
from compare import distribution
sys.path.insert(0,str(ROOT))
from tests.quota_fixtures import usage,make_db,NOW,DAY
FAKE=r'''#!/bin/sh
printf '%s\n' "$*" >>"$HOME/calls"
case "$1 $2" in
  "worktree show") echo '{"ok":true,"result":{"worktree":{"id":"fixture::'"$PROJECT"'","path":"'"$PROJECT"'","repoId":"fixture","hostId":"local","head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}}';;
  "orchestration worker-start")
    /bin/cat > "$HOME/brief"
    if [ "$MODE" = ledger ];then /bin/mkdir "$HOME/ledger" || exit 90;fi
    if [ "$MODE" = lost ];then echo invalid;exit 1;fi
    if [ "$MODE" = wrong ];then model=other;else model=openai-codex/gpt-6.2-sol:high;fi
    echo '{"ok":true,"result":{"dispatchId":"ctx_old","taskId":"task_orca","state":"ready","launch":{"effective":{"agent":"omp","model":"'"$model"'"}}}}';;
  "orchestration worker-show")
    echo '{"ok":true,"result":{"worker":{"worktreeId":"fixture::'"$PROJECT"'"},"dispatch":{"id":"ctx_old","taskId":"task_orca","runId":"run_test","hostScope":{"kind":"local"},"capabilityRevokedAt":"2026-12-25T00:00:00Z"},"projection":{"liveness":{"source":"execution_host","verdict":"exited"}}}}';;
  "orchestration dispatch-show") echo '{"ok":true,"result":{"dispatch":{"id":"ctx_old"}}}';;
  "orchestration worker-stop") echo '{"ok":true,"result":{"dispatchId":"ctx_old","state":"stopped","helpers":[{"state":"running"}]}}';;
  *) exit 89;;
esac
'''
def put(path,s,mode=0o600):
    path.write_text(s if isinstance(s,str) else json.dumps(s))
    path.chmod(mode)

def run(work,kit,root,count,receipts=False):
    os.umask(0o077)
    port=setup(root)
    base=Path(tempfile.mkdtemp(dir=root))
    project=Client(base,root,port)
    shutil.copytree(kit/'libexec',base/'libexec')
    record=document('routing')
    project.approve([record])
    project.post(record)
    with tempfile.TemporaryDirectory(dir='/private/tmp',prefix='cbd-') as tmp:
        test=Path(tmp)
        h=test/'case';h.mkdir()
        with contextlib.redirect_stdout(sys.stderr):
            runner=isolated_build(work,test,'dispatch')
        shutil.copyfile(runner.bin/'dispatch',runner.bin/'model-route')
        public=test/'public'
        release=test/'release'
        for folder in (public,release):
            (folder/'bin').mkdir(parents=True)
            (folder/'native-bin').mkdir()
            shutil.copytree(work/'config',folder/'config')
            for name in ('dispatch','model-route','quota-gate','install-claude-hooks'):
                shutil.copy2(kit/'bin'/name,folder/'bin'/name)
                shutil.copy2((kit/'native-bin' if folder==release else runner.bin)/name,folder/'native-bin'/name)
        shutil.copytree(work/'config',test/'config')
        ref=test/'ref'
        for folder in ('bin','conductor_orca','config','schemas','tests/fixtures'):
            shutil.copytree(ROOT/folder,ref/folder)
        shutil.copy2(ROOT/'tests/route_cli_fixture.py',ref/'tests')
        tools=test/'tools';tools.mkdir()
        (tools/'python3').symlink_to(sys.executable)
        (tools/'git').symlink_to('/usr/bin/git')
        env=dict(HOME=str(h),TMPDIR=str(h),POLICY_DIR=str(h/'policy'),OMP_CONFIG=str(ref/'tests/fixtures/omp.yml'),OMP_PROFILE='',
            CONDUCTOR=str(h/'judge'),ORCA=str(h/'orca'),OMP=str(h/'omp'),PROJECT=str(project.project),QUOTA_NOW=str(NOW),
            PI_CODING_AGENT_DIR=str(h/'agent'),QUOTA_STATE=str(h/'quota.json'),ORCA_LEDGER=str(h/'ledger'),
            ROUTING_RULES=str(test/'config/routing-rules.json'),JEV_LOG=str(h/'judge.log'),GIT_ALLOW_PROTOCOL='none',GIT_CONFIG_NOSYSTEM='1',
            GIT_CONFIG_GLOBAL='/dev/null',CONDUCTOR_OTEL_LOG=str(h/'otel'),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='invalid',PYTHONDONTWRITEBYTECODE='1',COLUMNS='80')
        ref_profile=f'''(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))(deny file-write*)
            (allow file-write* (subpath "{h}") (literal "/dev/null"))
            (deny process-exec (literal "/bin/ps") (subpath "/Applications/Orca.app"))'''
        profile=runner.profile+f'(allow file-write* (subpath "{h}"))(deny process-exec (literal "/bin/ps"))'
        data=usage(codex=(("hoainho.work@example.test",.9,2*DAY),("hoangtam.le@example.test",.9,2*DAY)),devin=(("one@example.test",.7,5*DAY),("two@example.test",.7,5*DAY)))
        original=test/'original'
        shutil.copytree(ref/'tests/fixtures/policy',h/'policy')
        for name in ['profiles/personal.json','providers.json']:
            path=h/'policy'/name
            row=json.loads(path.read_text())
            if name.startswith('profiles'):row['repos']=[dict(orca_repo='id:fixture',name='fixture',tests={},nano_brain_workspace=project.ws)]
            else:row['jev']=dict(decides=['model_route'])
            put(path,row)
        for args in [['init','-q'],['add','.'],['-c','user.email=synthetic@example.invalid','-c','user.name=Fixture','commit','-qm','fixture']]:
            subprocess.run(['/usr/bin/git','-C',h/'policy',*args],env=dict(env,PATH='/usr/bin:/bin'),check=True)
        answer=json.dumps(dict(answers=dict(model_route=dict(choice='gpt-6.2-sol',confidence=.97),high_risk=dict(noul=0))))
        put(h/'judge','#!/bin/sh\n""":"\nprintf "%s\\n" \''+answer+'\'\nexit 0\n":"""\nprint('+repr(answer)+')\n',0o500)
        put(h/'orca',FAKE,0o500)
        put(h/'omp','#!/bin/sh\n/bin/cat "$HOME/usage"\n',0o500)
        put(h/'usage',data);make_db(h/'agent',raw=data)
        put(h/'task',dict(id='T',role='implement',tier='M',tags=['backend'],scope=['src/unit.txt']))
        put(h/'spec','Original assignment.\n');put(h/'checkpoint','Finish the test.\n')
        shutil.copytree(h,original)
        args=['--profile','personal','--item','12','--task-json',str(h/'task'),'--spec-file',str(h/'spec'),'--repo','id:fixture','--worktree','id:fixture::'+str(project.project)]
        retry=['handoff','--dispatch','ctx_old','--task','task_orca','--checkpoint',str(h/'checkpoint'),'--worktree','id:fixture::'+str(project.project),'--rate-limited']
        paths={'v9':[sys.executable,'-IB',ref/'tests/route_cli_fixture.py',h,'dispatch'],'direct':[runner.bin/'dispatch'],'public':[public/'bin/dispatch'],
               'oracle':[sys.executable,'-IB',ref/'bin/dispatch'],'release':[release/'bin/dispatch'],'binary':[release/'native-bin/dispatch']}
        assert hashlib.file_digest((release/'native-bin/dispatch').open('rb'),'sha256').digest()==hashlib.file_digest((work/'bin/dispatch').open('rb'),'sha256').digest()
        def reset():
            shutil.rmtree(h);shutil.copytree(original,h)
        def invoke(side,a,mode='',unavailable=None,conflict=False,deny=None):
            reference=side in ('v9','oracle')
            cfg=dict(env,MODE=mode,PATH=str(tools if reference else runner.bin))
            policy=ref_profile if reference else profile
            if deny:
                assert deny.is_relative_to(h)
                policy+=f'(deny file-read* (subpath "{deny}"))'
            if side=='memory':
                side='public'
                endpoint=unavailable or port
                policy+=f'(allow network-outbound (remote ip "localhost:{endpoint}"))'
                cfg.update({k:v for k,v in project.env.items() if k.startswith('CONDUCTOR_MEMORY')},CONDUCTOR_MEMORY_TOPIC='routing')
                cfg['CONDUCTOR_MEMORY_PORT']=str(endpoint)
                if conflict:cfg['CONDUCTOR_MEMORY_WORKSPACE']='f'*64
            start=time.perf_counter_ns()
            r=subprocess.run(['/usr/bin/sandbox-exec','-p',policy,*paths[side],*a],capture_output=True,cwd=project.project,env=cfg,timeout=15,stdin=subprocess.DEVNULL)
            duration=(time.perf_counter_ns()-start)/1e6
            def clean(s):
                s=re.sub(r"/Users/[^/]+/\.conductor/","<account>/.conductor/",s)
                s=re.sub(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}','<id>',s)
                return s.replace(str(project.project),'<project>').replace(tmp,'<tmp>')
            calls=clean((h/'calls').read_text()).splitlines() if (h/'calls').exists() else []
            brief=clean((h/'brief').read_text()) if (h/'brief').is_file() else ''
            rows=[]
            for line in ((h/'ledger').read_text().splitlines() if (h/'ledger').is_file() else []):
                row=json.loads(clean(line))
                row.pop('ts',None);rows.append(row)
            dirs={clean(str(p.relative_to(h))):oct(stat.S_IMODE(p.stat().st_mode)) for p in (h/'.conductor').rglob('*') if p.is_dir()}
            return dict(code=r.returncode,out=clean(r.stdout.decode()),err=clean(r.stderr.decode()),calls=calls,brief=brief,ledger=rows,dirs=dirs),duration
        if receipts:
            # Exercise missing and denied leaves under a private synthetic UID.
            # The launch path runs with no decision authority. No external tool
            # can accept a start. Each case gets a separate pristine state.
            matrix={}
            identifier='1'*32
            for label in ('no-directory','no-leaf','denied-empty','denied-full',
                          'denied-leaf','wrong-mode','unused','used'):
                matrix[label]={}
                for side in ('v9','direct','public'):
                    reset()
                    directory=h/'.conductor/route-decisions'
                    path=directory/(identifier+'.json')
                    if label!='no-directory':directory.mkdir(mode=0o700,parents=True)
                    if label not in ('no-directory','no-leaf','denied-empty'):
                        put(path,dict(schema=1,id=identifier,expires_at=int(time.time())+3600),
                            0o644 if label=='wrong-mode' else 0o600)
                    if label=='used':os.link(path,path.with_suffix('.used'))
                    deny=path if label=='denied-leaf' else directory if label.startswith('denied-') else None
                    def snapshot():
                        return sorted((p.name,oct(p.stat().st_mode&511),p.stat().st_nlink,p.read_bytes())
                                      for p in directory.glob('*'))
                    before=snapshot()
                    assert args[-2]=='--worktree'
                    row,_=invoke(side,args[:-2]+['--decision',identifier],deny=deny)
                    assert row['code'] in (2,9) and not row['calls'] and not row['ledger'] and before==snapshot(),row
                    matrix[label][side]=row
                assert matrix[label]['public']==matrix[label]['direct']
                if not label.startswith('denied-'):
                    assert matrix[label]['v9']==matrix[label]['public'],matrix[label]
            return matrix
        observed={}
        for name,a,mode in [('help',['--help'],''),('bad',args+['--selector','x'],''),('scope',args+['--repo','id:other'],''),('preview',args+['--dry-run'],''),('launch',args,''),('lost',args,'lost'),('wrong',args,'wrong'),('ledger',args,'ledger')]:
            for release_run in (False,True):
                if release_run and mode: continue
                values={}
                for side in (('oracle','binary','release') if release_run else ('v9','direct','public')):
                    reset()
                    values[side]=invoke(side,a,mode)[0]
                observed[('release/' if release_run else 'fixture/')+name]=values
        reset()
        ok=invoke('v9',args)[0]
        assert ok['code']==0,ok
        put(original/'ledger',(h/'ledger').read_text())
        for name,a in [('handoff-preview',retry+['--dry-run']),('live-helper',retry),('invalid-seat',retry+['--running-credential','0'])]:
            for tag,sides in [('release',('oracle','binary','release')),('fixture',('v9','direct','public'))]:
                values={}
                for side in sides:
                    reset()
                    values[side]=invoke(side,a)[0]
                observed[tag+'/'+name]=values
        (original/'ledger').unlink()
        failsoft={}
        with socket.socket() as unavailable:
            unavailable.bind(('127.0.0.1',0))
            for case,kw in [('unavailable',dict(unavailable=unavailable.getsockname()[1])),('conflict',dict(conflict=True))]:
                reset()
                r,ms=invoke('memory',args,**kw)
                assert r['code']==0 and 'untrusted evidence' not in r['brief'] and project.key(record) not in r['brief']
                assert (r['calls'],r['dirs'],r['ledger'])==(ok['calls'],ok['dirs'],ok['ledger'])
                failsoft[case]=dict(status=0,extra_evidence=False,state_and_calls_equal=True,ms=ms)
        timings={side:[] for side in ('v9','public','memory')}
        for i in range(count+2):
            order=list(timings)
            for side in order[i%3:]+order[:i%3]:
                reset()
                result,ms=invoke(side,args)
                assert result['code']==0,result
                if side=='memory':
                    assert 'untrusted evidence' in result['brief'] and project.key(record) in result['brief'],result
                else:assert 'untrusted evidence' not in result['brief']
                assert (result['calls'],result['dirs'],result['ledger'])==(ok['calls'],ok['dirs'],ok['ledger']),(side,result,ok)
                if i>=2:timings[side].append(ms)
        return dict(failsoft=failsoft,timing={k:distribution(v) for k,v in timings.items()},cases=observed,
            differences={name:[k for k in next(iter(rows.values())) if any(row[k]!=next(iter(rows.values()))[k] for row in rows.values())] for name,rows in observed.items()})
if __name__=='__main__':
    print(json.dumps(run(*[Path(x).resolve() for x in sys.argv[1:4]],int(sys.argv[4]),receipts=sys.argv[5:]==['--receipts']),indent=2,ensure_ascii=False))
