"""Independent, read-only, per-Run verification; never an Orca admission gate.

Authority and receipts are operator-trusted inputs, not authenticated by this tool.
Orca detailed stored launch metadata is independent of both and of telemetry.
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from .schema import validate

GATES = ("policy-check", "alias-guard", "pick", "baseline", "budget")
IDENTITY = ("host", "run", "dispatch", "task", "attempt", "profile", "role", "repo", "workspace",
            "base_sha", "policy_sha", "playbook_version", "spec_version", "spec_sha",
            "max_cost_usd", "max_duration_s", "selector")
ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")


def _time(value, legacy=False):
    if not isinstance(value, str):
        raise ValueError("timestamp required")
    # Orca stores SQLite UTC dispatch times without an offset. Only that exact
    # legacy shape is interpreted as UTC; operator receipts require an offset.
    if legacy and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", value):
        value = value.replace(" ", "T") + "+00:00"
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timezone required")
    return result.astimezone(timezone.utc)


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _id(value):
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _finite(value):
    """Bound JSON depth/size before schema traversal; never recurse on source data."""
    stack = [(value, 0)]
    visited = 0
    while stack:
        node, depth = stack.pop()
        visited += 1
        if depth > 64 or visited > 100000:
            return False
        if isinstance(node, dict):
            if any(not isinstance(k, str) for k in node) or visited + len(node) > 100000:
                return False
            stack.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list):
            if visited + len(node) > 100000:
                return False
            stack.extend((v, depth + 1) for v in node)
        elif isinstance(node, float):
            if not math.isfinite(node):
                return False
        elif node is not None and not isinstance(node, (str, int, bool)):
            return False
    return True



def _valid(value, name):
    try:
        if not _finite(value) or validate(value, "compliance-" + name):
            return False
        if name == "authority":
            return all(b["telemetry_deadline_s"] <= 31536000 for b in value["bindings"])
        return True
    except (RecursionError, OverflowError, TypeError, ValueError):
        return False



def _finding(findings, code, severity="unverified", dispatch=None, **fields):
    finding = {"code": code, "severity": severity}
    if _id(dispatch):
        finding["dispatch"] = dispatch
    finding.update(fields)
    findings.append(finding)


def _pagination_warning(result):
    """Only Orca's exact informational worker-page warning is non-fatal."""
    page = result.get("page")
    rows = result.get("workers")
    scope = result.get("scope")
    if (not isinstance(page, dict) or type(page.get("limit")) is not int
            or not 1 <= page["limit"] <= 100 or type(page.get("total")) is not int
            or page["total"] <= page["limit"] or page.get("hasMore") is not True
            or not isinstance(rows, list) or len(rows) != page["limit"]
            or not isinstance(scope, dict) or scope.get("source") != "flag"
            or not _id(scope.get("run"))):
        return False
    cursor = page.get("nextCursor")
    if (not isinstance(cursor, str) or not 0 < len(cursor) <= 4096
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in cursor)):
        return False
    expected = ("Showing %d of %d Dispatches, newest first; more are on later pages. "
                "Follow page.nextCursor with --cursor.") % (page["limit"], page["total"])
    return result.get("warnings") == [expected]


def _receipt_ok(response, operation=None):
    if (not isinstance(response, dict) or not _finite(response) or response.get("ok") is not True
            or response.get("warnings") or response.get("error")
            or not isinstance(response.get("result"), dict)
            or not isinstance(response.get("_meta"), dict)
            or not _id(response["_meta"].get("runtimeId"))):
        return False
    result = response["result"]
    if any(result.get(k) for k in ("error", "partial", "permissionGaps", "unavailable")):
        return False
    return not result.get("warnings") or (operation == "worker-list" and _pagination_warning(result))



def _query(executable, args):
    try:
        process = subprocess.run([executable, "orchestration", *args,
                                  "--environment", "local", "--json", "--full"],
                                 capture_output=True, text=True, timeout=30)
        if process.returncode != 0:
            return {"ok": False}
        return json.loads(process.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError, UnicodeError, RecursionError):
        return {"ok": False}


