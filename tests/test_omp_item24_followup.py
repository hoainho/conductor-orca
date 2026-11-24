"""Item 24 second send-back: inventory evidence, usage accounting, persistence/lifecycle, sequential phases, task routing.

Everything here is offline: synthetic rows, isolated SQLite stores, disposable processes owned by the test and (for the
native cases) real omp 19.1.0 against a loopback mock provider. No paid provider, no live Orca mutation.
"""
import copy
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from conductor_orca import omp_pilot as P
from conductor_orca import omp_slots as S
from conductor_orca import picker
from tests import test_omp_slots as T
from tests.test_omp_pilot import FAKE_OMP, load_exercise, real_omp_19_1
from tests.test_omp_slots import CFG, NOW, collect, orca_row, pager

INC = "structured:session-1"


def corroboration(dispatch="a", selector="anthropic/claude-sonnet-5-5:high", incarnation=INC, source="execution_host",
                  observed_at_ms=NOW * 1000 - 1000):
    return {"dispatch": dispatch, "selector": selector, "incarnation": incarnation, "source": source,
            "observed_at_ms": observed_at_ms}


def alias_row(dispatch="a", incarnation=INC, **kw):
    row = orca_row(dispatch, model=kw.pop("model", "@implement"), **kw)
    if incarnation is not None:
        row["resource"]["endpointIncarnation"] = incarnation
    return row


class SettledStatusIsNotProcessExitTest(unittest.TestCase):
    """R2/R3/R7: a settled dispatch cannot clear occupancy; only independent exit/release evidence does."""

    def settled(self, **kw):
        return orca_row("d1", verdict="unverifiable", outcome="succeeded", detail="settled", dispatch_status="completed", **kw)

    def test_settled_assignment_with_unverifiable_liveness_and_a_retained_terminal_is_unknown(self):
        for terminal in ("retained", None, "release_pending", "release_unknown", "reclaimable"):
            with self.subTest(terminal=terminal), self.assertRaisesRegex(S.OccupancyUnknown, "unverifiable liveness"):
                S.classify_orca_worker(self.settled(terminal=terminal), {})

    def test_independent_release_or_exit_evidence_does_clear_occupancy(self):
        self.assertEqual(S.classify_orca_worker(self.settled(terminal="released"), {})[0], "settled")
        exited = orca_row("d1", verdict="exited", outcome="failed", terminal="released")
        self.assertEqual(S.classify_orca_worker(exited, {})[0], "settled")

    def test_a_settled_dispatch_whose_terminal_is_still_active_keeps_occupying(self):
        state, observed = S.classify_orca_worker(self.settled(terminal="active"), {})
        self.assertEqual((state, observed["provider"]), ("occupying", "devin"))

    def test_an_unknown_row_makes_the_whole_inventory_unknown(self):
        run = pager([[orca_row("ok", verdict="exited", outcome="succeeded", terminal="released"),
                      self.settled(terminal="retained")]], total=2)
        with self.assertRaisesRegex(S.OccupancyUnknown, "unverifiable liveness"):
            collect(run)


class MutableAliasIsNotHistoricalIdentityTest(unittest.TestCase):
    def test_collect_never_resolves_a_role_alias_through_current_config(self):
        self.assertNotIn("allow_alias", S.collect_orca.__code__.co_varnames)
        with self.assertRaisesRegex(S.OccupancyUnknown, "not proof of its provider"):
            collect(pager([[alias_row()]], total=1))

    def test_pick_refuses_an_aliased_live_worker_instead_of_attributing_it(self):
        served = pager([[alias_row()]], total=1)
        real = S.collect_orca
        with mock.patch.object(picker, "_run_json", return_value={"running": [], "queued": []}), \
                mock.patch.object(S, "collect_orca", lambda cfg, **kw: real(cfg, run_json=served, orca="orca", now=NOW, **kw)):
            with self.assertRaisesRegex(picker.NoChoiceError, "occupancy is unknown.*not proof of its provider"):
                picker.live_inputs(CFG)

    def test_pick_still_counts_a_live_worker_that_states_an_exact_model(self):
        served = pager([[orca_row("a", model="openai-codex/gpt-6.1-sol:high")]], total=1)
        real = S.collect_orca
        with mock.patch.object(picker, "_run_json", return_value={"running": [], "queued": []}), \
                mock.patch.object(S, "collect_orca", lambda cfg, **kw: real(cfg, run_json=served, orca="orca", now=NOW, **kw)), \
                mock.patch.object(S, "db_path", lambda: "/nonexistent/none.sqlite"):
            _, workers, _ = picker.live_inputs(CFG)
        self.assertEqual([w["provider"] for w in workers], ["openai-codex"])


