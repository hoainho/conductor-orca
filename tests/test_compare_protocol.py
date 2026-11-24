import json
import os
import shutil
import stat
import subprocess
import sys

from tests.fleet import FIXTURES, ROOT, Fleet, put

SCRIPT = os.path.join(ROOT, "scripts", "compare_protocol.py")


class CompareProtocolTest(Fleet):
    """The harness against fixtures: both arms run the same workload through their own entry points."""

    def setUp(self):
        super().setUp()
        self.baseline = os.path.join(self.root, "baseline")
        os.makedirs(os.path.join(self.baseline, "bin"))
        pick = os.path.join(self.baseline, "bin", "pick")
        put(pick, "#!/bin/sh\necho '{\"verdict\":\"selected\"}'\nexit ${PICK_EXIT:-0}\n")
        os.chmod(pick, os.stat(pick).st_mode | stat.S_IXUSR)
        self.wts = []
        for n in range(3):
            wt = os.path.join(self.root, "cmp%d" % n)
            self.git_clone(wt)
            self.wts.append(wt)
        spec = os.path.join(self.root, "cmp.md")
        shutil.copy(self.spec, spec)
        put(spec, "\nconductor-budget: max_cost_usd=5 max_time=35m\n", "a")
        self.cmp_spec = spec

    def run_cmp(self, extra=(), env=None):
        out = os.path.join(self.root, "out")
        full = dict(os.environ, **dict(self.env, **(env or {})))
        full["ORCA"] = self.env["ORCA"]
        done = subprocess.run([sys.executable, SCRIPT, "--baseline", self.baseline, "--candidate", ROOT, "--profile", "personal", "--spec", self.cmp_spec,
                               "--worktrees"] + self.wts + ["--heavy", "3", "--heavy-seconds", "0.5", "--out", out, "--orca", self.env["ORCA"]] + list(extra),
                              capture_output=True, text=True, env=full, cwd=ROOT)
        return done, out

    def test_equal_workload_yields_per_item_timestamps_counts_and_p95(self):
        done, out = self.run_cmp(env={})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        report = json.load(open(os.path.join(out, "report.json")))
        self.assertTrue(report["comparison"]["valid"], report["comparison"])
        for arm in ("baseline", "candidate"):
            a = report["arms"][arm]
            self.assertEqual((a["launch"]["succeeded"], a["heavy"]["succeeded"]), (3, 3), arm)
            for item in a["launch"]["items"]:
                self.assertLessEqual(item["queued_at"], item["start_at"])
                self.assertLessEqual(item["start_at"], item["launched_at"])
            for item in a["heavy"]["items"]:
                self.assertLess(item["payload_start_at"], item["payload_end_at"])                 # stamped by the payload itself
            self.assertEqual(a["launch"]["queue_to_launch_s"]["n"], 3)
            self.assertTrue(a["launch"]["queue_to_launch_s"]["coarse"])                           # n < 20 is labelled
            self.assertIsNotNone(a["heavy"]["queue_to_payload_end_s"]["p95"])
            self.assertGreater(a["heavy"]["overlap_s"], 0)                                        # three phases truly overlapped
        self.assertEqual(len(self.starts()), 6)                                                    # 3 baseline + 3 candidate launches

    def test_unequal_successful_completions_make_the_comparison_invalid_not_averaged(self):
        done, out = self.run_cmp(env={"PICK_EXIT": "3"})
        self.assertEqual(done.returncode, 1, done.stdout)
        report = json.load(open(os.path.join(out, "report.json")))
        self.assertFalse(report["comparison"]["valid"])
        self.assertIn("unequal successful completions", report["comparison"]["reason"])
        self.assertEqual(report["comparison"]["successful_launches"], [0, 3])
        self.assertIsNone(report["arms"]["baseline"]["launch"]["queue_to_launch_s"]["p95"])

    def test_native_mode_is_refused_without_the_coordinators_authorization(self):
        done, _ = self.run_cmp(["--mode", "native"])
        self.assertEqual(done.returncode, 2)
        self.assertEqual(self.starts(), [])
