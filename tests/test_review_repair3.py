"""Regressions for the e637/e638 review F1-F3: finite fail-closed termination, measured (not requested) rates, route-local freshness."""
import contextlib
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.fleet import ROOT


def receipts(text):
    return [json.loads(line.split(" ", 1)[1]) for line in text.splitlines() if line.startswith("CONDUCTOR_HEAVY ")]


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


GATE_OPEN = {"gated": False, "reasons": [], "evidence": {"host": {"measured": True, "meters": {}}}}


class ProcessObservationLossTest(unittest.TestCase):
    """F2: with the process table permanently unreadable the wrapper still ends within a bound and says termination is unverified.
    Every process here is a disposable one started by this test; bystanders are never in the wrapper's tree."""

    def setUp(self):
        self.state = tempfile.mkdtemp()
        os.environ["CONDUCTOR_ORCA_STATE_DIR"] = self.state
        self.addCleanup(os.environ.pop, "CONDUCTOR_ORCA_STATE_DIR", None)
        self.kill = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for pid in self.kill:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def blind_run(self, command, kill_after=0.3, drain=0.3, max_run="30"):
        """heavy.run with a process table that is readable exactly once (the start-up check) and never again."""
        from conductor_orca import heavy, proctree
        real, calls = proctree.snapshot, []

        def table():
            calls.append(1)
            if len(calls) == 1:
                return real()
            raise proctree.SnapshotError("ps unavailable")
        errors = io.StringIO()
        with mock.patch.object(proctree, "snapshot", side_effect=table), mock.patch.object(heavy, "KILL_AFTER_S", kill_after), \
                mock.patch.object(heavy, "DRAIN_S", drain), mock.patch.object(heavy.pressure, "gate", return_value=GATE_OPEN), \
                contextlib.redirect_stderr(errors):
            began = time.monotonic()
            code = heavy.run(["--owner", "t:blind", "--max-run", max_run, "--"] + command)
            elapsed = time.monotonic() - began
        return code, elapsed, receipts(errors.getvalue())[-1]

    def test_reaped_child_and_no_table_still_ends_with_exit_70_inside_the_bound(self):
        code, elapsed, last = self.blind_run(["/usr/bin/true"])
        self.assertEqual((code, last["verdict"]), (70, "termination_unverified"), last)
        self.assertLess(elapsed, 5.0)                                                                   # real clock; bound is ~0.3 s + one tick
        self.assertEqual(last["tree"]["observation"], "process_table_unreadable")
        self.assertEqual(last["tree"]["recorded"], 0)                                                   # an empty set is not proof of absence
        self.assertEqual(last["alive"], [])

    def test_running_child_is_stopped_as_the_only_proven_owned_process_and_helper_and_bystander_are_untouched(self):
        helper_pid = os.path.join(self.state, "helper.pid")
        payload = ("import subprocess,sys,time,os\n"
                   "h=subprocess.Popen([sys.executable,'-c','import os,sys,time;open(sys.argv[1],\"w\").write(str(os.getpid()));time.sleep(60)',sys.argv[1]],start_new_session=True)\n"
                   "time.sleep(60)\n")
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.kill.append(bystander.pid)
        code, elapsed, last = self.blind_run([sys.executable, "-c", payload, helper_pid])
        if os.path.exists(helper_pid):
            self.kill.append(int(open(helper_pid).read()))
        self.assertEqual((code, last["verdict"]), (70, "termination_unverified"), last)
        self.assertLess(elapsed, 6.0)
        signals = [e for e in last["tree"]["events"] if e["event"] == "signal"]
        self.assertTrue(signals and all(len(e["pids"]) == 1 for e in signals), signals)                 # only the held child, by Popen
        self.assertIsNone(bystander.poll())
        if os.path.exists(helper_pid):
            self.assertTrue(alive(int(open(helper_pid).read())))                                         # ownership unproven: not signalled
        self.assertFalse(any(e["pids"] == [os.getpid()] for e in signals))

    def test_child_that_ignores_term_is_killed_by_handle_and_wait_still_ends(self):
        stubborn = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        code, elapsed, last = self.blind_run([sys.executable, "-c", stubborn])
        self.assertEqual((code, last["verdict"]), (70, "termination_unverified"), last)
        self.assertLess(elapsed, 6.0)
        names = [e["signal"] for e in last["tree"]["events"] if e["event"] == "signal"]
        self.assertEqual(names[:2], ["SIGTERM", "SIGKILL"])

    def test_normal_nested_cancel_and_bystander_isolation_still_hold_when_the_table_is_readable(self):
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.kill.append(bystander.pid)
        marker = os.path.join(self.state, "inner.pid")
        payload = ("import subprocess,sys,time,os\n"
                   "subprocess.Popen([sys.executable,'-c','import os,sys,time;open(sys.argv[1],\"w\").write(str(os.getpid()));time.sleep(60)',sys.argv[1]],start_new_session=True)\n"
                   "while not os.path.exists(sys.argv[1]): time.sleep(.02)\nprint('ready',flush=True)\ntime.sleep(60)\n")
        p = subprocess.Popen([os.path.join(ROOT, "bin", "preflight"), "heavy", "--owner", "t:cancel", "--", sys.executable, "-c", payload, marker],
                             cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=dict(os.environ, OMP_STATS_DB=os.path.join(self.state, "none.db")), start_new_session=True)
        self.addCleanup(p.kill)
        self.assertEqual(p.stdout.readline().strip(), "ready")
        inner = int(open(marker).read())
        self.kill.append(inner)
        p.send_signal(signal.SIGTERM)
        began = time.monotonic()
        _, err = p.communicate(timeout=60)
        self.assertLess(time.monotonic() - began, 15)
        last = receipts(err)[-1]
        self.assertEqual((last["verdict"], last["tree"]["observation"]), ("payload_exit", "ok"))
        self.assertFalse(alive(inner))
        self.assertIsNone(bystander.poll())