class CorroborationBindingTest(unittest.TestCase):
    """A positive result from corroboration binds dispatch, selector, execution incarnation, source and freshness."""

    def run_with(self, claim, row=None):
        return collect(pager([[row or alias_row()]], total=1), corroborated={"a": claim} if claim is not None else {})

    def test_a_bound_fresh_corroboration_yields_the_corroborated_provider_and_is_recorded(self):
        rows, _ = self.run_with(corroboration())
        self.assertEqual((rows[0]["provider"], rows[0]["selector"]), ("anthropic", "anthropic/claude-sonnet-5-5:high"))
        self.assertEqual(rows[0]["corroboration"]["incarnation"], INC)
        self.assertEqual(rows[0]["corroboration"]["source"], "execution_host")

    def test_every_missing_or_unbound_part_stays_unknown(self):
        cases = {
            "bare selector string": "anthropic/claude-sonnet-5-5:high",
            "other incarnation": corroboration(incarnation="structured:other"),
            "no incarnation": {k: v for k, v in corroboration().items() if k != "incarnation"},
            "no source": corroboration(source=""),
            "stale": corroboration(observed_at_ms=NOW * 1000 - 10 * 60 * 1000),
            "future": corroboration(observed_at_ms=NOW * 1000 + 10 * 60 * 1000),
            "no timestamp": {k: v for k, v in corroboration().items() if k != "observed_at_ms"},
            "bool timestamp": corroboration(observed_at_ms=True),
            "other dispatch": corroboration(dispatch="b"),
            "alias selector": corroboration(selector="@implement"),
            "extra field": dict(corroboration(), note="x"),
        }
        for label, claim in cases.items():
            with self.subTest(label), self.assertRaises(S.OccupancyUnknown):
                self.run_with(claim)

    def test_a_row_without_its_own_incarnation_cannot_be_bound(self):
        with self.assertRaisesRegex(S.OccupancyUnknown, "incarnation"):
            self.run_with(corroboration(), row=alias_row(incarnation=None))

    def test_an_exact_live_model_conflicting_with_the_corroboration_is_unknown(self):
        row = alias_row(model="devin/claude-sonnet-5-5:high")
        with self.assertRaisesRegex(S.OccupancyUnknown, "corroboration says"):
            self.run_with(corroboration(), row=row)

    def test_cli_corroboration_is_structured_json(self):
        parsed = P._corroborations([json.dumps(corroboration())])
        self.assertEqual(parsed["a"]["incarnation"], INC)
        for bad in ("a=anthropic/claude-sonnet-5-5:high", "{not json", json.dumps([1]),
                    json.dumps(corroboration(source=""))):
            with self.subTest(bad=bad), self.assertRaises(S.PlanError):
                P._corroborations([bad])
        with self.assertRaisesRegex(S.PlanError, "twice"):
            P._corroborations([json.dumps(corroboration()), json.dumps(corroboration())])


class DistinctActorsCountIndependentlyTest(T.StoreCase):
    def test_outer_actor_and_producer_on_different_providers_are_both_counted(self):
        plan = T.make_plan(0)                                                   # producer: devin
        outer = T.outer_row(provider="openai-codex")                            # verified enclosing actor: another provider
        self.reserve(plan, rows=[outer], limits=dict(T.LIMITS, max_workers_total=2))
        with self.assertRaises(S.CapacityDenied):                               # outer + producer = 2 > total cap 1
            self.reserve(T.make_plan(0, dispatch="d-2", worktree="/wt/b", task="t2"), rows=[T.outer_row("d-2", "openai-codex", "/wt/b")],
                         limits=dict(T.LIMITS, max_workers_total=1))
        events = S.events(self.conn, self.conn.execute("SELECT id FROM reservations").fetchone()[0])
        topology = json.loads(events[0]["detail_json"])["topology"]
        self.assertEqual(topology["enclosing_actor"]["provider"], "openai-codex")

    def test_each_actor_is_counted_against_its_own_provider(self):
        plan = T.make_plan(0)                                                   # producer: devin
        limits = dict(T.LIMITS, max_workers_per_provider=1, max_workers_total=0)
        self.reserve(plan, rows=[T.outer_row(provider="openai-codex")], limits=limits)    # codex outer + devin producer fit
        with self.assertRaisesRegex(S.CapacityDenied, "provider devin capacity: 2 \\+ 1"):   # the first cohort's devin producer lease + this one
            self.reserve(T.make_plan(0, dispatch="d-2", worktree="/wt/b", task="t2"),
                         rows=[T.outer_row("d-2", "openai-codex", "/wt/b")] + T.ext("devin", n=1), limits=limits)

    def test_an_enclosing_actor_is_still_verified_against_the_reserved_workspace(self):
        with self.assertRaisesRegex(S.OccupancyUnknown, "enclosing actor"):
            self.reserve(T.make_plan(0), rows=[T.outer_row(provider="openai-codex", worktree="/elsewhere")])


