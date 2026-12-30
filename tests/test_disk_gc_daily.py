import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ops/disk-gc-daily.sh'
ORCA = '''#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
fixture = Path.home() / 'source-faults.json'
faults = json.loads(fixture.read_text()) if fixture.exists() else ()
item_data = Path.home() / 'items.json'
items = json.loads(item_data.read_text()) if item_data.exists() else {}
if args[:2] == ['bot', 'list']:
    if 'open items' in faults:
        sys.exit(90)
    result = {'bots': [{'id': 'nho'}]}
elif args[:3] == ['bot', 'item', 'list']:
    result = {'items': [item for item in items.values() if item['status'] not in ('done', 'canceled')]}
elif args[:3] == ['bot', 'item', 'show']:
    number = args[args.index('--environment') + 2]
    item = items.get(number)
    if item is None or item.get('unavailable'):
        sys.exit(91)
    if 'reopen_on_show' in item:
        counter = Path.home() / ('item-' + number + '-reads')
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        if count >= item['reopen_on_show']:
            item['status'] = 'in_progress'
    result = {'item': item, 'events': []}
elif args[:2] == ['orchestration', 'worker-list']:
    if fixture.exists():
        with (Path.home() / 'calls').open('a') as calls:
            calls.write('sweep\\n')
    if 'workers' in faults:
        sys.exit(90)
    source = Path.home() / 'workers.json'
    workers = json.loads(source.read_text()) if source.exists() else []
    result = {'workers': workers, 'scope': {'source': 'all'}, 'page': {'total': len(workers)}}
else:
    sys.exit(90)
print(json.dumps({'ok': True, 'result': result}))
'''
SWEEP = '''#!/usr/bin/env python3
import json, os, signal, sys, time
from pathlib import Path
assert sys.argv[1:] == ['sweep', '--apply']
home = Path.home()
run = json.loads((home / 'run.json').read_text())
if run['wait']:
    def interrupted(signum, frame):
        (home / 'signal').write_text(str(signum))
        sys.exit(128 + signum)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
(home / 'child').write_text(str(os.getpid()))
with (home / 'calls').open('a') as calls:
    calls.write('sweep\\n')
if run['wait']:
    while not (home / 'resume').exists():
        time.sleep(.03)
(home / '.conductor/storage-report.json').write_text(json.dumps(run['report']))
print(run['label'])
if run['warning']:
    print('Cảnh báo: ngân sách lưu trữ vừa đổi.')
sys.exit(run['exit'])
'''


class DailySweepTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.home / '.conductor'
        self.state.mkdir()
        self.toolkit = self.home / 'toolkit'
        self.daily = self.toolkit / 'ops/disk-gc-daily.sh'
        self.daily.parent.mkdir(parents=True)
        shutil.copyfile(SCRIPT, self.daily)
        self.fake(self.toolkit / 'bin/disk-gc', SWEEP)
        self.fake('orca', ORCA)
        self.env = os.environ | dict(HOME=str(self.home), ORCA=str(self.home / 'orca'),
                                      ORCA_LEDGER=str(self.state / 'orca-ledger.jsonl'),
                                      PATH=f"{self.home}:{os.environ['PATH']}")
        self.configure()

    def fake(self, path, data):
        dest = self.home / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data)
        dest.chmod(0o700)

    def configure(self, status=0, *, reason='', warning=False, label='fixture log', wait=False, **extra):
        report = dict(mode='sweep', apply=True, errors=[reason] if reason else [], apply_refused=[],
                      summary={'removed_bytes': 0}, stage_leftovers=[], **extra)
        (self.home / 'run.json').write_text(json.dumps({'exit': status, 'label': label, 'warning': warning,
                                                       'report': report, 'wait': wait}))

    def run_daily(self, *args):
        return self.command(['/bin/sh', self.daily, *args], timeout=45 if args else 5)

    def command(self, command, timeout=45):
        with subprocess.Popen(command, env=self.env, cwd='/', stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as proc:
            try:
                output, errors = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise
            return subprocess.CompletedProcess(command, proc.returncode, output, errors)

    def finished(self, expected_calls):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            calls = self.home / 'calls'
            if calls.exists() and len(calls.read_text().splitlines()) >= expected_calls:
                # The runner holds this lock until the result is durable.
                fd = os.open(self.state / 'disk-gc-daily.state', os.O_RDONLY)
                try:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    return self.saved()
                except BlockingIOError:
                    pass
                finally:
                    os.close(fd)
            time.sleep(.02)
        self.fail('background sweep did not finish')

    def saved(self):
        return json.loads((self.state / 'disk-gc-daily.state').read_text())

    def test_v7_precheck_alerts_previous_error_once_without_exposing_paths(self):
        self.configure(1, reason='keep.tsv: /Playpark/private')
        first = self.run_daily()
        self.assertEqual((first.returncode, first.stdout, first.stderr), (1, '', ''))
        self.finished(1)
        second = self.run_daily()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn('keep.tsv', second.stdout)
        self.assertNotIn('Playpark', second.stdout)
        self.finished(2)
        third = self.run_daily()
        self.assertEqual((third.returncode, third.stdout), (1, ''))
        self.finished(3)
        self.configure(1, reason='processes: /SmartOSC/private')
        self.assertEqual(self.run_daily().returncode, 1)
        self.finished(4)
        changed = self.run_daily()
        self.assertEqual(changed.returncode, 0)
        self.assertIn('tiến trình', changed.stdout)
        self.assertNotIn('SmartOSC', changed.stdout)
        self.finished(5)

    def test_v7_budget_warning_and_two_logs(self):
        for label in ('first', 'second', 'third'):
            self.configure(label=label, warning=label == 'third')
            proc = self.run_daily('run')
            self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, '', ''))
        self.assertEqual({p.read_text().splitlines()[0] for p in self.state.glob('disk-gc-daily.log*')}, {'second', 'third'})
        self.configure()
        proc = self.run_daily()
        self.assertEqual(proc.returncode, 0)
        self.assertIn('ngân sách', proc.stdout)
        self.finished(4)

    def test_v7_detached_single_flight_and_signal_cleanup(self):
        for index, sig in enumerate((signal.SIGTERM, signal.SIGHUP)):
            with self.subTest(sig=sig):
                self.configure(wait=True)
                stale = self.state / '.disk-gc-daily-stale001'
                stale.mkdir()
                proc = self.run_daily()
                self.assertEqual(proc.returncode, 1, proc.stderr)
                deadline = time.monotonic() + 5
                while not (self.home / 'child').exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                runner = self.saved()['pid']
                try:
                    self.assertNotEqual(os.getsid(runner), os.getsid(0))
                    self.assertFalse(stale.exists())
                    another = self.run_daily()
                    self.assertEqual(another.returncode, 0)
                    self.assertIn('chưa xong', another.stdout)
                    self.assertEqual(len((self.home / 'calls').read_text().splitlines()), index + 1)
                finally:
                    os.kill(runner, sig)
                saved = self.finished(index + 1)
                self.assertEqual(saved['exit'], 128 + sig)
                self.assertEqual(int((self.home / 'signal').read_text()), sig)
                self.assertFalse(list(self.state.glob('.disk-gc-daily-*')))
                (self.home / 'child').unlink()
                self.configure()
                alert = self.run_daily()
                self.assertEqual(alert.returncode, 0)
                self.assertIn('bị ngắt', alert.stdout)
                self.finished(index + 2)
                (self.home / 'child').unlink()
                (self.home / 'calls').write_text('sweep\n' * (index + 1))

    def test_v7_interrupted_previous_run_notifies_and_reaps_temp(self):
        (self.state / 'disk-gc-daily.state').write_text(json.dumps({'running': True, 'pid': 1}))
        stale = self.state / '.disk-gc-daily-orphan01'
        stale.mkdir()
        proc = self.run_daily()
        self.assertEqual(proc.returncode, 0)
        self.assertIn('bị ngắt', proc.stdout)
        self.finished(1)
        self.assertFalse(stale.exists())

    def test_v8_invalid_state_types_recover(self):
        for count, invalid in enumerate(('[]', '42', 'null'), 1):
            with self.subTest(invalid=invalid):
                (self.state / 'disk-gc-daily.state').write_text(invalid)
                result = self.run_daily()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('bị ngắt', result.stdout)
                self.finished(count)

    def test_v8_partial_sweep_reports_once_without_counts_or_paths(self):
        self.configure(deferred_units=17, durable_unavailable=['/Playpark/private'])
        self.assertEqual(self.run_daily('run').returncode, 0)
        self.configure(deferred_units=19, durable_unavailable=['/SmartOSC/private'])
        first = self.run_daily()
        self.assertEqual(first.returncode, 0)
        self.assertIn('đơn vị', first.stdout)
        self.assertIn('kho Git bền', first.stdout)
        for hidden in ('Playpark', 'SmartOSC', '17', '19'):
            self.assertNotIn(hidden, first.stdout)
        self.finished(2)
        repeated = self.run_daily()
        self.assertEqual((repeated.returncode, repeated.stdout), (1, ''))
        self.finished(3)

    def test_daily_alerts_changed_real_observation_failures_once(self):
        self.old_slots(('candidate',))
        fault_file = self.home / 'source-faults.json'
        keep = self.state / 'keep.tsv'
        valid_keep = keep.read_text()
        keep.write_text('broken\n')
        fault_file.write_text('[]')
        self.assertEqual(self.run_daily().returncode, 1)
        self.finished(1)

        keep.write_text(valid_keep)
        fault_file.write_text('["workers"]')
        keep_alert = self.run_daily()
        self.finished(2)
        worker_alert = self.run_daily()
        self.finished(3)
        keep.write_text('broken\n')
        (self.state / 'orca-ledger.jsonl').write_text('{broken\n')
        self.fake('lsof', '#!/bin/sh\nexit 1\n')
        fault_file.write_text('["open items", "workers"]')
        repeated_worker = self.run_daily()
        self.finished(4)

        multiple = self.run_daily()
        self.finished(5)
        report = json.loads((self.state / 'storage-report.json').read_text())
        self.assertEqual(report['apply_refused'], ['required observation unavailable'])
        self.assertEqual({line.partition(':')[0] for line in report['errors']},
                         {'keep.tsv', 'workers', 'open items', 'processes', 'ledger'})
        repeated_multiple = self.run_daily()
        self.finished(6)

        self.assertEqual(keep_alert.returncode, 0)
        self.assertIn('không đọc được keep.tsv', keep_alert.stdout)
        self.assertEqual(worker_alert.returncode, 0)
        self.assertIn('không đọc được worker', worker_alert.stdout)
        self.assertEqual((repeated_worker.returncode, repeated_worker.stdout), (1, ''))
        self.assertEqual(multiple.returncode, 0)
        self.assertIn('không đọc được keep.tsv; không đọc được worker; không đọc được việc; '
                      'không đọc được tiến trình; không đọc được ledger', multiple.stdout)
        self.assertEqual((repeated_multiple.returncode, repeated_multiple.stdout), (1, ''))

    def install_real_sweep(self):
        config = json.loads((ROOT / 'config/retention.json').read_text())
        shutil.copytree(ROOT / 'conductor_orca', self.toolkit / 'conductor_orca', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(ROOT / 'bin/disk-gc', self.toolkit / 'bin/disk-gc')
        (self.toolkit / 'config').mkdir()
        (self.state / 'keep.tsv').write_text('item:300\ttest\towner\t2026-12-28\n')
        return config

    def old_slots(self, names, *, hours=216, owners=None):
        config = self.install_real_sweep()
        config.update(approved_by='owner', approved_ref='item:393', slots_expire_from='2000-01-01T00:00:00Z', durable_repos=[])
        (self.toolkit / 'config/retention.json').write_text(json.dumps(config))
        # Directory ctime cannot be backdated. Advance only the fixture copy's eligibility clock.
        core = self.toolkit / 'conductor_orca/disk_gc_sweep.py'
        code = core.read_text()
        stamp = 'time.time()'
        self.assertEqual(code.count(stamp), 2)
        core.write_text(code.replace(stamp, f'(time.time() + {hours} * 3600)'))
        slots, ledger, workers = [], [], []
        for name in names:
            path = self.state / 'claude-dispatch' / name / 'scratch'
            path.mkdir(parents=True)
            (path / 'payload').write_text('fixture')
            slots.append(path)
            workspace = f'/work/{name}'
            number, company = owners[name] if owners else (301, 'personal')
            ledger.append(dict(checkpoint_id=name, dispatch=name, dispatch_event='dispatch', company=company,
                               item=number, ts='2026-12-01T06:00:00Z', worktree_path=workspace))
            workers.append(dict(dispatchId=name, dispatchStatus='completed', workerState='succeeded',
                                worktreeId=workspace))
        (self.home / 'workers.json').write_text(json.dumps(workers))
        (self.state / 'orca-ledger.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in ledger))
        return slots

    def sweep_report(self, *args):
        result = self.command([sys.executable, '-IB', self.toolkit / 'bin/disk-gc', 'sweep', *args])
        report = json.loads((self.state / 'storage-report.json').read_text())
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr, report['errors']))
        return report

    def set_items(self, items):
        (self.home / 'items.json').write_text(json.dumps({row['number']: row for row in items}))

    def test_done_slots_at_25_hours_require_all_linked_items_closed(self):
        statuses = {'done': 'done', 'canceled': 'canceled', 'in-progress': 'in_progress', 'waiting': 'waiting',
                    'planned': 'planned', 'missing': None, 'unavailable': 'done', 'no-item': None, 'mixed': 'done'}
        owners = {name: (None if name == 'no-item' else index, 'pixelforge' if name == 'canceled' else 'personal')
                  for index, name in enumerate(statuses, 301)}
        slots = dict(zip(statuses, self.old_slots(statuses, hours=25, owners=owners)))
        self.set_items([dict(number=owners[name][0], status=status, unavailable=name == 'unavailable')
                        for name, status in statuses.items() if status] + [dict(number=510, status='planned')])
        ledger = self.state / 'orca-ledger.jsonl'
        mixed = next(row for row in map(json.loads, ledger.read_text().splitlines()) if row['checkpoint_id'] == 'mixed')
        with ledger.open('a') as out:
            out.write(json.dumps(dict(mixed, item=510, dispatch_event='result')) + '\n')
        report = self.sweep_report('--apply')
        candidates = {Path(row['path']): row['rule'] for row in report['deletions']}
        self.assertEqual(candidates, {slots['done']: 'slot-done', slots['canceled']: 'slot-done'})
        for name, path in slots.items():
            self.assertEqual(path.exists(), name not in ('done', 'canceled'), name)
        held = {Path(row['path']): row for row in report['entries'] if not row['removed']}
        self.assertEqual(held[slots['mixed']]['items'], [owners['mixed'][0], 510])
        self.assertTrue(all('recent' in row['reasons'] for row in held.values()))

    def test_done_slot_at_23_hours_is_kept(self):
        [unit] = self.old_slots(('short',), hours=23)
        self.set_items([dict(number=301, status='done')])
        report = self.sweep_report('--apply')
        self.assertTrue(unit.exists())
        self.assertIn('recent', report['entries'][0]['reasons'])

    def test_done_rule_omitted_keeps_old_slot_threshold(self):
        [unit] = self.old_slots(('legacy',), hours=25)
        config = self.toolkit / 'config/retention.json'
        settings = json.loads(config.read_text())
        del settings['done_quiet_hours']
        config.write_text(json.dumps(settings))
        self.set_items([dict(number=301, status='done')])
        self.assertEqual(self.sweep_report('--apply')['entries'][0]['rule'], 'slot-quiet')
        self.assertTrue(unit.exists())

    def test_done_slot_reopened_after_stage_is_restored(self):
        [unit] = self.old_slots(('reopened',), hours=25)
        self.set_items([dict(number=301, status='done', reopen_on_show=3)])
        report = self.sweep_report('--apply')
        self.assertEqual((self.home / 'item-301-reads').read_text(), '3')
        self.assertTrue((unit / 'payload').is_file())
        self.assertIn('recent', report['entries'][0]['reasons'])
        self.assertFalse(report['stage_leftovers'])

    def approval_file(self, *, mismatch=None):
        fingerprints = self.sweep_report()['entries']
        path = self.home / 'approve.tsv'
        path.write_text(''.join(f"{row['path']}\t{'0' * 64 if Path(row['path']) == mismatch else row['fingerprint']}\n"
                                for row in fingerprints))
        return ('--approve-file', str(path), '--approved-ref', 'item:393')

    def test_approval_at_two_hours_requires_matching_fingerprint(self):
        valid, changed = self.old_slots(('approved', 'changed'), hours=2)
        report = self.sweep_report('--apply', *self.approval_file(mismatch=changed))
        self.assertFalse(valid.exists())
        self.assertTrue(changed.exists())
        self.assertEqual([(row['path'], row['rule']) for row in report['deletions']], [(str(valid), 'approval')])
        self.assertIn('approval-changed', next(row['reasons'] for row in report['entries'] if row['path'] == str(changed)))

    def test_approval_at_30_minutes_is_kept(self):
        [unit] = self.old_slots(('too-recent',), hours=0.5)
        report = self.sweep_report('--apply', *self.approval_file())
        self.assertTrue(unit.exists())
        self.assertIn('recent', report['entries'][0]['reasons'])

    def test_done_slots_still_honor_safeguards_and_bundle_unbacked_commits(self):
        held = {'keep-item': 'keep-list', 'keep-path': 'keep-list', 'ref': 'open-item-reference',
                'worker': 'worker-active-or-unverified', 'process': 'process-active-or-unverified',
                'unknown': 'unknown-company', 'playpark': 'report-only-company', 'smartosc': 'report-only-company',
                'git-broken': 'git-unverified'}
        names = [*held, 'bundle']
        owners = {name: (number, name if name in ('unknown', 'playpark', 'smartosc') else 'personal')
                  for number, name in enumerate(names, 301)}
        slots = dict(zip(names, self.old_slots(names, hours=25, owners=owners)))
        self.set_items([dict(number=number, status='done') for number, _ in owners.values()] +
                       [dict(number=510, status='in_progress', title=str(slots['ref']))])
        (self.state / 'keep.tsv').write_text(f"item:{owners['keep-item'][0]}\ttest\towner\t2026-12-28\n"
                                           f"{slots['keep-path']}\ttest\towner\t2026-12-28\n")
        worker_file = self.home / 'workers.json'
        workers = json.loads(worker_file.read_text())
        busy = next(row for row in workers if row['dispatchId'] == 'worker')
        busy.update(dispatchStatus='dispatched', workerState='ready')
        worker_file.write_text(json.dumps(workers))

        def git(*args):
            p = self.command(['git', *args])
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            return p.stdout.strip()

        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                        GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')
        durable = self.home / 'durable'
        git('init', '--initial-branch=fixture-base', str(durable))
        git('-C', str(durable), 'commit', '--allow-empty', '-m', 'backed')
        settings_path = self.toolkit / 'config/retention.json'
        settings = json.loads(settings_path.read_text())
        settings_path.write_text(json.dumps(dict(settings, durable_repos=[str(durable)])))
        broken = slots['git-broken'] / 'repo'
        clone = slots['bundle'] / 'repo'
        for repo in (broken, clone):
            git('clone', str(durable), str(repo))
        (broken / '.git/MERGE_HEAD').write_text('broken\n')
        git('-C', str(clone), 'commit', '--allow-empty', '-m', 'unbacked')
        oid = git('-C', str(clone), 'rev-parse', 'HEAD')

        with subprocess.Popen([sys.executable, '-IB', '-c', 'print("ready", flush=True); __import__("time").sleep(60)'],
                              cwd=slots['process'], stdout=subprocess.PIPE, text=True) as keeper:
            try:
                self.assertEqual(keeper.stdout.readline().strip(), 'ready')
                report = self.sweep_report('--apply')
            finally:
                keeper.terminate()
        entries = {row['path']: row for row in report['entries']}
        for name, reason in held.items():
            with self.subTest(protection=name):
                self.assertTrue(slots[name].exists())
                self.assertIn(reason, entries[str(slots[name])]['reasons'])
        [row] = report['deletions']
        self.assertEqual((row['path'], row['rule']), (str(slots['bundle']), 'slot-done'))
        self.assertFalse(slots['bundle'].exists())
        [bundle] = row['bundles']
        git('-C', str(durable), 'bundle', 'verify', bundle)
        self.assertIn(oid, git('-C', str(durable), 'bundle', 'list-heads', bundle))

    def test_v8_cli_real_lsof_removes_two_slots_but_keeps_other_pids(self):
        first, second, fd, cwd = self.old_slots(('delete-one', 'delete-two', 'open-file', 'cwd'))
        with ExitStack() as keepers:
            for script, working_dir in (
                ('import os; f = open(os.environ["HOLD"]); print("ready", flush=True); __import__("time").sleep(60)', '/'),
                ('print("ready", flush=True); __import__("time").sleep(60)', cwd),
            ):
                proc = keepers.enter_context(subprocess.Popen([sys.executable, '-IB', '-c', script], cwd=working_dir,
                    env=self.env | {'HOLD': str(fd / 'payload')}, stdout=subprocess.PIPE, text=True))
                keepers.callback(proc.terminate)
                self.assertEqual(proc.stdout.readline().strip(), 'ready')
            result = self.command([sys.executable, '-IB', self.toolkit / 'bin/disk-gc', 'sweep', '--apply'])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p.exists() for p in (first, second, fd, cwd)], [False, False, True, True], result.stdout)
        report = json.loads((self.state / 'storage-report.json').read_text())
        for row in report['entries']:
            if Path(row['path']) in (fd, cwd):
                self.assertIn('process-active-or-unverified', row['reasons'])

    def test_v8_daily_run_removes_two_slots_with_real_lsof(self):
        slots = self.old_slots(('delete-one', 'delete-two'))
        result = self.run_daily('run')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([p.exists() for p in slots], [False, False], (self.state / 'disk-gc-daily.log').read_text())

    def test_v7_approval_uses_blank_and_populated_config_copies(self):
        config = self.install_real_sweep()
        marker = self.state / 'hook-flags.jsonl.calls-old.json'
        marker.write_text('{}')
        old = time.time() - 8 * 86400
        os.utime(marker, (old, old))
        launch = dict(checkpoint_id='seed', dispatch='seed', dispatch_event='dispatch', company='personal', item=301)
        (self.state / 'orca-ledger.jsonl').write_text(json.dumps(launch) + '\n')
        for approved in (False, True):
            data = dict(config, approved_by='owner' if approved else '', approved_ref='item:393' if approved else '',
                        slots_expire_from='2000-01-01T00:00:00Z' if approved else '', durable_repos=[])
            (self.toolkit / 'config/retention.json').write_text(json.dumps(data))
            proc = self.run_daily('run')
            self.assertEqual(proc.returncode, int(not approved), proc.stderr)
            self.assertEqual(marker.exists(), not approved)
            info = json.loads((self.state / 'storage-report.json').read_text())
            self.assertEqual(info['apply_refused'], [] if approved else ['owner approval required'])


if __name__ == '__main__':
    unittest.main()
