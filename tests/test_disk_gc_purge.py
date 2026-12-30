import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unicodedata
import unittest

from conductor_orca.disk_gc import Local, directory_at
from conductor_orca.disk_gc_observe import collect_references, process_snapshot
from conductor_orca.disk_gc_purge import (AUDIT, GitHub, apply_partial, cross_references, kept_git, plan_files, snapshot)
from conductor_orca.disk_gc_stage import Stage


class PartialPurgeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.home / '.conductor'
        self.unit = self.slot('test-slot')
        self.local = Local(self.home)
        self.local.env.update(HOME=str(self.home), GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.net',
                              GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.net',
                              GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        self.root = self.enterContext(directory_at(self.state))
        self.stage = Stage(self.state, self.root)

    def slot(self, name):
        path = self.state / 'claude-dispatch' / name / 'scratch'
        path.mkdir(parents=True)
        return path

    def file(self, path, content='data'):
        destination = self.unit / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content)
        return destination

    def git(self, repo, *args):
        return subprocess.check_output(['git', '-C', repo, *args], env=self.local.env, stderr=subprocess.PIPE).strip()

    def clone(self, source, destination, *flags):
        subprocess.run(['git', 'clone', '-q', *flags, source, destination],
                       env=self.local.env | {'GIT_ALLOW_PROTOCOL': 'file'}, check=True)

    def repo(self, name):
        repo = self.unit / name
        repo.mkdir()
        self.git(repo, 'init', '-q')
        self.file(f'{name}/src/việc-sửa.py', 'base')
        self.file(f'{name}/README.md', 'base')
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-qm', 'base')
        return repo

    def initial(self):
        with directory_at(self.unit) as fd:
            return snapshot(fd)

    def safe(self, staged):
        observed = process_snapshot(self.local, self.state)
        return not observed.touches(self.unit) and (staged is None or not observed.touches(staged))

    def prune(self, keep=(), refs=(), repos=()):
        files = self.initial()
        plan = plan_files(self.unit, files, refs, repos, keep)
        return apply_partial(self.stage, self.unit, files, plan, self.safe)

    def remote(self, repo):
        head = self.git(repo, 'rev-parse', 'HEAD')
        self.git(repo, 'remote', 'add', 'origin', 'https://github.com/fixture/pushed.git')
        remote = GitHub(self.local)
        remote.advertised['https://github.com/fixture/pushed.git'] = {head}
        return remote

    def proof(self, remote, *stores, markers=()):
        tree = SimpleNamespace(stores=set(stores), markers=set(markers))
        return kept_git(self.local, remote, self.unit, tree, False, lambda _: True)[0]

    def test_references_line_home_case_spaces_symlink_target_and_other_slot(self):
        keep = [self.file(f'actual/{name}') for name in ('absolute.png', 'home.png', 'current.png', 'line.png', 'in final.png')]
        raw = self.file('actual/raw.png')
        (self.unit / 'current').symlink_to('actual')
        self.file('delivery/report.md', 'Attached')
        (self.unit / 'delivery/final.png').symlink_to('../actual/in final.png')
        script = self.file('outside.mjs', 'console.log("draft")')
        other = self.slot('other')
        (other / 'note.md').write_text(f'From another slot: {keep[0]}\n')
        refs, _ = cross_references(self.state, {other: True, self.unit: True}, time.monotonic() + 20)
        collect_references(f'`~/{keep[1].relative_to(self.home)}`\n`{self.unit}/current/current.png`\n'
                           f'`{keep[3]}:12`\n"{keep[4]}"', self.state, refs[other])
        self.assertEqual(self.prune(refs=refs[other])[0], 1)
        self.assertTrue(all(p.exists() for p in [*keep, script, self.unit / 'current', self.unit / 'delivery/final.png']))
        self.assertFalse(raw.exists())
        log = [row['event'] for row in map(json.loads, (self.state / AUDIT).read_text().splitlines())]
        self.assertEqual(log, ['intent', 'finished'])

    def test_file_created_after_planning_or_after_move_aborts_whole_slot(self):
        one, two = self.file('one.dat'), self.file('two.dat')
        original = self.initial()
        plan = plan_files(self.unit, original, (), (), ())
        new = self.file('new.dat')
        self.assertEqual(apply_partial(self.stage, self.unit, original, plan, self.safe)[0], 0)
        new.unlink()
        original = self.initial()
        plan = plan_files(self.unit, original, (), (), ())
        def valid(staged):
            if staged:
                (staged / 'payload/new-during-purge.dat').write_text('writing again')
            return self.safe(staged)
        self.assertEqual(apply_partial(self.stage, self.unit, original, plan, valid)[0], 0)
        self.assertTrue(all(p.exists() for p in [one, two, self.unit / 'new-during-purge.dat']))

    def test_kill_during_quarantine_restores_files_and_audit(self):
        one, two = self.file('one.dat'), self.file('two.dat')
        code = '''import os, signal, sys
from pathlib import Path
from conductor_orca.disk_gc import directory_at
from conductor_orca.disk_gc_purge import snapshot, plan_files, apply_partial
from conductor_orca.disk_gc_stage import Stage
state, path = map(Path, sys.argv[1:])
with directory_at(state) as root, directory_at(path) as body:
    before = snapshot(body)
    def guard(staged):
        if staged:
            os.kill(os.getpid(), signal.SIGKILL)
        return True
    apply_partial(Stage(state, root), path, before, plan_files(path, before, (), (), ()), guard)
'''
        result = subprocess.run([sys.executable, '-c', code, self.state, self.unit], env=self.local.env,
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stderr)
        self.assertFalse(self.unit.exists())
        leftover, restored = self.stage.leftovers(True, process_snapshot(self.local, self.state))
        self.assertEqual((leftover, restored), ([], {self.unit}))
        self.assertEqual([f.read_text() for f in (one, two)], ['data', 'data'])
        self.assertIn('rolled-back', (self.state / AUDIT).read_text())

    def test_preserves_tag_reflog_bare_fixture_repos_and_empty_refs(self):
        repo = self.repo('testing-lab')
        remote = self.remote(repo)
        self.git(repo, 'checkout', '-q', '--detach')
        self.git(repo, 'commit', '--allow-empty', '-qm', 'not pushed')
        tagged = self.git(repo, 'rev-parse', 'HEAD')
        self.git(repo, 'tag', 'kept-tag')
        self.git(repo, 'reset', '--hard', 'HEAD^')
        self.git(repo, 'commit', '--allow-empty', '-qm', 'reflog only')
        reflog = self.git(repo, 'rev-parse', 'HEAD')
        self.git(repo, 'reset', '--hard', 'HEAD^')
        self.git(repo, 'pack-refs', '--all')
        (repo / '.git/refs/heads').mkdir(exist_ok=True, parents=True)
        bare = self.unit / 'mirror.git'
        self.clone(repo, bare, '--bare')
        outside = self.file('raw/video.mp4')
        stores = (repo / '.git', bare)
        self.assertEqual(self.prune(self.proof(remote, *stores), repos=(repo, bare))[0], 1)
        self.assertFalse(outside.exists())
        self.assertTrue((repo / '.git/refs/heads').is_dir())
        self.assertEqual(self.git(repo, 'rev-parse', 'refs/tags/kept-tag'), tagged)
        self.assertEqual(self.git(repo, 'cat-file', '-t', reflog), b'commit')
        self.assertEqual(self.git(bare, 'rev-parse', '--verify', 'HEAD'), self.git(repo, 'rev-parse', 'HEAD'))

    def test_pushed_repo_purge_keeps_uncommitted_unicode_case_and_index_flags(self):
        repo = self.repo('pushed')
        remote = self.remote(repo)
        self.git(repo, 'config', 'core.precomposeunicode', 'true')
        self.git(repo, 'config', 'core.ignorecase', 'true')
        self.git(repo, 'update-index', '--assume-unchanged', 'README.md')
        nfd = self.file('pushed/src/' + unicodedata.normalize('NFD', 'việc-sửa.py'), 'nfd edit')
        case = self.file('pushed/ReadMe.md', 'case edit')
        rust, lock, dot = [self.file('pushed/' + n, 'untracked') for n in ('src/lib.rs', 'Makefile', '.env')]
        raw = self.file('large.png')
        keep = self.proof(remote, repo / '.git')
        self.assertNotIn(repo, keep)
        self.assertGreater(self.prune(keep, repos=(repo,))[0], 1)
        self.assertEqual([p.read_text() for p in (nfd, case, rust, lock, dot)],
                         ['nfd edit', 'case edit', 'untracked', 'untracked', 'untracked'])
        self.assertFalse(raw.exists())

    def test_linked_detached_worktree_in_another_slot_protects_main_git(self):
        repo = self.repo('main')
        remote = self.remote(repo)
        peer = self.slot('other') / 'linked'
        self.git(repo, 'worktree', 'add', '--quiet', '--detach', str(peer))
        self.git(peer, 'commit', '--allow-empty', '-qm', 'not pushed')
        secret = self.git(peer, 'rev-parse', 'HEAD')
        self.file('extra.data')
        self.assertEqual(self.prune(self.proof(remote, repo / '.git'), repos=(repo,))[0], 1)
        self.assertEqual(self.git(peer, 'rev-parse', '--verify', 'HEAD'), secret)

    def test_alternate_chain_preserves_local_and_remote_lenders(self):
        base = self.repo('base')
        remote = self.remote(base)
        middle, head = self.unit / 'middle', self.unit / 'head'
        for src, dest in ((base, middle), (middle, head)):
            self.clone(src, dest, '--shared')
        self.git(head, 'commit', '--allow-empty', '-qm', 'not pushed')
        stash = self.git(head, 'rev-parse', 'HEAD')
        peer = self.slot('other') / 'borrower'
        self.clone(head, peer, '--shared')
        self.file('raw.data')
        stores = {repo / '.git' for repo in (base, middle, head)}
        keep, _ = kept_git(self.local, remote, self.unit, SimpleNamespace(stores=stores, markers=set()),
                           True, lambda _: True)
        self.assertEqual(self.prune(keep, repos=(base, middle, head))[0], 1)
        self.assertEqual(self.git(peer, 'log', '-1', '--format=%H'), stash)
