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
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid

from . import heavy, picker, policy, taskspec
from .common import conductor_path, load_omp_config, load_policy, policy_dir, selectors_of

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
    return os.path.join(heavy.state_dir(), name)


def _load(name, default):
    try:
        with open(_path(name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        raise Refusal("state_unreadable", "cannot read %s: %s" % (_path(name), exc), 4)


def _save(name, data):
    os.makedirs(heavy.state_dir(), mode=0o700, exist_ok=True)
    tmp = _path(name) + ".tmp.%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _path(name))


def _receipt_log(entry):
    os.makedirs(heavy.state_dir(), mode=0o700, exist_ok=True)
    with open(_path("receipts.jsonl"), "a") as f:
        f.write(json.dumps(dict(entry, ts=now(), pid=os.getpid())) + "\n")


class AdmissionLock:
    """Host-local flock shared by all governed launches, counts and reconciliations of this user."""

    def __init__(self, directory=None):
        self.directory, self.fd = directory or heavy.state_dir(), None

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


def _pages(command, key, what):
    items, cursor, seen, scope = [], None, set(), None
    for _ in range(MAX_PAGES):
        args = command + ["--limit", "100"] + (["--cursor", cursor] if cursor else [])
        result = _call(args, what)
        page = result.get(key)
        if not isinstance(page, list):
            raise Refusal("coverage_unproven", "%s page has no %s list" % (what, key), 4)
        items.extend(page)
        scope = scope or result.get("scope")
        cursor = result.get("nextCursor")
        if not cursor:
            return items, scope
        if cursor in seen:
            raise Refusal("coverage_unproven", "%s repeated a page cursor" % what, 4)
        seen.add(cursor)
    raise Refusal("coverage_unproven", "%s exceeded %d pages" % (what, MAX_PAGES), 4)


def _status(row):
    """live | uncertain | none for one list row; unknown is never read as gone."""
    liveness, terminal, state = row.get("liveness"), row.get("terminal"), row.get("state")
    if liveness == "live":
        return "live"
    if liveness == "exited":
        return "none"
    if not terminal:
        return "none" if state in SETTLED else "uncertain"
    return "none" if row.get("terminalState") == "released" else "uncertain"


def collect_rows():
    first, scope = _pages(["worker-list"], "workers", "orca worker-list")
    source = (scope or {}).get("source")
    if source == "all":
        rows, coverage = first, {"scope": "all", "runs": None}
    elif source in ("bound", "flag"):
        runs, _ = _pages(["run-list"], "runs", "orca run-list")
        ids = []
        for run in runs:
            if not isinstance(run, dict) or not isinstance(run.get("id"), str):
                raise Refusal("coverage_unproven", "run-list row without an id", 4)
            ids.append(run["id"])
        rows = list(first)
        for run_id in ids:
            part, _ = _pages(["worker-list", "--run", run_id], "workers", "orca worker-list --run %s" % run_id)
            rows.extend(part)
        coverage = {"scope": "per-run-union", "runs": len(ids), "caller_scope": source,
                    "gap": "rows attached to no Run are invisible to a Run-bound caller"}
    else:
        raise Refusal("coverage_unproven", "worker-list did not report its scope", 4)
    unique = {}
    for item in rows:
        if not isinstance(item, dict) or not isinstance(item.get("dispatchId"), str) or not isinstance(item.get("state"), str):
            raise Refusal("coverage_unproven", "worker-list row without dispatchId/state", 4)
        unique.setdefault(item["dispatchId"], item)
    return list(unique.values()), coverage


def collect(conductor_running=None):
    """Deduplicated seats (one per exact terminal; follow-up dispatches share it) plus coverage evidence."""
    rows, coverage = collect_rows()
    acks = _load("acks.json", {})
    groups = {}
    for item in rows:
        key = item.get("terminal") or "dispatch:" + item["dispatchId"]
        groups.setdefault(key, []).append(item)
    seats, others = [], 0
    for key, members in sorted(groups.items()):
        states = {_status(m) for m in members}
        status = "live" if "live" in states else "uncertain" if "uncertain" in states else "none"
        if status == "none":
            continue
        acked = key in acks
        if status == "uncertain" and acked:
            others += 1
            continue
        head = next((m for m in members if _status(m) == status), members[0])
        seats.append({"key": key, "status": status, "dispatches": sorted(m["dispatchId"] for m in members),
                      "agent": head.get("agent"), "workspace": head.get("workspace"), "terminalState": head.get("terminalState"),
                      "state": head.get("state"), "provider": head.get("provider"), "model_actual": head.get("model_actual")})
    for seat in seats:
        if seat["status"] != "live":
            continue
        try:                                            # incarnation and Run evidence for seats that matter
            shown = _call(["worker-show", "--dispatch", seat["dispatches"][-1]], "orca worker-show")
            dispatch = shown.get("dispatch") or {}
            seat["incarnation"], seat["run"] = dispatch.get("processIncarnation"), dispatch.get("runId")
        except Refusal:
            seat["incarnation"], seat["run"] = None, None
    return {"coverage": dict(coverage, rows=len(rows), terminals=len(groups), acknowledged=others),
            "seats": seats, "dispatch_ids": {m["dispatchId"] for m in rows}}


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def settle_leases(inventory, holding_lock):
    """Reconcile stored leases against the inventory. Returns (leases kept, seat-holding leases)."""
    leases, kept, seats = _load("leases.json", {}), {}, []
    visible = inventory["dispatch_ids"]
    counted = {d for seat in inventory["seats"] for d in seat["dispatches"]}
    for lease_id, lease in sorted(leases.items()):
        state = lease["state"]
        if state == "reserved" and (holding_lock or not _alive(lease.get("pid"))):
            state = lease["state"] = "ambiguous"          # the owner died or lost its lock before recording a receipt
            lease["note"] = "owner stopped between reserving and recording the start outcome"
        if state == "started":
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
    rows = [{"liveness": "live", "provider": s.get("provider") or None, "model_actual": s.get("model_actual")}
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
    return p


def _parse(argv):
    args, extra = _parser().parse_known_args(argv)
    if extra:
        raise Refusal("shape_unsupported", "not coverable by the governed path, refused: %s" % " ".join(extra))
    if args.setup not in (None, "skip"):
        raise Refusal("shape_unsupported", "--setup %s would run repository hooks (installs/builds) outside the heavy slots; only --setup skip" % args.setup)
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
    return args


def _read_spec(args):
    shape = taskspec.shape_of(args.spec_file)
    try:
        with open(args.spec_file, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise Refusal("shape_unsupported", "cannot read spec file: %s" % exc)
    toolkit = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin", "preflight")
    max_cost = None if args.max_cost_usd is None else taskspec.parse_cost(args.max_cost_usd)
    max_time = None if args.max_time is None else taskspec.parse_time(args.max_time)
    final = taskspec.construct(text, shape, args.budget_usd, args.budget_time, toolkit)
    verdict = taskspec.check(final, shape, max_cost, max_time)
    if shape == "yaml":
        spec = taskspec._unique_yaml(final)
        if spec.get("role") != args.role or spec.get("profile") != args.profile:
            raise Refusal("spec_invalid", "YAML spec role/profile %r/%r do not match dispatch %r/%r" %
                          (spec.get("role"), spec.get("profile"), args.role, args.profile))
    return final, verdict


def _transition():
    record = _load("transition.json", None)
    if not isinstance(record, dict) or not record.get("owner") or not record.get("unwrapped_heavy"):
        raise Refusal("transition_unacknowledged",
                      "no transition acknowledgement: run `bin/admit transition-ack` after inventory, drain and ownership are settled")
    return record


def _policy_inputs(profile_name):
    try:
        verdict = policy.check_policy(policy_dir(), load_omp_config())
        loaded = load_policy(policy_dir())
    except (policy.PolicyError, OSError, ValueError) as exc:
        raise Refusal("policy_invalid", "policy cannot be loaded: %s" % exc)
    if verdict["verdict"] != "pass":
        raise Refusal("policy_invalid", "policy-check fails: %s" % "; ".join(e["message"] for e in verdict["errors"][:3]),
                      errors=verdict["errors"][:5])
    if profile_name not in loaded["profiles"]:
        raise Refusal("no_eligible_target", "unknown profile %r" % profile_name)
    return loaded, load_omp_config()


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


def _scope_key(args, spec_sha):
    return taskspec.sha256("|".join([args.profile, args.role, args.worktree or "", args.repo or "", args.name or "",
                                     args.item or "", spec_sha]))


def _classify(done, timed_out):
    """('started'|'failed'|'not_sent'|'ambiguous', details)."""
    if timed_out or done is None:
        return "ambiguous", {"why": "worker-start did not answer in time"}
    text = (done.stdout or "") + "\n" + (done.stderr or "")
    found = re.search(r"--retry-request ([0-9a-fA-F-]{36})", text)
    detail = {"request_id": found.group(1)} if found else {}
    result = {}
    try:
        parsed = json.loads(done.stdout)
        if isinstance(parsed, dict) and isinstance(parsed.get("result"), dict):
            result = parsed["result"]
            ok = parsed.get("ok") is True
        else:
            ok = False
    except ValueError:
        ok = False
    if done.returncode == 0 and ok and isinstance(result.get("dispatchId"), str):
        return "started", dict(detail, dispatch=result["dispatchId"], task=result.get("taskId"), run=result.get("runId"),
                               terminal=result.get("terminal"), state=result.get("state"))
    if result.get("state") == "failed" and not result.get("residualResources"):
        return "failed", dict(detail, failedStage=result.get("failedStage"), error=result.get("lastError"))
    if "Nothing was sent" in text:
        return "not_sent", detail
    if isinstance(result.get("dispatchId"), str):
        detail["dispatch"] = result["dispatchId"]
    detail["why"] = "worker-start exit %s without a clean ready receipt" % done.returncode
    return "ambiguous", detail


def dispatch(argv):
    args = _parse(argv)
    final, budget = _read_spec(args)
    transition = _transition()
    loaded, omp_config = _policy_inputs(args.profile)
    spec_sha = budget["spec_sha256"]
    scope = _scope_key(args, spec_sha)
    lock = AdmissionLock()
    lock.acquire(args.lock_wait_s)
    try:
        conductor, quota = _external_inputs()
        view, inv, _ = inventory_view(True, conductor.get("running") or [])
        for lease in view["leases"]:
            if lease["scope"] == scope:
                if lease["state"] in ("ambiguous", "reserved"):
                    raise Refusal("ambiguous_hold", "an earlier start of this scope has an unknown outcome (lease %s); reconcile it, do not resend" % lease["id"], 5, lease=lease["id"])
                raise Refusal("duplicate_scope", "this exact scope is already dispatched and live (lease %s)" % lease["id"], 3, lease=lease["id"])
        if args.worktree and args.worktree.startswith("path:"):
            target = args.worktree[5:]
            for seat in view["live"] + view["uncertain"]:
                if seat.get("agent") == "omp/@" + args.role and (seat.get("workspace") or "").endswith(target):
                    raise Refusal("duplicate_scope", "worktree %s already has a live %s worker (%s)" % (target, args.role, seat["key"]), 3)
        limits = loaded["providers"].get("limits") or {}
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
        for target in _role_targets(args.role, omp_config):
            item = considered.get(target)
            if item is None or not item["allowed"]:
                raise Refusal("role_target_ineligible", "OMP role @%s resolves to %s which is not eligible: %s" %
                              (args.role, target, (item or {}).get("reason") or "not evaluated"))
        lease_id = "L-" + uuid.uuid4().hex[:12]
        leases = _load("leases.json", {})
        leases[lease_id] = {"state": "reserved", "scope": scope, "profile": args.profile, "role": args.role,
                            "spec_sha256": spec_sha, "pid": os.getpid(), "created": now()}
        _save("leases.json", leases)
        launch = ["worker-start", "--spec-file", "-", "--agent", "omp", "--model", "@" + args.role]
        for name in ("worktree", "repo", "base-branch", "name", "display-name", "comment", "item", "for", "task-title", "run"):
            value = getattr(args, name.replace("-", "_"))
            if value:
                launch += ["--" + name, value]
        if args.keep_open:
            launch.append("--keep-open")
        if (args.worktree or "") in ("new-child", "new-top-level"):
            launch += ["--setup", "skip"]
        timeout_ms = int(args.timeout_ms or 60000)
        launch += ["--timeout-ms", str(timeout_ms)]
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
                                "role_targets": _role_targets(args.role, omp_config), "reasons": chosen["reasons"]},
                "coverage": view["coverage"], "spec_sha256": spec_sha, "budget": budget, "lease": lease_id,
                "transition": {"owner": transition.get("owner"), "unwrapped_heavy": transition.get("unwrapped_heavy")},
                "limits": LIMITS}
        if outcome == "started":
            leases[lease_id].update(state="started", dispatch=detail["dispatch"], task=detail.get("task"),
                                    terminal=detail.get("terminal"), run=detail.get("run"), started=now())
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
                                    dispatch=detail.get("dispatch"))
            _save("leases.json", leases)
            result = dict(base, verdict="start_outcome_unknown", code="start_outcome_unknown", exit=5, detail=detail,
                          error="outcome of worker-start is unknown; the seat and scope stay held and nothing is resent",
                          reconcile="inspect with `orca orchestration request-show --request <id>` / worker-list, then "
                                    "`bin/admit reconcile %s --resolution started --dispatch <id> | not_started --reason <evidence>`" % lease_id)
        _receipt_log({"event": "dispatch", "lease": lease_id, "verdict": result["verdict"], "scope": scope, "role": args.role,
                      "profile": args.profile, "spec_sha256": spec_sha, "detail": detail})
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
    t = sub.add_parser("transition-ack", help="record inventory, drain and ownership before governed launches are allowed")
    t.add_argument("--owner", required=True)
    t.add_argument("--reason", required=True)
    t.add_argument("--unwrapped-heavy", required=True, help="drained | reserved:<label> (an existing job re-held through preflight heavy)")
    r = sub.add_parser("reconcile", help="resolve an ambiguous or stuck lease with evidence")
    r.add_argument("lease")
    r.add_argument("--resolution", choices=("started", "not_started"), required=True)
    r.add_argument("--reason", required=True)
    r.add_argument("--dispatch")
    args = p.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return _emit(_admit(args))
    except Refusal as exc:
        return _emit({"verdict": "refused", "code": exc.code, "error": exc.message, "exit": exc.exit_code, **exc.detail})


def _admit(args):
    if args.cmd == "inventory":
        conductor = _conductor()
        view, _, _ = inventory_view(False, conductor.get("running") or [])
        return dict(view, verdict="inventory", exit=0, heavy=heavy.status())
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
        if args.cmd == "transition-ack":
            held = re.fullmatch(r"drained|reserved:[A-Za-z0-9._:#@/-]{1,64}", args.unwrapped_heavy)
            if not held or not _LABEL.match(args.owner) or not args.reason.strip():
                raise Refusal("transition_refused", "needs --owner label, --reason, and --unwrapped-heavy drained|reserved:<label>")
            open_leases = [l["id"] for l in view["leases"] if l["state"] != "started"]
            if view["uncertain"] or open_leases:
                raise Refusal("transition_refused", "inventory is not settled: acknowledge %d uncertain seat(s) and reconcile leases %s first" %
                              (len(view["uncertain"]), open_leases or "none"))
            record = {"owner": args.owner, "reason": args.reason, "unwrapped_heavy": args.unwrapped_heavy, "ts": now(),
                      "inventory": {"total": view["total"], "live": [s["key"] for s in view["live"]], "coverage": view["coverage"]},
                      "heavy": heavy.status()["slots"]}
            _save("transition.json", record)
            _receipt_log({"event": "transition-ack", "owner": args.owner, "unwrapped_heavy": args.unwrapped_heavy})
            return {"verdict": "acknowledged", "exit": 0, "transition": record}
        leases = _load("leases.json", {})
        lease = leases.get(args.lease)
        if lease is None or not args.reason.strip():
            raise Refusal("reconcile_refused", "unknown lease %r or empty reason" % args.lease)
        if args.resolution == "started":
            if not args.dispatch:
                raise Refusal("reconcile_refused", "--resolution started needs the --dispatch id Orca shows for the worker")
            lease.update(state="started", dispatch=args.dispatch, reconciled=args.reason)
        else:
            leases.pop(args.lease)
        _save("leases.json", leases)
        _receipt_log({"event": "reconcile", "lease": args.lease, "resolution": args.resolution, "reason": args.reason, "dispatch": args.dispatch})
        return {"verdict": "reconciled", "exit": 0, "lease": args.lease, "resolution": args.resolution}
    finally:
        lock.release()
