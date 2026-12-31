"""Jev recommends a model and scores high risk; code enforces the routing table and approval policy.

Low confidence and deviation use the table default; only grantable approvals and
exhausted repair rounds point to the owner. Unroutable inputs are refused.
Every non-preview decision is appended to the local route decision store.
"""
import calendar
from collections import Counter
import fcntl
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import pwd
import time

from . import routing

EXIT_ESCALATE = 4
EXIT_REFUSED = 2
EXIT_NEEDS_SPLIT = 11
MAX_REPAIR_ROUNDS = 3
REPAIR_ROLES = ("implement", "plan")
PLAN_EXTRA_ROUND_MODEL = "claude-opus-5-6"   # owner rule 2026-12-29: the extra round runs on Opus only
QUESTION = "model_route"
UNLAUNCHED = "model_route_unlaunched"   # a log row that names a delivery request refused before any start
OWNER_INSTRUCTIONS = ("ask the owner on this bot's own item (needs-you); once approved, use "
                      "route-decision record --approver owner --owner-ref <event ID>")
REVIEW_WAIVER = "waive_review"
OWNER_ONLY_TAGS = {"new_permission", "prod", REVIEW_WAIVER}
OWNER_FLAGS = OWNER_ONLY_TAGS | {"high_risk"}
ITEM_OWNER_FLAGS = {"high_risk", "prod"}
REPAIR_LIMIT = "repair_rounds_exhausted"
REPAIR_APPROVAL_TEXT = "Duyệt thêm một vòng"
REPAIR_PREFLIGHT = b"dispatch preflight v2\n"
REPAIR_STOP = (f"{REPAIR_LIMIT}: ask the owner on this bot's own item (needs-you) to choose "
               f'"{REPAIR_APPROVAL_TEXT}" for the next Opus round; '
               "use route-decision record --approver owner --owner-ref <event ID>")
CONTEXT_LIMIT = "context_over_pool_limit"
UNROUTABLE = {"cross_family_impossible", "jev_not_authorized_by_policy", "jev_unavailable", "invalid_jev_response",
              "invalid_choice"}
HIGH_RISK_INSTRUCTIONS = ("Probability (0..1) that this task is high-risk: it touches auth/authz, security, data migration "
                          "or deletion, deploys or publishing, credentials, payments, or anything hard to undo.")
FORBIDDEN = ("acceptance", "merge", "high-risk", "provider policy")
TASK_FIELDS = ("id", "lineage", "role", "tier", "tags", "summary", "context_tokens", "send_backs", "writer_model",
               "high_risk", "budget_exceeded", "pools_low", "native_pool_available", "level")


class RouteRefused(Exception):
    pass


def state_directory():
    # Environment overrides can relocate operational logs, but not the history enforcing owner gates.
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".conductor"


def default_log_path():
    return state_directory() / "route-decisions.jsonl"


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


def _round_key(row):
    return json.dumps([row.get("ts"), row["task"]], sort_keys=True)


def release_round(result, profile, item, path=None):
    """Record that this audited request started nothing. Its risks still count; its round counts only with a claim."""
    _append(path or default_log_path(), {"schema": 1, "question": UNLAUNCHED, "profile": profile, "item": item,
                                         "ts": result["ts"], "task": result["task"]})


def audit_rows(profile, item, path, question=QUESTION):
    """Yield all route decisions for the item, including those on sibling lineages."""
    try:
        log = open(path, encoding="utf-8")
    except FileNotFoundError:
        return
    with log:
        fcntl.flock(log, fcntl.LOCK_SH)
        for line in log:
            row = json.loads(line)
            if (row.get("schema") == 1 and row.get("question") == question and
                    row.get("profile") == profile and str(row.get("item")) == str(item)):
                yield row


