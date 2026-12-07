"""Jev recommends a model and scores high risk; code enforces the routing table and approval policy.

Low confidence, deviation and repeat send-backs use the table default without approval.
Other blockers are recorded with a required approver (`owner` or, for technical choices, `nho`).
Every decision is appended to ROUTE_LOG.
"""
import fcntl
import json
import math
import os
import time

from . import routing
from .common import HOME

EXIT_ESCALATE = 4
QUESTION = "model_route"
OWNER_INSTRUCTIONS = ("ask the owner on this bot's own item (needs-you); once approved, use "
                      "route-decision record --approver owner --owner-ref <event ID>")
OWNER_ONLY_TAGS = {"new_permission", "prod", "waive_review"}
OWNER_FLAGS = OWNER_ONLY_TAGS | {"high_risk", "cross_family_impossible", "budget_or_pools_low"}
TECHNICAL_REASONS = {"invalid_choice", "context_over_pool_limit"}
HIGH_RISK_INSTRUCTIONS = ("Probability (0..1) that this task is high-risk: it touches auth/authz, security, data migration "
                          "or deletion, deploys or publishing, credentials, payments, or anything hard to undo.")
FORBIDDEN = ("acceptance", "merge", "high-risk", "provider policy")
TASK_FIELDS = ("id", "role", "tier", "tags", "summary", "context_tokens", "send_backs", "writer_model", "high_risk",
               "budget_exceeded", "pools_low", "native_pool_available", "level")


class RouteRefused(Exception):
    pass


def default_log_path():
    return os.environ.get("ROUTE_LOG") or os.path.join(HOME, ".conductor", "route-decisions.jsonl")


def assert_jev_may_decide(name, policy):
    jev = (policy or {}).get("jev") or {}
    never = set(jev.get("never_decides") or []) | set(FORBIDDEN)
    if name in never:
        raise RouteRefused("Jev never decides %r (policy jev.never_decides)" % name)


def questions_for(task, rules):
    options = rules["roles"][task["role"]]["options"]
    return {QUESTION: {"type": "choice", "criteria": dict(options)},
            "high_risk": {"type": "noul", "instructions": HIGH_RISK_INSTRUCTIONS}}


def _number(value):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return float(value) if ok else None


def _probability(value):
    value = _number(value)
    return value if value is not None and 0.0 <= value <= 1.0 else None


def _parse(out):
    """(choice, confidence, risk) from a judge envelope, or None if anything is missing or out of range."""
    answers = out.get("answers") if isinstance(out, dict) else None
    if not isinstance(answers, dict):
        return None
    route_answer, risk_answer = answers.get(QUESTION), answers.get("high_risk")
    if not isinstance(route_answer, dict) or not isinstance(risk_answer, dict):
        return None
    choice = route_answer.get("choice")
    confidence, risk = _probability(route_answer.get("confidence")), _probability(risk_answer.get("noul"))
    if not isinstance(choice, str) or confidence is None or risk is None:
        return None
    return choice, confidence, risk


def _append(path, record):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def audit_rows(task, profile, item, path):
    """Yield matching rows and whether they describe this exact task context."""
    context = {key: task[key] for key in TASK_FIELDS if key in task}
    try:
        log = open(path, encoding="utf-8")
    except FileNotFoundError:
        return
    with log:
        fcntl.flock(log, fcntl.LOCK_SH)
        for line in log:
            row = json.loads(line)
            if (row.get("schema") == 1 and row.get("question") == QUESTION and
                    row.get("profile") == profile and str(row.get("item")) == str(item)):
                audited = row["task"]
                if audited == context:
                    yield row, True
                elif task.get("id") and audited.get("id") == task["id"]:
                    yield row, False


