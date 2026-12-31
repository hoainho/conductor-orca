from contextlib import redirect_stdout
from datetime import datetime, timezone
import fcntl
import io
import json
import os
from pathlib import Path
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
        self.bot_reads = 0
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
        if item:
            self.items.setdefault(item, dict(number=item, status='done', closedAt=int((self.clock - 2 * DAY) * 1000)))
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
                self.bot_reads += 1
                if self.bots is None:
                    raise disk_gc.Unverified('bot list unavailable')
                result = {'bots': self.bots}
            elif args[:3] == ['bot', 'item', 'list']:
                bot = args[args.index('--bot') + 1].lower()
                self.assertIn(bot, ('boss', 'studio'))
                self.assertIn('--all', args)
                result = {'items': [row for row in self.items.values() if row.get('bot', 'boss') == bot],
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
        self.stdout = output.getvalue()
        self.assertEqual(code, status, (self.stdout, data.get('errors')))
        if data:
            self.assertIn('APFS', self.stdout)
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
            self.items[101] = dict(number=101, status='done', closedAt=int((self.clock - 2 * DAY) * 1000))
            self.settings['slots_expire_from'] = first.isoformat()
            self.assertEqual(self.deletions(self.sweep()), {scratch: 'slot'})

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
        self.assertEqual(self.deletions(report), {scratch: 'slot'})
        [entry] = report['entries']
        self.assertEqual((entry['path'], entry['company'], entry['items']), (str(scratch), 'personal', [101]))
        self.assertEqual({p.name for p in scratch.parent.iterdir()}, {'scratch', 'scope.json', 'run.json'})

    def enable_slots(self):
        self.settings['slots_expire_from'] = '2026-12-01T06:00:00+00:00'

    def slot(self, name, filename='notes.txt', **launch):
        self.launch(name, name, **launch)
        self.workers.append(self.worker(name))
        return self.put(f'claude-dispatch/{name}/scratch/{filename}')

    def approval(self, *units):
        rows = self.entries(self.sweep())
        path = self.put('approve.tsv', ''.join(f"{p}\t{rows[p]['fingerprint']}\n" for p in units))
        return ('--approve-file', str(path), '--approved-ref', 'item:393')

    def test_three_sources_only_and_quiet_whole_tree(self):
        self.enable_slots()
        automatic = self.slot('automatic').parent
        older = self.slot('older', 'capture.png', ts='2026-12-01T12:59:59+07:00')
        self.launch('older', 'handoff', event='handoff', ts='2026-12-03T00:00:00Z')
        self.workers.append(self.worker('handoff'))
        recent = self.slot('recent')
        stamp = self.clock - 23 * 3600
        os.utime(recent, (stamp, stamp))
        approved = self.put('scratch/item-101/bundle.txt').parent
        legacy = self.put('checkpoints/101-evidence/shot.png')
        permanent = self.put('checkpoints/unowned.md')
        hook = self.put('hook-flags.jsonl.calls-id.json', '{}')
        lock = self.put('hook-flags.jsonl.calls-id.json.lock', '')
        flags = self.approval(approved)
        doc = self.sweep('--apply', *flags)
        self.assertEqual(self.deletions(doc), {automatic: 'slot', approved: 'approval', hook: 'hook-state'})
        self.assertTrue(all(p.exists() for p in (older, recent, legacy, permanent, lock)))
        self.assertFalse(any(p.exists() for p in (automatic, approved, hook)))

    def test_n1_uuid_owner_keep_and_all_private_signals(self):
        self.enable_slots()
        u = '554a4ab9-644e-4974-b60d-5f77e345ce76'
        v = '6c867ae3-96f2-4944-8290-c70715f201ab'
        self.launch(u, 'privacy', item=250, company=' PlayPark-web')
        self.launch(v, 'keep', item=300)
        self.launch('path', 'path', company=None, worktree='/workspace/SmartOSC VN')
        self.launch('linked', 'linked', item=250, company=None)
        self.launch('other', 'other', item=274, company='SmartOSC VN')
        self.launch('worker', 'worker', item=275)
        self.workers.extend(self.worker(n, active=n == 'worker') for n in
                            ('privacy', 'keep', 'path', 'linked', 'other', 'worker'))
        units = {
            self.put(f'checkpoints/{u}-evidence/secret.png').parent: ('playpark', 250, 'report-only-company'),
            self.put(f'scratch/{u[:8]}-evidence/node_modules').parent: ('playpark', 250, 'report-only-company'),
            self.put(f'checkpoints/{v}-evidence/file').parent: ('personal', 300, 'keep-list'),
            self.put('claude-dispatch/path/scratch/x').parent: ('smartosc', 101, 'report-only-company'),
            self.put('claude-dispatch/linked/scratch/x').parent: ('playpark', 250, 'report-only-company'),
            self.put('scratch/nick-274-evidence/shot.png').parent: ('smartosc', 274, 'report-only-company'),
            self.put('scratch/275-independent.jlAFH0D3/x').parent: ('personal', 275, 'worker-active-or-unverified'),
        }
        flags = self.approval(*units)
        with mock.patch('conductor_orca.disk_gc_sweep.git_history', side_effect=AssertionError('protected Git read')):
            doc = self.sweep('--apply', *flags)
        for unit, (company, item, reason) in units.items():
            with self.subTest(unit=unit):
                row = self.entries(doc)[unit]
                self.assertTrue(unit.exists())
                self.assertEqual((row['company'], row['items']), (company, [item]))
                self.assertIn(reason, row['reasons'])
        self.assertNotIn('secret.png', json.dumps(doc))

    def test_n1_empty_corrupt_rotated_and_missing_first_launch(self):
        self.enable_slots()
        target = self.put('claude-dispatch/unknown/scratch/shot.png')
        for raw in ('', '{"broken":', '[]\n', '{"dispatch_event":"result"}\n'):
            self.ledger.write_text(raw)
            self.assertTrue(self.sweep('--apply', status=1)['apply_refused'])
            self.assertTrue(target.exists())
        self.ledger.write_text('')
        self.launch('unrelated', 'unrelated', item=789)
        self.launch('unknown', 'late', event='handoff', ts='2026-12-04T06:00:00Z')
        self.workers.extend((self.worker('unrelated'), self.worker('late')))
        self.assertFalse(self.deletions(self.sweep('--apply')))
        self.assertTrue(target.exists())

    def test_item_attention_lists_large_slots_blocked_by_items(self):
        from conductor_orca.disk_gc_sweep import summarize
        gib = 1024**3
        base = dict(kind='slot', company='personal', age_days=3, removed=False)
        rows = [dict(base, path='/linked', allocated_bytes=gib, reasons=['item-reference']),
                dict(base, path='/open', allocated_bytes=2 * gib, reasons=['open-item']),
                dict(base, path='/small', allocated_bytes=gib - 1, reasons=['open-item']),
                dict(base, path='/kept', allocated_bytes=3 * gib, reasons=['keep-list'])]
        report = dict(entries=rows, apply=True, owner_review=[], item_attention=[], deletions=[])
        summarize(report, self.state, {})
        self.assertEqual([row['path'] for row in report['item_attention']], ['/open', '/linked'])

    def test_done_quiet_hours_rejects_values_below_minimum_or_not_integers(self):
        for value in (23, 24.0, '24', True, None):
            with self.subTest(value=value):
                self.settings['done_quiet_hours'] = value
                doc = self.sweep(status=1)
                self.assertIn('done_quiet_hours', doc['errors'][0])

    def test_approval_validation_changed_unit_and_unknown(self):
        self.launch('seed', 'seed', item=257)
        self.workers.append(self.worker('seed'))
        changed = self.put('scratch/257-changed/files/a').parent.parent
        clean = self.put('checkpoints/257-clean/file').parent
        unknown = self.put('scratch/e7300c3a-3000-4bd1-8888-000000000000/unique').parent
        loose = self.put('checkpoints/loose.txt')
        flags = self.approval(changed, clean, unknown)
        approved = Path(flags[1])
        valid = approved.read_text()
        for invalid in ('bad\n', f'{loose}\t{"0" * 64}\n', valid.splitlines()[0] + '\n'):
            approved.write_text(valid + invalid)
            self.assertTrue(self.sweep('--apply', *flags, status=1)['apply_refused'])
            self.assertTrue(clean.exists())
        approved.write_text(valid)
        self.put(changed / 'files/new')
        doc = self.sweep('--apply', *flags)
        self.assertEqual(self.deletions(doc), {clean: 'approval'})
        rows = self.entries(doc)
        self.assertIn('approval-changed', rows[changed]['reasons'])
        self.assertIn('unknown-company', rows[unknown]['reasons'])
        self.assertTrue(loose.exists() and unknown.exists())

    def test_n2_open_item_markup_wildcards_and_parent(self):
        self.enable_slots()
        units = []
        forms = ('**{}**', '*{}*', '_{}_', '{}—ghi chú', '{}…', '“{}”', '{}’s', '`{}`', 'file://{}',
                 '[label]({})', '{}:10', '{}/*.png', '{}/child-*')
        for i, form in enumerate(forms):
            file = self.slot(f'r{i}', 'shot.png')
            units.append(file.parent)
            self.items[800+i] = dict(number=800+i, status='in_progress', bot='studio',
                                     description=form.format(units[-1] if i >= 11 else file))
        parent = self.slot('parent').parent
        units.append(parent)
        self.items[999] = dict(number=999, status='in_progress', description=f'`{parent.parent}`')
        prefix_match = self.put('scratch/101-special/shot.png').parent
        units.append(prefix_match)
        flags = self.approval(prefix_match)
        self.items[998] = dict(number=998, status='in_progress', description=f'{prefix_match.parent}/101-spec*')
        doc = self.sweep('--apply', *flags)
        self.assertFalse(self.deletions(doc))
        for unit in units:
            self.assertIn('item-reference', self.entries(doc)[unit]['reasons'])

    def test_r1_open_reference_checkpoint_trailing_slash(self):
        self.enable_slots()
        for index, template in enumerate(('{}/', '`{}/`', '~{}/', '$HOME{}/')):
            unit = self.slot(f'trailing-{index}').parent
            checkpoint = unit.parent if index < 2 else '/' + str(unit.parent.relative_to(self.home))
            self.items[800 + index] = dict(number=800 + index, status='in_progress',
                                         description=template.format(checkpoint))
        doc = self.sweep('--apply')
        self.assertFalse(self.deletions(doc))
        self.assertTrue(all('item-reference' in row['reasons'] for row in doc['entries']))

    def test_open_item_roots_and_literal_glob_prefix(self):
        self.enable_slots()
        slot = self.slot('clean').parent
        matched = self.put('scratch/nho393-101-keep/notes.txt').parent
        scratch = self.put('scratch/nho394-101-clean/notes.txt').parent
        checkpoint = self.put('checkpoints/nho393-101-keep/notes.txt').parent
        flags = self.approval(matched, scratch, checkpoint)
        self.items[800] = dict(number=800, status='in_progress',
                               description=' '.join(('~', '~/.conductor', '~/.conductor/*',
                                   '~/.conductor/scratch', '~/.conductor/scratch/*',
                                   '~/.conductor/checkpoints/*', '~/.conductor/claude-dispatch',
                                   '~/.conductor/scratch/nho393-*')))
        doc = self.sweep('--apply', *flags)
        self.assertEqual(self.deletions(doc), {slot: 'slot', scratch: 'approval', checkpoint: 'approval'})
        self.assertEqual(self.entries(doc)[matched]['reasons'], ['item-reference'])

    def test_v7_hook_batch_observes_workers_once(self):
        self.enable_slots()
        self.launch('seed', 'seed')
        self.workers.append(self.worker('seed'))
        for index in range(594):
            self.put(f'hook-flags.jsonl.calls-{index:08x}-875d-4216-b9e2-d29cfa93d927.json', '{}')
        doc = self.sweep('--apply')
        self.assertEqual(len(self.deletions(doc)), 594)
        self.assertEqual((self.worker_reads, self.process_reads), (1, 1))

    def test_v7_worker_updates_detect_new_dispatch_and_reuse_pages(self):
        self.enable_slots()
        kept, gone = (self.slot(tag, item=item, worktree=f'/work/{tag}').parent
                      for tag, item in (('kept', 101), ('gone', 102)))
        self.workers = [self.worker('kept', worktree='/work/kept'), self.worker('gone', worktree='/work/gone')]
        self.workers.extend(self.worker(f'old-{i}') for i in range(4600))
        self.late_workers = [self.worker('new-dispatch', active=True, worktree='/work/other')]
        run = self.observation
        def newest_first(local, *argv, **kwargs):
            if argv[:3] == ('/fake/orca', 'orchestration', 'worker-list') and self.worker_reads == 1 and '--cursor' not in argv:
                self.workers[:0] = self.late_workers
                self.late_workers = []
                self.launch('kept', 'new-dispatch', item=101, worktree='/work/other',
                            event='handoff', ts='2026-12-20T00:00:00Z')
            return run(local, *argv, **kwargs)
        with mock.patch.object(self, 'observation', side_effect=newest_first) as call:
            doc = self.sweep('--apply')
        continuations = [c for c in call.call_args_list if c.args[1:4] == ('/fake/orca', 'orchestration', 'worker-list')
                         and '--cursor' in c.args]
        self.assertEqual(self.deletions(doc), {gone: 'slot'})
        self.assertIn('worker-active-or-unverified', self.entries(doc)[kept]['reasons'])
        self.assertEqual(doc['dedupe_eligible_slots'], 0)
        self.assertEqual(len(continuations), 46)  # Only the initial 47-page read needs continuation pages.

    def test_v7_worker_full_retry_on_total_change(self):
        self.enable_slots()
        unit = self.slot('git-free').parent
        self.workers.extend(self.worker(f'old{i}') for i in range(101))
        run = self.observation
        attempts = []
        def changing(local, *argv, **kwargs):
            output = run(local, *argv, **kwargs)
            if argv[:3] == ('/fake/orca', 'orchestration', 'worker-list') and '--cursor' in argv and self.worker_reads < 3:
                value = json.loads(output)
                value['result']['page']['total'] += 1
                attempts.append(self.worker_reads)
                return json.dumps(value).encode()
            return output
        with mock.patch.object(self, 'observation', side_effect=changing):
            doc = self.sweep('--apply')
        self.assertEqual(attempts, [1, 2])
        self.assertEqual(self.deletions(doc), {unit: 'slot'})

    def test_v7_apply_deadline_defers_new_units_without_error(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        first, later = (self.slot(tag).parent for tag in ('a', 'z'))
        ticks = [0]
        wipe = sweep.wipe
        def advance(*args):
            out = wipe(*args)
            ticks[0] += 1801
            return out
        with (mock.patch.object(time, 'monotonic', side_effect=lambda: ticks[0]),
              mock.patch.object(sweep, 'wipe', side_effect=advance)):
            doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {first: 'slot'})
        self.assertTrue(later.exists())
        self.assertEqual(doc['deferred_units'], 1)

    def test_v7_durable_failure_only_keeps_git_when_all_unavailable(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        durable = self.init('durable')
        bad = self.init('broken-durable')
        self.put(bad / '.git/MERGE_HEAD', b'broken\n')
        self.settings['durable_repos'] = [str(bad), str(durable)]
        candidate = self.slot('good').parent
        self.git(self.home, 'clone', str(durable), str(candidate / 'repo'))
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {candidate: 'slot'})
        self.assertIn(str(bad), doc['durable_unavailable'])
        self.settings['durable_repos'] = [str(bad)]
        untouched, plain = (self.slot(tag).parent for tag in ('git', 'plain'))
        self.init(str(untouched / 'repo'))
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {plain: 'slot'})
        self.assertTrue(untouched.exists())

    def test_v8_local_tip_in_durable_repo_with_remote_is_backed_up(self):
        self.enable_slots()
        upstream = self.init('upstream')
        durable = self.home / 'durable-remote'
        self.git(self.home, 'clone', str(upstream), str(durable))
        self.git(durable, 'commit', '--allow-empty', '-m', 'local only')
        self.settings['durable_repos'] = [str(durable)]
        unit = self.slot('local-ref').parent
        self.git(self.home, 'clone', str(durable), str(unit / 'repo'))
        doc = self.sweep()
        self.assertEqual(self.entries(doc)[unit]['unbacked_commits'], 0)

    def test_v7_thin_bundle_round_trip_from_only_durable_objects_under_1mb(self):
        import random
        self.enable_slots()
        durable = self.init('durable')
        self.put(durable / 'object.bin', random.Random(393).randbytes(50 * 1024**2))
        self.git(durable, 'add', 'object.bin')
        self.git(durable, 'commit', '-m', 'large backed history')
        self.settings['durable_repos'] = [str(durable)]
        unit = self.slot('thin').parent
        clone = unit / 'repo'
        self.git(self.home, 'clone', '--depth=1', durable.as_uri(), str(clone))
        self.git(clone, 'commit', '--allow-empty', '-m', 'individual commit')
        oid = self.git(clone, 'rev-parse', 'HEAD')
        doc = self.sweep('--apply')
        self.assertFalse(unit.exists())
        [bundle] = map(Path, self.entries(doc)[unit]['bundles'])
        self.assertLess(bundle.stat().st_size, 1024**2)
        recovered = self.home / 'recovered'
        self.git(self.home, 'init', '--bare', str(recovered))
        with self.assertRaises(subprocess.CalledProcessError):
            self.git(recovered, 'bundle', 'verify', str(bundle))
        self.put(recovered / 'objects/info/alternates', str(durable / '.git/objects') + '\n')
        self.git(recovered, 'fetch', str(bundle), '+refs/*:refs/*')
        self.assertEqual(self.git(recovered, 'cat-file', '-t', oid.decode()), b'commit')

    def test_v7_thin_verifier_without_durable_objects_falls_back(self):
        from conductor_orca import disk_gc_git as git_ops
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        unit = self.slot('fallback').parent
        clone = unit / 'repo'
        self.git(self.home, 'clone', str(durable), str(clone))
        self.git(clone, 'commit', '--allow-empty', '-m', 'individual commit')
        oid = self.git(clone, 'rev-parse', 'HEAD')
        original, broken = git_ops.git, []
        def without_durable(local, root, *args, **kwargs):
            alt = root / 'objects/info/alternates'
            if args[:2] == ('bundle', 'verify') and alt.exists():
                broken.append(alt.read_text())
                alt.unlink()
            return original(local, root, *args, **kwargs)
        with mock.patch.object(git_ops, 'git', side_effect=without_durable):
            doc = self.sweep('--apply')
        self.assertIn(str(durable / '.git/objects'), ''.join(broken))
        self.assertFalse(unit.exists())
        [bundle] = map(Path, self.entries(doc)[unit]['bundles'])
        recovered = self.home / 'recovered'
        self.git(self.home, 'init', '--bare', str(recovered))
        self.git(recovered, 'fetch', str(bundle), '+refs/*:refs/*')
        self.assertEqual(self.git(recovered, 'cat-file', '-t', oid.decode()), b'commit')

    def test_v7_bundle_storage_counts_toward_budget(self):
        self.enable_slots()
        unit = self.slot('saved').parent
        side = self.put(unit.parent / 'sweep-side.bundle', b'x' * 16384)
        other = self.put('bundles/work/sweep-other.bundle', b'y' * 32768)
        before = self.sweep()['summary']
        total = 512 * (side.stat().st_blocks + other.stat().st_blocks)
        self.assertEqual(before['bundle_bytes'], total)
        side.unlink()
        other.unlink()
        self.assertEqual(before['budget_bytes'] - self.sweep()['summary']['budget_bytes'], total)
        self.assertIn('bundle', self.stdout)

    def test_shallow_durable_proof_and_unpushed(self):
        self.enable_slots()
        donor = self.init('donor')
        self.git(donor, 'commit', '--allow-empty', '-m', 'second commit')
        durable = self.home / 'durable'
        self.git(self.home, 'clone', '--depth=1', donor.as_uri(), str(durable))
        self.settings['durable_repos'] = [str(durable)]
        backed, unpushed = (self.slot(name).parent for name in ('backed', 'unpushed'))
        for unit in (backed, unpushed):
            self.git(self.home, 'clone', '--depth=1', donor.as_uri(), str(unit / 'repo'))
        self.git(unpushed / 'repo', 'commit', '--allow-empty', '-m', 'only here')
        excluded_history = self.slot('older-than-durable').parent
        self.git(self.home, 'clone', str(donor), str(excluded_history / 'repo'))
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {backed: 'slot', excluded_history: 'slot'})
        self.assertEqual(self.entries(doc)[unpushed]['unbacked_commits'], 1)
        self.assertEqual(self.entries(doc)[unpushed]['reasons'], ['git-shallow-unpushed'])
        self.assertTrue(unpushed.exists())  # The durable clone lacks the prerequisite's parents.

    def test_shared_clone_bundle_and_cross_unit_lender(self):
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        borrower, lender = (self.slot(name).parent for name in ('a-borrower', 'z-lender'))
        self.git(self.home, 'clone', str(durable), str(lender / 'repo'))
        self.git(lender / 'repo', 'commit', '--allow-empty', '-m', 'held by alternate')
        shared = borrower / 'repo'
        self.git(self.home, 'clone', '--shared', str(lender / 'repo'), str(shared))
        self.git(shared, 'commit', '--allow-empty', '-m', 'only in borrower')
        oid = self.git(shared, 'rev-parse', 'HEAD')
        external = self.slot('external').parent
        self.git(self.home, 'clone', '--shared', str(durable), str(external / 'repo'))
        self.git(external / 'repo', 'commit', '--allow-empty', '-m', 'only in external borrower')
        external_oid = self.git(external / 'repo', 'rev-parse', 'HEAD')
        aliased, indirect = (self.slot(name).parent for name in ('alias-lender', 'alias-borrower'))
        self.init(str(aliased / 'repo'))
        self.git(self.home, 'clone', '--shared', str(aliased / 'repo'), str(indirect / 'repo'))
        alias = self.home / 'objects-link'
        alias.symlink_to(aliased / 'repo/.git/objects')
        (indirect / 'repo/.git/objects/info/alternates').write_text(str(alias) + '\n')
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {borrower: 'slot', external: 'slot'})
        self.assertEqual(self.entries(doc)[lender]['git_reason'], 'git-lends-objects')
        self.assertEqual(self.entries(doc)[aliased]['git_reason'], 'git-lends-objects')
        self.assertIn('git-unverified', self.entries(doc)[indirect]['reasons'])
        lender.rename(self.home / 'lender-offline')
        for unit, commit in ((borrower, oid), (external, external_oid)):
            recovered = self.home / (unit.parent.name + '-restored')
            self.git(self.home, 'init', '--bare', str(recovered))
            self.put(recovered / 'objects/info/alternates', str(durable / '.git/objects') + '\n')
            [bundle] = unit.parent.glob('*.bundle')
            self.git(recovered, 'fetch', str(bundle), '+refs/*:refs/*')
            self.assertEqual(self.git(recovered, 'cat-file', '-t', commit.decode()), b'commit')

    def test_private_alternate_holds_public_lender_without_reading_it(self):
        from conductor_orca import disk_gc_git as git_ops
        self.enable_slots()
        lender, transitive, unrelated = (self.slot(name, item=101).parent for name in ('lender', 'transitive', 'unrelated'))
        private = self.slot('private', item=102, company='playpark').parent
        for unit in (lender, transitive, unrelated):
            self.init(str(unit / 'repo'))
        self.git(self.home, 'clone', '--shared', str(lender / 'repo'), str(private / 'repo'))
        private_pointer = private / 'repo/.git/objects/info/alternates'
        objects = lender / 'repo/.git/objects'
        hop = self.home / 'private-pointer-value/objects'
        self.put(hop / 'info/alternates', str(transitive / 'repo/.git/objects') + '\n')
        private_pointer.write_text(f'{objects}\n{hop}\n')
        calls, open_real, observe = [], git_ops.regular_file, self.observation

        def open_file(path):
            if path.is_relative_to(private):
                self.assertEqual(path, private_pointer)
                calls.append(path)
            return open_real(path)

        def run(local, *argv, **kwargs):
            if argv[0] == 'git':
                self.assertFalse(any(str(private) in str(arg) for arg in (*argv, kwargs.get('cwd'))))
            return observe(local, *argv, **kwargs)

        with (mock.patch.object(git_ops, 'regular_file', side_effect=open_file),
              mock.patch.object(self, 'observation', side_effect=run)):
            doc = self.sweep('--apply')
        self.assertEqual(calls, [private_pointer])
        for unit in (lender, transitive):
            self.assertEqual(self.entries(doc)[unit]['git_reason'], 'git-lends-objects')
        self.assertEqual(self.deletions(doc), {unrelated: 'slot'})
        for value in (private_pointer, hop, objects, transitive / 'repo/.git/objects'):
            self.assertNotIn(str(value), self.stdout)
            self.assertNotIn(str(value), self.report.read_text())

    def test_private_alternate_unreadable_falls_back_to_protecting_all(self):
        from conductor_orca import disk_gc_git as git_ops
        self.enable_slots()
        lender, unrelated = (self.slot(name, item=101).parent for name in ('lender', 'unrelated'))
        private = self.slot('private', item=102, company='playpark').parent
        for unit in (lender, unrelated):
            self.init(str(unit / 'repo'))
        self.git(self.home, 'clone', '--shared', str(lender / 'repo'), str(private / 'repo'))
        pointer = private / 'repo/.git/objects/info/alternates'
        open_real = git_ops.regular_file

        def deny(path):
            if path == pointer:
                raise PermissionError('private alternate contents must not reach logs')
            return open_real(path)

        with mock.patch.object(git_ops, 'regular_file', side_effect=deny):
            denied = self.sweep('--apply')
        self.assertNotIn('private alternate contents', self.stdout + self.report.read_text())
        target = self.put(self.home / 'private-symlink-target', str(lender / 'repo/.git/objects') + '\n')
        pointer.unlink()
        pointer.symlink_to(target)
        linked = self.sweep('--apply')
        for doc in (denied, linked):
            self.assertFalse(self.deletions(doc))
            for unit in (lender, unrelated):
                self.assertIn('git-lending-unverified', self.entries(doc)[unit]['reasons'])
        self.assertNotIn(str(target), self.stdout + self.report.read_text())

    def test_socket_and_fifo_are_unlinked(self):
        import socket
        self.enable_slots()
        unit = self.slot('ipc').parent
        os.mkfifo(unit / 'fifo')
        with socket.socket(socket.AF_UNIX) as sock:
            # AF_UNIX uses a short address on macOS; bind relative to the unit.
            fd = os.open('.', os.O_RDONLY)
            try:
                os.chdir(unit)
                sock.bind('socket')
            finally:
                os.fchdir(fd)
                os.close(fd)
        self.assertEqual(self.deletions(self.sweep('--apply')), {unit: 'slot'})
        self.assertFalse(unit.exists())

    def test_drop_git_scope_bundle_and_ledger(self):
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        clean = self.slot('clean', item=101).parent
        private = self.slot('private', company='playpark', item=102).parent
        kept = self.slot('kept', item=300).parent
        busy = self.slot('busy', item=103, worktree='/workspace/busy').parent
        recent = self.slot('recent', item=104).parent
        for unit in (clean, private, kept, busy, recent):
            self.git(self.home, 'clone', str(durable), str(unit / 'bad'))
            (unit / 'bad/.git/HEAD').unlink()
        self.git(self.home, 'clone', str(durable), str(clean / 'good'))
        self.git(clean / 'good', 'commit', '--allow-empty', '-m', 'still bundle me')
        self.git(self.home, 'clone', str(durable), str(clean / 'stashed'))
        (clean / 'stashed/proof.txt').write_text('stash-only edits')
        self.git(clean / 'stashed', 'stash', 'push')
        stash = self.git(clean / 'stashed', 'rev-parse', 'refs/stash')
        self.workers.append(self.worker('active', active=True, worktree='/workspace/busy'))
        for ident in ('clean', 'private', 'kept', 'busy', 'recent'):
            self.workers = [self.worker(ident, worktree='/workspace/busy' if ident == 'busy' else '/workspace/shared')
                            if row['dispatchId'] == ident else row for row in self.workers]
        os.utime(recent, (self.clock - 1800, self.clock - 1800))
        flags = self.approval(clean, private, kept, busy, recent)
        tsv = Path(flags[1])
        content = tsv.read_text()
        tsv.write_text(content.replace('\n', '\tbad-flag\n'))
        self.assertTrue(self.sweep('--apply', *flags, status=1)['apply_refused'])
        tsv.write_text(content.replace('\n', '\tdrop-git\n'))
        doc = self.sweep('--apply', *flags)
        self.assertEqual(self.deletions(doc), {clean: 'approval'})
        self.assertIn('recent', self.entries(doc)[recent]['reasons'])
        row = self.entries(doc)[clean]
        self.assertTrue(row['drop_git'])
        self.assertTrue(row['git_reason'])
        self.assertEqual(len(row['bundles']), 2)
        self.assertTrue(any(stash + b' refs/stash' in self.git(durable, 'bundle', 'list-heads', p) for p in row['bundles']))
        audits = [r for line in self.ledger.read_text().splitlines() if (r := json.loads(line)).get('drop_git')]
        self.assertEqual([(r['path'], r['approved_ref']) for r in audits], [(str(clean), 'item:393')])

    def test_owner_review_reports_held_expiry_git_not_keep_or_worker(self):
        self.enable_slots()
        broken = self.slot('broken', item=101).parent
        kept = self.slot('keep', item=300).parent
        busy = self.slot('busy', item=102).parent
        for unit in (broken, kept, busy):
            self.put(unit / 'large', b'x' * 20 * 1024**2)
        self.init(str(broken / 'repo'))
        (broken / 'repo/.git/HEAD').unlink()
        self.workers.append(dict(self.worker('active', active=True, worktree='/other'), checkpointId='busy'))
        [row] = self.sweep()['owner_review']
        self.assertEqual(row['path'], str(broken))
        self.assertTrue(row['git_reason'])

    def test_apply_ttl_and_fast_sources_for_fifty_units(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        for i in range(50):
            self.slot(f'ttl-{i:02d}x')
        start = time.perf_counter()
        with (mock.patch.object(sweep, 'retention', wraps=sweep.retention) as retention,
              mock.patch.object(sweep, 'read_keep', wraps=sweep.read_keep) as keep,
              mock.patch.object(sweep, 'Bindings', wraps=sweep.Bindings) as ledger):
            doc = self.sweep('--apply')
        print(f'50 units: {(time.perf_counter() - start) * 1000 / 50:.2f} ms/unit')
        self.assertEqual(len(self.deletions(doc)), 50)
        self.assertEqual((self.worker_reads, self.process_reads), (101, 101))
        self.assertEqual((retention.call_count, keep.call_count), (101, 101))
        self.assertEqual((ledger.call_count, self.bot_reads), (1, 1))

    def test_apply_refreshes_slow_sources_after_sixty_seconds(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        a, b = (self.slot(name).parent for name in ('a', 'b'))
        ticks = [1000]
        def remove(*args):
            self.items[800] = dict(number=800, status='in_progress', description=str(b))
            ticks[0] += 61
            return wipe(*args)
        wipe = sweep.wipe
        with (mock.patch.object(time, 'monotonic', side_effect=lambda: ticks[0]),
              mock.patch.object(sweep, 'wipe', side_effect=remove)):
            doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {a: 'slot'})
        self.assertEqual(self.entries(doc)[b]['reasons'], ['item-reference'])
        self.assertEqual(self.bot_reads, 2)

    def test_r2_refreshes_expired_sources_after_rename(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        for tag, elapsed in (('fresh-item', 59), ('late-item', 60), ('late-ledger', 61)):
            with self.subTest(tag=tag):
                unit = self.slot(tag).parent
                ticks = [1000]
                move = sweep.Stage.move
                def pause(stage, *args):
                    move(stage, *args)
                    ticks[0] += elapsed
                    if tag == 'late-ledger':
                        self.launch(tag, tag, ts='2025-12-01T06:00:00Z')
                    else:
                        self.items[800] = dict(number=800, status='in_progress', description=str(unit))
                before = self.bot_reads
                with (mock.patch.object(time, 'monotonic', side_effect=lambda: ticks[0]),
                      mock.patch.object(sweep.Stage, 'move', autospec=True, side_effect=pause)):
                    doc = self.sweep('--apply')
                self.assertEqual(self.bot_reads - before, 1 if elapsed < 60 else 2)
                self.assertEqual(unit.exists(), elapsed >= 60)
                if elapsed >= 60:
                    self.assertIn('item-reference' if tag == 'late-item' else 'protection-changed-after-stage',
                                  self.entries(doc)[unit]['reasons'])
                    self.keep.write_text(self.keep.read_text() + f'{unit}\treviewed\towner\t2026-12-28\n')
                self.items.pop(800, None)

    def test_r3_unreadable_unit_keeps_possible_git_lender(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        lender, borrower, ordinary = (self.slot(tag).parent for tag in ('lender', 'borrower', 'plain'))
        self.init(str(lender / 'repo'))
        self.git(self.home, 'clone', '--shared', str(lender / 'repo'), str(borrower / 'repo'))
        scan = sweep.inventory
        def inspect(path, *args, **kwargs):
            if path == borrower:
                raise PermissionError('unreadable unit')
            return scan(path, *args, **kwargs)
        with mock.patch.object(sweep, 'inventory', side_effect=inspect):
            doc = self.sweep('--apply', status=1)
        self.assertEqual(self.deletions(doc), {ordinary: 'slot'})
        self.assertIn('git-lending-unverified', self.entries(doc)[lender]['reasons'])
        self.git(borrower / 'repo', 'log', '-1')

    def test_r3_case_alias_alternate_keeps_only_matching_lender(self):
        self.enable_slots()
        lender, ordinary = (self.slot(tag, item=101).parent for tag in ('lender', 'unrelated'))
        private = self.slot('private', item=102, company='playpark').parent
        for unit in (lender, ordinary):
            self.init(str(unit / 'repo'))
        self.git(self.home, 'clone', '--shared', str(lender / 'repo'), str(private / 'repo'))
        alias = lender.parent.with_name(lender.parent.name.upper()) / 'scratch/repo/.git/OBJECTS'
        if not alias.is_dir():
            self.skipTest('case-sensitive filesystem')
        (private / 'repo/.git/objects/info/alternates').write_text(f'{alias}\n')
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {ordinary: 'slot'})
        self.assertEqual(self.entries(doc)[lender]['git_reason'], 'git-lends-objects')

    def test_s1_removing_external_hardlink_does_not_reset_file_age(self):
        self.enable_slots()
        file = self.slot('hardlink')
        folder = file.parent.stat()
        before = max(file.stat().st_mtime_ns, folder.st_mtime_ns, folder.st_ctime_ns)
        link = self.home / 'other-pnpm-cache'
        os.link(file, link)
        time.sleep(0.02)  # Separate the old tree timestamps from the file's link-count change.
        link.unlink()
        after = file.stat().st_ctime_ns
        self.assertGreater(after, before)
        self.clock = (before + (after - before) // 2) / 1e9 + DAY
        self.items[101]['closedAt'] = int((self.clock - 2 * DAY) * 1000)
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {file.parent: 'slot'}, self.entries(doc))

    def test_s2_bundle_file_requires_drop_git_to_remove(self):
        self.enable_slots()
        unit = self.slot('bundle-file').parent
        bundle = self.put(unit / 'saved.bundle')
        self.assertIn('git-bundle-file', self.entries(self.sweep('--apply'))[unit]['reasons'])
        self.assertTrue(bundle.exists())
        flags = self.approval(unit)
        tsv = Path(flags[1])
        tsv.write_text(tsv.read_text().rstrip('\n') + '\tdrop-git\n')
        self.assertEqual(self.deletions(self.sweep('--apply', *flags)), {unit: 'approval'})

    def test_s3_protected_company_file_names_but_not_short_patterns(self):
        self.enable_slots()
        play, smart, harmless = (self.slot(tag).parent for tag in ('play', 'smart', 'harmless'))
        for unit, name in ((play, 'PlayPark-export.zip'), (smart, 'SmartOSC.jpg'), (harmless, 'zoey-icon.png')):
            self.put(unit / name)
        doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {harmless: 'slot'})
        for unit in (play, smart):
            self.assertIn('report-only-company', self.entries(doc)[unit]['reasons'])

    @unittest.skipUnless(hasattr(os, 'chflags') and hasattr(stat, 'UF_APPEND'), 'no BSD append-only flags')
    def test_s4_append_only_file_keeps_unit_out_of_stage(self):
        self.enable_slots()
        unit = self.slot('protected').parent
        file = unit / 'notes.txt'
        def clear():
            for p in (file, *(self.state / '.sweep-stage').glob('*/payload/notes.txt')):
                if p.exists():
                    os.chflags(p, 0)
        self.addCleanup(clear)
        os.chflags(file, stat.UF_APPEND)
        doc = self.sweep('--apply')
        self.assertIn('immutable', self.entries(doc)[unit]['reasons'])
        self.assertTrue(file.exists())
        self.assertFalse(doc['stage_leftovers'])

    def test_s5_reports_leftover_stage_and_apply_returns_one(self):
        self.enable_slots()
        self.slot('seed')
        stage = self.state / '.sweep-stage'
        run = stage / '2ee095afbb7642d4a06383b3db68bb19'
        stage.mkdir(mode=0o700)
        run.mkdir(mode=0o700)
        payload = self.put(run / 'payload')
        self.assertEqual(len(self.sweep()['stage_leftovers']), 1)
        self.assertIn('stage_leftovers=1', self.stdout)
        doc = self.sweep('--apply', status=1)
        self.assertEqual(len(doc['stage_leftovers']), 1)
        self.assertIn('stage_leftovers=1', self.stdout)
        self.assertTrue(payload.exists())

    def test_k1_rechecks_controls_after_bundle_before_stage(self):
        from conductor_orca import disk_gc_sweep as sweep
        original_config = dict(self.settings)
        for changes in ('path-keep', 'item-keep', 'revoke', 'retention'):
            with self.subTest(changes=changes):
                self.enable_slots()
                unit = self.slot(changes, item=301).parent
                self.init(str(unit / 'repo'))
                flags = self.approval(unit) if changes == 'revoke' else ()
                publish = sweep.publish_bundles
                def change(*args):
                    bundles = publish(*args)
                    self.assertTrue(bundles)
                    if changes in ('path-keep', 'item-keep'):
                        key = unit if changes == 'path-keep' else 'item:301'
                        self.keep.write_text(self.keep.read_text() + f'{key}\tlate keep\towner\t2026-12-28\n')
                    elif changes == 'revoke':
                        Path(flags[1]).unlink()
                    else:
                        self.config.write_text(json.dumps(dict(self.settings, slots_expire_from='')))
                    return bundles
                with mock.patch.object(sweep, 'publish_bundles', side_effect=change):
                    doc = self.sweep('--apply', *flags, status=int(changes in ('revoke', 'retention')))
                self.assertTrue(unit.exists())
                self.assertFalse(self.deletions(doc))
                self.assertIn('keep-list' if changes in ('path-keep', 'item-keep') else 'apply-error',
                              self.entries(doc)[unit]['reasons'])
                self.keep.write_text('# fixture\nitem:300\ttest\towner\t2026-12-28\n')
                self.settings = dict(original_config)
                self.sweep('--apply', *self.approval(unit))

    def test_retry_inventory_once_before_holding_other_git_units(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        changing, git = (self.slot(tag).parent for tag in ('changing', 'git'))
        self.init(str(git / 'repo'))
        attempts = []
        original = sweep.inventory
        def transient(path, *args, **kwargs):
            if path == changing and not attempts:
                attempts.append(path)
                raise FileNotFoundError('child moved during inventory')
            return original(path, *args, **kwargs)
        with mock.patch.object(sweep, 'inventory', side_effect=transient):
            doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {changing: 'slot', git: 'slot'})

    def test_repeated_tree_drift_only_holds_the_actual_git_lender(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        changing, lender, unrelated = (self.slot(tag).parent for tag in ('changing', 'git', 'unrelated'))
        self.init(str(lender / 'repo'))
        self.init(str(unrelated / 'repo'))
        self.git(self.home, 'clone', '--shared', str(lender / 'repo'), str(changing / 'repo'))
        attempts = []
        original = sweep.inventory
        def transient(path, *args, **kwargs):
            if path == changing:
                attempts.append(path)
                raise FileNotFoundError('child moved during inventory')
            return original(path, *args, **kwargs)
        with mock.patch.object(sweep, 'inventory', side_effect=transient):
            doc = self.sweep('--apply')
        self.assertEqual(attempts, [changing, changing])
        self.assertIn('inventory-changed', self.entries(doc)[changing]['reasons'])
        self.assertIn('git-lends-objects', self.entries(doc)[lender]['reasons'])
        self.assertEqual(self.deletions(doc), {unrelated: 'slot'})
        self.assertTrue(lender.exists())
        self.git(changing / 'repo', 'log', '-1')

    def test_changing_borrower_inside_objects_is_found_or_fails_closed(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        borrower, lender, unrelated = (self.slot(tag).parent for tag in ('borrower', 'lender', 'standalone'))
        self.init(str(lender / 'repo'))
        self.init(str(unrelated / 'repo'))
        (borrower / 'objects').mkdir()
        clone = borrower / 'objects' / 'checkout'
        self.git(self.home, 'clone', '--shared', str(lender / 'repo'), str(clone))
        original = sweep.inventory
        def transient(path, *args, **kwargs):
            if path == borrower:
                raise FileNotFoundError('child moved during inventory')
            return original(path, *args, **kwargs)
        with mock.patch.object(sweep, 'inventory', side_effect=transient):
            self.put(borrower / 'objects' / 'info', 'this is not a directory')
            report = self.sweep('--apply')
            for unit in (lender, unrelated):
                self.assertIn('git-lending-unverified', self.entries(report)[unit]['reasons'])
            self.assertEqual(self.deletions(report), {})
            (borrower / 'objects' / 'info').unlink()
            report = self.sweep('--apply')
        self.assertIn('git-lends-objects', self.entries(report)[lender]['reasons'])
        self.assertEqual(self.deletions(report), {unrelated: 'slot'})
        self.git(clone, 'log', '-1')

    def linked_slots(self):
        self.enable_slots()
        a = self.slot('a', worktree='/work/a', item=201).parent
        b = self.slot('b', worktree='/work/b', item=202).parent
        shared = self.put(a / 'object', b'object')
        os.link(shared, b / 'object')
        self.put(a / 'big', b'x' * 200_000)
        return a, b

    def test_hardlinked_sibling_edit_preserving_mtime_is_kept(self):
        from conductor_orca import disk_gc_stage
        a, b = self.linked_slots()
        path = b / 'notes.txt'
        old = path.stat()
        wipe = disk_gc_stage.wipe
        def late(parent, name):
            result = wipe(parent, name)
            if a.exists() or not b.exists():
                return result
            os.chmod(path, 0o700)
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
            return result
        with mock.patch.object(disk_gc_stage, 'wipe', side_effect=late):
            doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {a: 'slot'})
        self.assertIn('changed-before-stage', self.entries(doc)[b]['reasons'])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def changed_during_apply(self, point, write):
        from conductor_orca import disk_gc_stage, disk_gc_sweep
        a, b = self.linked_slots()
        owner, attr = {'publish': (disk_gc_sweep, 'publish_bundles'), 'move': (disk_gc_stage.Stage, 'move')}[point]
        real = getattr(owner, attr)
        def hook(*args, **kwargs):
            result = real(*args, **kwargs)
            if not a.exists():
                write(b)
            return result
        with mock.patch.object(owner, attr, autospec=True, side_effect=hook):
            doc = self.sweep('--apply')
        self.assertEqual(self.deletions(doc), {a: 'slot'})
        self.assertEqual((b / 'late.txt').read_text(), 'user work')
        self.assertFalse(doc['stage_leftovers'])
        return self.entries(doc)[b]['reasons']

    def test_write_while_bundling_keeps_hardlinked_slot(self):
        reasons = self.changed_during_apply('publish', lambda b: (b / 'late.txt').write_text('user work'))
        self.assertIn('changed-before-stage', reasons)

    def test_write_into_staged_payload_restores_hardlinked_slot(self):
        def write(b):
            if not b.exists():
                [payload] = (self.state / '.sweep-stage').glob('*/payload')
                (payload / 'late.txt').write_text('user work')
        self.assertIn('changed-after-stage', self.changed_during_apply('move', write))

    def test_reopen_event_newer_than_close_holds_the_slot(self):
        self.enable_slots()
        unit = self.slot('reopened', item=301).parent
        at = int((self.clock - 2 * DAY) * 1000)
        self.items[301].update(closedAt=at, events=[dict(kind='status', at=at, data={'to': 'done'}),
                                                   dict(kind='status', at=at + 1000, data={'to': 'in_progress'})])
        doc = self.sweep('--apply')
        self.assertTrue(unit.exists())
        self.assertIn('open-item', self.entries(doc)[unit]['reasons'])

    def test_item_that_changed_while_paging_is_read_again(self):
        from conductor_orca.disk_gc_observe import item_inventory
        for versions in (('v1', 'v2'), ('v1', 'v2', 'v1')):
            with self.subTest(versions=versions):
                shows = []
                def run(_, *argv, **kwargs):
                    _, *args = argv
                    if args[:2] == ['bot', 'list']:
                        result = {'bots': [{'id': 'boss'}]}
                    elif args[:3] == ['bot', 'item', 'list']:
                        result = {'items': [dict(number=7, status='done', closedAt=1, lastEventId=versions[-1])],
                                  'nextCursor': None}
                    else:
                        page = int(args[args.index('--after') + 1]) if '--after' in args else 0
                        shows.append(page)
                        result = {'item': dict(number=7, status='done', closedAt=1, lastEventId=versions[page]),
                                  'events': [dict(kind='comment', data=f'page {page}')],
                                  'nextCursor': str(page + 1) if page + 1 < len(versions) else None}
                    return json.dumps({'ok': True, 'result': result}).encode()
                local = disk_gc.Local(self.home)
                with mock.patch.object(disk_gc.Local, 'run', autospec=True, side_effect=run):
                    first = item_inventory(local, self.state)
                    self.assertNotIn(7, first.activity)
                    shows.clear()
                    item_inventory(local, self.state, first)
                self.assertEqual(shows, list(range(len(versions))))

    def test_vanished_slot_does_not_hold_unrelated_git(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        payload = self.slot('vanished')
        repo_slot = self.slot('other').parent
        self.init(str(repo_slot / 'repo'))
        original = sweep.inventory
        def disappear(path, *args, **kwargs):
            if path == payload.parent:
                payload.unlink(missing_ok=True)
                if path.exists():
                    path.rmdir()
                raise FileNotFoundError(path)
            return original(path, *args, **kwargs)
        with mock.patch.object(sweep, 'inventory', side_effect=disappear):
            doc = self.sweep('--apply')
        self.assertNotIn(payload.parent, self.entries(doc))
        self.assertEqual(self.deletions(doc), {repo_slot: 'slot'})

    def test_borrower_walk_keeps_targets_from_both_passes(self):
        from conductor_orca import disk_gc_sweep as sweep
        unit = self.state / 'unit'
        first, second = unit / 'first', unit / 'second'
        left, right = self.state / 'old/objects', self.state / 'new/objects'
        with (mock.patch.object(sweep.os, 'fwalk', side_effect=[iter([(first, ['objects'], [], 0)]),
                                                               iter([(second, ['objects'], [], 0)])]),
              mock.patch.object(sweep, 'alternate_sources', side_effect=[[left], [right]]) as read):
            self.assertEqual(sweep.changing_borrowers(unit), {left, right})
        self.assertEqual([call.args[0] for call in read.call_args_list], [first, second])

    def test_dedupe_rechecks_worker_that_became_active_before_first_batch(self):
        from conductor_orca import disk_gc_sweep as sweep
        if sys.platform != 'darwin':
            self.skipTest('APFS clonefile test')
        self.enable_slots()
        data = os.urandom(2**20)
        paths = [self.slot(name, filename='large', worktree=f'/work/{name}') for name in ('a', 'b')]
        for path in paths:
            path.write_bytes(data)
        self.items[101]['status'] = 'in_progress'
        before = [path.stat().st_ino for path in paths]
        real = sweep.dedupe
        def restart(*args, **kwargs):
            self.workers[0] = self.worker('a', active=True)
            return real(*args, **kwargs)
        with mock.patch.object(sweep, 'dedupe', side_effect=restart):
            doc = self.sweep('--apply')
        self.assertEqual((doc['dedupe_eligible_slots'], doc['deduped_files']), (2, 0))
        self.assertEqual([path.stat().st_ino for path in paths], before)

    def test_closed_slots_waiting_with_workspace_activity_are_not_deduped(self):
        self.enable_slots()
        self.clock = time.time() + 12 * 3600
        workspaces = [self.home / name for name in ('workspace-one', 'workspace-two')]
        paths = [self.slot(name, filename='large', worktree=str(root), item=101 + i)
                 for i, (name, root) in enumerate(zip(('one', 'two'), workspaces))]
        data = os.urandom(2**20)
        for i, path in enumerate(paths):
            path.write_bytes(data)
            self.items[101 + i]['closedAt'] = int(time.time() * 1000)
        self.process_paths = [str(workspaces[0])]
        self.workers.append(self.worker('other-job', active=True, worktree=str(workspaces[1])))
        before = [path.stat().st_ino for path in paths]
        doc = self.sweep('--apply')
        self.assertEqual((doc['dedupe_eligible_slots'], doc['deduped_files']), (0, 0))
        entries = self.entries(doc)
        for path, activity in zip(paths, ('process-active-or-unverified', 'worker-active-or-unverified')):
            self.assertCountEqual(entries[path.parent]['reasons'], ['recent', 'recently-closed', activity])
        self.assertEqual([path.stat().st_ino for path in paths], before)

    def test_open_slot_containing_an_active_checkout_is_not_deduped(self):
        self.enable_slots()
        paths = [self.slot(name, filename='large', worktree=f'/work/{name}') for name in ('a', 'b')]
        checkout = paths[0].parent / 'checkout'
        checkout.mkdir()
        self.workers.append(self.worker('nested-worker', active=True, worktree=str(checkout)))
        self.items[101]['status'] = 'in_progress'
        data = os.urandom(2**20)
        for path in paths:
            path.write_bytes(data)
        before = [path.stat().st_ino for path in paths]
        doc = self.sweep('--apply')
        self.assertEqual((doc['dedupe_eligible_slots'], doc['deduped_files']), (1, 0))
        self.assertEqual([path.stat().st_ino for path in paths], before)

    def test_dedupe_first_check_failure_reports_error_without_swapping(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        paths = [self.slot(name, filename='large') for name in ('a', 'b')]
        data = os.urandom(2**20)
        for path in paths:
            path.write_bytes(data)
        self.items[101]['status'] = 'in_progress'
        before = [path.stat().st_ino for path in paths]
        real = sweep.dedupe_retained
        for source in ('workers', 'retention'):
            with self.subTest(source=source):
                def fail_check(*args, **kwargs):
                    if source == 'workers':
                        self.orca_error = True
                    else:
                        self.config.unlink()
                    return real(*args, **kwargs)
                with mock.patch.object(sweep, 'dedupe_retained', side_effect=fail_check):
                    doc = self.sweep('--apply', status=1)
                self.orca_error = False
                self.assertTrue(doc['errors'])
                if source == 'workers':
                    self.assertTrue(doc['apply_refused'])
                else:
                    self.assertIn(self.config.name, doc['errors'][0])
                self.assertEqual((doc['dedupe_eligible_slots'], doc['deduped_files']), (0, 0))
                self.assertEqual([path.stat().st_ino for path in paths], before)

    def test_dedupe_measurement_ignores_a_slot_removed_after_swap(self):
        from conductor_orca import disk_gc_sweep as sweep
        if sys.platform != 'darwin':
            self.skipTest('APFS clonefile test')
        self.enable_slots()
        paths = [self.slot(name, filename='large') for name in ('a', 'b')]
        data = os.urandom(2**20)
        for path in paths:
            path.write_bytes(data)
        self.items[101]['status'] = 'in_progress'
        real = sweep.dedupe
        def vanish(*args, **kwargs):
            result = real(*args, **kwargs)
            paths[0].unlink()
            paths[0].parent.rmdir()
            return result
        with mock.patch.object(sweep, 'dedupe', side_effect=vanish):
            doc = self.sweep('--apply')
        self.assertEqual(doc['deduped_files'], 1)
        self.assertEqual(doc['errors'], [])
        self.assertEqual(paths[1].read_bytes(), data)

    def test_dedupe_counts_distinguish_dry_run_from_no_candidates(self):
        self.enable_slots()
        self.slot('done')
        fields = ('dedupe_eligible_slots', 'dedupe_eligible_bytes', 'deduped_files')
        dry = self.sweep()
        self.assertEqual([dry[key] for key in fields], [None, None, None])
        applied = self.sweep('--apply')
        self.assertEqual([applied[key] for key in fields], [0, 0, 0])

    def test_corrupt_dedupe_journal_does_not_block_other_slots_or_remove_payload(self):
        self.enable_slots()
        other = self.slot('other').parent
        state = self.state / '.sweep-dedupe'
        state.mkdir(mode=0o700)
        name = 'a' * 32
        corrupt = self.put(state / (name + '.json'), '{')
        payload = self.put(state / name, 'keep this copy')
        report = self.sweep('--apply', status=1)
        self.assertEqual(self.deletions(report), {other: 'slot'})
        self.assertFalse(report['apply_refused'])
        self.assertEqual([Path(row['path']) for row in report['stage_leftovers']], [corrupt])
        self.assertEqual(payload.read_text(), 'keep this copy')

    def test_held_units_skip_git_content_checks(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        kept, opened, eligible = (self.slot(tag, item=item).parent for tag, item in
                                  (('kept', 300), ('opened', 202), ('eligible', 203)))
        for path in (kept, opened, eligible):
            self.init(str(path / 'repo'))
        self.items[202]['status'] = 'in_progress'
        with mock.patch.object(sweep, 'git_history', wraps=sweep.git_history) as checks:
            doc = self.sweep()
        self.assertEqual([set(c.args[1]) for c in checks.call_args_list], [{eligible / 'repo/.git'}])
        self.assertIsNone(self.entries(doc)[kept]['unbacked_commits'])
        self.assertIsNone(self.entries(doc)[opened]['unbacked_commits'])

    def test_token_secrets_use_basename_excluding_source_files(self):
        from conductor_orca.disk_gc_git import sensitive_path
        for name in ('token', 'nested/TOKEN.json', 'token.txt', 'dir/.env.local'):
            self.assertTrue(sensitive_path(Path(name)), name)
        for name in ('tokenizer.py', 'my/token-store.ts', 'TOKENLESS.GO', 'token-cache/data.json'):
            self.assertFalse(sensitive_path(Path(name)), name)

    def test_event_refresh_reads_only_changed_or_unversioned_item_histories(self):
        from conductor_orca.disk_gc_observe import item_inventory
        from conductor_orca.disk_gc_references import References
        self.items = {
            n: dict(number=n, status='done', closedAt=1, **({'lastEventId': f'id-{n}'} if n != 104 else {}))
            for n in range(101, 105)
        }
        local = disk_gc.Local(self.home)
        with mock.patch.object(disk_gc.Local, 'run', autospec=True, side_effect=self.observation) as calls:
            original = item_inventory(local, self.state)
            calls.reset_mock()
            path = self.state / 'scratch' / 'new-attachment'
            self.items[103].update(lastEventId='new', status='in_progress',
                                   events=[{'kind': 'message', 'data': str(path / 'asset')}])
            fresh = item_inventory(local, self.state, original)
        shown = [int(call.args[7]) for call in calls.call_args_list if call.args[2:5] == ('bot', 'item', 'show')]
        self.assertCountEqual(shown, [103, 104])
        self.assertIsNone(fresh.closed_at[103])
        self.assertTrue(fresh.protects(References.key(path)))

    def test_s6_stdout_counts_only_git_changes_in_deletions(self):
        self.enable_slots()
        eligible, kept = (self.slot(name, item=item).parent for name, item in (('eligible', 101), ('held', 300)))
        for unit in (eligible, kept):
            repo = self.init(str(unit / 'repo'))
            self.put(repo / 'proof.txt', 'modified')
            self.put(repo / 'untracked.txt')
        for args in ((), ('--apply',)):
            doc = self.sweep(*args)
            self.assertEqual(self.deletions(doc), {eligible: 'slot'})
            self.assertIn('git_modified_files=1 git_untracked_files=1', self.stdout)

    def test_v8_apply_prioritizes_hooks_then_largest_units(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        small = self.slot('a-small').parent
        large = self.slot('z-large').parent
        self.put(large / 'larger', bytes(512 * 1024))
        hook = self.put('hook-flags.jsonl.calls-old.json', '{}')
        order = []
        def record(local, state, stage, tree, row, *args):
            order.append(Path(row['path']))
            return []
        with mock.patch.object(sweep, 'apply_one', side_effect=record):
            self.sweep('--apply')
        self.assertEqual(order, [hook, large, small])

    def test_v8_process_paths_case_unicode_escape_deleted_and_external_inodes(self):
        import unicodedata
        from conductor_orca.disk_gc_observe import process_snapshot
        from conductor_orca.disk_gc_references import CASEFOLD
        local = disk_gc.Local(self.home)
        base = str(self.state)
        spelling = (base.upper() + '/CAFE\u0301') if CASEFOLD else base + '/Café'
        entries = [spelling + '/foot^Jline^Iend (deleted)', base + '-other/foreign', '/outside/link']
        fields = b''.join(b'f7\0i42\0D0x1\0n' + os.fsencode(path) + b'\0\n' for path in entries)
        def run(cmd, *args, **kwargs):
            if cmd == 'lsof':
                self.assertIn(f'^{os.getpid()}', args)
                return b'p42\0\n' + fields
            return b'command\n'
        directory = self.state / unicodedata.normalize('NFC', 'Cafe\u0301')
        with mock.patch.object(local, 'run', side_effect=run):
            snapshot = process_snapshot(local, self.state)
        for name in ('foot\nline\tend', 'foot^Jline^Iend'):
            self.assertTrue(snapshot.touches(directory / name))
        self.assertFalse(snapshot.touches(Path(base + '-other')))
        self.assertEqual(snapshot.inodes, {(1, 42)})

    def test_shell_cwd_filter_preserves_paths_arguments_and_inodes_and_fails_closed(self):
        from conductor_orca.disk_gc_observe import process_snapshot
        from conductor_orca.disk_gc_references import References
        local = disk_gc.Local(self.home)
        workspace = self.home / 'workspace'
        unit = self.state / 'claude-dispatch' / 'context' / 'scratch'
        shell_file = unit / 'log'
        args_only = unit / 'only-in-argv'
        lsof = (b'p42\0\nfcwd\0n' + os.fsencode(workspace) + b'\0\nf5\0i17\0D0x1\0n'
                + os.fsencode(shell_file) + b'\0\n')
        ps_args = b'agent --workspace=' + os.fsencode(args_only)
        agent_rows = [(f'42 1 S+ {name} {name}\n'.encode(), True) for name in ('omp', 'claude', 'codex', 'devin')]
        for rows, still_protected in ((b'42 1 S+ zsh /bin/zsh -l\n', False), (b'42 1 S+ bash /bin/sh -l\n', False),
                                      *agent_rows,
                                      (b'42 1 S+ bash /bin/bash -l build.sh\n', True),
                                      (b'42 1 Ss bash /bin/sh -l\n', True),
                                      (b'42 1 R+ zsh /bin/zsh -l\n', True),
                                      (b'42 1 S+ zsh /bin/zsh -l\n21 42 S sleep sleep 60\n', True),
                                      (b'42 1 S+ zsh /bin/zsh -c builtin\n', True),
                                      (b'42 1 S+ zsh /bin/zsh -l\ninvalid row', True),
                                      (disk_gc.Unverified('ps unavailable'), True)):
            with self.subTest(rows=rows):
                def run(command, *argv, **kwargs):
                    if command == 'lsof':
                        return lsof
                    if 'command=' in argv:
                        return ps_args
                    if isinstance(rows, Exception):
                        raise rows
                    return rows
                with mock.patch.object(local, 'run', side_effect=run):
                    current = process_snapshot(local, self.state)
                self.assertEqual(current.working_in([References.key(workspace)]), still_protected)
                self.assertTrue(current.touches(shell_file))
                self.assertTrue(current.touches(args_only))
                self.assertEqual(current.inodes, {(1, 17)})

    def test_n4_launchagent_locale_and_unicode_cwd(self):
        from conductor_orca.disk_gc_observe import process_snapshot
        unit = self.put('scratch/việc-ảnh/dữ liệu').parent
        local = disk_gc.Local(self.home)
        local.env = {'HOME': str(self.home), 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'}
        process = subprocess.Popen(['/bin/sleep', '60'], cwd=unit)
        try:
            self.assertTrue(process_snapshot(local, self.state).touches(unit))
        finally:
            process.kill()
            process.wait()

    def test_uncommitted_hash_mismatch_restores_staged_slot(self):
        from conductor_orca import disk_gc_sweep as sweep
        self.enable_slots()
        unit = self.slot('checksum').parent
        repo = self.init(str(unit / 'repo'))
        (repo / 'proof.txt').write_text('first')
        verify = sweep.verify_uncommitted

        def tamper(snapshot, fd):
            [staged] = (self.state / '.sweep-stage').glob('*/payload/repo/proof.txt')
            staged.write_text('other')
            return verify(snapshot, fd)

        with mock.patch.object(sweep, 'verify_uncommitted', side_effect=tamper):
            report = self.sweep('--apply', status=1)
        self.assertEqual((repo / 'proof.txt').read_text(), 'other')
        self.assertFalse(report['deletions'])
        self.assertTrue(any('uncommitted file changed before deletion' in error for error in report['errors']))
        self.assertFalse(report['stage_leftovers'])

    def test_v1_empty_bots_and_source_errors_fail_closed(self):
        self.enable_slots()
        target = self.slot('candidate')
        bots = self.bots
        for name, value in (('bots', []), ('process_error', True), ('total_delta', 1), ('scope', 'bound')):
            with self.subTest(name=name):
                old = getattr(self, name)
                setattr(self, name, value)
                self.assertTrue(self.sweep('--apply', status=1)['apply_refused'])
                self.assertTrue(target.exists())
                setattr(self, name, old)
        self.bots = bots

    def test_v2_v5_v6_internal_alternates_bundle_and_readonly_tree(self):
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        unit = self.slot('git').parent
        lender, borrower = unit / 'lender', unit / 'borrower'
        self.git(self.home, 'clone', str(durable), str(lender))
        self.git(lender, 'commit', '--allow-empty', '-m', 'reachable only from lender')
        oid = self.git(lender, 'rev-parse', 'HEAD')
        self.git(self.home, 'clone', '--shared', str(lender), str(borrower))
        (borrower / 'proof.txt').write_text('modified')
        modcache = self.put(borrower / 'modcache/file').parent
        modcache.chmod(0o555)
        external = self.put(self.home / 'external')
        (borrower / 'link').symlink_to(external)
        report = self.sweep('--apply')
        row = self.entries(report)[unit]
        self.assertEqual((row['git_repos'], row['unbacked_commits'], row['modified_files'], row['untracked_files']),
                         (2, 1, 1, 2))
        self.assertFalse(unit.exists())
        self.assertEqual(external.read_bytes(), b'fixture')
        recovered = self.home / 'recover'
        self.git(self.home, 'init', '--bare', str(recovered))
        self.put(recovered / 'objects/info/alternates', str(durable / '.git/objects') + '\n')
        for bundle in (unit.parent).glob('*.bundle'):
            self.git(recovered, 'fetch', str(bundle), '+refs/*:refs/*')
        self.assertEqual(self.git(recovered, 'cat-file', '-t', oid.decode()), b'commit')

    def test_v2_git_failures_hold_whole_unit(self):
        self.enable_slots()
        donor = self.init('donor')
        for tag in ('stash', 'rebase', 'free', 'mount', 'linked', 'broken', 'partial'):
            unit = self.slot(tag).parent
            repo = unit / 'repo'
            self.git(self.home, 'clone', str(donor), str(repo))
            if tag == 'stash':
                (repo / 'proof.txt').write_text('stash')
                self.git(repo, 'stash', 'push')
            elif tag == 'rebase':
                (repo / '.git/rebase-merge').mkdir()
            elif tag == 'linked':
                self.git(repo, 'worktree', 'add', '--detach', str(self.home / 'external-worktree'))
            elif tag == 'broken':
                (repo / '.git/HEAD').unlink()
            elif tag == 'partial':
                self.git(repo, 'config', 'remote.origin.promisor', 'true')
        mount = self.put('claude-dispatch/mount/scratch/nested/marker').parent
        with mock.patch('conductor_orca.disk_gc_sweep.mount_points', return_value={mount}):
            report = self.sweep('--apply')
        self.assertEqual({p.name for p in self.deletions(report)}, {'scratch'})
        self.assertEqual(len(self.deletions(report)), 1)
        for tag in ('stash', 'rebase', 'mount', 'linked', 'broken', 'partial'):
            self.assertTrue((self.state / 'claude-dispatch' / tag / 'scratch/notes.txt').exists())

    def test_git_fetch_head_and_durable_dangling_commit_round_trip(self):
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        upstream = self.home / 'upstream'
        self.git(self.home, 'clone', str(durable), str(upstream))
        self.git(upstream, 'commit', '--allow-empty', '-m', 'retained only via FETCH_HEAD')
        oid = self.git(upstream, 'rev-parse', 'HEAD')
        self.git(durable, 'fetch', str(upstream), 'main:temporary')
        self.git(durable, 'branch', '-D', 'temporary')
        unit = self.slot('fetch-head').parent
        repo = unit / 'repo'
        self.git(self.home, 'clone', str(durable), str(repo))
        self.git(repo, 'fetch', str(upstream), 'HEAD')
        report = self.sweep('--apply')
        self.assertEqual(self.entries(report)[unit]['unbacked_commits'], 1)
        [bundle] = unit.parent.glob('*.bundle')
        empty = self.home / 'restored'
        self.git(self.home, 'init', '--bare', str(empty))
        self.git(empty, 'fetch', str(durable), 'refs/heads/main:refs/saved/base')
        self.assertIn(oid, self.git(empty, 'bundle', 'list-heads', str(bundle)))
        self.git(empty, 'fetch', str(bundle), '+refs/*:refs/*')
        self.assertEqual(self.git(empty, 'cat-file', '-t', oid.decode()), b'commit')

    def test_v4_worker_reopens_second_unit_during_first_removal(self):
        from conductor_orca import disk_gc_stage
        self.enable_slots()
        a = self.slot('a', worktree='/workspace/a').parent
        b = self.slot('b', worktree='/workspace/b').parent
        self.workers = [self.worker('a', worktree='/workspace/a'), self.worker('b', worktree='/workspace/b')]
        remove = disk_gc_stage.wipe
        def late(parent, name):
            if not self.late_workers:
                self.late_workers.append(self.worker('reopened', active=True, worktree='/workspace/b'))
            return remove(parent, name)
        with mock.patch.object(disk_gc_stage, 'wipe', side_effect=late):
            self.sweep('--apply')
        self.assertFalse(a.exists())
        self.assertTrue((b / 'notes.txt').exists())

    def test_v3_kill_after_publish_rename_and_mark(self):
        from signal import SIGKILL
        from conductor_orca import disk_gc_stage, disk_gc_sweep
        self.enable_slots()
        durable = self.init('durable')
        self.settings['durable_repos'] = [str(durable)]
        for phase in ('publish', 'rename', 'mark', 'wipe'):
            with self.subTest(phase=phase):
                unit = self.slot(phase).parent
                repo = unit / 'repo'
                self.git(self.home, 'clone', str(durable), str(repo))
                self.git(repo, 'commit', '--allow-empty', '-m', phase)
                oid = self.git(repo, 'rev-parse', 'HEAD')
                point = {'publish': (disk_gc_sweep, 'publish_bundles'),
                         'rename': (disk_gc_stage, 'move_exclusive'),
                         'mark': (disk_gc_stage.Stage, 'mark'),
                         'wipe': (disk_gc_stage, 'wipe')}[phase]
                orig = getattr(*point)
                def die(*args, **kwargs):
                    orig(*args, **kwargs)
                    os.kill(os.getpid(), SIGKILL)
                pid = os.fork()
                if pid == 0:
                    try:
                        with mock.patch.object(*point, side_effect=die):
                            self.sweep('--apply')
                    finally:
                        os._exit(3)
                self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), -SIGKILL)
                self.assertTrue(self.sweep()['stage_leftovers'])
                self.clock += 1
                self.sweep('--apply')
                self.assertFalse(list((self.state / '.sweep-stage').iterdir()))
                self.clock += 1
                self.sweep('--apply')
                self.assertFalse(unit.exists())
                [bundle] = unit.parent.glob('*.bundle')
                self.assertIn(oid, self.git(durable, 'bundle', 'list-heads', str(bundle)))

    def test_v3_corrupt_journal_does_not_block_future_apply(self):
        stage = self.state / '.sweep-stage'
        stage.mkdir(mode=0o700)
        run = stage / '93e34dc5f21c4fa0ab0f54ea658cafcb'
        run.mkdir(mode=0o700)
        (run / 'intent').touch(mode=0o600)
        empty = self.sweep()
        self.assertTrue(empty['stage_leftovers'])
        self.assertEqual(empty['summary']['allocated_bytes'], 0)
        self.enable_slots()
        unit = self.slot('clean').parent
        doc = self.sweep('--apply')
        self.assertFalse(doc['errors'])
        self.assertFalse(unit.exists())

    def test_owner_review_only_known_unapproved_old_units_and_budget(self):
        self.launch('seed', 'seed', item=101)
        self.workers.append(self.worker('seed'))
        known = self.put('scratch/101-old/a', b'x' * 20 * 1024**2).parent
        self.put('scratch/unknown/a', b'x' * 20 * 1024**2)
        private = self.put('scratch/playpark-old/a', b'x' * 20 * 1024**2).parent
        doc = self.sweep()
        [row] = doc['owner_review']
        self.assertEqual(row['path'], str(known))
        self.assertGreaterEqual(row['age_days'], 7)
        self.assertEqual(doc['summary']['allocated_bytes'] - doc['summary']['budget_bytes'],
                         self.entries(doc)[private]['allocated_bytes'])

    def test_old_mode_rejected_and_no_launch_agent_template(self):
        result = subprocess.run([sys.executable, BIN, 'scratch'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertFalse((ROOT / 'ops/dev.conductor.disk-gc.plist').exists())
