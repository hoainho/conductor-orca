import json
import os
import subprocess
import tempfile
import unittest

from tests.fleet import DECLARED, REAL_SPEC, ROOT, FIXTURES, put, slurp


def preflight(*args):
    return subprocess.run([os.path.join(ROOT, "bin", "preflight")] + list(args), cwd=ROOT, capture_output=True, text=True)


class BudgetPreflightTest(unittest.TestCase):
    def md(self, extra=""):
        path = os.path.join(tempfile.mkdtemp(), "spec.md")
        put(path, slurp(REAL_SPEC) + extra)
        return path

    def yaml(self, cost="2", time_="30m"):
        path = os.path.join(tempfile.mkdtemp(), "spec.yaml")
        text = slurp(os.path.join(FIXTURES, "task-spec.yaml")).replace("max_cost_usd: 2", "max_cost_usd: %s" % cost)
        put(path, text.replace("max_time: 30m", "max_time: %s" % time_))
        return path

    def code(self, out):
        self.assertEqual(json.loads(out.stdout)["verdict"], "fail", out.stdout)
        return json.loads(out.stdout)["code"]

    def test_real_form_markdown_spec_without_a_typed_declaration_is_a_structured_refusal_not_a_traceback(self):
        out = preflight("budget", REAL_SPEC)                  # prose "35 minutes / $5" is not a typed declaration
        self.assertEqual((out.returncode, self.code(out)), (2, "budget_missing"))
        self.assertNotIn("Traceback", out.stderr)

    def test_declared_markdown_and_yaml_within_ceiling_pass_and_say_declared_only(self):
        for path, cost in ((self.md("\n" + DECLARED + "\n"), 5), (self.yaml(), 2)):
            out = preflight("budget", path)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            result = json.loads(out.stdout)
            self.assertEqual((result["verdict"], result["declared"]["max_cost_usd"], result["enforcement"]), ("pass", cost, "declared-only"))
            self.assertEqual(len(result["spec_sha256"]), 64)

    def test_zero_over_ceiling_non_finite_duplicate_and_malformed_are_exit_two(self):
        bad = [self.yaml(0), self.yaml(15.01), self.yaml(2, "121m"), self.yaml(2, "0m"), self.yaml(".inf"), self.yaml(".nan"),
               self.md("\nconductor-budget: max_cost_usd=0 max_time=5m\n"),
               self.md("\nconductor-budget: max_cost_usd=inf max_time=5m\n"),
               self.md("\nconductor-budget: max_cost_usd=1 max_time=5m\n" * 2),
               self.md("\nconductor-budget: max_cost_usd=1\n")]
        for path in bad:
            with self.subTest(path=slurp(path)[-90:]):
                out = preflight("budget", path)
                self.assertEqual(out.returncode, 2, out.stdout)
                json.loads(out.stdout)
        dup = os.path.join(tempfile.mkdtemp(), "dup.yaml")
        put(dup, slurp(self.yaml()) + "budget:\n  max_cost_usd: 99\n  max_time: 30m\n")
        self.assertEqual(self.code(preflight("budget", dup)), "spec_duplicate_key")
        syntax = os.path.join(tempfile.mkdtemp(), "bad.yaml")
        put(syntax, "task: [unclosed\n")
        out = preflight("budget", syntax)
        self.assertEqual((out.returncode, self.code(out)), (2, "spec_unreadable"))
        self.assertEqual(preflight("budget", "/nonexistent/spec.md").returncode, 2)
        self.assertEqual(self.code(preflight("budget", os.path.join(FIXTURES, "omp.yml"))), "spec_invalid")

    def test_ceiling_override_can_only_tighten(self):
        path = self.md("\nconductor-budget: max_cost_usd=10 max_time=75m\n")
        self.assertEqual(preflight("budget", path, "--max-cost-usd", "10", "--max-time", "75m").returncode, 0)
        self.assertEqual(preflight("budget", path, "--max-cost-usd", "9").returncode, 2)
        self.assertEqual(preflight("budget", path, "--max-cost-usd", "20").returncode, 2)
        self.assertEqual(preflight("budget", path, "--max-cost-usd", "nan").returncode, 2)


if __name__ == "__main__":
    unittest.main()
