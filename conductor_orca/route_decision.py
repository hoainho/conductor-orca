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
import unicodedata
import uuid

from . import common, ledger, model_route, quota, routing

REFUSED = 9
SELECTOR_PATTERN = r"[a-z0-9-]+/[A-Za-z0-9._-]+:[a-z0-9-]+"
NHO_DEPRECATED = "deprecated: dùng owner hoặc luật xác định"

EXACT_SELECTOR = "openai-codex/gpt-6.3-astra:xhigh"
EXACT_PROFILE, EXACT_ITEM = "pixelforge", 297
EXACT_REPO = "id:fc043228-cefc-47c3-86de-3db824d632d2"
EXACT_TASK = "pf-formula-creatures-p22"
EXACT_WORKTREE = "formula-creatures"
OWNER_REVIEW_LANE = "review-astra63-owner"
OWNER_IMPLEMENT_LANE = "implement-astra63-owner"
# The routing table serves these roles on Astra 6.3 without a special receipt.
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


def _owner_implement_selector(role, selector):
    return role == "implement" and selector == quota.ASTRA_OWNER_IMPLEMENT_SELECTOR


def _owner_lane_binding(task, selector):
    if _owner_implement_selector(task.get("role"), selector):
        return dict(route_lane=OWNER_IMPLEMENT_LANE, role="implement", task=task.get("id"))
    return _owner_review_binding(task, selector)


