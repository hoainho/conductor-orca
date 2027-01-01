"""Paired process comparisons. No Python installation is readable by the Blood child."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tests/compatibility"),str(ROOT/"blood")]
import run as fixture
import git_cases
from standalone_build import COMMANDS

class Standalone:
    def __init__(self,work,base):
        self.base=base
        self.bin=base/"bin"
        self.bin.mkdir()
        for name in COMMANDS:
            shutil.copyfile(work/"bin"/name,self.bin/name)
            (self.bin/name).chmod(0o755)
            dependencies=subprocess.check_output(["otool","-L",self.bin/name],text=True)
            assert "python" not in dependencies.lower()
        (self.bin/"git").symlink_to("/usr/bin/git")
        self.profile='''(version 1)(allow default)
            (deny network*)
            (deny file-write*)
            (allow file-write* (literal "/dev/null"))
            (deny file-read* (subpath "/Users") (subpath "/Library/Frameworks/Python.framework")
                  (regex #"[Pp]ython") (regex #"\\.py[co]$"))
            (deny process-exec (regex #"[Pp]ython") (subpath "/Applications/Orca.app"))'''
        for program in (sys.executable,"/usr/bin/python3"):
            result=subprocess.run(["/usr/bin/sandbox-exec","-p",self.profile,program,"-I","-S","-c","pass"],
                                  cwd=base,env={"PATH":str(self.bin)},capture_output=True)
            assert result.returncode and b"permitted" in result.stderr,result
        print("no Python child or runtime library access, no network, bin links",dependencies.splitlines()[1:])

    def __call__(self,home,env,argv,write=False,stdin=None):
        profile=self.profile
        if write:
            profile+=f'(allow file-write* (subpath {json.dumps(str(home))}))'
        return subprocess.run(["/usr/bin/sandbox-exec","-p",profile,self.bin/argv[0],*argv[1:]],
                    cwd=home,env=dict(env,PATH=str(self.bin)),capture_output=True,input=stdin or b"",timeout=15)


def reference(home,env,argv,stdin=None):
    return subprocess.run([sys.executable,"-I","-B",ROOT/"bin"/argv[0],*argv[1:]],cwd=home,env=env,
                          capture_output=True,input=stdin or b"",timeout=15)


def snapshot(home):
    return {str(p.relative_to(home)):(p.lstat().st_mode,os.readlink(p) if p.is_symlink()
            else None if p.is_dir() else p.read_bytes()) for p in home.rglob("*")}


def compare(home,env,runner,args):
    before=snapshot(home)
    a=reference(home,env,args)
    after=snapshot(home)
    assert after==before,args
    b=runner(home,env,args)
    assert snapshot(home)==after,args
    for key in ("stderr","stdout","returncode"):
        x,y=getattr(a,key),getattr(b,key)
        assert x==y,(args,key,x,y)
    return a


def profile_cases(runner,home,env):
    original=home/"policy/aliases.json"
    data=json.loads(original.read_text())
    target=home/"policy/profiles/personal.json"
    saved=target.read_bytes()
    base=original.read_bytes()
    mode=original.stat().st_mode & 0o777
    for cutoff in ["2026-02-30","2026-01-01","2026-03-03T00:00:00Z",None]:
        target.write_text(json.dumps(dict(json.loads(saved),require_outcome_from=cutoff)))
        compare(home,env,runner,["policy-check"])
    target.write_bytes(saved)
    data["profiles"]["other"]=dict(data["profiles"]["personal"])
    data["unassigned_ssh_aliases"]=["Github-personal"]
    original.write_text(json.dumps(data))
    for args in [[],["--json"]]:
        compare(home,env,runner,["policy-check",*args])
    original.write_bytes(base)
    compare(home,dict(env,POLICY_DIR=str(home/"missing")),runner,["policy-check"])
    compare(home,dict(env,OMP_CONFIG=str(home/"missing")),runner,["policy-check"])
    route=home/"broken.yml"
    route.write_text('modelRoles: {implement: minimax-code/foo}\nretry: {fallbackChains: {x: [minimax-code/foo]}}\n')
    compare(home,dict(env,OMP_CONFIG=str(route)),runner,["policy-check","--json"])
    print("policy comparisons",12)
    args=["new-profile","demo","--bot","O'Hiển","--root","~/new root"]
    for cmd in [args,args[:1],args[:1]+["Bad"]+args[2:],args+["--bot"," "],args+["--apply","--root","report.json"]]:
        compare(home,env,runner,cmd)
    profile=home/"policy/profiles/demo.json"
    apply=[*args,"--apply"]
    for run in [reference,lambda h,e,c:runner(h,e,c,True)]:
        r=run(home,env,apply)
        assert r.returncode==0,(run,r)
        repeat=run(home,env,apply)
        assert repeat.returncode==2
        state=(snapshot(home),r.stdout,r.stderr,repeat.stdout,repeat.stderr)
        if run==reference: expected=state
        else: assert state==expected,(state[1:],expected[1:])
        profile.unlink()
        original.write_bytes(base)
        original.chmod(mode)
        (home/"new root").rmdir()
    # Non-writable parent permits exclusive creation inside profiles, then fails alias staging.
    (home/"policy").chmod(0o500)
    try:
        for run in [reference,lambda h,e,c:runner(h,e,c,True)]:
            failed=run(home,env,apply)
            assert failed.returncode==2 and b"Permission denied" in failed.stderr,failed
            assert not profile.exists() and original.read_bytes()==base and not list((home/"policy").glob(".new-profile*"))
    finally:
        (home/"policy").chmod(0o700)
    assert runner(home,env,apply,True).returncode==0
    print("profile comparisons 5 read-only + apply, duplicate, rollback and recovery")


def identity_cases(runner,home,env):
    repo=home/"project dir"
    alias=home/"ids.json"
    ok=dict(git_emails=["test@example.invalid"],ssh_aliases=["mine"],remote_prefixes=["https://example.invalid/team/"])
    wrong=dict(git_emails=["other@example.invalid"],ssh_aliases=["other"],remote_prefixes=[])
    alias.write_text(json.dumps(dict(profiles=dict(me=ok,other=wrong,empty={}),unassigned_ssh_aliases=["free"])))
    env=dict(env,PATH="/usr/bin:/bin",ALIASES_JSON=str(alias),GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",
             GIT_ALLOW_PROTOCOL="file",GIT_OPTIONAL_LOCKS="0",GIT_CONFIG_COUNT="2",GIT_CONFIG_KEY_0="user.name",
             GIT_CONFIG_VALUE_0="Tester",GIT_CONFIG_KEY_1="user.email",GIT_CONFIG_VALUE_1="test@example.invalid")
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["/usr/bin/git",*args],cwd=repo,env=env,text=True).strip()
    guard=["alias-guard","me",str(repo)]
    compare(home,env,runner,guard)
    git("init","-q","-b","main")
    compare(home,env,runner,guard)
    git("commit","--allow-empty","-qm","base")
    git("remote","add","origin","git@mine:repo")
    compare(home,env,runner,guard)
    for profile in ["unknown","empty"]:
        compare(home,env,runner,["alias-guard",profile,str(repo)])
    git("checkout","-qb","dev")
    git("commit","--allow-empty","-qm","change","--author=Other <other@example.invalid>")
    compare(home,env,runner,guard)
    compare(home,dict(env,GIT_CONFIG_VALUE_1="other@example.invalid"),runner,guard)
    git("remote","add","upstream","ssh://user@other:44/test")
    compare(home,env,runner,guard)
    for url in ["git@free:team","git@mine:repo","https://example.invalid/no"]:
        args=guard+["--pre-push","origin",url]
        stdin=("ignored\nrefs/heads/dev "+git("rev-parse","HEAD")+" refs/heads/main "+git("rev-parse","main")+"\n").encode()
        a=reference(home,env,args,stdin)
        b=runner(home,env,args,stdin=stdin)
        assert (a.stdout,a.stderr,a.returncode)==(b.stdout,b.stderr,b.returncode),(a,b)
        assert json.loads(a.stdout)["checks"]["commit_authors"]["commits"]==1
    print("identity comparisons 11 incl synthetic pre-push stdin")
    args=["install-pre-push",str(repo),"--profile","o'ne $(literal)"]
    hook=repo/".git/hooks/pre-push"
    import shlex
    for run,root in [(reference,ROOT),(lambda h,e,c:runner(h,e,c,True),runner.base)]:
        results=[]
        for argv in (args,args,[*args,"--force","--profile","plain"]):
            r=run(home,env,argv)
            assert hook.is_file(),r
            script=hook.read_text().replace(shlex.quote(str(root/"bin/alias-guard")),"<GUARD>")
            results.append((r.returncode,r.stdout,r.stderr,script,hook.stat().st_mode & 0o777))
        assert [r[0] for r in results]==[0,2,0] and results[-1][-1]==0o755
        if run==reference: expected=results
        else: assert results==expected,(results,expected)
        hook.unlink()
    print("hook comparisons 3, path-normalized text, mode, conflict and force")


def alert_cases(runner,home,env):
    sender=home/"sender"
    sender.write_text("""#!/bin/sh
