"""Counterbalanced public CLI comparisons for the other independent commands."""
import json
from pathlib import Path
import os
import shlex
import subprocess
import sys
import tempfile
from time import perf_counter_ns

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"blood"),str(ROOT/"tests/compatibility")]
from compare import distribution
import run as fixture


def main(candidate, count=31):
    os.umask(0o077)
    result={}
    with tempfile.TemporaryDirectory(prefix="command trials ") as temp:
        root=Path(temp).resolve()
        env=fixture.setup(root)
        env.update(PATH=env["PATH"]+":/usr/bin:/bin",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_ALLOW_PROTOCOL="file",GIT_OPTIONAL_LOCKS="0",ALIASES_JSON=str(root/"policy/aliases.json"),
                   CONDUCTOR_OTEL_LOG=str(root/"otel.log"),OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="invalid")
        subprocess.run(["/usr/bin/git","init","-q","trial"],env=env,cwd=root,check=True)
        (root/"empty.jsonl").touch()
        commands=[
            ("install-claude-hooks trial --remove",0),
            ("observer-check --bot-root bad",2),
            ("session-report --ledger empty.jsonl --omp-sessions empty --claude-projects empty --as-of 2026-11-24T00:00:00Z",0),
            ("context-pack personal missing --task task.yaml",2),
            ("policy-check --json",0),
            ("observer-scan --seen absent --ledger absent --omp-sessions empty --claude-projects empty",0),
            ("new-profile trial --bot Example --root ./other",0),
            ("alias-guard absent trial",3),
            ("install-pre-push trial --profile example",0),
            ("ledger-append record.json",0),
            ("reserve-override list",0),
            ("ledger-span --ledger absent --results absent --state export.json --endpoint invalid",0),
            ("jev-ask --questions missing",2),
        ]
        for cmd,expected in commands:
            argv=cmd.split()
            child=dict(env,PATH=str(Path(sys.executable).parent)+":/usr/bin:/bin") if argv[0] in ("install-pre-push","install-claude-hooks") else env
            samples=[[],[]]
            for i in range(count+3):
                pair=[]
                for j in [i%2,1-i%2]:
                    paths=("ledger.jsonl","calls.jsonl","trial/.git/hooks/pre-push","export.json","export.json.lock")
                    for name in paths:
                        (root/name).unlink(missing_ok=True)
                    tree=(ROOT,candidate)[j]
                    executable=tree/"bin"/argv[0]
                    start=perf_counter_ns()
                    proc=subprocess.run([executable,*argv[1:]],cwd=root,env=child,capture_output=True,
                                        timeout=15,stdin=subprocess.DEVNULL)
                    ms=(perf_counter_ns()-start)/1e6
                    assert proc.returncode==expected,(cmd,proc)
                    files={}
                    for name in paths:
                        path=root/name
                        if path.exists():
                            body=path.read_bytes()
                            if name.endswith("/pre-push"):
                                body=body.replace(shlex.quote(str(tree/"bin/alias-guard")).encode(),b"<guard>")
                            files[name]=(path.stat().st_mode,body)
                    pair.append((proc.returncode,proc.stdout,proc.stderr,files))
                    if i>=3: samples[j].append(round(ms,4))
                assert pair[0]==pair[1],(cmd,pair)
            a,b=map(distribution,samples)
            result[cmd]=dict(v9=a,candidate=b)
            print(cmd,a["p50"],b["p50"],a["p95"],b["p95"],file=sys.stderr)
    return dict(pairs=count,warmups=3,launch="public",cases=result)


if __name__=="__main__":
    print(json.dumps(main(Path(sys.argv[1]).resolve()),indent=2))
