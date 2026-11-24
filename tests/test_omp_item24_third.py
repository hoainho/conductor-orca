"""Item 24 third send-back (F1-F4): owner-kept seats, task-level writer ownership, execution success, billing truth.

Offline only: synthetic Orca rows, isolated SQLite stores (a second independent connection plays the foreign claimant),
disposable fake-producer processes owned by the test. The two real owner-kept seats the review observed are reproduced as
synthetic rows; nothing here touches a live session, a paid provider or any policy file.
"""
import copy
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

from conductor_orca import omp_pilot as P
from conductor_orca import omp_slots as S
from conductor_orca import picker
from tests import test_omp_slots as T
from tests.o2_fixtures import PROFILE, PROVIDERS, clone, usage
from tests.test_omp_item24_followup import UsageAccountingTest, phase_plan, writer
from tests.test_omp_pilot import FAKE_OMP
from tests.test_omp_slots import CFG, NOW, collect, orca_row, pager

SEATS = ("ctx_537dcb04290d", "ctx_3e67e486177b")
REAL_RESERVE, REAL_BIND = S.reserve, S.record_producer       # the unpatched store calls, for the independent foreign claimant
ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def seat_row(dispatch, model="devin/claude-opus-5-5:high", activity="done", **kw):
    """A live terminal the owner kept (retained, user_requested) whose dispatch already settled: three separate facts."""
    row = orca_row(dispatch, model=model, outcome="succeeded", terminal="retained", activity=activity, detail="settled",
                   dispatch_status="completed", workspace="ws::/wt/owner-" + dispatch, **kw)
    row["retainedReason"] = "user_requested"
    return row


def seats(**kw):
    return [seat_row(d, **kw) for d in SEATS]


# ------------------------------------------------------------------------------------------------ F1

class OwnerKeptSeatTest(T.StoreCase):
    def inventory(self, rows=None):
        rows = seats() if rows is None else rows
        return collect(pager([rows], total=len(rows)))

    def test_the_three_dimensions_are_tracked_separately_and_activity_is_never_provider_telemetry(self):
        state, observed = S.classify_orca_worker(seat_row(SEATS[0]), {})
        self.assertEqual((state, observed["provider"]), ("occupying", "devin"))
        self.assertEqual(observed["seat"], {"terminal_live": True, "terminal_state": "retained", "reserved": True,
                                            "retained_reason": "user_requested", "dispatch_settled": True})
        self.assertIsNone(observed["provider_requests"]["observed"])              # unknown, not inferred from the terminal
        self.assertEqual(observed["provider_requests"]["ui_activity"], "done")     # carried as reported only

    def test_two_retained_live_seats_are_counted_by_the_collector_whatever_the_ui_activity(self):
        for activity in ("done", "idle", "working"):
            with self.subTest(activity=activity):
                rows, meta = self.inventory(seats(activity=activity))
                self.assertEqual([r["provider"] for r in rows], ["devin", "devin"])
                self.assertEqual(meta["enumerated"], 2)
        _, meta = self.inventory()
        self.assertEqual(meta["settled_live_seats_counted"], list(SEATS))

    def test_an_extra_devin_producer_is_refused_by_the_provider_cap_with_both_seats_counted(self):
        rows, _ = self.inventory()
        with self.assertRaisesRegex(S.CapacityDenied, "provider devin capacity: 2 \\+ 1 requested > 2"):
            self.reserve(T.make_plan(0), rows=rows)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)

    def test_the_host_cap_variant_counts_the_same_seats(self):
        rows, _ = self.inventory()
        limits = dict(T.LIMITS, max_workers_total=2, max_workers_per_provider=0)
        with self.assertRaisesRegex(S.CapacityDenied, "host local capacity: 2 \\+ 1 requested > 2"):
            self.reserve(T.make_plan(0), rows=rows, limits=limits)
        self.assertTrue(self.reserve(T.make_plan(0), rows=rows, limits=dict(limits, max_workers_total=3))["reservation_id"])

    def test_exited_and_released_seats_are_handled_and_free_the_capacity(self):
        for label, kw in (("exited", dict(verdict="exited")), ("released", dict(verdict="unverifiable", terminal="released"))):
            with self.subTest(label):
                rows, meta = self.inventory([orca_row(d, outcome="succeeded", detail="settled", dispatch_status="completed",
                                                      model="devin/claude-opus-5-5:high", **dict({"terminal": "retained"}, **kw))
                                             for d in SEATS])
                self.assertEqual((rows, meta["settled_live_seats_counted"]), ([], []))
                self.setUp()
                self.assertTrue(self.reserve(T.make_plan(0), rows=rows)["reservation_id"])

    def test_zero_caps_disable_only_their_comparison_and_still_report_the_seat_occupancy(self):
        rows, _ = self.inventory()
        out = self.reserve(T.make_plan(0), rows=rows, limits=T.NO_COUNT_CAPS)
        self.assertEqual(out["occupancy"], {"occupied": 2, "by_provider": {"devin": 2}, "live_terminals": 2, "reserved_seats": 2,
                                            "counted_against": {"max_workers_total": "off", "max_workers_per_provider": "off"}})
        stored = json.loads(S.events(self.conn, out["reservation_id"])[0]["detail_json"])
        self.assertEqual(stored["occupancy"]["reserved_seats"], 2)
        for key, cap in (("max_workers_total", 2), ("max_workers_per_provider", 2)):    # each cap alone still refuses
            with self.subTest(key), self.assertRaises(S.CapacityDenied):
                self.setUp()
                self.reserve(T.make_plan(0), rows=rows, limits=dict(T.NO_COUNT_CAPS, **{key: cap}))

    def test_zero_caps_keep_heavy_budget_and_worktree_checks_with_the_seats_present(self):
        rows, _ = self.inventory()
        with self.assertRaisesRegex(S.OccupancyUnknown, "heavy-job occupancy is unknown"):
            self.reserve(T.make_plan(0, heavy=True), rows=rows, limits=T.NO_COUNT_CAPS)
        with self.assertRaisesRegex(S.CapacityDenied, "heavy slots"):
            self.reserve(T.make_plan(0, heavy=True), rows=rows, limits=T.NO_COUNT_CAPS, heavy=2)
        with self.assertRaisesRegex(S.CapacityDenied, "shared budget"):
            self.reserve(T.make_plan(0), rows=rows, limits=T.NO_COUNT_CAPS, pool=1.0)
        with self.assertRaisesRegex(S.ReservationConflict, "already uses worktree"):
            self.reserve(T.make_plan(0, worktree="/wt/owner-" + SEATS[0]), rows=rows, limits=T.NO_COUNT_CAPS)

    def test_unknown_provider_identity_still_fails_closed_for_a_settled_live_seat(self):
        for label, row in (("no model", seat_row(SEATS[0], model=None)), ("alias", seat_row(SEATS[0], model="@implement"))):
            with self.subTest(label), self.assertRaises(S.OccupancyUnknown):
                self.inventory([row])
        claim = {"dispatch": SEATS[0], "selector": "devin/claude-opus-5-5:high", "incarnation": "structured:s1",
                 "source": "execution_host", "observed_at_ms": NOW * 1000 - 1000}
        row = seat_row(SEATS[0], model=None)
        row["resource"]["endpointIncarnation"] = "structured:s1"
        rows, _ = collect(pager([[row]], total=1), corroborated={SEATS[0]: claim})
        self.assertEqual([r["provider"] for r in rows], ["devin"])

    def test_pick_counts_the_same_seats_through_its_own_input_path(self):
        served = pager([seats()], total=2)
        real = S.collect_orca
        with mock.patch.object(picker, "_run_json", return_value={"running": [], "queued": []}), \
                mock.patch.object(S, "collect_orca", lambda cfg, **kw: real(cfg, run_json=served, orca="orca", now=NOW, **kw)), \
                mock.patch.object(S, "db_path", return_value=os.path.join(self.dir, "none.sqlite")):
            _, workers, _ = picker.live_inputs(CFG)
        self.assertEqual([w["provider"] for w in workers], ["devin", "devin"])
        with self.assertRaises(picker.CapacityError):
            picker.choose(dict(PROFILE, providers_allowed=["devin"]), "implement", providers=PROVIDERS, omp_config=CFG,
                          status={"blocked": []}, workers=workers, conductor_running=[],
                          usage=usage(("devin", .5, 2000)))
        other = clone(PROVIDERS)
        other["limits"] = dict(other["limits"], max_workers_per_provider=3)
        got = picker.choose(dict(PROFILE, providers_allowed=["devin"]), "implement", providers=other, omp_config=CFG,
                            status={"blocked": []}, workers=workers, conductor_running=[], usage=usage(("devin", .5, 2000)))
        self.assertEqual(got["capacity"]["per_provider"], {"devin": 2})


