"""daily-digest: Vietnamese task-status report (checklist per task) under 3500 characters. Never invents a state."""
import json
import re
import sys
from datetime import timedelta

from . import health_sources as src
from .common import load_policy, policy_dir, vendor_of
from .health_config import load_config
from .health_scan import RED, evaluate, gather, orca_bot, scan_profiles
from .redact import sanitize, strip_url

LIMIT = 3500
NO_TASKS = "Hôm nay không có task nào được giao."
CODE_ROLES = ("implement", "debug", "mechanical", "chore")
OK, TODO, NA, FAIL, UNKNOWN = "☑", "☐", "—", "✗", "?"


# ---- helpers --------------------------------------------------------------------------------------------------

def short(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: max(n - 1, 1)].rstrip() + "…"


def _lane_from_judge(judge_log, profile, number):
    lane = None
    for row in judge_log or []:
        if row.get("profile") != profile or str(row.get("item")) != str(number) or row.get("error"):
            continue
        if row.get("purpose") not in ("lane", "intake"):
            continue
        answer = ((row.get("answers") or {}).get("lane") or {}).get("choice")
        if answer:
            lane = str(answer).replace("_", "-")
    return lane


def parse_pr_ref(ref):
    """'https://github.com/o/r/pull/3' | 'o/r#3' -> gh args list, or None."""
    if not ref:
        return None
    ref = str(ref).strip()
    if ref.startswith("http"):
        return [ref]
    match = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", ref)
    return [match.group(2), "--repo", match.group(1)] if match else None


def gh_pr_state(ref, run=src.run_cmd):
    """{'state','merged','draft','ci': pass|fail|pending|None} from gh, or None when gh cannot answer."""
    args = parse_pr_ref(ref)
    if not args:
        return None
    code, out, _err = run(["gh", "pr", "view"] + args + ["--json", "state,isDraft,mergedAt,statusCheckRollup"], 30)
    if code != 0:
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    states = []
    for check in data.get("statusCheckRollup") or []:
        conclusion = (check.get("conclusion") or check.get("state") or "").upper()
        status = (check.get("status") or "").upper()
        if status and status != "COMPLETED":
            states.append("pending")
        elif conclusion in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            states.append("pass")
        elif conclusion in ("PENDING", "EXPECTED", ""):
            states.append("pending")
        else:
            states.append("fail")
    ci = "fail" if "fail" in states else "pending" if "pending" in states else "pass" if states else None
    return {"state": data.get("state"), "merged": bool(data.get("mergedAt")) or data.get("state") == "MERGED",
            "draft": bool(data.get("isDraft")), "ci": ci}


def split_done_means(text, limit=6):
    parts = [p.strip(" .;") for p in re.split(r"(?<=[.;])\s+", str(text or "")) if p.strip(" .;")]
    return parts[:limit]


# ---- stage model ----------------------------------------------------------------------------------------------

def _stage(sym, label, detail=None, reason=None):
    return {"sym": sym, "label": label, "detail": detail, "reason": reason}


