"""Compare installer CLI, raw rollback bytes and permissions at identical temporary paths."""
import difflib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone, ROOT, snapshot

def run(work,candidate,*,native_command=False):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="Claude fixture ",dir="/private/tmp") as d:
        base=Path(d)
        runner=Standalone(work,base)
        name="install-claude-hooks"
        home=base/"home"
        home.mkdir()
        repo=home/"repo"
        env=dict(HOME=str(home),PATH="/usr/bin:/bin",GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",GIT_OPTIONAL_LOCKS="0")
        subprocess.run(["git","init","-q",repo],cwd=home,env=env,check=True)
        shutil.copytree(ROOT/"hooks/claude-code",base/"hooks/claude-code")
        if native_command:
            # Keep original snapshot assertions. Change only the guard command
            # template in the disposable oracle before comparing exact bytes.
            guard=base/"hooks/claude-code/conductor-guard"
            shutil.copy2(candidate/"hooks/claude-code/conductor-guard",guard)
            template=guard.with_name("install_claude_hooks.py")
            old='return "python3 -I %s %s" % (shlex.quote(GUARD), mode)'
            new='return "%s %s" % (shlex.quote(os.path.join(HERE, "conductor-guard")), mode)'
            raw=template.read_text()
            assert raw.count(old)==1
            template.write_text(raw.replace(old,new))
        (base/"native-bin").mkdir()
        shutil.copy2(candidate/"native-bin"/name,base/"native-bin"/name)
        settings=repo/".claude"
        config=settings/"settings.json"
        state=settings/"conductor-guard.settings.state.json"
        for version in ("reference","binary","public"):
            source={"reference":ROOT/"bin","binary":work/"bin","public":candidate/"bin"}[version]
            shutil.copy2(source/name,runner.bin/name)
            results=[]
            def step(*args,code=0):
                argv=[name,*args]
                if version=="reference":
                    p=subprocess.run([sys.executable,"-IB",runner.bin/name,*args],env=env,cwd=home,capture_output=True,timeout=10)
                else:
                    p=runner(home,env,argv,write=True)
                assert p.returncode==code,(argv,p)
                result=(p.returncode,p.stdout,p.stderr,snapshot(settings))
                i=len(results)
                if version!="reference" and result!=oracle[i]:
                    a,b=oracle[i],result
                    print("first mismatch",i,argv)
                    for k in range(1,3):
                        print(*list(difflib.unified_diff(a[k].decode().splitlines(),b[k].decode().splitlines()))[:12])
                    for key in set(a[3])|set(b[3]):
                        if a[3].get(key)!=b[3].get(key): print("state",key,repr(a[3].get(key))[:280],repr(b[3].get(key))[:280])
                    raise AssertionError(argv)
                results.append(result)
            for args in [["missing"],["."],["repo","--flags-path","bad"],["repo","--launch-env","{}"],["repo","--launch-env","{"]]:
                step(*args,code=2)
            step("repo","--remove")
            step("repo")
            assert not settings.exists()
            settings.symlink_to(home)
            step("repo","--apply",code=2)
            settings.unlink()
            settings.mkdir()
            config.symlink_to(home/"missing")
            step("repo","--apply",code=2)
            config.unlink()
            for text in ["[]","{"]:
                config.write_text(text)
                step("repo","--apply",code=2)
            original=b' { "env" : {"CONDUCTOR_SCOPE_FILE":"old"}, "custom":true }\r\n'
            config.write_bytes(original)
            config.chmod(0o640)
            options=["repo","--scope-file","scope","--flags-path",str(home/".conductor/flags")]
            step(*options)
            step(*options,"--apply")
            assert state.stat().st_mode & 0o777==0o600
            step(*options,"--apply")
            config.chmod(0o600)
            step("repo","--remove","--apply")
            assert config.read_bytes()==original and config.stat().st_mode & 0o777==0o600
            dispatch={"CONDUCTOR_"+k:"test" for k in ["SCRATCH_DIR","TASK_ID","DISPATCH_ID","SCOPE_REQUIRED","SCOPE_MODE","RUN_FILE"]}
            step(*options,"--apply","--launch-env",json.dumps(dispatch))
            data=json.loads(config.read_text())
            data["hooks"]["PreToolUse"][0]["hooks"].append({"command":"other"})
            data["env"]["CONDUCTOR_SCOPE_FILE"]="edited"
            config.write_text(json.dumps(data))
            step("repo","--remove","--apply")
            assert json.loads(config.read_text())["env"]["CONDUCTOR_SCOPE_FILE"]=="edited"
            step("repo","--local","--apply")
            step("repo","--local","--remove","--apply")
            state.write_text("{")
            step("repo","--apply",code=2)
            state.unlink()
            state.symlink_to(config)
            step("repo","--apply",code=2)
            shutil.rmtree(settings)
            if version=="reference": oracle=results
            print(version,len(results),"observations incl settings, raw backup, modes and rollback")

if __name__=="__main__":
    run(*(Path(s).resolve() for s in sys.argv[1:3]),native_command=sys.argv[3:]==["--native-command"])
