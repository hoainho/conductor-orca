"""Measured pressure gate. No count of heavy jobs, no slot, no queue: a phase or launch starts immediately unless a *measured*
condition on the resource or route it would actually use says otherwise; nothing else waits.

Every signal reports a state, never a bare number, so absence is not mistaken for health:
  observed    samples exist inside the window and are valid (they may or may not gate)
  unobserved  the source answered but has no sample inside the window
  stale       the source answered but its newest record is older than its freshness bound (reported, never used as "healthy")
  unreadable  the source exists or was expected but cannot be read/parsed
  future      records dated after now + SKEW_S were seen and ignored (clock-invalid); they never count as current
Gating uses only `observed` evidence. A missing/unreadable/stale meter does not gate and says so.

Actual sources (read-only):
- host memory/swap: `memory_pressure -Q`, `sysctl vm.swapusage`; paging I/O: `vm_stat` Pageouts+Swapouts delta divided by the
  OBSERVED time between samples (each sample is stamped with a monotonic clock as it returns; the requested window is only a request);
  disk activity: `iostat -d` (reported only: macOS iostat has no queue depth or latency, so disk saturation is NOT measured);
  resources: `sysctl kern.num_files/kern.maxfiles` and free space of the work directory (`os.statvfs`).
- provider route: the OMP stats database (`~/.omp/stats.db`, `messages` rows by provider: stop_reason error/429 with
  `retry-after-ms`, `ttft`), read with mode=ro; plus explicit observed facts recorded with `bin/preflight note`. Freshness is the
  newest record of THIS provider (a fresh row of another provider says nothing about this route); notes count only inside their own
  window (retry-after until it ends, resource-error 300 s, latency 600 s). Error rows are classified by cause: provider pressure
  (429/529/overloaded/quota), resource (ENOSPC/ENOMEM/EMFILE, out of memory), transient (5xx, timeouts, connection loss) count toward
  the error gate; client errors (other 4xx, e.g. a 400 bad argument) and unclassified text never do and are reported separately.
Thresholds are defaults, not capacities, and are uncalibrated; none of them counts workers."""
import json
import math
import os
import re
import sqlite3
import subprocess
import time

from .common import state_dir

SAMPLES, WINDOW_S = 3, 0.6
MIN_FREE_PCT, SWAP_GROWTH_MB = 8.0, 256.0
PAGING_PAGES_PER_S = 2000.0
MIN_INTERVAL_S = 0.05
FILES_USED_FRAC, DISK_FREE_FRAC = 0.90, 0.02
ERR_MIN, ERR_WINDOW_S = 3, 300.0
LAT_MIN, LAT_WINDOW_S, P95_MS = 20, 600.0, 120000.0
SKEW_S = 5.0
STATS_FRESH_S = 900.0
KINDS = ("retry-after", "resource-error", "latency")
ROUTE = re.compile(r"^[A-Za-z0-9._:-]{1,48}$")
_RETRY_MS = re.compile(r"retry-after-ms=(\d+)")


def _signals_path(route):
    return os.path.join(state_dir(), "signals", route + ".jsonl")


def stats_db_path():
    return os.environ.get("OMP_STATS_DB") or os.path.join(os.path.expanduser("~"), ".omp", "stats.db")


