"""Quota pacing gate: live quota per pool, dynamic daily thresholds, native -> Devin triggers, Devin sweep, virtual-day
rotation and quota-exhaustion mode (owner rules 2026-12-07, ~/.orca/bots/nho/memory/conductor-strategy.md).

No LLM is called here. `decide` is pure (pools, state, rules, now in; decision, state, events, detail out); `run_gate`
adds the state file (under ~/.conductor, written atomically under a lock) and the injectable Nho sender.

Decision JSON (shared contract, schema 1):
  {"schema":1,"action":"continue|handoff|wait|rotate_day|exhausted","role","family","current","target","reason",
   "virtual_day","pools":{pool:{"left","reset_at","daily_budget","used_today"}},"notify_nho","ts"}
`target` is the selector the next step must run on, or null to stay on `current`. A handoff never changes the model
family; the only cross-family step is the owner's chore chain end (MiniMax -> devin Claude Haiku 5.5, never Codex).
"""
import copy
import fcntl
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

from .common import HOME, exclusive_temp, provider_of
from . import routing

SCHEMA = 1
EPS = 1e-9
RULES_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "routing-rules.json")
DAY = 86400.0
RESNAPSHOT_RESET_SHIFT = 3600.0   # a reset that moved later by more than this is a new weekly window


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
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _left(limit):
    return _number((limit.get("amount") or {}).get("remainingFraction"))


def _reset(limit):
    value = _number((limit.get("window") or {}).get("resetsAt"))
    return value / 1000.0 if value is not None else None


def _window(limit):
    return (limit.get("window") or {}).get("id") or (limit.get("scope") or {}).get("windowId")


def _is_fable(limit):
    return (limit.get("scope") or {}).get("tier") == "fable" or str(limit.get("id", "")).endswith(":fable")


def _order(accounts, cfg):
    prefixes = cfg.get("account_order") or []

    def rank(acc):
        local = (acc.pop("_email", None) or "").split("@")[0]
        for index, prefix in enumerate(prefixes):
            if local.startswith(prefix):
                return index
        return len(prefixes)
    ranked = sorted(((rank(a), i, a) for i, a in enumerate(accounts)), key=lambda row: row[:2])
    labels = cfg.get("account_labels") or []
    out = []
    for position, (_, _, acc) in enumerate(ranked):
        acc["label"] = labels[position] if position < len(labels) else chr(ord("A") + position)
        out.append(acc)
    return out


def parse_usage(raw, rules):
    """{pool: {left, reset_at, window_5h_used, window_5h_reset, accounts:[{label,left,reset_at,window_5h_used}]}}.
    Pools are the providers named in rules['pools'] (xAI and anything else is ignored). A multi-account pool's `left` is
    the mean of its accounts (fraction of the whole pool), its reset is the soonest. Emails are dropped."""
    cfg = rules["pools"]
    accounts = {name: [] for name in cfg}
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
        if week is not None:
            left = _left(week)
        elif meta.get("limitReached") is True or meta.get("allowed") is False:
            left = 0.0
        else:
            continue
        if meta.get("limitReached") is True:
            left = 0.0
        used_5h = 1.0 - _left(h5) if h5 is not None else None
        base = {"_email": meta.get("email"), "window_5h_used": used_5h, "window_5h_reset": _reset(h5) if h5 else None}
        accounts[provider].append(dict(base, left=max(0.0, min(1.0, left)), reset_at=_reset(week) if week else None))
        for name, value in cfg.items():
            if value.get("bucket_of") == provider and fable is not None:
                accounts[name].append(dict(base, left=max(0.0, min(1.0, _left(fable))), reset_at=_reset(fable)))
    pools = {}
    for name, rows in accounts.items():
        if not rows:
            continue
        rows = _order(rows, cfg[name])
        resets = [a["reset_at"] for a in rows if a["reset_at"] is not None]
        used = [a["window_5h_used"] for a in rows if a["window_5h_used"] is not None]
        pools[name] = {"left": sum(a["left"] for a in rows) / len(rows), "reset_at": min(resets) if resets else None,
                       "window_5h_used": min(used) if used else None,
                       "window_5h_reset": next((a["window_5h_reset"] for a in rows if a["window_5h_reset"]), None),
                       "accounts": rows}
    return pools


