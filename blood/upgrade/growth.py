"""Exercise both actual historical installers at the import and append boundaries."""
import json,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,row,digest,snapshot
from controls import proof
from note_cases import reject
from outage import until

def exercise(n,k,b,baseline,scale,batch):
    t=Trial(n,k/'libexec/conductor-memory',package=k)
    data=dict(binary=digest(k/'libexec/conductor-memory'))
    for pin,path in [('main',t.main),('v9',t.old)]:
        p=t.tmp/pin
        t.old_install(path,p)
        t.git('-C',path,'update-index','--force-write-index','--refresh')
        mark=p/'.conductor-orca'
        writer=mark/'bin/ledger-append'
        ledger=mark/'state/orca-ledger.jsonl'
        t.call(writer,'-',native=False,data=json.dumps(row(100)))
        original=ledger.read_bytes().rstrip(b'\n')
        def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
        def ready():
            m=act('plan','--status',readonly=True,code=(0,1,2))
            return m['verdict']=='ready'
        opts=['--upgrade-from',path]
        rec=data[pin]={}
        if batch:
            title='Measure the drift of ocean currents'
            initial=original+b'\n'+b''.join((json.dumps(dict(row(i),task=title if i==630 else 'private fixture'))+'\n').encode() for i in range(101,740))
            ledger.write_bytes(initial)
            if baseline:
                first=act('install',*opts,code=3)
                m=first['memory']
                rec['batch1']=[m[key] for key in ('embedded','deferred','pending')]
                assert rec['batch1']==[512,128,128] and 'repeat' in first['error']
                assert ledger.read_bytes()==initial and not (mark/'.blood-sources').exists()
                assert proof(t,n,p,b)[:3]==[512,0,512]
                continue
            first=act('install',*opts)
            m=first['memory']
            rec['automatic']=[m[key] for key in ('embedded','new_documents','new_vectors','deferred','pending')]
            assert first['verdict']=='installed' and rec['automatic']==[640,640,640,0,0]
            assert ledger.read_bytes()==initial and proof(t,n,p,b)[:3]==[640,0,640]
            again=act('install',*opts)
            assert again['verdict']=='unchanged' and all(again['memory'][k]==0 for k in ('new_documents','new_vectors','pending'))
            receipt=(mark/'.blood-sources').read_bytes()
            rec.update(receipt_bytes=len(receipt),parts=len(receipt.splitlines()),proof=proof(t,n,p,b))
            assert len(receipt.splitlines())==644 and len(receipt)<1048576
            assert act('plan','--recall',title)['memory']['selected_verified']
            assert act('verify')['verdict']=='pass'
            act('install','--rollback-to',path,offline=True)
            assert ledger.read_bytes()==initial
            assert act('install',*opts)['memory']['new_vectors']==0
            assert ledger.read_bytes()==initial
        elif scale:
            title='Repair a damaged telescope'
            ledger.write_bytes(original+b'\n'+b''.join((json.dumps(dict(row(i),task=title if i==160 else 'private fixture'))+'\n').encode() for i in range(101,612)))
            initial=ledger.read_bytes()
            rec['initial']=act('install',*opts)['memory']['embedded']
            assert rec['initial']==512 and initial==ledger.read_bytes()
            rec['initial_ms']=t.ms
            t.call(writer,'-',data=json.dumps(row(612)))
            saved=ledger.read_bytes()
            assert saved.startswith(initial) and len(saved.splitlines())==513
            if baseline:
                time.sleep(1)
                for op,args in [('plan',['--status']),('plan',['--recall',title]),('install',opts)]:
                    v=act(op,*args,code=2)
                    assert '512' in str(v)
                rec.update(append=0,rows=513,retry=2,recall=2,status=2)
                assert saved==ledger.read_bytes()
                continue
            assert until(ready,45)
            for size in (513,640):
                if size>513:
                    with ledger.open('ab') as f:
                        for i in range(613,size+100):f.write((json.dumps(row(i))+'\n').encode())
                    saved=ledger.read_bytes()
                    assert act('install',*opts)['memory']['embedded']==size
                assert saved==ledger.read_bytes()
                m=act('plan','--recall',title,readonly=True)['memory']
                assert m['selected_verified'] and m['nearest'] and m['server_check']=='selected_only'
                rec[str(size)]=dict(recall_ms=t.ms,proof=proof(t,n,p,b))
                assert act('verify')['verdict']=='pass'
                rec[str(size)]['verify_ms']=t.ms
                assert act('install',*opts)['memory']['new_vectors']==0
                assert rec[str(size)]['proof'][:3]==[size,0,size]
            witness=mark/'.blood-sources'
            before=witness.read_bytes()
            damaged=saved.splitlines(keepends=True)
            ledger.write_bytes(b''.join(damaged[:-1]))
            current=snapshot(p)
            act('install',*opts,code=2)
            act('verify',code=1)
            act('plan','--recall',title,code=2)
            assert snapshot(p)==current and before==witness.read_bytes()
            ledger.write_bytes(saved)
            assert act('verify')['verdict']=='pass'
            rec['missing_last_source']='refused'
        else:
            for count in (8190,8191,8192):
                for lf in (False,True):
                    val=b'\n'*count+original+b'\n'+json.dumps(row(123)).encode()+b'\n'*lf
                    ledger.write_bytes(val)
                    before=snapshot(p)
                    code=2 if baseline and count+1+lf>8192 else 0
                    act('plan',*opts,readonly=True,code=code)
                    assert before==snapshot(p)
                    rec[f'blank{count}_lf{int(lf)}']=code
                    if count==8191:
                        act('install',*opts,code=code)
                        assert ledger.read_bytes()==val
                        if code==0:
                            if baseline:
                                t.call(writer,'-',data=json.dumps(row(150)))
                                time.sleep(.8)
                                act('plan','--status',code=2)
                                rec['append_breaks_status']=True
                            act('install','--rollback-to',path,offline=True)
            if baseline:continue
            last=json.dumps(row(150)).encode()
            for count in (8192,8193,8194):
                for lf in (False,True):
                    # True duplicate events test the raw record limit independently of vector count.
                    val=(original+b'\n')*(count-3)+last+b'\n'+json.dumps(row(150)).encode()+b'\n'+json.dumps(row(123)).encode()+b'\n'*lf
                    ledger.write_bytes(val)
                    code=2 if count>8193 else 0
                    before=snapshot(p)
                    act('plan',*opts,readonly=True,code=code)
                    assert before==snapshot(p)
                    act('install',*opts,code=code)
                    assert ledger.read_bytes()==val
                    rec[f'rows{count}_lf{int(lf)}']=code
                    if code:
                        assert before==snapshot(p)
                        continue
                    if count<8193:
                        t.call(writer,'-',data=json.dumps(row(150)))
                        assert until(ready,30)
                        last=ledger.read_bytes().splitlines()[-1]
                    saved=ledger.read_bytes()
                    reject(t,writer,row(151),'8193')
                    assert ledger.read_bytes()==saved and len(saved.splitlines())==8193
                    assert act('verify')['verdict']=='pass'
                    assert act('install',*opts)['memory']['pending']==0
                    # Simulate an independent historical writer exceeding
                    # the capacity. Every operation gives the same safe advice.
                    ledger.write_bytes(saved+b'\n'+original+b'\n'*lf)
                    before=snapshot(p)
                    for op,args,code in [('plan',opts,2),('plan',['--status'],2),('verify',[],1),
                                         ('install',[],2),('install',opts,2)]:
                        v=act(op,*args,code=code)
                        assert '8193' in str(v) and 'Do not truncate' in str(v) and snapshot(p)==before
                    act('install','--rollback-to',path,offline=True)
                    assert ledger.read_bytes()==saved+b'\n'+original+b'\n'*lf
                    rec['over_capacity_checks']=rec.get('over_capacity_checks',0)+5
    return data

if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:4]),'--baseline' in sys.argv,'--scale' in sys.argv,'--batch' in sys.argv),indent=2))
