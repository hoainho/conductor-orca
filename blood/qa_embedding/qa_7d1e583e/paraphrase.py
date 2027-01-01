"""Developer-shareable probes made only from the additional public subjects."""
from helpers import main
from controls import populate
from public import probe

tasks=['Reserve a hotel room with breakfast','Prepare a picnic basket without cheese',
       'Plan a winter concert for children','Arrange a garden party without peanut butter']
queries=['morning meal at the inn','outdoor lunch hamper','cold season musical performance',
         'accommodation reservation']
wants=[1,2,3,1]

def run(fx):
    results={}
    projects={}
    with fx.initial():
        for name,order in [('forward',[1,2,3,4]),('reverse',[4,3,2,1])]:
            p,positions=populate(fx,name,[tasks[j-1] for j in order])
            ids={path:order[pos-1] for path,pos in positions.items()}
            projects[name]=(p,ids,dict(queries=queries),wants)
            results[name]=dict(order=order,stored={ids[r['source_path']]:r['content'] for r in p.docs()},
                               before=probe(*projects[name]))
    with fx.restart():
        for name,case in projects.items():results[name]['after']=probe(*case)
    return dict(results=results)
if __name__=='__main__':main(run)