set -eu
test "$1" = orchestration && test "$2" = send && test "$3" = --to && test "$4" = bot:BOSS || exit 77
test "$5" = --type && test "$6" = status && test "$7" = --subject && test "$8" = 'Cảnh báo quota' || exit 77
test "$9" = --body-file && test "${11}" = --json || exit 77
/bin/cat "${10}" >> sent
/bin/cat "$QUOTA_ALERT_STATE" >> checkpoint
case "$DELIVERY" in
    ok) echo '{"ok":true}' ;;
    reject) echo '{"ok":false}'; exit 1 ;;
    unknown) echo unreadable; exit 1 ;;
    *) exit 77 ;;
esac
""")
    sender.chmod(0o700)
    omp=home/"usage-tool"
    omp.write_text('#!/bin/sh\n[ "$*" = "usage --json" ] || exit 77\n/bin/cat usage.json\n')
    omp.chmod(0o700)
    env=dict(env,ORCA=str(sender),OMP=str(omp))
    fixture.write(home/"usage.json",fixture.usage(.1))
    compare(home,env,runner,["quota-alert","--print"])
    for bad in ["missing.json","invalid.json"]:
        compare(home,env,runner,["quota-alert","--print","--usage-file",bad])
    source=fixture.usage(.1)
    for r in source["reports"]: r.pop("metadata")
    for row in [source,fixture.usage(.14565,.101),fixture.usage(.1,.25)]:
        fixture.write(home/"usage.json",row)
        compare(home,env,runner,["quota-alert","--usage-file","usage.json","--print"])
    print("alert read-only comparisons 11")
    prior=None
    state=home/"alert.json"
    lock=home/"alert.json.lock"
    for group in ["transition","retry","ambiguous","interrupted"]:
        for run in [reference,lambda h,e,c:runner(h,e,c,True)]:
            for name in (state,lock,home/"sent",home/"checkpoint"):
                name.unlink(missing_ok=True)
            if group=="interrupted":
                assert prior
                state.write_bytes(prior)
            outcomes=[]
            for label,cmd,data,*delivery in fixture.cases()[group]:
                fixture.write(home/"usage.json",data)
                r=run(home,dict(env,DELIVERY=delivery[0] if delivery else "ok"),cmd.split())
                assert state.is_file() and lock.is_file(),(label,run,r)
                assert not list(home.glob("quota-notice-*"))
                actual={p.name:(p.stat().st_mode & 0o777,p.read_bytes()) for p in (state,lock,home/"sent",home/"checkpoint") if p.is_file()}
                if label=="rejected" and run==reference: prior=actual["checkpoint"][1]
                outcomes.append((label,r.returncode,r.stdout,r.stderr,actual))
            if run==reference: baseline=outcomes
            else:
                for a,b in zip(baseline,outcomes):
                    for key in range(5):
                        assert a[key]==b[key],(a[0],key,a[key],b[key])
        print(group,[x[1] for x in outcomes])


def pick_cases(runner,home,env):
    # v9 explicitly invokes an interpreter on this one external integration.
    # The same file is an executable shell fixture for the sandboxed child.
    external=home/"status-tool"
    external.write_text('''#!/bin/sh
""":"
[ "$*" = "status --json" ] || exit 77
exec /bin/cat status.json
":"""
import sys
assert sys.argv[1:]==["status","--json"]
print(open("status.json").read())
''')
    workers=home/"workers-tool"
    workers.write_text('#!/bin/sh\n[ "$*" = "orchestration worker-list --terminal-state active --limit 100 --json" ] || exit 77\nexec /bin/cat workers.json\n')
    for tool in [workers,external]:
        tool.chmod(0o700)
    env=dict(env,CONDUCTOR=str(external),ORCA=str(workers),OMP=str(home/"usage-tool"))
    fixture.write(home/"workers.json",dict(result=dict(workers=[])))
    fixture.write(home/"status.json",dict(blocked=[],running=[]))
    fixture.write(home/"usage.json",fixture.usage(.8))
    count=0
    def test(args):
        nonlocal count
        compare(home,env,runner,["pick",*args.split()])
        count+=1
    for args in ["personal implement --json","personal implement","personal implement --json --chain-order",
                 "personal verify --against devin/claude-sonnet --json","personal chore --json","personal review --json",
                 "personal review --against devin --json","personal review --against devin/gpt-6 --json",
                 "personal badrole --json","nosuch implement --json"]:
        test(args)
    for rows in [4*[dict(status="running")],2*[dict(model="devin/example")],[dict(status="dead"),dict(liveness="live",model="codex/x")],[]]:
        fixture.write(home/"workers.json",dict(workers=rows))
        test("personal implement --json")
    for usage in [fixture.usage(.1),fixture.usage(0),dict(reports=[]),fixture.usage(.9,.05)]:
        fixture.write(home/"usage.json",usage)
        test("personal implement --json --chain-order")
        test("personal review --against devin/gpt-6 --json")
    fixture.write(home/"usage.json",fixture.usage(.1))
    fixture.write(home/"gate.json",dict(schema=2,exhaustion_mode=True,accounts={}))
    test("personal implement --chain-order --json")
    fixture.write(home/"gate.json",dict(schema=2,exhaustion_mode=True,accounts={"devin/absent":dict(pool="devin")}))
    test("personal implement --chain-order --json")
    print("pick comparisons",count)


def ledger_cases(runner,home,env):
    from uuid import UUID
    from datetime import datetime
    env=dict(env,PATH="/usr/bin:/bin",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",GIT_ALLOW_PROTOCOL="file",
             GIT_OPTIONAL_LOCKS="0")
    ledger=home/"ledger.jsonl"
    base=["ledger-append"]
    compare(home,env,runner,base+["result","--help"])
    compare(home,env,runner,base+["invalid.json"])
    compare(home,env,runner,base+["record.json"])
    policy=home/"policy"
    for args in [["init","-q"],["add","."],["-c","user.email=bot@example.invalid","-c","user.name=Test","commit","-qm","fixture"]]:
        subprocess.run(["/usr/bin/git",*args],env=env,cwd=policy,check=True)
    stub=home/"lookup"
    stub.write_text("""#!/bin/sh
test "$*" = 'orchestration worker-show --environment local --dispatch fixture-dispatch --json --full' || exit 77
echo lookup >> lookups
/bin/cat show.json
""")
    stub.chmod(0o700)
    env=dict(env,ORCA=str(stub))
    sample=json.loads((home/"record.json").read_text())
    launch=dict(sample,task="t1",dispatch_event="dispatch",event_type="update",outcome="pending",bot="fixture",lineage="trace")
    prefix="result --profile personal --dispatch fixture-dispatch --outcome "
    accept=prefix+"accepted --evidence test:green"
    correction=prefix+"send_back --evidence review:fix"
    for run in [reference,lambda h,e,c,stdin:runner(h,e,c,True,stdin)]:
        ledger.write_bytes(b'{"historical":true}\ninvalid\xff')
        (home/"lookups").unlink(missing_ok=True)
        results=[]
        for args,status,code in [
                ("-","running",0),("-","running",2),(accept,"running",2),(accept,"completed",0),
                (accept,"completed",0),(correction,"completed",2),(correction+" --replace 2","completed",2),
                (accept+" --replace 4","completed",2),(correction+" --replace 4","completed",0),
                (correction,"completed",0),(accept+" --replace 4","completed",2),(accept+" --replace 0","completed",2)]:
            event=dict(id="fixture-dispatch",taskId="t1",status=status,completedAt="2026-11-23T12:01:00Z",
                       dispatchedAt="2026-11-23T12:00:00Z")
            fixture.write(home/"show.json",dict(ok=True,result=dict(worker=dict(state="succeeded"),dispatch=event)))
            before=ledger.read_bytes()
            p=run(home,env,base+args.split(),json.dumps(launch).encode())
            assert p.returncode==code,(args,p)
            after=ledger.read_bytes()
            assert after.startswith(before) and (not code or after==before)
            lines=[json.loads(x) for x in after.splitlines()[2:]]
            if not code:
                assert json.loads(p.stdout)==lines[-1]
            for row in lines[1:]:
                assert UUID(row["run_id"]).version==4 and datetime.fromisoformat(row["ts"]).tzinfo
                row.update(run_id="uuid4",ts="now")
            calls=(home/"lookups").read_text() if (home/"lookups").exists() else ""
            results.append((p.returncode,p.stderr,lines,calls,ledger.stat().st_mode))
        if run==reference: baseline=results
        else:
            for i,(a,b) in enumerate(zip(baseline,results)):
                assert a==b,(i,a,b)
    print("ledger comparisons 3 read-only + 12 transitions incl damaged tail and correction")


def reserve_cases(runner,home,env):
    stub=home/"item-lookup"
    stub.write_text("""#!/bin/sh
set -eu
echo "$*" >> requests
case "$*" in
 "bot item show 27 --environment local --json") /bin/cat first ;;
 "bot item show 27 --environment local --after old --json") /bin/cat second ;;
 *) exit 77 ;;
esac
""")
    stub.chmod(0o700)
    env=dict(env,ORCA=str(stub))
    def page(file,number,event,actor,cursor):
        row=dict(id=event,actor=dict(kind=actor),kind="commented",data=dict(text="synthetic"))
        fixture.write(home/file,dict(ok=True,result=dict(item=dict(number=number),events=[row],nextCursor=cursor)))
    page("first",27,"old","worker","old")
    path=home/"overrides.json"
    lock=home/"overrides.json.lock"
    calls=home/"requests"
    add="add --pool devin --roles review,verify --floor 0.00 --expires 2027-01-01T00:00:00Z --while-exhausted openai-codex --item 27 --event e2"
    remove="remove --item 27 --event e2"
    for run in [reference,lambda h,e,c:runner(h,e,c,True)]:
        for f in (path,lock,calls): f.unlink(missing_ok=True)
        results=[]
        for cmd,actor,expected in [
            ("list","owner",0),(add.replace("review,verify","implement"),"owner",2),
            (add.replace("0.00","0.8"),"owner",2),(add.replace("2027","2025"),"owner",2),
            (add,"worker",2),(add,"owner",0),("list","owner",0),("list","worker",0),
            (add.replace("0.00","0.05"),"owner",0),(remove,"owner",0),(remove,"owner",1)]:
            page("second",27,"e2",actor,None)
            r=run(home,env,["reserve-override",*cmd.split()])
            assert r.returncode==expected,(cmd,r)
            results.append((r.returncode,r.stdout,r.stderr,[(p.stat().st_mode,p.read_bytes()) if p.exists() else None for p in (path,lock,calls)]))
        if run==reference: baseline=results
        else:
            for i,(a,b) in enumerate(zip(baseline,results)):
                assert a==b,(i,a,b)
    path.chmod(0o644)
    compare(home,env,runner,["reserve-override","list"])
    path.unlink()
    path.symlink_to(home/"record.json")
    compare(home,env,runner,["reserve-override","list"])
    print("reserve comparisons 13 incl refusal, owner pagination, replacement, removal, mode and symlink")


def exercise(runner,home):
    env=fixture.setup(home)
    env["COLUMNS"]="160"
    for name in COMMANDS:
        for args in [["--help"],["--fixture-invalid-option"]]:
            compare(home,env,runner,[name,*args])
    for args in [[],["--json"],["--j"]]: compare(home,env,runner,["policy-check",*args])
    profile_cases(runner,home,env)
    identity_cases(runner,home,env)
    for row in [fixture.usage(0.1),fixture.usage(0.0),fixture.usage(1),fixture.usage(.15,.15),{"reports":[]}]:
        fixture.write(home/"usage.json",row)
        compare(home,env,runner,["quota-alert","--usage-file","usage.json","--print"])
    alert_cases(runner,home,env)
    pick_cases(runner,home,env)
    ledger_cases(runner,home,env)
    reserve_cases(runner,home,env)
    expected=json.loads((fixture.HERE/"expected.json").read_text())
    hits=0
    for label,row in expected.items():
        if row["argv"][0]!="report-check":continue
        r=compare(home,env,runner,row["argv"])
        assert (r.returncode,r.stdout.decode(),r.stderr.decode())==(row["exit"],row["stdout"],row["stderr"]),label
        hits+=1
    print("frozen report observations",hits)
    assert hits==13
    git_cases.exercise(None,runner)


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="standalone ",dir="/private/tmp") as tmp:
        base=Path(tmp)
        home=base/"case"
        home.mkdir()
        exercise(Standalone(Path(sys.argv[1]).resolve(),base),home)
