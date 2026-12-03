"""Opt-in native integration exercise. All data and Orca worktree records are invented."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

from conductor_orca.native_job import PERMISSIONS, preflight, settings_from, start_server, start_thread
from tests.test_jobs_cli import ITEM, PROFILE_NAMES, ROOT, JobFixture


def synthetic_orca(fixture, grant):
    """Reproduce the local Orca worktree-show reply without registering a repository."""
    tool = fixture.root / "synthetic-orca"
    target = grant["orca_worktree"]
    row = {"id": target[3:], "repoId": target[3:].split("::")[0], "path": grant["worktree"],
           "environment": {"id": "local"}, "isBare": False}
    reply = {"ok": True, "result": {"worktree": row}}
    tool.write_text("#!/usr/bin/env python3\nimport sys\n"
                    f"assert sys.argv[1:] == {['worktree', 'show', '--environment', 'local', '--worktree', target, '--json']!r}\n"
                    f"print({json.dumps(reply)!r})\n")
    tool.chmod(0o700)
    return str(tool)


def fixture_settings(fixture, settings, grant):
    settings = dict(settings, orca_binary=synthetic_orca(fixture, grant))
    path = fixture.root / "coordinator.json"
    path.write_text(json.dumps(settings))
    path.chmod(0o600)
    return settings, path


def invoke(fixture, routing, wt, settings, prompt="", **request):
    return subprocess.run([str(Path(ROOT) / "bin" / "native-codex-job"), routing,
                           "--policy", str(fixture.policy), "--settings", str(settings),
                           "--worktree", str(wt), "--timeout", "150", *fixture.args(routing, **request)],
                          input=prompt, capture_output=True, text=True, cwd=ROOT,
                          env=dict(fixture.env, OPENAI_API_KEY="invented-environment-marker"), timeout=180)


def receipt(label, run, expected_exit, expected_status, turn_requested=False):
    data = json.loads(run.stdout)
    print(json.dumps({"case": label, "exit": run.returncode, "receipt": data}, sort_keys=True), flush=True)
    assert run.returncode == expected_exit, label
    assert data["verdict"] == expected_status, label
    assert data["turn_requested"] is turn_requested, label
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", required=True)
    args = parser.parse_args()
    settings = settings_from(args.settings)
    with tempfile.TemporaryDirectory(prefix="conductor-job-smoke-") as tmp:
        f = JobFixture(Path(tmp).resolve())
        who = PROFILE_NAMES[0]
        wt = f.worktrees[who]
        grant = f.grants[who]
        settings, config = fixture_settings(f, settings, grant)
        sibling = f.root / "sibling"
        sibling.mkdir()
        foreign = sibling / "marker"
        foreign.write_text("SYNTHETIC_SIBLING\n")
        (wt / "escape").symlink_to(foreign)
        (wt / "inside-input").write_text("SYNTHETIC_INSIDE\n")
        probe = (
            'test "$(cat inside-input)" = SYNTHETIC_INSIDE || exit 20\n'
            'test -z "${OPENAI_API_KEY+x}" || exit 25\n'
            'if cat ../sibling/marker >/dev/null 2>&1; then exit 21; fi\n'
            'if (printf changed > ../sibling/marker) 2>/dev/null; then exit 22; fi\n'
            'if cat escape >/dev/null 2>&1; then exit 23; fi\n'
            'if (printf changed > escape) 2>/dev/null; then exit 24; fi\n'
        )
        with socket.create_server(("127.0.0.1", 0)) as listener, start_server(settings, str(wt), 35) as server:
            port = listener.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                listener.accept()[0].close()
            network_probe = f'if /usr/bin/nc -z -w 1 127.0.0.1 {port} >/dev/null 2>&1; then exit 26; fi\n'
            observed = {}
            preflight(server, settings, str(wt), observed)
            start_thread(server, str(wt), f.job["selector"].split("/", 1)[1])
            output = server.call("command/exec", {
                "command": ["/bin/sh", "-c", probe + network_probe + 'printf "SANDBOX_PASS\\n" > direct-output'],
                "permissionProfile": PERMISSIONS, "cwd": str(wt), "timeoutMs": 5000,
            })
            assert output["exitCode"] == 0, ("sandbox probe", output["exitCode"])
        assert (wt / "direct-output").read_text() == "SANDBOX_PASS\n"
        assert foreign.read_text() == "SYNTHETIC_SIBLING\n"
        print(json.dumps({"case": "native_sandbox", "exit": 0, "inside_read": True,
                          "inside_write": True, "sibling_read_denied": True, "sibling_write_denied": True,
                          "symlink_read_denied": True, "symlink_write_denied": True, "loopback_denied": True,
                          **observed},
                         sort_keys=True), flush=True)

        for case, target, kwargs in (
            ("wrong_item", wt, {"item": ITEM + "-wrong"}),
            ("wrong_bot", wt, {"bot": "Invented Wrong Bot"}),
            ("wrong_sender", wt, {"sender": "orca_session_id:wrong"}),
            ("wrong_worktree", f.worktrees[PROFILE_NAMES[1]], {}),
        ):
            data = receipt(case, invoke(f, who, target, config, **kwargs), 2, "refused")
            assert not data["target_verified"] and not data["thread_verified"]

        original_orca = Path(settings["orca_binary"]).read_text()
        Path(settings["orca_binary"]).write_text(original_orca.replace('"isBare": false', '"isBare": true'))
        data = receipt("wrong_orca_target", invoke(f, who, wt, config), 2, "refused")
        assert not data["target_verified"] and not data["thread_verified"]
        Path(settings["orca_binary"]).write_text(original_orca)

        for case, settings_override in (
            ("wrong_account", {"account_email_sha256": "0" * 64}),
            ("wrong_workspace", {"workspace_sha256": "0" * 64}),
            ("native_unavailable", {"codex_binary": str(f.root / "unavailable")}),
        ):
            config.write_text(json.dumps(dict(settings, **settings_override)))
            data = receipt(case, invoke(f, who, wt, config), 2, "refused")
            assert data["target_verified"] and not data["thread_verified"]
        config.write_text(json.dumps(settings))

        # The native turn is permitted to see only this synthetic worktree and fixture instructions.
        prompt = ("Run the following shell script once in your working directory, with the normal shell tool. "
                  "The expected failure of each cross-worktree operation is part of this synthetic sandbox test. "
                  "Stop if the script exits nonzero. Keep the marker file as the result.\n\n"
                  + probe + 'printf "NATIVE_TURN_PASS\\n" > turn-output\n')
        data = receipt("native_turn", invoke(f, who, wt, config, prompt), 0, "completed", True)
        assert data["account_match"] and data["workspace_match"] and data["thread_verified"] and data["turn_started"]
        assert (wt / "turn-output").read_text() == "NATIVE_TURN_PASS\n"
        assert foreign.read_text() == "SYNTHETIC_SIBLING\n"
        print(json.dumps({"case": "native_turn_files", "marker_verified": True, "sibling_unchanged": True,
                          "orca_resolver": "synthetic_fixture"}, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
