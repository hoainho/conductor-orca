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
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "24")
        receipt = self.receipt(got)
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        call = self.starts()[0]
        argv = call["argv"]
        for pair in (["--agent", "omp"], ["--model", "@implement"], ["--spec-file", "-"], ["--setup", "skip"],
                     ["--worktree", "new-child"], ["--repo", "path:" + self.repo], ["--item", "24"],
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
        got = self.dispatch("implement", "--item", "25", spec=other)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "at_total_capacity"))
        self.assertIn("8/8", self.receipt(got)["error"])
        self.assertEqual(len(self.starts()), 1)

    def test_follow_up_dispatches_on_one_terminal_count_once(self):
        shared = [row(i, terminal="structworker_shared", incarnation="structured:shared") for i in range(1, 5)]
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
        def bare(i, state):
            out = row(i, state=state, liveness="unverifiable", terminal_state=None)
            out.update(agentTerminalHandle=None, resource=None, dispatchId="ctx_c%d" % i)
            return out
        context_only = [bare(i, "succeeded") for i in range(10)]
        self.rows(*context_only)
        self.assertEqual(self.dispatch().returncode, 0)
        self.rows(*context_only, *[bare(100 + i, "queued") for i in range(8)])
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
            results.append(self.dispatch("implement", "--item", "7" + tag, spec=spec))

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
        self.set_limits(8, 0)                                       # positive total: the control for the lease-held seat
        wts = [os.path.join(self.root, "seat%d" % n) for n in range(3)]
        for wt in wts:
            self.git_clone(wt)
        go = lambda n, spec=None: self.dispatch("implement", "--item", str(25 + n), "--worktree", "path:" + wts[n], spec=spec)
        self.assertEqual(go(0).returncode, 0)                       # seat 7 accepted, not listed yet
        other = os.path.join(self.root, "other.md")
        put(other, slurp(REAL_SPEC) + "\nsecond scope\n")
        self.assertEqual(go(1, other).returncode, 0)                # seat 8, still not listed
        third = os.path.join(self.root, "third.md")
        put(third, slurp(REAL_SPEC) + "\nthird scope\n")
        got = go(2, third)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "at_total_capacity"), got.stdout)
        self.assertEqual(self.receipt(got)["capacity"]["leases"], 2)
        self.state = jload(self.fake_state)                                      # the fake recorded the hidden rows
        self.state["rows"] = self.state["pending_rows"] + self.state["rows"]     # both become visible: no double count
        self.state["pending_rows"] = []
        self.write()
        inv = json.loads(self.admit("inventory").stdout)
        self.assertEqual(inv["total"], 8)
        self.assertEqual(inv["leases"], [item for item in inv["leases"] if item["state"] == "started"])

    def test_ambiguous_start_holds_the_business_scope_whatever_the_payload_and_reconciles_only_with_proof(self):
        self.state["start"] = {"mode": "ambiguous", "hide": True}
        self.write()
        first = self.dispatch()
        receipt = self.receipt(first)
        self.assertEqual((first.returncode, receipt["code"]), (5, "start_outcome_unknown"), first.stdout)
        self.assertTrue(receipt["detail"]["request_id"])                     # from error.data, not rendered text
        self.assertEqual(len(self.starts()), 1)
        self.state = jload(self.fake_state)
        self.state["start"] = {"mode": "ok"}
        self.write()
        variants = []
        for tag, extra, budget in (("prose", [], ("--budget-usd", "5", "--budget-time", "35m")),
                                   ("budget", [], ("--budget-usd", "6", "--budget-time", "40m")),
                                   ("title", ["--task-title", "another title"], ("--budget-usd", "5", "--budget-time", "35m"))):
            spec = os.path.join(self.root, "v-%s.md" % tag)
            put(spec, slurp(REAL_SPEC) + "\nedited %s\n" % tag)
            again = self.dispatch("implement", *extra, spec=spec, budget=budget)
            self.assertEqual((again.returncode, self.receipt(again)["code"]), (5, "ambiguous_hold"), (tag, again.stdout))
        self.assertEqual(len(self.starts()), 1)
        lease = receipt["lease"]
        self.assertEqual(self.admit("reconcile", lease, "--resolution", "not_started").returncode, 2)     # a reason is mandatory
        absent = self.admit("reconcile", lease, "--resolution", "not_started", "--reason", "request-show absent")
        self.assertEqual((absent.returncode, json.loads(absent.stdout)["code"]), (5, "reconcile_refused"))   # absent is no proof
        wrong = self.admit("reconcile", lease, "--resolution", "started", "--dispatch", "ctx_nope", "--reason", "x")
        self.assertEqual((wrong.returncode, json.loads(wrong.stdout)["code"]), (4, "coverage_unproven"))     # unknown dispatch: unprovable
        pending = self.state["pending_rows"][0]
        done = self.admit("reconcile", lease, "--resolution", "started", "--dispatch", pending["dispatchId"], "--reason", "matched context and spec bytes")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.starts()), 1)

    def test_reconcile_started_refuses_a_dispatch_whose_task_spec_or_context_differs(self):
        self.state["start"] = {"mode": "ambiguous", "hide": True}
        self.write()
        lease = self.receipt(self.dispatch())["lease"]
        self.state = jload(self.fake_state)
        pending = self.state["pending_rows"][0]
        self.state["tasks"][0]["spec"] += "tampered"
        self.write()
        got = self.admit("reconcile", lease, "--resolution", "started", "--dispatch", pending["dispatchId"], "--reason", "r")
        self.assertEqual((got.returncode, json.loads(got.stdout)["code"]), (2, "reconcile_refused"), got.stdout)
        self.assertIn("spec bytes", json.loads(got.stdout)["error"])
        self.state["tasks"][0]["spec"] = self.state["tasks"][0]["spec"][:-len("tampered")]
        pending["_model"] = "@review"
        self.write()
        got = self.admit("reconcile", lease, "--resolution", "started", "--dispatch", pending["dispatchId"], "--reason", "r")
        self.assertEqual(got.returncode, 2, got.stdout)

    def test_unstarted_is_reconciled_only_by_a_definitive_orca_failure_record(self):
        self.state["start"] = {"mode": "ambiguous", "hide": True}
        self.write()
        receipt = self.receipt(self.dispatch())
        self.state = jload(self.fake_state)
        self.state["requests"][receipt["detail"]["request_id"]] = {"state": "completed", "method": "orchestration.workerStart",
                                                                   "receipt": {"state": "failed", "residualResources": [], "effects": []}}
        self.write()
        done = self.admit("reconcile", receipt["lease"], "--resolution", "not_started", "--reason", "request-show completed failed, no effects")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.state = jload(self.fake_state)
        self.state["start"] = {"mode": "ok"}
        self.write()
        self.assertEqual(self.dispatch().returncode, 0)

    def test_unobserved_turn_start_is_accepted_not_ambiguous(self):
        self.state["start"] = {"mode": "unobserved"}
        self.write()
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["verdict"]), (0, "launched"))

    def test_definite_non_start_releases_the_seat_and_allows_retry(self):
        self.state["start"] = {"mode": "unsent_text_only"}          # rendered "Nothing was sent" text alone is not trusted
        self.write()
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (5, "start_outcome_unknown"))
        os.remove(os.path.join(self.state_dir, "leases.json"))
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
        wt_a, wt_b = os.path.join(self.root, "wt-a"), os.path.join(self.root, "wt-b")
        for wt in (wt_a, wt_b):
            self.git_clone(wt)
        self.rows(row(1, workspace="id1::" + os.path.realpath(wt_a)))
        got = self.dispatch("implement", "--worktree", "path:" + wt_a, "--repo", "path:" + wt_a, "--item", "31")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "write_scope_occupied"), got.stdout)
        got = self.dispatch("implement", "--worktree", "path:" + wt_b, "--repo", "path:" + wt_b, "--item", "32")
        self.assertEqual(got.returncode, 0, got.stdout)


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
        self.assertIn("conductor_heavy_rule:", sent)
        for name, body in (("dup.yaml", text + "budget:\n  max_cost_usd: 99\n  max_time: 30m\n"),
                           ("bad.yaml", "task: [unclosed\n"), ("inf.yaml", text.replace("max_cost_usd: 2", "max_cost_usd: .inf")),
                           ("role.yaml", text.replace("role: implement", "role: review"))):
            with self.subTest(name=name):
                path = os.path.join(self.root, name)
                put(path, body)
                got = self.dispatch("implement", spec=path, budget=())
                self.assertEqual(got.returncode, 2, got.stdout)
                self.assertTrue(self.receipt(got)["code"].startswith(("budget_", "spec_")), got.stdout)

    def test_complex_yaml_key_is_a_structured_refusal_and_a_marker_mention_does_not_drop_the_directive(self):
        key = os.path.join(self.root, "key.yaml")
        put(key, "? [a, b]\n: value\n")
        got = self.dispatch("implement", spec=key, budget=())
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "spec_unreadable"), got.stdout + got.stderr)
        self.assertNotIn("Traceback", got.stderr)
        marked = os.path.join(self.root, "marked.md")
        put(marked, slurp(REAL_SPEC) + "\nHistorical mention only: conductor-heavy-rule: v1\n")
        got = self.dispatch("implement", spec=marked)
        self.assertEqual(got.returncode, 0, got.stdout)
        sent = self.starts()[-1]["stdin"]
        self.assertIn("Start every foreground install", sent)
        self.assertTrue(sent.endswith("\n".join(__import__("conductor_orca.taskspec", fromlist=["x"]).heavy_lines(
            os.path.join(ROOT, "bin", "preflight"))) + "\n"))
        self.assertEqual(self.receipt(got)["budget"]["directive"], "attached")
        self.assertEqual(len(self.receipt(got)["original_sha256"]), 64)

    def test_new_worktree_setup_hook_is_skipped_and_cannot_be_reenabled(self):
        self.launch_ok("implement", "--worktree", "new-top-level", "--repo", "path:" + self.repo)
        self.assertEqual(self.starts()[0]["argv"][self.starts()[0]["argv"].index("--setup") + 1], "skip")
        self.refused(self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--setup", "run"), "shape_unsupported")


if __name__ == "__main__":
    unittest.main()


class UnrestrictedCountsTest(Fleet):
    """Both count comparisons off (0/0): parents start with no host-wide, per-provider or transition prerequisite."""

    def setUp(self):
        super().setUp()
        self.set_limits(0, 0)
        self.fresh = lambda n: self.dispatch("implement", "--item", str(100 + n), "--worktree", "path:" + self.mk("wt%d" % n),
                                             "--repo", "path:" + self.mk("wt%d" % n))

    def mk(self, name):
        path = os.path.join(self.root, name)
        if not os.path.isdir(path):
            self.git_clone(path)
        return path

    def test_more_than_eight_parents_and_more_than_two_same_provider_incl_retained_start_with_no_acknowledgement(self):
        self.assertFalse(os.path.exists(os.path.join(self.state_dir, "transition.json")))
        self.rows(*[row(i, provider="devin") for i in range(1, 10)], *[retained(i, provider="devin", liveness="live") for i in range(10, 14)])
        for n in range(3):
            got = self.fresh(n)
            receipt = self.receipt(got)
            self.assertEqual((got.returncode, receipt["verdict"]), (0, "launched"), got.stdout)
        self.assertEqual(len(self.starts()), 3)
        self.assertEqual(receipt["count_comparisons"], {"total": "off", "per_provider": "off"})
        self.assertGreater(receipt["capacity"]["total"], 8)

    def test_positive_total_and_provider_caps_keep_their_old_meaning_as_controls(self):
        self.rows(*[row(i, provider="devin") for i in range(1, 9)])
        self.set_limits(8, 0)
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "at_total_capacity"), got.stdout)
        self.set_limits(0, 2)
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "per_provider_capacity"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_malformed_total_is_refused_not_read_as_unlimited(self):
        for bad in (False, "0", 0.0, None, -1):
            with self.subTest(total=bad):
                self.set_limits(bad, 0)
                got = self.dispatch()
                self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "policy_invalid"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_unknown_historical_records_do_not_block_by_count_but_stay_unknown(self):
        unknown = [row(i, liveness="unverifiable", terminal_state="release_unknown", state="succeeded", release="unknown") for i in range(1, 26)]
        self.rows(*unknown)
        got = self.fresh(1)
        receipt = self.receipt(got)
        self.assertEqual(got.returncode, 0, got.stdout)
        self.assertEqual(receipt["unknown_records"], {"uncertain_seats": 25, "holds_launch_by_count": False})
        inv = json.loads(self.admit("inventory").stdout)
        self.assertEqual(len(inv["uncertain"]), 25)                      # still unknown, nothing acknowledged or closed

    def test_unreadable_roster_does_not_block_a_new_worktree_but_still_guards_existing_and_leases(self):
        self.state["fail"] = {"worker-list": "error"}
        self.state["page_size"] = 1
        self.rows(row(1), row(2))
        self.write()
        got = self.dispatch("implement", "--item", "6", "--worktree", "new-child", "--repo", "path:" + self.repo)
        self.assertEqual((got.returncode, self.receipt(got)["verdict"]), (0, "launched"), got.stdout)
        self.assertEqual(self.receipt(got)["coverage"]["scope"], "unavailable")
        new = self.dispatch("implement", "--item", "7", "--worktree", "new-child", "--repo", "path:" + self.repo)
        self.assertEqual(new.returncode, 0, new.stdout)
        existing = self.dispatch("implement", "--item", "8")             # existing worktree: writer exclusion needs the roster
        self.assertEqual((existing.returncode, self.receipt(existing)["code"]), (4, "coverage_unproven"))
        self.state["start"] = {"mode": "ambiguous"}
        self.write()
        first = self.dispatch("implement", "--item", "9", "--worktree", "new-child", "--repo", "path:" + self.repo)
        self.assertEqual(first.returncode, 5)
        self.state["start"] = {"mode": "ok"}
        self.write()
        again = self.dispatch("implement", "--item", "9", "--worktree", "new-child", "--repo", "path:" + self.repo)
        self.assertEqual((again.returncode, self.receipt(again)["code"]), (5, "ambiguous_hold"))   # same work, unknown receipt: no duplicate

    def test_scoped_writer_exclusion_and_same_work_dedup_remain_with_counts_off(self):
        wt = self.mk("writer")
        self.rows(row(1, workspace="id::" + os.path.realpath(wt)))
        got = self.dispatch("implement", "--item", "40", "--worktree", "path:" + wt, "--repo", "path:" + wt)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "write_scope_occupied"), got.stdout)
        other = self.mk("writer2")
        self.assertEqual(self.dispatch("implement", "--item", "41", "--worktree", "path:" + other, "--repo", "path:" + other).returncode, 0)
        again = self.dispatch("implement", "--item", "41", "--worktree", "path:" + other, "--repo", "path:" + other)
        self.assertEqual((again.returncode, self.receipt(again)["code"]), (3, "duplicate_scope"))

    def test_quota_and_budget_controls_still_refuse_and_launch_is_not_gated_by_unrelated_route_pressure(self):
        self.usage["reports"][0]["limits"][0]["amount"]["remainingFraction"] = 0
        self.write()
        got = self.fresh(1)
        self.assertIn("provider quota is exhausted", self.receipt(got)["error"])
        self.usage["reports"][0]["limits"][0]["amount"]["remainingFraction"] = 0.5
        self.write()
        bad = self.dispatch("implement", budget=("--budget-usd", "99", "--budget-time", "35m"))
        self.assertEqual(self.receipt(bad)["code"], "budget_over_ceiling")
        self.assertEqual(self.starts(), [])
        env = {"CONDUCTOR_ORCA_STATE_DIR": self.state_dir}
        self.tool("preflight", "note", "--route", "anthropic", "--kind", "retry-after", "--value", "300", env=env)
        self.assertEqual(self.fresh(2).returncode, 0)                    # devin route unaffected by an anthropic Retry-After
        self.tool("preflight", "note", "--route", "devin", "--kind", "retry-after", "--value", "300", env=env)
        gated = self.fresh(3)
        self.assertEqual((gated.returncode, self.receipt(gated)["code"]), (3, "route_pressure"), gated.stdout)
        self.assertIn("Retry-After", self.receipt(gated)["error"])
        self.assertEqual(len(self.starts()), 1)


class NoTransitionTest(Fleet):
    def test_transition_ack_is_gone_and_nothing_reads_a_transition_file(self):
        got = self.admit("transition-ack", "--owner", "n", "--reason", "r", "--unwrapped-heavy", "drained")
        self.assertEqual(got.returncode, 2)
        self.assertFalse(os.path.exists(os.path.join(self.state_dir, "transition.json")))
        self.assertEqual(self.dispatch().returncode, 0)
