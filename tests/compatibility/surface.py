"""Print parser synopses for reviewed entrypoints only. No probes or action modes."""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = """
alias-guard conductor-install context-pack disk-gc dispatch install-claude-hooks
install-pre-push jev-ask ledger-append ledger-span model-route new-profile observer-check
observer-run observer-scan pick policy-check quota-alert quota-gate report-check report-glue
reserve-override route-decision session-report
""".split()
MODES = {
    "conductor-install": "detect plan install verify uninstall",
    "disk-gc": "worktrees sweep",
    "dispatch": "handoff claim-recover",
    "ledger-append": "result",
    "reserve-override": "add list remove",
    "route-decision": "record",
}


def main():
    if set(COMMANDS) != {path.name for path in (ROOT / "bin").iterdir() if path.is_file()}:
        raise SystemExit("bin inventory changed, review before adding commands")
    with tempfile.TemporaryDirectory() as temp:
        env = dict(HOME=temp, TMPDIR=temp, PATH=temp, COLUMNS="160", LC_ALL="C")
        for tool in COMMANDS:
            for args in [[], *([mode] for mode in MODES.get(tool, "").split())]:
                command = [sys.executable, "-I", "-B", ROOT / "bin" / tool, *args, "--help"]
                child = subprocess.run(command, cwd=temp, env=env, stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True, check=True, timeout=10)
                if child.stderr or not child.stdout.startswith("usage:") or list(Path(temp).iterdir()):
                    raise SystemExit(f"unexpected help behavior for {tool} {args}")
                print(" ".join(child.stdout.split("\n\n", 1)[0].split()))


if __name__ == "__main__":
    main()
