"""Rule-table model routing (owner rules 2026-12-07). Pure functions over `config/routing-rules.json`.

`default_route(task, rules)` is the table default Jev is compared against: it names the model, the native selector, the
fallback chain (native -> Devin same model; chore: MiniMax-M4 -> M3.1 Flash -> devin Claude Haiku, never Codex) and
flags such as `context_over_devin_limit` (Devin serves 272K: the task stays native or must be split).
"""
import re

from .common import model_of, provider_of

PLAN_FABLE_TAGS = {"architecture", "new_design", "ambiguous", "multi_service"}
IMPLEMENT_OPUS_TAGS = {"ambiguous", "hard"}
IMPLEMENT_SOL_TAGS = {"clear_spec", "tests_oracle", "backend", "algorithm", "bugfix"}
IMPLEMENT_SONNET_TAGS = {"ui", "docs", "routine", "many_small_files"}
FLIP_ROLES = ("implement", "plan", "debug", "research", "mechanical")   # never a role that must stay independent
FLIP_HARD_TAGS = IMPLEMENT_OPUS_TAGS | {"cross_module_refactor"}
FAMILY_PATTERNS = ((r"^claude", "claude"), (r"^gpt", "gpt"), (r"^minimax", "minimax"))


class RouteError(Exception):
    pass


def _model_part(selector):
    return model_of(selector or "")


def model_name(model):
    """One spelling per model: dots/underscores as dashes, no date suffix. Used to match an Infistar id to its key."""
    return re.sub(r"-20[0-9]{6}$", "", model.lower().replace(".", "-").replace("_", "-"))


def model_key(selector, rules, family=None):
    """Key in rules['models'] for a native, Devin or overflow selector (or a bare model id). With `family`, a key of
    that family wins: devin/claude-haiku-5-5 is the Claude Haiku model, but also the end of the MiniMax chore chain.
    An overflow (Infistar) selector only ever names the key spelled like its model id."""
    model = _model_part(selector)
    models = rules["models"]
    if rules.get("overflow_pool") and provider_of(selector) == rules["overflow_pool"]:
        return next((k for k, v in models.items() if model_name(k) == model_name(model)
                     and family in (None, v["family"])), None)
    if model in models and (family is None or models[model]["family"] == family):
        return model
    native = [k for k, v in models.items() if _model_part(v.get("native")) == model]
    devin = [k for k, v in models.items() if v.get("devin") and _model_part(v["devin"]) == model]
    if provider_of(selector) == "devin":
        candidates = devin + native
    else:
        candidates = native + devin
    if family is not None:
        preferred = [k for k in candidates if models[k]["family"] == family]
        candidates = preferred + [k for k in candidates if k not in preferred]
    return candidates[0] if candidates else None


def family_of(selector, rules):
    """'claude' | 'gpt' | 'minimax' | None for any native or Devin selector."""
    if not selector:
        return None
    model = _model_part(selector)
    for key, value in rules["models"].items():
        if key == model or _model_part(value.get("native")) == model:
            return value["family"]
    key = model_key(selector, rules)
    if key:
        return rules["models"][key]["family"]
    for pattern, family in FAMILY_PATTERNS:
        if re.search(pattern, model, re.I):
            return family
    return None


def context_limit(selector, rules):
    """min(pool context limit, model context) for the provider that actually serves `selector`."""
    key = model_key(selector, rules)
    model_ctx = rules["models"][key].get("context", 10 ** 9) if key else 10 ** 9
    pool = rules["pools"].get(provider_of(selector)) or {}
    return min(pool.get("context_limit", 10 ** 9), model_ctx)


def candidates(key, rules, context_tokens=0, level=None, native_available=True):
    """The one candidate builder shared by quota-gate, the routing table and model-route: the selectors that can serve
    model `key`, in order (native, same-pool alternates, Devin), each holding `context_tokens` within
    min(pool limit, model limit). -> [{selector, pool, model, lane}] with lane 'native' or 'devin'."""
    model = rules["models"][key]
    keys = [key] + list(model.get("alternates") or [])
    rows = [(rules["models"][k]["native"], k, "native") for k in keys]
    if model.get("devin"):
        rows.append((model["devin"], model_key(model["devin"], rules), "devin"))
    out, seen = [], set()
    for base, model_name, lane in rows:
        sel = "%s:%s" % (base, level or rules.get("default_level", "high"))
        if sel in seen or (lane == "native" and not native_available):
            continue
        seen.add(sel)
        if int(context_tokens or 0) <= context_limit(sel, rules):
            out.append({"selector": sel, "pool": provider_of(sel), "model": model_name, "lane": lane})
    return out


def level_of(selector, default="high"):
    head = (selector or "").split(",")[0]
    return head.split(":", 1)[1] if ":" in head else default


def selector_for(key, rules, pool="native", level=None):
    value = rules["models"][key].get(pool)
    if not value:
        return None
    return "%s:%s" % (value, level or rules.get("default_level", "high"))


def _architecture_plan(task, rules):
    """Why the table calls this plan architectural (empty when it is a plain one)."""
    tier = str(task.get("tier") or "M").upper()
    context, devin_limit = int(task.get("context_tokens") or 0), rules["pools"][rules["fallback_pool"]]["context_limit"]
    return sorted(set(task.get("tags") or []) & PLAN_FABLE_TAGS) + (["L tier"] if tier == "L" else []) + (
        ["context %d > %d" % (context, devin_limit)] if context > devin_limit else [])


