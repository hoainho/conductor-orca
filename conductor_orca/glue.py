"""MiniMax-M4 report glue: the model only chooses layout; code copies every group verbatim and checks the result.

Design (owner rule 2026-12-07, review rounds 1-2):
  1. `split_groups` cuts the source into verbatim GROUPS of whole lines (a JSON top-level entry or list element, an
     indented or header block, a bullet, a paragraph). A group is never split and its lines are never reordered.
  2. M4 (injectable `model_call(prompt) -> str`) returns a JSON plan: which group ids go in which template section, in
     what order, plus an optional connector chosen by CODE from a fixed per-template list ("L1", "L2"); no free text.
  3. `assemble` pastes the group lines byte-for-byte. A plan that drops a group with any word in it, duplicates one,
     invents an id or a connector is rejected. Any rejection, model failure, quota exhaustion, size/depth problem
     or unsaved original returns the original text unchanged with a one-line note. A pointer is always appended.
No LLM is used for extraction, grouping, assembly or checking.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

KINDS = ("worker_to_bot", "bot_to_bot", "notice", "doc")
MODEL = "minimax-code/MiniMax-M4:high"
MODEL_PROVIDER, MODEL_NAME = "minimax-code", "MiniMax-M4"
MAX_READ_BYTES = 1 << 20          # the CLI refuses anything bigger than this (exit 2)
MAX_INPUT_CHARS = 20000           # above this: original text, no parsing, no model
MAX_JSON_DEPTH = 32
MAX_GROUPS = 150
DEFAULT_TIMEOUT = 120
TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "glue_templates")

# Run-scoped overlay: a MiniMax failure must not silently spill onto Codex/Devin (owner rule: chore never falls to Codex).
OMP_OVERLAY = "retry:\n  modelFallback: false\n  usageAwareFallback: false\n  rateLimitWalksChain: false\n"
OMP_FLAGS = ["--no-tools", "--no-session", "--no-title", "--offline", "--no-judge", "--no-spotlight",
             "--no-extensions", "--no-skills", "--no-rules", "--no-context-files", "--no-lsp"]
QUOTA_RE = re.compile(r"\b429\b|rate[\s_-]?limit|usage[\s_-]?limit|quota|too many requests|insufficient|exceeded|out of credit",
                      re.I)


class ModelError(Exception):
    """reason: quota | timeout | failed."""

    def __init__(self, reason, detail=""):
        Exception.__init__(self, "%s %s" % (reason, detail))
        self.reason = reason
        self.detail = detail


class PlanError(Exception):
    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


# --------------------------------------------------------------------------- extraction

KNOWN_DIRS = {"bin", "src", "lib", "tests", "test", "docs", "scripts", "config", "conductor_orca", "schemas", "rules",
              "ops", "proposals", "templates", "app", "packages", "policy", "memory", "bots", ".orca", ".omp",
              "node_modules", "dist", "build"}
ABS_ROOTS = "tmp|usr|etc|var|home|Users|opt|bin|sbin|private|Volumes|Applications|Library|dev|proc|root|mnt|srv"
FILE_EXTS = "py|js|ts|tsx|jsx|json|jsonl|md|yml|yaml|sh|txt|toml|go|rs|html|css|log|csv|lock"
STATUS_WORDS = ("ACCEPT(?:ED)?|SEND\\s+BACK|PASS(?:ED)?|FAIL(?:ED)?|OK|BLOCKED|MERGED|DONE|SUCCEEDED|SUCCESS|ERROR|"
                "REJECTED|APPROVED|PENDING|CLOSED")
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
SIGN = "[-+−]"
UNIT_TIGHT = r"%|ms|min(?:s|utes?)?|sec(?:s|onds?)?|hrs?|[smhdKMGTx]|[KMGTP]i?B"
UNIT_WORD = (r"\s(?:%|ms|[KMGTP]i?B|bytes?|chars?|characters?|seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|tokens?|"
             r"tests?|files?|lines?|commits?|requests?|errors?|warnings?|failures?|rows?|items?|PRs?|USD|VND)")

URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
ID_RE = re.compile(r"orca_session_id:%s|%s|\b(?:task|ctx|dispatch|disp|msg|run|wt|item)_[A-Za-z0-9]{4,}\b" % (UUID, UUID))
ID_KV_RE = re.compile(r"^[ \t]*[\w.\[\]-]*?(?:\b(?:id|ID)|_(?:id|ID)|(?<=[a-z])Id)[ \t]*[:=][ \t]*[\"']?([\w:.-]+)", re.M)
PR_RE = re.compile(r"(?<![\w/.-])(?:[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)?#\d+\b")
PATH_RE = re.compile(r"(?<![\w/.~-])(?:~/|\.{1,2}/|/)?[\w.@+-]+(?:/[\w.@+-]+)+"
                     r"|(?<![\w/.~-])(?:~|\.{1,2})/[\w.@+-]+"
                     r"|(?<![\w/.~:-])/(?:%s)(?![\w/.-])"
                     r"|(?<![\w/.@-])[\w-]+(?:\.[\w-]+)*\.(?:%s)\b(?![/\w])" % (ABS_ROOTS, FILE_EXTS))
SHA_RE = re.compile(r"(?<![\w.-])[0-9a-fA-F]{7,40}(?![\w-])")
ITEM_RE = re.compile(r"\bitem[ \t]*[:=#]?[ \t]*(\d+)\b", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])(?:\$\d+(?:[.,]\d+)*|%s?\d+(?:[.,]\d+)*(?:%s|%s))(?![\w])" % (SIGN, UNIT_TIGHT, UNIT_WORD))
STATUS_RE = re.compile(r"\b(?:%s)\b" % STATUS_WORDS, re.I)
NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*")
TRAIL = ".,;:!?)]}>'\""


def _blank(text, start, end):
    return text[:start] + " " * (end - start) + text[end:]


def _strip_url(value):
    while value and value[-1] in TRAIL:
        if value[-1] == ")" and value.count("(") >= value.count(")"):
            break
        value = value[:-1]
    return value


def _scan(text):
    """[(start, type, value)] in document order, plus the text with url/id/pr/path/sha spans blanked out."""
    found = []
    masked = text

    def take(regex, type_, accept=None, group=0, normalise=None, strip=None, blank=True):
        nonlocal masked
        for m in regex.finditer(masked):
            value = m.group(group)
            start = m.start(group)
            if strip:
                value = strip(value)
            if not value or (accept and not accept(value)):
                continue
            found.append((start, type_, normalise(value) if normalise else value))
            if blank:
                masked = _blank(masked, start, start + len(value))

    def path_ok(v):
        if v.endswith("."):
            return False
        if v.startswith(("/", "~/", "./", "../")):
            return True
        first = v.split("/", 1)[0].lower()
        return (first in KNOWN_DIRS or bool(re.search(r"\.[A-Za-z][A-Za-z0-9]{0,4}$", v))
                or bool(re.search(r"[^\W\d_]", v)))  # any other "a/b" with a letter; 7/12 and 3/4 are not paths

    take(URL_RE, "url", strip=_strip_url)
    take(ID_RE, "id")
    take(ID_KV_RE, "id", group=1)
    take(PR_RE, "pr_ref")
    for m in list(PATH_RE.finditer(masked)):
        value = m.group(0).rstrip(".")
        if value and path_ok(value):
            found.append((m.start(), "path", value))
            masked = _blank(masked, m.start(), m.start() + len(value))
    take(SHA_RE, "sha")
    take(ITEM_RE, "id", group=1)
    take(NUMBER_RE, "number", blank=False)
    take(STATUS_RE, "status", normalise=lambda v: re.sub(r"\s+", " ", v).upper(), blank=False)
    found.sort(key=lambda x: x[0])
    return found, masked


def extract_facts(text):
    seen = set()
    facts = []
    for _, type_, value in _scan(text)[0]:
        if (type_, value) not in seen:
            seen.add((type_, value))
            facts.append({"type": type_, "value": value})
    return facts


# --------------------------------------------------------------------------- JSON input

class _Pairs(list):
    """JSON object as ordered (key, value) pairs, so duplicate keys survive."""


def json_depth_ok(raw, limit=None):
    """True if bracket nesting (outside strings) never exceeds `limit`. Cheap O(n) scan; run BEFORE json.loads."""
    limit = MAX_JSON_DEPTH if limit is None else limit
    depth, in_str, esc = 0, False, False
    for ch in raw:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if depth > limit:
                return False
        elif ch in "]}":
            depth -= 1
    return True


def _json_groups(raw):
    """[[line, ...], ...] for a JSON value, or None if not JSON: an object is ONE group (a record), an array has one
    group per element. Empty containers print as `key: []` / `key: {}` so no group is ever empty.

    Container elements of a list get their index in the key (`prs[1].status`) so a record's lines stay one record;
    literal number text is kept (`0.10`, `-0`, `1e3`) and duplicate keys survive.
    """
    stripped = raw.strip()
    if not stripped.startswith(("{", "[")):
        return None
    try:
        data = json.loads(stripped, parse_float=str, parse_int=str, parse_constant=str, object_pairs_hook=_Pairs)
    except (ValueError, RecursionError):
        return None

    def walk(prefix, value, out):
        if isinstance(value, _Pairs):
            if not value:
                out.append("%s: {}" % (prefix or "value"))
            for k, v in value:
                walk("%s.%s" % (prefix, k) if prefix else str(k), v, out)
        elif isinstance(value, list):
            if not value:
                out.append("%s: []" % (prefix or "value"))
            for i, v in enumerate(value):
                walk("%s[%d]" % (prefix, i) if isinstance(v, (_Pairs, list)) else (prefix or "item"), v, out)
        elif value is None:
            out.append("%s: null" % (prefix or "value"))
        elif isinstance(value, bool):
            out.append("%s: %s" % (prefix or "value", "true" if value else "false"))
        else:
            out.append("%s: %s" % (prefix or "value", str(value).replace("\n", " ").replace("\r", " ")))

    groups = []
    if isinstance(data, _Pairs):
        # one object is one record: its fields keep their order and stay together (a "pr" and its "status")
        lines = []
        for k, v in data:
            walk(str(k), v, lines)
        if lines:
            groups.append(lines)
    elif isinstance(data, list):
        for i, v in enumerate(data):
            lines = []
            walk("[%d]" % i if isinstance(v, (_Pairs, list)) else "item", v, lines)
            groups.append(lines)
    return groups


def flatten_input(raw):
    """Plain text stays as is. A JSON object/array becomes `key: value` lines (see _json_groups)."""
    groups = _json_groups(raw)
    if groups is None:
        return raw
    return "\n".join(line for g in groups for line in g)


# --------------------------------------------------------------------------- groups

MARKER_RE = re.compile(r"[ \t]*(?:(?:[-*•][ \t]+|#{1,6}[ \t]+|>[ \t]?)[ \t]*)*")
LIST_MARK_RE = re.compile(r"^[ \t]*(?:[-*•]|\d{1,3}[.)])[ \t]+")
KV_RE = re.compile(r"^[\w.\[\]-]+:[ \t]+\S")


def _is_header(line):
    s = line.strip()
    return s.endswith(":") or bool(re.match(r"#{1,6}[ \t]+\S", s))


def _indented(line):
    return line[:1] in (" ", "\t")


def _independent(line):
    """A line that carries its own subject (url, PR ref, sha, path, id) and its own predicate (a word besides them)."""
    text = line[MARKER_RE.match(line).end():]
    found, masked = _scan(text)
    return any(t in ("url", "pr_ref", "sha", "path", "id") for _, t, _ in found) and bool(re.search(r"[^\W\d_]{2,}", masked))


def _units_of(para):
    """Split one paragraph (list of non-blank lines) into units. Unless every unit is provably self-contained the
    whole paragraph stays one unit; key:value lines are one record and are never split."""
    if _is_header(para[0]):
        return [para]
    if any(_indented(l) for l in para[1:]):
        units = [[para[0]]]
        for l in para[1:]:
            if _indented(l):
                units[-1].append(l)
            else:
                units.append([l])
        if all(len(u) > 1 or _independent(u[0]) for u in units):
            return units
        return [para]
    if (len(para) > 1 and all(LIST_MARK_RE.match(l) for l in para) and not any(l.rstrip().endswith(":") for l in para)
            and all(_independent(l) for l in para)):
        return [[l] for l in para]
    return [para]


def _text_groups(text):
    paras, cur = [], []
    for line in text.split("\n"):
        line = line.rstrip()
        if not line.strip():
            if cur:
                paras.append(cur)
                cur = []
        else:
            cur.append(line)
    if cur:
        paras.append(cur)
    merged = []
    for para in paras:
        if merged and (_is_header(merged[-1][-1]) and merged[-1][-1].rstrip().endswith(":") or _indented(para[0])):
            merged[-1] = merged[-1] + para      # `PR #1:` then a blank line, or an indented line after a blank line
        else:
            merged.append(para)
    return [unit for para in merged for unit in _units_of(para)]


def _make_groups(raw_groups, source_lines=None):
    """Build group dicts; raise ValueError if any line cannot be proved to be a verbatim source line."""
    groups = []
    for raw in raw_groups:
        if not raw:
            continue
        lines = list(raw)
        if source_lines is not None:                      # plain text: drop one list/heading marker on the first line
            rest = lines[0][MARKER_RE.match(lines[0]).end():]
            lines[0] = rest if rest.strip() else lines[0].strip()
            if not all(l in source_lines for l in raw):
                raise ValueError("group line is not a source line")
        if not raw[0].endswith(lines[0]) or raw[1:] != lines[1:]:
            raise ValueError("group is not verbatim")
        groups.append({"id": "G%d" % (len(groups) + 1), "lines": lines, "raw": list(raw),
                       "required": bool(re.search(r"\w", "\n".join(lines)))})
    return groups


def split_groups(text):
    """[{id, lines, raw, required}]; `lines` are the exact source lines (first line minus a list/heading marker).

    Raises ValueError when a group cannot be proved verbatim (the caller then returns the original).
    """
    json_groups = _json_groups(text)
    if json_groups is not None:
        return _make_groups(json_groups)
    return _make_groups(_text_groups(text), {l.rstrip() for l in text.split("\n")})


def group_text(group):
    return "\n".join(group["lines"])


# --------------------------------------------------------------------------- fact check (defence in depth)

def _present(value, output):
    pattern = r"(?<![\w/@.])" + re.escape(value) + r"(?![\w/-]|\.\w)"
    return re.search(pattern, output) is not None


def _numeric_tokens(masked):
    return set(NUM_TOKEN_RE.findall(masked))


def _digits_of(facts):
    """Numbers that live inside a PR ref (#12) or a bare item id (201); hex-ish ids contribute nothing."""
    out = set()
    for f in facts:
        if f["type"] == "pr_ref":
            out.add(f["value"].rsplit("#", 1)[1])
        elif f["type"] == "id" and f["value"].isdigit():
            out.add(f["value"])
    return out


def check_output(facts, source_text, output):
    """[] if faithful, else dicts {code: empty|too_long|missing|invented, type, value}."""
    if not isinstance(output, str) or not output.strip():
        return [{"code": "empty", "type": None, "value": None}]
    problems = []
    if len(output) > 2 * len(source_text) + 500:
        problems.append({"code": "too_long", "type": None, "value": None})

    out_found, out_masked = _scan(output)
    out_facts = extract_facts(output)
    out_status = {f["value"] for f in out_facts if f["type"] == "status"}
    for f in facts:
        ok = f["value"] in out_status if f["type"] == "status" else _present(f["value"], output)
        if not ok:
            problems.append({"code": "missing", "type": f["type"], "value": f["value"]})

    known = {(f["type"], f["value"]) for f in facts}
    for f in out_facts:
        if f["type"] != "number" and (f["type"], f["value"]) not in known:
            problems.append({"code": "invented", "type": f["type"], "value": f["value"]})

    in_found, in_masked = _scan(source_text)
    allowed = _numeric_tokens(in_masked) | _digits_of(facts)
    for token in sorted(_numeric_tokens(out_masked) - allowed):
        problems.append({"code": "invented", "type": "number", "value": token})
    return problems


# --------------------------------------------------------------------------- template, prompt, plan

def _template(kind):
    with open(os.path.join(TEMPLATE_DIR, kind + ".json"), encoding="utf-8") as f:
        return json.load(f)


def template_sections(kind):
    return [(s["id"], s["label"]) for s in _template(kind)["sections"]]


def template_leads(kind):
    return dict(_template(kind)["leads"])


def load_template(kind):
    t = _template(kind)
    return "\n".join([t["title"]] + ["- %s (%s): %s" % (s["id"], s["label"], s["hint"]) for s in t["sections"]]
                     + ["%s: %s" % (code, text) for code, text in t["leads"].items()])


def build_prompt(kind, groups):
    with open(os.path.join(TEMPLATE_DIR, "prompt.txt"), encoding="utf-8") as f:
        prompt = f.read()
    listing = []
    for g in groups:
        listing.append("%s%s: %s" % (g["id"], " [F]" if g["required"] else "", g["lines"][0]))
        listing += ["       " + line for line in g["lines"][1:]]
    parts = {"{template}": load_template(kind), "{groups}": "\n".join(listing) or "(không có)"}
    return re.sub(r"\{template\}|\{groups\}", lambda m: parts[m.group(0)], prompt).rstrip("\n") + "\n"


def clean_reply(reply):
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.S | re.I).strip()
    fenced = re.match(r"^```[\w-]*\n(.*?)\n?```$", text, re.S)
    return (fenced.group(1) if fenced else text).strip()