def collect(executable, host, run, now=None, query=None):
    """Only local-host, explicitly flagged Run inventory. No bound/all/fleet mode."""
    now = now or datetime.now(timezone.utc)
    snapshot = {"schema_version": 2, "host": host, "run": run, "captured_at": _iso(now),
                "pages": [], "details": {}}
    if host != "local" or not _id(run):
        return snapshot
    if query is None:
        query = lambda args: _query(executable, args)
    snapshot["run_confirmation"] = query(["run-show", "--id", run])
    cursor = None
    seen = set()
    dispatches = []
    # A broken server cannot make collection loop forever. Reaching this bound is
    # incomplete coverage, not a truncated successful inventory.
    for _ in range(1000):
        args = ["worker-list", "--run", run, "--limit", "100"]
        if cursor is not None:
            args += ["--cursor", cursor]
        response = query(args)
        snapshot["pages"].append({"cursor": cursor, "response": response})
        if not _receipt_ok(response, "worker-list"):
            break
        result = response["result"]
        workers = result.get("workers")
        page = result.get("page")
        if not isinstance(workers, list) or not isinstance(page, dict):
            break
        for row in workers:
            if isinstance(row, dict) and _id(row.get("dispatchId")):
                if row["dispatchId"] not in dispatches:
                    dispatches.append(row["dispatchId"])
        if page.get("hasMore") is not True:
            break
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            break
        seen.add(cursor)
    for dispatch in dispatches:
        snapshot["details"][dispatch] = query(["worker-show", "--dispatch", dispatch])
    return snapshot


def _inventory(snapshot, host, run, now, max_age, findings):
    coverage = {"mode": "per_run", "host": host, "run": run, "status": "incomplete",
                "pages": 0, "enumerated": 0, "detailed": 0, "fleet": False, "run_confirmed": False,
                "boundary": "Orca supervised and context-only dispatch records in one explicit local Run"}
    rows = {}
    details = {}
    start_count = len(findings)
    if not _finite(snapshot):
        _finding(findings, "inventory_invalid")
        return coverage, rows, details
    if (not isinstance(snapshot, dict) or type(snapshot.get("schema_version")) is not int
            or snapshot["schema_version"] != 2
            or snapshot.get("host") != host or snapshot.get("run") != run):
        _finding(findings, "inventory_scope")
        return coverage, rows, details
    try:
        captured = _time(snapshot.get("captured_at"))
        coverage["captured_at"] = _iso(captured)
        age = (now - captured).total_seconds()
        if age < 0 or age > max_age:
            _finding(findings, "inventory_stale")
    except (ValueError, TypeError, OverflowError):
        _finding(findings, "inventory_timestamp")
    pages = snapshot.get("pages")
    raw_details = snapshot.get("details")
    if not isinstance(pages, list) or not pages or not isinstance(raw_details, dict):
        _finding(findings, "inventory_missing")
        return coverage, rows, details
    confirmation = snapshot.get("run_confirmation")
    runtime = None
    if not _receipt_ok(confirmation, "run-show"):
        _finding(findings, "run_lookup_failed")
    else:
        runtime = confirmation["_meta"]["runtimeId"]
        confirmed = confirmation["result"].get("run")
        if not isinstance(confirmed, dict) or confirmed.get("id") != run:
            _finding(findings, "run_identity_mismatch")
        else:
            coverage["run_confirmed"] = True
    cursor = None
    cursors = set()
    total = None
    ended = False
    for item in pages:
        coverage["pages"] += 1
        if (not isinstance(item, dict) or "cursor" not in item
                or item["cursor"] != cursor or ended):
            _finding(findings, "inventory_cursor")
            break
        response = item.get("response")
        if not _receipt_ok(response, "worker-list"):
            _finding(findings, "inventory_query_failed")
            break
        current_runtime = response["_meta"]["runtimeId"]
        if runtime is not None and runtime != current_runtime:
            _finding(findings, "inventory_runtime_changed")
        runtime = runtime or current_runtime
        result = response["result"]
        if result.get("scope") != {"run": run, "source": "flag"}:
            _finding(findings, "inventory_scope")
        page = result.get("page")
        workers = result.get("workers")
        if (not isinstance(page, dict) or not isinstance(workers, list)
                or type(page.get("hasMore")) is not bool
                or type(page.get("total")) is not int or page["total"] < 0
                or type(page.get("limit")) is not int or not 1 <= page["limit"] <= 100
                or len(workers) > page["limit"]):
            _finding(findings, "inventory_shape")
            break
        if total is not None and total != page["total"]:
            _finding(findings, "inventory_total")
        total = page["total"]
        for row in workers:
            if (not isinstance(row, dict) or not _id(row.get("dispatchId"))
                    or not _id(row.get("taskId")) or row.get("runId") != run):
                _finding(findings, "inventory_row")
                continue
            dispatch = row["dispatchId"]
            if dispatch in rows:
                _finding(findings, "inventory_duplicate", dispatch=dispatch)
            rows[dispatch] = row
        cursor = page.get("nextCursor")
        if page["hasMore"]:
            if not workers or not isinstance(cursor, str) or not cursor or cursor in cursors:
                _finding(findings, "inventory_cursor")
                break
            cursors.add(cursor)
        else:
            ended = True
            if cursor is not None:
                _finding(findings, "inventory_cursor")
    coverage["enumerated"] = len(rows)
    if not ended:
        _finding(findings, "inventory_incomplete_pages")
    if total is None or total != len(rows):
        _finding(findings, "inventory_total")
    if set(raw_details) - set(rows):
        _finding(findings, "inventory_orphan_detail")
    for dispatch, row in rows.items():
        response = raw_details.get(dispatch)
        if not _receipt_ok(response):
            _finding(findings, "inventory_detail_unavailable", dispatch=dispatch)
            continue
        result = response["result"]
        d = result.get("dispatch")
        w = result.get("worker")
        if (response["_meta"]["runtimeId"] != runtime
                or not isinstance(d, dict) or not isinstance(w, dict)
                or d.get("id") != dispatch or d.get("runId") != run
                or d.get("taskId") != row["taskId"] or w.get("dispatchId") != dispatch
                or d.get("hostScope") != {"kind": "local", "hostId": host}):
            _finding(findings, "inventory_detail_identity", dispatch=dispatch)
            continue
        try:
            started = _time(d.get("dispatchedAt"), legacy=True)
            if started > now:
                raise ValueError("future start")
        except (ValueError, TypeError, OverflowError):
            _finding(findings, "inventory_dispatch_time", dispatch=dispatch)
            continue
        details[dispatch] = {"worker": w, "started": started}
    coverage["detailed"] = len(details)
    coverage["runtime_id"] = runtime
    if len(findings) == start_count:
        coverage["status"] = "complete"
    return coverage, rows, details


