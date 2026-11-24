import json
import os
import shutil
import stat
import subprocess
import sys

from tests.fleet import FIXTURES, ROOT, Fleet, jdump, jload, put

SCRIPT = os.path.join(ROOT, "scripts", "compare_protocol.py")


class CompareProtocolTest(Fleet):
    """The harness against the local fake CLI that replays the installed response shapes (worker-start concise/--full, worker-show --full
    with the projection outcome/stage, terminal released resources). No installed Orca, no provider, no native start."""
    per_provider = 0

    def setUp(self):
        super().setUp()
        self.set_limits(0, 0)
        self.env["OMP_STATS_DB"] = os.path.join(self.root, "none.db")
        self.baseline = os.path.join(self.root, "baseline")
        os.makedirs(os.path.join(self.baseline, "bin"))
        pick = os.path.join(self.baseline, "bin", "pick")
        put(pick, "#!/bin/sh\necho '{\"verdict\":\"selected\"}'\nexit ${PICK_EXIT:-0}\n")
        os.chmod(pick, os.stat(pick).st_mode | stat.S_IXUSR)
        self.wts = []
        for n in range(3):
            wt = os.path.join(self.root, "cmp%d" % n)
            self.git_clone(wt)
            self.wts.append(wt)
        spec = os.path.join(self.root, "cmp.md")
        shutil.copy(self.spec, spec)
        put(spec, "\nconductor-budget: max_cost_usd=5 max_time=35m\n", "a")
        self.cmp_spec = spec
        self.complete("succeeded")

    def complete(self, mode, after=0, by_path=None):
        self.state["completion"] = {"default": {"mode": mode, "after": after}, "by_path": {os.path.realpath(k): v for k, v in (by_path or {}).items()}}
        self.write()

    def run_cmp(self, extra=(), env=None, worktrees=None, heavy="3", timeout=120):
        out = os.path.join(self.root, "out")
        shutil.rmtree(out, True)
        full = dict(os.environ, **dict(self.env, **(env or {})))
        full.update(ORCA=self.env["ORCA"], CONDUCTOR_COMPARE_FIXTURE="disposable-endpoints")
        done = subprocess.run([sys.executable, SCRIPT, "--baseline", self.baseline, "--candidate", ROOT, "--profile", "personal", "--spec", self.cmp_spec,
                               "--worktrees"] + (worktrees or self.wts) + ["--heavy", heavy, "--heavy-seconds", "0.3", "--out", out, "--orca", self.env["ORCA"],
                                                                         "--settle-timeout", "6", "--call-timeout", "30", "--poll-interval", "0.1"] + list(extra),
                              capture_output=True, text=True, env=full, cwd=ROOT, timeout=timeout)
        report = jload(os.path.join(out, "report.json")) if os.path.exists(os.path.join(out, "report.json")) else None
        return done, out, report

    def test_positive_fixture_both_arms_complete_the_same_jobs_with_ordered_evidence_bound_timestamps(self):
        done, out, report = self.run_cmp()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(report["comparison"]["valid"], report["comparison"])
        self.assertEqual(report["comparison"]["completed_jobs"], [3, 3])
        self.assertEqual(report["comparison"]["intended_jobs"], 3)
        dispatches = []
        for arm in ("baseline", "candidate"):
            a = report["arms"][arm]
            self.assertEqual((a["launch"]["completed"], a["launch"]["by_status"], a["heavy"]["succeeded"]), (3, {"completed": 3}, 3), arm)
            for item in a["launch"]["items"]:
                self.assertEqual((item["attempts"], item["status"]), (1, "completed"))
                self.assertLessEqual(item["queued_at"], item["start_at"])
                self.assertLessEqual(item["start_at"], item["launched_at"])
                self.assertLessEqual(item["launched_at"], item["observed_at"])
                self.assertGreaterEqual(item["completed_at"] + 1.0, item["start_at"] - 1.0)                 # Orca's own completedAt, whole seconds
                self.assertEqual(item["time_to_completion_s"], item["completed_at"] - item["queued_at"])
                self.assertTrue(item["dispatch"].startswith("ctx_new") and item["task"].startswith("task_new"))
                self.assertEqual(os.path.realpath(item["checkout"]), item["checkout"])
                final = os.path.join(out, arm, "job-%d" % item["i"], "show-final.json")
                self.assertTrue(os.path.exists(final))                                                       # evidence kept and hashed
                self.assertEqual(item["evidence"]["show_final_sha256"], __import__("hashlib").sha256(open(final, "rb").read()).hexdigest())
                self.assertEqual(json.load(open(final))["projection"]["outcome"], "succeeded")
                dispatches.append(item["dispatch"])
            self.assertEqual(a["launch"]["queue_to_completion_s"]["n"], 3)
            self.assertTrue(a["launch"]["queue_to_completion_s"]["coarse"])
            self.assertIsNotNone(a["launch"]["queue_to_completion_s"]["p95"])
            self.assertGreater(a["heavy"]["overlap_s"], 0)
        self.assertEqual(len(set(dispatches)), 6)                                                            # one distinct dispatch per job and arm
        self.assertEqual(len(self.starts()), 6)
        self.assertTrue(len(self.calls("worker-show")) >= 6)                                                 # completion was observed, not assumed
        self.assertIn("treatment_differences", report)

    def test_second_arm_starts_only_after_the_first_arm_settled(self):
        done, out, report = self.run_cmp()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        order = [(c["cmd"], c["argv"][c["argv"].index("--dispatch") + 1] if "--dispatch" in c["argv"] else None) for c in self.calls() if c["cmd"] in ("worker-start", "worker-show")]
        kinds = [k for k, _ in order]
        last_baseline_show = max(i for i, (k, d) in enumerate(order) if k == "worker-show" and d in {r["dispatch"] for r in report["arms"]["baseline"]["launch"]["items"]})
        first_candidate_start = [i for i, k in enumerate(kinds) if k == "worker-start"][3]
        self.assertLess(last_baseline_show, first_candidate_start)

    def test_accepted_but_never_settled_is_invalid_with_a_timeout_and_the_candidate_never_starts(self):
        self.complete("never")
        done, out, report = self.run_cmp(heavy="0")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertFalse(report["comparison"]["valid"])
        self.assertEqual(report["arms"]["baseline"]["launch"]["by_status"], {"unsettled_timeout": 3})
        self.assertFalse(report["arms"]["candidate"]["ran"])
        self.assertEqual(len(self.starts()), 3)                                                              # the candidate was never started onto busy checkouts
        self.assertIn("did not run", report["comparison"]["reason"])
        self.assertIn(os.path.realpath(self.wts[0]), report["arms"]["candidate"]["not_run"])
        self.assertTrue(os.path.exists(os.path.join(out, "baseline", "job-0", "start.stdout")))              # failure evidence preserved

    def test_terminal_failure_unknown_outcome_and_unparseable_evidence_are_never_completions(self):
        for mode, status in (("failed", "failed"), ("outcome_odd", "invalid_evidence")):
            with self.subTest(mode=mode):
                self.state["rows"], self.state["pending_rows"], self.state["polls"] = [], [], {}
                self.complete(mode)
                done, out, report = self.run_cmp(heavy="0")
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertEqual(report["arms"]["baseline"]["launch"]["by_status"], {status: 3})
                self.assertFalse(report["comparison"]["valid"])
                self.assertEqual(report["arms"]["baseline"]["launch"]["completed"], 0)
                self.assertIn("is %s" % status, report["comparison"]["reason"])

    def test_start_failures_missing_ids_and_ambiguous_starts_are_never_launches(self):
        for mode, status in (("unsent", "launch_failed"), ("failed_clean", "launch_failed"), ("ambiguous", "ambiguous"), ("unobserved", "ambiguous"),
                             ("missing_id", "missing_id")):
            with self.subTest(mode=mode):
                self.state.update(rows=[], pending_rows=[], polls={}, start={"mode": mode})
                self.write()
                done, out, report = self.run_cmp(heavy="0")
                self.assertEqual(done.returncode, 1, done.stdout)
                counts = report["arms"]["baseline"]["launch"]["by_status"]
                self.assertEqual(counts.get(status), 1 if status == "ambiguous" else 3, (mode, counts))
                self.assertEqual(report["arms"]["baseline"]["launch"]["completed"], 0)
                self.assertFalse(report["comparison"]["valid"])
                if status == "ambiguous":                                                                         # nothing further is launched after an unknown outcome
                    self.assertEqual(len(self.starts()), 1)
                    self.assertEqual(counts.get("not_attempted"), 2)
            self.state["start"] = {"mode": "ok"}
            self.write()
            shutil.rmtree(self.root + "/calls.jsonl", True) if os.path.isdir(self.root + "/calls.jsonl") else None
            if os.path.exists(self.root + "/calls.jsonl"):
                os.remove(self.root + "/calls.jsonl")

    def test_baseline_pick_refusal_issues_no_start_and_is_invalid_not_a_zero_vs_zero_match(self):
        done, out, report = self.run_cmp(env={"PICK_EXIT": "3"}, heavy="0")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(report["arms"]["baseline"]["launch"]["by_status"], {"launch_failed": 3})
        self.assertEqual(self.starts(), [])
        self.assertFalse(report["comparison"]["valid"])
        self.assertEqual(report["comparison"]["completed_jobs"], [0, 0])                                            # 0/0 is explicitly not valid

    def test_one_failed_job_in_a_later_arm_is_invalid_even_when_counts_would_match_elsewhere(self):
        failing = {self.wts[1]: {"mode": "failed", "after": 0}}
        self.complete("succeeded", by_path=failing)
        done, out, report = self.run_cmp(heavy="0")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(report["arms"]["baseline"]["launch"]["by_status"], {"completed": 2, "failed": 1})
        self.assertFalse(report["comparison"]["valid"])
        self.assertIn("job 1 is failed", report["comparison"]["reason"])

    def test_compare_rejects_equal_counts_over_different_jobs_duplicates_empty_sets_and_shared_dispatches(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import compare_protocol as cp

        def job(i, checkout="/c%d", dispatch=None, **kw):
            row = {"i": i, "checkout": checkout % i, "ok": True, "status": "completed", "attempts": 1, "dispatch": dispatch or "ctx_%d" % i, "completed_at": 1.0}
            row.update(kw)
            return row

        def arm(*jobs, heavy=0):
            return {"ran": True, "launch": {"items": list(jobs)}, "heavy": {"succeeded": heavy}}
        intended = {(0, "/c0"), (1, "/c1")}
        good = cp.compare(intended, {"baseline": arm(job(0), job(1)), "candidate": arm(job(0, dispatch="ctx_a"), job(1, dispatch="ctx_b"))}, 0)
        self.assertTrue(good["valid"], good)
        # same count, different job in the candidate (index 1 on another checkout)
        other = cp.compare(intended, {"baseline": arm(job(0), job(1)), "candidate": arm(job(0, dispatch="ctx_a"), job(1, checkout="/other%d", dispatch="ctx_b"))}, 0)
        self.assertFalse(other["valid"])
        dup = cp.compare(intended, {"baseline": arm(job(0), job(1)), "candidate": arm(job(0, dispatch="ctx_a"), job(0, dispatch="ctx_b"))}, 0)
        self.assertFalse(dup["valid"])
        self.assertIn("duplicate jobs", dup["reason"])
        shared = cp.compare(intended, {"baseline": arm(job(0), job(1)), "candidate": arm(job(0), job(1))}, 0)      # same dispatch ids in both arms
        self.assertFalse(shared["valid"])
        self.assertIn("more than one job/arm", shared["reason"])
        twice = cp.compare(intended, {"baseline": arm(job(0), job(1, attempts=2)), "candidate": arm(job(0, dispatch="ctx_a"), job(1, dispatch="ctx_b"))}, 0)
        self.assertFalse(twice["valid"])
        missing_id = cp.compare(intended, {"baseline": arm(job(0), job(1)), "candidate": arm(job(0, dispatch="ctx_a"), job(1, dispatch=None) | {"dispatch": None})}, 0)
        self.assertFalse(missing_id["valid"])
        self.assertFalse(cp.compare(set(), {"baseline": arm(), "candidate": arm()}, 0)["valid"])                 # 0/0
        heavy = cp.compare(intended, {"baseline": arm(job(0), job(1), heavy=1), "candidate": arm(job(0, dispatch="ctx_a"), job(1, dispatch="ctx_b"), heavy=2)}, 2)
        self.assertFalse(heavy["valid"])

    def test_receipt_and_show_parsers_reject_the_installed_non_success_shapes(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import compare_protocol as cp
        ok = {"ok": True, "result": {"dispatchId": "ctx_1", "taskId": "task_1", "runId": "run_1", "state": "ready"}}
        self.assertTrue(cp.parse_start("baseline", 0, json.dumps(ok))["ok"])
        for label, exit_code, text in (("exit1_with_ok_body", 1, json.dumps(ok)), ("not json", 0, "worker started"),
                                       ("ok false", 0, json.dumps(dict(ok, ok=False))),
                                       ("failed state", 0, json.dumps({"ok": True, "result": dict(ok["result"], state="failed")})),
                                       ("unknown", 0, json.dumps({"ok": True, "result": dict(ok["result"], state="outcome_unknown")})),
                                       ("unobserved", 0, json.dumps({"ok": True, "result": dict(ok["result"], turnStart="unobserved")})),
                                       ("blank id", 0, json.dumps({"ok": True, "result": dict(ok["result"], dispatchId="  ")}))):
            with self.subTest(label=label):
                self.assertFalse(cp.parse_start("baseline", exit_code, text)["ok"], label)
        launched = {"verdict": "launched", "code": "launched", "dispatch": {"dispatch": "ctx_1", "task": "task_1", "run": "run_1", "state": "ready"}}
        self.assertTrue(cp.parse_start("candidate", 0, json.dumps(launched))["ok"])
        for bad in ({"verdict": "refused", "code": "route_pressure"}, dict(launched, dispatch=dict(launched["dispatch"], accepted_unobserved=True)),
                    dict(launched, dispatch={"state": "ready"})):
            self.assertFalse(cp.parse_start("candidate", 0, json.dumps(bad))["ok"])
        self.assertEqual(cp.parse_start("candidate", 5, json.dumps({"verdict": "start_outcome_unknown", "code": "start_outcome_unknown"}))["status"], "ambiguous")

        def show(outcome="succeeded", dispatch="completed", status="completed", done="2026-11-24 16:09:00", task="task_1", ws="/tmp"):
            return {"dispatch": {"id": "ctx_1", "taskId": task, "status": status, "createdAt": "2026-11-24 16:08:35", "completedAt": done},
                    "worker": {"worktreeId": "r::" + ws}, "projection": {"id": "ctx_1", "outcome": outcome, "stage": {"dispatch": dispatch, "detail": "settled"}}}
        want = {"dispatch": "ctx_1", "task": "task_1"}
        self.assertEqual(cp.classify_show(show(), want, "/tmp")[0], "success")
        self.assertEqual(cp.classify_show(show("in_progress", "dispatched", "dispatched", None), want, "/tmp")[0], "in_progress")
        for label, record, verdict in (("failed", show("failed", "failed", "failed"), "failed"), ("other outcome", show("cancelled"), "invalid"),
                                       ("no completedAt", show(done=None), "invalid"), ("wrong task", show(task="task_9"), "invalid"),
                                       ("wrong checkout", show(ws="/elsewhere"), "invalid"), ("status not completed", show(status="dispatched"), "invalid")):
            with self.subTest(label=label):
                self.assertEqual(cp.classify_show(record, want, "/tmp")[0], verdict)

    def test_endpoint_authorization_modes_are_guarded(self):
        out = os.path.join(self.root, "o")
        base = [sys.executable, SCRIPT, "--baseline", self.baseline, "--candidate", ROOT, "--profile", "personal", "--spec", self.cmp_spec, "--worktrees"] + self.wts + ["--out", out]
        env = {k: v for k, v in os.environ.items() if not k.startswith("CONDUCTOR_COMPARE")}
        self.assertEqual(subprocess.run(base + ["--mode", "native"], capture_output=True, text=True, env=env).returncode, 2)
        self.assertEqual(subprocess.run(base, capture_output=True, text=True, env=env).returncode, 2)                  # fixture needs its own declaration
        self.assertEqual(self.starts(), [])
        dup = subprocess.run(base[:-2] + [self.wts[0], self.wts[0], "--out", out], capture_output=True, text=True, env=dict(env, CONDUCTOR_COMPARE_FIXTURE="disposable-endpoints"))
        self.assertEqual(dup.returncode, 2)                                                                              # a duplicate job is refused up front
