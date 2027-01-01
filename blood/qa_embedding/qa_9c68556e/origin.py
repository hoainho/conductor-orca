"""Keep original v9 origin distinct from a clean prior-native install with identical ledger bytes."""
from helpers import Project,prepare,release,setup,snapshot,server
from pathlib import Path
import json
import refresh
import sys
import shutil

original_make=refresh.make
original_call=Project.call
original_report=refresh.report
partial={}
observed=[]


def native(fx,name,tasks):
    legacy=original_make(fx,'genuine-legacy',tasks)
    p=Project(fx,name,old=False)
    p.base.mkdir(mode=0o700)
    shutil.copytree(legacy.state,p.state)
    assert p.ledger.read_bytes()==legacy.ledger.read_bytes()
    return p


def record(out,label,answer):
    original_report(out,label,answer)
    partial.update(out)


def watch(p,action='install',*args,**kwargs):
    local=snapshot(p.path)
    db=server.persisted(p)
    answer=original_call(p,action,*args,**kwargs)
    if answer['rc']:
        later=snapshot(p.path)
        observed.append(dict(action=action,rc=answer['rc'],error=answer.get('error'),
             alternate='.conductor-orca/.blood-v1' in local,
             manifest='.conductor-orca/manifest.json' in local,
             config='.conductor-orca/config.json' in local,
             changed=[name for name in sorted(local.keys()|later.keys()) if local.get(name)!=later.get(name)],
             server_unchanged=db==server.persisted(p)))
    return answer


if __name__=='__main__':
    prepare()
    mode=sys.argv[1]
    assert mode in ('legacy','native')
    if mode=='native':
        refresh.make=native
    refresh.report=record
    Project.call=watch
    with release.release() as (fx,pkg):
        setup(fx)
        try:
            data=refresh.test(fx,damaged='--damaged' in sys.argv)
        except RuntimeError as exc:
            if mode!='legacy' or 'ledger-append' not in str(exc) or not observed:
                raise
            data=dict(partial,blocked='No installed append wrapper after refused install')
    print(json.dumps(dict(data,origin=mode,observed=observed),indent=2))
