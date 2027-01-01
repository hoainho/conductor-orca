"""Count actual loopback requests without recording content. Uses a private queue only."""
from pathlib import Path
import collections,http.client,http.server,json,sys,threading
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from run import Trial,row,digest,snapshot
from controls import proof

def exercise(n,k,b):
    t=Trial(n,k/'libexec/conductor-memory',package=k,historical=False)
    backend=t.port
    calls=collections.Counter()
    hidden=None
    paths=set()
    class Proxy(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def forward(self):
            path=self.path.split('?')[0]
            assert path.startswith('/api/') or path=='/health'
            calls[path]+=1
            payload=self.rfile.read(int(self.headers.get('Content-Length',0)))
            if path=='/api/v1/get':
                uri=json.loads(payload)['path']
                paths.add(uri)
                if hidden==uri:
                    self.send_response(404)
                    self.send_header('Content-Length','2')
                    self.end_headers()
                    self.wfile.write(b'{}')
                    return
            conn=http.client.HTTPConnection('127.0.0.1',backend,timeout=10)
            try:
                conn.request(self.command,self.path,payload,{'Content-Type':'application/json'})
                r=conn.getresponse()
                body=r.read()
                self.send_response(r.status)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            finally:conn.close()
        do_GET=do_POST=forward
    with http.server.HTTPServer(('127.0.0.1',0),Proxy) as proxy:
        t.port=proxy.server_port
        t.env['CONDUCTOR_MEMORY_PORT']=str(t.port)
        thread=threading.Thread(target=proxy.serve_forever,daemon=True)
        thread.start()
        try:
            p=t.tmp/'scale'
            t.git('init','-q',p)
            fx=k/'tests/fixtures'
            opts=['--policy-dir',fx/'policy','--omp-config',fx/'omp.yml']
            def act(op,*args,**kw):return t.call(t.cmd,op,'--target',p,*args,**kw)
            act('install',*opts)
            state=p/'.conductor-orca/state'
            state.mkdir(mode=0o700)
            ledger=state/'orca-ledger.jsonl'
            title='Restore antique furniture'
            items=[dict(row(i+100),task=title if i==401 else 'private fixture') for i in range(512)]
            ledger.write_text(''.join(json.dumps(item)+'\n' for item in items))
            initial=digest(ledger)
            m=act('install',*opts)['memory']
            assert m['embedded']==512 and m['pending']==0
            data=dict(binary=digest(k/'libexec/conductor-memory'),input=initial,install_ms=t.ms,
                      counts=proof(t,n,p,b),samples=[])
            stable=snapshot(p)
            for _ in range(5):
                calls.clear()
                m=act('plan','--recall',title,readonly=True)['memory']
                assert m['nearest'] and m['nearest']['trusted'] is False and m['recall_status']=='matched'
                data['samples'].append(dict(requests=sum(calls.values()),paths=dict(calls),ms=t.ms))
            calls.clear()
            assert act('verify')['verdict']=='pass' and calls['/api/v1/get']>=512
            data['verify']=dict(requests=sum(calls.values()),ms=t.ms)
            if m.get('server_check')=='selected_only':
                assert m['server_embedded'] is None and m['selected_verified'] and m['pending'] is None
                assert max(a['requests'] for a in data['samples'])<=7
                # Hide one nonselected document, preserving DB and local rows.
                selected=m['nearest']['source']
                hidden=next(uri for uri in paths if uri!=selected)
                r=act('plan','--recall',title,readonly=True)
                assert r['scope']=='recall_only' and r['memory']['nearest']['source']==selected
                assert act('plan','--status',code=2)['verdict']=='refused'
                assert act('verify',code=1)['verdict']=='fail'
                assert act('install',*opts,code=2)['verdict']=='refused'
                hidden=selected
                assert act('plan','--recall',title,readonly=True,code=2)['verdict']=='refused'
                data['simulated_missing_get']=dict(nonselected_recall=0,status=2,verify=1,install=2,selected_recall=2)
            assert snapshot(p)==stable
            return data
        finally:proxy.shutdown();thread.join()
if __name__=='__main__':
    print(json.dumps(exercise(*map(Path,sys.argv[1:])),indent=2))
