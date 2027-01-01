"""Actual main-generated ledger exceeding the former metadata read cap."""
import json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,digest,snapshot
from controls import proof
from outage import until

def exercise(n,kit,pg,baseline):
    t=Trial(n,kit/'libexec/conductor-memory',package=kit)
    p=t.tmp/'large'
    t.old_install(t.main,p)
    t.git('-C',t.main,'update-index','--force-write-index','--refresh')
    mark=p/'.conductor-orca'
    ledger=mark/'state/orca-ledger.jsonl'
    writer=mark/'bin/ledger-append'
    up=['--upgrade-from',t.main]
    def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
    title='Maintain a hillside vineyard'
    for i,task in enumerate(['x'*1049000,title,'private fixture']):
        t.call(writer,'-',native=False,data=json.dumps(dict(row(i+40),task=task)))
    orig=ledger.read_bytes()
    assert len(orig)>1048576 and len(orig.splitlines())==3
    meta=ledger.stat()
    before=snapshot(p)
    result=dict(binary=digest(kit/'libexec/conductor-memory'),size=len(orig),digest=digest(ledger),rows=3)
    def same_start():
        assert ledger.stat().st_ino==meta.st_ino and ledger.stat().st_mode==meta.st_mode
        assert ledger.read_bytes().startswith(orig)
    if baseline:
        for op in ('plan','install'):
            assert act(op,*up,code=2)['verdict']=='refused'
            assert snapshot(p)==before
        return dict(result,initial=[2,2])
    # No newline and broken JSON after valid rows. No snapshot or document
    # may be created by a rejected plan or by direct install.
    with ledger.open('ab') as f:f.write(b'{"task":')
    damaged=snapshot(p)
    for op in ('plan','install'):
        err=act(op,*up,code=2)
        assert 'restore' in err['error'].lower() and snapshot(p)==damaged
    assert proof(t,n,p,pg)==[0,0,0,0]
    ledger.write_bytes(orig)
    assert act('plan',*up,readonly=True)['memory']['eligible']==3
    assert snapshot(p)==before
    m=act('install',*up)['memory']
    assert m['embedded']==3 and m['pending']==0 and ledger.read_bytes()==orig
    same_start()
    result['initial']=proof(t,n,p,pg)
    hit=act('plan','--recall',title)['memory']['nearest']
    assert hit and 'vineyard' in hit['summary']
    assert act('verify')['verdict']=='pass'
    assert act('install','--rollback-to',t.main,offline=True)['verdict']=='rolled_back'
    assert t.call(t.main/'bin/conductor-install','verify','--target',p,native=False,offline=True)['verdict']=='pass'
    t.call(writer,'-',native=False,data=json.dumps(row(59)))
    extra=ledger.read_bytes()
    assert act('install',*up)['memory']['embedded']==4 and ledger.read_bytes()==extra
    result['reupgrade']=proof(t,n,p,pg)
    t.call(writer,'-',data=json.dumps(row(60)))
    assert until(lambda:len(list((mark/'.blood-index').glob('?'*64)))==5,35),proof(t,n,p,pg)
    assert until(lambda:act('plan','--status',readonly=True,code=(0,1,2)).get('memory',{}).get('embedded')==5,30)
    same_start()
    assert ledger.read_bytes().startswith(extra) and len(ledger.read_bytes().splitlines())==5
    assert act('verify')['verdict']=='pass'
    assert act('plan','--recall',title)['memory']['nearest']==hit
    return dict(result,malformed=[2,2],prefix_unchanged=True,recall=True,final=proof(t,n,p,pg),
                final_bytes=ledger.stat().st_size,final_rows=5)
if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:4]),sys.argv[4:]==['--baseline']),indent=2))
