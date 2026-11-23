import json
import unittest
from unittest import mock

from conductor_orca import health_digest as hd
from conductor_orca import health_scan as hs
from tests.health_fixtures import (CFG, NOW, FakeRun, base_inputs, dispatch_link, item, line, ms, usage, usage_report)

PR = "img2threejs/img2#12"
PR_URL = "https://github.com/img2threejs/img2/pull/12"


def judge_lane(item_no, lane):
    return {"ts": "2026-11-23T08:00:00+00:00", "profile": "personal", "item": item_no, "purpose": "lane",
            "answers": {"lane": {"type": "choice", "choice": lane, "confidence": 0.9}}}


def gh_run(checks="SUCCESS", merged=False, state="OPEN"):
    reply = {"state": "MERGED" if merged else state, "isDraft": False, "mergedAt": "2026-11-23T09:00:00Z" if merged else None,
             "statusCheckRollup": [{"status": "COMPLETED", "conclusion": checks}] if checks else []}
    return FakeRun({"gh pr view": reply})


def tasks_for(items, ledger=None, judge=None, nho=None, run=None, workers=None):
    inputs = base_inputs(items={"personal": items, "__nho__": nho or []}, ledger=ledger or [], judge_log=judge or [],
                         workers=workers or [])
    return hd.build_tasks(inputs, CFG, NOW, run or FakeRun())[0], inputs


def report_for(inputs):
    return hs.evaluate(inputs, CFG)


def full_pipeline_ledger(item_no, pr=PR, ci="pass", review="accept", merged_ok=True):
    return [line(item=item_no, dispatch="plan%d" % item_no, role="plan"),
            line(item=item_no, dispatch="code%d" % item_no, role="implement", pr=pr,
                 tests={"red": True, "green": True, "verify": "pass", "e2e": "n/a", "ci": ci}),
            line(item=item_no, dispatch="ver%d" % item_no, role="verify", model_actual="devin/claude-opus-5-5",
                 tests={"verify": "pass"}),
            line(item=item_no, dispatch="rev%d" % item_no, role="review", model_actual="devin/claude-opus-5-5",
                 review=review, outcome="accepted" if review == "accept" else "send_back")]


class NoTasks(unittest.TestCase):
    def test_exact_sentence_and_system_line(self):
        tasks, inputs = tasks_for([])
        text = hd.compose(tasks, report_for(inputs), ["personal", "nho"])
        self.assertEqual(text.splitlines()[0], "Hôm nay không có task nào được giao.")
        self.assertEqual(text.splitlines()[1], "Hệ thống: xanh")
        self.assertEqual(len(text.splitlines()), 2)

    def test_old_done_items_do_not_count(self):
        old = item(1, "done", closedAt=ms(hours=80), updatedAt=ms(hours=80))
        tasks, _ = tasks_for([old])
        self.assertEqual(tasks, [])


class Lanes(unittest.TestCase):
    def test_mixed_lanes_progress_and_status(self):
        items = [item(1, title="Fix typo"), item(2, title="New feature"), item(3, title="Auth change")]
        ledger = [
            # tiny: no design stages, code accepted, tests green, waiting for review
            line(item=1, dispatch="c1", role="implement", tests={"red": True, "green": True, "verify": "pass", "e2e": "n/a"}),
            # normal: plan accepted, code accepted (1/1), not yet tested
            line(item=2, dispatch="p2", role="plan"), line(item=2, dispatch="c2", role="implement"),
            # high risk: plan accepted only
            line(item=3, dispatch="p3", role="plan"),
        ]
        judge = [judge_lane(1, "tiny"), judge_lane(2, "normal"), judge_lane(3, "high-risk")]
        tasks, inputs = tasks_for(items, ledger, judge)
        by = {t["number"]: t for t in tasks}
        self.assertEqual(by[1]["lane"], "tiny")
        labels = [s["label"].split(" (")[0] for s in by[1]["view"]["stages"]]
        self.assertEqual([s["sym"] for s in by[1]["view"]["stages"][1:3]], ["—", "—"])
        self.assertEqual(by[1]["view"]["progress"].split(" · ")[0], "3/6")      # intake, code, test of 6 applicable
        self.assertEqual(by[1]["view"]["status"], "Đang review")
        self.assertTrue(by[2]["view"]["progress"].startswith("4/8 · Test"))
        self.assertTrue(by[3]["view"]["progress"].startswith("2/8 · Bạn duyệt thiết kế"))
        self.assertIn("high-risk", by[3]["lane"])
        text = hd.compose(tasks, report_for(inputs), ["personal", "nho"])
        self.assertIn("| Task | Trạng thái | Tiến độ | Việc tiếp theo / cần ai | Link |", text)
        self.assertEqual(text.count("### "), 1)
        self.assertLess(len(text), 3500)

    def test_needs_owner_design_approval(self):
        items = [item(4, "needs_you", title="Design", question={"text": "Duyệt thiết kế?", "options": ["Duyệt", "Sửa"]})]
        tasks, inputs = tasks_for(items, [line(item=4, dispatch="p4", role="plan")], [judge_lane(4, "normal")])
        view = tasks[0]["view"]
        self.assertEqual(view["status"], "Chờ bạn duyệt")
        self.assertTrue(view["next"].startswith("Bạn: Duyệt thiết kế?"))
        text = hd.compose(tasks, report_for(inputs), ["personal", "nho"])
        self.assertIn("Cần bạn quyết:", text)
        self.assertIn("[Duyệt/Sửa]", text)

    def test_unknown_lane_never_invented(self):
        tasks, _ = tasks_for([item(5)], [line(item=5, dispatch="c5")])
        self.assertIsNone(tasks[0]["lane"])
        view = tasks[0]["view"]
        design = [s for s in view["stages"] if s["label"] == "Thiết kế"][0]
        self.assertEqual(design["sym"], "?")


