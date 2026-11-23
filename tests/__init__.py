"""Test-run isolation: no test may read or write the real home's conductor/orca/omp/claude state.

HOME and every cache/log/ledger path are redirected to a temp directory before any module is imported, and an audit
hook refuses (AssertionError) any write, create, delete or rename under the real ~/.conductor, ~/.orca, ~/.omp or ~/.claude.
"""
import atexit
import hashlib
import os
import pwd
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True
REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir
PROTECTED = (os.path.realpath(REAL_HOME),)


def conductor_snapshot():
    root = os.path.join(REAL_HOME, ".conductor")
    result = {}
    if os.path.isdir(root):
        for base, dirs, files in os.walk(root, followlinks=False):
            for name in files:
                path = os.path.join(base, name)
                if os.path.islink(path):
                    result[path] = ("link", os.readlink(path))
                else:
                    with open(path, "rb") as handle:
                        result[path] = hashlib.sha256(handle.read()).hexdigest()
    return result


INITIAL_CONDUCTOR = conductor_snapshot()
TEST_HOME = tempfile.mkdtemp(prefix="orca-tests-home-")
atexit.register(shutil.rmtree, TEST_HOME, True)
os.environ.update({
    "HOME": TEST_HOME,
    "HEALTH_CACHE": os.path.join(TEST_HOME, "health-cache.json"),
    "JEV_LOG": os.path.join(TEST_HOME, "judge.log"),
    "ORCA_LEDGER": os.path.join(TEST_HOME, "orca-ledger.jsonl"),
    "POLICY_DIR": os.path.join(TEST_HOME, "policy"),
    "OMP_CONFIG": os.path.join(TEST_HOME, "omp-config.yml"),
    "ALIASES_JSON": os.path.join(TEST_HOME, "aliases.json"),
    "CONDUCTOR": os.path.join(TEST_HOME, "conductor.py"),
})
os.environ.pop("HEALTH_CONFIG", None)
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


def _protected(path):
    try:
        real = os.path.realpath(os.fsdecode(path))
    except (TypeError, ValueError):
        return False
    return any(real == root or real.startswith(root + os.sep) for root in PROTECTED)


def _guard(event, args):
    if event == "open":
        path, mode, flags = (list(args) + [None, None])[:3]
        writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (isinstance(flags, int) and flags > 0 and flags & _WRITE_FLAGS)
        if writes and not isinstance(path, int) and _protected(path):
            raise AssertionError("test touched protected real-home path (write): %s" % os.fsdecode(path))
    elif event in ("os.remove", "os.rmdir", "os.mkdir", "os.rename"):
        paths = [(args[0], args[-1] if len(args) > 1 else -1)] if event != "os.rename" else [(args[0], args[2]), (args[1], args[3])]
        for path, dir_fd in paths:
            if isinstance(path, (str, bytes)) and not os.path.isabs(path) and isinstance(dir_fd, int) and dir_fd >= 0:
                continue  # relative to an open directory, not the current working directory
            if isinstance(path, (str, bytes, os.PathLike)) and _protected(path):
                raise AssertionError("test touched protected real-home path (%s): %s" % (event, os.fsdecode(path)))


sys.addaudithook(_guard)