def product_stages(task, cfg, now, workers_by_dispatch, gh):
    """Checklist stages for a company-bot item. Returns (stages, owner_action)."""
    lines = task["ledger"]
    links = [l for l in task["links"] if l.get("kind") == "dispatch"]
    lane = task["lane"]
    owner_action = None
    by_role = lambda roles: [r for r in lines if r.get("role") in roles]
    plan, code, verify, review = by_role(("plan",)), by_role(CODE_ROLES), by_role(("verify",)), by_role(("review", "security"))
    working = [l for l in links if l.get("state") == "working"]

    started = task["status"] != "planned" or bool(lines or links or lane)
    stages = [_stage(OK if started else TODO, "Tiếp nhận")]

    if lane == "tiny":
        stages += [_stage(NA, "Thiết kế"), _stage(NA, "Bạn duyệt thiết kế")]
        design_ok = True
    else:
        if any(r.get("outcome") == "accepted" for r in plan):
            design = _stage(OK, "Thiết kế")
        elif any(r.get("outcome") in ("failed", "abandoned") for r in plan):
            design = _stage(FAIL, "Thiết kế", reason="@plan thất bại")
        elif lane is None and not plan and (code or links):
            design = _stage(UNKNOWN, "Thiết kế", reason="chưa rõ")
        else:
            design = _stage(TODO, "Thiết kế")
        design_ok = design["sym"] == OK
        if design_ok and (code or (links and not plan)):
            approve = _stage(OK, "Bạn duyệt thiết kế")
        elif design["sym"] == UNKNOWN:
            approve = _stage(UNKNOWN, "Bạn duyệt thiết kế", reason="chưa rõ")
        else:
            approve = _stage(TODO, "Bạn duyệt thiết kế")
            if design_ok and task["status"] == "needs_you":
                owner_action = "duyệt thiết kế"
        stages += [design, approve]

    def rank(row):
        return (int(row.get("attempt") or 1), src.parse_ts(row.get("ts")) or src.parse_ts(0))

    def latest(rows):
        """Current state per subtask: the highest attempt (then newest line) of each subtask / dispatch. Older attempts are history."""
        best = {}
        for i, row in enumerate(rows):
            key = row.get("subtask") or row.get("dispatch") or "line-%d" % i
            if key not in best or rank(row) >= rank(best[key]):
                best[key] = row
        return best

    code_by_dispatch = latest(code)
    total = len(code_by_dispatch)
    done = sum(1 for r in code_by_dispatch.values() if r.get("outcome") == "accepted")
    failed = [r for r in code_by_dispatch.values() if r.get("outcome") in ("failed", "abandoned")]
    dead = [l for l in links if l.get("state") in ("failed", "stopped") and not l.get("report")
            and l.get("settledAt") and src.parse_ts(l["settledAt"]) >= now - timedelta(hours=cfg["worker_failure_window_h"])]
    ghost = [l for l in working if (workers_by_dispatch.get(l.get("ref")) or {}).get("liveness") == "exited"]
    count = "%d/%s task con" % (done, total or "?")
    if failed or dead or ghost:
        why = "worker lỗi" if (failed or dead) else "worker đã thoát, chưa worker_done"
        code_stage = _stage(FAIL, "Code (%s)" % count, reason=why)
    elif total and done == total and not working:
        code_stage = _stage(OK, "Code (%s)" % count)
    elif not (code or links):
        code_stage = _stage(TODO, "Code (0/? task con)")
    else:
        code_stage = _stage(TODO, "Code (%s)" % count)
    stages.append(code_stage)

    def t(rows, key):
        vals = [(r.get("tests") or {}).get(key) for r in rows]
        vals = [v for v in vals if v not in (None, "n/a")]
        return "fail" if "fail" in vals else "pass" if vals else None

    current_rows = list(code_by_dispatch.values()) + list(latest(verify).values())
    l1 = [(r.get("tests") or {}) for r in code_by_dispatch.values()]
    l1_state = "fail" if any(x.get("red") is False or x.get("green") is False for x in l1 if "green" in x or "red" in x) \
        else "pass" if any(x.get("red") and x.get("green") for x in l1) else None

    def current_evidence(key):
        """Authoritative value of one test layer: per subtask / dispatch the newest row carrying it. An older failure of the
        same work is superseded by a newer result (a repair), independent subtasks keep their own state, and a newer
        failure still fails. Equal timestamps: later row wins (verifier rows are appended after implementer rows)."""
        chosen = {}
        for i, row in enumerate(current_rows):
            value = (row.get("tests") or {}).get(key)
            if value in (None, "n/a"):
                continue
            who = row.get("subtask") or row.get("dispatch") or "line-%d" % i
            stamp = src.parse_ts(row.get("ts")) or src.parse_ts(0)
            if who not in chosen or stamp >= chosen[who][0]:
                chosen[who] = (stamp, row)
        return t([entry[1] for entry in chosen.values()], key)

    l2_state = current_evidence("verify")
    l3_state = current_evidence("e2e")
    mutation = {}
    for key, row in latest([r for r in lines if any("mutation_" in c for c in src.flag_codes(r))]).items():
        codes = src.flag_codes(row)
        mutation[key] = "fail" if any("mutation_fail" in c for c in codes) else "pass" if any("mutation_pass" in c for c in codes) else None
    known = [v for v in mutation.values() if v]
    mut = "fail" if "fail" in known else "pass" if known else None
    mark = {"pass": "✓", "fail": "✗", None: "?"}
    detail = "L1%s L2%s L3%s mut%s" % (mark[l1_state], mark[l2_state], "—" if l3_state is None and not code else mark[l3_state], mark[mut])
    if "fail" in (l1_state, l2_state, l3_state):
        bad = [n for n, s in (("L1", l1_state), ("L2", l2_state), ("L3", l3_state)) if s == "fail"]
        test_stage = _stage(FAIL, "Test (%s)" % detail, reason="%s đỏ" % "/".join(bad))
    elif l1_state == "pass" and l2_state == "pass":
        test_stage = _stage(OK, "Test (%s)" % detail)
    else:
        test_stage = _stage(TODO, "Test (%s)" % detail)
    stages.append(test_stage)

    rounds = max([int(r.get("attempt") or 1) for r in review] or [0])
    same_vendor = False
    if review and code:
        same_vendor = vendor_of(review[-1].get("model_actual") or "") == vendor_of(code[-1].get("model_actual") or "") \
            and review[-1].get("model_actual") and code[-1].get("model_actual")
    last_review = review[-1] if review else None
    if same_vendor:
        rev = _stage(FAIL, "Review khác hãng (vòng %d)" % rounds, reason="cùng hãng với implementer")
    elif last_review and last_review.get("outcome") == "accepted" or last_review and last_review.get("review") == "accept":
        rev = _stage(OK, "Review khác hãng (vòng %d)" % rounds)
    elif rounds >= cfg["max_fix_rounds"] and last_review and last_review.get("outcome") == "send_back":
        rev = _stage(FAIL, "Review khác hãng (vòng %d)" % rounds, reason="hết vòng sửa")
        owner_action = owner_action or "quyết định sau %d vòng review" % rounds
    else:
        rev = _stage(TODO, "Review khác hãng" + (" (vòng %d)" % rounds if rounds else ""))
    stages.append(rev)

    pr = next((r.get("pr") for r in reversed(lines) if r.get("pr")), None) or next(
        (l.get("pr") for l in links if l.get("pr")), None)
    info = gh.get(pr) if pr else None
    ledger_ci = next(((r.get("tests") or {}).get("ci") for r in reversed(lines) if (r.get("tests") or {}).get("ci") not in (None, "n/a")), None)
    ci = (info or {}).get("ci") or ledger_ci
    if not pr:
        pr_stage = _stage(TODO, "PR + CI")
    elif ci == "pass":
        pr_stage = _stage(OK, "PR + CI")
    elif ci == "fail":
        pr_stage = _stage(FAIL, "PR + CI", reason="CI đỏ")
    elif ci == "pending":
        pr_stage = _stage(TODO, "PR + CI", reason="CI đang chạy")
    else:
        pr_stage = _stage(UNKNOWN, "PR + CI", reason="chưa rõ CI")
    stages.append(pr_stage)

    if info and info.get("merged"):
        merge = _stage(OK, "Merge")
    elif info and info.get("state") == "CLOSED":
        merge = _stage(FAIL, "Merge", reason="PR đóng, chưa merge")
    elif pr and info is None:
        merge = _stage(UNKNOWN, "Merge", reason="chưa rõ")
    else:
        merge = _stage(TODO, "Merge")
    if pr_stage["sym"] == OK and merge["sym"] == TODO:
        owner_action = owner_action or "duyệt và merge PR"
    stages.append(merge)
    return stages, owner_action, pr