class StuckAndFailed(unittest.TestCase):
    def test_idle_item_is_stuck_with_reason(self):
        tasks, inputs = tasks_for([item(6, hours_idle=30, title="Silent")], [line(item=6, dispatch="p6", role="plan")],
                                  [judge_lane(6, "normal")])
        view = tasks[0]["view"]
        self.assertEqual(view["status"], "Kẹt")
        self.assertIn("im lặng 30 giờ", view["progress"])
        self.assertTrue(view["next"].startswith("Nho:"))

    def test_failed_worker_and_ghost_worker_are_errors(self):
        failed = item(7, links=[dispatch_link("ctx_f", "failed", settled_hours=1)], title="Boom")
        ghost = item(8, links=[dispatch_link("ctx_g", "working")], title="Ghost")
        workers = [{"dispatchId": "ctx_g", "liveness": "exited"}]
        tasks, _ = tasks_for([failed, ghost], [line(item=7, dispatch="p7", role="plan"), line(item=8, dispatch="p8", role="plan")],
                             [judge_lane(7, "normal"), judge_lane(8, "normal")], workers=workers)
        states = {t["number"]: t["view"]["status"] for t in tasks}
        self.assertEqual(states, {7: "Lỗi", 8: "Lỗi"})
        self.assertIn("worker", tasks[0]["view"]["next"])

    def test_same_vendor_reviewer_is_flagged(self):
        ledger = [line(item=9, dispatch="p9", role="plan"), line(item=9, dispatch="c9", role="implement",
                  tests={"red": True, "green": True, "verify": "pass"}),
                  line(item=9, dispatch="r9", role="review", model_actual="openai-codex/gpt-6-astra", review="accept")]
        tasks, _ = tasks_for([item(9)], ledger, [judge_lane(9, "normal")])
        self.assertEqual(tasks[0]["view"]["status"], "Lỗi")
        self.assertIn("cùng hãng", tasks[0]["view"]["progress"])

    def test_not_started_planned_item(self):
        tasks, _ = tasks_for([item(10, "planned", hours_idle=1)])
        self.assertEqual(tasks[0]["view"]["status"], "Chưa bắt đầu")


