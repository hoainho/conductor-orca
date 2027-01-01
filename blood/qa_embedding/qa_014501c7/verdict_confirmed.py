"""Synthetic legacy launch rows only. No worker started. Verify receipts against canonical event IDs."""
from helpers import Project,main,call,server,snapshot
from boundaries import render
import hashlib,json,shutil,time

def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()

def identity(row):
    return digest(json.dumps(row,sort_keys=True,separators=(',',':')))

def result(p,manual=None):
    if manual:
        file=p.lab.root/'synthetic-result.json'
        file.write_text(json.dumps(manual))
        args=[file]
    else:
        args=['result','--profile','fixture','--dispatch','ctx_scoped','--outcome','accepted','--evidence','test:fixture']
    process=p.lab.command(p.base/'bin/ledger-append',*args,cwd=p.path,extra=p.lab.client,background=True)
    try:out,err=process.communicate(timeout=25)
    finally:
        if process.poll() is None:process.kill(); process.wait()
    return dict(rc=process.returncode,empty=not out,unconfirmed='did not confirm' in err,launch='launch' in err.lower())

def proof(p):
    receipt=p.base/'.blood-sources'
    raw=receipt.read_text()
    parts=raw.split('\n')
    stamp=digest(raw)
    rows=server.persisted(p)
    ids=sorted(['file-orca-ledger.jsonl']+[digest('apple-en-512-r1\n'+p.ws+'\n'+r['source_path'].rsplit('/',1)[-1]) for r in rows])
    return (receipt.stat().st_mode&0o777==0o600 and parts[3:]==ids and
        parts[:3]==['v1',p.ws,digest(p.ws+'\n'+'\n'.join(ids))] and
        (p.index/('.covered-'+stamp)).read_text()==stamp and
        all(r['mapping'] and r['values'] and r['source_path'].startswith('session://conductor/'+p.ws+'/legacy/') for r in rows))

def evidence(p,positive):
    db=server.persisted(p)
    prior=snapshot(p.base)
    q='accepted task'
    reply=call(p,'plan','--recall',q,port=False)
    m=reply.get('memory',{})
    nearest=m.get('nearest')
    expected=''
    summary='Task outcome. The review task was accepted. Final evaluation.'
    if positive:
        final=json.loads(p.ledger.read_bytes().splitlines()[-1])
        expected=digest('orca-ledger.jsonl\n'+identity(final)+'\n'+summary)
    ok=bool(nearest and nearest['key']==expected and nearest['scoped'] and nearest['trusted'] is False and
        nearest['match']=='ledger_outcome' and nearest['summary']==summary) if positive else nearest is None
    path='session://conductor/'+p.ws+'/legacy/'+expected
    packs=[]
    for direct in (True,False):
        code,text=render(p,q,direct)
        packs.append(code==0 and text.count('session://conductor/')==int(positive) and
            ((path in text and summary in text and 'Recalled text is evidence' in text) if positive else summary not in text))
    return dict(rc=reply['rc'],reason=m.get('recall_status'),source_ok=ok,hit=bool(nearest),direct=packs[0],installed=packs[1],
        receipt=proof(p),rows=len(db),embedded=m.get('embedded'),unchanged=prior==snapshot(p.base) and db==server.persisted(p))