class InventoryDiagnosticTest(unittest.TestCase):
    """Visibility (what this caller's CLI view shows) is not all-Run inventory success; both are reported apart."""

    def served(self, source, workers, total=None):
        base = pager([workers], total=len(workers) if total is None else total)

        def call(argv):
            if "worker-list" in argv and "--run" not in argv:
                return {"ok": True, "result": {"workers": workers[:1], "scope": {"source": source},
                                               "page": {"limit": 1, "total": 7, "hasMore": True, "nextCursor": "x"}}}
            return base(argv)
        return call

    def test_all_scope_visibility_is_not_a_bound_proof_and_inventory_is_reported_separately(self):
        report = S.inventory_diagnostic(CFG, run_json=self.served("all", [orca_row("a", model="openai-codex/gpt-6.1-sol:high")]),
                                        orca="orca", now=NOW)
        self.assertEqual(report["visibility"]["scope_source"], "all")
        self.assertFalse(report["visibility"]["bound_view_proven"])
        self.assertTrue(report["inventory"]["complete"])
        self.assertEqual((report["inventory"]["runs"], report["inventory"]["occupying"]), (1, 1))

    def test_bound_scope_is_the_only_bound_proof(self):
        report = S.inventory_diagnostic(CFG, run_json=self.served("bound", [orca_row("a", model="openai-codex/gpt-6.1-sol:high")]),
                                        orca="orca", now=NOW)
        self.assertTrue(report["visibility"]["bound_view_proven"])
        self.assertTrue(report["inventory"]["complete"])

    def test_incomplete_inventory_names_its_reason_and_never_borrows_visibility_as_success(self):
        report = S.inventory_diagnostic(CFG, run_json=self.served("bound", [alias_row()]), orca="orca", now=NOW)
        self.assertTrue(report["visibility"]["bound_view_proven"])
        self.assertFalse(report["inventory"]["complete"])
        self.assertIn("not proof of its provider", report["inventory"]["reason"])
        self.assertNotIn("occupying", report["inventory"])

    def test_unreachable_orca_reports_unknown_visibility_and_inventory(self):
        def down(argv):
            raise S.OccupancyUnknown("orca unreachable")
        report = S.inventory_diagnostic(CFG, run_json=down, orca="orca", now=NOW)
        self.assertIsNone(report["visibility"]["scope_source"])
        self.assertFalse(report["visibility"]["bound_view_proven"])
        self.assertFalse(report["inventory"]["complete"])


class PersistedStateIsValidatedOnEveryReadTest(T.StoreCase):
    TAMPER = {
        "producer is a list": "UPDATE reservations SET producer_json='[]'",
        "producer has no start": "UPDATE reservations SET producer_json='{\"pid\": 5}'",
        "child provider changed": "UPDATE members SET provider='anthropic' WHERE member_id='C0'",
        "child provider changed and settled": "UPDATE members SET provider='anthropic', state='settled' WHERE member_id='C0'",
        "child role changed": "UPDATE members SET role='review' WHERE member_id='C0'",
        "child selector changed": "UPDATE members SET selector='devin/other:high', provider='devin' WHERE member_id='C0'",
        "child agent changed": "UPDATE members SET agent='pilot-zzz' WHERE member_id='C0'",
        "kind changed": "UPDATE members SET kind='parent' WHERE member_id='C0'",
        "parent settled early": "UPDATE members SET state='settled' WHERE member_id='parent'",
        "extra member": "INSERT INTO members VALUES((SELECT id FROM reservations), 'GHOST', 'child', 'verify', 'openai-codex/gpt-6.1-sol:high', 'openai-codex', 'pilot-g', 'reserved')",
        "bad token hash": "UPDATE reservations SET token_hash='x'",
        "worst case differs from plan": "UPDATE reservations SET worst_case_usd=0.01",
        "heavy differs from plan": "UPDATE reservations SET heavy=1",
        "cohort key differs": "UPDATE reservations SET cohort_key='local|other|/wt/a'",
    }

    def tampered(self, sql):
        plan = T.make_plan(1)
        res = self.bound(plan)
        self.conn.execute(sql)
        return plan, res

    def test_reserve_settle_open_members_and_leased_rows_all_refuse_a_tampered_cohort(self):
        for label, sql in self.TAMPER.items():
            with self.subTest(label):
                self.setUp()
                plan, res = self.tampered(sql)
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                    self.reserve(T.make_plan(0, dispatch="d2", worktree="/wt/2", task="t2"))
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                    self.settle(res["reservation_id"], T.evidence(plan))
                self.assertEqual(self.conn.execute("SELECT state FROM reservations").fetchone()[0], "reserved")
                self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE kind='settled'").fetchone()[0], 0)
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                    S.open_members(self.conn)
                with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
                    S.leased_rows(self.conn)

    def test_recovery_writes_also_refuse_a_tampered_cohort(self):
        plan, res = self.tampered(self.TAMPER["child provider changed and settled"])
        with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
            S.mark_unsettled(self.conn, res["reservation_id"], "x")
        with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
            S.record_producer(self.conn, res["reservation_id"], 4242, "START")
        with self.assertRaisesRegex(S.OccupancyUnknown, "malformed"):
            S.release_unstarted(self.conn, res["reservation_id"], "tok")

    def test_an_untampered_reconcile_cohort_still_validates_and_settles(self):
        plan = T.make_plan(2)
        res = self.bound(plan)
        S.mark_unsettled(self.conn, res["reservation_id"], "timeout")
        self.assertEqual(len(S.open_members(self.conn)), 3)
        self.assertTrue(self.settle(res["reservation_id"], T.evidence(plan))["settled"])


