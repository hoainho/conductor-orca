"""Private synthetic release tests, no account access or worker processes."""
import hashlib, http.server, json, os, sys, threading
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import Trial, digest, snapshot, row
from controls import proof


def exercise(n,k,b,old):
    t=Trial(n,k/'libexec/conductor-memory',package=k)
    result=dict(binary=digest(k/'libexec/conductor-memory'))
    p=t.tmp/'sample'
    ws=hashlib.sha256(os.fsencode(p)).hexdigest()
    t.env.update(GIT_AUTHOR_NAME='Fixture',GIT_AUTHOR_EMAIL='local@example.invalid',
                 GIT_COMMITTER_NAME='Fixture',GIT_COMMITTER_EMAIL='local@example.invalid')
    root=t.tmp/'policy'
    t.git('clone','--no-local','-q',t.main,root)
    policy=root/'tests/fixtures/policy'
    profile=policy/'profiles/personal.json'
    def configure(id):
        v=json.loads(profile.read_text())
        v['repos']=[dict(name='local',nano_brain_workspace=id)]
        profile.write_text(json.dumps(v))
    configure(ws)
    t.git('init','-q',p)
    t.git('-C',p,'commit','--allow-empty','-qm','fixture')
    link=t.tmp/'linked'
    t.git('-C',p,'worktree','add','-qd',link,'HEAD')
    t.call(t.main/'bin/conductor-install','install','--target',p,'--policy-dir',policy,
           '--omp-config',t.main/'tests/fixtures/omp.yml',native=False,offline=True)
    t.git('-C',t.main,'update-index','--force-write-index','--refresh')
    mark=p/'.conductor-orca'
    ledger=mark/'state/orca-ledger.jsonl'
    first='Inspect antique clocks'
    second='Photograph a mountain landscape'
    third='Bake an apple pie'
    for i,(title,path) in enumerate([(first,p),(second,link)]):
        event=dict(row(i+10),task=title,worktree_path=str(path))
        t.call(mark/'bin/ledger-append','-',data=json.dumps(event),native=False)
    def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
    assert act('install','--upgrade-from',t.main)['memory']['embedded']==2
    t.env.update(POLICY_DIR=str(policy),OMP_CONFIG=str(t.main/'tests/fixtures/omp.yml'))
    def pack(q,direct=False,cwd=None):
        path=t.tmp/'title.json'
        path.write_text(json.dumps(dict(task=q))+'\n')
        prev=t.tmp
        try:
            if direct:t.tmp=cwd or p
            return t.call((k if direct else mark)/'bin/context-pack','personal','local','--task',path,raw=True,readonly=True)
        finally:t.tmp=prev
    def hit(q):
        a=act('plan','--recall',q)['memory']['nearest']
        assert a['source'] in pack(q)
        if not old:assert a['source'] in pack(q,True) and a['source'] in pack(q,True,mark/'state')
    hit(first)
    # Simulate a fully indexed generation whose receipt has not yet advanced.
    source=mark/'.blood-sources'
    saved=source.read_bytes()
    with ledger.open('a') as f:f.write(json.dumps(dict(row(99),task=third))+'\n')
    if not old:
        assert 'session://' not in pack(third) and 'session://' not in pack(third,True)
    assert act('install')['memory']['embedded']==3
    current=source.read_bytes()
    source.write_bytes(saved)
    initial=snapshot(p)
    assert act('plan','--recall',third,code=2)['verdict']=='refused'
    assert act('verify',code=1)['verdict']=='fail'
    shown='session://' in pack(third)
    assert shown==old and snapshot(p)==initial
    if not old:assert 'session://' not in pack(third,True)
    result['stale_emitted']=shown
    assert act('install')['memory']['embedded']==3 and current==source.read_bytes()
    hit(third)
    calls=[]
    class Legacy(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def handle_one(self):
            calls.append(1)
            data=dict(workspaces=[dict(name='local',hash=ws,doc_count=1)],
                      results=[dict(title='foreign',workspace_hash='e'*64,snippet='foreign-canary',source_path='file')])
            payload=json.dumps(data).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(payload)));self.end_headers()
            self.wfile.write(payload)
        do_GET=do_POST=handle_one
    with http.server.HTTPServer(('127.0.0.1',0),Legacy) as legacy:
        thread=threading.Thread(target=legacy.serve_forever,daemon=True)
        thread.start()
        prev=t.port
        t.port=legacy.server_port
        t.env['NANO_BRAIN_URL']='http://127.0.0.1:'+str(t.port)
        try:
            out=pack(first,True)
            assert ('foreign-canary' in out)==old,(len(calls),out[:170])
            if not old:
                configure('b'*64)
                assert 'session://' not in pack(first,True) and 'session://' not in pack(first)
                configure(ws)
                index=mark/'.blood-index'
                index.rename(t.tmp/'preserved')
                try:
                    assert 'session://' not in pack(first,True) and 'session://' not in pack(first)
                finally:(t.tmp/'preserved').rename(index)
                t.env['CONDUCTOR_INSTALLED_PROJECT']=str(p)
                assert 'session://' not in pack(first,True,t.tmp)
                assert not calls
            result.update(direct_legacy_calls=len(calls),foreign='foreign-canary' in out)
        finally:
            legacy.shutdown();thread.join()
            t.env.pop('CONDUCTOR_INSTALLED_PROJECT',None)
            t.port=prev
            del t.env['NANO_BRAIN_URL']
    if not old:
        t.env['CONDUCTOR_INSTALLED_PROJECT']=str(p)
        assert 'session://' not in pack(first,True,t.tmp)
        del t.env['CONDUCTOR_INSTALLED_PROJECT']
    before=snapshot(mark)
    t.git('-C',p,'worktree','remove',link)
    expected=2 if old else 0
    answer=act('plan','--status',code=expected)
    act('verify',code=1 if old else 0)
    act('install',code=expected)
    assert snapshot(mark)==before
    result.update(retired_status=expected,after_retirement=answer['verdict'])
    if not old:
        hit(first);hit(second)
        t.git('init','-q',link)
        with ledger.open('a') as f:f.write(json.dumps(dict(row(81),task='Bake sourdough bread',worktree_path=str(link)))+'\n')
        m=act('install')['memory']
        assert m['embedded']==3 and m['reasons']['different_project']==1
        saved=ledger.read_bytes()
        ledger.write_bytes(b''.join(saved.splitlines(keepends=True)[i] for i in (0,2,3)))
        before=snapshot(p)
        act('install',code=2)
        act('verify',code=1)
        assert 'session://' not in pack(first) and snapshot(p)==before
        ledger.write_bytes(saved)
        assert act('verify')['verdict']=='pass'
        result.update(reused_path='excluded',omitted_retired_row='refused',recovered=proof(t,n,p,b))
    return result


if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:4]),'--baseline' in sys.argv),indent=2))
