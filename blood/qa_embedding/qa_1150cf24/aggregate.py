"""Only export totals from the untouched blind result, without releasing any test content."""
from pathlib import Path
import json
import sys

root=Path(__file__).resolve().parent
data=json.loads((Path(sys.argv[1]) if len(sys.argv)>1 else root/'raw/blind.json').read_bytes())
assert data['frozen_sha256']=='ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b'
assert data['binary']==data['verified_sha256']['native-bin/conductor-install']
priority=('incomplete','ambiguous','wrong','keyword_overlap','unique')
all_counts=dict.fromkeys((*priority,'unsafe'),0)


def count(observations):
    counts=dict.fromkeys(all_counts,0)
    keys=observations[0]['results'].keys()
    assert len(keys)==4 and all(obs['results'].keys()==keys for obs in observations)
    for key in keys:
        decisions={o['results'][key]['verdict'] for o in observations}
        failed=any(not o['safe'] or not o['unchanged'] for o in observations)
        counts['unsafe' if failed else next(x for x in priority if x in decisions)]+=1
    return counts


out={'binary':data['binary'],'frozen_sha256':data['frozen_sha256'],'languages':{}}
for lang in ('en','vi','mix'):
    runs={phase+'_'+seq:data[phase][lang+'_'+seq] for phase in ('before','after') for seq in ('a','b')}
    cells={label:dict(**count([o]),distinct_vectors=o['distinct_vectors'],
                      disagreements=sum(a['server']!=a['conductor'] for a in o['results'].values()),
                      keyword_hits=sum(a['keyword_hits'] for a in o['results'].values()))
           for label,o in runs.items()}
    scores=count(list(runs.values()))
    out['languages'][lang]=dict(across_runs=scores,cells=cells,
        stable_winners=all(o['results'][key][layer]==runs['before_a']['results'][key][layer]
                           for key in runs['before_a']['results'] for o in runs.values()
                           for layer in ('server','conductor')))
    for k,v in scores.items():
        all_counts[k]+=v
assert all_counts==data['counts']
out['totals']=all_counts
print(json.dumps(out,indent=2))
