"""Inventory identity, coverage and historical-release reduction over the installed full worker-list/worker-show shapes."""
import json
import os

from tests.fleet import Fleet, released, retained, row

WILD = "b7852dab::/Users/x/wild-crown"


def stale(i, handle, incarnation, state="succeeded"):
    """A historical follow-up dispatch of an old terminal: no resource, liveness unverifiable (harvested shape)."""
    out = row(i, terminal=handle, state=state, liveness="unverifiable", terminal_state="retained", incarnation=incarnation)
    out.update(resource=None, _show={"dispatch": {"completedAt": "2026-11-16T11:47:48.910Z", "status": "completed", "capabilityRevokedAt": "2026-11-16T11:47:48.910Z",
                                                  "processIncarnation": incarnation, "assigneeHandle": handle}})
    out["projection"]["resource"] = {"state": "absent", "reason": "not_materialized"}
    return out


def released_member(i, handle, incarnation, completed="2026-11-16 12:04:42", origin=None):
    out = released(i, terminal=handle, incarnation=incarnation)
    out["resource"].update(releaseCompletedAt=completed, originDispatchId=origin or "ctx_%03d" % i)
    out["_show"] = {"dispatch": {"status": "completed"}}
    return out


class InventoryTest(Fleet):
    def inv(self):
        got = self.admit("inventory")
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        return json.loads(got.stdout)

    def test_same_handle_replacement_incarnations_are_distinct_seats_but_followups_share_one(self):
        self.rows(row(1, terminal="structworker_h", incarnation="structured:one"), row(2, terminal="structworker_h", incarnation="structured:one"),
                  retained(3, terminal="structworker_h", incarnation="structured:two", liveness="live"))
        got = self.inv()
        self.assertEqual(len(got["live"]), 2, got)
        self.assertEqual(sorted(len(s["dispatches"]) for s in got["live"]), [1, 2])
        self.assertEqual(got["total"], 2)

    def test_owner_retained_planner_stays_counted_after_its_task_settled(self):
        planner = retained(1, liveness="live", ownership="user_owned")
        self.rows(planner)
        got = self.inv()
        self.assertEqual((got["total"], got["live"][0]["state"], got["live"][0]["ownership"]), (1, "succeeded", ["user_owned"]))

    def test_six_historical_shapes_reduce_only_on_exact_release_of_the_same_incarnation(self):
        inc = lambda n: "%s@@%08x:aaaa-%d" % (WILD, n, n)
        rows = []
        for n in range(6):                                           # six reducible groups: released sibling + stale follow-up
            rows += [released_member(10 + 2 * n, "term_h%d" % n, inc(n), origin="ctx_%03d" % (11 + 2 * n)), stale(11 + 2 * n, "term_h%d" % n, inc(n))]
        self.rows(*rows)
        got = self.inv()
        self.assertEqual((got["total"], len(got["coverage"]["reconciled_release"])), (0, 6), got)
        self.assertEqual(got["uncertain"], [])

    def test_reduction_is_refused_for_conflicts_and_missing_observations(self):
        rows = []
        # A: stale follow-up of a DIFFERENT incarnation than the release
        rows += [released_member(10, "term_a", "inc-a1", origin="ctx_011"), stale(11, "term_a", "inc-a2")]
        # B: release timestamp earlier than the stale member's completion
        rows += [released_member(20, "term_b", "inc-b", completed="2026-11-16 11:00:00", origin="ctx_021"), stale(21, "term_b", "inc-b")]
        # C: a member of the same incarnation still owned (contrary evidence)
        c_owned = retained(32, terminal="term_c", incarnation="inc-c", liveness="unverifiable")
        c_owned["resource"]["endpointIncarnation"] = "inc-c"
        rows += [released_member(30, "term_c", "inc-c", origin="ctx_031"), stale(31, "term_c", "inc-c"), c_owned]
        # D: release_unknown seat and a legacy no-release control: stale follow-up with no sibling release at all
        unknown = row(40, terminal="term_d", liveness="unverifiable", terminal_state="release_unknown", state="succeeded", release="unknown")
        rows += [unknown, stale(41, "term_e", "inc-e")]
        # E: stale member whose full show is missing the completion timestamp
        no_ts = stale(51, "term_f", "inc-f")
        no_ts["_show"]["dispatch"]["completedAt"] = None
        rows += [released_member(50, "term_f", "inc-f", origin="ctx_051"), no_ts]
        self.rows(*rows)
        got = self.inv()
        self.assertEqual(got["coverage"]["reconciled_release"], [], got["coverage"])
        keys = {s["handle"] for s in got["uncertain"]}
        self.assertTrue({"term_a", "term_b", "term_c", "term_d", "term_e", "term_f"} <= keys, keys)

    def test_no_bulk_acknowledgement_of_reconciled_or_live_seats(self):
        self.rows(released_member(10, "term_x", "inc-x", origin="ctx_011"), stale(11, "term_x", "inc-x"), row(1))
        got = self.admit("ack-uncertain", "--reason", "all", "--key", "term_x@inc-x", "structworker_001@structured:001")
        self.assertEqual(got.returncode, 2, got.stdout)


class CoverageProofTest(Fleet):
    def refused(self, code="coverage_unproven"):
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (4, code), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_bound_caller_unions_every_listed_run_and_declares_the_gap(self):
        self.state.update(scope="bound", bound_run="run_a", page_size=2, runs=[{"id": "run_a"}, {"id": "run_b"}, {"id": "run_unbound"}])
        self.rows(*[row(i, run="run_a") for i in range(1, 3)], *[row(i, run="run_b") for i in range(3, 6)], row(6, run="run_unbound"))
        got = self.dispatch()
        self.assertEqual(got.returncode, 0, got.stdout)
        receipt = self.receipt(got)
        self.assertEqual((receipt["coverage"]["scope"], receipt["coverage"]["runs"], receipt["capacity"]["total"]), ("per-run-union", 3, 6))
        self.assertIn("cannot be proven absent", receipt["coverage"]["gap"])

    def test_bound_caller_with_unlisted_bound_run_or_wrong_per_run_scope_is_refused(self):
        self.state.update(scope="bound", bound_run="run_zzz")
        self.rows(row(1, run="run_a"))
        self.refused()
        self.state.update(bound_run="run_a", wrong_run_scope=True)
        self.write()
        self.refused()

    def test_partial_hosts_foreign_warnings_count_drift_and_concise_rows_are_never_green(self):
        self.rows(*[row(i) for i in range(1, 4)])
        for tweak in ({"partial_hosts": True}, {"warnings": ["worker observations are stale"]}, {"page_size": 2, "total_drift": 1}):
            with self.subTest(tweak=tweak):
                self.state.update(tweak)
                self.write()
                self.refused()
                for key in tweak:
                    self.state.pop(key)
                self.write()
        self.rows(dict(row(1), projection=None))                    # presentation row without projection.liveness
        self.refused()


class DuplicateIdentityTest(Fleet):
    def test_one_dispatch_reported_under_two_runs_is_refused_not_deduplicated(self):
        self.state.update(scope="bound", bound_run="run_a")
        first, clone = row(1, run="run_a"), row(1, run="run_b")      # same dispatchId, two Runs: identity conflict
        self.rows(first, clone)
        got = self.dispatch()
        receipt = self.receipt(got)
        self.assertEqual((got.returncode, receipt["code"]), (4, "coverage_unproven"), got.stdout)
        self.assertIn("two Runs", receipt["error"])
        self.assertEqual(self.starts(), [])
