"""Measured pressure gate. There is no count of heavy jobs, no slot, no queue: a phase starts immediately unless a *measured*
condition on the resource or route it would use says otherwise, and only that resource/route waits.

Evidence, always reported with its sample size and window (nothing is inferred or invented):
- host memory/swap (scope `heavy`), read from the OS: `memory_pressure -Q` free percentage and `sysctl vm.swapusage` used MB,
  sampled SAMPLES times over WINDOW_S. Gated when every sample is below MIN_FREE_PCT, or swap used grew by at least
  SWAP_GROWTH_MB across the window and ended above where it started. I/O is not measured here and is reported as such.
- route signals recorded by callers as observed facts (`bin/preflight note`): `retry-after` (a provider 429; binds only that route
  until it expires), `resource-error` (ENOSPC/ENOMEM/EMFILE-class errors seen on a route), `latency` (milliseconds of a real call).
  Gated on resource errors >= ERR_MIN within ERR_WINDOW_S, or latency p95 >= P95_MS with at least LAT_MIN samples within LAT_WINDOW_S.
Thresholds are defaults, not capacities: they never count workers and a missing or unreadable measurement does not gate."""
import json
import math
import os
import re
import subprocess
import time

from .common import state_dir

SAMPLES, WINDOW_S = 3, 0.6
MIN_FREE_PCT, SWAP_GROWTH_MB = 8.0, 256.0
ERR_MIN, ERR_WINDOW_S = 3, 300.0
LAT_MIN, LAT_WINDOW_S, P95_MS = 20, 600.0, 120000.0
KINDS = ("retry-after", "resource-error", "latency")
ROUTE = re.compile(r"^[A-Za-z0-9._:-]{1,48}$")


def _signals_path(route):
    return os.path.join(state_dir(), "signals", route + ".jsonl")


def note(route, kind, value=None, now=None):
    """Record one observed fact for a route. retry-after takes seconds, latency takes milliseconds."""
    if not ROUTE.match(route or "") or kind not in KINDS:
        raise ValueError("route must match %s and kind be one of %s" % (ROUTE.pattern, ", ".join(KINDS)))
    if kind != "resource-error" and not (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0):
        raise ValueError("%s needs a positive finite number" % kind)
    now = time.time() if now is None else now
    os.makedirs(os.path.join(state_dir(), "signals"), mode=0o700, exist_ok=True)
    entry = {"ts": now, "kind": kind}
    if kind == "retry-after":
        entry["until"] = now + float(value)
    elif kind == "latency":
        entry["ms"] = float(value)
    with open(_signals_path(route), "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def _signals(route):
    try:
        with open(_signals_path(route)) as f:
            lines = f.read().splitlines()[-2000:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("ts"), (int, float)) and item.get("kind") in KINDS:
            out.append(item)
    return out


def p95(values):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(math.ceil(0.95 * len(ordered))) - 1)]


def route_state(route, now=None):
    """(gated, reasons, evidence) from recorded signals of this route only."""
    now = time.time() if now is None else now
    items, reasons = _signals(route), []
    evidence = {"route": route, "signals": len(items)}
    waits = [i["until"] for i in items if i["kind"] == "retry-after" and isinstance(i.get("until"), (int, float)) and i["until"] > now]
    if waits:
        reasons.append("provider Retry-After on route %s for %.0fs more" % (route, max(waits) - now))
        evidence["retry_after_s"] = round(max(waits) - now, 1)
    errors = [i for i in items if i["kind"] == "resource-error" and now - i["ts"] <= ERR_WINDOW_S]
    evidence["resource_errors"] = {"n": len(errors), "window_s": ERR_WINDOW_S, "gate_at": ERR_MIN}
    if len(errors) >= ERR_MIN:
        reasons.append("%d resource errors on route %s within %.0fs" % (len(errors), route, ERR_WINDOW_S))
    lat = [i["ms"] for i in items if i["kind"] == "latency" and now - i["ts"] <= LAT_WINDOW_S and isinstance(i.get("ms"), (int, float))]
    evidence["latency"] = {"n": len(lat), "window_s": LAT_WINDOW_S, "min_samples": LAT_MIN, "p95_ms": p95(lat) if lat else None, "gate_at_ms": P95_MS}
    if len(lat) >= LAT_MIN and p95(lat) >= P95_MS:
        reasons.append("p95 latency %.0f ms over %d samples on route %s" % (p95(lat), len(lat), route))
    return bool(reasons), reasons, evidence


def _free_pct():
    done = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True, timeout=10)
    found = re.search(r"free percentage:\s*(\d+)%", done.stdout)
    if done.returncode or not found:
        raise OSError("memory_pressure -Q gave no free percentage")
    return float(found.group(1))


def _swap_mb():
    done = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=10)
    found = re.search(r"used = ([0-9.]+)([MG])", done.stdout)
    if done.returncode or not found:
        raise OSError("sysctl vm.swapusage gave no used value")
    return float(found.group(1)) * (1024.0 if found.group(2) == "G" else 1.0)


def host_state(samples=SAMPLES, window_s=WINDOW_S, reader=None):
    """(gated, reasons, evidence) from the OS. `reader()` -> (free_pct, swap_mb) is injectable for tests; unreadable = not gated."""
    reader = reader or (lambda: (_free_pct(), _swap_mb()))
    taken = []
    for n in range(samples):
        try:
            taken.append(reader())
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            return False, [], {"measured": False, "why": str(exc), "io": "not measured"}
        if n + 1 < samples:
            time.sleep(window_s / max(1, samples - 1))
    free = [f for f, _ in taken]
    swap = [s for _, s in taken]
    evidence = {"measured": True, "samples": len(taken), "window_s": window_s, "free_pct": free, "swap_used_mb": swap,
                "gate_at": {"free_pct_below": MIN_FREE_PCT, "swap_growth_mb": SWAP_GROWTH_MB}, "io": "not measured"}
    reasons = []
    if all(f < MIN_FREE_PCT for f in free):
        reasons.append("memory free %.0f%% < %.0f%% in all %d samples over %.1fs" % (max(free), MIN_FREE_PCT, len(free), window_s))
    if swap[-1] - swap[0] >= SWAP_GROWTH_MB and swap[-1] > swap[0]:
        reasons.append("swap used grew %.0f MB over %.1fs" % (swap[-1] - swap[0], window_s))
    return bool(reasons), reasons, evidence


def gate(scope="heavy", route="host", samples=SAMPLES, window_s=WINDOW_S, reader=None, now=None):
    """Verdict for one phase: {'gated','reasons','evidence'}. scope `heavy` adds host memory/swap to the route's own signals."""
    gated, reasons, evidence = route_state(route, now)
    evidence = {"route_signals": evidence}
    if scope == "heavy":
        host_gated, host_reasons, host_evidence = host_state(samples, window_s, reader)
        gated, reasons, evidence["host"] = gated or host_gated, reasons + host_reasons, host_evidence
    return {"gated": gated, "reasons": reasons, "evidence": evidence, "scope": scope, "route": route,
            "limit": "measured conditions only; no worker or heavy-job count exists"}
