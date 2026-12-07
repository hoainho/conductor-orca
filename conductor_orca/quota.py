"""Quota pacing gate: live quota per pool and account, dynamic daily thresholds, native -> Devin triggers, Devin sweep,
virtual-day rotation and quota-exhaustion mode (owner rules 2026-12-07, ~/.orca/bots/nho/memory/conductor-strategy.md).

No LLM is called here. `decide` is pure (pools, state, rules, now in; decision, state, new events, detail out);
`run_gate` adds the state file (under ~/.conductor, written atomically under a lock) and the Nho outbox: a notice is
queued in the state with a stable id and marked delivered only after the sender succeeded, all under the same lock, so
it is neither lost nor sent twice by concurrent gates.

Decision JSON (shared contract, schema 1):
  {"schema":1,"action":"continue|handoff|wait|rotate_day|exhausted","role","family","current","target","reason",
   "virtual_day","pools":{pool:{"left","reset_at","daily_budget","used_today"}},"notify_nho","ts"}
`target` is the selector the next step must run on, or null to stay on `current`. A handoff never changes the model
family (the chore chain end, MiniMax -> devin Claude Haiku 5.5, is the owner's one exception) and a task never returns
to its native pool mid-task: that happens only at a task boundary.
"""
import copy
import fcntl
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

from .common import HOME, exclusive_temp, model_of, provider_of
from . import routing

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
        return json.load(f)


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
    out = []
    for index, acc in sorted(known, key=lambda row: row[0]):
        acc["label"] = labels[index] if index < len(labels) else "A%d" % index
        out.append(acc)
    for position, (_, acc) in enumerate(sorted(other, key=lambda row: row[1]["id"])):
        acc["label"] = ("X%d" % (position + 1)) if prefixes else chr(ord("A") + position)
        out.append(acc)
    return out


def parse_usage(raw, rules):
    """{pool: {left, reset_at, window_5h_used, accounts:[{id,label,left,reset_at,window_5h_used}]}}. Pools are the
    providers in rules['pools'] (xAI and anything else is ignored). `id` is a hash of the provider account identity;
    emails never leave this function. Pool `left` is the mean of its accounts, `reset_at` the soonest."""
    cfg = rules["pools"]
    accounts = {name: [] for name in cfg}
    for row, entry in enumerate((raw or {}).get("reports") or []):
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
        if week is not None:
            left = _left(week)
        elif meta.get("limitReached") is True or meta.get("allowed") is False:
            left = 0.0
        else:
            continue
        if meta.get("limitReached") is True:
            left = 0.0
        identity = meta.get("accountId") or meta.get("email") or "row%d" % row
        base = {"id": hashlib.sha256(("%s|%s" % (provider, identity)).encode()).hexdigest()[:12],
                "_email": meta.get("email"), "window_5h_used": 1.0 - _left(h5) if h5 is not None else None}
        accounts[provider].append(dict(base, left=max(0.0, min(1.0, left)), reset_at=_reset(week) if week else None))
        for name, value in cfg.items():
            if value.get("bucket_of") == provider and fable is not None:
                accounts[name].append(dict(base, left=max(0.0, min(1.0, _left(fable))), reset_at=_reset(fable)))
    pools = {}
    for name, rows in accounts.items():
        if not rows:
            continue
        rows = _label(rows, cfg[name])
        resets = [a["reset_at"] for a in rows if a["reset_at"] is not None]
        used = [a["window_5h_used"] for a in rows if a["window_5h_used"] is not None]
        pools[name] = {"left": sum(a["left"] for a in rows) / len(rows), "reset_at": min(resets) if resets else None,
                       "window_5h_used": min(used) if used else None, "accounts": rows}
    return pools


def read_live_usage():
    """`omp usage --json`, the same read `bin/pick` does (OMP overrides the binary)."""
    from .picker import NoChoiceError, _run_json
    try:
        return _run_json([os.environ.get("OMP", "omp"), "usage", "--json"], "omp usage")
    except NoChoiceError as exc:
        raise UsageError(str(exc))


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
            "sweep": None, "tasks": {}, "notices": {}}


def _reserve(state, rules):
    return 0.0 if state.get("exhaustion_mode") else float(rules["pacing"]["reserve"])


def _key(pool, acc):
    return "%s/%s" % (pool, acc["id"])


def _budget(st, state, rules, now):
    return daily_budget(st["last_left"], st["reset_at"], now, _reserve(state, rules),
                        state["virtual_day"] - st["vday_base"])


