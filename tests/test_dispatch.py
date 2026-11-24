import json
import os
import subprocess
import threading
import unittest

from tests.fleet import DECLARED, REAL_SPEC, ROOT, Fleet, jdump, jload, put, released, retained, row, slurp


class AdmissionCountTest(Fleet):
    def test_third_same_provider_seat_is_admitted_with_per_provider_zero_incl_retained_planner(self):
        self.rows(row(1, provider="devin"), retained(2, provider="devin", liveness="live"))
        got = self.dispatch()
        receipt = self.receipt(got)
        self.assertEqual((got.returncode, receipt["verdict"]), (0, "launched"), got.stdout + got.stderr)
        self.assertEqual(receipt["capacity"]["total"], 2)
        self.assertEqual(len(self.starts()), 1)

    def test_orca_launch_argv_and_stdin_are_exactly_the_validated_spec(self):
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:/tmp/repo", "--item", "24")
        receipt = self.receipt(got)
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        call = self.starts()[0]
        argv = call["argv"]
        for pair in (["--agent", "omp"], ["--model", "@implement"], ["--spec-file", "-"], ["--setup", "skip"],
                     ["--worktree", "new-child"], ["--repo", "path:/tmp/repo"], ["--item", "24"],
                     ["--environment", "local"]):
            self.assertEqual(argv[argv.index(pair[0]) + 1], pair[1], argv)
        self.assertNotIn("--task", argv)
        original = slurp(REAL_SPEC)
        self.assertTrue(call["stdin"].startswith(original))
        self.assertIn(DECLARED, call["stdin"])
        self.assertEqual(call["stdin"].count("conductor-heavy-rule: v1"), 1)
        import hashlib
        self.assertEqual(receipt["spec_sha256"], hashlib.sha256(call["stdin"].encode()).hexdigest())

    def test_positive_provider_cap_is_unchanged_for_attributed_seats(self):
        self.set_limits(8, 2)
        self.rows(row(1, provider="devin"), row(2, provider="devin"))
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "per_provider_capacity"), got.stdout)
        self.assertEqual(self.starts(), [])
        self.rows(row(1, provider="devin"), row(2, provider="anthropic"))
        self.assertEqual(self.dispatch().returncode, 0)

    def test_positive_provider_cap_refuses_when_seats_cannot_be_attributed(self):
        self.set_limits(8, 2)
        self.rows(row(1), row(2))                       # live shape: agent=omp/@role, no provider
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "per_provider_attribution_unavailable"))
        self.assertEqual(self.starts(), [])

    def test_total_eight_counts_retained_and_denies_at_eight(self):
        seven = [row(i) for i in range(1, 6)] + [retained(6, liveness="live"), retained(7, liveness="live")]
        self.rows(*seven)
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["capacity"]["total"]), (0, 7), got.stdout)
        self.rows(*seven, row(8))                             # eight listed seats; drop the first launch's lease
        os.remove(os.path.join(self.state_dir, "leases.json"))
        other = os.path.join(self.root, "other.md")
        put(other, slurp(REAL_SPEC) + "\nanother scope\n")
        got = self.dispatch(spec=other)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "at_total_capacity"))
        self.assertIn("8/8", self.receipt(got)["error"])
        self.assertEqual(len(self.starts()), 1)

    def test_follow_up_dispatches_on_one_terminal_count_once(self):
        shared = [row(i, terminal="structworker_shared") for i in range(1, 5)]
        self.rows(*shared, *[row(i) for i in range(10, 16)])      # 4 dispatches / 1 terminal + 6 = 7 seats
        got = self.dispatch()
        self.assertEqual(got.returncode, 0, got.stdout)
        self.assertEqual(self.receipt(got)["capacity"]["total"], 7)
        self.rows(*shared, *[row(i) for i in range(10, 17)])      # 8 seats
        self.assertEqual(self.dispatch().returncode, 3)

    def test_released_exited_rows_are_not_counted_but_uncertain_ones_are_until_acknowledged(self):
        gone = [released(i) for i in range(20, 40)]
        unknown = [row(i, liveness="unverifiable", terminal_state="retained", state="succeeded") for i in range(1, 9)]
        self.rows(*gone, *unknown)
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "at_total_capacity"))
        inventory = json.loads(self.admit("inventory").stdout)
        self.assertEqual(len(inventory["uncertain"]), 8)
        keys = [item["key"] for item in inventory["uncertain"]]
        ack = self.admit("ack-uncertain", "--reason", "owner checked: processes gone", "--key", *keys)
        self.assertEqual(ack.returncode, 0, ack.stdout + ack.stderr)
        self.assertEqual(self.dispatch().returncode, 0)

    def test_live_row_cannot_be_acknowledged_away(self):
        self.rows(row(1))
        got = self.admit("ack-uncertain", "--reason", "x", "--key", "structworker_001")
        self.assertEqual(got.returncode, 2, got.stdout)

    def test_rows_without_terminal_and_settled_do_not_hold_a_seat_but_unsettled_ones_do(self):
        context_only = [{"dispatchId": "ctx_c%d" % i, "taskId": "t", "state": "succeeded", "liveness": "unverifiable",
                         "workspace": "w", "host": "local", "attention": ["unverifiable"], "_run": "run_a"} for i in range(10)]
        self.rows(*context_only)
        self.assertEqual(self.dispatch().returncode, 0)
        pending = dict(context_only[0], dispatchId="ctx_p", state="queued")
        self.rows(*context_only, *[dict(pending, dispatchId="ctx_p%d" % i) for i in range(8)])
        self.assertEqual(self.dispatch().returncode, 3)


