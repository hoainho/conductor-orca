"""health-scan: collect signals (I/O) then evaluate them (pure) into RED/YELLOW findings per system and profile."""
import hashlib
import json
import os
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from . import health_sources as src
from .common import load_policy, policy_dir
from .health_config import load_config
from .redact import sanitize

RED, YELLOW = "red", "yellow"
DEFAULT_SEVERITY = {
    "phoenix_down": RED, "collector_down": RED, "nano_brain_down": RED, "docker_down": RED,
    "provider_blocked": RED, "quota_low": YELLOW, "usage_unreadable": YELLOW, "jev_unreachable": RED,
    "worker_failed": RED, "item_idle": YELLOW, "fix_rounds_exhausted": RED, "test_weakening": RED,
    "ttsr_spike": YELLOW, "token_spike": YELLOW, "scope_violation": YELLOW,
    "collector_error": RED, "config_error": RED, "source_incomplete": YELLOW, "omp_down": RED, "orca_down": RED, "policy_check_failed": RED, "toolkit_tests_failed": RED, "nano_index_stalled": RED,
}
WEAKENING = ("test_weakening", "tests_removed", "weaken")
SCOPE = ("file_out_of_scope", "file_not_reported", "scope_violation", "scope")


def scan_profiles(policy):
    """One profile per company: legacy files whose company differs from the file name (img2threejs.json) are skipped."""
    return {name: p for name, p in policy["profiles"].items() if p.get("company", name) == name}


def orca_bot(cfg, name, profile):
    return (cfg.get("orca_bots") or {}).get(name) or profile.get("bot")


def finding(fid, message, scope="system", profile=None, cfg=None, command=None, output=None, **data):
    level = ((cfg or {}).get("severity") or {}).get(fid) or DEFAULT_SEVERITY.get(fid, YELLOW)
    row = {"id": fid, "level": level, "scope": scope, "profile": profile, "message": sanitize(message), "data": data}
    if command:
        row["command"] = sanitize(command)
        row["output"] = sanitize(output, 300)
    return row


# ---- gather (I/O) ---------------------------------------------------------------------------------------------

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


class HealthCache:
    """Small JSON cache (~/.conductor/health-cache.json) for once-a-day checks and stall baselines."""

    def __init__(self, path=None):
        self.path = path or os.environ.get("HEALTH_CACHE") or os.path.join(src.HOME, ".conductor", "health-cache.json")
        try:
            with open(self.path, encoding="utf-8") as handle:
                self.data = json.load(handle)
        except (OSError, ValueError):
            self.data = {}

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self.data, handle)
            os.replace(tmp, self.path)
        except OSError:
            pass


def _git(path, *args):
    code, out, _err = src.run_cmd(["git", "-C", path] + list(args), 20)
    return out.strip() if code == 0 else None


def run_in(cmd, cwd, timeout):
    import subprocess
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return res.returncode, res.stdout, res.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout after %ss" % timeout
    except OSError as exc:
        return 127, "", str(exc)


