"""Compare report-check with a real Git diff, including its process fan-out."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import ROOT, distribution


def main(candidate, count=31,memory=None):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="report cost ") as d:
        home = Path(d).resolve()
        wt = home / "repo"
        tests = wt / "tests"
        tests.mkdir(parents=True)
        env = dict(HOME=d, TMPDIR=d, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_ALLOW_PROTOCOL="file", GIT_OPTIONAL_LOCKS="0", PATH="/usr/bin:/bin", LC_ALL="C")
        def git(*args):
            subprocess.run(["git","-C",wt,*args], env=env, cwd=home, check=True,
                           stdin=subprocess.DEVNULL, capture_output=True)
        git("init", "-q", "-b", "main")
        paths = [f"tests/test_file_{i:03d}.py" for i in range(32)]
        for i, name in enumerate(paths):
            (wt / name).write_text(f"assert {i} == {i}\n")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
        for i, name in enumerate(paths):
            (wt / name).write_text(f"assert {i} == {i}\n# extra coverage\n")
        fixtures = ROOT / "tests/fixtures"
        value = json.loads((fixtures / "worker-report.json").read_text())
        (home / "report.json").write_text(json.dumps(dict(value, files_changed=paths)))
        task = (fixtures / "task-spec.yaml").read_text()
        (home / "spec.yaml").write_text(task[:task.index("files_in_scope:")] +
                                        'files_in_scope: ["tests/**/*.py"]\n' + task[task.index("criteria:"):])
        tools = home / "tools"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        env.update(PATH=f"{tools}:/usr/bin:/bin", PYTHONDONTWRITEBYTECODE="1",
                   PYTHONNOUSERSITE="1", PYTHONUTF8="1")
        variants = [[ROOT / "bin/report-check"], [candidate / "bin/report-check"]]
        args = ["report.json", "spec.yaml", "--worktree", wt, "--base", "HEAD"]
        samples = [[],[],[]] if memory else [[],[]]
        expected = None
        trace = home / "calls"
        shim = home / "git"
        shim.write_text('#!/bin/sh\nprintf "%s\\n" "$3" >> "$HOME/calls"\nexec /usr/bin/git "$@"\n')
        shim.chmod(0o700)
        calls = {}
        index = wt / ".git/index"
        before = index.read_bytes()
        for i in range(count+3):
            for index_id in ([(i+k)%3 for k in range(3)] if memory else [i%2,1-i%2]):
                j=min(index_id,1)
                child = dict(env, PATH=f"{home}:{tools}:/usr/bin:/bin") if i == 0 else env
                if index_id==2: child=dict(child,**memory)
                start = perf_counter_ns()
                proc = subprocess.run([*variants[j], *args], env=child, cwd=home, capture_output=True,
                                      stdin=subprocess.DEVNULL, timeout=20)
                ms = (perf_counter_ns()-start)/1e6
                if i == 0:
                    calls[("v9","candidate","memory")[index_id]] = trace.read_text().splitlines()
                    trace.unlink()
                observed = proc.returncode, proc.stdout, proc.stderr
                if expected is None:
                    expected = observed
                    assert proc.returncode == 0 and not proc.stderr and json.loads(proc.stdout)["verdict"] == "pass"
                assert observed == expected, observed
                assert before == index.read_bytes()
                if i >= 3:
                    samples[index_id].append(round(ms,4))
        assert calls["v9"].count("show") == len(paths)
        assert calls["candidate"].count("cat-file") == 1 and "show" not in calls["candidate"]
        if memory: assert calls["memory"]==calls["candidate"]
        a,b = map(distribution,samples[:2])
        print("report-git",a["p50"],b["p50"],a["p95"],b["p95"],file=sys.stderr)
        return dict(**({"memory":distribution(samples[2])} if memory else {}),launch="public", samples=count, warmups=2, traces=calls, paths=len(paths), v9=a, candidate=b,
                    sha256=hashlib.sha256((candidate / "native-bin/report-check").read_bytes()).hexdigest(),
                    p50_delta_percent=round(100*(b["p50"]/a["p50"]-1),2))


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]).resolve()),indent=2))
