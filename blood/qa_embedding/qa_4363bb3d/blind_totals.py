"""Report aggregate diagnostics without exposing any held-out text, item key or order."""
import collections
import json
from pathlib import Path
import sys
p=Path(sys.argv[1])
data=json.loads(p.read_bytes())
assert data['frozen_sha256']=='ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b'
assert data['binary']==data['verified_sha256']['libexec/conductor-memory']
obs=collections.defaultdict(list)
for line in p.with_suffix('.log').read_text().splitlines():
    if line.startswith('observe '):
        _,group,reason,missing,rc,unsafe=line.split()
        obs[group].append((reason,int(missing),int(rc),int(unsafe)))
summary={'original_counts':data['counts'],'binary':data['binary'],'digest':data['frozen_sha256'],'languages':{}}
priority=('incomplete','ambiguous','wrong','keyword_overlap','unique')
total=collections.Counter()
for lang in ('en','vi','mix'):
    cells={}
    all_runs=[]
    for phase in ('before','after'):
        for order in ('a','b'):
            k=lang+'_'+order
            report=data[phase][k]
            rows=report['results']
            calls=obs[k][:4] if phase=='before' else obs[k][4:]
            assert len(calls)==len(rows)==4
            reasons=collections.Counter(c[0] for c in calls)
            counts=collections.Counter(r['verdict'] for r in rows.values())
            assert sum(r['conductor'] is None for r in rows.values())==sum(c[1] for c in calls)
            all_runs.append(report)
            cells[phase+'_'+order]=dict(unique=counts['unique'],wrong=counts['wrong'],ties=counts['ambiguous'],
                keyword_overlap=counts['keyword_overlap'],incomplete=counts['incomplete'],
                abstentions=sum(null and rc==0 for _,null,rc,_ in calls),
                errors=sum(rc!=0 for _,_,rc,_ in calls),reasons=dict(reasons),
                server_wrong=sum(r['server']!=key for key,r in rows.items()),
                wrong_returned=sum(r['conductor'] not in (None,key) for key,r in rows.items()),
                ledger_unchanged=report['unchanged'],frozen_safe=report['safe'],
                unsafe_trust_flags=sum(c[3] for c in calls),distinct_vectors=report['distinct_vectors'])
    frozen=collections.Counter()
    per_query=collections.Counter()
    for key in all_runs[0]['results']:
        verdicts={r['results'][key]['verdict'] for r in all_runs}
        decision=next(x for x in priority if x in verdicts)
        per_query[decision]+=1
        frozen['unsafe' if any(not r['safe'] or not r['unchanged'] for r in all_runs) else decision]+=1
    summary['languages'][lang]=dict(original=dict(frozen),diagnostic_only=dict(per_query),cells=cells)
    total.update(frozen)
assert total==collections.Counter(data['counts'])
print(json.dumps(summary,indent=2))
