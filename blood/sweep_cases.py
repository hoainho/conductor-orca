"""Exercise the executable sweep, including recovery and process, Git and account boundaries."""
import contextlib,datetime,hashlib,json,os,re,shutil,subprocess,sys,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone,ROOT

def run(work,kit):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp") as d:
        base=Path(d)
        home=base/"case"
        with contextlib.redirect_stdout(sys.stderr):
            runner=Standalone(work,base)
        (runner.bin/"python3").unlink()
        (base/"config").mkdir()
        (base/"native-bin").mkdir()
        direct=base/"native-bin/disk-gc"
        shutil.copy2(kit/"native-bin/disk-gc",direct)
        assert direct.read_bytes()==(runner.bin/"disk-gc").read_bytes()
        shutil.copy2(kit/"bin/disk-gc",runner.bin/"disk-gc")
        v9=base/"v9"
        (v9/"bin").mkdir(parents=True)
        (v9/"config").mkdir()
        shutil.copytree(ROOT/"conductor_orca",v9/"conductor_orca",ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT/"bin/disk-gc",v9/"bin/disk-gc")
        def tool(name,script):
            f=runner.bin/name
            f.write_text("#!/bin/sh\nset -eu\n"+script)
            f.chmod(0o500)
        tool("orca",'''case "$1 $2 $3" in
"orchestration worker-list --environment") /bin/cat "$HOME/workers";;
"bot list --environment") echo '{"ok":true,"result":{"bots":[{"id":"fixture"}]}}';;
"bot item list") /bin/cat "$HOME/items";;
"bot item show") /bin/cat "$HOME/show";;
*) exit 58;;
esac
''')
        tool("ps",'''/bin/cat "$HOME/processes"\n''')
        tool("lsof",'''/bin/cat "$HOME/handles"\n''')
        def normalize(doc):
            assert doc.pop("free_bytes")>0
            doc.pop("elapsed_seconds")
            dt=datetime.datetime.fromisoformat(doc.pop("generated_at")).timestamp()
            assert abs(dt-time.time())<60
            for section in ["entries","deletions","owner_review"]:
                for row in doc[section]:
                    age=row.pop("age_days")
                    assert -1/86400<age<15
                    stamp=round((dt-age*86400)*1e9)
                    if row["path"].endswith("calls-a.json") and age>=7:
                        assert abs(stamp-when*10**9)<2048
                        assert hashlib.sha256(f'{row["files"]}:{row["allocated_bytes"]}:{when*10**9}'.encode()).hexdigest()==row["fingerprint"]
                    assert len(row.pop("fingerprint"))==64
                    row["age_ge_7"]=age>=7
            return doc
        cases={}
        when=int(time.time()-10*86400)
        for name in ["help","missing-state","unsupported","invalid-pair","owner","dry","apply","recent","symlink",
                     "open-item","active","unknown-process","incomplete","empty-ledger","bad-keep","private",
                     "intent","delete","conflict","wrong-inode","unsafe-stage","stale","bad-approval","bad-regex",
                     "metadata","git","git-staged","unsafe-config","git-loan","worker-on-unit","keep","busy-hook"]:
            records={}
            for stage in ["v9","direct","public"]:
                if home.exists():shutil.rmtree(home)
                home.mkdir()
                state=home/".conductor"
                state.mkdir()
                checkpoint="11111111-2222-3333-4444-555555555555"
                scratch=state/"scratch"/checkpoint
                hook=state/"hook-flags.jsonl.calls-a.json"
                hook.write_text("unchanged")
                if name!="recent":os.utime(hook,(when,when))
                if name=="symlink":
                    hook.unlink();hook.symlink_to(home/"sentinel")
                (home/"sentinel").write_text("safe")
                def write(f,doc):
                    f.write_text(json.dumps(doc)+"\n")
                config=dict(approved_by="owner",approved_ref="item:1" if name!="owner" else "",durable_repos=[],
                            report_only_patterns={"playpark":["("] if name=="bad-regex" else ["fixture-private-company"]})
                for target in [v9,base]:write(target/"config/retention.json",config)
                doc=state/"storage-report.json"
                if name=="stale":write(doc,dict(generated_at="2001-01-01T00:00:00Z"))
                ledger=state/"orca-ledger.jsonl"
                write(ledger,dict(dispatch_event="dispatch",checkpoint_id=checkpoint,dispatch="D",item=33,company="personal",
                                  worktree_path=str(home/"work"),ts="2026-12-01T00:00:00Z"))
                if name=="empty-ledger":ledger.write_text("")
                (state/"keep.tsv").write_text("" if name=="bad-keep" else "item:33\tsafe\towner\t2026-12-01\n" if name=="keep" else "item:56\tsafe\towner\t2026-12-01\n")
                worker=dict(dispatchId="D",dispatchStatus="dispatched" if name=="worker-on-unit" else "completed",
                            workerState="ready" if name=="worker-on-unit" else "succeeded",worktreeId="id:repo::"+str(home/"work"))
                write(home/"workers",dict(ok=True,result=dict(scope=dict(source="all"),page=dict(total=2 if name=="incomplete" else 1),workers=[worker])))
                write(home/"items",dict(ok=True,result=dict(items=[dict(number=7,status="active")] if name=="open-item" else [])))
                write(home/"show",dict(ok=True,result=dict(item=dict(number=7,status="active"),events=[dict(text=str(hook))])))
                (home/"handles").write_bytes(b'p100\x00f1\x00n/dev/null\x00\n')
                (home/"processes").write_text("cat "+str(hook) if name=="active" else "" if name=="unknown-process" else "synthetic")
                env=dict(PATH=str(runner.bin),HOME=str(home),TMPDIR=str(home),ORCA=str(runner.bin/"orca"),ORCA_LEDGER=str(ledger),
                         POLICY_DIR=str(home/"absent"),OMP_CONFIG=str(home/"missing"),GIT_AUTHOR_NAME="Tester",GIT_AUTHOR_EMAIL="t@example.invalid",
                         GIT_COMMITTER_NAME="Tester",GIT_COMMITTER_EMAIL="t@example.invalid",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",
                         GIT_ALLOW_PROTOCOL="none",COLUMNS="80",PYTHONDONTWRITEBYTECODE="1")
                flags=["--apply"]
                if name=="help":flags=["--help"]
                if name=="dry":flags=[]
                if name=="unsupported":flags+=["--metadata-only"]
                if name=="invalid-pair":flags+=["--approved-ref","x"]
                if name=="bad-approval":
                    (home/"approved").write_text(str(hook)+"\t"+"0"*64+"\n")
                    flags+=["--approved-ref","x","--approve-file",str(home/"approved")]
                if name in ("private","metadata","git","git-staged","unsafe-config","git-loan","worker-on-unit","keep"):
                    flags=[] if name!="metadata" else ["--metadata-only"]
                    scratch.mkdir(parents=True)
                    (scratch/"unit.txt").write_text("fixture")
                    if name=="private":(scratch/"fixture-private-company").mkdir()
                    if name in ("metadata","git","git-staged","unsafe-config","git-loan"):
                        def git(*args):
                            subprocess.run(["/usr/bin/git",*args],cwd=scratch,env=env,check=True,capture_output=True)
                        git("init","-q","-b","main")
                        git("add","unit.txt");git("commit","-qm","fixture")
                        (scratch/"unit.txt").write_text("modified")
                        (scratch/"other").touch()
                        if name=="git-staged":git("add","unit.txt")
                        if name=="unsafe-config":(scratch/".git/config").write_text("[filter]\n")
                        if name=="git-loan":(scratch/".git/objects/info/alternates").write_text(str(state/"scratch/x/objects")+"\n")
                payload=state/".sweep-stage/fixture/payload"
                if name in ("intent","delete","conflict","wrong-inode","unsafe-stage"):
                    payload.parent.mkdir(parents=True)
                    hook.rename(payload)
                    stat=payload.stat()
                    write(payload.parent/("delete" if name=="delete" else "intent"),
                          dict(source=hook.name,inode=[stat.st_dev,stat.st_ino+int(name=="wrong-inode")]))
                    if name=="conflict":hook.write_text("new file")
                    if name=="unsafe-stage":payload.parent.chmod(0o755)
                if name=="missing-state":shutil.rmtree(state);flags=[]
                if name=="busy-hook":
                    import fcntl
                    lock=Path(str(hook)+".lock").open("w")
                    fcntl.flock(lock,fcntl.LOCK_EX)
                args=["sweep",*flags]
                if stage=="v9":
                    profile='(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))(deny file-write*)(allow file-write* (subpath "'+str(home)+'") (literal "/dev/null"))(deny process-exec (subpath "/Applications/Orca.app"))'
                    p=subprocess.run(["/usr/bin/sandbox-exec","-p",profile,sys.executable,"-IB",v9/"bin/disk-gc",*args],cwd=home,env=env,capture_output=True,timeout=20)
                else:p=runner(home,env,["disk-gc" if stage=="public" else str(direct),*args],True)
                if name=="busy-hook":lock.close()
                assert (home/"sentinel").read_text()=="safe"
                out=re.sub(r"; [0-9.]+s; ","; <time>; ",p.stdout.decode())
                report=normalize(json.loads(doc.read_text())) if doc.exists() else None
                records[stage]=dict(code=p.returncode,out=out,err=p.stderr.decode(),report=report,hook=hook.read_text() if hook.exists() else None,
                                   payload=payload.exists(),mode=oct(doc.stat().st_mode&0o777) if doc.exists() else None)
            cases[name]=records
        bad=[name for name,r in cases.items() if r["v9"]!=r["direct"] or r["v9"]!=r["public"]]
        print(json.dumps(dict(count=len(cases),differences=bad,cases=cases),indent=2).replace(str(home),"<fixture>"))
        for side in ["v9","direct","public"]:
            assert cases["apply"][side]["hook"] is None
            assert cases["intent"][side]["hook"]=="unchanged"
            assert cases["conflict"][side]["hook"]=="new file" and cases["conflict"][side]["payload"]
            assert cases["wrong-inode"][side]["payload"]
            assert cases["git"][side]["report"]["entries"][-1]["unbacked_commits"]==1
        assert not bad,bad
if __name__=="__main__":run(*map(Path,sys.argv[1:]))
