"""Regressions for the independent review's R5-R7: helper lifecycle, route-local pressure, signal validity and sources."""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from tests.fleet import Fleet, jdump, jload, ROOT

PREFLIGHT = os.path.join(ROOT, "bin", "preflight")


def receipts(text):
    return [json.loads(line.split(" ", 1)[1]) for line in text.splitlines() if line.startswith("CONDUCTOR_HEAVY ")]


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class HelperLifecycleTest(unittest.TestCase):
    """Real nested foreground helpers in their own session/group; every pid here was started by these tests."""

    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.env = dict(os.environ, CONDUCTOR_ORCA_STATE_DIR=self.state, OMP_STATS_DB=os.path.join(self.state, "none.db"))
        self.kill = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for pid in self.kill:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    PARENT = ("import os, subprocess, sys, time\n"
              "mode, marker = sys.argv[1], sys.argv[2]\n"
              "inner = subprocess.Popen([sys.executable, '-c', 'import os,sys,time; open(sys.argv[1],\"w\").write(str(os.getpid())); time.sleep(float(sys.argv[2])); "
              "open(sys.argv[1]+\".done\",\"w\").write(\"ran\")', marker, sys.argv[3]], start_new_session=True)\n"
              "while not os.path.exists(marker): time.sleep(0.02)\n"
              "print('ready', flush=True)\n"
              "if mode == 'wait': inner.wait()\n"
              "elif mode == 'error': raise SystemExit(9)\n")

    def start(self, mode, extra=(), helper_seconds="30"):
        marker = os.path.join(self.state, "helper-%s.pid" % mode)
        p = subprocess.Popen([PREFLIGHT, "heavy", "--owner", "t:" + mode] + list(extra) + ["--", sys.executable, "-c", self.PARENT, mode, marker, helper_seconds],
                             cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env, start_new_session=True)
        self.kill_group = p.pid
        self.assertEqual(p.stdout.readline().strip(), "ready")
        helper = int(open(marker).read())
        self.kill.append(helper)
        return p, helper, marker

    def test_cancel_terminates_an_ordinary_helper_in_another_group_and_reports_the_lifecycle(self):
        p, helper, marker = self.start("wait")
        self.assertNotEqual(os.getpgid(helper), os.getpgid(p.pid))
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=60)
        last = receipts(err)[-1]
        self.assertFalse(alive(helper), "helper outlived the wrapper")
        self.assertFalse(os.path.exists(marker + ".done"))                                            # it did not run to completion
        self.assertEqual(last["verdict"], "payload_exit", err)
        tree = last["tree"]
        self.assertIn(helper, tree["recorded_pids"])
        self.assertEqual(tree["cause"], "cancel")
        signals = [e for e in tree["events"] if e["event"] == "signal"]
        self.assertTrue(signals and helper in signals[0]["pids"] and signals[0]["signal"] == "SIGTERM", tree)

    def test_error_and_normal_exit_do_not_leave_helpers_behind_and_say_so(self):
        for mode, want in (("error", 9), ("ok", 0)):
            with self.subTest(mode=mode):
                p, helper, marker = self.start(mode)
                out, err = p.communicate(timeout=60)
                self.assertEqual(p.returncode, want, err)
                self.assertFalse(alive(helper))
                tree = receipts(err)[-1]["tree"]
                self.assertEqual(tree["cause"], "leftover_helpers")
                self.assertTrue(any(e["event"] == "leftover" and helper in e["pids"] for e in tree["events"]))

    def test_timeout_stops_the_owned_tree_only_and_reports_it(self):
        p, helper, marker = self.start("wait", extra=["--max-run", "1"])
        out, err = p.communicate(timeout=60)
        self.assertFalse(alive(helper))
        tree = receipts(err)[-1]["tree"]
        self.assertEqual(tree["cause"], "timeout")
        self.assertNotEqual(p.returncode, 0)

    def test_unrelated_processes_are_never_signalled(self):
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.kill += [bystander.pid, sibling.pid]
        p, helper, marker = self.start("wait")
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=60)
        self.assertTrue(alive(bystander.pid) and alive(sibling.pid))
        self.assertEqual((bystander.poll(), sibling.poll()), (None, None))

    def test_signalling_refuses_the_wrapper_its_ancestors_and_recycled_pids(self):
        from conductor_orca import proctree
        table = proctree.snapshot()
        me = os.getpid()
        self.assertIn(me, proctree.protected(table))
        self.assertIn(os.getppid(), proctree.protected(table))
        self.assertEqual(proctree.signal_owned({me: table[me][3]}, table, 0), [])                      # itself: skipped
        self.assertEqual(proctree.signal_owned({os.getppid(): table[os.getppid()][3]}, table, 0), [])  # caller's shell: skipped
        victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.kill.append(victim.pid)
        table = proctree.snapshot()
        self.assertEqual(proctree.signal_owned({victim.pid: "Mon Jan  1 00:00:00 1990"}, table, signal.SIGTERM), [])   # wrong start time
        self.assertIsNone(victim.poll())
        self.assertEqual(proctree.signal_owned({victim.pid: table[victim.pid][3]}, table, signal.SIGTERM), [victim.pid])
        victim.wait(timeout=10)

    def test_unprovable_termination_is_exit_70_and_never_a_clean_completion(self):
        import contextlib
        import io
        from unittest import mock
        from conductor_orca import heavy, proctree
        os.environ["CONDUCTOR_ORCA_STATE_DIR"] = self.state
        self.addCleanup(os.environ.pop, "CONDUCTOR_ORCA_STATE_DIR", None)
        stubborn = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
        errors = io.StringIO()
        # KILL is made a no-op (signal 0) so the process genuinely cannot be proven gone within the drain window
        with mock.patch.object(heavy, "KILL_AFTER_S", 0.5), mock.patch.object(heavy, "DRAIN_S", 1.0), mock.patch.object(proctree, "KILL", 0), \
                mock.patch.object(heavy.pressure, "gate", return_value={"gated": False, "reasons": [], "evidence": {"host": {"measured": True, "meters": {}}}}), \
                contextlib.redirect_stderr(errors):
            code = heavy.run(["--owner", "t:stubborn", "--max-run", "1", "--", sys.executable, "-c", stubborn])
        last = receipts(errors.getvalue())[-1]
        for pid in last.get("alive", []):
            self.kill.append(pid)
        self.assertEqual((code, last["verdict"]), (heavy.UNVERIFIED, "termination_unverified"), errors.getvalue())
        self.assertTrue(last["alive"])
        self.assertEqual(last["tree"]["cause"], "timeout")


