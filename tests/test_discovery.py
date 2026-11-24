"""Discovery consumes runtime IDs, never caller-supplied Run lists or objectives."""
import copy
import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from conductor_orca.discovery import discover
from conductor_orca.compliance import main
from conductor_orca.schema import validate
from tests.test_compliance import NOW, inputs

RUNTIME = "066c2f09-f85f-46aa-89cc-e50ba93cedc3"
PRIVATE = "PRIVATE OBJECTIVE AND TASK TEXT"
EMPTY_SOURCES = ({"schema_version": 1, "bindings": []},
                 {"schema_version": 1, "records": []},
                 {"schema_version": 2, "observations": []})


def page(ids, cursor=None, runtime=RUNTIME):
    return {"ok": True, "_meta": {"runtimeId": runtime},
            "result": {"runs": [{"id": run, "objective": PRIVATE} for run in ids],
                       "nextCursor": cursor}}


def sample(run="run_new", dispatch="ctx_new", agent="omp"):
    inv, authority, evidence, telemetry = inputs(agent)
    old_dispatch = next(iter(inv["details"]))
    inv["run"] = run
    inv["run_confirmation"]["result"]["run"]["id"] = run
    result = inv["pages"][0]["response"]["result"]
    result["scope"]["run"] = run
    result["workers"][0].update(dispatchId=dispatch, runId=run, taskId="task_" + dispatch)
    detail = inv["details"].pop(old_dispatch)
    detail["result"]["dispatch"].update(id=dispatch, runId=run, taskId="task_" + dispatch)
    detail["result"]["worker"]["dispatchId"] = dispatch
    inv["details"][dispatch] = detail
    for obj in [authority["bindings"][0], evidence["records"][0], *telemetry["observations"]]:
        obj.update(run=run, dispatch=dispatch, attempt="attempt_" + dispatch)
        if "task" in obj:
            obj["task"] = "task_" + dispatch
    evidence["records"][0]["receipt_id"] = "receipt_" + dispatch
    return inv, authority, evidence, telemetry


class Runtime:
    def __init__(self, pages=None, inventories=None):
        self.pages = pages if pages is not None else {None: page([])}
        self.inventories = inventories or {}
        self.commands = []
        self.fail = None

    def __call__(self, command, **kwargs):
        self.commands.append((command, kwargs))
        operation = command[2]
        if self.fail == operation:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if operation == "run-list":
            cursor = command[command.index("--cursor") + 1] if "--cursor" in command else None
            response = self.pages[cursor]
        elif operation == "run-show":
            run = command[command.index("--id") + 1]
            response = {"ok": True, "_meta": {"runtimeId": RUNTIME}, "result": {"run": {"id": run}}}
        elif operation == "worker-list":
            run = command[command.index("--run") + 1]
            if run not in self.inventories:
                response = {"ok": True, "_meta": {"runtimeId": RUNTIME}, "result": {
                    "workers": [], "page": {"limit": 100, "total": 0, "hasMore": False,
                                             "nextCursor": None},
                    "scope": {"run": run, "source": "flag"}}}
            else:
                response = self.inventories[run]["pages"][0]["response"]
        elif operation == "worker-show":
            dispatch = command[command.index("--dispatch") + 1]
            response = next(inv["details"][dispatch] for inv in self.inventories.values()
                            if dispatch in inv["details"])
        else:
            raise AssertionError("Unexpected non-read-only command")
        return subprocess.CompletedProcess(command, 0, json.dumps(response), PRIVATE)


def scan(runtime, sources=EMPTY_SOURCES, **kwargs):
    return discover("/safe/orca", "local", *sources, runner=runtime, now=NOW, **kwargs)


def codes(report):
    return {f["code"] for f in report["findings"]}


