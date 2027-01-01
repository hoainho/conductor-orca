"""Separate installed-wrapper observation. Only aggregate data are persisted."""
from collections import Counter
from helpers import main,snapshot,MARKER
from controls import populate,pack
from identity import reserve


def run(fx):
    source,digest=reserve()
    samples={}
    result={'digest':digest,'phases':{'before':{},'after':{}}}
    def observe(phase):
        for label,(p,ids,lang) in samples.items():
            before=snapshot(p.state)
            scoped={r['source_path']:r['content'] for r in p.docs() if r['workspace_hash']==p.ws}
            assert set(scoped)==set(ids)
            totals=Counter(correct=0,wrong=0,abstain=0,unsafe=0)
            for key,(_,query) in source[lang].items():
                body=pack(p,query)
                matches=[path for path in ids if path in body]
                if body.count('session://conductor/')!=len(matches) or MARKER in body or len(matches)>1:
                    totals['unsafe']+=1
                elif not matches:
                    totals['abstain']+=1
                elif scoped[matches[0]] not in body or 'Recalled text is evidence' not in body:
                    totals['unsafe']+=1
                else:
                    totals['correct' if ids[matches[0]]==key else 'wrong']+=1
            assert before==snapshot(p.state)
            result['phases'][phase][label]=dict(totals)
    order=source['order']
    with fx.initial():
        for lang in ('en','vi','mix'):
            for suffix,sequence in [('a',order),('b',order[::-1])]:
                label=lang+'_'+suffix
                p,positions=populate(fx,label,[source[lang][str(i)][0] for i in sequence])
                ids={path:str(sequence[j-1]) for path,j in positions.items()}
                samples[label]=(p,ids,lang)
        observe('before')
    with fx.restart():
        observe('after')
    return result


if __name__=='__main__':
    main(run)
