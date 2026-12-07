"""Jev decides the model route (owner rule 2026-12-07); Nho is the final check only when Jev reports risk.

One `conductor.py judge` call (through `jev.ask`, which logs to judge.log) with two questions:
  model_route: choice, criteria = the routing-table options for the task's role
  high_risk:   noul, probability the task is high-risk
The result carries choice, confidence and risk flags. It escalates to Nho (field `escalate_to_nho`, exit code 4) when
confidence < min_confidence (0.7), the task is high-risk, cross-family review is impossible, context is over the pool
limit, the budget is exceeded or every pool is low, the choice deviates from the rule-table default, or the task was sent
back twice; also when Jev is unavailable, answers outside the options, or policy does not yet list `model_route` in
jev.decides. Jev never decides acceptance, merge or provider policy. Every decision is appended to ROUTE_LOG.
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


def _parse(out, options):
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
    reasons = []
    state = {"task": task, "default": default["model"], "default_reasons": default["reasons"],
             "table_flags": default["flags"]}
    choice, confidence, risk, decided_by = default["model"], None, None, "rule_table"
    if QUESTION not in (jev_policy.get("decides") or []):
        reasons.append("jev_not_authorized_by_policy")   # fail closed before any call
    else:
        try:
            out = ask(questions_for(task, rules), state, profile=profile, item=item, purpose=QUESTION)
        except Exception as exc:  # JevError or anything else from the judge path: never a silent default
            reasons.append("jev_unavailable")
            state["jev_error"] = ("%s: %s" % (type(exc).__name__, exc))[:200]
        else:
            parsed = _parse(out, options)
            if parsed is None:
                reasons.append("invalid_jev_response")
            elif parsed[0] not in options:
                reasons.extend(["invalid_choice", "invalid_jev_response"])
            else:
                choice, confidence, risk = parsed
                decided_by = "jev"
                if confidence < min_conf:
                    reasons.append("low_confidence")

    tags = set(task.get("tags") or [])
    if task.get("high_risk") or tags & set(rules.get("high_risk_tags", [])) or (risk is not None and risk >= 0.5):
        reasons.append("high_risk")
    family = rules["models"][choice]["family"]
    writer_family = routing.family_of(task.get("writer_model"), rules)
    if "cross_family_impossible" in default["flags"] or (
            task["role"] in rules.get("independent_roles", []) and writer_family == family):
        reasons.append("cross_family_impossible")
    context = int(task.get("context_tokens") or 0)
    pool = rules["native_pool"][family]
    limit = min(rules["models"][choice].get("context", 10 ** 9), rules["pools"][pool]["context_limit"])
    devin_limit = rules["pools"][rules["fallback_pool"]]["context_limit"]
    if context > limit or (context > devin_limit and task.get("native_pool_available") is False):
        reasons.append("context_over_pool_limit")
    if task.get("budget_exceeded") or task.get("pools_low"):
        reasons.append("budget_or_pools_low")
    if choice != default["model"]:
        reasons.append("deviates_from_default")
    if int(task.get("send_backs") or 0) >= 2:
        reasons.append("sent_back_twice")
    reasons = list(dict.fromkeys(reasons))
    flags = list(dict.fromkeys(default["flags"] + [r for r in reasons if r in (
        "high_risk", "cross_family_impossible", "context_over_pool_limit", "budget_or_pools_low", "sent_back_twice")]))
    result = {"schema": 1, "question": QUESTION, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
              "task": task, "role": task["role"], "default": default["model"], "choice": choice,
              "confidence": confidence, "high_risk_score": risk, "decided_by": decided_by,
              "selector": routing.selector_for(choice, rules, level=task.get("level")),
              "fallback_chain": _chain_for(choice, task, rules),
              "risk_flags": flags, "escalate_to_nho": bool(reasons), "escalation_reasons": reasons}
    if "plan_reviewer" in default and choice == default["model"]:
        result["plan_reviewer"] = default["plan_reviewer"]
    _append(log_path or default_log_path(), dict(result, profile=profile, item=item))
    return result


def _chain_for(key, task, rules):
    if task["role"] == "chore":
        return list(rules["chore_chain"])
    level = task.get("level")
    chain = [routing.selector_for(key, rules, level=level)]
    devin = routing.selector_for(key, rules, "devin", level)
    if devin and int(task.get("context_tokens") or 0) <= rules["pools"][rules["fallback_pool"]]["context_limit"]:
        chain.append(devin)
    return chain


def exit_code(result):
    return EXIT_ESCALATE if result.get("escalate_to_nho") else 0
