"""Real scoped storage with a separate sentinel for any fallback request."""
import json
import threading
from http.server import HTTPServer,BaseHTTPRequestHandler
from helpers import main,call,snapshot,server
from controls import populate


def render(p,query,direct,cwd=None,environment=None,extra=''):
    fx=p.lab
    question=fx.root/'public-query.json'
    question.write_text(json.dumps(dict(task=query)))
    env=dict(fx.env,POLICY_DIR=str(p.params[1]),OMP_CONFIG=str(p.params[3]))
    env.update(environment or {})
    base=fx.kit if direct else p.base
    proc=fx.command(base/'bin/context-pack','personal','fixture','--task',question,
          cwd=cwd or p.path,extra=fx.client+extra,env=env,background=True)
    try:
        out,err=proc.communicate(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return proc.returncode,out


def assess(p,query,docs,cwd=None,env=None,extra=''):
    output={}
    for direct in (True,False):
        code,out=render(p,query,direct,cwd,env,extra)
        matches=[k for k,d in docs.items() if d['source_path'] in out]
        output['direct' if direct else 'installed']=dict(rc=code,ids=matches,
            exact=[k for k in matches if docs[k]['content'] in out],sources=out.count('session://conductor/'),
            canary='unused-project-canary' in out,warning='Recalled text is evidence' in out,
            summaries=[k for k,d in docs.items() if d['content'] in out])
    return output


def test(fx,trap):
    data={}
    port=trap.server_port
    extra=f'(allow network-outbound (remote ip "localhost:{port}"))'
    env=dict(NANO_BRAIN_URL=f'http://127.0.0.1:{port}')
    fx.command('/usr/bin/python3','-IB','-c',
      f'import http.client; c=http.client.HTTPConnection("127.0.0.1",{port},timeout=3);'
      'c.request("GET","/probe"); assert c.getresponse().status==200',extra=extra)
    assert trap.calls==1
    with fx.initial():
        title='Inspect solar panels'
        a,ids=populate(fx,'one',[title,'Prepare apple pie'])
        b,other=populate(fx,'two',['Repair solar panels','Maintain a bicycle'])
        def live():
            return server.persisted(a),server.persisted(b)
        original=live()
        docs={'A'+str(ids[d['source_path']]):d for d in original[0]}
        docs.update({'B'+str(other[d['source_path']]):d for d in original[1]})
        profile=a.params[1]/'profiles/personal.json'
        saved=profile.read_bytes()
        def probe(name,p=a,q=title,cwd=None,override=None):
            before=snapshot(a.base),snapshot(b.base),live()
            initial=trap.calls
            r=assess(p,q,docs,cwd,{**env,**(override or {})},extra)
            r.update(calls=trap.calls-initial,unchanged=before==(snapshot(a.base),snapshot(b.base),live()))
            data[name]=r
        probe('healthy')
        probe('second',b,'Repair solar panels')
        probe('nested',cwd=a.state)
        probe('outside',cwd=fx.root,override={'CONDUCTOR_INSTALLED_PROJECT':str(a.path)})
        probe('other_cwd',cwd=b.path,override={'CONDUCTOR_INSTALLED_PROJECT':str(a.path)})
        profile.write_bytes(saved.replace(a.ws.encode(),b.ws.encode()))
        probe('wrong_profile')
        profile.write_bytes(saved)
        moved=fx.root/'preserved-index'
        a.index.rename(moved)
        probe('index_missing')
        moved.rename(a.index)
        binding=a.index/'service'
        orig=binding.read_bytes()
        binding.write_bytes((b.index/'service').read_bytes())
        probe('wrong_binding')
        binding.write_bytes(orig)
        receipt=a.base/'.blood-sources'
        moved=fx.root/'preserved-proof'
        receipt.rename(moved)
        probe('proof_missing')
        moved.rename(receipt)
        probe('restored')
        assert original==live()
    with fx.restart():
        probe('restarted')
        assert fx.sql(f"""delete from embeddings where id='{docs["A1"]["mapping"]}'""")=='DELETE 1'
        probe('mapping_missing')
        before=snapshot(a.base),live()
        responses=[call(a,'plan','--recall',title,port=False),call(a,'verify',port=False),call(a,'install')]
        data['missing']=dict(codes=[r['rc'] for r in responses],hit=responses[0]['memory']['nearest'],
               error=responses[-1].get('error'),unchanged=before==(snapshot(a.base),live()))
    return data


def run(fx):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            self.server.calls+=1
            data=json.dumps(dict(workspaces=[dict(name='fixture',hash='a'*64,doc_count=1)],
                results=[dict(title='unused-project-canary',workspace_hash='b'*64,
                    snippet='unused-project-canary',source_path='file')])).encode()
            self.send_response(200)
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_POST=do_GET
    with HTTPServer(('127.0.0.1',0),Handler) as trap:
        trap.calls=0
        thread=threading.Thread(target=trap.serve_forever,daemon=True)
        thread.start()
        try:return test(fx,trap)
        finally:
            trap.shutdown()
            thread.join()


if __name__=='__main__':
    main(run)