# ------------------------------------------------------------------------------------------------ F2/F3 harness

class PhaseFixture:
    """Fake producer on one canonical worktree; `other()` is an independent SQLite connection (the foreign claimant)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.worktree = os.path.realpath(os.path.join(self.dir, "wt"))
        os.makedirs(self.worktree)
        self.db = os.path.join(self.dir, "slots.sqlite")
        self.conn = S.connect(self.db)
        self.addCleanup(self.conn.close)
        self.fixture_dir = os.path.join(self.dir, "agent")
        os.makedirs(self.fixture_dir)
        with open(os.path.join(self.fixture_dir, "models.yml"), "w") as f:
            f.write("providers:\n" + "".join("  %s:\n    baseUrl: http://127.0.0.1:9/v1\n" % p for p in ("devin", "openai-codex")))
        self.plans = [T.check(phase_plan([writer(0, "pilot-c0")], worktree=self.worktree)),
                      T.check(phase_plan([writer(1, "pilot-c0")], worktree=self.worktree))]
        env = {"OMP": FAKE_OMP, "FAKE_OMP_ARGV": os.path.join(self.dir, "argv.json"), "FAKE_OMP_CHILDREN": "C0",
               "FAKE_OMP_MODE": "ok", "FAKE_OMP_CHILD_MODEL": "devin/claude-sonnet-5-5"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use_plans(self, *plans):
        self.plans = [T.check(p) for p in plans]

    def run_it(self, after_phase=None, **kw):
        return P.run_phases(self.plans, conn=self.conn, run_dir=os.path.join(self.dir, "run"), prompt="go", limits=T.LIMITS,
                            pool_usd=100, observe=T.observer(), preflight=False, fixture_agent_dir=self.fixture_dir,
                            after_phase=after_phase, **kw)

    def other(self):
        conn = S.connect(self.db)
        self.addCleanup(conn.close)
        return conn

    def foreign_plan(self):
        return T.check(T.make_plan(0, worktree=self.worktree, dispatch="foreign", task="foreign-task"))

    def foreign_attempts(self):
        """-> (reserve refused?, claim refused?) from an independent connection; callers only use it while ownership is held."""
        outcome = []
        for attempt in (lambda c: REAL_RESERVE(c, self.foreign_plan(), limits=T.LIMITS, observe=T.observer(), pool_usd=100),
                        lambda c: S.claim_writer(c, "foreign-task", self.worktree, "foreign")):
            conn = self.other()
            try:
                attempt(conn)
            except S.ReservationConflict:
                outcome.append(True)
            else:
                outcome.append(False)
            finally:
                conn.close()
        return tuple(outcome)

    def lease_tasks(self):
        conn = self.other()
        try:
            return [(r["task_id"], r["owner"]) for r in S.writer_leases(conn)]
        finally:
            conn.close()

    def reservations(self):
        return self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]


class TaskWriterLeaseTest(PhaseFixture, unittest.TestCase):
    def test_foreign_claims_are_refused_before_during_and_across_phases_and_there_is_no_unowned_interval(self):
        seen = []
        real_reserve, real_bind = REAL_RESERVE, REAL_BIND

        def snap(label):
            seen.append((label, self.foreign_attempts(), self.lease_tasks()))

        def reserve(conn, plan, **kw):
            snap("before reserve")
            return real_reserve(conn, plan, **kw)

        def bind(conn, rid, pid, start, now=None):
            snap("producer running")
            return real_bind(conn, rid, pid, start, now)

        def hook(index, report):
            snap("hook %d" % index)
            with open(os.path.join(self.worktree, "integration-%d.txt" % index), "w") as f:   # the parent writes during the hook
                f.write("integrated\n")
            os.environ["FAKE_OMP_CHILDREN"] = "C1"
            return True
        with mock.patch.object(S, "reserve", reserve), mock.patch.object(S, "record_producer", bind):
            out = self.run_it(hook)
        labels = [s[0] for s in seen]
        self.assertEqual(labels, ["before reserve", "producer running", "hook 0", "before reserve", "producer running", "hook 1"])
        for label, refused, leases in seen:
            self.assertEqual(refused, (True, True), label)                    # foreign reserve AND foreign claim both refused
        for label, refused, leases in seen:
            self.assertTrue(leases and all(task == "t1" for task, _ in leases), (label, leases))   # always owned by this task
        self.assertTrue(out["completed"], out)
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "settled"])    # no self-conflict between phases
        self.assertTrue(out["writer_lease"]["released"], out["writer_lease"])

    def test_the_gap_between_a_settled_phase_and_its_hook_is_owned_even_though_members_and_spend_are_released(self):
        state = {}

        def hook(index, report):
            state["members"] = S.open_members(self.conn)                       # provider/budget/member settlement is separate...
            state["leases"] = S.writer_leases(self.conn)                       # ...from writer ownership
            state["reservation"] = self.conn.execute("SELECT state FROM reservations").fetchone()[0]
            os.environ["FAKE_OMP_CHILDREN"] = "C1"
            return True
        self.run_it(hook)
        self.assertEqual((state["members"], state["reservation"]), ([], "settled"))
        self.assertEqual([(l["task_id"], l["owner"]) for l in state["leases"]], [("t1", "task")])

    def test_a_pre_existing_foreign_lease_or_reservation_stops_the_sequence_before_any_launch(self):
        conn = self.other()
        claim = S.claim_writer(conn, "foreign-task", self.worktree, "foreign")
        with self.assertRaisesRegex(S.ReservationConflict, "already owned"):
            self.run_it()
        self.assertFalse(os.path.exists(os.path.join(self.dir, "argv.json")))
        self.assertEqual(self.reservations(), 0)
        self.assertEqual(self.lease_tasks(), [("foreign-task", "task")])        # the foreign claim is untouched
        S.release_writer(conn, claim["lease_id"], claim["token"])
        S.reserve(conn, self.foreign_plan(), limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        with self.assertRaisesRegex(S.ReservationConflict, "already owned"):
            self.run_it()
        self.assertFalse(os.path.exists(os.path.join(self.dir, "argv.json")))

    def test_standalone_admission_takes_a_reservation_owned_lease_and_conflicts_atomically(self):
        res = S.reserve(self.conn, self.foreign_plan(), limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        self.assertEqual(self.lease_tasks(), [("foreign-task", "reservation")])
        with self.assertRaises(S.ReservationConflict):
            S.claim_writer(self.other(), "t1", self.worktree, "d-parent")
        with self.assertRaises(S.ReservationConflict):
            S.reserve(self.other(), T.check(T.make_plan(0, worktree=self.worktree)), limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        self.assertEqual(self.reservations(), 1)
        S.release_unstarted(self.conn, res["reservation_id"], res["token"])
        self.assertEqual(self.lease_tasks(), [])                                 # released with its reservation
        self.assertTrue(S.reserve(self.other(), T.check(T.make_plan(0, worktree=self.worktree)), limits=T.LIMITS,
                                  observe=T.observer(), pool_usd=100)["reservation_id"])

    def test_a_task_lease_needs_its_own_token_and_task_to_be_reused(self):
        claim = S.claim_writer(self.conn, "t1", self.worktree, "d-parent")
        plan = T.check(T.make_plan(0, worktree=self.worktree))
        for token, why in ((None, "already owned"), ("0" * 32, "does not own"), (claim["token"][::-1], "does not own")):
            with self.subTest(why), self.assertRaisesRegex(S.ReservationConflict, why):
                S.reserve(self.conn, plan, limits=T.LIMITS, observe=T.observer(), pool_usd=100, writer_token=token)
        wrong_task = T.check(T.make_plan(0, worktree=self.worktree, task="t2"))
        with self.assertRaisesRegex(S.ReservationConflict, "belongs to task t1"):
            S.reserve(self.conn, wrong_task, limits=T.LIMITS, observe=T.observer(), pool_usd=100, writer_token=claim["token"])
        self.assertTrue(S.reserve(self.conn, plan, limits=T.LIMITS, observe=T.observer(), pool_usd=100,
                                  writer_token=claim["token"])["reservation_id"])

    def test_a_safe_ending_releases_ownership_and_a_foreign_claim_is_then_admitted(self):
        def stop(index, report):
            return False

        def explode(index, report):
            raise RuntimeError("integration failed")
        for label, hook, env in (("completed", lambda i, r: (os.environ.update(FAKE_OMP_CHILDREN="C1") or True), {}),
                                 ("hook false", stop, {}), ("hook raised", explode, {}),
                                 ("failed execution", None, {"FAKE_OMP_MODE": "fail"})):
            with self.subTest(label):
                self.setUp()
                with mock.patch.dict(os.environ, env):
                    out = self.run_it(hook)
                self.assertTrue(out["writer_lease"]["released"], (label, out["writer_lease"]))
                self.assertEqual(self.lease_tasks(), [])
                conn = self.other()
                self.assertTrue(S.claim_writer(conn, "foreign-task", self.worktree, "foreign")["lease_id"])

    def test_a_timed_out_or_unobservable_phase_keeps_ownership_while_mutators_may_be_live(self):
        os.environ["FAKE_OMP_MODE"] = "sleep"
        with mock.patch.object(P, "KILL_GRACE_S", 2):
            out = self.run_it(wait_s=0.5)
        self.assertEqual([p["status"] for p in out["phases"]], ["unsettled", "not_run"])
        self.assertFalse(out["writer_lease"]["released"])
        self.assertIn("still open", out["writer_lease"]["reason"])
        self.assertEqual(self.foreign_attempts(), (True, True))
        lease_id = out["writer_lease"]["lease_id"]
        self.assertFalse(S.release_writer(self.conn, lease_id)["released"])        # not even the operator path while open

    def test_an_unobservable_process_group_keeps_ownership_too(self):
        with mock.patch.object(P, "_group_empty", return_value=None):
            out = self.run_it()
        self.assertEqual(out["phases"][0]["status"], "unsettled")
        self.assertFalse(out["writer_lease"]["released"])
        self.assertEqual(self.foreign_attempts(), (True, True))

    def test_the_operator_path_releases_an_orphaned_lease_only_once_nothing_is_open(self):
        claim = S.claim_writer(self.conn, "t1", self.worktree, "d-parent", runner=T.dead_runner())    # a runner that crashed mid-phase
        res = S.reserve(self.conn, self.plans[0], limits=T.LIMITS, observe=T.observer(), pool_usd=100, writer_token=claim["token"])
        S.record_producer(self.conn, res["reservation_id"], 4242, "START")
        refused = S.release_writer(self.conn, claim["lease_id"])
        self.assertFalse(refused["released"])
        self.assertIn("still open", refused["reason"])
        self.assertTrue(S.settle(self.conn, res["reservation_id"], T.evidence(self.plans[0], pid=4242), probe=lambda pid: None)["settled"])
        self.assertEqual(len(S.writer_leases(self.conn)), 1)                          # settlement alone never drops task ownership
        self.assertTrue(S.release_writer(self.conn, claim["lease_id"])["released"])
        self.assertEqual(S.release_writer(self.conn, claim["lease_id"]), {"released": False, "reason": "no such lease"})

    def test_cancellation_with_a_verified_exit_leaves_no_orphan_ownership(self):
        os.environ["FAKE_OMP_MODE"] = "sleep"
        real_wait = subprocess.Popen.wait
        state = {"raised": False}

        def wait(proc, timeout=None):
            if not state["raised"] and timeout is not None and timeout > 100:
                state["raised"] = True
                raise KeyboardInterrupt()
            return real_wait(proc, timeout)
        with mock.patch.object(P, "KILL_GRACE_S", 2), mock.patch.object(subprocess.Popen, "wait", wait):
            with self.assertRaises(KeyboardInterrupt):
                self.run_it()
        self.assertEqual(S.open_members(self.conn), [])
        self.assertEqual(self.lease_tasks(), [])                                   # killed, group verified empty, lease released
        self.assertTrue(S.claim_writer(self.other(), "foreign-task", self.worktree, "foreign")["lease_id"])

    def test_cancellation_without_proof_keeps_ownership(self):
        os.environ["FAKE_OMP_MODE"] = "sleep"
        real_wait = subprocess.Popen.wait
        state = {"raised": False}

        def wait(proc, timeout=None):
            if not state["raised"] and timeout is not None and timeout > 100:
                state["raised"] = True
                raise KeyboardInterrupt()
            return real_wait(proc, timeout)
        with mock.patch.object(P, "KILL_GRACE_S", 2), mock.patch.object(subprocess.Popen, "wait", wait), \
                mock.patch.object(P, "_group_empty", return_value=None):
            with self.assertRaises(KeyboardInterrupt):
                self.run_it()
        self.assertEqual(self.foreign_attempts(), (True, True))
        producer = json.loads(self.conn.execute("SELECT producer_json FROM reservations").fetchone()[0])
        self.addCleanup(os.killpg, producer["pid"], signal.SIGKILL)       # this test's own disposable sleeping fixture producer

    def test_a_hook_that_is_interrupted_releases_ownership_on_the_way_out(self):
        def interrupt(index, report):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_it(interrupt)
        self.assertEqual(self.lease_tasks(), [])


class WriterLeasePersistenceTest(T.StoreCase):
    TAMPER = {
        "bad token digest": "UPDATE writer_leases SET token_hash='x'",
        "task lease naming a reservation": "UPDATE writer_leases SET owner='task'",
        "reservation owner absent": "UPDATE writer_leases SET reservation_id='res_nope'",
        "worktree not canonical": "UPDATE writer_leases SET worktree='relative/dir'",
        "task disagrees with its reservation": "UPDATE writer_leases SET task_id='other'",
        "host is not local": "UPDATE writer_leases SET host='elsewhere'",
        "timestamp is not a number": "UPDATE writer_leases SET created_at='yesterday'",
        "open reservation lost its lease": "DELETE FROM writer_leases",
    }

    def test_a_tampered_lease_makes_every_read_and_admission_fail_closed(self):
        for label, sql in self.TAMPER.items():
            with self.subTest(label):
                self.setUp()
                self.bound(T.make_plan(1))
                self.conn.execute(sql)
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed|no writer lease"):
                    self.reserve(T.make_plan(0, dispatch="d2", worktree="/wt/2", task="t2"))
                for read in (S.writer_leases, S.open_members, S.leased_rows):
                    with self.assertRaisesRegex(S.OccupancyUnknown, "malformed|no writer lease"):
                        read(self.conn)
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed|no writer lease"):
                    S.claim_writer(self.conn, "t3", "/wt/3", "d3")

    def test_a_lease_that_outlived_its_settled_reservation_is_flagged(self):
        plan = T.make_plan(0)
        res = self.bound(plan)
        self.assertTrue(self.settle(res["reservation_id"], T.evidence(plan))["settled"])
        self.assertEqual(S.writer_leases(self.conn), [])
        self.conn.execute("INSERT INTO writer_leases(id, host, worktree, task_id, parent_dispatch, owner, reservation_id, token_hash, "
                          "created_at, updated_at) VALUES('wl_x','local','/wt/a','t1','d-parent','reservation',?,?,1.0,1.0)",
                          (res["reservation_id"], "0" * 64))
        with self.assertRaisesRegex(S.OccupancyUnknown, "absent or settled"):
            S.writer_leases(self.conn)

    def test_settlement_of_an_untampered_reservation_releases_its_lease_but_reconcile_keeps_it(self):
        plan = T.make_plan(1)
        res = self.bound(plan)
        S.mark_unsettled(self.conn, res["reservation_id"], "timeout")
        self.assertEqual([l["owner"] for l in S.writer_leases(self.conn)], ["reservation"])
        self.assertTrue(self.settle(res["reservation_id"], T.evidence(plan))["settled"])
        self.assertEqual(S.writer_leases(self.conn), [])


class SchemaMigrationTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "slots.sqlite")

    def downgrade_to_v1(self):
        raw = sqlite3.connect(self.path, isolation_level=None)
        raw.execute("DROP TABLE writer_leases")
        raw.execute("PRAGMA user_version=1")
        raw.close()

    def test_a_fresh_store_is_current_and_an_unknown_version_is_refused(self):
        conn = S.connect(self.path)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], S.STORE_VERSION)
        conn.close()
        raw = sqlite3.connect(self.path, isolation_level=None)
        raw.execute("PRAGMA user_version=%d" % (S.STORE_VERSION + 1))
        raw.close()
        with self.assertRaisesRegex(S.SlotError, "unsupported user_version %d" % (S.STORE_VERSION + 1)):
            S.connect(self.path)

    def test_a_version_1_store_with_an_open_reservation_migrates_to_the_same_invariant(self):
        conn = S.connect(self.path)
        plan = T.check(T.make_plan(1))
        res = S.reserve(conn, plan, limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        S.record_producer(conn, res["reservation_id"], 4242, "START")
        conn.close()
        self.downgrade_to_v1()
        migrated = S.connect(self.path)
        self.assertEqual(migrated.execute("PRAGMA user_version").fetchone()[0], S.STORE_VERSION)
        leases = S.writer_leases(migrated)
        self.assertEqual([(l["task_id"], l["owner"], l["reservation_id"]) for l in leases], [("t1", "reservation", res["reservation_id"])])
        with self.assertRaises(S.ReservationConflict):                              # foreign claims honour migrated ownership
            S.claim_writer(migrated, "foreign-task", plan["worktree"], "foreign")
        self.assertTrue(S.settle(migrated, res["reservation_id"], T.evidence(plan), probe=lambda pid: None)["settled"])
        self.assertEqual(S.writer_leases(migrated), [])
        again = S.connect(self.path)                                                # a second migration pass changes nothing
        self.assertEqual(again.execute("SELECT COUNT(*) FROM writer_leases").fetchone()[0], 0)
        migrated.close()
        again.close()

    def test_a_version_1_store_with_nothing_open_migrates_cleanly(self):
        S.connect(self.path).close()
        self.downgrade_to_v1()
        conn = S.connect(self.path)
        self.assertEqual(S.writer_leases(conn), [])
        self.assertTrue(S.claim_writer(conn, "t1", os.path.realpath(self.dir), "d1")["lease_id"])
        conn.close()


# ------------------------------------------------------------------------------------------------ F3

class PhaseExecutionTest(PhaseFixture, unittest.TestCase):
    """Settled is not successful: only verified exit 0 + successful children + adequate evidence advance a phase."""

    def assert_stops_after_first(self, out, *needles, hook_calls=0):
        self.assertFalse(out["completed"], out)
        self.assertEqual([p["status"] for p in out["phases"]], ["failed", "not_run"])
        self.assertTrue(out["phases"][0]["report"]["settlement"]["settled"])           # lifecycle fine, execution not
        problems = " ".join(out["phases"][0]["report"]["execution"]["problems"])
        for needle in needles:
            self.assertIn(needle, problems)
        self.assertIn("did not execute successfully", out["phases"][1]["reason"])
        self.assertEqual(self.reservations(), 1)                                        # phase 2 never reserved or launched
        self.assertTrue(out["writer_lease"]["released"])

    def test_no_hook_nonzero_parent_exit_with_no_children_stops_before_the_second_phase(self):
        self.use_plans(phase_plan([], worktree=self.worktree), phase_plan([], worktree=self.worktree))
        os.environ.update(FAKE_OMP_MODE="fail", FAKE_OMP_CHILDREN="")
        out = self.run_it()
        self.assert_stops_after_first(out, "producer exited 1")
        self.assertEqual(out["phases"][0]["report"]["evidence"]["producer_exit"]["code"], 1)

    def test_optional_zero_children_is_a_legitimate_success_with_and_without_a_hook(self):
        self.use_plans(phase_plan([], worktree=self.worktree), phase_plan([], worktree=self.worktree))
        os.environ["FAKE_OMP_CHILDREN"] = ""
        out = self.run_it()
        self.assertTrue(out["completed"], out)
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "settled"])
        self.assertTrue(all(p["report"]["execution"] == {"succeeded": True, "problems": []} for p in out["phases"]))
        self.setUp()
        self.use_plans(phase_plan([], worktree=self.worktree), phase_plan([], worktree=self.worktree))
        os.environ["FAKE_OMP_CHILDREN"] = ""
        calls = []
        self.assertTrue(self.run_it(lambda i, r: calls.append(i) or True)["completed"])
        self.assertEqual(calls, [0, 1])

    def test_a_parent_failure_alone_stops_the_sequence_and_skips_the_success_hook(self):
        os.environ["FAKE_OMP_MODE"] = "fail"                                           # children C0 still exit 0
        calls = []
        out = self.run_it(lambda i, r: calls.append(i) or True)
        self.assert_stops_after_first(out, "producer exited 1")
        self.assertNotIn("child", " ".join(out["phases"][0]["report"]["execution"]["problems"]))
        self.assertEqual(calls, [])

    def test_a_child_failure_alone_stops_the_sequence_and_skips_the_success_hook(self):
        os.environ["FAKE_OMP_CHILD_EXIT"] = "1"                                        # the producer itself exits 0
        calls = []
        out = self.run_it(lambda i, r: calls.append(i) or True)
        self.assert_stops_after_first(out, "child C0 exited 1")
        self.assertNotIn("producer exited", " ".join(out["phases"][0]["report"]["execution"]["problems"]))
        self.assertEqual(out["phases"][0]["report"]["evidence"]["producer_exit"]["code"], 0)
        self.assertEqual(calls, [])

    def test_a_missing_required_child_result_stops_the_sequence(self):
        os.environ["FAKE_OMP_CHILDREN"] = ""
        out = self.run_it()
        self.assert_stops_after_first(out, "planned child C0 was never spawned")

    def test_a_parent_stream_that_never_ended_is_inadequate_evidence(self):
        os.environ["FAKE_OMP_MODE"] = "truncated"
        out = self.run_it()
        self.assert_stops_after_first(out, "did not end cleanly")

    def test_a_timed_out_phase_is_not_a_success_and_keeps_the_existing_unsettled_halt(self):
        os.environ["FAKE_OMP_MODE"] = "sleep"
        with mock.patch.object(P, "KILL_GRACE_S", 2):
            out = self.run_it(lambda i, r: self.fail("the success hook must not run"), wait_s=0.5)
        self.assertEqual([p["status"] for p in out["phases"]], ["unsettled", "not_run"])
        self.assertFalse(out["phases"][0]["report"]["execution"]["succeeded"])
        self.assertFalse(out["completed"])

    def test_a_false_or_raising_hook_stops_the_sequence_truthfully(self):
        out = self.run_it(lambda i, r: False)
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "not_run"])
        self.assertEqual(out["phases"][0]["hook"], {"result": "stopped"})
        self.assertFalse(out["completed"])
        self.setUp()

        def explode(index, report):
            raise RuntimeError("tests failed")
        out = self.run_it(explode)
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "not_run"])
        self.assertEqual(out["phases"][0]["hook"], {"result": "raised", "error": "RuntimeError: tests failed"})
        self.assertIn("the parent hook raised after phase 0", out["phases"][1]["reason"])
        self.assertFalse(out["completed"])
        self.assertEqual(self.reservations(), 1)
        self.assertTrue(out["writer_lease"]["released"])

    def test_a_hook_failing_after_the_last_phase_is_still_incomplete(self):
        os.environ["FAKE_OMP_CHILDREN"] = "C0"

        def late(index, report):
            os.environ["FAKE_OMP_CHILDREN"] = "C1"
            return index == 0
        out = self.run_it(late)
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "settled"])
        self.assertFalse(out["completed"])                                              # the final hook said no

    def test_standalone_run_reports_execution_separately_from_settlement(self):
        plan = self.plans[0]
        for mode, expected in (("ok", True), ("fail", False)):
            with self.subTest(mode):
                self.setUp()
                os.environ["FAKE_OMP_MODE"] = mode
                report = P.run_pilot(self.plans[0], conn=self.conn, run_dir=os.path.join(self.dir, "run"), prompt="go",
                                     limits=T.LIMITS, pool_usd=100, observe=T.observer(), preflight=False,
                                     fixture_agent_dir=self.fixture_dir)
                self.assertTrue(report["settlement"]["settled"])
                self.assertEqual(report["execution"]["succeeded"], expected)
                self.assertEqual(self.lease_tasks(), [])


class ExecutionOutcomeUnitTest(unittest.TestCase):
    def evidence(self, **over):
        base = {"producer_exit": {"pid": 1, "code": 0}, "spawned": ["C0"],
                "execution": {"parent_messages": 1, "parent_stream_ended": True, "parent_stop_reasons": ["stop"],
                              "parent_final_stop_reason": "stop", "parent_agent_terminal": True},
                "children": {"C0": {"exit_code": 0, "aborted": False, "fallback": False}}}
        base.update(over)
        return base

    def test_each_failure_is_named_and_a_clean_run_has_no_problems(self):
        plan = T.check(T.make_plan(1, children=[T.child(0)]))
        self.assertEqual(P.execution_outcome(plan, self.evidence()), {"succeeded": True, "problems": []})
        for label, over, needle in (
                ("signal exit", {"producer_exit": {"pid": 1, "code": -9}}, "producer exited -9"),
                ("no exit status", {"producer_exit": {"pid": 1, "code": None}}, "exit status is missing"),
                ("aborted child", {"children": {"C0": {"exit_code": 0, "aborted": True}}}, "aborted"),
                ("fallback child", {"children": {"C0": {"exit_code": 0, "fallback": True}}}, "fallback"),
                ("bool exit", {"children": {"C0": {"exit_code": False}}}, "exited False"),
                ("no turn", {"execution": {"parent_messages": 0, "parent_stream_ended": True}}, "no model turn")):
            with self.subTest(label):
                outcome = P.execution_outcome(plan, self.evidence(**over))
                self.assertFalse(outcome["succeeded"])
                self.assertIn(needle, " ".join(outcome["problems"]))
        self.assertIn("interrupted", " ".join(P.execution_outcome(plan, self.evidence(), "wall-clock timeout")["problems"]))


# ------------------------------------------------------------------------------------------------ F4

class TokenReconciliationTest(unittest.TestCase):
    setUp = UsageAccountingTest.setUp
    endpoint = UsageAccountingTest.endpoint
    build = UsageAccountingTest.build

    def test_matching_requests_and_tokens_reconcile_but_actual_usd_stays_null(self):
        ev = self.build(endpoint=self.endpoint(input_tokens=300, output_tokens=30))
        rec = ev["accounting"]["token_reconciliation"]
        self.assertEqual(rec["status"], "matched")
        self.assertTrue(ev["accounting"]["complete"], ev["accounting"]["partial_reasons"])
        self.assertIsNone(ev["actual_usd"])
        self.assertAlmostEqual(ev["accounting"]["catalog_estimate_usd"], 0.75)
        self.assertEqual(ev["accounting"]["billing"], {"status": "no independent billing evidence", "actual_usd": None})

    def test_equal_request_counts_with_mismatched_tokens_flag_incomplete_reconciliation(self):
        for label, kw in (("input", {"input_tokens": 999999}), ("output", {"output_tokens": 88888}),
                          ("both", {"input_tokens": 999999, "output_tokens": 88888})):
            with self.subTest(label):
                ev = self.build(endpoint=self.endpoint(**dict({"input_tokens": 300, "output_tokens": 30}, **kw)))
                acct = ev["accounting"]
                self.assertEqual(acct["whole_tree"]["requests"], acct["stream"]["requests"])      # counts match...
                self.assertEqual(acct["token_reconciliation"]["status"], "mismatch")
                self.assertFalse(acct["complete"])                                                  # ...reconciliation does not
                self.assertIn("token reconciliation", " ".join(acct["partial_reasons"]))
                self.assertIsNone(ev["actual_usd"])
                self.assertAlmostEqual(acct["catalog_estimate_usd"], 0.75)                        # useful estimate kept
                self.assertEqual(acct["stream"]["tokens"]["input"], 300)                          # stream and endpoint stay apart
                self.assertEqual(acct["whole_tree"]["input_tokens"], kw.get("input_tokens", 300))
                self.assertEqual(acct["token_reconciliation"]["endpoint_tokens"]["output"], kw.get("output_tokens", 30))

    def test_cache_split_units_are_not_compared_as_if_equivalent(self):
        parsed = copy.deepcopy(self.parsed)
        parsed["parent"][0]["usage"]["cacheRead"] = 4000
        for endpoint_input in (300, 4300, 123):
            ev = self.build(endpoint=self.endpoint(input_tokens=endpoint_input, output_tokens=30), parsed=parsed)
            rec = ev["accounting"]["token_reconciliation"]
            self.assertEqual(rec["status"], "not_comparable", endpoint_input)                      # never matched or mismatch
            self.assertIn("cache", rec["reason"])
            self.assertFalse(ev["accounting"]["complete"])
            self.assertEqual((rec["stream_tokens"]["cache_read"], rec["endpoint_tokens"]["input"]), (4000, endpoint_input))
            self.assertIsNone(ev["actual_usd"])

    def test_partial_evidence_is_unavailable_or_not_comparable_never_matched(self):
        self.assertEqual(self.build()["accounting"]["token_reconciliation"]["status"], "unavailable")
        self.assertIsNone(self.build()["accounting"]["token_reconciliation"]["endpoint_tokens"])
        ev = self.build(endpoint=self.endpoint(requests=23, auxiliary=18, input_tokens=2300, output_tokens=230))
        self.assertEqual(ev["accounting"]["token_reconciliation"]["status"], "not_comparable")
        self.assertIn("23 endpoint request(s) against 5", ev["accounting"]["token_reconciliation"]["reason"])
        for field in ("aborted", "undelivered", "duplicates", "bad_lines"):
            with self.subTest(field):
                ev = self.build(endpoint=self.endpoint(input_tokens=300, output_tokens=30, **{field: 1}))
                self.assertEqual(ev["accounting"]["token_reconciliation"]["status"], "not_comparable")
                self.assertFalse(ev["accounting"]["complete"])
                self.assertIsNone(ev["actual_usd"])

    def test_a_missing_stream_cost_keeps_the_estimate_null_and_the_run_incomplete(self):
        parsed = copy.deepcopy(self.parsed)
        del parsed["parent"][0]["usage"]["cost"]
        ev = self.build(endpoint=self.endpoint(input_tokens=300, output_tokens=30), parsed=parsed)
        self.assertIsNone(ev["accounting"]["catalog_estimate_usd"])
        self.assertFalse(ev["accounting"]["complete"])
        self.assertIsNone(ev["actual_usd"])


class ConservativeChargeTest(T.StoreCase):
    def test_a_fully_matched_estimate_is_still_charged_at_the_reserved_worst_case(self):
        case = TokenReconciliationTest()
        case.setUp()
        built = case.build(endpoint=case.endpoint(input_tokens=300, output_tokens=30))
        self.assertTrue(built["accounting"]["complete"])
        plan = T.make_plan(2)
        res = self.bound(plan)
        settled = self.settle(res["reservation_id"], T.evidence(plan, actual_usd=built["actual_usd"]))
        self.assertTrue(settled["settled"], settled)
        self.assertAlmostEqual(settled["charged_usd"], 1.5)                           # worst case, not the 0.75 estimate

    def test_the_paid_block_is_unchanged_by_a_null_actual(self):
        plan = T.check(T.make_plan(1, children=[T.child(0)]))
        blockers = " ".join(P.paid_blockers(plan))
        self.assertIn("no defensible whole-tree financial bound", blockers)
        self.assertIn("usage completeness cannot be verified", blockers)
        fixture = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, fixture, True)
        with open(os.path.join(fixture, "models.yml"), "w") as f:
            f.write("providers:\n" + "".join("  %s:\n    baseUrl: http://127.0.0.1:9/v1\n" % p for p in ("devin", "openai-codex")))
        self.assertEqual(P.paid_blockers(plan, fixture), [])                          # loopback fixtures only, as before


class ExampleArtifactsTest(unittest.TestCase):
    """The preserved examples are machine-readable evidence: their hashes must match and their fields follow the contract."""
    EXAMPLES = os.path.join(ROOT, "docs", "examples", "omp-pilot")

    def test_every_manifest_hash_matches_its_artifact(self):
        manifests = [n for n in os.listdir(self.EXAMPLES) if n.endswith("-SHA256SUMS.json")]
        self.assertEqual(len(manifests), 3)
        for name in manifests:
            with open(os.path.join(self.EXAMPLES, name)) as f:
                listed = json.load(f)
            self.assertEqual(len(listed), 6, name)
            for artifact, digest in listed.items():
                with open(os.path.join(self.EXAMPLES, artifact), "rb") as f:
                    self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest, artifact)

    def test_example_reports_carry_no_actual_usd_and_expose_the_reconciliation_and_execution_fields(self):
        for scenario in ("ok", "violations", "budget"):
            with open(os.path.join(self.EXAMPLES, "%s-report.json" % scenario)) as f:
                report = json.load(f)
            evidence = report["evidence"]
            self.assertIsNone(evidence["actual_usd"], scenario)
            self.assertEqual(evidence["accounting"]["billing"]["status"], "no independent billing evidence", scenario)
            self.assertIn(evidence["accounting"]["token_reconciliation"]["status"],
                          ("matched", "mismatch", "not_comparable", "unavailable"), scenario)
            self.assertEqual(set(report["execution"]), {"succeeded", "problems"}, scenario)


if __name__ == "__main__":
    unittest.main()
