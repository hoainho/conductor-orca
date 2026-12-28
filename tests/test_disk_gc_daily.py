import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ops/disk-gc-daily.sh'
ORCA = '''#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args[:2] == ['bot', 'list']:
    result = {'bots': [{'id': 'nho'}]}
elif args[:3] == ['bot', 'item', 'list']:
    result = {'items': []}
elif args[:2] == ['orchestration', 'worker-list']:
    result = {'workers': [], 'scope': {'source': 'all'}, 'page': {'total': 0}}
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
        self.fake('lsof', "#!/bin/sh\nprintf 'p100\\000\\n'\n")
        self.fake('ps', "#!/bin/sh\nprintf 'sleep 100\\n'\n")
        self.env = os.environ | dict(HOME=str(self.home), ORCA=str(self.home / 'orca'),
                                      PATH=f"{self.home}:{os.environ['PATH']}")
        self.configure()

    def fake(self, path, data):
        dest = self.home / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data)
        dest.chmod(0o700)

    def configure(self, status=0, *, reason='', warning=False, label='fixture log', wait=False):
        report = dict(mode='sweep', apply=True, errors=[reason] if reason else [], apply_refused=[],
                      summary={'removed_bytes': 0}, stage_leftovers=[])
        (self.home / 'run.json').write_text(json.dumps({'exit': status, 'label': label, 'warning': warning,
                                                       'report': report, 'wait': wait}))

    def run_daily(self, *args):
        command = ['/bin/sh', self.daily, *args]
        with subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as proc:
            try:
                output, errors = proc.communicate(timeout=5)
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
                    self.assertEqual((another.returncode, another.stdout), (1, ''))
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

    def test_v7_approval_uses_blank_and_populated_config_copies(self):
        config = json.loads((ROOT / 'config/retention.json').read_text())
        shutil.copytree(ROOT / 'conductor_orca', self.toolkit / 'conductor_orca', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(ROOT / 'bin/disk-gc', self.toolkit / 'bin/disk-gc')
        (self.toolkit / 'config').mkdir()
        marker = self.state / 'hook-flags.jsonl.calls-old.json'
        marker.write_text('{}')
        old = time.time() - 8 * 86400
        os.utime(marker, (old, old))
        (self.state / 'keep.tsv').write_text('item:300\ttest\towner\t2026-12-28\n')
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