def parse_plan(reply, kind, groups):
    """-> [{id, lead, items}] validated against the template and the group list. Raises PlanError(code)."""
    text = clean_reply(reply)
    start = text.find("{")
    if start < 0:
        raise PlanError("not_json")
    try:
        data, _ = json.JSONDecoder().raw_decode(text[start:])
    except (ValueError, RecursionError):
        raise PlanError("not_json")
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        raise PlanError("bad_shape")
    section_ids = {sid for sid, _ in template_sections(kind)}
    leads = template_leads(kind)
    by_id = {g["id"]: g for g in groups}
    seen_sections, used, plan = set(), set(), []
    for sec in data["sections"]:
        if not isinstance(sec, dict) or not isinstance(sec.get("id"), str) or not isinstance(sec.get("items"), list) \
                or not all(isinstance(i, str) for i in sec["items"]) or not isinstance(sec.get("lead", ""), str):
            raise PlanError("bad_shape")
        if sec["id"] not in section_ids:
            raise PlanError("unknown_section")
        if sec["id"] in seen_sections:
            raise PlanError("duplicate_section")
        seen_sections.add(sec["id"])
        for item in sec["items"]:
            if item not in by_id:
                raise PlanError("unknown_group")
            if item in used:
                raise PlanError("duplicate_group")
            used.add(item)
        lead = sec.get("lead", "")
        if lead and lead not in leads:
            raise PlanError("bad_lead")
        plan.append({"id": sec["id"], "lead": lead, "items": list(sec["items"])})
    if any(g["required"] and g["id"] not in used for g in groups):
        raise PlanError("missing_group")
    return plan


