"""MiniMax-M4 report glue: the model only chooses layout; code copies every clause verbatim and checks the result.

Design (owner rule 2026-12-07, review round 1):
  1. `split_clauses` cuts the source into verbatim slices (one entity + status + negation + number stays in one slice).
  2. M4 (injectable `model_call(prompt) -> str`) returns a JSON plan: which clause ids go in which template section, in
     what order, plus an optional connector sentence that carries no fact, number, status word or negation.
  3. `assemble` pastes the clause text byte-for-byte. A plan that drops a fact-bearing clause, duplicates one, invents
     an id, or has a connector with a fact is rejected. Any rejection, model failure, quota exhaustion, size/depth
     problem returns the original text unchanged with a one-line note. A pointer to the original is always appended.
No LLM is used for extraction, assembly or checking.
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
MAX_CLAUSES = 150
MAX_LEAD_CHARS = 160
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
UNIT_TIGHT = r"%|ms|min(?:s|utes?)?|sec(?:s|onds?)?|hrs?|[smhdKMGTx]|[KMG]i?B"
UNIT_WORD = (r"\s(?:%|ms|[KMG]i?B|seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|tokens?|tests?|files?|lines?|"
             r"commits?|USD|VND)")

URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
ID_RE = re.compile(r"orca_session_id:%s|%s|\b(?:task|ctx|dispatch|disp|msg|run|wt|item)_[A-Za-z0-9]{4,}\b" % (UUID, UUID))
ID_KV_RE = re.compile(r"^[ \t]*[\w.\[\]-]*?(?:\b(?:id|ID)|_(?:id|ID)|(?<=[a-z])Id)[ \t]*[:=][ \t]*[\"']?([\w:.-]{3,})", re.M)
PR_RE = re.compile(r"(?<![\w/.-])(?:[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)?#\d+\b")
PATH_RE = re.compile(r"(?<![\w/.~-])(?:~/|\.{1,2}/|/)?[\w.@+-]+(?:/[\w.@+-]+)+"
                     r"|(?<![\w/.~:-])/(?:%s)(?![\w/.-])"
                     r"|(?<![\w/.@-])[\w-]+(?:\.[\w-]+)*\.(?:%s)\b(?![/\w])" % (ABS_ROOTS, FILE_EXTS))
SHA_RE = re.compile(r"(?<![\w.-])[0-9a-fA-F]{7,40}(?![\w-])")
ITEM_RE = re.compile(r"\bitem[ \t]*[:=#]?[ \t]*(\d+)\b", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])(?:\$\d+(?:[.,]\d+)*|%s?\d+(?:[.,]\d+)*(?:%s|%s))(?![\w])" % (SIGN, UNIT_TIGHT, UNIT_WORD))
STATUS_RE = re.compile(r"\b(?:%s)\b" % STATUS_WORDS, re.I)
NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*")
NEG_RE = re.compile(r"(?<!\w)(?:not|no|never|none|nor|neither|cannot|without|không|chưa|chẳng|chả|đừng|chớ|"
                    r"thiếu|trừ)(?!\w)|n['’]t\b", re.I)
JUDGE_RE = re.compile(r"(?<!\w)(?:thành công|thất bại|hoàn thành|hoàn tất|xong|lỗi|hỏng|duyệt|"
                      r"từ chối|chấp nhận|chặn|ổn|tốt|đạt|rớt|trượt|đỗ|sai|đúng|"
                      r"hết quota|gộp)(?!\w)", re.I)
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
        return first in KNOWN_DIRS or bool(re.search(r"\.[A-Za-z][A-Za-z0-9]{0,4}$", v))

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


def flatten_input(raw):
    """Plain text stays as is. A JSON object/array becomes `key: value` lines (literal number text kept)."""
    stripped = raw.strip()
    if not stripped.startswith(("{", "[")):
        return raw
    try:
        data = json.loads(stripped, parse_float=str, parse_int=str, parse_constant=str, object_pairs_hook=_Pairs)
    except (ValueError, RecursionError):
        return raw
    lines = []

    def walk(prefix, value):
        if isinstance(value, _Pairs):
            for k, v in value:
                walk("%s.%s" % (prefix, k) if prefix else str(k), v)
        elif isinstance(value, list):
            for v in value:
                walk(prefix or "item", v)
        elif value is None:
            lines.append("%s: null" % (prefix or "value"))
        elif isinstance(value, bool):
            lines.append("%s: %s" % (prefix or "value", "true" if value else "false"))
        else:
            lines.append("%s: %s" % (prefix or "value", str(value).replace("\n", " ").replace("\r", " ")))

    walk("", data)
    return "\n".join(lines)


# --------------------------------------------------------------------------- clauses

MARKER_RE = re.compile(r"[ \t]*(?:(?:[-*•][ \t]+|#{1,6}[ \t]+|>[ \t]?)[ \t]*)*")
SEMI_RE = re.compile(r";(?:\s+|$)")
SENT_RE = re.compile(r"(?<=[.!?])[ \t]+")


def _cuts(body, regex, accept=None):
    out, last = [], 0
    for m in regex.finditer(body):
        if accept and not accept(body, m):
            continue
        out.append((last, m.start() if regex is SEMI_RE else m.start()))
        last = m.end()
    out.append((last, len(body)))
    return out


def _next_is_sentence_start(body, m):
    nxt = body[m.end():m.end() + 1]
    return bool(nxt) and (nxt.isupper() or nxt in "#\"'([")


def is_required(text):
    """A clause that carries any fact, digit, status word or negation must reach the output."""
    return bool(extract_facts(text) or re.search(r"\d", text) or NEG_RE.search(text))


def split_clauses(text):
    """[{id, text, start, end, required}]; every `text` is exactly source[start:end]."""
    clauses = []
    pos = 0
    for line in text.split("\n"):
        line_start = pos
        pos += len(line) + 1
        marker = MARKER_RE.match(line)
        offset = marker.end()
        body = line[offset:]
        for s0, e0 in _cuts(body, SEMI_RE):
            seg = body[s0:e0]
            for s1, e1 in _cuts(seg, SENT_RE, _next_is_sentence_start):
                piece = seg[s1:e1]
                lead = len(piece) - len(piece.lstrip())
                piece = piece.strip()
                if not piece:
                    continue
                start = line_start + offset + s0 + s1 + lead
                clauses.append({"id": "C%d" % (len(clauses) + 1), "text": piece, "start": start, "end": start + len(piece),
                                "required": is_required(piece)})
    for c in clauses:
        assert text[c["start"]:c["end"]] == c["text"], "clause is not a verbatim slice"
    return clauses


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


def load_template(kind):
    t = _template(kind)
    return "\n".join([t["title"]] + ["- %s (%s): %s" % (s["id"], s["label"], s["hint"]) for s in t["sections"]])


def build_prompt(kind, clauses):
    with open(os.path.join(TEMPLATE_DIR, "prompt.txt"), encoding="utf-8") as f:
        prompt = f.read()
    listing = "\n".join("%s%s: %s" % (c["id"], " [F]" if c["required"] else "", c["text"]) for c in clauses) or "(không có)"
    parts = {"{template}": load_template(kind), "{clauses}": listing}
    return re.sub(r"\{template\}|\{clauses\}", lambda m: parts[m.group(0)], prompt).rstrip("\n") + "\n"


def clean_reply(reply):
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.S | re.I).strip()
    fenced = re.match(r"^```[\w-]*\n(.*?)\n?```$", text, re.S)
    return (fenced.group(1) if fenced else text).strip()


def lead_ok(lead):
    if not isinstance(lead, str) or len(lead) > MAX_LEAD_CHARS:
        return False
    if re.search(r"[\n\r<>{}\[\]`]|\d", lead):
        return False
    return not (extract_facts(lead) or NEG_RE.search(lead) or JUDGE_RE.search(lead))


def parse_plan(reply, kind, clauses):
    """-> [{id, lead, items}] validated against the template and the clause list. Raises PlanError(code)."""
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
    by_id = {c["id"]: c for c in clauses}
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
                raise PlanError("unknown_clause")
            if item in used:
                raise PlanError("duplicate_clause")
            used.add(item)
        lead = sec.get("lead", "")
        if lead and not lead_ok(lead):
            raise PlanError("bad_lead")
        plan.append({"id": sec["id"], "lead": lead, "items": list(sec["items"])})
    if any(c["required"] and c["id"] not in used for c in clauses):
        raise PlanError("missing_clause")
    return plan


def assemble(kind, clauses, plan, source_text=None):
    """Paste clause text byte-for-byte under the template's fixed headings. Raises PlanError('not_verbatim')."""
    t = _template(kind)
    by_id = {c["id"]: c for c in clauses}
    chosen = {p["id"]: p for p in plan}
    out = [t["title"]]
    used = []
    for s in t["sections"]:
        out += ["", "%s:" % s["label"]]
        p = chosen.get(s["id"])
        if p and p["lead"]:
            out.append(p["lead"])
        items = p["items"] if p else []
        for cid in items:
            out.append("- " + by_id[cid]["text"])
            used.append(by_id[cid])
        if not items and not (p and p["lead"]):
            out.append("(không có)")
    body = "\n".join(out)
    lines = set(body.split("\n"))
    for c in used:
        if "- " + c["text"] not in lines or (source_text is not None and source_text[c["start"]:c["end"]] != c["text"]):
            raise PlanError("not_verbatim")
    return body


