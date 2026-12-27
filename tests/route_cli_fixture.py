"""Run route CLI entrypoints with a disposable OS-account home, independent of the child's HOME."""
import os
import platform
import pwd
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace


def main():
    home, command, *args = sys.argv[1:]
    root = Path(__file__).resolve().parents[1]
    pwd.getpwuid = lambda _: SimpleNamespace(pw_dir=home)
    sys.path.insert(0, str(root))
    if command == "dispatch":
        from conductor_orca import dispatch

        run = dispatch._run

        def child(cmd, spec=None, env=None, **kwargs):
            if cmd[:4] == [sys.executable, "-I", "-B", root / "bin/model-route"]:
                cmd = [*cmd[:3], __file__, home, "model-route", *cmd[4:]]
            return run(cmd, spec, env, **kwargs)

        dispatch._run = child
        if "FAKE_TURN_PROJECTIONS" in os.environ:
            now = 0

            def sleep(seconds):
                nonlocal now
                now += seconds

            dispatch.time = SimpleNamespace(monotonic=lambda: now, sleep=sleep)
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
