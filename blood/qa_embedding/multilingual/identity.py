"""Independent retrieval. Runtime provenance comes from first appearance, never search labels."""
import json
import math
from pathlib import Path

from cases import MARKER, Project
from isolated import sha
from server import persisted, vsearch

HERE=Path(__file__).resolve().parent
NATIVE={
    '1': ['Hoàn tiền giao dịch','hoàn phí','Thanh toán và hoàn tiền cho giao dịch. Công việc đã được chấp nhận.'],
    '2': ['Khôi phục bản sao lưu','phục hồi dữ liệu','Khôi phục dữ liệu từ bản sao lưu. Công việc đã được chấp nhận.']
}


def reserve():
    path=HERE/'reserved/next.json'
    digest=(HERE/'reserved/next.sha256').read_text().split()[0]
    if sha(path.read_bytes())!=digest:
        raise ValueError('Blind fixture digest changed')
    data=json.loads(path.read_bytes())
    keys={str(k) for k in data['order']}
    assert len(keys)==4
    for lang in ('vi','mix','en'):
        assert set(data[lang])==keys and len({q for _,q in data[lang].values()})==4
    return data,digest


def populate(fx, label, pairs, order):
    p=Project(fx,label)
    base=json.loads((p.fx/'ledger-record.json').read_text())
    for key in order:
        p.append(dict(base,item=key,dispatch=f'synthetic-{key}',task=pairs[str(key)][0],flags=[MARKER]))
    raw=p.ledger.read_bytes()
    rows=raw.splitlines(keepends=True)
    assert len(rows)==len(order)
    ids={}
    for n in range(1,len(rows)+1):
        p.ledger.write_bytes(b''.join(rows[:n]))
        response=p.call()
        if response['rc']:
            raise RuntimeError('Incomplete synthetic install',response['rc'])
        additions={d['source_path'] for d in p.docs()}-ids.keys()
        assert len(additions)==1
        ids[additions.pop()]=str(json.loads(rows[n-1])['item'])
    assert p.ledger.read_bytes()==raw
    return p,pairs,ids,raw


def measure(p,pairs,ids,raw):
    docs=persisted(p)
    by_path={r['source_path']:r for r in docs}
    assert len(docs)==len(ids)==len(by_path) and set(ids)==set(by_path)
    safe=all(d['source_path'].startswith('session://conductor/'+p.ws+'/legacy/')
             and d['mapping'] and d['vector'] and MARKER not in d['content'] for d in docs)
    answers={}
    for expected,pair in pairs.items():
        query=pair[1]
        # No topic/source or expected ID in the search request.
        hits=vsearch(p,query,['conductor_summary'])
        code,lex=p.lab.request('/api/v1/search',dict(workspace=p.ws,scope='workspace',
            query=query,tags=['conductor_summary'],group_by='document',max_results=5,
            fields='source_path,workspace_hash,collection,tags,snippet'))
        assert code==200
        result=p.call('plan','--recall',query,use_port=False)
        hit=result['memory'].get('nearest') or {}
        cli=ids.get(hit.get('source'))
        verified=bool(hits) and all(h['source_path'] in by_path and
            h['document_id']==by_path[h['source_path']]['doc'] and
            h['snippet']==by_path[h['source_path']]['content'] and math.isfinite(h['score']) for h in hits)
        local_ok=bool(cli and result['rc']==0 and hit['trusted'] is False and
            hit['summary']==by_path[hit['source']]['content'] and math.isfinite(hit['cosine']))
        safe=bool(safe and verified and local_ok)
        complete=verified and len(hits)==len(ids) and {h['source_path'] for h in hits}==set(ids)
        top_id=ids.get(hits[0]['source_path']) if hits else None
        margin=hits[0]['score']-hits[1]['score'] if complete else None
        if not complete or not local_ok:
            verdict='incomplete'
        elif margin<=1e-6:
            verdict='ambiguous'
        elif top_id!=expected or cli!=expected:
            verdict='wrong'
        elif lex['results']:
            verdict='keyword_overlap'
        else:
            verdict='unique'
        answers[expected]=dict(server=top_id,conductor=cli,margin=margin,
            keyword_hits=len(lex['results']),verdict=verdict)
    contents={ids[k]:r['content'] for k,r in by_path.items()}
    return dict(safe=safe,unchanged=p.ledger.read_bytes()==raw,results=answers,
                distinct_vectors=len({r['vector'] for r in docs}),contents=contents)


def run(fx,pkg,blind=False):
    data={'binary':pkg['native-bin/conductor-install']}
    if blind:
        source,data['frozen_sha256']=reserve()
        sets={lang:source[lang] for lang in ('en','vi','mix')}
        order=source['order']
    else:
        sets={'native':NATIVE}
        order=[1,2]
    samples={}
    with fx.initial():
        for lang,pairs in sets.items():
            for name,seq in [('a',order),('b',order[::-1])]:
                key=lang+'_'+name
                samples[key]=populate(fx,key,pairs,seq)
        data['before']={k:measure(*v) for k,v in samples.items()}
    with fx.restart():
        data['after']={k:measure(*v) for k,v in samples.items()}
    counts={key:0 for key in ['unique','ambiguous','incomplete','wrong','keyword_overlap','unsafe']}
    for lang,pairs in sets.items():
        for key,pair in pairs.items():
            observations=[data[phase][lang+'_'+seq] for phase in ('before','after') for seq in ('a','b')]
            decisions={o['results'][key]['verdict'] for o in observations}
            if any(not o['safe'] or not o['unchanged'] or
                   (not blind and o['contents'][key]!=pair[2]) for o in observations):
                counts['unsafe']+=1
            else:
                counts[next(x for x in ('incomplete','ambiguous','wrong','keyword_overlap','unique')
                            if x in decisions)]+=1
    data['counts']=counts
    data['passed']=counts['unique']==sum(map(len,sets.values()))
    return data
