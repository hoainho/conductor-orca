"""Queue-enabled release. Confirm every synthetic chunk in SQL and via the HTTP vector API."""
import json
import math
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cases import (Project, legacy_rows, typed_rows, inventory, oracle, record, snapshot,
                   validate_vectors, search, QUERIES, MARKER, index_files, lines)
from events import events
from isolated import BRAIN_SHA
from release import release


def persisted(p):
    # The embedding store may deduplicate equal text across many chunk IDs.
    # Require a distinct workspace-matching mapping for each chunk.
    query = f"""select coalesce(json_agg(t),'[]') from (
        select d.id as doc,d.source_path,d.content,c.id as chunk,c.embed_status,
               e.id as mapping,v.id as vector,v.embedding::text as values,v.model,v.provider
        from document_views d
        left join chunks c on c.document_id=d.id and c.workspace_hash=d.workspace_hash
        left join workspace_ids w on w.workspace_hash=d.workspace_hash
        left join embeddings e on e.chunk_id=c.id and e.workspace_id=w.short_id
        left join embedding_vectors v on v.id=e.vector_id
        where d.workspace_hash='{p.ws}' order by d.source_path) t"""
    return json.loads(p.lab.sql(query))


def vsearch(p, query, tags):
    status, reply = p.lab.request('/api/v1/vsearch', dict(workspace=p.ws,scope='workspace',
                                      query=query,tags=tags,max_results=5))
    assert status == 200 and isinstance(reply.get('results'),list), status
    assert all(hit['workspace_hash']==p.ws and hit['collection']=='conductor_summary'
               for hit in reply['results'])
    return reply['results']


def cosine(a,b):
    return math.sumprod(a,b)/(math.hypot(*a)*math.hypot(*b))


def audit(p):
    rows = persisted(p)
    assert rows and all(MARKER not in row['content'] for row in rows)
    ref = oracle(p.lab,sorted({r['content'] for r in rows}))['vectors']
    scores, db_scores, exact, padded = [], [], 0, 0
    for r in rows:
        if r['vector'] is not None:
            vec = json.loads(r['values'])
            assert all(math.isfinite(x) for x in vec)
            padded += int(len(vec)==768 and not any(vec[512:]))
            db_scores.append(cosine(vec[:512],ref[r['content']]))
        key = r['source_path'].rsplit('/',1)[1]
        hits = vsearch(p,r['content'],['source_'+key])
        own = [h for h in hits if h['source_path']==r['source_path'] and h['document_id']==r['doc']
               and h['snippet']==r['content'] and h['score']>=.99]
        if own:
            scores.append(own[0]['score'])
            exact += 1
    return dict(**inventory(p),workspace_mappings=len({r['mapping'] for r in rows if r['mapping']}),
        distinct_db_vectors=len({r['vector'] for r in rows if r['vector']}),
        padded_768=padded, server_min_cosine=min(db_scores,default=None),exact_self_hits=exact,
        vsearch_min_score=min(scores,default=None), models=sorted({r['model'] for r in rows if r['model']}))


def quality(p, questions):
    rows = persisted(p)
    out = {}
    for phrase, expected in questions.items():
        hits = vsearch(p,phrase,['conductor_summary'])
        hit = hits[0] if hits else {}
        if hit:
            assert any(hit['source_path']==r['source_path'] and hit['document_id']==r['doc']
                       and hit['snippet']==r['content'] for r in rows)
        status = p.call('plan','--recall',phrase,use_port=False)
        local = status['memory'].get('nearest') or {}
        out[phrase] = dict(expected=expected, keyword_hits=search(p,phrase),
            server=hit.get('snippet'), server_score=hit.get('score'), local=local.get('summary'),
            local_score=local.get('cosine'), local_rc=status['rc'],
            server_match=expected.lower() in hit.get('snippet','').lower(),
            local_match=expected.lower() in local.get('summary','').lower())
    return out


def wait_for_rows(p, count, seconds=10):
    start=time.monotonic()
    while True:
        rows=persisted(p)
        elapsed=time.monotonic()-start
        complete=(len(rows)==count and len(index_files(p))==count and
                  all(r['mapping'] and r['vector'] for r in rows))
        if complete or elapsed>=seconds:
            return dict(elapsed_ms=round(1000*elapsed,2), complete=complete, **inventory(p))
        time.sleep(.12)


