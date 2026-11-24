"""Item 24 fourth fix round (e395): F2 writer lifetime, F3 positive terminal evidence, F4 charge versus actual.

Offline only: isolated SQLite stores (a second independent connection or CLI process plays the foreign claimant), benign
disposable processes owned by the test (they block on a pipe and are closed in cleanup), synthetic evidence and, for the
native cases, real omp 19.1.0 against a loopback mock provider. No signal is sent to any process the test did not start; no
paid provider, live Orca session, config or policy is touched.
"""
import copy
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from conductor_orca import omp_pilot as P
from conductor_orca import omp_slots as S
from tests import test_omp_slots as T
from tests import test_omp_item24_followup as F
from tests.test_omp_item24_third import PhaseFixture
from tests.test_omp_pilot import load_exercise, real_omp_19_1

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
CLI = os.path.join(ROOT, "bin", "omp-pilot")


def cli(db, *args):
    run = subprocess.run([sys.executable, "-I", "-B", CLI, "--db", db] + list(args), capture_output=True, text=True, timeout=60)
    text = run.stdout.strip() or run.stderr.strip()
    return run.returncode, json.loads(text) if text.startswith(("{", "[")) else text


def benign_helper(case, **kw):
    """A process that does nothing but wait on a pipe; the test closes the pipe in cleanup."""
    proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, **kw)
    case.addCleanup(finish_helper, proc)
    return proc


def advance(index, report):
    """The parent hook of a passing phase: approve it and let the fake producer run the next phase's child."""
    os.environ["FAKE_OMP_CHILDREN"] = "C1"
    return True


def finish_helper(proc):
    try:
        proc.stdin.close()
    except (OSError, ValueError):
        pass
    proc.wait(timeout=20)


dead_runner = T.dead_runner


# ------------------------------------------------------------------------------------------------ F2

class HookLifetimeTest(PhaseFixture, unittest.TestCase):
    """The parent hook is where the parent itself writes. Returning, raising or being interrupted proves nothing about the
    helpers it started: the lease stays held while any is observed alive or the observation is uncertain."""

    def hook_with_helper(self, ending, tracked=False):
        state = {}

        def hook(index, report):
            if tracked:
                state["proc"] = P.spawn_helper([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
                self.addCleanup(finish_helper, state["proc"])
            else:
                state["proc"] = benign_helper(self)
            self.assertIsNone(state["proc"].poll())
            if ending == "raise":
                raise RuntimeError("integration blew up")
            if ending == "interrupt":
                raise KeyboardInterrupt()
            return ending == "true"
        return hook, state

    def run_ending(self, ending, tracked=False):
        hook, state = self.hook_with_helper(ending, tracked)
        out = None
        try:
            out = self.run_it(hook, helper_grace_s=0.1)
        except KeyboardInterrupt:
            self.assertEqual(ending, "interrupt")
        return out, state["proc"]

    def test_a_surviving_helper_keeps_the_lease_whatever_the_callback_did(self):
        for tracked in (False, True):
            for ending in ("true", "false", "raise", "interrupt"):
                with self.subTest(ending=ending, tracked=tracked):
                    self.setUp()
                    out, helper = self.run_ending(ending, tracked)
                    self.assertIsNone(helper.poll(), "the helper is still running")
                    self.assertEqual(self.lease_tasks(), [("t1", "task")])
                    self.assertEqual(self.foreign_attempts(), (True, True))
                    if out is not None:
                        self.assertFalse(out["writer_lease"]["released"], out["writer_lease"])
                        self.assertIn("helper", out["writer_lease"]["reason"])
                        self.assertFalse(out["completed"])
                    lease = S.writer_leases(self.conn)[0]
                    self.assertEqual([h["pid"] for h in lease["helpers"]], [helper.pid])     # survivors are recorded for recovery

    def test_a_surviving_helper_stops_the_next_phase_even_when_the_hook_approves(self):
        out, helper = self.run_ending("true")
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "not_run"])
        self.assertIn("helper", out["phases"][1]["reason"])
        self.assertEqual(self.reservations(), 1)

    def test_a_helper_that_finished_inside_the_hook_does_not_block_release(self):
        def hook(index, report):
            subprocess.run([sys.executable, "-c", "pass"], check=True)
            return advance(index, report)
        out = self.run_it(hook)
        self.assertTrue(out["writer_lease"]["released"], out["writer_lease"])
        self.assertEqual(self.lease_tasks(), [])

    def test_a_tracked_helper_that_finished_releases_and_leaves_no_survivor(self):
        def hook(index, report):
            proc = P.spawn_helper([sys.executable, "-c", "pass"])
            proc.wait(timeout=20)
            return advance(index, report)
        out = self.run_it(hook)
        self.assertTrue(out["completed"], out)
        self.assertEqual(self.lease_tasks(), [])

    def test_a_helper_thread_still_running_keeps_the_lease(self):
        stop = threading.Event()
        self.addCleanup(stop.set)

        def hook(index, report):
            thread = threading.Thread(target=stop.wait)
            thread.start()
            self.addCleanup(thread.join, 20)
            return advance(index, report)
        out = self.run_it(hook, helper_grace_s=0.1)
        self.assertFalse(out["writer_lease"]["released"], out["writer_lease"])
        self.assertIn("thread", out["writer_lease"]["reason"])
        self.assertEqual(self.foreign_attempts(), (True, True))

    def test_an_unobservable_process_table_keeps_the_lease(self):
        with mock.patch.object(S, "process_table", return_value=None):
            out = self.run_it(lambda i, r: True, helper_grace_s=0.1)
        self.assertFalse(out["writer_lease"]["released"], out["writer_lease"])
        self.assertIn("observ", out["writer_lease"]["reason"])
        self.assertEqual(self.foreign_attempts(), (True, True))

    def test_spawn_helper_outside_a_hook_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "inside a parent hook"):
            P.spawn_helper([sys.executable, "-c", "pass"])

    def test_the_operator_command_refuses_to_release_while_the_hook_runs_from_a_separate_connection(self):
        seen = {}

        def hook(index, report):
            lease = S.writer_leases(self.other())[0]
            seen["cli"] = cli(self.db, "release-writer", lease["id"])
            seen["foreign"] = self.foreign_attempts()
            seen["leases"] = self.lease_tasks()
            return False
        out = self.run_it(hook)
        self.assertEqual(seen["cli"][0], 3, seen)
        self.assertFalse(seen["cli"][1]["released"])
        self.assertIn("runner", seen["cli"][1]["reason"])
        self.assertEqual(seen["foreign"], (True, True))
        self.assertEqual(seen["leases"], [("t1", "task")])
        self.assertTrue(out["writer_lease"]["released"], "the runner's own ordinary release still works")

    def test_a_dead_runner_with_a_live_recorded_helper_is_not_recoverable_until_the_helper_is_gone(self):
        helper = benign_helper(self, start_new_session=True)
        claim = S.claim_writer(self.conn, "t1", self.worktree, "d-parent", runner=dead_runner())
        S.record_helper(self.conn, claim["lease_id"], claim["token"],
                        {"pid": helper.pid, "start": S.process_start(helper.pid), "group": True})
        refused = S.release_writer(self.conn, claim["lease_id"])
        self.assertFalse(refused["released"])
        self.assertIn("helper", refused["reason"])
        self.assertEqual(self.foreign_attempts(), (True, True))
        finish_helper(helper)
        self.assertEqual(S.release_writer(self.conn, claim["lease_id"]), {"released": True, "reason": None})
        self.assertTrue(S.claim_writer(self.other(), "foreign-task", self.worktree, "foreign")["lease_id"])


