import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HOLD = "import sys,time; print('busy', flush=True); time.sleep(float(sys.argv[1]))"


def receipts(text):
    return [json.loads(line.split(" ", 1)[1]) for line in text.splitlines() if line.startswith("CONDUCTOR_HEAVY ")]


class HeavyTest(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        self.env = dict(os.environ, CONDUCTOR_ORCA_STATE_DIR=self.state)
        with open(os.path.join(self.state, "transition.json"), "w") as f:
            json.dump({"owner": "test", "unwrapped_heavy": "drained"}, f)
        self.holders = []

    def kill_group(self, h):
        os.killpg(h.pid, signal.SIGKILL)         # wrapper and its payload together: nothing is left holding the slot
        h.wait()

    def tearDown(self):
        for h in self.holders:
            if h.poll() is None:
                self.kill_group(h)
            else:
                try:
                    os.killpg(h.pid, signal.SIGKILL)
                except OSError:
                    pass
            h.wait()
            h.stdout.close()
            h.stderr.close()

    def heavy(self, *args, wait=None, owner="nick:item-1", task="task_1"):
        cmd = [os.path.join(ROOT, "bin", "preflight"), "heavy", "--owner", owner, "--task", task]
        if wait is not None:
            cmd += ["--wait", str(wait)]
        return cmd + ["--"] + list(args)

    def run_heavy(self, *args, **kw):
        return subprocess.run(self.heavy(*args, **kw), cwd=ROOT, capture_output=True, text=True, env=self.env)

    def hold(self, seconds=30, owner="holder"):
        h = subprocess.Popen(self.heavy(sys.executable, "-c", HOLD, str(seconds), owner=owner), cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env,
                             start_new_session=True)
        self.holders.append(h)
        self.assertEqual(h.stdout.readline().strip(), "busy")
        return h

    def test_third_heavy_job_is_denied_while_two_short_holders_run_and_names_them(self):
        self.hold(owner="nho:x")
        self.hold(owner="nick:y")
        third = self.run_heavy(sys.executable, "-c", "print('ran')")
        self.assertEqual(third.returncode, 75, third.stdout + third.stderr)
        self.assertNotIn("ran", third.stdout)
        verdict = receipts(third.stderr)[-1]
        self.assertEqual(verdict["verdict"], "at_heavy_capacity")
        self.assertEqual(sorted(h["owner"] for h in verdict["holders"]), ["nho:x", "nick:y"])
        status = json.loads(subprocess.run([os.path.join(ROOT, "bin", "preflight"), "heavy-status"], cwd=ROOT,
                                           capture_output=True, text=True, env=self.env).stdout)
        self.assertEqual(sorted(s["owner"] for s in status["slots"] if s["held"]), ["nho:x", "nick:y"])
        self.assertEqual({s["task"] for s in status["slots"] if s["held"]}, {"task_1"})

    def test_slot_returns_on_exit_failure_and_kill_and_third_runs_afterwards(self):
        first = self.hold(owner="a")
        self.hold(owner="b")
        self.kill_group(first)
        ok = self.run_heavy(sys.executable, "-c", "print('ran')")
        self.assertEqual((ok.returncode, ok.stdout.strip()), (0, "ran"), ok.stderr)
        failed = self.run_heavy(sys.executable, "-c", "raise SystemExit(7)")
        self.assertEqual(failed.returncode, 7)
        self.assertEqual(self.run_heavy("true").returncode, 0)

    def test_payload_exit_75_is_distinguishable_from_no_slot(self):
        got = self.run_heavy(sys.executable, "-c", "raise SystemExit(75)")
        self.assertEqual(got.returncode, 75)
        verdicts = [r["verdict"] for r in receipts(got.stderr)]
        self.assertEqual(verdicts, ["admitted", "payload_exit"])
        self.assertEqual(receipts(got.stderr)[-1]["exit"], 75)

    def test_tool_failure_is_not_a_payload_failure(self):
        got = self.run_heavy("/nonexistent/definitely-not-here")
        self.assertEqual(got.returncode, 127)
        self.assertEqual(receipts(got.stderr)[-1]["verdict"], "tool_error")

    def test_wait_is_finite_and_validated_and_queues_until_release(self):
        for bad in ("nan", "inf", "-1", "3601", "x"):
            with self.subTest(wait=bad):
                self.assertEqual(self.run_heavy("true", wait=bad).returncode, 2)
        a = self.hold(owner="a")
        self.hold(owner="b")
        started = time.time()
        waiter = subprocess.Popen(self.heavy(sys.executable, "-c", "print('ran')", wait=20), cwd=ROOT,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        time.sleep(0.6)
        self.assertIsNone(waiter.poll())
        self.kill_group(a)
        out, err = waiter.communicate(timeout=20)
        self.assertEqual((waiter.returncode, out.strip()), (0, "ran"), err)
        self.assertGreaterEqual(time.time() - started, 0.5)
        self.hold(owner="c")                                       # b and c hold both slots again
        timed = self.run_heavy("true", wait=0.4)
        self.assertEqual(timed.returncode, 75)

    def test_slot_count_and_namespace_are_not_caller_tunable(self):
        for extra in (["--max", "3"], ["--dir", self.state]):
            got = subprocess.run([os.path.join(ROOT, "bin", "preflight"), "heavy", "--owner", "o"] + extra + ["--", "true"],
                                 cwd=ROOT, capture_output=True, text=True, env=self.env)
            self.assertEqual(got.returncode, 2, extra)
        self.hold()
        self.hold()
        self.assertEqual(self.run_heavy("true", owner="x", wait=0).returncode, 75)

    def test_no_slot_is_granted_before_the_transition_is_acknowledged(self):
        os.remove(os.path.join(self.state, "transition.json"))
        got = self.run_heavy(sys.executable, "-c", "print('ran')")
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertEqual(receipts(got.stderr)[-1]["verdict"], "transition_unacknowledged")

    def test_owner_is_required_and_charset_limited(self):
        got = subprocess.run([os.path.join(ROOT, "bin", "preflight"), "heavy", "--", "true"], cwd=ROOT,
                             capture_output=True, text=True, env=self.env)
        self.assertEqual(got.returncode, 2)
        self.assertEqual(self.run_heavy("true", owner="bad owner;rm").returncode, 2)

    def test_signal_is_forwarded_and_slot_is_held_until_the_child_is_gone(self):
        child = self.hold(60, owner="sig")
        child.send_signal(signal.SIGTERM)
        child.wait(timeout=10)
        self.assertNotEqual(child.returncode, 0)
        self.assertEqual(receipts(child.stderr.read())[-1]["verdict"], "payload_exit")

    def test_killing_only_the_wrapper_keeps_the_slot_while_the_payload_lives(self):
        h = self.hold(owner="orphan")
        self.hold(owner="other")
        os.kill(h.pid, signal.SIGKILL)
        h.wait()
        got = self.run_heavy("true", wait=0)
        self.assertEqual(got.returncode, 75, got.stderr)         # the payload still holds the inherited descriptor
        self.assertFalse([x for x in receipts(got.stderr)[-1]["holders"] if x["owner"] == "orphan"][0]["wrapper_alive"])

    # --- nested foreground helpers that form their own session/group (the reviewed run_boxed shape)
    NESTED = ("import os, subprocess, sys, time\n"
              "mode = sys.argv[2]\n"
              "inner = subprocess.Popen([sys.executable, '-c', 'import time; print(1, flush=True); time.sleep(60)'], start_new_session=True,\n"
              "                         close_fds=True, stdout=subprocess.PIPE)\n"
              "inner.stdout.readline(); print('inner', inner.pid, flush=True)\n"
              "open(sys.argv[1], 'w').write(str(inner.pid))\n"
              "if mode == 'wait':\n    inner.wait()\n"
              "elif mode == 'error':\n    raise SystemExit(9)\n"
              "elif mode == 'ok':\n    pass\n")

    def nested(self, mode, extra=(), owner="nested"):
        marker = os.path.join(self.state, "inner-%s.pid" % mode)
        h = subprocess.Popen(self.heavy_cmd(list(extra), [sys.executable, "-c", self.NESTED, marker, mode], owner), cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env, start_new_session=True)
        self.holders.append(h)
        inner = int(h.stdout.readline().split()[1])
        return h, inner

    def heavy_cmd(self, flags, command, owner):
        return [os.path.join(ROOT, "bin", "preflight"), "heavy", "--owner", owner, "--task", "t"] + flags + ["--"] + command

    def gone(self, pid, within=15):
        end = time.time() + within
        while time.time() < end:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.1)
        return False

    def test_nested_helper_group_keeps_the_slot_and_cancel_terminates_it_before_release(self):
        h, inner = self.nested("wait")
        self.hold(owner="other")
        busy = self.run_heavy("true", wait=0)
        self.assertEqual(busy.returncode, 75, busy.stderr)                       # held by the wrapper while the inner group lives
        self.assertNotEqual(os.getpgid(inner), os.getpgid(h.pid))                # really a separate group/session
        h.send_signal(signal.SIGTERM)                                            # late cancellation of the foreground wrapper
        out, err = h.communicate(timeout=30)
        last = receipts(err)[-1]
        self.assertEqual(last["verdict"], "payload_exit", err)
        self.assertTrue(self.gone(inner, 1), "slot was released before the nested group was gone")
        self.assertEqual(self.run_heavy("true", wait=0).returncode, 0)           # only now is a slot free again

    def test_payload_error_and_normal_exit_still_stop_orphaned_nested_helpers_before_release(self):
        for mode, want in (("error", 9), ("ok", 0)):
            with self.subTest(mode=mode):
                h, inner = self.nested(mode, owner="n-" + mode)
                out, err = h.communicate(timeout=60)
                self.assertEqual(h.returncode, want, err)
                self.assertTrue(self.gone(inner, 1), "helper outlived the released slot (%s)" % mode)
                last = receipts(err)[-1]
                self.assertEqual((last["verdict"], last["exit"]), ("payload_exit", want))
                self.assertGreaterEqual(last["tree"]["leftover_stopped"], 1)

    def test_timeout_stops_the_whole_tree_and_reports_the_payload_status(self):
        h, inner = self.nested("wait", extra=["--max-run", "1"], owner="timeout")
        out, err = h.communicate(timeout=60)
        self.assertTrue(self.gone(inner, 1))
        self.assertEqual(receipts(err)[-1]["verdict"], "payload_exit")
        self.assertNotEqual(h.returncode, 0)

    def test_unverifiable_termination_keeps_the_slot_held_and_a_third_job_cannot_enter(self):
        from conductor_orca import heavy, proctree
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(lambda: (helper.kill(), helper.wait()))
        started = proctree.snapshot()[helper.pid][3]
        os.environ["CONDUCTOR_ORCA_STATE_DIR"] = self.state
        self.addCleanup(os.environ.pop, "CONDUCTOR_ORCA_STATE_DIR", None)
        os.makedirs(heavy.heavy_dir(), exist_ok=True)
        with open(heavy._hold_path(0), "w") as f:
            json.dump({"owner": "left", "task": "t", "identities": {str(helper.pid): started}}, f)
        self.hold(owner="b")
        got = self.run_heavy("true", wait=0)
        self.assertEqual(got.returncode, 75, got.stderr)                          # slot 0 is held by the recorded identity, not free
        self.assertIn("unverified_termination", json.dumps(receipts(got.stderr)[-1]))
        helper.kill()
        helper.wait()
        self.assertEqual(self.run_heavy("true", wait=0).returncode, 0)            # verified gone: the slot is free

    def test_recycled_pid_is_not_mistaken_for_the_owned_process(self):
        from conductor_orca import proctree
        me = proctree.snapshot()
        pid = os.getpid()
        self.assertEqual(proctree.alive({pid: me[pid][3]}, me), {pid: me[pid][3]})
        self.assertEqual(proctree.alive({pid: "Mon Jan  1 00:00:00 1990"}, me), {})

    def test_status_reports_free_slots_without_holding_them(self):
        out = json.loads(subprocess.run([os.path.join(ROOT, "bin", "preflight"), "heavy-status"], cwd=ROOT,
                                        capture_output=True, text=True, env=self.env).stdout)
        self.assertEqual([s["held"] for s in out["slots"]], [False, False])
        self.assertEqual(out["slots_total"], 2)
        self.assertEqual(self.run_heavy("true").returncode, 0)


if __name__ == "__main__":
    unittest.main()
