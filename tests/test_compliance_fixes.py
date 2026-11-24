"""Send-back regressions: real existence, observed harness, provenance, SLA, safe failure."""
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from conductor_orca.compliance import check, main
from tests.test_compliance import NOW, ROOT, codes, evaluate, inputs
from tests.test_discovery import EMPTY_SOURCES, Runtime, page, sample, scan


def live_cli(data, run="run_d59837de5a54"):
    inventory, authority, evidence, telemetry = data
    output, errors = io.StringIO(), io.StringIO()
    with patch("conductor_orca.compliance.collect", return_value=inventory), \
            patch("conductor_orca.compliance._load", side_effect=[authority, evidence, telemetry]), \
            redirect_stdout(output), redirect_stderr(errors):
        exit_code = main(["--host", "local", "--run", run, "--trusted-authority", "authority",
                          "--trusted-evidence", "evidence", "--telemetry", "telemetry"])
    return exit_code, json.loads(output.getvalue()), errors.getvalue()


def empty_inventory():
    data = list(inputs())
    inv = data[0]
    inv["captured_at"] = datetime.now(timezone.utc).isoformat()
    inv["pages"][0]["response"]["result"]["workers"] = []
    inv["pages"][0]["response"]["result"]["page"]["total"] = 0
    inv["details"] = {}
    return inv


