import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from conductor_orca.disk_gc import Local, directory_at
from conductor_orca.disk_gc_dedupe import (STAGE, File, attempt, contents, dedupe, recover, settle, staging, xattrs)
from conductor_orca.disk_gc_observe import process_snapshot


@unittest.skipUnless(sys.platform == 'darwin', 'APFS clonefile tests')
class DedupeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.home / '.conductor'
        self.a, self.b = [self.state / 'claude-dispatch' / name / 'scratch' / 'large' for name in ('a', 'b')]
        self.data = os.urandom(1024**2)
        for path in (self.a, self.b):
            path.parent.mkdir(parents=True)
            path.write_bytes(self.data)
        self.root = self.enterContext(directory_at(self.state))
        self.local = Local(self.home)
        self.local.env['HOME'] = str(self.home)

    def swap(self, folder, name):
        make = lambda p: File(p.parent, p.relative_to(self.state), p.stat())
        with self.a.open('rb') as f:
            digest = contents(f.fileno()), xattrs(f.fileno())
        return attempt(self.root, folder, name, make(self.a), make(self.b), digest)

    def snapshot(self):
        return process_snapshot(self.local, self.state)

    def test_keeps_writes_from_old_inode_during_swap(self):
        with subprocess.Popen([sys.executable, '-c', 'import sys; '
                'f=open(sys.argv[1], "ab"); print("open", flush=True); '
                'input(); f.write(b"writer"); f.flush(); print("written", flush=True); input()', self.b],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=self.local.env) as writer:
            try:
                self.assertEqual(writer.stdout.readline().strip(), 'open')
                before = self.b.stat().st_ino
                with staging(self.root) as folder:
                    record = self.swap(folder, 'one')
                    writer.stdin.write('\n'); writer.stdin.flush()
                    self.assertEqual(writer.stdout.readline().strip(), 'written')
                    ps = self.snapshot()
                    self.assertIn((self.b.stat().st_dev, before), ps.inodes)
                    self.assertFalse(settle(self.root, folder, 'one', record, ps, True))
                self.assertEqual(self.b.stat().st_ino, before)
                self.assertEqual(self.b.read_bytes(), self.data + b'writer')
            finally:
                if writer.poll() is None:
                    writer.terminate()

    def test_replaced_target_does_not_destroy_either_copy(self):
        with staging(self.root) as folder:
            record = self.swap(folder, 'replacement')
            replacement = self.b.with_suffix('.new')
            replacement.write_bytes(b'new')
            replacement.replace(self.b)
            self.assertEqual(len(recover(self.root, self.state, self.snapshot(), True)), 1)
        self.assertEqual(self.b.read_bytes(), b'new')
        self.assertEqual((self.state / STAGE / 'replacement').read_bytes(), self.data)

    def test_crash_after_swap_recovers_original_inode(self):
        before = self.b.stat().st_ino
        code = '''import os, signal, sys
from pathlib import Path
from conductor_orca.disk_gc import directory_at
from conductor_orca.disk_gc_dedupe import File, attempt, contents, staging, xattrs
state, a, b = map(Path, sys.argv[1:])
file = lambda p: File(p.parent, p.relative_to(state), p.stat())
with directory_at(state) as root, staging(root) as stage, a.open('rb') as h:
    attempt(root, stage, 'crash', file(a), file(b), (contents(h.fileno()), xattrs(h.fileno())))
    os.kill(os.getpid(), signal.SIGKILL)
'''
        run = subprocess.run([sys.executable, '-c', code, self.state, self.a, self.b], env=self.local.env,
                             capture_output=True, timeout=15)
        self.assertEqual(run.returncode, -signal.SIGKILL, run.stderr)
        self.assertNotEqual(self.b.stat().st_ino, before)
        self.assertFalse(recover(self.root, self.state, self.snapshot(), True))
        self.assertEqual((self.b.stat().st_ino, self.b.read_bytes()), (before, self.data))
        self.assertFalse(list((self.state / STAGE).iterdir()))

    def test_different_xattrs_or_acl_are_skipped_and_equal_metadata_preserved(self):
        check = lambda units: (self.snapshot(), units)
        run = lambda: dedupe(self.root, self.state, (self.a.parent, self.b.parent), check, time.monotonic() + 20)
        xattr = lambda p, value: subprocess.run(['/usr/bin/xattr', '-w', 'fixture.attr', value, p], check=True)
        xattr(self.a, 'source')
        xattr(self.b, 'different')
        self.b.chmod(0o600)
        self.assertEqual(run()[0], 0)
        xattr(self.b, 'source')
        for path in (self.a, self.b):
            subprocess.run(['/bin/chmod', '+a', 'everyone deny delete', path], check=True)
        try:
            self.assertEqual(run()[0], 0)
        finally:
            for path in (self.a, self.b):
                subprocess.run(['/bin/chmod', '-N', path], check=True)
        old_mtime = self.b.stat().st_mtime_ns
        self.assertEqual(run()[0], 1)
        self.assertEqual((stat.S_IMODE(self.b.stat().st_mode), self.b.stat().st_mtime_ns), (0o600, old_mtime))
        value = subprocess.check_output(['/usr/bin/xattr', '-p', 'fixture.attr', self.b]).strip()
        self.assertEqual(value, b'source')