class MeasuredRateTest(unittest.TestCase):
    """F3: rates and window length come from monotonic sample times; the requested sleeps are only a request."""

    def test_slow_reader_rate_uses_the_elapsed_interval_not_the_requested_window(self):
        from conductor_orca import pressure
        reads = []

        def paging():
            time.sleep(0.4)                                   # a slow meter: ~0.4 s per call
            reads.append(time.monotonic())
            return 500.0 * len(reads)
        began = time.monotonic()
        gated, reasons, ev = pressure.host_state(3, 0.1, reader={"paging": paging}, with_disk_rate=False)   # requested step 0.05 s: nominal 10000 pages/s, real ~1200
        gaps = [b - a for a, b in zip(reads, reads[1:])]
        self.assertTrue(all(g >= 0.4 for g in gaps), gaps)
        self.assertFalse(gated, (reasons, ev))
        for got, gap in zip(ev["paging_pages_per_s"], gaps):
            self.assertAlmostEqual(got, 500.0 / gap, delta=30)                                           # derived from observed timestamps
        self.assertLess(max(ev["paging_pages_per_s"]), pressure.PAGING_PAGES_PER_S)
        self.assertGreaterEqual(ev["window_s"], sum(gaps) - 0.05)                                         # reported window = observed span
        self.assertEqual(ev["requested_window_s"], 0.1)
        self.assertGreater(time.monotonic() - began, 0.8)

    def test_genuinely_fast_paging_over_real_intervals_still_gates(self):
        from conductor_orca import pressure
        n = iter(range(10))

        def paging():
            time.sleep(0.1)
            return 1000.0 * next(n)                           # 1000 pages per ~0.1 s = ~10000 pages/s, sustained
        gated, reasons, ev = pressure.host_state(3, 0.0, reader={"paging": paging}, with_disk_rate=False)
        self.assertTrue(gated and "paging I/O" in reasons[0], (reasons, ev))
        self.assertTrue(all(r >= pressure.PAGING_PAGES_PER_S for r in ev["paging_pages_per_s"]))

    def test_near_zero_elapsed_intervals_are_unmeasurable_not_infinite_rates(self):
        from conductor_orca import pressure
        n = iter(range(10))
        gated, reasons, ev = pressure.host_state(3, 0.0, reader={"paging": lambda: 5000.0 * next(n)}, with_disk_rate=False)
        self.assertFalse(gated, reasons)
        self.assertIn("unmeasurable", ev["paging_pages_per_s"])


