import json,sys,hashlib
from pathlib import Path
sys.path.insert(0,'blood/upgrade')
from intent_cases import exercise
def cases(path,digest,expected,tag):
    p=Path('blood/qa_embedding')/path
    assert p.resolve()==p.absolute() and hashlib.sha256(p.read_bytes()).hexdigest()==digest
    data=json.loads(p.read_text())
    return {tag+str(i):dict(titles=case['tasks'],queries=list(zip(case['queries'],wants,strict=True)))
             for i,(case,wants) in enumerate(zip(data,expected,strict=True))}
public=cases('public-recall-inputs.json','6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b',[[1,2],[1,2,3],[None,None],[None,2,None]],'')
exclusion=cases('public_comparison/exclusion-inputs.json','55611962cc6782f414f188e6547b86fb3082b69dc71c8e95840e1e6e05c788c7',[[2,1],[1,1],[None,1],[2,1]],'exclude')

import time,os
from run import Trial,row,digest,snapshot
from retrieval import raw
n,one,two=map(Path,sys.argv[1:])
groups=dict(**public,**exclusion)
fixtures=[]
runs={}
for k in (one,two):
    t=Trial(n,k/'libexec/conductor-memory',package=k)
    h=digest(k/'libexec/conductor-memory')
    runs[h]=[]
    allprojects={}
    for name,case in groups.items():
        for reverse in (False,True):
            indices=list(range(1,len(case['titles'])+1))
            if reverse:indices.reverse()
            p=t.tmp/(name+'-'+str(int(reverse)))
            ws=hashlib.sha256(os.fsencode(p)).hexdigest()
            root=t.tmp/(p.name+'-policy')
            t.git('clone','--no-local','-q',t.main,root)
            policy=root/'tests/fixtures/policy'
            profile=policy/'profiles/personal.json'
            config=json.loads(profile.read_text())
            config['repos']=[dict(name='local',nano_brain_workspace=ws)]
            profile.write_text(json.dumps(config))
            t.git('init','-q',p)
            t.call(t.main/'bin/conductor-install','install','--target',p,'--policy-dir',policy,
                   '--omp-config',t.main/'tests/fixtures/omp.yml',native=False,offline=True)
            t.git('-C',t.main,'update-index','--force-write-index','--refresh')
            mark=p/'.conductor-orca'
            ids={}
            for i in indices:
                rec=dict(row(i),role='implement',task=case['titles'][i-1],dispatch=f'ctx_{i}',outcome='accepted')
                if not ids:t.call(mark/'bin/ledger-append','-',native=False,data=json.dumps(rec,ensure_ascii=False))
                else:
                    with (mark/'state/orca-ledger.jsonl').open('a') as f:f.write(json.dumps(rec,ensure_ascii=False)+'\n')
                state=snapshot(mark/'state')
                assert t.call(t.cmd,'install','--upgrade-from',t.main,'--target',p)['memory']['embedded']==len(ids)+1
                assert snapshot(mark/'state')==state
                hit,=[x for x in raw(t,ws,'information') if x['source_path'] not in ids]
                ids[hit['source_path']]=i
            allprojects[name,reverse]=(p,ws,ids,snapshot(p))
    fixtures.append((h,t,allprojects))
for reverse in (False,True):
    seq=int(reverse)
    for name,case in groups.items():
        for j,(q,want) in enumerate(case['queries']):
            for h,t,projects in fixtures[::1 if seq%2==0 else -1]:
                p,ws,ids,before=projects[name,reverse]
                start=time.monotonic()
                ranks=raw(t,ws,q)
                elapsed=1000*(time.monotonic()-start)
                m=t.call(t.cmd,'plan','--target',p,'--recall',q,readonly=True)['memory']
                cli_ms=t.ms
                f=t.tmp/'input.json'
                f.write_text(json.dumps(dict(task=q),ensure_ascii=False))
                text=t.call(p/'.conductor-orca/bin/context-pack','personal','local','--task',f,
                            '--max-bytes','4096',raw=True,readonly=True)
                cli=ids[m['nearest']['source']] if m['nearest'] else None
                pack=next((v for uri,v in ids.items() if uri in text),None)
                assert snapshot(p)==before and cli==pack
                runs[h].append(dict(group=name,order=int(reverse),index=j,want=want,cli=cli,pack=pack,reason=m['recall_status'],
                            raw_ms=elapsed,cli_ms=cli_ms,pack_ms=t.ms,raw=[[ids[x['source_path']],x['score']] for x in ranks]))
            seq+=1
print(json.dumps(runs,indent=2))
