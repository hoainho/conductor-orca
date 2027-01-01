"""Shared read-only quota inputs. Import no observer, credential store or gate writer."""
import hashlib
import json
import math
import os

from .common import HOME

STATE_SCHEMA = 2           # ~/.conductor/quota-pacing.json and quota-alert-state.json
RULES_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "routing-rules.json")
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


def default_state_path():
    return os.environ.get("QUOTA_STATE") or os.path.join(HOME, ".conductor", "quota-pacing.json")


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
            accounts[provider][-1]["overage_balance"] = overage_balance(meta)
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


def load_state(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("schema") == STATE_SCHEMA else None


def overage_balance(meta):
    """A report's signed overage balance in USD, or None when unknown. The OMP seat-management adapter omits it at 0."""
    balance = meta.get("overageBalanceUsd", 0 if meta.get("source") == "seat-management" else None)
    return balance if type(balance) in (int, float) and math.isfinite(balance) else None