def assemble(kind, groups, plan):
    """Paste group lines byte-for-byte under the template's fixed headings. Raises PlanError('not_verbatim')."""
    t = _template(kind)
    by_id = {g["id"]: g for g in groups}
    chosen = {p["id"]: p for p in plan}
    out = [t["title"]]
    used = []
    for s in t["sections"]:
        out += ["", "%s:" % s["label"]]
        p = chosen.get(s["id"])
        if p and p["lead"]:
            out.append(t["leads"][p["lead"]])
        items = p["items"] if p else []
        for gid in items:
            g = by_id[gid]
            out.append("- " + g["lines"][0])
            out += ["  " + line for line in g["lines"][1:]]
            used.append(g)
        if not items and not (p and p["lead"]):
            out.append("(không có)")
    body = "\n".join(out)
    for g in used:
        block = "\n".join(["- " + g["lines"][0]] + ["  " + line for line in g["lines"][1:]])
        if block not in body:
            raise PlanError("not_verbatim")
    return body


# --------------------------------------------------------------------------- model

def _error_reason(blob):
    return "quota" if QUOTA_RE.search(blob) else "failed"


def _text_of(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in (content or []) if isinstance(b, dict) and b.get("type") == "text")


def _check_m4_message(m):
    """Raise ModelError unless `m` is a successful minimax-code/MiniMax-M4 assistant message."""
    if not isinstance(m, dict) or m.get("role") != "assistant":
        raise ModelError("failed", "envelope does not end with an assistant message")
    if m.get("provider") != MODEL_PROVIDER or m.get("model") != MODEL_NAME:
        raise ModelError("failed", "reply came from %s/%s, not %s/%s" % (m.get("provider"), m.get("model"), MODEL_PROVIDER, MODEL_NAME))
    err = str(m.get("errorMessage") or "")
    if err or m.get("stopReason") == "error":
        raise ModelError(_error_reason(err or "error"), (err or "stopReason error")[:200])
    if m.get("stopReason") != "stop":
        raise ModelError("failed", "stopReason %r" % (m.get("stopReason"),))


