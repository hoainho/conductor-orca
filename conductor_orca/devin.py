"""Read-only OMP credential metadata and included weekly Devin quota (no auth payloads)."""
from contextlib import closing
from dataclasses import dataclass, replace
import math
import os
from pathlib import Path
import re
import sqlite3

WEEKLY = "devin:quota:weekly"
LIVE_MAX_AGE = 15 * 60  # OMP 19.4.7 defaults to a 5 minute refresh
HISTORY_MAX_AGE = 90 * 60  # OMP history samples hourly
WEEKLY_EXHAUSTED = "weekly_exhausted"
SEAT_STOPPED = "devin_seat_stopped"


def credential_id(value):
    return value if type(value) is int and 0 < value < 2**53 else None


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class Week:
    left: float
    reset: float
    at: float
    window_5h_used: float | None = None
    overage_balance: float | None = None


def _week(left, reset_ms, at_ms, now, max_age, h5=None):
    if all(map(_number, (left, reset_ms, at_ms))) and 0 <= left <= 1:
        reset, at = reset_ms / 1000, at_ms / 1000
        if now - max_age <= at <= now < reset:
            return Week(left, reset, at, h5)
    return None


def _store():
    home = Path.home()
    if profile := os.environ.get("OMP_PROFILE"):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", profile):
            return None
        return home / ".omp/profiles" / profile / "agent/agent.db"
    return Path(os.environ.get("PI_CODING_AGENT_DIR") or home / ".omp/agent") / "agent.db"


