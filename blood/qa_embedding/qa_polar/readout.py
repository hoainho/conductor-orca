from pathlib import Path
import sys,json,collections
q=Path(__file__).resolve().parent.parent
def load(d):return json.loads((d/'counts.json').read_bytes())
prior=load(q/'qa_polar_reference')
root=Path(sys.argv[1])
for d in [q/'qa_014501c7',q/'qa_f9f69e1a',q/'qa_df885a5e']:
    if not (d/'counts.json').exists() and d.name!='qa_014501c7':continue
    suite=load(d) if d.name!='qa_014501c7' else json.loads((q/'qa_polar/baseline.json').read_bytes())|prior
    print(d.name)
    for k,c in suite.items():
        def row(x):
            return '/'.join(str(x.get(field,0)) for field in ['hit','wrong','miss','reject','false','candidate','tie'])
        print(k,*(row(c[key]) for key in ['raw','cli','direct','pack']),c['pack']['gains'],c['pack']['losses'])
