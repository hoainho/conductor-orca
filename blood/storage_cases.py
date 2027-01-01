"""Storage regression. The local CLI is a shell fixture, all tracked files are disposable."""
import json,os,re,sys,tempfile,shutil,subprocess,contextlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone,ROOT

def run(work,kit):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        base=Path(d)
        home=base/"case"
        with contextlib.redirect_stdout(sys.stderr):
            test=Standalone(work,base)
        (test.bin/"python3").unlink()
        direct=base/"native-bin/disk-gc"
        (base/"native-bin").mkdir()
        shutil.copy2(kit/"native-bin/disk-gc",base/"native-bin/disk-gc")
        assert direct.read_bytes()==(work/"bin/disk-gc").read_bytes()
        shutil.copy2(kit/"bin/disk-gc",test.bin/"disk-gc")
        (base/"config").mkdir()
        shutil.copy2(ROOT/"config/protected-worktrees.txt",base/"config/protected-worktrees.txt")
        def command(name,script):
            f=test.bin/name
            f.write_text("#!/bin/sh\nset -eu\n"+script)
            f.chmod(0o500)
        command("orca",'''[ -z "${ORCA_AGENT_SESSION_ID:-}" ] && [ -z "${ORCA_TERMINAL_HANDLE:-}" ] && [ "$GIT_ALLOW_PROTOCOL" = none ] || exit 55
[ "$3" = --environment ] && [ "$4" = local ] || exit 56
echo "$@" >> "$HOME/calls"
case "$1 $2" in
 "worktree ps") /bin/cat "$HOME/inventory";;
 "automations list") /bin/cat "$HOME/prompts"; /bin/cp "$HOME/late" "$HOME/prompts";;
 "worktree rm")
 [ "$6" = "id:repo::$HOME/orca/workspaces/repo/fixture" ] || exit 57
 if [ "$TEST_MODE" = failed ]; then exit 8; fi
 if [ "$TEST_MODE" != unconfirmed ]; then
   if [ "$7" = --force ]; then set -- --force; else set --; fi
   git -C "$HOME/origin" worktree remove "$@" "$HOME/orca/workspaces/repo/fixture"
 fi
 echo '{"ok":true,"result":{}}';;
 *) exit 58;;
esac
''')
        command("docker",'''case "$1" in
 context) echo '"unix:///synthetic"';;
 ps) [ "$TEST_MODE" != unavailable ] || exit 1;;
 *) exit 59;;
esac
''')
        command("du","echo '13 fixture'\n")
        rows={}
        for case in ["dry","apply","artifact","changes","active","main","unknown","unicode","blocked","truncated","late",
                     "ambiguous","unconfirmed","failed","unavailable","unresolved","invalid-lock","ledger-link","help"]:
            results={}
            for side in ["v9","direct","public"]:
                if home.exists():shutil.rmtree(home)
                home.mkdir()
                root=home/"orca/workspaces/repo"
                root.mkdir(parents=True)
                path=root/"fixture"
                state=home/".conductor"
                state.mkdir()
                ledger=state/"orca-ledger.jsonl"
                allow=state/"protected-worktrees.txt"
                allow.write_text(str(path)+"\n" if case=="blocked" else "unknown\n" if case=="unresolved" else "")
                origin=home/"origin"
                env=dict(PATH=str(test.bin),HOME=str(home),ORCA=str(test.bin/"orca"),ORCA_LEDGER=str(ledger),
                    POLICY_DIR=str(home/"absent"),OMP_CONFIG=str(home/"unavailable"),ORCA_AGENT_SESSION_ID="synthetic",
                    ORCA_TERMINAL_HANDLE="fixture",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",
                    GIT_ALLOW_PROTOCOL="none",TEST_MODE=case,GIT_AUTHOR_NAME="Fixture",GIT_AUTHOR_EMAIL="nobody@example.invalid",
                    GIT_COMMITTER_NAME="Fixture",GIT_COMMITTER_EMAIL="nobody@example.invalid",COLUMNS="80",PYTHONDONTWRITEBYTECODE="1")
                def git(*args):
                    return subprocess.run(["/usr/bin/git",*args],cwd=home,env=env,capture_output=True,check=True)
                git("init","-q","-b","main",origin)
                git("-C",origin,"commit","-qm","fixture","--allow-empty")
                git("-C",origin,"worktree","add","-qb","review",path)
                if case=="artifact": (path/".DS_Store").write_text("disposable")
                if case=="changes": (path/"real").write_text("protect")
                if case=="invalid-lock":(state/"disk-gc.lock").mkdir()
                if case=="ledger-link":ledger.symlink_to(home/"absent")
                row=dict(path=str(path),hostId="local",workspaceKind="git",repoId="repo",worktreeId="repo::"+str(path),
                    worktreeInstanceId="one",isPinned=False,isMainWorktree=case=="main",status="inactive",isActive=case=="active",
                    terminalVerdict="none",liveTerminalCount=0,unverifiableTerminalCount=0,agents=[],lastActivityAt=10000,bot="fixture")
                inventory=[row,row] if case=="ambiguous" else [row]
                def reply(name,**result):
                    (home/name).write_text(json.dumps(dict(ok=True,result=result)))
                reply("inventory",worktrees=inventory,totalCount=len(inventory),truncated=case=="truncated",hostScope={"hostIds":["local"]})
                msg={"unknown":"$X/repo/fixture","unicode":str(path).upper()+"/x"}.get(case,"")
                reply("prompts",automations=[dict(id="one",prompt=msg)])
                reply("late",automations=[dict(id="one",prompt=str(path) if case=="late" else msg)])
                args=["worktrees"]+([] if case=="dry" else ["--help" if case=="help" else "--apply"])
                if side=="v9":
                    env["PATH"]=str(test.bin)+":/usr/bin:/bin"
                    profile='(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath "'+str(home)+'") (literal "/dev/null"))(deny process-exec (subpath "/Applications/Orca.app"))'
                    p=subprocess.run(["/usr/bin/sandbox-exec","-p",profile,sys.executable,"-IB",ROOT/"bin/disk-gc",*args],cwd=home,env=env,capture_output=True,timeout=20)
                else:p=test(home,env,["disk-gc" if side=="public" else str(direct),*args],True)
                data=p.stdout.decode()
                if data.startswith("{"):
                    data=json.loads(data)
                    if "ledger_run_id" in data:
                        assert ledger.is_file() and not ledger.is_symlink()
                        line=json.loads(ledger.read_text())
                        assert line["run_id"]==data["ledger_run_id"] and line["disk_gc"]==data["summary"]
                        data["ledger_run_id"]="<verified>"
                        line.pop("run_id");line.pop("ts");data["verified_row"]=line
                calls=home/"calls"
                results[side]=dict(code=p.returncode,out=data,err=p.stderr.decode(),calls=calls.read_text() if calls.exists() else "",
                    kept=path.exists(),branch=git("-C",origin,"show-ref","--verify","refs/heads/review").returncode,
                    state={x.name:oct(x.lstat().st_mode&0o777) for x in state.iterdir()})
            rows[case]=results
        bad=[name for name,r in rows.items() if r["v9"]!=r["direct"] or r["v9"]!=r["public"]]
        print(json.dumps(dict(count=len(rows),differences=bad,cases=rows),indent=2).replace(str(home),"<fixture>"))
        assert all(not rows[k]["v9"]["kept"] for k in ("apply","artifact"))
        assert all(rows[k]["v9"]["kept"] for k in rows if k not in ("apply","artifact"))
        assert not bad,bad
if __name__=="__main__":run(*map(Path,sys.argv[1:]))
