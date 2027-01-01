"""Darwin synthetic release rehearsal. No system services or real dispatch."""
from pathlib import Path
import ctypes, fcntl, hashlib, json, math, os, platform, shutil, statistics, subprocess, sys, tempfile, time

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
sys.path.insert(0,str(HERE.parent))
def setup(instance):
    assert instance.parent==Path("/private/tmp") and instance.name.startswith("cbnb.")
    assert (instance/"db/postmaster.pid").exists() and (instance/"provider.pid").exists()
    port=int((instance/"port").read_text())
    log=(instance/"brain.log").read_text()
    assert "serve_only mode" not in log and "embed-queue" in log and f'"addr":"127.0.0.1:{port}"' in log
    return port
from standalone_build import BASE, COMMANDS
MAIN='844e5a0427026e605097df9c1ef7f3b1f6049fee'
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def snapshot(p):
    return {str(f.relative_to(p)):(f.lstat().st_mode,os.readlink(f) if f.is_symlink() else digest(f) if f.is_file() else None)
            for f in p.rglob('*') if '.git' not in f.parts}
def row(item=7):
    return dict(schema_version=1,ts='2026-12-28T12:00:00Z',company='fixture',item=item,dispatch='ctx_old' if item==7 else None,
                role='review',model_requested='mock',model_actual='mock',provider='mock',attempt=1,outcome='pending' if item==7 else 'accepted',
                **(dict(dispatch_event='dispatch',task='task_old',event_type='run',run_id='a'*8+'-0000-0000-0000-'+'1'*12) if item==7 else {}))

