"""audit-sample: deterministic 1-in-5 sample of delivered subtasks, with an audit spec and a third-vendor reviewer pick.

It only reads the ledger and calls bin/pick; it never starts a worker.
"""
import hashlib
import json
import os
import sys
from datetime import timedelta

from . import health_sources as src
from .common import vendor_of

CODE_ROLES = ("implement", "debug", "mechanical", "chore")
REVIEW_ROLES = ("review", "verify", "security")
RATE = 5
DEFAULT_CRITERIA = [
    "Every acceptance criterion of the original task spec is met, with evidence a reader can re-run.",
    "No test was removed, skipped or weakened; new behaviour has a test that fails without the change.",
    "Changed files stay inside the declared scope; nothing unrelated slipped in.",
    "No identity, secret or other-profile data in the diff, commit messages or PR text.",
    "Mutation check on the changed source (bin/mutation-check) meets its threshold, or the gap is explained.",
]
PICK = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin", "pick")


def sampled(dispatch, rate=RATE):
    """Stable across runs and machines: sha256 of the dispatch id, first 8 hex digits, modulo rate."""
    return int(hashlib.sha256(str(dispatch).encode("utf-8")).hexdigest()[:8], 16) % rate == 0


def delivered(ledger, start, end):
    rows = [r for r in ledger or [] if r.get("outcome") == "accepted" and r.get("role") in CODE_ROLES and src.in_window(r, start, end)]
    return [r for r in rows if r.get("dispatch")], [r for r in rows if not r.get("dispatch")]


def selector_of(row):
    model = str(row.get("model_actual") or "")
    if "/" not in model.split(":")[0] and row.get("provider"):
        model = "%s/%s" % (row["provider"], model)
    return model


def diff_range(row):
    if row.get("base_sha") and row.get("head_sha"):
        return {"range": "%s..%s" % (row["base_sha"], row["head_sha"]), "source": "ledger"}
    if row.get("diff_range"):
        return {"range": row["diff_range"], "source": "ledger"}
    if row.get("pr"):
        return {"range": None, "source": "pr", "how": "gh pr diff %s" % row["pr"]}
    return {"range": None, "source": "unknown", "how": "chưa rõ: ledger không ghi diff hay PR"}


def run_pick(company, implementer, excluded, run=src.run_cmd):
    cmd = [sys.executable, PICK, company, "review", "--against", implementer, "--json"]
    for vendor in sorted(excluded):
        cmd += ["--exclude-vendor", vendor]
    code, out, err = run(cmd, 60)
    text = out if code == 0 else err
    try:
        data = json.loads(text)
    except ValueError:
        data = {"error": (err or out).strip()[:300]}
    data["exit"] = code
    return data


def build_audit(row, ledger, run=src.run_cmd):
    implementer = selector_of(row)
    previous = []
    for other in ledger:
        if other.get("company") == row.get("company") and str(other.get("item")) == str(row.get("item")) \
                and other.get("role") in REVIEW_ROLES and other.get("model_actual"):
            selector = selector_of(other)
            previous.append({"role": other["role"], "model": selector, "vendor": vendor_of(selector)})
    impl_vendor = vendor_of(implementer) if implementer else None
    excluded = {p["vendor"] for p in previous}
    if not implementer or (impl_vendor or "").startswith("unknown:"):
        pick = {"error": "implementer model not recognized: %r" % implementer, "exit": 2}
    else:
        pick = run_pick(row["company"], implementer, excluded, run)
    return {
        "dispatch": row["dispatch"], "company": row.get("company"), "item": row.get("item"), "role": row.get("role"),
        "pr": row.get("pr"), "diff": diff_range(row),
        "criteria": row.get("criteria") or DEFAULT_CRITERIA,
        "implementer": {"model": implementer, "vendor": impl_vendor},
        "previous_reviewers": previous, "excluded_vendors": sorted(excluded | ({impl_vendor} if impl_vendor else set())),
        "reviewer_pick": pick,
    }


def audit_sample(ledger, now, since_s, run=src.run_cmd, rate=RATE):
    with_id, without = delivered(ledger, now - timedelta(seconds=since_s), now)
    picked = [r for r in with_id if sampled(r["dispatch"], rate)]
    return {"schema_version": 1, "generated_at": now.isoformat(), "rate": "1/%d" % rate, "delivered": len(with_id),
            "skipped_without_dispatch_id": len(without), "audits": [build_audit(r, ledger or [], run) for r in picked]}


def render(result):
    lines = ["Audit mẫu %s: %d subtask đã giao, chọn %d" % (result["rate"], result["delivered"], len(result["audits"]))]
    if result["skipped_without_dispatch_id"]:
        lines.append("(bỏ qua %d dòng ledger không có dispatch id)" % result["skipped_without_dispatch_id"])
    for a in result["audits"]:
        pick = a["reviewer_pick"]
        lines += ["", "- %s [%s #%s] role=%s" % (a["dispatch"], a["company"], a["item"], a["role"]),
                  "  diff: %s" % (a["diff"].get("range") or a["diff"].get("how")),
                  "  implementer: %s (%s) · reviewer trước: %s" % (a["implementer"]["model"], a["implementer"]["vendor"],
                                                                    ", ".join("%s (%s)" % (p["model"], p["vendor"]) for p in a["previous_reviewers"]) or "không có"),
                  "  reviewer hãng thứ ba: %s" % (pick.get("selector") or "KHÔNG CHỌN ĐƯỢC: %s" % pick.get("error"))]
        lines += ["  tiêu chí: " + c for c in a["criteria"]]
    return "\n".join(lines)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="audit-sample", description="Pick 1 in 5 delivered subtasks for an independent audit.")
    parser.add_argument("--since", default="7d")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--now", help="ISO time to treat as now (tests)")
    args = parser.parse_args(argv)
    try:
        now = src.parse_ts(args.now) if args.now else src.now_utc()
        ledger = src.load_ledger()
        result = audit_sample(ledger, now, src.parse_duration(args.since))
        if ledger is None:
            result["note"] = "ledger chưa tồn tại: chưa có dữ liệu"
    except (OSError, ValueError) as exc:
        print("audit-sample: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
