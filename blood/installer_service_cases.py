"""Direct + public clean local installer. Synthetic dependency responses only."""
import contextlib,hashlib,io,json,os,shutil,subprocess,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from standalone_cases import Standalone,ROOT
from wrapper_control import controlled,raw_snapshot,verified,TOOLS

def fixture(base,runner):
    toolkit=base/"tool kit"
    home=base/"home"
    home.mkdir()
    tmp=base/"tmp"
    tmp.mkdir()
    tools=base/"tools"
    tools.mkdir()
    (tools/"python3").symlink_to(sys.executable)
    (tools/"git").symlink_to("/usr/bin/git")
    fx=toolkit/"tests/fixtures"
    env=dict(HOME=str(home),TMPDIR=str(tmp),PATH=str(tools),GIT_CONFIG_GLOBAL="/dev/null",GIT_CONFIG_NOSYSTEM="1",
        GIT_OPTIONAL_LOCKS="0",GIT_ALLOW_PROTOCOL="file",LC_ALL="C",POLICY_DIR=str(fx/"policy"),OMP_CONFIG=str(fx/"omp.yml"),
        PYTHONDONTWRITEBYTECODE="1",PYTHONUTF8="1")
    subprocess.run(["git","clone","-q","--no-local","--single-branch",ROOT,toolkit],env=env,check=True)
    # Compute fixture-only answers offline. Never run the Python fixtures inside the negative control.
    for provider in ("conductor","omp","orca"):
        src=fx/"bin"/("fake-"+provider)
        answer=subprocess.check_output([sys.executable,"-IB",src],env=env,text=True)
        (base/provider).write_text(answer)
    (toolkit/"dirty.fixture").touch()
    return toolkit,env

def exercise(work,candidate):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="installer ") as d:
        base=Path(d)
        with contextlib.redirect_stdout(io.StringIO()): runner=Standalone(work,base)
        toolkit,env=fixture(base,runner)
        project=base/"project"
        fx=toolkit/"tests/fixtures"
        mark=project/".conductor-orca"
        results={}
        controls={}
        original=dict(env)
        denied=runner.profile+f'(allow file-write* (subpath {json.dumps(str(project))}) (subpath {json.dumps(env["TMPDIR"])}))'
        for stage in ("v9","direct","public"):
            if stage=="direct":
                for name in ("bin","native-bin","conductor_orca"):
                    shutil.copytree(candidate/name,toolkit/name,dirs_exist_ok=True)
                for p in ("conductor","orca","omp"):
                    f=fx/"bin"/("fake-"+p)
                    f.write_text('#!/bin/sh\nexec /bin/cat "' + str(base/p)+'"\n')
                    f.chmod(0o500)
                env=dict(original,PATH=str(runner.bin))
            binary=toolkit/("native-bin" if stage=="direct" else "bin")/"conductor-install"
            subprocess.run(["git","init","-q",project],env=original,check=True)
            rows={}
            def check(label,cmd,code,*args,target=project,extra=None):
                prefix=["/usr/bin/sandbox-exec","-p",denied if stage!="v9" else "(version 1)(allow default)(deny network*)"]
                options=["--target",str(target)] if target else []
                before=raw_snapshot(project)
                run=subprocess.run([*prefix,binary,cmd,*options,*args],cwd=base,env={**env,**(extra or {})},capture_output=True,timeout=35)
                if run.returncode!=code or run.stderr:
                    raise AssertionError((stage,label,run.returncode,run.stderr,run.stdout[-1400:]))
                body=json.loads(run.stdout)
                if cmd in ("plan","verify","detect") or code in (2,3):
                    assert before==raw_snapshot(project),(stage,label)
                assert not list((base/"tmp").iterdir()),label
                if cmd=="detect":
                    checks=body["components"]["toolkit"]["checks"]
                    for r in checks:
                        if r["check"]=="prerequisites" and r["ok"]:
                            expect=("python, PyYAML" if stage=="v9" else "Blood, libyaml")+", git, policy and omp config inputs present"
                            assert r["detail"]==expect,(r,expect)
                            r["detail"]="<runtime>, git, policy and omp config inputs present"
                if cmd=="verify" and body["routing"]["mode"]=="rehearsal":
                    assert body["routing"]["ready"] is False
                rows[label]=dict(code=code,body=body)
                if stage=="v9":
                    controls[label]=controlled(project)
                else:
                    observed=controlled(project)
                    assert observed==controls[label],(stage,label,[k for k in set(observed)|set(controls[label]) if observed.get(k)!=controls[label].get(k)])
                    if rows[label]!=results["v9"][label]:
                        import difflib
                        raise AssertionError((stage,label,list(difflib.unified_diff(json.dumps(results["v9"][label],indent=2).splitlines(),json.dumps(rows[label],indent=2).splitlines()))[:40]))
                return body
            check("absent","verify",1)
            check("none","uninstall",0)
            check("home","plan",2,target=base/"home")
            check("protected","plan",2,target=toolkit)
            check("invalid-input","plan",3,"--policy-dir",str(base/"absent"))
            check("no-target","detect",1,"--require","toolkit:usable","--require","missing:abc",target=None)
            check("preview","plan",0,"--with-omp-rules")
            check("install","install",0,"--with-omp-rules")
            check("idempotent","install",0)
            check("verify","verify",0)
            check("missing-route","verify",1,"--require-routing")
            check("detect","detect",0,"--require","toolkit:usable")
            standins=dict(CONDUCTOR=str(fx/"bin/fake-conductor"),ORCA=str(fx/"bin/fake-orca"),OMP=str(fx/"bin/fake-omp"))
            check("refuse","verify",1,"--require-routing","--trust-override",extra=standins)
            check("rehearse","verify",0,"--require-routing","--profile","personal","--rehearsal",extra=standins)
            check("probe","detect",1,"--probe","--profile","personal","--require","routing:usable",extra=standins)
            manifest=mark/"manifest.json"
            valid=manifest.read_bytes()
            obj=json.loads(valid)
            obj["status"]="pending"
            manifest.write_text(json.dumps(obj))
            check("incomplete","verify",1)
            check("finish","install",0)
            evil=json.loads(valid)
            evil["entries"][0]["path"]="../escape"
            manifest.write_text(json.dumps(evil))
            check("path-refusal","uninstall",2)
            manifest.write_bytes(valid)
            state=mark/"state"
            state.mkdir()
            (state/"mine").write_text("fixture")
            tool=mark/"bin/pick"
            with tool.open("a") as f: f.write("\n# edited\n")
            check("tamper","verify",1)
            check("refuse-overwrite","install",2)
            check("keep","uninstall",4)
            assert tool.read_bytes().endswith(b"# edited\n")
            tool.unlink()
            check("recover","uninstall",0)
            assert (state/"mine").read_text()=="fixture" and (project/".omp/rules").is_dir()
            shutil.rmtree(project)
            results[stage]=rows
        assert verified==set(TOOLS)
        print(json.dumps(dict(verified=sorted(verified),rows=results),indent=2).replace(d,"<fixture>"))
if __name__=="__main__": exercise(Path(sys.argv[1]),Path(sys.argv[2]))
