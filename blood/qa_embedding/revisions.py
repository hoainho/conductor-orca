"""Identify which layer loses intent, and separate replacement from event history."""
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from release import release
from cases import Project, record, lines, oracle, inventory
from server import persisted, vsearch, cosine, audit

VI = {1:'Hoàn tiền giao dịch', 2:'Khôi phục bản sao lưu'}
QUESTIONS = {'hoàn phí':1,'phục hồi dữ liệu':2}


def compare(p,ids,queries):
    result={}
    for q,want in queries.items():
        hits=vsearch(p,q,['conductor_summary'])
        code,lex=p.lab.request('/api/v1/search',dict(workspace=p.ws,scope='workspace',query=q,
            tags=['conductor_summary'],group_by='document',max_results=5,
            fields='source_path,workspace_hash,collection,tags,snippet'))
        assert code==200
        cli=p.call('plan','--recall',q,use_port=False)
        hit=cli['memory'].get('nearest') or {}
        result[q]=dict(expected=want,raw_vector_order=[ids[h['source_path']] for h in hits],
                       raw_scores=[h['score'] for h in hits],
                       raw_keyword_order=[ids[h['source_path']] for h in lex['results']],
                       conductor_rc=cli['rc'], conductor=ids.get(hit.get('source')),
                       conductor_text=hit.get('summary'))
    return result


def run(fx,pkg):
    report={'binary':pkg['native-bin/conductor-install']}
    def save(k,v):
        return record(report,k,v)
    with fx.initial():
        p=Project(fx,'vi')
        base=json.loads((p.fx/'ledger-record.json').read_text())
        for i,task in VI.items():
            p.append(dict(base,item=i,dispatch=f'vi-{i}',task=task))
        raw=p.ledger.read_bytes()
        assert {r['item']:r['task'] for r in map(json.loads,raw.splitlines())}==VI
        p.ledger.write_bytes(raw.splitlines(keepends=True)[0])
        save('first',p.call())
        ids={p.docs()[0]['source_path']:1}
        p.ledger.write_bytes(raw)
        save('both',p.call())
        assert p.ledger.read_bytes()==raw
        ids.update({r['source_path']:2 for r in p.docs() if r['source_path'] not in ids})
        assert len(ids)==2
        save('source_tasks',VI)
        save('stored_texts',{ids[r['source_path']]:r['content'] for r in p.docs()})
        vectors=oracle(fx,list(VI.values()))['vectors']
        save('raw_apple_cosine',cosine(*vectors.values()))
        save('vi_mapping',audit(p))
        save('vi_before',compare(p,ids,QUESTIONS))
        current=Project(fx,'current')
        file=current.state/'outcomes.jsonl'
        row=dict(kind='outcome',approved=True,topic='storage',fact='passed')
        lines(file,[row])
        save('passed',current.call())
        states={current.docs()[0]['source_path']:'obsolete-passed'}
        lines(file,[dict(row,fact='failed')])
        save('failed',current.call())
        states.update({r['source_path']:'current-failed' for r in current.docs()
                       if 'failed' in r['content']})
        probes={'storage':'current-failed','storage passed':'current-failed',
                'storage failed':'current-failed'}
        save('edit_inventory',audit(current))
        save('edit_before',compare(current,states,probes))
        history=Project(fx,'history')
        for event in ('run','update'):
            history.append(dict(base,run_id='1881c001-0000-4000-8000-000000000111',
                              event_type=event,outcome='pending',dispatch='life-cycle'))
        save('history_install',history.call())
    with fx.restart():
        save('vi_after',compare(p,ids,QUESTIONS))
        save('edit_after',compare(current,states,probes))
        save('active_status',current.call('plan','--status',use_port=False))
        save('history_status',history.call('plan','--status',use_port=False))
        save('history_inventory',inventory(history))
        save('history_texts',sorted(d['content'] for d in history.docs()))
    return report


if __name__=='__main__':
    with release() as (lab,pkg):
        report=run(lab,pkg)
    print(json.dumps(report,indent=2,ensure_ascii=False))