def read_metadata(*, history_at=None):
    """Return credential inventory and optional recent history keyed by seat or legacy credential id.

    A stored block prevents selection but does not prove weekly exhaustion. No auth payloads are read.
    """
    path = _store()
    if path is None or not path.is_file():
        return {}, {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute("""
                SELECT c.id, c.disabled_cause IS NOT NULL, MAX(b.blocked_until_ms)
                FROM auth_credentials c LEFT JOIN auth_credential_blocks b
                  ON b.credential_id = c.id AND b.provider_key IN (c.provider, c.provider || ':' || c.credential_type)
                WHERE c.provider = 'devin' AND c.credential_type IN ('oauth', 'api_key')
                GROUP BY c.id
            """)
            inventory = {cid: (disabled, until / 1000 if _number(until) else 0) for cid, disabled, until in rows}
            return inventory, _history(db, history_at) if history_at is not None else {}
    except (OSError, sqlite3.Error):
        return {}, {}


def _seat(account_id, account_key):
    """An enterprise key can cover several seats. Only account:<id> identifies one by itself."""
    aid = account_id if isinstance(account_id, str) and account_id.strip() else None
    key_id = account_key[8:] if isinstance(account_key, str) and account_key.startswith("account:") else None
    if aid and key_id and aid != key_id:
        return None, True
    return aid or key_id or None, False


def _history(db, now):
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(usage_history)")}
        account = "account_id" if "account_id" in columns else "NULL"
        status = "status" if "status" in columns else "NULL"
        rows = db.execute(f"""
            SELECT account_key, {account}, used_fraction, resets_at, recorded_at, {status}
            FROM usage_history WHERE provider = 'devin' AND limit_id = ?
              AND recorded_at BETWEEN ? AND ?
            ORDER BY recorded_at DESC, id DESC
        """, (WEEKLY, (now - HISTORY_MAX_AGE) * 1000, now * 1000))
        latest = {}
        for key, account_id, used, reset, at, status in rows:
            seat, conflict = _seat(account_id, key)
            if conflict:
                continue
            if seat is None and isinstance(key, str) and re.fullmatch(r"credential:[1-9][0-9]{0,15}", key):
                seat = credential_id(int(key[11:]))
            if seat is not None and seat not in latest:
                left = 0 if _exhausted(status, used) else 1 - used if _number(used) else None
                latest[seat] = _week(left, reset, at, now, HISTORY_MAX_AGE)
        return {seat: week for seat, week in latest.items() if week is not None}
    except sqlite3.Error:
        return {}


def _exhausted(status, used):
    return status in ("exhausted", "overage") or (_number(used) and used >= 1)


def live_weeks(raw, inventory, now, history):
    """Bind fresh, included weekly quota to all proven aliases, once per seat."""
    reports, claims, conflicts = [], {}, set()
    for report in raw.get("reports") or ():
        at = report.get("fetchedAt")
        if report.get("provider") != "devin" or not _number(at) or not now - LIVE_MAX_AGE <= at / 1000 <= now:
            continue
        meta = report.get("metadata") or {}
        cid = credential_id(meta.get("credentialId"))
        seat, conflict = _seat(meta.get("accountId"), meta.get("accountKey"))
        aliases = meta.get("credentialIds")
        ids = {cid} if cid in inventory else set()
        if (seat or conflict) and isinstance(aliases, list):
            ids.update(alias for value in aliases if (alias := credential_id(value)) in inventory)
        if conflict:
            conflicts.update(ids)
            continue
        if seat:
            for alias in ids:
                if claims.setdefault(alias, seat) != seat:
                    conflicts.add(alias)
        if ids:
            reports.append((cid, ids, at, report.get("status"), report.get("limits") or (), overage_balance(meta)))

    bindings, weeks, short, blocked, balances = {}, {}, {}, {}, {}
    for cid, ids, at, status, limits, balance in reports:
        # A contradictory representative cannot prove quota for its aliases.
        if cid in conflicts:
            continue
        ids.difference_update(conflicts)
        if not ids:
            continue
        # Multiple IDs only come from a report with one explicit seat identity.
        seat = claims.get(next(iter(ids)), cid)
        for alias in ids:
            bindings[alias] = seat
        if balance is not None:
            observed = at / 1000, balance
            prior = balances.get(seat)
            if prior is None or (observed[0], -balance) > (prior[0], -prior[1]):
                balances[seat] = observed
        if _exhausted(status, None):
            blocked[seat] = max(blocked.get(seat, 0), at / 1000)
        for limit in limits:
            window = limit.get("window") or {}
            amount = limit.get("amount") or {}
            left = amount.get("remainingFraction")
            if window.get("id") == "5h" and _number(left) and 0 <= left <= 1:
                short[seat] = max(short.get(seat, 0), 1 - left)
            stopped = _exhausted(limit.get("status"), amount.get("usedFraction")) or (_number(left) and left <= 0)
            # A funded Pro seat can start paying after its daily inclusion runs out too.
            if limit.get("id") == "devin:quota:daily" and stopped and balance is not None and balance > 0:
                blocked[seat] = max(blocked.get(seat, 0), at / 1000)
            if limit.get("id") != WEEKLY or window.get("id") != "7d":
                continue
            if stopped:
                blocked[seat] = max(blocked.get(seat, 0), at / 1000)
                left = 0
            if week := _week(left, window.get("resetsAt"), at, now, LIVE_MAX_AGE):
                old = weeks.get(seat)
                if old is None or (week.at, -week.left, -week.reset) > (old.at, -old.left, -old.reset):
                    weeks[seat] = replace(week, overage_balance=balance)
    for seat in set(bindings.values()) & history.keys():
        if seat not in weeks or history[seat].at > weeks[seat].at:
            weeks[seat] = history[seat]
    for seat in weeks.keys() & blocked.keys():
        weeks[seat] = replace(weeks[seat], left=0)
    for seat in weeks.keys() & short.keys():
        weeks[seat] = replace(weeks[seat], window_5h_used=short[seat])
    return ({cid: weeks[seat] for cid, seat in bindings.items() if seat in weeks}, bindings,
            {cid: blocked[seat] for cid, seat in bindings.items() if seat in blocked}, balances)


def overage_balance(meta):
    """A report's signed overage balance in USD, or None when unknown. The OMP seat-management adapter omits it at 0."""
    balance = meta.get("overageBalanceUsd", 0 if meta.get("source") == "seat-management" else None)
    return balance if _number(balance) else None


def unfunded(balance):
    """Ordinary sweep admission requires a proven zero balance; explicit owner exemptions are handled by the gate."""
    return balance is not None and balance == 0


def selectable(inventory, cid, now):
    return cid in inventory and not inventory[cid][0] and inventory[cid][1] <= now


def stale_ids(inventory, weeks, now, reserve):
    unmeasured, depleted = [], []
    usable = False
    for cid in inventory:
        if not selectable(inventory, cid, now):
            continue
        week = weeks.get(cid)
        if week is None:
            unmeasured.append(cid)
        elif week.left == 0:
            depleted.append(cid)
        elif week.left > reserve:
            usable = True
    if usable:
        unmeasured.extend(depleted)
    return sorted(unmeasured)


def observed_weeks(entries, now):
    """Read only the gate's recent normalized samples; never trust them to authorize a launch."""
    return {row[0]: week for row in entries if isinstance(row, list) and len(row) == 4
            and credential_id(row[0]) and (week := _week(*row[1:], now, LIVE_MAX_AGE))}


def is_weekly_error(value):
    return isinstance(value, str) and bool(re.search(r"\bfailed_precondition\b.*\bweekly usage quota "
                                                      r"(?:has been )?exhausted\b", value, re.I | re.S))
