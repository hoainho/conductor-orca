"""Explicit Python hook integrations only. Never run commands supplied in payloads."""
import contextlib,io,json,os,shlex,shutil,subprocess,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.resolve()))
from standalone_cases import Standalone,ROOT

def run(work,candidate):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="hook test ") as d:
        base=Path(d)
        with contextlib.redirect_stdout(io.StringIO()): runner=Standalone(work,base)
        (base/"native-bin").mkdir()
        tool="install-claude-hooks"
        shutil.copy2(candidate/"native-bin"/tool,base/"native-bin"/tool)
        shutil.copytree(ROOT/"hooks/claude-code",base/"hooks/claude-code")
        # Some v9 hooks resolve shared scope rules from the toolkit.
        shutil.copytree(ROOT/"conductor_orca",base/"conductor_orca",ignore=shutil.ignore_patterns("__pycache__"))
        guard=base/"hooks/claude-code/conductor_guard.py"
        home=base/"case"
        repo=home/"project"
        env=dict(HOME=str(home),PATH=str(Path(sys.executable).parent)+":/usr/bin:/bin",CLAUDE_PROJECT_DIR=str(repo),
            GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_OPTIONAL_LOCKS="0",GIT_ALLOW_PROTOCOL="none",
            CONDUCTOR_FILES_IN_SCOPE='["src/*"]')
        results={}
        for stage,source in [("v9",ROOT),("direct",work),("public",candidate)]:
            shutil.copy2(source/"bin"/tool,runner.bin/tool)
            repo.mkdir(parents=True)
            subprocess.run(["/usr/bin/git","init","-q",repo],env=env,check=True)
            external=home/"trusted guard"
            external.write_text('import sys,json\nprint(json.dumps({"decision":"block","reason":"external guard"}))\nsys.exit(2)\n')
            external.chmod(0o600)
            custom=["python3","-I",str(external),"pre"]
            config=repo/".claude/settings.json"
            config.parent.mkdir()
            original=json.dumps({"hooks":{"PreToolUse":[{"matcher":"Read","hooks":[{"type":"command","command":shlex.join(custom)}]}]}})
            config.write_text(original)
            def install(mode):
                args=[tool,"project",mode,"--apply"] if mode=="--remove" else [tool,"project","--apply"]
                if stage=="v9":
                    r=subprocess.run([sys.executable,"-IB",runner.bin/tool,*args[1:]],cwd=home,env=env,capture_output=True)
                else: r=runner(home,env,args,True)
                assert r.returncode==0,(args,r.stderr)
            install("--apply")
            hooks=json.loads(config.read_text())["hooks"]
            commands=[shlex.split(h["command"]) for e in hooks["PreToolUse"] for h in e["hooks"]]
            ours=["python3","-I",str(guard),"pre"]
            assert custom in commands and ours in commands
            profile=f'(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath {json.dumps(str(home))}) (literal "/dev/null"))(deny file-read* (subpath "/Users"))(deny process-exec (subpath "/Applications/Orca.app"))'
            rows=[]
            def attempt(label,argv,data):
                p=subprocess.run(["/usr/bin/sandbox-exec","-p",profile,*argv],cwd=repo,env=env,input=data,capture_output=True,timeout=10)
                rows.append(dict(label=label,code=p.returncode,out=p.stdout.decode(),err=p.stderr.decode()))
                return p
            assert attempt("external",custom,b"{}").returncode==2
            assert external.stat().st_mode&0o777==0o600
            assert attempt("malformed",ours,b"{").returncode==2
            def event(name,**fields):
                return json.dumps(dict(session_id="synthetic",hook_event_name="PreToolUse",tool_name=name,cwd=str(repo),tool_input=fields)).encode()
            assert attempt("read",ours,event("Read",file_path="src/ok")).returncode==0
            denied=attempt("wrong-scope",ours,event("Write",file_path=str(repo/"foreign"),content="fixture"))
            assert json.loads(denied.stdout)["hookSpecificOutput"]["permissionDecision"]=="deny",denied
            assert not (repo/"foreign").exists()
            ledger=home/".conductor/hook-flags.jsonl"
            assert ledger.is_file()
            rows.append(dict(label="audit",mode=oct(ledger.stat().st_mode&511),flags=[json.loads(s)["flag"] for s in ledger.read_text().splitlines()]))
            blocked=subprocess.run(["/usr/bin/sandbox-exec","-p",runner.profile,sys.executable,*ours[1:]],cwd=repo,env=env,input=b"{}",capture_output=True)
            assert blocked.returncode and b"permitted" in blocked.stderr,blocked
            install("--remove")
            assert config.read_text()==original
            results[stage]=rows
            shutil.rmtree(home)
        assert results["v9"]==results["direct"]==results["public"],results
        print(json.dumps(results,indent=2).replace(d,"<fixture>"))

if __name__=="__main__":run(Path(sys.argv[1]),Path(sys.argv[2]))
