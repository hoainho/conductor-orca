"""Shared transactional slot/budget reservations for scoped OMP parent+child cohorts (item 24 pilot).

Authority: every cooperating coordinator that calls `reserve`/`settle` against the same SQLite file (default
~/.conductor/omp-slots.sqlite, `OMP_SLOTS_DB` overrides) serialises on BEGIN IMMEDIATE. The store does not and cannot
stop a direct `omp`/`orca`/`conductor.py` launch that never asks it; those are only *observed* (Orca worker-list,
conductor status) and fail the reservation closed when their identity or occupancy is not provable.
"""
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import time

from .common import provider_of, selectors_of

SCHEMA_VERSION = 1   # plan schema
STORE_VERSION = 3    # SQLite user_version: 2 added writer_leases; 3 adds runner/helper identity to them and splits charged_usd from actual_usd; older stores migrate in place
MAX_CHILDREN = 6   # owner-approved per-parent concurrency; one nesting level
CHILD_ROLES = ("verify", "research")   # roles of read-only children; chore/review are never children (no final review role)
WRITER_ROLE = "implement"      # a child with an assigned write scope is an implementer; it is never the final reviewer
PARENT_TOOLS = ("read", "grep", "glob", "write", "task")   # no bash/eval/launch/edit: every tool has a path-checked argument
HOST = "local"
PARENT_ROLE = "implement"
DEFAULT_MAX_HEAVY = 2
SETTLED_OUTCOMES = frozenset(("succeeded", "failed", "cancelled", "canceled", "stopped", "abandoned"))
_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_AGENT = re.compile(r"^pilot-[a-z0-9-]{1,24}$")
_SELECTOR = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.@-]+(:[a-z]+)?$")
_SCOPE = re.compile(r"^[A-Za-z0-9_./-]{1,200}$")
PLAN_KEYS = frozenset(("schema_version", "task_id", "worktree", "parent_dispatch", "host", "heavy", "parent",
                       "parent_tools", "children", "budget"))
CHILD_KEYS = frozenset(("id", "agent", "role", "selector", "scope"))
BUDGET_KEYS = frozenset(("max_cost_usd", "overshoot_usd", "max_requests_per_child", "max_runtime_ms_per_child",
                         "max_parent_time_s"))


class SlotError(Exception):
    exit_code = 2


class PlanError(SlotError):
    pass


class CapacityDenied(SlotError):
    exit_code = 3


class OccupancyUnknown(SlotError):
    """Active identity, provider, occupancy or heavy status cannot be established: fail closed."""


class ReservationConflict(SlotError):
    pass


class LockUnavailable(SlotError):
    """Could not take the write lock. Nothing was changed; callers must keep any existing reservation."""


# ---------------------------------------------------------------- plan

def canonical_path(path):
    """The single identity used for a host's worktree in plans, the store and observations."""
    return os.path.realpath(path)


def _norm_rel(path):
    return os.path.normpath(path).strip("/")


def _number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PlanError("budget.%s must be a finite number" % name)
    if not low <= value <= high:
        raise PlanError("budget.%s must be within %s..%s" % (name, low, high))
    return value


def validate_plan(plan, *, providers, profile, omp_config):
    """Return the normalised plan or raise PlanError. Every selector must be exactly the approved role pin."""
    if not isinstance(plan, dict) or set(plan) != PLAN_KEYS:
        raise PlanError("plan keys must be exactly %s" % sorted(PLAN_KEYS))
    if plan["schema_version"] != SCHEMA_VERSION:
        raise PlanError("unsupported plan schema_version")
    for key in ("task_id", "parent_dispatch"):
        if not isinstance(plan[key], str) or not _ID.match(plan[key]):
            raise PlanError("%s must match %s" % (key, _ID.pattern))
    if plan["host"] != HOST:
        raise PlanError("host must be %r: remote Orca servers are not enumerated by this pilot" % HOST)
    tools = plan["parent_tools"]
    if (not isinstance(tools, list) or not tools or len(set(tools)) != len(tools)
            or any(t not in PARENT_TOOLS for t in tools)):
        raise PlanError("parent_tools must be a non-empty unique subset of %s" % list(PARENT_TOOLS))
    if plan["children"] and "task" not in tools:
        raise PlanError("a plan with children needs the task tool in parent_tools")
    if not plan["children"] and "task" in tools:
        raise PlanError("default-zero plans must not expose the task tool")
    if not isinstance(plan["worktree"], str) or not os.path.isabs(plan["worktree"]) or "\0" in plan["worktree"]:
        raise PlanError("worktree must be an absolute path")
    plan["worktree"] = canonical_path(plan["worktree"])   # one canonical identity per worktree: symlinks and `..` resolved
    if not isinstance(plan["heavy"], bool):
        raise PlanError("heavy must be a boolean")
    children = plan["children"]
    if not isinstance(children, list):
        raise PlanError("children must be a list")
    if len(children) > MAX_CHILDREN:
        raise PlanError("%d children exceed the cap of %d" % (len(children), MAX_CHILDREN))

    roles = omp_config.get("modelRoles") or {}
    allowed = set(profile.get("providers_allowed") or [])
    capabilities = providers.get("providers") or {}

    def pinned(member, expected_role, where):
        """Exact approved pin for the member's role: one selector, allowed provider, known vendor."""
        if not isinstance(member, dict):
            raise PlanError("%s must be an object" % where)
        role, selector = member.get("role"), member.get("selector")
        if expected_role == PARENT_ROLE:
            permitted = (PARENT_ROLE,)
        else:
            permitted = (WRITER_ROLE,) if "write" in member else CHILD_ROLES
        if role not in permitted:
            raise PlanError("%s role %r is not permitted (allowed: %s)" % (where, role, "/".join(permitted)))
        if not isinstance(selector, str) or not _SELECTOR.match(selector):
            raise PlanError("%s selector must be one provider/model[:level]" % where)
        route = selectors_of(roles.get(role))
        if not route or selector != route[0]:
            raise PlanError("%s selector %s is not the approved pin for role %s" % (where, selector, role))
        provider = provider_of(selector)
        if provider not in allowed or provider not in capabilities:
            raise PlanError("%s provider %s is not allowed by profile/policy" % (where, provider))
        if role not in (capabilities[provider].get("allowed_roles") or []):
            raise PlanError("%s provider %s does not allow role %s" % (where, provider, role))
        return provider

    parent = plan["parent"]
    if not isinstance(parent, dict) or set(parent) != {"role", "selector"}:
        raise PlanError("parent must be exactly {role, selector}")
    pinned(parent, PARENT_ROLE, "parent")

    seen_ids, agent_pin, writers = set(), {}, {}
    for index, child in enumerate(children):
        where = "children[%d]" % index
        if not isinstance(child, dict) or set(child) not in (CHILD_KEYS, CHILD_KEYS | {"write"}):
            raise PlanError("%s must be exactly {id, agent, role, selector, scope[, write]}" % where)
        if not isinstance(child["id"], str) or not _ID.match(child["id"]) or child["id"] in seen_ids:
            raise PlanError("%s id is invalid or duplicated" % where)
        seen_ids.add(child["id"])
        if not isinstance(child["agent"], str) or not _AGENT.match(child["agent"]):
            raise PlanError("%s agent must match %s" % (where, _AGENT.pattern))
        if agent_pin.setdefault(child["agent"], child["selector"]) != child["selector"]:
            raise PlanError("agent %s is pinned to two different selectors" % child["agent"])
        pinned(child, "child", where)
        scope = child["scope"]
        if (not isinstance(scope, list) or not 1 <= len(scope) <= 8 or not all(
                isinstance(s, str) and _SCOPE.match(s) and not s.startswith("/") and ".." not in s.split("/")
                for s in scope)):
            raise PlanError("%s scope must be 1-8 relative fixture paths without '..'" % where)
        if "write" in child:
            write = child["write"]
            if (not isinstance(write, list) or not 1 <= len(write) <= 8 or not all(
                    isinstance(w, str) and _SCOPE.match(w) and not w.startswith("/") and ".." not in w.split("/")
                    and not {".git", ".omp"} & set(w.split("/")) and "." not in w.split("/") for w in write)):
                raise PlanError("%s write must be 1-8 relative paths without '..', '.', .git or .omp" % where)
            owned = [_norm_rel(w) for w in write]
            for other_id, other_paths in writers.items():
                for mine in owned:
                    for theirs in other_paths:
                        if mine == theirs or mine.startswith(theirs + "/") or theirs.startswith(mine + "/"):
                            raise PlanError("write scopes of %s and %s overlap (%s vs %s): overlapping writes are refused" % (
                                child["id"], other_id, mine, theirs))
            writers[child["id"]] = owned

    budget = plan["budget"]
    if not isinstance(budget, dict) or set(budget) != BUDGET_KEYS:
        raise PlanError("budget keys must be exactly %s" % sorted(BUDGET_KEYS))
    _number(budget["max_cost_usd"], "max_cost_usd", 0.01, 10)
    _number(budget["overshoot_usd"], "overshoot_usd", 0, 10)
    _number(budget["max_requests_per_child"], "max_requests_per_child", 1, 100)
    _number(budget["max_runtime_ms_per_child"], "max_runtime_ms_per_child", 1000, 900000)
    _number(budget["max_parent_time_s"], "max_parent_time_s", 10, 3600)
    return plan


