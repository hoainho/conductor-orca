"""Exercise an isolated, serve-only NanoBrain instance initialized by memory_instance.sh."""
import hashlib,http.client,json,math,os,shutil,statistics,subprocess,sys,tempfile,threading,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path

def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()

def stats(samples):
    return dict(n=len(samples),p50=statistics.median(samples),p95=sorted(samples)[math.ceil(.95*len(samples))-1],ms=samples)

def summary(r):
    topic,fact=r['topic'],r['fact']
    return {'document':f'Document summary. The {topic} {fact} are recorded for review.',
            'decision':f'Decision. Project reviewers voted to {fact} the {topic} change.',
            'outcome':f'Task outcome. The {topic} check status is {fact}.'}[r['kind']]

def document(topic,kind='outcome',fact='passed'):
    return dict(topic=topic,kind=kind,fact=fact,approved=True)

def setup(root):
    assert root.parent==Path('/private/tmp') and root.name.startswith('cbnb.') and root.is_dir()
    assert (root/'db/PG_VERSION').read_text().strip()=='16'
    assert (root/'db/postmaster.pid').exists()
    port=int((root/'port').read_text())
    log=(root/'brain.log').read_text()
    assert 'serve_only mode enabled' in log and f'"addr":"127.0.0.1:{port}"' in log and port>10000
    return port

def api(port,method,**body):
    client=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
    try:
        client.request('POST','/api/v1/'+method,json.dumps(body),{'Content-Type':'application/json'})
        r=client.getresponse()
        assert r.status in (200,201),r.status
        return json.loads(r.read(65536))
    finally:
        client.close()

class Client:
    def __init__(self,base,root,port):
        self.project=Path(tempfile.mkdtemp(dir=base))
        self.port=port
        self.ws=digest(str(self.project))
        self.store=base/self.ws
        self.store.mkdir(mode=0o700)
        self.exe=base/'libexec/conductor-memory'
        self.env=dict(HOME=str(root/'home'),PATH='/usr/bin:/bin',TMPDIR=str(root/'tmp'),
                      CONDUCTOR_MEMORY='1',CONDUCTOR_MEMORY_WORKSPACE=self.ws,CONDUCTOR_MEMORY_PORT=str(port),
                      CONDUCTOR_MEMORY_PROJECT=str(self.project),CONDUCTOR_MEMORY_DIRECTORY=str(self.store),
                      CONDUCTOR_MEMORY_REPO='id:fixture',CONDUCTOR_MEMORY_PROFILE='personal')
        registered=api(port,'init',root_path=str(self.project))
        assert registered['workspace_hash']==self.ws
        self.entries=[]
    def approve(self,records):
        self.entries=records
        p=self.store/'approved.json'
        p.write_text(json.dumps(dict(profile='personal',repo='id:fixture',workspace=self.ws,records=self.entries)))
        p.chmod(0o600)
    def key(self,r):
        return digest(self.ws+'\n'+summary(r))
    def call(self,*args,port=None,env=None,cwd=None):
        p=port or self.port
        profile=f'''(version 1)(allow default)
            (deny file-read* (subpath "/Users") (regex #"[Pp]ython") (regex #"\\.py[co]?$"))
            (deny process-exec (regex #"[Pp]ython") (subpath "/Applications/Orca.app"))
            (deny file-write*)(allow file-write* (subpath "{self.store}") (literal "/dev/null"))
            (deny network*)(allow network-outbound (remote ip "localhost:{p}"))'''
        cfg=dict(self.env if env is None else env)
        cfg.update(CONDUCTOR_MEMORY_PORT=str(p))
        return subprocess.run(['/usr/bin/sandbox-exec','-p',profile,self.exe,*args],env=cfg,cwd=cwd or self.project,
                              capture_output=True,stdin=subprocess.DEVNULL,timeout=4)
    def ok(self,*a,**kw):
        p=self.call(a[0],self.ws,*a[1:],**kw)
        assert p.returncode==0,(a,p.returncode,p.stderr)
        return json.loads(p.stdout)
    def wait(self,key,prefix='sent-'):
        stop=time.monotonic()+4
        while time.monotonic()<stop:
            if (self.store/(prefix+key)).is_file():return
            time.sleep(.005)
        raise AssertionError((key,[p.name for p in self.store.iterdir()]))
    def post(self,r):
        key=self.key(r)
        begin=time.perf_counter_ns()
        result=self.ok('enqueue',key)
        wait=time.perf_counter_ns()
        assert result==dict(status='queued',scheduled=True),result
        self.wait(key)
        hits=self.ok('recall',r['topic'])
        assert key in {x['source'].split('/')[-1] for x in hits},hits
        return [(wait-begin)/1e6,(time.perf_counter_ns()-begin)/1e6]

class Stall(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        self.rfile.read(int(self.headers['content-length']))
        if self.server.kind=='timeout':time.sleep(1.2);return
        data=json.dumps(dict(results=[self.server.row])).encode()
        self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)

