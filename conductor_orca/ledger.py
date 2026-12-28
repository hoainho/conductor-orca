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
WRITER_ROLES = ("implement", "fix")
_RESULT_MARKER = "result"


class DispatchState(NamedTuple):
    status: str
    run_status: str | None = None
    completed_at: str | None = None
    dispatched_at: str | None = None


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def launch_event(row):
    return (row.get("dispatch_event") in ("dispatch", "handoff")
            and isinstance(row.get("dispatch"), str) and bool(row["dispatch"]))


def work_key(row):
    return str(row.get("item")), row.get("lineage") or row.get("quota_task") or row.get("task") or row["dispatch"]


def final_outcome(row):
    return row.get("outcome") in FINAL_OUTCOMES and not launch_event(row) and row.get("run_status") != "quota"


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
    if status not in ("completed", "failed", "circuit_broken", "cancelled"):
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


def jsonl_records(handle):
    for line in handle:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def _existing_result(existing, value):
    if existing.get("outcome") == value["outcome"] and existing.get("result_evidence") == value["result_evidence"]:
        return existing
    raise LedgerError("dispatch already has a final outcome; existing ledger row kept")


def append_once(path, value):
    """Append under a lock; reject rather than replace a run/event that already exists."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    run_id = value.get("run_id")
    event = event_type(value)
    with open(path, "a+" if run_id else "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        if run_id:
            handle.seek(0)
            for existing in jsonl_records(handle):
                if (value.get("dispatch_event") == _RESULT_MARKER and final_outcome(existing)
                        and (existing.get("company"), existing.get("dispatch")) == (value["company"], value["dispatch"])):
                    return _existing_result(existing, value)
                if existing.get("run_id") == run_id and event_type(existing) == event:
                    raise DuplicateRunError("duplicate, kept existing %s event for run %s" % (event, run_id))
        handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return value


def append_record(record, path=None, policy_path=None, omp_config=None, *, require_provenance=True):
    path = path or ledger_path()
    policy_path = policy_path or policy_dir()
    value = stamp(record)
    errors = validate(value, "ledger-line")
    if value.get("dispatch_event") == _RESULT_MARKER and not (
            value.get("event_type") == "verdict" and final_outcome(value) and
            all(value.get(field) for field in ("dispatch", "run_status", "result_evidence"))):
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


def _record_result(profile, dispatch_id, outcome, evidence):
    path = ledger_path()
    launch = final = None
    with open(path, encoding="utf-8") as handle:
        for row in jsonl_records(handle):
            if (row.get("company"), row.get("dispatch")) != (profile, dispatch_id):
                continue
            if launch_event(row):
                launch = row
            if final_outcome(row):
                final = row
    if launch is None:
        raise LedgerError("no gate launch for this profile and dispatch")
    result = dict(outcome=outcome, result_evidence=evidence)
    if final is not None:
        return _existing_result(final, result)
    state = dispatch_state(launch)
    if state is None or state.run_status is None:
        raise LedgerError("Orca did not confirm this dispatch has ended")
    result.update({key: launch[key] for key in ("company", "item", "dispatch", "task", "bot", "lineage",
                   "role", "model_requested", "model_launched", "model_actual", "provider", "attempt") if key in launch})
    result.update(event_type="verdict", dispatch_event=_RESULT_MARKER,
                  ts=datetime.now(timezone.utc).isoformat(), run_status=state.run_status,
                  dispatch_status=state.status, completed_at=state.completed_at, dispatched_at=state.dispatched_at,
                  run_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"conductor-orca:result:{profile}:{dispatch_id}")))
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
    else:
        parser.add_argument("record", nargs="?", default="-", help="JSON file; default stdin")
    args = parser.parse_args(argv[1:] if recording else argv)
    try:
        if recording:
            if not re.fullmatch(r"(review|test|owner):[A-Za-z0-9][A-Za-z0-9._:/@#%+?-]{0,254}", args.evidence):
                raise LedgerError("expected a review:, test:, or owner: evidence reference without free text")
            result = _record_result(args.profile, args.dispatch, args.outcome, args.evidence)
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
