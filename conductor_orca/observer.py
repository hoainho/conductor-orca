"""Run-level observer for OMP and Claude Code. No prompt or output bodies leave the host."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import urllib.parse
import uuid

from . import common, devin, ledger, ledger_span, otel, quota, session_inventory

DEFAULT_SEEN = Path.home() / ".conductor/observer-seen.jsonl"
OMP_CONFIG = Path(__file__).resolve().parents[1] / "ops/observability/omp-telemetry-on.yml"
PHOENIX = "http://127.0.0.1:6006/v1/"
DAY_NS = 86_400_000_000_000
DEVIN_POLL_SECONDS = 30
TOKEN = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}"
MODEL = r"@?[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,63}"
COUNTS = {
    "omp": {"input": "input", "output": "output", "cache_read": "cacheRead", "cache_write": "cacheWrite"},
    "claude": {"input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_input_tokens",
               "cache_write": "cache_creation_input_tokens"},
}


def _seen_path():
    return Path(os.environ.get("CONDUCTOR_OBSERVER_SEEN") or DEFAULT_SEEN)


def _records(path):
    try:
        with open(path, encoding="utf-8") as handle:
            yield from ledger.jsonl_records(handle)
    except FileNotFoundError:
        pass


def _shaped(value, shape=TOKEN):
    return value if isinstance(value, str) and re.fullmatch(shape, value) else None


def _usage_rows(harness, path, account):
    claude = harness == "claude"
    requests = {}
    for row in _records(path):
        if row.get("type") != ("assistant" if claude else "message"):
            continue
        message = row.get("message")
        if not isinstance(message, dict) or (not claude and message.get("role") != "assistant"):
            continue
        model = _shaped(message.get("model"), MODEL)
        if not model:
            continue
        provider = "anthropic" if claude else _shaped(message.get("provider"), r"[a-z][a-z0-9_.-]{0,31}")
        slot = message.get("credentialId")
        route = model, provider or "", str(slot) if type(slot) is int and slot >= 0 and not claude else account
        weekly_error = (provider == "devin" and message.get("stopReason") == "error"
                        and devin.is_weekly_error(message.get("errorMessage")))
        usage = message.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        if claude and isinstance(message.get("id"), str):
            # Claude writes several content fragments of the same response; use its last usage.
            requests[message["id"]] = route, usage, None
        else:
            yield route, usage, {"reason": devin.WEEKLY_EXHAUSTED, **(
                {"credential_id": slot} if devin.credential_id(slot) is not None else {})} if weekly_error else None
    yield from requests.values()


def usage_summary(harness, transcripts, account):
    totals = Counter()
    last = ("", "", None)
    switches = 0
    signal = None
    for path in transcripts:
        for route, usage, signal in _usage_rows(harness, path, account):
            if last[0] and route != last:
                switches += 1
            last = route
            for public, key in COUNTS[harness].items():
                value = usage.get(key)
                if type(value) is int and 0 <= value < (1 << 53):
                    totals[public] += value
    return dict(model_actual=last[0], provider=last[1], account=last[2],
                tokens=dict(totals) or None, route_switches=switches, **(signal or {}))


def _option(command, option):
    for i, arg in enumerate(command[:-1]):
        if arg == "--":
            break
        if arg == option and i + 1 < len(command):
            return command[i + 1]
        if arg.startswith(option + "="):
            return arg.split("=", 1)[1]
    return None


def _session_roots(env):
    return {"omp": Path(env.get("PI_CODING_AGENT_DIR") or Path.home() / ".omp/agent") / "sessions",
            "claude": Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"}


def _transcripts(harness, command, env, run_id):
    if harness == "omp":
        override = _option(command, "--session-dir")
        if override:
            return Path(override).glob("*" + run_id + ".jsonl")
    suffix = "*" + run_id if harness == "omp" else run_id
    return _session_roots(env)[harness].glob("*/" + suffix + ".jsonl")


def _child_env(run, env):
    env = dict(env)
    for key in ("OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
                "OTEL_EXPORTER_OTLP_CERTIFICATE", "OTEL_EXPORTER_OTLP_TRACES_CERTIFICATE"):
        env.pop(key, None)
    env.update(
        OTEL_SDK_DISABLED="false", OTEL_TRACES_EXPORTER="otlp", OTEL_LOGS_EXPORTER="none", OTEL_METRICS_EXPORTER="none",
        OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf", OTEL_EXPORTER_OTLP_TRACES_PROTOCOL="http/protobuf",
        OTEL_EXPORTER_OTLP_ENDPOINT=otel.DEFAULT_ENDPOINT.removesuffix("/v1/traces"),
        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=otel.DEFAULT_ENDPOINT,
        OTEL_RESOURCE_ATTRIBUTES=(f"conductor.profile={run['company']},conductor.bot={run['bot']},"
                                  f"conductor.run_id={run['run_id']}"),
        CONDUCTOR_PROFILE=run["company"], CONDUCTOR_OBSERVER_RUN_ID=run["run_id"],
    )
    for key in ("NO_PROXY", "no_proxy"):
        env[key] = ",".join(filter(None, (env.get(key), "127.0.0.1", "::1")))
    if run["harness"] == "claude":
        env.update(CLAUDE_CODE_ENABLE_TELEMETRY="1", CLAUDE_CODE_ENHANCED_TELEMETRY_BETA="1",
                   OTEL_LOG_USER_PROMPTS="0", OTEL_LOG_TOOL_DETAILS="0", OTEL_LOG_TOOL_CONTENT="0",
                   OTEL_LOG_ASSISTANT_RESPONSES="0")
    return env


def _execute(command, env, check=None):
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    with subprocess.Popen(command, env=env) as child:
        def forward(signum, frame):
            child.send_signal(signum)

        previous = {sig: signal.signal(sig, forward) for sig in signals}
        try:
            while True:
                try:
                    return child.wait(timeout=DEVIN_POLL_SECONDS if check is not None else None), None
                except subprocess.TimeoutExpired:
                    stopped = check()
                    if stopped is None:
                        continue
                    # Stop requesting work immediately. Orca still has to prove its dispatch and helpers exited.
                    child.terminate()
                    try:
                        return child.wait(timeout=5), stopped
                    except subprocess.TimeoutExpired:
                        child.kill()
                        return child.wait(), stopped
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def _poll_devin(transcripts):
    """Use only the newest message of this exact observer-run UUID, never the preferred gate credential."""
    try:
        last = None
        for path in transcripts:
            for last in _usage_rows("omp", path, None):
                pass
        if last is None:
            return None
        (_, provider, account), _, signal = last
        if provider != "devin" or not isinstance(account, str):
            return None
        credential = devin.credential_id(int(account))
        if credential is None:
            return None
        if signal or quota.observe_devin_stops(quota.read_live_usage("devin"), credential):
            return credential
    except (OSError, ValueError, quota.UsageError) as exc:
        print(f"observer-run: Devin quota sample unavailable: {type(exc).__name__}", file=sys.stderr)
    return None


def _iso(ns):
    seconds, remainder = divmod(ns, 1_000_000_000)
    return datetime.fromtimestamp(seconds, timezone.utc).replace(microsecond=remainder // 1000).isoformat()


def _parse_token(text):
    if not _shaped(text):
        raise argparse.ArgumentTypeError("expected one metadata token (max 64 characters)")
    return text


def _positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def run_main(argv=None):
    parser = argparse.ArgumentParser(prog="observer-run", description="Trace and ledger one fresh harness attempt")
    for key in ("bot", "item", "task", "role"):
        parser.add_argument("--" + key, required=True, type=_parse_token)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--model-requested", required=True)
    for key in ("dispatch", "account", "retry-of"):
        parser.add_argument("--" + key, type=_parse_token)
    parser.add_argument("--virtual-day", type=_positive)
    parser.add_argument("--attempt", type=_positive, default=1)
    parser.add_argument("--harness", choices=tuple(COUNTS), required=True)
    parser.add_argument("--run-id", type=uuid.UUID, default=None)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not _shaped(args.profile, r"[a-z0-9][a-z0-9-]{0,31}") or not _shaped(args.model_requested, MODEL):
        parser.error("expected a command, a lowercase profile, and a model selector")
    if not _shaped(args.role, r"[a-z][a-z_-]{0,31}"):
        parser.error("expected a lowercase role")
    # A fresh ID binds the exact transcript to the run. Resuming an old transcript would mix attempts.
    flags = set()
    for arg in command[1:]:
        if arg == "--":
            break
        flags.add(arg.split("=", 1)[0])
    if flags & {"--session-id", "--continue", "-c", "--resume", "-r", "--restore", "--no-session", "--no-session-persistence"}:
        parser.error("observer-run owns the new session ID and requires session persistence")
    run_id = str(args.run_id or uuid.uuid4())
    start_ns = time.time_ns()
    start_monotonic_ns = time.monotonic_ns()
    start = dict(run_id=run_id, bot=args.bot, company=args.profile, start_ns=start_ns)
    try:
        ledger.append_once(_seen_path(), start)
    except ledger.DuplicateRunError as error:
        parser.error(str(error))
    except OSError as error:
        print(f"observer-run: cannot write run journal: {error}", file=sys.stderr)
        return 2
    env = _child_env(dict(start, harness=args.harness), os.environ)
    options = ["--session-id", run_id]
    if args.harness == "omp":
        options += ["--config", str(OMP_CONFIG)]
    check = None
    if args.harness == "omp" and args.model_requested.startswith("devin/"):
        def check():
            return _poll_devin(_transcripts(args.harness, command, env, run_id))
    try:
        code, stopped = _execute([command[0], *options, *command[1:]], env, check)
    except OSError as error:
        print(f"observer-run: could not launch {args.harness}: {error.strerror}", file=sys.stderr)
        code, stopped = 127, None
    duration_ns = time.monotonic_ns() - start_monotonic_ns
    end_ns = start_ns + duration_ns
    transcripts = _transcripts(args.harness, command, env, run_id)
    try:
        summary = usage_summary(args.harness, transcripts, args.account)
    except (OSError, UnicodeError) as error:
        print(f"observer-run: cannot read transcript metadata: {type(error).__name__}", file=sys.stderr)
        summary = usage_summary(args.harness, (), None)
    if stopped is not None:
        summary.update(reason=devin.SEAT_STOPPED, credential_id=stopped, provider="devin")
    status = ("quota" if summary.get("reason") in (devin.WEEKLY_EXHAUSTED, devin.SEAT_STOPPED) else
              "aborted" if code < 0 else "failed" if code else "succeeded")
    row = dict(start, ts=_iso(end_ns), end_ns=end_ns, duration_s=duration_ns / 1e9,
               harness=args.harness, task=args.task, item=args.item, role=args.role,
               dispatch=args.dispatch, attempt=args.attempt, model_requested=args.model_requested,
               retry_of=args.retry_of, virtual_day=args.virtual_day, exit=code, run_status=status,
               outcome={"aborted": "abandoned", "failed": "failed", "succeeded": "pending", "quota": "pending"}[status],
               **summary)
    try:
        row = ledger.append_record(row)
    except (OSError, ValueError, ledger.LedgerError, SystemExit) as error:
        print(f"observer-run: cannot append run ledger: {error}", file=sys.stderr)
        return (128 - code if code < 0 else code) or 2
    if not ledger_span.emit_run(row):
        print("observer-run: OTLP send failed; run is in the ledger for replay", file=sys.stderr)
    return 128 - code if code < 0 else code


def _journal(path):
    runs = {}
    for row in _records(path):
        rid, ts, bot = row.get("run_id"), row.get("start_ns"), row.get("bot")
        if isinstance(rid, str) and isinstance(bot, str) and type(ts) is int:
            runs[rid] = (bot, ts)
    return runs


def _ledgered(path):
    return {row["run_id"] for row in _records(path)
            if isinstance(row.get("run_id"), str) and ledger.event_type(row) == "run"}


def coverage(seen_path, ledger_path, traced, start_ns, end_ns, sessions=None, native_traced=frozenset()):
    journal = _journal(seen_path)
    ledgered = _ledgered(ledger_path)
    result = {}

    def count(rid, bot, unwrapped=False):
        counts = result.setdefault(bot, dict(seen=0, traced=0, ledgered=0, native_traced=0, unwrapped_sessions=0))
        counts["seen"] += 1
        counts["traced"] += rid in traced
        counts["ledgered"] += rid in ledgered
        counts["native_traced"] += rid in native_traced
        counts["unwrapped_sessions"] += unwrapped

    bot_names = {}
    for rid, (bot, ts) in journal.items():
        bot_names[bot.casefold()] = bot
        if start_ns <= ts < end_ns:
            count(rid, bot)
    for rid, session in (sessions or {}).items():
        if rid not in journal:
            count(rid, bot_names.get(session.bot.casefold(), session.bot), unwrapped=True)
    return result


def _phoenix_pages(path, params):
    params = dict(params)
    while True:
        url = PHOENIX + path + "?" + urllib.parse.urlencode(params)
        with otel._OPENER.open(url, timeout=5) as response:
            data = json.load(response)
        yield from data["data"]
        cursor = data.get("next_cursor")
        if not cursor:
            break
        if cursor == params.get("cursor"):
            raise ValueError("Phoenix cursor did not advance")
        params["cursor"] = cursor


def _phoenix_traces(start_ns, end_ns):
    matched = set()
    native = set()
    other = set()
    for project in _phoenix_pages("projects", {"limit": 100}):
        if not project["name"].startswith("conductor-"):
            continue
        key = urllib.parse.quote(project["id"], safe="")
        for span in _phoenix_pages(f"projects/{key}/spans", {"limit": 1000, "start_time": _iso(start_ns),
                                                              "end_time": _iso(end_ns)}):
            if span["name"] != "conductor.ledger":
                rid = span["attributes"].get("conductor.run_id")
                if isinstance(rid, str):
                    native.add(rid)
                continue
            rid = span["attributes"].get("conductor.ledger.id")
            trace = span["context"]["trace_id"]
            if isinstance(rid, str) and ledger_span.run_fingerprint(rid)[:32] == trace:
                matched.add(rid)
            else:
                other.add(trace)
    return matched, native, len(other)


def _bot_root(value):
    bot, separator, path = value.partition("=")
    if not separator or not _shaped(bot) or not Path(path).is_absolute():
        raise argparse.ArgumentTypeError("expected BOT=/absolute/working/directory")
    return Path(path), bot


def _inventory_parser(name, description):
    parser = argparse.ArgumentParser(prog=name, description=description)
    parser.add_argument("--seen", type=Path, default=_seen_path())
    parser.add_argument("--ledger", type=Path, default=Path(common.ledger_path()))
    roots = _session_roots(os.environ)
    parser.add_argument("--omp-sessions", type=Path, default=roots["omp"])
    parser.add_argument("--claude-projects", type=Path, default=roots["claude"])
    parser.add_argument("--bot-root", action="append", type=_bot_root, default=[], metavar="BOT=DIR")
    return parser


def _dispatch_roots(path):
    roots = {}
    for row in _records(path):
        if row.get("dispatch_event") not in ("dispatch", "handoff") or ledger.event_type(row) != "update":
            continue
        value = row.get("worktree_path")
        if not isinstance(value, str) or not Path(value).is_absolute():
            continue
        worktree = Path(value)
        # An existing placement or another creation at the same path makes the
        # directory ambiguous; the ledger is not evidence about individual runs.
        if row.get("worktree_created") is True and worktree not in roots:
            roots[worktree] = _shaped(row.get("bot")) or "unknown"
        else:
            roots[worktree] = "unknown"
    return roots


def _discover(args, start, end):
    bot_roots = _dispatch_roots(args.ledger)
    bot_roots.update(args.bot_root)
    return session_inventory.discover({"omp": args.omp_sessions, "claude": args.claude_projects},
                                      bot_roots, start, end)


def _devin_warnings(now):
    inventory, history = devin.read_metadata(history_at=now)
    # An observer without a live credential-to-seat binding may only use legacy credential-keyed history.
    weeks = {cid: history[cid] for cid in inventory if cid in history}
    state = quota.load_state(quota.default_state_path()) or {}
    for cid, week in devin.observed_weeks(state.get("devin_weekly") or [], now).items():
        if cid not in weeks or week.at >= weeks[cid].at:
            weeks[cid] = week
    reserve = quota.load_rules()["pacing"]["reserve"]
    return devin.stale_ids(inventory, weeks, now, reserve)


def check_main(argv=None):
    args = _inventory_parser("observer-check", "Read-only 24-hour run coverage").parse_args(argv)
    end = time.time_ns()
    start = end - DAY_NS
    try:
        sessions = _discover(args, start, end)
        traced, native, legacy = _phoenix_traces(start, end)
        bots = coverage(args.seen, args.ledger, traced, start, end, sessions, native)
        stale = _devin_warnings(end / 1e9)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"observer-check: cannot measure coverage: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"from": _iso(start), "until": _iso(end), "journal_present": args.seen.is_file(),
                      "by_bot": bots, "legacy_ledger_traces": legacy, "devin_stale_credentials": stale}, sort_keys=True))
    return 0


def scan_main(argv=None):
    args = _inventory_parser("observer-scan", "Print unwrapped session ledger candidates without writing to disk").parse_args(argv)
    end = time.time_ns()
    try:
        journal = _journal(args.seen)
        ledgered = _ledgered(args.ledger)
        sessions = _discover(args, end - DAY_NS, end)
    except (OSError, ValueError) as error:
        print(f"observer-scan: cannot inventory sessions: {error}", file=sys.stderr)
        return 2
    for rid, session in sorted(sessions.items()):
        if rid in journal or rid in ledgered:
            continue
        row = dict(run_id=rid, ts=_iso(session.mtime_ns), start_ns=session.mtime_ns, end_ns=session.mtime_ns,
                   harness=session.harness, bot=session.bot, run_status="unknown", outcome="pending",
                   duration_s=None, company="unknown", item=None, dispatch=None, task="unknown", role="unknown",
                   model_requested="", model_actual="", provider="", attempt=1,
                   flags=["unwrapped_session", "session_mtime"])
        print(json.dumps(row, sort_keys=True))
    return 0