def nho_stages(task):
    parts = split_done_means(task["done_means"])
    done = task["status"] == "done"
    if not parts:
        return [_stage(UNKNOWN, "chưa rõ done-means")], None
    return [_stage(OK if done else TODO, short(sanitize(p), 42)) for p in parts], None


def _question_text(question):
    if isinstance(question, dict):
        text = question.get("text") or question.get("question") or question.get("prompt") or ""
        options = question.get("options") or []
        names = [o.get("label") if isinstance(o, dict) else o for o in options]
        return short(text, 70) + (" [%s]" % "/".join(str(n) for n in names if n) if names else "")
    return short(question, 90) if question else None


URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
STATUS_ORDER = {"Chưa bắt đầu": 2, "Chờ bạn duyệt": 0, "Sẵn sàng merge": 0, "Lỗi": 1, "Kẹt": 1, "Đang review": 2, "Chờ CI": 2, "Đang làm": 2, "Xong": 3, "Đã merge": 3}


def pr_url(ref):
    ref = str(ref or "").strip()
    if ref.startswith("http"):
        return ref
    match = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", ref)
    return "https://github.com/%s/pull/%s" % (match.group(1), match.group(2)) if match else None


_GH_PR = re.compile(r"^https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)$")
_ARTIFACT = re.compile(r"^https://claude\.ai/artifact/([\w-]+)$")
_DESIGN = re.compile(r"^https://github\.com/([\w.-]+/[\w.-]+)/blob/[\w./-]+/docs/design/[\w./-]+\.md$")