def _rebudget(state, rules, now, reset_consumed=False):
    for st in state["accounts"].values():
        if reset_consumed:
            st["consumed"] = 0.0
        st["budget"] = _budget(st, state, rules, now)


def _new_period(st, acc):
    if acc["reset_at"] is not None and st["reset_at"] is not None \
            and acc["reset_at"] - st["reset_at"] > NEW_PERIOD_RESET_SHIFT:
        return True
    return acc["left"] > st["last_left"] + NEW_PERIOD_LEFT_JUMP


def _observe(state, pools, rules, now):
    """Fold one reading into the per-account state. Accounts missing from the reading keep their baseline."""
    for name, pool in pools.items():
        for acc in pool["accounts"]:
            key = _key(name, acc)
            st = state["accounts"].get(key)
            if st is None or _new_period(st, acc):
                st = state["accounts"][key] = {"pool": name, "label": acc["label"], "last_left": acc["left"],
                                               "reset_at": acc["reset_at"], "consumed": 0.0,
                                               "vday_base": state["virtual_day"], "seen": now}
                st["budget"] = _budget(st, state, rules, now)
                continue
            st["consumed"] += max(0.0, st["last_left"] - acc["left"])
            st.update(last_left=acc["left"], reset_at=acc["reset_at"], label=acc["label"], seen=now)
            if st["budget"] is None:
                st["budget"] = _budget(st, state, rules, now)
    state["accounts"] = {k: v for k, v in state["accounts"].items() if v["seen"] >= now - KEEP_S}


def _provider_low(pool, reserve):
    return all(acc["left"] < reserve - EPS for acc in pool["accounts"])