class RecoveryProofTest(PhaseFixture, unittest.TestCase):
    """Recovery releases only when the specific runner and everything it is known to have started are provably gone."""

    def claim(self, **kw):
        return S.claim_writer(self.conn, "t1", self.worktree, "d-parent", **kw)

    def test_a_live_runner_is_never_recoverable_by_the_operator_path(self):
        claim = self.claim()                                              # the runner is this very process
        for label, call in (("api", lambda: S.release_writer(self.conn, claim["lease_id"])),
                            ("cli", lambda: cli(self.db, "release-writer", claim["lease_id"])[1])):
            with self.subTest(label):
                out = call()
                self.assertFalse(out["released"], out)
                self.assertIn("runner", out["reason"])
        self.assertEqual(self.foreign_attempts(), (True, True))

    def test_a_crashed_runner_is_recovered_by_the_cli_with_proof_and_a_foreign_claim_then_succeeds(self):
        script = ("import os,sys; sys.path.insert(0, sys.argv[1])\n"
                  "from conductor_orca import omp_slots as S\n"
                  "c=S.connect(sys.argv[2]); out=S.claim_writer(c, 't1', sys.argv[3], 'd-parent'); print(out['lease_id'], flush=True)\n"
                  "os._exit(0)")                                          # a runner that dies holding the lease
        lease_id = subprocess.run([sys.executable, "-B", "-c", script, ROOT, self.db, self.worktree], capture_output=True,
                                  text=True, check=True, timeout=60).stdout.strip()
        self.assertEqual(self.foreign_attempts(), (True, True))           # still owned after the crash
        code, body = cli(self.db, "release-writer", lease_id)
        self.assertEqual((code, body), (0, {"released": True, "reason": None}))
        self.assertTrue(S.claim_writer(self.other(), "foreign-task", self.worktree, "foreign")["lease_id"])

    def test_uncertain_observations_keep_the_lease(self):
        claim = self.claim(runner=dead_runner())
        failing = mock.Mock(side_effect=S.SlotError("ps failed"))
        for label, kw in (("process inspection failed", {"probe": failing}), ("process table unobservable", {"table": lambda: None})):
            with self.subTest(label):
                refused = S.release_writer(self.conn, claim["lease_id"], **kw)
                self.assertFalse(refused["released"], refused)
        helper = benign_helper(self, start_new_session=True)
        S.record_helper(self.conn, claim["lease_id"], claim["token"], {"pid": helper.pid, "start": S.process_start(helper.pid), "group": True})
        self.assertFalse(S.release_writer(self.conn, claim["lease_id"], group_probe=lambda pgid: None)["released"])
        self.assertFalse(S.release_writer(self.conn, claim["lease_id"], probe=failing)["released"])
        self.assertEqual(len(S.writer_leases(self.conn)), 1)
        finish_helper(helper)
        self.assertTrue(S.release_writer(self.conn, claim["lease_id"])["released"])

    def test_a_process_started_after_the_claim_in_the_dead_runners_group_blocks_recovery(self):
        runner = dead_runner()
        sibling = benign_helper(self, preexec_fn=lambda: os.setpgid(0, 0))        # its own group: not a member of the runner's
        claim = self.claim(runner=dict(runner, pgid=os.getpgrp()))
        # members of the (shared) runner group that existed before the claim do not count; a new one does
        newcomer = benign_helper(self)
        refused = S.release_writer(self.conn, claim["lease_id"])
        self.assertFalse(refused["released"], refused)
        self.assertIn("process group", refused["reason"])
        finish_helper(newcomer)
        finish_helper(sibling)

    def test_a_token_release_must_also_find_every_recorded_helper_gone(self):
        claim = self.claim()
        helper = benign_helper(self, start_new_session=True)
        S.record_helper(self.conn, claim["lease_id"], claim["token"], {"pid": helper.pid, "start": S.process_start(helper.pid), "group": True})
        out = S.release_writer(self.conn, claim["lease_id"], claim["token"])
        self.assertFalse(out["released"], out)
        finish_helper(helper)
        self.assertTrue(S.release_writer(self.conn, claim["lease_id"], claim["token"])["released"])

    def test_a_wrong_token_or_a_helper_record_without_the_token_is_refused(self):
        claim = self.claim()
        with self.assertRaises(S.ReservationConflict):
            S.release_writer(self.conn, claim["lease_id"], "0" * 32)
        with self.assertRaises(S.ReservationConflict):
            S.record_helper(self.conn, claim["lease_id"], "0" * 32, {"pid": 1, "start": "x", "group": False})
        self.assertEqual(len(S.writer_leases(self.conn)), 1)


