"""Read-only collectors and ledger helpers for the monitoring tools.

Every collector returns plain data or None ("no data"); nothing here raises for an unavailable source, so one
broken source never blocks the others. Tests pass fake runner/http callables instead of touching live services.
"""
import json
import os
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .common import HOME, ledger_path


def judge_log_path():
    return os.environ.get("JEV_LOG") or os.path.join(HOME, ".conductor", "judge.log")


def parse_ts(value):
    """ISO string, epoch seconds or epoch milliseconds -> aware UTC datetime, or None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        text = str(value).strip()
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_duration(text):
    """'7d' | '24h' | '90m' -> seconds."""
    text = str(text).strip().lower()
    unit = {"d": 86400, "h": 3600, "m": 60, "s": 1}.get(text[-1:])
    if unit is None or not text[:-1].isdigit():
        raise ValueError("bad duration %r (use 7d, 24h, 90m)" % text)
    return int(text[:-1]) * unit


def read_jsonl(path):
    """Parsed object lines, or None if the file is absent. Unparseable lines are skipped."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return None
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


def load_ledger(path=None):
    return read_jsonl(path or ledger_path())


def load_judge_log(path=None):
    return read_jsonl(path or judge_log_path())


def in_window(record, start, end, key="ts"):
    ts = parse_ts(record.get(key))
    return ts is not None and start <= ts < end


def tokens_total(value):
    """Ledger tokens (int or {input, output, ...}) -> int, or None when unknown."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, dict):
        nums = [v for k, v in value.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
                and k not in ("total", "cached", "cache_read", "cache_write")]
        if isinstance(value.get("total"), (int, float)):
            return int(value["total"])
        return int(sum(nums)) if nums else None
    return None


def flag_codes(record):
    """Ledger flags (strings or {code|flag|name: ...}) -> list of lowercase codes."""
    out = []
    for flag in record.get("flags") or []:
        if isinstance(flag, str):
            out.append(flag.strip().lower())
        elif isinstance(flag, dict):
            for key in ("code", "flag", "name", "kind"):
                if isinstance(flag.get(key), str):
                    out.append(flag[key].strip().lower())
                    break
    return out


def percentile(values, pct):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    if len(values) == 1:
        return float(values[0])
    rank = (len(values) - 1) * pct / 100.0
    low = int(rank)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (rank - low)


# ---- process and HTTP -----------------------------------------------------------------------------------------

def run_cmd(cmd, timeout=45, stdin=None):
    """(returncode, stdout, stderr). 127 = not runnable, 124 = timed out."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout after %ss" % timeout
    except OSError as exc:
        return 127, "", str(exc)
    return result.returncode, result.stdout, result.stderr


def http_request(method, url, timeout=4, body=None):
    """(status, text); status None when the connection failed."""
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, str(exc)


def _json_or_none(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def orca_workers(run=run_cmd, orca=None, timeout=45, max_pages=5):
    """All local Orca workers (paged), or None when orca is unavailable."""
    orca = orca or os.environ.get("ORCA", "orca")
    rows, cursor = [], None
    for _ in range(max_pages):
        cmd = [orca, "orchestration", "worker-list", "--limit", "100", "--json"]
        if cursor:
            cmd += ["--cursor", cursor]
        code, out, _err = run(cmd, timeout)
        data = _json_or_none(out) if code == 0 else None
        if not isinstance(data, dict):
            return None if not rows else rows
        result = data.get("result") or {}
        rows += result.get("workers") or []
        cursor = result.get("nextCursor")
        if not cursor:
            break
    return rows


def orca_items(bot, run=run_cmd, orca=None, timeout=45, max_pages=3):
    """Items of one bot including closed ones, or None when unavailable."""
    orca = orca or os.environ.get("ORCA", "orca")
    items, cursor = [], None
    for _ in range(max_pages):
        cmd = [orca, "bot", "item", "list", "--bot", bot, "--all", "--limit", "100", "--json"]
        if cursor:
            cmd += ["--cursor", cursor]
        code, out, _err = run(cmd, timeout)
        data = _json_or_none(out) if code == 0 else None
        if not isinstance(data, dict) or not data.get("ok", True):
            return None if not items else items
        result = data.get("result") or {}
        items += result.get("items") or []
        cursor = result.get("nextCursor")
        if not cursor:
            break
    return items


def omp_usage(run=run_cmd, omp=None, timeout=45):
    omp = omp or os.environ.get("OMP", "omp")
    code, out, _err = run([omp, "usage", "--json"], timeout)
    data = _json_or_none(out) if code == 0 else None
    return data if isinstance(data, dict) else None


def phoenix_spans(base, project, start, end, http=http_request, timeout=8, max_pages=10):
    """Spans of one Phoenix project in [start, end), or None when the project/API is unavailable."""
    spans, cursor = [], None
    for _ in range(max_pages):
        url = "%s/v1/projects/%s/spans?limit=1000&start_time=%s&end_time=%s" % (
            base.rstrip("/"), urllib.request.quote(project, safe=""),
            urllib.request.quote(start.isoformat()), urllib.request.quote(end.isoformat()))
        if cursor:
            url += "&cursor=" + urllib.request.quote(cursor, safe="")
        status, text = http("GET", url, timeout)
        data = _json_or_none(text) if status == 200 else None
        if not isinstance(data, dict):
            return None if not spans else spans
        spans += data.get("data") or []
        cursor = data.get("next_cursor")
        if not cursor:
            break
    return spans


def mask_email(email):
    if not email or "@" not in str(email):
        return None
    local, domain = str(email).split("@", 1)
    return "%s***@%s" % (local[:2], domain)


def now_utc():
    return datetime.now(timezone.utc)
