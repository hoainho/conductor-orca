"""Summarize by language only. No held-out text, order, IDs or per-item traces."""
from collections import Counter
import json,sys,re
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
B='537dfb382e18d3880a7c424e3c9bda732834823a0db3724f420403782d9a2581'
out=Path(sys.argv[1])
raw=out/'.sealed'
blind=json.loads((raw/'blind.json').read_bytes())
agg=json.loads((out/'blind-aggregate.json').read_bytes())
pack=json.loads((out/'pack.json').read_bytes())
assert blind['binary']==pack['binary']==agg['binary']==B
assert blind['frozen_sha256']==agg['digest']==pack['digest']=='ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b'
print('original scorer',agg['original_counts'],'passed',blind['passed'])
def classify(k,got):
    return 'abstain' if got is None else 'correct' if got==k else 'wrong'
safety=re.findall(r'^safety [a-z_]+ (True|False)$',(raw/'blind.log').read_text(),re.M)
hits=0
for lang in ('en','vi','mix'):
    cells=[]
    detail=[]
    for phase in ('before','after'):
        for order in ('a','b'):
            k=lang+'_'+order
            sample=blind[phase][k]
            assert sample['unchanged'] and sample['distinct_vectors']==4
            server,cli=Counter(),Counter()
            comparisons={}
            for key,r in sample['results'].items():
                assert r['margin'] is not None and not r['keyword_hits']
                server['tie' if r['margin']<=1e-6 else classify(key,r['server'])]+=1
                cli[classify(key,r['conductor'])]+=1
                hits+=int(r['conductor'] is not None)
                comparisons[key]=(r['server'],r['conductor'],r['verdict'])
            assert agg['languages'][lang]['cells'][phase+'_'+order]['errors']==0
            cells.append((dict(server),dict(cli),pack['phases'][phase][k]))
            detail.append(comparisons)
    assert all(d==detail[0] for d in detail)
    print("identical pack counts",all(cell==cells[0] for cell in cells),"pack counts before a,b after a,b",[v[2] for v in cells])
    print(lang,'raw',cells[0][0],'CLI',cells[0][1],'first pack cell only',cells[0][2],
          'per-query scorer diagnostic',agg['languages'][lang]['diagnostic_only'])
assert len(safety)==hits
print('CLI returned',hits,'across four observations, verified',safety.count('True'),'unsafe',safety.count('False'))