class ComplianceSendBackTest(unittest.TestCase):
    def test_live_empty_requires_successful_exact_run_confirmation(self):
        for confirmation in (None, {"ok": False},
                             {"ok": True, "_meta": {"runtimeId": "runtime"},
                              "result": {"run": {"id": "run_other"}}}):
            with self.subTest(confirmation=confirmation):
                inv = empty_inventory()
                if confirmation is None:
                    inv.pop("run_confirmation", None)
                else:
                    inv["run_confirmation"] = confirmation
                code, report, stderr = live_cli((inv, None, None, None))
                self.assertNotEqual(code, 0)
                self.assertEqual(report["status"], "unverified")
                self.assertEqual(report["coverage"]["status"], "incomplete")
                self.assertFalse(stderr)

    def test_confirmed_real_empty_run_is_still_no_work(self):
        inv = empty_inventory()
        inv["captured_at"] = datetime.now(timezone.utc).isoformat()
        inv["run_confirmation"] = {"ok": True,
            "_meta": {"runtimeId": "066c2f09-f85f-46aa-89cc-e50ba93cedc3"},
            "result": {"run": {"id": inv["run"]}}}
        code, report, stderr = live_cli((inv, None, None, None))
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "no_work")
        self.assertEqual(report["provenance"], "live")
        self.assertTrue(report["coverage"]["run_confirmed"])
        self.assertFalse(stderr)

    def test_confirmed_run_with_expected_dispatch_absent_is_not_no_work(self):
        inv = empty_inventory()
        inv["captured_at"] = datetime.now(timezone.utc).isoformat()
        inv["run_confirmation"] = {"ok": True,
            "_meta": {"runtimeId": "066c2f09-f85f-46aa-89cc-e50ba93cedc3"},
            "result": {"run": {"id": inv["run"]}}}
        _, authority, _, _ = inputs()
        code, report, _ = live_cli((inv, authority, None, None))
        self.assertEqual(code, 3)
        self.assertIn("mapped_dispatch_missing", codes(report))

    def test_unknown_effective_agent_never_falls_back_to_nominal(self):
        for value in (None, "", " ", 0, [], {}, True):
            with self.subTest(agent=value):
                data = inputs()
                options = next(iter(data[0]["details"].values()))["result"]["worker"]["startOptions"]
                options["launch"]["effective"]["agent"] = value
                report = evaluate(data)
                self.assertEqual(report["status"], "unverified")
                self.assertIn("harness_unverified", codes(report))
                self.assertIsNone(report["attempts"][0]["harness"])

    def test_absent_or_malformed_effective_and_legacy_nominal_are_diagnostic_only(self):
        for mutation in ("missing_agent", "missing_effective", "null_effective", "legacy", "conflict"):
            data = inputs()
            options = next(iter(data[0]["details"].values()))["result"]["worker"]["startOptions"]
            if mutation == "missing_agent":
                del options["launch"]["effective"]["agent"]
            elif mutation == "missing_effective":
                del options["launch"]["effective"]
            elif mutation == "null_effective":
                options["launch"]["effective"] = None
            elif mutation == "legacy":
                del options["launch"]
            else:
                options["agent"] = "codex"
            report = evaluate(data)
            self.assertEqual(report["status"], "unverified", (mutation, report))
            self.assertIn("harness_unverified", codes(report))
            self.assertIsNone(report["attempts"][0]["harness"])

    def test_actual_effective_agent_does_not_require_a_nominal_hint(self):
        data = inputs()
        options = next(iter(data[0]["details"].values()))["result"]["worker"]["startOptions"]
        options.pop("agent")
        report = evaluate(data)
        self.assertEqual(report["status"], "verified", report)
        self.assertEqual(report["attempts"][0]["harness"], "omp")

    def test_fresh_qualified_replay_can_never_return_production_success(self):
        for clock in (True, False):
            data = inputs()
            # Historical explicit clock and fresh snapshot both remain offline.
            if not clock:
                data[0]["captured_at"] = datetime.now(timezone.utc).isoformat()
            with tempfile.TemporaryDirectory() as td:
                flags = []
                for name, obj in zip(("inventory", "trusted-authority", "trusted-evidence", "telemetry"), data):
                    path = Path(td) / (name + ".json")
                    path.write_text(json.dumps(obj))
                    flags += ["--" + name, str(path)]
                if clock:
                    flags += ["--now", "2026-11-24T05:30:00Z"]
                proc = subprocess.run([str(ROOT / "bin/compliance-check"), "--host", "local", "--run",
                                       "run_d59837de5a54", *flags], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["provenance"], "offline_replay")
            if clock:
                self.assertEqual(report["status"], "simulated_verified")
            self.assertFalse(proc.stderr)

    def test_qualified_live_receipts_still_produce_production_success(self):
        data = inputs()
        with patch("conductor_orca.compliance.datetime") as clock:
            clock.now.return_value = NOW
            clock.fromisoformat.side_effect = datetime.fromisoformat
            code, report, stderr = live_cli(data)
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "verified")
        self.assertEqual(report["provenance"], "live")
        self.assertFalse(stderr)

    def test_live_cli_provenance_cannot_be_selected_by_snapshot_payload(self):
        data = inputs()
        data[0]["provenance"] = "offline_replay"
        data[0]["captured_at"] = datetime.now(timezone.utc).isoformat()
        code, report, _ = live_cli(data)
        self.assertEqual(report["provenance"], "live")
        self.assertNotEqual(report["status"], "simulated_verified")

    def test_late_telemetry_is_not_cured_by_healthy_endpoint(self):
        data = inputs()
        data[1]["bindings"][0]["telemetry_deadline_s"] = 300
        data[3]["observations"][1]["endpoint_live"] = True
        report = evaluate(data)
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["attempts"][0]["telemetry"]["trace"]["status"], "late")
        self.assertIn("telemetry_late", codes(report))

    def test_late_is_retained_even_when_the_observation_is_also_stale(self):
        data = inputs()
        data[1]["bindings"][0]["telemetry_deadline_s"] = 300
        data[3]["observations"][1]["observed_at"] = "2026-11-24T05:10:00Z"
        report = evaluate(data)
        self.assertEqual(report["attempts"][0]["telemetry"]["trace"]["status"], "late")
        self.assertIn("telemetry_stale", codes(report))

    def test_telemetry_deadline_overflow_returns_structured_nonpass(self):
        data = inputs()
        data[0]["captured_at"] = "9999-12-31T23:59:59Z"
        next(iter(data[0]["details"].values()))["result"]["dispatch"]["dispatchedAt"] = "9999-12-31T23:59:59Z"
        report = check(*data, host="local", run=data[0]["run"],
                       now=datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
        self.assertIn("telemetry_deadline_invalid", codes(report))
        self.assertNotIn(report["status"], ("verified", "no_work", "simulated_verified", "simulated_no_work"))

    def test_nested_sources_are_rejected_without_recursion_crash(self):
        nested = None
        for _ in range(900):
            nested = {"nested": nested}
        for index in (0, 1, 2, 3):
            data = list(inputs())
            if index == 0:
                data[0]["unexpected"] = nested
            else:
                data[index] = nested
            report = evaluate(data)
            self.assertEqual(report["status"], "unverified")

    def test_nested_json_cli_is_structured_and_does_not_print_local_paths(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "nested.json"
            path.write_text('{"x":' * 900 + 'null' + '}' * 900)
            proc = subprocess.run([str(ROOT / "bin/compliance-check"), "--host", "local", "--run",
                                   "run_d59837de5a54", "--inventory",
                                   str(ROOT / "tests/fixtures/compliance/asha-inventory.json"),
                                   "--trusted-authority", str(path), "--now", "2026-11-24T05:30:00Z"],
                                  capture_output=True, text=True)
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["status"], "unverified")
        self.assertFalse(proc.stderr)

    def test_discovery_cannot_treat_a_vanished_run_as_empty(self):
        runtime = Runtime({None: page(["run_vanished"])})
        original = runtime.__call__
        def runner(command, **kwargs):
            if command[2] == "run-show":
                runtime.commands.append((command, kwargs))
                return subprocess.CompletedProcess(command, 1, '{"ok":false}', "PRIVATE")
            return original(command, **kwargs)
        from conductor_orca.discovery import discover
        report = discover("/safe/orca", "local", *EMPTY_SOURCES, runner=runner, now=NOW)
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["coverage"]["status"], "incomplete")
        self.assertEqual(report["runs"][0]["result"]["status"], "unverified")
        self.assertTrue(report["runs"][0]["collection_errors"])


