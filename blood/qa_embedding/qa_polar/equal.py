"""Compare all 4 cells and every normalized ID on public tests across two builds."""
from pathlib import Path
import json,sys,collections
a,b=map(Path,sys.argv[1:])
for name in ['public_direct','fresh','novel','typed','formats','conditions','actions','body']:
    left,right=[json.loads((p/(name+'.json')).read_bytes())['groups'] for p in (a,b)]
    assert left.keys()==right.keys()
    changes=collections.Counter()
    n=0
    for g,x in left.items():
        y=right[g]
        assert x['tasks']==y['tasks']
        for side in ('forward','reverse'):
            for phase in ('before','after'):
                for r,s in zip(x[side][phase],y[side][phase],strict=True):
                    assert (r['query'],r['want'],r['spec'])==(s['query'],s['want'],s['spec'])
                    n+=1
                    for k in ('raw','cli','direct','pack','status'):
                        if r[k]==s[k]:continue
                        if k in ('raw','status'):changes[k]+=1
                        else:
                            changes[k+(' gain' if s[k]==s['want'] else ' loss' if r[k]==r['want'] else ' other change')]+=1
    print(name,n,'observations','equal',left==right,'changes',dict(changes))
