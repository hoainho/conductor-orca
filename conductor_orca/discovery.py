"""Bounded enumeration of visible local Orca Run IDs, not fleet admission control."""
import json
import math
import re
import subprocess
import time
from datetime import datetime, timezone

from .compliance import _id, _iso, _receipt_ok, _valid, check, collect


class _Queries:
    """One command/time/runtime budget shared by Run and dispatch enumeration."""
    def __init__(self, executable, runner, max_commands, max_seconds, command_timeout):
        self.executable = executable
        self.runner = runner
        self.max_commands = max_commands
        self.command_timeout = command_timeout
        self.started = time.monotonic()
        self.deadline = self.started + max_seconds
        self.commands = 0
        self.runtime = None
        self.run = None
        self.errors = []
        self._seen_errors = set()

    def error(self, code, operation=None):
        key = (code, self.run, operation)
        if key not in self._seen_errors:
            self._seen_errors.add(key)
            finding = {"code": code}
            if self.run is not None:
                finding["run"] = self.run
            if operation is not None:
                finding["operation"] = operation
            self.errors.append(finding)

    def request(self, args):
        operation = args[0]
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            self.error("time_limit", operation)
            return {"ok": False}
        if self.commands >= self.max_commands:
            self.error("command_limit", operation)
            return {"ok": False}
        self.commands += 1
        try:
            result = self.runner([self.executable, "orchestration", *args,
                                  "--environment", "local", "--json", "--full"],
                                 capture_output=True, text=True,
                                 timeout=min(remaining, self.command_timeout))
            if result.returncode != 0:
                self.error("command_failed", operation)
                return {"ok": False}
            response = json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            self.error("command_timeout", operation)
            return {"ok": False}
        except (OSError, UnicodeError, ValueError, RecursionError):
            self.error("command_unavailable", operation)
            return {"ok": False}
        if not _receipt_ok(response, operation):
            self.error("query_unverified", operation)
            return {"ok": False}
        runtime = response["_meta"]["runtimeId"]
        if self.runtime is not None and self.runtime != runtime:
            self.error("runtime_changed", operation)
        self.runtime = self.runtime or runtime
        return response


def _run_id(value):
    return _id(value) and re.fullmatch(r"run_[A-Za-z0-9_-]+", value) is not None


def _cursor(value):
    # Opaque: never decode its contents or infer a timestamp/sort order.
    return (isinstance(value, str) and 0 < len(value) <= 4096
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value))


