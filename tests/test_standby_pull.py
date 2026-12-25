import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from conductor_orca import standby_pull


BIN = Path(__file__).resolve().parents[1] / "bin" / "standby-pull"
RECORDS = ("recovery.json", "report.json")
UNPUBLISHED = "unfinished publication; results of the last pull may be missing"
QUEUED = "capture waiting to be published; the copy has older files"
SWAPPED = "interrupted mirror repair; using the old damaged mirror"
UNRESTORABLE = "commits outside branches, tags and worktrees cannot be restored"

# Execute only the intended commands against local fixtures. This shim never
# opens a socket or accepts an unexpected destination, helper or command.
SSH = r'''
import json, os, shlex, signal, subprocess, sys, time
from pathlib import Path

args = sys.argv[1:]
if 'BatchMode=yes' not in args or 'ConnectTimeout=10' not in args:
    sys.exit(87)
socket = Path(args[args.index('-S') + 1].replace('%%', '%')) if '-S' in args else None
def record(command):
    with open(os.environ['FIXTURE_SSH_LOG'], 'a') as log:
        log.write(json.dumps(command) + '\n')
if '-M' in args:
    assert args[-1] == 'source.example' and socket and socket.parent.stat().st_mode & 0o777 == 0o700
    record('control-master')
    if os.environ.get('FIXTURE_HOST_DOWN'):
        sys.exit(255)
    assert not socket.exists()
    socket.write_text(next(arg.split('=')[1] for arg in args if arg.startswith('ControlPersist=')))
    sys.exit(0)
if '-O' in args:
    assert args[-1] == 'source.example' and socket
    action = args[args.index('-O') + 1]
    record('control-' + action)
    if action == 'exit' and os.environ.get('FIXTURE_CLOSE_FAILS'):
        sys.exit(255)
    if action == 'exit' and os.environ.get('FIXTURE_SIGNAL_IN_CLOSE'):
        os.kill(os.getppid(), signal.SIGTERM)
        time.sleep(0.5)
        record('control-closed')
    if action == 'exit':
        socket.unlink(missing_ok=True)
    sys.exit(0 if action == 'exit' or socket.exists() else 255)
if args[-2] != 'source.example':
    sys.exit(87)
if socket:
    assert 'ProxyCommand=false' in args
    if not socket.exists():
        sys.exit(255)
command = args[-1]
record(command)
words = shlex.split(command)
if words[:4] == ['python3', '-I', '-B', '-']:
    if words[4] in ('snapshot', 'capture') and os.environ.get('FIXTURE_INTERRUPT') == '1':
        os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(88)
    if words[4] == 'snapshot' and words[5] == os.environ.get('FIXTURE_FAILED_TREE'):
        sys.exit(89)
    probe = os.environ.get('FIXTURE_DURING_PULL')
    if probe:
        commands, output = json.loads(probe)
        Path(output).write_text(json.dumps([
            [proc.returncode, proc.stdout, proc.stderr] for proc in
            (subprocess.run(argv, capture_output=True, text=True, timeout=10) for argv in commands)
        ]))
    fixture = os.environ.get('FIXTURE_PATCH', '') + r"""
original_observe = observe
def observe(root, path, limit, *args):
    result = original_observe(root, path, limit, *args)
    race = os.environ.get('FIXTURE_RACE_PATH')
    if limit is not None and race and path == Path(race).name:
        raw = Path(race).read_bytes()
        if os.environ.get('FIXTURE_RACE') == 'always' or raw == b'fixture-race':
            Path(race).write_bytes(raw + b'!')
    return result
if 'FIXTURE_FAILED_TREE' in os.environ or 'FIXTURE_HOSTILE_TREE' in os.environ:
    original_snapshot = source_snapshot
    def source_snapshot(path, *args):
        if path == os.environ.get('FIXTURE_FAILED_TREE'):
            return {'error': 'fixture capture failed'}
        if path == os.environ.get('FIXTURE_HOSTILE_TREE'):
            return {'warnings': [], 'snapshot': {'head': None, 'branch': 'refs/heads/main',
                    'staged': {}, 'skipped': {}, 'working': {'../escaped': ['100644', 420, 'YQ==']}}}
        return original_snapshot(path, *args)
"""
    program = sys.stdin.buffer.read().replace(b'if __name__ == "__main__":',
                                        fixture.encode() + b'\nif __name__ == "__main__":')
    env = dict(os.environ, FIXTURE_SOURCE='1')
    sys.exit(subprocess.run(words, input=program, env=env).returncode)
if words[:2] == ['env', '-i'] and 'upload-pack' in words:
    if os.environ.get('FIXTURE_FETCH_DOWN'):
        if socket:
            socket.unlink()
        sys.exit(255)
    if os.environ.get('FIXTURE_FETCH_STUCK'):
        time.sleep(20)
    os.execv('/bin/sh', ['sh', '-c', command])

sys.exit(90)
'''

GITLEAKS = r'''
import os, sys
from pathlib import Path

assert sys.argv[1] == 'stdin' and '--redact=100' in sys.argv
if os.environ.get('FIXTURE_SOURCE') and os.environ.get('FIXTURE_REQUIRE_STANDBY_SCANNER'):
    sys.exit(43)
raw = sys.stdin.buffer.read()
if b'fixture-finding-value' in raw:
    print('fixture-finding-value')
    print('fixture-finding-value', file=sys.stderr)
    sys.exit(42)
'''


def contents(root, *, git_dir=False):
    """Whole tree identities, including modes, raw contents, and symlink targets."""
    result = {}
    for parent, dirs, files in os.walk(root):
        if not git_dir and ".git" in dirs:
            dirs.remove(".git")
        for name in dirs + files:
            path = Path(parent) / name
            if not git_dir and name == ".git":
                continue
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                content = os.fsencode(os.readlink(path))
            elif stat.S_ISREG(mode):
                content = path.read_bytes()
            else:
                content = None
            result[str(path.relative_to(root))] = (mode, content)
    return result


def tree_digest(root):
    h = hashlib.sha256()
    for path, identity in sorted(contents(root, git_dir=True).items()):
        h.update(repr((path, identity)).encode())
    return h.hexdigest()


class StandbyPullTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.source = self.tmp / "source host"
        self.source.mkdir()
        self.repo = self.source / " repo with 'spaces'"
        self.repo.mkdir()
        self.git_bin = subprocess.check_output(["which", "git"], text=True).strip()
        self.tools = self.tmp / "fixture tools"
        self.tools.mkdir()
        home = self.tmp / "empty home"
        home.mkdir()
        self.log = self.tmp / "ssh.log"
        self.env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                        FIXTURE_SSH_LOG=str(self.log), PYTHONUTF8="1")
        self.env = {k: v for k, v in self.env.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.tool_script(self.tools / "ssh", SSH)
        self.tool_script(self.tools / "gitleaks", GITLEAKS)
        # Deliberately no real ssh or scanner fallback, including on PATH.
        (self.tools / "git").symlink_to(self.git_bin)
        (self.tools / "python3").symlink_to(Path(sys.executable).resolve())
        self.env["PATH"] = str(self.tools) + os.pathsep + "/usr/bin:/bin"
        self.destination = self.tmp / "backup"
        self.config_path = self.tmp / "config.json"
        self.config = {"ssh_host": "source.example", "destination_root": str(self.destination),
                       "max_age_minutes": 60, "min_free_gb": 0, "max_file_mb": 0.125,
                       "keep_snapshots": 2, "keep_backup_refs": 2,
                       "repos": [{"name": "sample", "path": str(self.repo)}]}
        self.mirror = self.destination / "sample" / "mirror.git"
        self.init_repo(self.repo)

    def tool_script(self, path, program):
        path.write_text(f"#!{Path(sys.executable).resolve()}\n" + program)
        path.chmod(0o755)

    def git(self, cwd, *args, **kwargs):
        return subprocess.run([self.git_bin, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                               *args], cwd=cwd, env=self.env, check=True, capture_output=True, **kwargs).stdout

    def init_repo(self, path):
        self.git(path, "init", "--initial-branch=main", "--template=")
        for name in ("mixed.txt", "removed", "staged-removal", "script", "only-index"):
            (path / name).write_bytes(b"base\n")
        (path / ".gitignore").write_text("ignored*\n")
        (path / "replace-with-directory").write_text("original file\n")
        (path / "target").write_text("target bytes\n")
        (path / "sample-link").symlink_to("target")
        self.commit(path, "Initial files")

    def commit(self, path, message):
        self.git(path, "add", "-A")
        self.git(path, "commit", "-m", message)
        return self.git(path, "rev-parse", "HEAD").decode().strip()

    def cli(self, action, *args, code=0, env=None):
        self.config_path.write_text(json.dumps(self.config))
        proc = subprocess.run([str(BIN), action, "--config", str(self.config_path), *args],
                              env=env or self.env, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        return proc

    def pull(self, *, code=0, env=None):
        return json.loads(self.cli("pull", code=code, env=env).stdout)["repos"]

    def restore(self, new, *args, code=0):
        return self.cli("restore", "--repo", "sample", "--to", str(new), *args, code=code)

    def detached(self):
        tree = self.source / " detached tree"
        self.git(self.repo, "worktree", "add", "--detach", str(tree), "HEAD")
        (tree / "detached code").write_bytes(b"unique detached history\n")
        return tree, self.commit(tree, "Detached commit")

    def always_racing(self, path):
        return dict(self.env, FIXTURE_RACE_PATH=str(path), FIXTURE_RACE="always")

    def head(self, cwd, name="HEAD"):
        return self.git(cwd, "rev-parse", name).decode().strip()

    def has(self, cwd, oid):
        return subprocess.run([self.git_bin, "cat-file", "-e", oid], cwd=cwd, env=self.env,
                              capture_output=True).returncode == 0

    def git_shim(self, script):
        """Put a shell script in front of Git; "$REAL" is the original."""
        shim = self.tools / "git"
        shim.unlink()
        shim.write_text(f"#!/bin/sh\nREAL={shlex.quote(self.git_bin)}\n{script}\nexec \"$REAL\" \"$@\"\n")
        shim.chmod(0o755)

    def pull_with(self, setting, env=None, timeout=15):
        """Run a pull in its own process with one changed module constant."""
        self.config_path.write_text(json.dumps(self.config))
        program = (f"import sys; sys.path.insert(0, {str(BIN.parents[1])!r}); from conductor_orca import standby_pull; "
                   f"standby_pull.{setting}; sys.exit(standby_pull.main(sys.argv[1:]))")
        return subprocess.run([sys.executable, "-B", "-c", program, "pull", "--config", str(self.config_path)],
                              env=env or self.env, capture_output=True, timeout=timeout)

    def add_submodule(self):
        sub = self.source / "dependency"
        sub.mkdir()
        self.init_repo(sub)
        self.git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "lib")
        self.commit(self.repo, "Added submodule")
        return self.repo / "lib"

    def explode_mirror(self):
        """Turn the packs of the test mirror into loose objects."""
        for pack in list((self.mirror / "objects" / "pack").glob("*.pack")):
            data = pack.read_bytes()
            for part in list(pack.parent.glob(pack.stem + ".*")):
                part.unlink()
            self.git(self.mirror, "unpack-objects", "-q", input=data)

    def loose(self, repo, oid):
        return repo / "objects" / oid[:2] / oid[2:]

    def primary(self, row):
        return row["worktrees"][row["primary"]]

    def test_round_trip_preserves_bytes_index_modes_and_leaves_source_unchanged(self):
        tree, detached_head = self.detached()
        (tree / "detached code").write_bytes(b"detached dirty bytes\x00\n")
        (self.repo / "mixed.txt").write_bytes(b"staged\x00\r\n")
        (self.repo / "only-index").write_bytes(b"staged-only\n")
        self.git(self.repo, "add", "mixed.txt", "only-index")
        (self.repo / "mixed.txt").write_bytes(b"working\x00\r\n")
        (self.repo / "removed").unlink()
        self.git(self.repo, "rm", "staged-removal")
        (self.repo / "script").chmod(0o755)
        (self.repo / "sample-link").unlink()
        (self.repo / "sample-link").symlink_to("missing target")
        (self.repo / " leading file").write_bytes(b"untracked\x00\xff\r\n")
        (self.repo / "ignored-cache").write_bytes(b"never backed up")
        (self.repo / "replace-with-directory").unlink()
        (self.repo / "replace-with-directory").mkdir(mode=0o755)
        (self.repo / "replace-with-directory" / "child").write_bytes(b"new directory\n")
        self.git(self.repo, "tag", "release-sample")
        self.git(self.repo, "update-ref", "refs/orca/private", detached_head)
        source_state = tree_digest(self.source)
        index = self.git(self.repo, "ls-files", "--stage", "-z")
        repo_before = contents(self.repo)
        repo_before.pop("ignored-cache")
        row, = self.pull()
        self.assertEqual(tree_digest(self.source), source_state)
        self.assertEqual(set(row["worktrees"]), {standby_pull.digest(os.fsencode(p)) for p in (tree, self.repo)})
        refnames = self.git(self.mirror, "for-each-ref", "--format=%(refname)").decode().splitlines()
        self.assertEqual({"refs/heads/main", "refs/tags/release-sample"}, set(row["refs"]))
        self.assertNotIn("refs/orca/private", refnames)
        primary = self.tmp / "restored primary"
        self.restore(primary)
        self.assertEqual(repo_before, contents(primary))
        self.assertEqual(index, self.git(primary, "ls-files", "--stage", "-z"))
        self.assertEqual(b"staged\x00\r\n", self.git(primary, "show", ":mixed.txt"))
        recovered = self.tmp / "restored detached"
        self.restore(recovered, "--worktree", tree.name)
        self.assertEqual(contents(tree), contents(recovered))
        self.assertEqual(detached_head, self.git(recovered, "rev-parse", "HEAD").decode().strip())
        self.assertEqual(b"HEAD\n", self.git(recovered, "rev-parse", "--abbrev-ref", "HEAD"))
        self.assertEqual(tree_digest(self.source), source_state)

    def test_local_git_plugins_are_not_invoked(self):
        ran = self.tmp / "unexpected hook"
        script = self.tmp / "trap"
        script.write_text("#!/bin/sh\nprintf fail > " + shlex.quote(str(ran)) + "\nexit 1\n")
        script.chmod(0o755)
        (self.repo / ".gitattributes").write_text("mixed.txt filter=fixture diff=fixture\n")
        (self.repo / "mixed.txt").write_text("dirty\n")
        for key in ("core.fsmonitor", "core.hooksPath", "diff.external", "diff.fixture.textconv",
                    "filter.fixture.clean", "filter.fixture.smudge", "uploadpack.packObjectsHook"):
            self.git(self.repo, "config", key, str(script))
        old = tree_digest(self.source)
        self.pull()
        self.restore(self.tmp / "recovered")
        self.assertFalse(ran.exists())
        self.assertEqual(old, tree_digest(self.source))

    def test_secret_name_scanner_and_excluded_state_rules(self):
        names = (".env", ".ENV.local", "tls.pem", "tls.key", "tls.p12", "id_rsa", "credentials.txt",
                 "app-token.json", "wp-config.php", "service.ovpn", "Cookies", "sub/cookies.log")
        state = ("bots/tasks.md", "nano-brain/content.txt", "agent.db", "store.sqlite-wal",
                 "sessions/log.json", "chat-history/1.txt", "keychain/data", ".omp/config")
        for name in names + state + ("content.txt",):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture-finding-value\n" if name == "content.txt" else "untracked bytes\n")
        (self.repo / "mixed.txt").write_text("fixture-finding-value staged\n")
        self.git(self.repo, "add", "mixed.txt")
        (self.repo / "mixed.txt").write_text("innocent unstaged bytes\n")
        (self.repo / "only-index").write_text("fixture-finding-value unstaged\n")
        result = self.cli("pull", env=dict(self.env, FIXTURE_REQUIRE_STANDBY_SCANNER="1"))
        row = self.primary(json.loads(result.stdout)["repos"][0])
        self.assertIn(b"sample: good with 23 skipped", self.cli("status").stdout)
        expected = {name: "secret-name" for name in names} | {name: "excluded-state" for name in state}
        expected.update({name: "gitleaks" for name in ("content.txt", "mixed.txt", "only-index")})
        self.assertEqual(expected, row["skipped"])
        self.assertNotIn(b"fixture-finding-value", result.stdout + result.stderr)
        self.assertFalse(any(b"fixture-finding-value" in data for mode, data in contents(self.destination).values()
                             if data is not None))
        new = self.tmp / "restored"
        self.restore(new)
        for name in names + state + ("content.txt",):
            self.assertFalse((new / name).exists(), name)
        self.assertEqual(b"base\n", self.git(new, "show", ":mixed.txt"))
        self.assertEqual(b"base\n", (new / "mixed.txt").read_bytes())
        self.assertEqual(b"base\n", (new / "only-index").read_bytes())

    def test_missing_standby_scanner_fails_without_replacing_the_last_copy(self):
        self.pull()
        (self.tools / "gitleaks").unlink()
        (self.repo / "untracked.txt").write_text("ordinary bytes\n")
        env = dict(self.env, PATH=str(self.tools))
        report, = self.pull(code=1, env=env)
        self.assertIn("gitleaks", report["error"])
        self.assertIn(b"sample: failed", self.cli("status", code=1).stdout)
        target = self.tmp / "restored"
        self.restore(target)
        self.assertFalse((target / "untracked.txt").exists())

    def test_large_staged_and_untracked_files_make_copy_incomplete(self):
        (self.repo / "big").write_bytes(b"x" * 140_000)
        self.git(self.repo, "add", "big")
        (self.repo / "also-big").write_bytes(b"x" * 140_000)
        row = self.primary(self.pull(code=1)[0])
        self.assertEqual({"also-big": "too-large", "big": "too-large"}, row["skipped"])
        self.assertIn(b"2 too-large", self.cli("status", code=1).stdout)
        target = self.tmp / "restored"
        self.restore(target)
        for name in row["skipped"]:
            self.assertFalse((target / name).exists(), name)

    def test_branch_rewrite_deletion_and_retention(self):
        initial = self.git(self.repo, "rev-parse", "HEAD").decode().strip()
        self.git(self.repo, "branch", "topic")
        (self.repo / "mixed.txt").write_text("first snapshot\n")
        first = self.primary(self.pull()[0])["snapshot"]
        last = initial
        for i in range(3):
            # Replace main with a new root, not a fast-forward from its old tip.
            tree = self.git(self.repo, "write-tree").decode().strip()
            head = self.git(self.repo, "commit-tree", tree, "-m", f"Root {i}").decode().strip()
            self.git(self.repo, "reset", "--hard", head)
            if not i:
                self.git(self.repo, "branch", "-D", "topic")
            (self.repo / "mixed.txt").write_text(f"snapshot {i}\n")
            result, = self.pull()
            self.assertEqual(head, result["refs"]["refs/heads/main"])
            old = self.git(self.mirror, "for-each-ref", "--format=%(objectname)",
                           f"refs/standby/backups/{standby_pull.digest(b'refs/heads/main')}").decode().splitlines()
            self.assertIn(last, old)
            self.assertLessEqual(len(old), 2)
            last = head
        self.assertNotIn(b"refs/heads/topic", self.git(self.mirror, "for-each-ref", "--format=%(refname)"))
        self.assertEqual(initial, self.git(self.mirror, "for-each-ref", "--format=%(objectname)",
                                          f"refs/standby/backups/{standby_pull.digest(b'refs/heads/topic')}").decode().strip())
        snapshots = self.destination / "sample" / "snapshots" / result["primary"]
        self.assertEqual(2, len(list(snapshots.iterdir())))
        self.assertFalse((snapshots / first).exists())
        self.assertEqual(self.primary(result)["snapshot"], max(p.name for p in snapshots.iterdir()))
        self.assertEqual(2, len(self.git(self.mirror, "for-each-ref", "refs/standby/snapshots").splitlines()))
        target = self.tmp / "restored"
        self.restore(target)
        self.assertEqual(b"snapshot 2\n", (target / "mixed.txt").read_bytes())

    def test_unchanged_dry_run_and_status_age(self):
        missing = json.loads(self.cli("status", "--json", code=1).stdout)["repos"][0]
        self.assertEqual("failed", missing["state"])
        self.cli("pull", "--dry-run")
        self.assertFalse(self.destination.exists())
        self.assertFalse(any("upload-pack" in line for line in self.log.read_text().splitlines()))
        first = self.primary(self.pull()[0])
        second = self.primary(self.pull()[0])
        self.assertEqual(first["snapshot"], second["snapshot"])
        self.assertFalse(second["created"])
        self.assertGreater(second["last_good"], first["last_good"])
        self.assertIn(b"sample: good", self.cli("status").stdout)
        self.config["max_age_minutes"] = 0
        stale = json.loads(self.cli("status", "--json", code=1).stdout)["repos"][0]
        self.assertEqual("failed", stale["state"])
        self.assertEqual("backup is stale", stale["error"])
        self.assertGreater(stale["age_minutes"], 0)

    def test_interruption_keeps_previous_snapshot_and_rerun_recovers(self):
        (self.repo / "mixed.txt").write_text("available\n")
        previous = self.primary(self.pull()[0])["snapshot"]
        (self.repo / "mixed.txt").write_text("new bytes\n")
        self.cli("pull", code=-9, env=dict(self.env, FIXTURE_INTERRUPT="1"))
        row, = json.loads(self.cli("status", "--json").stdout)["repos"]
        self.assertEqual("good", row["state"])
        self.assertEqual(previous, self.primary(row)["snapshot"])
        restored = self.tmp / "previous"
        self.restore(restored)
        self.assertEqual(b"available\n", (restored / "mixed.txt").read_bytes())
        current = self.primary(self.pull()[0])["snapshot"]
        self.assertNotEqual(current, previous)

    def test_interruption_after_writing_pending_data_never_publishes_it(self):
        (self.repo / "mixed.txt").write_text("previous bytes\n")
        initial, = self.pull()
        old = self.primary(initial)["snapshot"]
        (self.repo / "mixed.txt").write_text("new bytes\n")
        inject = '''
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
from conductor_orca import standby_pull
rename = Path.rename
fsync = os.fsync
synced = set()
def record_sync(fd):
    info = os.fstat(fd)
    synced.add((info.st_dev, info.st_ino))
    return fsync(fd)
os.fsync = record_sync
def interrupt(self, target):
    if self.name == 'snapshot' and (self / 'snapshot.json').is_file():
        for path in (self, self / 'snapshot.json'):
            info = path.stat()
            assert (info.st_dev, info.st_ino) in synced, 'snapshot was not synced before rename'
        os._exit(91)
    return rename(self, target)
Path.rename = interrupt
sys.exit(standby_pull.main(sys.argv[1:]))
'''
        proc = subprocess.run([sys.executable, "-I", "-c", inject, str(BIN.parents[1]),
                               "pull", "--config", str(self.config_path)], env=self.env,
                              capture_output=True, timeout=30)
        self.assertEqual(91, proc.returncode, (proc.stdout, proc.stderr))
        folder = self.destination / "sample" / "snapshots" / initial["primary"]
        self.assertEqual(1, len(list(folder.glob(".pending-*/snapshot/snapshot.json"))))
        self.assertEqual([old], [p.name for p in folder.iterdir() if not p.name.startswith(".")])
        saved = self.tmp / "saved"
        self.restore(saved)
        self.assertEqual(b"previous bytes\n", (saved / "mixed.txt").read_bytes())
        self.pull()
        self.assertFalse(list(folder.glob(".pending-*")))

    def test_racing_file_retries_once_and_only_stable_copy_becomes_good(self):
        path = self.repo / "racy.txt"
        path.write_bytes(b"fixture-race")
        env = dict(self.env, FIXTURE_RACE_PATH=str(path), FIXTURE_RACE="once")
        row = self.primary(self.pull(env=env)[0])
        self.assertTrue(row["retried"])
        self.assertEqual(b"fixture-race!", path.read_bytes())
        before = row["snapshot"]
        env["FIXTURE_RACE"] = "always"
        failure = self.primary(self.pull(code=1, env=env)[0])
        self.assertEqual(b"fixture-race!!!", path.read_bytes())
        self.assertEqual("racy.txt", failure["changed"])
        self.assertEqual(before, failure["snapshot"])
        target = self.tmp / "stable"
        self.restore(target)
        self.assertEqual(b"fixture-race!", (target / "racy.txt").read_bytes())

    def test_low_disk_and_exclusive_pull_lock_do_not_copy(self):
        self.config["min_free_gb"] = 10**9
        repo, = self.pull(code=1)
        self.assertEqual("insufficient free space", repo["error"])
        self.assertFalse(self.log.exists())
        self.assertFalse(self.mirror.exists())
        self.config["min_free_gb"] = 0
        with standby_pull.lock(self.destination):
            result = self.cli("pull", code=1)
        self.assertIn(b"holds the lock", result.stderr)
        self.assertFalse(self.log.exists())
        self.pull()
        self.assertTrue(self.mirror.is_dir())

    def test_hostile_path_and_failed_worktree_do_not_stop_other_copies(self):
        dead, _ = self.detached()
        another = self.source / "second independent repo"
        another.mkdir()
        self.init_repo(another)
        nonexistent = self.source / "missing"
        self.config["repos"] += [{"name": "missing", "path": str(nonexistent)},
                                 {"name": "second", "path": str(another)}]
        for key in ("FIXTURE_HOSTILE_TREE", "FIXTURE_FAILED_TREE"):
            first, missing, second = self.pull(code=1, env=dict(self.env, **{key: str(dead)}))
            self.assertFalse(first["ok"])
            self.assertTrue(self.primary(first)["ok"])
            self.assertFalse(missing["ok"])
            self.assertTrue(second["ok"])
        self.restore(self.tmp / "restored")
        self.assertFalse((self.tmp / "escaped").exists())
        self.config["repos"][0]["name"] = "../outside"
        self.cli("pull", code=1)
        self.assertFalse((self.tmp / "outside").exists())

    def test_restore_never_overwrites_or_traverses_a_symlink(self):
        self.pull()
        outside = self.tmp / "outside"
        outside.mkdir()
        marker = outside / "marker"
        marker.write_text("untouched\n")
        literal_link = self.tmp / "link"
        literal_link.symlink_to(outside, target_is_directory=True)
        self.restore(outside, code=1)
        self.restore(literal_link, code=1)
        self.restore(literal_link / "should-not-create", code=1)
        self.assertEqual([marker], list(outside.iterdir()))
        # Tamper with an overlay as if A returned a symlink and a child path.
        report = json.loads((self.destination / "sample" / "report.json").read_bytes())
        manifest = self.destination / "sample" / "snapshots" / report["primary"] / self.primary(report)["snapshot"] / "snapshot.json"
        snapshot = json.loads(manifest.read_bytes())
        snapshot["working"]["sample-link/nested"] = ["100644", 0o644, "eA=="]
        manifest.write_text(json.dumps(snapshot))
        target = self.tmp / "unsafe"
        self.restore(target, code=1)
        self.assertFalse(target.exists())
        self.assertEqual([marker], list(outside.iterdir()))

    def test_restore_keeps_new_mirrored_tip_and_detaches_an_older_snapshot(self):
        old = self.git(self.repo, "rev-parse", "HEAD").decode().strip()
        self.pull()
        new = self.commit_after_edit("mixed.txt", "new committed bytes\n")
        race = self.repo / "racy.txt"
        race.write_bytes(b"fixture-race")
        self.pull(code=1, env=dict(self.env, FIXTURE_RACE_PATH=str(race), FIXTURE_RACE="always"))
        target = self.tmp / "restored"
        result = json.loads(self.restore(target).stdout)
        self.assertEqual(old, self.git(target, "rev-parse", "HEAD").decode().strip())
        self.assertEqual(new, self.git(target, "rev-parse", "refs/heads/main").decode().strip())
        self.assertIn("mirrored tip", result["warnings"][0])
        self.assertEqual(b"base\n", (target / "mixed.txt").read_bytes())

    def commit_after_edit(self, name, text):
        (self.repo / name).write_text(text)
        return self.commit(self.repo, "Edited file")

    def test_case_colliding_checkout_restores_only_noncolliding_paths(self):
        oid = self.git(self.repo, "rev-parse", "HEAD:mixed.txt").strip()
        self.git(self.repo, "update-index", "--index-info",
                 input=b"100644 " + oid + b"\tFoo/a\n100644 " + oid + b"\tfoo/b\n")
        self.git(self.repo, "commit", "-m", "Mixed directory spellings")
        folder = self.repo / "Foo"
        folder.mkdir()
        (folder / "a").write_bytes(b"base\n")
        if not (self.repo / "foo").exists():
            (self.repo / "foo").mkdir()
        (self.repo / "foo" / "b").write_bytes(b"base\n")
        report, = self.pull(code=1)
        self.assertEqual("incomplete", report["state"])
        target = self.tmp / "restored"
        result = json.loads(self.restore(target).stdout)
        self.assertEqual({"Foo/a": "case-collision", "foo/b": "case-collision"}, result["skipped"])
        self.assertIn(b"2 case-collision", self.cli("status", code=1).stdout)
        self.assertEqual(b"base\n", (target / "mixed.txt").read_bytes())
        self.assertFalse((target / "Foo").exists())
        self.assertFalse((target / "foo").exists())

    def test_shallow_repository_is_rejected_before_a_copy_can_report_good(self):
        self.commit_after_edit("mixed.txt", "another commit\n")
        shallow = self.source / "shallow"
        self.git(self.source, "clone", "--depth=1", self.repo.as_uri(), str(shallow))
        self.config["repos"][0]["path"] = str(shallow)
        report, = self.pull(code=1)
        self.assertIn("shallow", report["error"])
        self.assertIn(b"sample: failed", self.cli("status", code=1).stdout)
        self.assertFalse(self.mirror.exists())

    def test_tracked_paths_matching_secret_and_state_names_are_screened_by_content(self):
        names = ["src/tokenizer.py", "id_utils.py", "src/sessions/api.py", ".claude/settings.json"]
        for name in names:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("initial tracked bytes\n")
        self.commit(self.repo, "Tracked paths")
        for name in names:
            (self.repo / name).write_text("screened staged bytes\n")
        self.git(self.repo, "add", "--", *names)
        for name in names:
            (self.repo / name).write_text("screened unstaged bytes\n")
        self.pull()
        target = self.tmp / "restored"
        self.restore(target)
        for name in names:
            self.assertEqual(b"screened staged bytes\n", self.git(target, "show", ":" + name))
            self.assertEqual(b"screened unstaged bytes\n", (target / name).read_bytes())

    def test_git_warning_and_submodule_commit_are_reported_as_omissions(self):
        sub = self.source / "dependency"
        sub.mkdir()
        self.init_repo(sub)
        self.git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "lib")
        self.commit(self.repo, "Added submodule")
        (self.repo / "lib" / "mixed.txt").write_text("local submodule change\n")
        self.commit(self.repo / "lib", "Submodule local commit")
        unreadable = self.repo / "unreadable"
        unreadable.mkdir()
        (unreadable / "hidden.txt").write_text("untracked bytes\n")
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o700)
        report, = self.pull(code=1)
        row = self.primary(report)
        self.assertEqual("incomplete", report["state"])
        self.assertEqual("submodule-changed", row["skipped"]["lib"])
        self.assertIn("git ls-files warned", row["warnings"])
        status = self.cli("status", code=1).stdout
        self.assertIn(b"1 git ls-files warned", status)
        self.assertIn(b"1 submodule-changed", status)
        self.restore(self.tmp / "restored")

    def test_corrupt_worktree_objects_do_not_block_healthy_first_copy(self):
        tree, oid = self.detached()
        (self.repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
        raw_tree = self.git(self.repo, "write-tree").strip()
        malformed = self.git(self.repo, "hash-object", "--literally", "-t", "commit", "-w", "--stdin",
                             input=b"tree " + raw_tree + b"\n\nMissing author and committer\n").strip()
        self.git(self.repo, "update-ref", "refs/heads/malformed", malformed.decode())
        (self.repo / "mixed.txt").write_bytes(b"healthy overlay\n")
        report, = self.pull(code=1)
        self.assertTrue(self.primary(report)["ok"])
        self.assertFalse(report["worktrees"][standby_pull.digest(os.fsencode(tree))]["ok"])
        target = self.tmp / "restored"
        self.restore(target)
        self.assertEqual(b"healthy overlay\n", (target / "mixed.txt").read_bytes())
        # Git reads a commit without an author, so it is copied; the lost commit is reported.
        self.assertIn(b"refs/heads/malformed", self.git(target, "for-each-ref", "--format=%(refname)"))
        self.assertEqual(["Git objects unavailable"], report["warnings"])
        self.assertFalse(self.has(self.mirror, oid))

    def test_lost_fetch_keeps_screened_overlay_and_skips_remaining_repos(self):
        self.pull()
        latest = self.commit_after_edit("mixed.txt", "new HEAD\n")
        (self.repo / "mixed.txt").write_bytes(b"queued bytes\n")
        (self.repo / "secret.bin").write_bytes(b"fixture-finding-value\n")
        self.config["repos"].append({"name": "unattempted", "path": str(self.repo)})
        self.log.unlink()
        report, unattempted = self.pull(code=1, env=dict(self.env, FIXTURE_FETCH_DOWN="1"))
        self.assertIn("not attempted", unattempted["error"])
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(1, sum(" - capture " in call for call in calls))
        prior = self.tmp / "prior"
        self.restore(prior)
        self.assertEqual(b"base\n", (prior / "mixed.txt").read_bytes())
        (self.repo / "mixed.txt").write_bytes(b"unread replacement\n")
        self.config["repos"].pop()
        self.pull(code=1, env=dict(self.env, FIXTURE_FAILED_TREE=str(self.repo)))
        recovered = self.tmp / "recovered"
        self.restore(recovered)
        self.assertEqual(latest, self.git(recovered, "rev-parse", "HEAD").decode().strip())
        self.assertEqual(b"queued bytes\n", (recovered / "mixed.txt").read_bytes())
        self.assertFalse((recovered / "secret.bin").exists())

    def test_damaged_report_recovers_and_status_rejects_damaged_snapshot_and_objects(self):
        report, = self.pull()
        report_path = self.destination / "sample" / "report.json"
        report_path.write_bytes(b"")
        self.restore(self.tmp / "from-recovery-report")
        self.pull()
        self.assertIn(b"sample: good", self.cli("status").stdout)
        manifest = report_path.parent / "snapshots" / report["primary"] / self.primary(report)["snapshot"] / "snapshot.json"
        data = manifest.read_bytes()
        manifest.write_bytes(b"")
        self.assertIn(b"snapshot checksum mismatch", self.cli("status", code=1).stdout)
        manifest.write_bytes(data)
        shutil.rmtree(self.mirror / "objects")
        (self.mirror / "objects").mkdir()
        self.assertIn(b"failed", self.cli("status", code=1).stdout)

    def test_batched_ssh_reuses_one_connection_and_does_not_retry_an_unreachable_host(self):
        self.detached()
        self.config["repos"].append({"name": "second", "path": str(self.repo)})
        self.pull()
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(1, calls.count("control-master"))
        self.assertEqual(2, sum(" - capture " in call for call in calls))
        self.assertEqual("control-exit", calls[-1])
        self.log.unlink()
        self.pull(code=1, env=dict(self.env, FIXTURE_HOST_DOWN="1"))
        self.assertEqual(["control-master"], [json.loads(line) for line in self.log.read_text().splitlines()])

    def test_deleted_linked_worktree_is_prunable_without_blocking_the_repo(self):
        missing, oid = self.detached()
        shutil.rmtree(missing)
        report, = self.pull()
        self.assertTrue(self.has(self.mirror, oid))
        entry = report["worktrees"][standby_pull.digest(os.fsencode(missing))]
        self.assertTrue(entry["prunable"])
        self.assertFalse(entry["active"])
        self.assertIn(b"1 prunable worktree", self.cli("status").stdout)
        self.restore(self.tmp / "restored")
        target = self.tmp / "restored worktree"
        result = json.loads(self.restore(target, "--worktree", missing.name).stdout)
        self.assertEqual(oid, self.head(target))
        self.assertEqual(b"unique detached history\n", (target / "detached code").read_bytes())
        self.assertIn("committed history only", result["warnings"][0])
        self.assertIn("directory is missing", " ".join(result["warnings"]))

    def test_packed_branch_names_that_differ_by_case_round_trip_without_extra_backups(self):
        initial = self.git(self.repo, "rev-parse", "HEAD").strip()
        new = self.commit_after_edit("mixed.txt", "new tip\n").encode()
        (self.repo / ".git" / "packed-refs").write_bytes(
            initial + b" refs/heads/Feat/a\n" + new + b" refs/heads/feat/a\n")
        for _ in range(2):
            self.pull()
        self.assertFalse(self.git(self.mirror, "for-each-ref", "refs/standby/backups"))
        target = self.tmp / "restored"
        self.restore(target)
        output = self.git(target, "for-each-ref", "--format=%(refname) %(objectname)")
        self.assertIn(b"refs/heads/Feat/a " + initial, output)
        self.assertIn(b"refs/heads/feat/a " + new, output)

    def test_future_last_good_is_not_fresh(self):
        report, = self.pull()
        report["last_good"] = time.time() + 600
        (self.destination / "sample" / "report.json").write_text(json.dumps(report))
        self.assertIn(b"invalid last-good capture time", self.cli("status", code=1).stdout)

    def test_stashes_are_counted_in_json_and_text_but_not_copied(self):
        for i in range(2):
            (self.repo / "mixed.txt").write_text(f"stashed change {i}\n")
            self.git(self.repo, "stash", "push")
        report, = self.pull(code=1)
        self.assertEqual(2, report["stashes"])
        self.assertEqual("incomplete", report["state"])
        self.assertIn(b"2 stash not copied", self.cli("status", code=1).stdout)
        target = self.tmp / "restored"
        self.restore(target)
        self.assertEqual(b"", self.git(target, "stash", "list"))

    def test_expired_history_objects_are_collected(self):
        self.config.update(keep_backup_refs=1, keep_snapshots=1)
        old = self.git(self.repo, "rev-parse", "HEAD").decode().strip()
        self.pull()
        for i in range(2):
            tree = self.git(self.repo, "write-tree").decode().strip()
            head = self.git(self.repo, "commit-tree", tree, "-m", f"Root {i}").decode().strip()
            self.git(self.repo, "reset", "--hard", head)
            self.pull()
        self.assertNotIn(old.encode(), self.git(self.mirror, "cat-file", "--batch-all-objects", "--batch-check"))
        self.restore(self.tmp / "restored")

    def test_status_and_restore_serve_the_previous_copy_during_an_active_pull(self):
        (self.repo / "mixed.txt").write_bytes(b"previous bytes\n")
        self.pull()
        (self.repo / "mixed.txt").write_bytes(b"new bytes\n")
        restored = self.tmp / "during-pull"
        result = self.tmp / "probe.json"
        status = [str(BIN), "status", "--config", str(self.config_path)]
        restore = [str(BIN), "restore", "--config", str(self.config_path), "--repo", "sample", "--to", str(restored)]
        self.pull(env=dict(self.env, FIXTURE_DURING_PULL=json.dumps(([status, restore], str(result)))))
        status_result, restore_result = json.loads(result.read_bytes())
        self.assertEqual(0, status_result[0], status_result)
        self.assertIn("sample: good", status_result[1])
        self.assertEqual(0, restore_result[0], restore_result)
        self.assertEqual(b"previous bytes\n", (restored / "mixed.txt").read_bytes())

    def test_unborn_repository_restores_staged_and_untracked_files(self):
        repo = self.source / "empty history"
        repo.mkdir()
        self.git(repo, "init", "--initial-branch=planned", "--template=")
        self.config["repos"][0]["path"] = str(repo)
        (repo / "staged").write_bytes(b"first revision\n")
        self.git(repo, "add", "staged")
        (repo / "staged").write_bytes(b"working revision\n")
        (repo / "untracked").write_bytes(b"next revision\n")
        old = tree_digest(self.source)
        self.pull()
        target = self.tmp / "unborn"
        self.restore(target)
        self.assertEqual(b"refs/heads/planned\n", self.git(target, "symbolic-ref", "HEAD"))
        self.assertEqual(b"first revision\n", self.git(target, "show", ":staged"))
        self.assertEqual(contents(repo), contents(target))
        self.assertEqual(old, tree_digest(self.source))

    # Round 2: what a copy leaves out must be visible in status and restore.

    def test_restore_warns_when_newer_edits_were_not_captured(self):
        (self.repo / "mixed.txt").write_bytes(b"version one\n")
        self.pull()
        clean = json.loads(self.restore(self.tmp / "fresh").stdout)
        self.assertEqual([], clean["warnings"])
        self.assertRegex(clean["captured_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T")
        (self.repo / "mixed.txt").write_bytes(b"version two\n")
        (self.repo / "new-code.py").write_text("x = 1\n")
        self.pull(code=1, env=self.always_racing(self.repo / "script"))
        target = self.tmp / "restored"
        result = json.loads(self.restore(target).stdout)
        self.assertEqual(b"version one\n", (target / "mixed.txt").read_bytes())
        self.assertEqual([f"copy captured {result['captured_at']}: source changed during both copy attempts"],
                         result["warnings"])

    def test_restore_keeps_newer_detached_commit_reachable(self):
        tree, old = self.detached()
        self.pull()
        (tree / "detached code").write_bytes(b"second\n")
        new = self.commit(tree, "Second detached commit")
        self.pull(code=1, env=self.always_racing(tree / "script"))
        target = self.tmp / "restored"
        result = json.loads(self.restore(target, "--worktree", tree.name).stdout)
        self.assertEqual(old, self.head(target))
        self.assertEqual(new, self.head(target, "refs/standby/latest-worktree-head"))
        self.assertEqual(b"second\n", self.git(target, "show", "refs/standby/latest-worktree-head:detached code"))
        self.assertIn("refs/standby/latest-worktree-head", " ".join(result["warnings"]))
        self.assertIn("source changed during both", " ".join(result["warnings"]))

    def test_restore_warns_after_a_branch_switch_that_was_not_captured(self):
        self.pull()
        self.git(self.repo, "checkout", "-b", "later")
        new = self.commit_after_edit("mixed.txt", "work on later\n")
        self.pull(code=1, env=self.always_racing(self.repo / "script"))
        target = self.tmp / "restored"
        result = json.loads(self.restore(target).stdout)
        self.assertEqual(b"refs/heads/main\n", self.git(target, "symbolic-ref", "HEAD"))
        self.assertEqual(new, self.head(target, "refs/heads/later"))
        self.assertEqual(new, self.head(target, "refs/standby/latest-worktree-head"))
        self.assertIn("HEAD differs from this copy", result["warnings"][0])
        self.assertIn("source changed during both", result["warnings"][1])

    def test_restore_warns_about_repository_errors_age_and_omissions(self):
        self.detached()
        (self.repo / "mixed.txt").write_text("stashed\n")
        self.git(self.repo, "stash", "push")
        (self.repo / "big").write_bytes(b"x" * 140_000)
        self.pull(code=1)
        self.pull(code=1, env=dict(self.env, FIXTURE_HOST_DOWN="1"))
        self.config["max_age_minutes"] = 0
        result = json.loads(self.restore(self.tmp / "restored").stdout)
        for reason in ("SSH connection failed", "stash not copied", "too-large", "copy is stale"):
            self.assertIn(reason, " ".join(result["warnings"]))
        other = json.loads(self.restore(self.tmp / "other", "--worktree", " detached tree").stdout)
        self.assertIn("other worktree " + self.repo.name + ": too-large", " ".join(other["warnings"]))
        prefix = "copy captured " + result["captured_at"]
        self.assertTrue(all(text.startswith(prefix) for text in result["warnings"]))

    def test_incomplete_copy_becomes_stale(self):
        (self.repo / "big").write_bytes(b"x" * 140_000)
        self.pull(code=1)
        self.assertIn(b"sample: incomplete", self.cli("status", code=1).stdout)
        self.config["max_age_minutes"] = 0
        self.assertIn(b"backup is stale", self.cli("status", code=1).stdout)

    def test_moved_worktree_keeps_its_new_commit(self):
        tree, old = self.detached()
        self.pull()
        (tree / "detached code").write_bytes(b"newer\n")
        new = self.commit(tree, "Newer")
        tree.rename(self.source / "moved by hand")
        self.pull()
        target = self.tmp / "restored"
        result = json.loads(self.restore(target, "--worktree", tree.name).stdout)
        self.assertEqual(old, self.head(target))
        self.assertEqual(new, self.head(target, "refs/standby/latest-worktree-head"))
        self.assertIn("directory is missing", " ".join(result["warnings"]))

    def test_prunable_worktree_whose_head_cannot_be_copied_is_incomplete(self):
        tree, oid = self.detached()
        shutil.rmtree(tree)
        head_file = self.repo / ".git" / "worktrees" / tree.name.strip().replace(" ", "-") / "HEAD"
        if not head_file.exists():
            head_file, = (self.repo / ".git" / "worktrees").glob("*/HEAD")
        head_file.write_text("unreadable\n")
        report, = self.pull(code=1)
        self.assertEqual("incomplete", report["state"])
        self.assertIn(b"HEAD of a prunable worktree not copied", self.cli("status", code=1).stdout)
        head_file.write_text(oid + "\n")
        self.loose(self.repo / ".git", oid).unlink()
        self.pull(code=1)
        self.assertIn(b"Git objects unavailable", self.cli("status", code=1).stdout)

    def test_worktree_record_that_git_does_not_list_is_incomplete(self):
        self.detached()
        record, = (self.repo / ".git" / "worktrees").iterdir()
        (record / "gitdir").unlink()
        self.pull(code=1)
        self.assertIn(b"1 unreadable linked worktree record not copied", self.cli("status", code=1).stdout)

    def test_locked_worktree_on_a_missing_disk_is_incomplete(self):
        tree, oid = self.detached()
        self.git(self.repo, "worktree", "lock", str(tree))
        tree.rename(self.tmp / "unmounted")
        self.pull(code=1)
        self.assertIn(b"worktree directory is not available", self.cli("status", code=1).stdout)
        self.assertTrue(self.has(self.mirror, oid))

    def test_initialized_submodule_is_always_incomplete(self):
        lib = self.add_submodule()

        def check(reason):
            report, = self.pull(code=1)
            self.assertEqual({"lib": reason}, self.primary(report)["skipped"])
            self.assertIn(b"1 " + reason.encode(), self.cli("status", code=1).stdout)

        check("submodule-not-copied")
        (lib / "mixed.txt").write_text("commit that exists only here\n")
        self.commit(lib, "Local commit")
        check("submodule-changed")
        self.commit(self.repo, "Recorded the submodule commit")
        check("submodule-not-copied")
        result = json.loads(self.restore(self.tmp / "restored").stdout)
        self.assertIn("submodule-not-copied", " ".join(result["warnings"]))
        self.git(self.repo, "submodule", "deinit", "-f", "lib")
        report, = self.pull()
        self.assertIn(b"1 stored submodule repository not copied", self.cli("status").stdout)
        (lib / "stray.txt").write_text("Git does not list this file\n")
        self.assertEqual({"lib": "submodule-not-copied"}, self.primary(self.pull(code=1)[0])["skipped"])

    def lose_object_of_unused_branch(self):
        self.git(self.repo, "checkout", "-b", "feature")
        self.commit_after_edit("feature.py", "feature code\n")
        blob = self.head(self.repo, "HEAD:feature.py")
        self.git(self.repo, "checkout", "main")
        (self.repo / "mixed.txt").write_bytes(b"work on main\n")
        self.pull()
        self.explode_mirror()
        self.loose(self.mirror, blob).unlink()
        return blob

    def test_lost_object_of_another_branch_is_survivable_and_repaired(self):
        blob = self.lose_object_of_unused_branch()
        target = self.tmp / "restored"
        result = json.loads(self.restore(target).stdout)
        self.assertEqual(b"work on main\n", (target / "mixed.txt").read_bytes())
        self.assertIn("damaged in the mirror and not restored: refs/heads/feature", result["warnings"])
        self.assertEqual(b"refs/heads/main\n", self.git(target, "for-each-ref", "--format=%(refname)"))
        down, = self.pull(code=1, env=dict(self.env, FIXTURE_FETCH_DOWN="1"))
        self.assertIn("mirror is damaged", down["error"])
        self.assertIn(b"sample: failed", self.cli("status", code=1).stdout)
        self.pull()
        self.assertTrue(self.has(self.mirror, blob))
        self.assertIn(b"1 damaged mirror repaired", self.cli("status").stdout)
        kept, = self.mirror.parent.glob("damaged-*.git")
        self.assertIn(kept.name + " may hold commits that exist nowhere else", self.cli("status").stdout.decode())
        repaired = self.tmp / "repaired"
        self.assertEqual([], json.loads(self.restore(repaired).stdout)["warnings"])
        self.assertEqual(b"feature code\n", self.git(repaired, "show", "feature:feature.py"))
        self.pull()
        self.assertNotIn(b"repaired", self.cli("status").stdout)

    def test_flipped_bit_and_unusable_mirror_are_repaired(self):
        self.pull()
        self.git(self.mirror, "repack", "-adq")
        pack, = (self.mirror / "objects" / "pack").glob("*.pack")
        pack.chmod(0o600)
        data = bytearray(pack.read_bytes())
        data[len(data) // 2] ^= 0xFF
        pack.write_bytes(data)
        self.pull()
        self.assertIn(b"1 damaged mirror repaired", self.cli("status").stdout)
        self.explode_mirror()
        path = self.loose(self.mirror, self.head(self.repo, "HEAD:target"))
        path.chmod(0o600)
        path.write_bytes(path.read_bytes()[:-3])
        self.pull()
        self.assertIn(b"1 damaged mirror repaired", self.cli("status").stdout)
        (self.mirror / "HEAD").unlink()
        self.pull()
        self.git(self.mirror, "fsck", "--full")
        self.assertEqual([], json.loads(self.restore(self.tmp / "restored").stdout)["warnings"])

    def test_commit_hidden_by_a_commit_graph_is_found_missing(self):
        old = self.head(self.repo)
        for i in range(2):
            self.commit_after_edit("mixed.txt", f"commit {i}\n")
        self.pull()
        self.explode_mirror()
        self.git(self.mirror, "commit-graph", "write", "--reachable")
        self.loose(self.mirror, old).unlink()
        self.pull()
        self.assertIn(b"1 damaged mirror repaired", self.cli("status").stdout)
        self.assertTrue(self.has(self.mirror, old))

    def test_repair_keeps_the_old_mirror_when_a_recovery_ref_cannot_be_rebuilt(self):
        self.git(self.repo, "checkout", "-b", "gone")
        self.commit_after_edit("gone.py", "deleted later\n")
        blob = self.head(self.repo, "HEAD:gone.py")
        self.pull()
        self.git(self.repo, "checkout", "main")
        self.git(self.repo, "branch", "-D", "gone")
        self.pull()
        self.explode_mirror()
        self.loose(self.mirror, blob).unlink()
        for _ in range(2):  # the kept copy does not cause another repair
            self.pull()
            self.assertIn(b"1 damaged old mirror kept aside", self.cli("status").stdout)
        self.assertEqual(1, len(list(self.mirror.parent.glob("damaged-*.git"))))

    def test_restore_of_damaged_history_returns_the_latest_commit(self):
        old = self.head(self.repo, "HEAD:mixed.txt")
        head = self.commit_after_edit("mixed.txt", "latest\n")
        self.git(self.repo, "rm", "removed", "staged-removal", "script", "only-index")
        head = self.commit(self.repo, "Only the first commit has the old file")
        self.pull()
        self.explode_mirror()
        self.loose(self.mirror, old).unlink()
        target = self.tmp / "restored"
        result = json.loads(self.restore(target).stdout)
        self.assertEqual(head, self.head(target))
        self.assertEqual(b"latest\n", (target / "mixed.txt").read_bytes())
        self.assertIn("only its latest commit", " ".join(result["warnings"]))

    def test_connection_survives_slow_local_work_between_repositories(self):
        second = self.source / "second"
        second.mkdir()
        self.init_repo(second)
        self.config["repos"].append({"name": "second", "path": str(second)})
        self.config["keep_snapshots"] = 1
        self.pull()
        # An idle master with a time limit is gone after a long collection.
        self.git_shim(f"""case " $* " in *" gc --prune=now "*)
for s in {shlex.quote(str(self.destination))}/.s-*/s; do grep -q yes "$s" || rm -f "$s"; done;; esac""")
        for repo in (self.repo, second):
            (repo / "dirty.py").write_text("new work\n")
        self.assertEqual(["good", "good"], [row["state"] for row in self.pull()])

    def test_connection_is_closed_after_signals_and_a_killed_pull(self):
        started = self.tmp / "started"
        env = dict(self.env, FIXTURE_PATCH=f"import time; open({str(started)!r}, 'w').close(); time.sleep(20)")
        self.config_path.write_text(json.dumps(self.config))

        def defaults():  # a test runner in the background can pass on an ignored SIGINT
            for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                signal.signal(number, signal.SIG_DFL)

        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGKILL):
            with self.subTest(number), subprocess.Popen(
                    [str(BIN), "pull", "--config", str(self.config_path)], env=env, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, preexec_fn=defaults) as proc:
                deadline = time.time() + 10
                while not started.exists() and time.time() < deadline:
                    time.sleep(0.02)
                proc.send_signal(number)
                proc.wait(timeout=10)
                started.unlink()
                calls = [json.loads(line) for line in self.log.read_text().splitlines()]
                left = len(list(self.destination.glob(".s-*")))
                if number == signal.SIGKILL:
                    self.assertEqual(1, left)
                else:
                    self.assertEqual((128 + number, "control-exit", 0), (proc.returncode, calls[-1], left))
        self.log.unlink()
        self.pull()
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(["control-exit", "control-master"], calls[:2])
        self.assertFalse(list(self.destination.glob(".s-*")))

    def test_untracked_secret_name_is_excluded_after_git_rm_cached(self):
        (self.repo / ".env").write_text("PASSWORD=\n")
        self.commit(self.repo, "Placeholder")
        self.git(self.repo, "rm", "--cached", ".env")
        (self.repo / ".env").write_text("PASSWORD=plain words\n")
        report, = self.pull()
        self.assertEqual({".env": "secret-name"}, self.primary(report)["skipped"])
        self.assertIn(b"good with 1 skipped", self.cli("status").stdout)
        target = self.tmp / "restored"
        self.restore(target)
        self.assertEqual(b"PASSWORD=\n", (target / ".env").read_bytes())
        self.assertFalse(any(b"plain words" in data for _, data in contents(self.destination).values() if data))

    def test_translated_git_still_reports_omitted_files(self):
        self.git_shim("""if [ "$LC_ALL" != C ]; then
errors=$("$REAL" "$@" 2>&1 >&3); code=$?
printf '%s' "$errors" | sed 's/^warning:/translated:/' >&2; exit $code
fi 3>&1""".replace("if [", "{ if [").replace("fi 3>&1", "fi; } 3>&1"))
        folder = self.repo / "locked"
        folder.mkdir()
        (folder / "code.py").write_text("x\n")
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        self.pull(code=1)
        self.assertIn(b"1 git ls-files warned", self.cli("status", code=1).stdout)

    def test_every_git_call_uses_the_c_locale(self):
        calls = self.tmp / "locales"
        self.git_shim(f"printf '%s\\n' \"$LC_ALL\" >> {shlex.quote(str(calls))}")
        env = dict(self.env, LC_ALL="fr_FR.UTF-8", LANG="fr_FR.UTF-8")
        self.pull(env=env)
        self.cli("status", env=env)
        self.cli("restore", "--repo", "sample", "--to", str(self.tmp / "restored"), env=env)
        self.assertEqual({"C"}, set(calls.read_text().splitlines()))

    def test_sparse_checkout_files_are_not_deletions(self):
        for name in ("keep", "drop"):
            (self.repo / name).mkdir()
            (self.repo / name / "a.py").write_text(name + "\n")
            (self.repo / name / "gone.py").write_text(name + "\n")
        self.commit(self.repo, "Folders")
        self.git(self.repo, "sparse-checkout", "set", "--cone", "--sparse-index", "keep")
        (self.repo / "keep" / "gone.py").unlink()
        before = tree_digest(self.source)
        self.pull()
        self.assertEqual(before, tree_digest(self.source))
        target = self.tmp / "restored"
        self.restore(target)
        self.assertEqual(b" D keep/gone.py\n", self.git(target, "status", "--porcelain"))
        self.assertEqual(b"drop\n", (target / "drop" / "a.py").read_bytes())

    def test_signed_stash_does_not_run_the_signature_program(self):
        ran = self.tmp / "ran"
        trap = self.tmp / "trap"
        trap.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(ran))}\nexit 1\n")
        trap.chmod(0o755)
        signed = self.git(self.repo, "cat-file", "commit", "HEAD").replace(
            b"\n\n", b"\ngpgsig -----BEGIN PGP SIGNATURE-----\n x\n -----END PGP SIGNATURE-----\n\n", 1)
        oid = self.git(self.repo, "hash-object", "-t", "commit", "-w", "--stdin", input=signed).decode().strip()
        self.git(self.repo, "update-ref", "--create-reflog", "-m", "x", "refs/stash", oid)
        self.git(self.repo, "config", "gpg.program", str(trap))
        self.git(self.repo, "config", "log.showSignature", "true")
        self.assertEqual(1, self.pull(code=1)[0]["stashes"])
        self.assertFalse(ran.exists())
        shutil.rmtree(self.repo / ".git" / "logs")  # without a reflog Git lists no stash
        self.assertEqual(1, self.pull(code=1)[0]["stashes"])

    def test_silent_source_and_silent_fetch_time_out(self):
        stuck = dict(self.env, FIXTURE_PATCH="import time; time.sleep(20)\n")
        for env, error in ((stuck, "SSH source read timed out"), (dict(self.env, FIXTURE_FETCH_STUCK="1"), None)):
            begin = time.time()
            proc = self.pull_with("READ_TIMEOUT = 1.5", env=env)
            self.assertEqual(1, proc.returncode, proc.stderr)
            self.assertLess(time.time() - begin, 12)
            report, = json.loads(proc.stdout)["repos"]
            self.assertNotEqual("good", report["state"])
            if error:
                self.assertEqual(error, report["error"])
        self.pull()

    def test_garbage_collection_does_not_hold_readers(self):
        self.config["keep_snapshots"] = 1
        self.pull()
        (self.repo / "mixed.txt").write_bytes(b"next\n")
        output = self.tmp / "status during gc"
        self.git_shim(f"""case " $* " in *" gc --prune=now "*)
{shlex.quote(str(BIN))} status --config {shlex.quote(str(self.config_path))} > {shlex.quote(str(output))} 2>&1 &
reader=$!; for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25; do
kill -0 $reader 2>/dev/null || break; sleep 0.2; done
kill $reader 2>/dev/null && echo blocked > {shlex.quote(str(output))};; esac""")
        self.pull()
        self.assertIn("sample: good", output.read_text())

    def test_unexpected_source_texts_and_counts_are_rejected(self):
        self.pull()
        for patch in ("result['warnings'] = ['\\x1b[2J injected']", "result['stashes'] = '\\x1b[2J injected'",
                      "result['notes'] = {'injected': 1}", "result['stashes'] = -1"):
            code = ("original_inventory = source_inventory\ndef source_inventory(*args):\n"
                    f"    result = original_inventory(*args)\n    {patch}\n    return result\n")
            if "warnings" in patch:
                code = "warnings_text = ['\\x1b[2J injected']\n" + ("original_wire = wire\ndef wire(value):\n"
                       "    return original_wire(dict(value, warnings=warnings_text) if 'warnings' in value else value)\n")
            with self.subTest(patch):
                result = self.cli("pull", code=1, env=dict(self.env, FIXTURE_PATCH=code))
                self.assertNotIn(b"injected", result.stdout + self.cli("status", code=1).stdout)

    def malformed_root(self):
        tree = self.git(self.repo, "write-tree").decode().strip()
        raw = f"tree {tree}\nauthor A <a@example.test> 1 +0000\ncommitter Without Address 1 +0000\n\nold\n"
        return tree, self.git(self.repo, "hash-object", "-t", "commit", "--literally", "-w", "--stdin",
                              input=raw.encode()).decode().strip()

    def sessions(self):
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return sum("upload-pack" in call or " - check " in call for call in calls)

    def test_malformed_shared_history_is_copied_with_a_note_and_few_sessions(self):
        tree, bad = self.malformed_root()
        self.git(self.repo, "reset", "--hard", bad)
        for i in range(12):
            tip = self.git(self.repo, "commit-tree", tree, "-p", bad, "-m", f"Tip {i}").decode().strip()
            self.git(self.repo, "update-ref", f"refs/heads/topic{i}", tip)
        self.config["keep_snapshots"] = 1
        report, = self.pull()
        self.assertEqual(2, self.sessions())
        self.assertEqual(13, len(report["refs"]))
        for i in range(2):  # the note stays, also after a collection
            self.assertIn(b"1 malformed Git history copied as is", self.cli("status").stdout)
            (self.repo / "mixed.txt").write_text(f"edit {i}\n")
            self.pull()
        target = self.tmp / "restored"
        self.assertEqual([], json.loads(self.restore(target).stdout)["warnings"])
        self.assertEqual(self.head(self.repo, "topic11"), self.head(target, "topic11"))

    def test_broken_shared_history_fails_in_few_sessions_and_spares_other_branches(self):
        _, bad = self.malformed_root()
        lost = self.git(self.repo, "commit-tree", self.head(self.repo, "HEAD^{tree}"), "-m", "Lost").decode().strip()
        for i in range(12):
            tip = self.git(self.repo, "commit-tree", self.head(self.repo, "HEAD^{tree}"), "-p", lost, "-m",
                           f"Tip {i}").decode().strip()
            self.git(self.repo, "update-ref", f"refs/heads/topic{i}", tip)
        self.git(self.repo, "update-ref", "refs/heads/malformed", bad)
        self.loose(self.repo / ".git", lost).unlink()
        report, = self.pull(code=1)
        self.assertLessEqual(self.sessions(), 4)
        self.assertEqual({"refs/heads/main", "refs/heads/malformed"}, set(report["refs"]))
        self.assertIn(b"Git objects unavailable", self.cli("status", code=1).stdout)
        self.restore(self.tmp / "restored")

    def test_omissions_by_design_are_counted_while_status_stays_good(self):
        self.commit_after_edit("mixed.txt", "thrown away\n")
        self.git(self.repo, "reset", "--hard", "HEAD~1")
        self.git(self.repo, "notes", "add", "-m", "a note")
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        for name in ("ignored-one", "ignored-folder/a", "ignored-folder/b", "code/x.py", "code/ignored-two"):
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text("x\n")
        (self.repo / "empty" / "deeper").mkdir(parents=True)
        (self.repo / ".git" / "hooks").mkdir(exist_ok=True)
        (self.repo / ".git" / "hooks" / "pre-push").write_text("#!/bin/sh\n")
        (self.repo / ".git" / "hooks" / "pre-push.sample").write_text("#!/bin/sh\n")
        before = tree_digest(self.source)
        self.pull()
        self.assertEqual(before, tree_digest(self.source))
        status = self.cli("status").stdout.decode()
        for text in ("2 commit outside copied refs not copied", "2 ref outside branches and tags not copied",
                     "3 Git-ignored path not copied", "1 empty directory not copied", "1 local Git hook not copied"):
            self.assertIn(text, status)
        result = json.loads(self.restore(self.tmp / "restored").stdout)
        self.assertEqual([], result["warnings"])
        self.assertEqual(3, result["notes"]["Git-ignored path not copied"])

    def test_failed_count_does_not_cost_the_copy(self):
        self.git_shim("""case " $* " in *" --ignored "*|*" --reflog "*) exit 1;; esac""")
        (self.repo / "mixed.txt").write_bytes(b"still copied\n")
        self.pull(code=1)
        status = self.cli("status", code=1).stdout
        self.assertIn(b"1 ignored paths could not be counted; 1 uncopied commits could not be counted", status)
        target = self.tmp / "restored"
        self.restore(target)
        self.assertEqual(b"still copied\n", (target / "mixed.txt").read_bytes())

    def test_operation_in_progress_and_lfs_objects_are_incomplete(self):
        self.git(self.repo, "checkout", "-b", "side")
        self.commit_after_edit("mixed.txt", "side\n")
        self.git(self.repo, "checkout", "main")
        self.commit_after_edit("mixed.txt", "main\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git(self.repo, "merge", "side")
        self.pull(code=1)
        self.assertIn(b"1 Git operation in progress not copied", self.cli("status", code=1).stdout)
        self.git(self.repo, "merge", "--abort")
        self.pull()
        stored = self.repo / ".git" / "lfs" / "objects" / "ab"
        stored.mkdir(parents=True)
        (stored / "object").write_bytes(b"large file content\n")
        self.pull(code=1)
        self.assertIn(b"1 Git LFS objects not copied", self.cli("status", code=1).stdout)

    def test_bare_repository_restores_its_branches(self):
        bare = self.source / "bare.git"
        self.git(self.source, "clone", "--bare", str(self.repo), str(bare))
        self.config["repos"][0]["path"] = str(bare)
        self.pull()
        self.cli("status")
        target = self.tmp / "restored"
        result = json.loads(self.restore(target).stdout)
        self.assertEqual(self.head(self.repo), self.head(target, "refs/heads/main"))
        self.assertIn("committed history only", result["warnings"][0])

    def test_restore_fails_when_nothing_was_ever_copied(self):
        self.pull(code=1, env=dict(self.env, FIXTURE_FETCH_DOWN="1"))
        self.restore(self.tmp / "restored", code=1)
        self.pull(code=1, env=dict(self.env, FIXTURE_HOST_DOWN="1"))
        self.restore(self.tmp / "restored", code=1)
        self.assertFalse((self.tmp / "restored").exists())

    # Round 3: no automatic deletion, one authoritative record, and a recoverable repair.

    def injected_pull(self, code, returncode=1, env=None):
        """Run a pull after executing Python code that can break one step of it."""
        proc = self.pull_with("READ_TIMEOUT = 60; import errno, os; from pathlib import Path; " + code, env=env,
                              timeout=30)
        self.assertEqual(returncode, proc.returncode, (proc.stdout, proc.stderr))
        return proc

    def full_disk(self, method, condition):
        """Code that makes one Path method fail like a full disk."""
        return (f"original = Path.{method}; Path.{method} = lambda s, d: (_ for _ in ()).throw("
                f"OSError(errno.ENOSPC, 'full')) if {condition} else original(s, d)")

    def status_row(self, code):
        return json.loads(self.cli("status", "--json", code=code).stdout)["repos"][0]

    def restored(self, name, *args):
        """Restore into a new directory; return it and all warnings as one text."""
        target = self.tmp / name
        return target, " | ".join(json.loads(self.restore(target, *args).stdout)["warnings"])

    def backup_of_deleted_branch(self):
        """Leave a commit only in the mirror, below one backup ref."""
        self.git(self.repo, "checkout", "-b", "gone")
        oid = self.commit_after_edit("work.py", "precious\n")
        self.git(self.repo, "checkout", "main")
        self.pull()
        self.git(self.repo, "branch", "-D", "gone")
        self.pull()
        self.git(self.repo, "reflog", "expire", "--expire=now", "--all")
        self.git(self.repo, "gc", "--prune=now")
        self.assertFalse(self.has(self.repo, oid))
        name, = self.git(self.mirror, "for-each-ref", "--format=%(refname)", "refs/standby/backups").decode().split()
        return oid, name

    def test_repair_never_deletes_the_last_copy_below_a_broken_ref(self):
        oid, name = self.backup_of_deleted_branch()
        (self.mirror / name).write_text("truncated\n")
        self.assertEqual("mirrored refs are missing or damaged", self.status_row(1)["error"])
        self.pull()
        kept, = self.mirror.parent.glob("damaged-*.git")
        self.assertEqual(b"precious\n", self.git(kept, "show", oid + ":work.py"))
        row = self.status_row(0)
        self.assertEqual([kept.name], row["kept_mirrors"])
        self.assertIn(kept.name.encode(), self.cli("status").stdout)
        self.pull()
        self.assertTrue(self.has(kept, oid))
        shutil.rmtree(kept)  # only the user does this
        self.assertNotIn(b"kept aside", self.cli("status").stdout)

    def test_refs_that_vanish_without_a_git_warning_also_keep_the_old_mirror(self):
        oid, _ = self.backup_of_deleted_branch()
        self.git(self.mirror, "pack-refs", "--all")
        (self.mirror / "packed-refs").unlink()
        self.config.update(keep_snapshots=1, keep_backup_refs=1)
        for i in range(3):  # enough to expire copies and collect garbage
            (self.repo / "mixed.txt").write_text(f"edit {i}\n")
            self.pull()
        kept, = self.mirror.parent.glob("damaged-*.git")
        self.assertTrue(self.has(kept, oid))

    def test_failed_publication_is_reported_and_never_hides_the_newer_copy(self):
        for record, expected in (("report.json", b"new edits\n"), ("recovery.json", b"base\n")):
            with self.subTest(record):
                self.git(self.repo, "checkout", "--", ".")
                self.pull()
                self.assertEqual("good", self.status_row(0)["state"])
                (self.repo / "mixed.txt").write_bytes(b"new edits\n")
                self.injected_pull(self.full_disk("replace", f"Path(d).name == {record!r}"))
                row = self.status_row(1)
                self.assertEqual("incomplete", row["state"])
                self.assertIn(UNPUBLISHED, row["warnings"])
                target, warnings = self.restored("from " + record)
                self.assertEqual(expected, (target / "mixed.txt").read_bytes())
                self.assertIn(UNPUBLISHED, warnings)

    def test_failure_is_not_forgotten_when_its_record_cannot_be_written(self):
        self.pull()
        down = dict(self.env, FIXTURE_HOST_DOWN="1")
        self.injected_pull(self.full_disk("replace", "Path(d).name == 'report.json'"), env=down)
        self.assertEqual("SSH connection failed", self.status_row(1)["error"])
        self.assertIn("SSH connection failed", self.restored("first")[1])
        self.pull()
        self.injected_pull(self.full_disk("replace", "Path(d).name == 'recovery.json'"), env=down)
        self.assertIn(UNPUBLISHED, self.status_row(1)["warnings"])
        self.assertIn(UNPUBLISHED, self.restored("second")[1])

    def test_pull_killed_before_publishing_is_unfinished_until_the_next_pull(self):
        self.git(self.repo, "branch", "topic")
        self.pull()
        self.git(self.repo, "branch", "-D", "topic")
        self.commit_after_edit("mixed.txt", "new commit\n")
        self.injected_pull("standby_pull.publish_report = lambda *_: os._exit(91)", 91)
        self.assertIn(UNPUBLISHED, self.status_row(1)["warnings"])
        self.assertIn(UNPUBLISHED, self.restored("old copy")[1])
        self.pull()
        row = self.status_row(0)
        self.assertEqual(([], []), (row["warnings"], row["kept_mirrors"]))  # refs ahead of a record are no damage

    def test_waiting_capture_is_reported_and_published_even_if_its_worktree_is_gone(self):
        tree, _ = self.detached()
        self.pull()
        (tree / "detached code").write_bytes(b"next commit\n")
        self.commit(tree, "Next")
        (tree / "detached code").write_bytes(b"final edits\n")
        self.pull(code=1, env=dict(self.env, FIXTURE_FETCH_DOWN="1"))
        self.pull(code=1, env=dict(self.env, FIXTURE_HOST_DOWN="1"))
        self.assertIn(QUEUED, self.status_row(1)["warnings"])
        self.assertIn(QUEUED, self.restored("before", "--worktree", tree.name)[1])
        shutil.rmtree(tree)
        self.pull()
        self.assertEqual([], self.status_row(0)["warnings"])
        self.assertEqual(b"final edits\n",
                         (self.restored("after", "--worktree", tree.name)[0] / "detached code").read_bytes())

    def test_running_pull_is_not_mistaken_for_an_unfinished_one(self):
        self.pull()
        with standby_pull.lock(self.destination):
            (self.mirror.parent / ".publishing").touch()
            row = self.status_row(0)
            self.assertTrue(row["pull_running"])
            self.assertIn("a pull is running", self.restored("during")[1])
        self.assertIn(UNPUBLISHED, self.status_row(1)["warnings"])

    def test_failed_swap_puts_the_old_mirror_back(self):
        blob = self.lose_object_of_unused_branch()
        self.injected_pull(self.full_disk("rename", "s.name == Path(d).name == 'mirror.git'"))
        self.assertTrue(self.mirror.is_dir())
        self.assertFalse(list(self.mirror.parent.glob("damaged-*")))
        target, warnings = self.restored("restored")
        self.assertEqual(b"work on main\n", (target / "mixed.txt").read_bytes())
        self.assertIn("repository publication failed", warnings)
        self.pull()
        self.assertTrue(self.has(self.mirror, blob))

    def test_swap_interrupted_between_its_renames_is_recognized_and_recovered(self):
        blob = self.lose_object_of_unused_branch()
        self.injected_pull("original = Path.rename; Path.rename = lambda s, d: os._exit(91) "
                           "if s.name == Path(d).name == 'mirror.git' else original(s, d)", 91)
        self.assertFalse(self.mirror.exists())
        for number, env in enumerate((None, dict(self.env, FIXTURE_HOST_DOWN="1"))):
            if env:  # the source can be gone for good
                self.pull(code=1, env=env)
            self.assertIn(SWAPPED, self.status_row(1)["warnings"])
            target, warnings = self.restored(f"restored {number}")
            self.assertEqual(b"work on main\n", (target / "mixed.txt").read_bytes())
            self.assertIn(SWAPPED, warnings)
        self.pull()
        self.assertTrue(self.has(self.mirror, blob))
        self.assertEqual([], self.status_row(0)["warnings"])

    def test_custom_lfs_storage_is_incomplete_and_never_copied(self):
        store = self.source / "custom store"
        store.mkdir()
        (store / "object").write_bytes(b"local-only asset")
        for value, code in ((str(store), 1), ("~/lfs", 1), ("lfs", 0), (str(self.repo / ".git" / "lfs"), 0)):
            with self.subTest(value):
                self.git(self.repo, "config", "lfs.storage", value)
                self.pull(code=code)
                self.assertEqual(bool(code), b"lfs.storage" in self.cli("status", code=code).stdout)
        self.git(self.repo, "config", "--unset", "lfs.storage")
        tree, _ = self.detached()
        self.git(self.repo, "config", "extensions.worktreeConfig", "true")
        self.git(tree, "config", "--worktree", "lfs.storage", str(store))
        self.pull(code=1)
        self.assertIn("lfs.storage", self.restored("restored")[1])
        self.assertFalse(any(b"local-only asset" in data for _, data in contents(self.destination).values() if data))

    def test_status_checks_the_tip_ref_and_files_of_a_prunable_worktree(self):
        tree, oid = self.detached()
        blob = self.head(tree, "HEAD:detached code")
        shutil.rmtree(tree)
        key = standby_pull.digest(os.fsencode(tree))
        for number, (lose, error) in enumerate((
                (lambda: self.loose(self.mirror, oid).unlink(), "snapshot HEAD is not a readable commit"),
                (lambda: self.loose(self.mirror, blob).unlink(), "missing snapshot Git blob"),
                (lambda: self.git(self.mirror, "update-ref", "-d", "refs/standby/worktrees/" + key),
                 "mirrored refs are missing or damaged"))):
            with self.subTest(error):
                self.pull()
                self.assertEqual("good", self.status_row(0)["state"])
                self.explode_mirror()
                lose()
                self.assertEqual(error, self.status_row(1)["error"])
        # The recorded commit is still there, so losing only its ref does not prevent a restore.
        target, warnings = self.restored("restored", "--worktree", tree.name)
        self.assertEqual(oid, self.head(target))
        self.assertIn("refs are missing", warnings)

    def bare(self, *args):
        bare = self.source / "bare.git"
        self.git(self.source, *args, str(bare))
        self.config["repos"][0]["path"] = str(bare)
        return bare

    def test_detached_head_of_a_bare_repository_is_restorable(self):
        bare = self.bare("clone", "--bare", str(self.repo))
        tip = self.head(self.repo)
        self.git(bare, "update-ref", "--no-deref", "HEAD", tip)
        self.git(bare, "update-ref", "-d", "refs/heads/main")
        before = tree_digest(self.source)
        self.pull()
        self.assertEqual(before, tree_digest(self.source))
        self.cli("status")
        target, warnings = self.restored("restored")
        self.assertEqual(tip, self.head(target))
        self.assertEqual(contents(self.repo), contents(target))
        self.assertNotIn("stale", warnings)
        self.assertNotIn("no longer exists", warnings)
        self.explode_mirror()
        self.loose(self.mirror, tip).unlink()
        self.assertEqual("snapshot HEAD is not a readable commit", self.status_row(1)["error"])

    def test_repository_without_anything_to_restore_is_never_plainly_good(self):
        bare = self.bare("init", "--bare", "--initial-branch=main")
        self.pull()
        self.assertIn(b"1 repository without any commit", self.cli("status").stdout)
        self.restore(self.tmp / "restored", code=1)
        self.git(bare, "fetch", str(self.repo), "main:refs/other/main")
        for _ in range(2):
            self.pull(code=1)
            row = self.status_row(1)
            self.assertEqual(("incomplete", [UNRESTORABLE]), (row["state"], row["warnings"]))
            # Also when no ref at all leads to the commits.
            self.git(bare, "update-ref", "-d", "refs/other/main")

    def test_failed_close_keeps_the_socket_for_the_next_pull(self):
        for _ in range(2):  # a retry that fails as well keeps it too
            proc = self.cli("pull", env=dict(self.env, FIXTURE_CLOSE_FAILS="1"))
            self.assertIn(b"could not be closed", proc.stderr)
        self.assertEqual(2, len(list(self.destination.glob(".s-*/s"))))
        self.log.unlink()
        self.pull()
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(["control-exit", "control-exit", "control-master"], calls[:3])
        self.assertFalse(list(self.destination.glob(".s-*")))

    def test_signal_during_close_is_deferred_until_the_connection_is_gone(self):
        self.cli("pull", code=128 + signal.SIGTERM, env=dict(self.env, FIXTURE_SIGNAL_IN_CLOSE="1"))
        self.assertEqual("control-closed", json.loads(self.log.read_text().splitlines()[-1]))
        self.assertFalse(list(self.destination.glob(".s-*")))

    def test_only_a_socket_without_a_process_counts_as_closed(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:  # socket paths are short
            path = Path(folder) / "s"
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                server.listen()
                self.assertFalse(standby_pull.socket_refuses(path))
            self.assertTrue(standby_pull.socket_refuses(path))
            path.unlink()
            path.write_text("not a socket")
            self.assertFalse(standby_pull.socket_refuses(path))

    def test_failed_attempts_do_not_make_an_old_copy_look_recent(self):
        report, = self.pull()
        for row in (report, self.primary(report)):
            row["last_good"] -= 600
        for name in RECORDS:
            (self.mirror.parent / name).write_text(json.dumps(report))
        self.config["max_age_minutes"] = 5
        self.pull(code=1, env=dict(self.env, FIXTURE_FAILED_TREE=str(self.repo)))
        row = self.status_row(1)
        self.assertEqual(("failed", "backup is stale"), (row["state"], row["error"]))
        self.assertGreater(row["copy_age_minutes"], 9)
        self.assertLess(row["attempt_age_minutes"], 1)
        status = self.cli("status", code=1).stdout
        self.assertRegex(status, rb"10\.[0-9] min since last real copy; 0\.[0-9] min since last attempt")
