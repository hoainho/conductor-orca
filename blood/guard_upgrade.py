"""Real v9 hook install, upgrade, repeat, then rollback on a disposable Git root."""
from pathlib import Path
import base64,contextlib,hashlib,io,json,os,shlex,shutil,stat,subprocess,sys,tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone,ROOT

def run(work,kit):
    os.umask(0o077)
    observations={}
    for side in ['native-bin','bin']:
      for mode in ['normal','missing','edited']:
        with tempfile.TemporaryDirectory(dir='/private/tmp',prefix='cb guard ') as name:
            base=Path(name)
            home=base/'case'
            settings=home/'repo/.claude/settings.json'
            state=settings.parent/'conductor-guard.settings.state.json'
            settings.parent.mkdir(parents=True)
            env=dict(HOME=str(home),TMPDIR=str(home),PATH='/usr/bin:/bin',GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_NOSYSTEM='1',GIT_ALLOW_PROTOCOL='none')
            subprocess.run(['/usr/bin/git','init','-q',settings.parent.parent],check=True,env=env)
            with contextlib.redirect_stdout(io.StringIO()):runner=Standalone(work,base)
            tool='install-claude-hooks'
            shutil.copytree(ROOT/'hooks/claude-code',base/'hooks/claude-code')
            shutil.copy2(kit/'hooks/claude-code/conductor-guard',base/'hooks/claude-code')
            external=home/'external/conductor_guard.py'
            external.parent.mkdir()
            external.write_text('raise SystemExit(2)\n')
            custom=shlex.join(['python3','-I',str(external),'pre'])
            original=json.dumps(dict(hooks=dict(PreToolUse=[dict(matcher='Read',hooks=[dict(type='command',command=custom)])]),other=True)).encode()+b'\r\n'
            settings.write_bytes(original)
            settings.chmod(0o640)
            shutil.copy2(ROOT/'bin'/tool,runner.bin/tool)
            subprocess.run([sys.executable,'-IB',runner.bin/tool,'repo','--apply'],cwd=home,env=env,check=True,capture_output=True)
            prior=settings.read_bytes()
            legacy=json.loads(state.read_text())['commands']
            assert all(cmd.startswith('python3 -I ') for cmd in legacy) and len(legacy)==2
            if mode=='missing':state.unlink()
            if mode=='edited':
                value=json.loads(prior)
                value['edited']=True
                settings.write_text(json.dumps(value))
            (base/'native-bin').mkdir()
            shutil.copy2(kit/'native-bin'/tool,base/'native-bin'/tool)
            shutil.copy2(kit/side/tool,runner.bin/tool)
            before=settings.read_bytes()
            def invoke(*args):
                result=runner(home,env,[tool,'repo',*args],True)
                assert result.returncode==0,(result.returncode,result.stderr)
                return result.stdout
            invoke()
            assert settings.read_bytes()==before
            invoke('--apply')
            current=settings.read_bytes()
            handlers=[h for groups in json.loads(current)['hooks'].values() for group in groups for h in group['hooks']]
            new=str(base/'hooks/claude-code/conductor-guard')
            owned=[h for h in handlers if shlex.split(h['command'])[0]==new]
            assert len(owned)==6 and any(h.get('onFailure')=='block' and shlex.split(h['command'])[-1]=='pre' for h in owned)
            assert sum(h['command']==custom for h in handlers)==1 and external.stat().st_mode&511==0o600
            residual=sum(h['command'] in legacy for h in handlers)
            assert stat.S_IMODE(state.stat().st_mode)==0o600
            assert json.loads(state.read_text())['installed_sha256']==hashlib.sha256(current).hexdigest()
            repeat=invoke('--apply')
            assert settings.read_bytes()==current and b'no change' in repeat
            settings.chmod(0o600)
            invoke('--remove','--apply')
            assert stat.S_IMODE(settings.stat().st_mode)==0o600 and not state.exists()
            if mode=='edited':
                assert json.loads(settings.read_text())==dict(json.loads(original),edited=True)
            else:assert settings.read_bytes()==(before if mode=='missing' else original)
            observations[side+'/'+mode]=dict(legacy_left=residual,native=len(owned),custom_untouched=True,pre_blocks=True,
                rollback=True,repeat=True,mode='0600',changed_during_preview=False)
    print(json.dumps(observations,indent=2))
    assert not any(r['legacy_left'] for r in observations.values())

if __name__=='__main__':run(*(Path(s) for s in sys.argv[1:]))
