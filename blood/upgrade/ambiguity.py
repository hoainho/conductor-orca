"""Independent synthetic collision and restart checks. No blind or external query data."""
from pathlib import Path
import sys,os,json,hashlib,re
sys.path.insert(0,str(Path(__file__).resolve().parent))
from outage import restartable,until
from run import Trial,digest,snapshot,row
from retrieval import raw

CASES={
    'hidden': (['private password fixture','secret token fixture'],'daily work'),
    'tie': (['Repair a cracked window','Repair a cracked window'],'repair broken window'),
    'unsupported': (['Tune the piano','Repair the bicycle chain'],'☂☏'),
    'english': (['Repair broken bicycle chains','Perform classical piano music'],'cycling repairs'),
    'vi': (['Trồng hoa hồng trong vườn','Vẽ tranh phong cảnh bằng màu nước'],'chăm sóc hoa'),
    'mix': (['Đặt vé xem opera tối nay','Nướng bánh chocolate trong lò'],'mua vé nghe nhạc')
}

def exercise(pg,kit,baseline=False):
    binary=kit/'libexec/conductor-memory'
    with restartable(pg,binary) as (n,proc,ok):
        t=Trial(n,binary,package=kit)
        data=dict(binary=digest(binary),before={},after={})
        tests=[]
        for name,(tasks,query) in CASES.items():
            for rev in (False,True):
                key=f'{name}-{int(rev)}'
                p=t.tmp/key
                t.old_install(t.main,p)
                mark=p/'.conductor-orca'
                ids=list(range(len(tasks)))
                for i in (reversed(ids) if rev else ids):
                    record=dict(row(70+i),dispatch=f'ctx_{i}',task=tasks[i],role='implement')
                    t.call(mark/'bin/ledger-append','-',native=False,offline=True,data=json.dumps(record))
                t.git('-C',t.main,'update-index','--force-write-index','--refresh')
                state=snapshot(mark/'state')
                # Map expected provenance by first appearance for this synthetic
                # test only. No query or expected answer enters the projection.
                path=mark/'state/orca-ledger.jsonl'
                original=path.read_bytes()
                ws=hashlib.sha256(os.fsencode(p)).hexdigest()
                try:
                    path.write_bytes(original.splitlines(keepends=True)[0])
                    t.call(t.cmd,'install','--target',p,'--upgrade-from',t.main)
                    first=raw(t,ws,'information')[0]['source_path']
                finally:path.write_bytes(original)
                installed=t.call(t.cmd,'install','--target',p,'--upgrade-from',t.main)
                assert installed['memory']['embedded']==2 and snapshot(mark/'state')==state
                ws=hashlib.sha256(os.fsencode(p)).hexdigest()
                docs=raw(t,ws,'information')
                assert len(docs)==2
                assert all('fixture' not in d['snippet'] and all(title not in d['snippet'] for title in tasks) for d in docs)
                wanted=next(d['source_path'] for d in docs if (d['source_path']==first)!=rev)
                tests.append((key,p,query,state,len({d['snippet'] for d in docs}),wanted))
        for phase in ('before','after'):
            if phase=='after':
                proc.stdin.write('pause\n');proc.stdin.flush()
                assert until(lambda:(n/'stopped').exists())
                proc.stdin.write('resume\n');proc.stdin.flush()
                assert until(ok)
            for key,p,query,state,distinct,wanted in tests:
                r=t.call(t.cmd,'plan','--target',p,'--recall',query,port=False,readonly=True)
                m=r['memory']
                hit=m['nearest']
                assert m['embedded']==m['indexed']==2 and snapshot(p/'.conductor-orca/state')==state
                # Project-path-independent suffix only. Never dump task text.
                data[phase][key]=dict(distinct=distinct,status=m.get('recall_status'),
                    source=hit['source'].split('/')[-1] if hit else None,
                    correct=(hit['source']==wanted) if hit and key.split('-')[0] in ('english','vi','mix') else None,
                    cosine=hit['cosine'] if hit else None)
        if not baseline:
            assert data['before']==data['after']
            for name in CASES:
                a,b=[data['before'][f'{name}-{i}'] for i in range(2)]
                assert a==b,(name,a,b)
                if name in ('hidden','tie','unsupported'):
                    assert a['source'] is None and a['status'] in ('ambiguous','unsupported','no_informative_match')
                else:assert a['distinct']==2 and a['correct'] is True
        return data
if __name__=='__main__':
    print(json.dumps(exercise(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3:]==['--baseline']),indent=2))