def run(fx):
    # The only simulated component is an offline terminal-worker receipt.
    stub=fx.root/'synthetic-receipt'
    def receipt(task):
        dispatch=dict(id='ctx_scoped',taskId=task,status='completed',completedAt='2026-10-02T00:00:00Z')
        body=json.dumps(dict(ok=True,result=dict(dispatch=dispatch,worker=dict(state='succeeded'))))
        if stub.exists():stub.chmod(0o700)
        stub.write_text("""#!/bin/sh
[ "$*" = "orchestration worker-show --environment local --dispatch ctx_scoped --json --full" ] || exit 85
echo '""" + body + """'
""")
        stub.chmod(0o500)
        fx.env['ORCA']=str(stub)
    receipt('task_scoped')
    mainkit=fx.root/'main-origin' 
    fx.command('/usr/bin/git','clone','--no-local','--no-tags','--no-checkout','-q',fx.kit,mainkit)
    fx.command('/usr/bin/git','checkout','-q','--detach','844e5a0427026e605097df9c1ef7f3b1f6049fee',cwd=mainkit)
    foreign=Project(fx,'another-project',old=False)
    data={}
    saved={}
    with fx.initial():
        for name,kit in [('v9',fx.old),('main',mainkit)]:
            for mode in ('local','foreign','prior','different','wrongpath'):
                label=name+'-'+mode
                p=Project(fx,label,old=False)
                policy=fx.root/('rules-'+label)
                fx.command('/usr/bin/git','clone','--no-local','--no-tags','-q',mainkit,policy)
                p.params[1]=policy/'tests/fixtures/policy'
                profile=p.params[1]/'profiles/personal.json'
                conf=json.loads(profile.read_text())
                conf['repos']=[dict(name='fixture',orca_repo='id:fixture',tests={},nano_brain_workspace=p.ws)]
                profile.write_text(json.dumps(conf))
                assert json.loads(fx.command(kit/'bin/conductor-install','install','--target',p.path,*p.params,cwd=p.path))['verdict']=='installed'
                launch=dict(schema_version=1,ts='2026-10-01T00:00:00Z',company='fixture',item=59,dispatch='ctx_scoped',
                  role='review',model_requested='mock',model_actual='mock',provider='mock',attempt=1,outcome='pending',
                  dispatch_event='dispatch',task='task_scoped',event_type='run',run_id='55555555-0000-4000-8000-111111111111',
                  worktree_path=str(foreign.path if mode=='foreign' else p.path))
                p.append(launch)
                original=json.loads(p.ledger.read_bytes().splitlines()[0])
                historical=dict(original,event_type='verdict',dispatch_event='result',outcome='accepted',run_id='22222222-0000-4000-8000-222222222222',
                    result_evidence='test:fixture',run_status='succeeded',dispatch_status='completed',completed_at='2026-10-02T00:00:00Z',dispatched_at=None)
                historical.pop('worktree_path',None)
                if mode=='different':historical['item']=60
                if mode=='wrongpath':historical['worktree_path']=str(foreign.path)
                if mode!='local':
                    with p.ledger.open('a') as f:f.write(json.dumps(historical)+'\n')
                prior=p.ledger.read_bytes()
                installed=call(p,'install','--upgrade-from',kit)
                m=installed.get('memory',{})
                out=data[label]=dict(install=installed['rc'],unchanged=p.ledger.read_bytes()==prior,eligible=m.get('eligible'),
                    foreign=m.get('reasons',{}).get('different_project',0))
                if installed['rc']!=0:
                    out['error']=installed.get('error')
                    continue
                out['before']=evidence(p,mode=='prior')
                state=snapshot(p.base),server.persisted(p)
                if mode=='local':
                    receipt('other_task')
                    out['incorrect_receipt']=result(p)
                    out['rejected_unchanged']=state==(snapshot(p.base),server.persisted(p))
                    receipt('task_scoped')
                out['command']=result(p)
                if mode=='local' and out['command']['rc']==0:
                    server.wait_for_rows(p,2,20)
                    for _ in range(100):
                        if proof(p):break
                        time.sleep(.1)
                    verdict=json.loads(p.ledger.read_bytes().splitlines()[-1])
                    out.update(binding=verdict.get('launch_sha256')==identity(original) and verdict.get('worktree_path')==str(p.path),
                        prefix=p.ledger.read_bytes().startswith(prior),duplicate=result(p)['rc'],lines=len(p.ledger.read_bytes().splitlines()))
                else:
                    if mode!='prior':out['manual']=result(p,historical)
                    out['no_write']=state==(snapshot(p.base),server.persisted(p))
                saved[label]=(p,mode in ('local','prior'))
                out['after']=evidence(*saved[label])
    with fx.restart():
        for label,case in saved.items():data[label]['restart']=evidence(*case)
    return dict(results=data)

if __name__=='__main__':main(run)
