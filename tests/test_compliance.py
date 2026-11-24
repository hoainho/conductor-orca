"""Consumer-visible compliance decisions; no services or launch commands."""
import copy
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from conductor_orca.compliance import check, collect
from conductor_orca.schema import validate

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 24, 5, 30, tzinfo=timezone.utc)
SHA = "a" * 40
DIGEST = "b" * 64
GATES = ("policy-check", "alias-guard", "pick", "baseline", "budget")


def inputs(agent="omp"):
    inventory = json.loads((ROOT / "tests/fixtures/compliance/asha-inventory.json").read_text())
    dispatch = "ctx_4694c17f07da"
    worker = inventory["details"][dispatch]["result"]["worker"]
    worker["startOptions"]["agent"] = agent
    worker["startOptions"]["launch"]["effective"] = {
        "agent": agent, "model": "openai-codex/gpt-6.1-sol:high", "effort": None}
    binding = {
        "host": "local", "run": inventory["run"], "dispatch": dispatch,
        "task": "task_ac8337cc53e4", "attempt": "attempt_asha_1", "profile": "personal",
        "role": "implement", "repo": worker["startOptions"]["repo"],
        "workspace": worker["worktreeId"], "base_sha": SHA,
        "policy_sha": SHA, "playbook_version": "5", "spec_version": 1, "spec_sha": DIGEST,
        "max_cost_usd": 15, "max_duration_s": 7200,
        "selector": "openai-codex/gpt-6.1-sol:high", "telemetry_deadline_s": 3600,
        "telemetry_channels": ["ledger", "trace"]}
    authority = {"schema_version": 1, "bindings": [binding]}
    receipt = {k: v for k, v in binding.items() if not k.startswith("telemetry_")}
    receipt.update(receipt_id="receipt_asha_1", issued_at="2026-11-24T04:55:30Z",
                   expires_at="2026-11-24T05:00:00Z",
                   gates={g: {"exit": 0, "status": "pass", "checked_at": "2026-11-24T04:55:00Z",
                              "artifact_sha": DIGEST} for g in GATES})
    evidence = {"schema_version": 1, "records": [receipt]}
    observations = []
    for channel in ("ledger", "trace"):
        observations.append({"host": "local", "run": inventory["run"], "dispatch": dispatch,
                             "attempt": binding["attempt"], "channel": channel,
                             "status": "present", "observed_at": "2026-11-24T05:29:00Z",
                             "reference": "sha256:" + DIGEST})
    telemetry = {"schema_version": 2, "observations": observations}
    return inventory, authority, evidence, telemetry


def evaluate(data, **kwargs):
    return check(*data, host="local", run="run_d59837de5a54", now=NOW, provenance="live", **kwargs)


def codes(result):
    return {f["code"] for f in result["findings"]}


