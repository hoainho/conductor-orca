"""Deterministic, quota-aware model selector for Orca/omp workers."""
import fnmatch
import json
import os
import subprocess
import sys

from .common import (conductor_path, load_omp_config, load_policy, policy_dir,
                     provider_of, selectors_of, vendor_of)


class PickError(Exception):
    exit_code = 2


class NoChoiceError(PickError):
    pass


class CapacityError(PickError):
    exit_code = 3


class EscalateError(PickError):
    """No eligible reviewer/verifier of another model vendor: Nho decides (pick never waives independence itself)."""
    exit_code = 4

    def __init__(self, message, detail):
        super().__init__(message)
        self.detail = detail


def _limit(limits, key):
    """Count cap: a non-negative JSON integer; 0 disables that one comparison; a missing key keeps the old 0 reading.
    Anything else (bool, negative, float, string) is refused instead of coerced, so a bad edit never silently opens or
    shuts a gate."""
    value = limits.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise NoChoiceError("provider policy limits.%s must be a non-negative integer, got %r" % (key, value))
    return value


def _fallbacks(selector, omp_config):
    base = selector.split(":", 1)[0]
    chains = ((omp_config.get("retry") or {}).get("fallbackChains") or {})
    out = []
    for pattern, values in chains.items():
        if fnmatch.fnmatchcase(base, pattern):
            out.extend(values or [])
    return out


def _candidate_selectors(role, providers, omp_config):
    route = (omp_config.get("modelRoles") or {}).get(role)
    if not route:
        raise NoChoiceError("omp modelRoles has no selector for role %s" % role)
    primary = selectors_of(route)
    values = list(primary)
    if primary:
        values.extend(_fallbacks(primary[0], omp_config))
    if role in ("review", "verify"):
        values.extend((providers.get("independence") or {}).get("review_selectors") or [])
    seen, out = set(), []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _quota_by_provider(raw):
    """Provider -> (remaining fraction or None, soonest reset or None). Multiple credentials use the best one."""
    grouped = {}
    for entry in (raw or {}).get("reports") or []:
        provider = entry.get("provider")
        if not provider:
            continue
        fractions, resets = [], []
        for limit in entry.get("limits") or []:
            fraction = (limit.get("amount") or {}).get("remainingFraction")
            if isinstance(fraction, (int, float)) and not isinstance(fraction, bool):
                fractions.append(float(fraction))
            reset = (limit.get("window") or {}).get("resetsAt")
            if isinstance(reset, (int, float)) and not isinstance(reset, bool):
                resets.append(float(reset))
        metadata = entry.get("metadata") or {}
        if fractions:
            remaining = min(fractions)
        elif metadata.get("limitReached") is True or metadata.get("allowed") is False:
            remaining = 0.0
        elif metadata.get("allowed") is True:
            remaining = 1.0
        else:
            remaining = None
        grouped.setdefault(provider, []).append((remaining, min(resets) if resets else None))
    out = {}
    for provider, reports in grouped.items():
        known = [item for item in reports if item[0] is not None]
        if not known:
            out[provider] = (None, None)
        else:
            out[provider] = sorted(known, key=lambda item: (-item[0], item[1] if item[1] is not None else float("inf")))[0]
    return out


def _is_running(worker):
    if worker.get("liveness"):
        return worker.get("liveness") == "live"
    state = worker.get("status", worker.get("state"))
    return state in (None, "running", "ready", "queued", "starting", "in_progress")


def _worker_provider(worker):
    direct = worker.get("provider")
    if direct:
        return direct
    selector = worker.get("model") or worker.get("model_actual") or worker.get("agent") or ""
    provider = provider_of(selector)
    return {"codex": "openai-codex", "claude": "anthropic"}.get(provider, provider)


def _counts(workers, conductor_running):
    rows = [row for row in workers or [] if _is_running(row)] + list(conductor_running or [])
    counts = {}
    for row in rows:
        provider = _worker_provider(row)
        if provider:
            counts[provider] = counts.get(provider, 0) + 1
    return len(rows), counts


def _actual_implementer_vendor(role, against, extra_rules):
    if role not in ("review", "verify"):
        return vendor_of(against, extra_rules) if against else None
    if not against:
        raise NoChoiceError("%s selection requires --against with the actual implementer model" % role)
    selectors = selectors_of(against)
    base = selectors[0].split(":", 1)[0] if len(selectors) == 1 else ""
    if base.count("/") != 1 or not all(base.split("/", 1)):
        raise NoChoiceError("--against must be one recognized actual implementer model selector")
    vendor = vendor_of(selectors[0], extra_rules)
    if vendor.startswith("unknown:"):
        raise NoChoiceError("--against must be one recognized actual implementer model selector")
    return vendor