def note(route, kind, value=None, now=None):
    """Record one observed fact for a route. retry-after takes seconds, latency takes milliseconds."""
    if not ROUTE.match(route or "") or kind not in KINDS:
        raise ValueError("route must match %s and kind be one of %s" % (ROUTE.pattern, ", ".join(KINDS)))
    if kind != "resource-error" and not (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0):
        raise ValueError("%s needs a positive finite number" % kind)
    now = time.time() if now is None else now
    os.makedirs(os.path.join(state_dir(), "signals"), mode=0o700, exist_ok=True)
    entry = {"ts": now, "kind": kind, "source": "note"}
    if kind == "retry-after":
        entry["until"] = now + float(value)
    elif kind == "latency":
        entry["ms"] = float(value)
    with open(_signals_path(route), "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _note_current(item, now):
    """A note is evidence only inside its own window: retry-after until it ends, resource-error and latency for their windows."""
    if item["kind"] == "retry-after":
        return _num(item.get("until")) and item["until"] > now
    return 0 <= now - item["ts"] <= (ERR_WINDOW_S if item["kind"] == "resource-error" else LAT_WINDOW_S)


def _read_notes(route, now):
    """(records, state, why): validated note records. Missing file = unobserved; unreadable or malformed lines are counted."""
    path = _signals_path(route)
    if not os.path.exists(path):
        return [], "unobserved", None
    try:
        with open(path) as f:
            lines = f.read().splitlines()[-2000:]
    except OSError as exc:
        return [], "unreadable", str(exc)
    out, bad, future = [], 0, 0
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if not (isinstance(item, dict) and _num(item.get("ts")) and item.get("kind") in KINDS):
            bad += 1
        elif item["ts"] > now + SKEW_S or (_num(item.get("until")) and item["until"] < item["ts"]):
            future += 1
        else:
            out.append(item)
    current = [i for i in out if _note_current(i, now)]
    state = "observed" if current else ("stale" if out else ("future" if future else ("unreadable" if bad else "unobserved")))
    detail = {"malformed": bad, "future_ignored": future, "valid": len(out), "expired": len(out) - len(current)}
    if out and not current:
        detail["newest_age_s"] = round(now - max(i["ts"] for i in out), 1)
    return current, state, detail


def _read_stats(route, now):
    """Provider messages of the OMP stats database for this access provider inside the widest window.
    Returns (rows, state, detail); rows are (timestamp_s, stop_reason, error_message, ttft_ms)."""
    path = stats_db_path()
    if not os.path.exists(path):
        return [], "unobserved", {"source": "omp-stats", "why": "no stats database"}
    horizon = max(ERR_WINDOW_S, LAT_WINDOW_S, 24 * 3600.0)
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2)
        try:
            source_newest = conn.execute("select max(timestamp) from messages").fetchone()[0]
            newest = conn.execute("select max(timestamp) from messages where provider = ?", (route,)).fetchone()[0]
            got = conn.execute("select timestamp, stop_reason, error_message, ttft from messages where provider = ? and timestamp > ? "
                               "order by timestamp desc limit 5000", (route, int((now - horizon) * 1000))).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        return [], "unreadable", {"source": "omp-stats", "why": str(exc)}
    rows, future = [], 0
    for ts, stop, err, ttft in got:
        if not _num(ts):
            continue
        if ts / 1000.0 > now + SKEW_S:
            future += 1
            continue
        rows.append((ts / 1000.0, stop, err or "", ttft if _num(ttft) else None))
    age = None if not _num(newest) else now - newest / 1000.0
    source_age = None if not _num(source_newest) else now - source_newest / 1000.0
    detail = {"source": "omp-stats", "route_newest_age_s": None if age is None else round(age, 1), "fresh_bound_s": STATS_FRESH_S,
              "future_ignored": future, "source_newest_age_s": None if source_age is None else round(source_age, 1),
              "note": "freshness is this route's newest record; the source's newest record (any provider) is context only"}
    if age is None:
        return rows, "unobserved", dict(detail, why="no record for this provider")
    if age > STATS_FRESH_S:
        return rows, "stale", detail
    return rows, ("observed" if rows else "unobserved"), detail


_STATUS = re.compile(r"^\s*(?:HTTP\s*)?(\d{3})\b", re.I)
_PRESSURE = re.compile(r"rate.?limit|too many requests|overloaded|quota|resource.?exhausted|at capacity|insufficient capacity", re.I)
_RESOURCE = re.compile(r"\bENOSPC\b|\bENOMEM\b|\bEMFILE\b|\bENFILE\b|no space left|out of memory|too many open files", re.I)
_TRANSIENT = re.compile(r"time.?d? ?out|\bETIMEDOUT\b|\bECONNRESET\b|\bECONNREFUSED\b|\bEAI_AGAIN\b|socket hang up|connection (?:reset|refused|closed|lost)|"
                        r"service unavailable|bad gateway|gateway time", re.I)
