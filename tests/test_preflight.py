import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
HOLD = "import sys,time; print('busy', flush=True); time.sleep(float(sys.argv[1]))"


def preflight(*args, env=None):
    return subprocess.run([os.path.join(ROOT, "bin", "preflight")] + list(args), cwd=ROOT, capture_output=True,
                          text=True, env=dict(os.environ, **(env or {})))


class HeavySlotTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.holders = []

    def tearDown(self):
        for h in self.holders:
            h.kill()
            h.wait()
            h.stdout.close()

    def hold(self, seconds=30):
        h = subprocess.Popen([os.path.join(ROOT, "bin", "preflight"), "heavy", "--dir", self.dir, "--", sys.executable,
                              "-c", HOLD, str(seconds)], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        self.holders.append(h)
        self.assertEqual(h.stdout.readline().strip(), "busy")      # the slot is held before the job prints
        return h

    def test_third_heavy_job_is_rejected_while_two_are_busy(self):
        self.hold()
        self.hold()
        third = preflight("heavy", "--dir", self.dir, "--", sys.executable, "-c", "print('ran')")
        self.assertEqual(third.returncode, 75, third.stdout + third.stderr)
        self.assertNotIn("ran", third.stdout)
        self.assertEqual(json.loads(third.stderr)["verdict"], "at_heavy_capacity")

    def test_third_heavy_job_waits_and_runs_once_a_slot_frees(self):
        first = self.hold()
        self.hold()
        started = time.time()
        waiter = subprocess.Popen([os.path.join(ROOT, "bin", "preflight"), "heavy", "--dir", self.dir, "--wait", "20",
                                   "--", sys.executable, "-c", "print('ran')"], cwd=ROOT, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
        time.sleep(0.6)
        self.assertIsNone(waiter.poll())                          # still queued behind two busy jobs
        first.kill()
        out, err = waiter.communicate(timeout=20)
        self.assertEqual((waiter.returncode, out.strip()), (0, "ran"), err)
        self.assertGreaterEqual(time.time() - started, 0.5)

    def test_slot_is_released_when_the_job_exits_or_dies_and_exit_code_passes_through(self):
        done = preflight("heavy", "--dir", self.dir, "--", sys.executable, "-c", "raise SystemExit(7)")
        self.assertEqual(done.returncode, 7)
        self.hold().kill()
        self.hold()
        self.hold()                                               # both slots reusable after exit and after a kill
        self.assertEqual(preflight("heavy", "--dir", self.dir, "--", "true").returncode, 75)

    def test_max_is_explicit_and_a_third_slot_needs_max_three(self):
        self.hold()
        self.hold()
        ok = preflight("heavy", "--dir", self.dir, "--max", "3", "--", "true")
        self.assertEqual(ok.returncode, 0, ok.stderr)


class BudgetPreflightTest(unittest.TestCase):
    def spec(self, cost, time_="30m"):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "spec.yaml")
        with open(os.path.join(FIXTURES, "task-spec.yaml")) as f:
            text = f.read()
        text = text.replace("max_cost_usd: 2", "max_cost_usd: %s" % cost).replace("max_time: 30m", "max_time: %s" % time_)
        with open(path, "w") as f:
            f.write(text)
        return path

    def test_declared_budget_within_ceiling_passes_and_says_it_is_not_enforced(self):
        out = preflight("budget", self.spec(2))
        self.assertEqual(out.returncode, 0, out.stderr + out.stdout)
        result = json.loads(out.stdout)
        self.assertEqual((result["verdict"], result["declared"]), ("pass", {"max_cost_usd": 2, "max_time_s": 1800}))
        self.assertEqual(result["enforcement"], "declared-only")

    def test_zero_or_over_ceiling_or_missing_budget_is_rejected(self):
        for cost, time_ in ((0, "30m"), (15.01, "30m"), (2, "121m"), (2, "3h"), (2, "0m")):
            with self.subTest(cost=cost, time=time_):
                self.assertEqual(preflight("budget", self.spec(cost, time_)).returncode, 2)
        self.assertEqual(preflight("budget", self.spec(15, "2h")).returncode, 0)
        self.assertEqual(preflight("budget", self.spec(10, "75m"), "--max-cost-usd", "10", "--max-time", "75m").returncode, 0)
        self.assertEqual(preflight("budget", self.spec(11, "75m"), "--max-cost-usd", "10").returncode, 2)
        d = tempfile.mkdtemp()
        path = os.path.join(d, "nobudget.yaml")
        with open(os.path.join(FIXTURES, "task-spec.yaml")) as f:
            lines = [l for l in f if not l.startswith(("budget:", "  max_"))]
        with open(path, "w") as f:
            f.writelines(lines)
        bad = preflight("budget", path)
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(json.loads(bad.stdout)["verdict"], "fail")


if __name__ == "__main__":
    unittest.main()