def _evidence(binding, source, records, started, ttl, findings):
    dispatch = binding["dispatch"]
    for field in IDENTITY:
        if field not in binding:
            _finding(findings, "preflight_expectation_missing", dispatch=dispatch, field=field)
    if source is None:
        _finding(findings, "evidence_missing", dispatch=dispatch)
        return
    if records is None:
        return  # The invalid source already has a global finding.
    matches = [r for r in records if (r["host"], r["run"], r["dispatch"]) ==
               (binding["host"], binding["run"], dispatch)]
    if not matches:
        _finding(findings, "evidence_missing", dispatch=dispatch)
        return
    if len(matches) != 1:
        _finding(findings, "evidence_replayed", dispatch=dispatch)
        return
    receipt = matches[0]
    if sum(r["receipt_id"] == receipt["receipt_id"] for r in records) != 1:
        _finding(findings, "evidence_replayed", dispatch=dispatch)
    matched = all(receipt[field] == binding.get(field) for field in IDENTITY)
    for field in IDENTITY:
        if field in binding and receipt[field] != binding[field]:
            _finding(findings, "evidence_mismatch", dispatch=dispatch, field=field)
    try:
        issued, expires = _time(receipt["issued_at"]), _time(receipt["expires_at"])
        if issued > started:
            _finding(findings, "evidence_late", dispatch=dispatch)
        if expires < started or expires < issued:
            _finding(findings, "evidence_expired", dispatch=dispatch)
        if (started - issued).total_seconds() > ttl:
            _finding(findings, "evidence_stale", dispatch=dispatch)
    except (ValueError, TypeError, OverflowError):
        _finding(findings, "evidence_timestamp", dispatch=dispatch)
        issued = None
    for gate in GATES:
        record = receipt["gates"].get(gate)
        if record is None:
            _finding(findings, "gate_missing", dispatch=dispatch, gate=gate)
            continue
        if record["status"] != "pass" or record["exit"] != 0:
            _finding(findings, "gate_failed", "violation" if matched else "unverified",
                     dispatch, gate=gate)
        try:
            checked = _time(record["checked_at"])
            if checked > started:
                _finding(findings, "gate_late", dispatch=dispatch, gate=gate)
            if issued is not None and checked > issued:
                _finding(findings, "gate_after_receipt", dispatch=dispatch, gate=gate)
            if (started - checked).total_seconds() > ttl:
                _finding(findings, "gate_stale", dispatch=dispatch, gate=gate)
        except (ValueError, TypeError, OverflowError):
            _finding(findings, "gate_timestamp", dispatch=dispatch, gate=gate)