class CoverageTest(Fleet):
    def test_every_run_page_and_bound_scope_is_collected_explicitly(self):
        self.state.update(scope="bound", bound_run="run_a", page_size=2)
        self.rows(*[row(i, run="run_a") for i in range(1, 4)], *[row(i, run="run_b") for i in range(4, 9)])
        got = self.dispatch()
        receipt = self.receipt(got)
        self.assertEqual((got.returncode, receipt["code"]), (3, "at_total_capacity"), got.stdout)
        listed = [c["argv"] for c in self.calls("worker-list")]
        self.assertTrue(any("--run" in a and a[a.index("--run") + 1] == "run_b" for a in listed), listed)
        self.assertTrue(any("--cursor" in a for a in listed))
        self.assertTrue(all(a[a.index("--environment") + 1] == "local" for a in listed))
        self.assertEqual(self.starts(), [])

    def test_page_error_or_malformed_page_means_coverage_unproven_and_no_launch(self):
        self.state.update(page_size=2)
        self.rows(*[row(i) for i in range(1, 6)])
        for mode in ("error", "garbage"):
            with self.subTest(mode=mode):
                self.state["fail"] = {"worker-list": mode}
                self.write()
                got = self.dispatch()
                self.assertEqual((got.returncode, self.receipt(got)["code"]), (4, "coverage_unproven"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_run_enumeration_error_is_coverage_unproven(self):
        self.state.update(scope="bound", bound_run="run_a", page_size=1, fail={"run-list": "error"})
        self.rows(row(1))
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (4, "coverage_unproven"))

    def test_live_conductor_rows_count_toward_the_same_total(self):
        self.status["running"] = [{"id": "c%d" % i, "provider": "devin"} for i in range(8)]
        self.write()
        self.assertEqual(self.dispatch().returncode, 3)


class RaceAndReceiptTest(Fleet):
    def test_two_simultaneous_launches_at_the_last_seat_admit_exactly_one(self):
        self.rows(*[row(i) for i in range(1, 8)])
        self.state["start"] = {"mode": "ok", "delay": 0.8}
        self.write()
        results = []

        def go(tag):
            spec = os.path.join(self.root, "spec-%s.md" % tag)
            put(spec, slurp(REAL_SPEC) + "\nvariant %s\n" % tag)
            results.append(self.dispatch(spec=spec))

        threads = [threading.Thread(target=go, args=(t,)) for t in "ab"]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(r.returncode for r in results), [0, 3], [r.stdout for r in results])
        self.assertEqual(len(self.starts()), 1)

    def test_admission_lock_is_finite_and_busy_is_structured(self):
        from conductor_orca import admit
        holder = admit.AdmissionLock(self.state_dir)
        holder.acquire(2)
        self.addCleanup(holder.release)
        got = self.dispatch("implement", "--lock-wait", "0.2")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (75, "admission_busy"))
        self.assertEqual(self.starts(), [])

    def test_accepted_but_not_yet_visible_worker_holds_its_seat(self):
        self.rows(*[row(i) for i in range(1, 7)])
        self.state["start"] = {"mode": "ok", "hide": True}
        self.write()
        self.assertEqual(self.dispatch().returncode, 0)             # seat 7 accepted, not listed yet
        other = os.path.join(self.root, "other.md")
        put(other, slurp(REAL_SPEC) + "\nsecond scope\n")
        self.assertEqual(self.dispatch(spec=other).returncode, 0)   # seat 8, still not listed
        third = os.path.join(self.root, "third.md")
        put(third, slurp(REAL_SPEC) + "\nthird scope\n")
        got = self.dispatch(spec=third)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "at_total_capacity"), got.stdout)
        self.assertEqual(self.receipt(got)["capacity"]["leases"], 2)
        self.state = jload(self.fake_state)                                      # the fake recorded the hidden rows
        self.state["rows"] = self.state["pending_rows"] + self.state["rows"]     # both become visible: no double count
        self.state["pending_rows"] = []
        self.write()
        inv = json.loads(self.admit("inventory").stdout)
        self.assertEqual(inv["total"], 8)
        self.assertEqual(inv["leases"], [item for item in inv["leases"] if item["state"] == "started"])

    def test_ambiguous_start_never_produces_another_worker_and_reconciles_explicitly(self):
        self.state["start"] = {"mode": "ambiguous"}
        self.write()
        first = self.dispatch()
        receipt = self.receipt(first)
        self.assertEqual((first.returncode, receipt["code"]), (5, "start_outcome_unknown"), first.stdout)
        self.assertEqual(len(self.starts()), 1)
        self.state["start"] = {"mode": "ok"}
        self.write()
        again = self.dispatch()
        self.assertEqual((again.returncode, self.receipt(again)["code"]), (5, "ambiguous_hold"), again.stdout)
        self.assertEqual(len(self.starts()), 1)
        lease = receipt["lease"]
        bad = self.admit("reconcile", lease, "--resolution", "not_started")
        self.assertEqual(bad.returncode, 2)                     # a reason is mandatory
        done = self.admit("reconcile", lease, "--resolution", "not_started", "--reason", "request-show absent, no row")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.dispatch().returncode, 0)
        self.assertEqual(len(self.starts()), 2)

    def test_unobserved_turn_start_is_accepted_not_ambiguous(self):
        self.state["start"] = {"mode": "unobserved"}
        self.write()
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["verdict"]), (0, "launched"))

    def test_definite_non_start_releases_the_seat_and_allows_retry(self):
        for mode, code in (("unsent", "start_not_sent"), ("failed_clean", "start_failed")):
            with self.subTest(mode=mode):
                self.state["start"] = {"mode": mode}
                self.write()
                got = self.dispatch()
                self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, code), got.stdout)
        self.state["start"] = {"mode": "ok"}
        self.write()
        self.assertEqual(self.dispatch().returncode, 0)

    def test_same_scope_is_not_dispatched_twice_while_the_first_is_live(self):
        self.assertEqual(self.dispatch().returncode, 0)
        again = self.dispatch()
        self.assertEqual((again.returncode, self.receipt(again)["code"]), (3, "duplicate_scope"), again.stdout)
        self.assertEqual(len(self.starts()), 1)

    def test_live_worker_in_the_same_worktree_and_role_blocks_a_second(self):
        self.rows(row(1, workspace="id1::/tmp/wt-a"))
        got = self.dispatch("implement", "--worktree", "path:/tmp/wt-a")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "duplicate_scope"))
        self.assertEqual(self.dispatch("implement", "--worktree", "path:/tmp/wt-b").returncode, 0)


