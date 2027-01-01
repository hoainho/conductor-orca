"""Recalculate every paired p50 and p95 and the latency row from the raw observations."""
import json,sys,math
from pathlib import Path

def read(folder,stem):
    return json.loads((folder/(stem+'.json')).read_text())

def check(record,n):
    samples=record.get('raw_ms',record.get('ms'))
    assert len(samples)==n and all(math.isfinite(x) and x>0 for x in samples)
    return [sorted(samples)[math.ceil(n*p/100)-1] for p in (50,95)]

def main(folder):
    original=read(folder,'threeway')
    cases=original['cases']
    evidence=read(folder,'dispatch')
    memory=read(folder,'memory')
    assert len(cases)==14 and len(evidence['differences'])==19 and not any(evidence['differences'].values())
    assert memory['binary']==original['binary']
    cases['dispatch']=dict(evidence['timing'],candidate=evidence['timing']['public'])
    worst={}
    print('| Đường chạy | n mỗi bên | v9 | Blood | Bật bộ nhớ | Δ Blood − v9 | Δ Bật − v9 | Δ Bật − Blood |')
    print('|---|---:|---:|---:|---:|---:|---:|---:|')
    total=0
    for label,case in cases.items():
        n=201 if label=='pick' else 31
        total+=n
        row=[label,str(n)]
        fields=('v9','candidate','memory')
        columns=[]
        for key in fields:
            values=check(case[key],n)
            assert values==[case[key]['p50'],case[key]['p95']]
            columns.append(values)
            row.append(' / '.join(f'{v:.2f}' for v in values))
            for q,v,base in zip(('p50','p95'),values,columns[0]):
                worst[key]=max(worst.get(key,(0,)),(v/base,label,q))
        for i,j in [(1,0),(2,0),(2,1)]:
            row.append(' / '.join(f'{v-base:+.2f}' for v,base in zip(columns[i],columns[j])))
        print('| '+row[0]+' | '+' | '.join(row[1:]).replace('.',',')+' |')
    print(f'\nTổng {total} mẫu mỗi bên. Tỷ lệ cực đại và điểm độ trễ theo PLAN.md\n')
    for name,(r,label,q) in worst.items():
        stars=1+sum(r<=x for x in [.8,1,1.1,1.25])
        print(f'* {name} {r:.6f} ({label}, {q}) → {stars}/5')
    print()
    for label in ('enqueue','through_recall'):
        record=memory['timing'][label]
        a,b=check(record,33)
        assert [a,b]==[record['p50'],record['p95']]
        print(f'* {label} (n = 33) {a:.2f} / {b:.2f} ms')
    assert len(memory['queries'])==11 and memory['mean_f1']==1
    for q in memory['queries']:
        assert len(q['expected'])==len(set(q['expected']))==len(q['returned'])==3
        assert set(q['expected'])==set(q['returned']) and q['f1']==1
    assert len(set(memory['isolation']))==21 and len(set(memory['workspaces']))==2

if __name__=='__main__':main(Path(sys.argv[1]))
