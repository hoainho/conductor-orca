"""F1: leases written by the actual pre-repair binaries (exact archived trees, shipped as test data under tests/legacy_trees at run time
from `git archive`) and checkout identity across real path, symlink and roster spelling. Fake Orca only; scratch state."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

from tests.fleet import Fleet, ROOT, jdump, jload, row


def archive(sha):
    """The historical toolkit tree, extracted from this repository's own history into a scratch directory."""
    out = tempfile.mkdtemp(prefix="legacy-%s-" % sha)
    git = subprocess.run(["git", "-C", ROOT, "archive", sha], capture_output=True)
    if git.returncode:
        raise unittest_skip("history %s is not in this clone: %s" % (sha, git.stderr.decode()[:100]))
    subprocess.run(["tar", "-x", "-C", out], input=git.stdout, check=True)
    return out


def unittest_skip(msg):
    import unittest
    return unittest.SkipTest(msg)


class LegacyLeaseTest(Fleet):
    per_provider = 0
    trees = {}

    def setUp(self):
        super().setUp()
        self.set_limits(0, 0)
        self.env["OMP_STATS_DB"] = os.path.join(self.root, "none.db")

    @classmethod
    def tree(cls, sha):
        if sha not in cls.trees:
            cls.trees[sha] = archive(sha)
        return cls.trees[sha]

    @classmethod
    def tearDownClass(cls):
        for path in cls.trees.values():
            shutil.rmtree(path, True)
        cls.trees.clear()

    def old(self, sha, *extra, new_child=False, item="24"):
        if sha == "50d5be4" and not os.path.exists(os.path.join(self.state_dir, "transition.json")):      # that binary needs limits >= 1 and a transition ack
            self.set_limits(8, 0)
            ack = subprocess.run([os.path.join(self.tree(sha), "bin", "admit"), "transition-ack", "--owner", "test", "--reason", "fixture host",
                                  "--unwrapped-heavy", "drained"], cwd=self.repo, env=dict(os.environ, **self.env), capture_output=True, text=True)
            self.assertEqual(ack.returncode, 0, ack.stdout + ack.stderr)
        elif sha == "50d5be4":
            self.set_limits(8, 0)
        argv = [os.path.join(self.tree(sha), "bin", "dispatch"), "personal", "implement", "--spec-file", self.spec, "--budget-usd", "5", "--budget-time", "35m"]
        argv += ["--item", item] if item else []
        argv += ["--worktree", "new-child", "--repo", "path:" + self.repo] if new_child else ["--worktree", "path:" + self.repo]
        done = subprocess.run(argv + list(extra), cwd=self.repo, env=dict(os.environ, **self.env), capture_output=True, text=True)
        self.set_limits(0, 0)                                                                   # the repaired binary runs under the live 0/0 policy
        return done

    def hide(self, mode):
        self.state["start"] = {"mode": mode, "hide": True}
        self.write()

    def reload_fake(self):
        self.state = jload(self.fake_state)

    def leases(self):
        return jload(os.path.join(self.state_dir, "leases.json"))

    def test_old_ambiguous_start_holds_the_same_work_and_nothing_is_resent(self):
        for sha in ("34ad293", "50d5be4"):
            with self.subTest(sha=sha):
                shutil.rmtree(self.state_dir, True)
                self.state["rows"], self.state["pending_rows"] = [], []
                self.hide("ambiguous")
                first = self.old(sha)
                self.assertEqual(first.returncode, 5, first.stdout + first.stderr)
                before = json.dumps(self.leases(), sort_keys=True)
                self.reload_fake()
                starts = len(self.starts())
                again = self.dispatch()
                self.assertEqual(again.returncode, 5, again.stdout + again.stderr)            # the same unit is held, as the old binary held it
                self.assertEqual(self.receipt(again)["code"], "ambiguous_hold")
                self.assertEqual(len(self.starts()), starts)                                   # no second worker-start
                leases = self.leases()
                (lease_id, lease), = leases.items()
                self.assertEqual(lease["state"], "ambiguous")
                self.assertEqual(lease["request_id"], json.loads(first.stdout)["detail"]["request_id"])   # receipt/holder kept
                self.assertTrue(os.path.exists(lease["intent_file"]))                                      # intent evidence kept
                self.assertEqual(lease["legacy"]["shape"], "canonical-v2")
                for key in ("profile", "role", "item", "spec_sha256", "argv_sha256", "pid", "created"):
                    self.assertEqual(lease[key], json.loads(before)[lease_id][key])

    def test_old_accepted_but_unlisted_worker_still_blocks_a_second_writer_in_any_role_or_item(self):
        self.hide("ok")
        first = self.old("34ad293")
        self.assertEqual(first.returncode, 0, first.stdout)
        self.reload_fake()
        starts = len(self.starts())
        same = self.dispatch()                                                                 # same item
        other_item = self.dispatch("implement", "--item", "25")                                # different item, same checkout
        other_role = self.dispatch("plan", "--item", "26")
        self.assertEqual([self.receipt(p)["code"] for p in (same, other_item, other_role)],
                         ["duplicate_scope", "write_scope_occupied", "write_scope_occupied"])
        self.assertEqual([p.returncode for p in (same, other_item, other_role)], [3, 3, 3])
        self.assertEqual(len(self.starts()), starts)

    def test_disjoint_checkout_and_read_only_review_make_progress_beside_a_legacy_lease(self):
        self.hide("ok")
        self.assertEqual(self.old("34ad293").returncode, 0)
        self.reload_fake()
        other = os.path.join(self.root, "other")
        self.git_clone(other)
        ok = self.dispatch("implement", "--worktree", "path:" + other, "--item", "30")
        self.assertEqual(ok.returncode, 0, ok.stdout)                                           # disjoint checkout: unaffected
        fresh = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "31")
        self.assertEqual(fresh.returncode, 0, fresh.stdout)                                     # a new worktree for another unit
        omp = jload(self.omp_config)
        omp["modelRoles"]["review"] = "devin/gpt-6-2-sol:high"
        jdump(omp, self.omp_config)
        shared = self.dispatch("review", "--read-only", "--item", "32", "--against", "devin/claude-sonnet-5-5:high")
        self.assertEqual((shared.returncode, self.receipt(shared)["code"]), (3, "write_scope_occupied"))   # a legacy writer was never attested read-only

    def test_old_binary_start_survives_restart_and_concurrent_writers_deduplicate(self):
        self.hide("ambiguous")
        self.assertEqual(self.old("34ad293").returncode, 5)
        self.reload_fake()
        starts = len(self.starts())
        out = []
        threads = [threading.Thread(target=lambda n=n: out.append(self.dispatch("implement", "--item", str(n)))) for n in (24, 25, 26)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertTrue(all(p.returncode in (3, 5) for p in out), [p.stdout for p in out])
        self.assertEqual(len(self.starts()), starts)
        first = self.admit("inventory")                                                          # a fresh process (restart) reads the augmented state
        second = self.admit("inventory")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["leases"], json.loads(second.stdout)["leases"])
        self.assertTrue(json.loads(second.stdout)["leases"][0]["holds_seat"])

    def test_old_new_child_lease_reconciles_with_exact_correlation_and_never_crashes(self):
        self.hide("ambiguous")
        first = self.old("34ad293", new_child=True)
        self.assertEqual(first.returncode, 5, first.stdout + first.stderr)
        lease = json.loads(first.stdout)["lease"]
        self.reload_fake()
        pending = self.state["pending_rows"][0]
        request = self.state["requests"][json.loads(first.stdout)["detail"]["request_id"]]
        for reply in ({"state": "pending"}, {"state": "absent"}, {"state": "completed", "receipt": {"dispatchId": "ctx_wrong"}}):
            self.state["requests"][json.loads(first.stdout)["detail"]["request_id"]] = reply
            self.write()
            got = self.admit("reconcile", lease, "--resolution", "started", "--dispatch", pending["dispatchId"], "--reason", "legacy")
            self.assertEqual(got.returncode, 5, got.stdout + got.stderr)                         # structured refusal, hold stays
            self.assertNotIn("Traceback", got.stderr)
        self.state["requests"][json.loads(first.stdout)["detail"]["request_id"]] = request
        self.write()
        self.state["pending_rows"][0]["_options"] = {"worktree": "new-child", "repo": "path:" + self.repo, "name": None}
        self.write()
        done = self.admit("reconcile", lease, "--resolution", "started", "--dispatch", pending["dispatchId"], "--reason", "legacy exact match")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.leases()[lease]["dispatch"], pending["dispatchId"])

    def test_old_new_child_lease_does_not_match_a_different_repo_name_or_shape(self):
        self.hide("ambiguous")
        first = self.old("34ad293", new_child=True)
        lease, request = json.loads(first.stdout)["lease"], json.loads(first.stdout)["detail"]["request_id"]
        self.reload_fake()
        pending = self.state["pending_rows"][0]
        for options in ({"worktree": "path:" + self.repo, "repo": None, "name": None},
                        {"worktree": "new-child", "repo": "path:/elsewhere", "name": None},
                        {"worktree": "new-child", "repo": "path:" + self.repo, "name": "someone-elses"}):
            with self.subTest(options=options):
                self.state["pending_rows"][0]["_options"] = options
                self.write()
                got = self.admit("reconcile", lease, "--resolution", "started", "--dispatch", pending["dispatchId"], "--reason", "x")
                self.assertEqual(got.returncode, 2, got.stdout + got.stderr)
                self.assertEqual(self.leases()[lease]["state"], "ambiguous")

    def test_unrecognizable_lease_is_an_explicit_unresolved_hold_not_vacancy_or_a_crash(self):
        os.makedirs(self.state_dir, exist_ok=True)
        weird = {"state": "ambiguous", "scope": "abc", "profile": "personal", "role": "implement", "spec_sha256": "s", "pid": 1, "created": "t"}
        other_profile = dict(weird, profile="someone-else", spec_sha256="z", item="99")
        jdump({"L-unknown": weird, "L-other": other_profile}, os.path.join(self.state_dir, "leases.json"))
        before = open(os.path.join(self.state_dir, "leases.json")).read()
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (5, "unresolved_hold"), got.stdout + got.stderr)
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "7").returncode, 5)   # could be this unit too
        inv = json.loads(self.admit("inventory").stdout)
        held = {l["id"]: l for l in inv["leases"]}
        self.assertTrue(held["L-unknown"]["holds_seat"] and held["L-unknown"]["unresolved"]["why"])
        lease = self.leases()
        self.assertEqual(set(lease), {"L-unknown", "L-other"})                                   # nothing deleted
        self.assertEqual(lease["L-unknown"]["pid"], 1)
        refused = self.admit("reconcile", "L-unknown", "--resolution", "started", "--dispatch", "ctx_x", "--reason", "guess")
        self.assertEqual((refused.returncode, json.loads(refused.stdout)["code"]), (5, "reconcile_refused"))
        self.assertIn("L-unknown", self.leases())
        self.assertNotEqual(before, "")
        ack = self.admit("ack-uncertain", "--reason", "blanket", "--key", "L-unknown")
        self.assertEqual(ack.returncode, 2)                                                       # no blanket acknowledgement path for leases

    def test_unresolved_lease_of_another_profile_does_not_stop_unrelated_work(self):
        os.makedirs(self.state_dir, exist_ok=True)
        jdump({"L-other": {"state": "ambiguous", "scope": "abc", "profile": "someone-else", "role": "implement", "spec_sha256": "s", "pid": 1, "created": "t"}},
              os.path.join(self.state_dir, "leases.json"))
        self.assertEqual(self.dispatch().returncode, 0)
        self.assertIn("L-other", self.leases())

    def test_c6779d4_shaped_lease_without_target_is_preserved_as_an_unresolved_hold(self):
        """c6779d4 wrote no target at all (its binary cannot run against the installed full-shape fixture; its record shape is
        taken from its own source: state, scope, profile, role, spec_sha256, pid, created)."""
        os.makedirs(self.state_dir, exist_ok=True)
        record = {"state": "ambiguous", "scope": "c6779d4scope", "profile": "personal", "role": "implement", "spec_sha256": "s", "pid": 1, "created": "t",
                  "request_id": "req-1", "dispatch": None}
        jdump({"L-c6779d4": record}, os.path.join(self.state_dir, "leases.json"))
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (5, "unresolved_hold"), got.stdout + got.stderr)
        kept = self.leases()["L-c6779d4"]
        self.assertEqual({k: kept[k] for k in record}, record)                                  # every recorded field survives untouched
        self.assertIn("unresolved", kept)


