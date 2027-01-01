"""Equivalent external process doubles for v9's in-process unit-test patches.
Only copied test kits may use these. No production binary reads fixture variables.
"""
import ast,hashlib,sys,shutil
from pathlib import Path

def service_doubles(source,base,repo):
    assert base.parent==Path('/private/tmp') and source.parent==base and repo==base/'repo'
    fixture=(repo/'tests/test_dispatch.py').read_text()
    path=base/'bin/fixture-inventory'
    path.write_text('#!'+sys.executable+'''
import os,sys,json,shlex
from pathlib import Path
if sys.argv[1:] == ["-ax","-o","pid=,ppid="]:
    print("424242 1")
elif sys.argv[1:] == ["-ww","-p","424242","-o","command="]:
    for line in reversed(Path(os.environ["CALLS"]).read_text().splitlines()):
        args=json.loads(line)["args"]
        if args[:2]==["terminal","create"]:
            cmd=shlex.split(args[args.index("--command")+1])
            start=cmd.index("--config")-1
            assert Path(cmd[start]).parent==Path(os.environ["HOME"]).resolve()
            print(" ".join(cmd[start:]))
            break
    else:sys.exit(1)
else:sys.exit(1)
''')
    path.chmod(0o500)
    terminal=source/'dispatch_terminal.blood'
    assert terminal.read_text().count('"/bin/ps"')==1
    terminal.write_text(terminal.read_text().replace('"/bin/ps"','"'+str(path)+'"'))
    # Pin exactly the synthetic OMP bytes used by this test. The negative
    # digest case in the original tests still has to fail.
    exact=source/'dispatch_exact.blood'
    script,=[node.args[1].value for node in ast.walk(ast.parse(fixture)) if isinstance(node,ast.Call)
              and isinstance(node.func,ast.Attribute) and node.func.attr=='script' and node.args[0].value=='exact omp']
    pinned=hashlib.sha256(('#!'+sys.executable+'\n'+script).encode()).hexdigest()
    production='7766357b8afc38f3954371b4f873aad4cab09b85c441713bada035c3ad37e453'
    assert exact.read_text().count(production)==1
    exact.write_text(exact.read_text().replace(production+'"',pinned+'" || sha!=setting("FIXTURE_EXACT_OMP_SHA","")'))
    recall=source/'dispatch_recall.blood'
    recall.write_text(recall.read_text().replace(':3101/api/v1/',':${setting("FIXTURE_RECALL_PORT","1")}/api/v1/').replace('needs { std.sys.Net','needs { std.sys.Env,std.sys.Net').replace('needs { Codec,std.sys.Net','needs { Codec,std.sys.Env,std.sys.Net'))
    # Mutate only external service responses, never an authorization decision.
    for name in ('model-route','quota-gate'):
        tool=repo/'bin'/name
        tool.write_text('#!'+sys.executable+'''
import os,json,sys,subprocess
from pathlib import Path
env=os.environ
name=Path(sys.argv[0]).name
cmd=[str(Path(sys.argv[0]).resolve().parent.parent/"native-bin"/name),*sys.argv[1:]]
if name=="quota-gate" and env.get("FIXTURE_QUOTA_TARGET"):
    options={key:cmd[cmd.index("--"+key)+1] for key in ("role","family","current")}
    print(json.dumps(dict(options,schema=1,action="handoff",target=env["FIXTURE_QUOTA_TARGET"],reason="fixture")))
    sys.exit(0)
if name=="model-route" and (env.get("FIXTURE_ROUTE_REFUSAL") or env.get("FIXTURE_OTHER_OWNER_REASON")):
    p=subprocess.run(cmd,stdout=subprocess.PIPE)
    if p.returncode==4:
        row=json.loads(p.stdout)
        if env.get("FIXTURE_OTHER_OWNER_REASON"):row["escalation_reasons"].append(env["FIXTURE_OTHER_OWNER_REASON"])
        if env.get("FIXTURE_ROUTE_REFUSAL"):row["refusal_reasons"]=[env["FIXTURE_ROUTE_REFUSAL"]]
        print(json.dumps(row))
    else:sys.stdout.buffer.write(p.stdout)
    sys.exit(p.returncode)
os.execv(cmd[0],cmd)
''')
