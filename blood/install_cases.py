"""Exercise generated installers and installed wrappers using only temporary Git repositories."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def snapshot(project):
    result = {}
    for path in sorted(project.rglob("*")):
        name = path.relative_to(project)
        if name.parts[0] == ".git":
            continue
        value = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
        result[str(name)] = (path.lstat().st_mode,value)
    return result


def main(candidate):
    with tempfile.TemporaryDirectory(prefix="install parity ") as tmp:
        base = Path(tmp).resolve()
        toolkit, home, tools = base / "tool kit",base / "home",base / "tools"
        tools.mkdir()
        home.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        (tools / "git").symlink_to("/usr/bin/git")
        proj = base / "target"
        fix = toolkit / "tests/fixtures"
        env = dict(HOME=str(home),TMPDIR=str(base),PATH=str(tools),LC_ALL="C",PYTHONUTF8="1",
                   GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",GIT_ALLOW_PROTOCOL="file",
                   GIT_OPTIONAL_LOCKS="0",POLICY_DIR=str(fix / "policy"),OMP_CONFIG=str(fix / "omp.yml"))
        def run(*args):
            return subprocess.run(args,cwd=base,env=env,capture_output=True,stdin=subprocess.DEVNULL,timeout=20)
        run("git","clone","-q","--no-local","--single-branch",ROOT,toolkit).check_returncode()
        # Equalize toolkit dirty status, never modify the original checkout.
        (toolkit / "fixture.txt").write_text("synthetic")
        for variant in ["v9","bin","native-bin"]:
            if variant=="bin":
                for name in ("bin","native-bin","conductor_orca","hooks"):
                    shutil.copytree(candidate / name,toolkit / name,dirs_exist_ok=True)
            tool = toolkit / ("bin" if variant=="v9" else variant) / "conductor-install"
            run("git","init","-q",proj).check_returncode()
            (proj / "notes").write_text("fixture")
            rows = []
            def check(exit_code,*args):
                result = run(*args)
                assert result.returncode==exit_code and not result.stderr,(args,result.stdout,result.stderr)
                assert not list(home.iterdir())
                rows.append((exit_code,result.stdout,snapshot(proj)))
            def install(cmd,code=0,*args):
                check(code,tool,cmd,"--target",proj,*args)
            initial = snapshot(proj)
            install("plan",0,"--with-omp-rules")
            assert rows[-1][-1]==initial
            install("install",0,"--with-omp-rules")
            install("install",0,"--with-omp-rules")
            install("verify")
            installed = proj / ".conductor-orca/bin"
            check(0,installed / "report-check",fix / "worker-report.json",fix / "task-spec.yaml")
            assert json.loads(rows[-1][1])["verdict"]=="pass"
            check(0,installed / "policy-check","--json")
            assert not (proj / ".conductor-orca/state").exists()
            edit = installed / "pick"
            with edit.open("a") as stream:
                stream.write("# fixture edit\n")
            install("verify",1)
            install("uninstall",4)
            assert edit.read_text().endswith("# fixture edit\n")
            edit.unlink()
            install("uninstall")
            assert set(snapshot(proj))=={"notes",".omp",".omp/rules"}
            if variant=="v9":
                reference = rows
            else:
                for i,(expected,actual) in enumerate(zip(reference,rows,strict=True)):
                    assert expected==actual,(variant,i,expected[:2],actual[:2],
                        [k for k in set(expected[2])|set(actual[2]) if expected[2].get(k)!=actual[2].get(k)])
                print(variant,len(rows),"installer, wrapper and recovery observations matched")
            shutil.rmtree(proj)


if __name__ == "__main__":
    os.umask(0o077)
    main(Path(sys.argv[1]).resolve())
