"""Aggregate-only sealed comparison. Original per-item outputs stay private."""
from pathlib import Path
import json,sys
from collections import Counter
b=Path(sys.argv[1])
a=b.parent/'qa_df885a5e'
def read(path):return json.loads(path.read_bytes())
def collect(root):
    data=read(root/'.sealed/blind.json')
    assert data['binary']==read(root/'provenance.json')['release']['executable_sha256']
    assert data['frozen_sha256']=='ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b'
    totals=read(root/'blind-aggregate.json')
    print(root.name,'original',totals['original_counts'])
    for pack in ('pack','direct_blind'):
        if not (root/(pack+'.json')).exists():continue
        d=read(root/(pack+'.json'))
        assert d['binary']==data['binary'] and d['digest']==data['frozen_sha256']
        cells=[]
        for phase in ('before','after'):
            for order in 'ab':
                sets=[d['phases'][phase][lang+'_'+order] for lang in ('en','vi','mix')]
                cells.append(sets)
        print(pack,'per language en/vi/mix first cell',cells[0],'all cells same',all(c==cells[0] for c in cells))
        print(pack,'over 48',dict(sum((Counter(x) for c in cells for x in c),Counter())))
    return data
old,new=collect(a),collect(b)
for phase in ('before','after'):
    for order in 'ab':
        transitions=Counter()
        raw=Counter()
        for lang in ('en','vi','mix'):
            label=lang+'_'+order
            for key,r in new[phase][label]['results'].items():
                prior=old[phase][label]['results'][key]
                def cat(v):return 'abstain' if v['conductor'] is None else 'right' if v['conductor']==key else 'wrong'
                raw['unchanged' if (prior['server'],prior['margin'])==(r['server'],r['margin']) else 'changed']+=1
                transitions[cat(prior)+' to '+cat(r)]+=1
        print(phase,order,'rank and margin',dict(raw),'CLI',dict(transitions))
