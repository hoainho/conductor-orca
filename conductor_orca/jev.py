"""Thin wrapper around `conductor.py judge` (TypeSafe Jev) with an append-only call log."""
import json
import os
import subprocess
import sys
import time

from conductor_orca import otel

DEFAULT_CONDUCTOR = os.path.expanduser("~/Document/Personal/conductor/scripts/conductor.py")
DEFAULT_LOG = os.path.expanduser("~/.conductor/judge.log")


class JevError(Exception):
    pass


def conductor_path():
    return os.environ.get("CONDUCTOR") or DEFAULT_CONDUCTOR


def log_path():
    return os.environ.get("JEV_LOG") or DEFAULT_LOG


def _confidences(answers):
    out = {}
    for name, a in (answers or {}).items():
        if isinstance(a, dict) and "confidence" in a:
            out[name] = a["confidence"]
    return out


def _append_log(entry):
    path = log_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def ask(questions, state=None, profile=None, item=None, purpose=None, model=None, timeout=None):
    """Run one Jev call, log it, return the parsed answer. Raises JevError (also logged)."""
    questions_json = questions if isinstance(questions, str) else json.dumps(questions)
    cmd = [sys.executable, conductor_path(), "judge", "--questions", questions_json]
    if state is not None:
        cmd += ["--state", state if isinstance(state, str) else json.dumps(state)]
    if model:
        cmd += ["--model", model]
    if timeout:
        cmd += ["--timeout", str(timeout)]
    t0 = time.time()
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "profile": profile, "item": item, "purpose": purpose,
             "questions": json.loads(questions_json) if questions_json.lstrip().startswith("{") else questions_json}
    error = None
    out = None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=(timeout or 10) * 3 + 10)
        if r.returncode != 0:
            error = (r.stderr.strip() or r.stdout.strip() or "conductor judge failed")[:300]
        else:
            try:
                out = json.loads(r.stdout)
            except ValueError:
                error = "unparseable judge output (conductor.py truncates at 4000 chars; ask fewer questions)"
    except (OSError, subprocess.TimeoutExpired) as e:
        error = "judge call failed: %s" % e
    wall = round(time.time() - t0, 2)
    span_end_ns = time.time_ns()
    span_attributes = {
        "conductor.profile": profile,
        "conductor.item": item,
        "conductor.purpose": purpose,
        "conductor.answer_count": len((out or {}).get("answers") or {}),
        "conductor.latency_s": entry.get("latency_s", wall),
    }
    if error:
        entry.update(answers=None, confidence=None, latency_s=wall, tokens=None, error=error)
        _append_log(entry)
        span_attributes.update({"error.type": "JevError", "error.message": error})
        otel.emit_span("conductor.jev", span_attributes, profile=profile,
                       start_ns=span_end_ns - int(wall * 1_000_000_000), end_ns=span_end_ns, status="error")
        raise JevError(error)
    usage = out.get("usage") or {}
    entry.update(answers=out.get("answers"), confidence=_confidences(out.get("answers")),
                 latency_s=out.get("_latency_s", wall),
                 tokens={"input": usage.get("input_tokens"), "output": usage.get("output_tokens")})
    _append_log(entry)
    span_attributes.update({
        "conductor.latency_s": entry["latency_s"],
        "gen_ai.usage.input_tokens": usage.get("input_tokens"),
        "gen_ai.usage.output_tokens": usage.get("output_tokens"),
        "gen_ai.request.model": out.get("model") or model,
    })
    if otel.content_capture_enabled(profile):
        span_attributes["conductor.answers"] = out.get("answers")
        span_attributes["conductor.confidence"] = entry["confidence"]
    otel.emit_span("conductor.jev", span_attributes, profile=profile,
                   start_ns=span_end_ns - int(float(entry["latency_s"]) * 1_000_000_000), end_ns=span_end_ns)
    return out


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="jev-ask", description="Ask Jev (TypeSafe) a typed question; logs to ~/.conductor/judge.log")
    p.add_argument("--questions", required=True, help="JSON object or path to a JSON file (conductor.py judge schema)")
    p.add_argument("--state", help="JSON context for the decision")
    p.add_argument("--profile", help="company profile making the call (logged)")
    p.add_argument("--item", help="work item id (logged)")
    p.add_argument("--purpose", help="why the call is made, e.g. lane, context-score (logged)")
    p.add_argument("--model")
    p.add_argument("--timeout", type=float)
    a = p.parse_args(argv)
    q = a.questions
    if not q.lstrip().startswith("{"):
        try:
            q = open(q).read()
        except OSError as e:
            print("jev-ask: cannot read questions file: %s" % e, file=sys.stderr)
            return 2
    try:
        out = ask(q, a.state, a.profile, a.item, a.purpose, a.model, a.timeout)
    except JevError as e:
        print("jev-ask: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0