def parse_omp_json(stdout):
    """Text of the last assistant message of an `omp --mode json` run, only for a completed, clean M4 turn.

    Required: every line is JSON; each assistant `message_end` is a successful minimax-code/MiniMax-M4 message; exactly one
    `agent_end` (isTerminal true) comes AFTER every message_end and is the last event; its `messages` end with a
    successful M4 assistant message whose text equals the last message_end. Anything else raises ModelError.
    """
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            raise ModelError("failed", "omp stdout is not a clean JSON stream")
        if not isinstance(event, dict):
            raise ModelError("failed", "unexpected stream line")
        events.append(event)
    ends = [i for i, e in enumerate(events) if e.get("type") == "agent_end"]
    if not ends:
        raise ModelError("failed", "stream ended without agent_end")
    if len(ends) > 1 or ends[0] != len(events) - 1:
        raise ModelError("failed", "events after agent_end (a new turn started or the stream is not terminal)")
    envelope = events[-1]
    assistants = [e["message"] for e in events[:-1]
                  if e.get("type") == "message_end" and isinstance(e.get("message"), dict) and e["message"].get("role") == "assistant"]
    for m in assistants:
        _check_m4_message(m)
    if not assistants:
        raise ModelError("failed", "no assistant message before agent_end")
    if envelope.get("isTerminal") is not True:
        raise ModelError("failed", "agent_end is not terminal")
    messages = envelope.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ModelError("failed", "agent_end carries no messages")
    _check_m4_message(messages[-1])
    text = _text_of(assistants[-1])
    if _text_of(messages[-1]) != text:
        raise ModelError("failed", "agent_end does not end with the last message_end")
    if not text.strip():
        raise ModelError("failed", "empty assistant text")
    return text