class ComplianceTest(unittest.TestCase):
    def test_good_omp_operator_evidence_is_verified(self):
        result = evaluate(inputs())
        self.assertEqual(result["status"], "verified", result)
        self.assertEqual(validate(result, "compliance-result"), [])
        self.assertEqual(result["coverage"]["status"], "complete")
        self.assertEqual(result["attempts"][0]["compliance"], "verified")

    def test_exact_asha_bypass_survives_missing_receipts_and_telemetry(self):
        inv = json.loads((ROOT / "tests/fixtures/compliance/asha-inventory.json").read_text())
        auth = json.loads((ROOT / "tests/fixtures/compliance/asha-authority.json").read_text())
        # Runtime projection.role is not the trusted conductor role. No item is supplied.
        result = evaluate((inv, auth, None, None))
        self.assertEqual(result["status"], "violation", result)
        self.assertIn("direct_harness", codes(result))
        self.assertIn("evidence_missing", codes(result))
        self.assertEqual(result["attempts"][0]["harness"], "codex")
        self.assertNotIn("prompt", json.dumps(result))

    def test_uncorrelated_codex_is_unverified_not_blanket_violation(self):
        inv, _, ev, tel = inputs("codex")
        result = evaluate((inv, None, ev, tel))
        self.assertEqual(result["status"], "unverified")
        self.assertIn("scope_role_unverified", codes(result))
        self.assertNotIn("direct_harness", codes(result))
        self.assertEqual(len(result["attempts"]), 1)

    def test_harness_not_inferred_from_compact_model(self):
        inv, auth, ev, tel = inputs()
        self.assertEqual(evaluate((inv, auth, ev, tel))["status"], "verified")
        del inv["details"][auth["bindings"][0]["dispatch"]]["result"]["worker"]["startOptions"]["agent"]
        del inv["details"][auth["bindings"][0]["dispatch"]]["result"]["worker"]["startOptions"]["launch"]
        self.assertIn("harness_unverified", codes(evaluate((inv, auth, ev, tel))))

    def test_all_failed_absent_and_late_gates_are_distinct(self):
        for gate in GATES:
            for kind in ("failed", "missing", "late"):
                with self.subTest(gate=gate, kind=kind):
                    data = inputs()
                    gates = data[2]["records"][0]["gates"]
                    if kind == "missing":
                        del gates[gate]
                    elif kind == "failed":
                        gates[gate].update(status="fail", exit=1)
                    else:
                        gates[gate]["checked_at"] = "2026-11-24T04:57:00Z"
                    result = evaluate(data)
                    self.assertIn("gate_" + kind, codes(result))
                    self.assertNotEqual(result["status"], "verified")
                    self.assertTrue(any(f.get("gate") == gate for f in result["findings"]))

    def test_wrong_identity_and_contract_never_verify(self):
        replacements = {"profile": "playpark", "base_sha": "c" * 40, "run": "run_other",
                        "dispatch": "ctx_other", "task": "task_other", "attempt": "attempt_other",
                        "role": "review", "repo": "id:other", "workspace": "/other",
                        "policy_sha": "d" * 40, "spec_sha": "e" * 64,
                        "spec_version": 2, "playbook_version": "4", "max_cost_usd": 16,
                        "max_duration_s": 8000, "selector": "anthropic/claude:high"}
        for field, value in replacements.items():
            with self.subTest(field=field):
                data = inputs()
                data[2]["records"][0][field] = value
                self.assertNotEqual(evaluate(data)["status"], "verified")

    def test_post_start_expired_stale_future_and_replayed_receipts(self):
        for field, value, code in (
                ("issued_at", "2026-11-24T04:57:00Z", "evidence_late"),
                ("expires_at", "2026-11-24T04:56:00Z", "evidence_expired"),
                ("issued_at", "2026-11-23T04:55:00Z", "evidence_stale")):
            with self.subTest(field=field, code=code):
                data = inputs()
                data[2]["records"][0][field] = value
                self.assertIn(code, codes(evaluate(data)))
        data = inputs()
        data[2]["records"].append(copy.deepcopy(data[2]["records"][0]))
        self.assertIn("evidence_replayed", codes(evaluate(data)))

    def test_bad_evidence_is_structured_and_does_not_leak_values(self):
        for value in ({}, [], {"schema_version": 99}, {"schema_version": 1, "records": [None]}):
            data = list(inputs())
            data[2] = value
            result = evaluate(data)
            self.assertEqual(result["status"], "unverified")
            self.assertIn("evidence_invalid", codes(result))
        data = inputs()
        data[2]["records"][0]["prompt"] = "PRIVATE CUSTOMER CONTENT"
        result = evaluate(data)
        self.assertNotIn("PRIVATE CUSTOMER", json.dumps(result))
        self.assertIn("evidence_invalid", codes(result))

    def test_missing_mapping_fields_cannot_hide_runtime_dispatch(self):
        for field in ("profile", "role", "task"):
            with self.subTest(field=field):
                data = inputs("codex")
                del data[1]["bindings"][0][field]
                result = evaluate(data)
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(len(result["attempts"]), 1)

    def test_known_mapping_absent_from_inventory_is_not_no_work(self):
        data = inputs()
        data[0]["pages"][0]["response"]["result"]["workers"] = []
        data[0]["pages"][0]["response"]["result"]["page"]["total"] = 0
        data[0]["details"] = {}
        self.assertIn("mapped_dispatch_missing", codes(evaluate(data)))

    def test_sparse_failed_partial_bound_and_stale_inventory(self):
        for mutation in ("empty", "failed", "partial", "bound", "stale", "wrong_host",
                         "total", "permission", "missing_detail", "wrong_detail", "runtime"):
            with self.subTest(mutation=mutation):
                data = list(inputs())
                inv = data[0]
                response = inv["pages"][0]["response"]
                if mutation == "empty":
                    inv["pages"] = []
                elif mutation == "failed":
                    response["ok"] = False
                elif mutation == "partial":
                    response["result"]["page"].update(hasMore=True, nextCursor="page_two")
                elif mutation == "bound":
                    response["result"]["scope"]["source"] = "bound"
                elif mutation == "stale":
                    inv["captured_at"] = "2026-11-23T05:30:00Z"
                elif mutation == "wrong_host":
                    inv["host"] = "remote"
                elif mutation == "total":
                    response["result"]["page"]["total"] = 2
                elif mutation == "permission":
                    response["warnings"] = [{"code": "permission_denied", "message": "PRIVATE"}]
                elif mutation == "missing_detail":
                    inv["details"] = {}
                elif mutation == "wrong_detail":
                    next(iter(inv["details"].values()))["result"]["dispatch"]["taskId"] = "other"
                else:
                    next(iter(inv["details"].values()))["_meta"]["runtimeId"] = "different"
                result = evaluate(data)
                self.assertEqual(result["coverage"]["status"], "incomplete")
                self.assertNotEqual(result["status"], "verified")
                self.assertNotIn("PRIVATE", json.dumps(result))

    def test_inventory_failure_does_not_erase_independent_bypass(self):
        data = inputs("codex")
        data[0]["pages"][0]["response"]["result"]["page"].update(hasMore=True, nextCursor="more")
        result = evaluate(data)
        self.assertEqual(result["status"], "violation")
        self.assertEqual(result["coverage"]["status"], "incomplete")

    def test_genuine_no_work_is_distinct_from_unavailable(self):
        data = list(inputs())
        data[0]["pages"][0]["response"]["result"]["workers"] = []
        data[0]["pages"][0]["response"]["result"]["page"]["total"] = 0
        data[0]["details"] = {}
        data[1]["bindings"] = []
        result = evaluate(data)
        self.assertEqual(result["status"], "no_work")
        data[0]["pages"][0]["response"]["ok"] = False
        self.assertEqual(evaluate(data)["status"], "unverified")

    def test_telemetry_independent_of_preflight_and_endpoint_liveness(self):
        for status in ("pending", "missing", "quarantined", "unavailable", "degraded", "stale"):
            with self.subTest(status=status):
                data = inputs()
                if status == "pending":
                    data[1]["bindings"][0]["telemetry_deadline_s"] = 300
                observation = data[3]["observations"][1]
                observation.update(status=status, endpoint_live=True)
                observation.pop("reference")
                result = evaluate(data)
                self.assertEqual(result["attempts"][0]["compliance"], "verified")
                self.assertEqual(result["status"], "unverified")
                expected = "missing" if status == "pending" else status
                self.assertEqual(result["attempts"][0]["telemetry"]["trace"]["status"], expected)

    def test_trace_reference_and_exact_identity_are_required(self):
        for mutation in ("reference", "dispatch", "attempt", "observed_at"):
            data = inputs()
            ob = data[3]["observations"][1]
            if mutation == "reference":
                ob.pop("reference")
            elif mutation == "observed_at":
                ob[mutation] = "2026-11-25T05:29:00Z"
            else:
                ob[mutation] = "other"
            self.assertEqual(evaluate(data)["status"], "unverified")

    def test_pending_has_explicit_deadline(self):
        data = inputs()
        data[1]["bindings"][0]["telemetry_deadline_s"] = 7200
        data[3]["observations"] = []
        result = evaluate(data)
        trace = result["attempts"][0]["telemetry"]["trace"]
        self.assertEqual(trace["status"], "pending")
        self.assertEqual(trace["deadline"], "2026-11-24T06:56:36Z")

    def test_replayed_telemetry_and_duplicate_mapping_fail_closed(self):
        data = inputs()
        data[3]["observations"].append(copy.deepcopy(data[3]["observations"][0]))
        self.assertEqual(evaluate(data)["status"], "unverified")
        data = inputs()
        data[1]["bindings"].append(copy.deepcopy(data[1]["bindings"][0]))
        self.assertEqual(evaluate(data)["status"], "unverified")

    def test_bad_times_and_nonfinite_caps_fail_closed(self):
        for value in (float("nan"), float("inf"), -1, True):
            data = inputs()
            data[2]["records"][0]["max_cost_usd"] = value
            self.assertEqual(evaluate(data)["status"], "unverified")
        data = inputs()
        data[0]["captured_at"] = "tomorrow"
        self.assertEqual(evaluate(data)["status"], "unverified")

    def test_missing_preflight_expectation_cannot_hide_known_bypass(self):
        data = inputs("codex")
        del data[1]["bindings"][0]["base_sha"]
        result = evaluate(data)
        self.assertEqual(result["status"], "violation")
        self.assertIn("preflight_expectation_missing", codes(result))

    def test_malformed_launch_shape_is_unverified_not_a_crash(self):
        for launch in ([], "bad", 1):
            data = inputs()
            next(iter(data[0]["details"].values()))["result"]["worker"]["startOptions"]["launch"] = launch
            self.assertEqual(evaluate(data)["status"], "unverified")

    def test_naive_receipt_time_is_not_assumed_utc(self):
        data = inputs()
        data[2]["records"][0]["issued_at"] = "2026-11-24 04:55:30"
        self.assertIn("evidence_timestamp", codes(evaluate(data)))

    def test_failed_receipt_for_other_attempt_cannot_accuse_this_attempt(self):
        data = inputs()
        data[2]["records"][0]["attempt"] = "other"
        data[2]["records"][0]["gates"]["baseline"].update(status="fail", exit=1)
        result = evaluate(data)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("evidence_mismatch", codes(result))

    def test_missing_cursor_key_and_orphan_detail_are_incomplete(self):
        data = inputs()
        del data[0]["pages"][0]["cursor"]
        self.assertEqual(evaluate(data)["coverage"]["status"], "incomplete")
        data = inputs()
        data[0]["details"]["ctx_orphan"] = next(iter(data[0]["details"].values()))
        self.assertEqual(evaluate(data)["coverage"]["status"], "incomplete")

    def test_unrepresentable_deadline_is_invalid_authority(self):
        data = inputs()
        data[1]["bindings"][0]["telemetry_deadline_s"] = 10 ** 100
        self.assertIn("authority_invalid", codes(evaluate(data)))


