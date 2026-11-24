"""Governed coordinator entry for the parent-only lane: `bin/dispatch` is the one path that checks and then launches.

One host-local admission lock (shared by every Nho/Nick process of this user) is held across: policy and spec
validation results already in hand -> full inventory -> eligibility -> lease -> `orca orchestration worker-start`
-> receipt classification -> lease update. A launch therefore cannot race another governed launch at the last
seat, and a worker Orca accepted but has not listed yet keeps its seat through its lease.

Covered: governed `dispatch` launches of a new Task from a Markdown/YAML spec file. Not covered, and said so in
every receipt: manual tabs, legacy/manual launches and out-of-band work (they are counted only if Orca lists them
or the legacy `status` reports them), `--task`/`--terminal` reuse (refused), Orca's own setup hooks (refused)."""
import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid

from . import alias, omp_runtime, picker, policy, pressure, taskspec
from .common import conductor_path, load_policy, policy_dir, selectors_of, state_dir

SETTLED = {"succeeded", "failed", "stopped", "abandoned", "cancelled", "canceled", "completed"}
MAX_PAGES = 200
LOCK_WAIT_DEFAULT, LOCK_WAIT_MAX = 150.0, 600.0
LIMITS = ("Counts only what Orca lists as local Runs/pages plus legacy `status`, and leases of governed launches; "
          "manual agent tabs, legacy/manual launches and any out-of-band work are not visible here.")
_LABEL = re.compile(r"^[A-Za-z0-9._:#@/-]{1,64}$")


class Refusal(Exception):
    def __init__(self, code, message, exit_code=2, **detail):
        super().__init__(message)
        self.code, self.message, self.exit_code, self.detail = code, message, exit_code, detail


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------- shared host state
def _path(name):
    return os.path.join(state_dir(), name)


