"""Read-only OMP credential metadata and included weekly Devin quota (no auth payloads)."""
from contextlib import closing
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import sqlite3

WEEKLY = "devin:quota:weekly"
LIVE_MAX_AGE = 15 * 60  # OMP 19.4.7 defaults to a 5 minute refresh
HISTORY_MAX_AGE = 90 * 60  # OMP history samples hourly
WEEKLY_EXHAUSTED = "weekly_exhausted"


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
    """Return {id: (disabled, blocked_until_seconds)} and optional credential-keyed history.

    A stored block prevents selection, but is not evidence of weekly exhaustion. An unavailable store
    gives no inventory and cannot prove depletion. Never join account/email/identity payloads.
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


def _history(db, now):
    try:
        rows = db.execute("""
            SELECT c.id, u.used_fraction, u.resets_at, u.recorded_at
            FROM auth_credentials c JOIN usage_history u ON u.id = (
              SELECT h.id FROM usage_history h
              WHERE h.provider = 'devin' AND h.account_key = 'credential:' || c.id AND h.limit_id = ?
                AND h.recorded_at BETWEEN ? AND ?
              ORDER BY h.recorded_at DESC, h.id DESC LIMIT 1)
            WHERE c.provider = 'devin' AND c.disabled_cause IS NULL
        """, (WEEKLY, (now - HISTORY_MAX_AGE) * 1000, now * 1000))
        return {cid: week for cid, used, reset, at in rows if _number(used)
                and (week := _week(1 - used, reset, at, now, HISTORY_MAX_AGE))}
    except sqlite3.Error:
        return {}


def live_weeks(raw, inventory, now):
    """Only the exact included weekly quota. Paid balance, daily quota and unattributed rows are not proof."""
    weeks = {}
    for report in raw.get("reports") or ():
        if report.get("provider") != "devin":
            continue
        cid = credential_id((report.get("metadata") or {}).get("credentialId"))
        if cid not in inventory or inventory[cid][0]:
            continue
        h5 = max((1 - left for limit in report.get("limits") or ()
                  if (limit.get("window") or {}).get("id") == "5h"
                  and _number(left := (limit.get("amount") or {}).get("remainingFraction")) and 0 <= left <= 1),
                 default=None)
        for limit in report.get("limits") or ():
            window = limit.get("window") or {}
            if limit.get("id") != WEEKLY or window.get("id") != "7d":
                continue
            left = (limit.get("amount") or {}).get("remainingFraction")
            if week := _week(left, window.get("resetsAt"), report.get("fetchedAt"), now, LIVE_MAX_AGE, h5):
                old = weeks.get(cid)
                if old is None or (week.at, -week.left, -week.reset) > (old.at, -old.left, -old.reset):
                    weeks[cid] = week
    return weeks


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