class InventoryCollectionTest(unittest.TestCase):
    def test_collector_is_explicit_local_run_and_fetches_details(self):
        inv = inputs()[0]
        listing = inv["pages"][0]["response"]
        detail = next(iter(inv["details"].values()))
        with patch("conductor_orca.compliance.subprocess.run") as run:
            run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(inv["run_confirmation"]), ""),
                               subprocess.CompletedProcess([], 0, json.dumps(listing), ""),
                               subprocess.CompletedProcess([], 0, json.dumps(detail), "")]
            result = collect("/safe/orca", "local", inv["run"], now=NOW)
        self.assertEqual(result["details"], inv["details"])
        commands = [c.args[0] for c in run.call_args_list]
        self.assertTrue(all("--environment" in c and "local" in c and "--full" in c for c in commands))
        self.assertIn("--id", commands[0])
        self.assertIn("--run", commands[1])
        self.assertEqual(len(commands), 3)

    def test_pagination_follows_cursor_and_rejects_loops(self):
        inv = inputs()[0]
        first = copy.deepcopy(inv["pages"][0]["response"])
        first["result"]["page"].update(total=2, limit=1, hasMore=True, nextCursor="opaque")
        second = copy.deepcopy(first)
        second["result"]["workers"][0]["dispatchId"] = "ctx_second"
        second["result"]["page"].update(hasMore=False, nextCursor=None)
        details = next(iter(inv["details"].values()))
        with patch("conductor_orca.compliance.subprocess.run") as run:
            run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(x), "")
                               for x in (inv["run_confirmation"], first, second, details, details)]
            result = collect("orca", "local", inv["run"], now=NOW)
        self.assertEqual(result["pages"][1]["cursor"], "opaque")
        self.assertIn("opaque", run.call_args_list[2].args[0])
        with patch("conductor_orca.compliance.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(first), "")
            result = collect("orca", "local", inv["run"], now=NOW)
        self.assertIn("inventory_cursor", codes(evaluate((result, None, None, None))))

    def test_failed_upstream_is_structured_no_stderr_leak(self):
        with patch("conductor_orca.compliance.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "", "PRIVATE")
            result = collect("orca", "local", "run_d59837de5a54", now=NOW)
        report = evaluate((result, None, None, None))
        self.assertEqual(report["status"], "unverified")
        self.assertNotIn("PRIVATE", json.dumps(report))


class ComplianceCliTest(unittest.TestCase):
    def cli(self, data, extra=()):
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for name, obj in zip(("inventory", "authority", "evidence", "telemetry"), data):
                p = Path(td) / (name + ".json")
                p.write_text(json.dumps(obj))
                paths.extend([{"inventory": "--inventory", "authority": "--trusted-authority",
                               "evidence": "--trusted-evidence", "telemetry": "--telemetry"}[name], str(p)])
            return subprocess.run([str(ROOT / "bin/compliance-check"), "--host", "local", "--run",
                                   "run_d59837de5a54", "--now", "2026-11-24T05:30:00Z", *paths, *extra],
                                  capture_output=True, text=True, cwd=ROOT)

    def test_default_verified_exit_violation_and_unverified_are_distinct(self):
        for data, expected in ((inputs(), 3), (inputs("codex"), 2)):
            proc = self.cli(data)
            self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)
            self.assertEqual(json.loads(proc.stdout)["schema_version"], 2)
        data = list(inputs())
        data[2] = None
        proc = self.cli(data)
        self.assertEqual(proc.returncode, 3, proc.stderr + proc.stdout)
        self.assertEqual(json.loads(proc.stdout)["status"], "unverified")

    def test_untrusted_evidence_option_is_not_accepted(self):
        proc = self.cli(inputs(), ("--evidence", "/untrusted"))
        self.assertNotEqual(proc.returncode, 0)

    def test_missing_inventory_file_returns_json_and_nonzero(self):
        proc = subprocess.run([str(ROOT / "bin/compliance-check"), "--host", "local", "--run", "run_x",
                               "--inventory", "/does/not/exist"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 3, proc.stderr + proc.stdout)
        self.assertEqual(json.loads(proc.stdout)["coverage"]["status"], "incomplete")
        self.assertEqual(validate(json.loads(proc.stdout), "compliance-result"), [])

    def test_live_cli_uses_observation_end_clock(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from conductor_orca.compliance import main
        output = StringIO()
        inv, _, _, _ = inputs()
        def collected(*args, **kwargs):
            inv["captured_at"] = datetime.now(timezone.utc).isoformat()
            return inv
        with patch("conductor_orca.compliance.collect", side_effect=collected), redirect_stdout(output):
            exit_code = main(["--host", "local", "--run", inv["run"]])
        result = json.loads(output.getvalue())
        self.assertEqual(exit_code, 3)
        self.assertEqual(result["coverage"]["status"], "complete")


if __name__ == "__main__":
    unittest.main()
