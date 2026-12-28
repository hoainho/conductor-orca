from contextlib import redirect_stdout
from datetime import timezone
import fcntl
import io
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from conductor_orca import disk_gc

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / 'bin' / 'disk-gc'
DAY = 86400


class SweepTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name).resolve()
        self.state = self.home / '.conductor'
        self.state.mkdir()
        self.report = self.state / 'storage-report.json'
        self.settings = {'approved_by': 'owner', 'approved_ref': 'item:393', 'durable_repos': [],
                         'report_only_patterns': {'playpark': ['playpark|zoey'], 'smartosc': ['smartosc']},
                         'item_bots': ['boss']}
        self.config = self.home / 'retention.json'
        self.ledger = self.put('orca-ledger.jsonl', '')
        self.keep = self.put('keep.tsv', '# fixture\nitem:300\ttest\towner\t2026-12-28\n')
        self.workers = []
        self.items = {}
        self.late_workers = []
        self.process_paths = []
        self.late_process_paths = []
        self.process_arguments = []
        self.after_stage = None
        self.worker_reads = 0
        self.process_reads = 0
        self.scope = 'all'
        self.total_delta = 0
        self.orca_error = False
        self.process_error = False
        self.clock = time.time() + 9 * DAY
        env = {'HOME': str(self.home), 'PATH': os.environ['PATH'], 'ORCA': '/fake/orca',
               'ORCA_LEDGER': str(self.ledger), 'ORCA_TEST_SHOULD_DISAPPEAR': 'test',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
               'GIT_AUTHOR_NAME': 'Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
               'GIT_COMMITTER_NAME': 'Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid'}
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        self.enterContext(mock.patch.object(disk_gc.common, 'HOME', str(self.home)))

    def put(self, relative, value=b'fixture'):
        path = self.state / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else value.encode())
        return path

    def launch(self, name, ident, item=101, company='personal', worktree='/workspace/shared', hook=False):
        row = dict(checkpoint_id=name, dispatch=ident, dispatch_event='dispatch', item=item,
                   company=company, bot='boss', worktree_path=worktree, ts='2026-12-01T06:00:00Z')
        if hook:
            row['hook_context_id'] = name
        with self.ledger.open('a') as out:
            out.write(json.dumps(row) + '\n')

    def worker(self, ident, *, active=False, worktree='/workspace/shared'):
        return dict(dispatchId=ident, dispatchStatus='dispatched' if active else 'completed',
                    workerState='ready' if active else 'succeeded', dispatchedAt='2026-12-01 06:00:00',
                    projection={'workspace': {'id': 'repo::' + worktree}})

    def observation(self, local, *argv, **kwargs):
        executable, *args = argv
        if executable == '/fake/orca':
            self.assertFalse(any(k.startswith('ORCA_') for k in local.env))
            self.assertIn('--environment', args)
            if self.orca_error:
                raise disk_gc.Unverified('orca: FileNotFoundError')
            if args[:2] == ['orchestration', 'worker-list']:
                self.assertIn('--full', args)
                self.assertEqual(args[args.index('--limit') + 1], '100')
                start = int(args[args.index('--cursor') + 1]) if '--cursor' in args else 0
                if not start:
                    self.worker_reads += 1
                workers = self.workers + (self.late_workers if self.worker_reads > 1 else [])
                page = workers[start:start + 100]
                next_cursor = str(start + 100) if start + 100 < len(workers) else None
                result = dict(workers=page, scope={'source': self.scope},
                              page={'total': len(workers) + self.total_delta, 'hasMore': bool(next_cursor),
                                    'nextCursor': next_cursor})
            elif args[:3] == ['bot', 'item', 'list']:
                result = {'items': [row for row in self.items.values() if row['status'] == 'in_progress'],
                          'nextCursor': None}
            elif args[:3] == ['bot', 'item', 'show']:
                row = self.items[int(args[args.index("--environment") + 2])]
                result = {'item': {k: v for k, v in row.items() if k != 'events'}, 'events': row.get('events', []),
                          'nextCursor': None}
            else:
                self.fail(args)
            return json.dumps({'ok': True, 'result': result}).encode()
        if executable == 'lsof':
            self.process_reads += 1
            if self.process_error:
                raise disk_gc.Unverified('lsof: TimeoutExpired')
            if self.process_reads > 1 and self.after_stage is not None:
                self.after_stage()
            paths = self.process_paths + (self.late_process_paths if self.process_reads > 1 else [])
            return b'p100\0\n' + b''.join(b'fcwd\0n' + os.fsencode(p) + b'\0\n' for p in paths)
        if executable == 'ps':
            return os.fsencode('sleep 100\n' + '\n'.join(self.process_arguments))
        return self.real_run(local, *argv, **kwargs)

    real_run = staticmethod(disk_gc.Local.run)

    def sweep(self, *args, status=0):
        self.config.write_text(json.dumps(self.settings))
        self.worker_reads = self.process_reads = 0
        with (mock.patch.object(time, 'time', return_value=self.clock),
              mock.patch('conductor_orca.disk_gc_sweep.DEFAULT_CONFIG', self.config),
              mock.patch.object(disk_gc.Local, 'run', autospec=True, side_effect=self.observation),
              redirect_stdout(io.StringIO()) as output):
            code = disk_gc.main(['sweep', *args])
        data = json.loads(self.report.read_text()) if self.report.exists() else {}
        self.assertEqual(code, status, (output.getvalue(), data.get('errors')))
        if data:
            self.assertIn('APFS', output.getvalue())
        return data

    def entries(self, doc):
        return {Path(row['path']): row for row in doc['entries']}

    def deletions(self, doc):
        return {Path(row['path']): row['kind'] for row in doc['deletions']}

    def git(self, repo, *args):
        return subprocess.check_output(['git', '-C', repo, *args], stderr=subprocess.STDOUT).strip()

    def init(self, relative):
        path = self.home / relative
        path.mkdir(parents=True)
        self.git(path, 'init', '-b', 'main')
        (path / 'proof.txt').write_text('committed source\n')
        self.git(path, 'add', 'proof.txt')
        self.git(path, 'commit', '-m', 'base')
        return path

    def test_table_and_dry_run(self):
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        locked = {
            'node_modules': 'package-lock.json', 'venv': 'uv.lock', '_cacache': 'package-lock.json',
            '.pnpm-store': 'pnpm-lock.yaml', '__pycache__': 'uv.lock',
        }
        builds = dict.fromkeys(('.next', 'dist', 'out', 'target', 'DerivedData', '.build'), 'package.json')
        expected = {}
        for name, marker in (locked | builds).items():
            parent = self.state / 'scratch' / f'case-{name}'
            self.put(parent / marker, '{}')
            self.put(parent / name / 'artifact')
            expected[parent / name] = 'dependency' if name in locked else 'build'
        for ext in ('.f32le', '.raw', '.pcm', '.exr', '.png', '.jpg', '.webp', '.gif', '.mp4', '.mov', '.webm'):
            expected[self.put('scratch/captures/capture' + ext)] = 'media'
        dupe = self.put('scratch/content/copy.txt', (durable / 'proof.txt').read_bytes())
        expected[dupe] = 'git-blob'
        unique = self.put('scratch/content/private.bin')
        repo = self.state / 'scratch/copy/archived-store'
        repo.parent.mkdir(parents=True)
        self.git(self.home, 'clone', '--bare', str(durable), str(repo))
        expected[repo] = 'git-repo'
        reserved = [self.put('claude-dispatch/sample/scope.json'), self.put('claude-dispatch/sample/run.json'),
                    self.put('checkpoints/permanent.md'), self.put('scratch/captures/keep.tsv')]
        blank = self.state / 'claude-dispatch/sample/scratch'
        blank.mkdir()
        doc = self.sweep()
        self.assertEqual(self.deletions(doc), expected)
        self.assertTrue(all(p.exists() for p in (*expected, unique, *reserved, blank)))
        self.assertFalse((self.state / '.sweep-stage').exists())
        self.assertFalse((self.state / 'disk-gc.lock').exists())
        self.assertEqual(stat.S_IMODE(self.report.stat().st_mode), 0o600)
        applied = self.sweep('--apply')
        self.assertEqual(self.deletions(applied), expected)
        self.assertTrue(all(not p.exists() for p in expected))
        self.assertTrue(all(p.exists() for p in (unique, *reserved, blank)))

    def test_apply_gates_and_missing_orca(self):
        media = self.put('scratch/folder/capture.png')
        good = self.keep.read_text()
        for raw in (None, '', '# empty\n', 'item:300\n', 'oops\ttest\towner\t2026-12-28\n',
                    '/missing\ttest\towner\t2026-12-28\n'):
            with self.subTest(keep=raw):
                self.keep.unlink(missing_ok=True)
                if raw is not None:
                    self.keep.write_text(raw)
                self.sweep('--apply', status=1)
                self.assertTrue(media.exists())
        self.keep.write_text(good)
        for field in ('approved_by', 'approved_ref'):
            with self.subTest(field=field):
                previous, self.settings[field] = self.settings[field], '  '
                self.sweep('--apply', status=1)
                self.settings[field] = previous
        for field, bad in (('scope', 'bound'), ('total_delta', 1), ('process_error', True), ('orca_error', True)):
            with self.subTest(field=field):
                previous = getattr(self, field)
                setattr(self, field, bad)
                self.sweep('--apply', status=1)
                if field == 'orca_error':
                    self.sweep(status=1)
                setattr(self, field, previous)
        with (self.state / 'disk-gc.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.sweep('--apply', status=1)
        self.assertTrue(media.exists())

    def test_keep_both_directions_by_item_and_cancelled(self):
        parents = [self.put(f'scratch/{name}/capture.png') for name in ('top', 'child', 'task300-test', 'ledger', 'cancelled')]
        name = self.put('scratch/child/need/proof.txt')
        with self.keep.open('a') as out:
            for p in (self.state / 'scratch/top', name):
                out.write(f'{p}\tproof\towner\t2026-12-28\n')
        self.launch('ledger', 'ctx_keep', item=300)
        self.launch('cancelled', 'ctx_cancelled', item=301)
        self.workers.extend([self.worker('ctx_keep'), self.worker('ctx_cancelled')])
        self.items[301] = {'number': 301, 'status': 'cancelled', 'description': str(parents[-1])}
        report = self.sweep('--apply')
        self.assertTrue(all(p.exists() for p in parents[:-1]))
        self.assertEqual(self.deletions(report), {parents[-1]: 'media'})
        self.assertFalse(parents[-1].exists())

    def test_complete_worker_pages_and_followup_without_ledger(self):
        root = self.put('claude-dispatch/root/scratch/capture.png')
        mixed = self.put('claude-dispatch/other/scratch/capture.png')
        free = self.put('scratch/unrelated/capture.png')
        self.launch('root', 'ctx_original')
        self.launch('other', 'ctx_second', item=102, hook=True)
        self.workers.extend(self.worker(f'ctx_fixture_{i}', worktree='/workspace/noise') for i in range(100))
        self.workers.extend([self.worker('ctx_original'), self.worker('ctx_second'), self.worker('ctx_follow', active=True)])
        self.assertEqual(self.deletions(self.sweep('--apply')), {free: 'media'})
        self.assertTrue(root.exists() and mixed.exists())
        self.assertFalse(free.exists())

    def test_reopened_worker_after_stage_restores_candidate(self):
        target = self.put('claude-dispatch/root/scratch/capture.png')
        self.launch('root', 'ctx_root')
        self.workers.append(self.worker('ctx_root'))
        self.late_workers.append(self.worker('ctx_follow', active=True))
        data = self.sweep('--apply')
        self.assertEqual(target.read_bytes(), b'fixture')
        self.assertEqual(data['summary']['removed_bytes'], 0)
        self.assertGreaterEqual(self.worker_reads, 2)

    def test_exact_open_item_reference_does_not_keep_sibling(self):
        protected = self.put('scratch/captures/keep me.png')
        sibling = self.put('scratch/captures/keep me.png-copy.png')
        quoted = self.put('scratch/captures/item-event.png')
        self.items[299] = {'number': 299, 'status': 'in_progress', 'links': [{'ref': str(protected)}],
                           'events': [{'body': f'Keep `{quoted}`.'}]}
        self.assertEqual(self.deletions(self.sweep('--apply')), {sibling: 'media'})
        self.assertTrue(protected.exists() and quoted.exists())
        self.assertFalse(sibling.exists())

    def test_ctime_beats_old_mtime_and_deps_do_not_restart_clock(self):
        recent = self.put('scratch/imported/archive.png')
        old = time.time() - 40 * DAY
        os.utime(recent, (old, old))
        self.clock = time.time()
        self.assertNotIn(recent, self.deletions(self.sweep()))
        self.clock += 9 * DAY
        recent_dep = self.put('scratch/imported/node_modules/reinstalled')
        os.utime(recent_dep, (self.clock, self.clock))
        self.assertIn(recent, self.deletions(self.sweep()))

    def test_repo_bundle_and_unique_export_and_dirty_checkout(self):
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        store = self.state / 'scratch/old/backup'
        store.parent.mkdir(parents=True)
        self.git(self.home, 'clone', '--bare', str(durable), str(store))
        checkout = self.state / 'scratch/checkout'
        self.git(self.home, 'clone', str(durable), str(checkout))
        self.git(checkout, 'commit', '--allow-empty', '-m', 'missing')
        oid = self.git(checkout, 'rev-parse', 'HEAD').decode()
        self.git(checkout, 'push', str(store), 'HEAD:refs/heads/missing')
        dirty = self.put(checkout / 'proof.txt', 'local modification')
        untracked = self.put(checkout / 'in-progress.png', 'new texture')
        self.put('scratch/export/app/package.json', '{}')
        exported = self.put('scratch/export/app/assets/texture.png', 'unique texture')
        source = self.put('scratch/export/app/src.mjs', 'unique program')
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc)[store], 'git-repo')
        self.assertFalse(store.exists())
        for path, data in ((dirty, 'local modification'), (untracked, 'new texture'),
                           (exported, 'unique texture'), (source, 'unique program')):
            self.assertEqual(path.read_text(), data)
        [bundle] = store.parent.glob('*.bundle')
        self.assertIn(oid.encode(), self.git(durable, 'bundle', 'list-heads', str(bundle)))
        self.git(durable, 'bundle', 'verify', str(bundle))
        self.assertTrue((checkout / '.git').is_dir())
        self.sweep('--apply')
        self.assertEqual(untracked.read_text(), 'new texture')
        self.assertEqual(exported.read_text(), 'unique texture')

    def test_git_empty_config_alternates_stash_and_remote_only(self):
        source = self.init('local-remote')
        durable = self.init('durable')
        (source / 'proof.txt').write_text('only local origin has this\n')
        self.git(source, 'commit', '-am', 'unique')
        bad = self.state / 'scratch/bad-alternates'
        staged = self.state / 'scratch/stash'
        remote = self.state / 'scratch/local-origin'
        bad.parent.mkdir()
        self.git(self.home, 'clone', '--shared', str(source), str(bad))
        (bad / '.git/objects/info/alternates').write_text(str(self.home / 'gone') + '\n')
        self.git(self.home, 'clone', str(source), str(staged))
        (staged / 'proof.txt').write_text('only stash')
        self.git(staged, 'stash', 'push')
        self.git(self.home, 'clone', '--bare', str(source), str(remote))
        self.assertFalse(self.deletions(self.sweep()))
        self.settings['durable_repos'] = [str(durable)]
        result = self.sweep('--apply', status=1)
        self.assertTrue((bad / '.git').exists() and (staged / '.git').exists())
        self.assertFalse(remote.exists())
        self.assertTrue(list(remote.parent.glob('*.bundle')))
        self.assertIn(remote, self.deletions(result))

    def test_symlink_external_lock_and_hardlinks(self):
        outside = self.home / 'outside'
        outside.mkdir()
        external = self.put(outside / 'source.png')
        project = self.put('scratch/project/package-lock.json', f'{{"x":"file:{external}"}}').parent
        dep = self.put(project / 'node_modules' / 'generated')
        link = self.put('scratch/linked/package-lock.json', '{}').parent / 'node_modules'
        link.symlink_to(outside, target_is_directory=True)
        a = self.put('scratch/hard/one.png')
        b = self.state / 'scratch/another-entry/two.png'
        b.parent.mkdir()
        os.link(a, b)
        allocated = a.stat().st_blocks * 512
        data = self.sweep('--apply')
        self.assertFalse(a.exists() or b.exists())
        self.assertEqual(data['summary']['removed_bytes'], allocated)
        self.assertTrue(dep.exists() and external.exists() and link.is_symlink())

    def test_privacy_process_paths_and_hook_lock(self):
        private = self.put('scratch/zoey-old/package-lock.json', 'unreadable JSON')
        private2 = self.put('scratch/team/node_modules/package-lock.json', 'unreadable JSON')
        self.launch('team', 'ctx_private', company='smartosc')
        self.put(private.parent / 'node_modules/capture.png')
        busy = self.put('scratch/busy/capture.png')
        late = self.put('scratch/late/capture.png')
        arg = self.put('scratch/argument name/capture.png')
        self.process_arguments.append(f'helper "{arg}"')
        self.process_paths.append(busy.parent)
        self.late_process_paths.append(late)
        hooks = [self.put(f'hook-flags.jsonl.calls-{i}.json', '{}') for i in ('locked', 'idle')]
        locks = [self.put(h.with_name(h.name + '.lock'), '') for h in hooks]
        from conductor_orca import disk_gc_sweep as sweep
        real_open = sweep.regular_file
        def forbid_private(path):
            self.assertFalse(path.is_relative_to(private.parent) or path.is_relative_to(private2.parent.parent))
            return real_open(path)
        with (locks[0].open('r+') as held, mock.patch.object(sweep, 'regular_file', side_effect=forbid_private)):
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            doc = self.sweep('--apply')
        entries = self.entries(doc)
        self.assertEqual(entries[private.parent]['company'], 'playpark')
        self.assertEqual(entries[private2.parent.parent]['company'], 'smartosc')
        self.assertTrue(all(p.exists() for p in (busy, late, arg, hooks[0], *locks)))
        self.assertFalse(hooks[1].exists())

    def test_interrupted_stage_recovery_and_no_overwrite(self):
        from conductor_orca import disk_gc_sweep as sweep
        media = self.put('scratch/item/capture.png')
        original = sweep.process_snapshot

        def interrupted(local, state):
            if self.process_reads:
                raise KeyboardInterrupt
            return original(local, state)

        with mock.patch.object(sweep, 'process_snapshot', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.sweep('--apply')
        self.assertFalse(media.exists())
        self.sweep()
        self.assertFalse(media.exists(), 'dry run must not restore or delete stage')
        self.sweep('--apply')
        self.assertEqual(media.read_bytes(), b'fixture')

    def test_stage_never_overwrites_recreated_source_or_removes_new_content(self):
        media = self.put('scratch/item/capture.png')
        sibling = self.put('scratch/item/sibling.mp4')
        unrelated = self.put('scratch/another/capture.png')
        def during_recheck():
            self.assertFalse(media.exists() or sibling.exists())
            self.put(media, 'new producer')
            self.put('scratch/item/late.txt', 'old timestamp, new inode')
        self.after_stage = during_recheck
        doc = self.sweep('--apply', status=1)
        self.assertEqual(media.read_text(), 'new producer')
        self.assertTrue(sibling.exists())
        self.assertFalse(unrelated.exists())
        self.assertTrue(any('stage retained' in error for error in doc['errors']))
        self.after_stage = None
        self.sweep('--apply', status=1)
        self.assertEqual(media.read_text(), 'new producer')
        media.unlink()
        self.sweep('--apply')
        self.assertEqual(media.read_bytes(), b'fixture')

    def test_missing_commit_bundle_failure_retains_store(self):
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        repo = self.init('.conductor/scratch/repo')
        self.git(repo, 'commit', '--allow-empty', '-m', 'unbacked commit')
        with mock.patch('conductor_orca.disk_gc_sweep.create_bundle',
                        side_effect=disk_gc.Unverified('git bundle verify: fixture failure')):
            doc = self.sweep('--apply', status=1)
        self.assertTrue((repo / '.git').is_dir())
        self.assertTrue(any('bundle verify' in error for error in doc['errors']))

    def test_old_report_budget_unknown_and_per_item_error(self):
        unknown = self.put('checkpoints/folder/snapshot.custom')
        self.clock += 32 * DAY
        self.report.write_text(json.dumps({'generated_at': '2001-01-01T00:00:00+00:00'}))
        self.assertIn(unknown, [Path(row['path']) for row in self.sweep('--apply', status=1)['over_30_days']])
        self.assertTrue(unknown.exists())
        self.report.unlink()
        free = self.put('scratch/free/capture.png')
        bad = self.state / 'scratch/bad'
        bad.mkdir()
        from conductor_orca import disk_gc_sweep as sweep
        inventory = sweep.inventory
        def unreadable(path, *args, **kwargs):
            if path == bad.name:
                raise PermissionError('fixture')
            return inventory(path, *args, **kwargs)
        with mock.patch.object(sweep, 'inventory', side_effect=unreadable):
            doc = self.sweep('--apply', status=1)
        self.assertFalse(free.exists())
        self.assertTrue(bad.exists() and doc['errors'])
        self.assertIn('unknown', doc['by_company'])
        self.assertIn('.custom', doc['unknown_by_extension'])

    def test_checkpoint_dispatch_and_utc(self):
        self.launch('new-lane', 'ctx_new')
        self.assertEqual(disk_gc.dispatch_index(self.ledger, ['new-lane'])['new-lane'][1], ['ctx_new'])
        from conductor_orca.disk_gc_sweep import dispatched_time
        self.assertEqual(dispatched_time('2026-09-03 08:15:00').tzinfo, timezone.utc)

    def test_old_mode_rejected_and_launch_agent_is_uninstalled_template(self):
        result = subprocess.run([sys.executable, BIN, 'scratch'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        plist = plistlib.loads((ROOT / 'ops/dev.conductor.disk-gc.plist').read_bytes())
        self.assertIn('/3.12/', plist['ProgramArguments'][0])
        self.assertEqual(plist['ProgramArguments'][-1], 'sweep')
        self.assertIn('ORCA', plist['EnvironmentVariables'])
        self.assertIn('PATH', plist['EnvironmentVariables'])
        self.assertIn(plist['StartCalendarInterval']['Hour'], range(8, 18))