def _period(pools, names):
    return "-".join(str(int(pools[n]["reset_at"] // 3600)) if n in pools and pools[n]["reset_at"] else "?"
                    for n in names)


def _notice(state, events, notice_id, subject, body, now):
    if notice_id in state["notices"]:
        return
    state["notices"][notice_id] = {"subject": subject, "body": body, "status": "pending", "ts": now}
    events.append({"id": notice_id, "type": "status", "to": "bot:Nho", "subject": subject, "body": body})


def _roll(state, pools, now, rules, events):
    if not isinstance(state, dict) or state.get("schema") != STATE_SCHEMA:
        state = new_state()
    state = copy.deepcopy(state)
    for key, value in new_state().items():
        state.setdefault(key, copy.deepcopy(value))
    _observe(state, pools, rules, now)
    today = day_key(now, rules)
    if state["day"] != today:
        state["day"], state["virtual_day"] = today, 0
        for st in state["accounts"].values():
            st["vday_base"] = 0
        _rebudget(state, rules, now, reset_consumed=True)
    # Exhaustion mode (playbook 26/11): all of Anthropic, Codex, Devin strictly under the reserve; it ends as soon as one
    # of them is back at or over it. Missing readings prove neither.
    names = rules["pacing"]["exhaustion_pools"]
    reserve = float(rules["pacing"]["reserve"])
    if not state["exhaustion_mode"] and all(n in pools and _provider_low(pools[n], reserve) for n in names):
        state["exhaustion_mode"] = True
        _rebudget(state, rules, now)
        _notice(state, events, "exhaustion:%s" % _period(pools, names), "Chế độ cạn quota",
                exhaustion_message(state, pools, now, rules), now)
    elif state["exhaustion_mode"] and any(n in pools and not _provider_low(pools[n], reserve) for n in names):
        state["exhaustion_mode"] = False
        _rebudget(state, rules, now)
    state["tasks"] = {k: v for k, v in state["tasks"].items() if v.get("updated", now) >= now - KEEP_S}
    state["notices"] = {k: v for k, v in state["notices"].items()
                        if v["status"] == "pending" or v.get("ts", now) >= now - KEEP_S}
    return state


def _acc_hard(acc, state, rules):
    if acc["window_5h_used"] is not None and acc["window_5h_used"] >= rules["pacing"]["window_5h_trigger"] - EPS:
        return "window_5h"
    if acc["left"] < _reserve(state, rules) - EPS or acc["left"] <= EPS:
        return "weekly_reserve"
    return None


def _acc_spent(acc, st, state, rules):
    """For rotation: this account has nothing left for today (daily threshold hit, or at/under the weekly reserve)."""
    if acc["left"] < _reserve(state, rules) - EPS or acc["left"] <= EPS:
        return True
    return st["budget"] is not None and st["consumed"] >= st["budget"] - EPS


def _rotation_due(state, pools, rules):
    """Every participating pool (Anthropic, Fable, Codex, MiniMax, Devin) is present, has known budgets and is spent."""
    for name in rules["pacing"]["rotation_pools"]:
        if name not in pools:
            return False
        for acc in pools[name]["accounts"]:
            st = state["accounts"][_key(name, acc)]
            if st["budget"] is None or not _acc_spent(acc, st, state, rules):
                return False
    return True


def _maybe_rotate(state, pools, rules, now, events):
    if not _rotation_due(state, pools, rules):
        return False
    rotated = copy.deepcopy(state)
    rotated["virtual_day"] += 1
    _rebudget(rotated, rules, now, reset_consumed=True)
    helps = any((st["budget"] or 0) > EPS for st in rotated["accounts"].values()
                if st["pool"] in rules["pacing"]["rotation_pools"])
    if not helps:
        return False
    state.clear()
    state.update(rotated)
    subject, body = rotation_message(state, pools, now, rules)
    _notice(state, events, "rotate:%s:%d" % (state["day"], state["virtual_day"]), subject, body, now)
    return True


# ---------------------------------------------------------------- the decision

def _status(names, pools, state, rules, rate_limited):
    """Combined status of the buckets a model draws on (Fable: anthropic AND anthropic-fable).
    {known, trigger, hard, account}: the first account (A, then B) with no hard limit and daily budget left serves."""
    if rate_limited:
        return {"known": all(n in pools for n in names), "trigger": "rate_limit_429", "hard": True, "account": None}
    out = {"known": True, "trigger": None, "hard": False, "account": None}
    for index, name in enumerate(names):
        if name not in pools:
            out["known"] = False
            continue
        first_hard = soft_label = ok_label = None
        for acc in pools[name]["accounts"]:
            hard = _acc_hard(acc, state, rules)
            if hard:
                first_hard = first_hard or hard
                continue
            st = state["accounts"][_key(name, acc)]
            if st["budget"] is not None and st["consumed"] >= st["budget"] - EPS:
                soft_label = soft_label or acc["label"]
                continue
            ok_label = acc["label"]
            break
        if ok_label is None and soft_label is None:
            out.update(trigger=first_hard, hard=True)
            return out
        if ok_label is None and not out["trigger"]:
            out["trigger"] = "daily_threshold"
        if index == 0:
            out["account"] = ok_label or soft_label
    return out


def _resolve(family, current, rules):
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


def _sweep(state, pools, rules, now, family, rate_limited_devin):
    """Devin sweep: one Devin account with 0 < reset - now <= 36 h and > 30% left latches the sweep until that reset.
    -> (active, account label)."""
    cfg = rules["pacing"]["devin_sweep"]
    fallback = rules["fallback_pool"]
    latch = state.get("sweep")
    if latch and now >= latch["until"]:
        latch = None
    if latch is None and fallback in pools:
        for acc in pools[fallback]["accounts"]:
            reset = acc["reset_at"]
            if reset is not None and 0 < reset - now <= cfg["hours_before_reset"] * 3600.0 \
                    and acc["left"] > cfg["min_left"] + EPS and not _acc_hard(acc, state, rules):
                latch = {"key": _key(fallback, acc), "until": reset}
                break
    state["sweep"] = latch
    if latch is None or family not in cfg["families"] or rate_limited_devin or fallback not in pools:
        return False, None
    for acc in pools[fallback]["accounts"]:
        if _key(fallback, acc) == latch["key"] and not _acc_hard(acc, state, rules):
            return True, acc["label"]
    return False, None


def _route(ctx, state, pools, rules, sweep):
    """-> (pool or None, reason, flags, account). `None` means the step cannot run now (wait)."""
    family, key, on_devin, boundary = ctx["family"], ctx["key"], ctx["on_devin"], ctx["boundary"]
    model = rules["models"][key]
    native = rules["native_pool"][family]
    fallback = rules["fallback_pool"]
    buckets = [native] + ([model["bucket"]] if model.get("bucket") else [])
    tokens = ctx["context_tokens"]
    flags = []
    native_ok_ctx = tokens is None or tokens <= routing.context_limit(model["native"], rules)
    devin_ok_ctx = bool(model.get("devin")) and (
        tokens is None or tokens <= routing.context_limit(model["devin"], rules))
    if model.get("devin") and not devin_ok_ctx:
        flags.append("context_over_devin_limit")
    if not native_ok_ctx:
        flags.extend(["context_over_model_limit", "needs_split"])
    nat = _status(buckets, pools, state, rules, ctx["rate_limited"] and not on_devin)
    dev = _status([fallback], pools, state, rules, ctx["rate_limited"] and on_devin)
    if not nat["known"]:
        flags.append("native_quota_unknown")
    if on_devin and not boundary:            # mid-task on Devin: stay, or wait; never back to native mid-task
        if not devin_ok_ctx:
            flags.append("needs_split")
            return None, "none", flags, None
        if dev["hard"] or not dev["known"]:
            return None, dev["trigger"] or "none", flags, None
        return fallback, "devin_sweep" if sweep[0] else (dev["trigger"] or "none"), flags, sweep[1] or dev["account"]
    if boundary and sweep[0] and devin_ok_ctx and not dev["hard"]:
        return fallback, "devin_sweep", flags, sweep[1]
    if not native_ok_ctx:
        return None, "none", flags, None
    if nat["trigger"] is None:
        return native, "none", flags, nat["account"]
    if devin_ok_ctx and dev["known"] and dev["trigger"] is None:
        return fallback, nat["trigger"], flags, dev["account"]
    if not nat["hard"] and not devin_ok_ctx:
        return native, nat["trigger"], flags, nat["account"]   # too big for Devin: stay native (flagged) or split
    return None, nat["trigger"], flags, None


def _system_exhausted(pools, rules):
    names = rules["pacing"]["exhaustion_pools"]
    return all(n in pools and all(a["left"] <= EPS for a in pools[n]["accounts"]) for n in names)


def _pool_view(name, pool, state):
    rows = [state["accounts"][_key(name, acc)] for acc in pool["accounts"]]
    budgets = [r["budget"] for r in rows]
    return {"left": round(pool["left"], 4), "reset_at": iso(pool["reset_at"]),
            "daily_budget": None if None in budgets else round(sum(budgets) / len(budgets), 4),
            "used_today": round(sum(r["consumed"] for r in rows) / len(rows), 4)}


def decide(role, family, current, task_id, pools, state, rules, now, rate_limited=False, boundary=False,
           context_tokens=None):
    """-> (decision, new_state, new events, detail). Pure: no I/O."""
    key = _resolve(family, current, rules)
    events = []
    state = _roll(state, pools, now, rules, events)
    rotated = _maybe_rotate(state, pools, rules, now, events)
    fallback = rules["fallback_pool"]
    on_devin = provider_of(current) == fallback
    sweep = _sweep(state, pools, rules, now, family, rate_limited and on_devin)
    task = state["tasks"].get(task_id)
    ctx = {"family": family, "key": key, "on_devin": on_devin, "boundary": bool(boundary) or task is None,
           "rate_limited": bool(rate_limited), "context_tokens": context_tokens}
    pool, reason, flags, account = _route(ctx, state, pools, rules, sweep)
    native = rules["native_pool"][family]
    level = routing.level_of(current, rules.get("default_level", "high"))
    native_sel = routing.selector_for(key, rules, "native", level)
    devin_sel = routing.selector_for(key, rules, "devin", level)
    current_pool = fallback if on_devin else native
    target = None
    if pool is None:
        if _system_exhausted(pools, rules):
            action, reason = "exhausted", "all_exhausted"
            names = rules["pacing"]["exhaustion_pools"]
            _notice(state, events, "exhausted:%s" % _period(pools, names), "Hết quota tuần",
                    exhausted_message(state, pools, now, rules), now)
        else:
            action = "wait"
    else:
        if pool != current_pool:
            target = devin_sel if pool == fallback else native_sel
        if rotated:
            action, reason = "rotate_day", "virtual_day"
        elif target is not None and pool == fallback:
            action = "handoff"
        else:
            action = "continue"
        same = task is not None and task.get("pool") == pool
        state["tasks"][task_id] = {"pool": pool, "family": family, "since": task["since"] if same else now,
                                   "updated": now}
    decision = {"schema": SCHEMA, "action": action, "role": role, "family": family, "current": current,
                "target": target, "reason": reason, "virtual_day": state["virtual_day"],
                "pools": {name: _pool_view(name, p, state) for name, p in sorted(pools.items())},
                "notify_nho": bool(events), "ts": iso(now)}
    detail = {"reserve": _reserve(state, rules), "exhaustion_mode": state["exhaustion_mode"],
              "ledger_flags": ["independence_waived_quota"] if state["exhaustion_mode"] else [],
              "tests_required": True, "flags": list(dict.fromkeys(flags)), "boundary": ctx["boundary"],
              "sweep": sweep[0], "native": native_sel, "devin": devin_sel, "pool": pool,
              "account": account if pool is not None else None}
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
            _pct(sum(r["consumed"] for r in rows) / len(rows)) if rows else "?",
            iso(pool["reset_at"], seconds=False) or "?",
            iso(when, seconds=False) if when else "không cạn trước reset"))
    return lines