class ProcessGroupCleanupTest(unittest.TestCase):
    """R6, with disposable processes owned by this test. No signal is sent to any pre-existing worker group."""

    HELPER = ("import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)")

    def leader_with_leaked_helper(self):
        code = ("import subprocess,sys; p=subprocess.Popen([sys.executable,'-c',%r]); print(p.pid, flush=True)" % self.HELPER)
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True)
        helper = int(proc.stdout.readline())
        proc.wait()
        self.addCleanup(self.reap, proc.pid, helper)
        return proc, helper

    @staticmethod
    def reap(pgid, helper):
        try:
            os.killpg(pgid, signal.SIGKILL)       # the disposable group of this test only
        except (ProcessLookupError, PermissionError):
            pass

    def test_a_surviving_member_after_the_leader_exited_is_escalated_and_verified_empty(self):
        proc, helper = self.leader_with_leaked_helper()
        self.assertFalse(P._group_empty(proc.pid))                        # the helper outlived its leader
        with mock.patch.object(P, "KILL_GRACE_S", 1):
            self.assertIs(P._kill_group(proc.pid, proc), True)
        self.assertIs(P._group_empty(proc.pid), True)

    def test_an_unobservable_group_is_never_signalled_and_reports_unknown(self):
        proc, helper = self.leader_with_leaked_helper()
        sent = []

        def killpg(pgid, sig):
            sent.append(sig)
            raise PermissionError(1, "not permitted")
        with mock.patch.object(P.os, "killpg", killpg), mock.patch.object(P, "KILL_GRACE_S", 1):
            self.assertIsNone(P._group_empty(proc.pid))
            self.assertIsNone(P._kill_group(proc.pid, proc))
        self.assertEqual(sent, [0, 0])                                     # only existence probes; no TERM/KILL

    def test_a_group_that_is_not_the_launched_producers_is_never_signalled(self):
        proc, _ = self.leader_with_leaked_helper()
        with mock.patch.object(P.os, "killpg", side_effect=AssertionError("signalled")):
            self.assertIsNone(P._kill_group(proc.pid + 1, proc))
            self.assertIsNone(P._kill_group(os.getpgrp(), mock.Mock(pid=os.getpgrp())))


class RunnerGroupLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.worktree = os.path.join(self.dir, "wt")
        os.makedirs(self.worktree)
        self.conn = S.connect(os.path.join(self.dir, "slots.sqlite"))
        self.addCleanup(self.conn.close)
        self.fixture_dir = os.path.join(self.dir, "agent")
        os.makedirs(self.fixture_dir)
        with open(os.path.join(self.fixture_dir, "models.yml"), "w") as f:
            f.write("providers:\n" + "".join("  %s:\n    baseUrl: http://127.0.0.1:9/v1\n" % p for p in ("devin", "openai-codex")))
        self.plan = T.check(T.make_plan(2, worktree=self.worktree))
        self.leak = os.path.join(self.dir, "leak.pid")
        env = {"OMP": FAKE_OMP, "FAKE_OMP_ARGV": os.path.join(self.dir, "argv.json"), "FAKE_OMP_CHILDREN": "C0,C1",
               "FAKE_OMP_MODE": "leak", "FAKE_OMP_LEAK_PID": self.leak, "FAKE_OMP_ENVLOG": os.path.join(self.dir, "env.log")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.kill_leaked)

    def kill_leaked(self):
        if os.path.exists(self.leak):
            try:
                os.kill(int(open(self.leak).read()), signal.SIGKILL)       # the fake producer's own disposable helper
            except (ProcessLookupError, ValueError, PermissionError):
                pass

    def run_it(self, **kw):
        return P.run_pilot(self.plan, conn=self.conn, run_dir=os.path.join(self.dir, "run"), prompt="go", limits=T.LIMITS,
                           pool_usd=100, observe=T.observer(), preflight=False, fixture_agent_dir=self.fixture_dir, **kw)

    def test_a_helper_that_outlives_a_clean_producer_is_terminated_then_the_cohort_settles(self):
        with mock.patch.object(P, "KILL_GRACE_S", 1):
            report = self.run_it()
        self.assertEqual(report["evidence"]["group_cleanup"], "terminated")
        self.assertIs(report["evidence"]["group_empty"], True)
        self.assertTrue(report["settlement"]["settled"], report["settlement"])
        self.assertEqual(S.open_members(self.conn), [])

    def test_an_unverifiable_group_keeps_the_slot_and_sends_no_signal(self):
        with mock.patch.object(P, "_group_empty", return_value=None), mock.patch.object(P.os, "killpg", side_effect=AssertionError("signalled")):
            report = self.run_it()
        self.assertEqual(report["evidence"]["group_cleanup"], "unverified")
        self.assertIsNone(report["evidence"]["group_empty"])
        self.assertFalse(report["settlement"]["settled"])
        self.assertEqual(len(S.open_members(self.conn)), 3)

    def test_the_fixture_configuration_is_the_one_the_producer_actually_launches_with(self):
        with mock.patch.dict(os.environ, {"PI_CODING_AGENT_DIR": "/somewhere/else"}), mock.patch.object(P, "KILL_GRACE_S", 1):
            self.run_it()
        launched = [json.loads(line)["agent_dir"] for line in open(os.path.join(self.dir, "env.log"))]
        self.assertEqual(launched, [os.path.realpath(self.fixture_dir)])

    def test_preflight_runs_under_the_same_fixture_configuration(self):
        with mock.patch.object(P, "KILL_GRACE_S", 1):
            P.run_pilot(self.plan, conn=self.conn, run_dir=os.path.join(self.dir, "run"), prompt="go", limits=T.LIMITS, pool_usd=100,
                        observe=T.observer(), preflight=True, fixture_agent_dir=self.fixture_dir)
        launched = [json.loads(line)["agent_dir"] for line in open(os.path.join(self.dir, "env.log"))]
        self.assertTrue(launched and set(launched) == {os.path.realpath(self.fixture_dir)}, launched)

    def test_paid_mode_stays_blocked_for_a_non_loopback_or_unreadable_fixture_configuration(self):
        with open(os.path.join(self.fixture_dir, "models.yml"), "w") as f:
            f.write("providers:\n  devin:\n    baseUrl: https://api.example.com/v1\n  openai-codex:\n    baseUrl: http://127.0.0.1:9/v1\n")
        with self.assertRaisesRegex(P.PaidBlocked, "not proven loopback"):
            self.run_it()
        os.remove(os.path.join(self.fixture_dir, "models.yml"))
        with self.assertRaises(P.PaidBlocked):
            self.run_it()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)