def _telemetry(binding, source, observations, started, now, max_age, findings):
    dispatch = binding["dispatch"]
    try:
        deadline = started + timedelta(seconds=binding["telemetry_deadline_s"])
    except OverflowError:
        for channel in binding["telemetry_channels"]:
            _finding(findings, "telemetry_deadline_invalid", dispatch=dispatch, channel=channel)
        return {channel: {"status": "quarantined", "deadline": None}
                for channel in binding["telemetry_channels"]}
    output = {}
    for channel in binding["telemetry_channels"]:
        status = "pending" if now <= deadline else "missing"
        matches = [] if observations is None else [o for o in observations if
            (o["host"], o["run"], o["dispatch"], o["attempt"], o["channel"]) ==
            (binding["host"], binding["run"], dispatch, binding["attempt"], channel)]
        if source is None or observations is None:
            status = "unavailable"
        elif len(matches) > 1:
            status = "quarantined"
        elif matches:
            observation = matches[0]
            status = observation["status"]
            try:
                observed = _time(observation["observed_at"])
                if observed < started or observed > now:
                    status = "quarantined"
                else:
                    if status == "present" and observed > deadline:
                        status = "late"
                    if (now - observed).total_seconds() > max_age:
                        if status == "late":
                            _finding(findings, "telemetry_stale", dispatch=dispatch, channel=channel)
                        else:
                            status = "stale"
            except (ValueError, TypeError, OverflowError):
                status = "quarantined"
            if status == "present" and not observation.get("reference"):
                status = "quarantined"
            if status == "pending" and now > deadline:
                status = "missing"
        output[channel] = {"status": status, "deadline": _iso(deadline)}
        if status == "present":
            output[channel]["reference"] = matches[0]["reference"]
        else:
            _finding(findings, "telemetry_" + status, dispatch=dispatch, channel=channel)
    return output


def check(inventory, authority=None, evidence=None, telemetry=None, *, host, run, now=None,
          max_age=300, preflight_ttl=3600, provenance="offline_replay"):
    """Return only allowlisted identifiers and findings, never source messages/prompts."""
    now = now or datetime.now(timezone.utc)
    findings = []
    if provenance not in ("live", "offline_replay"):
        provenance = "offline_replay"
        _finding(findings, "provenance_invalid")
    coverage, rows, details = _inventory(inventory, host, run, now, max_age, findings)
    bindings = []
    if authority is not None:
        if _valid(authority, "authority"):
            bindings = authority["bindings"]
        else:
            _finding(findings, "authority_invalid")
    records = None
    if evidence is not None:
        if _valid(evidence, "evidence"):
            records = evidence["records"]
        else:
            _finding(findings, "evidence_invalid")
    observations = None
    if telemetry is not None:
        if _valid(telemetry, "telemetry"):
            observations = telemetry["observations"]
        else:
            _finding(findings, "telemetry_invalid")
    scoped = [b for b in bindings if b["host"] == host and b["run"] == run]
    attempts = []
    for binding in scoped:
        if binding["dispatch"] not in rows:
            _finding(findings, "mapped_dispatch_missing", dispatch=binding["dispatch"])
    for dispatch, row in rows.items():
        matches = [b for b in scoped if b["dispatch"] == dispatch]
        attempt = {"dispatch": dispatch, "task": row["taskId"], "compliance": "unverified",
                   "harness": None, "telemetry": {}}
        attempts.append(attempt)
        if len(matches) != 1:
            _finding(findings, "scope_role_unverified" if not matches else "authority_ambiguous",
                     dispatch=dispatch)
            continue
        binding = matches[0]
        detail = details.get(dispatch)
        if detail is None:
            continue
        worker = detail["worker"]
        options = worker.get("startOptions")
        if (not isinstance(options, dict) or binding["task"] != row["taskId"]
                or binding["workspace"] != worker.get("worktreeId")
                or binding["repo"] != options.get("repo")):
            _finding(findings, "authority_runtime_mismatch", dispatch=dispatch)
            continue
        attempt.update(profile=binding["profile"], role=binding["role"], attempt=binding["attempt"])
        begin = len(findings)
        launch = options.get("launch")
        effective = launch.get("effective") if isinstance(launch, dict) else None
        if not isinstance(effective, dict):
            effective = {}
        harness = effective.get("agent")
        nominal = options.get("agent")
        if not _id(harness):
            _finding(findings, "harness_unverified", dispatch=dispatch)
        elif _id(nominal) and nominal != harness:
            _finding(findings, "harness_conflict", dispatch=dispatch)
            _finding(findings, "harness_unverified", dispatch=dispatch)
        else:
            attempt["harness"] = harness
            if harness != "omp":
                _finding(findings, "direct_harness", "violation", dispatch)
        # Selection is not launch-path evidence. Exact runtime effective selector
        # is independently checked; a Codex vendor behind OMP remains permitted.
        if binding.get("selector") and effective.get("model") != binding["selector"]:
            _finding(findings, "selector_unverified" if effective.get("model") is None
                     else "selector_mismatch", dispatch=dispatch)
        _evidence(binding, evidence, records, detail["started"], preflight_ttl, findings)
        compliance_findings = findings[begin:]
        source_invalid = evidence is not None and records is None
        attempt["compliance"] = ("violation" if any(f["severity"] == "violation" for f in compliance_findings)
                                 else "unverified" if compliance_findings or source_invalid else "verified")
        attempt["telemetry"] = _telemetry(binding, telemetry, observations, detail["started"],
                                           now, max_age, findings)
    violation = any(f["severity"] == "violation" for f in findings)
    status = ("violation" if violation else "unverified" if findings
              else "verified" if attempts else "no_work")
    if provenance == "offline_replay" and status in ("verified", "no_work"):
        status = "simulated_" + status
    return {"schema_version": 2, "provenance": provenance, "checked_at": _iso(now), "status": status,
            "coverage": coverage, "authority": "operator_trusted" if authority is not None else "unavailable",
            "evidence_authority": "operator_trusted" if evidence is not None else "unavailable",
            "enforcement": "detection_only", "attempts": attempts, "findings": findings}