class EligibilityTest(Fleet):
    def test_unknown_profile_unapproved_role_and_review_without_actual_model_are_refused(self):
        self.assertEqual(self.dispatch(profile="nope").returncode, 2)
        self.assertEqual(self.dispatch("chore").returncode, 2)
        got = self.dispatch("review")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "no_eligible_target"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_same_vendor_review_is_refused_and_independent_one_launches(self):
        same = self.dispatch("review", "--against", "anthropic/claude-sonnet-5-5:high")
        self.assertEqual(same.returncode, 2, same.stdout)
        self.assertIn("same model vendor", self.receipt(same)["error"])
        self.assertEqual(self.starts(), [])
        omp = jload(self.omp_config)
        omp["modelRoles"]["review"] = "devin/gpt-6-2-sol:high"
        jdump(omp, self.omp_config)
        self.assertEqual(self.dispatch("review", "--against", "anthropic/claude-sonnet-5-5:high").returncode, 0)

    def test_provider_role_policy_block_and_quota_each_deny_for_their_own_reason(self):
        providers = jload(os.path.join(self.policy, "providers.json"))
        providers["providers"]["devin"]["allowed_roles"].remove("debug")      # not a role the profile needs: policy-check passes
        jdump(providers, os.path.join(self.policy, "providers.json"))
        got = self.dispatch("debug")
        self.assertEqual(got.returncode, 2)
        self.assertIn("allowed_roles excludes debug", self.receipt(got)["error"])
        providers["providers"]["devin"]["allowed_roles"].remove("implement")      # a needed role: policy-check itself refuses
        jdump(providers, os.path.join(self.policy, "providers.json"))
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "policy_invalid"))
        providers["providers"]["devin"]["allowed_roles"] += ["implement", "debug"]
        jdump(providers, os.path.join(self.policy, "providers.json"))
        self.status["blocked"] = [{"provider": "devin", "expired": False}]
        self.write()
        got = self.dispatch()
        self.assertEqual(got.returncode, 2)
        self.assertIn("provider is blocked by conductor status", self.receipt(got)["error"])
        self.status["blocked"] = []
        self.usage["reports"][0]["limits"][0]["amount"]["remainingFraction"] = 0
        self.write()
        got = self.dispatch()
        self.assertEqual(got.returncode, 2)
        self.assertIn("provider quota is exhausted", self.receipt(got)["error"])
        self.assertEqual(self.starts(), [])

    def test_role_target_must_itself_be_eligible_not_only_some_fallback(self):
        # the OMP role resolves to devin; with devin blocked a passing fallback elsewhere must not green-light @implement
        omp = jload(self.omp_config)
        omp["retry"] = {"fallbackChains": {"devin/*": ["anthropic/claude-sonnet-5-5:high"]}}
        jdump(omp, self.omp_config)
        self.status["blocked"] = [{"provider": "devin", "expired": False}]
        self.write()
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "role_target_ineligible"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_enabled_fallback_walk_must_also_be_eligible(self):
        omp = jload(self.omp_config)
        omp["retry"] = {"modelFallback": True, "fallbackChains": {"devin/*": ["openai-codex/gpt-6.1-sol:high"]}}
        jdump(omp, self.omp_config)
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "role_target_ineligible"), got.stdout)

    def test_zero_is_exact_integer_only(self):
        for bad in (False, 0.0, None, "0"):
            with self.subTest(bad=bad):
                self.set_limits(8, bad)
                got = self.dispatch()
                self.assertEqual(got.returncode, 2, got.stdout)
                self.assertEqual(self.receipt(got)["code"], "policy_invalid")


