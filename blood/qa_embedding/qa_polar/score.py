"""Public only. Resolve IDs from bound sources, separate wrong IDs from false accepts."""
import collections,json,sys
from pathlib import Path
n=Path(sys.argv[1]);q=n.parent
ref=q/'qa_014501c7'
def read(d,s):
    raw=json.loads((d/(s+'.json')).read_bytes())
    assert raw['binary']==json.loads((d/'provenance.json').read_bytes())['release']['executable_sha256']
    return raw['groups']
def winner(row,key):
    if key!='raw':return row[key]
    a=row['raw']
    if not a:return None
    return 'tie' if len(a)>1 and a[0][1]-a[1][1]<=1e-6 else a[0][0]
layers=['raw','cli','direct','pack']
def classify(r,key):
    v=winner(r,key)
    if v=='tie':return 'tie'
    if r['want'] is None:return ('candidate' if key=='raw' else 'false') if v else 'reject'
    if v==r['want']:return 'hit'
    return 'wrong' if v else 'miss'
def stable(d,s):
    groups=read(d,s)
    cases={}
    for name,g in groups.items():
        seq=g['forward']['before']
        def exact(r):
            return (r['query'],r['want'],r['spec'],r['rc'],r['status'],*[winner(r,k) for k in layers])
        for side in ('forward','reverse'):
            for phase in ('before','after'):
                cell=g[side][phase]
                assert all(r['rc']==0 for r in cell)
                assert list(map(exact,cell))==list(map(exact,seq)),(d,s,name,side,phase)
        for j,r in enumerate(seq):cases[name,j]=r
    return cases
def subset(s,rows):
    yield s,rows
    if s=='novel':
        yield 'public17',{k:v for k,v in rows.items() if k[0] in ['animals','music','condition']}
        yield 'negative17',{k:v for k,v in rows.items() if v['want'] is None}
    if s=='actions':
        for v in ['plain','omit','related']:
            yield v,{k:r for k,r in rows.items() if v in k[0]}
        for v in ['plain','omit']:
            yield v+'-wrong-action',{k:r for k,r in rows.items() if v in k[0] and r['want'] is None}
            yield v+'-competing',{k:r for k,r in rows.items() if v in k[0] and k[0].endswith('pair')}
            yield v+'-paraphrases',{k:r for k,r in rows.items() if v in k[0] and k[1]==2}
    if s=='conditions':
        yield 'omissions',{k:r for k,r in rows.items() if k[0]!='paraphrase'}
        yield 'paraphrases',{k:r for k,r in rows.items() if k[0]=='paraphrase'}
    if s=='public_direct':
        yield 'exclusion7',{k:r for k,r in rows.items() if int(k[0])>=4 and r['want']}
summary={}
for s in ('public_direct','fresh','novel','typed','formats','conditions','actions','body'):
    base=ref if (ref/(s+'.json')).exists() else q/'qa_polar_reference'
    if not (n/(s+'.json')).exists():continue
    old=stable(base,s); now=stable(n,s)
    assert old.keys()==now.keys()
    for k,r in now.items():
        assert all(old[k][v]==r[v] for v in ['query','want','spec'])
    for subsetname,which in subset(s,now):
        result={}
        print(subsetname,len(which))
        for layer in layers:
            got=collections.Counter(classify(r,layer) for r in which.values())
            def ok(r):return classify(r,layer) in ('hit','reject')
            gains=sum(ok(r) and not ok(old[k]) for k,r in which.items())
            losses=sum(not ok(r) and ok(old[k]) for k,r in which.items())
            result[layer]=dict(got,pass_count=got['hit']+got['reject'],gains=gains,losses=losses)
            print(' ',layer,result[layer])
        summary[subsetname]=result
    for k,r in now.items():
        if r['pack']!=r['want'] or any(winner(old[k],key)!=winner(r,key) for key in layers) or r['direct']!=r['pack']:
            print(k,r['query'],r['want'],'before',[winner(old[k],key) for key in layers],'now',[winner(r,key) for key in layers],r['status'])
((Path(sys.argv[2]) if len(sys.argv)>2 else n/'counts.json')).write_text(json.dumps(summary,indent=2)+'\n')
for s,source,groups in (('novel',q/'qa_d042535f/public-only.json',['animals','music','condition']),('fresh',ref/'public-fresh.json',['places','chores'])):
    if (n/(s+'.json')).exists():
        d=read(n,s)
        assert json.loads(source.read_bytes())==[dict(tasks=d[g]['tasks'],queries=[r['query'] for r in d[g]['forward']['before']]) for g in groups]
        print('Verified exact input sets in',source.name)
