"""Byte and mode comparisons for edge inputs. No executable permission is granted to a judge."""
from pathlib import Path
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import ROOT, Standalone, reference


def exercise(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        home=Path(d)
        with contextlib.redirect_stdout(io.StringIO()):
            runner=Standalone(work,home)
        env=dict(HOME=d, COLUMNS="80", PATH="/usr/bin:/bin",CONDUCTOR_OTEL_LOG=str(home/"otel"),
                 OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid",JEV_LOG=str(home/"log"))
        spec=ROOT/"tests/fixtures/task-spec.yaml"
        original=json.loads((ROOT/"tests/fixtures/worker-report.json").read_text())
        out={}
        def invoke(name,args):
            row={}
            for key,cmd in (("v9",reference),("blood",lambda h,e,a:runner(h,e,a,True))):
                for path in ("log","otel"):
                    (home/path).unlink(missing_ok=True)
                p=cmd(home,env,args)
                log=home/"log"
                event=json.loads(log.read_text()) if log.exists() else {}
                event.pop("ts",None)
                if "error" in event: event.pop("latency_s",None)
                row[key]=dict(code=p.returncode,stdout=p.stdout.decode(),stderr=p.stderr.decode(),
                              event=event,log_mode=oct(log.stat().st_mode & 0o777) if log.exists() else None)
            row["match"]=row["v9"]==row["blood"]
            out[name]=row

        shutil.copy(spec,home/"spec")
        report=["report-check","worker","spec"]
        for name,paths in {
            "lone_low":["\udcff"],"lone_high":["\ud800"],"pair":["😃"],
            "collision":["\udcff","\ufffd","\U000f04ff","\ue000"],
            "literal_backslash":[r"\udcff","\\\udcff"],"compound":["😃\ud800\ud800x\udc01"],
            "control":["正常.txt"]
        }.items():
            (home/"worker").write_text(json.dumps(dict(original,files_changed=["outside/"+p for p in paths])))
            invoke(name,report)
        (home/"worker").write_text(json.dumps(original))
        for name,s in [("unfinished_list","files_in_scope: [\n"),("wrong_closer","x: [a, }\n"),
                       ("unfinished_map","x: {a: b\n"),("tab","x:\n\tbad: 4\n")]:
            (home/"spec").write_text(s)
            invoke(name,report)
        judge=home/"tool"
        env["CONDUCTOR"]=str(judge)
        for key,src in [("nonexec_answer","print('{\"answers\":{},\"_latency_s\":0.1}')"),
                        ("nonexec_computed","import json,sys\nprint(json.dumps(dict(answers=json.loads(sys.argv[-1]),_latency_s=1)))"),
                        ("nonexec_error","import sys\nsys.exit('synthetic refusal')")]:
            judge.write_text(src+"\n")
            judge.chmod(0o600)
            invoke(key,["jev-ask","--questions",'{"a":1}'])
            assert judge.stat().st_mode & 0o777==0o600 and judge.read_text()==src+"\n"
        return json.loads(json.dumps(out).replace(d,"<fixture>"))


if __name__=="__main__":
    print(json.dumps(exercise(Path(sys.argv[1]).resolve()),indent=2))