def _require_owner_implement_task(task, selector, worktree, rules):
    task_id = task.get("id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise DecisionError("owner-pinned Astra implement requires a task ID")
    if model_route.repair_round(task) >= 2:
        raise DecisionError("owner-pinned Astra implement cannot replace the mandatory Opus repair route")
    if model_route.REVIEW_WAIVER in (task.get("tags") or ()):
        raise DecisionError("owner-pinned Astra implement cannot waive review independence")
    if task.get("native_pool_available") is not True:
        raise DecisionError("owner-pinned Astra implement requires an available native pool")
    if int(task.get("context_tokens") or 0) > routing.context_limit(selector, rules):
        raise DecisionError("owner-pinned Astra implement exceeds the native pool context limit")
    if worktree in ("new-child", "new-top-level"):
        raise DecisionError(f"owner-pinned Astra implement requires an existing local worktree, not {worktree}")


def require_owner_implement_worktree(worktree, existing):
    repo, _, path = worktree.removeprefix("id:").partition("::")
    if (not isinstance(existing, dict) or existing.get("id") != f"{repo}::{path}"
            or existing.get("repoId") != repo or existing.get("path") != path
            or existing.get("hostId") != "local" or not Path(path).is_dir()):
        raise DecisionError("owner-pinned Astra implement requires an existing local worktree matching the receipt")


def _confirm_owner_implement_worktree(worktree):
    orca = os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca"
    try:
        result = subprocess.run([orca, "worktree", "show", "--worktree", worktree, "--environment", "local", "--json"],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True)
        reply = json.loads(result.stdout)
        existing = reply["result"]["worktree"] if reply["ok"] is True else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise DecisionError("owner-pinned Astra implement requires an existing local worktree confirmed by Orca") from exc
    require_owner_implement_worktree(worktree, existing)


def _require_implement_event(profile, item, event):
    if (item, event) == (487, "e14954"):
        raise DecisionError("e14954 approves the Astra implement gate, not a worker launch; get a fresh owner event")
    approval = profile.get("standing_review_approval")
    if isinstance(approval, dict) and (approval.get("item"), approval.get("event")) == (item, event):
        raise DecisionError("this owner event is the profile's standing_review_approval; a receipt needs its own comment")


def requires_exact_lane(role, selector):
    return is_exact_model(selector) and not (role in ASTRA_ROLES and _ordinary_effort(selector))


def _exact_approval(task, binding, selector, owner_ref):
    """Require the owner to approve this snapshot, not merely to have commented on the item."""
    role = task.get("role")
    if not requires_exact_lane(role, selector) or _owner_implement_selector(role, selector):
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
    block = model_route.repair_block(task, observed)
    if block and block != model_route.REPAIR_LIMIT:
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


def _owner_event(item, event_id):
    orca = os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca"
    try:
        for event in _item_events(orca, item):
            if event["id"] == event_id:
                if event["actor"]["kind"] == "owner" and event["kind"] == "commented":
                    text = event["data"]["text"]
                    if isinstance(text, str) and text.strip():
                        return text, event.get("at")
                break
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        raise DecisionError("could not verify owner approval with Orca") from exc
    raise DecisionError("owner event is missing or is not an owner comment on this item")


def _owner_comment(item, event_id):
    text, _ = _owner_event(item, event_id)
    return text


# Table notes that never need the owner. An unknown reason is not approval to start.
_ROUTE_NOTES = {model_route.CONTEXT_LIMIT, "deviates_from_table", "low_confidence", "sent_back_twice"}
RUN_ROLES = ("plan", "implement", "review", "verify")
# The only high-risk tags a standing run approval covers: they describe rights code, not an act on data or live systems.
RUN_RISK_TAGS = {"auth", "authz", "security"}
_RUN_CLAIM = b"standing_run_approval\n"
_RUN_FIELDS = {"item", "event", "text_sha256", "repo", "until"}
_REPAIR_APPROVAL_WINDOW_MS = 14 * 86400 * 1000


def _writer_family(task, rules):
    """The model family of the task's declared writer, or None when the declaration does not name one known model."""
    writer = task.get("writer_model") if isinstance(task, dict) else None
    key = routing.model_key(writer, rules) if isinstance(writer, str) else None
    if key is None:
        return None
    base, colon, _ = writer.partition(":")
    model = rules["models"][key]
    if base not in (key, model["native"], model.get("devin")) or colon and not _ordinary_effort(writer):
        return None
    return model["family"]


def _run_event_free(item, event):
    """Whether the comment is unused or already reserved for standing runs, never spent on a one-launch receipt."""
    try:
        return _read_private(_owner_claim_path(_directory(), item, event)) == _RUN_CLAIM
    except FileNotFoundError:
        _reject_legacy_owner_event(_directory(), item, event)  # Schema-1 receipts spent a comment without a claim file.
        return True


def reserve_standing_run(approval):
    """Keep the comment for standing runs for good: no receipt can claim it, even after the key expires or is removed."""
    claim = _owner_claim_path(_directory(), approval["item"], approval["event"])
    claim.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        _publish(claim, _RUN_CLAIM)
    except FileExistsError:
        if _read_private(claim) != _RUN_CLAIM:
            raise DecisionError("owner event already claimed by a route decision") from None


def _refuse_standing_run_event(profile, item, event):
    for key in ("standing_run_approval", "standing_repair_approval"):
        approval = profile.get(key)
        if isinstance(approval, dict) and (approval.get("item"), approval.get("event")) == (item, event):
            raise DecisionError(f"this owner event is the profile's {key}; a receipt needs its own comment")


def run_time_left(approval, now=None):
    return ledger.timestamp(approval["until"]).timestamp() - (time.time() if now is None else now)


def run_approval_current(approval):
    """Read the owner's comment again. The caller checks the time afterwards, because this read can be slow."""
    try:
        if "round" in approval:
            text, at = _owner_event(approval["item"], approval["event"])
            if (type(at) is not int or not 0 < at <= time.time() * 1000
                    or not 0 < ledger.timestamp(approval["until"]).timestamp() * 1000 - at <= _REPAIR_APPROVAL_WINDOW_MS):
                return False
        else:
            text = _owner_comment(approval["item"], approval["event"])
        return sha256(text.encode("utf-8")).hexdigest() == approval["text_sha256"]
    except (DecisionError, UnicodeError):
        return False


def _standing_run_binding(approval, route, item, repo, rules, profile, *, repair_round=0):
    event, digest, until = (approval[key] for key in ("event", "text_sha256", "until"))
    if not (type(approval["item"]) is int and approval["item"] > 0 and approval["item"] == item
            and isinstance(event, str) and re.fullmatch(r"e[0-9]+", event)
            and isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            and isinstance(approval["repo"], str) and approval["repo"] == repo
            and isinstance(until, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:[0-5]\d", until)):
        return None
    binding = {"item": item, "event": event, "text_sha256": digest.lower(), "until": until}
    if ledger.timestamp(until) is None or run_time_left(binding) <= 0:
        return None
    allowed = {"high_risk", model_route.REPAIR_LIMIT} if repair_round else {"high_risk"}
    reasons = route.get("escalation_reasons")
    if (route.get("escalate_to") != "owner" or route.get("refusal_reasons")
            or not isinstance(reasons, list) or any(
                not isinstance(reason, str) or reason not in allowed and reason not in _ROUTE_NOTES
                for reason in reasons) or not allowed.intersection(reasons)):
        return None
    task = route.get("task")
    restricted = set(rules.get("high_risk_tags", ())) - RUN_RISK_TAGS
    if not isinstance(task, dict) or restricted.intersection(task.get("tags") or ()):
        return None
    selector = route.get("selector")
    try:
        family = rules["models"][served_model(selector, rules)]["family"]
        if requires_exact_lane(route["role"], selector):
            return None
        if route["role"] in ("review", "verify") and _writer_family(task, rules) in (None, "", family):
            return None
        if repair_round:
            binding["round"] = repair_round
        # The route itself keeps only high_risk from history, so a tag dropped from a later request is looked up here.
        if restricted & model_route.audited_tags(task, profile, item) or not _run_event_free(item, event):
            return None
        if not run_approval_current(binding) or run_time_left(binding) <= 0:
            return None
    except (DecisionError, OSError, ValueError, AttributeError, KeyError, TypeError):
        return None
    return binding


def standing_run_approval(approval, route, item, repo, rules, profile):
    """Return the audit binding for a live owner approval of the runs of one item and repo until a fixed time."""
    if not isinstance(approval, dict) or approval.keys() != _RUN_FIELDS | {"roles"} or not isinstance(route, dict):
        return None
    roles = approval["roles"]
    if not isinstance(roles, list) or not roles or not all(role in RUN_ROLES for role in roles) or route.get("role") not in roles:
        return None
    return _standing_run_binding(approval, route, item, repo, rules, profile)


def standing_repair_approval(approval, route, item, repo, rules, profile):
    """Return the standing approval for this exact implement lineage and repair round, on the table's selector."""
    if (not isinstance(approval, dict) or approval.keys() != _RUN_FIELDS | {"lineages", "max_round"}
            or not isinstance(route, dict) or route.get("role") != "implement"):
        return None
    lineages, limit = approval["lineages"], approval["max_round"]
    if (type(limit) is not int or limit not in (4, 5)
            or not isinstance(lineages, list) or not 1 <= len(lineages) <= 20
            or not all(isinstance(lineage, str) and lineage.strip() for lineage in lineages)
            or len(set(lineages)) != len(lineages)):
        return None
    task = route.get("task")
    if not isinstance(task, dict) or task.get("budget_exceeded"):
        return None
    try:
        number = model_route.repair_round(task)
        if not 1 <= number <= limit or model_route.task_lineage(task) not in lineages:
            return None
        if number > model_route.MAX_REPAIR_ROUNDS and (not isinstance(task.get("id"), str) or not task["id"].strip()):
            return None
        default = routing.default_route(task, rules)
        if (route.get("selector") != default["selector"] or route.get("choice") != default["model"]
                or default["selector"] not in default["fallback_chain"]):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    return _standing_run_binding(approval, route, item, repo, rules, profile, repair_round=number)


def standing_review_approval(approval, route, rules):
    """Return the audit binding for a live standing approval on the profile's configured item."""
    if not isinstance(approval, dict) or approval.keys() != {"item", "event", "text_sha256"}:
        return None
    approval_item, event, digest = approval["item"], approval["event"], approval["text_sha256"]
    if not (type(approval_item) is int and approval_item > 0
            and isinstance(event, str) and re.fullmatch(r"e[0-9]+", event)
            and isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest)):
        return None
    if (not isinstance(route, dict) or route.get("escalate_to") != "owner" or route.get("refusal_reasons")
            or route.get("role") != "review"):
        return None
    selector = route.get("selector")
    if not isinstance(selector, str) or not _native_astra_ordinary_effort(selector):
        return None
    reasons = route.get("escalation_reasons")
    if not isinstance(reasons, list) or "high_risk" not in reasons or any(
            not isinstance(reason, str) or reason != "high_risk" and reason not in _ROUTE_NOTES for reason in reasons):
        return None
    task = route.get("task")
    if _writer_family(task, rules) in (None, "", "gpt"):
        return None
    digest = digest.lower()
    try:
        text = _owner_comment(approval_item, event)
        if sha256(text.encode("utf-8")).hexdigest() == digest:
            return {"item": approval_item, "event": event, "text_sha256": digest}
    except (DecisionError, UnicodeError):
        pass
    return None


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


def _read_private(path, *, with_stat=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
            raise DecisionError("approval state requires a regular 0600 file owned by the current user")
        data = handle.read()
        return (data, info) if with_stat else data


def _legacy_repair_tasks(profile, item, lineage, number, claim_ns):
    # Old claims did not record the task ID. Use matching launch evidence, not attempted model routes.
    try:
        with open(common.ledger_path(), "rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            return {row.get("quota_task") for _, row in ledger.dispatch_records(handle)
                    if row.get("dispatch_event") == "dispatch" and row["company"] == profile
                    and row["role"] == "implement" and ledger.work_key(row) == (str(item), lineage)
                    and row.get("repair_round") == number
                    and ledger.timestamp(row["ts"]).timestamp() >= claim_ns / 1_000_000_000}
    except FileNotFoundError:
        return set()


def _previous_repair_claim(binding):
    profile, item, lineage, number = (binding[k] for k in ("profile", "item", "lineage", "repair_round"))
    try:
        data, info = _read_private(model_route.repair_path(profile, item, lineage, number - 1), with_stat=True)
    except FileNotFoundError as exc:
        raise DecisionError("approve only the next unclaimed repair round after a claimed predecessor") from exc
    if number == model_route.MAX_REPAIR_ROUNDS + 1 and data in (b"", b"dispatch reservation v1\n"):
        tasks = _legacy_repair_tasks(profile, item, lineage, number - 1, info.st_mtime_ns)
        same_task = tasks == {binding["task"]}
    elif data == model_route.REPAIR_PREFLIGHT:
        raise DecisionError("the previous repair round is still in preflight")
    else:
        same_task = json.loads(data) == {"task": binding["task"]}
    if not same_task:
        raise DecisionError("the previous repair round must be verified on the same task and lineage")
    return info.st_mtime_ns


def _repair_predecessor(binding):
    number = binding["repair_round"]
    path = model_route.repair_path(binding["profile"], binding["item"], binding["lineage"], number)
    if os.path.lexists(path):
        raise DecisionError(f"repair round {number} already claimed; approve only the next unclaimed repair round")
    return _previous_repair_claim(binding)


def verify_standing_repair_predecessor(row):
    """For a standing approval the predecessor must match, but need not predate the owner's comment."""
    _previous_repair_claim(dict(profile=row["company"], item=row["item"], lineage=row["lineage"],
                                repair_round=row["repair_round"], task=row["quota_task"]))


def _repair_approval(task, binding, selector, rules, text, event_at):
    number = model_route.repair_round(task)
    if number <= model_route.MAX_REPAIR_ROUNDS:
        return {}
    if unicodedata.normalize("NFC", text.strip()) != model_route.REPAIR_APPROVAL_TEXT:
        raise DecisionError(f'owner must choose the exact Needs-you option "{model_route.REPAIR_APPROVAL_TEXT}"')
    task_id, lineage = task.get("id"), model_route.task_lineage(task)
    if not isinstance(task_id, str) or not task_id.strip() or lineage is None:
        raise DecisionError("repair approval requires a stable task ID and lineage")
    route = routing.default_route(task, rules)
    if served_model(selector, rules) != route["model"]:
        raise DecisionError("repair approval cannot replace the mandatory Opus model")
    if int(task.get("context_tokens") or 0) > routing.context_limit(selector, rules):
        raise DecisionError("mandatory Opus route cannot fit the requested context")
    if type(event_at) is not int or event_at <= 0:
        raise DecisionError("could not verify the owner event timestamp")
    repair = dict(task=task_id, lineage=lineage, repair_round=number, owner_event_at=event_at)
    mtime = _repair_predecessor(dict(binding, **repair))
    if event_at * 1_000_000 <= mtime:
        raise DecisionError("owner event must be newer than the previous repair round claim")
    return dict(repair, previous_claim_mtime_ns=mtime)


def verify_repair_predecessor(record):
    if _repair_predecessor(record) != record["previous_claim_mtime_ns"]:
        raise DecisionError("previous repair claim changed; record a fresh owner decision")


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
    profile = common.load_active_profile(args.profile)
    common.require_profile_repo(profile, args.repo)
    _refuse_standing_run_event(profile, args.item, args.owner_ref)
    if args.worktree.startswith("id:") and args.worktree.partition("::")[0] != args.repo:
        raise common.ScopeError("worktree does not belong to the requested repo")
    task, _, binding = snapshot(args.task, args.spec_file, args.profile, args.item, args.repo, args.worktree)
    approval = _exact_approval(task, binding, args.selector, args.owner_ref)
    rules = quota.load_rules()
    if approval is None:
        served_model(args.selector, rules)      # before the owner event is claimed
    lane = _owner_lane_binding(task, args.selector)
    owner_implement = lane.get("route_lane") == OWNER_IMPLEMENT_LANE
    if owner_implement:
        _require_owner_implement_task(task, args.selector, args.worktree, rules)
    if lane.get("route_lane") == OWNER_REVIEW_LANE and routing.family_of(task.get("writer_model"), rules) in (None, "gpt"):
        raise DecisionError("owner-pinned Astra review requires another model family than the writer")
    binding.update(lane)
    escalated, flags = _audit(task, args.profile, args.item)
    _require_owner(args.approver, args.owner_ref, flags)
    if owner_implement:
        _require_implement_event(profile, args.item, args.owner_ref)
        _confirm_owner_implement_worktree(args.worktree)
    binding.update(selector=args.selector, approver=args.approver, owner_ref=args.owner_ref)
    directory = _directory()
    _reject_legacy_owner_event(directory, args.item, args.owner_ref)
    claim = _owner_claim_path(directory, args.item, args.owner_ref)
    if os.path.lexists(claim):
        raise DecisionError("owner event already claimed by a route decision")
    text, event_at = _owner_event(args.item, args.owner_ref)
    _require_exact_approval(text, approval)
    binding.update(_repair_approval(task, binding, args.selector, rules, text, event_at))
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


def load(decision_id, task, binding, expected_selector, rules):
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
    profile = common.load_active_profile(binding["profile"])
    _refuse_standing_run_event(profile, binding["item"], record["owner_ref"])
    lane = _owner_lane_binding(task, record["selector"])
    if record.get("route_lane") != lane.get("route_lane"):
        raise DecisionError("route decision mismatch: route_lane")
    owner_implement = lane.get("route_lane") == OWNER_IMPLEMENT_LANE
    if owner_implement:
        _require_owner_implement_task(task, record["selector"], binding["worktree"], rules)
    binding = dict(binding, **lane)
    if expected_selector is not None:
        binding["selector"] = expected_selector
    for key, value in binding.items():
        if record.get(key) != value or type(record[key]) is not type(value):
            raise DecisionError(f"route decision mismatch: {key}")
    recorded_flags = set(record["risk_flags"])
    _require_owner(record["approver"], record["owner_ref"], recorded_flags)
    if owner_implement:
        _require_implement_event(profile, binding["item"], record["owner_ref"])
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
    text, event_at = _owner_event(binding["item"], record["owner_ref"])
    if text != record["owner_event_text"] or sha256(text.encode("utf-8")).hexdigest() != record["owner_event_sha256"]:
        raise DecisionError("owner event text changed since the decision was recorded")
    _require_exact_approval(text, approval)
    repair = _repair_approval(task, binding, record["selector"], rules, text, event_at)
    if any(record.get(key) != value or type(record[key]) is not type(value) for key, value in repair.items()):
        raise DecisionError("repair approval binding changed; record a fresh owner decision")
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
