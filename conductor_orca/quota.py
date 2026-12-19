"""Quota pacing gate: live quota per pool and account, dynamic daily thresholds, native -> Devin triggers, Devin sweep,
virtual-day rotation and quota-exhaustion mode (owner rules 2026-12-07, ~/.orca/bots/nho/memory/conductor-strategy.md).

No LLM is called here. `decide` is pure (pools, state, rules, now in; decision, state, new events, detail out);
`run_gate` adds the state file (under ~/.conductor, written atomically under a lock) and the Nho outbox: a notice is
queued in the state with a stable id and marked delivered only after the sender succeeded, all under the same lock, so
it is neither lost nor sent twice by concurrent gates.

Decision JSON (shared contract, schema 1):
  {"schema":1,"action":"continue|handoff|wait|rotate_day|exhausted","role","family","current","target","reason",
   "virtual_day","pools":{pool:{"left","reset_at","daily_budget","used_today"}},"notify_nho","ts"}
plus "reserve_override":"<item>/<event>" only when a review step runs on a weekly reserve the owner released,
and "gpt_out":{evidence} only when a GPT writer step waits because Codex A and B have an empty week and every enabled
Devin credential is proven under the writer's reserve. Selectable Devin credentials without fresh weekly readings
appear by id only in "devin_stale_credentials", along with seats that could violate the applicable floor at launch.
"devin_sweep":true identifies a new sweep attempt, including one admitted by a virtual-day rotation.
`target` is the selector the next step must run on, or null to stay on `current`. A handoff never changes the model
family (the chore chain end, MiniMax -> devin Claude Haiku 5.5, is the owner's one exception). Normal pacing does not
return to native mid-task. A confirmed included-quota or overage stop on the running Devin credential is a hard
exception: dispatch must fence the predecessor before starting any replacement.
"""
import copy
import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from .common import HOME, exclusive_temp, model_of, provider_of
from . import devin, routing

SCHEMA = 1                 # decision contract
STATE_SCHEMA = 2           # ~/.conductor/quota-pacing.json and quota-alert-state.json
EPS = 1e-9
RULES_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "routing-rules.json")
DAY = 86400.0
NEW_PERIOD_RESET_SHIFT = 3600.0   # an account whose reset moved later by more than this started a new weekly window
NEW_PERIOD_LEFT_JUMP = 0.05       # or whose quota came back by more than this
KEEP_S = 8 * DAY


class GateError(Exception):
    exit_code = 2


class UsageError(GateError):
    exit_code = 3


def load_rules(path=None):
    with open(path or os.environ.get("ROUTING_RULES") or RULES_PATH) as f:
        rules = json.load(f)
    _check_sweep_rules(rules)
    return rules


