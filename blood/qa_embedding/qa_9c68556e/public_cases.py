"""Existing developer-visible queries from revisions.py and backlog.py, outside original sets."""
from helpers import main
from controls import populate
from revisions import VI,QUESTIONS,compare
from topics import observe


def run(fx):
    public={'vi':(list(VI.values()),QUESTIONS),
            'en':(['Diagnose noisy refrigerator fan','Book a train for vacation','Check water purity'],
                  {'appliance repair':1,'rail travel':2,'drinking quality':3})}
    result={}
    projects={}
    def capture(key,phase):
        p,ids=projects[key]
        q=public[key][1]
        result[key][phase]=dict(cli_and_pack=observe(p,ids,q.items()),vector_and_keyword=compare(p,ids,q))
    with fx.initial():
        for key,(titles,queries) in public.items():
            result[key]=dict(titles=titles)
            projects[key]=populate(fx,'public-'+key,titles)
            capture(key,'before')
    with fx.restart():
        for key in public:
            capture(key,'after')
    return result


if __name__=='__main__':
    main(run)
