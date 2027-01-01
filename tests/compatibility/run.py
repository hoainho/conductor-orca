"""Black-box compatibility replay. No imports of the program under test."""
import argparse
import difflib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIX = ROOT / "tests/fixtures"
NOW = 1796617909
BENCH = ("alert-stub", "alert-file", "gate-preview", "pick", "report", "report-wide", "report-many")


def usage(left, short=0.8):
    def row(name, identity):
        def limit(window, fraction):
            return {"window": {"id": window, "resetsAt": (NOW + 172800) * 1000},
                    "amount": {"remainingFraction": fraction}}
        return {"provider": name, "metadata": {"accountId": identity}, "fetchedAt": NOW * 1000,
                "limits": [limit("7d", left), limit("5h", short)]}
    return {"reports": [row(name, str(i)) for i, name in enumerate(
        ("anthropic", "openai-codex", "openai-codex", "devin", "minimax-code"))]}


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def setup(home):
    tools = home / "tools"
    tools.mkdir()
    (tools / "python3").symlink_to(sys.executable)
    for tool in ("omp", "orca", "conductor.py", "git"):
        shutil.copyfile(HERE / "stub.py", tools / tool)
        (tools / tool).chmod(0o700)
    shutil.copytree(FIX / "policy", home / "policy")
    shutil.copyfile(FIX / "omp.yml", home / "omp.yml")
    shutil.copyfile(ROOT / "config/routing-rules.json", home / "rules.json")
    shutil.copyfile(FIX / "task-spec.yaml", home / "task.yaml")
    report = json.loads((FIX / "worker-report.json").read_text())
    write(home / "report.json", report)
    write(home / "bad.json", dict(report, files_changed=["other.py"], tests_removed=1, criteria=[]))
    write(home / "version.json", dict(report, schema_version=2))
    record = json.loads((FIX / "ledger-record.json").read_text())
    write(home / "record.json", dict(record, run_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"))
    (home / "invalid.json").write_text("{")
    # Identical files in both stress cases. Only the scope list differs.
    paths = [f"src/p{i % 64:02d}/lib/f{i}.py" for i in range(512)]
    write(home / "large.json", dict(report, files_changed=paths))
    task = (home / "task.yaml").read_text()
    for name, scope in [("wide", ["src/**/*.py"]), ("many", [f"src/p{i:02d}/**/*.py" for i in range(64)]),
                        ("single", ["src/*.py"]), ("mixed", ["src/**/*.py", "src/../lib"]),
                        ("question", ["src/?/f.py"])]:
        (home / f"{name}.yaml").write_text(task[:task.index("files_in_scope:")] +
            "files_in_scope: " + json.dumps(scope) + "\n" + task[task.index("criteria:"):])
    for name, path in [("flat", "src/f.py"), ("nested", "src/đ/f.py"),
                       ("traversal", "src/../f.py"), ("double", "src//f.py")]:
        write(home / f"{name}.json", dict(report, files_changed=[path]))
    return dict(PATH=str(tools), HOME=str(home), TMPDIR=str(home), TZ="UTC", LC_ALL="C", PYTHONUTF8="1",
                PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", POLICY_DIR=str(home / "policy"),
                OMP_CONFIG=str(home / "omp.yml"), ROUTING_RULES=str(home / "rules.json"),
                ORCA=str(tools / "orca"), OMP=str(tools / "omp"), CONDUCTOR=str(tools / "conductor.py"),
                QUOTA_NOW=str(NOW), QUOTA_STATE=str(home / "gate.json"), QUOTA_ALERT_STATE=str(home / "alert.json"),
                ORCA_LEDGER=str(home / "ledger.jsonl"),
                PI_CODING_AGENT_DIR=str(home / "empty"), RESERVE_OVERRIDES=str(home / "overrides.json"))


def cases():
    # Steps within a group share state. Other groups start from an empty HOME.
    alert = "quota-alert --usage-file usage.json"
    gate = ("quota-gate --role implement --family claude --current anthropic/claude-sonnet-5-6:high "
            "--task sample --usage-file usage.json --native-only")
    report = "report-check"
    good = usage(.8)
    low = usage(.1)
    missing = {"reports": good["reports"][1:]}
    partial = {"reports": low["reports"][1:]}
    return {
        "read": [
            ("alert-stub", "quota-alert --print", good),
            ("alert-file", alert + " --print", good),
            ("threshold", alert + " --print", usage(.15, .15)),
            ("all-low", alert + " --print", low),
            ("unknown", alert + " --print", partial),
            ("empty", alert + " --print", {"reports": []}),
            ("malformed", "quota-alert --usage-file invalid.json --print", good),
            ("gate-preview", gate + " --dry-run", good),
            ("gate-invalid", gate.replace("--family claude", "--family invalid"), good),
            ("policy", "policy-check --json", good),
            ("pick", "pick personal implement --json", good),
            ("pick-full", "pick personal implement --json", good, "ok", 4),
            ("independence", "pick personal review --json", good),
            ("review", "pick personal review --against devin/gpt-6-2-sol:high --json", good),
            ("report", report + " report.json task.yaml", good),
            ("evidence", report + " bad.json task.yaml", good),
            ("schema", report + " version.json task.yaml", good),
            ("parse", report + " invalid.json task.yaml", good),
            ("report-wide", report + " large.json wide.yaml", good),
            ("report-many", report + " large.json many.yaml", good),
            ("glob-zero", report + " flat.json wide.yaml", good),
            ("glob-segment", report + " nested.json single.yaml", good),
            ("glob-unicode", report + " nested.json question.yaml", good),
            ("glob-invalid-list", report + " flat.json mixed.yaml", good),
            ("glob-traversal", report + " traversal.json wide.yaml", good),
            ("glob-double", report + " double.json wide.yaml", good),
            ("usage-error", "report-check", good),
        ],
        "pacing": [("gate-write", gate + " --no-notify", good),
                   ("gate-resume", gate + " --dry-run", low)],
        "transition": [("baseline", alert, good), ("drop", alert, low),
                       ("unseen", alert, missing), ("recover", alert, good), ("stable", alert, good)],
        "retry": [("rejected", alert + " --send", low, "reject"),
                  ("retry", alert + " --send", low), ("dedupe", alert + " --send", low)],
        "ambiguous": [("uncertain", alert + " --send", low, "unknown"),
                      ("no-resend", alert + " --send", low)],
        "interrupted": [("crash-recovery", alert + " --send", low)],
        "ledger": [("append", "ledger-append record.json", good),
                   ("duplicate", "ledger-append record.json", good)],
    }


def snapshot(home):
    result = {}
    for path in sorted(home.rglob("*")):
        key = str(path.relative_to(home))
        if key == "calls.jsonl":
            continue
        mode = oct(stat.S_IMODE(path.lstat().st_mode))
        if path.is_symlink():
            value = os.readlink(path)
        elif path.is_dir():
            value = None
        else:
            value = path.read_text(encoding="utf-8")
        result[key] = [mode, value]
    return result


def invoke(home, env, candidate, initial, name, cmd, reading, delivery="ok", workers=0):
    write(home / "usage.json", reading)
    initial["usage.json"] = [oct(stat.S_IMODE((home / "usage.json").stat().st_mode)),
                             (home / "usage.json").read_text()]
    log = home / "calls.jsonl"
    log.unlink(missing_ok=True)
    tool, *args = cmd.split()
    executable = (candidate or ROOT / "bin") / tool
    command = [str(executable), *args]
    if not candidate:
        command = [sys.executable, "-I", "-B", *command]
    child = dict(env, DELIVERY=delivery, WORKERS=str(workers))
    start = perf_counter_ns()
    proc = subprocess.run(command, cwd=home, env=child, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=20)
    elapsed = (perf_counter_ns() - start) / 1e6
    current = snapshot(home)
    state = {k: current.get(k) for k in sorted(current.keys() | initial.keys())
             if current.get(k) != initial.get(k)}
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    def clean(data):
        return data.decode("utf-8").replace(str(home), "<home>")
    return dict(argv=cmd.split(), exit=proc.returncode, stdout=clean(proc.stdout), stderr=clean(proc.stderr),
                calls=calls, state=state), elapsed


def replay(candidate, runs, capture):
    expected = {} if capture else json.loads((HERE / "expected.json").read_text())
    actual = {}
    timings = {name: [] for name in BENCH}
    def check(name, observed):
        if not capture and expected.get(name) != observed:
            def lines(value):
                return json.dumps(value, indent=2, ensure_ascii=False).splitlines()
            print("\n".join(difflib.unified_diff(lines(expected.get(name)), lines(observed),
                                               fromfile="expected", tofile=name)), file=sys.stderr)
            raise SystemExit(1)

    for group, steps in cases().items():
        with tempfile.TemporaryDirectory(prefix="compat space ") as temp:
            home = Path(temp).resolve()
            env = setup(home)
            initial = snapshot(home)
            if group == "interrupted":
                # Simulate death between the pre-send checkpoint and recording delivery.
                previous = json.loads(actual["rejected"]["state"]["alert.json"][1])
                previous["in_flight"] = actual["rejected"]["calls"][0]["in_flight"]
                write(home / "alert.json", previous)
            for step in steps:
                name = step[0]
                observed, _ = invoke(home, env, candidate, initial, *step)
                check(name, observed)
                actual[name] = observed
            if group == "read" and runs:
                selected = [step for step in steps if step[0] in timings]
                for i in range(runs + 2):
                    offset = i % len(selected)
                    for step in selected[offset:] + selected[:offset]:
                        observed, ms = invoke(home, env, candidate, initial, *step)
                        check(step[0], observed)
                        if i >= 2:
                            timings[step[0]].append(round(ms, 4))
    if capture:
        return actual
    if set(actual) != set(expected):
        raise SystemExit("case set changed")
    result = dict(passed=len(actual), groups=len(cases()), target=str(candidate or "python -I -B"),
                  python=platform.python_version(), os=platform.system(), kernel=platform.release(),
                  machine=platform.machine(), cpus=os.cpu_count())
    if runs:
        result.update(warmups=2, samples=runs, milliseconds={})
        for name, values in timings.items():
            ordered = sorted(values)
            result["milliseconds"][name] = {
                **{f"p{q}": ordered[math.ceil(runs * q / 100) - 1] for q in (50, 90, 95)},
                "min": ordered[0], "max": ordered[-1], "raw": values}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-bin", type=Path, help="trusted executables, launched directly")
    parser.add_argument("--bench", type=int, default=0, metavar="N")
    parser.add_argument("--capture", action="store_true", help="print reference observations for review")
    opts = parser.parse_args()
    if opts.bench < 0 or (opts.capture and (opts.bench or opts.candidate_bin)):
        parser.error("use --capture alone, and a nonnegative sample count")
    os.umask(0o077)
    print(json.dumps(replay(opts.candidate_bin and opts.candidate_bin.resolve(), opts.bench, opts.capture),
                     indent=2, ensure_ascii=False))
