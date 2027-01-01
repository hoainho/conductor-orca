"""Release smoke with no shim or provider. Separately identify optional provider failures."""
import contextlib, hashlib, io, json, os, shutil, sys, tempfile
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone, COMMANDS, ROOT, snapshot, reference
from routes_cases import fake_tools


def run(work,kit,extra_env=None):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/private/tmp') as d:
        base=Path(d)
        home=base/'case'
        home.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            runner=Standalone(work,base)
        (runner.bin/'python3').unlink()
        assert shutil.which("python3",path=str(runner.bin)) is None
        shutil.copytree(work/'config',base/'config')
        shutil.copytree(ROOT/'tests/fixtures/policy',base/'policy')
        shutil.copy2(ROOT/'tests/fixtures/omp.yml',base/'omp.yml')
        judge=home/'judge'
        env=dict(HOME=str(home),PATH='/usr/bin:/bin',COLUMNS='80',JEV_LOG=str(home/'judge.log'),
            POLICY_DIR=str(base/'policy'),OMP_CONFIG=str(base/'omp.yml'),PYTHONDONTWRITEBYTECODE='1',
            CONDUCTOR_OTEL_LOG=str(home/'drops'),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='invalid',**fake_tools(home))
        judge.write_text('#!/bin/sh\necho executed > marker\nexit 99\n')
        judge.chmod(0o700)
        rows={}
        for side in ('direct','public'):
            if side=='public':
                (base/'native-bin').mkdir()
                for name in COMMANDS:
                    shutil.copy2(kit/'native-bin'/name,base/'native-bin'/name)
                    shutil.copy2(kit/'bin'/name,runner.bin/name)
            result={}
            for name in COMMANDS:
                args=[name,'--help']
                before=snapshot(home)
                v=reference(home,env,args)
                b=runner(home,dict(env,**(extra_env or {})),args)
                assert v.returncode==b.returncode==0 and v.stdout==b.stdout and v.stderr==b.stderr,(name,v.returncode,b.returncode,b.stderr)
                assert before==snapshot(home)
                result[name]=hashlib.sha256(v.stdout).hexdigest()
            rows[side]={'help':result}
            for name,args in (('pick',['personal','implement','--json']),('jev-ask',['--questions','{}'])):
                b=runner(home,env,[name,*args],write=True)
                assert b.returncode==(2 if name=='pick' else 1) and not (home/'marker').exists(),(b.returncode,b.stderr)
                rows[side][name]=dict(code=b.returncode,out=b.stdout.decode(),err=b.stderr.decode())
        assert rows['direct']==rows['public']
        print(json.dumps(rows,indent=2).replace(d,'<fixture>'))

if __name__=='__main__':
    run(Path(sys.argv[1]),Path(sys.argv[2]))
