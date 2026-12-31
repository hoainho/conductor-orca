from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from conductor_orca import disk_gc_dedupe as gc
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

    @contextmanager
    def writer(self, path):
        with subprocess.Popen([sys.executable, '-c', 'import sys; '
                'f=open(sys.argv[1], "ab"); print("open", flush=True); '
                'input(); f.write(b"writer"); f.flush(); print("written", flush=True); input()', path],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=self.local.env) as writer:
            try:
                self.assertEqual(writer.stdout.readline().strip(), 'open')
                def append():
                    writer.stdin.write('\n')
                    writer.stdin.flush()
                    self.assertEqual(writer.stdout.readline().strip(), 'written')
                yield append
            finally:
                writer.terminate()

    def run_dedupe(self, observe=None, deadline=None):
        return dedupe(self.root, self.state, (self.a.parent, self.b.parent),
                      observe or (lambda units: (self.snapshot(), units)),
                      deadline if deadline is not None else time.monotonic() + 60)

    def test_sqlite_and_both_wal_headers_are_never_swapped(self):
        for header in (b'SQLite format 3\0', b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83'):
            with self.subTest(header=header):
                data = header + self.data[len(header):]
                for path in (self.a, self.b):
                    path.write_bytes(data)
                before = [p.stat().st_ino for p in (self.a, self.b)]
                self.assertEqual(self.run_dedupe()[0], 0)
                self.assertEqual([p.stat().st_ino for p in (self.a, self.b)], before)
                self.assertEqual([p.read_bytes() for p in (self.a, self.b)], [data, data])

    def test_collected_batch_is_swapped_at_deadline(self):
        class Clock:
            expired = False
            def monotonic(self):
                return int(self.expired)

        clock = Clock()
        find_pairs = gc.pairs
        def expire_after_pair(*args):
            yield next(find_pairs(*args))
            clock.expired = True

        with patch.object(gc, 'time', clock), patch.object(gc, 'pairs', expire_after_pair):
            self.assertEqual(self.run_dedupe(deadline=1)[0], 1)

    def test_same_time_write_to_old_inode_is_restored(self):
        for mode in ('settle', 'recover'):
            with self.subTest(mode=mode), staging(self.root) as folder:
                name = 'changed-' + mode
                self.b.unlink()
                self.b.write_bytes(self.data)
                info = self.b.stat()
                with self.b.open('r+b') as old:
                    record = self.swap(folder, name)
                    os.pwrite(old.fileno(), b'USER', 5000)
                    os.utime(old.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
                if mode == 'settle':
                    self.assertFalse(settle(self.root, folder, name, record, self.snapshot()))
                else:
                    self.assertTrue(recover(self.root, self.state, self.snapshot(), True))
                self.assertEqual(self.b.read_bytes()[5000:5004], b'USER')
                self.assertFalse(recover(self.root, self.state, self.snapshot(), True))

    def test_partly_changed_clone_sibling_is_not_replaced(self):
        for i in range(64):
            edited = self.b.with_suffix(f'.edited{i}')
            subprocess.run(['/bin/cp', '-c', self.b, edited], check=True)
            order = os.listdir(self.b.parent)
            if order.index(self.b.name) < order.index(edited.name):
                break
            edited.unlink()
        else:
            self.fail('no name listed after the unchanged clone')
        with edited.open('r+b') as f:
            f.seek(100_000)
            f.write(b'USER WORK')
        expected = edited.read_bytes()
        with edited.open('rb') as x, self.b.open('rb') as y:
            self.assertEqual(gc.physical(x.fileno(), len(expected)), gc.physical(y.fileno(), len(expected)))
        for i in range(2):
            subprocess.run(['/bin/cp', '-c', self.a, self.a.with_suffix(f'.clone{i}')], check=True)
        self.run_dedupe()
        self.assertEqual(edited.read_bytes(), expected)

    def test_file_open_before_first_lsof_is_never_swapped(self):
        before = [p.stat().st_ino for p in (self.a, self.b)]
        with self.writer(self.b) as append, self.writer(self.a):
            with patch.object(gc, 'attempt', wraps=gc.attempt) as swap:
                self.assertEqual(self.run_dedupe()[0], 0)
            swap.assert_not_called()
            append()
        self.assertEqual([p.stat().st_ino for p in (self.a, self.b)], before)
        self.assertEqual(self.b.read_bytes(), self.data + b'writer')

    def test_open_seen_only_by_second_lsof(self):
        real, writers = gc.attempt, []
        with ExitStack() as stack:
            def late(*args):
                if not writers:
                    writers.extend(stack.enter_context(self.writer(p)) for p in (self.a, self.b))
                return real(*args)
            with patch.object(gc, 'attempt', side_effect=late):
                self.run_dedupe()
            self.assertEqual(len(writers), 2)
            for append in writers:
                append()
            for path in (self.a, self.b):
                self.assertEqual(path.read_bytes(), self.data + b'writer')

    def test_hardlinked_flagged_or_company_files_are_left_alone(self):
        for kind in ('link', 'flag', 'company'):
            with self.subTest(kind=kind):
                extra = self.b.with_suffix('.link') if kind == 'link' else self.b.with_name('playpark-notes')
                if kind == 'link':
                    os.link(self.b, extra)
                elif kind == 'flag':
                    os.chflags(self.b, stat.UF_NODUMP)
                else:
                    extra.touch()
                before = [p.stat().st_ino for p in (self.a, self.b)]
                try:
                    self.assertEqual(self.run_dedupe()[0], 0)
                    self.assertEqual([p.stat().st_ino for p in (self.a, self.b)], before)
                finally:
                    os.chflags(self.b, 0)
                    extra.unlink(missing_ok=True)

    def test_unit_that_became_busy_is_not_swapped(self):
        with patch.object(gc, 'attempt', wraps=gc.attempt) as swap:
            self.run_dedupe(observe=lambda _: (self.snapshot(), {self.a.parent}))
        swap.assert_not_called()

    def test_two_writes_are_recovered_without_overwriting_either_public_file(self):
        with self.writer(self.b) as old, staging(self.root) as folder:
            self.swap(folder, 'both')
            old()
            with self.b.open('ab') as f:
                f.write(b'NEW PUBLIC')
            self.assertTrue(recover(self.root, self.state, self.snapshot(), True))
            self.assertEqual((self.state / STAGE / 'both').read_bytes(), self.data + b'writer')
        existing = self.b.with_name(self.b.name + '.sweep-conflict-both')
        existing.write_bytes(b'leave this alone')
        conflicts = set()
        self.assertFalse(recover(self.root, self.state, self.snapshot(), True, conflicts=conflicts))
        [saved] = (self.state / path for path in conflicts)
        self.assertEqual(saved.parent, self.b.parent)
        self.assertTrue(saved.name.startswith(self.b.name + '.sweep-conflict-'))
        self.assertEqual(saved.read_bytes(), self.data + b'writer')
        self.assertEqual(self.b.read_bytes(), self.data + b'NEW PUBLIC')
        self.assertEqual(existing.read_bytes(), b'leave this alone')
        self.assertFalse(list((self.state / STAGE).iterdir()))

    def test_missing_slot_keeps_dirty_copy_without_pending_journal(self):
        with self.writer(self.b) as old, staging(self.root) as folder:
            self.swap(folder, 'removed')
            old()
            self.b.unlink()
            self.b.parent.rmdir()
            self.assertTrue(recover(self.root, self.state, self.snapshot(), True))
        conflicts = set()
        self.assertFalse(recover(self.root, self.state, self.snapshot(), True, conflicts=conflicts))
        [saved] = (self.state / path for path in conflicts)
        self.assertEqual(saved.parent, self.state / STAGE)
        self.assertEqual(saved.read_bytes(), self.data + b'writer')
        self.assertFalse(recover(self.root, self.state, self.snapshot(), True))
        self.assertFalse(self.b.parent.exists())
        self.assertEqual(list((self.state / STAGE).iterdir()), [saved])

    def test_target_in_use_is_not_swapped_back(self):
        with self.writer(self.b) as old, staging(self.root) as folder:
            self.swap(folder, 'use')
            ino = self.b.stat().st_ino
            with self.writer(self.b) as new:
                self.assertTrue(recover(self.root, self.state, self.snapshot(), True))
                self.assertEqual(self.b.stat().st_ino, ino)
                new()
                old()
                self.assertEqual(self.b.read_bytes(), self.data + b'writer')

    def test_crash_at_exchange_leaves_a_recoverable_journal(self):
        class Crashed(BaseException):
            pass

        swap = gc.exchange
        def crash(*args):
            swap(*args)
            raise Crashed

        with staging(self.root) as folder, patch.object(gc, 'exchange', side_effect=crash):
            with self.assertRaises(Crashed):
                self.swap(folder, 'crash-at-exchange')
        self.assertTrue((self.state / STAGE / 'crash-at-exchange.json').is_file())
        self.assertFalse(recover(self.root, self.state, self.snapshot(), True))
        self.assertEqual(self.b.read_bytes(), self.data)
        self.assertFalse(list((self.state / STAGE).iterdir()))

    def test_journal_naming_a_file_outside_a_slot_is_refused(self):
        with staging(self.root) as folder:
            self.swap(folder, 'scope')
        path = self.state / STAGE / 'scope.json'
        record = json.loads(path.read_text())
        record['path'] = 'keep.tsv'
        path.write_text(json.dumps(record))
        self.assertTrue(recover(self.root, self.state, self.snapshot(), True))
        self.assertTrue((self.state / STAGE / 'scope').exists())
        self.assertFalse((self.state / 'keep.tsv').exists())

    def test_keeps_writes_from_old_inode_during_swap(self):
        with self.writer(self.b) as append, staging(self.root) as folder:
            before = self.b.stat().st_ino
            record = self.swap(folder, 'one')
            append()
            ps = self.snapshot()
            self.assertIn((self.b.stat().st_dev, before), ps.inodes)
            self.assertFalse(settle(self.root, folder, 'one', record, ps))
            self.assertIsNotNone(gc.present(folder, 'one'), 'rollback must wait for fresh lsof')
            self.assertEqual(self.b.stat().st_ino, before)
            self.assertEqual(self.b.read_bytes(), self.data + b'writer')
            self.assertFalse(recover(self.root, self.state, self.snapshot(), True))

    def test_recovery_preserves_later_public_writes_and_clears_journals(self):
        for action in ('append', 'delete', 'replace', 'chmod', 'rename', 'delete-slot'):
            with self.subTest(action=action):
                self.b.parent.mkdir(parents=True, exist_ok=True)
                self.b.write_bytes(self.data)
                with staging(self.root) as folder:
                    self.swap(folder, 'later')
                if action == 'append':
                    with self.b.open('ab') as handle:
                        handle.write(b'new')
                    expected = self.data + b'new'
                elif action == 'delete':
                    self.b.unlink()
                    expected = None
                elif action == 'replace':
                    replacement = self.b.with_suffix('.new')
                    replacement.write_bytes(b'new')
                    replacement.replace(self.b)
                    expected = b'new'
                elif action == 'chmod':
                    self.b.chmod(0o600)
                    expected = self.data
                elif action == 'rename':
                    self.b.rename(self.b.with_suffix('.renamed'))
                    expected = None
                else:
                    self.b.unlink()
                    self.b.with_suffix('.renamed').unlink()
                    self.b.parent.rmdir()
                    expected = None
                self.assertFalse(recover(self.root, self.state, self.snapshot(), True))
                self.assertEqual(self.b.read_bytes() if self.b.exists() else None, expected)
                if action == 'chmod':
                    self.assertEqual(stat.S_IMODE(self.b.stat().st_mode), 0o600)
                if action == 'rename':
                    self.assertEqual(self.b.with_suffix('.renamed').read_bytes(), self.data)
                self.assertFalse(list((self.state / STAGE).iterdir()))

    def test_late_open_after_lsof_is_safe_in_settle_and_recover(self):
        for mode in ('settle', 'recover'):
            with self.subTest(mode=mode):
                self.b.unlink()
                self.b.write_bytes(self.data)
                with staging(self.root) as folder:
                    record = self.swap(folder, 'late')
                    snapshot = self.snapshot()
                    with self.writer(self.b) as append:
                        if mode == 'settle':
                            self.assertTrue(settle(self.root, folder, 'late', record, snapshot))
                        else:
                            self.assertFalse(recover(self.root, self.state, snapshot, True))
                        append()
                        self.assertEqual(self.b.read_bytes(), self.data + b'writer')
                    self.assertFalse(recover(self.root, self.state, self.snapshot(), True))

    def test_rollback_keeps_writes_from_clone_opened_after_lsof(self):
        with self.writer(self.b) as old, staging(self.root) as folder:
            self.swap(folder, 'rollback')
            snapshot = self.snapshot()
            with self.writer(self.b) as new:
                self.assertTrue(recover(self.root, self.state, snapshot, True))
                new()
                old()
                self.assertEqual(self.b.read_bytes(), self.data + b'writer')
                self.assertEqual((self.state / STAGE / 'rollback').read_bytes(), self.data + b'writer')
                self.assertTrue(recover(self.root, self.state, self.snapshot(), True))

    def test_atomic_save_immediately_before_exchange_restores_new_file(self):
        exchange = gc.exchange
        replacement = self.b.with_suffix('.new')
        replacement.write_bytes(b'worker saved here')
        def save_then_exchange(*args):
            replacement.replace(self.b)
            exchange(*args)
        with staging(self.root) as folder:
            with patch.object(gc, 'exchange', side_effect=save_then_exchange):
                self.swap(folder, 'save')
        self.assertNotEqual(self.b.read_bytes(), b'worker saved here')
        self.assertTrue(recover(self.root, self.state, self.snapshot(), True))
        self.assertEqual(self.b.read_bytes(), b'worker saved here')
        self.assertFalse(recover(self.root, self.state, self.snapshot(), True))

    def test_recovery_ignores_recorded_device_number(self):
        with staging(self.root) as folder:
            self.swap(folder, 'reboot')
        path = self.state / STAGE / 'reboot.json'
        record = json.loads(path.read_text())
        for key in ('original', 'clone'):
            record[key][0] += 1
        path.write_text(json.dumps(record))
        self.assertFalse(recover(self.root, self.state, self.snapshot(), True))
        self.assertEqual(self.b.read_bytes(), self.data)
        self.assertFalse(list((self.state / STAGE).iterdir()))

    def test_merge_both_existing_physical_clone_groups(self):
        for path in (self.a, self.b):
            subprocess.run(['/bin/cp', '-c', path, path.with_suffix('.clone')], check=True)
        run = lambda: dedupe(self.root, self.state, (self.a.parent, self.b.parent),
                             lambda units: (self.snapshot(), units), time.monotonic() + 60)
        self.assertEqual(run()[0], 2)
        files = [self.a, self.b, self.a.with_suffix('.clone'), self.b.with_suffix('.clone')]
        blocks = set()
        for path in files:
            with path.open('rb') as handle:
                self.assertEqual(handle.read(), self.data)
                blocks.add(gc.physical(handle.fileno(), len(self.data)))
        self.assertEqual(len(blocks), 1)
        self.assertEqual(run()[0], 0)

    def test_wrong_clone_is_rejected_before_journaling_or_swap(self):
        syscall = gc.syscall
        def corrupt(func, *args):
            syscall(func, *args)
            if func.__name__ == 'fclonefileat':
                _, parent, name, _ = args
                fd = os.open(name, os.O_WRONLY, dir_fd=parent)
                try:
                    os.write(fd, bytes([self.data[0] ^ 255]))
                finally:
                    os.close(fd)
        before = [p.stat().st_ino for p in (self.a, self.b)]
        with patch.object(gc, 'syscall', side_effect=corrupt):
            count, _ = dedupe(self.root, self.state, (self.a.parent, self.b.parent),
                              lambda units: (self.snapshot(), units), time.monotonic() + 60)
        self.assertEqual(count, 0)
        self.assertEqual([p.stat().st_ino for p in (self.a, self.b)], before)
        self.assertEqual([p.read_bytes() for p in (self.a, self.b)], [self.data, self.data])
        self.assertFalse(list((self.state / STAGE).iterdir()))

    def test_vanished_slot_does_not_hide_other_duplicate_pairs(self):
        stale = self.a.parent.parent.with_name('vanished') / 'scratch'
        stale.mkdir(parents=True)
        stale.rmdir()
        count, changed = dedupe(self.root, self.state, (stale, self.a.parent, self.b.parent),
                                lambda units: (self.snapshot(), units), time.monotonic() + 60)
        self.assertEqual(count, 1)
        self.assertEqual(changed, {self.a.parent, self.b.parent})
        self.assertEqual([p.read_bytes() for p in (self.a, self.b)], [self.data, self.data])

    def test_denied_batch_does_not_skip_later_idle_pairs(self):
        for path in (self.a, self.b):
            path.with_suffix('.other').write_bytes(self.data + b'x')
        observations = 0
        def observe(units):
            nonlocal observations
            observations += 1
            return self.snapshot(), units if observations > 1 else set()
        with patch.object(gc, 'BATCH', 1):
            count, _ = dedupe(self.root, self.state, (self.a.parent, self.b.parent),
                              observe, time.monotonic() + 60)
        self.assertEqual(count, 1)
        self.assertEqual(observations, 3)

    def test_crash_after_swap_keeps_verified_clone(self):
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
        self.assertNotEqual(self.b.stat().st_ino, before)
        self.assertEqual(self.b.read_bytes(), self.data)
        self.assertFalse(list((self.state / STAGE).iterdir()))

    def test_different_xattrs_or_acl_are_skipped_and_equal_metadata_preserved(self):
        check = lambda units: (self.snapshot(), units)
        run = lambda: dedupe(self.root, self.state, (self.a.parent, self.b.parent), check, time.monotonic() + 60)
        xattr = lambda p, value: subprocess.run(['/usr/bin/xattr', '-w', 'fixture.attr', value, p], check=True)
        xattr(self.a, 'source')
        xattr(self.b, 'different')
        self.b.chmod(0o600)
        self.assertEqual(run()[0], 0)
        xattr(self.b, 'source')
        for path in (self.a, self.b):
            subprocess.run(['/bin/chmod', '+a', 'everyone allow read', path], check=True)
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
