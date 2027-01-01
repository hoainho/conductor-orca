"""Cross-check error handling across all entrypoints and fixture-only state transitions."""
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/compatibility"))
import run as fixture
from surface import COMMANDS

EXTRA = [
    "alias-guard nonexistent .",
    "context-pack nonexistent fixture --task missing",
    "disk-gc sweep --approve-file missing",
    "dispatch --profile fixture --item 0 --task-json missing --spec-file missing --repo fixture --dry-run",
    "dispatch handoff --worktree fixture --dispatch fixture --task fixture --checkpoint missing --dry-run --credential-id 0",
    "dispatch claim-recover --profile fixture --item 0 --lineage fixture --task fixture --round 1 --evidence missing --dry-run",
    "install-pre-push .",
    "install-claude-hooks missing --launch-env {}",
    "observer-run --profile test --model-requested example/test --harness omp --bot fixture --role implement --task task --item 1 -- nonexistent --continue",
    "route-decision record --task missing --profile fixture --item 0 --repo fixture --worktree new-child --spec-file missing --selector fake/model:high --approver owner --reason fixture --dry-run",
    "conductor-install plan --target missing",
    "jev-ask --questions missing",
    "ledger-span --ledger missing --results missing --state local-state.json --endpoint invalid",
    "model-route --task invalid.json",
    "report-glue --in report.json --kind worker_to_bot --dry-run --json",
    "reserve-override list",
    "observer-check --seen seen.json --ledger missing --omp-sessions empty --claude-projects empty",
    "session-report --as-of 2026-11-24T00:00:00Z --ledger missing --omp-sessions empty --claude-projects empty",
    "observer-scan --seen seen.json --ledger empty.jsonl --omp-sessions empty --claude-projects empty",
    "session-report --as-of 2026-11-24T00:00:00Z --ledger empty.jsonl --omp-sessions empty --claude-projects empty",
    "new-profile BAD --root sandbox --bot fixture",
    "new-profile sample --root sandbox --bot fixture",
    "new-profile sample --root sandbox --bot fixture --apply",
    "new-profile sample --root sandbox --bot fixture --apply",
]


def exercise(root, launch=None):
    observations = []
    with tempfile.TemporaryDirectory(prefix="paired fixture ") as name:
        home = Path(name).resolve()
        env = fixture.setup(home)
        env.update(NANO_BRAIN_URL="fixture://invalid", OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="fixture://invalid",
                   ALIASES_JSON=str(home / "policy/aliases.json"), COLUMNS="160")
        (home / "empty.jsonl").touch()
        (home / "empty").mkdir()
        initial = fixture.snapshot(home)
        try:
            fixture.ROOT = root
            commands = [f"{tool} --fixture-invalid-option" for tool in COMMANDS] + EXTRA
            for i, command in enumerate(commands):
                observation, _ = fixture.invoke(home, env, root / launch if launch else None, initial, str(i), command, {})
                if i < len(COMMANDS):
                    assert observation["exit"] and not observation["calls"] and not observation["state"], command
                value = json.dumps(observation, ensure_ascii=False).replace(str(home), "<home>")
                observations.append(json.loads(value))
        finally:
            fixture.ROOT = ROOT
    return observations


if __name__ == "__main__":
    os.umask(0o077)
    ref = exercise(ROOT)
    for launch in [None, "bin", "native-bin"]:
        candidate = exercise(Path(sys.argv[1]).resolve(), launch)
        for expected, actual in zip(ref, candidate, strict=True):
            diff = [k for k in expected if expected[k] != actual[k]]
            if diff:
                raise SystemExit(f"mismatch for {launch} in {expected['argv']}: {diff}")
        print(launch or "compatibility", len(candidate), "matched")
    print("invalid argument refusals", len(COMMANDS))
    for row in ref[len(COMMANDS):]:
        print(row["argv"][0], "exit", row["exit"], "calls", len(row["calls"]), "state paths", len(row["state"]))