class RouteLocalityTest(Fleet):
    def omp_with_fallback(self):
        cfg = jload(self.omp_config)
        cfg["modelRoles"]["implement"] = "devin/claude-sonnet-5-5:high,anthropic/claude-sonnet-5-5:high"
        cfg["retry"] = {"modelFallback": True}
        jdump(cfg, self.omp_config)

    def test_a_pressured_fallback_does_not_block_a_clear_primary_but_is_reported(self):
        self.omp_with_fallback()
        self.tool("preflight", "note", "--route", "anthropic", "--kind", "retry-after", "--value", "300", env={"CONDUCTOR_ORCA_STATE_DIR": self.state_dir})
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "7")
        receipt = self.receipt(got)
        self.assertEqual((got.returncode, receipt["verdict"]), (0, "launched"), got.stdout)
        self.assertEqual(receipt["pressure"]["attempted_route"], "devin")
        self.assertTrue(receipt["pressure"]["fallback_routes_not_gated"]["anthropic"])
        self.assertIn("fallback hop", receipt["pressure"]["limit"])

    def test_a_pressured_primary_blocks_and_only_that_route(self):
        self.omp_with_fallback()
        env = {"CONDUCTOR_ORCA_STATE_DIR": self.state_dir}
        self.tool("preflight", "note", "--route", "devin", "--kind", "retry-after", "--value", "300", env=env)
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "7")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "route_pressure"), got.stdout)
        self.assertEqual(self.starts(), [])
        cfg = jload(self.omp_config)
        cfg["modelRoles"]["implement"] = "anthropic/claude-sonnet-5-5:high"
        jdump(cfg, self.omp_config)
        self.assertEqual(self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "8").returncode, 0)


