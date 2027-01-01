"""Offline exporter fault injection. Transport, timestamp and checkpoint fault only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from standalone_cases import Standalone, ROOT

REFERENCE = """
import sys, contextlib, time
sys.path.insert(0,sys.argv.pop(1))
from conductor_orca import ledger_span as exporter, otel
from types import SimpleNamespace
from pathlib import Path
time.time_ns=lambda: 1800000000000000000
def capture(req, timeout):
    with open("bodies", "a") as stream:
        print(req.data.hex(),file=stream)
    if Path("reject").exists():
        raise OSError("HTTP Error 503: fixture")
    return contextlib.nullcontext(SimpleNamespace(status=204))
save=exporter._save_state
def fault(path, sent):
    if Path("deny").exists() and len(sent)>=20:
        raise PermissionError(13, "Permission denied", path)
    save(path,sent)
exporter._save_state=fault
otel._send=capture
sys.exit(exporter.main())
"""
TRANSPORT = '''
fn post_span(url: str, data: [u8]) needs { std.sys.Fs } fails { Problem,std.sys.IoError } {
    let _ = destination(url)?
    append_text("bodies",std.enc.hex_str(data))?
    if kind_of("reject",.File) { check_status("HTTP/1.1 503 fixture")? }
    check_status("HTTP/1.1 204 No Content")?
}
'''
FAULT = '''
    if state.unsaved >= 20 && kind_of("deny",.File) {
        fail std.sys.IoError { kind:.Denied,path:file }
    }
'''


def build(work, tmp, output):
    for p in (work/"src").iterdir():
        if p.name=="lib":
            shutil.copytree(p,tmp/"lib")
        elif p.suffix in {".blood",".c",".h"}:
            shutil.copy2(p,tmp)
    otel=tmp/"otel.blood"
    src=otel.read_text()
    otel.write_text(src[:src.index("fn post_span(")]+TRANSPORT+src[src.index("fn check_status("):])
    # Only the capture implementation adds an Fs effect to the transport.
    jev=tmp/"jev.blood"
    jev.write_text(jev.read_text().replace("needs { std.sys.Clock,", "needs { std.sys.Fs,std.sys.Clock,",1))
    span=tmp/"span.blood"
    src=span.read_text()
    marker="let file = state.path.clone()"
    assert src.count(marker)==src.count("std.time.wall_ns()")==1
    span.write_text(src.replace(marker,marker+FAULT).replace("std.time.wall_ns()","1800000000000000000i64"))
    env=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),CLANG_MODULE_CACHE_PATH=str(work/"clang"),
             BLOOD_OFFLINE="1",PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    subprocess.run([work/"compiler/blood","build","conductor.main","--release","--offline","-o",output],
                   cwd=tmp,check=True,env=env)


def run(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=work,prefix="export-") as d,tempfile.TemporaryDirectory(dir="/private/tmp") as out:
        base=Path(out)
        runner=Standalone(work,base)
        binary=runner.bin/"ledger-span"
        binary.unlink()
        build(work,Path(d),binary)
        args=["--ledger","events","--results","absent","--state","state","--endpoint","http://127.0.0.1:4318/v1/traces"]
        for side in ("v9","blood"):
            home=base/side
            home.mkdir()
            env=dict(HOME=str(home),CONDUCTOR_OTEL_LOG=str(home/"drops"))
            rows=[dict(id=str(i),role="review",model="fixture",duration_s=0.25,
                       usage={"input":i+1},status="failed" if i%3==0 else "ok") for i in range(23)]
            (home/"events").write_text("".join(json.dumps(r)+"\n" for r in rows))
            (home/"state").write_text("{bad")
            actual=[]
            for mode,rc,exported,failed,skipped,unsaved in [
                ("reject",0,0,23,0,0),("deny",2,20,0,0,20),("recover",0,23,0,0,0),("repeat",0,0,0,23,0)
            ]:
                for k in ("reject","deny","bodies"):
                    (home/k).unlink(missing_ok=True)
                (home/mode).touch()
                if side=="v9":
                    result=subprocess.run([sys.executable,"-IB","-c",REFERENCE,ROOT,*args],
                                          cwd=home,env=env,capture_output=True,timeout=15)
                else:
                    result=runner(home,env,["ledger-span",*args],True)
                assert result.returncode==rc and not result.stderr,(side,mode,result)
                row=json.loads(result.stdout)
                assert [row[k] for k in ("exported","failed","skipped","unsaved")]==[exported,failed,skipped,unsaved],row
                files={p.name:(p.stat().st_mode,p.read_bytes()) for p in home.iterdir() if p.name!="drops"}
                actual.append((result.stdout,files,[(x[24:]) for x in (home/"drops").read_text().splitlines()]))
            if side=="v9":
                expected=actual
            else:
                for a,b in zip(expected,actual):
                    assert a[0]==b[0],(a[0],b[0])
                    assert a[1].keys()==b[1].keys(),(a[1].keys(),b[1].keys())
                    for k in a[1]:
                        assert a[1][k]==b[1][k],(k,a[1][k][1][:1300],b[1][k][1][:1300])
                    assert a[2]==b[2],(a[2],b[2])
            print(side,"23 rejected, 20 accepted but unsaved, 23 recovered, 23 skipped")
        print("66 ordered payloads, checkpoints, file modes, drop logs and CLI matched in transport fixture")


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve())
