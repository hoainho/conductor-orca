"""scorecard: weekly quality/cost metrics per profile from the ledger, judge.log and gh, with week-over-week deltas."""
import json
import os
import re
import sys
from datetime import timedelta

from . import health_sources as src
from .common import load_policy, policy_dir, vendor_of
from .health_config import load_config
from .health_scan import scan_profiles

NO_DATA = "chưa có dữ liệu"
CODE_ROLES = ("implement", "debug", "mechanical", "chore")
WEAKENING = ("test_weakening", "tests_removed", "weaken")


def ratio(num, den):
    return None if not den else round(num / den, 3)


def mean(values):
    values = [v for v in values if v is not None]
    return None if not values else round(sum(values) / len(values), 2)


def canon_pr(ref):
    """('owner/repo', number) for 'owner/repo#n' or a github pull URL, else None."""
    ref = str(ref or "").strip()
    match = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", ref) or re.search(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)", ref)
    return (match.group(1).lower(), int(match.group(2))) if match else None


def lead_times(lines, history=None):
    """Lead time of each accepted line: its attempt plus earlier attempts of the SAME subtask.

    Identity is the explicit `subtask` field. Without it only attempt 1 is certain; a later attempt is chained by
    (company, item, role) only when no attempt number repeats in that group, otherwise it is unknown and skipped.
    """
    out = []
    groups = {}
    history = lines if history is None else history
    for row in history:
        groups.setdefault((row.get("company"), row.get("item"), row.get("role")), []).append(row)
    for row in lines:
        if row.get("outcome") != "accepted":
            continue
        attempt = int(row.get("attempt") or 1)
        if row.get("subtask"):
            chain_rows = [r for r in groups[(row.get("company"), row.get("item"), row.get("role"))]
                          if r.get("subtask") == row.get("subtask")]
        elif attempt == 1:
            chain_rows = [row]
        else:
            chain_rows = groups[(row.get("company"), row.get("item"), row.get("role"))]
            numbers = [int(r.get("attempt") or 1) for r in chain_rows]
            if len(numbers) != len(set(numbers)):
                continue
        chain = {}
        for other in chain_rows:
            n = int(other.get("attempt") or 1)
            if n <= attempt and isinstance(other.get("duration_s"), (int, float)):
                chain[n] = other["duration_s"]
        eligible = [r for r in chain_rows if int(r.get("attempt") or 1) <= attempt]
        numbers = [int(r.get("attempt") or 1) for r in eligible]
        if set(chain) == set(range(1, attempt + 1)) and len(numbers) == len(set(numbers)):
            out.append(sum(chain.values()))
    return out


def window_metrics(lines, company, prs, cfg, history=None):
    """Metrics for ledger lines already filtered to one window; prs maps pr ref -> {'escaped': bool|None}."""
    mine = [r for r in lines if r.get("company") == company]
    first = [r for r in mine if int(r.get("attempt") or 1) == 1 and r.get("outcome") in ("accepted", "send_back", "failed", "abandoned")]
    accepted = [r for r in mine if r.get("outcome") == "accepted"]
    weakened = [r for r in mine if any(w in c for c in src.flag_codes(r) for w in WEAKENING)]
    ci_first = [(r.get("tests") or {}).get("ci") for r in mine if int(r.get("attempt") or 1) == 1]
    ci_first = [c for c in ci_first if c in ("pass", "fail")]
    touches = [sum(1 for c in src.flag_codes(r) if c.startswith("owner")) for r in mine]
    lead = lead_times(mine, [r for r in history if r.get("company") == company] if history is not None else None)
    unique_prs = {canon_pr(r.get("pr")) for r in accepted if canon_pr(r.get("pr"))}
    escaped = [prs[k] for k in sorted(unique_prs) if prs.get(k) is not None and prs[k].get("escaped") is not None]
    cost = {}
    for r in accepted:
        total = src.tokens_total(r.get("tokens"))
        if total is None:
            continue
        key = "%s|%s" % (r.get("role"), r.get("model_actual") or r.get("model_requested"))
        cost.setdefault(key, []).append(total)
    pack_with = [src.tokens_total(r.get("tokens")) for r in accepted if (r.get("context_pack_bytes") or 0) > 0]
    pack_without = [src.tokens_total(r.get("tokens")) for r in accepted if not (r.get("context_pack_bytes") or 0)]
    pack_with, pack_without = [v for v in pack_with if v is not None], [v for v in pack_without if v is not None]
    need = cfg["min_group_n"]
    return {
        "lines": len(mine), "accepted": len(accepted),
        "first_pass_acceptance": ratio(sum(1 for r in first if r.get("outcome") == "accepted"), len(first)),
        "fix_rounds_avg": mean([max(int(r.get("attempt") or 1) - 1, 0) for r in accepted]),
        "escaped_defects": sum(1 for p in escaped if p["escaped"]) if escaped else None,
        "escaped_checked": len(escaped),
        "test_integrity": ratio(len(mine) - len(weakened), len(mine)),
        "test_weakening_flags": len(weakened) if mine else None,
        "ci_first_try_pass": ratio(sum(1 for c in ci_first if c == "pass"), len(ci_first)),
        "lead_time_p50_s": src.percentile(lead, 50), "lead_time_p90_s": src.percentile(lead, 90),
        "lead_time_unknown": len(accepted) - len(lead),
        "owner_touches": sum(touches) if mine else None,
        "tokens_per_accepted": {k: {"n": len(v), "mean": round(sum(v) / len(v))} for k, v in sorted(cost.items())},
        "nano_brain": {"with_pack": {"n": len(pack_with), "mean_tokens": mean(pack_with)},
                       "without_pack": {"n": len(pack_without), "mean_tokens": mean(pack_without)},
                       "delta_tokens": (round(mean(pack_with) - mean(pack_without), 1)
                                        if len(pack_with) >= need and len(pack_without) >= need else None),
                       "note": "so sánh quan sát, không phải nhân quả"},
    }


