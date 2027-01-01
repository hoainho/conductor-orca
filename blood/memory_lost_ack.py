"""Drop an actual write acknowledgement on a dedicated synthetic loopback connection."""
import json,os,shutil,sys,tempfile,threading,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from memory_cases import Client,api,digest,document,setup,summary

def run(kit,root):
    os.umask(0o077)
    port=setup(root)
    base=Path(tempfile.mkdtemp(dir=root))
    shutil.copytree(kit/'libexec',base/'libexec')
    client=Client(base,root,port)
    record=document('checkpoint','decision','defer')
    client.approve([record])
    key=client.key(record)
    uri='session://conductor/'+client.ws+'/summary/'+key
    expected=dict(workspace=client.ws,content=summary(record),source_path=uri,
                  tags=['conductor_summary'],collection='conductor_summary')
    committed=[]
    class Disconnect(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            assert self.path=='/api/v1/write'
            n=int(self.headers['Content-Length'])
            assert 0<n<1024
            assert json.loads(self.rfile.read(n))==expected
            reply=api(port,'write',**expected)
            assert reply['workspace_hash']==client.ws and reply['hash']==digest(summary(record))
            committed.append(reply['id'])
            # Controlled connection loss after the server's success response.
            self.close_connection=True
    with ThreadingHTTPServer(('127.0.0.1',0),Disconnect) as proxy:
        thread=threading.Thread(target=proxy.serve_forever,daemon=True)
        thread.start()
        try:
            assert client.ok('enqueue',key,port=proxy.server_port)['scheduled']
            deadline=time.monotonic()+4
            while json.loads((client.store/('queue-'+key)).read_text())['attempt']!=1:
                assert time.monotonic()<deadline
                time.sleep(.02)
        finally:
            proxy.shutdown()
            thread.join()
    assert len(committed)==1 and not (client.store/('sent-'+key)).exists()
    def observed():
        hits=api(port,'search',scope='workspace',workspace=client.ws,query='checkpoint',
                 tags=['conductor_summary'],max_results=5,fields='source_path,workspace_hash,collection,tags,snippet')['results']
        assert len(hits)==1 and hits[0]['source_path']==uri and hits[0]['workspace_hash']==client.ws,hits
        return len(hits)
    prior=observed()
    time.sleep(.3)
    result=client.ok('drain')
    assert result['sent']==1 and result['pending']==0
    after=observed()
    assert client.ok('enqueue',key)['status']=='duplicate'
    return dict(workspace=client.ws,key=key,commits_confirmed_before_disconnect=len(committed),
                retry=result,server_rows_before=prior,server_rows_after=after,duplicate_rejected=True)

if __name__=='__main__':print(json.dumps(run(*[Path(p).resolve() for p in sys.argv[1:]]),indent=2))
