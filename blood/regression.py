"""Run the available v9 unittest cases in a disposable macOS checkout."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# These tests actually push to or merge in a fixture repo.
OMIT = """
test_hook_blocks_bad_push_and_allows_good_push
test_files_from_remote_commits_are_not_charged_when_head_moves
test_worker_changes_are_charged_when_head_moves
test_file_recreated_after_upstream_deleted_it_is_charged
test_own_pushed_commit_is_charged_after_head_returns_to_the_old_commit
test_own_commit_from_an_earlier_call_is_charged_without_a_usable_reflog_mark
test_malformed_reflog_marks_count_as_missing
test_untracked_file_deleted_during_a_merge_is_charged
test_head_move_from_local_commits_or_with_git_errors_is_still_charged
""".split()

RUN = """
import sys, unittest, re
def walk(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from walk(t)
        elif t._testMethodName not in sys.argv[4:] and re.search(sys.argv[3], t.id()):
            yield t
tests = unittest.defaultTestLoader.discover('tests', top_level_dir='.')
selected = list(walk(tests))[int(sys.argv[1])::int(sys.argv[2])]
result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(selected))
sys.exit(not result.wasSuccessful())
"""


def main():
    source = Path(sys.argv[1]).resolve()
    shard, count = sys.argv[2].split("/") if len(sys.argv)>2 else ("0", "1")
    pattern = sys.argv[3] if len(sys.argv)>3 else "."
    if not 0 <= int(shard) < int(count):
        sys.exit("Expected zero-based SHARD/COUNT")
    with tempfile.TemporaryDirectory(prefix="cb", dir="/private/tmp") as name:
        base = Path(name)
        repo = base / "repo"
        for folder in ("home", "tmp", "bin"):
            (base / folder).mkdir()
        (base / "bin/python3").symlink_to(sys.executable)
        env = dict(HOME=str(base / "home"), TMPDIR=str(base / "tmp"), PATH=f"{base}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_ALLOW_PROTOCOL="file", LC_ALL="C", PYTHONUTF8="1")
        if "--isolate-maintenance" in sys.argv[4:]:
            env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="maintenance.auto",
                       GIT_CONFIG_VALUE_0="false", GIT_CONFIG_KEY_1="gc.auto",
                       GIT_CONFIG_VALUE_1="0")
        if "--sync-maintenance" in sys.argv[4:]:
            # Keep fixture commit maintenance in the foreground so snapshots
            # cannot race a Git repack. No Git settings persist.
            env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="maintenance.autoDetach",
                       GIT_CONFIG_VALUE_0="false", GIT_CONFIG_KEY_1="gc.autoDetach",
                       GIT_CONFIG_VALUE_1="false")
        subprocess.run(["git", "clone", "-q", "--no-local", "--single-branch", str(ROOT), str(repo)],
                       check=True, env=env)
        if source != ROOT:
            shutil.copytree(source / "conductor_orca", repo / "conductor_orca", dirs_exist_ok=True)
            shutil.copytree(source / "native-bin", repo / "native-bin")
            shutil.copytree(source / "bin", repo / "bin", dirs_exist_ok=True)
            installer = Path("hooks/claude-code/install_claude_hooks.py")
            shutil.copy2(source / installer, repo / installer)
            if "--fixture-account" in sys.argv[4:]:
                sys.path.insert(0,str(Path(__file__).resolve().parent))
                from fixture_account import adapt
                adapt(Path(sys.argv[sys.argv.index("--fixture-account")+1]).resolve(),base,repo,services="--fixture-services" in sys.argv[4:])
        # Fixture-only equivalent: name the disposable file explicitly instead of --local.
        fixture = repo / "tests/test_claude_hooks.py"
        fixture.write_text(fixture.read_text().replace('"config", "--local",', '"config", "--file", ".git/config",'))
        if "--uid-account" in sys.argv[4:]:
            # Keep v9 code and assertions intact. Remove only the Python-only
            # fixture substitution on the copy, under complete /Users denial.
            assert source==ROOT and "--deny-host-inventory" in sys.argv[4:]
            account=repo/"tests/route_cli_fixture.py"
            line="    pwd.getpwuid = lambda _: SimpleNamespace(pw_dir=home)"
            original=account.read_text()
            assert original.count(line)==1
            account.write_text(original.replace(line,"    pass"))
        if "--daily-package" in sys.argv[4:]:
            if "--deny-host-inventory" not in sys.argv[4:] or "daily" not in pattern or pattern==".":
                raise ValueError("Only use the isolated daily subset")
            # Preserve every assertion. The original fixture copies only a launcher
            # and the Python package, so include the required native executable too.
            daily=repo/"tests/test_disk_gc_daily.py"
            copy="        shutil.copyfile(ROOT / 'bin/disk-gc', self.toolkit / 'bin/disk-gc')"
            text=daily.read_text()
            assert text.count(copy)==1
            if "--daily-complete" in sys.argv[4:]:
                # Stage the complete assembled artifact before running the copied
                # test's original assertions. No other working tree is mounted.
                artifact=base/"artifact"
                shutil.copytree(source,artifact,ignore=shutil.ignore_patterns(".git",".scratch","blood","__pycache__","*.pyc"))
                overlay="""
        artifact=ROOT.parent/'artifact'
        shutil.copytree(artifact,self.toolkit,dirs_exist_ok=True)
        for name in ('bin/disk-gc','ops/disk-gc-daily.sh','native-bin/disk-gc','conductor_orca/launch','hooks/claude-code/conductor-guard','libexec/conductor-memory'):
            if (artifact/name).is_file():
                assert (self.toolkit/name).read_bytes()==(artifact/name).read_bytes()
                assert (self.toolkit/name).stat().st_mode==(artifact/name).stat().st_mode