def canonical_link(url, protected):
    """(label, canonical URL) for an approved, credential-free link, else None. Protected profiles get GitHub PR links only."""
    clean = strip_url(str(url or "").strip().rstrip(".,;"))
    match = _GH_PR.match(clean)
    if match:
        return "PR #%s" % match.group(2), clean
    if protected:
        return None
    if _ARTIFACT.match(clean):
        return "Artifact", clean
    if _DESIGN.match(clean):
        return "Thiết kế", clean
    return None


def task_links(task, protected):
    """Real links only: PR refs from the ledger and approved URLs the item carries, reduced to canonical form."""
    out, seen = [], set()
    candidates = [pr_url(r.get("pr")) or r.get("pr") for r in task["ledger"] if r.get("pr")]
    item = task["item"]
    texts = [item.get("description") or "", item.get("closeNote") or ""] + [str(l.get("ref") or "") for l in task["links"]
                                                                              if l.get("kind") != "dispatch"]
    for text in texts:
        candidates += URL_RE.findall(text)
    for url in candidates:
        found = canonical_link(url, protected)
        if found and found[1] not in seen:
            seen.add(found[1])
            out.append(found)
    return out


def is_protected(cfg, profile):
    return profile in set(cfg.get("protected_profiles") or [])


def classify(task, cfg, now, workers_by_dispatch, gh):
    if task["is_nho"]:
        stages, owner_action = nho_stages(task)
    else:
        stages, owner_action, _pr = product_stages(task, cfg, now, workers_by_dispatch, gh)
    question = _question_text(task["question"])
    owner_who = None
    protected = is_protected(cfg, task["profile"])
    if task["status"] == "needs_you":
        owner_action = ("trả lời câu hỏi trên item" if protected else sanitize(question, 90)) if question else (owner_action or "trả lời item")
    if owner_action:
        owner_who = "Bạn"
    live = any(l.get("kind") == "dispatch" and l.get("state") == "working"
               and (workers_by_dispatch.get(l.get("ref")) or {}).get("liveness") != "exited" for l in task["links"])
    current = next((s for s in stages if s["sym"] not in (OK, NA)), None)
    failed = any(s["sym"] == FAIL for s in stages)
    idle, idle_reason = False, None
    if not failed and task["status"] in ("in_progress", "planned"):
        limit_h = (cfg["idle_hours"] or {}).get(task["status"])
        last = task["last_activity"]
        if limit_h and last and not live and now - last > timedelta(hours=limit_h):
            idle = True
            idle_reason = "im lặng %.0f giờ" % ((now - last).total_seconds() / 3600)
    by_label = {s["label"].split(" (")[0]: s for s in stages}
    pr_stage, merge, review = by_label.get("PR + CI"), by_label.get("Merge"), by_label.get("Review khác hãng")
    reason = next((s["reason"] for s in stages if s["sym"] == FAIL and s["reason"]), None)
    if task["status"] == "done":
        status = "Đã merge" if merge and merge["sym"] == OK else ("Xong" if not (pr_stage and pr_stage["sym"] != TODO) else "Đang làm")
        if not task["is_nho"] and merge and merge["sym"] == UNKNOWN:
            status = "Xong"
    elif failed:
        status = "Lỗi"
    elif owner_who and task["status"] == "needs_you" or (owner_action and "duyệt thiết kế" in owner_action):
        status = "Chờ bạn duyệt"
    elif idle:
        status = "Kẹt"
    elif pr_stage and pr_stage["sym"] == OK and merge and merge["sym"] == TODO:
        status = "Sẵn sàng merge"
    elif pr_stage and pr_stage["sym"] in (TODO, UNKNOWN) and pr_stage["reason"] in ("CI đang chạy", "chưa rõ CI"):
        status = "Chờ CI"
    elif review and review["sym"] == TODO and by_label.get("Test") and by_label["Test"]["sym"] == OK:
        status = "Đang review"
    elif task["status"] == "planned" and not live and not any(l.get("kind") == "dispatch" for l in task["links"]):
        status = "Chưa bắt đầu"
    else:
        status = "Đang làm"
    relevant = [s for s in stages if s["sym"] != NA]
    if task["is_nho"]:
        parts = len(relevant)
        progress = ("%d/%d · xong" % (parts, parts)) if task["status"] == "done" else "chưa rõ · %d phần done-means" % parts
        where = {"done": "xong", "needs_you": "chờ bạn", "planned": "chưa bắt đầu"}.get(task["status"]) or "đang làm"
    else:
        done = sum(1 for s in relevant if s["sym"] == OK)
        stage = "Xong" if current is None else (current["label"] if current["label"].startswith("Code") else current["label"].split(" (")[0])
        if idle and current:
            stage += " (%s)" % idle_reason
        elif failed and reason:
            stage = next(s["label"] for s in stages if s["sym"] == FAIL) + " (%s)" % reason
        progress = "%d/%d · %s" % (done, len(relevant), stage)
        where = current["label"].split(" (")[0] if current else "xong"
    if owner_action and owner_who:
        nxt = "Bạn: %s" % owner_action
    elif status == "Lỗi":
        nxt = "%s: sửa — %s" % (task["bot"], reason or "xem chi tiết")
    elif status == "Kẹt":
        nxt = "Nho: kiểm tra — %s" % idle_reason
    elif status == "Chờ CI":
        nxt = "CI chạy tự động"
    elif status == "Đang review":
        nxt = "Reviewer khác hãng"
    elif status in ("Đã merge", "Xong"):
        nxt = "—"
    else:
        nxt = "%s: %s" % (task["bot"], where)
    return {"status": status, "stages": stages, "progress": progress, "next": nxt, "owner": owner_action if owner_who else None,
            "where": where, "links": task_links(task, protected), "group": STATUS_ORDER.get(status, 2)}


