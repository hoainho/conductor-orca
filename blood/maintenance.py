"""Reproduce object-pack churn in disposable test_install setup without invoking Conductor."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def observe(source, sync):
    with tempfile.TemporaryDirectory(prefix="maintenance ") as directory:
        tmp = Path(directory)
        repo = tmp / "toolkit"
        trace = tmp / "trace"
        env = dict(HOME=directory, TMPDIR=directory, PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_ALLOW_PROTOCOL="file", GIT_TRACE2_EVENT=str(trace))
        if sync:
            env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="maintenance.autoDetach",
                       GIT_CONFIG_VALUE_0="false", GIT_CONFIG_KEY_1="gc.autoDetach",
                       GIT_CONFIG_VALUE_1="false")
        if source == ROOT:
            subprocess.run(["git","clone","-q","--no-local","--single-branch",ROOT,repo],check=True,env=env)
            shutil.rmtree(repo / ".git")
        else:
            shutil.copytree(source, repo, ignore=shutil.ignore_patterns("__pycache__", ".git"))

        def git(*args):
            subprocess.run(["git",*args],cwd=repo,env=env,check=True,capture_output=True)

        def objects():
            obj = repo / ".git/objects"
            return dict(loose=len(list(obj.glob("??/*"))), packs=len(list(obj.glob("pack/*.pack"))))

        git("init", "-q")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x")
        before = objects()
        time.sleep(1)
        after = objects()
        commands = [row["argv"][1] for line in trace.read_text().splitlines()
                    if (row := json.loads(line)).get("event") == "child_start"
                    and row.get("argv", [""])[0] == "git"]
        return dict(before=before, after=after, git_children=commands)


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps({name: {setting: observe(source, sync) for setting, sync in
                            (("default", False), ("foreground", True))}
                      for name,source in (("v9", ROOT),("candidate",Path(sys.argv[1]).resolve()))},indent=2))
