"""CLI entry points: `quota-gate`, `quota-alert` and `model-route`."""
import json
import os
import sys

from . import _native, quota
from ._command import Command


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


class _Quota(Command):
    handled = (quota.GateError,)

    def __call__(self, op, text, x, y):
        return super().__call__(op, text.replace("{recipient}", quota.NOTICE_RECIPIENT), x, y)

    def step(self, op, text, i, j):
        a = self.args
        if op == "usage":
            self.usage = _usage(a.usage_file)
        elif op == "rules":
            self.rules = quota.load_rules()
        elif op == "alert":
            self.code, self.message = quota.run_alert(self.usage, self.rules, send=a.send, print_only=a.print_only)
        elif op == "message":
            return bool(self.message)
        elif op == "exit":
            return self.code
        else:
            raise RuntimeError(op)
        return 1

    def write(self, verdict):
        if verdict == "error":
            return _fail(self.prog, self.error)
        print(self.message)


class _Gate(_Quota):
    handled = (quota.GateError, OSError, ValueError, KeyError)

    def step(self, op, text, i, j):
        a = self.args
        if op == "credential_error":
            from . import devin
            return a.credential_id is not None and not (a.weekly_exhausted and devin.credential_id(a.credential_id))
        if op == "usage_error":
            self.parser.error(text)
        if op == "gate":
            self.decision, self.detail = quota.run_gate(
                a.role, a.family, a.current, a.task, self.usage, self.rules, dry_run=a.dry_run,
                rate_limited=a.rate_limited, model_error=a.model_error, boundary=a.boundary,
                context_tokens=a.context_tokens, notify=not a.no_notify, with_detail=True,
                weekly_error=a.weekly_exhausted, failed_id=a.credential_id,
                allow_devin_share=not a.no_devin_share, pin_current=a.pin_current,
                native_only=a.native_only, running_id=a.running_credential)
            return 1
        if op == "verbose":
            return a.verbose
        if op == "detail":
            self.decision = dict(self.decision, detail=self.detail)
            return
        if op == "notify":
            return not (a.dry_run or a.no_notify)
        if op == "pending":
            return bool(self.detail["notify_pending"])
        if op == "unknown":
            return bool(self.detail["notify_unconfirmed"])
        return super().step(op, text, i, j)

    def write(self, verdict):
        if verdict == "decision":
            print(json.dumps(self.decision, ensure_ascii=False))
        elif verdict == "pending":
            print(f"quota-gate: notice to {quota.NOTICE_RECIPIENT} rejected, retried next run: "
                  + ", ".join(self.detail["notify_pending"]), file=sys.stderr)
        elif verdict == "unknown":
            print(f"quota-gate: notice to {quota.NOTICE_RECIPIENT} sent but not confirmed "
                  f"(never resent; check {quota.NOTICE_RECIPIENT}'s inbox): "
                  + ", ".join(self.detail["notify_unconfirmed"]), file=sys.stderr)
        else:
            return super().write(verdict)


class _Route(Command):
    def __init__(self, argv):
        super().__init__(argv)
        from . import model_route, routing
        self.router = model_route
        self.handled = (OSError, ValueError, routing.RouteError, model_route.RouteRefused)

    def step(self, op, text, i, j):
        from . import common
        a = self.args
        if op == "task":
            if a.task == "-":
                self.task = json.load(sys.stdin)
            else:
                with open(a.task, encoding="utf-8") as stream:
                    self.task = json.load(stream)
            if not isinstance(self.task, dict):
                raise ValueError("task must be a JSON object")
        elif op == "policy":
            try:
                self.policy = common.load_json(os.path.join(common.policy_dir(), "providers.json"))
            except (OSError, ValueError):
                self.policy = {}
        elif op == "route":
            self.data = self.router.route(self.task, quota.load_rules(), self.policy, profile=a.profile, item=a.item)
        elif op == "escalate":
            return bool(self.data["escalate_to"])
        elif op == "split":
            return self.router.CONTEXT_LIMIT in self.data.get("refusal_reasons", ())
        elif op == "refused":
            return bool(self.data.get("refusal_reasons"))
        else:
            raise RuntimeError(op)
        return 1

    def write(self, verdict):
        if verdict == "error":
            print("model-route: %s" % self.error, file=sys.stderr)
        else:
            print(json.dumps(self.data, ensure_ascii=False, indent=1))


def quota_gate_main(argv=None):
    return _native.workflow(10, _Gate(argv))


def quota_alert_main(argv=None):
    return _native.workflow(11, _Quota(argv))


def model_route_main(argv=None):
    return _native.workflow(12, _Route(argv))
