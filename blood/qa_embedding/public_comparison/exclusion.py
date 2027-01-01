"""Independently score persisted local vectors before the product applies its subject filter."""
from pathlib import Path
import json
from controls import populate,pack
from direct import exact
from helpers import server,snapshot
from runner import sha
from profile_run import plain,normalized


def run(fx):
    data={}
    groups=json.loads(Path(__file__).with_name('exclusion-inputs.json').read_text())
    expected=[[2,1],[1,1],[None,1],[2,1]]
    with fx.initial():
        for i,(group,wants) in enumerate(zip(groups,expected,strict=True)):
            p,ids=populate(fx,'exclusions-'+str(i),group['tasks'])
            state=snapshot(p.base)
            docs=server.persisted(p)
            assert all(d['mapping'] and d['vector'] for d in docs)
            vecs={}
            terms={}
            for d in docs:
                path=d['source_path']
                key=path.split('/')[-1]
                f=p.index/sha(('apple-en-512-r1\n'+p.ws+'\n'+key).encode())
                obj=json.loads(f.read_bytes())
                assert obj['preprocessing']=='apple-lexical-en1-vi-hf2'
                assert obj['content_hash']==sha(d['content'].encode())
                vecs[ids[path]]=obj['vector']
                terms[ids[path]]=normalized(d['content'])
            apple=plain(fx,group['queries']+list(terms.values()))
            assert apple['revision']==1
            ref=apple['vectors']
            error=max(abs(x-y) for k,v in vecs.items() for x,y in zip(v,ref[terms[k]],strict=True))
            tests=[]
            for q,want in zip(group['queries'],wants,strict=True):
                local=sorted([(k,server.cosine(v,ref[q])) for k,v in vecs.items()],key=lambda x:-x[1])
                raw=[(ids[h['source_path']],h['score']) for h in server.vsearch(p,q,['conductor_summary'])]
                hit=exact(p,q)
                assert hit['rc']==0
                out=pack(p,q)
                shown=[n for path,n in ids.items() if path in out]
                selected=None
                cosine=None
                if hit['hit']:
                    match=hit['hit']
                    assert match['scoped'] and not match['trusted']
                    selected,=[n for path,n in ids.items() if path.endswith('/'+match['key'])]
                    cosine=match['cosine']
                    assert abs(cosine-dict(local)[selected])<1e-5 and match['summary'] in out
                assert shown==([] if selected is None else [selected])
                tests.append(dict(query=q,expected=want,local=local,raw=raw,status=hit['status'],
                    cli=selected,cosine=cosine,pack=shown))
            assert state==snapshot(p.base)
            data[i]=dict(terms=terms,max_error=error,queries=tests)
    return dict(groups=data)
