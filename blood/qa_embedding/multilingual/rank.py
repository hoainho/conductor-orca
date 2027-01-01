"""Pure cosine evaluation. IDs, text and language labels never enter the ranker."""
import math
import re
import unicodedata


def words(text):
    return set(re.findall(r'\w+',unicodedata.normalize('NFC',text).casefold()))


def unit(v):
    if len(v)!=512 or not all(math.isfinite(x) for x in v) or not math.hypot(*v):
        raise ValueError('invalid vector')
    length=math.hypot(*v)
    return [x/length for x in v]


def top(docs, query, doc_profile, query_profile):
    if doc_profile != query_profile:
        raise ValueError('incompatible models')
    q=unit(query)
    scores=sorted(((math.sumprod(unit(v),q),i) for i,v in enumerate(docs)),reverse=True)
    margin=scores[0][0]-scores[1][0]
    return (None if margin<1e-6 else scores[0][1]),round(scores[0][0],6),round(margin,6)


def evaluate(docs,queries,doc_profile,query_profile):
    out=[]
    for i,v in enumerate(queries):
        winner,score,margin=top(docs,v,doc_profile,query_profile)
        reverse=top(docs[::-1],v,doc_profile,query_profile)[0]
        assert (winner is None and reverse is None) or winner==len(docs)-1-reverse
        out.append(dict(expected=i+1,top=None if winner is None else winner+1,
                        cosine=score,margin=margin))
    return dict(hits=sum(r['expected']==r['top'] for r in out),
                distinct=len({tuple(v) for v in docs}),rows=out)


def controls(values,profile):
    errors=[]
    for bad in (profile+'-other-model',profile.rsplit('-r',1)[0]+'-r999','new-preprocessor'):
        try:
            top(values,values[0],profile,bad)
        except ValueError:
            errors.append(bad)
    assert len(errors)==3
    assert top([values[0]]*4,values[0],profile,profile)[0] is None
    return dict(rejected_profiles=errors,identical_vectors='abstained')
