from pathlib import Path
import json,math,statistics,sys,collections
t=Path(sys.argv[1])
def stats(items):
    items=sorted(items)
    return tuple(round(v,2) for v in (statistics.median(items),items[math.ceil(.95*len(items))-1]))
def load(tag):
    allrows={}
    for side in ['forward','reverse']:
        d=json.loads((t/(tag+'-'+side+'.json')).read_text())
        assert d['binary'].startswith('014501c7' if tag=='a' else 'df885a5e')
        for r in d['rows']:
            key=(side,r['phase'],r['group'],r['index'],r['warmed'])
            assert key not in allrows
            allrows[key]=r
    return allrows
a,b=map(load,'ab')
assert a.keys()==b.keys() and len(a)==28
for kind in (False,True):
    keys=[key for key in a if key[-1]==kind]
    print('warm' if kind else 'first direct after startup',len(keys))
    for tag,rs in [('32cf07a1',a),('8e660fea',b)]:
        items=[rs[k] for k in keys]
        print(tag,'p50/p95',stats([r['direct_ms'] for r in items]),
              'load1 p50/p95',stats([r['direct_load'][0] for r in items]),'timeouts',sum(bool(r.get('direct_timeout')) for r in items),
              'correct',sum(bool(r.get('direct_ok')) for r in items),'wrong',sum(bool(r.get('direct')) and r['direct']!=r['want'] for r in items),
              'missing',sum(bool(r['want']) and not r.get('direct') for r in items),
              'error',sum(r.get('direct_rc')!=0 or r.get('direct_safe')!=True or 'preface_error' in r for r in items))
        if kind:print('identical packs',sum(r['identical'] for r in items),'CLI correct',sum(r.get('cli_rc')==0 and r['cli']==r['want'] for r in items))
    for name,sub in [('all',keys),('forward',[k for k in keys if k[0]=='forward']),('reverse',[k for k in keys if k[0]=='reverse'])]:
        ds=[b[k]['direct_ms']-a[k]['direct_ms'] for k in sub]
        print(name,'paired median/p95 delta',stats(ds),'slower',sum(x>0 for x in ds),'faster',sum(x<0 for x in ds),
            'decision changes',sum(a[k].get('direct')!=b[k].get('direct') for k in sub))