def plan_hash(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan_members(plan):
    """[(member_id, kind, role, selector, provider, agent)] with the parent first."""
    rows = [("parent", "parent", plan["parent"]["role"], plan["parent"]["selector"],
             provider_of(plan["parent"]["selector"]), None)]
    for child in plan["children"]:
        rows.append((child["id"], "child", child["role"], child["selector"], provider_of(child["selector"]),
                     child["agent"]))
    return rows


def worst_case_usd(plan):
    return float(plan["budget"]["max_cost_usd"]) + float(plan["budget"]["overshoot_usd"])


# ---------------------------------------------------------------- store

_DDL = """
CREATE TABLE IF NOT EXISTS reservations(
  id TEXT PRIMARY KEY, cohort_key TEXT NOT NULL, task_id TEXT NOT NULL, worktree TEXT NOT NULL,
  parent_dispatch TEXT NOT NULL, host TEXT NOT NULL, plan_hash TEXT NOT NULL, plan_json TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('reserved','settled','reconcile')),
  heavy INTEGER NOT NULL, worst_case_usd REAL NOT NULL, actual_usd REAL, charged_usd REAL,
  producer_json TEXT, token_hash TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_cohort ON reservations(cohort_key) WHERE state != 'settled';
CREATE UNIQUE INDEX IF NOT EXISTS one_open_dispatch ON reservations(parent_dispatch) WHERE state != 'settled';
CREATE UNIQUE INDEX IF NOT EXISTS one_open_writer ON reservations(host, worktree) WHERE state != 'settled';
CREATE TABLE IF NOT EXISTS members(
  reservation_id TEXT NOT NULL REFERENCES reservations(id), member_id TEXT NOT NULL, kind TEXT NOT NULL,
  role TEXT NOT NULL, selector TEXT NOT NULL, provider TEXT NOT NULL, agent TEXT,
  state TEXT NOT NULL CHECK(state IN ('reserved','settled')), PRIMARY KEY(reservation_id, member_id));
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, reservation_id TEXT NOT NULL, ts REAL NOT NULL, kind TEXT NOT NULL,
  detail_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS writer_leases(
  id TEXT PRIMARY KEY, host TEXT NOT NULL, worktree TEXT NOT NULL, task_id TEXT NOT NULL, parent_dispatch TEXT NOT NULL,
  owner TEXT NOT NULL CHECK(owner IN ('task','reservation')), reservation_id TEXT, token_hash TEXT NOT NULL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, runner_json TEXT, helpers_json TEXT NOT NULL DEFAULT '[]');
CREATE UNIQUE INDEX IF NOT EXISTS one_writer_lease ON writer_leases(host, worktree);
"""


def db_path():
    return os.environ.get("OMP_SLOTS_DB") or os.path.join(os.path.expanduser("~"), ".conductor", "omp-slots.sqlite")


def _columns(conn, table):
    return {row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)}


