import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HOLD = "import sys,time; print('busy', flush=True); time.sleep(float(sys.argv[1]))"


def receipts(text):
    return [json.loads(line.split(" ", 1)[1]) for line in text.splitlines() if line.startswith("CONDUCTOR_HEAVY ")]


class HeavyPhaseTest(unittest.TestCase):
    """Heavy phases have no slot and no count; only a measured condition delays them, and only the affected scope."""

    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.bin = tempfile.mkdtemp()
        self.procs = []
        self.env = dict(os.environ, CONDUCTOR_ORCA_STATE_DIR=self.state, PATH=self.bin + os.pathsep + os.environ["PATH"])
        self.measure(free=60, swap="used = 100.00M")

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdout.close()
            p.stderr.close()

    def measure(self, free, swap):
        """Install stand-in OS meters for the real CLI path: memory_pressure -Q and sysctl vm.swapusage."""
        for name, body in (("memory_pressure", "echo 'System-wide memory free percentage: %d%%'" % free),
                           ("sysctl", "echo 'total = 4096.00M  %s  free = 1.00M  (encrypted)'" % swap)):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write("#!/bin/sh\n%s\n" % body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def cmd(self, *args, wait=None, owner="nick:item-1"):
        out = [os.path.join(ROOT, "bin", "preflight"), "heavy", "--owner", owner, "--task", "t"]
        if wait is not None:
            out += ["--wait", str(wait)]
        return out + ["--"] + list(args)

    def run_heavy(self, *args, **kw):
        return subprocess.run(self.cmd(*args, **kw), cwd=ROOT, capture_output=True, text=True, env=self.env)

    def hold(self, seconds=30, owner="holder"):
        p = subprocess.Popen(self.cmd(sys.executable, "-c", HOLD, str(seconds), owner=owner), cwd=ROOT, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env)
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), "busy")
        return p

    def test_more_than_two_heavy_phases_overlap_at_once_under_light_load(self):
        for n in range(5):
            self.hold(owner="p%d" % n)
        extra = self.run_heavy(sys.executable, "-c", "print('ran')", owner="sixth")
        self.assertEqual((extra.returncode, extra.stdout.strip()), (0, "ran"), extra.stderr)       # sixth while five are running
        self.assertTrue(all(p.poll() is None for p in self.procs))                                  # truly overlapping
        verdicts = [r["verdict"] for r in receipts(extra.stderr)]
        self.assertEqual(verdicts, ["started", "payload_exit"])
        self.assertTrue(all("slot" not in r and "holders" not in r for r in receipts(extra.stderr)))

    def test_payload_exit_codes_are_the_payloads_own_including_75(self):
        self.assertEqual(self.run_heavy(sys.executable, "-c", "raise SystemExit(7)").returncode, 7)
        got = self.run_heavy(sys.executable, "-c", "raise SystemExit(75)")
        self.assertEqual(got.returncode, 75)
        self.assertEqual(receipts(got.stderr)[-1]["verdict"], "payload_exit")                       # a payload 75 is not pressure
        self.assertEqual(self.run_heavy("/nonexistent/definitely-not-here").returncode, 127)

    def test_measured_memory_pressure_delays_only_the_phase_and_names_its_measurements(self):
        self.measure(free=3, swap="used = 100.00M")
        got = self.run_heavy(sys.executable, "-c", "print('ran')")
        self.assertEqual((got.returncode, got.stdout), (75, ""), got.stderr)
        last = receipts(got.stderr)[-1]
        self.assertEqual(last["verdict"], "resource_pressure")
        host = last["evidence"]["host"]
        self.assertEqual((host["samples"], host["measured"]), (3, True))
        self.assertIn("window_s", host)
        self.assertIn("io", host)                                                                   # unmeasured I/O is declared, not invented
        self.assertTrue(any("memory free" in r for r in last["reasons"]))
        self.measure(free=60, swap="used = 100.00M")                                                 # pressure gone: runs immediately
        self.assertEqual(self.run_heavy("true").returncode, 0)

    def test_swap_growth_over_the_window_gates(self):
        from conductor_orca import pressure
        def meters(free, swap):
            f, w = iter(free), iter(swap)
            return {"free_pct": lambda: next(f), "swap_mb": lambda: next(w)}
        got = pressure.host_state(5, 0.0, reader=meters([50] * 5, [100.0, 200.0, 300.0, 400.0, 500.0]))
        self.assertTrue(got[0] and "swap used grew" in got[1][0], got)
        steady = pressure.host_state(5, 0.0, reader=meters([50] * 5, [100.0] * 5))
        self.assertFalse(steady[0])
        one_low = pressure.host_state(5, 0.0, reader=meters([50, 4, 50, 50, 50], [100.0] * 5))
        self.assertFalse(one_low[0])                                                                 # a single dip is not a trend

    def test_unreadable_meter_does_not_gate_and_says_so(self):
        path = os.path.join(self.bin, "memory_pressure")
        with open(path, "w") as f:
            f.write("#!/bin/sh\nexit 3\n")
        got = self.run_heavy("true")
        self.assertEqual(got.returncode, 0, got.stderr)
        meters = receipts(got.stderr)[0]["meters"]
        self.assertEqual(meters["free_pct"], "unreadable")                                           # named, not silently healthy
        self.assertEqual(meters["swap_mb"], "observed")                                              # the other meters still measure

    def test_wait_re_measures_and_proceeds_when_pressure_clears(self):
        self.measure(free=3, swap="used = 100.00M")
        waiter = subprocess.Popen(self.cmd(sys.executable, "-c", "print('ran')", wait=30), cwd=ROOT, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=self.env)
        self.procs.append(waiter)
        time.sleep(3)
        self.assertIsNone(waiter.poll())
        self.measure(free=60, swap="used = 100.00M")
        out, err = waiter.communicate(timeout=30)
        self.assertEqual((waiter.returncode, out.strip()), (0, "ran"), err)

    def test_wait_is_finite_and_validated_and_no_slot_options_exist(self):
        for bad in ("nan", "inf", "-1", "3601", "x"):
            with self.subTest(wait=bad):
                self.assertEqual(self.run_heavy("true", wait=bad).returncode, 2)
        for extra in (["--max", "3"], ["--dir", self.state], ["--slots", "2"]):
            got = subprocess.run([os.path.join(ROOT, "bin", "preflight"), "heavy", "--owner", "o"] + extra + ["--", "true"],
                                 cwd=ROOT, capture_output=True, text=True, env=self.env)
            self.assertEqual(got.returncode, 2, extra)
        self.assertEqual(self.run_heavy("true", owner="bad owner;rm").returncode, 2)

    def test_no_transition_acknowledgement_or_reservation_is_needed(self):
        self.assertFalse(os.path.exists(os.path.join(self.state, "transition.json")))
        self.assertEqual(self.run_heavy("true").returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.state, "heavy")))                          # no slot files exist


