"""Developer-visible single-record tests. Expected IDs fixed independently of returned scores."""
from helpers import main,server
from controls import populate
from topics import observe
from revisions import compare

SETS={
    'pottery':('Repair cracked pottery',[
        ('repair cracked pottery',1),('pottery',1),('mend broken ceramics',1),
        ('ocean navigation',None),('marigold velvet',None),('repair broken bicycles',None)]),
    'library':('Organize library shelves',[
        ('library shelves',1),('library',1),('arrange books',1),
        ('organize music festivals',None),('storm forecast',None)]),
    'garden':('Water the flower garden',[
        ('water the garden',1),('garden',1),('irrigate blossoms',1),
        ('water quality',None),('aircraft maintenance',None)]),
    'collision':('Tune a grand piano',[('tune grand piano',None)])
}


def run(fx):
    data={}
    projects={}
    def capture(name,phase):
        p,ids=projects[name]
        queries=SETS[name][1]
        data[name][phase]=dict(cli_and_pack=observe(p,ids,queries),
            vector_and_keyword=compare(p,ids,dict(queries)))
    with fx.initial():
        for name,(title,queries) in SETS.items():
            titles=[title]*(2 if name=='collision' else 1)
            p,ids=populate(fx,'sparse-'+name,titles)
            projects[name]=p,ids
            data[name]=dict(titles=titles,coverage=server.audit(p))
            capture(name,'before')
    with fx.restart():
        for name in projects:
            capture(name,'after')
    return data


if __name__=='__main__':
    main(run)
