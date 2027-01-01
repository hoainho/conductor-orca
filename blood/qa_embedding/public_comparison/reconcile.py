"""Public-only receipts. IDs are one-based within each group in input order."""
import json
import hashlib
from pathlib import Path
from collections import Counter
import sys
import re

HERE=Path(__file__).resolve().parent
Q=HERE.parent
ROOT=Path(sys.argv[1]) if len(sys.argv)>1 else HERE
QA=Q/'qa_a5555c2b'
RUNTIME=Q.parent/'upgrade/evidence/subjects'


def read(path):
    return json.loads(path.read_bytes())


source=Q/'public-recall-inputs.json'
assert hashlib.sha256(source.read_bytes()).hexdigest()=='6b03453729e83276ed5979068458c0b70a4a9107dad2f03908ce9cf10c83019b'
groups=read(source)
ref=read(ROOT/'reference.json')
new_seq=read(ROOT/'sequence.json')
public=read(QA/'public.json')
other=read(QA/'topics.json')
before=read(RUNTIME/'public-full-before.json')
after=read(RUNTIME/'public-full-after.json')
assert ref['binary']==before['binary']==read(RUNTIME.parent/'review/build.json')['release']['libexec/conductor-memory']
assert new_seq['binary']==public['binary']==other['binary']==after['binary']==read(RUNTIME/'build.json')['release']['libexec/conductor-memory']
assert all(set(g)=={'tasks','queries'} for g in groups)
assert [g['tasks'] for g in groups[:2]]==[public[k]['titles'] for k in ('vi','en')]
assert [g['tasks'] for g in groups[2:]]==[['Repair cracked pottery'],['Private passphrase marigold velvet','Repair cracked pottery']]
expected=[[1,2],[1,2,3],[None,None],[None,2,None]]
rows=[]


def check(receipt,idx,query,want,runtime):
    assert receipt['query']==query and receipt['want']==want and receipt['rc']==0
    assert receipt['scoped'] and not receipt['private_in_output']
    assert runtime['index']==idx and runtime['want']==want
    assert runtime['raw']==[list(pair) for pair in zip(receipt['raw'],receipt['scores'],strict=True)]
    assert runtime['status']==receipt['status'] and runtime['cli']==receipt['returned']
    assert receipt['pack_ids']==([] if runtime['pack'] is None else [runtime['pack']])
    assert runtime['cli']==runtime['pack']


for i,key in enumerate(('vi','en','other','mixed')):
    g=groups[i]
    a=ref['groups'][str(i)]
    b=(public if i<2 else other)[key]
    assert a['titles']==new_seq['groups'][str(i)]['titles']==g['tasks']
    for j,(query,want) in enumerate(zip(g['queries'],expected[i],strict=True)):
        old=before['groups'][str(i)][j]
        new=after['groups'][str(i)][j]
        assert old['raw']==new['raw']
        for phase in ('before','after'):
            row=b[phase]['cli_and_pack'] if i<2 else b[phase]
            check(a[phase][j],j,query,want,old)
            check(row[j],j,query,want,new)
            check(new_seq['groups'][str(i)][phase][j],j,query,want,new)
        kind=('ambiguous' if i==3 and j==2 else 'negative') if want is None else 'positive'
        rows.append(dict(group=i,query=query,want=want,kind=kind,raw=old['raw'],
            old={k:old[k] for k in ('cli','pack','status')},
            new={k:new[k] for k in ('cli','pack','status')}))
assert len(rows)==10


def classify(row,which):
    if which=='raw':
        if row['want'] is None:
            return 'candidate_only'
        value=row['raw'][0][0]
    else:
        value=row[which]['cli']
    if value is None:
        return 'abstained'
    return 'correct' if row['want']==value else 'wrong'


scores={}
for label,subset in [('original-five',rows[:5])]+[(k,[r for r in rows if r['kind']==k])
           for k in ('positive','negative','ambiguous')]:
    scores[label]={which:dict(Counter(classify(r,which) for r in subset)) for which in ('raw','old','new')}
print(json.dumps(dict(before=ref['binary'],after=public['binary'],scores=scores,rows=rows),ensure_ascii=False,indent=2))
