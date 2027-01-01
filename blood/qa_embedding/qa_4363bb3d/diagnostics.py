"""Independent synthetic regressions. Does not import or read the held-out examples."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from targeted import release, setup, prepare, make, report, snapshot, BINARY, Project, server
from unavailable import LIMIT_IPC
from revisions import compare


def test(fx):
    results={'binary':BINARY}
    with fx.initial():
        p=make(fx,'opaque',['qzxvbnmkj qwrtypsdf','zxqvkjmn'])
        before=snapshot(p.state)
        report(results,'opaque_install',p.call())
        records=server.persisted(p)
        results['opaque_coverage']=server.audit(p)
        results['opaque_unique_values']=len({r['values'] for r in records})
        results['opaque_texts']=[r['content'] for r in records]
        results['opaque_original_preserved']=before==snapshot(p.state)
        q='disk space'
        results['opaque_scores']=[r['score'] for r in server.vsearch(p,q,['conductor_summary'])]
        report(results,'opaque_recall',p.call('plan','--recall',q,use_port=False))
        en=Project(fx,'intent-regression')
        base=json.loads((en.fx/'ledger-record.json').read_text())
        ids={}
        for i,(role,task) in enumerate([('implement','Pay a restaurant bill'),
                                       ('fix','Harvest fruit from orchard')],1):
            en.append(dict(base,item=i,role=role,dispatch=f'task-{i}',task=task,
                           run_id=f'1881c001-0000-4000-8000-{i:012d}'))
        lines=en.ledger.read_bytes().splitlines(keepends=True)
        for i in (1,2):
            en.ledger.write_bytes(b''.join(lines[:i]))
            result=en.call()
            assert result['rc']==0,result
            new,={r['source_path'] for r in en.docs()}-ids.keys()
            ids[new]=i
        probes={'payment reimbursement':1,'apple farming':2}
        results['english_before']=compare(en,ids,probes)
        report(results,'blocked_accented_query_en',en.call('plan','--recall','hoàn phí',
                                                       block=LIMIT_IPC,use_port=False))
        report(results,'control_en',en.call('plan','--recall','apple farming',
                                             block=LIMIT_IPC,use_port=False))
        vi=make(fx,'translation',['Hoàn tiền giao dịch'])
        report(results,'translation_control',vi.call())
        clean=snapshot(vi.base)
        for label,params in [('blocked_status',('plan','--status')),('blocked_verify',('verify',))]:
            report(results,label,vi.call(*params,block=LIMIT_IPC,use_port=False))
        results['translation_unchanged']=clean==snapshot(vi.base)
        t=make(fx,'mapping',['Book a train for vacation','Monitor disk storage'])
        assert t.call()['rc']==0
        original=snapshot(t.state)
        a,b=server.persisted(t)
        assert a['values']!=b['values'] and a['model']==b['model']
        # Deliberately misassign one mapping in the synthetic workspace only.
        assert fx.sql(f"update embeddings set vector_id={int(b['vector'])} where id='{a['mapping']}'")=='UPDATE 1'
    with fx.restart():
        results['english_after']=compare(en,ids,probes)
        results['wrong_vector_coverage']=server.audit(t)
        for label,params in [('wrong_status',('plan','--status')),('wrong_verify',('verify',)),
                             ('wrong_recall',('plan','--recall','train booking')),('wrong_retry',())]:
            report(results,label,t.call(*params,use_port=False))
        results['ledger_retained']=snapshot(t.state)==original
    return results


if __name__=='__main__':
    prepare()
    with release.release() as (fx,pkg):
        setup(fx)
        data=test(fx)
    assert not fx.root.exists()
    print(json.dumps(data,indent=2,ensure_ascii=False))
