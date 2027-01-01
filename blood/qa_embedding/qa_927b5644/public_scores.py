"""Compare original public checks in both orders and each restart phase."""
from collections import Counter,defaultdict
import json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
B='927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b'
N=Path(sys.argv[1])
P=Path(__file__).resolve().parents[1]/'qa_6d792a5b'
groups=[['Vietnamese']*2,['English']*3,['unrelated']*2,['unrelated','direct','ambiguous'],
        ['exclusion']*2,['exclusion']*2,['absent exclusion','exclusion'],['exclusion']*2]
def compare(folder,name,pin):
    data=json.loads((folder/(name+'.json')).read_text())
    assert data['binary']==pin
    print(name,pin)
    results=data['results']
    rows={}
    for tag in ('forward','reverse'):
        for phase in ('before','after'):
            seq=[]
            for i in range(len(results)//2):
                item=results[tag+str(i)]
                for j,r in enumerate(item[phase]):
                    raw=r['raw']
                    assert r['rc']==0
                    winner=raw[0][0] if raw else None
                    if len(raw)>1 and raw[0][1]-raw[1][1]<=1e-6:winner='tie'
                    group=groups[i][j] if name=='public' else item['topic']
                    seq.append((group,r['query'],r['want'],winner,r['cli'],r['pack'],r['status']))
            rows[tag+'_'+phase]=seq
    base=rows['forward_before']
    print('Winner and status invariant',all(seq==base for seq in rows.values()))
    for label,seq in rows.items():
        if label!='forward_before' and seq==base:continue
        print(label,'category | query | expected | raw | CLI | pack | status')
        table=defaultdict(lambda:[Counter(),Counter(),Counter()])
        for row in seq:
            print(' | '.join(map(str,row)))
            group,q,want,*outcomes,status=row
            for layer,hit in enumerate(outcomes):
                result=('tie' if hit=='tie' else 'abstain' if hit is None else 'correct' if want==hit
                        else 'wrong' if want is not None else 'candidate' if layer==0 else 'false')
                for k in (group,'positives' if want else 'negatives'):
                    table[k][layer][result]+=1
        for k,v in table.items():print(k,*map(dict,v))
    return rows
old=compare(P,'public','6d792a5b10b8d22dba3d781f64bf246581902037e2f18ac2a18fa2160b4abe67')
new=compare(N,'public',B)
for label in old:
    assert len(old[label])==len(new[label])==18 and all(a[:3]==b[:3] for a,b in zip(old[label],new[label]))
print('raw winners changed',sum(a[3]!=b[3] for k in old for a,b in zip(old[k],new[k])))
compare(N,'extra',B)