def jev_agreement(judge_log, ledger, company, start, end, cfg):
    """Share of Jev verdict calls (judge.log) whose prediction matches the next ledger outcome of that item."""
    spec = cfg["jev_agreement"]
    positive, negative = set(spec["positive"]), set(spec["negative"])
    pairs = []
    for row in judge_log or []:
        if row.get("profile") != company or row.get("error") or row.get("purpose") not in spec["purposes"]:
            continue
        ts = src.parse_ts(row.get("ts"))
        if ts is None or not (start <= ts < end):
            continue
        votes = []
        for answer in (row.get("answers") or {}).values():
            choice = str((answer or {}).get("choice", "")).lower()
            if choice in positive:
                votes.append(True)
            elif choice in negative:
                votes.append(False)
        if not votes:
            continue
        predicted = all(votes)
        later = [r for r in ledger or [] if r.get("company") == company and str(r.get("item")) == str(row.get("item"))
                 and (src.parse_ts(r.get("ts")) or ts) >= ts and r.get("outcome") in ("accepted", "send_back", "failed")]
        later.sort(key=lambda r: src.parse_ts(r.get("ts")))
        if later:
            pairs.append(predicted == (later[0].get("outcome") == "accepted"))
    return {"pairs": len(pairs), "agreement": ratio(sum(pairs), len(pairs))}


def escaped_defects(pr_ref, merged_at, run=src.run_cmd, window_days=14):
    """True/False/None (unknown) whether a revert PR or bug issue naming this PR appeared within 14 days of its merge."""
    from .health_digest import parse_pr_ref
    args = parse_pr_ref(pr_ref)
    if not args or merged_at is None:
        return None
    repo = args[args.index("--repo") + 1] if "--repo" in args else "/".join(args[0].split("/")[3:5])
    number = args[0] if args[0].isdigit() else args[0].rstrip("/").split("/")[-1]
    end = merged_at + timedelta(days=window_days)
    found = False
    for query in ("revert #%s in:title,body is:pr" % number, "#%s label:bug in:body is:issue" % number):
        kind = "prs" if "is:pr" in query else "issues"
        code, out, _e = run(["gh", "search", kind, "--repo", repo, "--json", "createdAt", "--limit", "30", "--", query], 30)
        if code != 0:
            return None
        try:
            rows = json.loads(out)
        except ValueError:
            return None
        for row in rows:
            created = src.parse_ts(row.get("createdAt"))
            if created and merged_at <= created <= end:
                found = True
    return found


def pr_outcomes(lines, now, run=src.run_cmd):
    """canonical (repo, number) -> {'escaped': bool|None, 'merged_at': dt|None} for accepted lines with a PR."""
    from .health_digest import parse_pr_ref
    out, refs = {}, {}
    for r in lines:
        if r.get("outcome") == "accepted" and canon_pr(r.get("pr")):
            refs.setdefault(canon_pr(r["pr"]), r["pr"])
    for key, ref in sorted(refs.items()):
        args = parse_pr_ref(ref)
        code, text, _e = run(["gh", "pr", "view"] + (args or []) + ["--json", "mergedAt"], 30) if args else (1, "", "")
        try:
            merged = src.parse_ts(json.loads(text).get("mergedAt")) if code == 0 else None
        except ValueError:
            merged = None
        out[key] = {"merged_at": merged, "escaped": escaped_defects(ref, merged, run) if merged else None}
    return out