def omp_model_call(prompt, omp=None, timeout=None):
    omp = omp or os.environ.get("OMP", "omp")
    timeout = timeout or float(os.environ.get("REPORT_GLUE_TIMEOUT") or DEFAULT_TIMEOUT)
    scratch = tempfile.mkdtemp(prefix="report-glue-")
    overlay = os.path.join(scratch, "overlay.yml")
    with open(overlay, "w") as f:
        f.write(OMP_OVERLAY)
    argv = [omp, "-p", prompt, "--model", MODEL, "--mode", "json", "--config", overlay] + OMP_FLAGS
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=scratch,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ModelError("timeout", "omp did not answer in %ss" % timeout)
    except OSError as exc:
        raise ModelError("failed", "cannot run omp: %s" % exc)
    finally:
        for name in os.listdir(scratch):
            os.remove(os.path.join(scratch, name))
        os.rmdir(scratch)
    debug = os.environ.get("REPORT_GLUE_DEBUG_DIR")
    if debug:
        os.makedirs(debug, exist_ok=True)
        with open(os.path.join(debug, "omp.stdout"), "w") as f:
            f.write(proc.stdout)
        with open(os.path.join(debug, "omp.stderr"), "w") as f:
            f.write(proc.stderr)
    if proc.returncode != 0:
        blob = (proc.stderr or "") + "\n" + (proc.stdout or "")
        raise ModelError(_error_reason(blob), "omp exit %d: %s" % (proc.returncode, blob.strip()[:200]))
    return parse_omp_json(proc.stdout)


