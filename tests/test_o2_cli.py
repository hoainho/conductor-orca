import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest


ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")


class O2CliTest(unittest.TestCase):
    def run_tool(self, name, *args, env=None):
        merged = dict(os.environ, PYTHONWARNINGS="ignore::ResourceWarning", **(env or {}))
        return subprocess.run([os.path.join(ROOT, "bin", name)] + list(args), cwd=ROOT,
                              env=merged, capture_output=True, text=True)

    def policy_env(self):
        return {"POLICY_DIR": os.path.join(FIXTURES, "policy"),
                "OMP_CONFIG": os.path.join(FIXTURES, "omp.yml")}

    def test_policy_check_cli_passes_fixture(self):
        result = self.run_tool("policy-check", "--json", env=self.policy_env())
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["verdict"], "pass")

    def test_pick_cli_uses_only_fixture_observations(self):
        env = dict(self.policy_env(),
                   CONDUCTOR=os.path.join(FIXTURES, "bin", "fake-conductor"),
                   ORCA=os.path.join(FIXTURES, "bin", "fake-orca"),
                   OMP=os.path.join(FIXTURES, "bin", "fake-omp"))
        result = self.run_tool("pick", "personal", "implement", "--json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["selector"], "anthropic/claude-sonnet-5-5:high")

    def test_pick_cli_rejects_missing_or_unrecognized_actual_implementer(self):
        for extra in ([], ["--against", "devin"]):
            with self.subTest(extra=extra):
                result = self.run_tool("pick", "personal", "review", "--json", *extra,
                                       env=self.policy_env())
                self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
                self.assertIn("actual implementer model", json.loads(result.stderr)["error"])

    def scratch_env(self, per_provider, orca_rows, conductor_running, blocked=()):
        """Scratch policy + fake orca/conductor/omp that print live-shaped JSON (worker rows carry only agent=omp/@role)."""
        root = tempfile.mkdtemp()
        policy = os.path.join(root, "policy")
        shutil.copytree(os.path.join(FIXTURES, "policy"), policy)
        path = os.path.join(policy, "providers.json")
        with open(path) as f:
            providers = json.load(f)
        providers["limits"] = {"max_workers_total": 8, "max_workers_per_provider": per_provider}
        with open(path, "w") as f:
            json.dump(providers, f)
        profile = os.path.join(policy, "profiles", "personal.json")
        with open(profile) as f:
            data = json.load(f)
        data["providers_allowed"] = ["devin"]
        data["roles_needed"] = ["implement"]
        with open(profile, "w") as f:
            json.dump(data, f)
        outputs = {"orca": {"ok": True, "result": {"workers": orca_rows}},
                   "conductor": {"blocked": list(blocked), "running": conductor_running},
                   "omp": {"reports": [{"provider": "devin", "metadata": {"allowed": True},
                                        "limits": [{"amount": {"remainingFraction": 0.5}, "window": {"resetsAt": 3000}}]}]}}
        env = {"POLICY_DIR": policy, "OMP_CONFIG": os.path.join(FIXTURES, "omp.yml")}
        for name, value in outputs.items():
            tool = os.path.join(root, "fake-" + name)
            with open(tool, "w") as f:
                f.write("#!/usr/bin/env python3\nimport json\nprint(json.dumps(%r))\n" % value)
            os.chmod(tool, os.stat(tool).st_mode | stat.S_IXUSR)
            env[name.upper()] = tool
        return env

    def live_rows(self):
        row = {"agent": "omp/@implement", "state": "ready", "outcome": "in_progress", "liveness": "live",
               "terminalState": "active", "host": "local"}
        return [row, dict(row, agent="omp/@plan"), dict(row, agent="omp/@research")]    # incl. the owner-kept planner

    def devin(self, n):
        return [{"id": "c%d" % i, "role": "implement", "provider": "devin", "model": "devin/claude-sonnet-5-5:high"}
                for i in range(n)]

    def test_policy_check_and_pick_cli_with_per_provider_zero(self):
        env = self.scratch_env(0, self.live_rows(), self.devin(2))
        check = self.run_tool("policy-check", "--json", env=env)
        self.assertEqual(check.returncode, 0, check.stderr + check.stdout)
        got = self.run_tool("pick", "personal", "implement", "--json", env=env)
        self.assertEqual(got.returncode, 0, got.stderr + got.stdout)
        result = json.loads(got.stdout)
        self.assertEqual(result["selector"], "devin/claude-sonnet-5-5:high")
        self.assertEqual(result["capacity"], {"total": 5, "per_provider": {"omp": 3, "devin": 2}})
        self.assertIn("provider=2/unlimited", result["reasons"][-1])

    def test_pick_cli_positive_control_total_cap_and_block_still_deny(self):
        capped = self.run_tool("pick", "personal", "implement", "--json",
                               env=self.scratch_env(2, self.live_rows(), self.devin(2)))
        self.assertEqual(capped.returncode, 3, capped.stderr + capped.stdout)
        self.assertIn("per-provider capacity", json.loads(capped.stderr)["error"])
        full = self.run_tool("pick", "personal", "implement", "--json",
                             env=self.scratch_env(0, self.live_rows(), self.devin(5)))
        self.assertEqual(full.returncode, 3, full.stderr + full.stdout)
        self.assertIn("8/8 total", json.loads(full.stderr)["error"])
        blocked = self.run_tool("pick", "personal", "implement", "--json", env=self.scratch_env(
            0, self.live_rows(), self.devin(2), blocked=[{"provider": "devin", "expired": False}]))
        self.assertEqual(blocked.returncode, 2, blocked.stderr + blocked.stdout)
        self.assertIn("provider is blocked by conductor status", json.loads(blocked.stderr)["error"])

    def test_report_check_cli_passes_fixture(self):
        result = self.run_tool("report-check", os.path.join(FIXTURES, "worker-report.json"),
                               os.path.join(FIXTURES, "task-spec.yaml"))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["verdict"], "pass")

    def test_ledger_and_new_profile_cli_use_temporary_outputs(self):
        ledger_path = os.path.join(tempfile.mkdtemp(), "ledger.jsonl")
        env = dict(self.policy_env(), ORCA_LEDGER=ledger_path)
        result = self.run_tool("ledger-append", os.path.join(FIXTURES, "ledger-record.json"), env=env)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue(os.path.isfile(ledger_path))
        root = os.path.join(tempfile.mkdtemp(), "new-root")
        result = self.run_tool("new-profile", "acme", "--bot", "Ada", "--root", root, env=self.policy_env())
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["mode"], "dry-run")
        self.assertFalse(os.path.exists(root))


if __name__ == "__main__":
    unittest.main()
