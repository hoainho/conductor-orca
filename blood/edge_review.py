"""Keep byte differences, additionally diagnose Python set order and terminal YAML errors."""
import collections
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import ROOT,reference

def ordered(output):
    return [json.dumps(e,sort_keys=True) for e in json.loads(output)["errors"]]

def main(raw):
    rows=json.loads(raw.read_text())
    result={"identical":[key for key,row in rows.items() if row["match"]],"yaml_suffix":[],"order":{},"unsupported":[]}
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        home=Path(d)
        shutil.copy2(ROOT/"tests/fixtures/task-spec.yaml",home/"spec")
        original=json.loads((ROOT/"tests/fixtures/worker-report.json").read_text())
        for key,row in rows.items():
            a,b=row["v9"],row["blood"]
            if key.startswith("nonexec_"):
                assert b["code"]==1 and "Permission denied" in b["stderr"] and b["log_mode"]=="0o600"
                result["unsupported"].append(key)
            elif key in ("unfinished_list","wrong_closer","unfinished_map","tab"):
                assert a["code"]==b["code"]==1 and a["stdout"]==b["stdout"]==""
                assert b["stderr"] and a["stderr"].endswith(b["stderr"])
                result["yaml_suffix"].append(key)
            elif key in ("collision","literal_backslash"):
                left,right=json.loads(a["stdout"]),json.loads(b["stdout"])
                assert sorted(ordered(a["stdout"]))==sorted(ordered(b["stdout"]))
                assert a["code"]==b["code"]==2 and a["stderr"]==b["stderr"]==""
                left.pop("errors"); right.pop("errors")
                assert left==right
                paths=["\udcff","\ufffd","\U000f04ff","\ue000"] if key=="collision" else [r"\udcff","\\\udcff"]
                (home/"worker").write_text(json.dumps(dict(original,files_changed=["outside/"+p for p in paths])))
                hist=collections.Counter()
                for i in range(16):
                    p=reference(home,dict(HOME=d,PATH="/usr/bin:/bin"),["report-check","worker","spec"])
                    assert p.returncode==2 and not p.stderr
                    order=ordered(p.stdout)
                    assert sorted(order)==sorted(ordered(b["stdout"]))
                    hist[tuple(json.loads(line)["path"] for line in order)]+=1
                result["order"][key]=dict(v9_runs=16,v9_distinct=len(hist),histogram=[[list(k),v] for k,v in hist.items()])
            else:
                assert row["match"],key
    return result

if __name__=="__main__":
    os.umask(0o077)
    print(json.dumps(main(Path(sys.argv[1])),indent=2))
