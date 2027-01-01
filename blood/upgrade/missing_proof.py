"""HTTP fault injection only. Hide mapping evidence without altering server data."""
import http.client,http.server,threading,sys,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from run import Trial,row,digest,snapshot

def exercise(n,kit):
    t=Trial(n,kit/'libexec/conductor-memory',package=kit,historical=False)
    backend=t.port
    missing=False
    writes=[]
    class Proxy(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def forward(self):
            req=self.rfile.read(int(self.headers.get('Content-Length',0)))
            assert self.path.startswith('/api/') or self.path=='/health'
            upstream=http.client.HTTPConnection('127.0.0.1',backend,timeout=5)
            try:
                if self.path=='/api/v1/write':writes.append(1)
                upstream.request(self.command,self.path,body=req,headers={'Content-Type':'application/json'})
                response=upstream.getresponse()
                body=response.read()
                if missing and self.path=='/api/v1/vsearch' and json.loads(req)['tags'][0].startswith('source_'):
                    body=b'{"results":[]}'
                self.send_response(response.status)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            finally:upstream.close()
        do_GET=do_POST=forward
    with http.server.HTTPServer(('127.0.0.1',0),Proxy) as proxy:
        t.port=proxy.server_port
        t.env['CONDUCTOR_MEMORY_PORT']=str(t.port)
        worker=threading.Thread(target=proxy.serve_forever,daemon=True)
        worker.start()
        try:
            p=t.tmp/'mapping'
            t.git('init','-q',p)
            fx=kit/'tests/fixtures'
            inp=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml']
            def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
            act('install',*inp)
            state=p/'.conductor-orca/state'
            state.mkdir(mode=0o700)
            (state/'orca-ledger.jsonl').write_text(json.dumps(dict(row(48),task='Store a folding chair'))+'\n')
            assert act('install',*inp)['memory']['embedded']==1
            before=snapshot(p)
            missing=True
            result=act('plan','--recall','furniture',readonly=True,code=1)
            assert result['memory']['nearest'] is None and result['memory']['recall_status']=='incomplete'
            assert act('verify',code=1)['verdict']=='fail'
            retry=act('install',*inp,code=3)
            assert 'verified matching database backup' in retry['error']
            assert retry['memory']['pending']==1 and len(writes)==1 and snapshot(p)==before
            missing=False
            assert act('verify')['verdict']=='pass'
            assert snapshot(p)==before
            return dict(binary=digest(kit/'libexec/conductor-memory'),fault='simulated hidden vsearch response',
                        recall=1,verify=1,install=3,pending=1,new_document_writes=0,
                        state_unchanged=True,backup_guidance=True,verified_after_restoring_visibility=True)
        finally:proxy.shutdown();worker.join()

if __name__=='__main__':print(json.dumps(exercise(Path(sys.argv[1]),Path(sys.argv[2])),indent=2))
