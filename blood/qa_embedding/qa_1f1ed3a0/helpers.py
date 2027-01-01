"""Shared sandboxed CLI calls. Persist only the fields needed for each assertion."""
import json
from pathlib import Path
from targeted import BINARY,Project,release,setup,prepare,make,server,index_files,snapshot,MARKER


def call(p,action='plan',*options,port=True,extra='',env_extra=None):
    fx=p.lab
    env=fx.env.copy()
    env.update(env_extra or {})
    if port:
        env['CONDUCTOR_MEMORY_PORT']=str(fx.port)
    command=[fx.kit/'bin/conductor-install',action,'--target',p.path,*options]
    proc=fx.command(*command,cwd=p.path,env=env,extra=fx.client+extra,background=True)
    try:
        stdout,stderr=proc.communicate(timeout=45)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert stdout,(proc.returncode,stderr[:300])
    response=json.loads(stdout.replace(str(fx.root),'$PRIVATE'))
    keys=['verdict','scope','error','diagnosis','progress','next','recovery','rollback','data','backup_present']
    data={'rc':proc.returncode,**{k:response[k] for k in keys if k in response}}
    if 'checks' in response:
        data['failures']=[x for x in response['checks'] if not x['ok']]
    if 'memory' in response:
        mem=response['memory']
        data['memory']={k:v for k,v in mem.items() if k not in
                     ('model_evidence','supported_language','model','stored_model_label','preprocessing')}
        hit=data['memory'].get('nearest')
        if hit:
            source=hit.pop('source')
            hit['scoped']=source.startswith('session://conductor/'+p.ws+'/legacy/')
            hit['key']=source.rsplit('/',1)[1]
    return data


def main(run):
    prepare()
    with release.release() as (fx,pkg):
        setup(fx)
        data=run(fx)
    assert not fx.root.exists()
    print(json.dumps(dict(binary=BINARY,**data),ensure_ascii=False,indent=2))
