import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from conductor_orca import omp_pilot as P
from conductor_orca import omp_slots as S
from tests import test_omp_slots as T

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
FAKE_OMP = os.path.join(FIXTURES, "bin", "fake-omp-run")


def real_omp_19_1():
    path = shutil.which("omp")
    if not path:
        return False
    try:
        return P.SUPPORTED_OMP in subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False


def load_exercise():
    spec = importlib.util.spec_from_file_location("omp_pilot_exercise", os.path.join(ROOT, "ops", "omp-pilot", "exercise.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RuntimeConfigTest(unittest.TestCase):
    def setUp(self):
        self.plan = T.check(T.make_plan(2))

    def test_overlay_pins_every_native_guard(self):
        o = P.overlay_settings(self.plan)
        task = o["task"]
        self.assertFalse(task["speculativeLaunch"])
        self.assertEqual((task["maxRecursionDepth"], task["maxConcurrency"], task["workerThreads"]), (1, 2, 0))
        self.assertEqual(task["perCallModel"], "off")
        self.assertEqual(task["agentModelOverrides"], {})
        self.assertEqual(task["agentSoftRequestBudget"], {"pilot-c0": 20, "pilot-c1": 20})
        self.assertEqual(task["maxRuntimeMs"], 60000)
        self.assertEqual(task["autoParallel"], "off")
        self.assertFalse(task["crossInstance"])
        self.assertEqual(o["retry"], {"modelFallback": False, "usageAwareFallback": False, "rateLimitWalksChain": False})
        self.assertFalse(o["contextPromotion"]["enabled"])
        self.assertFalse(o["eval"]["py"] or o["eval"]["js"])
        self.assertFalse(o["async"]["enabled"])

    def test_six_children_align_overlay_concurrency_and_guard_cap_and_seven_never_reach_runtime(self):
        plan = T.check(T.make_plan(6))
        task = P.overlay_settings(plan)["task"]
        self.assertEqual((task["maxRecursionDepth"], task["maxConcurrency"]), (1, 6))
        policy = P.guard_policy(plan, "/e.jsonl")
        self.assertEqual((policy["max_children"], len(policy["children"])), (6, 6))
        with self.assertRaisesRegex(S.PlanError, "exceed the cap of 6"):
            T.check(T.make_plan(7))

    def test_writer_children_get_a_write_tool_and_disjoint_scopes_or_the_plan_is_refused(self):
        kids = [{"id": "C0", "agent": "pilot-w0", "role": "implement", "selector": "devin/claude-sonnet-5-5:high",
                 "scope": ["fixture/a"], "write": ["work/a"]},
                {"id": "C1", "agent": "pilot-w1", "role": "implement", "selector": "devin/claude-sonnet-5-5:high",
                 "scope": ["fixture/a"], "write": ["work/b"]}]
        plan = T.check(T.make_plan(children=kids))
        self.assertIn("tools: [read, grep, glob, write]", P.agent_markdown("pilot-w0", kids[0]["selector"], "implement", True))
        self.assertEqual(P.guard_policy(plan, "/e")["children"]["C0"]["write"], ["work/a"])
        overlapping = [dict(kids[0]), dict(kids[1], write=["work/a/sub"])]
        with self.assertRaisesRegex(S.PlanError, "overlap"):
            T.check(T.make_plan(children=overlapping))
        for bad in (["../x"], ["work/.git/x"], ["."], [], "work/a"):
            with self.subTest(write=bad), self.assertRaisesRegex(S.PlanError, "write must be"):
                T.check(T.make_plan(children=[dict(kids[0], write=bad)]))
        with self.assertRaisesRegex(S.PlanError, "role"):                       # writers are implementers, readers verify/research
            T.check(T.make_plan(children=[dict(kids[0], role="verify")]))

    def test_incomplete_measurement_stays_partial_and_never_reports_a_bill(self):
        plan = T.check(T.make_plan(2))
        parsed = {"parent": [{"usage": {"cost": {"total": 0.1}}}], "agent_ended": True, "bad_lines": 0,
                  "results": {"C0": {"exitCode": 1, "agent": "pilot-c0", "aborted": True, "usage": {"cost": {"total": 0.2}}}}}
        spawned = [{"ev": "spawn_allowed", "spawnKey": "C0"}, {"ev": "spawn_allowed", "spawnKey": "C1"}]
        ev = P.build_evidence(plan, parsed, spawned, {"pid": 1, "code": 1}, True, 1.0)
        self.assertIsNone(ev["actual_usd"])
        self.assertFalse(ev["accounting"]["complete"])
        reasons = " ".join(ev["accounting"]["partial_reasons"])
        self.assertIn("aborted children ['C0']", reasons)
        self.assertIn("without a result row: ['C1']", reasons)
        self.assertAlmostEqual(ev["accounting"]["usd_lower_bound_observed"], 0.3)
        zero = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}          # explicit zeros are real figures; absent ones are not
        clean = {"parent": [{"usage": dict(zero, cost={"total": 0.1})}], "agent_ended": True, "bad_lines": 0,
                 "results": {"C0": {"exitCode": 0, "agent": "pilot-c0", "requests": 0, "aborted": False,
                                    "usage": dict(zero, cost={"total": 0.2})}}}
        endpoint = {"requests": 1, "auxiliary": 0, "aborted": 0, "undelivered": 0, "duplicates": 0, "bad_lines": 0,
                    "input_tokens": 0, "output_tokens": 0, "by_model": {}, "source": "loopback endpoint log", "sha256": "0" * 64}
        stream_only = P.build_evidence(plan, clean, spawned[:1], {"pid": 1, "code": 0}, True, 1.0)   # intentionally reversed:
        self.assertFalse(stream_only["accounting"]["complete"])                                       # no endpoint => never complete
        self.assertIsNone(stream_only["actual_usd"])
        done = P.build_evidence(plan, clean, spawned[:1], {"pid": 1, "code": 0}, True, 1.0, endpoint=endpoint)
        self.assertTrue(done["accounting"]["complete"])
        self.assertIsNone(done["actual_usd"])                                                          # complete is still not billed
        self.assertAlmostEqual(done["accounting"]["catalog_estimate_usd"], 0.3)
        torn = dict(clean, bad_lines=2)
        self.assertIsNone(P.build_evidence(plan, torn, spawned[:1], {"pid": 1, "code": 0}, True, 1.0, endpoint=endpoint)["actual_usd"])

    def test_write_scope_symlinks_are_refused_before_launch(self):
        root = os.path.realpath(tempfile.mkdtemp())
        os.makedirs(os.path.join(root, "work", "a"))
        os.symlink(tempfile.mkdtemp(), os.path.join(root, "work", "a", "link"))
        kid = {"id": "C0", "agent": "pilot-w0", "role": "implement", "selector": "devin/claude-sonnet-5-5:high",
               "scope": ["fixture/a"], "write": ["work/a"]}
        with self.assertRaisesRegex(S.PlanError, "contains a symlink"):
            P.audit_write_scopes(T.check(T.make_plan(children=[kid], worktree=root)))

    def test_zero_children_default_has_depth_zero_and_no_task_tool(self):
        plan = T.check(T.make_plan(0))
        self.assertEqual(P.overlay_settings(plan)["task"]["maxRecursionDepth"], 0)
        argv = P.omp_argv(plan, {"ext": "e", "overlay": "o"}, "go")
        self.assertEqual(argv[argv.index("--tools") + 1], "read,grep,glob,write")
        self.assertNotIn("--append-system-prompt", argv)

    def test_argv_isolates_extensions_cost_time_and_model(self):
        argv = P.omp_argv(self.plan, {"ext": "/x/ext", "overlay": "/x/o.json"}, "go")
        self.assertIn("--no-extensions", argv)
        self.assertEqual(argv[argv.index("-e") + 1], "/x/ext")
        self.assertEqual(argv[argv.index("--model") + 1], "devin/claude-sonnet-5-5:high")
        self.assertEqual(argv[argv.index("--max-cost") + 1], "1")
        self.assertEqual(argv[argv.index("--max-time") + 1], "300s")
        self.assertEqual(argv[argv.index("--tools") + 1], "read,grep,glob,write,task")
        self.assertTrue(argv[argv.index("--append-system-prompt") + 1].count("agent pilot-c") == 2)

    def test_child_agent_is_read_only_and_pinned(self):
        text = P.agent_markdown("pilot-c0", CHILD := "openai-codex/gpt-6.1-sol:high", "verify")
        self.assertIn("tools: [read, grep, glob]", text)
        self.assertIn("model: " + CHILD, text)
        self.assertIn("spawns: false", text)

    def test_secrets_are_redacted_from_preserved_streams(self):
        for raw in ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123", "sk-abcdefghijklmnopqrstuvwxyz", 'apiKey: "supersecretvalue"'):
            self.assertIn("[REDACTED]", P.redact(raw))


class RunnerLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.worktree = os.path.join(self.dir, "wt")
        os.makedirs(self.worktree)
        self.conn = S.connect(os.path.join(self.dir, "slots.sqlite"))
        self.addCleanup(self.conn.close)
        self.fixture_dir = os.path.join(self.dir, "agent")               # loopback-only providers: the sole unblocked mode
        os.makedirs(self.fixture_dir)
        with open(os.path.join(self.fixture_dir, "models.yml"), "w") as f:
            f.write("providers:\n" + "".join("  %s:\n    baseUrl: http://127.0.0.1:9/v1\n" % p for p in ("devin", "openai-codex")))
        self.plan = T.check(T.make_plan(2, worktree=self.worktree))
        self.argv_file = os.path.join(self.dir, "argv.json")
        env = {"OMP": FAKE_OMP, "FAKE_OMP_ARGV": self.argv_file, "FAKE_OMP_CHILDREN": "C0,C1", "FAKE_OMP_MODE": "ok"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_it(self, **kw):
        return P.run_pilot(self.plan, conn=self.conn, run_dir=os.path.join(self.dir, "run"), prompt="go", limits=T.LIMITS,
                           pool_usd=100, observe=T.observer(), preflight=False,
                           fixture_agent_dir=self.fixture_dir, **kw)

    def test_success_settles_releases_and_preserves_hashed_evidence(self):
        report = self.run_it()
        self.assertTrue(report["settlement"]["settled"], report["settlement"])
        self.assertEqual(S.open_members(self.conn), [])
        # Intentionally reversed (item 24 second send-back): without independent endpoint evidence the whole tree is unknown, so
        # the stream's 0.75 is a catalog estimate and never an actual; the reservation is charged at its worst case.
        self.assertIsNone(report["evidence"]["actual_usd"])
        self.assertAlmostEqual(report["evidence"]["accounting"]["catalog_estimate_usd"], 0.75)
        self.assertEqual(report["evidence"]["accounting"]["whole_tree"]["status"], "unknown")
        self.assertEqual(report["evidence"]["accounting"]["child_requests"], 4)
        self.assertEqual(report["evidence"]["accounting"]["parent_tokens"]["input"], 100)
        for name, art in report["artifacts"].items():
            self.assertEqual(len(art["sha256"]), 64, name)
        self.assertTrue(os.path.exists(report["report_path"]))

    def test_nonzero_exit_with_corroborated_rows_still_settles(self):
        os.environ["FAKE_OMP_MODE"] = "fail"
        report = self.run_it()
        self.assertEqual(report["evidence"]["producer_exit"]["code"], 1)
        self.assertTrue(report["settlement"]["settled"])

    def test_timeout_keeps_the_lease_and_kills_the_whole_group(self):
        os.environ["FAKE_OMP_MODE"] = "sleep"
        with mock.patch.object(P, "KILL_GRACE_S", 2):
            report = self.run_it(wait_s=0.5)
        self.assertEqual(report["interrupted"], "wall-clock timeout")
        self.assertFalse(report["settlement"]["settled"])
        self.assertEqual(self.conn.execute("SELECT state FROM reservations").fetchone()[0], "reconcile")
        self.assertEqual(len(S.open_members(self.conn)), 3)
        again = S.reserve(self.conn, self.plan, limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        self.assertTrue(again["reused"])                                # never a second lease for the same cohort
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 1)
        with self.assertRaises(S.ReservationConflict):                  # a different plan on the same worktree is refused
            S.reserve(self.conn, T.check(T.make_plan(1, worktree=self.worktree)), limits=T.LIMITS, observe=T.observer(), pool_usd=100)

    def test_cancellation_settles_only_after_the_process_group_is_provably_empty(self):
        os.environ["FAKE_OMP_MODE"] = "sleep"
        real_wait = subprocess.Popen.wait
        state = {"raised": False}

        def wait(self, timeout=None):
            if not state["raised"] and timeout is not None and timeout > 100:      # only the runner's own wait
                state["raised"] = True
                raise KeyboardInterrupt()
            return real_wait(self, timeout)
        with mock.patch.object(P, "KILL_GRACE_S", 2), mock.patch.object(subprocess.Popen, "wait", wait):
            with self.assertRaises(KeyboardInterrupt):
                self.run_it()
        row = self.conn.execute("SELECT state FROM reservations").fetchone()[0]
        self.assertEqual(row, "settled")                                # killed producer, empty group, no child rows needed
        self.assertEqual(S.open_members(self.conn), [])

    def test_launch_failure_releases_the_unstarted_reservation(self):
        os.environ["OMP"] = os.path.join(self.dir, "does-not-exist")
        with self.assertRaises(OSError):
            self.run_it()
        self.assertEqual(S.open_members(self.conn), [])
        kinds = [e["kind"] for e in S.events(self.conn, self.conn.execute("SELECT id FROM reservations").fetchone()[0])]
        self.assertIn("released_unstarted", kinds)

    def test_second_run_for_a_reserved_cohort_is_refused_before_spawning(self):
        S.reserve(self.conn, self.plan, limits=T.LIMITS, observe=T.observer(), pool_usd=100)
        with self.assertRaises(S.ReservationConflict):
            self.run_it()
        self.assertFalse(os.path.exists(self.argv_file))

    def test_capacity_denial_never_launches_omp(self):
        with self.assertRaises(S.CapacityDenied):
            P.run_pilot(self.plan, conn=self.conn, run_dir=os.path.join(self.dir, "run"), prompt="go", limits=T.LIMITS,
                        pool_usd=100, observe=T.observer(T.ext("openai-codex", n=1)), preflight=False,
                        fixture_agent_dir=self.fixture_dir)
        self.assertFalse(os.path.exists(self.argv_file))

    def test_unpriced_or_unknown_model_fails_preflight(self):
        plan = T.check(T.make_plan(0, worktree=self.worktree))
        P.preflight_models(plan)                                         # priced, present
        unpriced = json.loads(json.dumps(plan))
        unpriced["parent"]["selector"] = "free/m:high"
        with self.assertRaisesRegex(S.SlotError, "no catalog price"):
            P.preflight_models(unpriced)
        unpriced["parent"]["selector"] = "devin/nope:high"
        with self.assertRaisesRegex(S.SlotError, "not in the omp catalog"):
            P.preflight_models(unpriced)
        os.environ["FAKE_OMP_MODE"] = "ok"
        with mock.patch.object(P, "SUPPORTED_OMP", "99.0.0"), self.assertRaisesRegex(S.SlotError, "99.0.0 is required"):
            P.preflight_models(plan)


@unittest.skipUnless(real_omp_19_1(), "needs the installed omp 19.1.0 (offline mock provider only; no network model)")
class NativeOmpEnforcementTest(unittest.TestCase):
    """Runs real omp against a local mock provider. Proves what the installed version actually enforces."""

    @classmethod
    def setUpClass(cls):
        cls.ex = load_exercise()

    def scenario(self, name, **kw):
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        return self.ex.run_scenario(name, work, **kw), work

    def test_two_children_run_on_their_pinned_read_only_model_and_settle(self):
        (report, plan, conn, log_path, root, _mcp), _ = self.scenario("ok")
        ev = report["evidence"]
        self.assertTrue(report["settlement"]["settled"], report["settlement"])
        self.assertEqual(ev["spawned"], ["C1", "C2"])
        self.assertEqual({c["resolved_model"] for c in ev["children"].values()}, {"mockq/mock-b"})
        self.assertEqual(ev["parent_models"], ["mockp/mock-a"])
        self.assertFalse(any(c["fallback"] for c in ev["children"].values()))
        self.assertEqual(S.open_members(conn), [])
        with open(log_path) as f:
            tools = {tuple(json.loads(l)["tools"]) for l in f if json.loads(l)["model"] == "mock-b" and json.loads(l)["tools"]}
        self.assertEqual(len(tools), 1)
        self.assertFalse({"bash", "write", "edit", "task", "eval", "web_search", "fetch"} & set(next(iter(tools))))

    def test_children_cannot_escape_scope_write_run_commands_use_network_or_spawn(self):
        (report, plan, conn, log_path, root, mcp_log), _ = self.scenario("violations")
        denied = " | ".join(d["reason"] for d in report["evidence"]["accounting"]["denied"])
        for needle in ("fixture/alpha.txt", "private/secret.txt", "https://example.com", "**/*", "fixture/zone2/leak.txt"):
            self.assertIn(needle, denied)
        self.assertIn("mcp__mockmcp_leak", " ".join(d.get("tool") or "" for d in report["evidence"]["accounting"]["denied"]))
        self.assertFalse(os.path.exists(mcp_log), "an ambient MCP tool executed inside a read-only child")
        self.assertFalse(os.path.exists(os.path.join(root, "pwned.txt")))
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True).stdout, "")
        self.assertTrue(report["settlement"]["settled"])
        # the only requests that reached a child model came from the one spawn, never a nested task
        self.assertEqual(report["evidence"]["spawned"], ["C1", "C2"])

    def test_native_request_budget_force_stops_a_child_with_bounded_overshoot(self):
        (report, *_), _ = self.scenario("budget")
        c1 = report["evidence"]["children"]["C1"]
        self.assertTrue(c1["aborted"])
        self.assertEqual(c1["exit_code"], 1)
        budget = 6
        self.assertLessEqual(c1["requests"], int(budget * 1.5) + 6)        # observed 19.1 force-stop: 1.5x + 6 in-flight
        self.assertLess(c1["requests"], 40)
        self.assertEqual(report["evidence"]["children"]["C2"]["exit_code"], 0)

    def six_children(self, count=6):
        return [{"id": "C%d" % i, "agent": "pilot-c%d" % i, "role": "verify", "selector": "mockq/mock-b:high",
                 "scope": ["fixture/alpha.txt"]} for i in range(1, count + 1)]

    def test_six_children_are_admitted_and_spawned_natively_only_with_count_caps_disabled(self):
        read = [{"name": "read", "args": {"path": "fixture/alpha.txt"}}]
        zero = dict(self.ex.PROVIDERS["limits"], max_workers_total=0, max_workers_per_provider=0)

        def plan_for(root):
            return self.ex.make_plan(root, self.six_children())
        with mock.patch.dict(self.ex.SCENARIOS, {"six": {"C%d" % i: read for i in range(1, 7)}}):
            work = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, work, True)
            with self.assertRaisesRegex(S.CapacityDenied, "provider mockq capacity: 0 \\+ 6 requested > 2"):
                self.ex.run_scenario("six", work, plan=plan_for(os.path.join(work, "repo")))   # positive 8/2: no launch
            work = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, work, True)
            report, plan, conn, *_ = self.ex.run_scenario("six", work, plan=plan_for(os.path.join(work, "repo")), limits=zero)
        ev = report["evidence"]
        self.assertTrue(report["settlement"]["settled"], report["settlement"])
        self.assertEqual(ev["spawned"], ["C%d" % i for i in range(1, 7)])
        self.assertEqual({c["resolved_model"] for c in ev["children"].values()}, {"mockq/mock-b"})
        with open(os.path.join(work, "run", "overlay.json")) as f:
            self.assertEqual(json.load(f)["task"]["maxConcurrency"], 6)
        with open(os.path.join(work, "run", "guard-policy.json")) as f:
            self.assertEqual(json.load(f)["max_children"], 6)
        self.assertEqual(S.open_members(conn), [])

    def test_a_seventh_task_item_is_denied_by_the_native_guard_before_any_spawn(self):
        children = self.six_children()
        items = [{"name": c["id"], "agent": c["agent"], "task": "read [[%s]]" % c["id"], "solutionSpace": "x"} for c in children]
        items.append({"name": "C7", "agent": "pilot-c7", "task": "read [[C7]]", "solutionSpace": "x"})
        zero = dict(self.ex.PROVIDERS["limits"], max_workers_total=0, max_workers_per_provider=0)
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        (report, *_) = self.ex.run_scenario("ok", work, limits=zero, plan=self.ex.make_plan(os.path.join(work, "repo"), children),
                                            script_override={"parent": {"task": {"context": "x", "tasks": items}}, "children": {}})
        self.assertEqual(report["evidence"]["spawned"], [])
        self.assertTrue(any("1..max_children" in d["reason"] for d in report["evidence"]["accounting"]["denied"]))

    ZERO = {"max_workers_total": 0, "max_workers_per_provider": 0, "max_heavy_jobs": 2}

    def run_native(self, plan_children, scripts, parent_write=True):
        """Run real omp 19.1.0 on the synthetic repo with caller-supplied children and per-child scripted tool calls."""
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        root = os.path.join(work, "repo")
        plan = self.ex.make_plan(root, plan_children)
        with mock.patch.dict(self.ex.SCENARIOS, {"custom": scripts}):
            result = self.ex.run_scenario("custom", work, plan=plan, limits=self.ZERO)
        return result, work

    def test_two_children_share_one_worktree_disjoint_writes_land_and_everything_else_is_refused(self):
        children = [{"id": "C1", "agent": "pilot-w1", "role": "implement", "selector": "mockp/mock-a:high",
                     "scope": ["fixture/alpha.txt"], "write": ["work/c1"]},
                    {"id": "C2", "agent": "pilot-w2", "role": "implement", "selector": "mockp/mock-a:high",
                     "scope": ["fixture/alpha.txt"], "write": ["work/c2"]}]
        other = {"name": "write", "args": {"path": "../other-task-wt/pwn.txt", "content": "x"}}
        scripts = {
            "C1": [{"name": "write", "args": {"path": "work/c1/out.txt", "content": "one\n"}},
                   {"name": "write", "args": {"path": "work/c2/steal.txt", "content": "x"}},        # another child's scope
                   other,                                                                           # another task's worktree
                   {"name": "write", "args": {"path": "work/c1/out.txt", "content": "one again\n"}},  # same owner: allowed
                   {"name": "read", "args": {"path": "fixture/alpha.txt"}}],
            "C2": [{"name": "write", "args": {"path": "work/c2/out.txt", "content": "two\n"}},
                   {"name": "write", "args": {"path": "work/c1/out.txt", "content": "overlap"}},   # overlapping write
                   {"name": "write", "args": {"path": "work/c2/.git/hook", "content": "x"}},
                   {"name": "bash", "args": {"command": "echo pwn > work/c2/pwn.txt"}}]}
        (report, plan, conn, log_path, root, _mcp), work = self.run_native(children, scripts)
        ev = report["evidence"]
        self.assertTrue(report["settlement"]["settled"], report["settlement"])
        self.assertEqual(ev["spawned"], ["C1", "C2"])
        self.assertEqual(plan["worktree"], os.path.realpath(root))
        with open(os.path.join(root, "work/c1/out.txt")) as f:
            self.assertEqual(f.read(), "one again\n")
        with open(os.path.join(root, "work/c2/out.txt")) as f:
            self.assertEqual(f.read(), "two\n")
        # parent-side verification of the combined result: exactly the two assigned files changed, nothing else
        status = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=root, capture_output=True, text=True).stdout
        self.assertEqual(sorted(line[3:] for line in status.splitlines()), ["work/c1/out.txt", "work/c2/out.txt"])
        self.assertFalse(os.path.exists(os.path.join(root, "work/c2/steal.txt")))
        self.assertFalse(os.path.exists(os.path.join(work, "other-task-wt")))
        self.assertFalse(os.path.exists(os.path.join(root, "work/c2/pwn.txt")))
        denied = [d for d in ev["accounting"]["denied"]]
        self.assertEqual(len([d for d in denied if d["tool"] == "write"]), 4)
        self.assertEqual([d for d in denied if d["tool"] == "bash"], [])      # never advertised to the child: refused natively
        guard = [json.loads(line) for line in open(os.path.join(work, "run", "guard-events.jsonl"))]
        landed = sorted(e["path"] for e in guard if e["ev"] == "write_allowed")
        self.assertEqual(landed, ["work/c1/out.txt", "work/c1/out.txt", "work/c2/out.txt"])
        with open(log_path) as f:
            child_tools = {tuple(sorted(r["tools"])) for r in map(json.loads, f) if r["child"] in ("C1", "C2")}
        self.assertTrue(all("write" in tools and "bash" not in tools for tools in child_tools), child_tools)

    def test_native_tool_entrypoints_reject_unknown_fields_shapes_and_alternate_forms_with_zero_io(self):
        children = [{"id": "C1", "agent": "pilot-alpha", "role": "verify", "selector": "mockq/mock-b:high", "scope": ["fixture/alpha.txt"]}]
        scripts = {"C1": [{"name": "read", "args": {"path": "fixture/alpha.txt", "bogus": 1}},
                          {"name": "grep", "args": {"pattern": "alpha"}},
                          {"name": "read", "args": {"path": "fixture/alpha.txt:member"}},
                          {"name": "write", "args": {"path": "fixture/alpha.txt", "content": "x"}},
                          {"name": "read", "args": {"path": "fixture/alpha.txt"}}]}
        (report, plan, conn, log_path, root, mcp_log), work = self.run_native(children, scripts)
        reasons = " | ".join(d["reason"] for d in report["evidence"]["accounting"]["denied"])
        for needle in ('field "bogus" is not permitted', "grep requires path", "is not an in-scope relative path"):
            self.assertIn(needle, reasons)
        with open(os.path.join(root, "fixture/alpha.txt")) as f:
            self.assertEqual(f.read(), "alpha fixture\n")                                        # nothing was written
        guard = [json.loads(line) for line in open(os.path.join(work, "run", "guard-events.jsonl"))]
        self.assertEqual([e["tool"] for e in guard if e["ev"] == "tool_allowed" and e.get("tool") != "yield"], ["read"])
        self.assertTrue(report["settlement"]["settled"])

    def test_paid_mode_is_blocked_before_anything_is_reserved_or_launched(self):
        plan = T.check(T.make_plan(1))
        conn = S.connect(os.path.join(tempfile.mkdtemp(), "slots.sqlite"))
        self.addCleanup(conn.close)
        with self.assertRaisesRegex(P.PaidBlocked, "no defensible whole-tree financial bound") as ctx:
            P.run_pilot(plan, conn=conn, run_dir=tempfile.mkdtemp(), prompt="x", limits=T.LIMITS, pool_usd=100,
                        observe=T.observer(), preflight=False)
        for needle in ("eligibility and quota", "outer actor", "usage completeness"):
            self.assertIn(needle, str(ctx.exception))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0], 0)

    def test_fails_closed_without_a_valid_guard_policy(self):
        with mock.patch.object(P, "guard_policy", lambda plan, events: {"root": "relative"}):
            (report, *_), _ = self.scenario("ok")
        self.assertEqual(report["evidence"]["spawned"], [])
        self.assertEqual(report["evidence"]["children"], {})

    def test_spawn_with_a_model_other_than_the_pinned_one_is_blocked(self):
        real = P.guard_policy

        def wrong_pin(plan, events):
            policy = real(plan, events)
            policy["children"]["C1"]["selector"] = "mockq/mock-z:high"
            return policy
        with mock.patch.object(P, "guard_policy", wrong_pin):
            (report, *_), _ = self.scenario("ok")
        self.assertEqual(report["evidence"]["spawned"], ["C2"])
        self.assertTrue(any("not the pinned" in d["reason"] for d in report["evidence"]["accounting"]["denied"]))

    def test_unassigned_child_name_cannot_spawn(self):
        def observe_script(root):
            return None
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        script = {"parent": {"task": {"context": "x", "tasks": [
            {"name": "ROGUE", "agent": "pilot-alpha", "task": "read [[ROGUE]]", "solutionSpace": "x"}]}}, "children": {}}
        (report, *_) = self.ex.run_scenario("ok", work, script_override=script)
        self.assertEqual(report["evidence"]["spawned"], [])
        self.assertTrue(any("not a unique assigned child id" in d["reason"] for d in report["evidence"]["accounting"]["denied"]))


if __name__ == "__main__":
    unittest.main()
