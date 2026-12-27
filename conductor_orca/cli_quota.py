"""CLI entry points: `quota-gate`, `quota-alert` and `model-route`."""
import argparse
import json
import os
import sys

from . import devin, quota


def _usage(path):
    if not path:
        return quota.read_live_usage()
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise quota.UsageError("cannot read usage file: %s" % exc)


def _fail(prog, exc):
    print("%s: %s" % (prog, exc), file=sys.stderr)
    return getattr(exc, "exit_code", 2)


def quota_gate_main(argv=None):
    p = argparse.ArgumentParser(prog="quota-gate", description="Print the quota decision JSON (shared contract, "
                                "schema 1) for one role step. No LLM call. Exit 0 decision, 2 bad input, 3 no usage, 5 decision "
                                f"printed but a notice to {quota.NOTICE_RECIPIENT} is not delivered yet.")
    p.add_argument("--role", required=True)
    p.add_argument("--family", required=True, help="claude | gpt | minimax")
    p.add_argument("--current", required=True, help="selector the step runs on now, e.g. openai-codex/gpt-6.2-sol:high")
    p.add_argument("--task", required=True, help="task id (task boundary = first call for this id, or --boundary)")
    p.add_argument("--boundary", action="store_true", help="the step starts a new task")
    p.add_argument("--native-only", action="store_true", help="never select Devin: the profile or role does not allow it")
    p.add_argument("--no-devin-share", action="store_true", help="keep native-first pacing for a pinned route")
    p.add_argument("--pin-current", action="store_true", help="pace only the recorded selector of a resumed route")
    errors = p.add_mutually_exclusive_group()
    errors.add_argument("--rate-limited", action="store_true", help="the current provider answered 429 / usage limit")
    errors.add_argument("--weekly-exhausted", action="store_true", help="the current Devin turn hit its weekly limit")
    p.add_argument("--credential-id", type=int, help="known credential of the failed Devin turn")
    p.add_argument("--running-credential", type=int, help="inspect this exact running Devin credential for a hard stop")
    p.add_argument("--model-error", action="store_true",
                   help="only the current model is unavailable (chore: MiniMax-M4 -> M3.1 Flash in the same pool)")
    p.add_argument("--context-tokens", type=int)
    p.add_argument("--usage-file", help="omp usage --json output to read instead of running omp usage")
    p.add_argument("--dry-run", action="store_true", help="read-only: write no state and send nothing")
    p.add_argument("--no-notify", action="store_true", help="write quota state without queuing or sending notices")
    p.add_argument("--verbose", action="store_true", help="add a `detail` object (flags, triggers, account)")
    a = p.parse_args(argv)
    if a.credential_id is not None and not (a.weekly_exhausted and devin.credential_id(a.credential_id)):
        p.error("--credential-id requires --weekly-exhausted and a positive credential id")
    try:
        rules = quota.load_rules()
        usage = _usage(a.usage_file)
        decision, detail = quota.run_gate(a.role, a.family, a.current, a.task, usage, rules, dry_run=a.dry_run,
                                          rate_limited=a.rate_limited, model_error=a.model_error, boundary=a.boundary,
                                          context_tokens=a.context_tokens, notify=not a.no_notify, with_detail=True,
                                          weekly_error=a.weekly_exhausted, failed_id=a.credential_id,
                                          allow_devin_share=not a.no_devin_share, pin_current=a.pin_current,
                                          native_only=a.native_only,
                                          running_id=a.running_credential)
    except quota.GateError as exc:
        return _fail("quota-gate", exc)
    except (OSError, ValueError, KeyError) as exc:
        return _fail("quota-gate", quota.GateError(str(exc)))
    if a.verbose:
        decision = dict(decision, detail=detail)
    print(json.dumps(decision, ensure_ascii=False))
    if (detail["notify_pending"] or detail["notify_unconfirmed"]) and not (a.dry_run or a.no_notify):
        if detail["notify_pending"]:
            print(f"quota-gate: notice to {quota.NOTICE_RECIPIENT} rejected, retried next run: "
                  + ", ".join(detail["notify_pending"]), file=sys.stderr)
        if detail["notify_unconfirmed"]:
            print(f"quota-gate: notice to {quota.NOTICE_RECIPIENT} sent but not confirmed "
                  f"(never resent; check {quota.NOTICE_RECIPIENT}'s inbox): "
                  + ", ".join(detail["notify_unconfirmed"]), file=sys.stderr)
        return 5
    return 0


def quota_alert_main(argv=None):
    p = argparse.ArgumentParser(prog="quota-alert", description="Script-only quota alert: prints (and with --send "
                                f"messages {quota.NOTICE_RECIPIENT}) only when the set of pools under the weekly reserve "
                                "or over the 5h trigger changes. Exit 0 changed (and delivered), 1 unchanged, 3 no usage, "
                                "5 changed but not delivered (retried next run).")
    p.add_argument("--usage-file")
    p.add_argument("--print", dest="print_only", action="store_true", help="show the reading; never writes state")
    p.add_argument("--send", action="store_true",
                   help=f"also send the alert to {quota.NOTICE_RECIPIENT} as a status message")
    a = p.parse_args(argv)
    try:
        code, text = quota.run_alert(_usage(a.usage_file), quota.load_rules(), send=a.send, print_only=a.print_only)
    except quota.GateError as exc:
        return _fail("quota-alert", exc)
    if text:
        print(text)
    return code


def model_route_main(argv=None):
    from . import common, model_route, routing
    p = argparse.ArgumentParser(prog="model-route", description="Ask Jev the model_route question for one task. "
                                "Exit 0 route decided, 2 bad input or refused, 4 owner decision, 11 needs_split.")
    p.add_argument("--task", required=True, help="task JSON file ('-' for stdin): id, lineage (defaults to id), role, tier, "
                   "tags (e.g. new_permission, prod, waive_review), context_tokens, send_backs, writer_model, high_risk, "
                   "budget_exceeded, pools_low, native_pool_available, summary")
    p.add_argument("--profile")
    p.add_argument("--item")
    a = p.parse_args(argv)
    try:
        raw = sys.stdin.read() if a.task == "-" else open(a.task, encoding="utf-8").read()
        task = json.loads(raw)
        if not isinstance(task, dict):
            raise ValueError("task must be a JSON object")
        try:
            policy = common.load_json(os.path.join(common.policy_dir(), "providers.json"))
        except (OSError, ValueError):
            policy = {}
        result = model_route.route(task, quota.load_rules(), policy, profile=a.profile, item=a.item)
    except (OSError, ValueError, routing.RouteError, model_route.RouteRefused) as exc:
        print("model-route: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return model_route.exit_code(result)