def _check_sweep_rules(rules):
    """An invalid sweep margin or floor would silently change Devin admission: refuse it when the rules load."""
    cfg = rules["pacing"]["devin_sweep"]
    margin, floor = cfg.get("entry_margin", .01), cfg.get("floor_left")
    if _number(margin) is None or not 0 <= margin < 1:
        raise GateError("pacing.devin_sweep.entry_margin must be a number from 0 up to but not including 1, not %r"
                        % (margin,))
    if _number(floor) is None or not 0 <= floor <= margin:
        raise GateError("pacing.devin_sweep.floor_left must be a number from 0 up to entry_margin %r, not %r"
                        % (margin, floor))
    exemptions = cfg.get("funded_balance_exempt", [])
    if not isinstance(exemptions, list):
        raise GateError("pacing.devin_sweep.funded_balance_exempt must be a list")
    seats = set()
    for i, entry in enumerate(exemptions):
        field = f"pacing.devin_sweep.funded_balance_exempt[{i}]"
        if not isinstance(entry, dict) or entry.keys() != {"seat", "owner_ref", "expires"}:
            raise GateError(f"{field} must contain seat, owner_ref and expires")
        seat, owner, expires = entry["seat"], entry["owner_ref"], entry["expires"]
        if (not isinstance(seat, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", seat)
                or not devin.credential_id(int(seat)) or seat in seats):
            raise GateError(f"{field}.seat must be a unique OMP credential ID string")
        if not isinstance(owner, str) or not re.fullmatch(
                r"item[1-9][0-9]*:(?:e[1-9][0-9]*|home-chat:[0-9]{4}-[0-9]{2}-[0-9]{2})", owner):
            raise GateError(f"{field}.owner_ref must identify an owner item and event or dated Home chat")
        if ":home-chat:" in owner:
            try:
                datetime.fromisoformat(owner.rsplit(":", 1)[1])
            except ValueError:
                raise GateError(f"{field}.owner_ref Home chat date is invalid") from None
        try:
            if not isinstance(expires, str) or not re.fullmatch(r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z", expires):
                raise ValueError
            datetime.fromisoformat(expires)
        except ValueError:
            raise GateError(f"{field}.expires must be a UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)") from None
        seats.add(seat)


def default_state_path():
    return os.environ.get("QUOTA_STATE") or os.path.join(HOME, ".conductor", "quota-pacing.json")


def now_ts():
    """Wall clock, or QUOTA_NOW (epoch seconds) for transcripts and tests."""
    value = os.environ.get("QUOTA_NOW")
    return float(value) if value else time.time()


def iso(ts, seconds=True):
    if ts is None:
        return None
    fmt = "%Y-%m-%dT%H:%M:%SZ" if seconds else "%Y-%m-%dT%H:%MZ"
    return datetime.fromtimestamp(ts, timezone.utc).strftime(fmt)


# ---------------------------------------------------------------- reading `omp usage --json`

def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _left(limit):
    return _number((limit.get("amount") or {}).get("remainingFraction"))


def _reset(limit):
    value = _number((limit.get("window") or {}).get("resetsAt"))
    return value / 1000.0 if value is not None else None


def _window(limit):
    return (limit.get("window") or {}).get("id") or (limit.get("scope") or {}).get("windowId")


def _is_fable(limit):
    return (limit.get("scope") or {}).get("tier") == "fable" or str(limit.get("id", "")).endswith(":fable")


def _label(accounts, cfg):
    """Label accounts from their identity: the owner's order (A=hoainho.work, B=hoangtam.le) by email prefix, never by
    row order; accounts outside the order (or pools without one) are labelled by stable id."""
    prefixes, labels = cfg.get("account_order") or [], cfg.get("account_labels") or []
    known, other = [], []
    for acc in accounts:
        local = (acc.pop("_email", None) or "").split("@")[0]
        index = next((i for i, p in enumerate(prefixes) if local.startswith(p)), None)
        (known if index is not None else other).append((index, acc))
    for _, acc in known + other:
        acc["_sort"] = acc.pop("_identity")
    out = []
    for index, acc in sorted(known, key=lambda row: row[0]):
        acc["label"] = labels[index] if index < len(labels) else "A%d" % index
        out.append(acc)
    for position, (_, acc) in enumerate(sorted(other, key=lambda row: row[1]["_sort"])):
        acc["label"] = ("X%d" % (position + 1)) if prefixes else chr(ord("A") + position)
        out.append(acc)
    for acc in out:
        acc.pop("_sort", None)
    return out


def _account_id(provider, identity):
    return hashlib.sha256(("%s|%s" % (provider, identity)).encode()).hexdigest()[:12]


class Pools(dict):
    """The pools of one reading. `unmeasured` ({provider: account ids}) are the accounts reported without a weekly number:
    kept apart from the balances, also for a provider where none has one and so has no pool."""
    unmeasured = None
    devin_weeks = None       # populated by _gate_pools; ordinary account reports are display-only for this pool
    devin_inventory = None
    devin_seats = None
    devin_at = None
    devin_meter = None
    devin_stopped = ()


def _fresh_codex_usage(raw, now):
    """Provider-wide readings for native Astra plans and owner-pinned reviews, never #297 selector-scoped receipts."""
    reports = []
    for entry in (raw or {}).get("reports") or []:
        if entry.get("provider") == "openai-codex":
            fetched = _number(entry.get("fetchedAt"))
            limits = []
            if fetched is not None and 0 <= now - fetched / 1000 <= 300:
                for limit in entry.get("limits") or []:
                    if (limit.get("scope") or {}).get("selector"):
                        continue
                    left, reset = _left(limit), _reset(limit)
                    if _window(limit) == "5h":
                        # Like the shared hard limit, use a reported 5h balance even without its reset time.
                        if left is None or not 0 <= left <= 1 or (reset is not None and reset <= now):
                            limits.clear()              # malformed is not the same as unreported
                            break
                        limits.append(limit)
                    elif left is not None and 0 <= left <= 1 and reset is not None and reset > now:
                        limits.append(limit)
            entry = dict(entry, limits=limits)
        reports.append(entry)
    return {"reports": reports}


def parse_usage(raw, rules):
    """{pool: {left, reset_at, window_5h_used, accounts:[{id,label,left,reset_at,window_5h_used}]}}. Pools are the
    providers in rules['pools'] (xAI and anything else is ignored). `id` is a hash of the provider account identity;
    emails never leave this function. Pool `left` is the mean of its accounts, `reset_at` the soonest."""
    cfg = rules["pools"]
    accounts = {name: [] for name in cfg}
    anonymous, nameless, measured, unmeasured = {}, {}, {}, {}
    for entry in (raw or {}).get("reports") or []:
        provider = entry.get("provider")
        if provider not in cfg or cfg[provider].get("bucket_of"):
            continue
        week = fable = h5 = None
        for limit in entry.get("limits") or []:
            window, left = _window(limit), _left(limit)
            if left is None:
                continue
            if window == "5h":
                h5 = limit
            elif window in ("7d", "1w"):
                if _is_fable(limit):
                    fable = limit
                elif week is None or left < _left(week):
                    week = limit
        meta = entry.get("metadata") or {}
        # A credential without any identity is "anon": one per provider is unambiguous; several are not.
        email = None if provider == "devin" else meta.get("email")
        identity = meta.get("accountId") or email or (
            "credential:%s" % meta["credentialId"] if meta.get("credentialId") is not None else None)
        unnamed = identity is None
        nameless[provider] = nameless.get(provider, 0) + unnamed
        if week is None:
            # No weekly number: unknown, never absent, whatever a limit flag says. A flag still stops routing to it.
            unmeasured.setdefault(provider, []).append(identity)
            if meta.get("limitReached") is not True and meta.get("allowed") is not False:
                continue
        left = 0.0 if week is None or meta.get("limitReached") is True else _left(week)
        if unnamed:
            anonymous[provider] = anonymous.get(provider, 0) + 1
            identity = "anon" if anonymous[provider] == 1 else "anon%d" % anonymous[provider]
        base = {"id": _account_id(provider, identity), "anonymous": unnamed,
                "_email": email, "_identity": str(identity),
                "window_5h_used": 1.0 - _left(h5) if h5 is not None else None}
        # week_left is what the weekly window itself reports: `left` is also zeroed by a limit flag that a short window
        # can raise, which is no evidence that the week is used up.
        accounts[provider].append(dict(base, left=max(0.0, min(1.0, left)), reset_at=_reset(week) if week else None,
                                       week_left=None if week is None else _left(week)))
        if provider == "devin":
            accounts[provider][-1]["overage_balance"] = devin.overage_balance(meta)
        if week is not None:
            measured.setdefault(provider, set()).add(base["id"])
        for name, value in cfg.items():
            if value.get("bucket_of") == provider and fable is not None:
                accounts[name].append(dict(base, left=max(0.0, min(1.0, _left(fable))), reset_at=_reset(fable)))
    pools = Pools()
    # The one nameless credential of a provider is the same account in every reading ("anon"); several cannot be told
    # apart, so an unmeasured one among them is never cleared by another's number.
    pools.unmeasured = {provider: {_account_id(provider, identity or ("anon" if nameless[provider] == 1 else "anonymous"))
                                   for identity in identities} - measured.get(provider, set())
                        for provider, identities in unmeasured.items()}
    for name, rows in accounts.items():
        if not rows:
            continue
        left = sum(a["left"] for a in rows) / len(rows)
        source = cfg[name].get("bucket_of") or name
        unnamed = [a for a in rows if a["anonymous"]]
        if unnamed and anonymous.get(source, 0) > 1:
            # Keep known credentials separate. Anonymous rows have no cross-reading identity, but their IDs can
            # join buckets within this one reading, even when a row doesn't report a Fable bucket.
            rows = _label([a for a in rows if not a["anonymous"]], cfg[name])
            resets = [a["reset_at"] for a in unnamed if a["reset_at"] is not None]
            used = [a["window_5h_used"] for a in unnamed if a["window_5h_used"] is not None]
            rows.append({"id": _account_id(source, "aggregate"), "label": "?", "anonymous": True,
                         "aggregate": True, "left": sum(a["left"] for a in unnamed) / len(unnamed),
                         "reset_at": max(resets) if resets else None,
                         "window_5h_used": min(used) if len(used) == len(unnamed) else None,
                         "rows": [{k: a[k] for k in ("id", "left", "window_5h_used")} for a in unnamed]})
        else:
            rows = _label(rows, cfg[name])
        resets = [a["reset_at"] for a in rows if a["reset_at"] is not None]
        used = [a["window_5h_used"] for a in rows if a["window_5h_used"] is not None]
        pools[name] = {"left": left, "reset_at": min(resets) if resets else None,
                       "window_5h_used": min(used) if used else None, "accounts": rows,
                       "ambiguous": anonymous.get(source, 0) > 1, "anonymous_count": len(unnamed)}
    return pools


def _devin_key(seat):
    return f"credential:{seat}" if isinstance(seat, int) else _account_id("devin", seat)


def _measure_devin(raw, now, meter, failed_id=None, sweep_cfg=None):
    """Latch stops by seat until its observed weekly reset. Never persist vendor identities or auth data."""
    inventory, history = devin.read_metadata(history_at=now)
    readings, seats, blocked, balances = devin.live_weeks(raw, inventory, now, history)
    exempt = _funded_sweep_credentials(sweep_cfg or {}, seats, now)
    meter = {k: v for k, v in (meter or {}).items() if v["reset"] is None or v["reset"] > now}
    by_seat, weeks, stopped = {}, {}, []
    for cid, seat in seats.items():
        if seat not in by_seat:
            week = readings.get(cid)
            key = _devin_key(seat)
            old = meter.get(key, {})
            observed_at, observed = balances.get(seat, (None, None))
            balance, balance_at = old.get("balance"), old.get("balance_at", old.get("at"))
            billed = False
            if observed_at is not None and (balance_at is None or observed_at >= balance_at):
                billed = balance is not None and observed < balance
                balance, balance_at = observed, observed_at
            reset = (old.get("reset") if old.get("stopped") else None) or (week.reset if week else old.get("reset"))
            hard = (cid in blocked or seat == seats.get(failed_id) or (week is not None and week.left <= EPS)
                    or billed or (old.get("stopped") and not old.get("negative_only")))
            # Allow a documented opening deficit, not new billing or a legacy stop of unknown cause.
            negative = (old.get("negative_only") or (balance is not None and balance < 0)) and not (
                cid in exempt and _in_sweep_window(reset, now, sweep_cfg))
            stop = bool(hard or negative)
            at = max(old.get("at", 0), blocked.get(cid, 0), week.at if week else 0, observed_at or 0)
            if at:
                meter[key] = dict(at=at, reset=reset, balance=balance, balance_at=balance_at, stopped=stop,
                                  negative_only=bool(negative and not hard))
            by_seat[seat] = (replace(week, left=0) if stop and week else week), stop
        week, stop = by_seat[seat]
        if stop:
            stopped.append(cid)
        if week is not None and not inventory[cid][0]:
            weeks[cid] = week
    return inventory, weeks, seats, meter, tuple(sorted(stopped))


def _gate_pools(pools, raw, now, failed_id=None, meter=None, sweep_cfg=None):
    """Replace the display aggregate with a fresh, metered weekly balance per selectable seat."""
    inventory, weeks, seats, meter, stopped = _measure_devin(raw, now, meter, failed_id, sweep_cfg)
    pools = copy.copy(pools)
    pools.devin_inventory, pools.devin_weeks, pools.devin_seats, pools.devin_at = inventory, weeks, seats, now
    pools.devin_meter, pools.devin_stopped = meter, stopped
    pools.pop("devin", None)
    pools.unmeasured = {name: accounts for name, accounts in pools.unmeasured.items() if name != "devin"}
    rows, seen = [], set()
    failed_seat = seats.get(failed_id, failed_id)
    for cid, w in sorted(weeks.items()):
        seat = seats[cid]
        if seat == failed_seat or seat in seen or not devin.selectable(inventory, cid, now):
            continue
        seen.add(seat)
        account = _devin_key(seat)
        rows.append(dict(id=account, label=str(cid), credential_id=cid, anonymous=False, left=w.left,
                         week_left=w.left, reset_at=w.reset, window_5h_used=w.window_5h_used,
                         overage_balance=w.overage_balance))
    if rows:
        pools["devin"] = {"left": sum(row["left"] for row in rows) / len(rows), "accounts": rows,
                          "reset_at": min(row["reset_at"] for row in rows),
                          "window_5h_used": min((row["window_5h_used"] for row in rows
                                                if row["window_5h_used"] is not None), default=None),
                          "ambiguous": False, "anonymous_count": 0}
    return pools


def read_live_usage(provider=None):
    """Read `omp usage --json`; an in-flight observer only asks for its own provider."""
    from .picker import NoChoiceError, _run_json
    try:
        cmd = [os.environ.get("OMP", "omp"), "usage", "--json"]
        if provider is not None:
            cmd += ["--provider", provider, "--no-extensions"]
        return _run_json(cmd, "omp usage", timeout=10 if provider is not None else None)
    except NoChoiceError as exc:
        raise UsageError(str(exc))


def check_exact(selector, rules, *, omp, path, env):
    """Read-only exact-lane preflight. A provider-wide balance cannot prove selector quota."""
    provider, now = provider_of(selector), now_ts()
    try:
        result = subprocess.run([omp, "usage", "--json", "--provider", provider, "--no-extensions"],
                                cwd=path, env=env, capture_output=True, check=True, text=True, timeout=30)
        usage = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise UsageError("exact selector quota unknown; scoped OMP usage unavailable") from exc
    reports = [entry for entry in usage["reports"] if entry.get("provider") == provider]
    unknown = f"exact selector quota unknown: {selector}"
    if not reports:
        raise UsageError(unknown)
    for report in reports:
        fetched = _number(report.get("fetchedAt"))
        if fetched is None or not 0 <= now - fetched / 1000 <= 300:
            raise UsageError(unknown)
        limits = [limit for limit in report.get("limits", ()) if (limit.get("scope") or {}).get("selector") == selector]
        by_window = {}
        for limit in limits:
            window, left, reset = _window(limit), _left(limit), _reset(limit)
            if window in by_window or left is None or not 0 <= left <= 1 or reset is None or reset <= now:
                raise UsageError(unknown)
            by_window[window] = left
        week, short = by_window.get("7d"), by_window.get("5h")
        if week is None or short is None:
            raise UsageError(unknown)
        metadata = report.get("metadata") or {}
        if min(week, short) <= EPS or metadata.get("limitReached") is True or metadata.get("allowed") is False:
            return "exhausted"
        if reason := _row_hard(dict(left=week, window_5h_used=1 - short), {}, rules):
            return reason

    # Keep the existing Codex provider pacing as a separate gate; only explicit selector windows prove exact quota.
    provider_usage = {"reports": [
        dict(report, limits=[limit for limit in report.get("limits", ()) if not (limit.get("scope") or {}).get("selector")])
        for report in reports]}
    pools = parse_usage(provider_usage, rules)
    if provider not in pools or pools.unmeasured.get(provider) or pools[provider]["ambiguous"]:
        raise UsageError(f"{unknown}; provider pacing unmeasured")
    state = _roll(load_state(default_state_path()), pools, now, rules, [], notify=False)
    for account in pools[provider]["accounts"]:
        if account["reset_at"] is None or account["reset_at"] <= now:
            raise UsageError(f"{unknown}; provider weekly reset unmeasured")
        if reason := _acc_hard(account, state, rules):
            return reason
        if _acc_spent(account, state["accounts"][_key(provider, account)], state, rules):
            return "daily_threshold"
    return None


# ---------------------------------------------------------------- threshold math

def days_to_reset(reset_at, now, virtual_day=0):
    """Whole days until the reset, minus the virtual days already opened in this period, at least 1. None if unknown."""
    if reset_at is None:
        return None
    return max(1, int(math.ceil(max(0.0, reset_at - now) / DAY - EPS)) - int(virtual_day))


def daily_budget(left, reset_at, now, reserve, virtual_day=0):
    """(left - reserve) / days_to_reset, never negative. None when the reset time is unknown."""
    days = days_to_reset(reset_at, now, virtual_day)
    return None if days is None else max(0.0, left - reserve) / days


def day_key(now, rules):
    offset = float(rules["pacing"].get("day_utc_offset_hours", 0))
    return (datetime.fromtimestamp(now, timezone.utc) + timedelta(hours=offset)).date().isoformat()


# ---------------------------------------------------------------- persistent per-account state

def new_state():
    return {"schema": STATE_SCHEMA, "day": None, "virtual_day": 0, "exhaustion_mode": False, "accounts": {},
            "sweep": None, "tasks": {}, "notices": {}, "anonymous_sets": {}, "unmeasured": {}}


def _reserve(state, rules):
    return 0.0 if state.get("exhaustion_mode") else float(rules["pacing"]["reserve"])


def _key(pool, acc):
    return "%s/%s" % (pool, acc["id"])


def _budget(st, state, rules, now):
    return daily_budget(st["last_left"], st["reset_at"], now, _reserve(state, rules),
                        state["virtual_day"] - st["vday_base"])


def _rebudget(state, rules, now, reset_consumed=False):
    for st in state["accounts"].values():
        if reset_consumed and (st.get("incomparable_day") is None or st["incomparable_day"] != state["day"]):
            st["consumed"] = 0.0
        st["budget"] = _budget(st, state, rules, now)


def _new_period(st, acc):
    if acc["reset_at"] is not None and st["reset_at"] is not None \
            and acc["reset_at"] - st["reset_at"] > NEW_PERIOD_RESET_SHIFT:
        return True
    return acc["left"] > st["last_left"] + NEW_PERIOD_LEFT_JUMP


def _anonymous_history(state, name, pool, rules, today):
    count = pool["anonymous_count"]
    previous = state["anonymous_sets"].get(name)
    if previous is None:
        # Legacy aggregate means could also include named accounts. Treat them as incomparable for the day.
        source = rules["pools"][name].get("bucket_of") or name
        single = state["accounts"].get(f"{name}/{_account_id(source, 'anon')}")
        aggregate = state["accounts"].get(f"{name}/{_account_id(source, 'aggregate')}")
        if single or aggregate:
            previous = {"count": aggregate["sig"] if aggregate else 1,
                        "unknown_day": state["day"] if aggregate else None}
    unknown = (state["day"] == today and previous is not None and
               (previous["count"] != count or previous["unknown_day"] == today))
    state["anonymous_sets"][name] = {"count": count, "unknown_day": today if unknown else None}
    return unknown


def _observe(state, pools, rules, now):
    """Fold one reading into the per-account state. Accounts missing from the reading keep their baseline."""
    today = day_key(now, rules)
    # {pool/account id: last reported without a weekly number}. Cleared by that account's next number, forgotten like a
    # balance after KEEP_S without a report.
    for name, ids in (getattr(pools, "unmeasured", None) or {}).items():
        state["unmeasured"].update({"%s/%s" % (name, account): now for account in ids})
    for name, pool in pools.items():
        for acc in pool["accounts"]:
            if acc.get("week_left") is not None:
                state["unmeasured"].pop(_key(name, acc), None)
    state["unmeasured"] = {k: seen for k, seen in state["unmeasured"].items() if seen >= now - KEEP_S}
    for name, pool in pools.items():
        unknown = _anonymous_history(state, name, pool, rules, today)
        for acc in pool["accounts"]:
            key = _key(name, acc)
            st = state["accounts"].get(key)
            if acc["anonymous"] and unknown:
                # Different or unproven membership: a change in the reported mean is not consumption.
                if st is None or st.get("incomparable_day") != today:
                    st = state["accounts"][key] = {"pool": name, "vday_base": state["virtual_day"],
                                                   "incomparable_day": today, "consumed": None}
                st.update(label=acc["label"], last_left=acc["left"], reset_at=acc["reset_at"], seen=now)
                st["budget"] = _budget(st, state, rules, now)
                continue
            if st is None or _new_period(st, acc):
                st = state["accounts"][key] = {"pool": name, "label": acc["label"], "last_left": acc["left"],
                                               "reset_at": acc["reset_at"], "consumed": 0.0,
                                               "vday_base": state["virtual_day"], "seen": now}
                st["budget"] = _budget(st, state, rules, now)
                continue
            if st["consumed"] is not None:           # unknown stays unknown until the day ends
                st["consumed"] += max(0.0, st["last_left"] - acc["left"])
            st.update(last_left=acc["left"], reset_at=acc["reset_at"], label=acc["label"], seen=now)
            if st["budget"] is None:
                st["budget"] = _budget(st, state, rules, now)
    state["accounts"] = {k: v for k, v in state["accounts"].items() if v["seen"] >= now - KEEP_S}




def _expected(name, state):
    """Every account of the pool the state still knows. An account missing for a long time is unknown, not proof that
    it left the pool (the state forgets an account only after KEEP_S without any reading)."""
    return {k for k, st in (state or {}).get("accounts", {}).items() if st["pool"] == name}


def _complete(name, pools, state, now=None):
    """The reading proves the whole pool: present, not ambiguous, and every recently seen account reported."""
    if name == "devin" and pools.devin_weeks is not None:
        return name in pools and all(cid in pools.devin_weeks for cid in pools.devin_inventory
                                     if devin.selectable(pools.devin_inventory, cid, pools.devin_at))
    if name not in pools or pools[name].get("ambiguous"):
        return False
    present = {_key(name, acc) for acc in pools[name]["accounts"]}
    return _expected(name, state) <= present


def _all_measured(name, pools, state):
    """`_complete`, and no account of the pool that was seen without a weekly number still lacks one."""
    if name == "devin" and pools.devin_weeks is not None:
        return name in pools and all(disabled or cid in pools.devin_weeks
                                     for cid, (disabled, _) in pools.devin_inventory.items())
    return _complete(name, pools, state) and not any(k.startswith(name + "/") for k in state["unmeasured"])


def exhaustion_proven(pools, state, rules):
    """Exhaustion proven by THIS reading against the accounts the state knows: Anthropic, Codex and Devin are each
    complete (no known account missing, no ambiguous credentials) and their pool quota is strictly under the reserve.
    `pick` waives cross-vendor review only on this, never on a reading that is missing an account."""
    reserve = float(rules["pacing"]["reserve"])
    return all(_complete(n, pools, state) and pools[n]["left"] < reserve - EPS
               for n in rules["pacing"]["exhaustion_pools"])


def _pool_mean_bounds(name, pools, state, now):
    """(lower, upper) bound of the pool's quota (mean over its accounts); a missing account counts 0 / its last value."""
    if name == "devin" and pools.devin_weeks is not None:
        # An entire healthy seat cannot be averaged away by several exhausted duplicate logins.
        weeks = pools.devin_weeks
        if not weeks:
            return None
        maximum = max(w.left for w in weeks.values())
        complete = all(disabled or cid in weeks for cid, (disabled, _) in pools.devin_inventory.items())
        return maximum, maximum if complete else 1.0
    if name not in pools:
        return None
    present = {_key(name, acc): acc["left"] for acc in pools[name]["accounts"]}
    missing = [st["last_left"] for k, st in state["accounts"].items()
               if k in _expected(name, state) and k not in present]
    n = len(present) + len(missing)
    return sum(present.values()) / n, (sum(present.values()) + sum(missing)) / n


def exhaustion_now(pools, rules):
    """Stateless check on one fresh reading: Anthropic, Codex and Devin are all present, unambiguous and their pool
    quota (mean over accounts) is strictly under the reserve. Used by `pick` before any independence waiver."""
    reserve = float(rules["pacing"]["reserve"])
    return all(n in pools and not pools[n].get("ambiguous") and pools[n]["left"] < reserve - EPS
               for n in rules["pacing"]["exhaustion_pools"])


def pool_hard(name, pools, rules, exhaustion_mode=False):
    """Stateless: every account of the pool is under the effective weekly reserve (0 in proven exhaustion mode) or over
    the 5h window. False if unreported."""
    if name not in pools:
        return False
    state = {"exhaustion_mode": exhaustion_mode}
    return all(_acc_hard(acc, state, rules) for acc in pools[name]["accounts"])


def _week_spent(name, pools, state, rules, reserve):
    """Proof that the pool is out for the WEEK: every account the owner named (Codex A and B) is reported with its weekly
    window under `reserve` (or empty), no known account is missing and no account seen without a number lacks it. A 5-hour
    block, a limit flag or a missing reading is not that proof. Codex is checked with reserve 0 (its week is empty:
    owner 201/e4957, 238/e5028); inside its 15% reserve it is not out."""
    if name == "devin" and pools.devin_weeks is not None:
        weeks = pools.devin_weeks
        return bool(weeks) and all(disabled or (cid in weeks and (weeks[cid].left < reserve - EPS
                   or weeks[cid].left <= EPS)) for cid, (disabled, _) in pools.devin_inventory.items())
    if not _all_measured(name, pools, state):
        return False
    accounts = pools[name]["accounts"]
    if not set(rules["pools"][name].get("account_labels") or ()) <= {acc["label"] for acc in accounts}:
        return False
    return all(acc.get("week_left") is not None and (acc["week_left"] < reserve - EPS or acc["week_left"] <= EPS)
               for acc in accounts)


def _gpt_out(pools, state, rules):
    """Weekly evidence that GPT cannot serve a writer, else None: Codex A and B have an empty week AND every Devin
    account is under the writer's reserve (0 in exhaustion mode)."""
    codex, devin, reserve = rules["native_pool"]["gpt"], rules["fallback_pool"], _reserve(state, rules)
    if not (_week_spent(codex, pools, state, rules, 0.0) and _week_spent(devin, pools, state, rules, reserve)):
        return None
    native = [{"account": a["label"], "week_left": round(a["week_left"], 4), "reset_at": iso(a["reset_at"])}
              for a in pools[codex]["accounts"]]
    if pools.devin_weeks is not None:
        by_seat = {}
        for cid, w in sorted(pools.devin_weeks.items()):
            by_seat.setdefault(pools.devin_seats[cid],
                               {"credential_id": cid, "week_left": round(w.left, 4), "reset_at": iso(w.reset)})
        fallback = list(by_seat.values())
    else:
        fallback = [{"account": a["label"], "week_left": round(a["week_left"], 4), "reset_at": iso(a["reset_at"])}
                    for a in pools[devin]["accounts"]]
    return {codex: native, devin: fallback, "reserve": reserve}


def _period(pools, names):
    return "-".join(str(int(pools[n]["reset_at"] // 3600)) if n in pools and pools[n]["reset_at"] else "?"
                    for n in names)


def _notice(state, events, notice_id, subject, body, now):
    if notice_id in state["notices"]:
        return
    body = "%s\nMã thông báo (idempotency): %s" % (body, notice_id)
    state["notices"][notice_id] = {"subject": subject, "body": body, "status": "pending", "ts": now}
    events.append({"id": notice_id, "type": "status", "to": "bot:Nho", "subject": subject, "body": body})


def _roll(state, pools, now, rules, events, notify):
    if not isinstance(state, dict) or state.get("schema") != STATE_SCHEMA:
        state = new_state()
    state = copy.deepcopy(state)
    for key, value in new_state().items():
        state.setdefault(key, copy.deepcopy(value))
    for notice in state["notices"].values():
        if notice["status"] == "in_flight":           # a previous run died during the send: result unknown
            notice["status"] = "unconfirmed"
    _observe(state, pools, rules, now)
    today = day_key(now, rules)
    if state["day"] != today:
        state["day"], state["virtual_day"] = today, 0
        for st in state["accounts"].values():
            st["vday_base"] = 0
        _rebudget(state, rules, now, reset_consumed=True)
    # Exhaustion mode (playbook 26/11): the pool quota (mean over accounts) of Anthropic, Codex and Devin is strictly
    # under the reserve. Entering needs complete telemetry of all three; it ends as soon as one pool provably has >= it.
    names = rules["pacing"]["exhaustion_pools"]
    reserve = float(rules["pacing"]["reserve"])
    bounds = {n: _pool_mean_bounds(n, pools, state, now) for n in names}
    if not state["exhaustion_mode"] and all(bounds[n] and bounds[n][1] < reserve - EPS and
                                            (n == "devin" and pools.devin_weeks is not None or
                                             _complete(n, pools, state, now)) for n in names):
        state["exhaustion_mode"] = True
        _rebudget(state, rules, now)
        if notify:
            _notice(state, events, "exhaustion:%s" % _period(pools, names), "Chế độ cạn quota",
                    exhaustion_message(state, pools, now, rules), now)
    elif state["exhaustion_mode"] and any(bounds[n] and bounds[n][0] >= reserve - EPS for n in names):
        state["exhaustion_mode"] = False
        _rebudget(state, rules, now)
    state["tasks"] = {k: v for k, v in state["tasks"].items() if v.get("updated", now) >= now - KEEP_S}
    state["notices"] = {k: v for k, v in state["notices"].items()
                        if v["status"] != "delivered" or v.get("ts", now) >= now - KEEP_S}
    return state


def _row_hard(row, state, rules, floor=None):
    """`floor` is the sweep floor or an item-201 reserve override reverified for this retry.
    The sweep's seat-specific minimum is checked separately and cannot be lowered by item 201."""
    if row["window_5h_used"] is not None and row["window_5h_used"] >= rules["pacing"]["window_5h_trigger"] - EPS:
        return "window_5h"
    reserve = _reserve(state, rules)
    if floor is not None and floor < reserve:
        spent = row["left"] <= floor + EPS          # reaching the floor stops: nothing under it is ever used
    else:
        spent = (row["left"] <= reserve + EPS if "credential_id" in row else row["left"] < reserve - EPS)
    return "weekly_reserve" if spent or row["left"] <= EPS else None


def _acc_hard(acc, state, rules, floor=None):
    """Hard limit of an account. An anonymous aggregate is free only if ONE of its rows is free on both windows."""
    if acc.get("rows"):
        reasons = [_row_hard(row, state, rules, floor) for row in acc["rows"]]
        if None in reasons:
            return None
        return "weekly_reserve" if all(r == "weekly_reserve" for r in reasons) else "window_5h"
    return _row_hard(acc, state, rules, floor)


def _acc_spent(acc, st, state, rules):
    """For rotation: nothing left for today (daily threshold hit, or at/under the weekly reserve). A 429 or 5h block
    with daily budget left is NOT spent: rotation never skips those."""
    if acc["left"] < _reserve(state, rules) - EPS or acc["left"] <= EPS:
        return True
    return st["budget"] is not None and st["consumed"] is not None and st["consumed"] >= st["budget"] - EPS


def _buckets(cand, rules):
    """Quota buckets one candidate draws on; they share account ids (Fable: anthropic AND anthropic-fable)."""
    bucket = rules["models"][cand["model"]].get("bucket") if cand["lane"] == "native" else None
    return [cand["pool"]] + ([bucket] if bucket else [])


def _account_rows(cand, pools, rules):
    """[(label, [row per bucket] or None if a bucket has no row for that account id)] in A, B order."""
    names = _buckets(cand, rules)
    if names[0] not in pools:
        return None
    out = []
    for acc in pools[names[0]]["accounts"]:
        rows = [(names[0], acc)]
        for extra in names[1:]:
            match = next((a for a in (pools.get(extra) or {}).get("accounts", []) if a["id"] == acc["id"]), None)
            rows = rows + [(extra, match)] if match else None
            if rows is None:
                break
        out.append((acc["label"], rows))
    return out

def _hard_limits(rows, state, rules, floors):
    for name, account in rows:
        if reason := _acc_hard(account, state, rules, floors.get(name)):
            return reason
    if len(rows) > 1 and rows[0][1].get("aggregate"):
        # A shared Anthropic row and its Fable row must both be usable; separate best rows prove nothing.
        usable = None
        for name, account in rows:
            ids = {row["id"] for row in account["rows"] if _row_hard(row, state, rules, floors.get(name)) is None}
            usable = ids if usable is None else usable & ids
            if not usable:
                return "weekly_reserve"
    return None


def _cand_status(cand, pools, state, rules, floors, minimums, only_account=None):
    """{known, trigger, hard, account}: the first account (A, then B) whose every bucket is free of hard limits and has
    daily budget left serves."""
    accounts = _account_rows(cand, pools, rules)
    strict = rules["models"][cand["model"]].get("require_fresh_quota")
    if strict and accounts is None:
        return {"known": False, "trigger": "codex_quota_unknown", "hard": True, "account": None}
    if cand["pool"] == "devin" and pools.devin_weeks is not None and accounts is None:
        return {"known": False, "trigger": "devin_quota_unknown", "hard": True, "account": None}
    if accounts is None:
        return {"known": False, "trigger": None, "hard": False, "account": None}
    # The native-only lane keeps the nominal reserve even in exhaustion mode; verified floors use the usual hard gate.
    hard_state = {} if strict and state["exhaustion_mode"] else state
    first_hard = soft_label = None
    for label, rows in accounts:
        if rows is None or (only_account is not None and label != only_account):
            continue                     # a bucket of this account is not reported: it cannot be proven usable
        account = rows[0][1]
        minimum = minimums.get(account["id"])
        if minimum is not None and account["left"] <= minimum + EPS:
            first_hard = first_hard or "weekly_reserve"
            continue
        if strict and account.get("week_left") is None:
            first_hard = first_hard or "codex_quota_unknown"
            continue
        hard = _hard_limits(rows, hard_state, rules, floors)
        if hard:
            first_hard = first_hard or hard
            continue
        # The daily budget is what lies above the reserve, so an account an override lets into the reserve, or that sits
        # exactly on it, has none: its floor is the only weekly limit there. Above it the daily threshold applies.
        soft = any(state["accounts"][_key(n, a)]["budget"] is not None and
                   state["accounts"][_key(n, a)]["consumed"] is not None and
                   state["accounts"][_key(n, a)]["consumed"] >= state["accounts"][_key(n, a)]["budget"] - EPS
                   for n, a in rows
                   if not (n in floors and a["left"] <= _reserve(hard_state, rules) + EPS))
        if soft:
            soft_label = soft_label or label
            continue
        return {"known": True, "trigger": None, "hard": False, "account": label}
    if soft_label:
        return {"known": True, "trigger": "daily_threshold", "hard": False, "account": soft_label}
    return {"known": True, "trigger": first_hard or "weekly_reserve", "hard": True, "account": None}


def _headroom(cand, pools, state, rules):
    """Unspent daily budget in seat-quota units, counting only usable seats and the tightest bucket per seat."""
    total = 0.0
    for _, rows in _account_rows(cand, pools, rules):
        if rows is None or _hard_limits(rows, state, rules, {}):
            continue
        left = math.inf
        for name, account in rows:
            pace = state["accounts"][_key(name, account)]
            if pace["budget"] is None or pace["consumed"] is None:
                return None
            left = min(left, pace["budget"] - pace["consumed"])
        total += max(0.0, left)
    return total


def _rotation_due(cands, state, pools, rules, now):
    """Owner rule (07/12, after the PR #5 review): rotate when every pool that can serve the waiting request is spent
    for the day. Pools that cannot serve it do not count; incomplete telemetry of one that can is no evidence."""
    if not cands:
        return False
    for cand in cands:
        for name in _buckets(cand, rules):
            if not _complete(name, pools, state, now):
                return False
            for acc in pools[name]["accounts"]:
                st = state["accounts"][_key(name, acc)]
                if st["budget"] is None or not _acc_spent(acc, st, state, rules):
                    return False
    return True


def _rotated(state, rules, now):
    rotated = copy.deepcopy(state)
    rotated["virtual_day"] += 1
    _rebudget(rotated, rules, now, reset_consumed=True)
    return rotated


# ---------------------------------------------------------------- the decision

def _resolve(family, current, rules, role=None):
    if (family == "minimax" or provider_of(current) == "minimax-code") and role is not None and role != "chore":
        raise GateError("MiniMax serves only chore, not %s (family %s, current %s)" % (role, family, current))
    if family not in rules["native_pool"]:
        raise GateError("unknown family %r (expected one of %s)" % (family, ", ".join(sorted(rules["native_pool"]))))
    key = routing.model_key(current, rules, family)
    if key is None:
        raise GateError("current selector %r is not in the routing model table" % current)
    model = rules["models"][key]
    if model["family"] != family:
        raise GateError("current selector %r is family %s, not family %s" % (current, model["family"], family))
    provider = provider_of(current)
    served = {provider_of(model["native"]): model["native"]}
    if model.get("devin"):
        served[provider_of(model["devin"])] = model["devin"]
    if provider not in served or model_of(served[provider]) != model_of(current):
        raise GateError("current selector %r is not served by a known pool for %s" % (current, key))
    return key


def _in_sweep_window(reset, now, cfg):
    return reset is not None and 0 < reset - now <= cfg["hours_before_reset"] * 3600.0


def _funded_sweep_credentials(cfg, bindings, now):
    """Map the approved local credential to its freshly identified vendor seat, never to a legacy unbound row."""
    seats = {seat for entry in cfg.get("funded_balance_exempt", ())
             if isinstance(seat := bindings.get(int(entry["seat"])), str)
             and now < datetime.fromisoformat(entry["expires"]).timestamp()}
    return {cid for cid, seat in bindings.items() if seat in seats} if seats else set()


def _sweep_eligible(reset, balance, cfg, now, funded):
    return _in_sweep_window(reset, now, cfg) and (
        devin.unfunded(balance) or (funded and balance is not None))


def _sweep(state, pools, rules, now, role, family, admission, funded, running_id=None):
    """Return the preferred seat and per-seat minimums; only a continuing turn can use the running floor."""
    cfg = rules["pacing"]["devin_sweep"]
    if role == "chore" or family not in cfg["families"]:
        return None, {}
    fallback = rules["fallback_pool"]
    floor = cfg["floor_left"]
    minimum = max(floor, cfg.get("entry_margin", .01)) if admission else floor
    latch = state.get("sweep")
    minimums = {}
    first = preferred = None
    for acc in (pools.get(fallback) or {}).get("accounts", []):
        reset = acc["reset_at"]
        if (acc.get("aggregate") or not _sweep_eligible(reset, acc.get("overage_balance"), cfg, now,
                                                       acc.get("credential_id") in funded)):
            continue
        minimums[acc["id"]] = minimum
        if ((running_id is not None and acc["credential_id"] != running_id)
                or acc["left"] <= minimum + EPS or _acc_hard(acc, {}, rules, floor)):
            continue
        first = first or acc
        if latch and _key(fallback, acc) == latch["key"] and now < latch["until"] \
                and abs(reset - latch["until"]) <= NEW_PERIOD_RESET_SHIFT:
            preferred = acc
    account = preferred or first
    state["sweep"] = {"key": _key(fallback, account), "until": account["reset_at"]} if account else None
    return account["label"] if account else None, minimums


def _route(ctx, state, pools, rules, sweep, minimums, cands, floors=None):
    """-> (candidate or None, reason, flags, account, funded). `None` means the step cannot run now (wait). `funded`:
    the candidate runs on proven daily budget (no limit hit), the only kind of run that justifies a virtual day.
    floors: {pool: floor} of verified reserve overrides, for the retry only."""
    on_devin, boundary = ctx["on_devin"], ctx["boundary"]
    model = rules["models"][ctx["key"]]
    flags = []
    native_c = [c for c in cands if c["lane"] == "native"]
    devin_c = [c for c in cands if c["lane"] == "devin"]
    if model.get("devin") and not devin_c:
        flags.append("context_over_devin_limit")
    if not any(c["model"] == ctx["key"] and c["lane"] == "native" for c in native_c):
        flags.extend(["context_over_model_limit", "needs_split"])
    current_base = ctx["current"].split(":")[0]

    def external_trigger(c):
        if ctx["weekly_error"] and ctx["failed_id"] is None and c["lane"] == "devin":
            return devin.WEEKLY_EXHAUSTED
        if ((ctx["rate_limited"] and c["pool"] == provider_of(ctx["current"]))
                or (ctx["model_error"] and c["selector"].split(":")[0] == current_base)):
            return "rate_limit_429"
        return None

    def status(c, only_account=None):
        if blocked := external_trigger(c):
            return {"known": blocked == "rate_limit_429", "trigger": blocked, "hard": True, "account": None}
        is_devin = c["lane"] == "devin"
        return _cand_status(c, pools, state, rules, floors or {}, minimums if is_devin else {},
                            (only_account or ctx["running_account"]) if is_devin else only_account)

    nat = [(c, status(c)) for c in native_c]
    nat_trigger = nat[0][1]["trigger"] if nat else None
    nat_ok = next(((c, st) for c, st in nat if st["known"] and st["trigger"] is None), None)
    if nat_ok is None:
        nat_ok = next(((c, st) for c, st in nat if not st["known"] and st["trigger"] is None), None)
        if nat_ok:
            flags.append("native_quota_unknown")
    dev_c = devin_c[0] if devin_c else None
    if ctx["running_stopped"] and nat_ok and nat_ok[1]["known"]:
        return nat_ok[0], devin.WEEKLY_EXHAUSTED, flags, nat_ok[1]["account"], nat_ok[1]["known"]
    if sweep is not None and dev_c and (boundary or on_devin) and not external_trigger(dev_c):
        # The selected seat bypasses daily pacing inside the sweep, but only real budget funds a day rotation.
        return dev_c, "devin_sweep", flags, sweep, status(dev_c, sweep)["trigger"] is None

    dev_st = status(dev_c) if dev_c else None
    if on_devin and not boundary:            # mid-task on Devin: stay, or wait; never back to native mid-task
        if dev_c is None:
            flags.append("needs_split")
            return None, "none", flags, None, False
        if dev_st["hard"] or not dev_st["known"]:
            return None, dev_st["trigger"] or "none", flags, None, False
        if dev_st["trigger"]:
            return None, dev_st["trigger"], flags, None, False   # Devin over its own daily threshold: checkpoint, wait
        return dev_c, "none", flags, dev_st["account"], True
    if nat_ok:
        if (ctx["share"] and boundary and ctx["family"] in ("gpt", "claude") and not state["exhaustion_mode"]
                and pools.devin_weeks is not None and dev_c and dev_c["model"] == ctx["key"]
                and nat_ok[1]["known"] and dev_st["known"] and dev_st["trigger"] is None
                and not devin.stale_ids(pools.devin_inventory, pools.devin_weeks, pools.devin_at, _reserve(state, rules))):
            native_headroom = _headroom(nat_ok[0], pools, state, rules)
            devin_headroom = _headroom(dev_c, pools, state, rules)
            if native_headroom is not None and devin_headroom is not None and devin_headroom > native_headroom + EPS:
                return dev_c, "devin_share", flags, dev_st["account"], True
        return (nat_ok[0], "none" if nat_ok[0] is native_c[0] else (nat_trigger or "none"), flags,
                nat_ok[1]["account"], nat_ok[1]["known"])
    if not native_c:
        return None, "none", flags, None, False
    if dev_c and dev_st["known"] and dev_st["trigger"] is None:
        return dev_c, nat_trigger, flags, dev_st["account"], True
    soft = next(((c, st) for c, st in nat if not st["hard"]), None)
    if soft and not devin_c and not (ctx["pin_current"] or model.get("require_fresh_quota")):
        # too big for Devin: stay native (flagged) or split; this runs on no budget, so it never justifies a new day
        return soft[0], nat_trigger, flags, soft[1]["account"], False
    return None, nat_trigger or "none", flags, None, False


def _system_exhausted(pools, rules):
    names = rules["pacing"]["exhaustion_pools"]
    return all(_week_spent(n, pools, {}, rules, 0.0) if n == "devin" and pools.devin_weeks is not None
               else n in pools and all(a["left"] <= EPS for a in pools[n]["accounts"]) for n in names)


def _pool_view(name, pool, state):
    rows = [state["accounts"][_key(name, acc)] for acc in pool["accounts"]]
    budgets = [r["budget"] for r in rows]
    unknown = state["anonymous_sets"][name]["unknown_day"] == state["day"]
    return {"left": round(pool["left"], 4), "reset_at": iso(pool["reset_at"]),
            "daily_budget": None if None in budgets else round(sum(budgets) / len(budgets), 4),
            "used_today": None if unknown or any(r["consumed"] is None for r in rows)
            else round(sum(r["consumed"] for r in rows) / len(rows), 4)}


def decide(role, family, current, task_id, pools, state, rules, now, rate_limited=False, boundary=False,
           context_tokens=None, model_error=False, notify=True, grants=None, weekly_error=False, failed_id=None,
           allow_devin_share=True, pin_current=False, running_id=None):
    """-> (decision, new_state, new events, detail). Pure: no I/O.
    rate_limited: the current provider answered 429 / usage limit (the whole pool); model_error: only the current
    model is unavailable (MiniMax-M4 -> M3.1 Flash in the same pool). notify=False suppresses new notices only,
    not quota decisions or pacing state transitions. grants: {pool: verified reserve override} for this role."""
    key = _resolve(family, current, rules, role)
    events = []
    state = _roll(state, pools, now, rules, events, notify)
    if pools.devin_weeks is not None:
        state["devin_weekly"] = [[cid, w.left, int(w.reset * 1000), int(w.at * 1000)]
                                 for cid, w in pools.devin_weeks.items()]
        state["devin_meter"] = pools.devin_meter
    level = routing.level_of(current, rules.get("default_level", "high"))
    cands = routing.candidates(key, rules, context_tokens or 0, level)
    if pin_current:
        cands = [c for c in cands if c["selector"] == current]
    fallback = rules["fallback_pool"]
    on_devin = provider_of(current) == fallback
    task = state["tasks"].get(task_id)
    running_stopped = running_id is not None and (running_id in pools.devin_stopped or (
        weekly_error and failed_id == running_id))
    if running_stopped:
        weekly_error, failed_id = True, running_id
    ctx = {"family": family, "key": key, "current": current, "on_devin": on_devin,
           "running_stopped": running_stopped,
           "boundary": running_id is None and not (weekly_error or pin_current) and (bool(boundary) or task is None),
           "pin_current": pin_current, "rate_limited": bool(rate_limited),
           "model_error": bool(model_error), "weekly_error": weekly_error, "failed_id": failed_id,
           "context_tokens": context_tokens, "share": allow_devin_share and rules.get("devin_share") is True}
    admission = ctx["boundary"] or not on_devin or weekly_error
    running_seat = None
    if running_id is not None and not admission:
        bindings = pools.devin_seats
        running_seat = next((a["credential_id"] for a in (pools.get(fallback) or {}).get("accounts", ())
                             if bindings[a["credential_id"]] == bindings.get(running_id)), running_id)
    ctx["running_account"] = str(running_seat) if running_seat is not None else None
    cfg = rules["pacing"]["devin_sweep"]
    funded = (_funded_sweep_credentials(cfg, pools.devin_seats or {}, now)
              if admission or running_seat is not None else set())
    rotated = False
    if _rotation_due(cands, state, pools, rules, now):
        # Try the new virtual day with the waiting request itself (429, model error, boundary, context, sweep). Commit
        # it only if that request then runs; otherwise keep the baseline and create no notice.
        # A new day must grant budget the waiting request can really use: an empty day (budget 0 at the reserve, or a
        # run that would only happen on the stay-native-unfunded path) changes nothing and sends nothing.
        trial = _rotated(state, rules, now)
        trial_sweep, trial_minimums = _sweep(trial, pools, rules, now, role, family, admission, funded, running_seat)
        trial_route = _route(ctx, trial, pools, rules, trial_sweep, trial_minimums, cands)
        if trial_route[0] is not None and trial_route[4]:
            state, rotated = trial, True
            if notify:
                subject, body = rotation_message(state, pools, now, rules)
                _notice(state, events, "rotate:%s:%d" % (state["day"], state["virtual_day"]), subject, body, now)
    sweep, minimums = _sweep(state, pools, rules, now, role, family, admission, funded, running_seat)
    cand, reason, flags, account, _ = _route(ctx, state, pools, rules, sweep, minimums, cands)
    swept = reason == "devin_sweep"
    override = None
    floor = _reserve(state, rules)
    # The reserve is touched only when the step could not run otherwise: normal pacing decides first, and every account
    # of the released pool must be measured (one without a weekly number might serve the step above its reserve).
    grants = {name: entry for name, entry in (grants or {}).items()
              if _week_spent(entry.get("while_exhausted"), pools, state, rules, 0.0)
              and _all_measured(name, pools, state)}
    if cand is None and grants:
        floors = {name: float(entry["floor"]) for name, entry in grants.items()}
        retry = _route(ctx, state, pools, rules, sweep, minimums, cands, floors)
        if retry[0] is not None and retry[0]["pool"] in grants:
            if retry[0]["pool"] == "devin":
                floor = min(floor, floors[retry[0]["pool"]])
            cand, reason, flags, account, _ = retry
            entry = grants[cand["pool"]]
            override = "%s/%s" % (entry["owner_item"], entry["owner_event"])
    target = None
    if cand is None:
        if not (weekly_error and failed_id is None) and _system_exhausted(pools, rules):
            action, reason = "exhausted", "all_exhausted"
            if notify:
                names = rules["pacing"]["exhaustion_pools"]
                _notice(state, events, "exhausted:%s" % _period(pools, names), "Hết quota tuần",
                        exhausted_message(state, pools, now, rules), now)
        else:
            action = "wait"
            if weekly_error:
                reason = devin.WEEKLY_EXHAUSTED
    else:
        if cand["selector"].split(":")[0] != current.split(":")[0]:
            target = cand["selector"]
        if rotated:
            action = "rotate_day"
            if reason != "devin_share":
                reason = "virtual_day"
        elif target is None or (on_devin and ctx["boundary"] and cand["lane"] == "native"):
            action = "continue"          # same selector, or a new task starting back on native
        else:
            action = "handoff"
        same = task is not None and task.get("pool") == cand["pool"]
        state["tasks"][task_id] = {"pool": cand["pool"], "family": family, "since": task["since"] if same else now,
                                   "updated": now}
    decision = {"schema": SCHEMA, "action": action, "role": role, "family": family, "current": current,
                "target": target, "reason": reason, "virtual_day": state["virtual_day"],
                "pools": {name: _pool_view(name, p, state) for name, p in sorted(pools.items())},
                "notify_nho": bool(events), "ts": iso(now)}
    if override:
        decision["reserve_override"] = override
    if running_stopped:
        decision["devin_stop"] = running_id
    if swept and admission:
        decision["devin_sweep"] = True  # includes a sweep reported as a virtual-day rotation
    credential = int(account) if cand and cand["pool"] == "devin" and pools.devin_weeks is not None else None
    if pools.devin_weeks is not None:
        inventory, weeks = pools.devin_inventory, pools.devin_weeks
        stale = devin.stale_ids(inventory, weeks, now, floor)
        if credential is not None and minimums:
            # OMP chooses the credential: apply the same eligibility predicate to every selectable alias.
            minimum = max(cfg["floor_left"], cfg.get("entry_margin", .01) if admission else 0)
            flagged = set(stale)
            for cid, week in weeks.items():
                if not devin.selectable(inventory, cid, now):
                    continue
                exempt = cid in funded
                if _sweep_eligible(week.reset, week.overage_balance, cfg, now, exempt):
                    if week.left <= minimum + EPS:
                        flagged.add(cid)
                elif swept and week.left <= floor + EPS:
                    flagged.add(cid)
            stale = sorted(flagged)
        if stale:
            decision["devin_stale_credentials"] = stale
            flags.append("devin_stale_credentials")
        if (weekly_error and credential is not None and failed_id in pools.devin_seats
                and not devin.selectable(inventory, failed_id, now)
                and all(cid in weeks and pools.devin_seats[cid] != pools.devin_seats.get(failed_id)
                        and weeks[cid].left > minimums.get(_devin_key(pools.devin_seats[cid]), floor) + EPS
                        for cid in inventory
                        if devin.selectable(inventory, cid, now)) and not stale):
            # OMP must actually skip the failed slot; excluding it only inside the gate is not enough for a retry.
            decision["devin_retry_safe"] = True
    # The gate never changes the family itself: `dispatch` may, at a task boundary, on this evidence.
    if (cand is None and not (weekly_error and failed_id is None) and family == "gpt" and role in routing.FLIP_ROLES
            and (evidence := _gpt_out(pools, state, rules))):
        decision["gpt_out"] = evidence
    detail ={"reserve": _reserve(state, rules), "exhaustion_mode": state["exhaustion_mode"],
              "ledger_flags": [],               # never a self-granted independence waiver (owner, round 4)
              "tests_required": True, "flags": list(dict.fromkeys(flags)), "boundary": ctx["boundary"],
              "sweep": sweep is not None, "candidates": [c["selector"] for c in cands],
              "pool": cand["pool"] if cand else None, "account": account if cand and account != "?" else None}
    if credential is not None:
        detail["credential_id"] = credential
    return decision, state, events, detail


# ---------------------------------------------------------------- messages for Nho

def _pct(value):
    return "%d%%" % round(100 * value) if value is not None else "?"


def projected_exhaustion(pool, now):
    """When the weekly window empties at this week's average burn rate, or None (no burn / not before reset)."""
    reset = pool.get("reset_at")
    if reset is None:
        return None
    elapsed = now - (reset - 7 * DAY)
    used = 1.0 - pool["left"]
    if elapsed <= 0 or used <= EPS:
        return None
    when = now + pool["left"] / (used / elapsed)
    return when if when < reset else None


def _pool_lines(state, pools, now):
    lines = []
    for name, pool in sorted(pools.items()):
        rows = [state["accounts"].get(_key(name, acc)) for acc in pool["accounts"]]
        rows = [r for r in rows if r]
        budgets = [r["budget"] for r in rows if r["budget"] is not None]
        when = projected_exhaustion(pool, now)
        lines.append("- %s: còn %s, ngưỡng ngày %s, đã dùng hôm nay %s, Reset %s, Dự báo cạn %s" % (
            name, _pct(pool["left"]), _pct(sum(budgets) / len(budgets)) if budgets else "?",
            _pct(sum(r["consumed"] for r in rows) / len(rows))
            if rows and all(r["consumed"] is not None for r in rows) else "không xác định",
            iso(pool["reset_at"], seconds=False) or "?",
            iso(when, seconds=False) if when else "không cạn trước reset"))
    return lines


def rotation_message(state, pools, now, rules=None):
    n = state["virtual_day"]
    body = ["Ngày ảo thứ %d (ngày lịch %s). Mọi pool, kể cả Devin, đã chạm ngưỡng ngày: mở ngày ảo mới, tính lại "
            "ngưỡng ngày theo số ngày tới reset của từng pool, chạy lại luật phân tuyến." % (
                n, state["day"]),
            "Chế độ cạn quota: %s." % ("có" if state.get("exhaustion_mode") else "không")]
    body += _pool_lines(state, pools, now)
    return "Xoay ngày ảo %d" % n, "\n".join(body)


def exhaustion_message(state, pools, now, rules):
    body = ["Anthropic, Codex và Devin đều dưới %s quota tuần: bật chế độ cạn quota. Dự phòng về 0 cho route của "
            "writer; review khác hãng KHÔNG tự miễn: không có reviewer khác hãng thì pick dừng (exit 4) chờ Nho quyết; "
            "test vẫn bắt buộc. Chế độ tắt ngay khi một pool quay lại từ %s trở lên." % (
                _pct(rules["pacing"]["reserve"]), _pct(rules["pacing"]["reserve"]))]
    return "\n".join(body + _pool_lines(state, pools, now))


def exhausted_message(state, pools, now, rules):
    names = rules["pacing"]["exhaustion_pools"]
    resets = [acc["reset_at"] for n in names if n in pools for acc in pools[n]["accounts"] if acc["reset_at"]]
    back = iso(min(resets), seconds=False) if resets else "?"
    body = ["Hết hẳn quota tuần (Anthropic, Codex, Devin) trước reset (ngày ảo %d). Có lại quota sớm nhất: %s." % (
        state["virtual_day"], back)]
    return "\n".join(body + _pool_lines(state, pools, now))


DELIVERED, REJECTED, UNKNOWN = "delivered", "rejected", "unknown"


def send_status(subject, body, key=None, runner=None):
    """One status message to bot Nho through the Orca CLI (ORCA overrides the binary). The idempotency key is already
    in the body (last line). -> 'delivered' (exit 0), 'rejected' (Orca answered ok:false, or it could not start), or
    'unknown' (timeout or an unreadable failure: the message may have been delivered, so it is never resent)."""
    runner = runner or subprocess.run
    fd, path = exclusive_temp(tempfile.gettempdir(), "quota-nho-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        cmd = [os.environ.get("ORCA", "orca"), "orchestration", "send", "--to", "bot:Nho", "--type", "status",
               "--subject", subject, "--body-file", path, "--json"]
        try:
            result = runner(cmd, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as exc:
            print("quota: send to Nho timed out (result unknown): %s" % exc, file=sys.stderr)
            return UNKNOWN
        except OSError as exc:
            print("quota: send to Nho could not start: %s" % exc, file=sys.stderr)
            return REJECTED
        if result.returncode == 0:
            return DELIVERED
        print("quota: send to Nho failed: %s" % (result.stderr or result.stdout).strip()[:300], file=sys.stderr)
        try:
            answer = json.loads(result.stdout)
        except ValueError:
            return UNKNOWN
        return REJECTED if isinstance(answer, dict) and answer.get("ok") is False else UNKNOWN
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def call_sender(sender, subject, body, key):
    """Normalise a sender's answer: True/'delivered', False/'rejected', anything else or an exception 'unknown'.
    Senders taking (subject, body, key) receive the idempotency key."""
    import inspect
    try:
        try:
            takes_key = len(inspect.signature(sender).parameters) >= 3
        except (TypeError, ValueError):
            takes_key = False
        answer = sender(subject, body, key) if takes_key else sender(subject, body)
    except Exception as exc:  # the message may or may not have gone out
        print("quota: sender raised (result unknown): %s" % exc, file=sys.stderr)
        return UNKNOWN
    if answer is True or answer == DELIVERED:
        return DELIVERED
    if answer is False or answer == REJECTED:
        return REJECTED
    return UNKNOWN


# ---------------------------------------------------------------- state files, the gate and the outbox

def load_state(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("schema") == STATE_SCHEMA else None


def write_state(path, state):
    """Atomic: exclusive temp file in the same directory, fsync, mode 0600, rename over the old file."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = exclusive_temp(directory, ".quota-state-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, sort_keys=True, indent=1)
            handle.flush()
            os.fchmod(handle.fileno(), 0o600)
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class _Locked:
    """Exclusive lock on <path>.lock for the whole read-decide-send-write cycle."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), mode=0o700, exist_ok=True)
        self.handle = open(self.path + ".lock", "a")
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.handle, fcntl.LOCK_UN)
        self.handle.close()


def _deliver(state, path, sender):
    """Send every pending notice, oldest first, with its idempotency key. delivered -> done; rejected -> stays pending
    (retried next run); unknown -> 'unconfirmed', never resent automatically (no duplicate), reported until Nho or the
    owner confirms. The state is persisted after every attempt."""
    for notice_id, notice in sorted(state["notices"].items(), key=lambda kv: kv[1].get("ts", 0)):
        if notice["status"] != "pending":
            continue
        notice["status"] = "in_flight"                  # on disk BEFORE the I/O: a crash here is never resent
        write_state(path, state)
        outcome = call_sender(sender, notice["subject"], notice["body"], notice_id)
        notice["status"] = {DELIVERED: "delivered", UNKNOWN: "unconfirmed"}.get(outcome, "pending")
        notice["attempts"] = notice.get("attempts", 0) + 1
        write_state(path, state)


def _pending(state, status="pending"):
    return [n["subject"] for n in sorted(state["notices"].values(), key=lambda n: n.get("ts", 0))
            if n["status"] == status]


def run_gate(role, family, current, task_id, usage, rules, state_path=None, now=None, sender=None, dry_run=False,
             rate_limited=False, boundary=False, context_tokens=None, with_detail=False, model_error=False, notify=True,
             weekly_error=False, failed_id=None, allow_devin_share=True, pin_current=False, running_id=None):
    """Decide with the persisted state. dry_run reads state but writes nothing and sends nothing.
    notify=False also leaves pending notices unsent; detail still reports them."""
    path = state_path or default_state_path()
    clock = now_ts if now is None else lambda: now
    key = _resolve(family, current, rules, role)         # refuse bad input before any lock, decision or state change
    if running_id is not None and (not devin.credential_id(running_id) or provider_of(current) != "devin"
                                   or (weekly_error and running_id != failed_id) or rate_limited):
        raise GateError("running credential requires a Devin selector and must match any recorded weekly stop")
    if weekly_error and (provider_of(current) != "devin" or rate_limited):
        raise GateError("weekly_exhausted requires a Devin selector, not a provider-wide rate limit")
    pools = parse_usage(usage, rules)
    if not pools:
        raise UsageError("omp usage reported no known pool")
    from . import reserve_override                       # it imports this module
    overrides = reserve_override.default_path(path)
    verified = reserve_override.grants(role, rules, clock(), overrides)     # asks Orca, so before the lock

    def step():
        at = clock()        # the time of the decision: a wait for the lock or for Orca never stretches a grant
        reading = parse_usage(_fresh_codex_usage(usage, at), rules) if rules["models"][key].get(
            "require_fresh_quota") else pools
        state = load_state(path)
        cfg = rules["pacing"]["devin_sweep"]
        admitted = (running_id is not None or weekly_error or provider_of(current) != "devin" or
                    (not pin_current and (boundary or task_id not in (state or {}).get("tasks", {}))))
        sweep_cfg = cfg if admitted and role != "chore" and family in cfg["families"] else None
        measured = _gate_pools(reading, usage, at, failed_id, (state or {}).get("devin_meter"), sweep_cfg)
        return decide(role, family, current, task_id, measured, state, rules, at, rate_limited=rate_limited,
                      boundary=boundary, context_tokens=context_tokens, model_error=model_error, notify=notify,
                      weekly_error=weekly_error, failed_id=failed_id, running_id=running_id,
                      grants=reserve_override.still_valid(verified, at, overrides), allow_devin_share=allow_devin_share,
                      pin_current=pin_current)
    if dry_run:
        decision, state, events, detail = step()
    else:
        with _Locked(path):
            decision, state, events, detail = step()
            write_state(path, state)
            if notify:
                _deliver(state, path, sender or send_status)
    detail = dict(detail, events=[e["subject"] for e in events], notify_pending=_pending(state),
                  notify_unconfirmed=_pending(state, "unconfirmed"))
    return (decision, detail) if with_detail else decision


def observe_devin_stops(usage, credential):
    """Record fresh Devin telemetry for a running attempt without advancing task pacing or sending notices."""
    path = default_state_path()
    with _Locked(path):
        now = now_ts()
        state = load_state(path) or new_state()
        cfg = load_rules()["pacing"]["devin_sweep"]
        _, _, _, meter, stopped = _measure_devin(usage, now, state.get("devin_meter"), sweep_cfg=cfg)
        if meter != state.get("devin_meter", {}):
            state["devin_meter"] = meter
            write_state(path, state)
    return credential in stopped


# ---------------------------------------------------------------- script-only quota alert (replaces the hourly LLM run)

def alert_state_path():
    return os.environ.get("QUOTA_ALERT_STATE") or os.path.join(HOME, ".conductor", "quota-alert-state.json")


def alert_reading(pools, rules):
    """Which accounts are under the weekly reserve or over the 5-hour trigger. Keys are stable ('<pool>:<account id>',
    the ambiguous aggregate included) so a label that shifts when an account is missing never moves an alert; `names`
    maps a key to its display label. `seen` lists, per window, the keys that have a number in this reading."""
    reserve, trigger = float(rules["pacing"]["reserve"]), float(rules["pacing"]["window_5h_trigger"])
    left, low, high, names = {}, [], [], {}
    seen = {"low": [], "window_5h_high": []}
    for name, pool in sorted(pools.items()):
        per_account = len(pool["accounts"]) > 1 or bool(rules["pools"][name].get("account_order"))
        for row in pool["accounts"]:
            key = "%s:%s" % (name, row["id"])
            names[key] = "%s:%s" % (name, row["label"]) if per_account or row["label"] == "?" else name
            left[key] = round(row["left"], 4)
            seen["low"].append(key)
            if row["left"] < reserve - EPS:
                low.append(key)
            if row.get("window_5h_used") is not None:
                seen["window_5h_high"].append(key)
                if row["window_5h_used"] >= trigger - EPS:
                    high.append(key)
    return {"left": left, "low": sorted(low), "window_5h_high": sorted(high), "seen": seen, "names": names,
            "unknown": sorted(set(rules["pools"]) - set(pools)), "all_low": exhaustion_now(pools, rules)}


def alert_message(reading, previous, rules, now):
    stamp = (datetime.fromtimestamp(now, timezone.utc) + timedelta(hours=float(
        rules["pacing"].get("day_utc_offset_hours", 0)))).strftime("%d/%m %H:%M")
    prev = previous or {}
    names = dict(prev.get("names") or {}, **reading.get("names", {}))
    show = lambda keys: ", ".join(sorted(names.get(k, k.split(":")[0]) for k in keys or [])) or "không"
    lines = ["[Nho · Quota · %s] thay đổi ngưỡng (script, không gọi LLM)" % stamp,
             "Dưới %s tuần: %s (trước: %s)" % (_pct(rules["pacing"]["reserve"]), show(reading["low"]),
                                              show(prev.get("low"))),
             "Cửa sổ 5h ≥ %s: %s" % (_pct(rules["pacing"]["window_5h_trigger"]), show(reading["window_5h_high"])),
             "Còn lại: " + ", ".join("%s %s" % (names.get(k, k), _pct(v)) for k, v in sorted(
                 reading["left"].items(), key=lambda kv: names.get(kv[0], kv[0])))]
    if reading["unknown"]:
        lines.append("Không đọc được: %s (giữ nguyên cảnh báo cũ của các pool này)" % ", ".join(reading["unknown"]))
    if reading["all_low"]:
        lines.append("Anthropic, Codex và Devin đều dưới ngưỡng: chế độ cạn quota (dự phòng về 0 cho writer; review khác "
                     "hãng không tự miễn, Nho quyết khi không còn reviewer khác hãng; test vẫn bắt buộc).")
    return "\n".join(lines)


ALERT_KEYS = ("low", "window_5h_high", "all_low")


def run_alert(usage, rules, path=None, now=None, sender=None, send=False, print_only=False):
    """-> (exit code, text). 0: the low/5h sets changed and the alert was delivered; 1: unchanged (silent);
    5: changed but the send failed (retried next run). The first run with nothing low is a silent baseline. A pool
    missing from the reading keeps its previous alert keys (unknown is not recovered). Read, compare, send and write
    happen under one lock, so concurrent runs send one alert per change."""
    path = path or alert_state_path()
    now = now_ts() if now is None else now
    pools = parse_usage(usage, rules)
    if not pools:
        raise UsageError("omp usage reported no known pool")
    reading = alert_reading(pools, rules)
    if print_only:
        return 0, json.dumps(reading, indent=1)
    with _Locked(path):
        previous = load_state(path)
        delivered = (previous or {}).get("delivered")
        if isinstance(previous, dict) and previous.get("in_flight"):
            # a previous run died while sending: its result is unknown, so it is never resent
            print("quota-alert: a previous alert was being sent when the run stopped; not resent (check Nho's inbox)",
                  file=sys.stderr)
            previous["delivered"] = previous.pop("in_flight")
            delivered = previous["delivered"]
        if previous and isinstance(previous.get("seen"), dict):
            # Per window: a key without a new number in that window keeps its previous alert; it clears only when the
            # same account and window report a number that proves recovery.
            for field in ("low", "window_5h_high"):
                unseen = set(previous["seen"].get(field) or []) - set(reading["seen"][field])
                carried = [k for k in previous.get(field) or [] if k not in reading["seen"][field]]
                reading[field] = sorted(set(reading[field]) | set(carried))
                reading["seen"][field] = sorted(set(reading["seen"][field]) | unseen)
            reading["names"] = dict(previous.get("names") or {}, **reading["names"])
            # weekly exhaustion is judged on weekly numbers only: a missing 5h number says nothing about it
            weekly_unseen = set(previous["seen"].get("low") or []) - set(reading["seen"]["low"])
            incomplete = {k.split(":")[0] for k in weekly_unseen} | set(reading["unknown"])
            if incomplete & set(rules["pacing"]["exhaustion_pools"]):
                reading["all_low"] = bool(previous.get("all_low"))
        signature = {k: reading[k] for k in ALERT_KEYS}
        if previous is None and not (reading["low"] or reading["window_5h_high"] or reading["all_low"]):
            delivered = signature                     # first run, nothing to report: silent baseline
        keep = dict(schema=STATE_SCHEMA, seen=reading["seen"], names=reading["names"], ts=iso(now))
        if delivered == signature:
            write_state(path, dict(signature, delivered=delivered, **keep))
            return 1, ""
        text = alert_message(reading, delivered, rules, now)
        outcome = DELIVERED
        if send:
            key = "alert:" + hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()[:12]
            text = "%s\nMã thông báo (idempotency): %s" % (text, key)
            write_state(path, dict(signature, delivered=delivered, in_flight=signature, **keep))   # before the I/O
            outcome = call_sender(sender or send_status, "Cảnh báo quota", text, key)
        # rejected: keep the old delivered state (retried next run); unknown: never resend, but exit 5
        new_delivered = delivered if outcome == REJECTED else signature
        write_state(path, dict(signature, delivered=new_delivered, **keep))
        if outcome == UNKNOWN:
            print("quota-alert: send result unknown, not resent (check Nho's inbox)", file=sys.stderr)
        return (0 if outcome == DELIVERED else 5), text
