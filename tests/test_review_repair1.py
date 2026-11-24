"""Regressions for the independent review's R1-R4, reproduced through the real bin/dispatch and bin/admit CLIs."""
import json
import os
import subprocess

from tests.fleet import Fleet, jdump, jload, retained, row, slurp


class R1NativeContractTest(Fleet):
    def test_existing_worktree_argv_carries_no_creation_flag_and_repo_is_only_checked(self):
        wt = os.path.join(self.root, "existing")
        self.git_clone(wt)
        got = self.dispatch("implement", "--worktree", "path:" + wt, "--repo", "path:" + wt, "--item", "5")
        self.assertEqual(got.returncode, 0, got.stdout)
        argv = self.starts()[0]["argv"]
        self.assertIn("--full", argv)                                  # classification reads the installed full envelope, never the concise view
        for flag in ("--repo", "--name", "--base-branch", "--display-name", "--comment", "--setup"):
            self.assertNotIn(flag, argv)
        self.assertEqual(argv[argv.index("--worktree") + 1], "path:" + os.path.realpath(wt))
        self.assertEqual(argv[argv.index("--item") + 1], "5")
        self.assertEqual(self.receipt(got)["identity"]["checkout"], os.path.realpath(wt))

    def test_new_worktree_still_receives_its_creation_flags_and_skip_setup(self):
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--name", "alpha", "--item", "6")
        self.assertEqual(got.returncode, 0, got.stdout)
        argv = self.starts()[0]["argv"]
        for pair in (("--repo", "path:" + self.repo), ("--name", "alpha"), ("--setup", "skip"), ("--worktree", "new-child")):
            self.assertEqual(argv[argv.index(pair[0]) + 1], pair[1])

    def test_creation_flags_for_an_existing_worktree_are_refused_before_any_start(self):
        wt = os.path.join(self.root, "existing")
        self.git_clone(wt)
        for extra in (["--name", "n"], ["--display-name", "d"], ["--comment", "c"], ["--base-branch", "main"]):
            with self.subTest(extra=extra):
                got = self.dispatch("implement", "--worktree", "path:" + wt, "--item", "5", *extra)
                self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "shape_unsupported"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_repo_that_does_not_own_the_target_worktree_is_refused(self):
        wt, other = os.path.join(self.root, "a"), os.path.join(self.root, "b")
        self.git_clone(wt)
        self.git_clone(other)
        got = self.dispatch("implement", "--worktree", "path:" + wt, "--repo", "path:" + other, "--item", "5")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "target_unprovable"), got.stdout)
        sub = os.path.join(wt, "subdir")
        os.makedirs(sub)
        got = self.dispatch("implement", "--worktree", "path:" + sub, "--item", "5")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "target_unprovable"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_a_linked_worktree_is_owned_by_its_repository(self):
        linked = os.path.join(self.root, "linked")
        genv = dict(os.environ, GIT_CONFIG_GLOBAL=self.gitconfig, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "-C", self.repo, "worktree", "add", "-q", "-b", "side", linked], check=True, env=genv, capture_output=True)
        got = self.dispatch("implement", "--worktree", "path:" + linked, "--repo", "path:" + self.repo, "--item", "5")
        self.assertEqual(got.returncode, 0, got.stdout)


class R2WriteOwnershipTest(Fleet):
    def wt(self, name="shared"):
        path = os.path.join(self.root, name)
        if not os.path.isdir(path):
            self.git_clone(path)
        return path

    def go(self, role, item, wt, *extra):
        return self.dispatch(role, "--worktree", "path:" + wt, "--item", str(item), *extra)

    def test_a_listed_worker_of_another_role_in_the_same_checkout_excludes_a_writer(self):
        wt = self.wt()
        self.rows(row(1, agent="omp/@debug", workspace="repo::" + os.path.realpath(wt)))
        got = self.go("implement", 24, wt)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "write_scope_occupied"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_an_accepted_but_not_listed_writer_excludes_another_item_on_the_same_checkout(self):
        wt = self.wt()
        self.state["start"] = {"mode": "ok", "hide": True}
        self.write()
        self.assertEqual(self.go("implement", 24, wt).returncode, 0)
        got = self.go("implement", 25, wt)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "write_scope_occupied"), got.stdout)
        self.assertEqual(len(self.starts()), 1)

    def test_an_ambiguous_or_reserved_start_excludes_every_role_and_item_on_that_checkout(self):
        wt = self.wt()
        self.state["start"] = {"mode": "ambiguous", "hide": True}
        self.write()
        self.assertEqual(self.go("implement", 24, wt).returncode, 5)
        for role, item in (("implement", 25), ("debug", 24), ("plan", 30)):
            with self.subTest(role=role, item=item):
                got = self.go(role, item, wt)
                self.assertEqual(got.returncode, 3, got.stdout)
                self.assertEqual(self.receipt(got)["code"], "write_scope_occupied")
        self.assertEqual(len(self.starts()), 1)

    def test_disjoint_checkouts_run_concurrently_and_attested_read_only_reviews_share_one(self):
        a, b = self.wt("a"), self.wt("b")
        omp = jload(self.omp_config)
        omp["modelRoles"]["review"] = "devin/gpt-6-2-sol:high"                    # independent vendor of the Claude implementer
        jdump(omp, self.omp_config)
        self.state["start"] = {"mode": "ok", "hide": True}
        self.write()
        self.assertEqual(self.go("implement", 1, a).returncode, 0)
        self.assertEqual(self.go("implement", 2, b).returncode, 0)                                      # disjoint: concurrent
        ro = self.wt("ro")
        self.assertEqual(self.go("review", 3, ro, "--against", "devin/claude-sonnet-5-5:high", "--read-only").returncode, 0, "setup review")
        self.assertEqual(self.go("review", 4, ro, "--against", "devin/claude-sonnet-5-5:high", "--read-only").returncode, 0)   # attested read-only
        writer = self.go("implement", 5, ro)                                                              # a writer may not join them
        self.assertEqual((writer.returncode, self.receipt(writer)["code"]), (3, "write_scope_occupied"))
        unattested = self.go("review", 6, a, "--against", "devin/claude-sonnet-5-5:high", "--read-only")  # joins a writer: refused
        self.assertEqual((unattested.returncode, self.receipt(unattested)["code"]), (3, "write_scope_occupied"))

    def test_read_only_attestation_is_limited_to_read_only_roles(self):
        got = self.go("implement", 1, self.wt(), "--read-only")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "shape_unsupported"))

    def test_renaming_a_new_worktree_cannot_start_a_second_attempt_at_the_same_unit(self):
        self.state["start"] = {"mode": "ambiguous", "hide": True}
        self.write()
        first = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--name", "alpha", "--item", "24")
        self.assertEqual(first.returncode, 5)
        self.state = jload(self.fake_state)
        self.state["start"] = {"mode": "ok"}
        self.write()
        second = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--name", "beta", "--item", "24")
        self.assertEqual((second.returncode, self.receipt(second)["code"]), (5, "ambiguous_hold"), second.stdout)
        self.assertEqual(len(self.starts()), 1)
        other = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--name", "gamma", "--item", "25")
        self.assertEqual(other.returncode, 0, other.stdout)                                             # a different unit proceeds


