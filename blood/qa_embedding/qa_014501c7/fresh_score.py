"""Score only the late synthetic public controls. Generate approved input-only examples."""
import json,sys,collections
from pathlib import Path
n=Path(sys.argv[1])
data=json.loads((n/'fresh.json').read_bytes())
assert data['binary']==Path(__file__).with_name('pins.txt').read_text().split()[0]
fixture=[]
results=[]
for group,r in data['groups'].items():
    rows=r['forward']['before']
    assert all(r[order][phase]==rows for order in ['forward','reverse'] for phase in ['before','after'])
    fixture.append(dict(tasks=r['tasks'],queries=[q['query'] for q in rows]))
    for q in rows:
        assert q['rc']==0 and q['cli']==q['direct']==q['pack']
        print(group,q['query'],'want',q['want'],'raw',q['raw'],'status',q['status'],'product',q['cli'])
    results+=rows
for layer in ('raw','cli','direct','pack'):
    c=collections.Counter()
    for r in results:
        want=r['want']
        hit=r['raw'][0][0] if layer=='raw' else r[layer]
        if want is None:
            c['reject' if hit is None else 'candidate' if layer=='raw' else 'false']+=1
        else:
            c['right' if want==hit else 'miss' if hit is None else 'wrong']+=1
    print(layer,dict(c))
(n/'public-fresh.json').write_text(json.dumps(fixture,indent=2)+'\n')