class PaginationWarningTest(unittest.TestCase):
    def fixture(self):
        from conductor_orca.compliance import collect
        inventory, authority, evidence, telemetry = inputs("codex")
        row = inventory["pages"][0]["response"]["result"]["workers"][0]
        detail = next(iter(inventory["details"].values()))
        workers = [dict(row, dispatchId="ctx_page_%d" % i, taskId="task_page_%d" % i)
                   for i in range(201)]
        details = {}
        for worker in workers:
            observed = json.loads(json.dumps(detail))
            observed["result"]["dispatch"].update(id=worker["dispatchId"], taskId=worker["taskId"])
            observed["result"]["worker"]["dispatchId"] = worker["dispatchId"]
            details[worker["dispatchId"]] = observed
        authority["bindings"][0].update(dispatch="ctx_page_0", task="task_page_0")
        pages = {}
        for index, cursor in enumerate((None, "opaque-two", "opaque-three")):
            response = json.loads(json.dumps(inventory["pages"][0]["response"]))
            result = response["result"]
            result["workers"] = workers[index * 100:(index + 1) * 100]
            more = index < 2
            result["page"].update(limit=100, total=201, hasMore=more,
                                  nextCursor=("opaque-two", "opaque-three", None)[index])
            if more:
                result["warnings"] = [
                    "Showing 100 of 201 Dispatches, newest first; more are on later pages. "
                    "Follow page.nextCursor with --cursor."]
            pages[cursor] = response
        def query(args):
            if args[0] == "run-show":
                return {"ok": True, "_meta": {"runtimeId": "066c2f09-f85f-46aa-89cc-e50ba93cedc3"},
                        "result": {"run": {"id": inventory["run"]}}}
            if args[0] == "worker-list":
                cursor = args[args.index("--cursor") + 1] if "--cursor" in args else None
                return pages[cursor]
            return details[args[args.index("--dispatch") + 1]]
        return inventory, authority, pages, query

    def test_live_shaped_warning_pages_are_enumerated_without_hiding_bypass(self):
        from conductor_orca.compliance import collect
        inventory, authority, pages, query = self.fixture()
        snapshot = collect("/safe/orca", "local", inventory["run"], now=NOW, query=query)
        report = check(snapshot, authority, None, None, host="local", run=inventory["run"], now=NOW)
        self.assertEqual(report["coverage"]["status"], "complete", report)
        self.assertEqual(report["coverage"]["pages"], 3)
        self.assertEqual(report["coverage"]["enumerated"], 201)
        self.assertEqual(report["coverage"]["detailed"], 201)
        self.assertIn("direct_harness", codes(report))

    def test_only_exact_corroborated_pagination_warning_is_allowed(self):
        from conductor_orca.compliance import collect
        for mutation in ("message", "extra", "count", "cursor", "scope", "partial"):
            inventory, authority, pages, query = self.fixture()
            first = pages[None]["result"]
            if mutation == "message":
                first["warnings"] = ["Permission gap; PRIVATE"]
            elif mutation == "extra":
                first["warnings"].append("PRIVATE")
            elif mutation == "count":
                first["warnings"][0] = first["warnings"][0].replace("201", "202")
            elif mutation == "cursor":
                first["page"]["nextCursor"] = None
            elif mutation == "scope":
                first["scope"]["source"] = "bound"
            else:
                first["partial"] = True
            snapshot = collect("/safe/orca", "local", inventory["run"], now=NOW, query=query)
            report = check(snapshot, authority, None, None, host="local", run=inventory["run"], now=NOW)
            self.assertEqual(report["coverage"]["status"], "incomplete", mutation)
            self.assertNotIn("PRIVATE", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