def audit_history(task, profile, item, path=None):
    context = {key: task[key] for key in TASK_FIELDS if key in task}
    lineage = task_lineage(task)
    task_id = task.get("id")
    latest, flags, observed = None, set(), 0
    sibling_permission = False
    path = path or default_log_path()
    unlaunched = Counter(_round_key(row) for row in audit_rows(profile, item, path, UNLAUNCHED))
    for row in audit_rows(profile, item, path):
        audited = row["task"]
        exact = audited == context
        same_task = exact or (task_id and audited.get("id") == task_id)
        try:
            audited_lineage = task_lineage(audited)
        except ValueError:
            audited_lineage = None  # Malformed history cannot narrow the scope of an owner flag.
        same_lineage = lineage is not None and audited_lineage == lineage
        risks, reasons = row["risk_flags"], row.get("escalation_reasons", ())
        if exact:
            latest = row
        if same_task:
            flags.update(risks)
        flags.update(ITEM_OWNER_FLAGS.intersection(risks))
        flags.update(ITEM_OWNER_FLAGS.intersection(reasons))
        if "new_permission" in risks or "new_permission" in reasons:
            if same_task or same_lineage or lineage is None or audited_lineage is None:
                flags.add("new_permission")
            else:
                sibling_permission = True
        if same_lineage and row["role"] == task.get("role") == "implement":
            count = repair_round(audited)
            # Beyond the limit, or for a delivery request that was refused, an audit row alone is not a claimed round.
            released = unlaunched[_round_key(row)] > 0
            unlaunched[_round_key(row)] -= released     # one marker releases one of several equal requests
            if count <= MAX_REPAIR_ROUNDS and not released or os.path.lexists(repair_path(
                    profile, int(item) if str(item).isdigit() else item, lineage, count)):
                observed = max(observed, count)
        elif same_lineage and row["role"] == task.get("role") == "plan":
            count = audited.get("send_backs")     # older plan rows were never validated
            # Past the limit only a claimed round counts; lowering send_backs must not reopen an ordinary route.
            if type(count) is int and (count <= MAX_REPAIR_ROUNDS or os.path.lexists(repair_path(
                    profile, int(item) if str(item).isdigit() else item, lineage, count, "plan"))):
                observed = max(observed, count)
            elif type(count) is int and REPAIR_LIMIT in reasons:
                observed = max(observed, MAX_REPAIR_ROUNDS + 1)   # The gate asked: unanswered is not permission to step back.
    # A review waiver is the current task's own request, not a risk of the item: only its tags carry it, never a row.
    # Rows written before this rule hold inherited copies, and the log is append-only.
    flags.discard(REVIEW_WAIVER)
    tags = task.get("tags") or ()
    for flag in (REVIEW_WAIVER, "new_permission"):
        if flag in tags:
            flags.add(flag)
    return latest, flags, observed, sibling_permission and "new_permission" not in flags


def audited_tags(task, profile, item, path=None, *, whole_item=False):
    """Every tag the route log holds for this task ID or lineage on the item, including tags a later request dropped.

    whole_item also takes the tags of every other task on the item."""
    task_id, lineage, tags = task.get("id"), task_lineage(task), set()
    for row in audit_rows(profile, item, path or default_log_path()):
        audited = row["task"]
        try:
            audited_lineage = task_lineage(audited)
        except ValueError:
            audited_lineage = None  # Malformed history cannot narrow the scope.
        same_task = task_id and audited.get("id") == task_id
        if whole_item or lineage is None or audited_lineage is None or audited_lineage == lineage or same_task:
            tags.update(audited.get("tags") or ())
    return tags


def task_lineage(task):
    value = task.get("lineage", task.get("id"))
    if isinstance(value, str) and value.strip():
        return value
    if "lineage" in task:
        raise ValueError("lineage must be a nonblank string")
    return None


def send_back_count(task):
    count = task.get("send_backs", 0)
    if type(count) is not int or count < 0:
        raise ValueError("send_backs must be a nonnegative integer")
    return count


def repair_round(task):
    """The repair round a start claims, 0 for none. Design (plan) work claims a round only past the limit."""
    role = task.get("role")
    if role not in REPAIR_ROLES:
        return 0
    count = send_back_count(task)
    return count if role == "implement" or count > MAX_REPAIR_ROUNDS else 0


def table_rules(task, rules):
    """The routing table as it reads for this task: a plan round past the limit has one choice, Opus."""
    if task.get("role") != "plan" or not repair_round(task):
        return rules
    row = dict(rules["roles"]["plan"], options={PLAN_EXTRA_ROUND_MODEL: "owner-approved extra design round"})
    return dict(rules, roles=dict(rules["roles"], plan=row), forced_model=PLAN_EXTRA_ROUND_MODEL)


