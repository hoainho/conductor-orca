"""Run each v9 session-report assertion on the real protected executable.

The test controller produces the same fake Orca receipts offline and compares
each stdout/stderr/exit to the unmodified reference before returning the
candidate result to the original unittest. Ledger setup remains a v9 fixture.
"""
from pathlib import Path
import difflib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"blood")]
from standalone_cases import Standalone
from tests import test_session_report as suite


def receipts(path,workers):
    lines=["#!/bin/sh",'[ "$1 $2 $3 $4 $5 $7 $8" = "orchestration worker-show --environment local --dispatch --json --full" ] || exit 9','case "$6" in']
    for name,state in workers.items():
        if not state: continue
        attrs={"status":state} if isinstance(state,str) else state
        row={"ok":True,"result":{"dispatch":{"id":name,"taskId":"task_"+name,"completedAt":suite.fmt(1500),**attrs},
                                 "worker":{"state":"succeeded","message":suite.MARKER}}}
        lines.append(f"{shlex.quote(name)}) printf '%s\\n' {shlex.quote(json.dumps(row))} ;;")
    lines.extend(["*) exit 1 ;;","esac"])
    path.write_text("\n".join(lines)+"\n")
    path.chmod(0o700)


def compare(work):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        root=Path(d)
        runner=Standalone(work,root)
        real=subprocess.run
        counts={"reports":0,"v9_ledger_setup":0}
        def paired(cmd,**kw):
            program=next((i for i,v in enumerate(cmd) if str(v).endswith("/bin/session-report")),None)
            env={k:v for k,v in kw["env"].items() if k in {"HOME","ORCA","WORKERS","POLICY_DIR","OMP_CONFIG","ORCA_LEDGER"}}
            env.update(PATH="/usr/bin:/bin",TMPDIR=d,GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",GIT_ALLOW_PROTOCOL="file",
                       GIT_OPTIONAL_LOCKS="0",PYTHONDONTWRITEBYTECODE="1")
            assert Path(env["ORCA"]).is_relative_to(root)
            kw["env"]=env
            ref=real(cmd,**kw)
            if program is None:
                assert any(str(v).endswith("/bin/ledger-append") for v in cmd)
                counts["v9_ledger_setup"]+=1
                return ref
            fake=root/"fake"
            receipts(fake,json.loads(env["WORKERS"]))
            kw["env"]=dict(env,ORCA=str(fake),PATH=str(runner.bin))
            proc=real(["/usr/bin/sandbox-exec","-p",runner.profile,runner.bin/"session-report",*cmd[program+1:]],cwd=root,**kw)
            if (proc.returncode,proc.stderr,proc.stdout)!=(ref.returncode,ref.stderr,ref.stdout):
                diff=list(difflib.unified_diff((ref.stderr+ref.stdout).splitlines(),(proc.stderr+proc.stdout).splitlines(),n=1))
                raise AssertionError((ref.returncode,proc.returncode,"\n".join(diff[:25])))
            counts["reports"]+=1
            return proc
        with patch.object(tempfile,"tempdir",d),patch.object(subprocess,"run",paired):
            tests=unittest.defaultTestLoader.loadTestsFromModule(suite)
            result=unittest.TextTestRunner(verbosity=2).run(tests)
        print(counts)
        if not result.wasSuccessful(): raise SystemExit(1)


if __name__=="__main__":
    compare(Path(sys.argv[1]).resolve())