# --------------------------------------------------------------------------- model

def _error_reason(blob):
    return "quota" if QUOTA_RE.search(blob) else "failed"


def parse_omp_json(stdout):
    """Text of the final assistant message of an `omp --mode json` run, only if the whole run was a clean M4 success.

    Required: every line is JSON; each assistant message is minimax-code/MiniMax-M4 with stopReason "stop" and no error;
    an `agent_end` event closes the stream (isTerminal not false). Anything else raises ModelError.
    """
    assistants, ended = [], False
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
        if event.get("type") == "agent_end":
            if event.get("isTerminal") is False:
                raise ModelError("failed", "agent_end is not terminal")
            ended = True
        message = event.get("message")
        if event.get("type") == "message_end" and isinstance(message, dict) and message.get("role") == "assistant":
            assistants.append(message)
    for m in assistants:
        if m.get("provider") != MODEL_PROVIDER or m.get("model") != MODEL_NAME:
            raise ModelError("failed", "reply came from %s/%s, not %s/%s" % (m.get("provider"), m.get("model"), MODEL_PROVIDER, MODEL_NAME))
        err = str(m.get("errorMessage") or "")
        if err or m.get("stopReason") == "error":
            raise ModelError(_error_reason(err or "error"), (err or "stopReason error")[:200])
        if m.get("stopReason") != "stop":
            raise ModelError("failed", "stopReason %r" % (m.get("stopReason"),))
    if not assistants:
        raise ModelError("failed", "no assistant message in omp json output")
    if not ended:
        raise ModelError("failed", "stream ended without agent_end")
    content = assistants[-1].get("content")
    text = content if isinstance(content, str) else "".join(
        b.get("text", "") for b in (content or []) if isinstance(b, dict) and b.get("type") == "text")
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
    "too_many_clauses": "đầu vào có hơn %d mệnh đề, không gọi MiniMax, giữ nguyên bản gốc ở trên." % MAX_CLAUSES,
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
    """(reason, source_text) with reason None when the input may be parsed. Size and depth are checked BEFORE parsing."""
    if not raw.strip():
        return "input_empty", None
    if len(raw) > MAX_INPUT_CHARS:
        return "input_too_long", None
    if raw.lstrip().startswith(("{", "[")) and not json_depth_ok(raw):
        return "input_too_deep", None
    return None, flatten_input(raw)


