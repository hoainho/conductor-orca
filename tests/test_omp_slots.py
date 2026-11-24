import copy
import os
import sqlite3
import tempfile
import threading
import unittest

from conductor_orca import omp_slots as S
from tests.o2_fixtures import OMP_CONFIG, PROFILE, PROVIDERS, clone

LIMITS = {"max_workers_total": 8, "max_workers_per_provider": 2, "max_heavy_jobs": 2}
CFG = clone(OMP_CONFIG)
CFG["modelRoles"].update({"research": "anthropic/claude-sonnet-5-5:high"})
PROV = clone(PROVIDERS)
PROV["providers"]["devin"]["allowed_roles"] = ["implement", "verify", "review", "chore", "research"]
NO_COUNT_CAPS = {"max_workers_total": 0, "max_workers_per_provider": 0, "max_heavy_jobs": 2}
PARENT = {"role": "implement", "selector": "devin/claude-sonnet-5-5:high"}
CHILD_SEL = "openai-codex/gpt-6.1-sol:high"


def child(i, agent=None, selector=CHILD_SEL, role="verify"):
    return {"id": "C%d" % i, "agent": agent or "pilot-c%d" % i, "role": role, "selector": selector,
            "scope": ["fixture/f%d.txt" % i]}


def make_plan(n=2, dispatch="d-parent", worktree="/wt/a", task="t1", heavy=False, children=None, **over):
    kids = children if children is not None else [child(i) for i in range(n)]
    plan = {"schema_version": 1, "task_id": task, "worktree": worktree, "parent_dispatch": dispatch, "host": "local",
            "heavy": heavy, "parent": dict(PARENT),
            "parent_tools": ["read", "grep", "glob", "write", "task"] if kids else ["read", "grep", "glob", "write"],
            "children": kids,
            "budget": {"max_cost_usd": 1.0, "overshoot_usd": 0.5, "max_requests_per_child": 20,
                       "max_runtime_ms_per_child": 60000, "max_parent_time_s": 300}}
    plan.update(over)
    return plan


def check(plan, config=None):
    return S.validate_plan(copy.deepcopy(plan), providers=PROV, profile=PROFILE, omp_config=config or CFG)


def ext(provider="anthropic", dispatch=None, worktree=None, n=1):
    return [{"identity": "x:%s:%d" % (provider, i), "source": "orca", "dispatch": dispatch, "provider": provider,
             "selector": provider + "/m", "host": "local", "worktree": worktree} for i in range(n)]


def observer(rows=()):
    return lambda: {"rows": list(rows), "meta": {"enumerated": len(rows), "idle_live_excluded": []}}


def exited(pid):
    return None


GOOD_EXIT = {"pid": None, "code": 0}


def evidence(plan, pid=4242, code=0, results=None, spawned=None, group_empty=True, **extra):
    ids = [c["id"] for c in plan["children"]]
    spawned = ids if spawned is None else spawned
    body = {"producer_exit": {"pid": pid, "code": code}, "group_empty": group_empty, "spawned": spawned,
            "parent_models": ["devin/claude-sonnet-5-5"],
            "children": results if results is not None else {
                c["id"]: {"exit_code": 0, "agent": c["agent"], "resolved_model": c["selector"].split(":")[0], "fallback": False}
                for c in plan["children"] if c["id"] in spawned}}
    body.update(extra)
    return body


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "slots.sqlite")
        self.conn = S.connect(self.path)
        self.addCleanup(self.conn.close)

    def reserve(self, plan, rows=(), pool=100.0, heavy=None, conn=None, limits=None):
        return S.reserve(conn or self.conn, check(plan), limits=limits or LIMITS, observe=observer(rows), pool_usd=pool, external_heavy=heavy)

    def bound(self, plan, pid=4242, **kw):
        res = self.reserve(plan, **kw)
        S.record_producer(self.conn, res["reservation_id"], pid, "START")
        return res

    def settle(self, rid, ev, probe=exited):
        return S.settle(self.conn, rid, ev, probe=probe)


