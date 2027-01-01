"""Aggregate only. Public thresholds are compared to raw server leads, never to hidden CLI scores."""
from pathlib import Path
import sys,json
from collections import Counter
n=Path(sys.argv[1])
d=json.loads((n/'.sealed/blind.json').read_bytes())
assert d['binary']==Path(__file__).with_name('pins.txt').read_text().split()[0]
cells=[]
for phase in ('before','after'):
    for order in ('a','b'):
        c=Counter()
        for lang in ('en','vi','mix'):
            rows=d[phase][lang+'_'+order]['results']
            for k,r in rows.items():
                if r['conductor'] is not None:continue
                if k!=r['server']:
                    c['withheld incorrect winner']+=1
                    continue
                c['withheld correct winner']+=1
                c['raw lead below 0.08' if r['margin']<0.08 else 'raw lead at least 0.08']+=1
        cells.append(c)
assert all(c==cells[0] for c in cells)
print(dict(cells[0]))
