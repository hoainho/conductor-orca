import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'ops/disk-gc-daily.sh'
ORCA = '''#!/usr/bin/env python3
import json, sys
from pathlib import Path
home = Path.home()
args = sys.argv[1:]
result = {}
if args[:3] == ['bot', 'item', 'show']:
    result = {'item': {'number': 273, 'status': (home / 'item-status').read_text()}}
elif args[:3] == ['bot', 'item', 'comment']:
    assert '273' in args and '--text-file' in args
    msg = Path(args[args.index('--text-file') + 1]).read_text()
    with (home / 'comments').open('a') as out:
        out.write(json.dumps(msg) + '\\n')
elif args[:2] == ['bot', 'list']:
    result = {'bots': [{'id': 'nho'}]}
elif args[:3] == ['bot', 'item', 'list']:
    result = {'items': []}
elif args[:2] == ['orchestration', 'worker-list']:
    result = {'workers': [], 'scope': {'source': 'all'}, 'page': {'total': 0}}
elif args != ['--version']:
    sys.exit(90)
print(json.dumps({'ok': True, 'result': result}))
'''
SWEEP = '''#!/usr/bin/env python3
import json, sys
from pathlib import Path
assert sys.argv[1:] == ['sweep', '--apply']
home = Path.home()
run = json.loads((home / 'run.json').read_text())
if run['report'] is not None:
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
        if SCRIPT.exists():
            shutil.copyfile(SCRIPT, self.daily)
        self.fake(self.toolkit / 'bin/disk-gc', SWEEP)
        self.fake('orca', ORCA)
        self.fake('lsof', "#!/bin/sh\nprintf 'p100\\000\\n'\n")
        self.fake('ps', "#!/bin/sh\nprintf 'sleep 100\\n'\n")
        self.status = self.home / 'item-status'
        self.status.write_text('in_progress')
        self.env = os.environ | dict(HOME=str(self.home), ORCA=str(self.home / 'orca'),
                                      ORCA_LEDGER=str(self.state / 'orca-ledger.jsonl'),
                                      PATH=f"{self.home}:{os.environ['PATH']}")

    def fake(self, path, data):
        dest = self.home / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(data)
        dest.chmod(0o700)

    def run_daily(self, status=0, *, reason='', warning=False, label='fixture log', script=None, new_report=True):
        report = dict(mode='sweep', apply=True, errors=[reason] if reason else [],
                      apply_refused=[], summary={'removed_bytes': 2 * 1024**3}, stage_leftovers=[])
        (self.home / 'run.json').write_text(json.dumps({'exit': status, 'label': label, 'warning': warning,
                                                       'report': report if new_report else None}))
        return subprocess.run(['/bin/sh', script or self.daily], env=self.env, capture_output=True, text=True, timeout=60)

    def comments(self):
        path = self.home / 'comments'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_quiet_success_rotates_only_two_logs(self):
        for label in ('first', 'second', 'third'):
            p = self.run_daily(label=label)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        self.assertEqual(self.comments(), [])
        logs = self.state.glob('disk-gc-daily.log*')
        self.assertEqual({log.read_text().strip() for log in logs}, {'second', 'third'})
        self.assertEqual((self.state / 'disk-gc-daily.log').read_text().strip(), 'third')

    def test_errors_deduplicate_by_condition_and_redact_private_paths(self):
        for reason in ('keep.tsv: /Playpark/private', 'keep.tsv: /SmartOSC/new', 'durable Git: /Playpark/secret'):
            self.assertEqual(self.run_daily(1, reason=reason).returncode, 1)
        first, second = self.comments()
        self.assertIn('keep.tsv', first)
        self.assertIn('Git', second)
        for comment in (first, second):
            self.assertIn('1', comment)
            self.assertIn('2.000 GiB', comment)
            self.assertIn('~/.conductor/storage-report.json', comment)
            self.assertNotIn('Playpark', comment)
            self.assertNotIn('SmartOSC', comment)

    def test_needs_you_preserves_pending_warning_and_posts_when_clear(self):
        self.status.write_text('needs_you')
        self.assertEqual(self.run_daily(warning=True).returncode, 0)
        self.assertEqual(self.comments(), [])
        self.status.write_text('in_progress')
        self.assertEqual(self.run_daily().returncode, 0)
        self.assertEqual(self.run_daily().returncode, 0)
        [message] = self.comments()
        self.assertIn('ngân sách', message)

    def test_stale_report_never_claims_old_deleted_bytes(self):
        self.assertEqual(self.run_daily().returncode, 0)
        self.assertEqual(self.run_daily(1, new_report=False).returncode, 1)
        [message] = self.comments()
        self.assertIn('0.000 GiB', message)

    def test_unapproved_checked_in_config_never_removes_and_comments(self):
        config = json.loads((ROOT / 'config/retention.json').read_text())
        self.assertEqual([config[k] for k in ('approved_by', 'approved_ref', 'slots_expire_from')], ['', '', ''])
        marker = self.state / 'hook-flags.jsonl.calls-old.json'
        marker.write_text('{}')
        old = time.time() - 8 * 86400
        os.utime(marker, (old, old))
        (self.state / 'keep.tsv').write_text('item:300\ttest\towner\t2026-12-28\n')
        launch = dict(checkpoint_id='seed', dispatch='seed', dispatch_event='dispatch', company='personal', item=301)
        (self.state / 'orca-ledger.jsonl').write_text(json.dumps(launch) + '\n')
        proc = self.run_daily(script=SCRIPT)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(marker.exists())
        info = json.loads((self.state / 'storage-report.json').read_text())
        self.assertEqual(info['summary']['removed_bytes'], 0)
        self.assertEqual(info['apply_refused'], ['owner approval required'])
        [message] = self.comments()
        self.assertIn('chưa duyệt', message)


if __name__ == '__main__':
    unittest.main()
