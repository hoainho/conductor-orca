"""Convert conductor ledgers into idempotent OTLP spans."""
import glob
import hashlib
import json
import os
import time

from conductor_orca.otel import emit_span


DEFAULT_LEDGER = os.path.expanduser("~/.conductor/orca-ledger.jsonl")
DEFAULT_RESULTS = os.path.expanduser("~/.conductor/ledger/*/result.json")
DEFAULT_STATE = os.path.expanduser("~/.conductor/ledger-span-state.json")


def _canonical(record):
    return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fingerprint(source, record):
    return hashlib.sha256((source + "\0" + _canonical(record)).encode("utf-8")).hexdigest()


def _load_state(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return set(data.get("sent", []))
    except (OSError, ValueError, TypeError):
        return set()


def _save_state(path, sent):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    temporary = "%s.%d.tmp" % (path, os.getpid())
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "sent": sorted(sent)}, handle, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def _records(ledger_path, results_pattern):
    if os.path.isfile(ledger_path):
        with open(ledger_path, encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, 1):
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield "%s:%d" % (ledger_path, line_number), record
    for path in sorted(glob.glob(results_pattern)):
        try:
            with open(path, encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            yield path, record


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _attributes(source, record):
    usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
    models = record.get("resolved_models") or record.get("models")
    return {
        "conductor.ledger.source": source,
        "conductor.ledger.id": record.get("id") or record.get("task_id") or record.get("run_id"),
        "conductor.ledger.role": record.get("role"),
        "conductor.ledger.status": record.get("status") or record.get("outcome"),
        "gen_ai.request.model": models[0] if isinstance(models, list) and models else record.get("model"),
        "gen_ai.provider.name": record.get("provider_slot") or record.get("provider"),
        "gen_ai.usage.input_tokens": _number(usage.get("input") or usage.get("input_tokens")),
        "gen_ai.usage.output_tokens": _number(usage.get("output") or usage.get("output_tokens")),
        "conductor.requests": _number(record.get("requests")),
        "conductor.duration_s": _number(record.get("duration_s") or record.get("latency_s")),
        "conductor.cost_api_equiv_usd": _number(record.get("cost_api_equiv_usd")),
        "conductor.exit_code": _number(record.get("exit")),
        "conductor.stop_reason": record.get("stopReason") or record.get("stop_reason"),
        "conductor.worktree": record.get("worktree"),
        "conductor.branch": record.get("branch"),
    }


def export(ledger_path=DEFAULT_LEDGER, results_pattern=DEFAULT_RESULTS,
           state_path=DEFAULT_STATE, profile=None, endpoint=None, emitter=emit_span):
    sent = _load_state(state_path)
    exported = skipped = failed = 0
    for source, record in _records(ledger_path, results_pattern):
        fingerprint = _fingerprint(source, record)
        if fingerprint in sent:
            skipped += 1
            continue
        duration = _number(record.get("duration_s") or record.get("latency_s")) or 0
        end_ns = time.time_ns()
        ok = emitter(
            "conductor.ledger", _attributes(source, record),
            profile=profile or record.get("profile"),
            start_ns=end_ns - int(max(0, duration) * 1_000_000_000), end_ns=end_ns,
            status="error" if (record.get("error") or record.get("status") in ("error", "failed")) else "ok",
            endpoint=endpoint,
        )
        if ok:
            sent.add(fingerprint)
            exported += 1
        else:
            failed += 1
    if exported:
        _save_state(state_path, sent)
    return {"exported": exported, "skipped": skipped, "failed": failed, "state": state_path}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="ledger-span", description="Export conductor ledger records as idempotent OTLP spans")
    parser.add_argument("--ledger", default=DEFAULT_LEDGER)
    parser.add_argument("--results", default=DEFAULT_RESULTS, help="glob for result.json records")
    parser.add_argument("--state", default=DEFAULT_STATE)
    parser.add_argument("--profile")
    parser.add_argument("--endpoint")
    args = parser.parse_args(argv)
    result = export(args.ledger, args.results, args.state, args.profile, args.endpoint)
    print(json.dumps(result, sort_keys=True))
    return 0