def discover(executable, host, authority=None, evidence=None, telemetry=None, *,
             runner=None, now=None, max_runs=100, max_pages=100, max_commands=1000,
             max_seconds=60, command_timeout=10, max_age=300, preflight_ttl=3600):
    """Scan current visible Run IDs on each invocation; no remembered-ID filter.

    `now` and `runner` support deterministic fixture replay, not live CLI clocks.
    Only sanitized IDs, findings and checked per-Run results leave this function.
    """
    if (host != "local" or any(type(n) is not int or n <= 0
                               for n in (max_runs, max_pages, max_commands, max_age, preflight_ttl))
            or any(isinstance(n, bool) or not isinstance(n, (int, float))
                   or not math.isfinite(n) or n <= 0 for n in (max_seconds, command_timeout))):
        raise ValueError("invalid local discovery bounds")
    queries = _Queries(executable, runner or subprocess.run, max_commands, max_seconds, command_timeout)
    sources = {}
    source_findings = []
    for name, value, schema in (("authority", authority, "authority"),
                                ("evidence", evidence, "evidence"),
                                ("telemetry", telemetry, "telemetry")):
        if value is None:
            sources[name] = "unavailable"
            source_findings.append({"code": name + "_missing"})
        elif (not _valid(value, schema) or
              (name == "authority" and any(not _run_id(b["run"]) for b in value["bindings"]))):
            sources[name] = "invalid"
            source_findings.append({"code": name + "_invalid"})
        else:
            sources[name] = "observed" if name == "telemetry" else "operator_trusted"

    ids = []
    seen_ids = set()
    cursors = set()
    cursor = None
    pages = 0
    discovery_complete = False
    for _ in range(max_pages):
        args = ["run-list", "--limit", "100"]
        if cursor is not None:
            args += ["--cursor", cursor]
        response = queries.request(args)
        pages += 1
        if not _receipt_ok(response):
            break
        result = response["result"]
        runs = result.get("runs")
        if (not isinstance(runs, list) or len(runs) > 100 or "nextCursor" not in result):
            queries.error("run_page_shape", "run-list")
            break
        truncated = False
        for row in runs:
            # Intentionally access only id. Never inspect objective/task content.
            run = row.get("id") if isinstance(row, dict) else None
            if not _run_id(run):
                queries.error("run_id_invalid", "run-list")
                continue
            if run in seen_ids:
                queries.error("run_id_duplicate", "run-list")
                continue
            if len(ids) >= max_runs:
                queries.error("run_limit", "run-list")
                truncated = True
                break
            ids.append(run)
            seen_ids.add(run)
        if truncated:
            break
        cursor = result["nextCursor"]
        if cursor is None:
            discovery_complete = True
            break
        if not runs or not _cursor(cursor) or cursor in cursors:
            queries.error("run_cursor_invalid", "run-list")
            break
        cursors.add(cursor)
        if len(ids) >= max_runs:
            queries.error("run_limit", "run-list")
            break
    if not discovery_complete and pages >= max_pages and cursor is not None:
        queries.error("run_page_limit", "run-list")

    snapshots = []
    for run in ids:
        queries.run = run
        inventory = collect(executable, host, run, now=now, query=queries.request)
        snapshots.append((run, inventory))
    queries.run = None
    checked_at = now or datetime.now(timezone.utc)
    reports = []
    summary = {"verified_dispatches": 0, "unverified_dispatches": 0, "violations": 0}
    complete = discovery_complete and not queries.errors
    for run, inventory in snapshots:
        result = check(inventory, authority, evidence, telemetry, host=host, run=run,
                       now=checked_at, max_age=max_age, preflight_ttl=preflight_ttl, provenance="live")
        errors = [e for e in queries.errors if e.get("run") == run]
        reports.append({"run": run, "result": result, "collection_errors": errors})
        if result["coverage"]["status"] != "complete":
            complete = False
        for attempt in result["attempts"]:
            key = {"verified": "verified_dispatches", "unverified": "unverified_dispatches",
                   "violation": "violations"}[attempt["compliance"]]
            summary[key] += 1
    elapsed = max(0, time.monotonic() - queries.started)
    if elapsed >= max_seconds:
        queries.error("time_limit")
        complete = False
    findings = source_findings + queries.errors
    if sources["authority"] == "operator_trusted":
        missing = {b["run"] for b in authority["bindings"]
                   if b["host"] == host and b["run"] not in seen_ids}
        findings += [{"code": "mapped_run_not_visible", "run": run} for run in sorted(missing)]
    if any(r["result"]["status"] == "violation" for r in reports):
        status = "violation"
    elif findings or not complete or any(r["result"]["status"] == "unverified" for r in reports):
        status = "unverified"
    else:
        status = "verified" if summary["verified_dispatches"] else "no_work"
    return {"schema_version": 2, "provenance": "live", "checked_at": _iso(checked_at), "status": status,
            "enforcement": "detection_only",
            "scope": {"kind": "visible_local_runs", "host": "local", "remote": False,
                      "unrecorded": False, "acl_hidden": False},
            "coverage": {"status": "complete" if complete else "incomplete",
                         "discovery_complete": discovery_complete, "run_pages": pages,
                         "discovered_runs": len(ids), "checked_runs": len(reports),
                         "commands": queries.commands, "runtime_id": queries.runtime,
                         "elapsed_seconds": round(elapsed, 6),
                         "limits": {"runs": max_runs, "pages": max_pages, "commands": max_commands,
                                    "seconds": max_seconds, "command_timeout": command_timeout}},
            "sources": sources, "summary": summary, "runs": reports, "findings": findings}