class UsageAccountingTest(unittest.TestCase):
    """R5: stream totals and catalog estimates are not whole-tree actuals; every gap is named."""

    def setUp(self):
        self.plan = T.check(T.make_plan(2))
        usage = {"input": 100, "output": 10, "cacheRead": 0, "cacheWrite": 0, "cost": {"total": 0.25}}
        self.parsed = {"parent": [{"usage": dict(usage, cost=dict(usage["cost"]))}], "agent_ended": True,
                       "bad_lines": 0, "duplicates": [],
                       "results": {c: {"exitCode": 0, "agent": "pilot-c%d" % i, "requests": 2,
                                       "usage": dict(usage, cost=dict(usage["cost"]))} for i, c in enumerate(("C0", "C1"))}}
        self.spawned = [{"ev": "spawn_allowed", "spawnKey": "C0"}, {"ev": "spawn_allowed", "spawnKey": "C1"}]

    def endpoint(self, **kw):
        base = {"requests": 5, "auxiliary": 0, "aborted": 0, "duplicates": 0, "bad_lines": 0, "undelivered": 0,
                "input_tokens": 500, "output_tokens": 50, "by_model": {"m": 5}, "source": "loopback endpoint log", "sha256": "0" * 64}
        base.update(kw)
        return base

    def build(self, endpoint=None, parsed=None):
        return P.build_evidence(self.plan, parsed or self.parsed, self.spawned, {"pid": 1, "code": 0}, True, 1.0, endpoint=endpoint)

    def test_without_independent_endpoint_evidence_the_whole_tree_is_unknown_and_nothing_is_charged_as_actual(self):
        ev = self.build()
        acct = ev["accounting"]
        self.assertEqual(acct["whole_tree"]["status"], "unknown")
        self.assertFalse(acct["complete"])
        self.assertIsNone(ev["actual_usd"])
        self.assertEqual(acct["stream"]["requests"], 5)
        self.assertAlmostEqual(acct["catalog_estimate_usd"], 0.75)
        self.assertIn("auxiliary", " ".join(acct["partial_reasons"]))
        self.assertIn("aborted", " ".join(acct["partial_reasons"]))
        self.assertIn("outer", " ".join(acct["excluded_scope"]))

    def test_matching_endpoint_evidence_makes_the_whole_tree_complete_but_never_an_actual(self):
        ev = self.build(endpoint=self.endpoint(input_tokens=300, output_tokens=30))
        acct = ev["accounting"]
        self.assertEqual(acct["whole_tree"]["status"], "complete")
        self.assertTrue(acct["complete"], acct["partial_reasons"])
        self.assertEqual(acct["token_reconciliation"]["status"], "matched")
        self.assertIsNone(ev["actual_usd"])                                  # catalog estimate is not a bill
        self.assertAlmostEqual(acct["catalog_estimate_usd"], 0.75)
        self.assertEqual((acct["whole_tree"]["requests"], acct["whole_tree"]["unattributed_requests"]), (5, 0))
        self.assertIn("outer", " ".join(acct["excluded_scope"]))        # whole tree is never whole deliverable

    def test_more_endpoint_requests_than_the_stream_attributes_is_partial_with_the_auxiliary_reason(self):
        ev = self.build(endpoint=self.endpoint(requests=23, auxiliary=18, input_tokens=2300, output_tokens=230))
        acct = ev["accounting"]
        self.assertEqual(acct["whole_tree"]["status"], "complete")        # the endpoint saw and served every request...
        self.assertFalse(acct["complete"])                                 # ...but their cost is not in the stream
        self.assertIsNone(ev["actual_usd"])
        self.assertEqual(acct["whole_tree"]["unattributed_requests"], 18)
        reasons = " ".join(acct["partial_reasons"])
        self.assertIn("23 endpoint requests", reasons)
        self.assertIn("5 stream-attributed", reasons)
        self.assertIn("18 tool-less auxiliary", reasons)
        self.assertEqual(acct["whole_tree"]["input_tokens"], 2300)
        self.assertEqual(acct["stream"]["tokens"]["input"], 300)       # stream totals stay separate from the endpoint totals

    def test_fewer_endpoint_requests_than_the_stream_claims_is_a_conflict_not_complete(self):
        ev = self.build(endpoint=self.endpoint(requests=3))
        self.assertEqual(ev["accounting"]["whole_tree"]["status"], "partial")
        self.assertIn("fewer", " ".join(ev["accounting"]["partial_reasons"]))
        self.assertIsNone(ev["actual_usd"])

    def test_aborted_duplicate_torn_and_undelivered_endpoint_evidence_make_the_whole_tree_partial(self):
        for field, needle in (("aborted", "aborted"), ("duplicates", "duplicate"), ("bad_lines", "unparseable"),
                              ("undelivered", "undelivered")):
            with self.subTest(field):
                ev = self.build(endpoint=self.endpoint(**{field: 2}))
                self.assertEqual(ev["accounting"]["whole_tree"]["status"], "partial")
                self.assertIn(needle, " ".join(ev["accounting"]["whole_tree"]["reasons"]))
                self.assertIsNone(ev["actual_usd"])

    def test_duplicate_child_terminal_results_are_never_summed_or_hidden(self):
        parsed = dict(self.parsed, duplicates=["C0"])
        ev = self.build(endpoint=self.endpoint(), parsed=parsed)
        self.assertFalse(ev["accounting"]["complete"])
        self.assertIsNone(ev["actual_usd"])
        self.assertIn("duplicate terminal result for child ['C0']", " ".join(ev["accounting"]["partial_reasons"]))

    def test_parse_stream_keeps_the_first_terminal_row_and_names_the_duplicate(self):
        path = os.path.join(tempfile.mkdtemp(), "stream.jsonl")
        rows = [{"id": "C0", "exitCode": 0, "usage": {"cost": {"total": 0.1}}}]
        again = [{"id": "C0", "exitCode": 0, "usage": {"cost": {"total": 9.0}}}]
        with open(path, "w") as f:
            for batch in (rows, again):
                f.write(json.dumps({"type": "tool_execution_end", "toolName": "task", "result": {"details": {"results": batch}}}) + "\n")
        parsed = P.parse_stream(path)
        self.assertEqual(parsed["duplicates"], ["C0"])
        self.assertAlmostEqual(parsed["results"]["C0"]["usage"]["cost"]["total"], 0.1)

    def test_endpoint_summary_counts_auxiliary_aborted_undelivered_duplicate_and_torn_lines_from_the_log(self):
        path = os.path.join(tempfile.mkdtemp(), "requests.jsonl")
        row = {"model": "m", "prompt_tokens": 100, "completion_tokens": 10}
        lines = [dict(row, seq=1, tools=["read"]), dict(row, seq=2, tools=[]), dict(row, seq=3, tools=[]),
                 dict(row, seq=3, tools=[]), dict(row, seq=4, tools=[])]
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(x) for x in lines) + "\n{torn\n")
        with open(path + ".delivery", "w") as f:
            f.write("".join(json.dumps(x) + "\n" for x in ({"seq": 1, "delivered": True}, {"seq": 2, "delivered": True},
                                                           {"seq": 3, "delivered": False})))
        summary = P.endpoint_summary(path)
        self.assertEqual((summary["requests"], summary["auxiliary"], summary["aborted"], summary["undelivered"]), (4, 3, 1, 1))
        self.assertEqual((summary["duplicates"], summary["bad_lines"]), (1, 1))
        self.assertEqual((summary["input_tokens"], summary["output_tokens"]), (200, 20))   # only delivered requests carry usage
        self.assertEqual(len(summary["sha256"]), 64)
        later = P.endpoint_summary(path, offset=os.path.getsize(path))
        self.assertEqual(later["requests"], 0)