class PlanBoundaryTest(unittest.TestCase):
    def test_zero_six_and_seven_children(self):
        check(make_plan(0))
        check(make_plan(6))
        with self.assertRaisesRegex(S.PlanError, "exceed the cap of 6"):
            check(make_plan(7))

    def test_reserve_refuses_seven_children_even_if_validation_was_skipped(self):
        plan = make_plan(7)
        with self.assertRaisesRegex(S.PlanError, "exceed the cap of 6"):
            S.reserve(S.connect(os.path.join(tempfile.mkdtemp(), "s.sqlite")), plan, limits=NO_COUNT_CAPS,
                      observe=observer(), pool_usd=100)

    def test_zero_children_must_not_expose_task_tool(self):
        with self.assertRaisesRegex(S.PlanError, "must not expose the task tool"):
            check(make_plan(0, parent_tools=["read", "task"]))

    def test_children_need_the_task_tool_but_never_bash_or_eval(self):
        with self.assertRaisesRegex(S.PlanError, "needs the task tool"):
            check(make_plan(1, parent_tools=["read"]))
        for tool in ("bash", "eval", "launch", "edit", "web_search", "fetch"):
            with self.subTest(tool=tool), self.assertRaisesRegex(S.PlanError, "parent_tools"):
                check(make_plan(1, parent_tools=["task", tool]))

    def test_only_one_nesting_level_children_cannot_spawn(self):
        plan = make_plan(1)
        plan["children"][0]["spawns"] = "*"
        with self.assertRaisesRegex(S.PlanError, "must be exactly"):
            check(plan)
        plan = make_plan(1)
        plan["children"][0]["role"] = "implement"
        with self.assertRaisesRegex(S.PlanError, "not permitted"):
            check(plan)

    def test_wrong_or_unknown_model_is_rejected(self):
        for selector in ("openai-codex/gpt-6-astra:high", "openai-codex/gpt-6.1-sol:low", "openai-codex/unknown-9:high",
                         "openai-codex/gpt-6.1-sol:high,devin/gpt-6-2-sol:high", "gpt-6.1-sol", "@verify"):
            with self.subTest(selector=selector), self.assertRaises(S.PlanError):
                check(make_plan(1, children=[child(0, selector=selector)]))

    def test_provider_outside_profile_or_policy_is_rejected(self):
        profile = dict(PROFILE, providers_allowed=["devin", "anthropic"])
        with self.assertRaisesRegex(S.PlanError, "not allowed by profile"):
            S.validate_plan(make_plan(1), providers=PROV, profile=profile, omp_config=CFG)

    def test_review_role_and_minimax_cannot_be_children(self):
        for role, selector in (("review", "openai-codex/gpt-6-astra:high"), ("chore", "minimax-code/MiniMax-M3.1-Flash:high")):
            with self.subTest(role=role), self.assertRaisesRegex(S.PlanError, "not permitted"):
                check(make_plan(1, children=[child(0, selector=selector, role=role)]))

    def test_one_agent_cannot_carry_two_models_and_ids_are_unique(self):
        kids = [child(0, agent="pilot-x"), child(1, agent="pilot-x", selector="anthropic/claude-sonnet-5-5:high", role="research")]
        with self.assertRaisesRegex(S.PlanError, "two different selectors"):
            check(make_plan(children=kids))
        kids = [child(0), dict(child(1), id="C0")]
        with self.assertRaisesRegex(S.PlanError, "duplicated"):
            check(make_plan(children=kids))

    def test_scope_must_be_relative_and_bounded(self):
        for scope in (["/etc/passwd"], ["../x"], ["a/../../b"], [], ["x"] * 9, ["a b"], "a"):
            plan = make_plan(1)
            plan["children"][0]["scope"] = scope
            with self.subTest(scope=scope), self.assertRaisesRegex(S.PlanError, "scope"):
                check(plan)

    def test_unknown_keys_remote_host_and_unbounded_budget_are_rejected(self):
        with self.assertRaisesRegex(S.PlanError, "plan keys"):
            check(dict(make_plan(1), extra=1))
        with self.assertRaisesRegex(S.PlanError, "host must be"):
            check(make_plan(1, host="remote-1"))
        for key, value in (("max_cost_usd", 11), ("max_cost_usd", float("nan")), ("max_cost_usd", True),
                           ("max_requests_per_child", 0), ("max_runtime_ms_per_child", 0), ("overshoot_usd", -1)):
            plan = make_plan(1)
            plan["budget"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(S.PlanError):
                check(plan)


class CapacityTest(StoreCase):
    def test_total_cap_counts_external_and_leases(self):
        self.reserve(make_plan(2, dispatch="d1", worktree="/wt/1", task="t1"), rows=ext("anthropic", n=2))
        with self.assertRaises(S.CapacityDenied) as ctx:
            self.reserve(make_plan(4, dispatch="d2", worktree="/wt/2", task="t2"), rows=ext("anthropic", n=2) + ext("minimax-code", n=2))
        self.assertIn("host local capacity", str(ctx.exception))
        # 3 leased + 4 external = 7; a lone parent fills the host to 8, then the next member is refused (4 leased + 5 external)
        busy = ext("anthropic", n=2) + ext("minimax-code", n=2)
        self.reserve(make_plan(0, dispatch="d3", worktree="/wt/3", task="t3"), rows=busy)
        with self.assertRaisesRegex(S.CapacityDenied, "host local capacity: 9 \\+ 1"):
            self.reserve(make_plan(0, dispatch="d4", worktree="/wt/4", task="t4"), rows=busy + ext("x-p9", n=1))

    def test_per_provider_cap_is_actual_provider_not_omp(self):
        plan = make_plan(2)                             # parent on devin, children both on openai-codex
        with self.assertRaisesRegex(S.CapacityDenied, "provider openai-codex capacity: 1 \\+ 2"):
            self.reserve(plan, rows=ext("openai-codex", n=1))
        with self.assertRaisesRegex(S.CapacityDenied, "provider devin capacity"):
            self.reserve(plan, rows=ext("devin", n=2))
        self.reserve(plan, rows=ext("omp", n=5))        # an "omp" access provider is never a bucket for these

    def test_leased_members_count_against_provider_cap(self):
        self.reserve(make_plan(2, dispatch="d1", worktree="/wt/1", task="t1"))
        with self.assertRaisesRegex(S.CapacityDenied, "provider openai-codex"):
            self.reserve(make_plan(1, dispatch="d2", worktree="/wt/2", task="t2"))

    def test_same_host_writer_worktree_has_one_open_reservation(self):
        self.reserve(make_plan(1, dispatch="d1", task="t1"))
        with self.assertRaisesRegex(S.ReservationConflict, "already has open reservation"):
            self.reserve(make_plan(1, dispatch="d2", task="t2"))      # same worktree, other task
        with self.assertRaises(S.ReservationConflict):
            self.reserve(make_plan(0, dispatch="d1", worktree="/wt/other", task="t9"))    # same parent dispatch again

    def test_external_workload_on_same_worktree_blocks_the_writer(self):
        rows = ext("anthropic", dispatch="orca-x", worktree="/wt/a")
        with self.assertRaisesRegex(S.ReservationConflict, "another live workload"):
            self.reserve(make_plan(0), rows=rows)

    def test_heavy_slots_cap_two_and_unknown_external_heavy_fails_closed(self):
        self.reserve(make_plan(0, dispatch="h1", worktree="/wt/1", task="t1", heavy=True), heavy=1)
        with self.assertRaisesRegex(S.CapacityDenied, "heavy slots"):
            self.reserve(make_plan(0, dispatch="h2", worktree="/wt/2", task="t2", heavy=True), heavy=1)
        with self.assertRaisesRegex(S.OccupancyUnknown, "heavy-job occupancy is unknown"):
            self.reserve(make_plan(0, dispatch="h3", worktree="/wt/3", task="t3", heavy=True), heavy=None)
        self.reserve(make_plan(0, dispatch="n1", worktree="/wt/4", task="t4", heavy=False), heavy=None)   # non-heavy needs no count

    def test_denied_reservation_leaves_no_partial_rows(self):
        with self.assertRaises(S.CapacityDenied):
            self.reserve(make_plan(4), rows=ext("anthropic", n=5) + ext("minimax-code", n=1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 0)

    def test_same_dispatch_observed_and_leased_is_counted_once(self):
        plan = make_plan(0, dispatch="d-parent")
        observed_parent = [{"identity": "orca:d-parent", "source": "orca", "dispatch": "d-parent", "provider": "devin",
                            "selector": PARENT["selector"], "host": "local", "worktree": None}]
        # the parent is already visible as a live worker; it must not be double counted against devin's cap of 2
        self.reserve(plan, rows=observed_parent + ext("devin", n=1))
        rows = self.conn.execute("SELECT COUNT(*) FROM members").fetchone()[0]
        self.assertEqual(rows, 1)
        with self.assertRaisesRegex(S.CapacityDenied, "provider devin"):
            self.reserve(make_plan(0, dispatch="d-other", worktree="/wt/z", task="tz"), rows=observed_parent + ext("devin", n=2))

    def test_observed_provider_that_contradicts_the_reservation_fails_closed(self):
        wrong = [{"identity": "orca:d-parent", "source": "orca", "dispatch": "d-parent", "provider": "anthropic",
                  "selector": "anthropic/x", "host": "local", "worktree": None}]
        with self.assertRaisesRegex(S.OccupancyUnknown, "runs on anthropic"):
            self.reserve(make_plan(0), rows=wrong)

    def test_failing_observer_never_reserves(self):
        def boom():
            raise S.OccupancyUnknown("orca unreachable")
        with self.assertRaises(S.OccupancyUnknown):
            S.reserve(self.conn, check(make_plan(1)), limits=LIMITS, observe=boom, pool_usd=100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)

    def test_idempotent_reserve_returns_same_reservation_and_rejects_changed_plan(self):
        first = self.reserve(make_plan(1))
        again = self.reserve(make_plan(1))
        self.assertTrue(again["reused"])
        self.assertEqual(first["reservation_id"], again["reservation_id"])
        self.assertNotIn("token", again)
        with self.assertRaisesRegex(S.ReservationConflict, "different plan"):
            self.reserve(make_plan(2))


class ConcurrentClaimTest(unittest.TestCase):
    def test_parallel_claims_admit_exactly_the_capacity(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "slots.sqlite")
        S.connect(path).close()
        results, barrier = [], threading.Barrier(8)

        def claim(i):
            conn = S.connect(path)
            plan = check(make_plan(1, dispatch="d%d" % i, worktree="/wt/%d" % i, task="t%d" % i))
            barrier.wait()
            try:
                S.reserve(conn, plan, limits=LIMITS, observe=observer(), pool_usd=1000)
                results.append("ok")
            except S.CapacityDenied:
                results.append("denied")
            finally:
                conn.close()

        threads = [threading.Thread(target=claim, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # each cohort = devin parent + 1 openai-codex child; devin cap 2 => at most 2 cohorts, never 3
        self.assertEqual(results.count("ok"), 2, results)
        self.assertEqual(results.count("denied"), 6, results)
        conn = S.connect(path)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM members WHERE provider='devin'").fetchone()[0], 2)

    def test_lock_failure_changes_nothing_and_is_not_a_capacity_answer(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "slots.sqlite")
        holder = S.connect(path)
        waiter = S.connect(path, busy_ms=50)
        holder.execute("BEGIN IMMEDIATE")
        try:
            with self.assertRaises(S.LockUnavailable):
                S.reserve(waiter, check(make_plan(1)), limits=LIMITS, observe=observer(), pool_usd=100)
        finally:
            holder.execute("ROLLBACK")
        self.assertEqual(waiter.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)


class ZeroCountCapTest(StoreCase):
    """An explicit 0 disables exactly one count comparison; every other admission rule keeps working."""
    TOTAL_ZERO = dict(LIMITS, max_workers_total=0)              # per-provider 2 stays
    PROVIDER_ZERO = dict(LIMITS, max_workers_per_provider=0)    # host total 8 stays

    def test_zero_total_disables_only_the_host_comparison(self):
        crowd = ext("anthropic", n=20)
        with self.assertRaisesRegex(S.CapacityDenied, "host local capacity"):
            self.reserve(make_plan(0), rows=crowd)                                    # positive 8: refused
        self.reserve(make_plan(0), rows=crowd, limits=self.TOTAL_ZERO)                # zero: admitted
        with self.assertRaisesRegex(S.CapacityDenied, "provider openai-codex capacity: 1 \\+ 2"):
            self.reserve(make_plan(2, dispatch="d2", worktree="/wt/2", task="t2"),
                         rows=ext("openai-codex", n=1), limits=self.TOTAL_ZERO)       # provider cap still applies

    def test_zero_per_provider_disables_only_the_provider_comparison(self):
        with self.assertRaisesRegex(S.CapacityDenied, "provider openai-codex capacity: 0 \\+ 3"):
            self.reserve(make_plan(3))                                                # positive 2: refused
        busy = ext("devin", n=3)                                                      # 3 busy + 4 members = 7 <= 8
        self.reserve(make_plan(3), rows=busy, limits=self.PROVIDER_ZERO)
        with self.assertRaisesRegex(S.CapacityDenied, "host local capacity: 7 \\+ 3 requested > 8"):
            self.reserve(make_plan(2, dispatch="d2", worktree="/wt/2", task="t2"), rows=busy, limits=self.PROVIDER_ZERO)

    def test_both_zero_admit_six_children_on_one_provider_and_a_crowded_host(self):
        crowd = ext("anthropic", n=30) + ext("devin", n=10) + ext("openai-codex", n=10)
        res = self.reserve(make_plan(6), rows=crowd, limits=NO_COUNT_CAPS)
        self.assertFalse(res["reused"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM members WHERE provider='openai-codex'").fetchone()[0], 6)
        with self.assertRaisesRegex(S.PlanError, "exceed the cap of 6"):
            self.reserve(make_plan(7, dispatch="d2", worktree="/wt/2", task="t2"), limits=NO_COUNT_CAPS)

    def test_both_zero_keep_budget_writer_conflict_and_idempotency(self):
        self.reserve(make_plan(1), limits=NO_COUNT_CAPS, pool=3.0)
        self.assertTrue(self.reserve(make_plan(1), limits=NO_COUNT_CAPS, pool=3.0)["reused"])
        with self.assertRaisesRegex(S.ReservationConflict, "different plan"):
            self.reserve(make_plan(2), limits=NO_COUNT_CAPS, pool=3.0)
        with self.assertRaisesRegex(S.ReservationConflict, "already has open reservation"):
            self.reserve(make_plan(0, dispatch="d2", task="t2"), limits=NO_COUNT_CAPS, pool=3.0)   # same writer worktree
        with self.assertRaisesRegex(S.CapacityDenied, "shared budget: 1.5000 committed \\+ 1.5000 requested > pool 2.9000"):
            self.reserve(make_plan(0, dispatch="d3", worktree="/wt/3", task="t3"), limits=NO_COUNT_CAPS, pool=2.9)
        with self.assertRaisesRegex(S.OccupancyUnknown, "no shared budget pool"):
            self.reserve(make_plan(0, dispatch="d3", worktree="/wt/3", task="t3"), limits=NO_COUNT_CAPS, pool=None)
        with self.assertRaisesRegex(S.ReservationConflict, "another live workload"):
            self.reserve(make_plan(0, dispatch="d4", worktree="/wt/4", task="t4"), limits=NO_COUNT_CAPS,
                         rows=ext("anthropic", dispatch="orca-x", worktree="/wt/4"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)

    def test_both_zero_keep_heavy_cap_and_unverifiable_occupancy_fail_closed(self):
        self.reserve(make_plan(0, dispatch="h1", worktree="/wt/1", task="t1", heavy=True), limits=NO_COUNT_CAPS, heavy=1)
        with self.assertRaisesRegex(S.CapacityDenied, "heavy slots: 2 in use, cap 2"):
            self.reserve(make_plan(0, dispatch="h2", worktree="/wt/2", task="t2", heavy=True), limits=NO_COUNT_CAPS, heavy=1)
        with self.assertRaisesRegex(S.OccupancyUnknown, "heavy-job occupancy is unknown"):
            self.reserve(make_plan(0, dispatch="h3", worktree="/wt/3", task="t3", heavy=True), limits=NO_COUNT_CAPS, heavy=None)
        wrong = [{"identity": "orca:d9", "source": "orca", "dispatch": "d9", "provider": "anthropic",
                  "selector": "anthropic/x", "host": "local", "worktree": None}]
        with self.assertRaisesRegex(S.OccupancyUnknown, "runs on anthropic"):
            self.reserve(make_plan(0, dispatch="d9", worktree="/wt/9", task="t9"), limits=NO_COUNT_CAPS, rows=wrong)

        def boom():
            raise S.OccupancyUnknown("orca unreachable")
        with self.assertRaises(S.OccupancyUnknown):
            S.reserve(self.conn, check(make_plan(0, dispatch="d8", worktree="/wt/8", task="t8")), limits=NO_COUNT_CAPS,
                      observe=boom, pool_usd=100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)

    def test_settlement_still_frees_the_lease_under_zero_caps(self):
        plan = make_plan(1)
        res = self.bound(plan, limits=NO_COUNT_CAPS)
        self.assertTrue(self.settle(res["reservation_id"], evidence(plan))["settled"])
        self.assertEqual(S.open_members(self.conn), [])

    def test_malformed_count_caps_are_refused_not_treated_as_disabled(self):
        for field in ("max_workers_total", "max_workers_per_provider"):
            for bad in (-1, True, False, "8", "0", 1.5, None):
                with self.subTest(field=field, bad=bad), self.assertRaisesRegex(S.PlanError, "must be an integer >= 0"):
                    self.reserve(make_plan(0), limits=dict(LIMITS, **{field: bad}))
            missing = dict(LIMITS)
            del missing[field]
            with self.subTest(field=field, bad="missing"), self.assertRaisesRegex(S.PlanError, "must be an integer >= 0"):
                self.reserve(make_plan(0), limits=missing)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)


class ZeroCapRaceTest(unittest.TestCase):
    """Parallel claims with both count caps disabled: only budget, heavy, and writer rules bound admission."""

    def race(self, make, *, pool=1000, heavy=None, limits=NO_COUNT_CAPS, n=8):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "slots.sqlite")
        S.connect(path).close()
        results, barrier = [], threading.Barrier(n)

        def claim(i):
            conn = S.connect(path)
            plan = check(make(i))
            barrier.wait()
            try:
                S.reserve(conn, plan, limits=limits, observe=observer(), pool_usd=pool, external_heavy=heavy)
                results.append("ok")
            except S.CapacityDenied:
                results.append("denied")
            except S.ReservationConflict:
                results.append("conflict")
            finally:
                conn.close()

        threads = [threading.Thread(target=claim, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results, S.connect(path)

    def test_zero_caps_admit_every_independent_cohort_while_positive_caps_do_not(self):
        def plan(i):
            return make_plan(1, dispatch="d%d" % i, worktree="/wt/%d" % i, task="t%d" % i)
        results, conn = self.race(plan)
        self.assertEqual(results.count("ok"), 8, results)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM members WHERE provider='devin'").fetchone()[0], 8)
        results, _ = self.race(plan, limits=LIMITS)
        self.assertEqual(results.count("ok"), 2, results)

    def test_heavy_cap_is_still_two_under_zero_caps(self):
        def plan(i):
            return make_plan(0, dispatch="h%d" % i, worktree="/wt/%d" % i, task="t%d" % i, heavy=True)
        results, conn = self.race(plan, heavy=0)
        self.assertEqual((results.count("ok"), results.count("denied")), (2, 6), results)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM reservations WHERE heavy=1").fetchone()[0], 2)

    def test_budget_pool_is_still_exact_under_zero_caps(self):
        def plan(i):
            return make_plan(1, dispatch="d%d" % i, worktree="/wt/%d" % i, task="t%d" % i)
        results, conn = self.race(plan, pool=4.6)                    # 1.5 per cohort -> exactly three fit
        self.assertEqual((results.count("ok"), results.count("denied")), (3, 5), results)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 3)

    def test_one_writer_per_worktree_is_still_enforced_under_zero_caps(self):
        def plan(i):
            return make_plan(2, dispatch="d%d" % i, worktree="/wt/same", task="t%d" % i)
        results, conn = self.race(plan)
        self.assertEqual((results.count("ok"), results.count("conflict")), (1, 7), results)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 3)


class BudgetTest(StoreCase):
    def test_worst_case_is_reserved_up_front_and_aggregated_across_cohorts(self):
        plan_a = make_plan(1, dispatch="d1", worktree="/wt/1", task="t1")      # worst case 1.0 + 0.5
        plan_b = make_plan(0, dispatch="d2", worktree="/wt/2", task="t2")
        self.reserve(plan_a, pool=3.0)
        with self.assertRaisesRegex(S.CapacityDenied, "shared budget: 1.5000 committed \\+ 1.5000 requested > pool 2.9000"):
            self.reserve(plan_b, pool=2.9)
        self.reserve(plan_b, pool=3.0)                                           # 1.5 + 1.5 = 3.0 fits exactly

    def test_missing_or_invalid_pool_keeps_fan_out_off(self):
        for pool in (None, 0, -1, float("nan"), True):
            with self.subTest(pool=pool), self.assertRaisesRegex(S.OccupancyUnknown, "no shared budget pool"):
                self.reserve(make_plan(1), pool=pool)

    def test_settlement_frees_the_pool_and_records_actual_spend_and_overshoot(self):
        plan = make_plan(1)
        res = self.bound(plan, pool=1.6)
        out = self.settle(res["reservation_id"], evidence(plan, actual_usd=1.7))
        self.assertTrue(out["settled"])
        self.assertAlmostEqual(out["charged_usd"], 1.7)
        detail = [e for e in S.events(self.conn, res["reservation_id"]) if e["kind"] == "settled"][0]["detail_json"]
        self.assertIn('"overshoot": true', detail)                     # in-flight overshoot beyond the reserved worst case
        self.reserve(make_plan(1, dispatch="d2", worktree="/wt/2", task="t2"), pool=1.6)

    def test_unknown_actual_spend_is_charged_at_worst_case_not_zero(self):
        plan = make_plan(1)
        res = self.bound(plan)
        out = self.settle(res["reservation_id"], evidence(plan))
        self.assertAlmostEqual(out["charged_usd"], 1.5)


class SettlementTest(StoreCase):
    def test_success_releases_every_member_once(self):
        plan = make_plan(2)
        res = self.bound(plan)
        out = self.settle(res["reservation_id"], evidence(plan))
        self.assertTrue(out["settled"] and not out["already"])
        self.assertEqual(S.open_members(self.conn), [])
        self.reserve(make_plan(2, dispatch="d2", worktree="/wt/2", task="t2"))

    def test_failed_child_still_settles_when_producer_and_rows_are_corroborated(self):
        plan = make_plan(2)
        res = self.bound(plan)
        ev = evidence(plan, code=1)
        ev["children"]["C0"]["exit_code"] = 1
        self.assertTrue(self.settle(res["reservation_id"], ev)["settled"])

    def test_cancel_with_missing_child_rows_needs_empty_process_group(self):
        plan = make_plan(2)
        res = self.bound(plan)
        cancelled = evidence(plan, code=-15, results={}, group_empty=False)
        out = self.settle(res["reservation_id"], cancelled)
        self.assertFalse(out["settled"])
        self.assertIn("child C0 has no terminal result row", out["problems"])
        self.assertEqual(len(S.open_members(self.conn)), 3)           # lease retained
        out = self.settle(res["reservation_id"], evidence(plan, code=-15, results={}, group_empty=True))
        self.assertTrue(out["settled"])

    def test_zero_exit_with_missing_child_rows_is_never_accepted(self):
        plan = make_plan(1)
        res = self.bound(plan)
        self.assertFalse(self.settle(res["reservation_id"], evidence(plan, results={}, group_empty=True))["settled"])

    def test_live_producer_is_not_settled_even_with_perfect_evidence(self):
        plan = make_plan(1)
        res = self.bound(plan)
        out = self.settle(res["reservation_id"], evidence(plan), probe=lambda pid: "START")
        self.assertFalse(out["settled"])
        self.assertIn("producer pid 4242 is still running", out["problems"])
        self.assertEqual(self.conn.execute("SELECT state FROM reservations").fetchone()[0], "reconcile")

    def test_reused_pid_with_a_new_start_time_counts_as_exited_but_unreadable_process_state_does_not(self):
        plan = make_plan(1)
        res = self.bound(plan)
        self.assertTrue(self.settle(res["reservation_id"], evidence(plan), probe=lambda pid: "OTHER START")["settled"])
        plan2 = make_plan(1, dispatch="d2", worktree="/wt/2", task="t2")
        res2 = self.bound(plan2, pid=77)

        def broken(pid):
            raise S.SlotError("ps failed")
        out = self.settle(res2["reservation_id"], evidence(plan2, pid=77), probe=broken)
        self.assertIn("producer exit cannot be determined", out["problems"])

    def test_evidence_for_another_pid_or_model_or_agent_or_fallback_is_rejected(self):
        plan = make_plan(1)
        res = self.bound(plan)
        rid = res["reservation_id"]
        cases = {
            "pid": evidence(plan, pid=1),
            "model": evidence(plan, results={"C0": {"exit_code": 0, "agent": "pilot-c0", "resolved_model": "openai-codex/gpt-6-astra", "fallback": False}}),
            "agent": evidence(plan, results={"C0": {"exit_code": 0, "agent": "task", "resolved_model": "openai-codex/gpt-6.1-sol", "fallback": False}}),
            "fallback": evidence(plan, results={"C0": {"exit_code": 0, "agent": "pilot-c0", "resolved_model": "openai-codex/gpt-6.1-sol", "fallback": True}}),
            "parent": evidence(plan, parent_models=["openai-codex/gpt-6.1-sol"]),
            "unplanned": evidence(plan, spawned=["C0", "C9"]),
            "unrecorded": evidence(plan, results={"C0": {"exit_code": 0, "agent": "pilot-c0", "resolved_model": "openai-codex/gpt-6.1-sol", "fallback": False},
                                                  "Z": {"exit_code": 0}}),
            "no-exit": {k: v for k, v in evidence(plan).items() if k != "producer_exit"},
        }
        for name, ev in cases.items():
            with self.subTest(name):
                self.assertFalse(S.settle(self.conn, rid, ev, probe=exited)["settled"], name)
                self.assertEqual(len(S.open_members(self.conn)), 2)

    def test_double_release_is_idempotent_and_does_not_double_free(self):
        plan = make_plan(1)
        res = self.bound(plan)
        first = self.settle(res["reservation_id"], evidence(plan, actual_usd=1.0))
        second = self.settle(res["reservation_id"], evidence(plan, actual_usd=99.0))
        self.assertTrue(first["settled"] and not first["already"])
        self.assertTrue(second["settled"] and second["already"])
        row = self.conn.execute("SELECT actual_usd FROM reservations").fetchone()
        self.assertEqual(row[0], 1.0)
        self.assertEqual([e["kind"] for e in S.events(self.conn, res["reservation_id"])].count("settled"), 1)

    def test_lease_is_not_reused_after_settlement_for_the_same_dispatch(self):
        plan = make_plan(1)
        res = self.bound(plan)
        self.settle(res["reservation_id"], evidence(plan))
        again = self.reserve(plan)                                     # a new reservation, new id, new token
        self.assertFalse(again["reused"])
        self.assertNotEqual(again["reservation_id"], res["reservation_id"])

    def test_timeout_or_unbound_producer_keeps_the_reservation(self):
        plan = make_plan(1)
        res = self.reserve(plan)                                       # never bound to a producer
        out = self.settle(res["reservation_id"], evidence(plan))
        self.assertIn("no producer was bound to the reservation", out["problems"])
        self.assertTrue(S.mark_unsettled(self.conn, res["reservation_id"], "timeout"))
        self.assertEqual(len(S.open_members(self.conn)), 2)

    def test_release_unstarted_needs_the_token_and_no_producer(self):
        plan = make_plan(1)
        res = self.reserve(plan)
        with self.assertRaisesRegex(S.ReservationConflict, "token does not match"):
            S.release_unstarted(self.conn, res["reservation_id"], "wrong")
        S.record_producer(self.conn, res["reservation_id"], 1, "S")
        with self.assertRaisesRegex(S.ReservationConflict, "already has a producer"):
            S.release_unstarted(self.conn, res["reservation_id"], res["token"])
        plan2 = make_plan(1, dispatch="d2", worktree="/wt/2", task="t2")
        res2 = self.reserve(plan2)
        self.assertTrue(S.release_unstarted(self.conn, res2["reservation_id"], res2["token"]))
        self.assertFalse(S.release_unstarted(self.conn, res2["reservation_id"], res2["token"]))

    def test_producer_binding_is_set_once(self):
        res = self.reserve(make_plan(0))
        S.record_producer(self.conn, res["reservation_id"], 10, "A")
        S.record_producer(self.conn, res["reservation_id"], 10, "A")
        with self.assertRaisesRegex(S.ReservationConflict, "another producer"):
            S.record_producer(self.conn, res["reservation_id"], 11, "B")


def orca_row(dispatch, *, verdict="live", outcome="in_progress", terminal="active", model="devin/claude-sonnet-5-5:high",
             activity="working", detail="input_accepted", dispatch_status="dispatched", workspace="ws::/wt/a"):
    return {"dispatchId": dispatch, "terminalState": terminal, "dispatchStatus": dispatch_status,
            "resource": {"worktreeId": workspace},
            "projection": {"provider": {"id": "omp", "model": model} if model is not None else {"id": "omp", "model": None},
                           "host": {"kind": "local", "id": "local"}, "workspace": {"id": workspace},
                           "stage": {"worker": "ready", "dispatch": dispatch_status, "detail": detail, "activity": activity},
                           "outcome": outcome, "liveness": {"verdict": verdict}}}


def pager(pages, total):
    calls = []

    def run(argv):
        calls.append(argv)
        index = argv.index("--cursor") + 1 if "--cursor" in argv else None
        page = pages[0 if index is None else int(argv[index])]
        more = page is not pages[-1]
        return {"ok": True, "result": {"workers": page, "scope": {"source": "all"},
                                       "page": {"limit": 100, "total": total, "hasMore": more,
                                                "nextCursor": str(pages.index(page) + 1) if more else None}}}
    run.calls = calls
    return run


class ObservationTest(unittest.TestCase):
    def test_live_worker_with_retained_terminal_still_occupies_in_its_own_provider(self):
        row = orca_row("d1", terminal="retained", model="openai-codex/gpt-6.1-sol:high")
        state, observed = S.classify_orca_worker(row, CFG, {})
        self.assertEqual((state, observed["provider"], observed["identity"]), ("occupying", "openai-codex", "orca:d1"))

    def test_launch_alias_is_resolved_through_role_and_never_becomes_provider_omp(self):
        _, observed = S.classify_orca_worker(orca_row("d1", model="@implement"), CFG, {})
        self.assertEqual(observed["provider"], "devin")

    def test_null_model_needs_exact_corroboration_else_fail_closed(self):
        row = orca_row("d1", model=None, terminal="retained")
        with self.assertRaisesRegex(S.OccupancyUnknown, "no resolvable model/provider"):
            S.classify_orca_worker(row, CFG, {})
        _, observed = S.classify_orca_worker(row, CFG, {"d1": "anthropic/claude-sonnet-5-5:high"})
        self.assertEqual(observed["provider"], "anthropic")

    def test_unresolvable_alias_and_unverifiable_unsettled_rows_fail_closed(self):
        with self.assertRaises(S.OccupancyUnknown):
            S.classify_orca_worker(orca_row("d1", model="@nope"), CFG, {})
        with self.assertRaisesRegex(S.OccupancyUnknown, "unverifiable liveness"):
            S.classify_orca_worker(orca_row("d1", verdict="unverifiable", outcome="in_progress", terminal="retained"), CFG, {})

    def test_exited_and_settled_rows_do_not_occupy_and_idle_live_rows_are_reported(self):
        self.assertEqual(S.classify_orca_worker(orca_row("d1", verdict="exited", outcome="failed", terminal="released"), CFG, {})[0], "settled")
        self.assertEqual(S.classify_orca_worker(orca_row("d1", verdict="unverifiable", outcome="succeeded", terminal=None,
                                                         detail="settled", dispatch_status="completed"), CFG, {})[0], "settled")
        state, _ = S.classify_orca_worker(orca_row("d1", outcome="succeeded", terminal="retained", activity="done",
                                                   detail="settled", dispatch_status="completed"), CFG, {})
        self.assertEqual(state, "idle")

    def test_every_page_is_read_and_totals_must_match(self):
        pages = [[orca_row("a%d" % i, verdict="exited", outcome="succeeded", terminal="released") for i in range(2)],
                 [orca_row("b0")], ]
        run = pager(pages, total=3)
        rows, meta = S.collect_orca(CFG, run_json=run, orca="orca")
        self.assertEqual(len(run.calls), 2)
        self.assertEqual([r["dispatch"] for r in rows], ["b0"])
        self.assertEqual(meta["enumerated"], 3)
        with self.assertRaisesRegex(S.OccupancyUnknown, "enumerated 3 of 5"):
            S.collect_orca(CFG, run_json=pager(pages, total=5), orca="orca")

    def test_unscoped_or_unpaged_orca_answers_fail_closed(self):
        run = pager([[]], total=0)
        bad = lambda argv: dict(run(argv), result=dict(run(argv)["result"], scope={"source": "bound"}))
        with self.assertRaisesRegex(S.OccupancyUnknown, "every Run"):
            S.collect_orca(CFG, run_json=bad, orca="orca")
        with self.assertRaisesRegex(S.OccupancyUnknown, "unpaged shape"):
            S.collect_orca(CFG, run_json=lambda argv: {"ok": True, "result": {"workers": []}}, orca="orca")

    def test_conductor_queue_or_malformed_running_rows_fail_closed(self):
        ok = S.collect_conductor(run_json=lambda argv: {"running": [{"id": "T1", "provider": "devin", "model": "devin/x"}], "queued": []}, conductor="c")
        self.assertEqual(ok[0]["identity"], "conductor:T1")
        for body in ({"running": [], "queued": [{"id": "T2"}]}, {"running": [{"id": "T1"}], "queued": []}, {}):
            with self.subTest(body=body), self.assertRaises(S.OccupancyUnknown):
                S.collect_conductor(run_json=lambda argv, b=body: b, conductor="c")

    def test_external_input_failures_are_occupancy_unknown(self):
        def failing(argv):
            raise S.OccupancyUnknown("orca down")
        with self.assertRaises(S.OccupancyUnknown):
            S.make_observer(CFG, run_json=failing, orca="o", conductor="c")()


class LeaseVisibilityTest(StoreCase):
    def test_leases_appear_as_occupancy_for_other_coordinators(self):
        self.reserve(make_plan(1))
        rows = S.leased_rows(self.conn)
        self.assertEqual(sorted(r["provider"] for r in rows), ["devin", "openai-codex"])
        self.assertTrue(all(r["identity"].startswith("lease:") for r in rows))


if __name__ == "__main__":
    unittest.main()
