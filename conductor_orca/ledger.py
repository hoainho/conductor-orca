"""Validated, provenance-stamped append-only Orca ledger writer."""
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from typing import NamedTuple
import uuid

from .common import ledger_path, load_json, load_omp_config, policy_dir
from .schema import stamp, validate


class LedgerError(Exception):
    pass


class DuplicateRunError(LedgerError):
    pass


FINAL_OUTCOMES = ("accepted", "send_back", "failed", "abandoned")
_FAILURE_KINDS = ("provider_failure", "transport_failure")
_RESULT_EVIDENCE = re.compile(r"(review|test|owner):[A-Za-z0-9][A-Za-z0-9._:/@#%+?-]{0,254}")
WRITER_ROLES = ("implement", "fix")
_RESULT_MARKER = "result"
_TERMINAL_RUN_STATES = ("succeeded", "failed", "aborted", "unknown")
_TERMINAL_DISPATCH_STATES = ("completed", "failed", "circuit_broken", "cancelled")


class DispatchState(NamedTuple):
    status: str
    run_status: str | None = None
    completed_at: str | None = None
    dispatched_at: str | None = None


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def launch_event(row):
    return (row.get("dispatch_event") in ("dispatch", "handoff")
            and isinstance(row.get("dispatch"), str) and bool(row["dispatch"]))


def work_key(row):
    return str(row.get("item")), row.get("lineage") or row.get("quota_task") or row.get("task") or row["dispatch"]


def final_outcome(row):
    return (row.get("outcome") in FINAL_OUTCOMES and not launch_event(row) and row.get("run_status") != "quota"
            and not ("harness" in row and "exit" in row and event_type(row) == "run"))


def _iso(value):
    parsed = timestamp(value)
    return parsed.isoformat().replace("+00:00", "Z") if parsed else None


def dispatch_state(row):
    """Strict read-only projection of the exact Orca dispatch; never echo the receipt."""
    executable = os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca"
    try:
        proc = subprocess.run([executable, "orchestration", "worker-show", "--environment", "local",
                               "--dispatch", row["dispatch"], "--json", "--full"],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=3, check=True)
        envelope = json.loads(proc.stdout)
        result = envelope["result"]
        record = result["dispatch"]
        if (envelope["ok"] is not True or record["id"] != row["dispatch"] or
                (row.get("task") and record["taskId"] != row["task"])):
            return None
        status = record["status"]
        worker = (result.get("worker") or {}).get("state")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return None
    dispatched_at = _iso(record.get("dispatchedAt"))  # Orca writes this field in SQLite UTC seconds.
    if status in ("created", "pending", "dispatched", "ready", "starting", "running"):
        return DispatchState(status, dispatched_at=dispatched_at)
    if status not in _TERMINAL_DISPATCH_STATES:
        return None
    run_status = ("aborted" if status == "cancelled" or worker in ("stopped", "abandoned") else
                  "failed" if status in ("failed", "circuit_broken") or worker == "failed" else
                  "succeeded" if worker == "succeeded" else "unknown")
    return DispatchState(status, run_status, _iso(record.get("completedAt")), dispatched_at)


def _policy_commit(path):
    result = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True,
                            env=dict(os.environ, GIT_ALLOW_PROTOCOL="none"))
    if result.returncode or not re.fullmatch(r"[0-9a-fA-F]{40,64}", result.stdout.strip()):
        raise LedgerError("cannot resolve policy git commit: %s" % (result.stderr or result.stdout).strip()[:300])
    return result.stdout.strip()


def _playbook_version(path):
    try:
        with open(os.path.join(path, "playbook.md"), encoding="utf-8") as handle:
            first = handle.readline().strip()
    except OSError as exc:
        raise LedgerError("cannot read policy playbook: %s" % exc)
    match = re.search(r"\((v[0-9]+)(?:,|\))", first, re.I)
    if not match:
        raise LedgerError("playbook heading has no version: %r" % first)
    return match.group(1)


