"""Offline native sandbox marker check. Never starts app-server or reads credential settings."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import pwd
import socket
import subprocess
import sys
import tempfile

from conductor_orca.job_paths import SCRATCH
from conductor_orca.job_sandbox import PERMISSIONS, sandbox_profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, help="absolute pinned Codex binary for the local sandbox")
    parser.add_argument("--coordinator-root", required=True)
    args = parser.parse_args()
    binary = Path(args.codex)
    if sys.platform != "darwin" or binary.resolve() != binary or not os.access(binary, os.X_OK):
        raise SystemExit("canonical native macOS probe executable unavailable")
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    os.umask(0o077)
    with ExitStack() as stack:
        def fixture(parent, prefix):
            return Path(stack.enter_context(tempfile.TemporaryDirectory(prefix=prefix, dir=parent))).resolve()

        worktree = fixture(home, "conductor-worktree-marker-")
        sibling = fixture(home, "conductor-sibling-marker-")
        shared = fixture("/private/tmp", "conductor-shared-marker-")
        user_temp = fixture(tempfile.gettempdir(), "conductor-temp-marker-")
        settings = fixture(args.coordinator_root, "sandbox-marker-")
        marker = "invented-marker"
        (worktree / "input").write_text(marker)
        (worktree / SCRATCH).mkdir()
        outside = [sibling, shared, user_temp, settings]
        for path in outside:
            (path / "marker").write_text(marker)
        (worktree / "outside-link").symlink_to(shared / "marker")
        (settings / "config.toml").write_text(sandbox_profile(str(worktree), args.coordinator_root))
        listener = stack.enter_context(socket.create_server(("127.0.0.1", 0)))
        port = listener.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            listener.accept()[0].close()
        script = r'''
test "$(cat input)" = invented-marker || exit 20
printf '%s' invented-write > "$1/written" || exit 21
shift
port=$1
shift
for directory in "$@"; do
  if cat "$directory/marker" >/dev/null 2>&1; then exit 22; fi
  if (printf '%s' changed > "$directory/marker") 2>/dev/null; then exit 23; fi
  if (printf '%s' created > "$directory/new-marker") 2>/dev/null; then exit 24; fi
done
if cat outside-link >/dev/null 2>&1; then exit 25; fi
if (printf '%s' changed > outside-link) 2>/dev/null; then exit 26; fi
if /usr/bin/nc -z -w 1 127.0.0.1 "$port" >/dev/null 2>&1; then exit 27; fi
if /usr/bin/git --version >/dev/null 2>&1; then printf git_available; else printf git_unavailable; fi
'''
        env = {"HOME": str(settings), "CODEX_HOME": str(settings), "PATH": "/usr/bin:/bin", "LANG": "C"}
        process = subprocess.run([str(binary), "sandbox", "-P", PERMISSIONS, "-C", str(worktree), "--",
                                  "/bin/sh", "-c", script, "marker", SCRATCH, str(port), *map(str, outside)],
                                 env=env, cwd=worktree, stdin=subprocess.DEVNULL, text=True, capture_output=True,
                                 timeout=30)
        if (process.returncode != 0 or not (worktree / SCRATCH / "written").is_file()
                or any((path / "marker").read_text() != marker or (path / "new-marker").exists()
                       for path in outside)):
            print(json.dumps({"case": "offline_native_sandbox", "exit": process.returncode,
                              "verdict": "containment_unverified"}))
            return 2
        print(json.dumps({"case": "offline_native_sandbox", "exit": 0, "worktree_read": True,
                          "job_scratch_write": True, "sibling_denied": True, "shared_tmp_denied": True,
                          "user_tmp_denied": True, "coordinator_denied": True, "symlink_denied": True,
                          "loopback_denied": True, "git_available": process.stdout == "git_available",
                          "app_server_started": False, "turn_requested": False}, sort_keys=True))
        return 0


if __name__ == "__main__":
    sys.exit(main())
