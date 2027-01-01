"""Unconfirmed public ledger rows and fully mapped rows with a stale generation."""
from helpers import main,call,server,snapshot
from controls import populate
from boundaries import assess
import json


def add(p,n,task,path=None):
    row=json.loads(p.ledger.read_bytes().splitlines()[0])
    row.update(task=task,item=n,dispatch=f'independent-row-{n}')
    if path:
        row['worktree_path']=str(path)
    with p.ledger.open('a') as f:
        f.write(json.dumps(row)+'\n')


def observe(p,docs,q):
    before=snapshot(p.base),server.persisted(p)
    r=call(p,'plan','--recall',q,port=False)
    v=call(p,'verify',port=False)
    s=call(p,'plan','--status',port=False)
    m=r.get('memory',{})
    nearest=m.get('nearest')
    match=[k for k,row in docs.items() if nearest and row['source_path'].endswith('/'+nearest['key'])
           and nearest['summary']==row['content'] and nearest['scoped'] and nearest['trusted'] is False]
    packs=assess(p,q,docs)
    return dict(recall=r['rc'],verify=v['rc'],status=s['rc'],hit=match,has_hit=bool(nearest),
        reason=m.get('recall_status'),error=r.get('error'),docs=len(before[1]),
        mappings=sum(bool(d['mapping']) for d in before[1]),
        unchanged=before==(snapshot(p.base),server.persisted(p)),**packs)


def run(fx):
    data={}
    initial='Deliver morning newspapers'
    q='Tune an acoustic guitar'
    with fx.initial():
        p,_=populate(fx,'confirmation',[initial])
        first,=server.persisted(p)
        docs={'old':first}
        receipt=p.base/'.blood-sources'
        saved=receipt.read_bytes()
        data['original']=observe(p,docs,initial)
        add(p,25,q)
        data['pending_new']=observe(p,docs,q)
        data['pending_old']=observe(p,docs,initial)
        assert call(p,'install')['rc']==0
        second,=[r for r in server.persisted(p) if r['source_path']!=first['source_path']]
        docs['new']=second
        current=receipt.read_bytes()
        assert current!=saved
        receipt.write_bytes(saved)
        data['stale_new']=observe(p,docs,q)
        data['stale_old']=observe(p,docs,initial)
    with fx.restart():
        data['stale_restarted']=observe(p,docs,q)
        data['confirm']=call(p,'install')
        data['restored_receipt']=current==receipt.read_bytes()
        data['confirmed']=observe(p,docs,q)
        data['confirmed_old']=observe(p,docs,initial)
    with fx.restart():
        data['confirmed_restarted']=observe(p,docs,q)
        data['audit']=server.audit(p)
    return data


if __name__=='__main__':
    main(run)
