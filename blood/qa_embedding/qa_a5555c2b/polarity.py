"""Swap the negated nouns across two source IDs. Check the actual text as well as ID."""
from helpers import main
from controls import populate,pack
from topics import CASES,observe
from direct import exact


def run(fx):
    data={}
    titles,queries=CASES['long']
    projects={}
    def capture(order,phase):
        p,ids,checks=projects[order]
        rows=observe(p,ids,checks)
        for row in rows:
            hit=exact(p,row['query'])['hit']
            row['summary']=hit and hit['summary']
            row['cosine']=hit and hit['cosine']
            row['summary_in_pack']=bool(hit and hit['summary'] in pack(p,row['query']))
        data[order][phase]=rows
    with fx.initial():
        for key,sequence,qa in [('original',titles,queries),('reverse',titles[::-1],[(q,3-i) for q,i in queries])]:
            p,ids=populate(fx,'exhibition-'+key,sequence)
            data[key]=dict(titles=sequence)
            projects[key]=p,ids,qa
            capture(key,'before')
    with fx.restart():
        for key in projects:
            capture(key,'after')
    return data


if __name__=='__main__':
    main(run)