class RouteSignalTest(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        os.environ["CONDUCTOR_ORCA_STATE_DIR"] = self.state
        self.addCleanup(os.environ.pop, "CONDUCTOR_ORCA_STATE_DIR", None)

    def test_retry_after_binds_only_its_own_route_until_it_expires(self):
        from conductor_orca import pressure
        pressure.note("devin", "retry-after", 120, now=1000.0)
        gated = pressure.gate("launch", "devin", now=1010.0)
        self.assertTrue(gated["gated"] and "Retry-After" in gated["reasons"][0], gated)
        self.assertFalse(pressure.gate("launch", "openai-codex", now=1010.0)["gated"])                # another route proceeds
        self.assertFalse(pressure.gate("launch", "devin", now=1200.0)["gated"])                       # expired

    def test_resource_errors_and_p95_need_their_sample_size_inside_their_window(self):
        from conductor_orca import pressure
        for n in range(2):
            pressure.note("anthropic", "resource-error", now=1000.0 + n)
        self.assertFalse(pressure.gate("launch", "anthropic", now=1010.0)["gated"])                   # 2 < 3 samples
        pressure.note("anthropic", "resource-error", now=1003.0)
        self.assertTrue(pressure.gate("launch", "anthropic", now=1010.0)["gated"])
        self.assertFalse(pressure.gate("launch", "anthropic", now=1000.0 + 400)["gated"])             # outside the 300 s window
        for n in range(19):
            pressure.note("slow", "latency", 130000, now=2000.0 + n)
        got = pressure.gate("launch", "slow", now=2030.0)
        self.assertFalse(got["gated"], got)                                                           # 19 < 20 samples: not evidence
        self.assertEqual(got["evidence"]["route_signals"]["latency"]["n"], 19)
        pressure.note("slow", "latency", 130000, now=2020.0)
        self.assertTrue(pressure.gate("launch", "slow", now=2030.0)["gated"])
        for n in range(20):
            pressure.note("fast", "latency", 900, now=2000.0 + n)
        self.assertFalse(pressure.gate("launch", "fast", now=2030.0)["gated"])

    def test_notes_are_validated_and_cli_roundtrips(self):
        from conductor_orca import pressure
        for route, kind, value in (("bad route", "latency", 5), ("r", "unknown", 1), ("r", "latency", -1), ("r", "retry-after", float("nan")), ("r", "retry-after", True)):
            with self.subTest(route=route, kind=kind, value=value), self.assertRaises(ValueError):
                pressure.note(route, kind, value)
        env = dict(os.environ, CONDUCTOR_ORCA_STATE_DIR=self.state)
        run = lambda *a: subprocess.run([os.path.join(ROOT, "bin", "preflight")] + list(a), cwd=ROOT, capture_output=True, text=True, env=env)
        self.assertEqual(run("note", "--route", "devin", "--kind", "retry-after", "--value", "300").returncode, 0)
        got = run("gate", "--scope", "launch", "--route", "devin")
        self.assertEqual((got.returncode, json.loads(got.stdout)["verdict"]), (75, "gated"))
        self.assertEqual(run("gate", "--scope", "launch", "--route", "other").returncode, 0)


if __name__ == "__main__":
    unittest.main()
