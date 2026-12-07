"""MiniMax-M4 report glue: deterministic fact extraction, a re-format-only model call, and a deterministic fact check.

The model (injectable `model_call(prompt) -> str`) may only re-format; every extracted fact must survive verbatim and the
output may not carry URLs, SHAs, numbers, status words, PR refs, paths or ids that the input does not. Any mismatch,
model failure or quota exhaustion returns the original text unchanged with a one-line note. A pointer to the original is
always appended. No LLM is used for extraction or checking.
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
MAX_INPUT_CHARS = 20000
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


# --------------------------------------------------------------------------- extraction

KNOWN_DIRS = {"bin", "src", "lib", "tests", "test", "docs", "scripts", "config", "conductor_orca", "schemas", "rules",
              "ops", "proposals", "templates", "app", "packages", "policy", "memory", "bots", ".orca", ".omp",
              "node_modules", "dist", "build"}
FILE_EXTS = "py|js|ts|tsx|jsx|json|jsonl|md|yml|yaml|sh|txt|toml|go|rs|html|css|log|csv|lock"
STATUS_WORDS = ("ACCEPT(?:ED)?|SEND\\s+BACK|PASS(?:ED)?|FAIL(?:ED)?|OK|BLOCKED|MERGED|DONE|SUCCEEDED|SUCCESS|ERROR|"
                "REJECTED|APPROVED|PENDING|CLOSED")
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
UNIT_TIGHT = r"%|ms|min(?:s|utes?)?|sec(?:s|onds?)?|hrs?|[smhdKMGTx]|[KMG]i?B"
UNIT_WORD = r"\s(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|tokens?|tests?|files?|lines?|commits?|USD|VND)"

URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
ID_RE = re.compile(r"orca_session_id:%s|%s|\b(?:task|ctx|dispatch|disp|msg|run|wt|item)_[A-Za-z0-9]{4,}\b" % (UUID, UUID))
PR_RE = re.compile(r"(?<![\w/.-])(?:[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*)?#\d+\b")
PATH_RE = re.compile(r"(?<![\w/.:@~-])(?:~/|\.{1,2}/|/)?[\w.@+-]+(?:/[\w.@+-]+)+"
                     r"|(?<![\w/.@-])[\w-]+(?:\.[\w-]+)*\.(?:%s)\b(?![/\w])" % FILE_EXTS)
SHA_RE = re.compile(r"(?<![\w.-])[0-9a-f]{7,40}(?![\w-])")
ITEM_RE = re.compile(r"\bitem\s*(\d+)\b", re.I)
NUMBER_RE = re.compile(r"(?<![\w.])(?:\$\d+(?:[.,]\d+)*|\d+(?:[.,]\d+)*(?:%s|%s))(?![\w])" % (UNIT_TIGHT, UNIT_WORD))
STATUS_RE = re.compile(r"\b(?:%s)\b" % STATUS_WORDS, re.I)
NUM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:[.,]\d+)*")
TRAIL = ".,;:!?)]}>'\""

MASKED_TYPES = ("url", "id", "pr_ref", "path", "sha")


def _blank(text, start, end):
    return text[:start] + " " * (end - start) + text[end:]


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
                value = value.rstrip(strip)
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

    def sha_ok(v):
        return bool(re.search(r"\d", v)) and bool(re.search(r"[a-f]", v))

    take(URL_RE, "url", strip=TRAIL)
    take(ID_RE, "id")
    take(PR_RE, "pr_ref")
    # trailing sentence dots must not become part of a path; trim before the acceptance test
    for m in list(PATH_RE.finditer(masked)):
        value = m.group(0).rstrip(".")
        if value and path_ok(value):
            found.append((m.start(), "path", value))
            masked = _blank(masked, m.start(), m.start() + len(value))
    take(SHA_RE, "sha", accept=sha_ok)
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


def flatten_input(raw):
    """Plain text stays as is. A JSON object/array becomes `key: value` lines so that facts can be read off it."""
    stripped = raw.strip()
    if not stripped.startswith(("{", "[")):
        return raw
    try:
        data = json.loads(stripped)
    except ValueError:
        return raw
    lines = []

    def walk(prefix, value):
        if value is None:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                walk("%s.%s" % (prefix, k) if prefix else str(k), v)
        elif isinstance(value, list):
            for v in value:
                walk(prefix or "item", v)
        elif isinstance(value, bool):
            lines.append("%s: %s" % (prefix, "true" if value else "false"))
        else:
            lines.append("%s: %s" % (prefix or "value", value))

    walk("", data)
    return "\n".join(lines)


# --------------------------------------------------------------------------- fact check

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


# --------------------------------------------------------------------------- prompt

def load_template(kind):
    with open(os.path.join(TEMPLATE_DIR, kind + ".txt"), encoding="utf-8") as f:
        return f.read().strip("\n")


def build_prompt(kind, source_text, facts=None):
    with open(os.path.join(TEMPLATE_DIR, "prompt.txt"), encoding="utf-8") as f:
        prompt = f.read()
    fact_lines = "\n".join("- %s: %s" % (x["type"], x["value"]) for x in (facts or [])) or "(không có)"
    parts = {"{template}": load_template(kind), "{facts}": fact_lines, "{text}": source_text}
    return re.sub(r"\{template\}|\{facts\}|\{text\}", lambda m: parts[m.group(0)], prompt).rstrip("\n") + "\n"


# --------------------------------------------------------------------------- model

def _text_of(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _assistant_messages(event):
    if not isinstance(event, dict):
        return
    candidates = [event.get("message")] + list(event.get("messages") or []) + [event]
    for m in candidates:
        if isinstance(m, dict) and m.get("role") == "assistant":
            yield m


def parse_omp_json(stdout):
    """Last assistant text from `omp --mode json` JSON lines. Raises ModelError if there is none or the run errored."""
    text, error = "", ""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        for m in _assistant_messages(event):
            if m.get("stopReason") == "error" or m.get("errorMessage"):
                error = str(m.get("errorMessage") or m.get("stopReason"))
            t = _text_of(m)
            if t.strip():
                text, error = t, ""
    if error:
        raise ModelError("quota" if QUOTA_RE.search(error) else "failed", error[:200])
    if not text.strip():
        raise ModelError("failed", "no assistant text in omp json output")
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
        raise ModelError("quota" if QUOTA_RE.search(blob) else "failed", "omp exit %d: %s" % (proc.returncode, blob.strip()[:200]))
    return parse_omp_json(proc.stdout)


# --------------------------------------------------------------------------- orchestration

def clean_reply(reply):
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.S | re.I).strip()
    fenced = re.match(r"^```[\w-]*\n(.*?)\n?```$", text, re.S)
    return (fenced.group(1) if fenced else text).strip()


def pointer_line(raw, source):
    data = raw.encode("utf-8")
    return "Bản gốc: %s (sha256 %s, %d bytes)" % (source.get("label", "stdin"), hashlib.sha256(data).hexdigest()[:12], len(data))


NOTES = {
    "model_quota": "MiniMax hết quota hoặc bị giới hạn (quota/429), nên giữ nguyên bản gốc ở trên.",
    "model_timeout": "MiniMax không trả lời kịp, nên giữ nguyên bản gốc ở trên.",
    "model_failed": "gọi MiniMax thất bại, nên giữ nguyên bản gốc ở trên.",
    "empty_reply": "MiniMax trả về rỗng, nên giữ nguyên bản gốc ở trên.",
    "input_empty": "đầu vào rỗng, không gọi MiniMax.",
    "input_too_long": "đầu vào dài hơn %d ký tự, không gọi MiniMax, giữ nguyên bản gốc ở trên." % MAX_INPUT_CHARS,
}


def _fact_check_note(mismatches):
    parts = []
    for code, label in (("missing", "thiếu"), ("invented", "thừa"), ("empty", "rỗng"), ("too_long", "quá dài")):
        items = [m for m in mismatches if m["code"] == code]
        if items:
            types = sorted({m["type"] or code for m in items})
            parts.append("%s %d (%s)" % (label, len(items), ", ".join(types)))
    return "bản trình bày lại bị loại vì lệch dữ kiện: %s; giữ nguyên bản gốc ở trên." % "; ".join(parts)


def _fallback(raw, reason, note, source):
    text = raw if raw.endswith("\n") or not raw else raw + "\n"
    return text + "---\nLưu ý: %s\n%s\n" % (note, pointer_line(raw, source)), reason


def run_glue(raw, kind, model_call=None, dry_run=False, source=None):
    if kind not in KINDS:
        raise ValueError("kind must be one of %s" % ", ".join(KINDS))
    source = source or {"label": "stdin"}
    source_text = flatten_input(raw)
    facts = extract_facts(source_text)
    result = {"kind": kind, "model": MODEL, "facts": facts, "mismatches": [], "reason": None,
              "pointer": pointer_line(raw, source)}
    if dry_run:
        result.update(status="dry_run", prompt=build_prompt(kind, source_text, facts), text="")
        return result

    def fall(reason, note):
        result["text"], result["reason"] = _fallback(raw, reason, note, source)
        result["status"] = "fallback"
        return result

    if not raw.strip():
        return fall("input_empty", NOTES["input_empty"])
    if len(source_text) > MAX_INPUT_CHARS:
        return fall("input_too_long", NOTES["input_too_long"])
    model_call = model_call or omp_model_call
    try:
        reply = model_call(build_prompt(kind, source_text, facts))
    except ModelError as exc:
        return fall("model_" + exc.reason, NOTES["model_" + exc.reason] if "model_" + exc.reason in NOTES else NOTES["model_failed"])
    except Exception:
        return fall("model_failed", NOTES["model_failed"])
    if not isinstance(reply, str):
        return fall("empty_reply", NOTES["empty_reply"])
    body = clean_reply(reply)
    if not body:
        return fall("empty_reply", NOTES["empty_reply"])
    mismatches = check_output(facts, source_text, body)
    if mismatches:
        result["mismatches"] = mismatches
        return fall("fact_check", _fact_check_note(mismatches))
    result.update(status="formatted", text="%s\n\n---\n%s\n" % (body, result["pointer"]))
    return result


# --------------------------------------------------------------------------- CLI

def _read_input(arg):
    """-> (raw text, source dict). Raises ValueError with a short message for bad input."""
    if arg == "-":
        data, label = sys.stdin.buffer.read(), "stdin"
    elif os.path.isfile(arg):
        with open(arg, "rb") as f:
            data = f.read()
        label = os.path.realpath(arg)
    elif arg.lstrip().startswith(("{", "[")):
        try:
            json.loads(arg)
        except ValueError:
            raise ValueError("--in is neither a file nor valid JSON: %.40s" % arg)
        data, label = arg.encode("utf-8"), "inline JSON"
    else:
        raise ValueError("input file not found: %s" % arg)
    try:
        return data.decode("utf-8"), {"label": label}
    except UnicodeDecodeError:
        raise ValueError("input is not UTF-8 text: %s" % label)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="report-glue", description="Re-format a report into a short Vietnamese template with MiniMax-M4, "
                                     "then fact-check it deterministically; falls back to the original.")
    parser.add_argument("--in", dest="source", required=True, help="report file, '-' for stdin, or inline JSON")
    parser.add_argument("--kind", required=True, choices=KINDS)
    parser.add_argument("--dry-run", action="store_true", help="print facts and the prompt; do not call the model")
    parser.add_argument("--json", action="store_true", help="print the full result record as JSON")
    args = parser.parse_args(argv)
    try:
        raw, source = _read_input(args.source)
    except (ValueError, OSError) as exc:
        print("report-glue: %s" % exc, file=sys.stderr)
        return 2
    result = run_glue(raw, args.kind, dry_run=args.dry_run, source=source)
    if args.dry_run or args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(result["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