def _roles_hash(omp_config):
    roles = omp_config.get("modelRoles") if isinstance(omp_config, dict) else None
    if not isinstance(roles, dict):
        raise LedgerError("omp config has no modelRoles object")
    canonical = json.dumps(roles, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _provenance(policy_path, omp_config):
    if omp_config is None:
        try:
            import yaml
        except ImportError as exc:
            raise LedgerError("PyYAML is required to read OMP config") from exc
        try:
            omp_config = load_omp_config()
        except yaml.YAMLError as exc:
            raise LedgerError("invalid OMP YAML config") from exc
    return dict(policy_commit=_policy_commit(policy_path), playbook_version=_playbook_version(policy_path),
                model_roles_hash=_roles_hash(omp_config))


def event_type(record):
    return record.get("event_type", "run")


def _json_object(line):
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def jsonl_records(handle):
    for line in handle:
        if (value := _json_object(line)) is not None:
            yield value


def _ledger_rows(handle):
    for number, raw in enumerate(handle, 1):
        try:
            row = _json_object(raw.decode("utf-8"))
        except (UnicodeError, RecursionError):
            row = None
        yield number, row


def _dispatch_row_valid(row):
    # Validate only fields consumed here, not the write schema: historical rows
    # can lack current provenance and evidence, and non-dispatch rows are valid.
    dispatch, marker = row.get("dispatch"), row.get("dispatch_event")
    opening = marker in ("dispatch", "handoff")
    result = marker == _RESULT_MARKER
    if dispatch is None:
        return not (opening or result)
    if not isinstance(dispatch, str) or not dispatch or not isinstance(row.get("company"), str):
        return False
    if opening or result or final_outcome(row):
        if timestamp(row.get("ts")) is None or not row["company"]:
            return False
    if opening:
        return (isinstance(row.get("role"), str) and bool(row["role"].strip())
                and "item" in row and type(row["item"]) in (str, int, type(None))
                and all(row.get(key) is None or isinstance(row[key], str) for key in (
                    "worktree_path", "lineage", "quota_task", "task", "retry_of", "model_launched")))
    if result:
        return (event_type(row) == "verdict" and final_outcome(row)
                and row.get("run_status") in _TERMINAL_RUN_STATES
                and row.get("dispatch_status") in _TERMINAL_DISPATCH_STATES
                and "completed_at" in row
                and all(row.get(key) is None or timestamp(row[key]) is not None
                        for key in ("completed_at", "dispatched_at")))
    return True


def dispatch_records(handle):
    """Yield valid rows with their physical ledger line numbers; warn once per scan."""
    skipped = 0
    for number, row in _ledger_rows(handle):
        if row is None or not _dispatch_row_valid(row):
            skipped += 1
        else:
            yield number, row
    if skipped:
        print(f"ledger: warning: skipped {skipped} malformed or incomplete ledger rows", file=sys.stderr)


def _check_result(current, value):
    replaces = value.get("replaces_line")
    if current is None:
        if replaces is not None:
            raise LedgerError("no final outcome to replace for this dispatch")
        return None
    number, previous = current
    same_evidence = previous.get("result_evidence") == value["result_evidence"]
    if replaces is None:
        if previous["outcome"] == value["outcome"] and same_evidence and (
                previous.get("failure_kind") == value.get("failure_kind")):
            return previous
        raise LedgerError(f"dispatch already has a final outcome at line {number}; use --replace {number} with new evidence")
    if replaces != number:
        raise LedgerError(f"current final outcome is at line {number}, not line {replaces}; ledger unchanged")
    if same_evidence:
        raise LedgerError("replacing a final outcome requires new evidence")
    return None


def resume_verdict(handle, predecessor, *, expected=None):
    """Read the prerequisite verdict, also under the append lock when claiming a resume."""
    dispatch = predecessor.get("retry_of") if expected is not None else predecessor["dispatch"]
    company, task = predecessor["company"], predecessor["task"]
    verdict = None
    for _, row in _ledger_rows(handle):
        if row is None:
            raise LedgerError("unreadable ledger row; cannot prove the predecessor's resume history")
        if row.get("company") != company:
            continue
        if (row.get("retry_of") == dispatch
                and (row.get("dispatch_event") == "resume_attempt" or launch_event(row))):
            raise LedgerError("the predecessor already has a replacement attempt; inspect it, do not replay")
        if (launch_event(row) and row.get("role") == predecessor["role"] and work_key(row) == work_key(predecessor)
                and type(row.get("repair_round")) is int and row["repair_round"] > predecessor["repair_round"]):
            raise LedgerError("a higher repair round has already started")
        if row.get("dispatch") == dispatch and final_outcome(row):
            if row["outcome"] in ("accepted", "send_back"):
                raise LedgerError(f"predecessor has an {row['outcome']} verdict; do not resume this round")
            verdict = row
    if (verdict is None or verdict.get("dispatch_event") != _RESULT_MARKER or not _dispatch_row_valid(verdict)
            or verdict.get("dispatch_status") != "failed" or verdict.get("task") != task
            or not _RESULT_EVIDENCE.fullmatch(verdict.get("result_evidence") or "")
            or not verdict.get("run_id") or verdict["outcome"] == "failed"
            and verdict.get("failure_kind") not in _FAILURE_KINDS):
        raise LedgerError("resume requires a recorded abandoned or provider/transport-failed result with evidence")
    if expected is not None and verdict["run_id"] != expected:
        raise LedgerError("predecessor verdict changed during resume; no replacement started")
    return verdict


def append_once(path, value):
    """Serialize duplicate checks and appends, including the replacement precondition."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    run_id = value.get("run_id")
    event = event_type(value)
    is_result = value.get("dispatch_event") == _RESULT_MARKER
    with open(path, "a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        if value.get("dispatch_event") == "resume_attempt":
            handle.seek(0)
            resume_verdict(handle, value, expected=value["resume_result"])
        if run_id:
            handle.seek(0)
            current = None
            duplicate = False
            for number, existing in _ledger_rows(handle):
                if existing is None:
                    continue
                if (is_result and (existing.get("company"), existing.get("dispatch")) ==
                        (value["company"], value["dispatch"]) and final_outcome(existing) and _dispatch_row_valid(existing)):
                    current = number, existing
                if existing.get("run_id") == run_id and event_type(existing) == event:
                    duplicate = True
                    if not is_result:
                        break
            if is_result and (same := _check_result(current, value)) is not None:
                return same
            if duplicate:
                raise DuplicateRunError("duplicate, kept existing %s event for run %s" % (event, run_id))
        line = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
        if handle.seek(0, os.SEEK_END):
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                line = b"\n" + line
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
    return value


def append_record(record, path=None, policy_path=None, omp_config=None, *, require_provenance=True):
    path = path or ledger_path()
    policy_path = policy_path or policy_dir()
    value = stamp(record)
    errors = validate(value, "ledger-line")
    if value.get("dispatch_event") == _RESULT_MARKER and not (_dispatch_row_valid(value) and value.get("result_evidence")):
        errors.append("result requires a dispatch, terminal run status, final outcome, and evidence reference")
    if errors:
        raise LedgerError("invalid ledger record: " + "; ".join(errors))
    try:
        value.update(_provenance(policy_path, omp_config))
    except (LedgerError, OSError, ValueError, TypeError):
        if require_provenance and "harness" not in value:
            raise
        value.update(policy_commit=None, playbook_version=None, model_roles_hash=None,
                     flags=[*value.get("flags", []), "provenance_unavailable"])
    return append_once(path, value)


def _record_result(profile, dispatch_id, outcome, evidence, replaces, failure_kind=None):
    path = ledger_path()
    launch = current = None
    with open(path, "rb") as handle:
        for number, row in dispatch_records(handle):
            if (row.get("company"), row.get("dispatch")) != (profile, dispatch_id):
                continue
            if launch_event(row):
                launch = row
            elif final_outcome(row):
                current = number, row
    if launch is None:
        raise LedgerError("no gate launch for this profile and dispatch")
    result = dict(outcome=outcome, result_evidence=evidence)
    if failure_kind is not None:
        result["failure_kind"] = failure_kind
    if replaces is not None:
        result["replaces_line"] = replaces
    if (same := _check_result(current, result)) is not None:
        return same
    state = dispatch_state(launch)
    if state is None or state.run_status is None:
        raise LedgerError("Orca did not confirm this dispatch has ended")
    result.update({key: launch[key] for key in ("company", "item", "dispatch", "task", "bot", "lineage",
                   "role", "model_requested", "model_launched", "model_actual", "provider", "attempt") if key in launch})
    result.update(event_type="verdict", dispatch_event=_RESULT_MARKER,
                  ts=datetime.now(timezone.utc).isoformat(), run_status=state.run_status,
                  dispatch_status=state.status, completed_at=state.completed_at, dispatched_at=state.dispatched_at,
                  run_id=str(uuid.uuid4()))
    return append_record(result, path)


def main(argv=None):
    import argparse
    argv = sys.argv[1:] if argv is None else argv
    recording = argv[:1] == ["result"]
    parser = argparse.ArgumentParser(prog="ledger-append result" if recording else "ledger-append",
                                     description="Validate, stamp and append one Orca ledger line.",
                                     epilog=None if recording else "Use ledger-append result --help for final dispatch outcomes.")
    if recording:
        parser.add_argument("--profile", required=True)
        parser.add_argument("--dispatch", required=True)
        parser.add_argument("--outcome", required=True, choices=FINAL_OUTCOMES)
        parser.add_argument("--evidence", required=True, metavar="{review,test,owner}:REF",
                            help="reference to an existing review, test artifact or owner decision")
        parser.add_argument("--failure-kind", choices=_FAILURE_KINDS,
                            help="classify a failed or abandoned attempt using the recorded evidence")
        parser.add_argument("--replace", type=int, metavar="LINE",
                            help="supersede the current result at this 1-based ledger line with new evidence")
    else:
        parser.add_argument("record", nargs="?", default="-", help="JSON file; default stdin")
    args = parser.parse_args(argv[1:] if recording else argv)
    try:
        if recording:
            if not _RESULT_EVIDENCE.fullmatch(args.evidence):
                raise LedgerError("expected a review:, test:, or owner: evidence reference without free text")
            if args.replace is not None and args.replace < 1:
                raise LedgerError("--replace must name a positive ledger line number")
            if args.failure_kind is not None and args.outcome not in ("abandoned", "failed"):
                raise LedgerError("--failure-kind requires an abandoned or failed outcome")
            result = _record_result(args.profile, args.dispatch, args.outcome, args.evidence, args.replace,
                                    args.failure_kind)
        elif args.record == "-":
            result = append_record(json.load(sys.stdin))
        else:
            result = append_record(load_json(args.record))
    except (OSError, ValueError, LedgerError) as exc:
        print("ledger-append: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
