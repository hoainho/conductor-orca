import json
import os
import shutil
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

    def pick_env(self, orca):
        return dict(self.policy_env(), CONDUCTOR=os.path.join(FIXTURES, "bin", "fake-conductor"),
                    ORCA=os.path.join(FIXTURES, "bin", orca), OMP=os.path.join(FIXTURES, "bin", "fake-omp"),
                    OMP_SLOTS_DB=os.path.join(tempfile.mkdtemp(), "absent.sqlite"))

    def test_pick_counts_live_workers_whose_terminal_state_is_retained(self):
        result = self.run_tool("pick", "personal", "implement", "--json", env=self.pick_env("fake-orca-retained-live"))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        chosen = json.loads(result.stdout)
        rejected = {x["provider"]: x["reason"] for x in chosen["considered"] if not x["allowed"]}
        self.assertIn("provider capacity reached: 2/2", rejected["anthropic"])
        self.assertEqual(chosen["capacity"]["per_provider"], {"anthropic": 2})
        self.assertNotEqual(chosen["provider"], "anthropic")

    def zero_cap_env(self, orca, **limits):
        policy = os.path.join(tempfile.mkdtemp(), "policy")
        shutil.copytree(os.path.join(FIXTURES, "policy"), policy)
        path = os.path.join(policy, "providers.json")
        with open(path) as handle:
            providers = json.load(handle)
        providers["limits"].update(limits)
        with open(path, "w") as handle:
            json.dump(providers, handle)
        return dict(self.pick_env(orca), POLICY_DIR=policy)

    def test_policy_check_accepts_zero_count_caps_and_rejects_negative(self):
        for limits, verdict in (({"max_workers_total": 0, "max_workers_per_provider": 0}, "pass"),
                                ({"max_workers_total": 0}, "pass"), ({"max_workers_per_provider": 0}, "pass"),
                                ({"max_workers_total": -1}, "fail"), ({"max_workers_per_provider": 1.5}, "fail")):
            with self.subTest(limits=limits):
                result = self.run_tool("policy-check", "--json", env=self.zero_cap_env("fake-orca", **limits))
                self.assertEqual(json.loads(result.stdout)["verdict"], verdict, result.stdout)
                self.assertEqual(result.returncode, 0 if verdict == "pass" else 2)

    def test_pick_zero_provider_cap_distinguishes_positive_and_keeps_unverifiable_fail_closed(self):
        positive = self.run_tool("pick", "personal", "implement", "--json", env=self.zero_cap_env("fake-orca-retained-live"))
        rejected = {x["provider"]: x["reason"] for x in json.loads(positive.stdout)["considered"] if not x["allowed"]}
        self.assertIn("provider capacity reached: 2/2", rejected["anthropic"])
        disabled = self.run_tool("pick", "personal", "implement", "--json",
                                 env=self.zero_cap_env("fake-orca-retained-live", max_workers_per_provider=0))
        self.assertEqual(disabled.returncode, 0, disabled.stderr + disabled.stdout)
        chosen = json.loads(disabled.stdout)
        self.assertTrue(all(x["allowed"] for x in chosen["considered"]), chosen["considered"])
        self.assertEqual(chosen["capacity"]["per_provider"], {"anthropic": 2})      # occupancy is still observed
        both = self.run_tool("pick", "personal", "implement", "--json",
                             env=self.zero_cap_env("fake-orca-truncated", max_workers_total=0, max_workers_per_provider=0))
        self.assertEqual(both.returncode, 2, both.stderr + both.stdout)
        self.assertIn("occupancy is unknown", json.loads(both.stderr)["error"])

    def test_pick_fails_closed_when_worker_enumeration_is_incomplete(self):
        result = self.run_tool("pick", "personal", "implement", "--json", env=self.pick_env("fake-orca-truncated"))
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertIn("occupancy is unknown", json.loads(result.stderr)["error"])

    def test_pick_cli_rejects_missing_or_unrecognized_actual_implementer(self):
        for extra in ([], ["--against", "devin"]):
            with self.subTest(extra=extra):
                result = self.run_tool("pick", "personal", "review", "--json", *extra,
                                       env=self.policy_env())
                self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
                self.assertIn("actual implementer model", json.loads(result.stderr)["error"])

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
