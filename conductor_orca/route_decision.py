"""Append-only human approvals for audited Jev routes."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

from . import common, model_route

REFUSED = 9
SELECTOR_PATTERN = r"[a-z0-9-]+/[A-Za-z0-9._-]+:[a-z0-9-]+"


class DecisionError(Exception):
    pass


def snapshot(task_path, spec_path, profile, item, repo, worktree):
    if worktree not in ("new-child", "new-top-level") and not re.fullmatch(r"id:[^:]+::/.*", worktree):
        raise common.ScopeError("route decisions require new-child, new-top-level or a stable id:<repo-id>::<path> worktree")
    task_bytes = Path(task_path).read_bytes()
    spec_bytes = spec_path.read_bytes()
    task = json.loads(task_bytes)
    if not isinstance(task, dict):
        raise DecisionError("task must be a JSON object")
    return task, spec_bytes.decode("utf-8"), dict(
        task_sha256=sha256(task_bytes).hexdigest(), spec_sha256=sha256(spec_bytes).hexdigest(),
        profile=profile, item=item, repo=repo, worktree=worktree)


def _audit(task, profile, item):
    latest, flags, observed = None, set(), 0
    for row, exact in model_route.audit_rows(task, profile, item, model_route.default_log_path()):
        flags.update(row["risk_flags"])
        if "high_risk" in row["escalation_reasons"]:
            flags.add("high_risk")
        if row["role"] == "implement":
            observed = max(observed, int(row["task"].get("send_backs") or 0))
        if exact:
            latest = row
    if latest is None:
        raise DecisionError("no recorded escalation or Jev route for this task, profile and item")
    if block := model_route.repair_block(task, observed):
        raise DecisionError(f"route decision cannot bypass {block}")
    refused = set(latest.get("refusal_reasons") or ()) | model_route.UNROUTABLE.intersection(latest["escalation_reasons"])
    if task.get("budget_exceeded"):
        refused.add("budget_exceeded")
    if refused:
        raise DecisionError("route decision cannot bypass " + ", ".join(sorted(refused)))
    # Old escalation rows never grant the new, narrower Nho authority.
    escalation = latest.get("escalate_to", "owner" if latest.get("escalate_to_nho") else None)
    return escalation, flags


def _authority(approver, owner_ref, flags, escalated):
    if approver not in ("nho", "owner"):
        raise DecisionError("invalid approver")
    if approver == "nho" and (escalated == "owner" or flags & model_route.OWNER_FLAGS):
        reason = ", ".join(sorted(flags & model_route.OWNER_FLAGS)) or "this route"
        raise DecisionError(f"{reason} requires --approver owner with --owner-ref (item event ID)")
    if escalated is None and approver != "owner":
        raise DecisionError("only the owner may override Jev exit 0")
    if "high_risk" in flags and (approver != "owner" or not re.fullmatch(r"\S+", owner_ref or "")):
        raise DecisionError("high_risk requires --approver owner with --owner-ref (item event ID)")
    if approver == "owner" and not re.fullmatch(r"\S+", owner_ref or ""):
        raise DecisionError("owner approval requires --owner-ref (item event ID)")


def _owner_comment(item, event_id):
    orca = os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca"
    cmd = [orca, "bot", "item", "show", str(item), "--environment", "local", "--json"]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True)
        reply = json.loads(result.stdout)
        if reply["ok"] is not True or reply["result"]["item"]["number"] != item:
            raise DecisionError("Orca did not confirm the item for owner approval")
        for event in reply["result"]["events"]:
            if event["id"] == event_id:
                if event["actor"]["kind"] == "owner" and event["kind"] == "commented":
                    text = event["data"]["text"]
                    if isinstance(text, str) and text.strip():
                        return text
                break
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise DecisionError("could not verify owner approval with Orca") from exc
    raise DecisionError("owner event is missing or is not an owner comment on this item")


def _path(decision_id):
    if not re.fullmatch(r"[0-9a-f]{32}", decision_id):
        raise DecisionError("invalid decision ID")
    return Path(common.HOME) / ".conductor" / "route-decisions" / (decision_id + ".json")


def _owner_claim_path(directory, item, event_id):
    key = sha256(f"{item}:{event_id}".encode("utf-8")).hexdigest()
    return directory / f"owner-event-{key}.claim"


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path, data):
    fd, tmp = common.exclusive_temp(path.parent, ".record-")
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, path)  # Publish only a complete file; never replace an existing entry.
        _sync_dir(path.parent)
    finally:
        Path(tmp).unlink()


def _read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
            raise DecisionError("route decision store requires a regular 0600 file owned by the current user")
        return handle.read()


def _record(args):
    if args.item < 1:
        raise DecisionError("expected a positive item")
    if not re.fullmatch(SELECTOR_PATTERN, args.selector) or not args.reason.strip():
        raise DecisionError("expected a provider/model:level selector and nonempty reason")
    ttl = re.fullmatch(r"([1-9][0-9]*)([smhd])", args.ttl)
    if not ttl:
        raise DecisionError("TTL must be a positive duration, e.g. 24h")
    if not re.fullmatch(r"id:[^:]+", args.repo):
        raise common.ScopeError("record requires a stable repo id:<repo-id>")
    common.require_profile_repo(common.load_active_profile(args.profile), args.repo)
    if args.worktree.startswith("id:") and args.worktree.partition("::")[0] != args.repo:
        raise common.ScopeError("worktree does not belong to the requested repo")
    task, _, binding = snapshot(args.task, args.spec_file, args.profile, args.item, args.repo, args.worktree)
    escalated, flags = _audit(task, args.profile, args.item)
    _authority(args.approver, args.owner_ref, flags, escalated)
    decision_id, now = uuid.uuid4().hex, int(time.time())
    path = _path(decision_id)
    record = dict(binding, schema=2, id=decision_id, selector=args.selector, approver=args.approver,
                  reason=args.reason, owner_ref=args.owner_ref, risk_flags=sorted(flags), issued_at=now,
                  expires_at=now + int(ttl[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[ttl[2]])
    if args.approver == "owner":
        text = _owner_comment(args.item, args.owner_ref)
        record.update(owner_event_text=text, owner_event_sha256=sha256(text.encode("utf-8")).hexdigest())
        if not escalated:
            record["override_by"] = "owner"
    encoded = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.approver == "owner":
        claim = _owner_claim_path(path.parent, args.item, args.owner_ref)
        # Reserve before publishing the receipt. An interrupted write must not free the event.
        try:
            _publish(claim, decision_id.encode("ascii"))
        except FileExistsError as exc:
            raise DecisionError("owner event already claimed by a route decision") from exc
    _publish(path, encoded)
    # The per-ID index is append-only and covers the exact receipt bytes. A crash between publishes
    # leaves an unusable receipt; no ID is printed until both entries are durable.
    _publish(path.with_suffix(".sha256"), sha256(encoded).hexdigest().encode("ascii"))
    return decision_id


def _available(record, used):
    if os.path.lexists(used):
        raise DecisionError("route decision already used")
    if type(record["expires_at"]) is not int or record["expires_at"] <= time.time():
        raise DecisionError("route decision expired")


def load(decision_id, task, binding, expected_selector):
    path = _path(decision_id)
    try:
        encoded = _read_private(path)
    except FileNotFoundError as exc:
        raise DecisionError("route decision not found") from exc
    try:
        indexed = _read_private(path.with_suffix(".sha256"))
    except FileNotFoundError as exc:
        raise DecisionError("route decision integrity index missing; record a new decision") from exc
    if sha256(encoded).hexdigest().encode("ascii") != indexed:
        raise DecisionError("route decision integrity hash does not match")
    record = json.loads(encoded)
    if record.get("schema") != 2 or record.get("id") != decision_id:
        raise DecisionError("invalid route decision record")
    _available(record, path.with_suffix(".used"))
    if expected_selector is not None:
        binding = dict(binding, selector=expected_selector)
    for key, value in binding.items():
        if record.get(key) != value or type(record[key]) is not type(value):
            raise DecisionError(f"route decision mismatch: {key}")
    recorded_flags = set(record["risk_flags"])
    escalated, flags = _audit(task, binding["profile"], binding["item"])
    _authority(record["approver"], record["owner_ref"], recorded_flags | flags, escalated)
    if (record.get("override_by") == "owner") != (escalated is None):
        raise DecisionError("Jev route status changed; record a new decision")
    if record["approver"] == "owner":
        claim = _owner_claim_path(path.parent, binding["item"], record["owner_ref"])
        try:
            claimed_id = _read_private(claim)
        except FileNotFoundError as exc:
            raise DecisionError("owner event claim missing; record a new decision") from exc
        if claimed_id != decision_id.encode("ascii"):
            raise DecisionError("owner event claim does not match this decision")
        text = _owner_comment(binding["item"], record["owner_ref"])
        if text != record["owner_event_text"] or sha256(text.encode("utf-8")).hexdigest() != record["owner_event_sha256"]:
            raise DecisionError("owner event text changed since the decision was recorded")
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
    record.add_argument("--worktree", default="new-child", help="placement or stable existing worktree ID (default: new-child)")
    record.add_argument("--spec-file", required=True, type=Path)
    record.add_argument("--selector", required=True)
    record.add_argument("--approver", required=True, choices=("nho", "owner"))
    record.add_argument("--reason", required=True)
    record.add_argument("--owner-ref", help="item event ID; required for --approver owner")
    record.add_argument("--ttl", default="24h", help="positive duration in s, m, h or d (default 24h)")
    args = parser.parse_args(argv)
    try:
        print(_record(args))
    except common.ScopeError as exc:
        print(f"route-decision: {exc}", file=sys.stderr)
        return exc.exit_code
    except (DecisionError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"route-decision: {exc}", file=sys.stderr)
        return 2
    return 0
