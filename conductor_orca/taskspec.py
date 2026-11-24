"""Typed task budget bound to the exact spec text handed to Orca.

Two spec shapes carry a declaration: a Markdown spec with exactly one line
`conductor-budget: max_cost_usd=<n> max_time=<n><s|m|h>`, or a schema-1 YAML task spec with `budget:`.
Anything else is refused. The declaration is a declared bound only: `orca orchestration worker-start`
takes no spend or time parameter, so nothing here stops a worker that overruns it."""
import hashlib
import math
import os
import re

from .schema import validate

MAX_COST_USD, MAX_TIME_S = 15.0, 7200          # playbook ceiling: 15 USD API-equivalent, 2 h per subtask
_UNITS = {"s": 1, "m": 60, "h": 3600}
_LINE = re.compile(r"^conductor-budget: max_cost_usd=(\d{1,6}(?:\.\d{1,4})?) max_time=(\d{1,6})([smh])$")
HEAVY_RULE_MARK = "conductor-heavy-rule: v1"
HEAVY_KEY = "conductor_heavy_rule"
SHAPES = {".md": "markdown", ".yaml": "yaml", ".yml": "yaml"}


class SpecRefusal(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def shape_of(path):
    shape = SHAPES.get(os.path.splitext(path)[1].lower())
    if not shape:
        raise SpecRefusal("shape_unsupported", "spec must be a .md or .yaml/.yml file, got %r" % path)
    return shape


def parse_time(text):
    match = re.fullmatch(r"([0-9]{1,6})([smh])", text or "")
    if not match:
        raise SpecRefusal("budget_malformed", "duration must look like 90s, 30m or 2h, got %r" % (text,))
    return int(match.group(1)) * _UNITS[match.group(2)]


def parse_cost(text):
    if not re.fullmatch(r"\d{1,6}(?:\.\d{1,4})?", text or ""):
        raise SpecRefusal("budget_malformed", "cost must be a plain decimal number of USD, got %r" % (text,))
    return float(text)


def ceilings(max_cost=None, max_time=None):
    """Playbook defaults, or a tighter owner-specific override. Raising the ceiling is refused."""
    cost = MAX_COST_USD if max_cost is None else max_cost
    seconds = MAX_TIME_S if max_time is None else max_time
    if not (isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and 0 < cost <= MAX_COST_USD):
        raise SpecRefusal("budget_malformed", "ceiling cost must be finite, above 0 and at most %s" % MAX_COST_USD)
    if not (isinstance(seconds, int) and not isinstance(seconds, bool) and 0 < seconds <= MAX_TIME_S):
        raise SpecRefusal("budget_malformed", "ceiling time must be above 0 and at most %ds" % MAX_TIME_S)
    return float(cost), seconds


def _unique_yaml(text):
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def mapping(loader, node, deep=False):
        keys = set()
        for key_node, _ in node.value:
            key = loader.construct_object(key_node, deep=True)
            try:
                hash(key)
            except TypeError:
                raise SpecRefusal("spec_unreadable", "YAML mapping keys must be scalars, got %s" % type(key).__name__)
            if key in keys:
                raise SpecRefusal("spec_duplicate_key", "duplicate YAML key %r" % (key,))
            keys.add(key)
        return yaml.SafeLoader.construct_mapping(loader, node, deep)

    Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    try:
        return yaml.load(text, Loader=Loader)
    except yaml.YAMLError as exc:
        raise SpecRefusal("spec_unreadable", "YAML does not parse: %s" % str(exc).splitlines()[0])


def _markdown_lines(text):
    return [line for line in text.splitlines() if line.lstrip().lower().startswith("conductor-budget")]


def declared(text, shape):
    """(cost, seconds) declared in the text, or None when a Markdown spec carries none. Raises SpecRefusal."""
    if shape == "markdown":
        lines = _markdown_lines(text)
        if not lines:
            return None
        if len(lines) > 1:
            raise SpecRefusal("budget_duplicate", "spec carries %d conductor-budget lines; exactly one is allowed" % len(lines))
        match = _LINE.match(lines[0])
        if not match:
            raise SpecRefusal("budget_malformed", "conductor-budget line is not `conductor-budget: max_cost_usd=<n> max_time=<n><s|m|h>`: %r" % lines[0])
        return float(match.group(1)), int(match.group(2)) * _UNITS[match.group(3)]
    spec = _unique_yaml(text)
    if not isinstance(spec, dict):
        raise SpecRefusal("spec_unreadable", "YAML task spec must be a mapping")
    errors = ["task-spec: " + m for m in validate(spec, "task-spec")]
    if errors:
        raise SpecRefusal("spec_invalid", "; ".join(errors))
    cost = spec["budget"]["max_cost_usd"]
    if not math.isfinite(cost):
        raise SpecRefusal("budget_malformed", "budget.max_cost_usd must be finite, got %r" % cost)
    return float(cost), parse_time(spec["budget"]["max_time"])


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check(text, shape, max_cost=None, max_time=None):
    """Structured verdict for one spec text; raises SpecRefusal for every refusal."""
    ceil_cost, ceil_time = ceilings(max_cost, max_time)
    found = declared(text, shape)
    if found is None:
        raise SpecRefusal("budget_missing", "spec has no budget declaration (add `conductor-budget: max_cost_usd=<n> max_time=<n>m` or pass --budget-usd/--budget-time)")
    cost, seconds = found
    if not 0 < cost <= ceil_cost:
        raise SpecRefusal("budget_over_ceiling", "budget max_cost_usd %s must be above 0 and at most %s" % (cost, ceil_cost))
    if not 0 < seconds <= ceil_time:
        raise SpecRefusal("budget_over_ceiling", "budget max_time %ds must be above 0 and at most %ds" % (seconds, ceil_time))
    return {"declared": {"max_cost_usd": cost, "max_time_s": seconds},
            "ceiling": {"max_cost_usd": ceil_cost, "max_time_s": ceil_time},
            "shape": shape, "enforcement": "declared-only", "spec_sha256": sha256(text)}


def heavy_lines(toolkit_bin=None):
    """The trusted heavy-job directive, one instruction per line. `toolkit_bin` is the running toolkit's own bin/preflight."""
    return [HEAVY_RULE_MARK,
            "Start every foreground install, build, e2e/browser or mutation run immediately as `%s heavy --owner <your-task> -- <command>`;" % (toolkit_bin or "bin/preflight"),
            "there is no slot or count. Read its last CONDUCTOR_HEAVY stderr line: resource_pressure (exit 75) means a measured host condition delays this phase (see its reasons; re-run with --wait or retry later), payload_exit carries the command's own status.",
            "Never start these detached or in the background, and never wait for another worker's heavy job."]


def construct(text, shape, flag_cost=None, flag_time=None, toolkit_bin=None):
    """The exact text that is validated and then passed to Orca: the spec, plus the typed declaration when the
    coordinator supplied it as flags, plus the trusted heavy-job directive. The directive is always appended last (a
    spec that merely mentions the marker does not suppress it); for YAML it is the top-level `conductor_heavy_rule`
    list a worker reads as part of the spec. Flags that disagree with a declaration already in the file are refused.
    The caller re-checks the returned text with `check`."""
    out = text if text.endswith("\n") else text + "\n"
    have = declared(text, shape)
    if flag_cost is not None or flag_time is not None:
        if flag_cost is None or flag_time is None:
            raise SpecRefusal("budget_malformed", "pass both --budget-usd and --budget-time, or neither")
        want = (parse_cost(flag_cost), parse_time(flag_time))
        if have is not None and have != want:
            raise SpecRefusal("budget_conflict", "--budget flags %s disagree with the spec's own declaration %s" % (want, have))
        if have is None:
            if shape != "markdown":
                raise SpecRefusal("budget_conflict", "a YAML task spec carries its own budget: field; flags cannot add one")
            out += "\nconductor-budget: max_cost_usd=%s max_time=%s\n" % (flag_cost, flag_time)
    lines = heavy_lines(toolkit_bin)
    if shape == "markdown":
        out += "\n" + "\n".join(lines) + "\n"
    else:
        if HEAVY_KEY in (_unique_yaml(text) or {}):
            raise SpecRefusal("spec_invalid", "%s is reserved for the trusted heavy-job directive" % HEAVY_KEY)
        import json
        out += "%s: %s\n" % (HEAVY_KEY, json.dumps(lines))
        if (_unique_yaml(out) or {}).get(HEAVY_KEY) != lines:
            raise SpecRefusal("spec_invalid", "the heavy-job directive cannot be attached to this YAML spec (multi-document or unterminated)")
    return out


def directive_in(final, shape, toolkit_bin=None):
    """True when `final` ends with the trusted directive exactly as `construct` writes it (consumed content, not a mention)."""
    lines = heavy_lines(toolkit_bin)
    if shape == "markdown":
        return final.endswith("\n" + "\n".join(lines) + "\n")
    import json
    return final.endswith("%s: %s\n" % (HEAVY_KEY, json.dumps(lines))) and (_unique_yaml(final) or {}).get(HEAVY_KEY) == lines
