"""Test receipt persistence and one-shot use only. No approval or launch is performed."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).parent.resolve()))
from flag_cases import ROOT,build

# Redirect only the reference storage directory in a brand-new Python process.
ORACLE = """
import hashlib, json, os, pathlib, sys
sys.path.insert(0,sys.argv[1])
from conductor_orca import route_decision as rd
folder=pathlib.Path.cwd()
assert str(folder).startswith("/private/tmp/") and folder.name=="fixture"
rd._directory=lambda:folder
op, key, raw=sys.argv[2:]
record=json.loads(raw)
try:
    p=rd._path(key)
    if op=="claim":
        try:rd._publish(rd._owner_claim_path(folder,7,"synthetic"),key.encode())
        except FileExistsError:raise rd.DecisionError("owner event already claimed by a route decision")
    elif op=="read":sys.stdout.buffer.write(rd._read_private(p))
    elif op=="publish":
        rd._publish(p,raw.encode())
        rd._publish(p.with_suffix(".sha256"),hashlib.sha256(raw.encode()).hexdigest().encode())
    elif op=="race":rd.consume(record,dry_run=False)
    else:
        with rd.launch_lock(record):
            rd.consume(record,dry_run=op=="preview")
except rd.DecisionError as exc:
    sys.stderr.write(str(exc))
    sys.exit(2)
except OSError as exc:
    sys.stderr.write(f"errno {exc.errno}")
    sys.exit(2)
"""


def run(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/private/tmp') as d:
        base=Path(d)
        home=base/'fixture'
        env=dict(HOME=str(home),PATH='/usr/bin:/bin')
        with contextlib.redirect_stdout(io.StringIO()):
            runner=build(work,base,'receipts','exercise_receipt')
        data={}
        for side in ('v9','blood'):
            home.mkdir()
            key='a'*32
            file=home/(key+'.json')
            used=file.with_suffix('.used')
            index=file.with_suffix('.sha256')
            rows={}
            def call(op,identity=key,expiry=4102444800):
                row=dict(id=identity,schema=2,reason='synthetic thử',expires_at=expiry)
                args=[op,identity,json.dumps(row,ensure_ascii=False)+'\n']
                if side=='blood':
                    p=runner(home,env,['report-check',*args],write=True)
                else:
                    p=subprocess.run([sys.executable,'-IB','-c',ORACLE,str(ROOT),*args],
                        cwd=home,env=env,capture_output=True,timeout=12)
                assert p.returncode in (0,2),(op,p.stderr)
                return [p.returncode,p.stdout.decode(),p.stderr.decode()]
            def observe(name,out):
                states={}
                for f in sorted(home.iterdir()):
                    states[f.name]=[oct(f.lstat().st_mode & 0o777),f.lstat().st_nlink,
                                    os.readlink(f) if f.is_symlink() else f.read_text()]
                assert not any(k.startswith('.record-') for k in states)
                rows[name]=[out,states]
                if side=='blood': assert rows[name]==data['v9'][name],(name,rows[name],data['v9'][name])
            def step(name,op,code,*args):
                result=call(op,*args)
                assert result[0]==code,(name,result)
                observe(name,result)
            def race(name,op):
                with ThreadPoolExecutor(6) as ex:
                    answers=sorted(ex.map(lambda _: call(op),range(6)))
                assert [a[0] for a in answers]==[0,2,2,2,2,2],answers
                observe(name,answers)
            step('invalid-id','read',2,'../invalid')
            race('reserve-six','claim')
            step('interruption-replay','claim',2,'b'*32)
            step('publish','publish',0)
            step('overwrite','publish',2)
            step('read','read',0)
            file.chmod(0o640)
            step('mode','read',2)
            file.chmod(0o600)
            step('expired','preview',2,key,1)
            step('noninteger','preview',2,key,'4102444800')
            step('dry-run','preview',0)
            assert not used.exists()
            race('locked-six','consume')
            assert os.path.samefile(file,used)
            step('used','preview',2)
            used.unlink()
            race('atomic-six','race')
            used.unlink()
            used.symlink_to('missing')
            step('dangling','preview',2)
            file.unlink()
            file.symlink_to(index.name)
            step('read-linked','read',2)
            file.unlink()
            step('interrupted-index','publish',2)
            data[side]=rows
            shutil.rmtree(home)
        print(json.dumps(data,indent=2))

if __name__=='__main__':run(Path(sys.argv[1]))