class LeaseIdentityIntegrityTest(T.StoreCase):
    """Reservation and lease must agree on task, dispatch, token and runner identity on every mutation and recovery path."""

    TAMPER = {
        "dispatch disagrees": "UPDATE writer_leases SET parent_dispatch='different-dispatch'",
        "token digest disagrees": "UPDATE writer_leases SET token_hash='%s'" % ("a" * 64),
        "runner is not JSON": "UPDATE writer_leases SET runner_json='nope' WHERE owner='task'",
        "helpers is not a list": "UPDATE writer_leases SET helpers_json='{}'",
    }

    def operations(self):
        plan = T.check(T.make_plan(1))
        res = self.reserve(plan)
        rid = res["reservation_id"]
        return {
            "record_producer": lambda: S.record_producer(self.conn, rid, 4242, "START"),
            "settle": lambda: S.settle(self.conn, rid, T.evidence(plan), probe=T.exited),
            "mark_unsettled": lambda: S.mark_unsettled(self.conn, rid, "timeout"),
            "release_unstarted": lambda: S.release_unstarted(self.conn, rid, res["token"]),
            "status": lambda: S.writer_leases(self.conn)}, rid

    def test_every_mutation_and_the_status_read_refuse_an_inconsistent_lease_and_change_nothing(self):
        for label, sql in self.TAMPER.items():
            if "runner" in label or "helpers" in label:
                continue                                                         # reservation-owned leases carry neither
            for op in ("record_producer", "settle", "mark_unsettled", "release_unstarted", "status"):
                with self.subTest(label=label, op=op):
                    self.setUp()
                    ops, rid = self.operations()
                    self.conn.execute(sql)
                    before = [tuple(r) for r in self.conn.execute("SELECT id, state, producer_json FROM reservations")]
                    with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                        ops[op]()
                    self.assertEqual([tuple(r) for r in self.conn.execute("SELECT id, state, producer_json FROM reservations")], before)
                    self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM writer_leases").fetchone()[0], 1)

    def test_a_task_lease_with_a_malformed_runner_or_helper_record_blocks_recovery_and_status(self):
        for label, sql in self.TAMPER.items():
            if "runner" not in label and "helpers" not in label:
                continue
            with self.subTest(label):
                self.setUp()
                claim = S.claim_writer(self.conn, "t1", "/wt/a", "d-parent", runner=dead_runner())
                self.conn.execute(sql)
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                    S.release_writer(self.conn, claim["lease_id"])
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                    S.writer_leases(self.conn)
                self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM writer_leases").fetchone()[0], 1)

    def test_status_cli_reports_an_inconsistent_lease_instead_of_a_clean_empty_list(self):
        self.operations()
        self.conn.execute("UPDATE writer_leases SET parent_dispatch='different-dispatch'")
        code, body = cli(self.path, "status", "--json")
        self.assertEqual(code, 3)
        self.assertIn("persistence_error", body)

    def test_a_task_lease_whose_open_reservation_names_another_dispatch_is_inconsistent(self):
        plan = T.check(T.make_plan(1))
        claim = S.claim_writer(self.conn, plan["task_id"], plan["worktree"], plan["parent_dispatch"])
        S.reserve(self.conn, plan, limits=T.LIMITS, observe=T.observer(), pool_usd=100, writer_token=claim["token"])
        S.writer_leases(self.conn)
        self.conn.execute("UPDATE writer_leases SET parent_dispatch='different-dispatch'")
        with self.assertRaisesRegex(S.OccupancyUnknown, "no writer lease"):
            S.writer_leases(self.conn)

    def test_valid_leases_pass_every_path(self):
        ops, rid = self.operations()
        self.assertEqual(len(ops["status"]()), 1)
        self.assertTrue(ops["release_unstarted"]())