def run(kit,root):
    os.umask(0o077)
    port=setup(root)
    base=Path(tempfile.mkdtemp(dir=root))
    shutil.copytree(kit/'libexec',base/'libexec')
    a,b=Client(base,root,port),Client(base,root,port)
    topics=['quota','routing','storage','ledger','checkpoint','installer','reporting','recovery','permissions','scheduling','performance']
    docs=[document(t,k,f) for t in topics for k,f in [('document','requirements'),('decision','retain'),('outcome','passed')]]
    a.approve(docs)
    b.approve([document('quota','outcome','failed')])
    timing=[a.post(r) for r in docs]
    b.post(b.entries[0])
    labels=[]
    for t in topics:
        expected={a.key(r) for r in docs if r['topic']==t}
        hits=a.ok('recall',t)
        actual={x['source'].split('/')[-1] for x in hits}
        assert all(x['trusted'] is False for x in hits)
        labels.append(dict(query=t,expected=sorted(expected),returned=sorted(actual),f1=2*len(expected&actual)/(len(expected)+len(actual))))
    assert a.ok('enqueue',a.key(docs[0]))==dict(status='duplicate',scheduled=False)
    assert [v['evidence'] for v in b.ok('recall','quota')]==[summary(b.entries[0])]
    checks=[]
    def reject(label,p):
        assert p.returncode==2 and not p.stdout,(label,p)
        checks.append(label)
    reject('off',a.call('recall',a.ws,'quota',env=dict(a.env,CONDUCTOR_MEMORY='0')))
    reject('other-workspace-read',a.call('recall',b.ws,'quota'))
    reject('other-workspace-write',a.call('enqueue',b.ws,b.key(b.entries[0])))
    reject('other-approval',a.call('enqueue',a.ws,b.key(b.entries[0])))
    reject('wrong-cwd',a.call('recall',a.ws,'quota',cwd=b.project))
    reject('wrong-repo',a.call('recall',a.ws,'quota',env=dict(a.env,CONDUCTOR_MEMORY_REPO='id:elsewhere')))
    reject('wrong-directory',a.call('recall',a.ws,'quota',env=dict(a.env,CONDUCTOR_MEMORY_DIRECTORY=str(b.store))))
    reject('missing-project',a.call('recall',a.ws,'quota',env=dict(a.env,CONDUCTOR_MEMORY_PROJECT='')))
    reject('all',a.call('recall',a.ws,'all'))
    reject('other-topic',a.call('recall',a.ws,'unknown text'))
    for k in ['credentials','source','transcript','raw_logs','tool_output','attachments','unknown']:
        a.approve([dict(docs[0],**{k:'fixture'})])
        reject(k,a.call('enqueue',a.ws,a.key(docs[0])))
    for k,v in [('approved',False),('fact','noncatalog text'),('kind','raw')]:
        a.approve([dict(docs[0],**{k:v})])
        reject(k,a.call('enqueue',a.ws,a.key(docs[0])))
    recovery=[]
    with ThreadingHTTPServer(('127.0.0.1',0),Stall) as fault:
        fault.kind='other'
        fault.row=dict(workspace_hash=b.ws,snippet='synthetic',source_path='session://conductor/'+b.ws+'/summary/'+b.key(b.entries[0]),collection='conductor_summary',tags=['conductor_summary'])
        threading.Thread(target=fault.serve_forever,daemon=True).start()
        new=document('verification')
        a.approve(docs+[new])
        reject('other-response-mock',a.call('recall',a.ws,'quota',port=fault.server_port))
        fault.kind='timeout'
        key=a.key(new)
        t=time.monotonic()
        assert a.ok('enqueue',key,port=fault.server_port)['scheduled']
        while time.monotonic()-t<2:
            if json.loads((a.store/('queue-'+key)).read_text())['attempt']==1:break
            time.sleep(.005)
        delay=(time.monotonic()-t)*1000
        assert 430<delay<1300,delay
        recovery.append('timeout-mock')
        fault.shutdown()
    # The only endpoint temporarily unavailable here is the just-closed mock listener.
    bad=a.call('recall',a.ws,'quota',port=fault.server_port)
    assert bad.returncode==2
    assert a.ok('drain')['sent']==1
    assert len(a.ok('recall','verification'))==1
    recovery+=['outage','restart']
    # Simulate loss of the local acknowledgement after a committed server write.
    (a.store/('sent-'+key)).rename(a.store/('queue-'+key))
    result=a.ok('drain')
    assert result['sent']==1,result
    assert len(a.ok('recall','verification'))==1
    recovery+=['interrupted-ack','repeat-write','duplicate-enqueue']
    assert all((p.stat().st_mode&0o777)==0o600 for p in a.store.iterdir())
    return dict(binary=hashlib.file_digest(a.exe.open('rb'),'sha256').hexdigest(),server='v2026.12.1504',postgres='16.16',pgvector='0.8.1',
        workspaces=[a.ws,b.ws],timing=dict(enqueue=stats([x[0] for x in timing]),through_recall=stats([x[1] for x in timing]),timeout_mock_ms=delay),
        queries=labels,mean_f1=statistics.mean(x['f1'] for x in labels),isolation=checks,recovery=recovery)

if __name__=='__main__':
    print(json.dumps(run(*[Path(p).resolve() for p in sys.argv[1:]]),indent=2))