def _is_amount(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _split_legacy_charge(conn):
    """Stores before version 3 had one spend column: `actual_usd` held the conservative CHARGE (the reserved worst case unless
    a caller named a number), because no authoritative billing evidence was ever recorded. The vetted mapping is therefore:
    a settled row's `charged_usd` is its old `actual_usd` (its debit is preserved exactly; a missing legacy value is charged
    at the row's worst case, never zero) and `actual_usd` becomes NULL; an unsettled row has neither. A value that is not a
    finite non-negative number cannot be mapped, so the whole migration is refused and rolled back."""
    conn.execute("ALTER TABLE reservations ADD COLUMN charged_usd REAL")
    for row in conn.execute("SELECT id, state, worst_case_usd, actual_usd FROM reservations").fetchall():
        charged = None
        if row["state"] == "settled":
            legacy = row["worst_case_usd"] if row["actual_usd"] is None else row["actual_usd"]
            if not _is_amount(legacy):
                raise SlotError("legacy reservation %s has an unusable recorded charge %r: refusing to migrate the store" % (
                    row["id"], legacy))
            charged = float(legacy)
        conn.execute("UPDATE reservations SET charged_usd=?, actual_usd=NULL WHERE id=?", (charged, row["id"]))


def _migrate(conn):
    """Create the store (version 0) or upgrade a version 1 or 2 store in place, atomically. Every statement is idempotent, so
    a concurrent connection that migrated first changes nothing, and a store already at the current version is never
    touched (the legacy charge mapping can only run once). A version 1 store's open reservations each already own their
    worktree through `one_open_writer`; the upgrade records that ownership as a reservation-owned writer lease, so a
    migrated store holds exactly the invariant a fresh one does. A version 2 task lease carries no runner identity, so it
    migrates with none and is never recoverable on a guess."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, STORE_VERSION):
            raise SlotError("slot store has unsupported user_version %s" % version)
        if version != STORE_VERSION:
            for statement in [s for s in _DDL.split(";") if s.strip()]:
                conn.execute(statement)
            if version in (1, 2):
                if "charged_usd" not in _columns(conn, "reservations"):
                    _split_legacy_charge(conn)
                for column, ddl in (("runner_json", "TEXT"), ("helpers_json", "TEXT NOT NULL DEFAULT '[]'")):
                    if column not in _columns(conn, "writer_leases"):
                        conn.execute("ALTER TABLE writer_leases ADD COLUMN %s %s" % (column, ddl))
            if version == 1:
                now = time.time()
                for row in conn.execute("SELECT id, host, worktree, task_id, parent_dispatch, token_hash FROM reservations "
                                        "WHERE state != 'settled'").fetchall():
                    conn.execute("INSERT INTO writer_leases(id, host, worktree, task_id, parent_dispatch, owner, reservation_id, "
                                 "token_hash, created_at, updated_at) VALUES(?,?,?,?,?,'reservation',?,?,?,?)",
                                 ("wl_" + secrets.token_hex(8), row["host"], row["worktree"], row["task_id"],
                                  row["parent_dispatch"], row["id"], row["token_hash"], now, now))
            conn.execute("PRAGMA user_version=%d" % STORE_VERSION)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def connect(path=None, busy_ms=30000):
    path = path or db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fresh = not os.path.exists(path)
    conn = sqlite3.connect(path, timeout=busy_ms / 1000.0, isolation_level=None)
    if fresh:
        os.chmod(path, 0o600)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=%d" % int(busy_ms))
        conn.execute("PRAGMA foreign_keys=ON")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, STORE_VERSION):
            raise SlotError("slot store has unsupported user_version %s" % version)
        if version != STORE_VERSION:
            _migrate(conn)
    except sqlite3.OperationalError as exc:
        conn.close()
        raise LockUnavailable("slot store unavailable: %s" % exc)
    return conn


class _Tx:
    """BEGIN IMMEDIATE ... COMMIT/ROLLBACK. A lock timeout leaves the store untouched and raises LockUnavailable."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        try:
            self.conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise LockUnavailable("cannot take the slot-store write lock: %s" % exc)
        return self.conn

    def __exit__(self, kind, exc, tb):
        self.conn.execute("ROLLBACK" if kind else "COMMIT")
        return False


def _event(conn, rid, kind, detail, now):
    conn.execute("INSERT INTO events(reservation_id, ts, kind, detail_json) VALUES(?,?,?,?)",
                 (rid, now, kind, json.dumps(detail, sort_keys=True)))


def cohort_key(plan):
    return "%s|%s|%s" % (plan["host"], plan["task_id"], plan["worktree"])


def open_members(conn):
    """Members of unsettled reservations (reserved or awaiting reconcile) with their cohort. Refuses a malformed store."""
    check_persisted(conn)
    return [dict(r) for r in conn.execute(
        "SELECT m.*, r.parent_dispatch, r.worktree, r.host, r.heavy, r.state AS reservation_state "
        "FROM members m JOIN reservations r ON r.id=m.reservation_id WHERE r.state != 'settled' AND m.state != 'settled'")]


def leased_rows(conn):
    """Open lease members in the same row shape the observers produce (identity = reservation/member)."""
    return [{"identity": "lease:%s/%s" % (m["reservation_id"], m["member_id"]), "source": "lease",
             "provider": m["provider"], "selector": m["selector"], "host": m["host"],
             "dispatch": None, "worktree": m["worktree"]}
            for m in open_members(conn)]


def _count_cap(limits, key):
    """Explicit non-negative integer count cap; 0 means no software count cap. Anything else fails closed."""
    value = limits.get(key) if isinstance(limits, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PlanError("limits.%s must be an integer >= 0 (0 = no software count cap)" % key)
    return value


_STATES = frozenset(("reserved", "settled", "reconcile"))
_TOKEN_HASH = re.compile(r"^[0-9a-f]{64}$")


def validate_reservation(conn, row):
    """An unsettled reservation must still be exactly what this code wrote: row columns, plan, producer binding and every
    member (kind, role, exact selector, provider, agent, state) must agree, or its occupancy cannot be trusted.
    Raises OccupancyUnknown; callers keep the reservation untouched."""
    def bad(why):
        raise OccupancyUnknown("persisted reservation %s is malformed: %s" % (row["id"], why))
    if row["state"] not in _STATES:
        bad("state %r" % row["state"])
    if row["host"] != HOST:
        bad("host %r" % row["host"])
    if not isinstance(row["worktree"], str) or not os.path.isabs(row["worktree"]) or row["worktree"] != canonical_path(row["worktree"]):
        bad("worktree %r is not a canonical absolute path" % row["worktree"])
    value = row["worst_case_usd"]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        bad("worst_case_usd %r is not a finite non-negative number" % (value,))
    if row["actual_usd"] is not None or row["charged_usd"] is not None:
        bad("an unsettled reservation records a charge (%r) or an actual (%r)" % (row["charged_usd"], row["actual_usd"]))
    if row["heavy"] not in (0, 1):
        bad("heavy %r" % row["heavy"])
    if not isinstance(row["token_hash"], str) or not _TOKEN_HASH.match(row["token_hash"]):
        bad("token_hash is not a sha256 digest")
    try:
        plan = json.loads(row["plan_json"])
    except (TypeError, ValueError):
        bad("plan_json is not JSON")
    if not isinstance(plan, dict) or set(plan) != PLAN_KEYS or plan_hash(plan) != row["plan_hash"]:
        bad("plan_json does not match its recorded hash/shape")
    try:
        expected = {(m[0], m[1], m[2], m[3], m[4], m[5], "reserved") for m in plan_members(plan)}
        planned_cost = worst_case_usd(plan)
        key = cohort_key(plan)
    except (KeyError, TypeError, ValueError, AttributeError):
        bad("plan_json has no usable members/budget")
    if plan["worktree"] != row["worktree"] or plan["parent_dispatch"] != row["parent_dispatch"] or plan["host"] != row["host"]:
        bad("plan_json disagrees with the indexed host/worktree/dispatch")
    if plan["task_id"] != row["task_id"] or key != row["cohort_key"]:
        bad("plan_json disagrees with the indexed task/cohort")
    if plan["heavy"] is not bool(row["heavy"]) or abs(planned_cost - row["worst_case_usd"]) > 1e-9:
        bad("heavy/worst-case spend disagrees with the plan")
    if row["producer_json"] is not None:
        try:
            producer = json.loads(row["producer_json"])
        except (TypeError, ValueError):
            bad("producer_json is not JSON")
        if (not isinstance(producer, dict) or set(producer) != {"pid", "start"} or isinstance(producer["pid"], bool)
                or not isinstance(producer["pid"], int) or not isinstance(producer["start"], str)):
            bad("producer_json is not exactly {pid, start}")
    stored = [tuple(m) for m in conn.execute(
        "SELECT member_id, kind, role, selector, provider, agent, state FROM members WHERE reservation_id=?", (row["id"],))]
    if len(stored) != len(expected) or set(stored) != expected:
        bad("member rows (kind/role/selector/provider/agent/state) do not match the plan")


def _runner_problem(runner):
    """Why `runner` is not a usable process identity {pid, start, pgid}, or None."""
    if (not isinstance(runner, dict) or set(runner) != {"pid", "start", "pgid"}
            or any(isinstance(runner[k], bool) or not isinstance(runner[k], int) or runner[k] <= 0 for k in ("pid", "pgid"))
            or not isinstance(runner["start"], str) or not runner["start"].strip()):
        return "a runner identity must be exactly {pid, start, pgid}"
    return None


def _helper_problem(helper):
    if (not isinstance(helper, dict) or set(helper) != {"pid", "start", "group"} or isinstance(helper["pid"], bool)
            or not isinstance(helper["pid"], int) or helper["pid"] <= 0 or not isinstance(helper["start"], str)
            or not helper["start"].strip() or not isinstance(helper["group"], bool)):
        return "a helper record must be exactly {pid, start, group}"
    return None


def _load_json(text, default=None):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def validate_leases(conn):
    """Writer ownership must still be exactly what this code wrote. Every lease names a canonical worktree, an owner kind
    and a sha256 token digest. A reservation-owned lease belongs to one open reservation of the same host/worktree/task/
    dispatch and carries that reservation's token digest (it is released in the transaction that settles it, so a settled
    owner means ownership leaked) and no runner/helpers. A task-owned lease names no reservation and carries either the
    runner identity {pid, start, pgid} that claimed it (none for a lease migrated from version 2) and a list of recorded
    helpers {pid, start, group}. Every open reservation has the lease that protects its worktree under the same task and
    dispatch. Raises OccupancyUnknown."""
    def bad(lease_id, why):
        raise OccupancyUnknown("persisted writer lease %s is malformed: %s" % (lease_id, why))
    open_rows = {r["id"]: r for r in conn.execute("SELECT * FROM reservations WHERE state != 'settled'")}
    covered = set()
    for lease in conn.execute("SELECT * FROM writer_leases").fetchall():
        lid = lease["id"]
        if lease["host"] != HOST:
            bad(lid, "host %r" % lease["host"])
        if not isinstance(lease["worktree"], str) or not os.path.isabs(lease["worktree"]) or lease["worktree"] != canonical_path(lease["worktree"]):
            bad(lid, "worktree %r is not a canonical absolute path" % lease["worktree"])
        for column in ("task_id", "parent_dispatch"):
            if not isinstance(lease[column], str) or not _ID.match(lease[column]):
                bad(lid, "%s %r" % (column, lease[column]))
        if not isinstance(lease["token_hash"], str) or not _TOKEN_HASH.match(lease["token_hash"]):
            bad(lid, "token_hash is not a sha256 digest")
        for column in ("created_at", "updated_at"):
            if isinstance(lease[column], bool) or not isinstance(lease[column], (int, float)) or not math.isfinite(lease[column]):
                bad(lid, "%s is not a finite number" % column)
        runner = None if lease["runner_json"] is None else _load_json(lease["runner_json"], "unparseable")
        helpers = _load_json(lease["helpers_json"], "unparseable")
        if not isinstance(helpers, list) or any(_helper_problem(h) for h in helpers):
            bad(lid, "helpers_json is not a list of {pid, start, group} records")
        if lease["owner"] == "reservation":
            owner = open_rows.get(lease["reservation_id"])
            if owner is None:
                bad(lid, "reservation %r is absent or settled" % (lease["reservation_id"],))
            if (owner["host"], owner["worktree"], owner["task_id"], owner["parent_dispatch"]) != (
                    lease["host"], lease["worktree"], lease["task_id"], lease["parent_dispatch"]):
                bad(lid, "disagrees with its reservation's host/worktree/task/dispatch")
            if owner["token_hash"] != lease["token_hash"]:
                bad(lid, "token digest disagrees with its reservation")
            if runner is not None or helpers:
                bad(lid, "a reservation-owned lease records no runner or helpers")
        elif lease["owner"] == "task":
            if lease["reservation_id"] is not None:
                bad(lid, "a task-owned lease must name no reservation")
            if runner is not None and _runner_problem(runner):
                bad(lid, "runner_json: " + _runner_problem(runner))
        else:
            bad(lid, "owner %r" % (lease["owner"],))
        covered.add((lease["host"], lease["worktree"], lease["task_id"], lease["parent_dispatch"], lease["owner"], lease["reservation_id"]))
    for rid, row in open_rows.items():
        base = (row["host"], row["worktree"], row["task_id"], row["parent_dispatch"])
        if base + ("reservation", rid) not in covered and base + ("task", None) not in covered:
            raise OccupancyUnknown("open reservation %s has no writer lease protecting its worktree" % rid)


def check_persisted(conn):
    """Every unsettled row must still have the shape this code wrote: otherwise capacity cannot be trusted. Every path that
    reads or changes reservation, lease or occupancy state runs this first."""
    for row in conn.execute("SELECT * FROM reservations WHERE state != 'settled'").fetchall():
        validate_reservation(conn, row)
    validate_leases(conn)


def writer_leases(conn):
    """Every held writer lease with its runner and recorded helpers (never the token digest). Refuses a malformed store."""
    check_persisted(conn)
    out = []
    for lease in conn.execute("SELECT * FROM writer_leases ORDER BY created_at, id"):
        row = {k: lease[k] for k in ("id", "host", "worktree", "task_id", "parent_dispatch", "owner", "reservation_id", "created_at")}
        row["runner"] = None if lease["runner_json"] is None else json.loads(lease["runner_json"])
        row["helpers"] = json.loads(lease["helpers_json"])
        out.append(row)
    return out


def reservation_accounts(conn):
    """Every reservation with its worst case, conservative charge and verified actual, validated: a settled row must carry a
    finite non-negative charge, an actual that is null or a finite non-negative number, and no actual that differs from its
    charge. `actual_usd` is null unless authoritative billing evidence was settled; `charged_usd` is what the pool debits."""
    rows = []
    for row in conn.execute("SELECT id, task_id, parent_dispatch, state, heavy, worst_case_usd, actual_usd, charged_usd "
                            "FROM reservations ORDER BY created_at"):
        row = dict(row)
        problem = None
        if row["state"] == "settled":
            if not _is_amount(row["charged_usd"]):
                problem = "charged_usd %r is not a finite non-negative number" % (row["charged_usd"],)
            elif row["actual_usd"] is not None and (not _is_amount(row["actual_usd"]) or abs(row["actual_usd"] - row["charged_usd"]) > 1e-9):
                problem = "actual_usd %r is not a verified amount equal to the charge %r" % (row["actual_usd"], row["charged_usd"])
        elif row["actual_usd"] is not None or row["charged_usd"] is not None:
            problem = "an unsettled reservation records a charge or an actual"
        if problem:
            raise OccupancyUnknown("persisted reservation %s is malformed: %s" % (row["id"], problem))
        rows.append(row)
    return rows


def _insert_lease(conn, plan_like, owner, reservation_id, token_hash, now, runner=None):
    lease_id = "wl_" + secrets.token_hex(8)
    conn.execute("INSERT INTO writer_leases(id, host, worktree, task_id, parent_dispatch, owner, reservation_id, token_hash, "
                 "created_at, updated_at, runner_json, helpers_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,'[]')",
                 (lease_id, plan_like["host"], plan_like["worktree"], plan_like["task_id"], plan_like["parent_dispatch"],
                  owner, reservation_id, token_hash, now, now, None if runner is None else json.dumps(runner, sort_keys=True)))
    return lease_id


def _worktree_holder(conn, host, worktree):
    """Who already owns this worktree: an open reservation or a writer lease, else None."""
    row = conn.execute("SELECT id, task_id FROM reservations WHERE state != 'settled' AND host=? AND worktree=?",
                       (host, worktree)).fetchone()
    if row:
        return "open reservation %s of task %s" % (row["id"], row["task_id"])
    row = conn.execute("SELECT id, task_id FROM writer_leases WHERE host=? AND worktree=?", (host, worktree)).fetchone()
    return "writer lease %s of task %s" % (row["id"], row["task_id"]) if row else None


def current_runner():
    """The identity of this very process: pid, start time (as `ps` reports it) and process group."""
    start = process_start(os.getpid())
    if start is None:
        raise SlotError("cannot establish this runner's identity")
    return {"pid": os.getpid(), "start": start, "pgid": os.getpgrp()}


def claim_writer(conn, task_id, worktree, parent_dispatch, *, host=HOST, now=None, runner=None):
    """Claim a worktree for a whole task: every producer phase AND the parent's integration/Git/test hook between phases.
    Writer ownership is separate from provider/budget/member settlement: a phase settling releases its members and
    spend but not this lease. Atomic with every other claim and reservation (one write transaction). The lease persists the
    claiming runner's identity (`runner`, default this process) so recovery can prove that specific runner is gone.
    Returns {"lease_id", "token"}; the token is held only by the claiming task runner and is required to reserve under the
    lease and to record helpers."""
    now = time.time() if now is None else now
    if not isinstance(worktree, str) or worktree != canonical_path(worktree):
        raise PlanError("worktree must be the canonical (realpath) identity")
    for name, value in (("task_id", task_id), ("parent_dispatch", parent_dispatch)):
        if not isinstance(value, str) or not _ID.match(value):
            raise PlanError("%s %r is not a valid identifier" % (name, value))
    runner = current_runner() if runner is None else runner
    if _runner_problem(runner):
        raise PlanError(_runner_problem(runner))
    with _Tx(conn):
        check_persisted(conn)
        holder = _worktree_holder(conn, host, worktree)
        if holder:
            raise ReservationConflict("worktree %s is already owned by %s" % (worktree, holder))
        token = secrets.token_hex(16)
        lease_id = _insert_lease(conn, {"host": host, "worktree": worktree, "task_id": task_id,
                                        "parent_dispatch": parent_dispatch}, "task", None,
                                 hashlib.sha256(token.encode()).hexdigest(), now, runner)
        _event(conn, "lease:" + lease_id, "writer_claimed", {"task_id": task_id, "worktree": worktree, "runner": runner}, now)
        return {"lease_id": lease_id, "token": token}


def _held_task_lease(conn, lease_id, token):
    """The task-owned lease `lease_id`, with `token` (when given) proven to be its holder's. None when absent or not
    task-owned (the reason is the second element)."""
    lease = conn.execute("SELECT * FROM writer_leases WHERE id=?", (lease_id,)).fetchone()
    if lease is None:
        return None, "no such lease"
    if lease["owner"] != "task":
        return None, "a reservation-owned lease is released by settling its reservation"
    if token is not None and (not isinstance(token, str) or hashlib.sha256(token.encode()).hexdigest() != lease["token_hash"]):
        raise ReservationConflict("token does not match writer lease %s" % lease_id)
    return lease, None


def record_helper(conn, lease_id, token, helper, now=None):
    """Persist a helper the task runner started (or observed still running) under its lease, so recovery can prove it is
    gone. Only the lease holder (token) may record; a duplicate pid/start is not added twice."""
    now = time.time() if now is None else now
    if _helper_problem(helper):
        raise PlanError(_helper_problem(helper))
    with _Tx(conn):
        check_persisted(conn)
        if token is None:
            raise ReservationConflict("recording a helper needs the lease token")
        lease, why = _held_task_lease(conn, lease_id, token)
        if lease is None:
            raise ReservationConflict(why)
        helpers = json.loads(lease["helpers_json"])
        if not any((h["pid"], h["start"]) == (helper["pid"], helper["start"]) for h in helpers):
            helpers.append(helper)
            conn.execute("UPDATE writer_leases SET helpers_json=?, updated_at=? WHERE id=?", (json.dumps(helpers, sort_keys=True), now, lease_id))
            _event(conn, "lease:" + lease_id, "writer_helper_recorded", helper, now)
        return True


# ---------------------------------------------------------------- process observation (read-only; never signals)

def group_empty(pgid):
    """True: no member of process group `pgid` remains. False: a member remains. None: it cannot be observed (never read as
    empty). Signal 0 only tests existence."""
    if isinstance(pgid, bool) or not isinstance(pgid, int) or pgid <= 1:
        return None
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return None
    return False


def _parse_lstart(text):
    try:
        return time.mktime(time.strptime(text.strip(), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return None


def process_table(timeout=15):
    """Every process as {pid, ppid, pgid, state, start, started, observer}: `start` is `ps`'s own start string (the same form
    `process_start` returns), `started` its epoch seconds (None when unparseable) and `observer` marks the `ps` this call
    ran. None when the table cannot be read or parsed: callers must treat that as unobservable, never as empty."""
    try:
        proc = subprocess.Popen(["ps", "-axo", "pid=,ppid=,pgid=,stat=,lstart="], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return None
    if proc.returncode:
        return None
    rows = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 4)
        try:
            pid, ppid, pgid = int(parts[0]), int(parts[1]), int(parts[2])
            start = parts[4].strip()
        except (ValueError, IndexError):
            return None
        rows.append({"pid": pid, "ppid": ppid, "pgid": pgid, "state": parts[3], "start": start,
                     "started": _parse_lstart(start), "observer": pid == proc.pid})
    return rows


def _helper_blockers(helpers, probe, group_probe):
    """Why a recorded helper may still be writing (empty list: every one is provably gone). A group helper is gone when its
    whole process group is empty; any other helper when that exact pid/start no longer exists."""
    blockers = []
    for helper in helpers:
        if helper["group"]:
            state = group_probe(helper["pid"])
            gone = state
        else:
            gone = producer_exited({"pid": helper["pid"], "start": helper["start"]}, probe)
        if gone is None:
            blockers.append("helper %s cannot be observed" % helper["pid"])
        elif not gone:
            blockers.append("helper %s is still running" % helper["pid"])
    return blockers


def _runner_group_members(runner, claimed_at, table):
    """(members, problem): live non-zombie processes in the dead runner's process group that started at or after the claim
    and are not this process, its ancestors or the `ps` that produced `table`. A start time that cannot be read is a problem
    (unobservable), never a pass."""
    if table is None:
        return None, "the process table cannot be observed"
    by_pid = {row["pid"]: row for row in table}
    mine, cursor = set(), os.getpid()
    while cursor in by_pid and cursor not in mine:
        mine.add(cursor)
        cursor = by_pid[cursor]["ppid"]
    mine.update(row["pid"] for row in table if row.get("observer"))
    members = []
    for row in table:
        if row["pgid"] != runner["pgid"] or row["pid"] in mine or row["state"].startswith("Z"):
            continue
        if row["started"] is None:
            return None, "process %s has an unreadable start time" % row["pid"]
        if row["started"] >= int(claimed_at):
            members.append(row["pid"])
    return members, None


def release_writer(conn, lease_id, token=None, *, now=None, probe=None, group_probe=None, table=None):
    """Release a task-owned lease -> {"released": bool, "reason"}. A refusal is never an error: ownership is kept whenever the
    store cannot prove nothing of the task can still write. Always required: no reservation of the worktree is open and every
    recorded helper is provably gone. With `token` the holder (the live runner, which has itself observed its integration
    hook) proves it claimed the lease. Without one this is the operator recovery path, which additionally needs proof about
    the specific runner that claimed it: its exact pid/start identity is gone (a lease with no recorded identity, an alive
    or undeterminable runner is refused), and no process started after the claim remains in the runner's process group.
    Nothing is inferred from a missing reservation, a callback's return, an error, a cancellation or elapsed time. Helpers
    that detach into another session or process group without being recorded cannot be observed: that is the cooperative
    boundary of this store, not an OS-wide guarantee."""
    now = time.time() if now is None else now
    probe = process_start if probe is None else probe
    group_probe = group_empty if group_probe is None else group_probe
    table = process_table if table is None else table
    with _Tx(conn):
        check_persisted(conn)
        lease, why = _held_task_lease(conn, lease_id, token)
        if lease is None:
            return {"released": False, "reason": why}
        holder = conn.execute("SELECT id FROM reservations WHERE state != 'settled' AND host=? AND worktree=?",
                              (lease["host"], lease["worktree"])).fetchone()
        if holder:
            return {"released": False, "reason": "reservation %s is still open: a producer may still be writing" % holder["id"]}
        blockers = _helper_blockers(json.loads(lease["helpers_json"]), probe, group_probe)
        if blockers:
            return {"released": False, "reason": "a recorded helper may still be writing: " + "; ".join(blockers)}
        if token is None:
            if lease["runner_json"] is None:
                return {"released": False, "reason": "the lease records no runner identity (a version 2 lease): it cannot be proven "
                                                     "orphaned, so only its holder's token releases it"}
            runner = json.loads(lease["runner_json"])
            gone = producer_exited(runner, probe)
            if gone is None:
                return {"released": False, "reason": "the runner's exit cannot be determined"}
            if not gone:
                return {"released": False, "reason": "the runner (pid %s) is still alive: it may be running an integration hook" % runner["pid"]}
            members, problem = _runner_group_members(runner, lease["created_at"], table())
            if problem:
                return {"released": False, "reason": "the runner's process group cannot be cleared: " + problem}
            if members:
                return {"released": False, "reason": "process(es) %s started after the claim are still in the runner's process "
                                                     "group %d: they may be its helpers" % (members, runner["pgid"])}
        conn.execute("DELETE FROM writer_leases WHERE id=?", (lease_id,))
        _event(conn, "lease:" + lease_id, "writer_released", {"task_id": lease["task_id"], "by": "token" if token else "operator"}, now)
        return {"released": True, "reason": None}


def reserve(conn, plan, *, limits, observe, pool_usd, external_heavy=None, now=None, writer_token=None):
    """Atomically admit the whole cohort or raise. `observe()` -> {"rows": occupying external workloads, "meta": {...}}
    or raises OccupancyUnknown; it runs inside the write lock so cooperative claimants cannot interleave. Writer ownership
    of the worktree is checked in the same transaction: with `writer_token` (from `claim_writer`, held by a phased task
    runner) the task's own lease is reused and never conflicts with itself; without one this reservation takes a
    reservation-owned lease that is released together with it, and any other lease or reservation is a conflict."""
    now = time.time() if now is None else now
    members = plan_members(plan)
    digest = plan_hash(plan)
    key = cohort_key(plan)
    total_cap = _count_cap(limits, "max_workers_total")
    provider_cap = _count_cap(limits, "max_workers_per_provider")
    heavy_cap = int(limits.get("max_heavy_jobs", DEFAULT_MAX_HEAVY))
    if not isinstance(pool_usd, (int, float)) or isinstance(pool_usd, bool) or not math.isfinite(pool_usd) or pool_usd <= 0:
        raise OccupancyUnknown("no shared budget pool is configured; positive fan-out stays off")
    if len(plan["children"]) > MAX_CHILDREN:
        raise PlanError("%d children exceed the cap of %d" % (len(plan["children"]), MAX_CHILDREN))
    if not isinstance(plan["worktree"], str) or plan["worktree"] != canonical_path(plan["worktree"]):
        raise PlanError("worktree must be the canonical (realpath) identity")
    with _Tx(conn):
        check_persisted(conn)
        existing = conn.execute("SELECT * FROM reservations WHERE cohort_key=? AND state != 'settled'", (key,)).fetchone()
        if existing:
            if existing["plan_hash"] != digest or existing["parent_dispatch"] != plan["parent_dispatch"]:
                raise ReservationConflict("cohort %s is already reserved with a different plan" % key)
            return {"reservation_id": existing["id"], "reused": True, "state": existing["state"]}
        clash = conn.execute("SELECT id FROM reservations WHERE state != 'settled' AND "
                             "(parent_dispatch=? OR (host=? AND worktree=?))",
                             (plan["parent_dispatch"], plan["host"], plan["worktree"])).fetchone()
        if clash:
            raise ReservationConflict("dispatch or writer worktree already has open reservation %s" % clash["id"])
        lease = conn.execute("SELECT * FROM writer_leases WHERE host=? AND worktree=?", (plan["host"], plan["worktree"])).fetchone()
        if writer_token is not None:
            if (lease is None or lease["owner"] != "task" or not isinstance(writer_token, str)
                    or hashlib.sha256(writer_token.encode()).hexdigest() != lease["token_hash"]):
                raise ReservationConflict("writer token does not own worktree %s" % plan["worktree"])
            if lease["task_id"] != plan["task_id"] or lease["parent_dispatch"] != plan["parent_dispatch"]:
                raise ReservationConflict("writer lease %s belongs to task %s, not %s" % (lease["id"], lease["task_id"], plan["task_id"]))
        elif lease is not None:
            raise ReservationConflict("worktree %s is already owned by writer lease %s of task %s" % (
                plan["worktree"], lease["id"], lease["task_id"]))

        leases = leased_rows(conn)
        # Native producers and the Orca actors that enclose them are distinct participants: both are counted, each against
        # its own provider. No Orca field binds a worker row to a process/session, so no trusted identity can merge them.
        external, outer = [], None
        observed = observe()
        seen_identity = set()
        for row in observed["rows"]:
            if row.get("identity") in seen_identity:
                raise OccupancyUnknown("observed identity %s appears twice" % row.get("identity"))
            seen_identity.add(row.get("identity"))
            dispatch = row.get("dispatch")
            row_host = row.get("host", plan["host"])
            row_tree = canonical_path(row["worktree"]) if isinstance(row.get("worktree"), str) else None
            if dispatch == plan["parent_dispatch"]:
                if row_tree != plan["worktree"] or row_host != plan["host"]:
                    raise OccupancyUnknown("enclosing actor %s is in workspace %s on %s, not the reserved %s on %s" % (
                        dispatch, row_tree, row_host, plan["worktree"], plan["host"]))
                outer = row                         # counted below, in addition to the native producer
            elif row_tree == plan["worktree"] and row_host == plan["host"]:
                raise ReservationConflict("another live workload %s already uses worktree %s" % (
                    row.get("identity"), plan["worktree"]))
            external.append(dict(row, worktree=row_tree))
        occupied = [r for r in leases + external if r.get("host", plan["host"]) == plan["host"]]
        occupancy = {"occupied": len(occupied),
                     "by_provider": {p: sum(1 for r in occupied if r["provider"] == p) for p in sorted({r["provider"] for r in occupied})},
                     "live_terminals": sum(1 for r in occupied if (r.get("seat") or {}).get("terminal_live")),
                     "reserved_seats": sum(1 for r in occupied if (r.get("seat") or {}).get("reserved")),
                     "counted_against": {"max_workers_total": total_cap or "off", "max_workers_per_provider": provider_cap or "off"}}
        total = len(occupied) + len(members)
        if total_cap and total > total_cap:
            raise CapacityDenied("host %s capacity: %d + %d requested > %d" % (
                plan["host"], len(occupied), len(members), total_cap))
        for provider in sorted({m[4] for m in members}):
            have = sum(1 for r in occupied if r["provider"] == provider)
            want = sum(1 for m in members if m[4] == provider)
            if provider_cap and have + want > provider_cap:
                raise CapacityDenied("provider %s capacity: %d + %d requested > %d" % (provider, have, want, provider_cap))
        if plan["heavy"]:
            if external_heavy is None or isinstance(external_heavy, bool) or not isinstance(external_heavy, int) or external_heavy < 0:
                raise OccupancyUnknown("external heavy-job occupancy is unknown; supply an authoritative count")
            used = external_heavy + sum(1 for r in conn.execute(
                "SELECT 1 FROM reservations WHERE state != 'settled' AND heavy=1"))
            if used + 1 > heavy_cap:
                raise CapacityDenied("heavy slots: %d in use, cap %d" % (used, heavy_cap))
        # The pool bounds concurrently committed worst-case spend (reserved + awaiting reconciliation). Settled
        # spend is recorded per reservation for the policy owner's period budget; it is not re-deducted here.
        committed = sum(r[0] for r in conn.execute("SELECT worst_case_usd FROM reservations WHERE state != 'settled'"))
        want_usd = worst_case_usd(plan)
        if committed + want_usd > float(pool_usd) + 1e-9:
            raise CapacityDenied("shared budget: %.4f committed + %.4f requested > pool %.4f USD" % (
                committed, want_usd, pool_usd))
        rid = "res_" + secrets.token_hex(8)
        token = secrets.token_hex(16)
        conn.execute("INSERT INTO reservations(id,cohort_key,task_id,worktree,parent_dispatch,host,plan_hash,plan_json,"
                     "state,heavy,worst_case_usd,token_hash,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,'reserved',?,?,?,?,?)",
                     (rid, key, plan["task_id"], plan["worktree"], plan["parent_dispatch"], plan["host"], digest,
                      json.dumps(plan, sort_keys=True), int(plan["heavy"]), want_usd,
                      hashlib.sha256(token.encode()).hexdigest(), now, now))
        for member_id, kind, role, selector, provider, agent in members:
            conn.execute("INSERT INTO members VALUES(?,?,?,?,?,?,?,'reserved')",
                         (rid, member_id, kind, role, selector, provider, agent))
        if writer_token is None:
            _insert_lease(conn, plan, "reservation", rid, hashlib.sha256(token.encode()).hexdigest(), now)
        topology = {"native_producer": "counted as member 'parent'",
                    "enclosing_actor": None if outer is None else {k: outer.get(k) for k in ("identity", "dispatch", "run", "provider", "worktree")},
                    "boundary": "outer Orca actor spend is outside --max-cost and outside the pool"}
        _event(conn, rid, "reserved", {"members": [m[0] for m in members], "external": len(external),
                                       "observed": observed.get("meta"), "worst_case_usd": want_usd,
                                       "occupancy": occupancy, "topology": topology}, now)
        return {"reservation_id": rid, "reused": False, "state": "reserved", "token": token, "topology": topology,
                "occupancy": occupancy}


def record_producer(conn, rid, pid, start, now=None):
    """Bind the exact producer process (pid + start time) to the reservation; set once."""
    now = time.time() if now is None else now
    with _Tx(conn):
        row = conn.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        if not row or row["state"] == "settled":
            raise ReservationConflict("reservation %s is not open" % rid)
        check_persisted(conn)
        producer = {"pid": int(pid), "start": str(start)}
        if row["producer_json"] and json.loads(row["producer_json"]) != producer:
            raise ReservationConflict("reservation %s already bound to another producer" % rid)
        conn.execute("UPDATE reservations SET producer_json=?, updated_at=? WHERE id=?",
                     (json.dumps(producer), now, rid))
        _event(conn, rid, "producer_bound", producer, now)


def process_start(pid):
    """Process start time string, or None when the pid does not exist. Raises SlotError if `ps` itself fails."""
    try:
        result = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SlotError("cannot inspect process %s: %s" % (pid, exc))
    text = result.stdout.strip()
    if result.returncode == 1 and not text:
        return None
    if result.returncode:
        raise SlotError("cannot inspect process %s: %s" % (pid, result.stderr.strip()[:200]))
    return text or None


def producer_exited(producer, probe=process_start):
    """True only when the exact producer is provably gone; None when that cannot be decided."""
    try:
        start = probe(producer["pid"])
    except SlotError:
        return None
    return start is None or start != producer["start"]


def _base(selector):
    return selector.split(":", 1)[0]


def _billing_problems(evidence):
    """Settlement refuses malformed spend evidence. `actual_usd` must be absent/None or a finite non-negative number. It is
    an actual only with a `billing` record {status: "verified", source: <non-empty>, actual_usd: <same number>}; a record that
    is malformed, unverified, or disagrees with `actual_usd` keeps the reservation for reconciliation."""
    problems = []
    spend = evidence.get("actual_usd")
    if spend is not None and not _is_amount(spend):
        problems.append("actual_usd %r is not a finite non-negative number" % (spend,))
    if "billing" in evidence and evidence["billing"] is not None:
        billing = evidence["billing"]
        if (not isinstance(billing, dict) or set(billing) != {"status", "source", "actual_usd"} or billing["status"] != "verified"
                or not isinstance(billing["source"], str) or not billing["source"].strip()):
            problems.append("billing evidence must be exactly {status: 'verified', source, actual_usd}")
        elif not _is_amount(billing["actual_usd"]):
            problems.append("billing actual_usd %r is not a finite non-negative number" % (billing["actual_usd"],))
        elif not _is_amount(spend) or abs(billing["actual_usd"] - spend) > 1e-9:
            problems.append("billing actual_usd %r disagrees with the settlement's actual_usd %r" % (billing["actual_usd"], spend))
    return problems


def verify_settlement(plan, producer, evidence, probe=process_start):
    """-> list of problems (empty = every covered member is provably done). Never trusts a bare claim."""
    problems = []
    if not isinstance(evidence, dict):
        return ["no settlement evidence"]
    if not producer:
        problems.append("no producer was bound to the reservation")
    else:
        gone = producer_exited(producer, probe)
        if gone is None:
            problems.append("producer exit cannot be determined")
        elif not gone:
            problems.append("producer pid %s is still running" % producer["pid"])
    if evidence.get("group_empty") is not True:
        problems.append("producer process group is not provably empty (child or helper may still be live)")
    problems += _billing_problems(evidence)
    exit_info = evidence.get("producer_exit")
    if not isinstance(exit_info, dict) or isinstance(exit_info.get("code"), bool) or not isinstance(exit_info.get("code"), int):
        problems.append("producer exit status is missing")
    elif producer and exit_info.get("pid") != producer["pid"]:
        problems.append("producer exit evidence is for pid %s, not %s" % (exit_info.get("pid"), producer["pid"]))
    planned = {c["id"]: c for c in plan["children"]}
    spawned = evidence.get("spawned")
    results = evidence.get("children")
    if not isinstance(spawned, list) or not isinstance(results, dict):
        problems.append("spawn/result evidence is missing")
        return problems
    # A child without a result row is accepted only when the exact producer died abnormally (error/cancel/kill) and its
    # whole process group is provably empty: children run inside the producer, so nothing can outlive it.
    killed = (isinstance(exit_info, dict) and isinstance(exit_info.get("code"), int) and exit_info["code"] != 0
              and evidence.get("group_empty") is True)
    for child_id in results:
        if child_id not in spawned:
            problems.append("child %r produced a result without a guard spawn record" % child_id)
    parent_models = evidence.get("parent_models")
    pinned_parent = _base(plan["parent"]["selector"])
    never_ran = (parent_models == [] and not spawned and killed)   # died before any model turn; nothing to attribute
    if not never_ran and (not isinstance(parent_models, list) or not parent_models or set(parent_models) != {pinned_parent}):
        problems.append("parent ran %r, reserved %r" % (parent_models, pinned_parent))
    for child_id in spawned:
        if child_id not in planned:
            problems.append("unplanned child %r was spawned" % child_id)
            continue
        row = results.get(child_id)
        if not isinstance(row, dict) or isinstance(row.get("exit_code"), bool) or not isinstance(row.get("exit_code"), int):
            if not killed:
                problems.append("child %s has no terminal result row" % child_id)
            continue
        if row.get("agent") != planned[child_id]["agent"]:
            problems.append("child %s ran agent %r, reserved %r" % (child_id, row.get("agent"), planned[child_id]["agent"]))
        if row.get("resolved_model") != _base(planned[child_id]["selector"]):
            problems.append("child %s ran %r, reserved %r" % (child_id, row.get("resolved_model"),
                                                              _base(planned[child_id]["selector"])))
        if row.get("fallback"):
            problems.append("child %s used a fallback model" % child_id)
    if len(spawned) != len(set(spawned)):
        problems.append("a child id was spawned more than once")
    return problems


def settle(conn, rid, evidence, *, probe=process_start, now=None):
    """Idempotent. Releases every member only on corroborated settlement; otherwise keeps the lease as 'reconcile'."""
    now = time.time() if now is None else now
    with _Tx(conn):
        row = conn.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        if not row:
            raise ReservationConflict("unknown reservation %s" % rid)
        if row["state"] == "settled":
            return {"reservation_id": rid, "settled": True, "already": True, "problems": []}
        check_persisted(conn)
        plan = json.loads(row["plan_json"])
        producer = json.loads(row["producer_json"]) if row["producer_json"] else None
        problems = verify_settlement(plan, producer, evidence, probe)
        if problems:
            conn.execute("UPDATE reservations SET state='reconcile', updated_at=? WHERE id=?", (now, rid))
            _event(conn, rid, "reconcile_required", {"problems": problems}, now)
            return {"reservation_id": rid, "settled": False, "already": False, "problems": problems}
        billing = evidence.get("billing")
        claimed = evidence.get("actual_usd")
        # `actual_usd` is a billed amount and is recorded only with authoritative billing evidence that agrees with it
        # (verify_settlement rejected any inconsistent record). A bare number is an unverified claim: it is named in the event
        # but can neither become the actual nor lower the charge. Unknown spend is charged at the reserved worst case so the
        # shared pool never under-counts; a verified actual (including an explicit zero) is charged as billed.
        actual = float(billing["actual_usd"]) if isinstance(billing, dict) else None
        charged = actual if actual is not None else row["worst_case_usd"]
        conn.execute("UPDATE members SET state='settled' WHERE reservation_id=?", (rid,))
        conn.execute("UPDATE reservations SET state='settled', actual_usd=?, charged_usd=?, updated_at=? WHERE id=?",
                     (actual, charged, now, rid))
        conn.execute("DELETE FROM writer_leases WHERE reservation_id=? AND owner='reservation'", (rid,))
        detail = {"actual_usd": actual, "charged_usd": charged, "overshoot": charged > row["worst_case_usd"] + 1e-9,
                  "producer_exit": evidence.get("producer_exit"), "spawned": evidence.get("spawned")}
        if actual is None and _is_amount(claimed):
            detail["unverified_actual_claim"] = claimed
        _event(conn, rid, "settled", detail, now)
        return {"reservation_id": rid, "settled": True, "already": False, "problems": [], "charged_usd": charged, "actual_usd": actual}


def release_unstarted(conn, rid, token, now=None):
    """Release a reservation whose producer was never launched (Popen itself failed). Only the reserving caller
    holds the token, and only a reservation with no bound producer qualifies."""
    now = time.time() if now is None else now
    with _Tx(conn):
        row = conn.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        if not row:
            raise ReservationConflict("unknown reservation %s" % rid)
        if row["state"] == "settled":
            return False
        check_persisted(conn)
        if not isinstance(token, str) or hashlib.sha256(token.encode()).hexdigest() != row["token_hash"]:
            raise ReservationConflict("release token does not match reservation %s" % rid)
        if row["producer_json"]:
            raise ReservationConflict("reservation %s already has a producer; settle it with evidence" % rid)
        conn.execute("UPDATE members SET state='settled' WHERE reservation_id=?", (rid,))
        conn.execute("UPDATE reservations SET state='settled', actual_usd=NULL, charged_usd=0, updated_at=? WHERE id=?", (now, rid))
        conn.execute("DELETE FROM writer_leases WHERE reservation_id=? AND owner='reservation'", (rid,))
        _event(conn, rid, "released_unstarted", {}, now)
        return True


def mark_unsettled(conn, rid, reason, now=None):
    """Timeout / cancellation without proof: the lease stays and is flagged for reconciliation."""
    now = time.time() if now is None else now
    with _Tx(conn):
        row = conn.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        if not row or row["state"] == "settled":
            return False
        check_persisted(conn)
        conn.execute("UPDATE reservations SET state='reconcile', updated_at=? WHERE id=?", (now, rid))
        _event(conn, rid, "reconcile_required", {"problems": [reason]}, now)
        return True


def events(conn, rid):
    return [dict(r) for r in conn.execute("SELECT seq, ts, kind, detail_json FROM events WHERE reservation_id=? ORDER BY seq", (rid,))]


# ---------------------------------------------------------------- observation (read-only, source specific)

def _run_json(argv):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OccupancyUnknown("%s failed: %s" % (argv[0], exc))
    if result.returncode:
        raise OccupancyUnknown("%s failed: %s" % (" ".join(argv[:3]), (result.stderr or result.stdout).strip()[:200]))
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise OccupancyUnknown("%s returned invalid JSON: %s" % (argv[0], exc))


CORROBORATION_KEYS = frozenset(("dispatch", "selector", "incarnation", "source", "observed_at_ms"))


def corroboration_shape_problem(claim):
    """None when `claim` is a well-formed corroboration record, else why not."""
    if not isinstance(claim, dict) or set(claim) != CORROBORATION_KEYS:
        return "a corroboration must be exactly %s" % sorted(CORROBORATION_KEYS)
    for key in ("dispatch", "incarnation", "source"):
        if not isinstance(claim[key], str) or not claim[key].strip():
            return "corroboration %s must be a non-empty string" % key
    if not _ID.match(claim["dispatch"]):
        return "corroboration dispatch is not a dispatch id"
    if not isinstance(claim["selector"], str) or not _SELECTOR.match(claim["selector"]) or claim["selector"].startswith("@"):
        return "corroboration selector must be one exact provider/model[:level], never a role alias"
    at = claim["observed_at_ms"]
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return "corroboration observed_at_ms must be a finite number of milliseconds"
    return None


def _binding_problem(claim, dispatch, incarnation, now_ms):
    """Why a corroboration may not support a positive result for this worker row, or None."""
    problem = corroboration_shape_problem(claim)
    if problem:
        return problem
    if claim["dispatch"] != dispatch:
        return "corroboration is for dispatch %s, not %s" % (claim["dispatch"], dispatch)
    if not isinstance(incarnation, str) or not incarnation:
        return "the worker row carries no execution incarnation, so a corroboration cannot be bound to it"
    if claim["incarnation"] != incarnation:
        return "corroboration is for incarnation %s, the worker row is %s" % (claim["incarnation"], incarnation)
    age = now_ms - claim["observed_at_ms"]
    if age > FRESH_MS or -age > FUTURE_SKEW_MS:
        return "corroboration is stale or from the future (%d ms off)" % age
    return None


def classify_orca_worker(row, corroborated, now_ms=None):
    """-> ('occupying'|'settled', observed-row dict | None). Raises OccupancyUnknown rather than guessing.
    Three facts are tracked independently and none is inferred from another: the live terminal (liveness verdict), the
    reserved seat (terminal state, retained reason) and observed provider-request activity (Orca reports none; the UI
    activity string is carried as reported and never read as provider telemetry). A live terminal keeps its seat whether
    or not its dispatch settled and whatever its UI activity says: only an `exited` verdict, or a settled dispatch with
    Orca's own `released` terminal, clears occupancy. A mutable role alias (or an absent model) is never identity; a
    provider comes from the worker's exact live model or from a corroboration bound to this dispatch, its execution
    incarnation, a source and a fresh observation, for every live seat."""
    if not isinstance(row, dict) or not isinstance(row.get("dispatchId"), str):
        raise OccupancyUnknown("worker row has no dispatchId")
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    dispatch = row["dispatchId"]
    proj = row.get("projection") if isinstance(row.get("projection"), dict) else {}
    verdict = (proj.get("liveness") or {}).get("verdict")
    outcome = proj.get("outcome")
    activity = (proj.get("stage") or {}).get("activity")
    terminal = row.get("terminalState")
    stage = proj.get("stage") if isinstance(proj.get("stage"), dict) else {}
    dispatch_done = (stage.get("detail") == "settled" or stage.get("dispatch") in ("completed", "failed")
                     or row.get("dispatchStatus") in ("completed", "failed")) and outcome in SETTLED_OUTCOMES
    if verdict == "exited":
        return "settled", None
    if verdict == "live":
        pass
    elif verdict == "unverifiable" and dispatch_done and terminal == "released":
        return "settled", None             # the dispatch settled AND Orca independently released its terminal
    elif terminal == "active":
        pass
    else:
        raise OccupancyUnknown("worker %s has unverifiable liveness (%s), terminal %s and outcome %s" % (
            dispatch, verdict, terminal, outcome))
    live_model = (proj.get("provider") or {}).get("model")
    live_exact = isinstance(live_model, str) and bool(_SELECTOR.match(live_model)) and not live_model.startswith("@")
    incarnation = (row.get("resource") or {}).get("endpointIncarnation")
    claim = corroborated.get(dispatch)
    if claim is not None:
        problem = _binding_problem(claim, dispatch, incarnation, now_ms)
        if problem:
            raise OccupancyUnknown("live worker %s: %s" % (dispatch, problem))
        if live_exact and live_model.split(":", 1)[0] != claim["selector"].split(":", 1)[0]:
            raise OccupancyUnknown("live worker %s runs %s but the corroboration says %s" % (dispatch, live_model, claim["selector"]))
    if live_exact:
        selector = live_model
    elif claim is not None:
        selector = claim["selector"]
    elif isinstance(live_model, str) and live_model:
        raise OccupancyUnknown("live worker %s has model %r: a role alias is not proof of its provider; corroborate it with "
                               "a record bound to its dispatch, incarnation, source and freshness" % (dispatch, live_model))
    else:
        raise OccupancyUnknown("live worker %s has no resolvable model/provider; corroborate it with a bound record" % dispatch)
    workspace = (proj.get("workspace") or {}).get("id") or row.get("resource", {}).get("worktreeId") or ""
    reason = row.get("retainedReason")
    observed = {"identity": "orca:" + dispatch, "source": "orca", "dispatch": dispatch, "run": row.get("runId"),
                "provider": provider_of(selector), "selector": selector,
                "host": (proj.get("host") or {}).get("id") or "local",
                "worktree": workspace.split("::", 1)[1] if "::" in workspace else None,
                "seat": {"terminal_live": verdict == "live", "terminal_state": terminal,
                         "reserved": terminal in ("retained", "active"),
                         "retained_reason": reason if isinstance(reason, str) else None,
                         "dispatch_settled": bool(dispatch_done)},
                "provider_requests": {"observed": None, "ui_activity": activity if isinstance(activity, str) else None}}
    if claim is not None and not live_exact:
        observed["corroboration"] = {k: claim[k] for k in sorted(CORROBORATION_KEYS)}
    return "occupying", observed


FRESH_MS = 5 * 60 * 1000       # a live verdict older than this (or from the future) is not evidence
FUTURE_SKEW_MS = 60 * 1000


def _check_row(row, run_id, now_ms, seen):
    """Metadata every enumerated worker must carry: its Run, a unique dispatch, and (when live) a fresh observation."""
    dispatch = row.get("dispatchId") if isinstance(row, dict) else None
    if not isinstance(dispatch, str) or not dispatch:
        raise OccupancyUnknown("worker row has no dispatchId")
    if row.get("runId") != run_id:
        raise OccupancyUnknown("worker %s reports run %r while enumerating %s" % (dispatch, row.get("runId"), run_id))
    if dispatch in seen:
        raise OccupancyUnknown("dispatch %s was enumerated twice (duplicate or conflicting rows)" % dispatch)
    seen.add(dispatch)
    liveness = ((row.get("projection") or {}).get("liveness")) or {}
    if liveness.get("verdict") == "live":
        at = liveness.get("observedAt")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
            raise OccupancyUnknown("live worker %s has no observation timestamp" % dispatch)
        if now_ms - at > FRESH_MS or at - now_ms > FUTURE_SKEW_MS:
            raise OccupancyUnknown("live worker %s observation is stale or from the future (%d ms off)" % (dispatch, now_ms - at))
        status = ((row.get("projection") or {}).get("evidence") or {}).get("liveStatus")
        if status is not None and status != "fresh":
            raise OccupancyUnknown("live worker %s evidence is %r, not fresh" % (dispatch, status))


def _pages(run_json, argv, key, max_pages, what):
    """Yield (items, page-or-result) for every page of a cursor-paged Orca list; incomplete data raises."""
    cursor = None
    for _ in range(max_pages):
        call = list(argv) + (["--cursor", cursor] if cursor else [])
        body = run_json(call)
        result = body.get("result") if isinstance(body, dict) and body.get("ok") is True else None
        items = result.get(key) if isinstance(result, dict) else None
        if not isinstance(items, list):
            raise OccupancyUnknown("orca %s returned an unrecognised shape" % what)
        yield items, result
        cursor = (result.get("page") or {}).get("nextCursor") if key == "workers" else result.get("nextCursor")
        more = (result.get("page") or {}).get("hasMore") if key == "workers" else bool(cursor)
        if not more:
            return
        if not isinstance(cursor, str) or not cursor:
            raise OccupancyUnknown("orca %s says more pages exist but gave no cursor" % what)
    raise OccupancyUnknown("orca %s exceeded %d pages" % (what, max_pages))


def collect_orca(omp_config, *, run_json=_run_json, orca=None, corroborated=None, max_pages=200, max_runs=1000,
                 now=None):
    """Authoritative enumeration: run-list (cursor-paged) then an explicit --run worker-list (cursor-paged) per Run.
    Never relies on the caller's implicit Run scope. Anything incomplete, stale, duplicated or unverifiable raises
    OccupancyUnknown. Workers attached to no Run cannot be enumerated this way and are outside this view."""
    orca = orca or os.environ.get("ORCA", "orca")
    corroborated = corroborated or {}
    now_ms = (time.time() if now is None else now) * 1000
    run_ids = []
    for runs, _ in _pages(run_json, [orca, "orchestration", "run-list", "--limit", "100", "--json"], "runs", max_pages, "run-list"):
        for run in runs:
            run_id = run.get("id") if isinstance(run, dict) else None
            if not isinstance(run_id, str) or not run_id or run_id in run_ids:
                raise OccupancyUnknown("run-list returned a missing or duplicate run id %r" % (run_id,))
            run_ids.append(run_id)
        if len(run_ids) > max_runs:
            raise OccupancyUnknown("run-list exceeded %d runs" % max_runs)
    rows, seen = [], set()
    enumerated = 0
    for run_id in run_ids:
        argv = [orca, "orchestration", "worker-list", "--run", run_id, "--limit", "100", "--json", "--full"]
        expected, count = None, 0
        for workers, result in _pages(run_json, argv, "workers", max_pages, "worker-list for %s" % run_id):
            page = result.get("page")
            if not isinstance(page, dict) or isinstance(page.get("total"), bool) or not isinstance(page.get("total"), int):
                raise OccupancyUnknown("orca worker-list for %s returned an unpaged shape" % run_id)
            if (result.get("scope") or {}).get("source") != "flag":
                raise OccupancyUnknown("orca worker-list for %s was not scoped to that explicit Run" % run_id)
            expected = page["total"] if expected is None else expected
            if page["total"] != expected:
                raise OccupancyUnknown("orca worker inventory of %s changed between pages" % run_id)
            for worker in workers:
                _check_row(worker, run_id, now_ms, seen)
                state, observed = classify_orca_worker(worker, corroborated, now_ms=now_ms)
                count += 1
                if state == "occupying":
                    rows.append(observed)
        if count != expected:
            raise OccupancyUnknown("orca worker-list for %s enumerated %d of %d dispatches" % (run_id, count, expected))
        enumerated += count
    held = [r["dispatch"] for r in rows if r["seat"]["dispatch_settled"]]
    return rows, {"enumerated": enumerated, "runs": len(run_ids), "settled_live_seats_counted": held}


def collect_conductor(*, run_json=_run_json, conductor=None):
    conductor = conductor or os.environ.get("CONDUCTOR") or os.path.join(
        os.path.expanduser("~"), "Document/Personal/conductor/scripts/conductor.py")
    body = run_json(["python3", conductor, "status", "--json"])
    running = body.get("running") if isinstance(body, dict) else None
    queued = body.get("queued") if isinstance(body, dict) else None
    if not isinstance(running, list) or not isinstance(queued, list):
        raise OccupancyUnknown("conductor status has no running/queued lists")
    if queued:
        raise OccupancyUnknown("conductor has queued/setup tasks whose provider slot is not yet decided")
    rows = []
    for item in running:
        provider = item.get("provider") if isinstance(item, dict) else None
        if not isinstance(provider, str) or not provider or not isinstance(item.get("id"), str):
            raise OccupancyUnknown("conductor running task lacks id/provider")
        if any(r["identity"] == "conductor:" + item["id"] for r in rows):
            raise OccupancyUnknown("conductor status lists task %s twice" % item["id"])
        rows.append({"identity": "conductor:" + item["id"], "source": "conductor", "dispatch": None,
                     "provider": provider, "selector": item.get("model"), "host": "local", "worktree": None})
    return rows


def make_observer(omp_config, *, corroborated=None, run_json=_run_json, orca=None, conductor=None, now=None):
    """Observer for `reserve`: Orca + conductor external workload. Either source failing => OccupancyUnknown.
    Only routes that call `reserve` are bound by the store; direct omp/orca/conductor launches are merely observed."""
    def observe():
        orca_rows, meta = collect_orca(omp_config, run_json=run_json, orca=orca, corroborated=corroborated, now=now)
        return {"rows": orca_rows + collect_conductor(run_json=run_json, conductor=conductor), "meta": meta}
    return observe


def occupancy_rows(omp_config, conn=None, **kwargs):
    """Read-only combined view used by `pick`: external rows plus open leases, one row per identity."""
    observe = make_observer(omp_config, **kwargs)
    leases = leased_rows(conn) if conn is not None else []
    lease_dispatches = {r["dispatch"] for r in leases if r["dispatch"]}
    return leases + [r for r in observe()["rows"] if r.get("dispatch") not in lease_dispatches]


def inventory_diagnostic(omp_config, *, run_json=_run_json, orca=None, corroborated=None, now=None):
    """Read-only: what this caller's CLI view shows (visibility) versus whether the strict all-Run inventory succeeded.
    They are different facts. `bound_view_proven` is true only when Orca itself reports scope.source == "bound" for this
    caller; an unbound caller reports "all" and proves nothing about a bound view. No identity is borrowed or altered."""
    orca = orca or os.environ.get("ORCA", "orca")
    visibility = {"scope_source": None, "bound_view_proven": False, "total_dispatches": None, "error": None}
    try:
        body = run_json([orca, "orchestration", "worker-list", "--limit", "1", "--json"])
        result = body.get("result") if isinstance(body, dict) and body.get("ok") is True else None
        scope = (result.get("scope") or {}).get("source") if isinstance(result, dict) and isinstance(result.get("scope"), dict) else None
        if scope not in ("flag", "bound", "all"):
            raise OccupancyUnknown("worker-list reported no recognisable scope.source")
        page = result.get("page") if isinstance(result.get("page"), dict) else {}
        visibility.update(scope_source=scope, bound_view_proven=scope == "bound", total_dispatches=page.get("total"))
    except OccupancyUnknown as exc:
        visibility["error"] = str(exc)
    try:
        rows, meta = collect_orca(omp_config, run_json=run_json, orca=orca, corroborated=corroborated, now=now)
        inventory = {"complete": True, "runs": meta["runs"], "enumerated": meta["enumerated"], "occupying": len(rows),
                     "settled_live_seats_counted": len(meta["settled_live_seats_counted"])}
    except OccupancyUnknown as exc:
        inventory = {"complete": False, "reason": str(exc)}
    return {"visibility": visibility, "inventory": inventory,
            "note": "visibility is the caller's own CLI scope; inventory success is the explicit all-Run enumeration. "
                    "Dispatches attached to no Run are outside the inventory."}
