"""Compare diagnostic bytes first. Check only the v9 reported set as unordered."""
from pathlib import Path
import contextlib,io,json,os,shutil,sys,tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone,reference,ROOT
BAD={"unfinished_list":"files_in_scope: [\n","wrong_closer":"x: [a, }\n","unfinished_map":"x: {a: b\n",
     "tab":"x:\n\tbad: 4\n","second":"x: 1\n---\nx: 2\n","colon":"a: b: c\n","missing":"x: *missing\n",
     "quote":'x: "a\n',"anchor":"x: &id 1\ny: &id 2\n","block":"x: 2\n  - b\ny\n",
     "bad_escape":'x: "\\q"\n',"wrong_end":"---\nfoo\n...\nbar\n"}
def terminal(body):
    return "\n".join(body[body.rfind("\nyaml.")+1:].splitlines())
def set_region(body):
    # Only this interval, bounded by independent failures, is a v9 set iteration.
    v=json.loads(body)
    errors=v["errors"]
    positions=[i for i,e in enumerate(errors) if e["code"]=="file_out_of_scope"]
    lo,hi=positions[0],positions[-1]+1
    assert positions==list(range(lo,hi)) and hi-lo==5 and lo>0 and errors[hi]["code"]=="tests_removed" and errors[-1]["code"]=="base_required",errors
    errors[lo:hi]=sorted(errors[lo:hi],key=lambda e:e["path"])
    return v
def run(work,candidate):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        home=Path(d)
        with contextlib.redirect_stdout(io.StringIO()): runner=Standalone(work,home)
        env=dict(HOME=d,PATH="/usr/bin:/bin",COLUMNS="80")
        fixture=ROOT/"tests/fixtures"
        original=json.loads((fixture/"worker-report.json").read_text())
        report=home/"worker"
        report.write_text(json.dumps(original))
        spec=home/"spec"
        argv=["report-check","worker","spec"]
        out={}
        for stage in ("direct","public"):
            if stage=="public":
                (home/"native-bin").mkdir()
                shutil.copy2(candidate/"native-bin/report-check",home/"native-bin/report-check")
                shutil.copy2(candidate/"bin/report-check",runner.bin/"report-check")
            rows={}
            for name,source in BAD.items():
                spec.write_text(source)
                a=reference(home,env,argv)
                b=runner(home,env,argv)
                left=terminal(a.stderr.decode())
                right=terminal(b.stderr.decode())
                rows[name]=dict(code=[a.returncode,b.returncode],v9=left,blood=right,raw_same=a.stderr==b.stderr,
                                match=left==right and a.returncode==b.returncode and a.stdout==b.stdout)
            shutil.copyfile(fixture/"task-spec.yaml",spec)
            paths=["outside/"+s for s in ("\udcff","\ufffd","\U000f04ff","\ue000",r"\udcff","\udcff")]
            report.write_text(json.dumps(dict(original,tests_removed=1,files_changed=paths,criteria=[])))
            many=argv+["--worktree","."]
            trials=[]
            for i in range(16):
                a=reference(home,env,many)
                b=runner(home,env,many)
                assert a.returncode==b.returncode==2 and a.stderr==b.stderr==b"" and set_region(a.stdout)==set_region(b.stdout)
                def order(r):
                    return [e["path"] for e in json.loads(r.stdout)["errors"] if e["code"]=="file_out_of_scope"]
                trials.append(dict(v9=order(a),blood=order(b),raw_same=a.stdout==b.stdout))
            out[stage]=dict(yaml=rows,ordered=trials)
            report.write_text(json.dumps(original))
        print(json.dumps(out,indent=2))
        assert all(v["match"] for x in out.values() for v in x["yaml"].values())
if __name__=="__main__": run(Path(sys.argv[1]),Path(sys.argv[2]))