@unittest.skipUnless(real_omp_19_1(), "needs the installed omp 19.1.0 (offline mock provider only; no network model)")
class NativeWholeTreeAccountingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ex = load_exercise()

    def test_endpoint_requests_are_compared_against_the_stream_for_the_ok_fixture(self):
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        report, plan, conn, log_path, root, _ = self.ex.run_scenario("ok", work)
        with open(log_path) as f:
            logged = [json.loads(line) for line in f]
        acct = report["evidence"]["accounting"]
        whole = acct["whole_tree"]
        self.assertEqual(whole["requests"], len(logged))                         # observed endpoint requests, not the stream
        self.assertGreater(len(logged), acct["stream"]["requests"])              # the stream saw only a subset
        self.assertEqual(whole["auxiliary"], sum(1 for r in logged if not r["tools"]))
        self.assertEqual(whole["unattributed_requests"], len(logged) - acct["stream"]["requests"])
        self.assertFalse(acct["complete"])
        self.assertIsNone(report["evidence"]["actual_usd"])
        self.assertIn("tool-less auxiliary", " ".join(acct["partial_reasons"]))
        with open(log_path + ".delivery") as f:
            delivered = {d["seq"]: d["delivered"] for d in map(json.loads, f)}
        self.assertEqual(whole["input_tokens"], sum(r["prompt_tokens"] for r in logged if delivered.get(r["seq"]) is True))
        self.assertEqual(acct["whole_tree"]["source"], "loopback endpoint log")
        self.assertTrue(report["settlement"]["settled"], report["settlement"])   # spend charged at the reserved worst case
        row = conn.execute("SELECT actual_usd, charged_usd, worst_case_usd FROM reservations").fetchone()
        self.assertIsNone(row["actual_usd"])                                      # no billing evidence: never an actual
        self.assertEqual(row["charged_usd"], row["worst_case_usd"])


def writer(i, agent=None, write=("work/shared",), selector="devin/claude-sonnet-5-5:high"):
    return {"id": "C%d" % i, "agent": agent or "pilot-w%d" % i, "role": "implement", "selector": selector,
            "scope": ["fixture/f%d.txt" % i], "write": list(write)}


def phase_plan(children, worktree="/wt/a", **over):
    return T.make_plan(children=children, worktree=worktree, **over)


