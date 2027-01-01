"""A separate build uses the same synthetic future clock as v9. No clock changes on the host."""
import contextlib,datetime,hashlib,json,os,re,shutil,subprocess,sys,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone,ROOT

def run(work,kit):
    os.umask(0o077)
    future=int(time.time())+864000
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        base=Path(d)
        home=base/"case"
        with contextlib.redirect_stdout(sys.stderr):
            runner=Standalone(work,base)
        (runner.bin/"python3").unlink()
        (base/"config").mkdir()
        (base/"native-bin").mkdir()
        direct=base/"native-bin/disk-gc"
        shutil.copy2(kit/"bin/disk-gc",runner.bin/"disk-gc")
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            src=Path(tmp)
            for f in (work/"src").iterdir():
                if f.name=="lib":shutil.copytree(f,src/"lib")
                elif f.suffix in (".blood",".h",".c"):shutil.copy2(f,src/f.name)
            for f in src.glob("sweep_*.blood"):
                f.write_text(f.read_text().replace("std.time.wall_ns()",f"{future}000000000i64"))
            env=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),BLOOD_OFFLINE="1",PATH="/usr/bin:/bin:/usr/sbin:/sbin",
                     CLANG_MODULE_CACHE_PATH=str(work/"clang"))
            subprocess.run([work/"compiler/blood","build","conductor.main","--release","--offline","-o",direct],env=env,cwd=src,check=True,stdout=sys.stderr)
        v9=base/"v9"
        (v9/"config").mkdir(parents=True)
        shutil.copytree(ROOT/"conductor_orca",v9/"conductor_orca",ignore=shutil.ignore_patterns("__pycache__"))
        ref=f'import sys,time;sys.path.insert(0,{str(v9)!r});from conductor_orca import disk_gc; time.time=lambda:{future};sys.exit(disk_gc.main())'
        def tool(name,script):
            f=runner.bin/name
            f.write_text("#!/bin/sh\nset -eu\n"+script)
            f.chmod(0o500)
        tool("orca",'''case "$1 $2 $3" in
"orchestration worker-list --environment") /bin/cat "$HOME/workers";;
"bot list --environment") echo '{"ok":true,"result":{"bots":[{"id":"fixture"}]}}';;
"bot item list") echo '{"ok":true,"result":{"items":[]}}';;
*) exit 58;;
esac
''')
        tool("ps","echo fixture")
        tool("lsof",r"printf 'p100\000f1\000n/dev/null\000\n'")
        cases={}
        for name in ["ordinary","slot","git","git-staged","git-shared","private","dirty","corrupt-approval"]:
            results={}
            for stage in ["v9","direct","public"]:
                if home.exists():shutil.rmtree(home)
                home.mkdir()
                state=home/".conductor"
                state.mkdir()
                checkpoint="bbbbbbbb-0000-0000-0000-111111111111"
                path=state/"claude-dispatch"/checkpoint/"scratch" if name=="slot" else state/"scratch"/checkpoint
                path.mkdir(parents=True)
                config=dict(approved_by="fixture-owner",approved_ref="item:7",slots_expire_from="2026-01-01T00:00:00Z",
                            durable_repos=[],report_only_patterns={"playpark":["private-company-fixture"]})
                def write(f,data):f.write_text(json.dumps(data)+"\n")
                ledger=state/"orca-ledger.jsonl"
                write(ledger,dict(dispatch_event="dispatch",checkpoint_id=checkpoint,dispatch="D",item=7,company="personal",
                                  worktree_path=str(home/"work"),ts="2026-12-01T00:00:00Z"))
                (state/"keep.tsv").write_text("item:9\tsafe\tfixture\t2026-12-01\n")
                worker=dict(dispatchId="D",dispatchStatus="completed",workerState="succeeded",worktreeId="id:repo::"+str(home/"work"))
                write(home/"workers",dict(ok=True,result=dict(scope=dict(source="all"),page=dict(total=1),workers=[worker])))
                env=dict(PATH=str(runner.bin),HOME=str(home),TMPDIR=str(home),ORCA=str(runner.bin/"orca"),ORCA_LEDGER=str(ledger),
                         POLICY_DIR=str(home/"absent"),OMP_CONFIG=str(home/"missing"),GIT_AUTHOR_NAME="Tester",GIT_AUTHOR_EMAIL="t@example.invalid",
                         GIT_COMMITTER_NAME="Tester",GIT_COMMITTER_EMAIL="t@example.invalid",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",
                         GIT_AUTHOR_DATE="2026-12-02T06:30:00Z",GIT_COMMITTER_DATE="2026-12-02T06:30:00Z",
                         GIT_ALLOW_PROTOCOL="none",COLUMNS="80",PYTHONDONTWRITEBYTECODE="1")
                def git(cwd,*args):
                    return subprocess.check_output(["/usr/bin/git",*args],cwd=cwd,env=env,stderr=subprocess.PIPE).decode().strip()
                (path/"unit.txt").write_text("synthetic")
                if name=="private":(path/"private-company-fixture").mkdir()
                if name.startswith("git") or name=="dirty":
                    git(path,"init","-q","-b","main");git(path,"add","unit.txt");git(path,"commit","-qm","fixture")
                    if name=="git-shared":
                        durable=home/"durable"
                        durable.mkdir()
                        (durable/"unit.txt").write_text("synthetic")
                        git(durable,"init","-q","-b","main");git(durable,"add","unit.txt");git(durable,"commit","-qm","fixture")
                        config["durable_repos"]=[str(durable)]
                        git(path,"commit","--allow-empty","-qm","new commit")
                    head=git(path,"rev-parse","HEAD")
                    if name in ("git-staged","dirty"):(path/"unit.txt").write_text("changed")
                    if name=="git-staged":git(path,"add","unit.txt")
                for target in (base,v9):write(target/"config/retention.json",config)
                def invoke(*flags):
                    args=["sweep",*flags]
                    if stage=="v9":
                        profile='(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))(deny file-write*)(allow file-write* (subpath "'+str(home)+'") (literal "/dev/null"))(deny process-exec (subpath "/Applications/Orca.app"))'
                        p=subprocess.run(["/usr/bin/sandbox-exec","-p",profile,sys.executable,"-IB","-c",ref,*args],cwd=home,env=env,capture_output=True,timeout=30)
                    else:p=runner(home,env,["disk-gc" if stage=="public" else str(direct),*args],True)
                    assert not p.stderr,(name,stage,p.stderr)
                    return p.returncode,json.loads((state/"storage-report.json").read_text())
                status,doc=invoke()
                assert not status and len(doc["entries"])==1,(name,stage,status,doc["errors"])
                fingerprint=doc["entries"][0]["fingerprint"]
                args=["--apply"]
                if name!="slot":
                    approval=home/"approved"
                    if name=="corrupt-approval":fingerprint="0"*64
                    approval.write_text(str(path)+"\t"+fingerprint+"\n")
                    args+=["--approve-file",str(approval),"--approved-ref","fixture"]
                status,doc=invoke(*args)
                bundles=[]
                for file in state.rglob("*.bundle"):
                    assert file.stat().st_mode&0o777==0o600
                    assert head in git(home,"bundle","list-heads",str(file))
                    bundles.append(file.name)
                row=doc["entries"][0]
                results[stage]=dict(code=status,reasons=row["reasons"],kind=row["kind"],modified=row["modified_files"],git=row["git_reason"],
                                   bundles=bundles,kept=path.exists(),removed=row["removed"],errors=doc["errors"],refused=doc["apply_refused"],
                                   leftovers=doc["stage_leftovers"])
            cases[name]=results
        bad=[name for name,r in cases.items() if r["v9"]!=r["direct"] or r["v9"]!=r["public"]]
        print(json.dumps(dict(clock="test-only plus 10 days",differences=bad,cases=cases),indent=2).replace(str(home),"<fixture>"))
        for side in ["v9","direct","public"]:
            for name in cases:assert cases[name][side]["kept"]==(name in ("git-staged","private","corrupt-approval")),(name,side)
            for name in ["git","git-shared","dirty"]:assert len(cases[name][side]["bundles"])==1
        assert not bad,bad
if __name__=="__main__":run(*map(Path,sys.argv[1:]))