COUNTED_CLASSES = ("provider_pressure", "resource", "transient")


def classify_error(text):
    """Cause class of one provider error message: provider_pressure | resource | transient (these count toward the error gate)
    or client | unclassified (reported, never counted). An ordinary 4xx other than 429 (e.g. 400 unsupported parameter) is a caller
    error, not exhaustion, whatever words its message contains."""
    found = _STATUS.match(text or "")
    status = int(found.group(1)) if found else None
    if status is not None and 400 <= status < 500 and status != 429:
        return "client"
    if status in (429, 529) or _PRESSURE.search(text or ""):
        return "provider_pressure"
    if _RESOURCE.search(text or ""):
        return "resource"
    if (status is not None and 500 <= status < 600) or _TRANSIENT.search(text or ""):
        return "transient"
    return "unclassified"


def p95(values):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(math.ceil(0.95 * len(ordered))) - 1)]


def route_state(route, now=None):
    """(gated, reasons, evidence) for exactly this access-provider route, from notes and the OMP stats database."""
    now = time.time() if now is None else now
    notes, note_state, note_detail = _read_notes(route, now)
    rows, stat_state, stat_detail = _read_stats(route, now)
    reasons, evidence = [], {"route": route, "notes": {"state": note_state, "n": len(notes), "detail": note_detail}, "stats": dict(stat_detail or {}, state=stat_state, n=len(rows))}
    waits = [i["until"] for i in notes if i["kind"] == "retry-after" and _num(i.get("until")) and i["until"] > now]
    for ts, stop, err, _ttft in rows:                                      # a recorded provider 429 with its own retry-after-ms
        found = _RETRY_MS.search(err) if err.startswith("429") else None
        if found and ts + int(found.group(1)) / 1000.0 > now:
            waits.append(ts + int(found.group(1)) / 1000.0)
    evidence["retry_after_s"] = round(max(waits) - now, 1) if waits else None
    if waits:
        reasons.append("provider Retry-After on route %s for %.0fs more" % (route, max(waits) - now))
    errors = [("note", i["ts"]) for i in notes if i["kind"] == "resource-error" and 0 <= now - i["ts"] <= ERR_WINDOW_S]
    by_class, raw = {}, 0
    for ts, stop, err, _ in rows:
        if stop == "error" and 0 <= now - ts <= ERR_WINDOW_S:
            raw += 1
            kind = classify_error(err)
            by_class[kind] = by_class.get(kind, 0) + 1
            if kind in COUNTED_CLASSES:
                errors.append((kind, ts))
    noted = any(i["kind"] == "resource-error" for i in notes)           # notes are already restricted to their own windows
    evidence["errors"] = {"n": len(errors), "window_s": ERR_WINDOW_S, "gate_at": ERR_MIN, "raw_error_rows": raw, "by_class": by_class,
                          "counted_classes": list(COUNTED_CLASSES), "notes": len([e for e in errors if e[0] == "note"]),
                          "state": "observed" if (noted or stat_state == "observed") else stat_state}
    if len(errors) >= ERR_MIN:
        causes = sorted({k for k, _ in errors})
        reasons.append("%d errors (%s) on route %s within %.0fs" % (len(errors), ", ".join(causes), route, ERR_WINDOW_S))
    lat = [i["ms"] for i in notes if i["kind"] == "latency" and _num(i.get("ms")) and 0 <= now - i["ts"] <= LAT_WINDOW_S]
    lat += [ttft for ts, stop, err, ttft in rows if ttft is not None and stop != "error" and 0 <= now - ts <= LAT_WINDOW_S]
    evidence["latency"] = {"n": len(lat), "window_s": LAT_WINDOW_S, "min_samples": LAT_MIN, "p95_ms": p95(lat) if lat else None, "gate_at_ms": P95_MS,
                           "state": "observed" if lat else ("unobserved" if stat_state == "observed" else stat_state)}
    if len(lat) >= LAT_MIN and p95(lat) >= P95_MS:
        reasons.append("p95 latency %.0f ms over %d samples on route %s" % (p95(lat), len(lat), route))
    return bool(reasons), reasons, evidence