class PhaseValidationTest(unittest.TestCase):
    """Overlapping write scopes are admitted only across parent-scheduled sequential phases of the same task."""

    def check_all(self, plans):
        return P.validate_phases([T.check(p) for p in plans])

    def test_the_same_path_may_be_owned_by_different_phases_but_never_twice_inside_one(self):
        self.check_all([phase_plan([writer(0, "pilot-w0")]), phase_plan([writer(1, "pilot-w0")])])
        with self.assertRaisesRegex(S.PlanError, "overlap"):
            T.check(phase_plan([writer(0), writer(1)]))

    def test_phases_must_describe_one_task_one_worktree_one_enclosing_dispatch(self):
        base = phase_plan([writer(0, "pilot-w0")])
        for label, other in (("worktree", phase_plan([writer(1, "pilot-w0")], worktree="/wt/b")),
                             ("task", phase_plan([writer(1, "pilot-w0")], task="t2")),
                             ("dispatch", phase_plan([writer(1, "pilot-w0")], dispatch="d-other"))):
            with self.subTest(label), self.assertRaisesRegex(S.PlanError, "same %s" % label):
                self.check_all([base, other])

    def test_child_ids_stay_unique_and_the_task_still_has_at_most_six_children(self):
        with self.assertRaisesRegex(S.PlanError, "child id C0 repeats"):
            self.check_all([phase_plan([writer(0, "pilot-w0")]), phase_plan([writer(0, "pilot-w0")])])
        with self.assertRaisesRegex(S.PlanError, "7 children across phases exceed the cap of 6"):
            self.check_all([phase_plan([writer(i, "pilot-w%d" % i, write=("work/a%d" % i,)) for i in range(4)]),
                            phase_plan([writer(i, "pilot-w%d" % i, write=("work/b%d" % i,)) for i in range(4, 7)])])

    def test_phase_count_and_cumulative_worst_case_are_bounded(self):
        many = [phase_plan([writer(i, "pilot-w0")]) for i in range(P.MAX_PHASES + 1)]
        with self.assertRaisesRegex(S.PlanError, "phases"):
            self.check_all(many)
        pricey = [phase_plan([writer(i, "pilot-w0")], budget={"max_cost_usd": 6, "overshoot_usd": 0, "max_requests_per_child": 5,
                                                              "max_runtime_ms_per_child": 60000, "max_parent_time_s": 60}) for i in range(2)]
        with self.assertRaisesRegex(S.PlanError, "cumulative worst case"):
            self.check_all(pricey)
        with self.assertRaisesRegex(S.PlanError, "at least one phase"):
            P.validate_phases([])