def _load(name, default):
    try:
        with open(_path(name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        raise Refusal("state_unreadable", "cannot read %s: %s" % (_path(name), exc), 4)


def _save(name, data):
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    tmp = _path(name) + ".tmp.%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _path(name))


def _receipt_log(entry):
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    with open(_path("receipts.jsonl"), "a") as f:
        f.write(json.dumps(dict(entry, ts=now(), pid=os.getpid())) + "\n")


class AdmissionLock:
    """Host-local flock shared by all governed launches, counts and reconciliations of this user."""

    def __init__(self, directory=None):
        self.directory, self.fd = directory or state_dir(), None

    def acquire(self, wait_s):
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(self.directory, "admission.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.fd = fd
                return
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise Refusal("admission_busy", "another governed launch holds the host admission lock", 75)
                time.sleep(0.1)

    def release(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


# ---------------------------------------------------------------- Orca reads
def _orca_cmd(args):
    return [os.environ.get("ORCA", "orca"), "orchestration"] + args + ["--environment", "local", "--json"]


def _call(args, what, timeout=60):
    """The `result` object of an ok:true installed envelope; anything else is coverage_unproven."""
    try:
        done = subprocess.run(_orca_cmd(args), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Refusal("coverage_unproven", "%s failed: %s" % (what, exc), 4)
    if done.returncode:
        raise Refusal("coverage_unproven", "%s exited %d: %s" % (what, done.returncode, (done.stderr or done.stdout).strip()[:300]), 4)
    try:
        data = json.loads(done.stdout)
    except ValueError as exc:
        raise Refusal("coverage_unproven", "%s returned invalid JSON: %s" % (what, exc), 4)
    if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("result"), dict):
        raise Refusal("coverage_unproven", "%s did not report ok:true with a result object" % what, 4)
    return data["result"]


def _norm_ts(text):
    """'2026-11-16 12:04:42' and '2026-11-16T12:04:42.9Z' -> comparable 'YYYY-MM-DD HH:MM:SS' (Orca stores UTC)."""
    return text.replace("T", " ")[:19] if isinstance(text, str) and len(text) >= 19 else None


def _list_pages(extra, what, run=None):
    """Every page of one `worker-list --full` read, validated against the installed envelope.
    Returns (rows, scope). Anything unproven (no page object, partial hosts, foreign warnings, count drift, wrong scope or
    Run on a row, a repeated cursor) raises coverage_unproven: uncertain evidence is never a green scan."""
    rows, cursor, seen, total, scope = [], None, set(), None, None
    for _ in range(MAX_PAGES):
        result = _call(["worker-list", "--full", "--limit", "100"] + extra + (["--cursor", cursor] if cursor else []), what)
        page, workers = result.get("page"), result.get("workers")
        if not isinstance(workers, list) or not isinstance(page, dict) or not isinstance(page.get("total"), int) \
                or isinstance(page.get("total"), bool) or not isinstance(page.get("hasMore"), bool):
            raise Refusal("coverage_unproven", "%s has no workers list with a page{total,hasMore} object" % what, 4)
        if result.get("partialHostErrors"):
            raise Refusal("coverage_unproven", "%s reports incomplete host observations" % what, 4)
        for warning in result.get("warnings") or []:
            if not (page["hasMore"] and isinstance(warning, str) and warning.startswith("Showing ")):
                raise Refusal("coverage_unproven", "%s carries a warning: %s" % (what, str(warning)[:160]), 4)
        if total is not None and page["total"] != total:
            raise Refusal("coverage_unproven", "%s total changed between pages (%s -> %s)" % (what, total, page["total"]), 4)
        total, scope = page["total"], result.get("scope")
        if not isinstance(scope, dict) or scope.get("source") not in ("all", "bound", "flag"):
            raise Refusal("coverage_unproven", "%s did not report its scope" % what, 4)
        if run is not None and not (scope.get("source") == "flag" and scope.get("run") == run):
            raise Refusal("coverage_unproven", "%s did not answer for Run %s (scope %r)" % (what, run, scope), 4)
        for item in workers:
            if not isinstance(item, dict) or not isinstance(item.get("dispatchId"), str) or not isinstance(item.get("workerState"), str) \
                    or not isinstance(item.get("projection"), dict) or not isinstance(item["projection"].get("liveness"), dict):
                raise Refusal("coverage_unproven", "%s row without dispatchId/workerState/projection.liveness (not the installed full shape)" % what, 4)
            if item.get("server"):
                raise Refusal("coverage_unproven", "%s returned a remote-host row; only local coverage is claimed" % what, 4)
            if run is not None and item.get("runId") != run:
                raise Refusal("coverage_unproven", "%s row %s belongs to Run %r, not %s" % (what, item["dispatchId"], item.get("runId"), run), 4)
        rows.extend(workers)
        if not page["hasMore"]:
            if len(rows) != total:
                raise Refusal("coverage_unproven", "%s collected %d rows but page.total is %d" % (what, len(rows), total), 4)
            return rows, scope
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise Refusal("coverage_unproven", "%s page cursor is missing or repeated" % what, 4)
        seen.add(cursor)
    raise Refusal("coverage_unproven", "%s exceeded %d pages" % (what, MAX_PAGES), 4)


def _run_ids(what="orca run-list"):
    ids, cursor, seen = [], None, set()
    for _ in range(MAX_PAGES):
        result = _call(["run-list", "--limit", "100"] + (["--cursor", cursor] if cursor else []), what)
        runs = result.get("runs")
        if not isinstance(runs, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str) for r in runs):
            raise Refusal("coverage_unproven", "%s page has no runs list of {id}" % what, 4)
        ids.extend(r["id"] for r in runs)
        cursor = result.get("nextCursor")
        if not cursor:
            return ids
        if cursor in seen:
            raise Refusal("coverage_unproven", "%s repeated a page cursor" % what, 4)
        seen.add(cursor)
    raise Refusal("coverage_unproven", "%s exceeded %d pages" % (what, MAX_PAGES), 4)


def collect_rows():
    first, scope = _list_pages([], "orca worker-list")
    if scope["source"] == "all":
        rows, coverage = first, {"scope": "all", "runs": None}
    else:                                                # a Run-bound caller sees one Run: prove the explicit per-Run union
        ids = _run_ids()
        if scope.get("run") not in ids:
            raise Refusal("coverage_unproven", "the caller's bound Run %r is not in run-list; the union cannot be proven" % scope.get("run"), 4)
        rows = []
        for run_id in ids:
            part, _ = _list_pages(["--run", run_id], "orca worker-list --run %s" % run_id, run=run_id)
            rows.extend(part)
        got = {r["dispatchId"] for r in rows}
        if not {r["dispatchId"] for r in first} <= got:
            raise Refusal("coverage_unproven", "the bound-scope rows are not contained in the per-Run union", 4)
        coverage = {"scope": "per-run-union", "runs": len(ids), "caller_scope": scope["source"],
                    "gap": "the installed CLI gives a Run-bound caller no all-Run read: a dispatch attached to no listed Run cannot be proven absent"}
    unique = {}
    for item in rows:
        old = unique.setdefault(item["dispatchId"], item)
        if old is not item and old.get("runId") != item.get("runId"):
            raise Refusal("coverage_unproven", "dispatch %s is reported under two Runs" % item["dispatchId"], 4)
    return list(unique.values()), coverage


def _show_full(dispatch):
    """The installed full worker-show envelope for one dispatch, validated for the dispatch and local host."""
    result = _call(["worker-show", "--full", "--dispatch", dispatch], "orca worker-show %s" % dispatch)
    shown = result.get("dispatch")
    if not isinstance(shown, dict) or shown.get("id") != dispatch or not isinstance(result.get("worker"), dict):
        raise Refusal("coverage_unproven", "worker-show --full for %s did not return the installed dispatch/worker envelope" % dispatch, 4)
    host = shown.get("hostScope") or {}
    if host.get("kind") != "local":
        raise Refusal("coverage_unproven", "worker-show for %s is not a local-host observation" % dispatch, 4)
    return result


def _row_status(row):
    """live | uncertain | none for one full list row; unknown is never read as gone."""
    verdict = (row["projection"].get("liveness") or {}).get("verdict")
    resource = row.get("resource") if isinstance(row.get("resource"), dict) else None
    if verdict == "live":
        return "live"
    if verdict == "exited":
        return "none"
    if resource and resource.get("releaseState") == "released" and resource.get("ownershipState") == "released":
        return "none"
    if not row.get("agentTerminalHandle") and not resource:
        return "none" if row["workerState"] in SETTLED else "uncertain"
    return "uncertain"


def _released_owner(row):
    resource = row.get("resource")
    return bool(isinstance(resource, dict) and resource.get("releaseState") == "released" and resource.get("ownershipState") == "released"
                and _norm_ts(resource.get("releaseCompletedAt")))


def _stale_member_released(member_show, released_rows, handle):
    """Is a stale member (no resource of its own) positively covered by a release of exactly its own incarnation?"""
    shown = member_show["dispatch"]
    done = _norm_ts(shown.get("completedAt"))
    if not done or shown.get("status") != "completed" or shown.get("assigneeHandle") != handle or shown.get("capabilityRevokedAt") is None:
        return False
    for released in released_rows:
        resource = released["resource"]
        if resource.get("terminalHandle") == handle and resource.get("endpointIncarnation") == shown.get("processIncarnation") \
                and done <= _norm_ts(resource["releaseCompletedAt"]) \
                and (resource.get("originDispatchId") == shown["id"] or released["dispatchId"] == shown["id"]):
            return True
    return False


def collect(conductor_running=None):
    """Seats keyed by (local host, terminal handle, process incarnation): follow-ups on the same incarnation share one seat,
    a replacement incarnation on the same handle is a different seat. Coverage evidence travels with the seats."""
    rows, coverage = collect_rows()
    acks = _load("acks.json", {})
    shows, per_row = {}, {}
    for row in rows:
        status = _row_status(row)
        resource = row.get("resource") if isinstance(row.get("resource"), dict) else None
        incarnation = resource.get("endpointIncarnation") if resource else None
        if incarnation is None and status != "none" and row.get("agentTerminalHandle"):
            try:
                shows[row["dispatchId"]] = _show_full(row["dispatchId"])
                incarnation = shows[row["dispatchId"]]["dispatch"].get("processIncarnation")
            except Refusal:
                incarnation = None
        per_row[row["dispatchId"]] = (status, incarnation)
    groups = {}
    for row in rows:
        status, incarnation = per_row[row["dispatchId"]]
        handle = row.get("agentTerminalHandle")
        if not handle:
            key = "dispatch:" + row["dispatchId"]
        elif incarnation:
            key = "%s@%s" % (handle, incarnation)
        else:
            key = "%s@unknown:%s" % (handle, row["dispatchId"])
        groups.setdefault(key, []).append(row)
    seats, others, reconciled = [], 0, []
    for key, members in sorted(groups.items()):
        states = {per_row[m["dispatchId"]][0] for m in members}
        status = "live" if "live" in states else "uncertain" if "uncertain" in states else "none"
        note = None
        if status == "uncertain":
            handle = members[0].get("agentTerminalHandle")
            released = [m for m in members if _released_owner(m)]
            stale = [m for m in members if per_row[m["dispatchId"]][0] == "uncertain"]
            contrary = [m for m in members if isinstance(m.get("resource"), dict) and m["resource"].get("ownershipState") != "released"]
            if handle and released and not contrary and all(not isinstance(m.get("resource"), dict) for m in stale):
                try:
                    proven = all(_stale_member_released(shows.get(m["dispatchId"]) or _show_full(m["dispatchId"]), released, handle) for m in stale)
                except Refusal:
                    proven = False
                if proven:
                    status, note = "none", "release of the identical incarnation is proven by %s" % ",".join(sorted(m["dispatchId"] for m in released))
                    reconciled.append({"key": key, "dispatches": sorted(m["dispatchId"] for m in members), "basis": note})
        if status == "none":
            continue
        if status == "uncertain" and key in acks:
            others += 1
            continue
        head = next((m for m in members if per_row[m["dispatchId"]][0] == status), members[0])
        proj = head["projection"]
        seats.append({"key": key, "status": status, "dispatches": sorted(m["dispatchId"] for m in members),
                      "handle": head.get("agentTerminalHandle"), "incarnation": per_row[head["dispatchId"]][1],
                      "agent": (proj.get("provider") or {}).get("id"), "model": (proj.get("provider") or {}).get("model"),
                      "workspace": (proj.get("workspace") or {}).get("id"), "terminalState": head.get("terminalState"),
                      "state": head.get("workerState"), "runs": sorted({m.get("runId") for m in members if m.get("runId")}),
                      "ownership": [(m.get("resource") or {}).get("ownershipState") for m in members if m.get("resource")],
                      "provider": proj.get("provider", {}).get("id") if (proj.get("provider") or {}).get("id") not in (None, "omp") else None})
    return {"coverage": dict(coverage, rows=len(rows), seats=len(groups), acknowledged=others, reconciled_release=reconciled),
            "seats": seats, "dispatch_ids": {m["dispatchId"] for m in rows}}


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def recognize_lease(lease_id, lease):
    """Bring one persisted lease to the current shape without losing anything it recorded, or mark it unresolved.

    Current leases carry target.write_scope/selector. A lease written by the checkpoints before scope-v3 (50d5be4, 34ad293) carries
    target.canonical instead: its checkout/unit are re-derived from its own recorded facts, the earlier scope hash is kept as
    `legacy.scope_v2`, and its holder, receipts, intent file and request id stay as they were. A lease whose identity cannot be derived
    (older checkpoint, partial or foreign record) is never read as vacant: it is marked `unresolved` and holds the work it could affect
    (see _unresolved_blocks) until reconciled with proof."""
    if not isinstance(lease, dict):
        raise Refusal("state_unreadable", "lease %s in %s is not a record; nothing was launched and nothing was changed" % (lease_id, _path("leases.json")), 4)
    target = lease.get("target")
    if isinstance(target, dict) and "write_scope" in target and "selector" in target:
        return lease
    if lease.get("legacy") or lease.get("unresolved"):
        return lease                                             # already recognized (and persisted) under an earlier lock
    out = dict(lease)
    why = None
    if not isinstance(lease.get("profile"), str) or not isinstance(lease.get("role"), str):
        why = "no profile/role recorded"
    elif not (isinstance(target, dict) and target.get("kind") in ("existing", "new") and isinstance(target.get("canonical"), str)
              and isinstance(target.get("repo"), str)):
        why = "no target/canonical identity recorded (checkpoint older than the canonical-target lease)"
    elif target["kind"] == "existing":
        path = target.get("path")
        if not isinstance(path, str) or target["canonical"] != "path:" + path:
            why = "recorded checkout path and canonical identity disagree"
        else:
            real = os.path.realpath(path)
            unit = lease.get("item") or real
            out["target"] = dict(target, path=real, write_scope="checkout:" + real, unit=unit, selector="path:" + real, legacy=True)
    else:
        prefix = "new:%s:" % target["repo"]
        if not target["canonical"].startswith(prefix) or len(target["canonical"]) == len(prefix):
            why = "recorded new-worktree identity and repository disagree"
        else:
            unit = lease.get("item") or target["canonical"][len(prefix):]
            out["target"] = dict(target, write_scope="new:%s:%s" % (target["repo"], unit), unit=unit, legacy=True)
    if why:
        out["unresolved"] = {"why": why, "scope_recorded": lease.get("scope")}
        return out
    out["legacy"] = {"shape": "canonical-v2", "scope_v2": lease.get("scope")}
    out["scope"] = _scope_hash(lease["profile"], lease["role"], lease.get("run_flag"), out["target"]["write_scope"], target["repo"], out["target"]["unit"])
    return out


def _unresolved_blocks(lease, args, target, spec_sha):
    """Does a lease whose identity is unknown hold this launch? Whatever it could be: an existing checkout of the same profile, the same
    item or the same validated spec. Launches that provably cannot touch it (another profile; a new worktree for another unit) go on."""
    if lease.get("profile") not in (None, args.profile) and isinstance(lease.get("profile"), str):
        return False
    if target["kind"] == "existing" or lease.get("spec_sha256") == spec_sha:
        return True
    return not lease.get("item") or lease.get("item") == args.item


def settle_leases(inventory, holding_lock):
    """Reconcile stored leases against the inventory. Returns (leases kept, seat-holding leases). Legacy shapes are recognized here
    (under the admission lock when the caller holds it, which also persists the augmentation; read-only callers see it in memory)."""
    leases, kept, seats = _load("leases.json", {}), {}, []
    visible = inventory["dispatch_ids"]
    counted = {d for seat in inventory["seats"] for d in seat["dispatches"]}
    for lease_id, lease in sorted(leases.items()):
        lease = recognize_lease(lease_id, lease)
        state = lease.get("state")
        if state == "reserved" and (holding_lock or not _alive(lease.get("pid"))):
            state = lease["state"] = "ambiguous"          # the owner died or lost its lock before recording a receipt
            lease["note"] = "owner stopped between reserving and recording the start outcome"
        if state == "started" and lease.get("dispatch"):
            if lease["dispatch"] in visible:
                if lease["dispatch"] not in counted:
                    continue                              # visible and settled: the lease has nothing left to guard
            else:
                seats.append(lease_id)
        else:
            seats.append(lease_id)
        kept[lease_id] = lease
    if holding_lock and kept != leases:
        _save("leases.json", kept)
    return kept, seats


def inventory_view(holding_lock=False, conductor_running=None):
    inv = collect()
    leases, lease_seats = settle_leases(inv, holding_lock)
    legacy = list(conductor_running or [])
    live = [s for s in inv["seats"] if s["status"] == "live"]
    uncertain = [s for s in inv["seats"] if s["status"] == "uncertain"]
    return {"schema_version": 1, "coverage": inv["coverage"], "live": live, "uncertain": uncertain,
            "leases": [dict(l, id=i, holds_seat=i in lease_seats) for i, l in sorted(leases.items())],
            "legacy_running": len(legacy), "total": len(live) + len(uncertain) + len(lease_seats) + len(legacy),
            "limits": LIMITS}, inv, lease_seats


# ---------------------------------------------------------------- dispatch
def _worker_rows(view):
    rows = [{"liveness": "live", "provider": s.get("provider") or None, "model_actual": s.get("model") if s.get("provider") else None}
            for s in view["live"] + view["uncertain"]]
    rows += [{"liveness": "live", "lease": l["id"]} for l in view["leases"] if l["holds_seat"]]
    return rows


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal("shape_unsupported", message)


def _parser():
    p = _Parser(prog="dispatch", add_help=True, allow_abbrev=False,
                description="Governed launch of one OMP worker: checks and launch on one path.")
    p.add_argument("profile")
    p.add_argument("role")
    p.add_argument("--spec-file", required=True)
    p.add_argument("--budget-usd")
    p.add_argument("--budget-time")
    p.add_argument("--max-cost-usd", help="tighter cost ceiling than the 15 USD default")
    p.add_argument("--max-time", help="tighter time ceiling than the 2h default")
    p.add_argument("--against", help="actual implementer selector, required for review and verify")
    p.add_argument("--lock-wait", default=str(LOCK_WAIT_DEFAULT))
    for name in ("worktree", "repo", "base-branch", "name", "display-name", "comment", "item", "for", "task-title", "run",
                 "timeout-ms", "setup", "environment"):
        p.add_argument("--" + name)
    p.add_argument("--keep-open", action="store_true")
    p.add_argument("--read-only", action="store_true", help="caller attests this worker only reads the checkout (review/verify/research/security roles only)")
    return p


def _parse(argv):
    args, extra = _parser().parse_known_args(argv)
    if extra:
        raise Refusal("shape_unsupported", "not coverable by the governed path, refused: %s" % " ".join(extra))
    if args.setup not in (None, "skip"):
        raise Refusal("shape_unsupported", "--setup %s would run repository hooks (installs/builds) outside the measured heavy-phase gate; only --setup skip" % args.setup)
    if args.environment not in (None, "local"):
        raise Refusal("shape_unsupported", "only --environment local is covered by the host admission lock")
    if args.timeout_ms is not None and not (args.timeout_ms.isdigit() and int(args.timeout_ms) > 0):
        raise Refusal("shape_unsupported", "--timeout-ms must be a positive integer")
    try:
        wait = float(args.lock_wait)
    except ValueError:
        wait = float("nan")
    if not (math.isfinite(wait) and 0 <= wait <= LOCK_WAIT_MAX):
        raise Refusal("shape_unsupported", "--lock-wait must be finite in 0..%d" % LOCK_WAIT_MAX)
    args.lock_wait_s = wait
    if args.read_only and args.role not in READ_ONLY_ROLES:
        raise Refusal("shape_unsupported", "--read-only can only be attested for roles %s, not %s" % (", ".join(READ_ONLY_ROLES), args.role))
    if not (args.item or (args.worktree or "").startswith("path:") or args.name):
        raise Refusal("scope_undefined", "a launch needs a work unit that does not depend on prose or budget: pass --item <n>, --name <worktree name> or --worktree path:<dir>")
    return args


def _read_spec(args):
    shape = taskspec.shape_of(args.spec_file)
    try:
        with open(args.spec_file, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Refusal("shape_unsupported", "cannot read spec file: %s" % exc)
    toolkit = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin", "preflight")
    max_cost = None if args.max_cost_usd is None else taskspec.parse_cost(args.max_cost_usd)
    max_time = None if args.max_time is None else taskspec.parse_time(args.max_time)
    final = taskspec.construct(text, shape, args.budget_usd, args.budget_time, toolkit)
    verdict = taskspec.check(final, shape, max_cost, max_time)
    if not taskspec.directive_in(final, shape, toolkit):
        raise Refusal("spec_invalid", "the trusted heavy-job directive is not part of the content that would be consumed")
    if shape == "yaml":
        spec = taskspec._unique_yaml(final)
        if spec.get("role") != args.role or spec.get("profile") != args.profile:
            raise Refusal("spec_invalid", "YAML spec role/profile %r/%r do not match dispatch %r/%r" %
                          (spec.get("role"), spec.get("profile"), args.role, args.profile))
    verdict["original_sha256"] = hashlib.sha256(raw).hexdigest()
    verdict["directive"] = "attached"
    return final, verdict


def _conductor():
    try:
        return picker._run_json([sys.executable, conductor_path(), "status", "--json"], "conductor status")
    except picker.PickError as exc:
        raise Refusal("coverage_unproven", str(exc), 4)


def _external_inputs():
    conductor = _conductor()
    try:
        quota = picker._run_json([os.environ.get("OMP", "omp"), "usage", "--json"], "omp usage")
    except picker.PickError as exc:
        raise Refusal("coverage_unproven", str(exc), 4)
    return conductor, quota


def _role_targets(role, omp_config):
    route = selectors_of((omp_config.get("modelRoles") or {}).get(role))
    if not route:
        return []
    targets = [route[0]]
    retry = omp_config.get("retry") or {}
    if any(retry.get(k) for k in ("modelFallback", "usageAwareFallback", "rateLimitWalksChain")):
        targets += route[1:] + picker._fallbacks(route[0], omp_config)
    return targets


# ---------------------------------------------------------------- target binding
def _repo_path(repo):
    """Checkout path of an explicit --repo selector: path:<dir>, or id:/name: resolved through `orca repo list`."""
    if repo.startswith("path:"):
        return os.path.realpath(repo[5:])
    if repo.startswith(("id:", "name:")):
        try:
            done = subprocess.run([os.environ.get("ORCA", "orca"), "repo", "list", "--environment", "local", "--json"], capture_output=True, text=True, timeout=60)
            repos = json.loads(done.stdout)["result"]["repos"]
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
            raise Refusal("target_unprovable", "cannot resolve --repo %s through orca repo list: %s" % (repo, exc), 4)
        field = "id" if repo.startswith("id:") else "displayName"
        found = [r for r in repos if isinstance(r, dict) and r.get(field) == repo.split(":", 1)[1] and isinstance(r.get("path"), str)]
        if len(found) != 1:
            raise Refusal("target_unprovable", "--repo %s matches %d registered repos" % (repo, len(found)), 4)
        return os.path.realpath(found[0]["path"])
    raise Refusal("shape_unsupported", "--repo %s: only path:, id: and name: selectors are bound to a checkout" % repo)


def _git(path, *args):
    done = subprocess.run(["git", "-C", path] + list(args), capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else None


def _common_dir(path):
    out = _git(path, "rev-parse", "--git-common-dir")
    return os.path.realpath(out if os.path.isabs(out) else os.path.join(path, out)) if out else None


CREATION_FLAGS = ("base_branch", "name", "display_name", "comment", "setup")


def _target(args):
    """The directory OMP will start in (or the repo a new worktree comes from) and the stable write-scope facts.

    `--repo` is dispatcher metadata for an existing worktree: it is checked against the target and never forwarded, because the
    installed worker-start rejects creation flags (--repo, --name, --base-branch, --display-name, --comment, --setup) unless the
    worktree is new-child/new-top-level."""
    worktree = args.worktree or "current"
    if worktree in ("new-child", "new-top-level"):
        if not args.repo:
            raise Refusal("shape_unsupported", "--worktree %s needs an explicit --repo so identity and config can be bound to it" % worktree)
        repo = _repo_path(args.repo)
        unit = args.item or args.name                       # a new worktree's unit of work: the item; a name only when there is none
        return {"kind": "new", "path": None, "repo": repo, "ref": args.base_branch, "selector": worktree, "repo_selector": args.repo,
                "name": args.name, "unit": unit, "write_scope": "new:%s:%s" % (repo, unit)}
    if worktree in ("current", "active"):
        path = os.path.realpath(os.getcwd())
    elif worktree.startswith("path:"):
        path = os.path.realpath(worktree[5:])
    else:
        raise Refusal("shape_unsupported", "--worktree %s cannot be bound to a directory the toolkit reads; use path:<dir>, current, new-child or new-top-level" % worktree)
    present = [n.replace("_", "-") for n in CREATION_FLAGS if getattr(args, n, None)]
    if present:
        raise Refusal("shape_unsupported", "%s are creation flags the installed worker-start rejects for an existing worktree; use new-child/new-top-level or drop them" %
                      ", ".join("--" + n for n in present))
    if not os.path.isdir(path):
        raise Refusal("target_unprovable", "launch worktree %s does not exist" % path)
    top = _git(path, "rev-parse", "--show-toplevel")
    if not top or os.path.realpath(top) != path:
        raise Refusal("target_unprovable", "%s is not the root of a git worktree" % path)
    repo = path
    if args.repo:                                           # dispatcher-only identity binding: the selected repo must own this worktree
        repo = _repo_path(args.repo)
        if _common_dir(repo) is None or _common_dir(repo) != _common_dir(path):
            raise Refusal("target_unprovable", "--repo %s does not own worktree %s (different git repository)" % (args.repo, path))
    return {"kind": "existing", "path": path, "repo": repo, "ref": None, "selector": "path:" + path, "repo_selector": args.repo, "name": None,
            "unit": args.item or path, "write_scope": "checkout:" + path}


READ_ONLY_ROLES = ("review", "verify", "research", "security")


_CREATION = ("--repo", "--name", "--base-branch", "--display-name", "--comment", "--setup")


def _native_contract(launch):
    """Offline check of the argv against the installed worker-start contract (harvested from orca 1.4.271: creation and setup
    options apply only to new-child or new-top-level worktrees; --task/--terminal/--retry-* are never sent)."""
    worktree = launch[launch.index("--worktree") + 1] if "--worktree" in launch else None
    creating = worktree in ("new-child", "new-top-level")
    bad = [f for f in _CREATION if f in launch] if not creating else []
    if bad or any(f in launch for f in ("--task", "--terminal", "--retry-of", "--retry-request", "--on")):
        raise Refusal("native_contract", "argv would be rejected by the installed worker-start: %s" % (bad or "existing-task/terminal flags"))


def _same_checkout(a, b):
    """Same directory whatever the spelling: real path first, then the filesystem's own identity (case-insensitive volumes, bind-like aliases)."""
    if not a or not b:
        return False
    ra, rb = os.path.realpath(a), os.path.realpath(b)
    if ra == rb:
        return True
    try:
        return os.path.samefile(ra, rb)
    except OSError:
        return False


def _workspace_path(workspace):
    """Directory part of an Orca workspace id `<repository id>::<path>` (the repository id stays on the seat); None if it has none."""
    return workspace.split("::", 1)[1] if isinstance(workspace, str) and "::" in workspace else None


def _write_exclusion(args, target, view):
    """Exclusive write ownership of one canonical checkout, across roles and items. Occupants are every listed dispatch whose workspace
    is that checkout (live or unknown) and every lease on it that has not settled, including reserved, ambiguous and
    accepted-not-yet-visible ones. Only a caller-attested read-only launch may share a checkout, and only with occupants
    that were themselves attested read-only through their lease; a roster row without such a lease is treated as a writer. Disjoint
    checkouts and new worktrees of different units never conflict. No count is involved."""
    if target["kind"] != "existing":
        return
    attested = {l.get("dispatch") for l in view["leases"] if l.get("read_only") and l.get("dispatch")}
    lease_attested = {l["id"] for l in view["leases"] if l.get("read_only")}
    for lease in view["leases"]:
        held = lease.get("target") or {}
        if held.get("write_scope") != target["write_scope"] and not (held.get("kind") == "existing" and _same_checkout(held.get("path"), target["path"])):
            continue
        if args.read_only and lease["id"] in lease_attested:
            continue
        raise Refusal("write_scope_occupied", "checkout %s is held by lease %s (%s, role %s, item %s, state %s); writers do not share a checkout" %
                      (target["path"], lease["id"], lease.get("profile"), lease.get("role"), lease.get("item"), lease["state"]), 3, lease=lease["id"])
    for seat in view["live"] + view["uncertain"]:
        if not _same_checkout(_workspace_path(seat.get("workspace")), target["path"]):
            continue
        if args.read_only and set(seat["dispatches"]) <= attested:
            continue
        raise Refusal("write_scope_occupied", "checkout %s already has a worker (%s, %s, workspace %s); writers do not share a checkout" %
                      (target["path"], seat["key"], seat.get("model"), seat.get("workspace")), 3, workspace=seat.get("workspace"))


def _identity_preflight(profile, target):
    """`bin/alias-guard` bound to the actual selected checkout. An identity precondition, not a security boundary."""
    checkout = target["path"] or target["repo"]
    try:
        result = alias.check(profile, checkout, aliases=alias.load_aliases(os.path.join(policy_dir(), "aliases.json")))
    except alias.ConfigError as exc:
        raise Refusal("alias_refused", "identity preflight cannot run for %s: %s" % (checkout, exc))
    if result["verdict"] != "pass":
        raise Refusal("alias_refused", "identity preflight refused %s for profile %s: %s" % (checkout, profile, "; ".join(v["reason"] for v in result["violations"][:3])),
                      violations=result["violations"][:5])
    return {"checkout": checkout, "verdict": "pass", "scope": "profile git email/remotes of that checkout; not a security boundary"}


def _scope_key(args, target):
    """Same-work attempt identity: who it is for, which role, which unit (item, else name, else checkout) and where. A new
    worktree's display name is not part of it when an item exists, so renaming cannot start a second attempt at the same unit."""
    return _scope_hash(args.profile, args.role, args.run, target["write_scope"], target["repo"], args.item or target["unit"])


def _scope_hash(profile, role, run, write_scope, repo, unit):
    return taskspec.sha256("\x1f".join(["scope-v3", profile, role, run or "", write_scope, repo or "", unit or ""]))


# ---------------------------------------------------------------- start classification (installed --full envelope)
def _structured(done):
    try:
        data = json.loads(done.stdout)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _unobserved(result):
    return result.get("state") == "outcome_unknown" and (result.get("turnStart") == "unobserved" or result.get("stage") == "turn_start_unobserved")


def _classify(done, timed_out):
    """('started'|'failed'|'not_sent'|'ambiguous', details) from the structured `worker-start --full --json` result.
    Only fields of the installed envelope decide; rendered command text is never parsed."""
    if timed_out or done is None:
        return "ambiguous", {"why": "worker-start did not answer in time"}
    data = _structured(done)
    if data is None:
        return "ambiguous", {"why": "worker-start exit %s without a JSON envelope" % done.returncode}
    detail = {}
    if isinstance(data.get("result"), dict):          # ok:true, or a failed/unknown outcome whose fields still describe what happened
        result = data["result"]
        mutation = result.get("mutation") if isinstance(result.get("mutation"), dict) else {}
        if isinstance(mutation.get("requestId"), str):
            detail["request_id"] = mutation["requestId"]
        created = any(isinstance(e, dict) and e.get("action") == "created" for e in result.get("effects") or [])
        if result.get("state") == "failed" and not result.get("residualResources") and not created and not result.get("dispatchId"):
            return "failed", dict(detail, failedStage=result.get("failedStage"), error=result.get("lastError"))
        if isinstance(result.get("dispatchId"), str):
            detail.update(dispatch=result["dispatchId"], task=result.get("taskId"), run=result.get("runId") or (result.get("run") or {}).get("id"),
                          state=result.get("state"))
            for effect in result.get("effects") or []:
                if isinstance(effect, dict) and effect.get("kind") == "terminal" and effect.get("role") == "agent":
                    detail["terminal"] = effect.get("id")
            if data.get("ok") is not False and (result.get("state") == "ready" or _unobserved(result)):
                detail["accepted_unobserved"] = _unobserved(result)
                return "started", detail
        detail["why"] = "worker-start reported state %r (exit %s)" % (result.get("state"), done.returncode)
        return "ambiguous", detail
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    info = error.get("data") if isinstance(error.get("data"), dict) else {}
    recovery = info.get("recovery") if isinstance(info.get("recovery"), dict) else {}
    request_id = info.get("orchestrationRequestId") or recovery.get("orchestrationRequestId")
    if isinstance(request_id, str):
        detail["request_id"] = request_id
    dispatch = info.get("dispatchId") or recovery.get("dispatchId")
    if isinstance(dispatch, str):
        detail["dispatch"] = dispatch
    detail["code"] = error.get("code")
    if recovery.get("disposition") == "not_sent" or info.get("effectsApplied") is False:
        return "not_sent", detail
    detail["why"] = "worker-start error %s (disposition %s)" % (error.get("code"), recovery.get("disposition"))
    return "ambiguous", detail


def dispatch(argv):
    args = _parse(argv)
    final, budget = _read_spec(args)
    target = _target(args)
    scope = _scope_key(args, target)
    try:
        runtime = omp_runtime.resolve(args.role, policy_dir(), target["kind"], target["path"], target["repo"] if target["kind"] == "new" else None, target["ref"])
    except omp_runtime.OmpRuntimeError as exc:
        raise Refusal(exc.code, exc.message, 2 if exc.code != "omp_runtime_unprovable" else 4)
    omp_config = runtime["config"]
    try:
        verdict = policy.check_policy(policy_dir(), omp_config)
        loaded = load_policy(policy_dir())
    except (policy.PolicyError, OSError, ValueError) as exc:
        raise Refusal("policy_invalid", "policy cannot be loaded: %s" % exc)
    if verdict["verdict"] != "pass":
        raise Refusal("policy_invalid", "policy-check fails: %s" % "; ".join(e["message"] for e in verdict["errors"][:3]), errors=verdict["errors"][:5])
    if args.profile not in loaded["profiles"]:
        raise Refusal("no_eligible_target", "unknown profile %r" % args.profile)
    if loaded["profiles"][args.profile].get("status") != "active":
        raise Refusal("profile_inactive", "profile %s has status %r; only an active profile may dispatch, whatever providers_allowed still lists" %
                      (args.profile, loaded["profiles"][args.profile].get("status")))
    identity = _identity_preflight(args.profile, target)
    spec_sha = budget["spec_sha256"]
    lock = AdmissionLock()
    lock.acquire(args.lock_wait_s)
    try:
        limits = loaded["providers"].get("limits") or {}
        try:
            total_cap, provider_cap = picker._limit(limits, "max_workers_total"), picker._limit(limits, "max_workers_per_provider")
        except picker.NoChoiceError as exc:
            raise Refusal("policy_invalid", str(exc))
        conductor, quota = _external_inputs()
        try:
            view, inv, _ = inventory_view(True, conductor.get("running") or [])
        except Refusal as exc:
            # With both count comparisons off nothing here needs the roster for counting. Only the scoped writer exclusion on an
            # existing worktree does; a brand-new worktree has no earlier writer, and the durable lease check below still runs.
            if exc.code != "coverage_unproven" or total_cap or provider_cap or target["kind"] == "existing":
                raise
            leases, lease_seats = settle_leases({"dispatch_ids": set(), "seats": []}, True)
            view = {"coverage": {"scope": "unavailable", "why": exc.message, "gap": "roster unreadable; no count applies, writer exclusion is not needed for a new worktree"},
                    "live": [], "uncertain": [], "legacy_running": 0, "total": 0, "limits": LIMITS,
                    "leases": [dict(l, id=i, holds_seat=i in lease_seats) for i, l in sorted(leases.items())]}
        for lease in view["leases"]:
            if lease.get("unresolved") and _unresolved_blocks(lease, args, target, spec_sha):
                raise Refusal("unresolved_hold", "lease %s has an identity this toolkit cannot interpret (%s); it is kept as it was and holds work it could affect. "
                              "Reconcile it with proof (`bin/admit reconcile %s --resolution not_started --reason ...`); nothing was launched" %
                              (lease["id"], lease["unresolved"]["why"], lease["id"]), 5, lease=lease["id"])
            if lease.get("scope") == scope:
                if lease["state"] in ("ambiguous", "reserved"):
                    raise Refusal("ambiguous_hold", "an earlier start of this unit of work has an unknown outcome (lease %s); reconcile it with proof, do not resend; editing the spec, budget or a new worktree's name does not change that" % lease["id"], 5, lease=lease["id"])
                raise Refusal("duplicate_scope", "this unit of work is already dispatched and live (lease %s)" % lease["id"], 3, lease=lease["id"])
        _write_exclusion(args, target, view)
        rows = _worker_rows(view)
        try:
            per_provider = picker._limit(limits, "max_workers_per_provider")
            if per_provider and any(not picker._worker_provider(r) for r in rows + list(conductor.get("running") or [])):
                raise Refusal("per_provider_attribution_unavailable",
                              "a positive per-provider cap needs every counted seat attributed to its actual provider; Orca rows carry only OMP role labels", 3)
            chosen = picker.choose(loaded["profiles"][args.profile], args.role, args.against, providers=loaded["providers"],
                                   omp_config=omp_config, status=conductor, workers=rows,
                                   conductor_running=conductor.get("running") or [], usage=quota)
        except picker.CapacityError as exc:
            raise Refusal("at_total_capacity" if "worker capacity reached" in str(exc) else "per_provider_capacity", str(exc), 3,
                          capacity={"total": view["total"], "leases": len([l for l in view["leases"] if l["holds_seat"]])})
        except picker.NoChoiceError as exc:
            raise Refusal("policy_invalid" if "provider policy limits" in str(exc) else "no_eligible_target", str(exc))
        considered = {item["selector"]: item for item in chosen["considered"]}
        targets = _role_targets(args.role, omp_config)
        for tgt in targets:
            item = considered.get(tgt)
            if item is None or not item["allowed"]:
                raise Refusal("role_target_ineligible", "OMP role @%s resolves to %s which is not eligible: %s" %
                              (args.role, tgt, (item or {}).get("reason") or "not evaluated"))
        if not targets:
            raise Refusal("role_target_ineligible", "OMP role @%s has no selector in the effective config" % args.role)
        # Pressure is a temporary condition of the route about to be attempted: the role's primary target. Every enabled fallback
        # target was already proven *eligible* above (authorization); a fallback that is pressured is not a reason to stop a
        # healthy primary, and the receipt reports its state so a walk into it is visible. OMP offers no per-attempt hook, so a
        # mid-session fallback hop cannot be gated by this toolkit: that is a stated limit, not a claim.
        primary = considered[targets[0]]["provider"]
        fallback_routes = sorted({considered[t]["provider"] for t in targets[1:]} - {primary})
        gated = pressure.gate("launch", primary)
        if gated["gated"]:
            raise Refusal("route_pressure", "measured condition on route %s: %s" % (primary, "; ".join(gated["reasons"])), 3, pressure=gated)
        routes = [primary]
        lease_id = "L-" + uuid.uuid4().hex[:12]
        launch = ["worker-start", "--spec-file", "-", "--agent", "omp", "--model", "@" + args.role, "--full"]
        launch += ["--worktree", target["selector"]]
        if target["kind"] == "new":                          # creation flags exist only for a new worktree
            for name in ("repo", "base-branch", "name", "display-name", "comment"):
                value = getattr(args, name.replace("-", "_"))
                if value:
                    launch += ["--" + name, value]
            launch += ["--setup", "skip"]
        for name in ("item", "for", "task-title", "run"):
            value = getattr(args, name.replace("-", "_"))
            if value:
                launch += ["--" + name, value]
        if args.keep_open:
            launch.append("--keep-open")
        _native_contract(launch)
        timeout_ms = int(args.timeout_ms or 60000)
        launch += ["--timeout-ms", str(timeout_ms)]
        os.makedirs(os.path.join(state_dir(), "intents"), mode=0o700, exist_ok=True)
        intent_path = os.path.join(state_dir(), "intents", lease_id + ".spec")
        with open(intent_path, "w", encoding="utf-8") as f:
            f.write(final)
        leases = _load("leases.json", {})
        leases[lease_id] = {"state": "reserved", "scope": scope, "profile": args.profile, "role": args.role, "item": args.item,
                            "run_flag": args.run, "target": target, "read_only": bool(args.read_only), "worktree_selector": target["selector"], "spec_sha256": spec_sha, "original_sha256": budget["original_sha256"],
                            "argv_sha256": taskspec.sha256(json.dumps(launch)), "intent_file": intent_path,
                            "pid": os.getpid(), "created": now(), "created_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())}
        _save("leases.json", leases)
        try:
            done, timed_out, spawn_error = subprocess.run(_orca_cmd(launch), input=final, capture_output=True, text=True,
                                                          timeout=timeout_ms / 1000.0 + 60), False, None
        except subprocess.TimeoutExpired:
            done, timed_out, spawn_error = None, True, None
        except OSError as exc:                      # orca could not even be executed: nothing was sent
            done, timed_out, spawn_error = None, False, str(exc)
        outcome, detail = ("not_sent", {"why": spawn_error}) if spawn_error else _classify(done, timed_out)
        leases = _load("leases.json", {})
        base = {"capacity": {"total": view["total"], "after": view["total"] + 1, "cap": limits.get("max_workers_total"),
                             "per_provider_cap": limits.get("max_workers_per_provider"),
                             "leases": len([l for l in view["leases"] if l["holds_seat"]])},
                "eligibility": {"selector": chosen["selector"], "provider": chosen["provider"], "vendor": chosen["vendor"],
                                "role_targets": targets, "reasons": chosen["reasons"]},
                "omp_runtime": runtime["evidence"], "identity": identity,
                "pressure": {"attempted_route": primary, "attempted": pressure.gate("launch", primary)["evidence"],
                             "fallback_routes_not_gated": {r: pressure.gate("launch", r) ["gated"] for r in fallback_routes},
                             "limit": "OMP gives no per-attempt hook: a fallback hop taken inside the session is not gated by this toolkit"},
                "count_comparisons": {"total": total_cap or "off", "per_provider": provider_cap or "off"},
                "unknown_records": {"uncertain_seats": len(view["uncertain"]), "holds_launch_by_count": bool(total_cap or provider_cap)},
                "scope": scope, "coverage": view["coverage"], "spec_sha256": spec_sha, "original_sha256": budget["original_sha256"],
                "budget": budget, "lease": lease_id,
                "limits": LIMITS}
        if outcome == "started":
            leases[lease_id].update(state="started", dispatch=detail["dispatch"], task=detail.get("task"), terminal=detail.get("terminal"),
                                    run=detail.get("run"), request_id=detail.get("request_id"), started=now(),
                                    accepted_unobserved=detail.get("accepted_unobserved"))
            _save("leases.json", leases)
            result = dict(base, verdict="launched", code="launched", exit=0, dispatch=detail,
                          next="verify actual model/vendor from the worker session; record in the ledger")
        elif outcome in ("failed", "not_sent"):
            leases.pop(lease_id, None)
            _save("leases.json", leases)
            result = dict(base, verdict="refused", code="start_failed" if outcome == "failed" else "start_not_sent", exit=2,
                          error="worker-start reported no worker was created", detail=detail)
        else:
            leases[lease_id].update(state="ambiguous", request_id=detail.get("request_id"), ambiguity=detail.get("why"),
                                    dispatch=detail.get("dispatch"), task=detail.get("task"), run=detail.get("run"))
            _save("leases.json", leases)
            result = dict(base, verdict="start_outcome_unknown", code="start_outcome_unknown", exit=5, detail=detail,
                          error="outcome of worker-start is unknown; the seat and business scope stay held and nothing is resent",
                          reconcile="`bin/admit reconcile %s --resolution started --dispatch <id>` accepts only a dispatch whose full record, Run task spec bytes and "
                                    "recorded request match this lease; `--resolution not_started` accepts only Orca's own failed-without-effects record. "
                                    "Without such proof the hold stays (Orca `request-show` absent is not proof)" % lease_id)
        _receipt_log({"event": "dispatch", "lease": lease_id, "verdict": result["verdict"], "scope": scope, "role": args.role,
                      "profile": args.profile, "spec_sha256": spec_sha, "original_sha256": budget["original_sha256"],
                      "argv_sha256": leases.get(lease_id, {}).get("argv_sha256"), "detail": detail})
        return result
    finally:
        lock.release()


def _emit(result):
    result.setdefault("schema_version", 1)
    print(json.dumps(result, indent=2))
    return result["exit"]


def dispatch_main(argv=None):
    try:
        result = dispatch(sys.argv[1:] if argv is None else argv)
    except Refusal as exc:
        result = dict({"verdict": {75: "admission_busy", 3: "capacity", 4: "coverage_unproven", 5: "ambiguous"}.get(exc.exit_code, "refused"),
                       "code": exc.code, "error": exc.message, "exit": exc.exit_code, "limits": LIMITS}, **exc.detail)
    except taskspec.SpecRefusal as exc:
        result = {"verdict": "refused", "code": exc.code, "error": exc.message, "exit": 2, "limits": LIMITS}
    return _emit(result)


# ---------------------------------------------------------------- reconcile with proof
def _lease_context_matches(lease, shown):
    """Does the full worker-show record carry this lease's own launch context: role/agent, worktree shape, repository and
    name for a new worktree or the exact checkout for an existing one, creation time and Run? None when it does, else why not."""
    dispatch_record, worker = shown["dispatch"], shown["worker"]
    options = worker.get("startOptions") if isinstance(worker.get("startOptions"), dict) else {}
    requested = ((options.get("launch") or {}).get("requested")) or {}
    if requested.get("agent") != "omp" or requested.get("model") != "@" + lease["role"]:
        return "launch role/agent do not match"
    target = lease["target"]
    resolved = options.get("resolvedWorktreeId") or worker.get("worktreeId") or ""
    if target["kind"] == "existing":
        if not _same_checkout(resolved.split("::", 1)[-1], target["path"]):
            return "worktree does not match %s" % target["path"]
    elif target.get("legacy"):
        # A pre-scope-v3 lease recorded the repository path and `name or item` as its canonical identity, not the selectors that were
        # sent. What it did record is checked exactly: a creating worktree shape, the same repository, and a name that the canonical
        # identity allows (the item itself or absent when no name differed from the item, else exactly that name).
        shape, repo_selector = options.get("worktree"), options.get("repo")
        if shape not in ("new-child", "new-top-level"):
            return "worktree shape %r is not a new worktree" % shape
        try:
            same_repo = isinstance(repo_selector, str) and _same_checkout(_repo_path(repo_selector), target["repo"])
        except Refusal:
            same_repo = False
        if not same_repo:
            return "repository selector %r is not repository %s" % (repo_selector, target["repo"])
        suffix = target["canonical"][len("new:%s:" % target["repo"]):]
        allowed = {None, suffix} if suffix == lease.get("item") else {suffix}
        if (options.get("name") or None) not in allowed:
            return "worktree name %r is not allowed by the recorded identity %s" % (options.get("name"), target["canonical"])
        if not resolved:
            return "no resolved workspace on the dispatch"
    else:
        if options.get("worktree") != target["selector"]:
            return "worktree shape %r is not %r" % (options.get("worktree"), target["selector"])
        if options.get("repo") != target.get("repo_selector"):
            return "repository selector %r is not %r" % (options.get("repo"), target.get("repo_selector"))
        if (options.get("name") or None) != (target.get("name") or None):
            return "worktree name %r is not %r" % (options.get("name"), target.get("name"))
        if target.get("repo_selector", "").startswith("id:") and not resolved.startswith(target["repo_selector"][3:] + "::"):
            return "resolved workspace %s is not in repository %s" % (resolved, target["repo_selector"])
        if not resolved:
            return "no resolved workspace on the dispatch"
    created = _norm_ts(dispatch_record.get("createdAt"))
    if not created or not lease.get("created_utc") or created < lease["created_utc"]:
        return "dispatch is older than the lease"
    if lease.get("run_flag") and dispatch_record.get("runId") != lease["run_flag"]:
        return "Run does not match --run"
    return None


def _task_spec_matches(lease, shown):
    task_id, run_id = shown["dispatch"].get("taskId"), shown["dispatch"].get("runId")
    if not isinstance(task_id, str) or not isinstance(run_id, str):
        return False
    result = _call(["task-list", "--run", run_id, "--full"], "orca task-list --run %s" % run_id)
    tasks = [t for t in result.get("tasks") or [] if isinstance(t, dict) and t.get("id") == task_id]
    return len(tasks) == 1 and isinstance(tasks[0].get("spec"), str) and taskspec.sha256(tasks[0]["spec"]) == lease["spec_sha256"]


def _reconcile(args, leases, view):
    lease = leases.get(args.lease)
    if lease is None or not args.reason.strip():
        raise Refusal("reconcile_refused", "unknown lease %r or empty reason" % args.lease)
    if lease["state"] == "started" and not lease.get("accepted_unobserved"):
        raise Refusal("reconcile_refused", "lease %s is already started and recorded; nothing to reconcile" % args.lease)
    if args.resolution == "started":
        if not args.dispatch:
            raise Refusal("reconcile_refused", "--resolution started needs the --dispatch id")
        if lease.get("dispatch") and lease["dispatch"] != args.dispatch:
            raise Refusal("reconcile_refused", "lease recorded dispatch %s, not %s" % (lease["dispatch"], args.dispatch))
        for other_id, other in leases.items():
            if other_id != args.lease and other.get("dispatch") == args.dispatch:
                raise Refusal("reconcile_refused", "dispatch %s is already bound to lease %s" % (args.dispatch, other_id))
        if lease.get("unresolved"):
            raise Refusal("reconcile_refused", "lease %s has no interpretable identity (%s): a dispatch cannot be matched to it, so `started` is not accepted; "
                          "only `not_started` with Orca's own proof resolves it. The hold stays" % (args.lease, lease["unresolved"]["why"]), 5)
        shown = _show_full(args.dispatch)
        mismatch = _lease_context_matches(lease, shown)
        if mismatch:
            raise Refusal("reconcile_refused", "dispatch %s does not match lease %s: %s" % (args.dispatch, args.lease, mismatch))
        if not _task_spec_matches(lease, shown):
            raise Refusal("reconcile_refused", "the Run task for %s does not hold exactly the validated spec bytes of lease %s" % (args.dispatch, args.lease))
        if lease.get("request_id"):                      # a known request must positively resolve to exactly this dispatch
            receipt = _call(["request-show", "--request", lease["request_id"]], "orca request-show")
            body = receipt.get("receipt") if isinstance(receipt.get("receipt"), dict) else {}
            if receipt.get("state") != "completed" or body.get("dispatchId") != args.dispatch:
                raise Refusal("reconcile_refused", "request %s is %s and names dispatch %r, not %s: no positive completed correlation, the hold stays" %
                              (lease["request_id"], receipt.get("state"), body.get("dispatchId"), args.dispatch), 5)
        lease.update(state="started", dispatch=args.dispatch, task=shown["dispatch"].get("taskId"), run=shown["dispatch"].get("runId"),
                     reconciled=args.reason, reconciled_at=now(), accepted_unobserved=None)
        return "started"
    proof = None
    if lease.get("dispatch"):
        shown = _show_full(lease["dispatch"])
        worker = shown["worker"]
        if worker.get("state") == "failed" and not worker.get("residualResources") and not any(
                isinstance(e, dict) and e.get("action") == "created" for e in worker.get("effects") or []) and not worker.get("agentTerminalHandle"):
            proof = "worker-show --full reports failed, no residual resources, no created effect"
    if proof is None and lease.get("request_id"):
        receipt = _call(["request-show", "--request", lease["request_id"]], "orca request-show")
        body = receipt.get("receipt") if isinstance(receipt.get("receipt"), dict) else {}
        if receipt.get("state") == "completed" and body.get("state") == "failed" and body.get("residualResources") == [] and not any(
                isinstance(e, dict) and e.get("action") == "created" for e in body.get("effects") or []) and not body.get("dispatchId"):
            proof = "request-show completed with a failed-without-effects receipt"
    if proof is None:
        raise Refusal("reconcile_refused", "no definitive Orca record that lease %s never started: request-show absent/pending and a missing row are not proof; the hold stays" % args.lease, 5)
    leases.pop(args.lease)
    return "not_started:" + proof


# ---------------------------------------------------------------- admit: inventory, acknowledgements, reconciliation
def _locked(wait):
    lock = AdmissionLock()
    lock.acquire(wait)
    return lock


def admit_main(argv=None):
    p = argparse.ArgumentParser(prog="admit", description="Inspect and settle the shared admission state of the governed path.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inventory", help="all visible seats, uncertain seats, leases and coverage (read-only)")
    a = sub.add_parser("ack-uncertain", help="record that an owner verified uncertain seats are gone")
    a.add_argument("--reason", required=True)
    a.add_argument("--key", nargs="+", required=True)
    r = sub.add_parser("reconcile", help="resolve an ambiguous or stuck lease against Orca's own records")
    r.add_argument("lease")
    r.add_argument("--resolution", choices=("started", "not_started"), required=True)
    r.add_argument("--reason", required=True)
    r.add_argument("--dispatch")
    o = sub.add_parser("omp-scope", help="read or provision the version-pinned scoped OMP profile of one existing worktree")
    o.add_argument("action", choices=("check", "provision"))
    o.add_argument("--worktree", required=True)
    o.add_argument("--role", default="review")
    o.add_argument("--replace", action="store_true")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return _emit(_admit(args))
    except Refusal as exc:
        return _emit({"verdict": "refused", "code": exc.code, "error": exc.message, "exit": exc.exit_code, **exc.detail})


def _omp_scope(args):
    path = os.path.realpath(args.worktree)
    if not os.path.isdir(path):
        raise Refusal("target_unprovable", "worktree %s does not exist" % path)
    try:
        scope = omp_runtime.load_scope(policy_dir())
        if scope is None:
            raise Refusal("policy_invalid", "policy has no %s" % omp_runtime.SCOPE_FILE)
        wrote = omp_runtime.provision(scope, path, args.replace) if args.action == "provision" else None
        got = omp_runtime.resolve(args.role, policy_dir(), "existing", path)
    except omp_runtime.OmpRuntimeError as exc:
        raise Refusal(exc.code, exc.message)
    return {"verdict": "omp_scope_" + args.action, "exit": 0, "provisioned": wrote, "evidence": got["evidence"],
            "note": "the project file applies to every OMP session started in exactly this directory, including other roles"}


def _admit(args):
    if args.cmd == "omp-scope":
        return _omp_scope(args)
    if args.cmd == "inventory":
        conductor = _conductor()
        view, _, _ = inventory_view(False, conductor.get("running") or [])
        return dict(view, verdict="inventory", exit=0)
    lock = _locked(30)
    try:
        conductor = _conductor()
        view, inv, _ = inventory_view(True, conductor.get("running") or [])
        if args.cmd == "ack-uncertain":
            uncertain = {s["key"] for s in view["uncertain"]}
            bad = [k for k in args.key if k not in uncertain]
            if bad or not args.reason.strip():
                raise Refusal("ack_refused", "only currently uncertain, unacknowledged seats can be acknowledged (live ones never): %s" % ", ".join(bad or ["empty reason"]))
            acks = _load("acks.json", {})
            for key in args.key:
                acks[key] = {"reason": args.reason, "ts": now()}
            _save("acks.json", acks)
            _receipt_log({"event": "ack-uncertain", "keys": args.key, "reason": args.reason})
            return {"verdict": "acknowledged", "exit": 0, "keys": args.key}
        leases = _load("leases.json", {})
        resolution = _reconcile(args, leases, view)
        _save("leases.json", leases)
        _receipt_log({"event": "reconcile", "lease": args.lease, "resolution": resolution, "reason": args.reason, "dispatch": args.dispatch})
        return {"verdict": "reconciled", "exit": 0, "lease": args.lease, "resolution": resolution}
    finally:
        lock.release()
