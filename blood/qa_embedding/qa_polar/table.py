"""Build aggregate comparison tables from scored public receipts."""
from pathlib import Path
import json,sys
t=Path(__file__).resolve().parent
def read(path):return json.loads(path.read_bytes())
a=read(t/'baseline.json')|read(t.parent/'qa_polar_reference/counts.json')
b=read(t.parent/'qa_f9f69e1a/counts.json')
c=read(t.parent/'qa_df885a5e/counts.json')
allrows=[a,b,c]
if len(sys.argv)>1:allrows.append(read(Path(sys.argv[1])/'counts.json'))
names=['Original 18','Explicit 7','Fresh 12','Expanded 31','Public 17','Negatives 17','Typed 25','Formats 19','Additional 22','Omissions 18','Paraphrases 4','Actions 51','Plain 21','With omission 21','Related 9','Plain wrong actions 6','Plain competing 6','Plain paraphrases 3','Conditional wrong actions 6','Conditional competing 6','Conditional paraphrases 3','Headings 14']
assert len(a)==len(names) and all(x.keys()==a.keys() for x in allrows)
for key in ['raw','cli','direct','pack']:
    print('### '+dict(raw='Raw vector winners',cli='CLI',direct='Direct context',pack='Installed context')[key]+'\n')
    print('Each cell lists positive hits, wrong IDs, positive misses, correct refusals and negative matches. For raw search the last value is a candidate, with no product acceptance implied.\n')
    print('| Input | 32cf07a1 | e6e4d903 | 8e660fea |'+(' fa0b47c9 |' if len(allrows)>3 else ''))
    print('|---|'+'---:|'*len(allrows))
    for name,k in zip(names,a):
        def field(x):
            assert x.get('tie',0)==0
            return ' / '.join(str(x.get(z,0)) for z in ['hit','wrong','miss','reject','candidate' if key=='raw' else 'false'])
        print('|',name,'|',' | '.join(field(data[k][key]) for data in allrows),'|')
    print()