# ---- build ----------------------------------------------------------------------------------------------------

def build_tasks(inputs, cfg, now, run=src.run_cmd):
    """Normalized task records for every open item and every item finished in the last 24 h."""
    workers_by_dispatch = {w.get("dispatchId"): w for w in inputs.get("workers") or []}
    ledger = inputs.get("ledger") or []
    judge = inputs.get("judge_log") or []
    titles = cfg.get("profile_titles") or {}
    tasks, prs = [], set()
    sources = [(name, orca_bot(cfg, name, p), titles.get(name, name), False, inputs["items"].get(name))
               for name, p in inputs["profiles"].items() if p.get("status") in (None, "active")]
    if cfg.get("nho_bot"):
        sources.append(("nho", cfg["nho_bot"], cfg.get("nho_title", "Nền tảng"), True, inputs["items"].get("__nho__")))
    unavailable = []
    for name, bot, title, is_nho, items in sources:
        if items is None:
            unavailable.append(bot)
            continue
        for item in items:
            status = item.get("status")
            closed = src.parse_ts(item.get("closedAt") or item.get("updatedAt"))
            if status == "done" and not (closed and now - closed <= timedelta(hours=24)):
                continue
            mine = [] if is_nho else [r for r in ledger if r.get("company") == name and str(r.get("item")) == str(item.get("number"))]
            task = {"bot": bot, "profile": name, "title_group": title, "is_nho": is_nho, "number": item.get("number"),
                    "title": item.get("title"), "status": status, "question": item.get("question"),
                    "links": item.get("links") or [], "ledger": mine, "done_means": item.get("doneMeans"),
                    "lane": None if is_nho else _lane_from_judge(judge, name, item.get("number")),
                    "last_activity": src.parse_ts(item.get("lastActivityAt") or item.get("updatedAt")), "item": item}
            prs.update(r["pr"] for r in mine if r.get("pr"))
            tasks.append(task)
    gh = {}
    for ref in sorted(prs):
        info = gh_pr_state(ref, run)
        if info:
            gh[ref] = info
    for task in tasks:
        task["view"] = classify(task, cfg, now, workers_by_dispatch, gh)
        task["public"] = project(task, cfg)
    return tasks, unavailable