def read_live_usage():
    """`omp usage --json`, the same read `bin/pick` does (OMP overrides the binary)."""
    from .picker import NoChoiceError, _run_json
    try:
        return _run_json([os.environ.get("OMP", "omp"), "usage", "--json"], "omp usage")
    except NoChoiceError as exc:
        raise UsageError(str(exc))


# ---------------------------------------------------------------- threshold math and state

def days_to_reset(reset_at, now, virtual_day=0):
    if reset_at is None:
        return 7
    return max(1, int(math.ceil(max(0.0, reset_at - now) / DAY - EPS)) - int(virtual_day))


def daily_budget(left, reset_at, now, reserve, virtual_day=0):
    """(left - reserve) / days_to_reset, never negative."""
    return max(0.0, left - reserve) / days_to_reset(reset_at, now, virtual_day)


def day_key(now, rules):
    offset = float(rules["pacing"].get("day_utc_offset_hours", 0))
    return (datetime.fromtimestamp(now, timezone.utc) + timedelta(hours=offset)).date().isoformat()


def new_state():
    return {"schema": SCHEMA, "day": None, "virtual_day": 0, "exhaustion_mode": False, "exhausted_notified": False,
            "pools": {}, "tasks": {}}


def _snapshot(pool, now, reserve, virtual_day):
    budgets = [daily_budget(a["left"], a["reset_at"], now, reserve, virtual_day) for a in pool["accounts"]]
    return {"day_start_left": pool["left"], "daily_budget": sum(budgets) / len(budgets),
            "resets": sorted(a["reset_at"] or 0 for a in pool["accounts"]), "snap_ts": now}


def _needs_snapshot(snap, pool):
    if not snap:
        return True
    resets = sorted(a["reset_at"] or 0 for a in pool["accounts"])
    if len(resets) != len(snap.get("resets") or []):
        return True
    if any(new - old > RESNAPSHOT_RESET_SHIFT for new, old in zip(resets, snap["resets"])):
        return True
    return pool["left"] > snap["day_start_left"] + 0.005  # quota came back: a reset we did not see


def _reserve(state, rules):
    return 0.0 if state.get("exhaustion_mode") else float(rules["pacing"]["reserve"])


def _resnapshot_all(state, pools, now, rules):
    reserve = _reserve(state, rules)
    state["pools"] = {name: _snapshot(pool, now, reserve, state["virtual_day"]) for name, pool in pools.items()}


def _all_low(pools, rules, threshold):
    names = rules["pacing"]["exhaustion_pools"]
    return all(name in pools and pools[name]["left"] <= threshold + EPS for name in names)


def _roll(state, pools, now, rules, events):
    if not isinstance(state, dict) or state.get("schema") != SCHEMA:
        state = new_state()
    state = copy.deepcopy(state)
    for key, value in new_state().items():
        state.setdefault(key, copy.deepcopy(value))
    today = day_key(now, rules)
    if state["day"] != today:
        state["day"], state["virtual_day"] = today, 0
        state["pools"] = {}
    reserve = float(rules["pacing"]["reserve"])
    low = _all_low(pools, rules, reserve)
    if low and not state["exhaustion_mode"]:
        state["exhaustion_mode"] = True
        _resnapshot_all(state, pools, now, rules)
        events.append(_event("Chế độ cạn quota", exhaustion_message(state, pools, now, rules)))
    elif state["exhaustion_mode"] and not low:
        state["exhaustion_mode"], state["exhausted_notified"] = False, False
        _resnapshot_all(state, pools, now, rules)
    for name, pool in pools.items():
        if _needs_snapshot(state["pools"].get(name), pool):
            state["pools"][name] = _snapshot(pool, now, _reserve(state, rules), state["virtual_day"])
    for name in list(state["pools"]):
        if name not in pools:
            del state["pools"][name]
    cutoff = now - 8 * DAY
    state["tasks"] = {k: v for k, v in state["tasks"].items() if v.get("updated", now) >= cutoff}
    return state


def _used_today(state, name, pools):
    return max(0.0, state["pools"][name]["day_start_left"] - pools[name]["left"])


# ---------------------------------------------------------------- the decision

