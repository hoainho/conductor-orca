"""Document genuine incompatibilities separately from the frozen pass criteria."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone, ROOT, reference


def probe(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        home=Path(d)
        with redirect_stdout(io.StringIO()):
            runner=Standalone(work,home)
        env={"COLUMNS":"80","HOME":d,"PATH":"/usr/bin:/bin","CONDUCTOR_OTEL_LOG":str(home/"drops"),
             "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT":"invalid","JEV_LOG":str(home/"jev")}
        def invoke(argv):
            def summary(p):
                return dict(code=p.returncode,stdout=p.stdout.decode(),stderr=p.stderr.decode())
            left=summary(reference(home,env,argv))
            right=summary(runner(home,env,argv,True))
            return dict(match=left==right,v9=left,blood=right)
        out={}
        worker=json.loads((ROOT/"tests/fixtures/worker-report.json").read_text())
        spec=ROOT/"tests/fixtures/task-spec.yaml"
        shutil.copy(spec,home/"spec")
        worker["files_changed"]=["outside/\udcff"]
        (home/"worker").write_text(json.dumps(worker))
        out["escaped_surrogate"]=invoke(["report-check","worker","spec"])
        (home/"worker").write_bytes(b'{"x":"\xff"}')
        out["invalid_utf8_input"]=invoke(["report-check","worker","spec"])
        (home/"worker").write_bytes((ROOT/"tests/fixtures/worker-report.json").read_bytes())
        (home/"spec").write_text("files_in_scope: [\n")
        out["malformed_yaml"]=invoke(["report-check","worker","spec"])
        judge=home/"external"
        judge.write_text('print(\'{"answers":{},"_latency_s":0.1}\')\n')
        judge.chmod(0o600)
        env["CONDUCTOR"]=str(judge)
        out["nonexecutable_judge"]=invoke(["jev-ask","--questions","{}"])
        return json.loads(json.dumps(out).replace(d,"<fixture>"))


if __name__=="__main__":
    print(json.dumps(probe(Path(sys.argv[1]).resolve()),indent=2))
