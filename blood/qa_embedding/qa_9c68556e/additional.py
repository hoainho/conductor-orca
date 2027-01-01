"""Extra checks outside the frozen scores. Compare durable state even across retries."""
import json
import loss
from helpers import main,make,server,snapshot
from runner import sha


def measure(p):
    local=snapshot(p.path)
    stamps={}
    for path in [p.path,*p.path.rglob('*')]:
        stat=path.lstat()
        stamps[str(path.relative_to(p.path))]=(stat.st_ino,stat.st_mtime_ns,stat.st_ctime_ns)
    versions=p.lab.sql(f"""select c.id,c.xmin,e.xmin,v.xmin from chunks c
        left join workspace_ids w on w.workspace_hash=c.workspace_hash
        left join embeddings e on e.chunk_id=c.id and e.workspace_id=w.short_id
        left join embedding_vectors v on e.vector_id=v.id
        where c.workspace_hash='{p.ws}' order by c.id""")
    return local,stamps,server.persisted(p),versions


def compare(before,after,rc):
    return dict(rc=rc,entries=len(before[0]),rows=len(before[2]),
        files=before[0]==after[0],timestamps=before[1]==after[1],server=before[2]==after[2],
        versions=before[3]==after[3],counts=len(after[2]))


def combined(fx):
    calls=[]
    prev=loss.call
    def watch(p,action,*args,**kwargs):
        before=measure(p)
        reply=prev(p,action,*args,**kwargs)
        if reply['rc']!=0:
            calls.append(dict(action=action,flags=[x for x in args if str(x).startswith('--')],
                         **compare(before,measure(p),reply['rc'])))
        return reply
    loss.call=watch
    loss.run(fx)
    return dict(refusals=calls)


def refresh(p):
    proc=p.lab.command(p.lab.kit/'libexec/conductor-memory','refresh',p.ws,
                      cwd=p.path,extra=p.lab.client,background=True)
    try:
        proc.communicate(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return proc.returncode


def incomplete(fx):
    checks=[]
    with fx.initial():
        for position,term in [(2,'bicycle'),(3,'piano')]:
            p=make(fx,'truncated-'+str(position),['Fold paper cranes','Wash a dirty bicycle','Tune a piano'])
            assert p.call()['rc']==0
            rows=server.persisted(p)
            assert len(rows)==3
            row,=[r for r in rows if term in r['content'].split('.')[0]]
            key=row['source_path'].rsplit('/',1)[1]
            file=p.index/sha(('apple-en-512-r1\n'+p.ws+'\n'+key).encode())
            original=file.read_bytes()
            checkpoint=json.loads(original)
            checkpoint['vector']=checkpoint['vector'][:-1]
            file.write_text(json.dumps(checkpoint))
            (p.state/'documents.jsonl').write_text(json.dumps(dict(kind='document',topic='storage',
                                                                fact='policy',approved=True))+'\n')
            tests={}
            for name,run in [('plan',lambda:p.call('plan')['rc']),('install',lambda:p.call()['rc']),
                             ('refresh',lambda:refresh(p))]:
                before=measure(p)
                rc=run()
                tests[name]=compare(before,measure(p),rc)
            file.write_bytes(original)
            recovered=refresh(p)
            verify=p.call('verify',use_port=False)['rc']
            checks.append(dict(row=position,tests=tests,recovered=recovered,verify=verify,
                                recovered_rows=len(server.persisted(p))))
    return dict(checks=checks)


if __name__=='__main__':
    import sys
    main({'combined':combined,'incomplete':incomplete}[sys.argv[1]])
