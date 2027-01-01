"""Real pinned package, before/after a synthetic stored-model version mismatch."""
import http.client
import json
from pathlib import Path

from cases import FRAMEWORK_BLOCK, Project, snapshot, record
from revisions import compare
from server import persisted, audit, cosine

HERE=Path(__file__).resolve().parent


def provider(fx, model, text):
    # Address only the pinned recipe's already-verified loopback child.
    assert fx.provider.poll() is None
    conn=http.client.HTTPConnection('127.0.0.1',fx.provider_port,timeout=3)
    try:
        conn.request('POST','/api/embed',json.dumps(dict(model=model,input=[text])),
                     {'Content-Type':'application/json'})
        reply=conn.getresponse()
        if reply.status!=200:
            return []
        return json.loads(reply.read())['embeddings'][0]
    except http.client.RemoteDisconnected:
        return []
    finally:
        conn.close()


def evaluate(fx,lang,pairs):
    p=Project(fx,'test-'+lang)
    base=json.loads((p.fx/'ledger-record.json').read_text())
    for i in (3,1,4,2):
        p.append(dict(base,item=i,dispatch=f'fixture-{i}',task=pairs[i-1][0]))
    raw=p.ledger.read_bytes()
    lines=raw.splitlines(keepends=True)
    assert len(lines)==4
    ids={}
    # Discover provenance by first appearance. No ID, tag or expected term enters a query.
    for n in range(1,5):
        p.ledger.write_bytes(b''.join(lines[:n]))
        result=p.call()
        if result['rc']!=0:
            p.ledger.write_bytes(raw)
            return p,dict(status='incomplete',rc=result['rc'],preserved=p.ledger.read_bytes()==raw)
        added={d['source_path'] for d in p.docs()}-ids.keys()
        assert len(added)==1
        ids[added.pop()]=json.loads(lines[n-1])['item']
    assert raw==p.ledger.read_bytes()
    details=compare(p,ids,{pair[1]:i for i,pair in enumerate(pairs,1)})
    unique=0
    for r in details.values():
        scores=r['raw_scores']
        ok=len(scores)==4 and scores[0]-scores[1]>1e-6
        if ok and r['raw_vector_order'][0]==r['expected']==r['conductor'] and not r['raw_keyword_order']:
            unique+=1
    return p,dict(status='ran',preserved=True,install=result['memory'],coverage=audit(p),
                  scoped_keyword_free_top_hits=unique,queries=details,
                  texts={ids[d['source_path']]:d['content'] for d in p.docs()})


def run(fx,pkg):
    data=dict(binary=pkg['native-bin/conductor-install'])
    with fx.initial():
        prompts=json.loads((HERE/'prompts.json').read_text())
        for lang in ('vi','mix','en'):
            _,data[lang]=evaluate(fx,lang,prompts[lang])
        p=Project(fx,'model')
        base=json.loads((p.fx/'ledger-record.json').read_text())
        p.append(dict(base,item=1,task='Confirm payment for monthly subscription'))
        original=snapshot(p.base)
        record(data,'missing_model',p.call(block=FRAMEWORK_BLOCK))
        data['no_change_on_denial']=snapshot(p.base)==original and not p.docs()
        record(data,'normal',p.call())
        before=snapshot(p.state)
        row=persisted(p)[0]
        assert row['model']=='apple-en-512-r1'
        query=provider(fx,row['model'],row['content'])
        incompatible=provider(fx,'apple-en-512-r2',row['content'])
        stored=json.loads(row['values'])
        data['provider']=dict(model=row['model'],dimensions=len(query),
            cosine=cosine(query,stored),wrong_revision_returned_vector=bool(incompatible))
        # Metadata-only mismatch in one disposable DB. Vector values remain unchanged.
        vid=int(row['vector'])
        assert fx.sql(f"update embedding_vectors set model='fixture-obsolete-r0' where id={vid}")=='UPDATE 1'
    with fx.restart():
        data['observed_model']=persisted(p)[0]['model']
        record(data,'changed_status',p.call('plan','--status',use_port=False))
        record(data,'changed_recall',p.call('plan','--recall','invoice',use_port=False))
        record(data,'changed_verify',p.call('verify',use_port=False))
        record(data,'changed_install',p.call(use_port=False))
        data['after_install_model']=persisted(p)[0]['model']
        data['source_preserved']=snapshot(p.state)==before
    return data
