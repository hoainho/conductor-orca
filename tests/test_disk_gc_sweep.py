from contextlib import redirect_stdout
from datetime import datetime, timezone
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

from conductor_orca import disk_gc, dispatch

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
                         'report_only_patterns': {'playpark': ['playpark|zoey'], 'smartosc': ['smartosc']}}
        self.bots = [{'id': 'boss', 'name': 'BOSS'}, {'id': 'studio', 'name': 'Studio', 'server': None},
                     {'id': 'remote', 'name': 'Remote', 'server': {'on': 'mini'}}]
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

    def launch(self, name, ident, item=101, company='personal', worktree='/workspace/shared', hook=False,
               ts='2026-12-01T06:00:00Z', event='dispatch'):
        row = dict(checkpoint_id=name, dispatch=ident, dispatch_event=event, item=item,
                   bot='boss', worktree_path=worktree, ts=ts)
        if company is not None:
            row['company'] = company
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
            elif args[:2] == ['bot', 'list']:
                if self.bots is None:
                    raise disk_gc.Unverified('bot list unavailable')
                result = {'bots': self.bots}
            elif args[:3] == ['bot', 'item', 'list']:
                bot = args[args.index('--bot') + 1].lower()
                self.assertIn(bot, ('boss', 'studio'))
                result = {'items': [row for row in self.items.values()
                                    if row.get('bot', 'boss') == bot and row['status'] == 'in_progress'],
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
        self.assertTrue(all(p.exists() for p in (*expected, dupe, unique, *reserved, blank)))
        self.assertFalse((self.state / '.sweep-stage').exists())
        self.assertFalse((self.state / 'disk-gc.lock').exists())
        self.assertEqual(stat.S_IMODE(self.report.stat().st_mode), 0o600)
        applied = self.sweep('--apply')
        self.assertEqual(self.deletions(applied), expected)
        self.assertTrue(all(not p.exists() for p in expected))
        self.assertTrue(all(p.exists() for p in (dupe, unique, *reserved, blank)))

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
        from conductor_orca.disk_gc_observe import dispatched_time
        self.assertEqual(dispatched_time('2026-09-03 08:15:00').tzinfo, timezone.utc)

    def test_dispatch_gpt_and_claude_handoff_share_one_sweep_slot(self):
        checkpoint = '47d34a2d-92e0-490f-9bc3-005952014653'
        gpt, claude = 'openai-codex/gpt-6.2-sol:high', 'anthropic/claude-sonnet-5-6:high'
        first, handoff = (datetime.fromisoformat(stamp) for stamp in
                          ('2026-12-01T06:00:00+00:00', '2026-12-03T06:00:00+00:00'))
        worktree = self.home / 'worktree'
        worktree.mkdir()
        worktree_id = f'fixture::{worktree}'
        row = dict(dispatch_event='dispatch', company='personal', item=101, bot='boss', role='implement',
                   quota_task='fixture', checkpoint_id=checkpoint, model_requested=gpt, attempt=1)

        def orca(cmd, spec=None):
            if cmd[3] == str(ROOT / 'bin/install-claude-hooks'):
                return subprocess.CompletedProcess(cmd, 0, '')
            if cmd[1:3] == ['agent', 'list']:
                result = dict(agents=[], truncated=False)
            else:
                self.assertEqual(cmd[1:3], ['orchestration', 'worker-start'])
                result = dict(dispatchId='ctx_claude' if '--retry-of' in cmd else 'ctx_gpt',
                              taskId='fixture', state='ready',
                              launch={'effective': {'agent': cmd[cmd.index('--agent') + 1],
                                                    'model': cmd[cmd.index('--model') + 1]}})
            return subprocess.CompletedProcess(cmd, 0, json.dumps(dict(ok=True, result=result)))

        def flags(agent, model):
            return ['--agent', agent, '--model', model]

        # Exercise the actual launch/storage boundary with preselected routes; quota policy is not under test.
        with (mock.patch.object(dispatch.model_route, 'state_directory', return_value=self.state),
              mock.patch.object(dispatch, '_run', side_effect=orca),
              mock.patch.object(dispatch.ledger, '_provenance', return_value={}),
              mock.patch.object(dispatch, 'datetime') as clock, redirect_stdout(io.StringIO())):
            clock.now.side_effect = (first, handoff)
            dispatch._start(flags, row, gpt, existing_worktree=worktree_id)
            [original] = [json.loads(line) for line in self.ledger.read_text().splitlines()]
            self.assertNotIn('hook_context_id', original)
            self.assertNotIn('hook_flags_start', original)
            scratch = self.state / 'claude-dispatch' / original['checkpoint_id'] / 'scratch'
            self.assertTrue(scratch.is_dir())
            inode = scratch.stat().st_ino
            evidence = self.put(scratch / 'evidence.txt', 'original attempt')
            self.workers.append(self.worker(original['dispatch'], worktree=str(worktree)))
            self.settings['slots_expire_from'] = first.isoformat()
            self.assertEqual(self.deletions(self.sweep()), {evidence: 'slot'})

            hook_log = self.put('hook-flags.jsonl', '{}\n').stat()
            successor = dict(row, dispatch_event='handoff', attempt=2, retry_of=original['dispatch'])
            dispatch._start(lambda a, m: [*flags(a, m), '--retry-of', original['dispatch']], successor, claude,
                            existing_worktree=worktree_id, claude_scope=dispatch._scope_bytes(
                                {'role': 'implement', 'scope': ['src/example.py']}))

        predecessor, replacement = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        self.assertEqual((predecessor['ts'], replacement['ts']), (first.isoformat(), handoff.isoformat()))
        self.assertEqual(replacement['hook_context_id'], predecessor['checkpoint_id'])
        self.assertEqual(replacement['hook_flags_start'], [hook_log.st_dev, hook_log.st_ino, hook_log.st_size])
        self.assertEqual(scratch.stat().st_ino, inode)
        self.workers.append(self.worker(replacement['dispatch'], worktree=str(worktree)))
        self.settings['slots_expire_from'] = '2026-12-02T06:00:00+00:00'
        self.assertFalse(self.deletions(self.sweep()))  # Only the handoff falls after this cutoff.
        self.settings['slots_expire_from'] = first.isoformat()
        report = self.sweep()
        self.assertEqual(self.deletions(report), {evidence: 'slot'})
        [entry] = report['entries']
        self.assertEqual((entry['path'], entry['company'], entry['items']), (str(scratch.parent), 'personal', [101]))
        self.assertEqual({p.name for p in scratch.parent.iterdir()}, {'scratch', 'scope.json', 'run.json'})

    def enable_slots(self):
        self.settings['slots_expire_from'] = '2026-12-01T06:00:00+00:00'

    def slot(self, name, filename='notes.txt', **launch):
        self.launch(name, name, **launch)
        self.workers.append(self.worker(name))
        return self.put(f'claude-dispatch/{name}/scratch/{filename}')

    def test_slots_first_launch_and_whole_tree_clock(self):
        self.enable_slots()
        self.settings['slot_quiet_days'] = 8
        before = self.slot('before', ts='2026-12-01T12:59:59+07:00')
        self.launch('before', 'handoff-before', ts='2026-12-04T00:00:00Z', event='handoff')
        self.workers.append(self.worker('handoff-before'))
        after = self.slot('after')
        self.launch('after', 'handoff-after', ts='2026-12-03T00:00:00Z', event='handoff')
        self.workers.append(self.worker('handoff-after'))
        recent = self.slot('recent')
        dependency = self.put(recent.parent / 'node_modules/new-entry')
        os.utime(dependency, (self.clock - 7 * DAY, self.clock - 7 * DAY))
        result = self.sweep('--apply')
        self.assertEqual(self.deletions(result), {after: 'slot'})
        self.assertTrue(before.exists() and recent.exists() and dependency.exists())
        self.assertTrue(after.parent.is_dir() and not after.exists())

    def test_slots_ledger_privacy_keep_and_cross_bot_exact_path(self):
        self.enable_slots()
        protected = self.slot('open', 'nested/keep me.txt', company='pixelforge')
        sibling = self.put(protected.with_name('keep me.txt-copy'))
        loose = self.put(protected.parent / 'scope.json')
        run = self.put(protected.parent / 'run.json')
        self.items[299] = {'number': 299, 'bot': 'studio', 'status': 'in_progress',
                           'events': [{'body': f'Keep `{protected}`.'}]}
        kept = self.slot('kept', item=300)
        keep_path = self.slot('kept-path', item=301)
        with self.keep.open('a') as out:
            out.write(f'{keep_path}\tproof\towner\t2026-12-28\n')
        private = self.slot('private', 'legacy.png', company='playpark')
        missing = self.slot('missing-company', 'legacy.png', company=None)
        result = self.sweep('--apply')
        self.assertEqual(self.deletions(result), {sibling: 'slot'})
        self.assertTrue(all(p.exists() for p in (protected, loose, run, kept, keep_path, private, missing)))

    def test_slot_reopened_worker_and_late_open_item_restore(self):
        self.enable_slots()
        target = self.slot('reopened')
        self.late_workers.append(self.worker('resumed', active=True))
        report = self.sweep('--apply')
        self.assertTrue(target.is_file())
        self.assertEqual(report['deferred'][0]['reason'], 'worker-changed-after-stage')
        self.late_workers.clear()
        self.clock += 1
        orig = self.observation
        def add_reference(local, *argv, **kwargs):
            if argv[1:3] == ('bot', 'list') and not target.exists():
                self.items[299] = {'number': 299, 'bot': 'studio', 'status': 'in_progress', 'path': str(target)}
            return orig(local, *argv, **kwargs)
        with mock.patch.object(self, 'observation', side_effect=add_reference):
            report = self.sweep('--apply')
        self.assertTrue(target.is_file())
        self.assertEqual(report['deferred'][0]['reason'], 'open-item-reference-after-stage')

    def test_slot_clone_bundle_round_trip_and_stash(self):
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        scope = self.put('claude-dispatch/git/scope.json')
        scratch = self.slot('git').parent
        repo, stashed = scratch / 'clone', scratch / 'stashed'
        for path in (repo, stashed):
            self.git(self.home, 'clone', str(durable), str(path))
        (repo / 'proof.txt').write_text('not on origin\n')
        self.git(repo, 'commit', '-am', 'unpublished')
        tip = self.git(repo, 'rev-parse', 'HEAD')
        (stashed / 'proof.txt').write_text('stash payload')
        self.git(stashed, 'stash', 'push')
        result = self.sweep('--apply')
        self.assertEqual(self.deletions(result)[repo], 'slot')
        self.assertFalse(repo.exists())
        self.assertEqual(self.git(stashed, 'show', 'stash:proof.txt'), b'stash payload')
        [bundle] = scope.parent.glob('*.bundle')
        restored = self.home / 'restored'
        self.git(self.home, 'clone', '-b', 'main', str(bundle), str(restored))
        self.assertEqual(self.git(restored, 'rev-parse', 'HEAD'), tip)
        self.assertEqual((restored / 'proof.txt').read_text(), 'not on origin\n')

    def test_slot_linked_worktrees_all_inside_or_all_held(self):
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        scratch = self.slot('linked').parent
        for label in ('internal', 'external', 'protected'):
            primary = scratch / label
            self.git(self.home, 'clone', str(durable), str(primary))
            linked = (self.home if label == 'external' else scratch) / f'{label}-linked'
            self.git(primary, 'worktree', 'add', '-b', label, str(linked))
        nested = scratch / 'internal/subtrees/nested'
        self.git(scratch / 'internal', 'worktree', 'add', '--detach', str(nested))
        self.git(nested, 'commit', '--allow-empty', '-m', 'linked checkout detached commit')
        oid = self.git(nested, 'rev-parse', 'HEAD')
        pinned = scratch / 'protected-linked/proof.txt'
        self.items[299] = {'number': 299, 'status': 'in_progress', 'path': str(pinned)}
        self.sweep('--apply')
        self.assertFalse((scratch / 'internal').exists() or (scratch / 'internal-linked').exists())
        [bundle] = scratch.parent.glob('*.bundle')
        self.assertIn(oid, self.git(durable, 'bundle', 'list-heads', str(bundle)))
        for path in (scratch / 'external', self.home / 'external-linked',
                     scratch / 'protected', pinned.parent):
            self.assertEqual(self.git(path, 'show', 'HEAD:proof.txt'), b'committed source')

    def test_slot_process_and_bad_git_leave_other_slots_eligible(self):
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        busy = self.slot('busy')
        self.process_paths.append(busy.parent)
        scratch = self.slot('mixed').parent
        repo = scratch / 'broken-git'
        self.git(self.home, 'clone', str(durable), str(repo))
        (repo / '.git/HEAD').write_text('broken head\n')
        report = self.sweep('--apply', status=1)
        self.assertEqual(self.deletions(report), {scratch / 'notes.txt': 'slot'})
        self.assertTrue(busy.exists() and (repo / 'proof.txt').exists())
        self.assertTrue(any(str(repo) in error for error in report['errors']))

    def test_retention_slot_validation_and_bot_discovery_gate(self):
        for key, value in [('slots_expire_from', '2026-12-01T06:00'), ('slots_expire_from', False),
                           ('slot_quiet_days', 6), ('slot_quiet_days', 7.5), ('slot_quiet_days', True)]:
            with self.subTest(key=key, value=value):
                self.settings[key] = value
                self.sweep(status=1)
                del self.settings[key]
        media = self.put('scratch/legacy/capture.png')
        self.bots = None
        report = self.sweep('--apply', status=1)
        self.assertTrue(media.exists() and report['apply_refused'])

    def test_hashed_legacy_build_requires_every_signal(self):
        self.enable_slots()
        cases = ('base-dist', 'dist-cand', 'build-release', 'final-build', 'package-dist',
                 'dist-source', 'shallow-dist', 'dist-no-index', 'dist-index-src', 'git-dist', 'finaldist')
        for name in cases:
            root = self.state / 'scratch/snapshot' / name
            if name != 'dist-no-index':
                self.put(root / 'index.html')
            else:
                self.put(root / 'capture.png')
            for i in range(4 if name == 'shallow-dist' else 5):
                self.put(root / f'assets/app{i}-B3kd9QxZ.{"js" if i % 2 else "css"}')
            extra = {'package-dist': 'nested/package.json', 'dist-source': 'nested/source.blend',
                     'dist-index-src': 'src/file.js', 'git-dist': 'nested/.git'}
            if name in extra:
                self.put(root / extra[name])
        result = self.sweep('--apply')
        self.assertEqual(self.deletions(result), {self.state / 'scratch/snapshot' / name: 'build' for name in cases[:4]})

    def test_item_token_exact_uuid_and_mktemp_suffix(self):
        uuid = self.put('scratch/53e7300c-3000-4bd1-8888-000000000000/capture.png')
        ledger_uuid = self.put('scratch/caa52397-b7ab-4e52-a5d4-55130496f70e/capture.png')
        self.launch(ledger_uuid.parent.name, 'ledger-uuid', item=300)
        self.workers.append(self.worker('ledger-uuid'))
        kept = [self.put(f'scratch/{name}/capture.png') for name in ('wp300-abc', 'nick-300-x')]
        other = self.put('scratch/nick-1300-x/capture.png')
        mktemp = self.put('scratch/475-independent.jlAFH0D3/capture.png')
        with self.keep.open('a') as out:
            out.write('item:3\tproof\towner\t2026-12-28\n')
        report = self.sweep('--apply')
        self.assertEqual(self.deletions(report), dict.fromkeys((uuid, other, mktemp), 'media'))
        self.assertEqual(self.entries(report)[mktemp.parent]['items'], [475])
        self.assertTrue(all(p.exists() for p in (*kept, ledger_uuid)))

    def test_owner_review_groups_old_unknown_and_omits_protected(self):
        base = self.state / 'scratch/475-old'
        for filename in ('visuals/scene.a', 'visuals/nested/scene.b', 'outside/small.a'):
            self.put(base / filename, b'a' * 11 * 1024**2)
        for name in ('playpark-old', 'smartosc-old', '300-old'):
            self.put(f'scratch/{name}/known/big.a', b'x' * 20 * 1024**2)
        media = self.put(base / 'visuals/snapshot.png', b'x' * 20 * 1024**2)
        result = self.sweep()
        self.assertIn(media, self.deletions(result))
        [row] = result['owner_review']
        self.assertEqual(Path(row['path']), base / 'visuals')
        self.assertEqual(row['items'], [475])
        self.assertGreaterEqual(row['age_days'], 7)
        self.assertEqual(row['allocated_bytes'], sum((base / p).stat().st_blocks * 512
                                                    for p in ('visuals/scene.a', 'visuals/nested/scene.b')))
        self.assertEqual(row['reasons'], {'unknown-content': row['allocated_bytes']})

    def test_old_mode_rejected_and_launch_agent_is_uninstalled_template(self):
        result = subprocess.run([sys.executable, BIN, 'scratch'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        plist = plistlib.loads((ROOT / 'ops/dev.conductor.disk-gc.plist').read_bytes())
        self.assertIn('/3.12/', plist['ProgramArguments'][0])
        self.assertEqual(plist['ProgramArguments'][-1], 'sweep')
        self.assertIn('ORCA', plist['EnvironmentVariables'])
        self.assertIn('PATH', plist['EnvironmentVariables'])
        self.assertIn(plist['StartCalendarInterval']['Hour'], range(8, 18))
