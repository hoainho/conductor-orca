"""Exact existing public tasks, same queries in both orders. No reserved data."""
from pathlib import Path
import json
from helpers import main,server,snapshot
from controls import populate,pack
from direct import exact

Q=Path(__file__).resolve().parents[1]


def probe(p,ids,group,wants):
    old=snapshot(p.base)
    docs={r['source_path']:r['content'] for r in p.docs() if r['workspace_hash']==p.ws}
    assert set(docs)==set(ids)
    results=[]
    for query,want in zip(group['queries'],wants,strict=True):
        raw=server.vsearch(p,query,['conductor_summary'])
        assert all(docs[h['source_path']]==h['snippet'] for h in raw)
        reply=exact(p,query)
        hit=reply['hit']
        out=pack(p,query)
        shown=[key for key in ids if key in out]
        assert out.count('session://conductor/')==len(shown)<=1
        assert not shown or (docs[shown[0]] in out and 'Recalled text is evidence' in out)
        cli=None
        if hit:
            path,=[key for key in ids if key.endswith('/'+hit['key'])]
            assert hit['scoped'] and hit['trusted'] is False and docs[path]==hit['summary']
            cli=ids[path]
        results.append(dict(query=query,want=want,raw=[[ids[h['source_path']],h['score']] for h in raw],
                            rc=reply['rc'],status=reply['status'],cli=cli,pack=ids[shown[0]] if shown else None))
    assert old==snapshot(p.base)
    return results


def run(fx):
    groupdata=json.loads((Q/'public-recall-inputs.json').read_text())
    excluded=json.loads((Q/'public_comparison/exclusion-inputs.json').read_text())
    groupdata+=excluded
    expected=[[1,2],[1,2,3],[None,None],[None,2,None],[2,1],[1,1],[None,1],[2,1]]
    projects={}
    results={}
    with fx.initial():
        for tag in ('forward','reverse'):
            for i,(group,wants) in enumerate(zip(groupdata,expected,strict=True)):
                name=tag+str(i)
                order=list(range(1,len(group['tasks'])+1))
                if tag=='reverse':
                    order.reverse()
                p,positions=populate(fx,name,[group['tasks'][j-1] for j in order])
                ids={path:order[pos-1] for path,pos in positions.items()}
                projects[name]=(p,ids,group,wants)
                results[name]=dict(order=order,before=probe(*projects[name]))
    with fx.restart():
        for name,case in projects.items():
            results[name]['after']=probe(*case)
    return dict(results=results)


if __name__=='__main__':
    main(run)
