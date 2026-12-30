"""Run route CLI entrypoints with a disposable OS-account home, independent of the child's HOME."""
from datetime import datetime
import http.client
import json
import os
import platform
import pwd
import runpy
import sys
import time
from pathlib import Path
from types import SimpleNamespace


def fail_after_start(fault, dispatch, home):
    """Break one step after Orca accepted the worker: the receipt pipe, the ledger row or a guard's cleanup."""
    if fault == "print":                                                        # a real pipe nobody reads any more
        reader, writer = os.pipe()
        os.close(reader)
        os.dup2(writer, 1)
    if "ledger" in fault:
        def append(row):
            raise OSError(28, "disk full")

        dispatch.ledger.append_record = append
    if fault == "provenance":                                                   # the ledger re-raises this for a policy it cannot read
        def provenance(*args):
            raise TypeError("policy is not an object")

        dispatch.ledger._provenance = provenance
    if "guard" in fault:
        close, guard = os.close, os.stat(Path(home) / ".conductor/repair-rounds")

        def failing(fd):
            broken = os.path.samestat(os.fstat(fd), guard)
            close(fd)
            if broken:
                raise RuntimeError if "runtime" in fault else OSError(5, "guard close failed")

        os.close = failing


def fail_after_terminal(fault, dispatch, home):
    """Break one step between the terminal create and worker-start: the output pipe or the receipt claim."""
    if fault == "consume":
        def link(*args, **kwargs):
            raise OSError(28, "disk full")

        os.link = link
    else:
        fail_after_start(fault, dispatch, home)


def main():
    home, command, *args = sys.argv[1:]
    root = Path(__file__).resolve().parents[1]
    pwd.getpwuid = lambda _: SimpleNamespace(pw_dir=home)
    sys.path.insert(0, str(root))
    if command == "dispatch":
        from conductor_orca import dispatch

        connect = http.client.HTTPConnection.connect

        def local_connect(connection):
            if (connection.host, connection.port) == ("127.0.0.1", 3101):
                if "FIXTURE_RECALL_PORT" not in os.environ:
                    raise ConnectionRefusedError("No fixture NanoBrain")
                connection.port = int(os.environ["FIXTURE_RECALL_PORT"])
            return connect(connection)

        http.client.HTTPConnection.connect = local_connect

        run = dispatch._run
        if expiry := os.environ.get("FIXTURE_OWNER_EXPIRES"):
            clock, expires = time.time, datetime.fromisoformat(expiry).timestamp()
            calls = Path(os.environ["OWNER_CALLS"])
            after = int(os.environ.get("FIXTURE_OWNER_EXPIRES_AT_CALL", "2"))
            time.time = lambda: expires if calls.exists() and len(calls.read_text().splitlines()) >= after else clock()

        def child(cmd, spec=None, env=None):
            if cmd[0] == root / "bin/quota-gate" and (target := os.environ.get("FIXTURE_QUOTA_TARGET")):
                options = {key: cmd[cmd.index("--" + key) + 1] for key in ("role", "family", "current")}
                return SimpleNamespace(returncode=0, stdout=json.dumps(
                    dict(options, schema=1, action="handoff", target=target, reason="fixture")))
            if cmd[:4] == [sys.executable, "-I", "-B", root / "bin/model-route"]:
                cmd = [*cmd[:3], __file__, home, "model-route", *cmd[4:]]
                result = run(cmd, spec, env)
                reason, refusal = os.environ.get("FIXTURE_OTHER_OWNER_REASON"), os.environ.get("FIXTURE_ROUTE_REFUSAL")
                selector = os.environ.get("FIXTURE_ROUTE_SELECTOR")
                if result.returncode == 4 and (reason or refusal or selector):
                    route = json.loads(result.stdout)
                    if reason:
                        route["escalation_reasons"].append(reason)
                    if refusal:
                        route["refusal_reasons"] = [refusal]
                    if selector:
                        route["selector"] = selector
                    result.stdout = json.dumps(route)
                return result
            result = run(cmd, spec, env)
            if cmd[1:3] == ["orchestration", "worker-start"] and (fault := os.environ.get("FIXTURE_START_FAULT")):
                fail_after_start(fault, dispatch, home)
            if cmd[1:3] == ["terminal", "create"] and (fault := os.environ.get("FIXTURE_TERMINAL_FAULT")):
                fail_after_terminal(fault, dispatch, home)
            return result

        dispatch._run = child
        if "FIXTURE_HOOK_MARK_FAULT" in os.environ:                             # its warning can meet a closed stderr
            def hook_mark():
                raise BrokenPipeError(32, "Broken pipe")

            dispatch._hook_flags_start = hook_mark
        if "FIXTURE_EXACT_OMP_SHA" in os.environ:
            dispatch._EXACT_PLATFORM = sys.platform, platform.machine()
            dispatch._EXACT_OMP_SHA = os.environ["FIXTURE_EXACT_OMP_SHA"]
        if "FIXTURE_EXACT_OMP_SHA" in os.environ or "FIXTURE_PLAN_OMP" in os.environ:
            dispatch._exact_running = lambda pid, argv: pid == 424242 and Path(argv[0]).parent == Path(home).resolve()
    script = str(root / "bin" / command)
    sys.argv = [script, *args]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