def _run(cmd):
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    if done.returncode:
        raise OSError("%s exited %d" % (cmd[0], done.returncode))
    return done.stdout


def _free_pct():
    found = re.search(r"free percentage:\s*(\d+)%", _run(["memory_pressure", "-Q"]))
    if not found:
        raise OSError("memory_pressure -Q gave no free percentage")
    return float(found.group(1))


def _swap_mb():
    found = re.search(r"used = ([0-9.]+)([MG])", _run(["sysctl", "-n", "vm.swapusage"]))
    if not found:
        raise OSError("sysctl vm.swapusage gave no used value")
    return float(found.group(1)) * (1024.0 if found.group(2) == "G" else 1.0)


def _paging_pages():
    """Cumulative pageouts + swapouts (pages) from vm_stat."""
    text = _run(["vm_stat"])
    total = 0
    for key in ("Pageouts", "Swapouts"):
        found = re.search(r"%s:\s+(\d+)" % key, text)
        if not found:
            raise OSError("vm_stat gave no %s" % key)
        total += int(found.group(1))
    return float(total)


def _files_frac():
    used, limit = float(_run(["sysctl", "-n", "kern.num_files"])), float(_run(["sysctl", "-n", "kern.maxfiles"]))
    if limit <= 0:
        raise OSError("kern.maxfiles is not positive")
    return used / limit


def _disk_free_frac(path):
    stat = os.statvfs(path)
    return stat.f_bavail / float(stat.f_blocks) if stat.f_blocks else 1.0


def _disk_mb_s():
    """Reported only: the busiest disk's MB/s over one second. macOS iostat has no queue depth or service time."""
    rows = [line.split() for line in _run(["iostat", "-d", "-c", "2", "-w", "1"]).splitlines()]
    last = rows[-1]
    vals = [float(x) for x in last if re.fullmatch(r"[0-9.]+", x)]
    return max(vals[2::3]) if len(vals) >= 3 else None


def default_reader(path=None):
    return {"free_pct": _free_pct, "swap_mb": _swap_mb, "paging": _paging_pages, "files": _files_frac,
            "disk_free": lambda: _disk_free_frac(path or os.getcwd())}


