"""Append-only human approvals for audited Jev routes."""
import argparse
from contextlib import contextmanager
import fcntl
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

from . import common, model_route, quota, routing

REFUSED = 9
SELECTOR_PATTERN = r"[a-z0-9-]+/[A-Za-z0-9._-]+:[a-z0-9-]+"
NHO_DEPRECATED = "deprecated: dùng owner hoặc luật xác định"

EXACT_SELECTOR = "openai-codex/gpt-6.3-astra:xhigh"
EXACT_PROFILE, EXACT_ITEM = "pixelforge", 297
EXACT_REPO = "id:fc043228-cefc-47c3-86de-3db824d632d2"
EXACT_TASK = "pf-formula-creatures-p22"
EXACT_WORKTREE = "formula-creatures"
OWNER_REVIEW_LANE = "review-astra63-owner"
# The routing table serves these roles on Astra 6.3 at these efforts without an exact receipt; #297 is role implement.
ASTRA_ROLES = ("plan", "review", "security")
ASTRA_EFFORTS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")


class DecisionError(Exception):
    pass


def is_exact_model(selector):
    return common.model_of(selector).lower() in ("gpt-6.3-astra", "gpt-6-3-astra")


def is_exact_task(task, profile, item):
    return (task.get("id"), profile, item) == (EXACT_TASK, EXACT_PROFILE, EXACT_ITEM)


def _ordinary_effort(selector):
    return selector.partition(":")[2] in ASTRA_EFFORTS


def _native_astra_ordinary_effort(selector):
    return selector.partition(":")[0] == EXACT_SELECTOR.partition(":")[0] and _ordinary_effort(selector)


def is_native_astra_plan(role, selector):
    return role == "plan" and _native_astra_ordinary_effort(selector)


def served_model(selector, rules):
    """The routing-table key of a selector whose provider really serves that spelling of the model."""
    key = routing.model_key(selector, rules)
    if not key or selector.partition(":")[0] not in (rules["models"][key]["native"], rules["models"][key].get("devin")):
        raise DecisionError("selector is not served by the routing table")
    return key