class CanonicalCheckoutTest(Fleet):
    per_provider = 0

    def setUp(self):
        super().setUp()
        self.set_limits(0, 0)
        self.env["OMP_STATS_DB"] = os.path.join(self.root, "none.db")
        self.link = os.path.join(self.root, "checkout-link")
        os.symlink(self.repo, self.link)

    def test_roster_workspace_spelled_through_a_symlink_holds_the_same_checkout(self):
        self.rows(row(1, agent="omp/@debug", workspace="repo-1::" + self.link))
        got = self.dispatch()
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "write_scope_occupied"), got.stdout)
        self.assertEqual(self.receipt(got)["workspace"], "repo-1::" + self.link)                 # repository identity is preserved, not rewritten
        self.assertEqual(self.starts(), [])

    def test_incoming_symlink_target_and_trailing_slash_spellings_bind_to_the_same_checkout(self):
        self.rows(row(1, agent="omp/@debug", workspace="repo-1::" + self.repo))
        for spelling in (self.link, self.repo + "/", os.path.join(self.repo, ".", "")):
            with self.subTest(spelling=spelling):
                got = self.dispatch("implement", "--worktree", "path:" + spelling)
                self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "write_scope_occupied"))

    def test_lease_recorded_under_one_spelling_holds_every_other_spelling(self):
        self.state["start"] = {"mode": "ok", "hide": True}
        self.write()
        self.assertEqual(self.dispatch("implement", "--worktree", "path:" + self.link).returncode, 0)
        self.state = jload(self.fake_state)
        got = self.dispatch("plan", "--item", "50")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (3, "write_scope_occupied"))

    def test_a_different_checkout_or_a_remote_looking_path_does_not_conflict(self):
        other = os.path.join(self.root, "other")
        self.git_clone(other)
        self.rows(row(1, agent="omp/@debug", workspace="repo-9::" + other), row(2, agent="omp/@debug", workspace="remote::/srv/" + self.repo))
        got = self.dispatch()
        self.assertEqual(got.returncode, 0, got.stdout)

    def test_read_only_review_sharing_with_attested_readers_is_unchanged(self):
        omp = jload(self.omp_config)
        omp["modelRoles"]["review"] = "devin/gpt-6-2-sol:high"                    # independent vendor of the Claude implementer
        omp["modelRoles"]["verify"] = "devin/gpt-6-2-sol:high"
        jdump(omp, self.omp_config)
        self.state["start"] = {"mode": "ok", "hide": True}
        self.write()
        self.assertEqual(self.dispatch("review", "--read-only", "--item", "60", "--against", "devin/claude-sonnet-5-5:high").returncode, 0)
        self.state = jload(self.fake_state)
        second = self.dispatch("verify", "--read-only", "--worktree", "path:" + self.link, "--item", "61", "--against", "devin/claude-sonnet-5-5:high")
        self.assertEqual(second.returncode, 0, second.stdout)
