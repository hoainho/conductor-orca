"""Coordinator/worker preflight CLI: the declared-budget check of a spec file, the measured pressure gate, the observed-route
notes that feed it, and the foreground heavy wrapper (no slot, no count).
`budget` is also run inside `bin/dispatch` on the exact text that is launched."""
import json
import sys

from . import heavy, pressure, taskspec

BUSY = heavy.BUSY


def check_spec_file(path, max_cost=None, max_time_s=None):
    """Structured verdict dict for a spec file; never raises for operator mistakes."""
    try:
        shape = taskspec.shape_of(path)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        result = taskspec.check(text, shape, max_cost, max_time_s)
        return dict(result, schema_version=1, verdict="pass", errors=[])
    except taskspec.SpecRefusal as exc:
        return {"schema_version": 1, "verdict": "fail", "code": exc.code, "errors": [exc.message], "enforcement": "declared-only"}
    except (OSError, UnicodeDecodeError) as exc:
        return {"schema_version": 1, "verdict": "fail", "code": "spec_unreadable", "errors": [str(exc)], "enforcement": "declared-only"}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="preflight", description="Declared-budget check and host heavy-job slots.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("budget", help="check a spec's declared budget (exit 2 on any refusal); a .md spec needs one conductor-budget line")
    b.add_argument("spec")
    b.add_argument("--max-cost-usd", default=None, help="tighter cost ceiling (default 15)")
    b.add_argument("--max-time", default=None, help="tighter time ceiling like 90m (default 2h)")
    sub.add_parser("heavy", help="run a foreground heavy command now unless measured host pressure delays it: heavy --owner <who> [--task <id>] [--wait <s>] -- <cmd>")
    g = sub.add_parser("gate", help="measured pressure verdict for a scope/route (exit 75 = gated, with the measurements)")
    g.add_argument("--scope", choices=("heavy", "launch"), default="heavy")
    g.add_argument("--route", default=None, help="access provider route; omit for host resources only")
    n = sub.add_parser("note", help="record one observed fact for a route: retry-after <s> | resource-error | latency <ms>")
    n.add_argument("--route", required=True)
    n.add_argument("--kind", required=True, choices=pressure.KINDS)
    n.add_argument("--value", type=float)
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["heavy"]:
        return heavy.run(argv[1:])            # everything after `heavy` belongs to the wrapped command's own parser
    args = parser.parse_args(argv)
    if args.cmd == "budget":
        try:
            cost = None if args.max_cost_usd is None else taskspec.parse_cost(args.max_cost_usd)
            seconds = None if args.max_time is None else taskspec.parse_time(args.max_time)
            result = check_spec_file(args.spec, cost, seconds)
        except taskspec.SpecRefusal as exc:
            result = {"schema_version": 1, "verdict": "fail", "code": exc.code, "errors": [exc.message], "enforcement": "declared-only"}
        print(json.dumps(result, indent=2))
        return 0 if result["verdict"] == "pass" else 2
    if args.cmd == "gate":
        verdict = pressure.gate(args.scope, args.route)
        print(json.dumps(dict(verdict, schema_version=1, verdict="gated" if verdict["gated"] else "clear"), indent=2))
        return heavy.BUSY if verdict["gated"] else 0
    if args.cmd == "note":
        try:
            entry = pressure.note(args.route, args.kind, args.value)
        except ValueError as exc:
            print(json.dumps({"schema_version": 1, "verdict": "refused", "error": str(exc)}))
            return 2
        print(json.dumps({"schema_version": 1, "verdict": "noted", "entry": entry}))
        return 0


if __name__ == "__main__":
    sys.exit(main())