def queue_tests(fx, pkg):
    data={}
    def save(key,value):
        return record(data,key,value)
    save('inputs',dict(installer=pkg['native-bin/conductor-install'],provider=pkg['libexec/conductor-memory'],
                       nano=BRAIN_SHA,pg=fx.sql('show server_version')))
    with fx.initial() as version:
        save('service',version)
        status=fx.request('/api/status')[1]
        save('backend',{k:status.get(k) for k in ('queue_capacity','active_provider','pg_status')})
        p=Project(fx,'legacy')
        legacy_rows(p)
        save('plan',p.call('plan'))
        save('upgrade',p.call())
        save('coverage',audit(p))
        save('local',validate_vectors(p))
        save('repeat',p.call())
        save('verify',p.call('verify',use_port=False))
        save('status',p.call('plan','--status',use_port=False))
        t=Project(fx,'typed')
        typed_rows(t)
        save('typed_install',t.call())
        save('typed_audit',audit(t))
        save('typed_quality',quality(t,QUERIES))
        save('foreign_get',t.read(p.docs()[0]['source_path'])[0])
        save('foreign_vector_hits',len(vsearch(t,p.docs()[0]['content'],
             ['source_'+p.docs()[0]['source_path'].rsplit('/',1)[1]])))
        intents=Project(fx,'intents')
        template=json.loads((p.fx/'ledger-record.json').read_text())
        for i,(role,task) in enumerate([('implement','Pay a restaurant bill'),
                                        ('fix','Harvest fruit from orchard')],1):
            intents.append(dict(template,item=i,role=role,dispatch=f'task-{i}',task=task,
                               run_id=f'1881c001-0000-4000-8000-{i:012d}'))
        save('intent_install',intents.call())
        save('intent_audit',audit(intents))
        prompts={'payment reimbursement':'billing','apple farming':'agriculture'}
        save('intent_quality',quality(intents,prompts))
        vi=Project(fx,'Vietnamese')
        for i,task in enumerate(['Hoàn tiền giao dịch','Khôi phục bản sao lưu'],1):
            vi.append(dict(template,item=i,dispatch=f'vi-{i}',task=task))
        save('vi_install',vi.call())
        save('vi_audit',audit(vi))
        save('vi_quality',quality(vi,{'hoàn phí':'billing','phục hồi dữ liệu':'recovery'}))
        fmt,pair=events(fx,save)
        save('formatted_scope',audit(fmt))
        save('paired_scope',audit(pair))
        auto=Project(fx,'automatic',old=False)
        save('auto_install',auto.call())
        auto.append(template)
        save('online_append',wait_for_rows(auto,1))
        save('auto_verify',auto.call('verify',use_port=False))
        frozen= persisted(t)
    with socket.socket() as guard:
        guard.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        guard.bind(('127.0.0.1',fx.port))
        auto.append(dict(template,dispatch='auto-2',item=2,outcome='failed'))
        start=time.monotonic()
        save('offline_verify',auto.call('verify',use_port=False))
        time.sleep(max(0,17-(time.monotonic()-start)))
    with fx.restart():
        # No status, install, vsearch, or verify before this direct SQL + files observation.
        save('automatic_restart',wait_for_rows(auto,2,12))
        save('post_restart_status',auto.call('plan','--status',use_port=False))
        save('post_restart_verify',auto.call('verify',use_port=False))
        if not data['automatic_restart']['complete']:
            save('operator_repair',auto.call(use_port=False))
        save('post_restart_audit',audit(auto))
        save('db_unchanged',frozen==persisted(t))
        save('restart_audit',audit(t))
        save('restart_semantic',quality(t,QUERIES))
        save('restart_intents',quality(intents,prompts))
        save('restart_vi',quality(vi,{'hoàn phí':'billing','phục hồi dữ liệu':'recovery'}))
        save('marker_in_blobs',fx.sql(f"select count(*) from content_blobs where content like '%{MARKER}%'"))
    with fx.restart(queue=False):
        neg=Project(fx,'negative')
        legacy_rows(neg)
        before=snapshot(neg.base)
        save('serve_only',neg.call())
        save('negative_unchanged',before==snapshot(neg.base) and not neg.docs())
    return data


if __name__=='__main__':
    with release() as (fx,pkg):
        result=queue_tests(fx,pkg)
    print(json.dumps(result,indent=2))
