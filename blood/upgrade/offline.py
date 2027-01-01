"""Smoke-test a packaged checkout without a running service or user configuration."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from standalone_build import COMMANDS


def check(kit, root):
    env = dict(HOME=str(root), TMPDIR=str(root), PATH="/usr/bin:/bin:/usr/sbin:/sbin",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")

    def run(*args, code=0):
        result = subprocess.run(args, cwd=root, env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode == code, (args, result.returncode, result.stdout, result.stderr)
        return result.stdout

    assert len(set(COMMANDS)) == 24
    assert {p.name for p in (kit / "native-bin").iterdir()} == set(COMMANDS)
    for name in COMMANDS:
        assert name in run(kit / "bin" / name, "--help"), name
    installer = kit / "bin/conductor-install"
    help_text = run(installer, "--help-management")
    assert "NanoBrain" in help_text and "--upgrade-from" in help_text and "--rollback-to" in help_text
    assert run(sys.executable, "-IBS", installer, "--help-management") == help_text
    target = root / "test project"
    run("git", "init", "-q", target)
    fixtures = kit / "tests/fixtures"
    for op in ("plan", "install"):
        reply = json.loads(run(installer, op, "--target", target, "--policy-dir", fixtures / "policy",
                               "--omp-config", fixtures / "omp.yml", code=3))
        assert reply["verdict"] == "missing_prerequisite" and "CONDUCTOR_MEMORY_PORT" in reply["error"]
        assert {p.name for p in target.iterdir()} == {".git"}
    print("24 launchers, management help, Python shim and missing NanoBrain checks passed")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run without -O to enable package assertions")
    with tempfile.TemporaryDirectory(prefix="cb-offline-") as directory:
        check(Path(sys.argv[1]).resolve(), Path(directory))
