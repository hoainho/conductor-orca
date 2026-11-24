"""Disposable fixtures for the governed dispatch entry point: scratch policy, fake orca fleet, conductor and omp."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
REAL_SPEC = os.path.join(FIXTURES, "spec-real-form.md")
DECLARED = "conductor-budget: max_cost_usd=5 max_time=35m"


def slurp(path):
    with open(path) as f:
        return f.read()


def put(path, text, mode="w"):
    with open(path, mode) as f:
        f.write(text)


def jload(path):
    with open(path) as f:
        return json.load(f)


def jdump(value, path):
    with open(path, "w") as f:
        json.dump(value, f)


def row(i, terminal=None, state="ready", liveness="live", terminal_state="active", agent="omp/@implement",
        run="run_a", ownership="owned", release="not_requested", provider=None, incarnation=None, workspace=None, completed=None, **extra):
    """One installed `worker-list --full` row: workerState, projection.liveness, resource{...}, agentTerminalHandle."""
    handle = terminal or "structworker_%03d" % i
    ws = workspace or "ws%03d::/tmp/ws%03d" % (i, i)
    aid, _, model = agent.partition("/")
    prov = {"id": provider or aid, "model": model}
    resource = None
    if handle:
        resource = {"id": "wtr_%03d" % i, "ownershipState": ownership, "releaseState": release, "retainedReason": None,
                    "terminalHandle": handle, "worktreeId": ws, "endpointId": "ep",
                    "endpointIncarnation": incarnation or "structured:%03d" % i, "originDispatchId": "ctx_%03d" % i,
                    "ownerDispatchId": "ctx_%03d" % i, "releaseCompletedAt": completed}
    out = {"dispatchId": "ctx_%03d" % i, "taskId": "task_%03d" % i, "runId": run, "workerState": state, "dispatchStatus": "dispatched",
           "agentTerminalHandle": handle, "terminalState": terminal_state, "coordinatedFrom": None, "resource": resource,
           "projection": {"id": "ctx_%03d" % i, "provider": prov, "host": {"kind": "local", "id": "local"}, "workspace": {"id": ws},
                          "stage": {"worker": state}, "outcome": "in_progress",
                          "liveness": {"verdict": liveness}, "resource": {"state": ownership}},
           "_incarnation": incarnation or "structured:%03d" % i, "_model": "@" + model.lstrip("@")}
    out.update(extra)
    return out


def retained(i, **extra):
    return row(i, terminal_state="retained", state="succeeded", agent="omp/@plan", release="retained", **extra)


def released(i, **extra):
    return row(i, state="succeeded", liveness="exited", terminal_state="released", ownership="released", release="released",
               completed="2026-01-01 00:00:00", **extra)


class Fleet(unittest.TestCase):
    """setUp builds an isolated host: policy limits 8/0, devin-only profile, fake tools, acknowledged transition."""
    per_provider = 0
    acked = True

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="fleet-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.policy = os.path.join(self.root, "policy")
        shutil.copytree(os.path.join(FIXTURES, "policy"), self.policy)
        self.set_limits(8, self.per_provider)
        profile = os.path.join(self.policy, "profiles", "personal.json")
        data = jload(profile)
        data.update(providers_allowed=["devin", "anthropic"], roles_needed=["implement", "plan", "review", "verify"])
        jdump(data, profile)
        providers = jload(os.path.join(self.policy, "providers.json"))
        providers["roles"].update(plan="design", debug="diagnose")
        for name in ("devin", "anthropic"):
            providers["providers"][name]["allowed_roles"] += ["plan", "debug"]
        jdump(providers, os.path.join(self.policy, "providers.json"))
        omp = {"modelRoles": {"implement": "devin/claude-sonnet-5-5:high", "plan": "devin/claude-sonnet-5-5:high",
                              "debug": "devin/claude-sonnet-5-5:high", "review": "anthropic/claude-sonnet-5-5:high",
                              "verify": "anthropic/claude-sonnet-5-5:high"}}
        self.omp_config = os.path.join(self.root, "omp.json")          # JSON is YAML
        jdump(omp, self.omp_config)
        self.state_dir = os.path.join(self.root, "state")
        self.fake_state = os.path.join(self.root, "fake-orca.json")
        self.state = {"scope": "all", "runs": [{"id": "run_a"}, {"id": "run_b"}], "rows": [], "page_size": 100,
                      "start": {"mode": "ok"}}
        self.status = {"blocked": [], "running": []}
        self.usage = {"reports": [{"provider": p, "metadata": {"allowed": True},
                                   "limits": [{"amount": {"remainingFraction": 0.5}, "window": {"resetsAt": 3000}}]}
                                  for p in ("devin", "anthropic")]}
        self.gitconfig = os.path.join(self.root, "gitconfig")
        put(self.gitconfig, "[user]\n\temail = fleet@acme.test\n\tname = Fleet\n")
        self.repo = os.path.join(self.root, "repo")
        os.makedirs(self.repo)
        genv = dict(os.environ, GIT_CONFIG_GLOBAL=self.gitconfig, GIT_CONFIG_NOSYSTEM="1")
        for cmd in (["git", "init", "-q", "-b", "main"], ["git", "commit", "-q", "--allow-empty", "-m", "base"],
                    ["git", "remote", "add", "origin", "https://github.com/acme/repo"]):
            subprocess.run(cmd, cwd=self.repo, env=genv, check=True, capture_output=True)
        self.state["repos"] = [{"id": "repo-1", "path": self.repo, "displayName": "repo"}]
        self.write()
        self.env = {"POLICY_DIR": self.policy, "OMP_CONFIG": self.omp_config, "CONDUCTOR_ORCA_STATE_DIR": self.state_dir,
                    "FAKE_ORCA_STATE": self.fake_state, "ORCA": os.path.join(FIXTURES, "bin", "fake-orca-fleet"),
                    "CONDUCTOR": os.path.join(self.root, "fake-conductor"), "OMP": os.path.join(self.root, "fake-omp"),
                    "FAKE_OMP_GLOBAL": self.omp_config, "GIT_CONFIG_GLOBAL": self.gitconfig, "GIT_CONFIG_NOSYSTEM": "1",
                    "PYTHONWARNINGS": "ignore::ResourceWarning"}
        tool = os.path.join(self.root, "fake-conductor")
        with open(tool, "w") as f:
            f.write("#!/usr/bin/env python3\nprint(open(%r).read())\n" % os.path.join(self.root, "status.json"))
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IXUSR)
        tool = os.path.join(self.root, "fake-omp")             # usage from the scenario file, everything else the real fixture
        with open(tool, "w") as f:
            f.write("#!/usr/bin/env python3\nimport os, sys\nif sys.argv[1:2] == ['usage']:\n    print(open(%r).read())\n    sys.exit(0)\n"
                    "os.execv(sys.executable, [sys.executable, %r] + sys.argv[1:])\n" % (os.path.join(self.root, "usage.json"), os.path.join(FIXTURES, "bin", "fake-omp")))
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IXUSR)
        self.spec = os.path.join(self.root, "spec.md")
        shutil.copy(REAL_SPEC, self.spec)
        if self.acked:
            result = self.admit("transition-ack", "--owner", "test", "--reason", "fixture host", "--unwrapped-heavy", "drained")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    # --- fixture plumbing
    def set_limits(self, total, per_provider):
        path = os.path.join(self.policy, "providers.json")
        providers = jload(path)
        providers["limits"] = {"max_workers_total": total, "max_workers_per_provider": per_provider}
        jdump(providers, path)

    def git_clone(self, path):
        os.makedirs(path)
        genv = dict(os.environ, GIT_CONFIG_GLOBAL=self.gitconfig, GIT_CONFIG_NOSYSTEM="1")
        for cmd in (["git", "init", "-q", "-b", "main"], ["git", "commit", "-q", "--allow-empty", "-m", "base"],
                    ["git", "remote", "add", "origin", "https://github.com/acme/x"]):
            subprocess.run(cmd, cwd=path, env=genv, check=True, capture_output=True)

    def write(self):
        jdump(self.state, self.fake_state)
        jdump(self.status, os.path.join(self.root, "status.json"))
        jdump(self.usage, os.path.join(self.root, "usage.json"))

    def rows(self, *rows):
        self.state["rows"] = list(rows)
        self.write()

    def calls(self, cmd=None):
        path = os.path.join(self.root, "calls.jsonl")
        if not os.path.exists(path):
            return []
        got = [json.loads(line) for line in slurp(path).splitlines()]
        return [c for c in got if cmd is None or c["cmd"] == cmd]

    def starts(self):
        return self.calls("worker-start")

    def tool(self, name, *args, env=None, cwd=None):
        return subprocess.run([os.path.join(ROOT, "bin", name)] + list(args), cwd=cwd or ROOT, capture_output=True,
                              text=True, env=dict(os.environ, **dict(self.env, **(env or {}))))

    def admit(self, *args, env=None):
        return self.tool("admit", *args, env=env)

    def dispatch(self, role="implement", *extra, spec=None, budget=("--budget-usd", "5", "--budget-time", "35m"),
                 profile="personal", env=None):
        extra = list(extra)
        if "--item" not in extra and "--name" not in extra:
            extra += ["--item", "24"]
        if "--worktree" not in extra:
            extra += ["--worktree", "path:" + self.repo]
        return self.tool("dispatch", profile, role, "--spec-file", spec or self.spec, *budget, *extra, env=env, cwd=self.repo)

    def receipt(self, result):
        self.assertTrue(result.stdout.strip(), result.stderr)
        return json.loads(result.stdout)
