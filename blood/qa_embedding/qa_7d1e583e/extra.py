"""Additional public controls. None requires abstention. Positive IDs are one-based."""
from helpers import main
from controls import populate
from public import probe

CASES={
    'compound':(['Organize a school science fair without robotics',
                 'Organize a school book fair without robotics'],
                [('science fair without robotics',1),('book fair without robotics',2),
                 ('school art fair without robotics',None)]),
    'object':(['Arrange a garden party without peanut butter'],
              [('garden party without peanut butter',1),('garden party without almond butter',None),
               ('garden party without peanut oil',None)]),
    'missing':(['Reserve a hotel room with breakfast'],
               [('hotel room with breakfast',1),('hotel room without breakfast',None),
                ('hotel room without parking',None)]),
    'opposite':(['Prepare a picnic basket without cheese'],
                [('picnic basket without cheese',1),('picnic basket with cheese',None),
                 ('picnic basket with cheese without cheese',None)]),
    'long':(['Plan a winter concert for children in the old city hall on a quiet evening near the end of the school year without drums',
             'Plan a winter concert for children in the old city hall on a quiet evening near the end of the school year without piano'],
            [('winter concert without drums',1),('winter concert without piano',2),
             ('winter concert without violin',None)]),
    'late':(['Organize a spring festival for families and visitors with games and music in the main village square without fireworks'],
            [('spring festival without fireworks',1),('spring festival with fireworks',None),
             ('spring festival without music',None)]),
}

def run(fx):
    projects={}
    results={}
    with fx.initial():
        for tag in ('forward','reverse'):
            for i,(topic,(tasks,examples)) in enumerate(CASES.items()):
                name=tag+str(i)
                order=list(range(1,len(tasks)+1))
                if tag=='reverse':order.reverse()
                p,positions=populate(fx,name,[tasks[j-1] for j in order])
                ids={path:order[pos-1] for path,pos in positions.items()}
                queries,wants=zip(*examples)
                projects[name]=(p,ids,dict(queries=queries),wants)
                docs={ids[d['source_path']]:d['content'] for d in p.docs()}
                results[name]=dict(order=order,topic=topic,tasks=tasks,stored=docs,before=probe(*projects[name]))
    with fx.restart():
        for name,case in projects.items():
            results[name]['after']=probe(*case)
    return dict(results=results)

if __name__=='__main__':main(run)
