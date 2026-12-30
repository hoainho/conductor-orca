import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from conductor_orca.disk_gc import directory_at
from conductor_orca.disk_gc_sweep import inventory, retention, DEFAULT_CONFIG


@unittest.skipUnless(sys.platform == 'darwin', 'APFS clone test')
class PrivateSpaceTest(unittest.TestCase):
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