class ShapeAndBudgetTest(Fleet):
    launched = 0

    def refused(self, got, code):
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, code), got.stdout + got.stderr)
        self.assertEqual(len(self.starts()), self.launched)

    def launch_ok(self, *args, **kw):
        got = self.dispatch(*args, **kw)
        self.assertEqual(got.returncode, 0, got.stdout)
        self.launched += 1

    def test_existing_task_terminal_reuse_and_unmanaged_setup_shapes_are_refused(self):
        for extra in (["--task", "task_1"], ["--terminal", "term_1"], ["--retry-of", "ctx_1"], ["--deps", "[]"],
                      ["--parent", "task_1"], ["--setup", "run"], ["--setup", "inherit"], ["--agent", "claude"],
                      ["--model", "claude-opus"], ["--on", "other"], ["--environment", "remote"], ["--spec", "text"],
                      ["--retry-request", "00000000-0000-4000-8000-000000000000"]):
            with self.subTest(extra=extra):
                self.refused(self.dispatch("implement", *extra), "shape_unsupported")

    def test_unknown_flags_are_refused_not_forwarded(self):
        got = self.dispatch("implement", "--surprise", "1")
        self.assertEqual(got.returncode, 2)
        self.assertEqual(self.starts(), [])

    def test_spec_must_be_a_regular_markdown_or_yaml_file(self):
        for name in ("spec.txt", "missing.md"):
            with self.subTest(name=name):
                path = os.path.join(self.root, name)
                if name == "spec.txt":
                    put(path, "x")
                self.refused(self.dispatch(spec=path), "shape_unsupported")

    def test_budget_declaration_must_exist_and_match_flags(self):
        self.refused(self.dispatch(budget=()), "budget_missing")
        self.refused(self.dispatch(budget=("--budget-usd", "5")), "budget_malformed")
        put(self.spec, "\n" + DECLARED + "\n", "a")
        self.launch_ok(budget=())                                                  # declared in the file itself
        self.refused(self.dispatch(budget=("--budget-usd", "4", "--budget-time", "35m")), "budget_conflict")

    def test_excess_non_finite_duplicate_and_malformed_budgets_are_structured_refusals(self):
        cases = [("--budget-usd", "15.01", "--budget-time", "35m"), ("--budget-usd", "0", "--budget-time", "35m"),
                 ("--budget-usd", "nan", "--budget-time", "35m"), ("--budget-usd", "inf", "--budget-time", "35m"),
                 ("--budget-usd", "-1", "--budget-time", "35m"), ("--budget-usd", "1e3", "--budget-time", "35m"),
                 ("--budget-usd", "5", "--budget-time", "121m"), ("--budget-usd", "5", "--budget-time", "0m"),
                 ("--budget-usd", "5", "--budget-time", "2 hours")]
        for case in cases:
            with self.subTest(case=case):
                got = self.dispatch(budget=case)
                self.assertEqual(got.returncode, 2, got.stdout)
                self.assertTrue(self.receipt(got)["code"].startswith("budget_"))
        for body in (DECLARED + "\n" + DECLARED + "\n", "conductor-budget: max_cost_usd=5\n",
                     "conductor-budget: max_cost_usd=inf max_time=35m\n", "conductor-budget: max_cost_usd=99 max_time=35m\n"):
            with self.subTest(body=body):
                put(self.spec, slurp(REAL_SPEC) + "\n" + body)
                got = self.dispatch(budget=())
                self.assertEqual(got.returncode, 2, got.stdout)
        self.assertEqual(self.starts(), [])

    def test_tighter_ceiling_override_only(self):
        self.refused(self.dispatch("implement", "--max-cost-usd", "4"), "budget_over_ceiling")
        self.launch_ok("implement", "--max-cost-usd", "5", "--max-time", "35m")
        self.refused(self.dispatch("implement", "--max-cost-usd", "20"), "budget_malformed")

    def test_yaml_task_spec_is_checked_and_duplicates_or_bad_yaml_are_refused(self):
        spec = os.path.join(self.root, "task.yaml")
        text = slurp(os.path.join(ROOT, "tests", "fixtures", "task-spec.yaml"))
        put(spec, text)
        got = self.dispatch("implement", spec=spec, budget=())
        self.assertEqual(got.returncode, 0, got.stdout)
        sent = self.starts()[-1]["stdin"]
        self.assertTrue(sent.startswith(text))
        self.assertIn("# conductor-heavy-rule: v1", sent)
        for name, body in (("dup.yaml", text + "budget:\n  max_cost_usd: 99\n  max_time: 30m\n"),
                           ("bad.yaml", "task: [unclosed\n"), ("inf.yaml", text.replace("max_cost_usd: 2", "max_cost_usd: .inf")),
                           ("role.yaml", text.replace("role: implement", "role: review"))):
            with self.subTest(name=name):
                path = os.path.join(self.root, name)
                put(path, body)
                got = self.dispatch("implement", spec=path, budget=())
                self.assertEqual(got.returncode, 2, got.stdout)
                self.assertTrue(self.receipt(got)["code"].startswith(("budget_", "spec_")), got.stdout)

    def test_new_worktree_setup_hook_is_skipped_and_cannot_be_reenabled(self):
        self.launch_ok("implement", "--worktree", "new-top-level", "--repo", "path:/tmp/r")
        self.assertEqual(self.starts()[0]["argv"][self.starts()[0]["argv"].index("--setup") + 1], "skip")
        self.refused(self.dispatch("implement", "--worktree", "new-child", "--setup", "run"), "shape_unsupported")

    def test_transition_must_be_acknowledged_first(self):
        self.acked = False
        os.remove(os.path.join(self.state_dir, "transition.json"))
        before = len(self.calls())
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "transition_unacknowledged"))
        self.assertEqual(len(self.calls()), before)


class TransitionTest(Fleet):
    acked = False

    def test_transition_ack_requires_owner_drain_statement_and_clean_inventory(self):
        self.assertEqual(self.admit("transition-ack", "--owner", "n", "--reason", "r").returncode, 2)
        self.assertEqual(self.admit("transition-ack", "--owner", "n", "--reason", "r",
                                    "--unwrapped-heavy", "whatever").returncode, 2)
        self.rows(row(1, liveness="unverifiable", terminal_state="retained", state="succeeded"))
        got = self.admit("transition-ack", "--owner", "n", "--reason", "r", "--unwrapped-heavy", "drained")
        self.assertEqual(got.returncode, 2, got.stdout)               # unacknowledged uncertain seat
        self.rows(row(1))
        got = self.admit("transition-ack", "--owner", "n", "--reason", "r", "--unwrapped-heavy", "reserved:28")
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        record = jload(os.path.join(self.state_dir, "transition.json"))
        self.assertEqual((record["owner"], record["unwrapped_heavy"], record["inventory"]["total"]), ("n", "reserved:28", 1))


if __name__ == "__main__":
    unittest.main()