def flip_route(task, rules):
    """The Claude route a GPT writer step takes while GPT is out (owner 238/e5028), or None for any other role.
    -> {model, selector, fallback_chain}."""
    role, table = task.get("role"), rules.get("gpt_out_flip")
    if role not in FLIP_ROLES or not table:
        return None
    if role == "plan":
        key = table["plan"]["architecture" if _architecture_plan(task, rules) else "default"]
    else:
        hard = (str(task.get("tier") or "M").upper() == "L" or set(task.get("tags") or []) & FLIP_HARD_TAGS
                or int(task.get("send_backs") or 0) >= 2)
        key = table["other"]["hard" if hard else "default"]
    level = task.get("level")
    return {"model": key, "selector": selector_for(key, rules, level=level),
            "fallback_chain": [c["selector"] for c in candidates(key, rules, task.get("context_tokens"), level)]}


def flip_rules(task, rules):
    """The rules as they read for this task while GPT is out: the flip model is the table's only choice for its role, so
    model-route asks Jev and applies the owner gates to the route that would really run."""
    role, key = task["role"], flip_route(task, rules)["model"]
    row = dict(rules["roles"][role], options={key: "GPT is out for the week (owner 238/e5028): this step runs on Claude"})
    return dict(rules, roles=dict(rules["roles"], **{role: row}), forced_model=key)


def _independent_choice(options, writer_family, rules, flags, reasons):
    keys = list(options)
    if writer_family is None:
        flags.extend(["writer_unknown", "cross_family_impossible"])
        reasons.append("writer model unknown: cannot prove the reviewer is another model family")
        return keys[0]
    for key in keys:
        if rules["models"][key]["family"] != writer_family:
            reasons.append("writer family %s, reviewer %s is another family" % (writer_family, key))
            return key
    flags.append("cross_family_impossible")
    reasons.append("no option outside writer family %s" % writer_family)
    return keys[0]


def default_route(task, rules):
    role = task.get("role")
    roles = rules["roles"]
    if role not in roles:
        raise RouteError("unknown role %r (routing table has %s)" % (role, ", ".join(sorted(roles))))
    options = roles[role]["options"]
    tier = str(task.get("tier") or "M").upper()
    tags = set(task.get("tags") or [])
    context = int(task.get("context_tokens") or 0)
    send_backs = int(task.get("send_backs") or 0)
    devin_limit = rules["pools"][rules["fallback_pool"]]["context_limit"]
    flags, reasons, extra = [], [], {}

    if role == "plan":
        why = _architecture_plan(task, rules)
        key = "claude-fable-5-2" if why else "gpt-6.2-astra"
        reasons.append("plan: %s" % (", ".join(why) if why else "scoped %s change" % tier))
        if key == "claude-fable-5-2" and tier == "L":
            extra["plan_reviewer"] = selector_for(roles["plan"]["l_tier_plan_reviewer"], rules, level=task.get("level"))
    elif role == "implement":
        if send_backs >= 2 or "cross_module_refactor" in tags or (tier == "L" and tags & IMPLEMENT_OPUS_TAGS):
            key = "claude-opus-5-5"
            reasons.append("implement: hard/ambiguous L, cross-module refactor or sent back twice")
        elif context > devin_limit or tags & IMPLEMENT_SOL_TAGS:
            key = "gpt-6.2-sol"
            reasons.append("implement: clear spec/tests/backend/algorithm/bugfix or large context")
        elif tags & IMPLEMENT_SONNET_TAGS or tier == "S":
            key = "claude-sonnet-5-5"
            reasons.append("implement: routine %s, UI or docs" % tier)
        else:
            key = "gpt-6.2-sol"
            reasons.append("implement: %s tier default" % tier)
    elif role in rules.get("independent_roles", []):
        writer = task.get("writer_model")
        key = _independent_choice(options, family_of(writer, rules), rules, flags, reasons)
    else:
        key = next(iter(options))
        reasons.append("%s: single table entry" % role)
    if rules.get("forced_model"):                     # flip_rules
        key = rules["forced_model"]
        reasons.append("%s: GPT is out for the week" % role)
    if key not in options:
        raise RouteError("routing table for %s has no option %s" % (role, key))

    model = rules["models"][key]
    pool = rules["native_pool"][model["family"]]
    limit = min(model.get("context", 10 ** 9), rules["pools"][pool]["context_limit"])
    if send_backs >= 2:
        flags.append("sent_back_twice")
    if context > limit:
        flags.extend(["context_over_model_limit", "needs_split"])
    if context > devin_limit:
        flags.append("context_over_devin_limit")
    if task.get("high_risk") or tags & set(rules.get("high_risk_tags", [])):
        flags.append("high_risk")
    level = task.get("level")
    selector = selector_for(key, rules, level=level)
    chain = [c["selector"] for c in candidates(key, rules, context, level)]
    if role == "chore" and len(chain) < len(candidates(key, rules, 0, level)):
        flags.append("context_over_devin_limit")
    out = {"role": role, "model": key, "family": model["family"], "selector": selector,
           "devin_selector": selector_for(key, rules, "devin", level), "fallback_chain": chain,
           "flags": list(dict.fromkeys(flags)), "reasons": reasons}
    out.update(extra)
    return out
