import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from conductor_orca.disk_gc import directory_at
from conductor_orca.disk_gc_sweep import inventory, retention, DEFAULT_CONFIG


@unittest.skipUnless(sys.platform == 'darwin', 'APFS clone test')
class PrivateSpaceTest(unittest.TestCase):
    def test_bulk_report_matches_strong_inventory_for_links_sparse_files_and_flags(self):
        with tempfile.TemporaryDirectory() as home, directory_at(home) as fd:
            path = Path(home) / 'unit'
            path.mkdir()
            (path / 'nested').mkdir()
            file = path / 'nested/tiếng Việt'
            file.write_bytes(os.urandom(33_000))
            (path / 'hard').hardlink_to(file)
            (path / 'symbolic').symlink_to('nested/tiếng Việt')
            os.mkfifo(path / 'pipe')
            sparse = path / 'sparse'
            with sparse.open('wb') as handle:
                handle.truncate(16 * 1024 * 1024)
            flagged = path / 'append-only'
            flagged.touch()
            os.chflags(flagged, stat.UF_APPEND)
            try:
                policy = retention(DEFAULT_CONFIG)
                report = inventory(path, fd, path.name, policy, set(), measure=True)
                strong = inventory(path, fd, path.name, policy, set(), measure=True, strong=True)
            finally:
                os.chflags(flagged, 0)
            self.assertEqual(report.fingerprint(), strong.fingerprint())
            self.assertEqual(report.private_size, strong.private_size)
            self.assertEqual(report.links, strong.links)
            self.assertEqual(report.unsafe, strong.unsafe)

    def test_clone_reduces_reported_private_size_without_changing_fingerprint(self):
        with tempfile.TemporaryDirectory() as home, directory_at(home) as fd:
            root = Path(home)
            path = root / 'unit'
            path.mkdir()
            source = path / 'one'
            source.write_bytes(os.urandom(2**20))
            independent = inventory(path, fd, path.name, retention(DEFAULT_CONFIG), set(), measure=True)
            clone = path / 'two'
            result = subprocess.run(['/bin/cp', '-c', source, clone], capture_output=True)
            if result.returncode:
                self.skipTest('clonefile unavailable on $TMPDIR')
            shared = inventory(path, fd, path.name, retention(DEFAULT_CONFIG), set(), measure=True)
            normal = inventory(path, fd, path.name, retention(DEFAULT_CONFIG), set())
            self.assertGreaterEqual(independent.private_size, 2**20)
            self.assertGreaterEqual(shared.size, 2**21)
            self.assertLess(shared.private_size, independent.private_size)
            self.assertEqual(shared.fingerprint(), normal.fingerprint())
