"""Report glue public and direct differential tests using a shell-only adapter."""
import difflib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"blood")]
from standalone_cases import Standalone,reference,snapshot
from tests.test_glue import REPORT,GOOD_PLAN

def run(work,candidate):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="layout ") as d:
        base=Path(d)
        runner=Standalone(work,base)
        home=base/"case"
        home.mkdir()
        tool=base/"model"
        tool.write_text("""#!/bin/sh
[ "$PWD/overlay.yml" = "$8" ] || exit 92
{ printf '%s\\n' "$1" "$2" "$3" "$4" "$5" "$6" "$7"; /bin/cat "$8"; shift 8; printf '%s\\n' "$@"; } > "$HOME/call"
case "$MODE" in
quota) echo 'quota 429' >&2; exit 1 ;;
fail) echo 'failed' >&2; exit 3 ;;
slow) exec /bin/sleep 2 ;;
esac
/bin/cat "$HOME/stream"
""")
        tool.chmod(0o500)
        env=dict(HOME=str(home),PATH="/usr/bin:/bin",TMPDIR=str(home),OMP=str(tool),REPORT_GLUE_DIR=str(home/"glue"),
                 REPORT_GLUE_TIMEOUT="3",COLUMNS="80",LANG="C",PYTHONUTF8="1")
        name="report-glue"
        for stage in ["direct","public"]:
            if stage=="public":
                (base/"native-bin").mkdir()
                shutil.copy2(candidate/"native-bin"/name,base/"native-bin"/name)
                shutil.copy2(candidate/"bin"/name,runner.bin/name)
            rows=[]
            failures=[]
            def step(label,source=REPORT,kind="worker_to_bot",mode="ok",plan=GOOD_PLAN,flags=(),arg="-",no_save=False):
                args=[name,"--kind",kind,"--in",arg,*flags]
                changes=dict(env,MODE=mode)
                if mode=="slow": changes["REPORT_GLUE_TIMEOUT"]="0.15"
                if mode=="missing": changes["OMP"]=str(home/"absent")
                if mode=="debug": changes["REPORT_GLUE_DEBUG_DIR"]=str(home/"debug")
                if mode=="bad": changes["OMP"]=str(home/"bad")
                msg=dict(role="assistant",content=[{"type":"text","text":plan}],model="MiniMax-M4",provider="minimax-code",stopReason="stop")
                if mode=="provider": msg["provider"]="other"
                if mode=="error": msg.update(errorMessage="usage limit",stopReason="error")
                events=[dict(type="message_end",message=msg),dict(type="agent_end",messages=[msg],isTerminal=mode!="truncated")]
                if mode=="duplicate": events.append(events[-1])
                if mode=="flip": events.reverse()
                replies=[]
                for target in ("oracle","candidate"):
                    shutil.rmtree(home)
                    home.mkdir()
                    if no_save: (home/"glue").touch()
                    if arg=="input": (home/"input").write_bytes(source if isinstance(source,bytes) else source.encode())
                    (home/"stream").write_text("wrong" if mode=="broken" else "\n".join(map(json.dumps,events))+"\n")
                    data=source if isinstance(source,bytes) else source.encode()
                    p=reference(home,changes,args,data) if target=="oracle" else runner(home,changes,args,True,data)
                    files=snapshot(home)
                    assert not any(k.startswith("report-glue-") for k in files),(label,files.keys())
                    if no_save: assert "call" not in files
                    replies.append((p.returncode,p.stdout,p.stderr,files))
                rows.append(label)
                if replies[0]!=replies[1]:
                    failures.append(label)
                    a,b=replies
                    print("Difference",label,a[0],b[0],[key for key in a[3].keys() | b[3].keys() if a[3].get(key)!=b[3].get(key)])
                    for i in (1,2):
                        if a[i]!=b[i]: print(*list(difflib.unified_diff(a[i].decode().splitlines(),b[i].decode().splitlines(),n=1))[:12],sep="\n")
                elif label=="format": assert b'"status": "formatted"' in replies[1][1]
            step("format",flags=["--json"])
            step("file",arg="input")
            step("no save",no_save=True)
            step("refused",arg="absent")
            step("invalid kind",kind="xxx")
            step("invalid json",arg="{no")
            step("inline",arg='{"id":5,"s":"#10 PASS"}',flags=["--json"])
            step("invalid bytes",b"\xff",arg="input")
            step("invalid stdin",b"\xff")
            step("large",b"a"*1048577)
            for mode in ["fail","quota","slow","missing","error","provider","truncated","duplicate","flip","debug","broken"]:
                step(mode,mode=mode,flags=["--json"])
            for kind in ["worker_to_bot","bot_to_bot","doc","notice"]:
                step(kind,kind=kind,flags=["--dry-run"])
            for i,source in enumerate(["","a"*20001,"[ "*33,"\n\n".join(["item"]*151),"{}","[]",
                    '{"a":0.10,"a":1e3,"n":-0,"bool":true,"nested":[1,{},[]]}',
                    '[{},false,[1,{"a":null}],"hi\\nthere"]',"# Tiếng Việt 999\n  liên tiếp\n\n* PASS\n",
                    "OK 2ms 35% #12 user/repo#25 https://example.invalid/file.py. 1234567\nitem: 33\nTaskId: xyz-123\n",
                    (ROOT/"tests/fixtures/worker-report.json").read_text()]):
                step("dry "+str(i),source,flags=["--dry-run"])
            for i,plan in enumerate(["not json","<think>a</think>",'{"sections":[]}',"{}",
                    '{"sections":[{"id":"body","items":["G1","G1"]}]}',
                    '{"sections":[{"id":"bad","items":["G1"]}]}',
                    '{"sections":[{"id":"body","lead":"xxx","items":["G1"]}]}',
                    '{"sections":[{"id":"body","items":["G2"]}]}',
                    '{"sections":[{"id":"body","items":[2]}]}',
                    'prefix {"sections":[{"id":"body","items":["G1"]}]} suffix']):
                step("plan "+str(i),"hello #1",kind="notice",plan=plan,flags=["--json"])
            print(stage,len(rows)-len(failures),"/",len(rows),"failed",failures)
            assert not failures,failures

if __name__=="__main__":
    run(*(Path(x).resolve() for x in sys.argv[1:]))