class LegacyLeaseStoreTest(unittest.TestCase):
    """A version 2 store (task leases without runner identity) and a version 1 store migrate without inventing proof."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "slots.sqlite")

    def downgrade_to_v2(self):
        raw = sqlite3.connect(self.path, isolation_level=None)
        for column in ("runner_json", "helpers_json"):
            raw.execute("ALTER TABLE writer_leases DROP COLUMN %s" % column)
        raw.execute("ALTER TABLE reservations DROP COLUMN charged_usd")
        raw.execute("PRAGMA user_version=2")
        raw.close()

    def test_a_version_2_task_lease_has_no_runner_identity_and_is_never_recovered_on_a_guess(self):
        conn = S.connect(self.path)
        claim = S.claim_writer(conn, "t1", os.path.realpath(self.dir), "d1")
        conn.close()
        self.downgrade_to_v2()
        migrated = S.connect(self.path)
        self.assertEqual(migrated.execute("PRAGMA user_version").fetchone()[0], S.STORE_VERSION)
        lease = S.writer_leases(migrated)[0]
        self.assertEqual((lease["id"], lease["runner"], lease["helpers"]), (claim["lease_id"], None, []))
        refused = S.release_writer(migrated, claim["lease_id"])
        self.assertFalse(refused["released"])
        self.assertIn("runner identity", refused["reason"])
        with self.assertRaises(S.ReservationConflict):
            S.claim_writer(migrated, "foreign-task", os.path.realpath(self.dir), "foreign")
        self.assertTrue(S.release_writer(migrated, claim["lease_id"], claim["token"])["released"])    # the holder still can
        migrated.close()


# ------------------------------------------------------------------------------------------------ F3

class TerminalEvidenceTest(PhaseFixture, unittest.TestCase):
    """A settled phase is a success only with positive final evidence: a parent whose final turn stopped, and children that
    positively completed."""

    def assert_skipped(self, out, needle, calls):
        self.assertFalse(out["completed"], out)
        self.assertEqual([p["status"] for p in out["phases"]], ["failed", "not_run"])
        self.assertTrue(out["phases"][0]["report"]["settlement"]["settled"])
        self.assertIn(needle, " ".join(out["phases"][0]["report"]["execution"]["problems"]))
        self.assertEqual((calls, self.reservations()), ([], 1))

    def test_a_non_stop_final_parent_turn_with_exit_zero_and_agent_end_is_not_a_success(self):
        for stop, needle in (("length", "'length'"), ("error", "'error'"), ("aborted", "'aborted'"),
                             ("toolUse", "'toolUse'"), ("none", "None"), ("surprise", "'surprise'")):
            for children in ("C0", ""):
                with self.subTest(stop=stop, children=children):
                    self.setUp()
                    if not children:
                        self.use_plans(F.phase_plan([], worktree=self.worktree), F.phase_plan([], worktree=self.worktree))
                    calls = []
                    with mock.patch.dict(os.environ, {"FAKE_OMP_STOP": stop, "FAKE_OMP_CHILDREN": children}):
                        out = self.run_it(lambda i, r: calls.append(i) or True)
                    self.assertEqual(out["phases"][0]["report"]["evidence"]["producer_exit"]["code"], 0)
                    self.assertTrue(out["phases"][0]["report"]["evidence"]["execution"]["parent_stream_ended"])
                    self.assert_skipped(out, "final turn", calls)

    def test_an_intermediate_tool_use_turn_followed_by_stop_is_a_success_but_one_that_ended_the_stream_is_not(self):
        with mock.patch.dict(os.environ, {"FAKE_OMP_TOOLUSE_FIRST": "1"}):
            out = self.run_it(advance)
        self.assertTrue(out["completed"], out)
        self.assertEqual(out["phases"][0]["report"]["evidence"]["execution"]["parent_stop_reasons"], ["toolUse", "stop"])

    def test_an_earlier_length_or_error_turn_is_not_hidden_by_a_later_stop(self):
        for stop in ("length", "error"):
            with self.subTest(stop):
                self.setUp()
                calls = []
                with mock.patch.dict(os.environ, {"FAKE_OMP_FIRST_STOP": stop}):
                    out = self.run_it(lambda i, r: calls.append(i) or True)
                self.assert_skipped(out, "intermediate", calls)

    def test_an_agent_end_that_is_not_terminal_is_not_a_success(self):
        calls = []
        with mock.patch.dict(os.environ, {"FAKE_OMP_TERMINAL": "false"}):
            out = self.run_it(lambda i, r: calls.append(i) or True)
        self.assert_skipped(out, "terminal", calls)

    def test_positive_fake_paths_with_zero_and_with_children_still_complete(self):
        self.assertTrue(self.run_it(advance)["completed"])
        self.setUp()
        self.use_plans(F.phase_plan([], worktree=self.worktree), F.phase_plan([], worktree=self.worktree))
        with mock.patch.dict(os.environ, {"FAKE_OMP_CHILDREN": ""}):
            out = self.run_it()
        self.assertTrue(out["completed"], out)

    def test_a_child_row_without_explicit_success_evidence_is_not_a_success(self):
        plan = T.check(T.make_plan(1, children=[T.child(0)]))
        base = {"producer_exit": {"pid": 1, "code": 0}, "spawned": ["C0"],
                "execution": {"parent_messages": 1, "parent_stream_ended": True, "parent_stop_reasons": ["stop"],
                              "parent_final_stop_reason": "stop", "parent_agent_terminal": True},
                "children": {"C0": {"exit_code": 0, "aborted": False, "fallback": False, "error": None}}}
        self.assertEqual(P.execution_outcome(plan, base), {"succeeded": True, "problems": []})
        for label, row, needle in (("aborted unknown", {"exit_code": 0, "aborted": None, "fallback": False, "error": None}, "aborted"),
                                   ("error text", {"exit_code": 0, "aborted": False, "fallback": False, "error": "boom"}, "error"),
                                   ("no row", None, "no result")):
            with self.subTest(label):
                evidence = copy.deepcopy(base)
                evidence["children"] = {} if row is None else {"C0": row}
                outcome = P.execution_outcome(plan, evidence)
                self.assertFalse(outcome["succeeded"])
                self.assertIn(needle, " ".join(outcome["problems"]))


class NativeTerminalEvidenceTest(unittest.TestCase):
    """Real omp 19.1.0 against a loopback provider: stop is the one positive terminal; length and an HTTP error are not."""

    @classmethod
    def setUpClass(cls):
        if not real_omp_19_1():
            raise unittest.SkipTest("needs the installed omp 19.1.0 (offline mock provider only)")
        cls.ex = load_exercise()

    def run_native(self, parent):
        """One zero-child producer run whose parent's own final request is scripted by `parent`."""
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        plan = self.ex.make_plan(os.path.join(work, "repo"), children=[])
        report, _, conn, _, _, _ = self.ex.run_scenario("ok", work, plan=plan, script_override={"parent": dict(parent, task={})})
        return report

    def run_phases_native(self, parent):
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        calls = []
        out = self.ex.run_phased_scenario(work, [[], []], {}, parent=parent, after_phase=lambda i, r, root: calls.append(i) or True)
        return out["result"], calls

    def test_stop_succeeds_length_and_http_error_do_not_even_with_exit_zero(self):
        ok = self.run_native({})
        self.assertEqual(ok["execution"], {"succeeded": True, "problems": []}, ok["execution"])
        self.assertEqual(ok["evidence"]["execution"]["parent_final_stop_reason"], "stop")
        cut = self.run_native({"final_finish": "length"})
        self.assertEqual(cut["evidence"]["producer_exit"]["code"], 0)
        self.assertEqual(cut["evidence"]["execution"]["parent_final_stop_reason"], "length")
        self.assertTrue(cut["evidence"]["execution"]["parent_stream_ended"])
        self.assertFalse(cut["execution"]["succeeded"], cut["execution"])
        self.assertTrue(cut["settlement"]["settled"])
        failed = self.run_native({"http_error": 400})
        self.assertFalse(failed["execution"]["succeeded"], failed["execution"])
        self.assertEqual(failed["evidence"]["execution"]["parent_final_stop_reason"], "error")

    def test_a_native_length_or_error_phase_never_runs_the_hook_or_phase_two_and_stop_completes(self):
        for label, parent, expected in (("length", {"final_finish": "length"}, (["failed", "not_run"], [], False)),
                                        ("error", {"http_error": 400}, (["failed", "not_run"], [], False)),
                                        ("stop", {}, (["settled", "settled"], [0, 1], True))):
            with self.subTest(label):
                result, calls = self.run_phases_native(parent)
                self.assertEqual(([p["status"] for p in result["phases"]], calls, result["completed"]), expected)


