"""New unsealed inputs. No worker starts. Compare installed context packs to plan --recall."""
import json
import shutil
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from targeted import BINARY,Project,prepare,setup,make,release,server,report,snapshot
from profile_run import normalized
CASES={
 'tie':(['Repair the broken violin','Repair the broken violin','Inspect solar panels'],
        [('repair broken violin',None),('inspect solar panels',3)]),
 'negation':(['Allow access to the garden','Do not allow access to the garden'],
        [('allow access to the garden',1),('do not allow access to the garden',2)]),
 'mixed':(['Sửa đàn violin bị hỏng','Kiểm tra solar panels'],[('sửa đàn violin',1),('kiểm tra solar panels',2)]),
 'late':(['Prepare school lunch menu including milk eggs and nuts',
          'Prepare school lunch menu including milk eggs without nuts'],
         [('school lunch menu without nuts',2)]),
 'short':(['Coffee without sugar','Coffee with sugar'],[('coffee without sugar',1),('coffee with sugar',2)])}


def pack(p,q):
    f=p.path/'question.yaml'
    f.write_text(json.dumps(dict(task=q)))
    return p.lab.command(p.base/'bin/context-pack','personal','fixture','--task',f,
                         extra=p.lab.client,cwd=p.path)


def populate(fx,key,titles):
    old=make(fx,'source-'+key,titles)
    p=Project(fx,'controls-'+key,old=False)
    policy=fx.root/('policy-'+key)
    shutil.copytree(old.fx/'policy',policy)
    profile=policy/'profiles/personal.json'
    config=json.loads(profile.read_bytes())
    config['repos']=[dict(name='fixture',orca_repo='id:fixture',tests={},nano_brain_workspace=p.ws)]
    profile.write_text(json.dumps(config))
    p.params[1]=policy
    assert p.call()['rc']==0
    p.state.mkdir(exist_ok=True,mode=0o700)
    rows=old.ledger.read_bytes().splitlines(keepends=True)
    ids={}
    for i in range(1,len(rows)+1):
        p.ledger.write_bytes(b''.join(rows[:i]))
        rc=p.call()
        assert rc['rc']==0,rc
        new,={r['source_path'] for r in p.docs()}-ids.keys()
        ids[new]=i
    return p,ids


def observe(p,ids,questions):
    before=snapshot(p.state)
    observations=[]
    for q,want in questions:
        hits=server.vsearch(p,q,['conductor_summary'])
        response=p.call('plan','--recall',q,use_port=False)
        m=response['memory']
        hit=m.get('nearest') or {}
        cli=ids.get(hit.get('source'))
        body=pack(p,q)
        snippets=[i for path,i in ids.items() if path in body]
        if want is None:
            ok=m['recall_status']=='ambiguous' and not hit and not snippets and 'No relevant project context' in body
        else:
            ok=cli==want and snippets==[want] and hit['trusted'] is False and hit['summary'] in body
        observations.append(dict(query=q,want=want,pack_rendered=body if q=="inspect solar panels" else None,server=[ids[h['source_path']] for h in hits],
                    scores=[h['score'] for h in hits],cli=cli,pack=snippets,status=m['recall_status'],
                    passed=ok and response['rc']==0))
    assert snapshot(p.state)==before
    return observations


def offline(results,subject):
    p=subject
    state=snapshot(p.state)
    for label,args in [('status',('plan','--status')),('verify',('verify',)),('recall',('plan','--recall','solar panels'))]:
        report(results,label,p.call(*args,use_port=False))
    results['context_absent']='session://conductor/' not in pack(p,'solar panels')
    results['state_unchanged']=snapshot(p.state)==state


def run(fx):
    data={'binary':BINARY,'cases':{},'missing_provider':{},'wrong_provider':{}}
    projects={}
    with fx.initial():
        for key,(titles,questions) in CASES.items():
            p,ids=populate(fx,key,titles)
            projects[key]=(p,ids)
            records=server.persisted(p)
            data['cases'][key]=dict(audit=server.audit(p),
                inputs={ids[r['source_path']]:normalized(r['content']) for r in records},
                before=observe(p,ids,questions))
            print(key,data['cases'][key]['before'],file=sys.stderr,flush=True)
    p=projects['tie'][0]
    with fx.restart():
        for key,(project,ids) in projects.items():
            data['cases'][key]['after']=observe(project,ids,CASES[key][1])
        fx.provider.terminate()
        fx.provider.wait(timeout=10)
        offline(data['missing_provider'],p)
    config=fx.home/'.nano-brain/config.yml'
    orig=config.read_text()
    assert orig.count('apple-en-512-r1')==1
    config.write_text(orig.replace('apple-en-512-r1','apple-en-512-r2'))
    with fx.restart():
        offline(data['wrong_provider'],p)
    config.write_text(orig)
    with fx.restart():
        report(data,'recovered',p.call('verify',use_port=False))
    return data


if __name__=='__main__':
    prepare()
    with release.release() as (fx,pkg):
        setup(fx)
        data=run(fx)
    print(json.dumps(data,indent=2,ensure_ascii=False))
