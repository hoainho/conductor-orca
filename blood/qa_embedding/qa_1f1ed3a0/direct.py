"""Direct packaged ledger writes and exact historical outcome queries, with no live dispatch."""
import json
import time
from helpers import main,make,call,server,MARKER,snapshot,index_files,Project


def direct(p,row,path):
    fx=p.lab
    f=fx.root/'row.json'
    f.write_text(json.dumps(row))
    env=dict(fx.env,ORCA_LEDGER=str(path),POLICY_DIR=str(p.fx/'policy'),OMP_CONFIG=str(p.fx/'omp.yml'))
    proc=fx.command(fx.kit/'bin/ledger-append',f,cwd=fx.root,env=env,extra=fx.client,background=True)
    stdout,stderr=proc.communicate(timeout=15)
    return dict(rc=proc.returncode,duplicate='duplicate' in stderr.lower())


def exact(p,q):
    r=call(p,'plan','--recall',q,port=False)
    m=r.get('memory',{})
    return dict(rc=r['rc'],status=m.get('recall_status'),hit=m.get('nearest'))


def run(fx):
    data={}
    with fx.initial():
        p=make(fx,'writes',['Repair cracked pottery'])
        other=Project(fx,'different',old=False)
        base=json.loads((p.fx/'ledger-record.json').read_text())
        def event(i,task,status='pending'):
            return dict(base,item=i,dispatch=f'qa-{i}',task=task,outcome=status,flags=[MARKER],
                    run_id=f'de303a10-0000-4000-8000-{i:012d}',event_type='run')
        p.append(dict(event(2,'Rescue an injured dolphin'),worktree_path=str(other.path)))
        p.append(event(3,'Private passphrase marigold velvet','failed'))
        before=p.ledger.read_bytes()
        data['install']=call(p,'install','--upgrade-from',fx.old)
        assert data['install']['rc']==0
        first=server.persisted(p)
        data['pending_without_in_scope']=exact(p,'pending task')
        data['failed_private']=exact(p,'records failed')
        data['private_semantic']=exact(p,'marigold velvet')
        row=event(4,'Inspect library shelves')
        data['direct']=direct(p,row,p.ledger)
        # No status, verify, plan, recall or reinstall before observing the new mappings.
        data['before_cli']=server.wait_for_rows(p,3,12)
        rows=server.persisted(p)
        added=[r for r in rows if r['source_path'] not in {x['source_path'] for x in first}]
        data['new_key']=added[0]['source_path'].split('/')[-1] if len(added)==1 else None
        data['original_prefix']=p.ledger.read_bytes().startswith(before)
        data['exact']={q:exact(p,q) for q in ('pending task','record pending','pending events',
                                     'accepted tasks','task','events','tasks not pending','secret token')}
        data['status']=call(p,'plan','--status',port=False)
        history=snapshot(p.base)
        data['duplicate']=direct(p,row,p.ledger)
        data['other_path']=direct(p,event(5,'Report a flood'),fx.root/'other'/'orca-ledger.jsonl')
        time.sleep(0.8)
        data['no_extra_rows']=history==snapshot(p.base) and server.persisted(p)==rows
        data['again']=direct(p,event(6,'Sort books by author'),p.ledger)
        data['second_before_cli']=server.wait_for_rows(p,4,12)
        data['ambiguous']=exact(p,'pending task')
        data['ledger_count']=len(p.ledger.read_bytes().splitlines())
        data['private_only_metadata']=all('marigold' not in r['content'] and 'velvet' not in r['content'] and
              'dolphin' not in r['content'] and MARKER not in r['content'] for r in server.persisted(p))
        data['marker_in_index']=any(MARKER.encode() in x.read_bytes() for x in index_files(p))
        data['marker_in_blobs']=fx.sql(f"select count(*) from content_blobs where content like '%{MARKER}%'")
    with fx.restart():
        data['verify']=call(p,'verify',port=False)
        data['after']=exact(p,'task pending')
        data['audit']=server.audit(p)
    return data


if __name__=='__main__':
    main(run)