# --------------------------------------------------------------------------- originals and pointer

def glue_dir():
    return os.environ.get("REPORT_GLUE_DIR") or os.path.join(os.path.expanduser("~"), ".conductor", "glue")


def save_original(raw):
    """Write the original to <glue dir>/<sha256>.txt (0600, dir 0700 when created). Returns the path; raises OSError."""
    data = raw.encode("utf-8")
    d = glue_dir()
    created = not os.path.isdir(d)
    os.makedirs(d, exist_ok=True)
    if created:
        os.chmod(d, 0o700)
    path = os.path.join(d, hashlib.sha256(data).hexdigest() + ".txt")
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return path
    except OSError:
        pass
    tmp = os.path.join(d, ".tmp-%d-%s" % (os.getpid(), os.path.basename(path)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return path


def pointer_line(raw, source):
    data = raw.encode("utf-8")
    via = source.get("via")
    return "Bản gốc: %s (%ssha256 %s, %d bytes)" % (source.get("label", "stdin"), "từ %s, " % via if via else "",
                                                     hashlib.sha256(data).hexdigest()[:12], len(data))


# --------------------------------------------------------------------------- orchestration

NOTES = {
    "model_quota": "MiniMax hết quota hoặc bị giới hạn (quota/429), nên giữ nguyên bản gốc ở trên.",
    "model_timeout": "MiniMax không trả lời kịp, nên giữ nguyên bản gốc ở trên.",
    "model_failed": "gọi MiniMax thất bại, nên giữ nguyên bản gốc ở trên.",
    "empty_reply": "MiniMax trả về rỗng, nên giữ nguyên bản gốc ở trên.",
    "input_empty": "đầu vào rỗng, không gọi MiniMax.",
    "input_too_long": "đầu vào dài hơn %d ký tự, không phân tích và không gọi MiniMax, giữ nguyên bản gốc ở trên." % MAX_INPUT_CHARS,
    "input_too_deep": "JSON lồng quá sâu (hơn %d tầng), không phân tích, giữ nguyên bản gốc ở trên." % MAX_JSON_DEPTH,
    "grouping_failed": "không chứng minh được các nhóm dòng là nguyên văn, nên giữ nguyên bản gốc ở trên.",
    "internal_error": "gặp lỗi không mong đợi (%s) khi xử lý, nên giữ nguyên bản gốc ở trên.",
    "too_many_groups": "đầu vào có hơn %d nhóm dòng, không gọi MiniMax, giữ nguyên bản gốc ở trên." % MAX_GROUPS,
}
PLAN_NOTE = "bố cục MiniMax trả về không hợp lệ (%s), nên giữ nguyên bản gốc ở trên."


def _fact_check_note(mismatches):
    parts = []
    for code, label in (("missing", "thiếu"), ("invented", "thừa"), ("empty", "rỗng"), ("too_long", "quá dài")):
        items = [m for m in mismatches if m["code"] == code]
        if items:
            types = sorted({m["type"] or code for m in items})
            parts.append("%s %d (%s)" % (label, len(items), ", ".join(types)))
    return "bản trình bày lại bị loại vì lệch dữ kiện: %s; giữ nguyên bản gốc ở trên." % "; ".join(parts)


def _fallback(raw, note, source):
    text = raw if raw.endswith("\n") or not raw else raw + "\n"
    return text + "---\nLưu ý: %s\n%s\n" % (note, pointer_line(raw, source))


def preflight(raw):
    """(reason, groups) with reason None when the input may be parsed. Size and depth are checked BEFORE parsing."""
    if not raw.strip():
        return "input_empty", None
    if len(raw) > MAX_INPUT_CHARS:
        return "input_too_long", None
    if raw.lstrip().startswith(("{", "[")) and not json_depth_ok(raw):
        return "input_too_deep", None
    try:
        groups = split_groups(raw)
    except ValueError:
        return "grouping_failed", None
    if not groups:
        return "input_empty", None
    if len(groups) > MAX_GROUPS:
        return "too_many_groups", None
    return None, groups


def run_glue(raw, kind, model_call=None, dry_run=False, source=None, skip=None):
    """skip=(reason, note): do everything except call the model and return the original with that note.

    Never raises for an input problem or an internal error: anything unexpected returns the original text with one note.
    """
    if kind not in KINDS:
        raise ValueError("kind must be one of %s" % ", ".join(KINDS))
    source = source or {"label": "stdin"}
    try:
        return _run_glue(raw, kind, model_call, dry_run, source, skip)
    except Exception as exc:
        result = {"kind": kind, "model": MODEL, "facts": [], "groups": [], "mismatches": [], "reason": "internal_error",
                  "pointer": pointer_line(raw, source)}
        if dry_run:
            result.update(status="dry_run", text="")
        else:
            result.update(status="fallback", text=_fallback(raw, NOTES["internal_error"] % type(exc).__name__, source))
        return result


def _run_glue(raw, kind, model_call, dry_run, source, skip):
    result = {"kind": kind, "model": MODEL, "facts": [], "groups": [], "mismatches": [], "reason": None,
              "pointer": pointer_line(raw, source)}

    def fall(reason, note):
        result["text"], result["reason"], result["status"] = _fallback(raw, note, source), reason, "fallback"
        return result

    reason, groups = preflight(raw)
    if reason is None:
        result["groups"] = groups
        result["facts"] = extract_facts("\n".join(group_text(g) for g in groups))
    if dry_run:
        result.update(status="dry_run", reason=reason, text="")
        if reason is None:
            result["prompt"] = build_prompt(kind, groups)
        return result
    if reason is not None:
        return fall(reason, NOTES[reason])
    if skip:
        return fall(*skip)

    model_call = model_call or omp_model_call
    prompt = build_prompt(kind, groups)
    try:
        reply = model_call(prompt)
    except ModelError as exc:
        key = "model_" + exc.reason
        return fall(key if key in NOTES else "model_failed", NOTES.get(key, NOTES["model_failed"]))
    except Exception:
        return fall("model_failed", NOTES["model_failed"])
    if not isinstance(reply, str) or not clean_reply(reply):
        return fall("empty_reply", NOTES["empty_reply"])
    source_text = "\n".join(group_text(g) for g in groups)
    try:
        body = assemble(kind, groups, parse_plan(reply, kind, groups))
    except PlanError as exc:
        result["mismatches"] = [{"code": "plan", "type": exc.code, "value": None}]
        return fall("plan_invalid", PLAN_NOTE % exc.code)
    mismatches = check_output(result["facts"], source_text, body)
    if mismatches:
        result["mismatches"] = mismatches
        return fall("fact_check", _fact_check_note(mismatches))
    result.update(status="formatted", text="%s\n\n---\n%s\n" % (body, result["pointer"]))
    return result


# --------------------------------------------------------------------------- CLI

def _read_input(arg):
    """-> (raw text, source dict). Raises ValueError with a short message for bad input."""
    via = None
    if arg == "-":
        data, label, via = sys.stdin.buffer.read(MAX_READ_BYTES + 1), "stdin", "stdin"
    elif os.path.isfile(arg):
        if os.path.getsize(arg) > MAX_READ_BYTES:
            raise ValueError("input file is larger than %d bytes: %s" % (MAX_READ_BYTES, arg))
        with open(arg, "rb") as f:
            data = f.read(MAX_READ_BYTES + 1)
        label = os.path.realpath(arg)
    elif arg.lstrip().startswith(("{", "[")):
        if len(arg) <= MAX_INPUT_CHARS and json_depth_ok(arg):
            try:
                json.loads(arg)
            except ValueError:
                raise ValueError("--in is neither a file nor valid JSON: %.40s" % arg)
        data, label, via = arg.encode("utf-8"), "inline JSON", "inline JSON"
    else:
        raise ValueError("input file not found: %s" % arg)
    if len(data) > MAX_READ_BYTES:
        raise ValueError("input is larger than %d bytes" % MAX_READ_BYTES)
    try:
        return data.decode("utf-8"), {"label": label, "via": via if via else None}
    except UnicodeDecodeError:
        raise ValueError("input is not UTF-8 text: %s" % label)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="report-glue", description="Lay out a report into a short Vietnamese template with MiniMax-M4 "
                                     "(whole line groups are copied verbatim by code), then fact-check; falls back to the original.")
    parser.add_argument("--in", dest="source", required=True, help="report file, '-' for stdin, or inline JSON")
    parser.add_argument("--kind", required=True, choices=KINDS)
    parser.add_argument("--dry-run", action="store_true", help="print facts, groups and the prompt; do not call the model")
    parser.add_argument("--json", action="store_true", help="print the full result record as JSON")
    args = parser.parse_args(argv)
    try:
        raw, source = _read_input(args.source)
    except (ValueError, OSError) as exc:
        print("report-glue: %s" % exc, file=sys.stderr)
        return 2
    try:
        skip = None
        if source.get("via") and not args.dry_run:
            # stdin / inline originals have no file to point at: keep them under ~/.conductor/glue/<sha256>.txt.
            # If that fails the reader would have nothing to open, so the model is NOT called.
            via = source["via"]
            try:
                source = {"label": save_original(raw), "via": via}
            except Exception as exc:
                reason = getattr(exc, "strerror", None) or type(exc).__name__
                source = {"label": "%s (không lưu được bản gốc: %s)" % (via, reason), "via": None}
                skip = ("original_unsaved", "không lưu được bản gốc (%s), nên không gọi MiniMax; in nguyên văn bản gốc ngay ở trên." % reason)
        result = run_glue(raw, args.kind, dry_run=args.dry_run, source=source, skip=skip)
        out = json.dumps(result, ensure_ascii=False, indent=2) + "\n" if args.dry_run or args.json else result["text"]
    except Exception as exc:  # last resort: still honour the contract (original + one note + pointer)
        out = _fallback(raw, NOTES["internal_error"] % type(exc).__name__, source)
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
