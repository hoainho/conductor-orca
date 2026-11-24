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
        run="run_a", **extra):
    out = {"dispatchId": "ctx_%03d" % i, "taskId": "task_%03d" % i, "state": state, "outcome": "in_progress",
           "liveness": liveness, "agent": agent, "terminal": terminal or "structworker_%03d" % i,
           "terminalState": terminal_state, "workspace": "ws%03d::/tmp/ws%03d" % (i, i), "host": "local",
           "_run": run, "_incarnation": "structured:%03d" % i}
    out.update(extra)
    return out


def retained(i, **extra):
    return row(i, terminal_state="retained", state="succeeded", agent="omp/@plan", **extra)


def released(i, **extra):
    return row(i, state="succeeded", liveness="exited", terminal_state="released", **extra)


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
        self.write()
        self.env = {"POLICY_DIR": self.policy, "OMP_CONFIG": self.omp_config, "CONDUCTOR_ORCA_STATE_DIR": self.state_dir,
                    "FAKE_ORCA_STATE": self.fake_state, "ORCA": os.path.join(FIXTURES, "bin", "fake-orca-fleet"),
                    "CONDUCTOR": os.path.join(self.root, "fake-conductor"), "OMP": os.path.join(self.root, "fake-omp"),
                    "PYTHONWARNINGS": "ignore::ResourceWarning"}
        for name, path in (("conductor", "status.json"), ("omp", "usage.json")):
            tool = os.path.join(self.root, "fake-" + name)
            with open(tool, "w") as f:
                f.write("#!/usr/bin/env python3\nprint(open(%r).read())\n" % os.path.join(self.root, path))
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

    def tool(self, name, *args, env=None):
        return subprocess.run([os.path.join(ROOT, "bin", name)] + list(args), cwd=ROOT, capture_output=True,
                              text=True, env=dict(os.environ, **dict(self.env, **(env or {}))))

    def admit(self, *args, env=None):
        return self.tool("admit", *args, env=env)

    def dispatch(self, role="implement", *extra, spec=None, budget=("--budget-usd", "5", "--budget-time", "35m"),
                 profile="personal", env=None):
        return self.tool("dispatch", profile, role, "--spec-file", spec or self.spec, *budget, *extra, env=env)

    def receipt(self, result):
        self.assertTrue(result.stdout.strip(), result.stderr)
        return json.loads(result.stdout)