class R3ReconcileCorrelationTest(Fleet):
    def ambiguous_new_target(self):
        self.state["start"] = {"mode": "ambiguous", "hide": True}
        self.write()
        first = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--name", "alpha", "--item", "24")
        receipt = self.receipt(first)
        self.assertEqual(first.returncode, 5)
        self.state = jload(self.fake_state)
        return receipt

    def unrelated(self, receipt):
        wrong = row(90, workspace="wrong::/tmp/unrelated")
        wrong["_created"] = self.state["pending_rows"][0]["_created"]
        wrong["_options"] = {"worktree": "new-child", "repo": "path:/tmp/unrelated", "name": "alpha"}
        self.state["rows"].append(wrong)
        self.state["tasks"].append({"id": wrong["taskId"], "run_id": wrong["runId"], "spec": self.starts()[0]["stdin"]})
        return wrong

    def reconcile(self, receipt, dispatch):
        return self.admit("reconcile", receipt["lease"], "--resolution", "started", "--dispatch", dispatch, "--reason", "matched")

    def test_unrelated_dispatch_with_the_same_role_and_spec_is_refused_for_a_new_worktree(self):
        receipt = self.ambiguous_new_target()
        wrong = self.unrelated(receipt)
        self.state["requests"][receipt["detail"]["request_id"]] = {"state": "pending"}
        self.write()
        got = self.reconcile(receipt, wrong["dispatchId"])
        self.assertEqual(got.returncode, 2, got.stdout)
        self.assertIn("repository selector", json.loads(got.stdout)["error"])

    def test_pending_or_absent_request_is_not_a_correlation_even_for_the_right_dispatch(self):
        receipt = self.ambiguous_new_target()
        right = self.state["pending_rows"][0]
        for request in ({"state": "pending"}, None):
            with self.subTest(request=request):
                if request is None:
                    self.state["requests"].pop(receipt["detail"]["request_id"], None)
                else:
                    self.state["requests"][receipt["detail"]["request_id"]] = request
                self.write()
                got = self.reconcile(receipt, right["dispatchId"])
                self.assertEqual((got.returncode, json.loads(got.stdout)["code"]), (5, "reconcile_refused"), got.stdout)

    def test_completed_request_naming_the_dispatch_and_matching_target_reconciles(self):
        receipt = self.ambiguous_new_target()
        right = self.state["pending_rows"][0]
        self.write()
        got = self.reconcile(receipt, right["dispatchId"])
        self.assertEqual(got.returncode, 0, got.stdout)
        again = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--name", "beta", "--item", "24")
        self.assertEqual((again.returncode, self.receipt(again)["code"]), (3, "duplicate_scope"))     # the unit is now known to be running

    def test_wrong_name_or_shape_on_the_dispatch_is_refused(self):
        for options, word in (({"name": "other"}, "worktree name"), ({"worktree": "new-top-level"}, "worktree shape")):
            with self.subTest(options=options):
                self.setUp()
                receipt = self.ambiguous_new_target()
                right = self.state["pending_rows"][0]
                right["_options"] = dict(right["_options"], **options)
                self.write()
                got = self.reconcile(receipt, right["dispatchId"])
                self.assertEqual(got.returncode, 2, got.stdout)
                self.assertIn(word, json.loads(got.stdout)["error"])


class R4ProfileStatusTest(Fleet):
    def test_inactive_profile_is_refused_even_with_old_provider_settings_and_active_launches(self):
        path = os.path.join(self.policy, "profiles", "personal.json")
        data = jload(path)
        for status in ("needs_owner", "paused", None):
            with self.subTest(status=status):
                data["status"] = status
                if status is None:
                    data.pop("status")
                jdump(data, path)
                got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "5")
                self.assertEqual(got.returncode, 2, got.stdout)
                self.assertIn(self.receipt(got)["code"], ("profile_inactive", "policy_invalid"))
        self.assertEqual(self.starts(), [])
        data["status"] = "active"
        jdump(data, path)
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "5")
        self.assertEqual(got.returncode, 0, got.stdout)