def choose(profile, role, against=None, *, providers, omp_config, status, workers, conductor_running, usage,
           quota_mode=None, chain_order=False):
    """Review and verify are always another model vendor than --against: pick never waives that itself, in any quota
    state. With no eligible reviewer/verifier of another vendor it raises EscalateError (exit 4, "needs Nho's
    decision") with every candidate, its reason and its remaining quota.
    quota_mode: the quota router state; it only sets the writer route's effective reserve.
    chain_order: rank like quota-gate: the omp chain order (native first, then its Devin fallback), skipping a provider
    whose every account is under the effective weekly reserve (0 once exhaustion is proven on this reading against the
    accounts the state knows) or over the 5h window."""
    from . import quota
    extra_rules = providers.get("vendors") or {}
    against_vendor = _actual_implementer_vendor(role, against, extra_rules)
    rules = quota.load_rules()
    fresh = quota.parse_usage(usage, rules)
    exhausted = bool((quota_mode or {}).get("exhaustion_mode")) and quota.exhaustion_proven(fresh, quota_mode, rules)
    limits = providers.get("limits") or {}
    total, per_provider = _counts(workers, conductor_running)
    max_total = _limit(limits, "max_workers_total")
    total_full = bool(max_total and total >= max_total)
    independent = role in ("review", "verify")
    if total_full and not independent:
        raise CapacityError("worker capacity reached: %d/%d total" % (total, max_total))

    allowed_providers = set(profile.get("providers_allowed") or [])
    capabilities = providers.get("providers") or {}
    blocked = {item.get("provider") for item in (status or {}).get("blocked") or []
               if item.get("provider") and not item.get("expired")}
    quotas = _quota_by_provider(usage)
    considered, eligible = [], []
    capacity_rejected = False
    max_per_provider = _limit(limits, "max_workers_per_provider")
    for order, selector in enumerate(_candidate_selectors(role, providers, omp_config)):
        access_provider = provider_of(selector)
        provider_count = per_provider.get(access_provider, 0)
        provider_full = max_per_provider and provider_count >= max_per_provider
        vendor = vendor_of(selector, extra_rules)
        reason = None
        if access_provider not in allowed_providers:
            reason = "access provider %s is not allowed by profile" % access_provider
        elif access_provider not in capabilities:
            reason = "access provider %s is absent from provider policy" % access_provider
        elif role not in (capabilities[access_provider].get("allowed_roles") or []):
            reason = "access provider %s allowed_roles excludes %s" % (access_provider, role)
        elif access_provider == "minimax-code" and role != "chore":
            reason = "MiniMax is allowed only for chore"
        elif against_vendor and vendor == against_vendor:
            reason = "same model vendor %s as --against" % vendor
        elif access_provider in blocked:
            reason = "provider is blocked by conductor status"
        remaining, reset = quotas.get(access_provider, (None, None))
        # A review candidate blocked by policy or quota would still be unavailable after freeing a slot.
        if reason is None and (independent or not provider_full):
            if remaining is not None and remaining <= 0:
                reason = "provider quota is exhausted"
            elif chain_order and quota.pool_hard(access_provider, fresh, rules, exhaustion_mode=exhausted):
                reason = "every account is under the weekly reserve or over the 5h window (quota-gate hard limit)"
        if reason is None and (total_full or provider_full):
            reason = ("worker capacity reached: %d/%d total" % (total, max_total) if total_full else
                      "provider capacity reached: %d/%d" % (provider_count, max_per_provider))
            capacity_rejected = True
        item = {"selector": selector, "provider": access_provider, "vendor": vendor,
                "allowed": reason is None, "reason": reason, "remaining": remaining, "reset": reset}
        considered.append(item)
        if reason is None:
            # Unknown quota is usable but ranks below positive evidence.
            eligible.append((-(remaining if remaining is not None else -1.0),
                             reset if reset is not None else float("inf"), order, item))
    if not eligible:
        if capacity_rejected:
            if total_full:
                raise CapacityError("worker capacity reached: %d/%d total" % (total, max_total))
            raise CapacityError("every policy-eligible provider is at per-provider capacity")
        details = "; ".join("%s: %s" % (x["selector"], x["reason"]) for x in considered)
        if against_vendor:
            raise EscalateError(
                "no eligible %s of another model vendor than %s: needs Nho's decision (%s)" % (role, against_vendor,
                                                                                              details),
                {"needs": "nho_decision", "role": role, "against": against, "against_vendor": against_vendor,
                 "exhaustion_mode": bool((quota_mode or {}).get("exhaustion_mode")),
                 "exhaustion_proven": exhausted, "considered": considered})
        raise NoChoiceError("no allowed selector for %s (%s)" % (role, details))
    selected = sorted(eligible, key=(lambda row: row[2]) if chain_order else (lambda row: row[:3]))[0][3]
    remaining = selected["remaining"]
    quota_text = "unknown" if remaining is None else "%.3f" % remaining
    reasons = ["role %s resolved from omp modelRoles and fallbacks" % role]
    if against_vendor:
        reasons.append("model vendor %s is independent from %s" % (selected["vendor"], against_vendor))
    reasons.append("selected %s with remaining=%s reset=%s; running=%d/%s, provider=%d/%s" % (
        selected["provider"], quota_text, selected["reset"], total, max_total or "unlimited",
        per_provider.get(selected["provider"], 0), max_per_provider or "unlimited"))
    return dict(selected, role=role, against=against, reasons=reasons, considered=considered,
                capacity={"total": total, "per_provider": per_provider}, ledger_flags=[], tests_required=True)