class LinksAndCi(unittest.TestCase):
    def test_real_pr_link_ready_to_merge(self):
        tasks, inputs = tasks_for([item(11, title="Feature")], full_pipeline_ledger(11), [judge_lane(11, "normal")], run=gh_run("SUCCESS"))
        view = tasks[0]["view"]
        self.assertEqual(view["status"], "Sẵn sàng merge")
        self.assertEqual(view["links"], [("PR #12", PR_URL)])
        self.assertEqual(view["next"], "Bạn: duyệt và merge PR")
        text = hd.compose(tasks, report_for(inputs), ["personal", "nho"])
        self.assertIn("[PR #12](%s)" % PR_URL, text)
        plain = hd.compose(tasks, report_for(inputs), ["personal", "nho"], md=False)
        self.assertIn("PR #12: " + PR_URL, plain)
        self.assertNotIn("|---", plain)

    def test_ci_pending_failed_and_merged(self):
        pending = tasks_for([item(12)], full_pipeline_ledger(12, ci="pending"), [judge_lane(12, "normal")], run=gh_run("", state="OPEN"))
        # no checks reported by gh -> falls back to the ledger's ci field
        self.assertEqual(pending[0][0]["view"]["status"], "Chờ CI")
        red = tasks_for([item(13)], full_pipeline_ledger(13), [judge_lane(13, "normal")], run=gh_run("FAILURE"))
        self.assertEqual(red[0][0]["view"]["status"], "Lỗi")
        merged = tasks_for([item(14, "done", closedAt=ms(hours=1), updatedAt=ms(hours=1))], full_pipeline_ledger(14),
                           [judge_lane(14, "normal")], run=gh_run("SUCCESS", merged=True))
        self.assertEqual(merged[0][0]["view"]["status"], "Đã merge")

    def test_missing_link_is_a_dash_and_gh_failure_is_unknown_not_invented(self):
        ledger = [line(item=15, dispatch="p15", role="plan")]
        tasks, inputs = tasks_for([item(15)], ledger, [judge_lane(15, "normal")])
        self.assertEqual(tasks[0]["view"]["links"], [])
        self.assertTrue(hd.compose(tasks, report_for(inputs), ["personal"]).splitlines()[3].endswith("| — |"))
        offline = tasks_for([item(16)], full_pipeline_ledger(16, ci="n/a"), [judge_lane(16, "normal")], run=FakeRun())
        ci_stage = [s for s in offline[0][0]["view"]["stages"] if s["label"].startswith("PR")][0]
        self.assertEqual(ci_stage["sym"], "?")
        self.assertNotIn("Sẵn sàng merge", offline[0][0]["view"]["status"])

    def test_item_urls_become_links_without_inventing_any(self):
        desc = "Tư vấn: https://claude.ai/artifact/AbC123 và thiết kế https://github.com/o/r/blob/main/docs/design/x.md."
        tasks, _ = tasks_for([item(17, description=desc)])
        labels = [l[0] for l in tasks[0]["view"]["links"]]
        self.assertEqual(labels, ["Artifact", "Thiết kế"])


class NhoAndLimits(unittest.TestCase):
    def test_nho_item_checklist_from_done_means(self):
        done_means = "Collector chỉ mở loopback. Phoenix nhận trace từ OMP; Dashboard hiển thị chỉ số."
        nho = [item(5, title="Quan sát", doneMeans=done_means), item(6, "done", title="Xong rồi", doneMeans="Một. Hai.",
                                                                  closedAt=ms(hours=2), updatedAt=ms(hours=2))]
        tasks, inputs = tasks_for([], nho=nho)
        by = {t["number"]: t for t in tasks}
        self.assertEqual([s["label"] for s in by[5]["view"]["stages"]],
                         ["Collector chỉ mở loopback", "Phoenix nhận trace từ OMP", "Dashboard hiển thị chỉ số"])
        self.assertEqual({s["sym"] for s in by[5]["view"]["stages"]}, {"☐"})
        self.assertIn("chưa rõ", by[5]["view"]["progress"])
        self.assertEqual(by[6]["view"]["progress"], "2/2 · xong")
        self.assertEqual(by[6]["view"]["status"], "Xong")
        text = hd.compose(tasks, report_for(inputs), ["nho"])
        self.assertIn("### Nền tảng (Nho)", text)

    def test_profile_filter_and_system_red_and_quota_line(self):
        inputs = base_inputs(items={"personal": [item(1)], "__nho__": [item(2)]}, docker_rc=1,
                             usage=usage(usage_report("devin", limit_reached=True)))
        tasks = hd.build_tasks(inputs, CFG, NOW, FakeRun())[0]
        text = hd.compose([t for t in tasks if t["profile"] == "nho"], hs.evaluate(inputs, CFG), ["nho"])
        self.assertNotIn("Personal", text)
        self.assertIn("Hệ thống: đỏ", text)
        self.assertIn("Docker", text)
        self.assertIn("Quota: provider devin", text)

    def test_quota_line_absent_when_healthy(self):
        tasks, inputs = tasks_for([item(1)])
        self.assertNotIn("Quota:", hd.compose(tasks, report_for(inputs), ["personal"]))

    def test_stays_under_3500_characters_with_many_tasks(self):
        items = [item(n, title="Một tên task khá dài để chiếm chỗ %d" % n, description="https://claude.ai/artifact/x%d" % n)
                 for n in range(1, 60)]
        tasks, inputs = tasks_for(items, judge=[judge_lane(n, "normal") for n in range(1, 60)])
        text = hd.compose(tasks, report_for(inputs), ["personal", "nho"])
        self.assertLessEqual(len(text), 3500)
        self.assertIn("Hệ thống:", text.splitlines()[-1])

    def test_unknown_profile_option_is_an_error(self):
        with mock.patch.object(hd, "gather", return_value=base_inputs()), \
                mock.patch.object(hd, "load_policy", return_value={"profiles": {"personal": {"company": "personal", "status": "active"}}}):
            with self.assertRaises(ValueError):
                hd.run_digest(CFG, NOW, only="nobody", run=FakeRun(), ledger=[], judge_log=[])


if __name__ == "__main__":
    unittest.main()