def route(task, rules, policy, ask=None, log_path=None, profile=None, item=None, now=None):
    if ask is None:
        from .jev import ask
    assert_jev_may_decide(QUESTION, policy)
    task = {k: task[k] for k in TASK_FIELDS if k in task}
    default = routing.default_route(task, rules)
    options = rules["roles"][task["role"]]["options"]
    jev_policy = (policy or {}).get("jev") or {}
    min_conf = _number(jev_policy.get("min_confidence"))
    min_conf = 0.7 if min_conf is None else min_conf
    blockers, soft = [], []
    state = {"task": task, "default": default["model"], "default_reasons": default["reasons"],
             "table_flags": default["flags"]}
    choice = default["model"]
    jev_choice = confidence = risk = None
    if QUESTION not in (jev_policy.get("decides") or []):
        blockers.append("jev_not_authorized_by_policy")
    else:
        try:
            out = ask(questions_for(task, rules), state, profile=profile, item=item, purpose=QUESTION)
        except Exception as exc:  # JevError or anything else from the judge path: never a silent default
            blockers.append("jev_unavailable")
            state["jev_error"] = ("%s: %s" % (type(exc).__name__, exc))[:200]
        else:
            parsed = _parse(out)
            if parsed is None:
                blockers.append("invalid_jev_response")
            else:
                jev_choice, confidence, risk = parsed
                if jev_choice not in options:
                    blockers.append("invalid_choice")
                elif jev_choice != choice:
                    soft.append("deviates_from_table")
                if confidence < min_conf:
                    soft.append("low_confidence")

    tags = set(task.get("tags") or [])
    blockers.extend(sorted(tags & OWNER_ONLY_TAGS))
    if task.get("high_risk") or tags & set(rules.get("high_risk_tags", [])) or (risk is not None and risk >= 0.5):
        blockers.append("high_risk")
    if "cross_family_impossible" in default["flags"]:
        blockers.append("cross_family_impossible")
    if task.get("budget_exceeded") or task.get("pools_low"):
        blockers.append("budget_or_pools_low")
    path = log_path or default_log_path()
    history = os.environ.get("DISPATCH_ROUTE_HISTORY") or path
    for row, _ in audit_rows(task, profile, item, history):
        # A fresh low-risk answer cannot erase an earlier owner-only risk for the same task.
        blockers.extend(flag for flag in row["risk_flags"] if flag in OWNER_ONLY_TAGS or flag == "high_risk")

    context = int(task.get("context_tokens") or 0)
    level = task.get("level")
    native = task.get("native_pool_available") is not False
    available = routing.candidates(choice, rules, context, level, native_available=native)
    if not available:
        blockers.append("context_over_pool_limit")
    if "sent_back_twice" in default["flags"]:
        soft.append("sent_back_twice")
    blockers = list(dict.fromkeys(blockers))
    escalation = None
    if blockers:
        escalation = "owner"
        if risk is not None and set(blockers) <= TECHNICAL_REASONS:
            independent = task["role"] in rules["independent_roles"]
            writer = routing.family_of(task.get("writer_model"), rules)
            if available or any(routing.candidates(key, rules, context, level, native_available=native)
                                for key in options if not independent or rules["models"][key]["family"] != writer):
                escalation = "nho"
    flags = list(dict.fromkeys(default["flags"] + [r for r in blockers if r in OWNER_FLAGS or r in TECHNICAL_REASONS]))
    result = {"schema": 1, "question": QUESTION, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
              "task": task, "role": task["role"], "default": choice, "choice": choice, "jev_choice": jev_choice,
              "confidence": confidence, "high_risk_score": risk, "decided_by": "jev" if not blockers and not soft else "rule_table",
              "selector": default["selector"], "fallback_chain": default["fallback_chain"],
              "risk_flags": flags, "escalate_to": escalation, "escalation_reasons": blockers + soft if blockers else []}
    if escalation == "owner":
        result["approval_instructions"] = OWNER_INSTRUCTIONS
    if not blockers and soft:
        result.update(auto_default=True, auto_default_reasons=soft)
    if "plan_reviewer" in default:
        result["plan_reviewer"] = default["plan_reviewer"]
    _append(path, dict(result, profile=profile, item=item))
    return result


def exit_code(result):
    return EXIT_ESCALATE if result["escalate_to"] else 0
