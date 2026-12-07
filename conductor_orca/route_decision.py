"""Local, append-only human approvals for an audited Jev escalation."""
import argparse
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid

from . import common, model_route

REFUSED = 9
SELECTOR_PATTERN = r"[a-z0-9-]+/[A-Za-z0-9._-]+:[a-z0-9-]+"


class DecisionError(Exception):
    pass


def snapshot(task_path, spec_path, profile, item, repo):
    task_bytes = Path(task_path).read_bytes()
    spec_bytes = spec_path.read_bytes()
    task = json.loads(task_bytes)
    if not isinstance(task, dict):
        raise DecisionError("task must be a JSON object")
    return task, spec_bytes.decode("utf-8"), dict(
        task_sha256=sha256(task_bytes).hexdigest(), spec_sha256=sha256(spec_bytes).hexdigest(),
        profile=profile, item=item, repo=repo)


def _risk_flags(task, profile, item):
    context = {key: task[key] for key in model_route.TASK_FIELDS if key in task}
    exact_escalation, flags = False, set()
    try:
        with open(model_route.default_log_path(), encoding="utf-8") as log:
            fcntl.flock(log, fcntl.LOCK_SH)
            for line in log:
                row = json.loads(line)
                if (row.get("schema") != 1 or row.get("question") != model_route.QUESTION or
                        row.get("profile") != profile or str(row.get("item")) != str(item)):
                    continue
                audited = row["task"]
                exact = audited == context
                same_id = task.get("id") and audited.get("id") == task["id"]
                if exact or same_id:
                    # A later, lower Jev score (or a revision of a named task) does not erase known risk.
                    flags.update(row["risk_flags"])
                    if "high_risk" in row["escalation_reasons"]:
                        flags.add("high_risk")
                exact_escalation |= exact and row.get("escalate_to_nho") is True
    except FileNotFoundError:
        pass
    if not exact_escalation:
        raise DecisionError("no recorded escalation for this task, profile and item")
    return flags


def _authority(approver, owner_ref, flags):
    if approver not in ("nho", "owner"):
        raise DecisionError("invalid approver")
    if "high_risk" in flags and (approver != "owner" or not re.fullmatch(r"\S+", owner_ref or "")):
        raise DecisionError("high_risk requires --approver owner with --owner-ref (item event ID)")


def _path(decision_id):
    if not re.fullmatch(r"[0-9a-f]{32}", decision_id):
        raise DecisionError("invalid decision ID")
    return Path(common.HOME) / ".conductor" / "route-decisions" / (decision_id + ".json")


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _record(args):
    if args.item < 1 or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.profile) or not args.repo.strip():
        raise DecisionError("expected a valid profile, positive item and nonempty repo")
    if not re.fullmatch(SELECTOR_PATTERN, args.selector) or not args.reason.strip():
        raise DecisionError("expected a provider/model:level selector and nonempty reason")
    ttl = re.fullmatch(r"([1-9][0-9]*)([smhd])", args.ttl)
    if not ttl:
        raise DecisionError("TTL must be a positive duration, e.g. 24h")
    task, _, binding = snapshot(args.task, args.spec_file, args.profile, args.item, args.repo)
    flags = _risk_flags(task, args.profile, args.item)
    _authority(args.approver, args.owner_ref, flags)
    decision_id, now = uuid.uuid4().hex, int(time.time())
    path = _path(decision_id)
    record = dict(binding, schema=1, id=decision_id, selector=args.selector, approver=args.approver,
                  reason=args.reason, owner_ref=args.owner_ref, risk_flags=sorted(flags), issued_at=now,
                  expires_at=now + int(ttl[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[ttl[2]])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = common.exclusive_temp(path.parent, ".record-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(record, handle, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, path)  # Publish only a complete record; never replace an existing ID.
        _sync_dir(path.parent)
    finally:
        Path(tmp).unlink()
    return decision_id


def _available(record, used):
    if os.path.lexists(used):
        raise DecisionError("route decision already used")
    if type(record["expires_at"]) is not int or record["expires_at"] <= time.time():
        raise DecisionError("route decision expired")


def load(decision_id, task, binding, expected_selector):
    path = _path(decision_id)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        raise DecisionError("route decision not found") from exc
    with os.fdopen(fd, encoding="utf-8") as handle:
        mode = os.fstat(handle.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
            raise DecisionError("route decision must be a regular 0600 file")
        record = json.load(handle)
    if record.get("schema") != 1 or record.get("id") != decision_id:
        raise DecisionError("invalid route decision record")
    _available(record, path.with_suffix(".used"))
    if expected_selector is not None:
        binding = dict(binding, selector=expected_selector)
    for key, value in binding.items():
        if record.get(key) != value or type(record[key]) is not type(value):
            raise DecisionError(f"route decision mismatch: {key}")
    recorded_flags = set(record["risk_flags"])
    flags = _risk_flags(task, binding["profile"], binding["item"])
    _authority(record["approver"], record["owner_ref"], recorded_flags | flags)
    if new_flags := flags - recorded_flags:
        raise DecisionError("new risk flags require another decision: " + ", ".join(sorted(new_flags)))
    return record


def consume(record, *, dry_run):
    path = _path(record["id"])
    used = path.with_suffix(".used")
    _available(record, used)
    if not dry_run:
        try:
            # Claim before contacting Orca. An ambiguous receipt or local crash must not permit replay.
            os.link(path, used)
            _sync_dir(path.parent)
        except FileExistsError as exc:
            raise DecisionError("route decision already used") from exc
        except OSError as exc:
            raise DecisionError(f"could not reserve route decision: {exc}") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(prog="route-decision", description=__doc__)
    record = parser.add_subparsers(dest="command", required=True).add_parser("record")
    record.add_argument("--task", required=True, type=Path)
    record.add_argument("--profile", required=True)
    record.add_argument("--item", required=True, type=int)
    record.add_argument("--repo", required=True)
    record.add_argument("--spec-file", required=True, type=Path)
    record.add_argument("--selector", required=True)
    record.add_argument("--approver", required=True, choices=("nho", "owner"))
    record.add_argument("--reason", required=True)
    record.add_argument("--owner-ref", help="item event ID for the owner's approval")
    record.add_argument("--ttl", default="24h", help="positive duration in s, m, h or d (default 24h)")
    args = parser.parse_args(argv)
    try:
        print(_record(args))
    except (DecisionError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"route-decision: {exc}", file=sys.stderr)
        return 2
    return 0