def _run_json(command, what, *, timeout=None):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NoChoiceError("%s failed: %s" % (what, exc))
    if result.returncode:
        raise NoChoiceError("%s failed: %s" % (what, (result.stderr or result.stdout).strip()[:300]))
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise NoChoiceError("%s returned invalid JSON: %s" % (what, exc))


def _orca_workers(raw):
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, dict):
        return []
    if isinstance(raw.get("workers"), list):
        return raw["workers"]
    result = raw.get("result") or {}
    return result.get("workers") or []


def live_inputs():
    conductor = _run_json([sys.executable, conductor_path(), "status", "--json"], "conductor status")
    orca = os.environ.get("ORCA", "orca")
    omp = os.environ.get("OMP", "omp")
    workers = _orca_workers(_run_json(
        [orca, "orchestration", "worker-list", "--terminal-state", "active", "--limit", "100", "--json"],
        "orca worker-list"))
    quota = _run_json([omp, "usage", "--json"], "omp usage")
    return conductor, workers, quota


def _quota_mode():
    """Read-only view of the quota router state (QUOTA_STATE); None when absent."""
    from .quota import default_state_path, load_state
    return load_state(default_state_path())


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="pick", description="Choose a policy-, independence-, capacity- and quota-safe model selector.")
    parser.add_argument("profile")
    parser.add_argument("role")
    parser.add_argument("--against", help="provider/model selector the implementer actually ran")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--chain-order", action="store_true",
                        help="rank by the omp chain (native first) like quota-gate, not by most remaining quota")
    args = parser.parse_args(argv)
    try:
        policy = load_policy(policy_dir())
        if args.profile not in policy["profiles"]:
            raise NoChoiceError("unknown profile %r" % args.profile)
        _actual_implementer_vendor(args.role, args.against, policy["providers"].get("vendors") or {})
        conductor, workers, quota = live_inputs()
        result = choose(policy["profiles"][args.profile], args.role, args.against,
                        providers=policy["providers"], omp_config=load_omp_config(), status=conductor,
                        workers=workers, conductor_running=conductor.get("running") or [], usage=quota,
                        quota_mode=_quota_mode(), chain_order=args.chain_order)
    except (OSError, ValueError) as exc:
        exc = NoChoiceError(str(exc))
        error = {"schema_version": 1, "verdict": "error", "error": str(exc), "exit": exc.exit_code}
        print(json.dumps(error, indent=2) if args.json else "pick: %s" % exc, file=sys.stderr)
        return exc.exit_code
    except EscalateError as exc:
        error = {"schema_version": 1, "verdict": "escalate_to_nho", "error": str(exc), "detail": exc.detail,
                 "exit": exc.exit_code}
        print(json.dumps(error, indent=2) if args.json else "pick: %s" % exc, file=sys.stderr)
        return exc.exit_code
    except PickError as exc:
        error = {"schema_version": 1, "verdict": "error", "error": str(exc), "exit": exc.exit_code}
        print(json.dumps(error, indent=2) if args.json else "pick: %s" % exc, file=sys.stderr)
        return exc.exit_code
    if args.json:
        print(json.dumps(dict({"schema_version": 1, "verdict": "selected"}, **result), indent=2))
    else:
        print(result["selector"])
        for reason in result["reasons"]:
            print("- " + reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