class DiscoveryTest(unittest.TestCase):
    def test_second_scan_discovers_new_run_with_direct_and_qualified_omp(self):
        direct, auth, ev, tel = sample(agent="codex")
        omp, omp_auth, omp_ev, omp_tel = sample(dispatch="ctx_omp")
        listing = direct["pages"][0]["response"]["result"]
        listing["workers"] += omp["pages"][0]["response"]["result"]["workers"]
        listing["page"]["total"] = 2
        direct["details"].update(omp["details"])
        auth["bindings"] += omp_auth["bindings"]
        ev["records"] += omp_ev["records"]
        tel["observations"] += omp_tel["observations"]
        runtime = Runtime({None: page(["run_empty"])}, {"run_new": direct})
        first = scan(runtime, (auth, ev, tel))
        self.assertEqual(first["coverage"]["discovered_runs"], 1)
        # No Run argument or list is supplied to either discovery call.
        runtime.pages = {None: page(["run_empty"], "opaque-second"),
                         "opaque-second": page(["run_new"])}
        second = scan(runtime, (auth, ev, tel))
        self.assertEqual(second["coverage"]["status"], "complete", second)
        self.assertEqual(second["coverage"]["discovered_runs"], 2)
        found = next(r["result"] for r in second["runs"] if r["run"] == "run_new")
        outcomes = {a["dispatch"]: a["compliance"] for a in found["attempts"]}
        self.assertEqual(outcomes, {"ctx_new": "violation", "ctx_omp": "verified"})
        self.assertIn("direct_harness", {f["code"] for f in found["findings"]})
        self.assertEqual(second["status"], "violation")
        self.assertNotIn(PRIVATE, json.dumps(second))
        self.assertEqual(validate(second, "compliance-discovery"), [])

    def test_new_dispatch_without_trusted_scope_is_prominently_unverified(self):
        inv, _, _, _ = sample(agent="codex")
        result = scan(Runtime({None: page(["run_new"])}, {"run_new": inv}))
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["summary"]["unverified_dispatches"], 1)
        self.assertEqual(result["summary"]["violations"], 0)
        self.assertIn("scope_role_unverified", {f["code"] for f in result["runs"][0]["result"]["findings"]})
        self.assertNotIn("impl", json.dumps(result))

    def test_asha_direct_fixture_still_detected(self):
        from tests.test_compliance import ROOT
        inv = json.loads((ROOT / "tests/fixtures/compliance/asha-inventory.json").read_text())
        authority = json.loads((ROOT / "tests/fixtures/compliance/asha-authority.json").read_text())
        result = scan(Runtime({None: page([inv["run"]])}, {inv["run"]: inv}), (authority, None, None))
        self.assertEqual(result["status"], "violation")
        self.assertIn("direct_harness", {f["code"] for f in result["runs"][0]["result"]["findings"]})
        self.assertIn("evidence_missing", codes(result))

    def test_genuine_empty_discovery_is_distinct_from_missing_sources(self):
        result = scan(Runtime())
        self.assertEqual(result["status"], "no_work")
        self.assertEqual(result["coverage"]["status"], "complete")
        missing = scan(Runtime(), (None, None, None))
        self.assertEqual(missing["status"], "unverified")
        self.assertTrue({"authority_missing", "evidence_missing", "telemetry_missing"} <= codes(missing))

    def test_qualified_omp_and_exact_scope_are_verified(self):
        inv, auth, ev, tel = sample()
        result = scan(Runtime({None: page(["run_new"])}, {"run_new": inv}), (auth, ev, tel))
        self.assertEqual(result["status"], "verified", result)
        self.assertEqual(result["summary"]["verified_dispatches"], 1)

    def test_pagination_cursor_shape_duplicates_and_invalid_ids_fail_closed(self):
        cases = []
        cases.append({None: page([], "more"), "more": page([])})
        cases.append({None: page(["run_one"], "same"), "same": page(["run_two"], "same")})
        cases.append({None: page(["run_one"], {"bad": PRIVATE})})
        cases.append({None: page(["run_one"], "")})
        cases.append({None: page(["run_one", "run_one"])})
        cases.append({None: page(["run_one"], "second"), "second": page(["run_one"])})
        for value in (None, 3, "", "not a safe id", PRIVATE):
            cases.append({None: page([value])})
        missing_cursor = page([])
        del missing_cursor["result"]["nextCursor"]
        cases.append({None: missing_cursor})
        malformed = page([])
        malformed["result"]["runs"] = {"id": "run_one"}
        cases.append({None: malformed})
        for pages in cases:
            with self.subTest(pages=pages):
                result = scan(Runtime(pages))
                self.assertEqual(result["status"], "unverified", result)
                self.assertEqual(result["coverage"]["status"], "incomplete")
                self.assertNotIn(PRIVATE, json.dumps(result))

    def test_run_and_page_limits_remain_incomplete(self):
        runtime = Runtime({None: page(["run_one"], "next"), "next": page(["run_two"])})
        for bound in ({"max_runs": 1}, {"max_pages": 1}):
            with self.subTest(bound=bound):
                result = scan(runtime, **bound)
                self.assertEqual(result["coverage"]["status"], "incomplete")
                self.assertEqual(result["status"], "unverified")
        result = scan(Runtime({None: page(["run_one"])}), max_runs=1)
        self.assertEqual(result["coverage"]["status"], "complete")

    def test_command_limit_is_global_across_run_enumeration_and_checks(self):
        inv, auth, ev, tel = sample()
        runtime = Runtime({None: page(["run_new"])}, {"run_new": inv})
        result = scan(runtime, (auth, ev, tel), max_commands=2)
        self.assertEqual(len(runtime.commands), 2)
        self.assertEqual(result["coverage"]["status"], "incomplete")
        self.assertEqual(result["status"], "unverified")
        self.assertIn("command_limit", codes(result))
        self.assertTrue(result["runs"][0]["collection_errors"])

    def test_time_budget_and_timeouts_do_not_issue_extra_commands(self):
        runtime = Runtime()
        with patch("conductor_orca.discovery.time.monotonic", side_effect=[0, 2, 2]):
            result = scan(runtime, max_seconds=1)
        self.assertEqual(len(runtime.commands), 0)
        self.assertIn("time_limit", codes(result))
        runtime = Runtime()
        runtime.fail = "run-list"
        result = scan(runtime, max_seconds=5, command_timeout=2)
        self.assertIn("command_timeout", codes(result))
        self.assertEqual(len(runtime.commands), 1)
        self.assertLessEqual(runtime.commands[0][1]["timeout"], 2)
        self.assertNotIn(PRIVATE, json.dumps(result))

    def test_upstream_errors_permission_gaps_and_changed_runtime_fail_closed(self):
        for response in ({"ok": False, "error": {"message": PRIVATE}},
                         {"ok": True, "result": {"runs": [], "nextCursor": None}},
                         dict(page([]), warnings=[PRIVATE])):
            result = scan(Runtime({None: response}))
            self.assertEqual(result["coverage"]["status"], "incomplete")
            self.assertNotIn(PRIVATE, json.dumps(result))
        result = scan(Runtime({None: page(["run_one"], "next"),
                               "next": page(["run_two"], runtime="different")}))
        self.assertIn("runtime_changed", codes(result))
        self.assertEqual(result["coverage"]["status"], "incomplete")

    def test_runtime_identity_is_checked_across_discovery_and_worker_queries(self):
        inv, auth, ev, tel = sample()
        inv["pages"][0]["response"]["_meta"]["runtimeId"] = "other"
        next(iter(inv["details"].values()))["_meta"]["runtimeId"] = "other"
        result = scan(Runtime({None: page(["run_new"])}, {"run_new": inv}), (auth, ev, tel))
        self.assertIn("runtime_changed", codes(result))
        self.assertEqual(result["status"], "unverified")

    def test_partial_worker_collection_preserves_run_result_and_errors(self):
        runtime = Runtime({None: page(["run_one"])})
        runtime.fail = "worker-list"
        result = scan(runtime)
        self.assertEqual(result["coverage"]["checked_runs"], 1)
        self.assertEqual(result["runs"][0]["result"]["status"], "unverified")
        self.assertEqual(result["runs"][0]["collection_errors"][0]["code"], "command_timeout")
        self.assertEqual(result["coverage"]["status"], "incomplete")

    def test_expected_mapping_not_visible_is_not_silently_filtered(self):
        _, auth, ev, tel = sample()
        result = scan(Runtime(), (auth, ev, tel))
        self.assertIn("mapped_run_not_visible", codes(result))
        self.assertEqual(result["status"], "unverified")

    def test_bad_sources_cannot_verify_empty_discovery(self):
        for index in range(3):
            sources = list(copy.deepcopy(EMPTY_SOURCES))
            sources[index] = {"schema_version": 999, "private": PRIVATE}
            result = scan(Runtime(), sources)
            self.assertEqual(result["status"], "unverified")
            self.assertNotIn(PRIVATE, json.dumps(result))

    def test_no_sort_filter_or_implicit_bound_run_is_used(self):
        runtime = Runtime({None: page(["run_one"]),})
        scan(runtime)
        self.assertEqual([c[0][2] for c in runtime.commands], ["run-list", "run-show", "worker-list"])
        for command, _ in runtime.commands:
            self.assertIn("--environment", command)
            self.assertIn("local", command)
            self.assertNotIn("--sort", command)
            self.assertNotIn("--since", command)
        self.assertIn("--run", runtime.commands[2][0])


class DiscoveryCliTest(unittest.TestCase):
    def test_explicit_discovery_cli_is_fail_closed_without_sources(self):
        output = io.StringIO()
        with patch("conductor_orca.discovery.subprocess.run", side_effect=Runtime()), redirect_stdout(output):
            exit_code = main(["--host", "local", "--discover"])
        result = json.loads(output.getvalue())
        self.assertEqual(exit_code, 3)
        self.assertEqual(result["scope"]["kind"], "visible_local_runs")
        self.assertEqual(validate(result, "compliance-discovery"), [])

    def test_discovery_cannot_be_combined_with_explicit_run_or_replay(self):
        for extra in (["--run", "run_one"], ["--inventory", "/missing"],
                      ["--now", "2026-11-24T05:30:00Z"]):
            with self.subTest(extra=extra), redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    main(["--host", "local", "--discover", *extra])


if __name__ == "__main__":
    unittest.main()