def project(task, cfg):
    """The only record any renderer may read. Protected profiles expose no free-form text at all."""
    view = task["view"]
    protected = is_protected(cfg, task["profile"])
    return {"bot": task["bot"], "profile": task["profile"], "group": task["title_group"], "number": task["number"],
            "title": "(nội dung ẩn)" if protected else sanitize(task["title"], 80),
            "status": view["status"], "progress": sanitize(view["progress"], 90), "next": sanitize(view["next"], 110),
            "owner": sanitize(view["owner"], 110) if view["owner"] else None, "links": list(view["links"]),
            "lane": None if protected else task["lane"], "view_group": view["group"]}


def to_json(tasks, text):
    return {"text": text, "tasks": [{k: t["public"][k] for k in ("bot", "profile", "number", "title", "lane", "status", "progress", "next", "links")}
                                    | {"stages": [{k: s[k] for k in ("sym", "label", "reason")} for s in t["view"]["stages"]]}
                                    for t in tasks]}


# ---- render ---------------------------------------------------------------------------------------------------

def cell(text):
    return str(text).replace("|", "/").replace("\n", " ")


def link_cell(links, md=True):
    if not links:
        return "—"
    return " · ".join(("[%s](%s)" % (label, url)) if md else "%s: %s" % (label, url) for label, url in links)


def system_lines(report, quota_findings):
    if report is None:
        return ["Hệ thống: chưa rõ (health-scan không chạy được)"]
    reds = [f for f in report["findings"] if f["level"] == RED and f["id"] != "provider_blocked"]
    if reds:
        line = "Hệ thống: đỏ — " + "; ".join(short(sanitize(f["message"]), 70) for f in reds)
    else:
        line = "Hệ thống: xanh" + (" (chưa có dữ liệu: %s)" % ", ".join(report["unavailable"][:3]) if report["unavailable"] else "")
    out = [line]
    for f in quota_findings[:2]:
        out.append("Quota: " + short(sanitize(f["message"]), 110))
    return out


def render_table(group_title, rows, md, name_len, link_md=True):
    if md:
        out = ["### " + group_title, "| Task | Trạng thái | Tiến độ | Việc tiếp theo / cần ai | Link |", "|---|---|---|---|---|"]
        for t in rows:
            p = t["public"]
            out.append("| %s | %s | %s | %s | %s |" % (cell("#%s %s" % (p["number"], short(p["title"], name_len))), p["status"],
                                                    cell(p["progress"]), cell(p["next"]), link_cell(p["links"], link_md)))
    else:
        out = [group_title.upper()]
        for t in rows:
            p = t["public"]
            out.append("- #%s %s [%s] %s | %s | %s" % (p["number"], short(p["title"], name_len), p["status"], p["progress"], p["next"],
                                                     link_cell(p["links"], False)))
    return out