def _status(name, pools, state, rules, rate_limited):
    """{known, hard, soft, trigger}: hard = cannot run now (429, 5h window, weekly reserve), soft = daily threshold."""
    if name not in pools:
        return {"known": False, "hard": None, "soft": None, "trigger": None}
    pool, snap = pools[name], state["pools"][name]
    hard = None
    if rate_limited:
        hard = "rate_limit_429"
    elif pool["window_5h_used"] is not None and pool["window_5h_used"] >= rules["pacing"]["window_5h_trigger"] - EPS:
        hard = "window_5h"
    elif pool["left"] <= _reserve(state, rules) + EPS:
        hard = "weekly_reserve"
    soft = "daily_threshold" if _used_today(state, name, pools) >= snap["daily_budget"] - EPS else None
    return {"known": True, "hard": hard, "soft": soft, "trigger": hard or soft}


def _active_account(pool, reserve):
    for acc in pool["accounts"]:
        if acc["left"] > reserve + EPS:
            return acc["label"]
    return pool["accounts"][0]["label"] if pool["accounts"] else None


def _resolve(family, current, rules):
    if family not in rules["native_pool"]:
        raise GateError("unknown family %r (expected one of %s)" % (family, ", ".join(sorted(rules["native_pool"]))))
    key = routing.model_key(current, rules, family)
    if key is None:
        raise GateError("current selector %r is not in the routing model table" % current)
    if rules["models"][key]["family"] != family:
        raise GateError("current selector %r is family %s, not family %s" % (
            current, rules["models"][key]["family"], family))
    return key


def _choose(ctx, state, pools, rules, now):
    """Core rules without rotation. Returns (pool name, reason, blocked trigger or None, flags)."""
    family, key, on_devin, boundary = ctx["family"], ctx["key"], ctx["on_devin"], ctx["boundary"]
    model = rules["models"][key]
    native = rules["native_pool"][family]
    bucket = model.get("bucket") or native
    fallback = rules["fallback_pool"]
    nat = _status(bucket, pools, state, rules, ctx["rate_limited"] and not on_devin)
    dev = _status(fallback, pools, state, rules, ctx["rate_limited"] and on_devin)
    flags = []
    devin_ctx_ok = ctx["context_tokens"] is None or ctx["context_tokens"] <= rules["pools"][fallback]["context_limit"]
    if not devin_ctx_ok:
        flags.append("context_over_devin_limit")
    devin_model = bool(model.get("devin"))
    devin_usable = devin_model and devin_ctx_ok and dev["known"] and not dev["trigger"]
    sweep_cfg = rules["pacing"]["devin_sweep"]
    sweep = (family in sweep_cfg["families"] and devin_model and devin_ctx_ok and dev["known"] and not dev["hard"]
             and pools[fallback]["reset_at"] is not None
             and pools[fallback]["reset_at"] - now <= sweep_cfg["hours_before_reset"] * 3600.0
             and pools[fallback]["left"] > sweep_cfg["min_left"])
    ctx["triggers"] = {"native": nat["trigger"], "devin": dev["trigger"], "sweep": sweep}
    if not nat["known"]:
        flags.append("native_quota_unknown")

    if on_devin and not boundary:
        if not dev["trigger"] or (sweep and not dev["hard"]):
            return fallback, "devin_sweep" if sweep else "none", None, flags
        if nat["known"] and not nat["trigger"] or not nat["known"]:
            return native, dev["trigger"], None, flags
        return None, dev["trigger"], nat["trigger"], flags
    if boundary and sweep:
        return fallback, "devin_sweep", None, flags
    if not nat["trigger"]:
        return native, "none", None, flags
    if devin_usable:
        return fallback, nat["trigger"], None, flags
    if not devin_ctx_ok and nat["trigger"] in ("daily_threshold", "weekly_reserve") and pools[bucket]["left"] > EPS:
        return native, nat["trigger"], None, flags  # too big for Devin: stay native (flagged) or split
    return None, nat["trigger"], nat["trigger"], flags


def _rotation_due(state, pools, rules):
    names = [n for n in rules["pacing"]["rotation_pools"] if n in pools]
    return bool(names) and all(_used_today(state, n, pools) >= state["pools"][n]["daily_budget"] - EPS for n in names)


def _event(subject, body):
    return {"type": "status", "to": "bot:Nho", "subject": subject, "body": body}


