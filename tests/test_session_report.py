import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from conductor_orca import session_report

ROOT = Path(__file__).resolve().parents[1]
START = "2026-12-26T00:00:00Z"
END = "2026-12-28T00:00:00Z"
MARKER = "PRIVATE_SESSION_MARKER"


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def launch(dispatch, cwd, *, ts=START, harness="omp", lineage=None, role="implement", **extra):
    return dict(company="personal", item=3, dispatch=dispatch, task="task_" + dispatch, lineage=lineage or dispatch,
                ts=ts, dispatch_event="dispatch", model_launched=("openai-codex/gpt-test:high" if harness == "omp"
                else "anthropic/claude-test:high"), role=role, worktree_path=str(cwd), outcome="pending", **extra)


def fmt(seconds):
    return f"2026-12-26T00:{seconds // 60:02}:{seconds % 60:02}Z"


def omp_msg(seconds, role, **message):
    return dict(type="message", timestamp=fmt(seconds), id=f"m-{seconds}", message=dict(role=role, **message))


def claude_msg(cwd, seconds, role, **message):
    return dict(type=role, timestamp=fmt(seconds), cwd=str(cwd), message=dict(role=role, **message))


class SessionReportTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.omp = self.root / "omp"
        self.claude = self.root / "claude"
        self.path = self.root / "ledger.jsonl"
        self.home = self.root / "home"
        self.work = self.home / "work"
        self.fake = self.root / "orca"
        self.fake.write_text(f"""#!{sys.executable}
import json, os, sys
key = sys.argv[sys.argv.index('--dispatch') + 1]
status = json.loads(os.environ['WORKERS']).get(key)
if status:
    fields = {{'status': status}} if isinstance(status, str) else status
    print(json.dumps({{'ok': True, 'result': {{'dispatch': {{'id': key, 'taskId': 'task_' + key,
        'completedAt': '{fmt(1500)}', **fields}}, 'worker': {{'state': 'succeeded', 'message': '{MARKER}'}}}}}}))
else:
    print('{MARKER}', file=sys.stderr)
    sys.exit(1)
""", encoding="utf-8")
        self.fake.chmod(0o700)

    def omp_session(self, cwd, name="test", seconds=0, messages=None):
        path = self.omp / ("/" + str(cwd.relative_to(self.home))).replace("/", "-") / (name + ".jsonl")
        write_rows(path, [dict(type="title", title=MARKER),
                          dict(type="session", id=name, cwd=str(cwd), timestamp=fmt(seconds)),
                          *(messages if messages is not None else [omp_msg(seconds + 1, "user", content=MARKER)])])
        return path

    def claude_session(self, cwd, name="test", seconds=0):
        path = self.claude / re.sub(r"[^a-zA-Z0-9-]", "-", str(cwd)) / (name + ".jsonl")
        write_rows(path, [claude_msg(cwd, seconds, "user", content=MARKER)])
        return path

    def run_report(self, rows, workers=None, *flags):
        write_rows(self.path, rows)
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        result = subprocess.run([sys.executable, "-I", "-B", ROOT / "bin/session-report", "--ledger", self.path,
                                 "--omp-sessions", self.omp, "--claude-projects", self.claude, "--as-of", END,
                                 "--by-task", *flags], capture_output=True, text=True, timeout=10,
                                env=dict(os.environ, HOME=str(self.home), ORCA=str(self.fake),
                                         WORKERS=json.dumps(workers or {})))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(MARKER, result.stdout + result.stderr)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.root.rglob("*")}, before)
        return json.loads(result.stdout)

    def test_missing_ambiguous_reused_company_collision_and_profile(self):
        a, b, c, d = (self.work / name for name in ("a", "b", "c", "d"))
        self.omp_session(a, "a1")
        self.omp_session(a, "a2", 30)
        self.omp_session(b)
        self.omp_session(d)
        other = dict(launch("foreign", d), company="other")
        report = self.run_report([launch("a", a), launch("b1", b), launch("b2", b, ts=fmt(120)),
                                  launch("c", c), launch("d", d), other])
        self.assertEqual(report["profile"], "personal")
        self.assertEqual(report["days"], 7)
        self.assertEqual(report["total"]["attempts"], 5)
        self.assertEqual(report["total"]["coverage"], {"ambiguous": 1, "reused": 2, "unmatched": 1,
                                                        "scope_excluded": 1})
        self.assertEqual(report["total"]["metrics"]["model_calls"]["total"], "NA")

    def test_later_reuse_outside_match_window_does_not_bill_first_run(self):
        self.omp_session(self.work, messages=[omp_msg(1, "user", content=MARKER),
                                              omp_msg(1000, "user", content=MARKER)])
        report = self.run_report([launch("first", self.work), launch("later", self.work, ts=fmt(950))])
        self.assertEqual(report["total"]["coverage"], {"reused": 1, "unmatched": 1})

    def test_omp_metrics_include_agent_sessions_aux_requests_and_tool_starts(self):
        usage = dict(input=11, output=5, cacheRead=23, cacheWrite=2, cost={"total": .3})
        calls = [dict(type="toolCall", id="tool-1", arguments={"marker": MARKER}),
                 dict(type="toolCall", id="no-result", arguments={"marker": MARKER})]
        path = self.omp_session(self.work, messages=[omp_msg(1, "user", content=MARKER),
            omp_msg(61, "assistant", usage=usage, model="gpt-test", content=calls),
            omp_msg(62, "toolResult", toolCallId="tool-1", isError=True, content=MARKER),
            dict(type="model_usage", timestamp=fmt(63), id="aux", model="decision", usage=usage,
                 completion={"prompt": MARKER, "reply": MARKER}),
            omp_msg(1023, "assistant", model="gpt-test", usage=usage, content=MARKER)])
        child = path.with_suffix("") / "child.jsonl"
        write_rows(child, [dict(type="session", timestamp=fmt(40), cwd=str(self.work), parentSession=str(path)),
                          omp_msg(60, "assistant", model="child-model", usage=usage, content=MARKER),
                          omp_msg(61, "toolResult", toolCallId="child-tool", isError=False, content=MARKER)])
        write_rows(child.with_suffix("") / "grandchild.jsonl", [dict(type="session", timestamp=fmt(45), cwd=str(self.work)),
                    omp_msg(60, "assistant", model="grandchild-model", usage=usage, content=MARKER)])
        row = launch("parent", self.work, repair_round=2)
        report = self.run_report([row], {"parent": "completed"})
        total = report["total"]
        self.assertEqual(total["coverage"], {"matched": 1})
        self.assertEqual((total["active_s"]["p50"], total["wall_s"]["p95"]), (62, 1022))
        for key, value in dict(model_calls=5, input_tokens=55, output_tokens=25, cache_read_tokens=115,
                               cache_write_tokens=10, tool_calls=3, tool_errors=1, repair_rounds=2).items():
            self.assertEqual(total["metrics"][key]["total"], value, key)
        self.assertAlmostEqual(total["metrics"]["omp_api_estimate_usd"]["total"], 1.5)
        self.assertEqual(total["metrics"]["paid_usd"]["total"], "NA")
        self.assertEqual(report["by_task"][0]["lineage"], "parent")
        self.assertEqual(report["attempts"][0]["observed_models"], ["child-model", "decision", "gpt-test", "grandchild-model"])

    def test_claude_deduplicates_fragments_and_includes_subagents_without_pricing(self):
        usage = dict(input_tokens=2, output_tokens=9, cache_read_input_tokens=4, cache_creation_input_tokens=3)
        path = self.claude_session(self.work)
        with path.open("a", encoding="utf-8") as f:
            for second, tokens, content in ((5, 1, [{"type": "tool_use", "id": "tool-id", "input": MARKER}]),
                                             (8, 9, [{"type": "tool_use", "id": "tool-id", "input": MARKER}])):
                print(json.dumps(claude_msg(self.work, second, "assistant", id="response", model="claude-test",
                                             usage=dict(usage, output_tokens=tokens), content=content)), file=f)
            tool = {"type": "tool_result", "tool_use_id": "tool-id", "is_error": True, "content": MARKER}
            print(json.dumps(claude_msg(self.work, 9, "user", content=[tool, tool])), file=f)
        write_rows(path.with_suffix("") / "subagents/agent-child.jsonl", [claude_msg(self.work, 6, "assistant",
                  id="child-response", model="claude-test", usage=usage, content=MARKER)])
        report = self.run_report([launch("claude", self.work, harness="claude")])
        metrics = report["total"]["metrics"]
        self.assertEqual([metrics[k]["total"] for k in ("model_calls", "output_tokens", "tool_calls", "tool_errors",
                                                      "omp_api_estimate_usd")], [2, 18, 1, 1, "NA"])

    def test_final_rate_and_overdue_proposals_do_not_treat_worker_done_as_acceptance(self):
        review = launch("review", self.work, role="review", lineage="shared")
        repair = launch("repair", self.work / "repair", lineage="shared", repair_round=1)
        pending = launch("pending", self.work / "pending")
        same_job = launch("older", self.work / "older", lineage="shared", ts="2026-12-25T00:00:00Z")
        rows = [review, dict(review, dispatch_event=None, outcome="send_back"), repair, pending, same_job,
                dict(same_job, dispatch_event=None, outcome="accepted"),
                dict(repair, dispatch_event=None, event_type="run", outcome="pending", tests={"verify": "pass"})]
        result = self.run_report(rows, {"review": "completed", "pending": "completed", "repair": "completed"})
        success = result["total"]["success"]
        self.assertEqual((success["final"], success["missing"], success["fraction"]), (1, 2, 1.0))
        self.assertEqual(success["review_send_back"], 1)
        overdue = {r["dispatch"]: r for r in result["overdue"]}
        self.assertEqual(set(overdue), {"pending", "repair"})
        self.assertEqual(overdue["pending"]["run_status"], "succeeded")
        self.assertEqual(overdue["pending"]["proposed_outcome"], "NA")
        self.assertEqual(overdue["repair"]["proposed_outcome"], "accepted")
        self.assertEqual(overdue["repair"]["evidence"]["tests"], {"verify": "pass"})

    def test_only_activity_inside_orca_dispatch_counts_even_if_journal_continues(self):
        usage = dict(input=7, output=2, cacheRead=0, cacheWrite=0)
        self.omp_session(self.work, messages=[
            omp_msg(1, "assistant", usage=usage, model="before-dispatch", content=MARKER),
            omp_msg(12, "user", content=MARKER),
            omp_msg(30, "assistant", usage=usage, model="gpt-test", content=MARKER),
            omp_msg(90, "assistant", usage=usage, model="continued-manually", content=MARKER)])
        row = launch("bounded", self.work)
        workers = {"bounded": dict(status="completed", dispatchedAt="2026-12-26 00:00:10", completedAt=fmt(60))}
        result = self.run_report([row], workers)
        [attempt] = result["attempts"]
        self.assertEqual((attempt["model_calls"], attempt["wall_s"], attempt["observed_models"]), (1, 18, ["gpt-test"]))
        self.assertEqual(attempt["completed_at"], fmt(60))

    def test_direct_proposal_does_not_wait_24h_and_respects_as_of(self):
        ended = launch("ended", self.work)
        future = launch("future", self.work / "future")
        test_rows = [dict(row, dispatch_event=None, tests={"verify": "pass"}) for row in (ended, future)]
        workers = {"ended": dict(status="completed", completedAt="2026-12-27T23:00:00Z"),
                   "future": dict(status="completed", completedAt="2026-12-28T00:00:01Z")}
        result = self.run_report([ended, future, *test_rows], workers)
        self.assertEqual(result["overdue"], [])
        self.assertEqual([(x["dispatch"], x["proposed_outcome"]) for x in result["proposals"]],
                         [("ended", "accepted")])
        self.assertEqual(result["total"]["run_states"], {"succeeded": 1, "in_progress": 1})

    def test_unpriced_omp_call_stays_na(self):
        self.omp_session(self.work, messages=[omp_msg(3, "assistant", model="unpriced",
            usage={"input": 1, "output": 2, "cacheRead": 0, "cacheWrite": 0, "cost": {"total": 0}})])
        result = self.run_report([launch("unpriced", self.work)])
        self.assertEqual(result["total"]["metrics"]["omp_api_estimate_usd"]["total"], "NA")