def rotation_message(state, pools, now, rules=None):
    n = state["virtual_day"]
    body = ["Ngày ảo thứ %d (ngày lịch %s). Mọi pool, kể cả Devin, đã chạm ngưỡng ngày: mở ngày ảo mới, tính lại "
            "ngưỡng ngày theo số ngày tới reset của từng pool, chạy lại luật (native trước, Devin sau)." % (
                n, state["day"]),
            "Chế độ cạn quota: %s." % ("có" if state.get("exhaustion_mode") else "không")]
    body += _pool_lines(state, pools, now)
    return "Xoay ngày ảo %d" % n, "\n".join(body)


def exhaustion_message(state, pools, now, rules):
    body = ["Anthropic, Codex và Devin đều dưới %s quota tuần: bật chế độ cạn quota. Dự phòng về 0; review khác hãng "
            "được miễn (ledger flag independence_waived_quota); test vẫn bắt buộc. Chế độ tắt ngay khi một pool "
            "quay lại từ %s trở lên." % (_pct(rules["pacing"]["reserve"]), _pct(rules["pacing"]["reserve"]))]
    return "\n".join(body + _pool_lines(state, pools, now))


def exhausted_message(state, pools, now, rules):
    names = rules["pacing"]["exhaustion_pools"]
    resets = [acc["reset_at"] for n in names if n in pools for acc in pools[n]["accounts"] if acc["reset_at"]]
    back = iso(min(resets), seconds=False) if resets else "?"
    body = ["Hết hẳn quota tuần (Anthropic, Codex, Devin) trước reset (ngày ảo %d). Có lại quota sớm nhất: %s." % (
        state["virtual_day"], back)]
    return "\n".join(body + _pool_lines(state, pools, now))