def _owner_review_binding(task, selector):
    if task.get("role") != "review" or not _native_astra_ordinary_effort(selector):
        return {}
    if (model_route.review_waiver_requested(task)
            and routing.family_of(task.get("writer_model"), quota.load_rules()) == "gpt"):
        return {}       # the waiver is really used: an ordinary receipt, because this lane never reviews a GPT writer
    task_id = task.get("id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise DecisionError("owner-pinned Astra review requires a task ID")
    return dict(route_lane=OWNER_REVIEW_LANE, role="review", task=task_id)


def requires_exact_lane(role, selector):
    return is_exact_model(selector) and not (role in ASTRA_ROLES and _ordinary_effort(selector))


def _exact_approval(task, binding, selector, owner_ref):
    """Require the owner to approve this snapshot, not merely to have commented on the item."""
    if not requires_exact_lane(task.get("role"), selector):
        if is_exact_task(task, binding["profile"], binding["item"]):
            raise DecisionError(f"this task requires an exact owner receipt for {EXACT_SELECTOR}")
        return None
    if selector != EXACT_SELECTOR or task.get("level", "xhigh") != "xhigh":
        raise DecisionError(f"exact override requires the provider, model and effort {EXACT_SELECTOR}")
    payload = dict(binding, task=task.get("id"), role=task.get("role"), selector=selector)
    for field, expected in (("profile", EXACT_PROFILE), ("item", EXACT_ITEM), ("repo", EXACT_REPO),
                            ("task", EXACT_TASK), ("role", "implement")):
        if payload[field] != expected:
            raise DecisionError(f"exact override mismatch: {field}")
    repo, sep, path = binding["worktree"].partition("::")
    if (repo != EXACT_REPO or not sep or str(Path(path)) != path or ".." in Path(path).parts
            or Path(path).name != EXACT_WORKTREE):
        raise DecisionError(f"exact override requires the stable existing {EXACT_WORKTREE} worktree ID")
    if owner_ref in ("e6532", "e6571"):
        raise DecisionError(f"{owner_ref} approves a gate change, not a worker launch; get a fresh owner event")
    if model_route.repair_round(task) >= 2:
        raise DecisionError("exact override cannot replace the mandatory Opus repair route")
    if task.get("native_pool_available", True) is not True or model_route.REVIEW_WAIVER in (task.get("tags") or ()):
        raise DecisionError("exact override requires the native lane and cannot waive writer independence")
    return "approve-exact-dispatch " + json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _require_exact_approval(text, approval):
    if approval is not None and text.strip() != approval:
        raise DecisionError(f"owner launch comment must be exactly: {approval}")
    if approval is None and text.strip().startswith("approve-exact-dispatch "):
        raise DecisionError("an exact launch comment cannot authorize an ordinary route")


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


def _copied_waiver(task, flags):
    """Earlier builds copied another task's review waiver onto later rows, and from them into receipts.

    Both are immutable, so the copy is recognised when read: a waiver this task does not ask for.
    """
    return model_route.REVIEW_WAIVER in flags and model_route.REVIEW_WAIVER not in (task.get("tags") or ())


def _audit(task, profile, item):
    latest, flags, observed, _ = model_route.audit_history(task, profile, item)
    if latest is None:
        raise DecisionError("no recorded escalation or Jev route for this task, profile and item")
    if block := model_route.repair_block(task, observed):
        raise DecisionError(f"route decision cannot bypass {block}")
    refused = set(latest.get("refusal_reasons") or ()) | model_route.UNROUTABLE.intersection(latest["escalation_reasons"])
    if task.get("budget_exceeded"):
        refused.add("budget_exceeded")
    if refused:
        raise DecisionError("route decision cannot bypass " + ", ".join(sorted(refused)))
    reasons = latest["escalation_reasons"]
    copied_only = (_copied_waiver(task, reasons) and
                   model_route.OWNER_FLAGS.intersection(reasons) == {model_route.REVIEW_WAIVER})
    return bool(latest.get("escalate_to", latest.get("escalate_to_nho"))) and not copied_only, flags


def _require_owner(approver, owner_ref, flags):
    if approver == "nho":
        raise DecisionError(NHO_DEPRECATED)
    if approver != "owner":
        raise DecisionError("invalid approver")
    if not re.fullmatch(r"\S+", owner_ref or ""):
        reason = "high_risk" if "high_risk" in flags else "owner approval"
        raise DecisionError(f"{reason} requires --approver owner with --owner-ref (item event ID)")


def _item_events(orca, item):
    """Every event of the item, oldest first. `item show` returns one page; `nextCursor` says there are more."""
    after, asked = None, set()
    while True:
        cmd = [orca, "bot", "item", "show", str(item), "--environment", "local",
               *(("--after", after) if after else ()), "--json"]
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True)
        reply = json.loads(result.stdout)
        if reply["ok"] is not True or reply["result"]["item"]["number"] != item:
            raise DecisionError("Orca did not confirm the item for owner approval")
        events = reply["result"]["events"]
        yield from events
        if not events or not reply["result"].get("nextCursor"):
            return
        after = events[-1]["id"]
        if after in asked:      # a cursor that does not advance would page forever
            return
        asked.add(after)


def _owner_comment(item, event_id):
    orca = os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca"
    try:
        for event in _item_events(orca, item):
            if event["id"] == event_id:
                if event["actor"]["kind"] == "owner" and event["kind"] == "commented":
                    text = event["data"]["text"]
                    if isinstance(text, str) and text.strip():
                        return text
                break
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise DecisionError("could not verify owner approval with Orca") from exc
    raise DecisionError("owner event is missing or is not an owner comment on this item")


def _directory():
    return model_route.state_directory() / "route-decisions"


def _path(decision_id):
    if not re.fullmatch(r"[0-9a-f]{32}", decision_id):
        raise DecisionError("invalid decision ID")
    return _directory() / (decision_id + ".json")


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


def _reject_legacy_owner_event(directory, item, event_id):
    try:
        entries = os.scandir(directory)
    except FileNotFoundError:
        return
    with entries:
        for entry in entries:
            if not re.fullmatch(r"[0-9a-f]{32}\.(json|used)", entry.name):
                continue
            record = json.loads(_read_private(entry.path))
            if (record["schema"] == 1 and record["id"] == entry.name.partition(".")[0] and
                    record["item"] == item and record["approver"] == "owner" and record["owner_ref"] == event_id):
                raise DecisionError("owner event already claimed by a legacy route decision")


