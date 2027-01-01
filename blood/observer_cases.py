"""Pair synthetic journal coverage, ordered Phoenix queries and credential-free SQLite metadata."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import ROOT, Standalone, snapshot

class Phoenix(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_GET(self):
        server=self.server
        server.calls.append(self.path)
        if server.mode=="missing":
            data={}
        elif server.mode=="loop":
            data=dict(data=[],next_cursor="abc")
        elif server.mode=="empty" or "cursor=" in self.path:
            data=dict(data=[])
        elif "/spans?" in self.path:
            rid="fixture"
            attrs={"conductor.ledger.id":rid}
            trace=hashlib.sha256(("observer-run\0"+rid).encode()).hexdigest()[:32]
            data=dict(data=[dict(name="conductor.ledger",attributes=attrs,context={"trace_id":t})
                            for t in (trace,"legacy","legacy")]+[dict(name="native",attributes={"conductor.run_id":rid})])
        else:
            data=dict(data=[dict(name="ignore"),dict(name="conductor-a",id="ab c/")],next_cursor="hello world")
        body=json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d, tempfile.TemporaryDirectory(dir=work) as tmp, HTTPServer(("127.0.0.1",0),Phoenix) as server:
        folder=Path(tmp)
        base=Path(d)
        home=base/"fixture"
        home.mkdir()
        runner=Standalone(work,base)
        for file in (work/"src").iterdir():
            if file.name=="lib": shutil.copytree(file,folder/"lib")
            elif file.suffix in [".blood",".c",".h"]: shutil.copy2(file,folder)
        end=time.time_ns()
        endpoint=f"http://127.0.0.1:{server.server_port}/v1/"
        file=folder/"coverage.blood"
        src=file.read_text()
        assert src.count("http://127.0.0.1:6006/v1/")==src.count("let end=std.time.wall_ns()")==1
        file.write_text(src.replace("http://127.0.0.1:6006/v1/",endpoint).replace("let end=std.time.wall_ns()",f"let end={end}i64"))
        build=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),BLOOD_OFFLINE="1",CLANG_MODULE_CACHE_PATH=str(work/"clang"),PATH="/usr/bin:/bin:/usr/sbin:/sbin")
        exe=runner.bin/"observer-check"
        exe.unlink()
        subprocess.run([work/"compiler/blood","build","conductor.main","--release","--offline","-o",exe],env=build,cwd=tmp,check=True)
        runner.profile+=f'(allow network-outbound (remote ip "localhost:{server.server_port}"))'
        rules=home/"rules"
        shutil.copy2(ROOT/"config/routing-rules.json",rules)
        env=dict(PATH="/usr/bin:/bin",HOME=str(home),PI_CODING_AGENT_DIR=str(home),QUOTA_STATE=str(home/"state"),ROUTING_RULES=str(rules))
        v9=f"import sys; sys.path.insert(0,{str(ROOT)!r}); from conductor_orca import observer; observer.PHOENIX={endpoint!r}; observer.time.time_ns=lambda:{end}; sys.exit(observer.check_main())"
        server_thread=threading.Thread(target=server.serve_forever,daemon=True)
        server_thread.start()
        try:
            args="--seen seen --ledger ledger --omp-sessions absent --claude-projects absent".split()
            for mode in ["empty","missing","loop","traces","stale","recovered","history","blocked","newer"]:
                if mode=="traces":
                    (home/"seen").write_text("bad\n"+json.dumps(dict(run_id="fixture",start_ns=end-1,bot="agent"))+"\n")
                    (home/"ledger").write_text(json.dumps(dict(run_id="fixture"))+"\n")
                if mode=="stale":
                    conn=sqlite3.connect(home/"agent.db")
                    conn.executescript("""
                        CREATE TABLE auth_credentials(id integer,disabled_cause text,provider text,credential_type text);
                        INSERT INTO auth_credentials VALUES (1,NULL,'devin','oauth'),(2,NULL,'devin','oauth'),(3,NULL,'devin','oauth'),(4,'expired','devin','oauth');
                        CREATE TABLE auth_credential_blocks(credential_id integer,provider_key text,blocked_until_ms integer);
                    """)
                    conn.close()
                if mode in ("stale","recovered"):
                    ms=end//1000000
                    rows=[[i,value,ms+100000,ms-2] for i,value in enumerate([0,.8] if mode=="stale" else [.7,.8,.9],1)]
                    (home/"state").write_text(json.dumps(dict(schema=2,devin_weekly=rows)))
                if mode=="history":
                    conn=sqlite3.connect(home/"agent.db")
                    conn.execute("""CREATE TABLE usage_history(id integer,provider text,limit_id text,account_key text,
                        account_id text,used_fraction real,resets_at integer,recorded_at integer,status text)""")
                    for i,account in enumerate([None,None,"account3"],1):
                        conn.execute("INSERT INTO usage_history VALUES (?,?,?,?,?,?,?,?,?)",
                                     (i,"devin","devin:quota:weekly",f"credential:{i}",account,.5,ms+100000,ms-1,"exhausted"))
                    conn.commit()
                    conn.close()
                if mode=="blocked":
                    conn=sqlite3.connect(home/"agent.db")
                    conn.execute("INSERT INTO auth_credential_blocks VALUES (1,'devin:oauth',?)",(ms+100000,))
                    conn.commit()
                    conn.close()
                if mode=="newer":
                    rows=[[i,.8,ms+100000,ms] for i in [1,2,3]]
                    (home/"state").write_text(json.dumps(dict(schema=2,devin_weekly=rows)))
                initial=snapshot(home)
                server.mode=mode
                observed=[]
                for version in ["v9","native"]:
                    server.calls=[]
                    if version=="v9":
                        p=subprocess.run([sys.executable,"-IB","-c",v9,*args],env=env,cwd=home,capture_output=True,timeout=15)
                    else:
                        p=runner(home,env,["observer-check",*args])
                    assert snapshot(home)==initial
                    observed.append((p.returncode,p.stdout,p.stderr,server.calls))
                assert observed[0]==observed[1],observed
                code,out,err,calls=observed[0]
                assert code==(2 if mode in ("missing","loop") else 0)
                if mode=="stale": assert json.loads(out)["devin_stale_credentials"]==[1,3],out
                if mode=="recovered": assert json.loads(out)["devin_stale_credentials"]==[],out
                if mode in ("history","blocked","newer"):
                    assert json.loads(out)["devin_stale_credentials"]=={"history":[1,2],"blocked":[2],"newer":[]}[mode],out
                print(mode,code,len(calls),(out or err).decode().strip())
        finally:
            server.shutdown()
            server_thread.join()


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve())
