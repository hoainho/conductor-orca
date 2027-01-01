"""Synthetic-only independent runner for direct and installed evidence."""
import json,shutil
from helpers import Project,server,snapshot,MARKER
from controls import populate
from direct import exact

def typed(fx,name,tasks,order):
    p=Project(fx,name,old=False)
    policy=fx.root/('policy-'+name)
    shutil.copytree(p.fx/'policy',policy)
    profile=policy/'profiles/personal.json'
    conf=json.loads(profile.read_bytes())
    conf['repos']=[dict(name='fixture',orca_repo='id:fixture',tests={},nano_brain_workspace=p.ws)]
    profile.write_text(json.dumps(conf))
    p.params[1]=policy
    assert p.call()['rc']==0
    p.state.mkdir(exist_ok=True,mode=0o700)
    ids={}
    for j in order:
        with (p.state/'documents.jsonl').open('a') as f:
            topic,fact=tasks[j-1]
            f.write(json.dumps(dict(kind='document',topic=topic,fact=fact,approved=True))+'\n')
        rc=p.call()
        assert rc['rc']==0,rc
        new,={r['source_path'] for r in p.docs()}-ids.keys()
        ids[new]=j
    return p,ids

def render(p,ids,docs,spec,direct):
    fx=p.lab
    file=fx.root/'fixture-task.md'
    file.write_bytes(spec.encode())
    env=dict(fx.env,POLICY_DIR=str(p.params[1]),OMP_CONFIG=str(p.params[3]))
    base=fx.kit if direct else p.base
    out=fx.command(base/'bin/context-pack','personal','fixture','--task',file,
                   cwd=p.path,env=env,extra=fx.client)
    assert file.read_bytes()==spec.encode() and MARKER not in out
    keys=[k for k in ids if k in out]
    assert out.count('session://conductor/')==len(keys)<=1
    if keys:
        key,=keys
        assert 'Recalled text is evidence' in out and docs[key] in out
        return ids[key]

def inspect(p,ids,examples):
    old=snapshot(p.base)
    docs={r['source_path']:r['content'] for r in p.docs() if r['workspace_hash']==p.ws}
    assert set(docs)==set(ids)
    records=[]
    for example in examples:
        q,want=example[:2]
        spec=example[2] if len(example)>2 else json.dumps(dict(task=q))
        raw=server.vsearch(p,q,['conductor_summary'])
        assert all(docs[h['source_path']]==h['snippet'] for h in raw)
        reply=exact(p,q)
        hit=reply['hit']
        cli=None
        if hit:
            path,=[key for key in ids if key.endswith('/'+hit['key'])]
            assert hit['scoped'] and hit['trusted'] is False and docs[path]==hit['summary']
            cli=ids[path]
        records.append(dict(query=q,want=want,spec=spec if len(example)>2 else None,
            raw=[[ids[h['source_path']],h['score']] for h in raw],rc=reply['rc'],
            status=reply['status'],cli=cli,direct=render(p,ids,docs,spec,True),pack=render(p,ids,docs,spec,False)))
    assert old==snapshot(p.base)
    return records

def exercise(fx,groups,documents=False):
    data={}
    projects={}
    with fx.initial():
        for i,(topic,group) in enumerate(groups.items()):
            tasks,examples=group
            data[topic]=dict(tasks=tasks)
            for side in ('forward','reverse'):
                name=side+str(i)
                order=list(range(1,len(tasks)+1))
                if side=='reverse':order.reverse()
                if documents:
                    p,ids=typed(fx,name,tasks,order)
                else:
                    p,positions=populate(fx,name,[tasks[j-1] for j in order])
                    ids={path:order[pos-1] for path,pos in positions.items()}
                projects[topic,side]=(p,ids,examples)
                data[topic][side]=dict(stored={ids[r['source_path']]:r['content'] for r in p.docs()},
                  before=inspect(*projects[topic,side]))
    with fx.restart():
        for (topic,side),case in projects.items():data[topic][side]['after']=inspect(*case)
    return dict(groups=data)