# ------------------------------------------------------------------------------------------------ F4

def billed(usd, source="provider invoice fixture"):
    return {"actual_usd": usd, "billing": {"status": "verified", "source": source, "actual_usd": usd}}


class ChargeVersusActualTest(T.StoreCase):
    def row(self):
        return dict(self.conn.execute("SELECT actual_usd, charged_usd, worst_case_usd, state FROM reservations").fetchone())

    def settle_with(self, extra=None, plan=None):
        plan = plan or T.check(T.make_plan(1))
        res = self.bound(plan)
        return self.settle(res["reservation_id"], T.evidence(plan, **(extra or {}))), res

    def test_without_billing_evidence_actual_stays_null_and_the_worst_case_is_charged(self):
        out, res = self.settle_with()
        self.assertTrue(out["settled"], out)
        self.assertEqual(self.row(), {"actual_usd": None, "charged_usd": 1.5, "worst_case_usd": 1.5, "state": "settled"})
        event = json.loads([e for e in S.events(self.conn, res["reservation_id"]) if e["kind"] == "settled"][0]["detail_json"])
        self.assertEqual((event["actual_usd"], event["charged_usd"]), (None, 1.5))
        self.assertEqual((out["charged_usd"], out["actual_usd"]), (1.5, None))

    def test_a_bare_actual_claim_is_not_an_actual_and_cannot_lower_the_charge(self):
        out, res = self.settle_with({"actual_usd": 0.2})
        self.assertTrue(out["settled"], out)
        self.assertEqual(self.row()["actual_usd"], None)
        self.assertEqual(self.row()["charged_usd"], 1.5)
        event = json.loads([e for e in S.events(self.conn, res["reservation_id"]) if e["kind"] == "settled"][0]["detail_json"])
        self.assertEqual(event["unverified_actual_claim"], 0.2)

    def test_a_verified_positive_actual_is_recorded_separately_and_charged(self):
        out, _ = self.settle_with(billed(0.4))
        self.assertTrue(out["settled"], out)
        self.assertEqual((self.row()["actual_usd"], self.row()["charged_usd"]), (0.4, 0.4))

    def test_a_verified_overshoot_is_charged_above_the_worst_case(self):
        out, _ = self.settle_with(billed(1.7))
        self.assertEqual((self.row()["actual_usd"], self.row()["charged_usd"]), (1.7, 1.7))

    def test_a_verified_explicit_zero_is_an_actual_not_a_missing_one(self):
        out, _ = self.settle_with(billed(0.0))
        self.assertTrue(out["settled"], out)
        self.assertEqual((self.row()["actual_usd"], self.row()["charged_usd"]), (0.0, 0.0))

    def test_inconsistent_or_malformed_billing_evidence_keeps_the_reservation_for_reconciliation(self):
        plan = T.check(T.make_plan(1))
        res = self.bound(plan)
        cases = {"billing amount differs": {"actual_usd": 0.4, "billing": {"status": "verified", "source": "x", "actual_usd": 0.5}},
                 "no source": {"actual_usd": 0.4, "billing": {"status": "verified", "source": "", "actual_usd": 0.4}},
                 "unknown status": {"actual_usd": 0.4, "billing": {"status": "maybe", "source": "x", "actual_usd": 0.4}},
                 "billing without an actual": {"billing": {"status": "verified", "source": "x", "actual_usd": None}},
                 "billing not an object": {"actual_usd": 0.4, "billing": "verified"},
                 "negative": billed(-1.0), "non-finite": billed(float("inf")), "boolean": billed(True)}
        for label, extra in cases.items():
            with self.subTest(label):
                out = self.settle(res["reservation_id"], T.evidence(plan, **extra))
                self.assertFalse(out["settled"], out)
                self.assertTrue(any("billing" in p or "actual_usd" in p for p in out["problems"]), out)
        self.assertEqual(self.row()["actual_usd"], None)

    def test_an_unstarted_release_charges_zero_but_reports_no_actual(self):
        res = self.reserve(T.make_plan(1))
        self.assertTrue(S.release_unstarted(self.conn, res["reservation_id"], res["token"]))
        self.assertEqual((self.row()["actual_usd"], self.row()["charged_usd"]), (None, 0.0))

    def test_status_reports_the_two_numbers_separately_including_the_cli(self):
        plan = T.check(T.make_plan(1))
        res = self.bound(plan)
        self.settle(res["reservation_id"], T.evidence(plan))
        code, body = cli(self.path, "status", "--json")
        row = body["reservations"][0]
        self.assertEqual((code, row["actual_usd"], row["charged_usd"]), (0, None, 1.5))

    def test_an_open_reservation_with_a_recorded_charge_or_actual_is_malformed(self):
        self.reserve(T.make_plan(1))
        for column in ("charged_usd", "actual_usd"):
            with self.subTest(column):
                self.conn.execute("UPDATE reservations SET %s=0.5" % column)
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                    S.open_members(self.conn)
                self.conn.execute("UPDATE reservations SET %s=NULL" % column)
                S.open_members(self.conn)

    def test_status_flags_a_settled_row_with_an_invalid_charge(self):
        plan = T.check(T.make_plan(1))
        res = self.bound(plan)
        self.settle(res["reservation_id"], T.evidence(plan))
        for sql in ("UPDATE reservations SET charged_usd=NULL", "UPDATE reservations SET charged_usd=-1",
                    "UPDATE reservations SET actual_usd=-1"):
            with self.subTest(sql):
                self.conn.execute(sql)
                code, body = cli(self.path, "status", "--json")
                self.assertEqual(code, 3)
                self.assertIn("persistence_error", body)
                self.conn.execute("UPDATE reservations SET charged_usd=1.5, actual_usd=NULL")


