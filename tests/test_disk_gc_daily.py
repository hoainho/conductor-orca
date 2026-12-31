import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import ExitStack, suppress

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
    result = {'items': [{k: v for k, v in item.items() if k != 'pages'} for item in items.values()
                        if '--all' in args or item['status'] not in ('done', 'canceled')]}
elif args[:3] == ['bot', 'item', 'show']:
    number = args[args.index('--environment') + 2]
    item = items.get(number)
    if item is None:
        sys.exit(91)
    if 'reopen_on_show' in item or 'fail_on_show' in item:
        counter = Path.home() / ('item-' + number + '-reads')
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        if count >= item.get('fail_on_show', float('inf')):
            sys.exit(91)
        if count >= item.get('reopen_on_show', float('inf')):
            item['status'] = 'in_progress'
    pages = item.pop('pages', [[]])
    page = int(args[args.index('--after') + 1]) if '--after' in args else 0
    if versions := item.pop('pageVersions', []):
        item['lastEventId'] = versions[page]
    result = {'item': item, 'events': pages[page], 'nextCursor': str(page + 1) if page + 1 < len(pages) else None}
elif args[:2] == ['orchestration', 'worker-list']:
    if fixture.exists():
        with (Path.home() / 'calls').open('a') as calls:
            calls.write('sweep\\n')
    if 'workers' in faults:
        sys.exit(90)
    source = Path.home() / 'workers.json'
    workers = json.loads(source.read_text()) if source.exists() else []
    result = {'workers': workers, 'scope': {'source': 'all'}, 'page': {'total': len(workers)}}