class SequentialPhaseRunnerTest(unittest.TestCase):
    """Fake producer: the runner must prove phase N is settled and the worktree unowned before phase N+1 may write."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.worktree = os.path.realpath(os.path.join(self.dir, "wt"))
        os.makedirs(self.worktree)
        self.conn = S.connect(os.path.join(self.dir, "slots.sqlite"))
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

    def run_it(self, after_phase=None, **kw):
        return P.run_phases(self.plans, conn=self.conn, run_dir=os.path.join(self.dir, "run"), prompt="go", limits=T.LIMITS,
                            pool_usd=100, observe=T.observer(), preflight=False, fixture_agent_dir=self.fixture_dir,
                            after_phase=after_phase, **kw)

    def test_phase_two_starts_only_after_phase_one_settled_and_the_parent_hook_ran(self):
        seen = []

        def after(index, report):
            seen.append((index, [r[0] for r in self.conn.execute("SELECT state FROM reservations ORDER BY created_at")],
                         S.open_members(self.conn)))
            os.environ["FAKE_OMP_CHILDREN"] = "C1"
            return True
        out = self.run_it(after)
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "settled"])
        self.assertTrue(out["completed"])
        self.assertEqual(seen[0][1:], (["settled"], []))               # at hook time: nothing open, one settled row
        rows = self.conn.execute("SELECT created_at, updated_at, state FROM reservations ORDER BY created_at").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertLessEqual(rows[0]["updated_at"], rows[1]["created_at"])     # settled before the next reservation existed
        self.assertEqual({r["state"] for r in rows}, {"settled"})
        self.assertEqual([p["report"]["evidence"]["spawned"] for p in out["phases"]], [["C0"], ["C1"]])

    def test_a_parent_hook_that_stops_the_sequence_leaves_later_phases_unrun(self):
        out = self.run_it(lambda index, report: False)
        self.assertEqual([p["status"] for p in out["phases"]], ["settled", "not_run"])
        self.assertFalse(out["completed"])
        self.assertIn("stopped by the parent", out["phases"][1]["reason"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)

    def test_an_unsettled_phase_blocks_every_later_phase(self):
        os.environ["FAKE_OMP_MODE"] = "sleep"
        with mock.patch.object(P, "KILL_GRACE_S", 2):
            out = self.run_it(lambda index, report: self.fail("hook must not run for an unsettled phase"), wait_s=0.5)
        self.assertEqual([p["status"] for p in out["phases"]], ["unsettled", "not_run"])
        self.assertIn("previous phase is not settled", out["phases"][1]["reason"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)
        self.assertEqual(len(S.open_members(self.conn)), 2)

    def test_a_foreign_claim_on_the_worktree_is_refused_during_the_hook_and_the_sequence_still_completes(self):
        refused = []

        def after(index, report):
            os.environ["FAKE_OMP_CHILDREN"] = "C1"
            try:
                S.reserve(self.conn, T.check(T.make_plan(0, worktree=self.worktree, dispatch="foreign", task="other")),
                          limits=T.LIMITS, observe=T.observer(), pool_usd=100)
            except S.ReservationConflict as exc:
                refused.append(str(exc))
            return True
        out = self.run_it(after)
        self.assertEqual(len(refused), 2)                  # the hook runs after each of the two phases, owned both times
        self.assertTrue(out["completed"], out)


class EightIndependentTasksRoutingTest(T.StoreCase):
    """Cheap offline routing check: eight task IDs/worktrees/dispatches never share attribution. Not eight real chats."""

    def test_each_outcome_settles_only_its_own_task_and_is_never_attributed_to_another(self):
        count = 8
        plans = [T.make_plan(i % 3, dispatch="d%d" % i, worktree="/wt/%d" % i, task="t%d" % i) for i in range(count)]
        ids = {}
        for i, plan in enumerate(plans):
            res = self.bound(plan, pid=5000 + i, limits=T.NO_COUNT_CAPS)
            ids[i] = res["reservation_id"]
        self.assertEqual(len(set(ids.values())), count)
        for i in (3, 0, 7, 5, 1, 6, 2, 4):                                       # arbitrary completion order
            other = (i + 1) % count
            wrong = self.settle(ids[i], T.evidence(plans[other], pid=5000 + other, actual_usd=99.0))
            self.assertFalse(wrong["settled"], "task %d accepted task %d's evidence" % (i, other))
            right = self.settle(ids[i], T.evidence(plans[i], pid=5000 + i, **T.verified(0.1 * (i + 1))))
            self.assertTrue(right["settled"], right)
            charged = {r["task_id"]: r["charged_usd"] for r in self.conn.execute("SELECT task_id, charged_usd FROM reservations WHERE state='settled'")}
            self.assertAlmostEqual(charged["t%d" % i], 0.1 * (i + 1))
        self.assertEqual(S.open_members(self.conn), [])
        for i in range(count):
            events = S.events(self.conn, ids[i])
            settled = [json.loads(e["detail_json"]) for e in events if e["kind"] == "settled"]
            self.assertEqual(len(settled), 1)
            self.assertAlmostEqual(settled[0]["charged_usd"], 0.1 * (i + 1))
            self.assertEqual(settled[0]["producer_exit"]["pid"], 5000 + i)
            reserved = json.loads(events[0]["detail_json"])["members"]
            self.assertEqual(reserved, ["parent"] + ["C%d" % k for k in range(i % 3)])
            rejected = [e for e in events if e["kind"] == "reconcile_required"]
            self.assertEqual(len(rejected), 1)                                  # only the one wrong-evidence attempt aimed at it
        total = sum(r[0] for r in self.conn.execute("SELECT charged_usd FROM reservations"))
        self.assertAlmostEqual(total, sum(0.1 * (i + 1) for i in range(count)))
        self.assertAlmostEqual(sum(r[0] for r in self.conn.execute("SELECT actual_usd FROM reservations")), total)    # verified: actual == charge


@unittest.skipUnless(real_omp_19_1(), "needs the installed omp 19.1.0 (offline mock provider only; no network model)")
class NativeSequentialOverlapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ex = load_exercise()

    def test_two_writers_with_overlapping_ownership_land_one_after_the_other_with_a_parent_commit_between(self):
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        writers = [{"id": "C1", "agent": "pilot-w1", "role": "implement", "selector": "mockp/mock-a:high",
                    "scope": ["fixture/alpha.txt"], "write": ["work/shared.txt"]},
                   {"id": "C2", "agent": "pilot-w1", "role": "implement", "selector": "mockp/mock-a:high",
                    "scope": ["fixture/alpha.txt"], "write": ["work/shared.txt"]}]
        scripts = {"C1": [{"name": "write", "args": {"path": "work/shared.txt", "content": "first\n"}}],
                   "C2": [{"name": "write", "args": {"path": "work/shared.txt", "content": "second\n"}}]}
        observed = []

        def parent_checks(index, report, root):
            with open(os.path.join(root, "work/shared.txt")) as f:
                observed.append(f.read())                                     # parent-run acceptance after the child phase
            self.ex.git("add", "-A", cwd=root)
            self.ex.git("commit", "-q", "-m", "phase %d integrated by the parent" % index, cwd=root)
            return True
        out = self.ex.run_phased_scenario(work, [[writers[0]], [writers[1]]], scripts, after_phase=parent_checks)
        self.assertTrue(out["result"]["completed"], out["result"])
        self.assertEqual(observed, ["first\n", "second\n"])
        with open(os.path.join(out["root"], "work/shared.txt")) as f:
            self.assertEqual(f.read(), "second\n")
        log = subprocess.run(["git", "log", "--format=%s"], cwd=out["root"], capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(log, ["phase 1 integrated by the parent", "phase 0 integrated by the parent", "synthetic fixture"])
        events = {}
        for index in (0, 1):
            with open(os.path.join(work, "run", "phase-%d" % index, "guard-events.jsonl")) as f:
                events[index] = [json.loads(line) for line in f]
            allowed = [e for e in events[index] if e["ev"] == "write_allowed"]
            self.assertEqual([(e["agent"], e["path"]) for e in allowed], [("C%d" % (index + 1), "work/shared.txt")])
        rows = out["conn"].execute("SELECT created_at, updated_at FROM reservations ORDER BY created_at").fetchall()
        self.assertLessEqual(rows[0]["updated_at"], rows[1]["created_at"])


if __name__ == "__main__":
    unittest.main()