def repair_path(profile, item, lineage, round_number, role="implement"):
    parts = [profile, item, lineage, round_number]
    if role != "implement":
        parts.append(role)   # implement claims keep the key they had before plan rounds existed
    key = sha256(json.dumps(parts).encode("utf-8")).hexdigest()
    return state_directory() / "repair-rounds" / key


def _plan_rows(profile, item, lineage, path=None):
    for row in audit_rows(profile, item, path or default_log_path()):
        if row["role"] == "plan" and row["task"].get("lineage", row["task"].get("id")) == lineage:
            yield row


def plan_asked_ns(profile, item, lineage, round_number, path=None):
    """When the gate first asked the owner for this plan round, in ns; None if it never did.

    A row without the precise time only names a second: take that second's end, so an unclear order refuses."""
    asked = [row["asked_ns"] if type(row.get("asked_ns")) is int
             else (calendar.timegm(time.strptime(row["ts"], "%Y-%m-%dT%H:%M:%SZ")) + 1) * 1_000_000_000
             for row in _plan_rows(profile, item, lineage, path)
             if REPAIR_LIMIT in row["escalation_reasons"] and row["task"].get("send_backs") == round_number]
    return min(asked, default=None)


def latest_plan_claim(profile, item, lineage, path=None):
    """The highest governed plan round of this lineage that holds a claim, or None.

    Claim names are hashes, so the rounds to look for come from the gate's log: a claim needs a receipt, and a receipt
    needs a logged round."""
    rounds = (row["task"].get("send_backs") for row in _plan_rows(profile, item, lineage, path))
    return max((number for number in rounds if type(number) is int and number > MAX_REPAIR_ROUNDS
                and os.path.lexists(repair_path(profile, item, lineage, number, "plan"))), default=None)


def repair_block(task, observed):
    count = repair_round(task)
    if task.get("role") in REPAIR_ROLES and send_back_count(task) < observed:
        return "send_backs_decreased"
    if count > MAX_REPAIR_ROUNDS:
        return REPAIR_LIMIT
    if count and task_lineage(task) is None:
        return "repair_round_requires_stable_lineage"
    return None


def review_waiver_requested(task):
    return task.get("role") == "review" and REVIEW_WAIVER in (task.get("tags") or ())


def _fit_context(default, options, task, rules, writer, waiver):
    """Replace a capacity-ineligible default with the first eligible native route in table order."""
    if repair_round(task) >= 2:
        return default  # The Opus repair route is mandatory; split rather than downgrade.
    context, level = int(task.get("context_tokens") or 0), task.get("level")
    independent = task["role"] in rules["independent_roles"]
    for allow_same_family in (False, True) if waiver else (False,):
        for key in options:
            family = rules["models"][key]["family"]
            if independent and (family == writer) != allow_same_family:
                continue
            selector = routing.selector_for(key, rules, level=level)
            if routing.context_limit(selector, rules) >= context:
                chain = [c["selector"] for c in routing.candidates(key, rules, context, level)]
                return dict(default, model=key, selector=selector, fallback_chain=chain,
                            flags=[flag for flag in default["flags"] if flag not in ("context_over_model_limit", "needs_split")],
                            reasons=[*default["reasons"], f"{key} fits {context} context tokens"])
    return default


def task_owner_flags(task, rules):
    raw = task.get("tags", [])
    if not isinstance(raw, list) or not all(isinstance(tag, str) for tag in raw):
        raise ValueError("tags must be an array of strings")
    tags = set(raw)
    flags = tags & OWNER_ONLY_TAGS
    if task.get("high_risk") or tags.intersection(rules.get("high_risk_tags", ())):
        flags.add("high_risk")
    return flags


