import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from conductor_orca import standby_pull


BIN = Path(__file__).resolve().parents[1] / "bin" / "standby-pull"

# Execute only the intended commands against local fixtures. This shim never
# opens a socket or accepts an unexpected destination, helper or command.
SSH = r'''
import json, os, shlex, signal, subprocess, sys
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
    socket.touch(exist_ok=False)
    sys.exit(0)
if '-O' in args:
    assert args[-1] == 'source.example' and socket
    action = args[args.index('-O') + 1]
    record('control-' + action)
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
    fixture = r"""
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
        self.assertNotIn(b"refs/heads/malformed", self.git(target, "for-each-ref", "--format=%(refname)"))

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
        missing, _ = self.detached()
        shutil.rmtree(missing)
        report, = self.pull()
        entry = report["worktrees"][standby_pull.digest(os.fsencode(missing))]
        self.assertTrue(entry["prunable"])
        self.assertFalse(entry["active"])
        self.assertIn(b"1 prunable worktree", self.cli("status").stdout)
        self.restore(self.tmp / "restored")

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
