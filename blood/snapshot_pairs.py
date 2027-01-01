"""Repeat the original installer assertion with process-local controls. No persistent Git changes."""
import json
from pathlib import Path
import re
import subprocess
import sys

HERE=Path(__file__).resolve().parent
NAME="test_plan_leaves_toolkit_target_and_home_unchanged"


def repeated(candidate, count=6):
    runs={}
    for mode,flags in [("default",[]),("foreground",["--sync-maintenance"]),("disabled",["--isolate-maintenance"])]:
        runs[mode]=[]
        for i in range(count):
            order=[("v9",HERE.parent),("candidate",candidate)]
            row={}
            for side,root in order[::(-1 if i%2 else 1)]:
                test=subprocess.run([sys.executable,"-IB",HERE/"regression.py",root,"0/1",NAME,*flags],
                                    text=True,capture_output=True,timeout=45)
                log=test.stdout+test.stderr
                match=re.search(r"^"+NAME+r" .* \.\.\. (ok|FAIL|ERROR)$",log,re.M)
                assert match and "Ran 1 test in " in log,log[-800:]
                status=match[1]
                if status!="ok":
                    assert "AssertionError" in log and "objects" in log,log[-800:]
                row[side]=status
            runs[mode].append(row)
    return runs


if __name__=="__main__":
    print(json.dumps(repeated(Path(sys.argv[1]).resolve()),indent=2))