class RouteFreshnessTest(unittest.TestCase):
    """F3: freshness, sample counts and cause belong to the route that is actually being attempted."""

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
        conn.execute("create table if not exists messages (id integer primary key autoincrement, provider text, timestamp integer, stop_reason text, error_message text, ttft real)")
        conn.executemany("insert into messages (provider, timestamp, stop_reason, error_message, ttft) values (?,?,?,?,?)", rows)
        conn.commit()
        conn.close()

    def test_fresh_unrelated_provider_does_not_make_a_stale_route_observed(self):
        from conductor_orca import pressure
        now = 100000.0
        self.stats([("devin", int((now - 9000) * 1000), "stop", "", 100.0), ("anthropic", int((now - 1) * 1000), "stop", "", 100.0)])
        got = pressure.gate("launch", "devin", now=now)["evidence"]["route_signals"]
        self.assertEqual(got["stats"]["state"], "stale")
        self.assertAlmostEqual(got["stats"]["route_newest_age_s"], 9000, delta=1)
        self.assertAlmostEqual(got["stats"]["source_newest_age_s"], 1, delta=1)                         # the other route is context, not this route's freshness
        self.assertEqual(pressure.gate("launch", "anthropic", now=now)["evidence"]["route_signals"]["stats"]["state"], "observed")
        self.assertEqual(pressure.gate("launch", "absent", now=now)["evidence"]["route_signals"]["stats"]["state"], "unobserved")

    def test_expired_notes_are_stale_not_observed_and_active_ones_still_gate(self):
        from conductor_orca import pressure
        pressure.note("devin", "retry-after", 10, now=1000.0)
        pressure.note("devin", "latency", 500, now=1000.0)
        for i in range(3):
            pressure.note("devin", "resource-error", now=1000.0 + i)
        old = pressure.gate("launch", "devin", now=10000.0)
        self.assertFalse(old["gated"])
        self.assertEqual(old["evidence"]["route_signals"]["notes"]["state"], "stale")
        self.assertEqual(old["evidence"]["route_signals"]["notes"]["detail"]["expired"], 5)
        self.assertEqual(old["evidence"]["route_signals"]["errors"]["state"], "unobserved")
        self.assertEqual(old["evidence"]["route_signals"]["latency"]["state"], "unobserved")
        fresh = pressure.gate("launch", "devin", now=1005.0)                                           # existing expiry behaviour: inside windows
        self.assertTrue(fresh["gated"])
        self.assertEqual(fresh["evidence"]["route_signals"]["notes"]["state"], "observed")
        self.assertEqual(fresh["evidence"]["route_signals"]["errors"]["state"], "observed")

    def test_ordinary_400_bad_arguments_are_reported_but_never_gate(self):
        from conductor_orca import pressure
        now = 100000.0
        self.stats([("devin", int((now - i) * 1000), "error", "400 invalid request: unsupported parameter", None) for i in range(5)])
        got = pressure.gate("launch", "devin", now=now)
        self.assertFalse(got["gated"], got)
        errors = got["evidence"]["route_signals"]["errors"]
        self.assertEqual((errors["raw_error_rows"], errors["n"], errors["by_class"]), (5, 0, {"client": 5}))
        self.assertEqual(got["evidence"]["route_signals"]["stats"]["state"], "observed")

    def test_genuine_provider_pressure_resource_and_transient_errors_gate_with_their_cause(self):
        from conductor_orca import pressure
        now = 100000.0
        cases = {"anthropic": ("429 rate limit exceeded", "provider_pressure"), "openai": ("503 service unavailable", "transient"),
                 "local": ("ENOSPC: no space left on device", "resource"), "gw": ("529 overloaded", "provider_pressure"),
                 "net": ("fetch failed: ECONNRESET", "transient")}
        self.stats([(route, int((now - i) * 1000), "error", text, None) for route, (text, _) in cases.items() for i in range(3)])
        for route, (_, kind) in cases.items():
            with self.subTest(route=route):
                got = pressure.gate("launch", route, now=now)
                self.assertTrue(got["gated"], got)
                self.assertEqual(got["evidence"]["route_signals"]["errors"]["by_class"], {kind: 3})
                self.assertIn(kind, got["reasons"][0])
        self.stats([("mixed", int((now - i) * 1000), "error", "400 bad argument", None) for i in range(5)] +
                   [("mixed", int((now - 10 - i) * 1000), "error", "529 overloaded", None) for i in range(2)])
        self.assertFalse(pressure.gate("launch", "mixed", now=now)["gated"])                            # 2 counted < 3: client rows add nothing
        self.stats([("vague", int((now - i) * 1000), "error", "boom", None) for i in range(5)])
        vague = pressure.gate("launch", "vague", now=now)
        self.assertFalse(vague["gated"])                                                                 # unclassified text is reported, not asserted as exhaustion
        self.assertEqual(vague["evidence"]["route_signals"]["errors"]["by_class"], {"unclassified": 5})

    def test_route_pressure_positive_controls_expiry_and_source_failure_survive(self):
        from conductor_orca import pressure
        now = time.time()
        self.stats([("devin", int((now - 30) * 1000), "error", '429 {"type":"error"} retry-after-ms=120000', None)])
        limited = pressure.gate("launch", "devin", now=now)
        self.assertTrue(limited["gated"] and "Retry-After" in limited["reasons"][0])
        self.assertGreater(limited["evidence"]["route_signals"]["retry_after_s"], 80)
        self.assertFalse(pressure.gate("launch", "devin", now=now + 200)["gated"])                      # expired
        open(os.environ["OMP_STATS_DB"], "w").write("garbage")                                          # source failure is named, never healthy
        broken = pressure.gate("launch", "devin", now=now)
        self.assertEqual((broken["gated"], broken["evidence"]["route_signals"]["stats"]["state"]), (False, "unreadable"))
        self.assertEqual(broken["evidence"]["route_signals"]["errors"]["state"], "unreadable")
        self.assertEqual(broken["evidence"]["route_signals"]["latency"]["state"], "unreadable")


if __name__ == "__main__":
    unittest.main()