def _exit_code(result):
    if result["status"] == "violation":
        return 2
    if result.get("provenance") == "live" and result["status"] in ("verified", "no_work"):
        return 0
    return 3


def _load(path):
    if path is None:
        return None
    try:
        with open(path) as stream:
            return json.load(stream)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}  # Invalid, not absent; no source path or content in output.


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, choices=["local"])
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--run")
    scope.add_argument("--discover", action="store_true",
                       help="enumerate currently visible local Orca Runs, then check each")
    parser.add_argument("--inventory", help="version-2 offline replay; never a production-success exit")
    parser.add_argument("--trusted-authority", help="operator-trusted exact task/dispatch scope mapping")
    parser.add_argument("--trusted-evidence", help="operator-trusted preflight receipts, not worker reports")
    parser.add_argument("--telemetry", help="identity-bound observation artifact; never proves preflight")
    parser.add_argument("--max-age-seconds", type=int, default=300)
    parser.add_argument("--preflight-ttl-seconds", type=int, default=3600)
    parser.add_argument("--now", help="explicit evaluation clock for historical replay (reported in JSON)")
    parser.add_argument("--discovery-max-runs", type=int, default=100)
    parser.add_argument("--discovery-max-pages", type=int, default=100)
    parser.add_argument("--discovery-max-commands", type=int, default=1000)
    parser.add_argument("--discovery-max-seconds", type=float, default=60)
    parser.add_argument("--discovery-command-timeout", type=float, default=10)
    args = parser.parse_args(argv)
    if args.max_age_seconds <= 0 or args.preflight_ttl_seconds <= 0:
        parser.error("invalid freshness bound")
    if args.discover:
        if args.inventory is not None or args.now is not None:
            parser.error("--discover cannot use --inventory or --now")
        from .discovery import discover
        try:
            result = discover(
                os.environ.get("ORCA_CLI_COMMAND") or os.environ.get("ORCA") or "orca", args.host,
                _load(args.trusted_authority), _load(args.trusted_evidence), _load(args.telemetry),
                max_runs=args.discovery_max_runs, max_pages=args.discovery_max_pages,
                max_commands=args.discovery_max_commands, max_seconds=args.discovery_max_seconds,
                command_timeout=args.discovery_command_timeout, max_age=args.max_age_seconds,
                preflight_ttl=args.preflight_ttl_seconds)
        except ValueError:
            parser.error("invalid local discovery bounds")
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return _exit_code(result)
    if not _id(args.run):
        parser.error("invalid Run")
    if args.now is not None and args.inventory is None:
        parser.error("--now requires --inventory; live queries use the system clock")
    try:
        now = _time(args.now) if args.now is not None else datetime.now(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        parser.error("invalid evaluation timestamp")
    inventory = (_load(args.inventory) if args.inventory is not None else
                 collect(os.environ.get("ORCA_CLI_COMMAND") or os.environ.get("ORCA") or "orca",
                         args.host, args.run))
    if args.now is None:
        now = datetime.now(timezone.utc)
    result = check(inventory, _load(args.trusted_authority), _load(args.trusted_evidence),
                   _load(args.telemetry), host=args.host, run=args.run, now=now,
                   max_age=args.max_age_seconds, preflight_ttl=args.preflight_ttl_seconds,
                   provenance="offline_replay" if args.inventory is not None else "live")
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return _exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
