"""Read-only dispatch/session metrics. Transcript bodies never leave the parser."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import islice
import json
import math
from pathlib import Path
import re
import stat
import sys
import tempfile
import time

from . import common, ledger, session_inventory

NA = "NA"
EARLY, LATE, IDLE = 180, 300, 900
TOKEN_COLUMNS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
SESSION_KEYS = {"omp": ("input", "output", "cacheRead", "cacheWrite"), "claude": (
    "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
METRICS = (*TOKEN_COLUMNS, "model_calls", "tool_calls", "tool_errors", "omp_api_estimate_usd", "paid_usd")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")


def _obj(value):
    return value if isinstance(value, dict) else {}


def _records(path):
    # Only called for an owned project bucket or a sidecar attached to an owned session.
    with path.open(encoding="utf-8", errors="replace") as handle:
        yield from ledger.jsonl_records(handle)


def _epoch(value):
    stamp = ledger.timestamp(value)
    return stamp.timestamp() if stamp else None


def _cwd(value):
    if isinstance(value, str) and Path(value).is_absolute():
        return Path(value).resolve()
    return None


def _harness(row):
    model = row.get("model_launched")
    if isinstance(model, str):
        provider = common.provider_of(model)
        if provider == "anthropic":
            return "claude"
        if provider in ("openai-codex", "devin", "minimax-code"):
            return "omp"
    return None


def _buckets(harness, path, home):
    yield from session_inventory._cwd_keys(harness, path, home)
    if harness == "omp":
        yield "--" + str(path)[1:].replace("/", "-").replace(":", "-") + "--"
        scope = "abs"
        tmp = Path(tempfile.gettempdir()).resolve()
        if path.is_relative_to(tmp):
            scope = "tmp"
            yield "-tmp" + ("-" + str(path.relative_to(tmp)).replace("/", "-").replace(":", "-")
                            if path != tmp else "")
        if path.is_relative_to(home):
            scope = "home" if scope == "abs" else scope
            yield "/".join(("", *path.relative_to(home).parts)).replace("/", "-").replace(":", "-")
        readable = re.sub(r"[^a-zA-Z0-9._-]+", "-", path.name).strip("-")[-80:] or "project"
        yield f"{scope}-{readable}-{sha256(str(path).encode()).hexdigest()}"


def _header(path, harness):
    with closing(_records(path)) as records:
        for row in islice(records, 64):
            if harness == "omp" and row.get("type") != "session":
                continue
            cwd, start = row.get("cwd"), _epoch(row.get("timestamp"))
            if cwd and start is not None:
                return _cwd(cwd), start
    return None, None


def _session_index(roots, companies, aliases, targeted, profile, home, earliest, until):
    """Inspect headers only in unambiguous buckets of selected-profile worktrees."""
    owners, wanted = defaultdict(set), defaultdict(set)
    for cwd, profiles in companies.items():
        for harness in roots:
            for alias in aliases[cwd]:
                for bucket in _buckets(harness, alias, home):
                    key = harness, bucket
                    owners[key].update(profiles)
                    if (harness, cwd) in targeted:
                        wanted[key].add(cwd)
    index = defaultdict(list)
    scoped = set(targeted)
    for (harness, bucket), worktrees in wanted.items():
        if owners[harness, bucket] != {profile}:
            continue
        scoped.difference_update((harness, cwd) for cwd in worktrees)
        for root in roots[harness]:
            directory = root / bucket
            if directory.is_symlink() or not directory.is_dir():
                continue
            for path in directory.glob("*.jsonl"):
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode) or info.st_mtime < earliest - EARLY:
                        continue
                    cwd, started = _header(path, harness)
                except (OSError, ValueError, RuntimeError):
                    continue
                if cwd in worktrees and companies[cwd] == {profile} and started <= until:
                    index[harness, cwd].append((started, path))
    return index, scoped


def _children(path, harness, started, until, foreign):
    folder = path.with_suffix("")
    if folder.is_symlink() or not folder.is_dir():
        return
    if harness == "claude":
        folder = folder / "subagents"
        if folder.is_symlink() or not folder.is_dir():
            return
    for child in folder.glob("agent-*.jsonl" if harness == "claude" else "*.jsonl"):
        if child.name == "changes.jsonl" or child.is_symlink() or not child.is_file():
            continue
        cwd, start = _header(child, harness)
        if start is not None and started <= start <= until and cwd not in foreign:
            yield child
            if harness == "omp":
                yield from _children(child, harness, started, until, foreign)


def _number(value):
    return value if type(value) in (int, float) and 0 <= value < math.inf else None


def _activity(path, harness, started, dispatched, until, foreign):
    begin = max(started, dispatched) if dispatched is not None else started
    times, requests, tools, models = [], {}, {}, set()
    for source in (path, *_children(path, harness, started, until, foreign)):
        for i, row in enumerate(_records(source)):
            kind = row.get("type")
            if kind not in (("message", "model_usage") if harness == "omp" else ("assistant", "user")):
                continue
            t = _epoch(row.get("timestamp"))
            if t is None or not begin <= t <= until:
                continue
            message = row if kind == "model_usage" else _obj(row.get("message"))
            role = message.get("role")
            if kind == "model_usage" or role in ("assistant", "user", "toolResult"):
                times.append(t)
            if kind == "model_usage" or role == "assistant":
                model = message.get("model")
                usage = _obj(message.get("usage"))
                if model != "<synthetic>" and (model or usage):
                    if isinstance(model, str) and MODEL.fullmatch(model):
                        models.add(model)
                    cid = message.get("id") if harness == "claude" else None
                    key = cid if isinstance(cid, str) and cid else (source, i)
                    # Claude repeats response ID with partial content and cumulative usage. Keep last available sample.
                    if usage or key not in requests:
                        tokens = tuple(_number(usage.get(k)) for k in SESSION_KEYS[harness])
                        cost = _number(_obj(usage.get("cost")).get("total")) if harness == "omp" else None
                        requests[key] = (*tokens, cost or None)
            if harness == "omp" and role == "toolResult":
                cid = message.get("toolCallId")
                key = (source, cid) if isinstance(cid, str) else (source, i)
                tools[key] = tools.get(key, False) or message.get("isError") is True
            else:
                content = message.get("content")
                if not isinstance(content, list):
                    continue
                for j, block in enumerate(content):
                    block = _obj(block)
                    tag = block.get("type")
                    if role == "assistant" and tag == ("toolCall" if harness == "omp" else "tool_use"):
                        cid = block.get("id")
                        tools.setdefault((source, cid) if isinstance(cid, str) else (source, i, j), False)
                    elif harness == "claude" and role == "user" and tag == "tool_result":
                        cid = block.get("tool_use_id")
                        key = (source, cid) if isinstance(cid, str) else (source, i, j)
                        tools[key] = tools.get(key, False) or block.get("is_error") is True
    if not times:
        return None
    times.sort()
    gaps = sum(b - a for a, b in zip(times, times[1:]) if b - a > IDLE)
    wall = times[-1] - times[0]
    usage = {field: sum(column) if None not in column else NA for field, column in
             zip((*TOKEN_COLUMNS, "omp_api_estimate_usd"), zip(*requests.values()))}
    return times[-1], dict(wall_s=round(wall, 3), active_s=round(wall - gaps, 3),
                           model_calls=len(requests), tool_calls=len(tools), tool_errors=sum(tools.values()),
                           observed_models=sorted(models), **usage)


def _bounds(values):
    values = sorted(values)
    return {name: values[math.ceil(fraction * len(values)) - 1] if values else NA
            for name, fraction in (("p50", .50), ("p95", .95))} | {"samples": len(values)}


def _summary(attempts):
    # Latest attempt for each (item, lineage, role) represents that job. One role/model group may
    # see an earlier attempt than the overall view (views are not additive for successes).
    jobs = {(a["item"], a["lineage"], "implement" if a["role"] in ledger.WRITER_ROLES else a["role"]): a
            for a in attempts}
    outcomes = Counter(a["outcome"] for a in jobs.values())
    review_sent_back = sum(a["role"] == "review" and a["outcome"] == "send_back" for a in jobs.values())
    final = len(jobs) - outcomes[NA]
    passed = outcomes["accepted"] + review_sent_back
    metrics = {}
    for key in METRICS:
        values = [a[key] for a in attempts if key in a and a[key] != NA]
        metrics[key] = dict(total=sum(values) if values else NA, known=len(values), missing=len(attempts) - len(values))
    repairs = {}
    for a in attempts:
        if a["role"] in ledger.WRITER_ROLES:
            key = a["item"], a["lineage"]
            repairs[key] = max(repairs.get(key, 0), a["repair_round"])
    metrics["repair_rounds"] = dict(total=sum(repairs.values()), lineages=len(repairs))
    return dict(attempts=len(attempts), coverage=dict(Counter(a["match"] for a in attempts)),
                success=dict(final=final, missing=outcomes[NA], fraction=passed / final if final else NA,
                             accepted=outcomes["accepted"], failed=outcomes["failed"], abandoned=outcomes["abandoned"],
                             send_back=outcomes["send_back"] - review_sent_back, review_send_back=review_sent_back),
                run_states=dict(Counter(a["run_status"] for a in attempts)),
                active_s=_bounds(a["active_s"] for a in attempts if "active_s" in a),
                wall_s=_bounds(a["wall_s"] for a in attempts if "wall_s" in a), metrics=metrics)


def _proposal(row, evidence, state):
    # Copy verified statuses only, not free-form evidence, report contents, or task bodies.
    tests = {key: value for key, value in _obj(evidence.get("tests")).items()
             if key in ("verify", "e2e", "ci") and value in ("pass", "fail", "pending", "n/a")}
    review = evidence.get("review")
    review = review if review in ("accept", "send_back") else NA
    proposed = NA
    if row["role"] != "review":
        if review == "send_back":
            proposed = "send_back"
        elif "fail" in tests.values():
            proposed = "failed"
        elif review == "accept" or "pass" in tests.values():
            proposed = "accepted"
    return dict(dispatch=row["dispatch"], item=row["item"], lineage=row["lineage"], role=row["role"],
                run_status=state.run_status, completed_at=state.completed_at, proposed_outcome=proposed,
                evidence=dict(dispatch_status=state.status, review=review, tests=tests,
                              ledger_ts=evidence.get("ts", NA)))


def _statuses(rows, finals):
    # Bound Orca receipt collection separately from the transcript read. Unreadable is never ended.
    deadline = time.monotonic() + 30
    def get(row):
        final = finals.get(row["dispatch"], {})
        if final.get("dispatch_event") == "result":
            return ledger.DispatchState(final["dispatch_status"], final["run_status"],
                                        final["completed_at"], final.get("dispatched_at"))
        return ledger.dispatch_state(row) if time.monotonic() < deadline else None

    with ThreadPoolExecutor(max_workers=12) as pool:
        return dict(zip((row["dispatch"] for row in rows), pool.map(get, rows)))


def _report(rows, args, since, until, roots, home):
    companies, aliases = defaultdict(set), defaultdict(set)
    launches, finals, evidence = {}, {}, {}
    # Keep launch history outside the window for detecting reuse, never for charging metrics.
    for row in rows:
        profile = row.get("company")
        if ledger.launch_event(row) and (cwd := _cwd(row.get("worktree_path"))) is not None:
            companies[cwd].add(profile)
            aliases[cwd].update((cwd, Path(row["worktree_path"])))
        opened, d = _epoch(row.get("ts")), row.get("dispatch")
        if profile != args.profile or not isinstance(d, str) or opened is None:
            continue
        if ledger.launch_event(row):
            launches.setdefault(d, row)
        elif opened <= until and ledger.final_outcome(row):
            finals[d] = row
        elif opened <= until and (row.get("review") in ("accept", "send_back") or _obj(row.get("tests"))):
            evidence[d] = row
    ordered = sorted(launches.values(), key=lambda r: _epoch(r["ts"]))
    window = [r for r in ordered if since <= _epoch(r["ts"]) <= until]
    by_path = defaultdict(list)
    for row in ordered:
        by_path[_harness(row), _cwd(row.get("worktree_path"))].append(row)
    indexed, scope_excluded = _session_index(roots, companies, aliases,
        {(_harness(r), cwd) for r in window if _harness(r) and (cwd := _cwd(r.get("worktree_path"))) is not None},
        args.profile, home, since, until)
    matches, claims, next_start = {}, Counter(), {}
    for key, sessions in indexed.items():
        group = by_path[key]
        for i, row in enumerate(group):
            start = _epoch(row["ts"])
            found = [(stamp, p) for stamp, p in sessions if -EARLY <= stamp - start <= LATE]
            matches[row["dispatch"]] = found
            claims.update(p for _, p in found)
            if i + 1 < len(group):
                next_start[row["dispatch"]] = _epoch(group[i + 1]["ts"])
    foreign = {cwd for cwd, profiles in companies.items() if profiles != {args.profile}}
    statuses = _statuses(window, finals)
    attempts, overdue, proposals, model_groups, task_groups = [], [], [], defaultdict(list), defaultdict(list)
    for launch in window:
        d, role = launch["dispatch"], launch["role"]
        model = launch.get("model_launched") or NA
        item, lineage = ledger.work_key(launch)
        state, final = statuses[d], finals.get(d, {})
        ended = _epoch(state.completed_at) if state else None
        dispatched = _epoch(state.dispatched_at) if state else None
        ended_in_window = ended is not None and ended <= until
        run_status = NA if not state else (state.run_status or "in_progress")
        if ended is not None and not ended_in_window:
            run_status = "in_progress"
        repair_round = launch.get("repair_round", 0)
        a = dict(dispatch=d, item=item, lineage=lineage, role=role, model=model, ts=launch["ts"],
                 repair_round=repair_round if type(repair_round) is int and repair_round >= 0 else 0,
                 outcome=final.get("outcome", NA), run_status=run_status,
                 completed_at=state.completed_at if ended_in_window else NA)
        paid = _number(final.get("cost_paid_usd", launch.get("cost_paid_usd")))
        if paid is not None:
            a["paid_usd"] = paid
        found = matches.get(d, ())
        if (_harness(launch), _cwd(launch.get("worktree_path"))) in scope_excluded:
            a["match"] = "scope_excluded"
        elif not found:
            a["match"] = "unmatched"
        elif len(found) != 1:
            a["match"] = "ambiguous"
        elif claims[found[0][1]] > 1:
            a["match"] = "reused"
        else:
            started, path = found[0]
            try:
                activity = _activity(path, _harness(launch), started, dispatched,
                                     ended if ended_in_window else until, foreign)
            except (OSError, ValueError, RuntimeError):
                activity = None
            if not activity:
                a["match"] = "unreadable_or_empty"
            elif d in next_start and activity[0] >= next_start[d]:
                a["match"] = "reused"
            else:
                a.update(activity[1], match="matched")
        attempts.append(a)
        model_groups[role, model].append(a)
        task_groups[item, lineage].append(a)
        if not final and ended_in_window:
            proposal = _proposal(a, evidence.get(d, {}), state)
            if proposal["proposed_outcome"] != NA:
                proposals.append(proposal)
            if until - ended > 86400:
                overdue.append(proposal)
    result = dict(profile=args.profile, days=args.days, window_start=datetime.fromtimestamp(since, timezone.utc).isoformat(),
                  as_of=datetime.fromtimestamp(until, timezone.utc).isoformat(), total=_summary(attempts),
                  by_role_model=[dict(role=key[0], model=key[1], **_summary(group))
                                 for key, group in sorted(model_groups.items())], overdue=overdue, proposals=proposals)
    if args.by_task:
        result.update(by_task=[dict(item=key[0], lineage=key[1], **_summary(group))
                               for key, group in sorted(task_groups.items())], attempts=attempts)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="session-report", description=__doc__)
    parser.add_argument("--profile", default="personal")
    parser.add_argument("--days", type=int, default=7, help="rolling days, default 7")
    parser.add_argument("--since", help="explicit ISO-8601 UTC lower bound instead of --days")
    parser.add_argument("--as-of", help="ISO-8601 UTC upper bound; default now")
    parser.add_argument("--by-task", action="store_true", help="include task summaries and per-dispatch metrics")
    parser.add_argument("--ledger", type=Path, default=common.ledger_path())
    parser.add_argument("--omp-sessions", type=Path)
    parser.add_argument("--claude-projects", type=Path, action="append")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.profile) or args.days <= 0:
        parser.error("expected a lower-case profile and a positive day count")
    as_of = ledger.timestamp(args.as_of) if args.as_of else datetime.now(timezone.utc)
    since = ledger.timestamp(args.since) if args.since else (as_of - timedelta(days=args.days) if as_of else None)
    if not (since and as_of and since < as_of):
        parser.error("expected a valid, non-empty ISO-8601 time window")
    home = Path.home().resolve()
    claude = args.claude_projects or [home / ".claude/projects", *(
        home / "Library/Application Support/orca/claude-profiles").glob("*/home/projects")]
    roots = {"omp": ((args.omp_sessions or home / ".omp/agent/sessions").resolve(),),
             "claude": tuple(dict.fromkeys(p.resolve() for p in claude))}
    try:
        with args.ledger.open(encoding="utf-8") as handle:
            result = _report(ledger.jsonl_records(handle), args, since.timestamp(), as_of.timestamp(), roots, home)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"session-report: cannot read report evidence ({type(exc).__name__})", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 0