class ChargeMigrationTest(unittest.TestCase):
    """Old stores kept the conservative charge in `actual_usd`. Migration moves it to `charged_usd` (the debit is preserved)
    and leaves `actual_usd` null: no billing evidence was ever recorded for those rows."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "slots.sqlite")

    def build_legacy(self, version):
        conn = S.connect(self.path)
        done = T.check(T.make_plan(1, worktree="/wt/done", dispatch="d-done", task="t-done"))
        res = S.reserve(conn, done, limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        S.record_producer(conn, res["reservation_id"], 4242, "START")
        S.settle(conn, res["reservation_id"], T.evidence(done), probe=T.exited)
        unstarted = S.reserve(conn, T.check(T.make_plan(0, worktree="/wt/un", dispatch="d-un", task="t-un")), limits=T.LIMITS,
                              observe=T.observer(), pool_usd=100)
        S.release_unstarted(conn, unstarted["token"] and unstarted["reservation_id"], unstarted["token"])
        conn.close()
        raw = sqlite3.connect(self.path, isolation_level=None)
        raw.execute("UPDATE reservations SET actual_usd=charged_usd")                      # what the old code stored
        raw.execute("ALTER TABLE reservations DROP COLUMN charged_usd")
        for column in ("runner_json", "helpers_json"):
            raw.execute("ALTER TABLE writer_leases DROP COLUMN %s" % column)
        if version == 1:
            raw.execute("DROP TABLE writer_leases")
        raw.execute("PRAGMA user_version=%d" % version)
        raw.close()

    def rows(self, conn):
        return {r["task_id"]: (r["actual_usd"], r["charged_usd"]) for r in conn.execute("SELECT * FROM reservations")}

    def test_a_legacy_store_keeps_its_debit_and_reports_no_actual_and_a_second_pass_changes_nothing(self):
        for version in (1, 2):
            with self.subTest(version=version):
                self.setUp()
                self.build_legacy(version)
                conn = S.connect(self.path)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], S.STORE_VERSION)
                first = self.rows(conn)
                self.assertEqual(first, {"t-done": (None, 1.5), "t-un": (None, 0.0)})
                conn.close()
                again = S.connect(self.path)
                self.assertEqual(self.rows(again), first)
                again.close()
                code, body = cli(self.path, "status", "--json")
                self.assertEqual(code, 0)
                self.assertEqual({r["task_id"]: (r["actual_usd"], r["charged_usd"]) for r in body["reservations"]}, first)

    def test_a_legacy_settled_row_without_a_recorded_charge_is_charged_at_its_worst_case_not_zero(self):
        self.build_legacy(2)
        raw = sqlite3.connect(self.path, isolation_level=None)
        raw.execute("UPDATE reservations SET actual_usd=NULL WHERE task_id='t-done'")
        raw.close()
        conn = S.connect(self.path)
        self.assertEqual(self.rows(conn)["t-done"], (None, 1.5))

    def test_a_legacy_row_with_an_invalid_amount_refuses_the_migration_and_changes_nothing(self):
        for bad in ("-1", "'x'"):
            with self.subTest(bad=bad):
                self.setUp()
                self.build_legacy(2)
                raw = sqlite3.connect(self.path, isolation_level=None)
                raw.execute("UPDATE reservations SET actual_usd=%s WHERE task_id='t-done'" % bad)
                raw.close()
                with self.assertRaisesRegex(S.SlotError, "legacy"):
                    S.connect(self.path)
                raw = sqlite3.connect(self.path)
                self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 2)
                self.assertNotIn("charged_usd", [r[1] for r in raw.execute("PRAGMA table_info(reservations)")])
                raw.close()

    def test_unsupported_versions_are_still_refused(self):
        S.connect(self.path).close()
        raw = sqlite3.connect(self.path, isolation_level=None)
        raw.execute("PRAGMA user_version=%d" % (S.STORE_VERSION + 1))
        raw.close()
        with self.assertRaisesRegex(S.SlotError, "unsupported user_version"):
            S.connect(self.path)


class MissingTokenEvidenceTest(unittest.TestCase):
    """Missing, null or malformed usage is never a numeric zero; an explicit valid zero is a real, different value."""
    setUp = F.UsageAccountingTest.setUp
    endpoint = F.UsageAccountingTest.endpoint
    build = F.UsageAccountingTest.build

    def explicit(self, parsed, **zero):
        """Give every stream usage block explicit (valid) cache fields so only the field under test is varied."""
        parsed = copy.deepcopy(parsed)
        blocks = [m["usage"] for m in parsed["parent"]] + [r["usage"] for r in parsed["results"].values()]
        for usage in blocks:
            usage.update(cacheRead=0, cacheWrite=0)
        return parsed

    def reconcile(self, parsed=None, **endpoint):
        parsed = self.explicit(parsed or self.parsed)
        ev = self.build(endpoint=self.endpoint(**dict({"input_tokens": 300, "output_tokens": 30}, **endpoint)), parsed=parsed)
        return ev, ev["accounting"]["token_reconciliation"]

    def test_the_positive_counted_case_matches_with_explicit_cache_fields(self):
        ev, rec = self.reconcile()
        self.assertEqual(rec["status"], "matched")
        self.assertTrue(ev["accounting"]["complete"], ev["accounting"]["partial_reasons"])

    def test_missing_stream_input_or_output_is_not_zero_and_never_reconciles_even_against_an_explicit_zero(self):
        for field in ("input", "output"):
            for message_level in ("parent", "child"):
                for other in ({"input_tokens": 0, "output_tokens": 0}, {}):
                    with self.subTest(field=field, where=message_level, endpoint=other):
                        self.setUp()
                        parsed = self.explicit(self.parsed)
                        if message_level == "parent":
                            del parsed["parent"][0]["usage"][field]
                        else:
                            del parsed["results"]["C0"]["usage"][field]
                        ev, rec = self.reconcile(parsed, **other)
                        self.assertEqual(rec["status"], "not_comparable")
                        self.assertIsNone(rec["stream_tokens"][field])
                        self.assertIn("missing", rec["reason"])
                        self.assertFalse(ev["accounting"]["complete"])
                        self.assertIsNone(ev["actual_usd"])

    def test_null_or_malformed_stream_values_are_missing_not_zero(self):
        for bad in (None, "100", 1.5, -3, True, float("nan")):
            with self.subTest(bad=bad):
                parsed = self.explicit(self.parsed)
                parsed["parent"][0]["usage"]["input"] = bad
                ev, rec = self.reconcile(parsed)
                self.assertEqual(rec["status"], "not_comparable")
                self.assertIsNone(rec["stream_tokens"]["input"])

    def test_missing_cache_fields_make_the_units_unknown(self):
        for missing in ("cacheRead", "cacheWrite"):
            with self.subTest(missing):
                parsed = copy.deepcopy(self.parsed)
                del parsed["parent"][0]["usage"][missing]
                ev = self.build(endpoint=self.endpoint(input_tokens=300, output_tokens=30), parsed=parsed)
                rec = ev["accounting"]["token_reconciliation"]
                self.assertEqual(rec["status"], "not_comparable")
                self.assertIn("cache", rec["reason"])
                self.assertFalse(ev["accounting"]["complete"])

    def test_missing_endpoint_usage_is_not_zero_and_never_reconciles_against_an_explicit_zero_stream(self):
        for field in ("input_tokens", "output_tokens"):
            with self.subTest(field):
                parsed = self.explicit(self.parsed)
                for message in parsed["parent"]:
                    message["usage"].update(input=0, output=0)
                for row in parsed["results"].values():
                    row["usage"].update(input=0, output=0)
                ev, rec = self.reconcile(parsed, **{field: None})
                self.assertEqual(rec["status"], "not_comparable")
                self.assertIsNone(rec["endpoint_tokens"][field.split("_")[0]])
                self.assertFalse(ev["accounting"]["complete"])
                self.assertIn("missing", rec["reason"])

    def test_an_explicit_valid_zero_on_both_sides_is_a_real_match(self):
        parsed = self.explicit(self.parsed)
        for message in parsed["parent"]:
            message["usage"].update(input=0, output=0)
        for row in parsed["results"].values():
            row["usage"].update(input=0, output=0)
        ev, rec = self.reconcile(parsed, input_tokens=0, output_tokens=0)
        self.assertEqual((rec["status"], rec["stream_tokens"]["input"], rec["endpoint_tokens"]["output"]), ("matched", 0, 0))

    def test_a_zero_against_a_positive_is_a_mismatch_not_a_coincidence(self):
        parsed = self.explicit(self.parsed)
        for message in parsed["parent"]:
            message["usage"].update(input=0, output=0)
        for row in parsed["results"].values():
            row["usage"].update(input=0, output=0)
        self.assertEqual(self.reconcile(parsed)[1]["status"], "mismatch")

    def test_equal_request_counts_without_token_presence_are_never_complete(self):
        ev = self.build(endpoint=self.endpoint(input_tokens=None, output_tokens=None))
        self.assertEqual(ev["accounting"]["whole_tree"]["requests"], ev["accounting"]["stream"]["requests"])
        self.assertFalse(ev["accounting"]["complete"])
        self.assertIsNone(ev["accounting"]["whole_tree"]["input_tokens"])

    def test_the_lower_bound_stays_below_the_charge_and_the_estimate_is_not_an_actual(self):
        ev, _ = self.reconcile()
        self.assertAlmostEqual(ev["accounting"]["usd_lower_bound_observed"], 0.75)
        self.assertIsNone(ev["actual_usd"])
        plan = T.check(T.make_plan(2))
        res_conn = S.connect(os.path.join(tempfile.mkdtemp(), "s.sqlite"))
        res = S.reserve(res_conn, plan, limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        S.record_producer(res_conn, res["reservation_id"], 4242, "START")
        out = S.settle(res_conn, res["reservation_id"], T.evidence(plan, actual_usd=ev["actual_usd"]), probe=T.exited)
        self.assertGreaterEqual(out["charged_usd"], ev["accounting"]["usd_lower_bound_observed"])
        self.assertIsNone(out["actual_usd"])

    def test_non_finite_or_negative_stream_costs_are_missing_not_a_total(self):
        for bad in (float("inf"), float("nan"), -0.5):
            with self.subTest(bad=bad):
                parsed = self.explicit(self.parsed)
                parsed["parent"][0]["usage"]["cost"]["total"] = bad
                ev, _ = self.reconcile(parsed)
                self.assertIsNone(ev["accounting"]["catalog_estimate_usd"])
                self.assertFalse(ev["accounting"]["complete"])


class EndpointUsageRowsTest(unittest.TestCase):
    """The endpoint log's own rows: a delivered row without a valid prompt/completion count carries no evidence."""

    def log(self, rows):
        path = os.path.join(tempfile.mkdtemp(), "requests.jsonl")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        with open(path, "w") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")
        with open(path + ".delivery", "w") as f:
            for row in rows:
                f.write(json.dumps({"seq": row["seq"], "delivered": True}) + "\n")
        return path

    def row(self, seq, **kw):
        base = {"seq": seq, "model": "m", "tools": ["read"], "prompt_tokens": 100, "completion_tokens": 10}
        base.update(kw)
        return {k: v for k, v in base.items() if v != "DROP"}

    def test_explicit_zero_counts_are_zero_and_missing_or_malformed_counts_are_unknown(self):
        zero = P.endpoint_summary(self.log([self.row(1, prompt_tokens=0, completion_tokens=0)]))
        self.assertEqual((zero["input_tokens"], zero["output_tokens"], zero["usage_missing"]), (0, 0, 0))
        for bad in ("DROP", None, "100", 1.5, -1, True):
            for field in ("prompt_tokens", "completion_tokens"):
                with self.subTest(field=field, bad=bad):
                    summary = P.endpoint_summary(self.log([self.row(1), self.row(2, **{field: bad})]))
                    self.assertEqual(summary["usage_missing"], 1)
                    self.assertIsNone(summary["input_tokens" if field == "prompt_tokens" else "output_tokens"])

    def test_an_undelivered_row_without_usage_is_not_counted_as_missing_usage(self):
        path = self.log([self.row(1), self.row(2, prompt_tokens="DROP")])
        with open(path + ".delivery", "a") as f:
            f.write("")
        os.remove(path + ".delivery")
        with open(path + ".delivery", "w") as f:
            f.write(json.dumps({"seq": 1, "delivered": True}) + "\n" + json.dumps({"seq": 2, "delivered": False}) + "\n")
        summary = P.endpoint_summary(path)
        self.assertEqual((summary["input_tokens"], summary["usage_missing"], summary["aborted"]), (100, 0, 1))


class PaidGateRegressionTest(unittest.TestCase):
    def test_actual_null_and_charge_changes_leave_the_paid_block_in_place(self):
        plan = T.check(T.make_plan(1, children=[T.child(0)]))
        blockers = " ".join(P.paid_blockers(plan))
        self.assertIn("no defensible whole-tree financial bound", blockers)
        self.assertIn("usage completeness cannot be verified", blockers)
        with self.assertRaises(P.PaidBlocked):
            P.run_pilot(plan, conn=None, run_dir=tempfile.mkdtemp(), prompt="x", limits=T.LIMITS, pool_usd=10, observe=T.observer())


if __name__ == "__main__":
    unittest.main()
