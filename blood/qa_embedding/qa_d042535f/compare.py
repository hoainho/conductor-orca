"""Public data only. Separate exact source, top ties, false positives and omissions."""
import collections,json,sys
from pathlib import Path
n=Path(sys.argv[1])
base=Path(sys.argv[2])
def load(folder,suite):
    data=json.loads((folder/(suite+'.json')).read_bytes())
    ref=folder.name=='reference'
    pin='927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b' if ref else (Path(__file__).with_name('pins.txt').read_text().split()[0])
    assert data['binary']==pin
    return data
def layer(row,key):
    if key!='raw':return row[key]
    raw=row['raw']
    if not raw:return None
    if len(raw)>1 and raw[0][1]-raw[1][1]<=1e-6:return 'tie'
    return raw[0][0]
def outcome(row,key):
    want=row['want']
    got=layer(row,key)
    if got=='tie':return 'tie'
    if want is None:return 'right-negative' if not got else 'candidate' if key=='raw' else 'false'
    if not got:return 'miss'
    return 'right' if got==want else 'wrong'
def rows(data,suite):
    out={}
    for topic,t in data['groups'].items():
        sample=t['forward']['before']
        cells=[t[side][phase] for side in ('forward','reverse') for phase in ('before','after')]
        def compare(r):return (r['query'],r['want'],r['rc'],r['status'],*(layer(r,l) for l in ('raw','cli','direct','pack')))
        assert all(list(map(compare,c))==list(map(compare,sample)) for c in cells),topic
        assert all(r['rc']==0 for c in cells for r in c)
        for j,r in enumerate(sample):out[topic,j]=r
    return out
for suite in ('novel','formats','typed'):
    old=rows(load(base,suite),suite)
    new=rows(load(n,suite),suite)
    assert old.keys()==new.keys()
    print(suite,len(new),'cases, invariant in both orders and phases')
    layers=('direct','pack') if suite=='formats' else ('raw','cli','direct','pack')
    for name,data in [('reference',old),('candidate',new)]:
        for key in layers:
            print(name,suite,key,dict(collections.Counter(outcome(r,key) for r in data.values())))
    for k,r in new.items():
        prior=old[k]
        assert (prior['query'],prior['spec'],prior['want'])==(r['query'],r['spec'],r['want'])
        if r['want']!=r['pack'] or prior['pack']!=r['pack'] or r['query']=='How should storage work':
            print(k,r['query'],'want',r['want'],'old pack',prior['pack'],'raw',layer(r,'raw'),'CLI',r['cli'],r['status'],'direct',r['direct'],'pack',r['pack'])
    print('pack gained',sum(old[k]['pack']!=r['want'] and r['pack']==r['want'] for k,r in new.items()),
          'lost',sum(old[k]['pack']==r['want'] and r['pack']!=r['want'] for k,r in new.items()))
