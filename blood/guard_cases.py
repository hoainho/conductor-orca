"""Run the original hook fixtures and compare the actual processes, never their payload commands."""
import contextlib,hashlib,io,json,os,shlex,shutil,subprocess,sys,tempfile,types,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone,ROOT

def run(work,candidate):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="guard-cases-") as name:
        base=Path(name)
        home=base/"case"
        home.mkdir()
        temp=base/"tmp"
        temp.mkdir()
        tempfile.tempdir=str(temp)
        env=dict(HOME=str(home),PATH="/usr/bin:/bin",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_ALLOW_PROTOCOL="none",
                 TMPDIR=str(temp),GIT_OPTIONAL_LOCKS="0",LANG="en_US.UTF-8")
        os.environ.clear()
        os.environ.update(env)
        with contextlib.redirect_stdout(io.StringIO()): runner=Standalone(work,base)
        (runner.bin/"python3").unlink()
        shutil.copytree(ROOT/"conductor_orca",base/"conductor_orca",ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT/"hooks/claude-code",base/"hooks/claude-code")
        (base/"native-bin").mkdir()
        native=base/"hooks/claude-code/conductor-guard"
        old=base/"hooks/claude-code/conductor_guard.py"
        shutil.copy2(candidate/"hooks/claude-code/conductor-guard",native)
        direct=runner.bin/native.name
        shutil.copy2(work/"hooks/claude-code/conductor-guard",direct)
        assert native.read_bytes()==direct.read_bytes()==(candidate/"native-bin/report-check").read_bytes()
        tool="install-claude-hooks"
        shutil.copy2(candidate/"native-bin"/tool,base/"native-bin"/tool)
        shutil.copy2(candidate/"bin"/tool,runner.bin/tool)
        settings=home/"project/.claude/settings.json"
        settings.parent.mkdir(parents=True)
        subprocess.run(["/usr/bin/git","init","-q",settings.parent.parent],env=env,check=True)
        external=home/"external"
        external.write_text("import sys\nprint('synthetic guard')\nsys.exit(2)\n")
        external.chmod(0o600)
        custom=["python3","-I",str(external),"pre"]
        original=json.dumps({"hooks":{"PreToolUse":[{"matcher":"Read","hooks":[{"type":"command","command":shlex.join(custom)}]}]}})
        settings.write_text(original)
        def install(*more):
            r=runner(home,env,[tool,"project","--apply",*more],True)
            assert not r.returncode,r
        install()
        hooks=json.loads(settings.read_text())["hooks"]
        commands=[shlex.split(h["command"]) for group in hooks["PreToolUse"] for h in group["hooks"]]
        assert custom in commands and [str(native),"pre"] in commands,commands
        for event in ("PostToolUse","PostToolUseFailure","PostToolBatch","Stop","UserPromptSubmit"):
            assert [str(native),"post"] in [shlex.split(h["command"]) for group in hooks[event] for h in group["hooks"]]
        restrict=f'(deny network*)(deny file-write*)(allow file-write* (subpath {json.dumps(name)}) (literal "/dev/null"))(deny file-read* (subpath "/Users"))(deny process-exec (subpath "/Applications/Orca.app"))'
        ref='(version 1)(allow default)'+restrict
        sandbox="/usr/bin/sandbox-exec"
        check=subprocess.run([sandbox,"-p",ref,*custom],env=env|dict(PATH=str(Path(sys.executable).parent)+":/usr/bin:/bin"),cwd=home,capture_output=True)
        assert (check.returncode,check.stdout,external.stat().st_mode&511)==(2,b"synthetic guard\n",0o600),check
        source=(ROOT/"tests/test_claude_hooks.py").read_text()
        # Only the fixture repository is configured. No --local command is run.
        source=source.replace('"config", "--local",','"config", "--file", ".git/config",')
        module=types.ModuleType("fixture")
        module.__file__=str(ROOT/"tests/test_claude_hooks.py")
        exec(compile(source,module.__file__,"exec"),module.__dict__)
        matrix={}
        calls=[]
        def execute(box,event=None,payload=None):
            data=payload or box.payload
            mode="pre" if (event or data["hook_event_name"])=="PreToolUse" else "post"
            raw=data if isinstance(data,bytes) else json.dumps(data).encode()
            state=Path(box.home)/".conductor"
            backup=base/"saved"
            if state.exists():shutil.copytree(state,backup,symlinks=True)
            pairs={}
            # .py names in the fixture working tree are data. No code can execute there.
            child=runner.profile+f'(allow file-write* (subpath {json.dumps(box.home)}))(allow file-read* (subpath {json.dumps(box.wt)}))(deny process-exec (subpath {json.dumps(box.root)}))'
            for stage,argv in [("direct",[direct]),("installed",[native]),("v9",[sys.executable,"-IB",old])]:
                r=subprocess.run([sandbox,"-p",ref if stage=="v9" else child,*argv,mode],input=raw,env=box.env,cwd=box.wt,capture_output=True,timeout=15)
                flags=box.flag_lines()
                for f in flags:f.pop("ts",None)
                files={p.name:oct(p.lstat().st_mode&511) for p in state.glob("*")}
                pairs[stage]=dict(code=r.returncode,out=r.stdout.decode(),err=r.stderr.decode(),flags=flags,files=files)
                if stage!="v9":
                    if state.exists(): shutil.rmtree(state)
                    if backup.exists():shutil.copytree(backup,state,symlinks=True)
            if backup.exists():shutil.rmtree(backup)
            mismatches={stage:[k for k in row if row[k]!=pairs["v9"][k]] for stage,row in pairs.items() if row!=pairs["v9"]}
            calls.append(dict(mode=mode,mismatches=mismatches,**(dict(details=pairs) if mismatches else {})))
            row=pairs["installed"]
            return row["code"],row["out"],row["err"]
        module.Sandbox.run=execute
        fixtures=module._load_cases()
        if len(sys.argv)>3:
            fixtures={"post_threshold_lowered_by_shell":fixtures["post_threshold_lowered_by_shell"]}
        for label,case in fixtures.items():
          for rep in range(int(sys.argv[3]) if len(sys.argv)>3 else 1):
            calls=[]
            result=unittest.TestResult()
            module.FixtureRuleTest("test_fixture_"+label).run(result)
            matrix[label+"-"+str(rep) if len(sys.argv)>3 else label]=dict(calls=calls,original_assertions=result.wasSuccessful())
            for path in temp.glob("claude-hooks-*"):shutil.rmtree(path)
        install("--remove")
        assert settings.read_text()==original
        print(json.dumps(dict(binary=hashlib.sha256(native.read_bytes()).hexdigest(),external="explicit python3 -I, exit 2, mode 0600, retained",cases=len(matrix),
             matched=sum(not any(call["mismatches"] for call in row["calls"]) for row in matrix.values()),assertions=sum(row["original_assertions"] for row in matrix.values()),matrix=matrix),indent=2).replace(name,"<fixture>"))

if __name__=="__main__":run(*map(Path,sys.argv[1:3]))
