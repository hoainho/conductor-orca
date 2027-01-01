"""Public examples for verifying long negation, protected titles and unrelated fallback."""
from helpers import main,server,snapshot
from controls import populate,pack
from direct import exact
from profile_run import normalized

CASES={
    'alone':(['Private passphrase marigold velvet'],[('marigold velvet',None),('accepted task',1)]),
    'mixed':(['Private passphrase marigold velvet','Repair cracked pottery'],
             [('marigold velvet',None),('repair cracked pottery',2),('accepted task',None)]),
    'other':(['Repair cracked pottery'],[('marigold velvet',None),('ocean navigation',None)]),
    'long':(['Organize a large summer exhibition for local artists without sculpture',
             'Organize a large summer exhibition for local artists without photography'],
             [('summer exhibition without sculpture',1),('summer exhibition without photography',2)])}


def observe(p,ids,checks):
    before=snapshot(p.state)
    observations=[]
    for query,want in checks:
        raw=server.vsearch(p,query,['conductor_summary'])
        r=exact(p,query)
        hit=r['hit'] or {}
        out=pack(p,query)
        observations.append(dict(query=query,want=want,raw=[ids[x['source_path']] for x in raw],
           scores=[x['score'] for x in raw],rc=r['rc'],status=r['status'],
           returned=next((i for path,i in ids.items() if path.endswith('/'+hit.get('key',''))),None),
           scoped=not hit or (hit.get('trusted') is False and hit['scoped']),match=hit.get('match'),
           pack_ids=[i for path,i in ids.items() if path in out],
           private_in_output=any(x in (out+hit.get('summary','')).lower() for x in ('marigold','velvet'))))
    assert snapshot(p.state)==before
    return observations


def run(fx):
    data={}
    projects={}
    with fx.initial():
        for key,(titles,queries) in CASES.items():
            p,ids=populate(fx,'topics-'+key,titles)
            projects[key]=(p,ids,queries)
            rows=server.persisted(p)
            data[key]=dict(inputs={ids[r['source_path']]:r['content'] for r in rows},
                before=observe(p,ids,queries))
    with fx.restart():
        for key,(p,ids,queries) in projects.items():
            data[key]['after']=observe(p,ids,queries)
    return data


if __name__=='__main__':
    main(run)