def compose(tasks, report, order, md=True, limit=LIMIT):
    quota = [f for f in (report or {}).get("findings", []) if f["id"] in ("provider_blocked", "quota_low")]
    sys_lines = system_lines(report, quota)
    if not tasks:
        return "\n".join([NO_TASKS] + sys_lines)

    def build(level):
        out = []
        name_len = (46, 32, 24, 18)[level]
        for key in order:
            rows = sorted([t for t in tasks if t["profile"] == key], key=lambda t: (t["view"]["group"], int(t["number"] or 0)))
            if not rows:
                continue
            done_rows = [t for t in rows if t["view"]["group"] == 3]
            live = [t for t in rows if t["view"]["group"] != 3]
            keep = done_rows[: (99 if level == 0 else 3 if level == 1 else 1)]
            shown = live + keep
            title = "%s (%s)" % (rows[0]["public"]["group"], rows[0]["public"]["bot"])
            out += render_table(title, shown, md, name_len) + [""]
            if len(done_rows) > len(keep):
                out.append("+%d task đã xong khác" % (len(done_rows) - len(keep)))
        asks = [t for t in tasks if t["public"]["owner"]]
        if asks:
            out.append("Cần bạn quyết:")
            for t in asks[: (99 if level == 0 else 5)]:
                out.append("- [%s] #%s: %s" % (t["public"]["bot"], t["public"]["number"], short(t["public"]["owner"], 90 if level < 2 else 60)))
            out.append("")
        return out

    for level in range(4):
        text = "\n".join(build(level) + sys_lines)
        if len(text) <= limit:
            return text
    text = "\n".join(build(3) + sys_lines)
    keep = limit - len("\n".join(sys_lines)) - 60
    body = "\n".join(build(3))[: max(keep, 0)].rsplit("\n", 1)[0]
    return "\n".join([body, "… (cắt bớt; xem orca bot item list)"] + sys_lines)


def run_digest(cfg=None, now=None, md=True, only=None, **kwargs):
    cfg = cfg or load_config()
    now = now or src.now_utc()
    policy = load_policy(policy_dir())
    profiles = scan_profiles(policy)
    inputs = gather(cfg, policy, now, profiles=profiles, **{k: v for k, v in kwargs.items() if k in
                                                           ("run", "http", "ledger", "judge_log", "jev_probe")})
    report = evaluate(inputs, cfg)
    tasks, unavailable = build_tasks(inputs, cfg, now, kwargs.get("run") or src.run_cmd)
    order = [n for n, p in profiles.items() if p.get("status") in (None, "active")] + ["nho"]
    if only:
        wanted = {only.lower()}
        keep = {t["profile"] for t in tasks if t["profile"] in wanted or t["bot"].lower() in wanted
                or t["title_group"].lower() in wanted}
        known = set(order) | {str(v).lower() for v in (cfg.get("orca_bots") or {}).values()} | {cfg.get("nho_bot", "").lower()} \
            | {str(v).lower() for v in (cfg.get("profile_titles") or {}).values()}
        if only.lower() not in known:
            raise ValueError("unknown profile %r (use one of: %s)" % (only, ", ".join(sorted(known))))
        tasks = [t for t in tasks if t["profile"] in keep]
        order = [o for o in order if o in keep]
    text = compose(tasks, report, order, md)
    return {"text": text, "tasks": tasks, "report": report, "unavailable": unavailable}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="daily-digest", description="Báo cáo task hằng ngày (tiếng Việt, < 3500 ký tự).")
    parser.add_argument("--format", choices=("md", "plain"), default="md", help="md = Markdown tables with links (default)")
    parser.add_argument("--profile", help="only this profile/bot (personal|playpark|smartosc|nho or Nick|Vesper|Yara)")
    parser.add_argument("--out", help="also write the text to this file")
    parser.add_argument("--json", action="store_true", help="print tasks and stages as JSON instead of text")
    parser.add_argument("--config")
    args = parser.parse_args(argv)
    try:
        result = run_digest(load_config(args.config), md=args.format == "md", only=args.profile)
    except (OSError, ValueError, KeyError) as exc:
        print("daily-digest: %s" % sanitize(exc, 200), file=sys.stderr)
        return 2
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(result["text"] + "\n")
    if args.json:
        print(json.dumps(to_json(result["tasks"], result["text"]), indent=2, ensure_ascii=False))
    else:
        print(result["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
