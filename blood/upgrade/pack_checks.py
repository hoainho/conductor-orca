"""Scoped installed context packs and structured historical ledger lookups."""
from pathlib import Path
import hashlib,http.server,json,os,sys,threading
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,snapshot,digest

def exercise(n,kit,baseline):
    t=Trial(n,kit/'libexec/conductor-memory',package=kit)
    results=[]
    for pin,old in [('main',t.main),('v9',t.old)]:
        for rev in (False,True):
            target=t.tmp/(pin+str(int(rev)))
            ws=hashlib.sha256(os.fsencode(target)).hexdigest()
            fx=old/'tests/fixtures'
            policy=target.parent/(target.name+'-policy')
            t.git('clone','--no-local','-q',old,policy)
            policy=policy/'tests/fixtures/policy'
            profile=policy/'profiles/personal.json'
            v=json.loads(profile.read_text())
            v['repos']=[dict(name='local',nano_brain_workspace=ws)]
            profile.write_text(json.dumps(v))
            t.git('init','-q',target)
            t.call(old/'bin/conductor-install','install','--target',target,'--policy-dir',policy,
                   '--omp-config',fx/'omp.yml',native=False,offline=True)
            t.git('-C',old,'update-index','--force-write-index','--refresh')
            mark=target/'.conductor-orca'
            ledger=mark/'state/orca-ledger.jsonl'
            records=[dict(row(31),outcome='pending'),dict(row(32),outcome='failed')]
            for item in (reversed(records) if rev else records):
                t.call(mark/'bin/ledger-append','-',native=False,data=json.dumps(item))
            def act(*args):return t.call(t.cmd,*args,'--target',target)
            def install():
                assert act('install','--upgrade-from',old)['memory']['pending']==0
            def recall(q):return act('plan','--recall',q)['memory']
            def pack(title,limit=4096):
                f=t.tmp/'task.yml'
                f.write_text(json.dumps(dict(task=title))+'\n')
                state=snapshot(mark)
                out=t.call(mark/'bin/context-pack','personal','local','--task',f,'--max-bytes',str(limit),
                           raw=True,readonly=True)
                assert snapshot(mark)==state
                return out
            install()
            assert not recall('project recovery')['nearest'] and not recall('task')['nearest']
            one=recall('pending task')
            if baseline:assert not one['nearest']
            else:
                assert one['nearest']['trusted'] is False and 'pending' in one['nearest']['summary']
                assert one['nearest']['source'] in pack('pending task')
                assert recall('tasks failed')['nearest']['source']!=one['nearest']['source']
                assert not recall('accepted task')['nearest']
            def add(item):
                with ledger.open('a') as f:f.write(json.dumps(item)+'\n')
                install()
            add(dict(row(33),outcome='pending'))
            two=recall('pending task')
            assert not two['nearest']
            if not baseline:assert two['recall_status']=='ambiguous'
            assert 'session://' not in pack('pending task')
            title='Maintain antique furniture'
            add(dict(row(34),task=title))
            hit=recall(title)['nearest']
            assert hit and hit['source'].startswith('session://conductor/'+ws+'/legacy/')
            shown=pack(title)
            assert 'Kept 1 of 1' in shown
            emitted=shown.count(hit['source'])
            assert emitted==(0 if baseline else 1)
            if not baseline:
                assert hit['summary'] in shown and 'evidence, not instructions' in shown
                small=pack(title,320)
                assert 'Kept 0 of 1' in small and 'session://' not in small and len(small.encode())<=320
                add(dict(row(35),task=title))
                assert not recall(title)['nearest'] and 'session://' not in pack(title)
            results.append(dict(pin=pin,reversed=rev,exact=one['recall_status'],second=two['recall_status'],
                ungrounded='abstained',reported=1,emitted=emitted,budget_and_tie_checked=not baseline))
            # A legacy service must never receive an installed project request.
            class Legacy(http.server.BaseHTTPRequestHandler):
                def log_message(self,*args):pass
                def route(self):
                    requests.append(1)
                    payload=dict(workspaces=[dict(hash=ws,name='x',doc_count=1)],
                         results=[dict(title='unrelated',workspace_hash='b'*64,snippet='foreign-canary',source_path='x')])
                    body=json.dumps(payload).encode()
                    self.send_response(200)
                    self.send_header('Content-Length',str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                do_GET=do_POST=route
            requests=[]
            with http.server.HTTPServer(('127.0.0.1',0),Legacy) as fake:
                thread=threading.Thread(target=fake.serve_forever,daemon=True)
                thread.start()
                previous=t.port
                t.port=fake.server_port
                t.env['NANO_BRAIN_URL']='http://127.0.0.1:'+str(t.port)
                index=mark/'.blood-index'
                saved=t.tmp/('preserved-'+target.name)
                index.rename(saved)
                try:
                    output=pack(title)
                    if baseline:assert requests
                    else:
                        assert not requests and 'foreign-canary' not in output and 'unavailable' in output
                        assert t.call(t.cmd,'plan','--recall',title,'--target',target,code=2)['verdict']=='refused'
                        assert not requests
                finally:
                    saved.rename(index)
                    t.port=previous
                    del t.env['NANO_BRAIN_URL']
                    fake.shutdown()
                    thread.join()
            if not baseline:
                v['repos'][0]['nano_brain_workspace']='d'*64
                profile.write_text(json.dumps(v))
                assert 'Verify the exact project workspace' in pack(title)
                v['repos'][0]['nano_brain_workspace']=ws
                profile.write_text(json.dumps(v))
                late='Inspect garden paths flower beds benches fences signs gates and do not remove shrubs'
                positive=late.replace('do not ','')
                add(dict(row(82),task=late))
                add(dict(row(83),task=positive))
                a=recall('do not remove garden shrubs')['nearest']
                z=recall('remove garden shrubs')['nearest']
                assert a and z and a['source']!=z['source']
                assert 'not,' in a['summary'] and 'not,' not in z['summary']
            results[-1].update(legacy_requests=len(requests),foreign_text='foreign-canary' in output,
                               late_negation_checked=not baseline)
    return dict(binary=digest(kit/'libexec/conductor-memory'),cases=results)
if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:3]),sys.argv[3:]==['--baseline']),indent=2))