def decide(role, family, current, task_id, pools, state, rules, now, rate_limited=False, boundary=False,
           context_tokens=None):
    """-> (decision, new_state, events, detail). Pure: no I/O."""
    events = []
    key = _resolve(family, current, rules)
    state = _roll(state, pools, now, rules, events)
    fallback = rules["fallback_pool"]
    on_devin = provider_of(current) == fallback
    task = state["tasks"].get(task_id)
    ctx = {"family": family, "key": key, "on_devin": on_devin, "boundary": bool(boundary) or task is None,
           "rate_limited": bool(rate_limited), "context_tokens": context_tokens}
    pool, reason, blocked, flags = _choose(ctx, state, pools, rules, now)
    action = None
    if pool is None and _rotation_due(state, pools, rules):
        rotated = copy.deepcopy(state)
        rotated["virtual_day"] += 1
        _resnapshot_all(rotated, pools, now, rules)
        r_pool, r_reason, r_blocked, r_flags = _choose(dict(ctx), rotated, pools, rules, now)
        if r_pool is not None:
            state, pool, flags, action, reason = rotated, r_pool, r_flags, "rotate_day", "virtual_day"
            subject, body = rotation_message(state, pools, now, rules)
            events.append(_event(subject, body))
    native = rules["native_pool"][family]
    level = routing.level_of(current, rules.get("default_level", "high"))
    native_sel = routing.selector_for(key, rules, "native", level)
    devin_sel = routing.selector_for(key, rules, "devin", level)
    current_pool = fallback if on_devin else native
    target = None
    if pool is None:
        bucket = rules["models"][key].get("bucket") or native
        dead = state["exhaustion_mode"] and pools.get(bucket, {"left": 0})["left"] <= EPS and (
            not devin_sel or pools.get(fallback, {"left": 0})["left"] <= EPS)
        if dead:
            action, reason = "exhausted", "all_exhausted"
            if not state["exhausted_notified"]:
                state["exhausted_notified"] = True
                events.append(_event("Hết quota tuần", exhausted_message(state, pools, now, rules, family)))
        else:
            action = "wait"
    else:
        if pool != current_pool:
            target = devin_sel if pool == fallback else native_sel
        if action is None:
            action = "handoff" if target is not None and (pool == fallback or not ctx["boundary"]) else "continue"
        same = task is not None and task.get("pool") == pool
        state["tasks"][task_id] = {"pool": pool, "family": family, "since": task["since"] if same else now,
                                   "updated": now}
    reserve = _reserve(state, rules)
    decision = {"schema": SCHEMA, "action": action, "role": role, "family": family, "current": current,
                "target": target, "reason": reason, "virtual_day": state["virtual_day"],
                "pools": {name: {"left": round(p["left"], 4), "reset_at": iso(p["reset_at"]),
                                 "daily_budget": round(state["pools"][name]["daily_budget"], 4),
                                 "used_today": round(_used_today(state, name, pools), 4)}
                          for name, p in sorted(pools.items())},
                "notify_nho": bool(events), "ts": iso(now)}
    run_pool = pool or current_pool
    detail = {"reserve": reserve, "exhaustion_mode": state["exhaustion_mode"],
              "ledger_flags": ["independence_waived_quota"] if state["exhaustion_mode"] else [],
              "tests_required": True, "flags": flags, "triggers": ctx.get("triggers"), "boundary": ctx["boundary"],
              "native": native_sel, "devin": devin_sel, "pool": pool,
              "account": _active_account(pools[run_pool], reserve) if pool is not None and run_pool in pools else None}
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
        snap = state["pools"].get(name, {})
        when = projected_exhaustion(pool, now)
        lines.append("- %s: còn %s, ngưỡng ngày %s, đã dùng hôm nay %s, Reset %s, Dự báo cạn %s" % (
            name, _pct(pool["left"]), _pct(snap.get("daily_budget")),
            _pct(max(0.0, snap.get("day_start_left", pool["left"]) - pool["left"])),
            iso(pool["reset_at"], seconds=False) or "?",
            iso(when, seconds=False) if when else "không cạn trước reset"))
    return lines


def rotation_message(state, pools, now, rules=None):
    n = state["virtual_day"]
    body = ["Ngày ảo thứ %d (ngày lịch %s). Mọi pool, kể cả Devin, đã chạm ngưỡng ngày: mở ngày ảo mới, tính lại "
            "ngưỡng ngày với số ngày tới reset trừ %d, chạy lại luật (native trước, Devin sau)." % (n, state["day"], n),
            "Chế độ cạn quota: %s." % ("có" if state.get("exhaustion_mode") else "không")]
    body += _pool_lines(state, pools, now)
    return "Xoay ngày ảo %d" % n, "\n".join(body)


