"""Start and stop only our own second serve-only process against the disposable database."""
import contextlib, hashlib, json, os, shutil, socket, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from memory_cases import Client,document,setup

def run(kit,root):
    os.umask(0o077)
    setup(root)
    assert hashlib.file_digest((root/'nano-brain').open('rb'),'sha256').hexdigest()=='40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae'
    base=Path(tempfile.mkdtemp(dir=root))
    shutil.copytree(kit/'libexec',base/'libexec')
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        port=s.getsockname()[1]
    config=base/'.nano-brain'
    config.mkdir()
    (config/'config.yml').write_text(f'''server:
  host: 127.0.0.1
  port: {port}
database:
  url: "postgres://{subprocess.check_output(['/usr/bin/id','-un'],text=True).strip()}@localhost/postgres?host={root}&sslmode=disable"
embedding:
  provider: ollama
  url: http://127.0.0.1:{port}/disabled
  model: disabled
''')
    @contextlib.contextmanager
    def server():
        policy=f'''(version 1)(allow default)(deny file-read* (subpath "/Users"))(deny file-write*)
          (allow file-write* (subpath "{base}") (literal "/dev/null"))(deny network*)
          (allow network-bind network-inbound (local ip "localhost:{port}"))
          (allow network-outbound (remote unix-socket (subpath "{root}")))
          (deny process-exec (subpath "/Applications/Orca.app"))'''
        log=base/'instance.log'
        with log.open('wb') as f:
            proc=subprocess.Popen(['/usr/bin/sandbox-exec','-p',policy,root/'nano-brain','serve','--serve-only'],
                cwd=base,env=dict(HOME=str(base),TMPDIR=str(base),PATH='/usr/bin:/bin'),stdin=subprocess.DEVNULL,stdout=f,stderr=f)
            try:
                deadline=time.monotonic()+10
                while True:
                    text=log.read_text()
                    if 'serve_only mode enabled' in text and f'"addr":"127.0.0.1:{port}"' in text and proc.poll() is None:break
                    assert proc.poll() is None and time.monotonic()<deadline,log
                    time.sleep(.02)
                yield
            finally:
                if proc.poll() is None:proc.terminate()
                proc.wait(timeout=10)
    a,b=document('storage'),document('recovery')
    with server():
        c=Client(base,root,port)
        c.approve([a,b])
        c.post(a)
    assert c.call('recall',c.ws,'storage').returncode==2
    key=c.key(b)
    assert c.ok('enqueue',key)['scheduled']
    until=time.monotonic()+3
    while json.loads((c.store/('queue-'+key)).read_text())['attempt']!=1:
        assert time.monotonic()<until
        time.sleep(.01)
    time.sleep(.3)
    with server():
        assert len(c.ok('recall','storage'))==1
        result=c.ok('drain')
        assert result['sent']==1 and result['pending']==0
        assert len(c.ok('recall','recovery'))==1
        assert c.ok('enqueue',key)['status']=='duplicate'
    return dict(real_server_starts=2,stopped_read_exit=2,failed_attempts=1,after_restart=result,
                prior_document_found=True,recovered_document_found=True,duplicate=True,workspace=c.ws)
if __name__=='__main__':print(json.dumps(run(*[Path(p).resolve() for p in sys.argv[1:]]),indent=2))