def send_status(subject, body, runner=None):
    """One status message to bot Nho through the Orca CLI (ORCA overrides the binary). Returns True on success."""
    runner = runner or subprocess.run
    fd, path = exclusive_temp(tempfile.gettempdir(), "quota-nho-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        cmd = [os.environ.get("ORCA", "orca"), "orchestration", "send", "--to", "bot:Nho", "--type", "status",
               "--subject", subject, "--body-file", path]
        try:
            result = runner(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print("quota: send to Nho failed: %s" % exc, file=sys.stderr)
            return False
        if result.returncode:
            print("quota: send to Nho failed: %s" % (result.stderr or result.stdout).strip()[:300], file=sys.stderr)
        return result.returncode == 0
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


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
    """Send every pending notice, oldest first; mark it delivered and persist only after the sender succeeded."""
    for notice_id, notice in sorted(state["notices"].items(), key=lambda kv: kv[1].get("ts", 0)):
        if notice["status"] != "pending":
            continue
        try:
            ok = bool(sender(notice["subject"], notice["body"]))
        except Exception as exc:  # a broken sender must not lose the notice
            print("quota: send to Nho failed: %s" % exc, file=sys.stderr)
            ok = False
        if ok:
            notice["status"] = "delivered"
            write_state(path, state)


def _pending(state):
    return [n["subject"] for n in sorted(state["notices"].values(), key=lambda n: n.get("ts", 0))
            if n["status"] == "pending"]


def run_gate(role, family, current, task_id, usage, rules, state_path=None, now=None, sender=None, dry_run=False,
             rate_limited=False, boundary=False, context_tokens=None, with_detail=False):
    """Decide with the persisted state. dry_run reads state but writes nothing and sends nothing.
    detail['notify_pending'] lists notices not yet delivered (the CLI then exits 5)."""
    path = state_path or default_state_path()
    now = now_ts() if now is None else now
    pools = parse_usage(usage, rules)
    if not pools:
        raise UsageError("omp usage reported no known pool")
    args = (role, family, current, task_id, pools)
    kwargs = {"rate_limited": rate_limited, "boundary": boundary, "context_tokens": context_tokens}
    if dry_run:
        decision, state, events, detail = decide(*args, load_state(path), rules, now, **kwargs)
    else:
        with _Locked(path):
            decision, state, events, detail = decide(*args, load_state(path), rules, now, **kwargs)
            write_state(path, state)
            _deliver(state, path, sender or send_status)
    detail = dict(detail, events=[e["subject"] for e in events], notify_pending=_pending(state))
    return (decision, detail) if with_detail else decision


# ---------------------------------------------------------------- script-only quota alert (replaces the hourly LLM run)

def alert_state_path():
    return os.environ.get("QUOTA_ALERT_STATE") or os.path.join(HOME, ".conductor", "quota-alert-state.json")


def alert_reading(pools, rules):
    """Which pools (per account for multi-account pools) are under the weekly reserve or over the 5-hour trigger."""
    reserve, trigger = float(rules["pacing"]["reserve"]), float(rules["pacing"]["window_5h_trigger"])
    left, low, high = {}, [], []
    for name, pool in sorted(pools.items()):
        rows = pool["accounts"] if len(pool["accounts"]) > 1 else [dict(pool["accounts"][0], label=None)]
        for row in rows:
            key = "%s:%s" % (name, row["label"]) if row.get("label") else name
            left[key] = round(row["left"], 4)
            if row["left"] < reserve - EPS:
                low.append(key)
            if row.get("window_5h_used") is not None and row["window_5h_used"] >= trigger - EPS:
                high.append(key)
    names = rules["pacing"]["exhaustion_pools"]
    return {"left": left, "low": low, "window_5h_high": high, "unknown": sorted(set(rules["pools"]) - set(pools)),
            "all_low": all(n in pools and _provider_low(pools[n], reserve) for n in names)}


def alert_message(reading, previous, rules, now):
    stamp = (datetime.fromtimestamp(now, timezone.utc) + timedelta(hours=float(
        rules["pacing"].get("day_utc_offset_hours", 0)))).strftime("%d/%m %H:%M")
    prev = previous or {}
    lines = ["[Nho · Quota · %s] thay đổi ngưỡng (script, không gọi LLM)" % stamp,
             "Dưới %s tuần: %s (trước: %s)" % (_pct(rules["pacing"]["reserve"]), ", ".join(reading["low"]) or "không",
                                              ", ".join(prev.get("low") or []) or "không"),
             "Cửa sổ 5h ≥ %s: %s" % (_pct(rules["pacing"]["window_5h_trigger"]),
                                      ", ".join(reading["window_5h_high"]) or "không"),
             "Còn lại: " + ", ".join("%s %s" % (k, _pct(v)) for k, v in reading["left"].items())]
    if reading["unknown"]:
        lines.append("Không đọc được: %s (giữ nguyên cảnh báo cũ của các pool này)" % ", ".join(reading["unknown"]))
    if reading["all_low"]:
        lines.append("Anthropic, Codex và Devin đều dưới ngưỡng: chế độ cạn quota (dự phòng về 0, miễn review khác hãng, "
                     "test vẫn bắt buộc).")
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
        if previous:
            for field in ("low", "window_5h_high"):
                carried = [k for k in previous.get(field) or [] if k.split(":")[0] in reading["unknown"]]
                reading[field] = sorted(set(reading[field]) | set(carried))
            if any(n in reading["unknown"] for n in rules["pacing"]["exhaustion_pools"]):
                reading["all_low"] = bool(previous.get("all_low"))
        signature = {k: reading[k] for k in ALERT_KEYS}
        if previous is None and not (reading["low"] or reading["window_5h_high"] or reading["all_low"]):
            delivered = signature                     # first run, nothing to report: silent baseline
        if delivered == signature:
            write_state(path, dict(signature, schema=STATE_SCHEMA, delivered=delivered, ts=iso(now)))
            return 1, ""
        text = alert_message(reading, delivered, rules, now)
        ok = True
        if send:
            try:
                ok = bool((sender or send_status)("Cảnh báo quota", text))
            except Exception as exc:
                print("quota-alert: send failed: %s" % exc, file=sys.stderr)
                ok = False
        write_state(path, dict(signature, schema=STATE_SCHEMA, delivered=signature if ok else delivered,
                               ts=iso(now)))
        return (0 if ok else 5), text
