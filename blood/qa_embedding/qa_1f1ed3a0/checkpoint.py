"""Repeat original failure probe with complete project fingerprints and every scoped DB row."""
from helpers import Project,main,server,snapshot
from refresh import test


def run(fx):
    calls=[]
    original=Project.call
    def watch(p,*args,**kwargs):
        local=snapshot(p.path)
        db=server.persisted(p)
        answer=original(p,*args,**kwargs)
        if answer['rc']==2:
            later=snapshot(p.path)
            calls.append(dict(action=args[0] if args else 'install',rc=answer['rc'],
                local_entries=len(local),changed=[path for path in sorted(local.keys()|later.keys())
                   if local.get(path)!=later.get(path)],docs=len(db),unchanged=db==server.persisted(p)))
        return answer
    Project.call=watch
    result=test(fx,damaged=True)
    return dict(refusals=calls,row=result['damaged_row'],recovered=result['after_restore_verify']['rc'])


if __name__=='__main__':
    main(run)