def exhaustion_message(state, pools, now, rules):
    body = ["Anthropic, Codex và Devin đều dưới %s quota tuần: bật chế độ cạn quota. Dự phòng về 0; review khác hãng "
            "được miễn (ledger flag independence_waived_quota); test vẫn bắt buộc." % _pct(rules["pacing"]["reserve"])]
    return "\n".join(body + _pool_lines(state, pools, now))


def exhausted_message(state, pools, now, rules, family):
    resets = [p["reset_at"] for p in pools.values() if p.get("reset_at")]
    back = iso(min(resets), seconds=False) if resets else "?"
    body = ["Hết hẳn quota tuần cho họ model %s trước reset (ngày ảo %d). Có lại quota sớm nhất: %s." % (
        family, state["virtual_day"], back)]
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


# ---------------------------------------------------------------- state file and the gate

def load_state(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("schema") == SCHEMA else None


def write_state(path, state):
    """Atomic: exclusive temp file in the same directory, fsync, mode 0600, rename over the old file."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = exclusive_temp(directory, ".quota-pacing-")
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


def run_gate(role, family, current, task_id, usage, rules, state_path=None, now=None, sender=None, dry_run=False,
             rate_limited=False, boundary=False, context_tokens=None, with_detail=False):
    """Decide with the persisted state. dry_run reads state but writes nothing and sends nothing."""
    path = state_path or default_state_path()
    now = now_ts() if now is None else now
    pools = parse_usage(usage, rules)
    if not pools:
        raise UsageError("omp usage reported no known pool")
    args = (role, family, current, task_id, pools)
    kwargs = {"rate_limited": rate_limited, "boundary": boundary, "context_tokens": context_tokens}
    if dry_run:
        decision, _, events, detail = decide(*args, load_state(path), rules, now, **kwargs)
    else:
        os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
        with open(path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            decision, state, events, detail = decide(*args, load_state(path), rules, now, **kwargs)
            write_state(path, state)
        send = sender or send_status
        for event in events:
            send(event["subject"], event["body"])
    return (decision, dict(detail, events=[e["subject"] for e in events])) if with_detail else decision


# ---------------------------------------------------------------- script-only quota alert (replaces the hourly LLM run)

def alert_state_path():
    return os.environ.get("QUOTA_ALERT_STATE") or os.path.join(HOME, ".conductor", "quota-alert-state.json")


def alert_reading(pools, rules):
    """Which pools (per account for multi-account pools) are under the weekly reserve or over the 5-hour trigger."""
    reserve, trigger = float(rules["pacing"]["reserve"]), float(rules["pacing"]["window_5h_trigger"])
    left, low, high = {}, [], []
    for name, pool in sorted(pools.items()):
        rows = pool["accounts"] if len(pool["accounts"]) > 1 else [dict(pool, label=None)]
        for row in rows:
            key = "%s:%s" % (name, row["label"]) if row.get("label") else name
            left[key] = round(row["left"], 4)
            if row["left"] < reserve - EPS:
                low.append(key)
            if row.get("window_5h_used") is not None and row["window_5h_used"] >= trigger - EPS:
                high.append(key)
    return {"left": left, "low": low, "window_5h_high": high, "all_low": _all_low(pools, rules, reserve - EPS)}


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
    if reading["all_low"]:
        lines.append("Anthropic, Codex và Devin đều dưới ngưỡng: chế độ cạn quota (dự phòng về 0, miễn review khác hãng, "
                     "test vẫn bắt buộc).")
    return "\n".join(lines)


def run_alert(usage, rules, path=None, now=None, sender=None, send=False, print_only=False):
    """-> (exit code, text). 0 and a message when the low/5h sets changed (state updated), 1 and '' otherwise."""
    path = path or alert_state_path()
    now = now_ts() if now is None else now
    pools = parse_usage(usage, rules)
    if not pools:
        raise UsageError("omp usage reported no known pool")
    reading = alert_reading(pools, rules)
    if print_only:
        return 0, json.dumps(reading, indent=1)
    previous = load_state(path)
    keys = ("low", "window_5h_high", "all_low")
    if previous and all(previous.get(k) == reading[k] for k in keys):
        return 1, ""
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    write_state(path, dict(reading, schema=SCHEMA, ts=iso(now)))
    text = alert_message(reading, previous, rules, now)
    if send:
        (sender or send_status)("Cảnh báo quota", text)
    return 0, text