"""
                anchor="        (self.toolkit / 'config').mkdir()"
                assert text.count(anchor)==1
                daily.write_text(text.replace(anchor,anchor+overlay))
            elif source!=ROOT:
                daily.write_text(text.replace(copy,copy+"\n        (self.toolkit / 'native-bin').mkdir()\n        shutil.copy2(ROOT / 'native-bin/disk-gc',self.toolkit / 'native-bin/disk-gc')"))
            for name,command in [("ps","echo fixture"),("lsof",r"printf 'p100\000f1\000n/dev/null\000\n'")]:
                stub=base/"bin"/name
                stub.write_text("#!/bin/sh\n"+command+"\n")
                stub.chmod(0o500)
        if "--fixture-ps" in sys.argv[4:]:
            # Additional diagnostic only. Keep real lsof for synthetic open FD and cwd.
            observe = repo / "conductor_orca/disk_gc_observe.py"
            command = 'local.run("ps", "-ww", "-axo", "command=", timeout=10)'
            text = observe.read_text()
            assert text.count(command) == 1
            observe.write_text(text.replace(command, 'b"fixture\\n"'))
        profile = f'''(version 1)(allow default)
            (deny file-read* (subpath "/Users"))
            (deny file-write*)
            (allow file-write* (subpath "{base}") (literal "/dev/null") (literal "/dev/tty"))
            (deny network-outbound)
            (allow network-outbound (remote ip "localhost:*") (remote unix-socket))
            (deny network-outbound (remote ip "localhost:4318") (remote ip "localhost:6006")
                 (remote ip "localhost:3101") (remote ip "localhost:31400"))
            (deny process-exec (subpath "/Applications/Orca.app"))'''
        if "--deny-host-inventory" in sys.argv[4:]:
            profile+='(deny process-exec (literal "/bin/ps") (literal "/usr/bin/ps") (literal "/usr/sbin/lsof"))'
        return subprocess.call(["sandbox-exec", "-p", profile, sys.executable, "-B", "-s", "-c", RUN, shard, count, pattern, *OMIT],
                               cwd=repo, env=env, stdin=subprocess.DEVNULL)


if __name__ == "__main__":
    sys.exit(main())