def host_state(samples=SAMPLES, window_s=WINDOW_S, reader=None, path=None, with_disk_rate=True):
    """(gated, reasons, evidence) from the OS. `reader` maps a signal name to a callable (injectable). Each meter is its own
    state: an unreadable meter is `unreadable` and does not gate, the others still do."""
    meters = reader or default_reader(path)
    series, times, states = {}, {}, {}
    for n in range(samples):
        for name, fn in meters.items():
            if states.get(name) == "unreadable":
                continue
            began = time.monotonic()
            try:
                value = float(fn())
                series.setdefault(name, []).append(value)
                times.setdefault(name, []).append((began + time.monotonic()) / 2.0)        # the reading belongs to the middle of its own call
                states[name] = "observed"
            except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
                states[name] = "unreadable"
                series.pop(name, None)
                times.pop(name, None)
                states[name + "_why"] = str(exc)
        if n + 1 < samples:
            time.sleep(window_s / max(1, samples - 1))
    spans = [t[-1] - t[0] for t in times.values() if len(t) > 1]
    observed_s = max(spans) if spans else 0.0           # real elapsed time between first and last reading, never the requested sleeps
    ev = {"window_s": round(observed_s, 3), "requested_window_s": window_s, "samples": samples, "meters": {k: v for k, v in states.items() if not k.endswith("_why")},
          "why": {k[:-4]: v for k, v in states.items() if k.endswith("_why")},
          "values": series, "sample_times_s": {k: [round(x - v[0], 3) for x in v] for k, v in times.items()}, "measured": any(v == "observed" for v in states.values() if isinstance(v, str)),
          "gate_at": {"free_pct_below": MIN_FREE_PCT, "swap_growth_mb": SWAP_GROWTH_MB, "paging_pages_per_s": PAGING_PAGES_PER_S,
                      "files_used_frac": FILES_USED_FRAC, "disk_free_frac_below": DISK_FREE_FRAC},
          "io": "paging I/O measured via vm_stat; disk saturation (queue depth, latency) is not available from macOS tools"}
    reasons = []
    free, swap, paging = series.get("free_pct"), series.get("swap_mb"), series.get("paging")
    if free and all(f < MIN_FREE_PCT for f in free):
        reasons.append("memory free %.0f%% < %.0f%% in all %d samples over %.1fs" % (max(free), MIN_FREE_PCT, len(free), observed_s))
    if swap and len(swap) > 1 and swap[-1] - swap[0] >= SWAP_GROWTH_MB:
        reasons.append("swap used grew %.0f MB over %.1fs" % (swap[-1] - swap[0], times["swap_mb"][-1] - times["swap_mb"][0]))
    if paging and len(paging) > 1:
        stamps = times["paging"]
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        ev["paging_interval_s"] = [round(g, 4) for g in gaps]
        if min(gaps) < MIN_INTERVAL_S:                                       # a rate over a near-zero elapsed time is not a measurement
            ev["paging_pages_per_s"] = "unmeasurable: sample interval below %.2fs" % MIN_INTERVAL_S
        else:
            rates = [(b - a) / g for (a, b), g in zip(zip(paging, paging[1:]), gaps)]
            ev["paging_pages_per_s"] = [round(r, 1) for r in rates]
            if all(r >= PAGING_PAGES_PER_S for r in rates):                    # sustained across every interval, not one burst
                reasons.append("paging I/O >= %.0f pages/s (pageouts+swapouts) in all %d intervals over %.1fs" % (PAGING_PAGES_PER_S, len(rates), stamps[-1] - stamps[0]))
    if series.get("files") and series["files"][-1] >= FILES_USED_FRAC:
        reasons.append("open-file table %.0f%% of kern.maxfiles" % (100 * series["files"][-1]))
    if series.get("disk_free") and series["disk_free"][-1] < DISK_FREE_FRAC:
        reasons.append("work-directory free space %.1f%% < %.0f%%" % (100 * series["disk_free"][-1], 100 * DISK_FREE_FRAC))
    if with_disk_rate and reader is None:
        try:
            ev["disk_mb_s"] = _disk_mb_s()
        except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
            ev["disk_mb_s"] = None
    return bool(reasons), reasons, ev


def gate(scope="heavy", route=None, samples=SAMPLES, window_s=WINDOW_S, reader=None, now=None, path=None):
    """Verdict: {'gated','reasons','evidence'}. scope `heavy` = host resources only, plus `route` when the phase itself calls a
    provider; scope `launch` = exactly the route being attempted and nothing else."""
    gated, reasons, evidence = False, [], {}
    if route:
        g, r, e = route_state(route, now)
        gated, reasons, evidence["route_signals"] = g, r, e
    if scope == "heavy":
        g, r, e = host_state(samples, window_s, reader, path)
        gated, reasons, evidence["host"] = gated or g, reasons + r, e
    return {"gated": gated, "reasons": reasons, "evidence": evidence, "scope": scope, "route": route,
            "limit": "measured conditions only; no worker or heavy-job count exists"}