elif args[:2] == ['orchestration', 'worker-show']:
    ident = args[args.index('--dispatch') + 1]
    handoffs = json.loads((Path.home() / 'handoffs.json').read_text())
    if ident not in handoffs or '--full' not in args:
        sys.exit(92)
    result = {'worker': {'dispatchId': ident}, 'handedOnTo': handoffs[ident]}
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

    def finished(self, expected_calls, timeout=5):
        deadline = time.monotonic() + timeout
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
        self.finished(1, timeout=45)  # Real lsof and ps can take longer than the fake runner.

        keep.write_text(valid_keep)
        fault_file.write_text('["workers"]')
        keep_alert = self.run_daily()
        self.finished(2, timeout=45)
        worker_alert = self.run_daily()
        self.finished(3, timeout=45)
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
        self.set_items([dict(number=row['item'], status='done') for row in ledger if row['item'] is not None])
        return slots

    def sweep_report(self, *args, timeout=45):
        result = self.command([sys.executable, '-IB', self.toolkit / 'bin/disk-gc', 'sweep', *args], timeout=timeout)
        report = json.loads((self.state / 'storage-report.json').read_text())
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr, report['errors']))
        return report

    def set_items(self, items):
        old = int((time.time() - 48 * 3600) * 1000)
        (self.home / 'items.json').write_text(json.dumps({row['number']: dict(closedAt=old, **row)
                                                       if 'closedAt' not in row else row for row in items}))

    def test_done_slots_at_25_hours_require_all_linked_items_closed(self):
        statuses = {'done': 'done', 'canceled': 'canceled', 'in-progress': 'in_progress', 'waiting': 'waiting',
                    'planned': 'planned', 'missing': None, 'unavailable': 'done', 'no-item': None, 'mixed': 'done'}
        owners = {name: (None if name == 'no-item' else index, 'pixelforge' if name == 'canceled' else 'personal')
                  for index, name in enumerate(statuses, 301)}
        slots = dict(zip(statuses, self.old_slots(statuses, hours=25, owners=owners)))
        self.set_items([dict(number=owners[name][0], status=status, **({'fail_on_show': 2} if name == 'unavailable' else {}))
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
        self.assertTrue(all('open-item' in row['reasons'] for row in held.values()))

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS clonefile test')
    def test_dedupe_retained_slots_with_real_process_inventory(self):
        first, second, active = self.old_slots(('dedupe-a', 'dedupe-b', 'dedupe-active'), hours=25)
        self.set_items([dict(number=301, status='in_progress')])
        data = os.urandom(2**20)
        paths = [slot / 'large' for slot in (first, second, active)]
        for path in paths:
            path.write_bytes(data)
        initial = [p.stat().st_ino for p in paths]
        with subprocess.Popen(['/bin/sleep', '45'], cwd=active, env=self.env) as reader:
            try:
                report = self.sweep_report('--apply', timeout=120)
            finally:
                reader.terminate()
        self.assertEqual(report['deduped_files'], 1)
        current = [p.stat().st_ino for p in paths]
        self.assertEqual(current[2], initial[2])
        self.assertEqual(sum(a != b for a, b in zip(initial, current)), 1)
        self.assertEqual([p.read_bytes() for p in paths], [data] * 3)
        # Remove the previously busy independent copy; identical extents alone are never rehashed.
        paths[2].unlink()
        second_run = self.sweep_report('--apply', timeout=120)
        self.assertEqual(second_run['deduped_files'], 0)
        self.assertEqual([p.stat().st_ino for p in paths[:2]], current[:2])
        def measurements(document):
            return {row['path']: (row['fingerprint'], row['files'], row['allocated_bytes']) for row in document['entries']
                    if row['path'] in {str(first), str(second)}}
        self.assertEqual(measurements(report), measurements(second_run))

    @unittest.skipUnless(sys.platform == 'darwin', 'real macOS process and cwd inventory')
    def test_only_an_idle_shell_outside_its_slot_stops_protecting_it(self):
        names = ('idle-shell', 'shell-with-child', 'shell-in-slot', 'idle-omp', 'stdin-script')
        slots = self.old_slots(names, hours=30, owners={name: (301 + i, 'personal') for i, name in enumerate(names)})
        ledger = self.state / 'orca-ledger.jsonl'
        rows = [json.loads(line) for line in ledger.read_text().splitlines()]
        worker_file = self.home / 'workers.json'
        workers = json.loads(worker_file.read_text())
        for slot, row, worker in zip(slots, rows, workers):
            workspace = self.home / slot.parent.name
            workspace.mkdir()
            row['worktree_path'] = worker['worktreeId'] = str(workspace)
        ledger.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        worker_file.write_text(json.dumps(workers))
        (self.home / '.zshrc').write_text('''unsetopt ZLE
if [[ $DISK_GC_TEST_CHILD == 1 ]]; then
    /bin/sleep 180 &
    print -r -- "probe=$!"
else
    print -r -- "probe=0"
fi
''')
        with ExitStack() as processes:
            def kill(pid):
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)

            for i, row in enumerate(rows[:3]):
                pid, tty = pty.fork()
                if pid == 0:
                    try:
                        os.chdir(slots[i] if i == 2 else row['worktree_path'])
                        os.execve('/bin/zsh', ['/bin/zsh', '-l'], self.env | {
                            'TERM': 'dumb', 'ZDOTDIR': str(self.home), 'DISK_GC_TEST_CHILD': str(int(i == 1)),
                        })
                    finally:
                        os._exit(127)
                processes.callback(os.close, tty)
                processes.callback(os.waitpid, pid, 0)
                processes.callback(kill, pid)
                output, deadline, match = bytearray(), time.monotonic() + 8, None
                while (remaining := deadline - time.monotonic()) > 0 and select.select([tty], [], [], remaining)[0]:
                    chunk = os.read(tty, 4096)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if match := re.search(rb'(?:^|\n)probe=(\d+)\r?\n', output):
                        break
                self.assertIsNotNone(match, f'zsh did not reach its prompt: {output!r}')
                child = int(match[1])
                if child:
                    processes.callback(kill, child)
                self.assertEqual(bool(child), i == 1)
            omp = processes.enter_context(subprocess.Popen(
                ['omp', '-IBc', 'import time; print("ready", flush=True); time.sleep(180)'],
                executable=sys.executable, cwd=rows[3]['worktree_path'], env=self.env,
                stdout=subprocess.PIPE, text=True))
            processes.callback(omp.terminate)
            self.assertEqual(omp.stdout.readline().strip(), 'ready')
            sh = processes.enter_context(subprocess.Popen(['/bin/sh', '-l'], cwd=rows[4]['worktree_path'], env=self.env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True))
            processes.callback(sh.kill)
            sh.stdin.write('printf "%s\\n" ready; read -r gate\n')
            sh.stdin.flush()
            self.assertTrue(select.select([sh.stdout], [], [], 8)[0], 'sh did not start reading its script')
            self.assertEqual(sh.stdout.readline().strip(), 'ready')
            report = self.sweep_report('--apply', timeout=120)
        self.assertEqual([row['path'] for row in report['deletions']], [str(slots[0])])
        self.assertEqual([path.exists() for path in slots], [False, True, True, True, True])
        self.assertTrue(all('process-active-or-unverified' in row['reasons'] for row in report['entries']
                            if not row['removed']))

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS clonefile test')
    def test_dedupe_checks_own_dispatches_and_checkpoint_not_item_or_workspace(self):
        names = ('done-a', 'done-b', 'active', 'missing', 'active-checkpoint', 'reused', 'transferred', 'waiting', 'private')
        slots = self.old_slots(names, hours=12, owners={
            name: (302, 'playpark') if name == 'private' else (303 if name == 'waiting' else 301, 'personal')
            for name in names
        })
        without_dispatch = self.state / 'claude-dispatch/item-301-x/scratch'
        without_dispatch.mkdir(parents=True)
        slots.append(without_dispatch)
        (self.home / 'handoffs.json').write_text('{}')
        (self.home / 'source-faults.json').write_text('[]')  # Count worker-list calls without injecting a fault.
        data = os.urandom(2**20)
        for slot in slots:
            (slot / 'large').write_bytes(data)
        worker_file = self.home / 'workers.json'
        workers = json.loads(worker_file.read_text())
        active = next(w for w in workers if w['dispatchId'] == 'active')
        active.update(dispatchStatus='dispatched', workerState='ready', checkpointId='active-checkpoint')
        next(w for w in workers if w['dispatchId'] == 'reused').update(agentTerminalHandle='T')
        workers.append(dict(dispatchId='followup', dispatchStatus='dispatched', workerState='ready',
                            agentTerminalHandle='T', worktreeId='/work/followup'))
        next(w for w in workers if w['dispatchId'] == 'transferred').update(
            projection={'resource': {'state': 'transferred'}})
        worker_file.write_text(json.dumps([w for w in workers if w['dispatchId'] != 'missing']))
        self.set_items([dict(number=301, status='in_progress', links=[dict(kind='dispatch', ref='followup')]),
                        dict(number=302, status='in_progress'),
                        dict(number=303, status='done', closedAt=int(time.time() * 1000))])
        before = [(p / 'large').stat().st_ino for p in slots]
        report = self.sweep_report('--apply', timeout=120)
        self.assertFalse(report['deletions'])
        self.assertEqual(report['deduped_files'], 1)
        self.assertEqual(report['dedupe_eligible_slots'], 2)
        self.assertGreaterEqual(report['dedupe_eligible_bytes'], 2 * len(data))
        self.assertLess(report['dedupe_eligible_bytes'], 3 * len(data))
        self.assertLessEqual(len((self.home / 'calls').read_text().splitlines()), 4)
        reasons = {Path(row['path']).parent.name: row['reasons'] for row in report['entries']}
        self.assertCountEqual(reasons['waiting'], ['recent', 'recently-closed'])
        self.assertIn('unknown-followup', reasons['transferred'])
        current = [(p / 'large').stat().st_ino for p in slots]
        self.assertEqual(sum(a != b for a, b in zip(before[:2], current[:2])), 1)
        self.assertEqual(before[2:], current[2:])
        self.assertEqual([(p / 'large').read_bytes() for p in slots], [data] * len(slots))

    def dedupe_pair(self, names, *, owners=None):
        slots = self.old_slots(names, hours=25, owners=owners)
        data = os.urandom(2**20)
        for path in slots:
            (path / 'large').write_bytes(data)
        return slots, data

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS clonefile test')
    def test_swap_back_is_finished_in_the_same_run(self):
        (a, b), data = self.dedupe_pair(('one', 'two'))
        self.set_items([dict(number=301, status='in_progress')])
        code = '''import sys
from pathlib import Path
sys.path.insert(0, sys.argv[4])
from conductor_orca.disk_gc import directory_at
from conductor_orca.disk_gc_dedupe import File, attempt, contents, staging, xattrs
state, a, b = map(Path, sys.argv[1:4])
def file(p):
    return File(p.parent, p.relative_to(state), p.stat())
with directory_at(state) as root, staging(root) as stage, a.open('rb') as h, b.open('ab') as old:
    attempt(root, stage, 'c' * 32, file(a), file(b), (contents(h.fileno()), xattrs(h.fileno())))
    old.write(b'late line')
    old.flush()
    if sys.argv[5:] == ['conflict']:
        with b.open('ab') as new:
            new.write(b'new public')
'''
        command = [sys.executable, '-IBc', code, self.state, a / 'large', b / 'large', ROOT]
        subprocess.run(command, check=True, env=self.env)
        self.assertEqual((b / 'large').read_bytes(), data)
        report = self.sweep_report('--apply', timeout=120)
        self.assertEqual((b / 'large').read_bytes(), data + b'late line')
        self.assertFalse(report['stage_leftovers'])
        self.assertFalse(list((self.state / '.sweep-dedupe').iterdir()))

        (b / 'large').write_bytes(data)
        subprocess.run([*command, 'conflict'], check=True, env=self.env)
        report = self.sweep_report('--apply', timeout=120)
        [saved] = map(Path, report['dedupe_conflicts'])
        self.assertEqual(saved.parent, b)
        self.assertEqual(saved.read_bytes(), data + b'late line')
        self.assertEqual((b / 'large').read_bytes(), data + b'new public')
        self.assertFalse(report['stage_leftovers'])
        self.assertFalse(list((self.state / '.sweep-dedupe').iterdir()))

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS clonefile test')
    def test_slot_with_running_worker_is_not_deduped_even_when_kept(self):
        owners = dict(idle=(301, 'personal'), busy=(302, 'personal'))
        paths, _ = self.dedupe_pair(tuple(owners), owners=owners)
        self.set_items([dict(number=n, status='in_progress') for n, _ in owners.values()])
        (self.state / 'keep.tsv').write_text('item:302\ttest\towner\t2026-12-28\nitem:301\ttest\towner\t2026-12-28\n')
        worker_file = self.home / 'workers.json'
        workers = json.loads(worker_file.read_text())
        next(w for w in workers if w['dispatchId'] == 'busy').update(dispatchStatus='dispatched', workerState='ready')
        worker_file.write_text(json.dumps(workers))
        before = [(s / 'large').stat().st_ino for s in paths]
        report = self.sweep_report('--apply', timeout=120)
        self.assertEqual(report['deduped_files'], 0)
        self.assertEqual([(s / 'large').stat().st_ino for s in paths], before)

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS clonefile test')
    def test_kept_slots_are_deduped(self):
        paths, data = self.dedupe_pair(('one', 'two'))
        (self.state / 'keep.tsv').write_text('item:301\ttest\towner\t2026-12-28\n')
        self.assertEqual(self.sweep_report('--apply', timeout=120)['deduped_files'], 1)
        self.assertEqual([(s / 'large').read_bytes() for s in paths], [data, data])

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS clonefile test')
    def test_slots_with_pending_stale_approval_are_not_deduped(self):
        paths, _ = self.dedupe_pair(('one', 'two'))
        self.set_items([dict(number=301, status='in_progress')])
        approval = self.home / 'approve.tsv'
        approval.write_text(''.join(f'{s}\t{"0" * 64}\n' for s in paths))
        before = [(s / 'large').stat().st_ino for s in paths]
        report = self.sweep_report('--apply', '--approve-file', str(approval), '--approved-ref', 'item:393', timeout=120)
        self.assertEqual(report['deduped_files'], 0)
        self.assertEqual([(s / 'large').stat().st_ino for s in paths], before)

    def test_readonly_dedupe_directories_leave_no_stage_journal(self):
        units = self.old_slots(('readonly-a', 'readonly-b'), hours=25)
        self.set_items([dict(number=301, status='in_progress')])
        data = os.urandom(2**20)
        paths = [unit / 'duplicate' for unit in units]
        for path in paths:
            path.write_bytes(data)
            path.parent.chmod(0o555)
            self.addCleanup(path.parent.chmod, 0o755)
        report = self.sweep_report('--apply', timeout=120)
        self.assertEqual(report['deduped_files'], 0)
        self.assertFalse(report['stage_leftovers'])
        self.assertFalse(list((self.state / '.sweep-dedupe').glob('*.json')))
        self.assertEqual([p.read_bytes() for p in paths], [data, data])

    def test_three_hardlinked_clones_are_removed_in_one_sweep(self):
        units = self.old_slots(('clone-a', 'clone-b', 'clone-c'), hours=30)
        anchor = self.home / 'source'
        self.dirty_repo(self.home).rename(anchor)
        config = self.toolkit / 'config/retention.json'
        settings = json.loads(config.read_text())
        settings['durable_repos'] = [str(anchor)]
        config.write_text(json.dumps(settings))
        for unit in units:
            self.git('clone', str(anchor), str(unit / 'repo'))
        oid = self.git('-C', str(anchor), 'rev-parse', 'HEAD')
        obj = f'.git/objects/{oid[:2]}/{oid[2:]}'
        self.assertEqual([(unit / 'repo' / obj).stat().st_nlink for unit in units], [4, 4, 4])
        report = self.sweep_report('--apply', timeout=180)
        self.assertCountEqual([row['path'] for row in report['deletions']], map(str, units))
        self.assertTrue(all(not unit.exists() for unit in units))
        self.assertEqual((anchor / obj).stat().st_nlink, 1)

    def test_item_changing_between_pages_keeps_reference_without_refusing_sweep(self):
        held, deletable = self.old_slots(('paged-ref', 'plain-slot'), hours=30)
        self.set_items([dict(number=301, status='done', lastEventId='first', pageVersions=['first', 'second'],
                             pages=[[dict(kind='comment', data='hello')],
                                    [dict(kind='comment', data=str(held / 'payload'))]])])
        report = self.sweep_report('--apply')
        self.assertFalse(report['apply_refused'])
        self.assertEqual([row['path'] for row in report['deletions']], [str(deletable)])
        self.assertTrue((held / 'payload').exists())

    def test_done_slot_at_23_hours_is_kept(self):
        [unit] = self.old_slots(('short',), hours=23)
        self.set_items([dict(number=301, status='done')])
        report = self.sweep_report('--apply')
        self.assertTrue(unit.exists())
        self.assertIn('recent', report['entries'][0]['reasons'])

    def test_done_rule_omitted_defaults_to_24_hours(self):
        [unit] = self.old_slots(('legacy',), hours=25)
        config = self.toolkit / 'config/retention.json'
        settings = json.loads(config.read_text())
        del settings['done_quiet_hours']
        config.write_text(json.dumps(settings))
        self.set_items([dict(number=301, status='done')])
        self.assertEqual(self.sweep_report('--apply')['entries'][0]['rule'], 'slot-done')
        self.assertFalse(unit.exists())

    def test_done_slot_reopened_after_stage_is_restored(self):
        [unit] = self.old_slots(('reopened',), hours=25)
        self.set_items([dict(number=301, status='done', reopen_on_show=3)])
        report = self.sweep_report('--apply')
        self.assertEqual((self.home / 'item-301-reads').read_text(), '3')
        self.assertTrue((unit / 'payload').is_file())
        self.assertIn('open-item', report['entries'][0]['reasons'])
        self.assertFalse(report['stage_leftovers'])

    def test_slot_requires_24_hours_since_latest_close(self):
        names = ('newly-closed', 'closed-long-enough', 'closed-too-recently', 'closed-again')
        units = self.old_slots(names, hours=26, owners={name: (301 + i, 'personal') for i, name in enumerate(names)})
        now = time.time() + 26 * 3600
        at = lambda hours: int((now - hours * 3600) * 1000)
        self.set_items([dict(number=301, status='done', closedAt=at(5 / 60)),
                        dict(number=302, status='done', closedAt=at(25)),
                        dict(number=303, status='done', closedAt=at(23)),
                        dict(number=304, status='done', closedAt=at(25),
                             pages=[[dict(kind='status', at=at(23), data={'to': 'done'})]])])
        report = self.sweep_report('--apply')
        self.assertEqual([unit.exists() for unit in units], [True, False, True, True])
        self.assertTrue(all('recently-closed' in entry['reasons'] for entry in report['entries'] if not entry['removed']))

    def test_followup_on_same_terminal_links_open_item_even_after_30_days(self):
        names = ('followed', 'unidentified-followup', 'still-open', 'worker-reading')
        slots = self.old_slots(names, hours=30 * 24, owners={name: (301 + i, 'personal') for i, name in enumerate(names)})
        worker_file = self.home / 'workers.json'
        workers = json.loads(worker_file.read_text())
        for index, worker in enumerate(workers[:2]):
            worker['agentTerminalHandle'] = f'terminal-{index}'
            workers.append(dict(worker, dispatchId=f'followup-{index}', worktreeId=f'/new-worktree/{index}'))
        worker_file.write_text(json.dumps(workers))
        self.set_items([dict(number=301, status='done'), dict(number=302, status='done'),
                        dict(number=303, status='waiting'), dict(number=304, status='done'),
                        dict(number=4001, status='in_progress', links=[dict(kind='dispatch', ref='followup-0')])])
        keeper_env = self.env | {'CONDUCTOR_SCRATCH_DIR': str(slots[3])}
        worktree = self.home / 'current-worktree'
        worktree.mkdir()
        ledger = self.state / 'orca-ledger.jsonl'
        ledger.write_text(ledger.read_text().replace('/work/worker-reading', str(worktree)))
        with subprocess.Popen(['/bin/sleep', '60'], cwd=worktree, env=keeper_env) as keeper:
            try:
                report = self.sweep_report('--apply')
            finally:
                keeper.terminate()
        self.assertFalse(report['deletions'])
        self.assertTrue(all(slot.exists() for slot in slots))
        entries = {row['path']: row for row in report['entries']}
        for path in (slots[0], slots[2]):
            self.assertIn('open-item', entries[str(path)]['reasons'])
        self.assertEqual(entries[str(slots[1])]['reasons'], ['unknown-followup'])
        self.assertEqual(entries[str(slots[0])]['items'], [301, 4001])
        self.assertIn('process-active-or-unverified', entries[str(slots[3])]['reasons'])

    def test_handoffs_end_to_end_unknown_item_unreadable_and_cycle(self):
        names = ('verified', 'unknown', 'unreadable', 'cycle')
        slots = self.old_slots(names, hours=25, owners={name: (301 + i, 'personal') for i, name in enumerate(names)})
        worker_file = self.home / 'workers.json'
        workers = json.loads(worker_file.read_text())
        handoffs = {}
        linked = [dict(number=301 + i, status='done') for i in range(len(names))]
        for worker in list(workers):
            name = worker['dispatchId']
            transferred = dict(agentTerminalHandle=None, projection={'resource': {'state': 'transferred'}})
            worker.update(transferred)
            middle, end = f'{name}:middle', f'{name}:end'
            workers.append(dict(worker, dispatchId=middle, worktreeId=f'/other/{middle}'))
            workers.append(dict(worker, dispatchId=end, worktreeId=f'/other/{end}', projection={}, agentTerminalHandle=end))
            if name != 'unreadable':
                handoffs[name] = middle
            handoffs[middle] = name if name == 'cycle' else end
            linked.append(dict(number=401 + names.index(name), status='done', links=[dict(kind='dispatch', ref=middle)]))
            if name == 'verified':
                linked.append(dict(number=501, status='done', links=[dict(kind='dispatch', ref=end)]))
        worker_file.write_text(json.dumps(workers))
        (self.home / 'handoffs.json').write_text(json.dumps(handoffs))
        self.set_items(linked)
        report = self.sweep_report('--apply')
        self.assertEqual([slot.exists() for slot in slots], [False, True, True, True])
        self.assertTrue(all(entry['reasons'] == ['unknown-followup'] for entry in report['entries'] if not entry['removed']))
        self.assertEqual(report['item_attention_totals']['unknown-followup']['slots'], 3)
        self.assertFalse(report['item_attention'])

    def test_followup_company_comes_from_dispatch_worktree_and_items(self):
        names = ('missing-terminal', 'ledger-pp', 'ledger-smart', 'workspace', 'linked-ledger', 'worker-company', 'item-company')
        slots = self.old_slots(names, hours=25, owners={name: (301 + i, 'personal') for i, name in enumerate(names)})
        worker_file = self.home / 'workers.json'
        workers = json.loads(worker_file.read_text())
        ledger = self.state / 'orca-ledger.jsonl'
        items = [dict(number=301 + i, status='done') for i in range(len(names))]
        with ledger.open('a') as out:
            for i, worker in enumerate(list(workers)):
                name = worker['dispatchId']
                terminal, followup = f'terminal-{name}', f'follows-{name}'
                worker.update(agentTerminalHandle=terminal)
                successor = dict(worker, dispatchId=followup, worktreeId='/w/unrelated')
                if name == 'missing-terminal':
                    successor.update(agentTerminalHandle=None, worktreeId=worker['worktreeId'])
                if name == 'workspace':
                    successor.update(worktreeId='/w/playpark-app')
                if name == 'linked-ledger':
                    worker.update(agentTerminalHandle=None)
                    successor.update(worktreeId=worker['worktreeId'])
                if name == 'worker-company':
                    successor.update(company='smartosc')
                workers.append(successor)
                num = 500 + i
                items.append(dict(number=num, status='waiting' if name == 'missing-terminal' else 'done',
                                  company='playpark' if name == 'item-company' else None,
                                  links=[dict(kind='dispatch', ref=followup)]))
                if name.startswith('ledger-') or name == 'linked-ledger':
                    out.write(json.dumps(dict(item=num, dispatch=followup if name != 'linked-ledger' else 'elsewhere',
                                             checkpoint_id=f'other-{name}', company='smartosc' if name == 'ledger-smart' else 'playpark',
                                             worktree_path=f'/other/{name}', dispatch_event='dispatch',
                                             ts='2026-12-01T06:00:00Z')) + '\n')
        worker_file.write_text(json.dumps(workers))
        self.set_items(items)
        report = self.sweep_report('--apply')
        self.assertTrue(all(slot.exists() for slot in slots))
        rows = {row['path']: row for row in report['entries']}
        self.assertIn('open-item', rows[str(slots[0])]['reasons'])
        for slot in slots[1:]:
            self.assertIn('report-only-company', rows[str(slot)]['reasons'])
            self.assertIn(rows[str(slot)]['company'], ('playpark', 'smartosc'))

    def test_closed_item_references_in_reports_close_notes_and_later_events(self):
        linked, noted, paged, plain = self.old_slots(('linked', 'noted', 'paged', 'plain'), hours=25)
        self.set_items([dict(number=301, status='done',
                             links=[dict(kind='dispatch', ref='linked', report={'body': str(linked / 'payload')})]),
                        dict(number=4002, status='done', closeNote=str(noted / 'payload')),
                        dict(number=4003, status='canceled', pages=[
                            [dict(kind='commented', data={'text': 'no reference here'})],
                            [dict(kind='commented', data={'text': str(paged / 'payload')})]])])
        report = self.sweep_report('--apply')
        self.assertEqual([unit.exists() for unit in (linked, noted, paged, plain)], [True, True, True, False])
        self.assertTrue(all('item-reference' in entry['reasons'] for entry in report['entries'] if not entry['removed']))

    def git(self, *args):
        result = self.command(['git', *args])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def dirty_repo(self, unit):
        repo = unit / 'repo'
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='Fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                        GIT_COMMITTER_NAME='Fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid')
        self.git('init', '--initial-branch=fixture-base', str(repo))
        (repo / '.gitignore').write_text('ignored.tmp\n')
        (repo / 'tracked.txt').write_text('base\n')
        self.git('-C', str(repo), 'add', '.')
        self.git('-C', str(repo), 'commit', '-m', 'base')
        return repo

    def test_killed_compression_cleans_partial_stage_and_retries(self):
        [unit] = self.old_slots(('killed',), hours=25)
        repo = self.dirty_repo(unit)
        (repo / 'tracked.txt').write_text('recover this')
        source = self.toolkit / 'conductor_orca/disk_gc_git.py'
        code = source.read_text()
        needle = '                tar.addfile(entry, BytesIO(data))'
        source.write_text(code.replace(needle, needle + '\n                os.kill(os.getpid(), 9)', 1))
        try:
            killed = self.command([sys.executable, '-IB', self.toolkit / 'bin/disk-gc', 'sweep', '--apply'])
        finally:
            source.write_text(code)
        self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stdout + killed.stderr)
        self.assertTrue(list((self.state / '.sweep-stage').glob('*/uncommitted.tar.gz')))
        self.assertTrue(unit.exists())
        report = self.sweep_report('--apply')
        self.assertFalse(unit.exists())
        self.assertFalse(report['stage_leftovers'])
        self.assertFalse(list((self.state / '.sweep-stage').iterdir()))

    def test_archive_republished_after_restore_at_exact_input_limit(self):
        [unit] = self.old_slots(('republish',), hours=25)
        repo = self.dirty_repo(unit)
        self.set_items([dict(number=301, status='done', reopen_on_show=3)])
        first = b'x' * (1024**2)
        (repo / 'tracked.txt').write_bytes(first)
        kept = self.sweep_report('--apply')
        self.assertTrue(unit.exists())
        old = Path(kept['entries'][0]['uncommitted_archive'])
        self.set_items([dict(number=301, status='done')])
        for index in range(19):
            (repo / f'part-{index}').write_bytes(os.urandom(1024**2))
        replacement = os.urandom(1024**2)
        (repo / 'tracked.txt').write_bytes(replacement)
        removed = self.sweep_report('--apply')
        [row] = removed['deletions']
        new = Path(row['uncommitted_archive'])
        self.assertNotEqual(old, new)
        self.assertGreater(new.stat().st_size, 20 * 1024**2)
        self.assertFalse(unit.exists())
        for archive, data in ((old, first), (new, replacement)):
            with tarfile.open(archive) as saved:
                self.assertEqual(saved.extractfile('files/repo/tracked.txt').read(), data)

    def test_qualifying_slot_archives_only_bounded_non_secret_git_changes(self):
        [unit] = self.old_slots(('recoverable',), hours=25)
        repo = self.dirty_repo(unit)
        head = self.git('-C', str(repo), 'rev-parse', 'HEAD')
        secrets = ('.env.local', 'tls.pem', 'local.key', 'credentials.json', 'id_rsa', 'id_ed25519',
                   '.npmrc', '.netrc', 'cert.p12', 'secrets.yaml', 'service-account-prod.json', 'auth.json',
                   'token.txt', 'kubeconfig')
        for name, content in (('tracked.txt', 'changed'), ('new.py', 'print(1)'), ('ignored.tmp', 'ignored'),
                              *((name, 'excluded') for name in secrets)):
            (repo / name).write_text(content)
        (repo / 'new.py').chmod(0o751)
        with (repo / 'oversize').open('wb') as handle:
            handle.truncate(1024**2 + 1)
        for index in range(21):
            with (repo / f'z-chunk-{index:02}').open('wb') as handle:
                handle.truncate(1024**2)
        report = self.sweep_report('--apply')
        [row] = report['deletions']
        self.assertFalse(unit.exists())
        archive = Path(row['uncommitted_archive'])
        self.assertRegex(archive.name, r'^uncommitted-[a-f0-9]{64}\.tar\.gz$')
        self.assertEqual(Path(row['bundles'][0]).parent, archive.parent)
        self.assertLessEqual(archive.stat().st_size, 20 * 1024**2)
        skipped = {entry['path']: entry['reason'] for entry in row['uncommitted_skipped']}
        with tarfile.open(archive) as saved:
            manifest = json.load(saved.extractfile('manifest.json'))
            self.assertEqual(manifest['repositories'], {'repo': head})
            for name, content in (('tracked.txt', b'changed'), ('new.py', b'print(1)')):
                restored = self.home / name
                restored.write_bytes(saved.extractfile(f'files/repo/{name}').read())
                self.assertEqual(restored.read_bytes(), content)
            self.assertFalse(set('files/' + name for name in skipped).intersection(saved.getnames()))
            self.assertNotIn('files/repo/ignored.tmp', saved.getnames())
            self.assertEqual(saved.getmember('files/repo/new.py').mode, 0o751)
        self.assertEqual(skipped['repo/oversize'], 'size-limit')
        self.assertEqual(skipped['repo/z-chunk-19'], 'size-limit')
        self.assertEqual(skipped['repo/z-chunk-20'], 'size-limit')
        for name in secrets:
            self.assertEqual(skipped['repo/' + name], 'secret-like')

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
        held = {'keep-item': 'keep-list', 'keep-path': 'keep-list', 'ref': 'item-reference',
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