def route(task, rules, policy, ask=None, log_path=None, profile=None, item=None, now=None, *, persist=True):
    if ask is None:
        from .jev import ask
    assert_jev_may_decide(QUESTION, policy)
    task = {k: task[k] for k in TASK_FIELDS if k in task}
    owner = task_owner_flags(task, rules)
    rules = table_rules(task, rules)
    default = routing.default_route(task, rules)
    options = rules["roles"][task["role"]]["options"]
    jev_policy = (policy or {}).get("jev") or {}
    min_conf = _number(jev_policy.get("min_confidence"))
    min_conf = 0.7 if min_conf is None else min_conf
    path = log_path or default_log_path()
    _, prior_flags, observed, permission_not_inherited = audit_history(task, profile, item, path)
    owner.update(OWNER_FLAGS.intersection(prior_flags))
    repair = repair_block(task, observed)
    refused = []
    context_limited = not default["fallback_chain"]
    if repair != REPAIR_LIMIT:
        independent = task["role"] in rules["independent_roles"]
        writer = routing.family_of(task.get("writer_model"), rules) if independent else None
        waiver = bool(writer) and review_waiver_requested(task)
        if "cross_family_impossible" in default["flags"] and not waiver:
            refused.append("cross_family_impossible")
        if task.get("budget_exceeded"):
            refused.append("budget_exceeded")
        if repair:
            refused.append(repair)
        if context_limited and not refused:
            default = _fit_context(default, options, task, rules, writer, waiver)
            if not default["fallback_chain"]:
                refused.append(CONTEXT_LIMIT)
    soft = [CONTEXT_LIMIT] if context_limited and not refused else []
    state = {"task": task, "default": default["model"], "default_reasons": default["reasons"],
             "table_flags": default["flags"]}
    choice = default["model"]
    jev_choice = confidence = risk = None
    if repair == REPAIR_LIMIT or refused:
        pass  # another Jev recommendation cannot resolve these stops
    elif QUESTION not in (jev_policy.get("decides") or []):
        refused.append("jev_not_authorized_by_policy")
    else:
        try:
            out = ask(questions_for(task, rules), state, profile=profile, item=item, purpose=QUESTION)
        except Exception as exc:  # JevError or anything else from the judge path: never a silent default
            refused.append("jev_unavailable")
            state["jev_error"] = ("%s: %s" % (type(exc).__name__, exc))[:200]
        else:
            parsed = _parse(out)
            if parsed is None:
                refused.append("invalid_jev_response")
            else:
                jev_choice, confidence, risk = parsed
                if jev_choice not in options:
                    refused.append("invalid_choice")
                elif jev_choice != choice:
                    soft.append("deviates_from_table")
                if confidence < min_conf:
                    soft.append("low_confidence")

    if risk is not None and risk >= 0.5:
        owner.add("high_risk")
    if "sent_back_twice" in default["flags"]:
        soft.append("sent_back_twice")
    escalation = None
    if repair == REPAIR_LIMIT:
        escalation, reasons = "owner", [REPAIR_LIMIT, *sorted(owner)]
    elif owner:
        escalation, reasons = (None if refused else "owner"), sorted(owner) + soft
    else:
        reasons = []
    flags = list(dict.fromkeys(default["flags"] + sorted(owner) + refused + ([repair] if repair else [])))
    result = {"schema": 1, "question": QUESTION, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
              "task": task, "role": task["role"], "default": choice, "choice": choice, "jev_choice": jev_choice,
              "confidence": confidence, "high_risk_score": risk,
              "decided_by": "rule_table" if escalation or refused or soft else "jev",
              "selector": default["selector"], "fallback_chain": default["fallback_chain"],
              "risk_flags": flags, "escalate_to": escalation, "escalation_reasons": reasons}
    if repair == REPAIR_LIMIT:
        # `ts` is whole seconds; ordering an owner answer against this question needs the exact time.
        result["asked_ns"] = time.time_ns() if now is None else int(now * 1_000_000_000)
    if permission_not_inherited:
        result["history_flags_not_inherited"] = ["new_permission"]
    if repair == REPAIR_LIMIT:
        result["approval_instructions"] = REPAIR_STOP
    elif owner:
        result["approval_exit"] = EXIT_ESCALATE
        result["approval_instructions"] = ("After correcting the refusal, " if refused else "") + OWNER_INSTRUCTIONS
    if refused:
        result["refusal_reasons"] = refused
    if not (escalation or refused) and soft:
        result.update(auto_default=True, auto_default_reasons=soft)
    if "plan_reviewer" in default:
        result["plan_reviewer"] = default["plan_reviewer"]
    if persist:
        _append(path, dict(result, profile=profile, item=item))
    return result


def exit_code(result):
    if result["escalate_to"]:
        return EXIT_ESCALATE
    if CONTEXT_LIMIT in result.get("refusal_reasons", ()):
        return EXIT_NEEDS_SPLIT
    return EXIT_REFUSED if result.get("refusal_reasons") else 0
