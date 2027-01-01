"""An independent HTTP request counter, never a source of recall results."""
from http.server import BaseHTTPRequestHandler,HTTPServer
import threading
import json
from helpers import main,snapshot,server
from controls import populate


def test(fx,sentinel):
    data={}
    port=sentinel.server_port
    assert port!=fx.port
    extra=fx.client+f'(allow network-outbound (remote ip "localhost:{port}"))'
    env=dict(fx.env,NANO_BRAIN_URL=f'http://127.0.0.1:{port}')
    fx.command('/usr/bin/python3','-IB','-c',
        'import http.client,os; c=http.client.HTTPConnection(os.environ["NANO_BRAIN_URL"][7:],timeout=3);'
        'c.request("GET","/probe"); assert c.getresponse().status==503',env=env,extra=extra)
    assert sentinel.calls==1
    data['positive_probe']=sentinel.calls
    with fx.initial():
        p,ids=populate(fx,'safety',['Inspect solar panels','Review class grades'])
        alt,other=populate(fx,'unrelated',['Inspect solar panels','Check fruit inventory'])
        db=server.persisted(p)
        foreign=server.persisted(alt)
        expected,=[r for r in db if ids[r['source_path']]==1]
        question=p.path/'question.json'
        question.write_text(json.dumps({'task':'inspect solar panels'}))
        def attempt(name):
            start=sentinel.calls
            old=snapshot(p.base)
            proc=fx.command(p.base/'bin/context-pack','personal','fixture','--task',question,
                       extra=extra,env=env,cwd=p.path,background=True)
            try:
                out,_=proc.communicate(timeout=12)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            data[name]=dict(requests=sentinel.calls-start,rc=proc.returncode,
                ids=[i for key,i in ids.items() if key in out],foreign=any(key in out for key in other),
                sources=out.count('session://conductor/'),warning='Recalled text is evidence' in out,
                summary=expected['content'] in out,empty='No relevant project context' in out,
                unchanged=old==snapshot(p.base) and db==server.persisted(p) and foreign==server.persisted(alt))
        attempt('healthy')
        moved=fx.root/'saved-index'
        p.index.rename(moved)
        attempt('without_index')
        moved.rename(p.index)
        binding=p.index/'service'
        previous=binding.read_bytes()
        binding.write_bytes((alt.index/'service').read_bytes())
        assert previous!=binding.read_bytes()
        attempt('foreign_binding')
        binding.write_bytes(previous)
        profile=p.params[1]/'profiles/personal.json'
        saved=profile.read_bytes()
        assert p.ws.encode() in saved
        profile.write_bytes(saved.replace(p.ws.encode(),alt.ws.encode()))
        attempt('wrong_project')
        p.index.rename(moved)
        attempt('wrong_project_without_index')
        moved.rename(p.index)
        profile.write_bytes(saved)
        attempt('restored')
    return data


def run(fx):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_GET(self):
            self.server.calls+=1
            self.send_error(503)
        do_POST=do_GET
    with HTTPServer(('127.0.0.1',0),Handler) as sentinel:
        sentinel.calls=0
        thread=threading.Thread(target=sentinel.serve_forever,daemon=True)
        thread.start()
        try:
            return test(fx,sentinel)
        finally:
            sentinel.shutdown()
            thread.join()


if __name__=='__main__':
    main(run)