def scorecard(ledger, judge_log, policy, cfg, now, since_s, run=src.run_cmd, use_gh=True):
    """Current window vs the window before it, per profile."""
    start, mid = now - timedelta(seconds=2 * since_s), now - timedelta(seconds=since_s)
    result = {"schema_version": 1, "generated_at": now.isoformat(), "window_s": since_s, "profiles": {}}
    if ledger is None:
        result["note"] = "ledger chưa tồn tại: " + NO_DATA
    ledger = ledger or []
    cur = [r for r in ledger if src.in_window(r, mid, now)]
    prev = [r for r in ledger if src.in_window(r, start, mid)]
    prs = pr_outcomes(cur + prev, now, run) if use_gh else {}
    for name in sorted(scan_profiles(policy)):
        a = window_metrics(cur, name, prs, cfg, [r for r in ledger if (src.parse_ts(r.get("ts")) or now) < now])
        b = window_metrics(prev, name, prs, cfg, [r for r in ledger if (src.parse_ts(r.get("ts")) or mid) < mid])
        a["jev_agreement"] = jev_agreement(judge_log, ledger, name, mid, now, cfg)
        b["jev_agreement"] = jev_agreement(judge_log, ledger, name, start, mid, cfg)
        deltas = {}
        for key in ("first_pass_acceptance", "fix_rounds_avg", "test_integrity", "ci_first_try_pass", "lead_time_p50_s",
                    "lead_time_p90_s", "owner_touches", "accepted", "escaped_defects"):
            deltas[key] = None if a.get(key) is None or b.get(key) is None else round(a[key] - b[key], 3)
        result["profiles"][name] = {"bot": policy["profiles"][name].get("bot"), "current": a, "previous": b, "delta": deltas}
    return result


# ---- text -----------------------------------------------------------------------------------------------------

def _pct(v):
    return NO_DATA if v is None else "%.0f%%" % (v * 100)


def _num(v, unit=""):
    return NO_DATA if v is None else "%s%s" % (round(v, 2) if isinstance(v, float) else v, unit)


def _dur(v):
    if v is None:
        return NO_DATA
    return "%.0fp" % (v / 60) if v < 5400 else "%.1fh" % (v / 3600)


def _delta(d, pct=False):
    if d is None:
        return ""
    sign = "+" if d > 0 else ""
    return " (%s%s)" % (sign, ("%.0f%%" % (d * 100)) if pct else d)


def render(result):
    days = result["window_s"] / 86400
    lines = ["Scorecard %.0f ngày (so với kỳ trước)" % days if days >= 1 else "Scorecard %.0f giờ" % (result["window_s"] / 3600)]
    if result.get("note"):
        lines.append(result["note"])
    for name, data in result["profiles"].items():
        c, d = data["current"], data["delta"]
        lines.append("")
        lines.append("== %s (%s) — %d task nhận, %d dòng ledger ==" % (data["bot"], name, c["accepted"], c["lines"]))
        if not c["lines"]:
            lines.append("  " + NO_DATA)
        lines += [
            "  Duyệt lần đầu: %s%s · vòng sửa TB: %s%s" % (_pct(c["first_pass_acceptance"]), _delta(d["first_pass_acceptance"], True),
                                                          _num(c["fix_rounds_avg"]), _delta(d["fix_rounds_avg"])),
            "  Lỗi lọt (14 ngày): %s (đã kiểm %d PR) · test nguyên vẹn: %s%s" % (
                _num(c["escaped_defects"]), c["escaped_checked"], _pct(c["test_integrity"]), _delta(d["test_integrity"], True)),
            "  CI qua ngay lần đầu: %s%s · chạm của owner: %s" % (_pct(c["ci_first_try_pass"]), _delta(d["ci_first_try_pass"], True),
                                                              _num(c["owner_touches"])),
            "  Lead time p50/p90: %s / %s" % (_dur(c["lead_time_p50_s"]), _dur(c["lead_time_p90_s"])),
        ]
        cost = c["tokens_per_accepted"]
        lines.append("  Token/task đã nhận: " + (", ".join("%s %s (n=%d)" % (k, v["mean"], v["n"]) for k, v in cost.items()) or NO_DATA))
        j = c["jev_agreement"]
        lines.append("  Jev khớp kết quả sau: %s (%d cặp)" % (_pct(j["agreement"]), j["pairs"]))
        nb = c["nano_brain"]
        lines.append("  nano-brain: có pack %s tok (n=%d) · không pack %s tok (n=%d) · chênh %s" % (
            _num(nb["with_pack"]["mean_tokens"]), nb["with_pack"]["n"], _num(nb["without_pack"]["mean_tokens"]),
            nb["without_pack"]["n"], _num(nb["delta_tokens"])))
    return "\n".join(lines)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="scorecard", description="Weekly quality scorecard per profile.")
    parser.add_argument("--since", default="7d")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-gh", action="store_true", help="skip GitHub lookups (escaped defects become 'no data')")
    parser.add_argument("--now", help="ISO time to treat as now (tests)")
    args = parser.parse_args(argv)
    try:
        since = src.parse_duration(args.since)
        now = src.parse_ts(args.now) if args.now else src.now_utc()
        result = scorecard(src.load_ledger(), src.load_judge_log(), load_policy(policy_dir()), load_config(), now, since,
                           use_gh=not args.no_gh)
    except (OSError, ValueError, KeyError) as exc:
        print("scorecard: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str) if args.json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