def toolkit_tests_result(cfg, toolkit, now, cache, runner=None):
    """Run the toolkit's own suite at most every toolkit_tests_every_h hours per code state (HEAD + dirty files)."""
    head = _git(toolkit, "rev-parse", "HEAD") or "unknown"
    dirty = _git(toolkit, "status", "--porcelain") or ""
    key = hashlib.sha256((head + "\n" + dirty).encode()).hexdigest()[:16]
    entry = cache.data.get("toolkit_tests") or {}
    when = src.parse_ts(entry.get("ts"))
    if entry.get("key") == key and when and (now - when).total_seconds() < cfg["toolkit_tests_every_h"] * 3600:
        return dict(entry, cached=True)
    cmd = [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."]
    code, out, err = (runner or run_in)(cmd, toolkit, 600)
    text = (err + "\n" + out).strip().splitlines()
    entry = {"ts": now.isoformat(), "key": key, "ok": code == 0, "rc": code,
             "command": "python3 -I -B -m unittest discover -s tests -t .  (cwd %s)" % toolkit,
             "output": "\n".join(text[-1:] if code == 0 else text[-6:])}
    cache.data["toolkit_tests"] = entry
    return dict(entry, cached=False)


def probe_nano_index(cfg, http, now, cache):
    """Per workspace: doc count, last index update, newest file change; stalled when files changed long after the index."""
    status, text = http("GET", cfg["nano_brain_url"].rstrip("/") + "/api/v1/workspaces", cfg["http_timeout_s"])
    if status != 200:
        return None
    try:
        workspaces = json.loads(text)
    except ValueError:
        raise ValueError("nano-brain /api/v1/workspaces returned invalid JSON")
    workspaces = workspaces.get("workspaces") if isinstance(workspaces, dict) else None
    if not isinstance(workspaces, list) or not all(isinstance(w, dict) for w in workspaces):
        raise ValueError("nano-brain /api/v1/workspaces returned an unexpected shape")
    previous = cache.data.get("nano_index") or {}
    out, remember = [], {}
    for ws in workspaces:
        root = ws.get("root_path") or ""
        indexed = src.parse_ts(ws.get("last_document_updated"))
        changed = _newest_change(root, cfg["nano_index"]["max_dirty_files"]) if root and os.path.isdir(root) else None
        row = {"name": ws.get("name"), "root": root, "doc_count": ws.get("doc_count"), "indexed_at": indexed, "changed_at": changed,
               "prev_doc_count": (previous.get(ws.get("name")) or {}).get("doc_count")}
        out.append(row)
        remember[ws.get("name")] = {"doc_count": ws.get("doc_count"), "ts": now.isoformat()}
    cache.data["nano_index"] = remember
    return out


def _newest_change(root, max_files):
    """Newest of: HEAD commit time and mtimes of up to max_files modified/untracked files. None if not a git repo root."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if not top or os.path.realpath(top) != os.path.realpath(root):
        return None
    stamps = []
    head = _git(root, "log", "-1", "--format=%ct")
    if head and head.isdigit():
        stamps.append(float(head))
    for row in (_git(root, "status", "--porcelain") or "").splitlines()[:max_files]:
        path = os.path.join(root, row[3:].split(" -> ")[-1].strip('"'))
        try:
            stamps.append(os.path.getmtime(path))
        except OSError:
            continue
    return src.parse_ts(max(stamps) * 1000) if stamps else None



def jev_last_success(judge_log):
    best = None
    for row in judge_log or []:
        if row.get("error"):
            continue
        ts = src.parse_ts(row.get("ts"))
        if ts and (best is None or ts > best):
            best = ts
    return best


def default_jev_probe():
    """Cheapest real Jev call, through jev-ask so it is logged like any other call."""
    tool = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin", "jev-ask")
    questions = json.dumps({"ok": {"type": "noul", "instructions": "Yes if this message says ping."}})
    code, out, err = src.run_cmd([sys.executable, tool, "--profile", "personal", "--purpose", "health-probe",
                                  "--questions", questions, "--state", '{"message":"ping"}'], 60)
    return {"ok": code == 0, "error": None if code == 0 else (err or out).strip()[:200]}


def gather(cfg, policy, now, run=src.run_cmd, http=src.http_request, ledger=None, judge_log=None, jev_probe=None,
           profiles=None, toolkit_runner=None):
    """Collect every raw signal. Each entry is data or None (= no data)."""
    timeout = cfg["http_timeout_s"]
    cmd_to = cfg["cmd_timeout_s"]
    profiles = profiles or scan_profiles(policy)
    bots = {name: orca_bot(cfg, name, p) for name, p in profiles.items() if orca_bot(cfg, name, p)}
    if cfg.get("nho_bot"):
        bots["__nho__"] = cfg["nho_bot"]
    inputs = {"now": now, "profiles": profiles}

    def probe_http():
        p_status, p_text = http("GET", cfg["phoenix_url"].rstrip("/") + "/healthz", timeout)
        c_status, c_text = http("POST", cfg["collector_url"].rstrip("/") + "/v1/traces", timeout, {"resourceSpans": []})
        n_status, n_text = http("GET", cfg["nano_brain_url"].rstrip("/") + "/health", timeout)
        return {"phoenix": p_status, "phoenix_text": p_text if p_status is None else "", "collector": c_status,
                "collector_text": c_text if c_status is None else "", "nano_brain": n_status, "nano_brain_text": n_text}

    def probe_docker():
        code, out, err = run([os.environ.get("DOCKER", "docker"), "info"], 20)
        return {"rc": code, "output": (err or out).strip()}

    def probe_cmd(cmd, timeout=30):
        code, out, err = run(cmd, timeout)
        return {"rc": code, "command": " ".join(cmd), "output": (out + "\n" + err).strip()}

    toolkit = cfg.get("toolkit_dir") or REPO
    cache = HealthCache(cfg.get("cache_path"))
    errors = []
    orca = None
    try:
        orca = src.orca_cli()
    except src.ConfigError as exc:
        inputs["config_errors"] = [str(exc)]

    def guarded(name, fn, default=None):
        try:
            return fn()
        except Exception as exc:  # one broken collector must not discard the others' evidence
            errors.append({"name": name, "error": "%s: %s" % (type(exc).__name__, sanitize(exc, 120))})
            return default

    with ThreadPoolExecutor(max_workers=8) as pool:
        f_http = pool.submit(probe_http)
        f_docker = pool.submit(probe_docker)
        f_usage = pool.submit(src.omp_usage, run, None, cmd_to)
        f_omp = pool.submit(probe_cmd, [os.environ.get("OMP", "omp"), "--version"])
        f_orca = pool.submit(probe_cmd, [orca, "status"]) if orca else None
        f_policy = pool.submit(probe_cmd, [sys.executable, os.path.join(REPO, "bin", "policy-check")], 60)
        f_index = pool.submit(probe_nano_index, cfg, http, now, cache)
        f_workers = pool.submit(src.orca_workers, run, orca, cmd_to) if orca else None
        f_items = {name: pool.submit(src.orca_items, bot, run, orca, cmd_to) for name, bot in bots.items()} if orca else {}
        spans = {}
        base_start = now - timedelta(days=cfg["ttsr"]["baseline_days"])
        f_spans = {name: pool.submit(src.phoenix_spans, cfg["phoenix_url"], "conductor-" + name, base_start, now, http,
                                     8, cfg["ttsr"]["max_pages"]) for name in profiles}
        inputs["http"] = guarded("http", f_http.result, {})
        inputs["docker"] = guarded("docker", f_docker.result)
        inputs["omp_version"] = guarded("omp_version", f_omp.result)
        inputs["orca_status"] = guarded("orca_status", f_orca.result) if f_orca else None
        inputs["policy_check"] = guarded("policy_check", f_policy.result)
        inputs["nano_index"] = guarded("nano_index", f_index.result)
        inputs["usage"] = guarded("omp_usage", f_usage.result)
        inputs["workers"] = guarded("workers", f_workers.result) if f_workers else None
        inputs["items"] = {name: guarded("items:%s" % name, f.result) for name, f in f_items.items()}
        for name, f in f_spans.items():
            spans[name] = guarded("phoenix:%s" % name, f.result)
        inputs["spans"] = spans
    inputs["toolkit_tests"] = guarded("toolkit_tests", lambda: toolkit_tests_result(cfg, toolkit, now, cache, toolkit_runner)) \
        if cfg.get("toolkit_tests_enabled", True) else None
    inputs["ledger"] = guarded("ledger", lambda: ledger if ledger is not None else src.load_ledger())
    inputs["judge_log"] = guarded("judge_log", lambda: judge_log if judge_log is not None else src.load_judge_log(), [])
    last = jev_last_success(inputs["judge_log"])
    inputs["jev"] = {"last_success": last, "probe": None}
    if last is None or (now - last).total_seconds() > cfg["jev_stale_s"]:
        attempt = cache.data.get("jev_probe") or {}
        when = src.parse_ts(attempt.get("ts"))
        if when and 0 <= (now - when).total_seconds() < cfg["jev_stale_s"] and attempt.get("ok") is False:
            inputs["jev"]["probe"] = {"ok": False, "error": attempt.get("error"), "reused": True}
        else:
            probe = guarded("jev_probe", lambda: (jev_probe or default_jev_probe)(), {"ok": False, "error": "probe crashed"})
            inputs["jev"]["probe"] = probe
            cache.data["jev_probe"] = {"ts": now.isoformat(), "ok": bool(probe.get("ok")), "error": probe.get("error")}
            if probe.get("ok"):
                inputs["jev"]["last_success"] = now
    cache.save()
    inputs["collector_errors"] = errors
    return inputs


# ---- evaluate (pure) ------------------------------------------------------------------------------------------

def evaluate_system(inputs, cfg):
    out, signals = [], {}
    http = inputs.get("http") or {}

    def check(key, ok, fid, msg, command, output):
        signals[key] = "ok" if ok else "down"
        if not ok:
            out.append(finding(fid, msg, cfg=cfg, command=command, output=output))

    def http_out(status, text):
        return "HTTP %s" % status if status else "no connection: %s" % (text or "")

    check("phoenix", http.get("phoenix") == 200, "phoenix_down", "Phoenix /healthz không trả 200",
          "GET %s/healthz" % cfg["phoenix_url"], http_out(http.get("phoenix"), http.get("phoenix_text")))
    check("collector", http.get("collector") == 200, "collector_down", "OTLP collector không nhận được POST rỗng",
          "POST %s/v1/traces {\"resourceSpans\":[]}" % cfg["collector_url"], http_out(http.get("collector"), http.get("collector_text")))
    nano_ok = http.get("nano_brain") == 200 and '"ready":true' in (http.get("nano_brain_text") or "").replace(" ", "")
    check("nano_brain", nano_ok, "nano_brain_down", "nano-brain /health không ready",
          "GET %s/health" % cfg["nano_brain_url"], "%s %s" % (http_out(http.get("nano_brain"), ""), (http.get("nano_brain_text") or "")[:120]))
    docker = inputs.get("docker")
    if docker is None:
        docker = {"rc": inputs.get("docker_rc"), "output": ""}
    check("docker", docker.get("rc") == 0, "docker_down", "Docker không chạy", "docker info", "exit %s: %s" % (docker.get("rc"), docker.get("output")))
    for key, fid, msg in (("omp_version", "omp_down", "omp không khởi động được"), ("orca_status", "orca_down", "Orca runtime không sẵn sàng"),
                          ("policy_check", "policy_check_failed", "policy-check không pass với policy thật")):
        probe = inputs.get(key)
        if probe is not None:
            check(key, probe.get("rc") == 0, fid, msg, probe.get("command"), "exit %s: %s" % (probe.get("rc"), probe.get("output")))
    tests = inputs.get("toolkit_tests")
    if tests is not None:
        check("toolkit_tests", tests.get("ok"), "toolkit_tests_failed", "bộ test của toolkit đang đỏ%s" % (" (kết quả cache)" if tests.get("cached") else ""),
              tests.get("command"), "exit %s: %s" % (tests.get("rc"), tests.get("output")))
    index = inputs.get("nano_index")
    if index is not None:
        stalled = []
        limit = timedelta(hours=cfg["nano_index"]["stall_hours"])
        for ws in index:
            if ws["changed_at"] and ws["indexed_at"] and ws["changed_at"] - ws["indexed_at"] > limit \
                    and ws["prev_doc_count"] is not None and ws["prev_doc_count"] == ws["doc_count"]:
                stalled.append(ws)
        signals["nano_index"] = "stalled" if stalled else "ok"
        for ws in stalled:
            out.append(finding("nano_index_stalled", "index nano-brain '%s' đứng: file đổi lúc %s nhưng index cập nhật cuối %s, số doc không tăng (%s)" % (
                ws["name"], ws["changed_at"].isoformat(timespec="minutes"), ws["indexed_at"].isoformat(timespec="minutes"), ws["doc_count"]),
                cfg=cfg, command="GET %s/api/v1/workspaces + git -C %s status" % (cfg["nano_brain_url"], ws["root"]),
                output="doc_count=%s last_document_updated=%s" % (ws["doc_count"], ws["indexed_at"]), workspace=ws["name"]))

    for text in inputs.get("config_errors") or []:
        signals["orca_cli"] = "missing"
        out.append(finding("config_error", sanitize(text, 240), cfg=cfg, command="resolve orca CLI", output=sanitize(text, 240)))
    for err in inputs.get("collector_errors") or []:
        protected = any(name in err["name"].lower() for name in ("smartosc", "playpark"))
        detail = "chi tiết đã ẩn" if protected else sanitize(err["error"], 120)
        out.append(finding("collector_error", "bộ thu thập '%s' lỗi: %s" % (err["name"], detail), cfg=cfg,
                           command="collector " + err["name"], output=detail))
    usage = inputs.get("usage")
    if usage is None:
        signals["omp_usage"] = "unreadable"
        out.append(finding("usage_unreadable", "omp usage --json không đọc được", cfg=cfg))
    else:
        signals["omp_usage"] = "ok"
        by_provider = {}
        for report in usage.get("reports") or []:
            by_provider.setdefault(report.get("provider"), []).append(report)
        for provider, reports in by_provider.items():
            blocked = [bool((r.get("metadata") or {}).get("limitReached")) for r in reports]
            if blocked and all(blocked):
                signals["omp_usage"] = "blocked"
                out.append(finding("provider_blocked", "provider %s bị chặn hoàn toàn (limitReached mọi tài khoản)" % provider,
                                   cfg=cfg, provider=provider))
                continue
            for report in reports:
                for limit in report.get("limits") or []:
                    frac = (limit.get("amount") or {}).get("remainingFraction")
                    if isinstance(frac, (int, float)) and not isinstance(frac, bool) and frac <= cfg["quota_warn_remaining"]:
                        acct = src.mask_email((report.get("metadata") or {}).get("email")) or provider
                        out.append(finding("quota_low", "%s (%s, %s) còn %.0f%%" % (provider, acct, limit.get("label"), frac * 100),
                                           cfg=cfg, provider=provider, remaining=frac))

    jev = inputs.get("jev") or {}
    probe = jev.get("probe")
    if probe is None:
        signals["jev"] = "ok (last success %s)" % (jev.get("last_success").isoformat() if jev.get("last_success") else "n/a")
    elif probe.get("ok"):
        signals["jev"] = "ok (probed)"
    else:
        signals["jev"] = "down"
        out.append(finding("jev_unreachable", "Jev không gọi được: %s" % (probe.get("error") or "không rõ"), cfg=cfg,
                           command="bin/jev-ask --profile personal --purpose health-probe (noul ping)", output=probe.get("error")))
    return out, signals


def _span_is_ttsr(span):
    if "ttsr" in str(span.get("name", "")).lower():
        return True
    return any(str(k).lower().startswith("ttsr") for k in (span.get("attributes") or {}))


def ttsr_signal(spans, now, cfg):
    """(current count, baseline per window, spike?) from Phoenix spans; None when spans unavailable."""
    if spans is None:
        return None
    window = timedelta(hours=cfg["ttsr"]["window_h"])
    base_start = now - timedelta(days=cfg["ttsr"]["baseline_days"])
    current = base_total = 0
    for span in spans:
        if not _span_is_ttsr(span):
            continue
        ts = src.parse_ts(span.get("start_time"))
        if ts is None:
            continue
        if ts >= now - window:
            current += 1
        elif ts >= base_start:
            base_total += 1
    windows = max((now - window - base_start) / window, 1)
    baseline = base_total / windows
    spike = current >= cfg["ttsr"]["min_count"] and current >= cfg["ttsr"]["factor"] * max(baseline, 1.0)
    return {"current": current, "baseline_per_window": round(baseline, 2), "spike": spike}


def token_spikes(lines, now, cfg):
    spec = cfg["token_spike"]
    recent_start = now - timedelta(hours=spec["window_h"])
    base_start = now - timedelta(days=spec["baseline_days"])
    base, recent = [], []
    for row in lines:
        ts = src.parse_ts(row.get("ts"))
        total = src.tokens_total(row.get("tokens"))
        if ts is None or total is None:
            continue
        if ts >= recent_start:
            recent.append((row, total))
        elif ts >= base_start:
            base.append(total)
    if len(base) < spec["min_samples"]:
        return []
    median = statistics.median(base)
    if median <= 0:
        return []
    return [(row, total, median) for row, total in recent if total > spec["factor"] * median]


def evaluate_profile(name, inputs, cfg):
    now = inputs["now"]
    profile = inputs["profiles"][name]
    bot = orca_bot(cfg, name, profile)
    out, unavailable, info = [], [], {"bot": bot, "status": profile.get("status")}
    if profile.get("status") not in (None, "active"):
        info["note"] = "profile %s (chưa hoạt động)" % profile.get("status")
        return out, unavailable, info
    # items, dispatches
    items = (inputs.get("items") or {}).get(name)
    if items is None:
        unavailable.append("items:%s" % name)
    else:
        if not getattr(items, "complete", True):
            reason = "chi tiết đã ẩn" if name in ("smartosc", "playpark") else getattr(items, "reason", "")
            unavailable.append("items:%s (incomplete: %s)" % (name, reason))
            out.append(finding("source_incomplete", "%s: danh sách item chưa đầy đủ (%s); có thể sót worker lỗi" % (bot, reason),
                               "profile", name, cfg))
        window = timedelta(hours=cfg["worker_failure_window_h"])
        for item in items:
            links = item.get("links") or []
            live = any(l.get("kind") == "dispatch" and l.get("state") == "working" for l in links)
            for link in links:
                if link.get("kind") != "dispatch" or link.get("state") not in ("failed", "stopped") or link.get("report"):
                    continue
                settled = src.parse_ts(link.get("settledAt"))
                if settled and now - settled <= window:
                    out.append(finding("worker_failed", "%s item #%s: worker %s %s không có worker_done"
                                       % (bot, item.get("number"), link.get("ref"), link.get("state")),
                                       "profile", name, cfg, item=item.get("number"), dispatch=link.get("ref")))
            status = item.get("status")
            limit_h = (cfg["idle_hours"] or {}).get(status)
            last = src.parse_ts(item.get("lastActivityAt") or item.get("updatedAt"))
            if limit_h and last and not live and now - last > timedelta(hours=limit_h):
                out.append(finding("item_idle", "%s item #%s (%s) im lặng %.0f giờ" % (
                    bot, item.get("number"), status, (now - last).total_seconds() / 3600), "profile", name, cfg,
                    item=item.get("number")))
    # ledger flags
    ledger = inputs.get("ledger")
    mine = [r for r in (ledger or []) if r.get("company") == name]
    if ledger is None:
        unavailable.append("ledger")
    else:
        start = now - timedelta(hours=cfg["flag_window_h"])
        seen = set()
        for row in mine:
            ts = src.parse_ts(row.get("ts"))
            if ts is None or ts < start:
                continue
            codes = src.flag_codes(row)
            ref = "item %s dispatch %s" % (row.get("item"), row.get("dispatch"))
            checks = (
                ("fix_rounds_exhausted", "fix_rounds_exhausted" in codes or (row.get("outcome") == "send_back" and
                                                                             int(row.get("attempt") or 0) >= cfg["max_fix_rounds"]),
                 "hết vòng sửa (%s)"),
                ("test_weakening", any(w in c for c in codes for w in WEAKENING), "cờ làm yếu test (%s)"),
                ("scope_violation", any(w in c for c in codes for w in SCOPE), "vi phạm phạm vi báo cáo (%s)"),
            )
            for fid, hit, text in checks:
                if hit and (fid, ref) not in seen:
                    seen.add((fid, ref))
                    out.append(finding(fid, "%s: %s" % (bot, text % ref), "profile", name, cfg, item=row.get("item"),
                                       dispatch=row.get("dispatch")))
        for row, total, median in token_spikes(mine, now, cfg):
            out.append(finding("token_spike", "%s: token/task %d gấp %.1f lần trung vị %d (item %s)" % (
                bot, total, total / median, median, row.get("item")), "profile", name, cfg, item=row.get("item")))
    # TTSR (Phoenix)
    spans = (inputs.get("spans") or {}).get(name)
    if spans is not None and not getattr(spans, "complete", True):
        reason = "chi tiết đã ẩn" if name in ("smartosc", "playpark") else getattr(spans, "reason", "")
        unavailable.append("phoenix:conductor-%s (incomplete: %s)" % (name, reason))
        out.append(finding("source_incomplete", "%s: span Phoenix bị cắt (%s); bỏ qua baseline TTSR" % (bot, reason), "profile", name, cfg))
        spans = None
        ttsr = None
    else:
        ttsr = ttsr_signal(spans, now, cfg)
    if spans is None:
        if "phoenix:conductor-%s" % name not in unavailable and not any(u.startswith("phoenix:conductor-%s" % name) for u in unavailable):
            unavailable.append("phoenix:conductor-%s" % name)
    else:
        info["ttsr"] = ttsr
        if ttsr["spike"]:
            out.append(finding("ttsr_spike", "%s: TTSR %d lần/%dh, baseline %.1f" % (
                bot, ttsr["current"], cfg["ttsr"]["window_h"], ttsr["baseline_per_window"]), "profile", name, cfg))
    return out, unavailable, info


def evaluate(inputs, cfg):
    findings, signals = evaluate_system(inputs, cfg)
    profiles, unavailable = {}, []
    if not getattr(inputs.get("workers"), "complete", True):
        unavailable.append("workers (incomplete: %s)" % getattr(inputs["workers"], "reason", ""))
        findings.append(finding("source_incomplete", "danh sách worker Orca chưa đầy đủ (%s)" % getattr(inputs["workers"], "reason", ""), cfg=cfg))
    for name in sorted(inputs["profiles"]):
        f, u, info = evaluate_profile(name, inputs, cfg)
        findings += f
        unavailable += [x for x in u if x not in unavailable]
        profiles[name] = dict(info, findings=[x["id"] for x in f])
    level = "RED" if any(f["level"] == RED for f in findings) else "YELLOW" if findings else "GREEN"
    unavailable = [sanitize(u, 200) for u in unavailable]
    return {"schema_version": 1, "generated_at": inputs["now"].isoformat(), "status": level, "findings": findings,
            "system": signals, "profiles": profiles, "unavailable": unavailable}


def render_precheck(report):
    reds = [f for f in report["findings"] if f["level"] == RED]
    yellows = [f for f in report["findings"] if f["level"] == YELLOW]
    lines = [report["generated_at"]]
    if reds:
        lines.append("RED: " + " ".join(sorted({f["id"] + (":" + f["profile"] if f["profile"] else "") for f in reds})))
    else:
        lines.append("GREEN" + (" (%d cảnh báo vàng)" % len(yellows) if yellows else ""))
    for f in reds + yellows:
        lines.append("- [%s] %s" % (f["level"], f["message"]))
        if f.get("command"):
            lines.append("    $ %s  →  %s" % (f["command"], f.get("output") or "(không có output)"))
    if report["unavailable"]:
        lines.append("- chưa có dữ liệu: " + ", ".join(report["unavailable"]))
    return "\n".join(lines) + "\n"


def run_scan(cfg=None, now=None, **kwargs):
    cfg = cfg or load_config()
    now = now or src.now_utc()
    policy = load_policy(policy_dir())
    inputs = gather(cfg, policy, now, **kwargs)
    return evaluate(inputs, cfg), inputs


def write_summary(path, text):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def scanner_error(precheck, out, exc):
    """Sanitized RED result for any unexpected failure. Never raises; never leaves a stale summary behind."""
    reason = "%s: %s" % (type(exc).__name__, sanitize(exc, 160))
    text = "%s\nRED: health-scan-error\n- [red] health-scan lỗi nội bộ: %s\n" % (src.now_utc().isoformat(), reason)
    print(text, file=sys.stderr, end="")
    if out:
        try:
            write_summary(out, text)
        except Exception:
            try:
                os.remove(out)          # a stale GREEN must not outlive a failed scan
            except OSError:
                pass
    return 0 if precheck else 2


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="health-scan", description="Hourly health signals per system and profile.")
    parser.add_argument("--precheck", action="store_true", help="write a short summary to --out; exit 0 = RED (wake Nho), 1 = no RED")
    parser.add_argument("--out", help="summary file for --precheck")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    parser.add_argument("--config", help="threshold file (default config/health.json + HEALTH_CONFIG)")
    args = parser.parse_args(argv)
    try:
        report, _inputs = run_scan(load_config(args.config))
        text = render_precheck(report)
        if args.out:
            write_summary(args.out, text)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif not args.precheck:
            sys.stdout.write(text)
    except Exception as exc:  # the CLI boundary: configuration, collection, evaluation, rendering and the summary write
        return scanner_error(args.precheck, args.out, exc)
    if args.precheck:
        return 0 if report["status"] == "RED" else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