def _record(args):
    if args.approver == "nho":
        raise DecisionError(NHO_DEPRECATED)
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
    approval = _exact_approval(task, binding, args.selector, args.owner_ref)
    rules = quota.load_rules()
    if approval is None:
        served_model(args.selector, rules)      # before the owner event is claimed
    review = _owner_review_binding(task, args.selector)
    if review and routing.family_of(task.get("writer_model"), rules) in (None, "gpt"):
        raise DecisionError("owner-pinned Astra review requires another model family than the writer")
    binding.update(review)
    escalated, flags = _audit(task, args.profile, args.item)
    _require_owner(args.approver, args.owner_ref, flags)
    binding.update(selector=args.selector, approver=args.approver, owner_ref=args.owner_ref)
    directory = _directory()
    _reject_legacy_owner_event(directory, args.item, args.owner_ref)
    claim = _owner_claim_path(directory, args.item, args.owner_ref)
    if os.path.lexists(claim):
        raise DecisionError("owner event already claimed by a route decision")
    text = _owner_comment(args.item, args.owner_ref)
    _require_exact_approval(text, approval)
    if args.dry_run:
        return dict(binding, dry_run=True)
    decision_id, now = uuid.uuid4().hex, int(time.time())
    path = directory / (decision_id + ".json")
    record = dict(binding, schema=2, id=decision_id, reason=args.reason, risk_flags=sorted(flags), issued_at=now,
                  owner_event_text=text, owner_event_sha256=sha256(text.encode("utf-8")).hexdigest(),
                  expires_at=now + int(ttl[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[ttl[2]])
    if not escalated:
        record["override_by"] = "owner"
    encoded = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Reserve before publishing the receipt. An interrupted write must not free the event.
    try:
        _publish(claim, decision_id.encode("ascii"))
    except FileExistsError as exc:
        raise DecisionError("owner event already claimed by a route decision") from exc
    _publish(path, encoded)
    # The per-ID index is append-only and covers the exact receipt bytes. A crash between publishes
    # leaves an unusable receipt; no ID is printed until both entries are durable.
    _publish(path.with_suffix(".sha256"), sha256(encoded).hexdigest().encode("ascii"))
    return dict(binding, id=decision_id)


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
    record = json.loads(encoded)
    if record.get("id") != decision_id or record.get("schema") not in (1, 2):
        raise DecisionError("invalid route decision record")
    if record["schema"] == 1:
        _available(record, path.with_suffix(".used"))
        raise DecisionError("schema 1 lacks a verified worktree binding; record with a new owner comment")
    try:
        indexed = _read_private(path.with_suffix(".sha256"))
    except FileNotFoundError as exc:
        raise DecisionError("route decision integrity index missing; record a new decision") from exc
    if sha256(encoded).hexdigest().encode("ascii") != indexed:
        raise DecisionError("route decision integrity hash does not match")
    _available(record, path.with_suffix(".used"))
    review = _owner_review_binding(task, record["selector"])
    if record.get("route_lane") != review.get("route_lane"):
        raise DecisionError("route decision mismatch: route_lane")
    binding = dict(binding, **review)
    if expected_selector is not None:
        binding["selector"] = expected_selector
    for key, value in binding.items():
        if record.get(key) != value or type(record[key]) is not type(value):
            raise DecisionError(f"route decision mismatch: {key}")
    recorded_flags = set(record["risk_flags"])
    _require_owner(record["approver"], record["owner_ref"], recorded_flags)
    approval = _exact_approval(task, binding, record["selector"], record["owner_ref"])
    escalated, flags = _audit(task, binding["profile"], binding["item"])
    overrode = record.get("override_by") == "owner"
    # A receipt without override_by that holds a copied waiver may have read its escalation from that copy alone.
    if overrode == escalated and (overrode or not _copied_waiver(task, recorded_flags)):
        raise DecisionError("Jev route status changed; record a new decision")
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
    _require_exact_approval(text, approval)
    if new_flags := flags - recorded_flags:
        raise DecisionError("new risk flags require another decision: " + ", ".join(sorted(new_flags)))
    return record


@contextmanager
def launch_lock(record):
    # Serialize preflight for this receipt without consuming it or creating a second claim file.
    path = _path(record["id"])
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        _available(record, path.with_suffix(".used"))
        yield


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
    record.add_argument("--worktree", required=True, help="new-child, new-top-level or a stable existing worktree ID")
    record.add_argument("--spec-file", required=True, type=Path)
    record.add_argument("--selector", required=True)
    record.add_argument("--approver", required=True, choices=("nho", "owner"))
    record.add_argument("--reason", required=True)
    record.add_argument("--owner-ref", help="item event ID; required for --approver owner")
    record.add_argument("--ttl", default="24h", help="positive duration in s, m, h or d (default 24h)")
    record.add_argument("--dry-run", action="store_true", help="verify owner approval and print binding without claiming it")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(_record(args), ensure_ascii=False))
    except common.ScopeError as exc:
        print(f"route-decision: {exc}", file=sys.stderr)
        return exc.exit_code
    except (DecisionError, quota.GateError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"route-decision: {exc}", file=sys.stderr)
        return REFUSED if isinstance(exc, DecisionError) and is_exact_model(args.selector) else 2
    return 0
