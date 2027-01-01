"""Test-only account provider. The release has no environment-based account override."""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

def adapt(work,base,repo,*,services=False):
    assert base.parent==Path("/private/tmp") and base.name.startswith("cb") and repo==base/"repo"
    assert not (repo/"native-bin/model-route").is_symlink()
    with tempfile.TemporaryDirectory(dir=base) as d:
        source=Path(d)
        for f in (work/"src").iterdir():
            if f.name=="lib": shutil.copytree(f,source/f.name)
            elif f.suffix in (".blood",".h",".c"): shutil.copy2(f,source/f.name)
        # Only the account provider used for account-backed routes is substituted. In
        # this executable the fixture path must resolve below its own TMPDIR.
        root=str((base/"tmp").resolve())+"/"
        p=source/"model_route.blood"
        s=p.read_text()
        assert s.count('protected_root()?')==1
        s=s.replace('protected_root()?','fixture_root()?')
        s+='''\nfn fixture_root() -> str needs { std.sys.Fs,std.sys.Env } fails { Problem } {
    let supplied=std.sys.Env.var("TEST_ROUTE_HOME") ?? ""
    let path=try { std.sys.Fs.resolve(supplied)? } catch { std.sys.IoError { .. }=>fail Problem { message:"missing fixture account" } }
    if !path.starts_with('''+json.dumps(root)+''') { fail Problem { message:"outside fixture" } }
    "$path/.conductor"
}\n'''
        p.write_text(s)
        decision=source/"decision_record.blood"
        if decision.exists():
            assert decision.read_text().count('protected_root()?')==1
            decision.write_text(decision.read_text().replace('protected_root()?','fixture_root()?'))
        dispatch=source/"dispatch_cli.blood"
        if dispatch.exists():
            assert dispatch.read_text().count("protected_root()?")==1
            dispatch.write_text(dispatch.read_text().replace("protected_root()?","fixture_root()?"))
        if services:
            from dispatch_doubles import service_doubles
            service_doubles(source,base,repo)
        exe=repo/"native-bin/model-route"
        exe.unlink()
        env=dict(HOME=str(base/"home"),TMPDIR=str(base/"tmp"),CLANG_MODULE_CACHE_PATH=str(source/"clang"),
                 BLOOD_OFFLINE="1",PATH="/usr/bin:/bin:/usr/sbin:/sbin")
        proc=subprocess.run([work/"compiler/blood","build","conductor.main","--offline","--release","-o",exe],
                            cwd=source,env=env,capture_output=True)
        assert proc.returncode==0,proc.stderr[:1800]
        if decision.exists():
            target=repo/"native-bin/route-decision"
            target.unlink()
            shutil.copy2(exe,target)
        if dispatch.exists():
            target=repo/"native-bin/dispatch"
            target.unlink()
            shutil.copy2(exe,target)
    fixture=repo/"tests/route_cli_fixture.py"
    s=fixture.read_text()
    mark="    pwd.getpwuid = lambda _: SimpleNamespace(pw_dir=home)"
    assert s.count(mark)==1
    fixture.write_text(s.replace(mark,mark+'\n    if command in ("model-route","route-decision","dispatch"): os.environ["TEST_ROUTE_HOME"]=home'))