class SignalValidityTest(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.old = {k: os.environ.get(k) for k in ("CONDUCTOR_ORCA_STATE_DIR", "OMP_STATS_DB")}
        os.environ["CONDUCTOR_ORCA_STATE_DIR"] = self.state
        os.environ["OMP_STATS_DB"] = os.path.join(self.state, "stats.db")
        self.addCleanup(self.restore)

    def restore(self):
        for k, v in self.old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def stats(self, rows):
        conn = sqlite3.connect(os.environ["OMP_STATS_DB"])
        conn.execute("create table messages (id integer primary key autoincrement, provider text, timestamp integer, stop_reason text, error_message text, ttft real)")
        conn.executemany("insert into messages (provider, timestamp, stop_reason, error_message, ttft) values (?,?,?,?,?)", rows)
        conn.commit()
        conn.close()

    def test_future_dated_records_never_count_as_current(self):
        from conductor_orca import pressure
        for i in range(3):
            pressure.note("future", "resource-error", now=10000 + i)
        got = pressure.gate("launch", "future", now=1000)
        self.assertFalse(got["gated"], got)
        notes = got["evidence"]["route_signals"]["notes"]
        self.assertEqual((notes["state"], notes["detail"]["future_ignored"]), ("future", 3))          # distinguished from a healthy route
        pressure.note("future2", "retry-after", 60, now=1000)
        self.assertTrue(pressure.gate("launch", "future2", now=1010)["gated"])                         # a valid current note still gates

    def test_missing_unreadable_and_malformed_storage_are_not_a_healthy_observation(self):
        from conductor_orca import pressure
        got = pressure.gate("launch", "never-seen", now=1000)
        self.assertEqual((got["gated"], got["evidence"]["route_signals"]["notes"]["state"]), (False, "unobserved"))
        os.makedirs(os.path.join(self.state, "signals"), exist_ok=True)
        with open(os.path.join(self.state, "signals", "broken.jsonl"), "w") as f:
            f.write("not json\n{\"ts\": \"x\", \"kind\": \"latency\"}\n")
        broken = pressure.gate("launch", "broken", now=1000)
        self.assertEqual((broken["gated"], broken["evidence"]["route_signals"]["notes"]["state"]), (False, "unreadable"))
        self.assertEqual(broken["evidence"]["route_signals"]["notes"]["detail"]["malformed"], 2)
        os.mkdir(os.path.join(self.state, "signals", "dir.jsonl"))                                       # exists but cannot be read as a file
        self.assertEqual(pressure.gate("launch", "dir", now=1000)["evidence"]["route_signals"]["notes"]["state"], "unreadable")

    def test_retry_after_with_an_end_before_its_start_is_ignored(self):
        from conductor_orca import pressure
        os.makedirs(os.path.join(self.state, "signals"), exist_ok=True)
        with open(os.path.join(self.state, "signals", "odd.jsonl"), "w") as f:
            f.write(json.dumps({"ts": 1000, "kind": "retry-after", "until": 900}) + "\n")
        got = pressure.gate("launch", "odd", now=950)
        self.assertFalse(got["gated"])

    def test_omp_stats_429_retry_after_errors_and_ttft_are_read_from_the_real_source(self):
        from conductor_orca import pressure
        now = time.time()
        ms = lambda t: int(t * 1000)
        err429 = '429 {"type":"error"} retry-after-ms=120000'
        self.stats([("anthropic", ms(now - 30), "error", err429, None)] +
                   [("devin", ms(now - 10 - i), "stop", "", 1000.0) for i in range(5)])
        limited = pressure.gate("launch", "anthropic", now=now)
        self.assertTrue(limited["gated"] and "Retry-After" in limited["reasons"][0], limited)          # 429 with its own retry-after-ms
        self.assertGreater(limited["evidence"]["route_signals"]["retry_after_s"], 80)
        self.assertFalse(pressure.gate("launch", "devin", now=now)["gated"])                           # other route unaffected
        self.assertEqual(pressure.gate("launch", "devin", now=now)["evidence"]["route_signals"]["stats"]["state"], "observed")
        self.assertFalse(pressure.gate("launch", "anthropic", now=now + 200)["gated"])                 # retry-after expired

    def test_stats_errors_and_slow_ttft_gate_only_with_their_sample_size_and_window(self):
        from conductor_orca import pressure
        now = time.time()
        ms = lambda t: int(t * 1000)
        self.stats([("openai-codex", ms(now - 5 - i), "error", "503 service unavailable", None) for i in range(2)])
        self.assertFalse(pressure.gate("launch", "openai-codex", now=now)["gated"])                    # 2 < 3
        os.remove(os.environ["OMP_STATS_DB"])
        self.stats([("openai-codex", ms(now - 5 - i), "error", "503 service unavailable", None) for i in range(3)])
        self.assertTrue(pressure.gate("launch", "openai-codex", now=now)["gated"])
        os.remove(os.environ["OMP_STATS_DB"])
        self.stats([("openai-codex", ms(now - 400 - i), "error", "503 service unavailable", None) for i in range(5)])
        self.assertFalse(pressure.gate("launch", "openai-codex", now=now)["gated"])                    # outside the 300 s window
        os.remove(os.environ["OMP_STATS_DB"])
        self.stats([("slow", ms(now - 5 - i), "stop", "", 130000.0) for i in range(20)])
        got = pressure.gate("launch", "slow", now=now)
        self.assertTrue(got["gated"], got)
        self.assertEqual(got["evidence"]["route_signals"]["latency"]["n"], 20)

    def test_stats_stale_unreadable_or_future_are_reported_not_treated_as_healthy_or_current(self):
        from conductor_orca import pressure
        now = time.time()
        ms = lambda t: int(t * 1000)
        self.stats([("devin", ms(now - 5000), "stop", "", 100.0)])
        stale = pressure.gate("launch", "devin", now=now)["evidence"]["route_signals"]["stats"]
        self.assertEqual(stale["state"], "stale")
        os.remove(os.environ["OMP_STATS_DB"])
        self.stats([("devin", ms(now + 99999), "error", "x", None) for _ in range(5)])
        got = pressure.gate("launch", "devin", now=now)
        self.assertFalse(got["gated"])
        self.assertEqual(got["evidence"]["route_signals"]["stats"]["future_ignored"], 5)
        open(os.environ["OMP_STATS_DB"], "w").write("garbage")
        self.assertEqual(pressure.gate("launch", "devin", now=now)["evidence"]["route_signals"]["stats"]["state"], "unreadable")
        os.remove(os.environ["OMP_STATS_DB"])
        self.assertEqual(pressure.gate("launch", "devin", now=now)["evidence"]["route_signals"]["stats"]["state"], "unobserved")

    def test_io_and_resource_meters_gate_only_when_sustained_and_say_when_unreadable(self):
        from conductor_orca import pressure
        steady = lambda v: (lambda: v)
        ok = {"free_pct": steady(50), "swap_mb": steady(10.0), "files": steady(0.1), "disk_free": steady(0.5)}
        paging = iter([0, 100, 200, 300])
        self.assertFalse(pressure.host_state(4, 3.0, reader=dict(ok, paging=lambda: float(next(paging))), with_disk_rate=False)[0])
        burst = iter([0, 0, 90000, 90000])
        got = pressure.host_state(4, 3.0, reader=dict(ok, paging=lambda: float(next(burst))), with_disk_rate=False)
        self.assertFalse(got[0], got)                                                                  # one burst interval is not sustained
        sustained = iter([0, 5000, 10000, 15000])
        got = pressure.host_state(4, 3.0, reader=dict(ok, paging=lambda: float(next(sustained))), with_disk_rate=False)
        self.assertTrue(got[0] and "paging I/O" in got[1][0], got)
        self.assertTrue(pressure.host_state(2, 0.0, reader=dict(ok, files=steady(0.95)), with_disk_rate=False)[0])
        self.assertTrue(pressure.host_state(2, 0.0, reader=dict(ok, disk_free=steady(0.01)), with_disk_rate=False)[0])
        def boom():
            raise OSError("vm_stat gone")
        got = pressure.host_state(2, 0.0, reader=dict(ok, paging=boom), with_disk_rate=False)
        self.assertEqual((got[0], got[2]["meters"]["paging"], got[2]["meters"]["free_pct"]), (False, "unreadable", "observed"))
        self.assertIn("vm_stat gone", got[2]["why"]["paging"])
        self.assertIn("not available", got[2]["io"])                                                   # disk saturation limit stated


class RouteWiringTest(unittest.TestCase):
    def test_heavy_phase_that_calls_a_provider_is_gated_on_that_route_only(self):
        state = tempfile.mkdtemp()
        env = dict(os.environ, CONDUCTOR_ORCA_STATE_DIR=state, OMP_STATS_DB=os.path.join(state, "none.db"))
        subprocess.run([PREFLIGHT, "note", "--route", "devin", "--kind", "retry-after", "--value", "300"], cwd=ROOT, env=env, capture_output=True, check=True)
        run = lambda *a: subprocess.run([PREFLIGHT, "heavy", "--owner", "o"] + list(a) + ["--", "true"], cwd=ROOT, capture_output=True, text=True, env=env)
        self.assertEqual(run("--route", "devin").returncode, 75)
        self.assertEqual(run("--route", "anthropic").returncode, 0)
        self.assertEqual(run().returncode, 0)                                                          # a phase with no provider is unaffected


if __name__ == "__main__":
    unittest.main()
