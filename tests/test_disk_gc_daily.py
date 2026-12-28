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
if args[:2] == ['bot', 'list']:
    if 'open items' in faults:
        sys.exit(90)
    result = {'bots': [{'id': 'nho'}]}
elif args[:3] == ['bot', 'item', 'list']:
    result = {'items': []}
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

    def old_slots(self, names):
        config = self.install_real_sweep()
        config.update(approved_by='owner', approved_ref='item:393', slots_expire_from='2000-01-01T00:00:00Z', durable_repos=[])
        (self.toolkit / 'config/retention.json').write_text(json.dumps(config))
        # Directory ctime cannot be backdated. Advance only the fixture copy's eligibility clock.
        core = self.toolkit / 'conductor_orca/disk_gc_sweep.py'
        code = core.read_text()
        stamp = 'time.time()'
        self.assertEqual(code.count(stamp), 2)
        core.write_text(code.replace(stamp, '(time.time() + 9 * DAY)'))
        slots, ledger, workers = [], [], []
        for name in names:
            path = self.state / 'claude-dispatch' / name / 'scratch'
            path.mkdir(parents=True)
            (path / 'payload').write_text('fixture')
            slots.append(path)
            workspace = f'/work/{name}'
            ledger.append(dict(checkpoint_id=name, dispatch=name, dispatch_event='dispatch', company='personal',
                               item=301, ts='2026-12-01T06:00:00Z', worktree_path=workspace))
            workers.append(dict(dispatchId=name, dispatchStatus='completed', workerState='succeeded',
                                worktreeId=workspace))
        (self.home / 'workers.json').write_text(json.dumps(workers))
        (self.state / 'orca-ledger.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in ledger))
        return slots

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