def run_glue(raw, kind, model_call=None, dry_run=False, source=None):
    if kind not in KINDS:
        raise ValueError("kind must be one of %s" % ", ".join(KINDS))
    source = source or {"label": "stdin"}
    result = {"kind": kind, "model": MODEL, "facts": [], "clauses": [], "mismatches": [], "reason": None,
              "pointer": pointer_line(raw, source)}

    def fall(reason, note):
        result["text"], result["reason"], result["status"] = _fallback(raw, note, source), reason, "fallback"
        return result

    reason, source_text = preflight(raw)
    clauses = split_clauses(source_text) if reason is None else []
    if reason is None and len(clauses) > MAX_CLAUSES:
        reason = "too_many_clauses"
    if reason is None:
        result["clauses"] = clauses
        result["facts"] = extract_facts("\n".join(c["text"] for c in clauses))
    if dry_run:
        result.update(status="dry_run", reason=reason, text="")
        if reason is None:
            result["prompt"] = build_prompt(kind, clauses)
        return result
    if reason is not None:
        return fall(reason, NOTES[reason])

    model_call = model_call or omp_model_call
    try:
        reply = model_call(build_prompt(kind, clauses))
    except ModelError as exc:
        key = "model_" + exc.reason
        return fall(key if key in NOTES else "model_failed", NOTES.get(key, NOTES["model_failed"]))
    except Exception:
        return fall("model_failed", NOTES["model_failed"])
    if not isinstance(reply, str) or not clean_reply(reply):
        return fall("empty_reply", NOTES["empty_reply"])
    try:
        body = assemble(kind, clauses, parse_plan(reply, kind, clauses), source_text)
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
                                     "(clauses are copied verbatim by code), then fact-check; falls back to the original.")
    parser.add_argument("--in", dest="source", required=True, help="report file, '-' for stdin, or inline JSON")
    parser.add_argument("--kind", required=True, choices=KINDS)
    parser.add_argument("--dry-run", action="store_true", help="print facts, clauses and the prompt; do not call the model")
    parser.add_argument("--json", action="store_true", help="print the full result record as JSON")
    args = parser.parse_args(argv)
    try:
        raw, source = _read_input(args.source)
    except (ValueError, OSError) as exc:
        print("report-glue: %s" % exc, file=sys.stderr)
        return 2
    if source.get("via") and not args.dry_run:
        # stdin / inline originals have no file to point at: keep them under ~/.conductor/glue/<sha256>.txt
        try:
            source = {"label": save_original(raw), "via": source["via"]}
        except OSError as exc:
            source = {"label": "%s (không lưu được bản gốc: %s)" % (source["via"], exc.strerror or type(exc).__name__), "via": None}
    result = run_glue(raw, args.kind, dry_run=args.dry_run, source=source)
    if args.dry_run or args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(result["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