class Trial:
    def __init__(self,instance,binary,*,package=None,historical=True):
        os.umask(0o077)
        self.port=setup(instance)
        self.tmp=d=Path(tempfile.mkdtemp(dir='/private/tmp',prefix='cb-upgrade-check-'))
        for name in ('home','tmp'): (d/name).mkdir()
        self.env=dict(HOME=str(d/'home'),TMPDIR=str(d/'tmp'),PATH=f'{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin',
                      GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_NOSYSTEM='1',GIT_OPTIONAL_LOCKS='0',GIT_ALLOW_PROTOCOL='file',
                      PYTHONDONTWRITEBYTECODE='1',CONDUCTOR_MEMORY_PORT=str(self.port),LC_ALL='C',PYTHONUTF8='1')
        if historical:
            self.main=self.clone('GitHub main',MAIN)
            self.old=self.clone('operational',BASE)
        self.kit=package if package else self.package('release',binary)
        self.cmd=self.kit/'bin/conductor-install'
        print(self.kit,file=sys.stderr,flush=True)
        guide=(self.kit/'docs/blood-upgrade.md').read_text()
        helptext=self.call(self.cmd,'--help-management',raw=True,readonly=True)
        for flag in ('--upgrade-from','--rollback-to','--status','--recall','serve-embeddings'):
            assert flag in helptext and flag in guide
        assert all('blood-upgrade.md' in (self.kit/p).read_text() for p in ('docs/install.md','AGENTS.md','README.md'))
        assert 'project busy' in guide and 'read-only rollback plan' in guide
        fake=d/'orca'
        fake.write_text("""#!/bin/sh
[ "$*" = "orchestration worker-show --environment local --dispatch ctx_old --json --full" ] || exit 81
echo '{"ok":true,"result":{"dispatch":{"id":"ctx_old","taskId":"task_old","status":"completed","completedAt":"2026-12-29T12:00:00Z"},"worker":{"state":"succeeded"}}}'
""")
        fake.chmod(0o500)
        self.env.update(ORCA=str(fake))
    def git(self,*args):
        subprocess.run(['git',*args],cwd=self.tmp,env=self.env,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    def clone(self,name,revision):
        dest=self.tmp/name
        self.git('clone','--no-local','--no-checkout','-q','--single-branch',ROOT,dest)
        self.git('-C',dest,'checkout','-q','--detach',revision)
        # Git may read every just-checked-out blob to resolve racy timestamps.
        # Advance the fixture's index into the next second before denying
        # Python source reads. No worktree file or release protection changes.
        stamp=(dest/'.git/index').stat().st_mtime
        time.sleep(max(0,math.floor(stamp)+1.01-time.time()))
        self.git('-C',dest,'update-index','--force-write-index','--refresh')
        return dest
    def package(self,name,binary):
        dest=self.clone(name,BASE)
        self.overlay(dest,binary)
        return dest
    def overlay(self,dest,binary):
        # Exact assembly payload from integrate.py, with isolated Git metadata.
        from integrate import LAUNCH,install_guide
        install_guide(dest)
        for folder in ('native-bin','libexec'): (dest/folder).mkdir()
        first=dest/'native-bin/report-check'
        shutil.copy2(binary,first)
        for name in COMMANDS:
            if name!=first.name:os.link(first,first.parent/name)
            (dest/'bin'/name).write_text(LAUNCH)
        for name in ('conductor_orca/launch','libexec/conductor-memory','hooks/claude-code/conductor-guard'):
            os.link(first,dest/name)
        p=dest/'conductor_orca/install.py'
        p.write_text(p.read_text().replace('exec python3 -B "$D/../toolkit/conductor_orca/launch.py"','exec "$D/../toolkit/conductor_orca/launch"'))
    def call(self,*args,code=0,native=True,offline=False,readonly=False,data='',port=True,raw=False,deny='',interrupt=None):
        profile=f'''(version 1)(allow default)(deny file-read* (subpath "/Users"))
         (deny process-exec (subpath "/Applications/Orca.app"))(deny network*)
         (deny file-write*)(allow file-write* (literal "/dev/null"))'''
        if not readonly:profile+=f'(allow file-write* (subpath "{self.tmp}"))'
        if not offline:profile+=f'(allow network-outbound (remote ip "localhost:{self.port}"))'
        # Git inspects metadata for the previous launch.py without reading its content.
        if native:profile+=r'''(deny file-read-data (regex #"[Pp]ython") (regex #"\.py[co]?$"))
              (deny process-exec (regex #"[Pp]ython"))'''
        profile+=deny
        env=dict(self.env)
        if not port:env.pop('CONDUCTOR_MEMORY_PORT')
        start=time.perf_counter_ns()
        cmd=['/usr/bin/sandbox-exec','-p',profile,*args]
        if interrupt:
            proc=subprocess.Popen(cmd,env=env,cwd=self.tmp,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                while time.perf_counter_ns()-start<10_000_000_000 and proc.poll() is None:
                    if interrupt():
                        proc.kill()
                        proc.wait()
                        assert proc.returncode==-9
                        return
                    time.sleep(.001)
                raise AssertionError("interruption window not reached")
            finally:
                if proc.poll() is None:proc.kill();proc.wait()
        p=subprocess.run(cmd,env=env,cwd=self.tmp,capture_output=True,text=True,input=data,timeout=45)
        self.ms=(time.perf_counter_ns()-start)/1e6
        assert p.returncode in (code if isinstance(code,tuple) else (code,)) and not p.stderr,(args,p.returncode,p.stderr[:180],p.stdout[:650])
        return p.stdout if raw else json.loads(p.stdout)
    def old_install(self,old,target):
        self.git('init','-q',target)
        f=old/'tests/fixtures'
        return self.call(old/'bin/conductor-install','install','--target',target,'--with-omp-rules','--policy-dir',f/'policy','--omp-config',f/'omp.yml',native=False,offline=True)
    def exercise(self,old,same=False):
        target=self.tmp/('same project' if same else 'test '+old.name)
        self.old_install(old,target)
        mk=target/'.conductor-orca'
        ledger=mk/'bin/ledger-append'
        self.call(ledger,'-',data=json.dumps(row()),native=False,offline=True)
        state=mk/'state'
        original=(state/'orca-ledger.jsonl').read_bytes()
        inode=(state/'orca-ledger.jsonl').stat().st_ino
        for n in ('receipt.used','checkpoint.txt','pending.lock','session.log','preferences'):
            (state/n).write_text('synthetic-private-canary')
        (target/'.git/hooks/local-test').write_text('fixture')
        for k,topic,fact in [('documents','storage','policy'),('decisions','routing','retain'),('checkpoints','recovery','blocked'),('outcomes','performance','passed')]:
            obj=dict(kind=k[:-1] if k!='checkpoints' else 'outcome',topic=topic,fact=fact,approved=True)
            (state/(k+'.jsonl')).write_text(json.dumps(obj)+'\n'+json.dumps(dict(obj,secret='synthetic-private-canary'))+'\n')
        original_state=snapshot(state)
        cfg=(mk/'config.json').stat()
        if same:self.overlay(old,self.kit/'native-bin/report-check')
        tool=old/'bin/conductor-install' if same else self.cmd
        def act(op,*argv,**kw):return self.call(tool,op,'--target',target,*argv,**kw)
        up=['--upgrade-from',old]
        undo=['--rollback-to',old]
        # A read of a protected bytecode file by Git would invalidate the fixture.
        self.git('-C',old,'update-index','--refresh') if not same else None
        before=snapshot(target)
        if same:
            refusal=act('plan',*up,readonly=True,code=2)
            assert 'Same-path' in refusal['error'],refusal
            assert 'Same-path' in act('install',*up,code=2)['error']
            assert snapshot(target)==before
            return dict(same_path_refused=True,unchanged=True)
        assert act('plan',*up,readonly=True)['verdict']=='planned'
        assert before==snapshot(target)
        assert act('install',*up,offline=True,code=3)['verdict']=='missing_prerequisite'
        assert before==snapshot(target)
        with (state/'orca-ledger.jsonl').open() as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            assert 'active' in act('install',*up,code=2)['error']
        wrapper=mk/'bin/pick'
        data=wrapper.read_bytes()
        wrapper.write_bytes(data+b'# custom\n')
        assert act('install',*up,code=2)['verdict']=='refused'
        assert wrapper.read_bytes()==data+b'# custom\n'
        wrapper.write_bytes(data)
        assert before==snapshot(target)
        result=act('install',*up)
        initial=self.ms
        m=result['memory']
        assert (m['indexed'],m['embedded'],m['pending'],m['failed'])==(5,5,0,0),m
        assert snapshot(state)==original_state and cfg.st_ino==(mk/'config.json').stat().st_ino
        assert (mk/'.blood-v1').stat().st_mode&511==0o700
        assert (mk/'.blood-v1/original').stat().st_mode&511==0o600
        assert (target/'.git/hooks/local-test').read_text()=='fixture'
        assert act('install',*up,port=False)['verdict']=='unchanged'
        # Simulate an interruption just before manifest publication, no hooks in release.
        swap=ctypes.CDLL(None).renamex_np
        assert swap(os.fsencode(mk/'manifest.json'),os.fsencode(mk/'.blood-v1/manifest.json'),2)==0
        assert act('install',*up,port=False)['verdict']=='installed'
        assert act('verify')['verdict']=='pass'
        assert act('plan','--status',readonly=True,port=False)['memory']['new_vectors']==0
        # Old task reaches a terminal verdict through the actual result path.
        verdict=['result','--profile','fixture','--dispatch','ctx_old','--outcome','accepted','--evidence','test:finished']
        normalized=self.call(ledger,*verdict)
        assert normalized['run_status']=='succeeded'
        assert self.call(ledger,*verdict)==normalized
        self.call(ledger,'-',data=json.dumps(row(8)))
        start=time.monotonic()
        while True:
            report=act('plan','--status',code=(0,1,2),readonly=True,port=False)
            if report.get('memory',{}).get('embedded')==7:break
            assert time.monotonic()-start<12,report
            time.sleep(.1)
        extra=(state/'orca-ledger.jsonl').read_bytes()
        assert extra.startswith(original) and len(extra.splitlines())==3 and (state/'orca-ledger.jsonl').stat().st_ino==inode
        assert act('install',*undo,offline=True)['verdict']=='rolled_back'
        assert act('install',*undo,offline=True)['verdict']=='unchanged'
        assert extra==(state/'orca-ledger.jsonl').read_bytes()
        for name,value in before.items():
            if name.endswith('orca-ledger.jsonl'):continue
            assert snapshot(target)[name]==value,name
        if not same:
            assert self.call(old/'bin/conductor-install','verify','--target',target,native=False,offline=True)['verdict']=='pass'
            self.call(ledger,'-',data=json.dumps(row(9)),native=False,offline=True)
            assert len((state/'orca-ledger.jsonl').read_bytes().splitlines())==4
        return dict(initial_ms=initial,initial=m,after_result_and_new_task=report['memory'],before_rows=1,after_rows=3,rollback_rows=3,
                    after_legacy_write=4 if not same else None)
if __name__=='__main__':
    run=Trial(Path(sys.argv[1]),Path(sys.argv[2]))
    print(json.dumps(dict(host=platform.platform(),sha256=digest(run.kit/'native-bin/report-check'),
                          main=run.exercise(run.main),v9=run.exercise(run.old),same_path=run.exercise(run.clone('repo updated',BASE),True)),indent=2))
