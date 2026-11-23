"""Guard: a test run must not change the real ~/.conductor (or ~/.orca, ~/.omp, ~/.claude). Runs last (zz)."""
import os
import unittest

import tests
from conductor_orca import health_scan as hs
from conductor_orca import health_sources as src


class RealHomeUntouched(unittest.TestCase):
    def test_default_paths_point_at_the_temp_home(self):
        self.assertNotEqual(tests.TEST_HOME, tests.REAL_HOME)
        self.assertTrue(hs.HealthCache().path.startswith(tests.TEST_HOME))
        self.assertTrue(src.judge_log_path().startswith(tests.TEST_HOME))
        self.assertTrue(os.path.expanduser("~").startswith(tests.TEST_HOME))

    def test_writes_under_the_real_state_directories_are_refused(self):
        probe = os.path.join(tests.REAL_HOME, ".conductor", "guard-probe-should-never-exist")
        with self.assertRaises(AssertionError):
            open(probe, "x")
        with self.assertRaises(AssertionError):
            os.remove(os.path.join(tests.REAL_HOME, ".conductor", "health-cache.json"))
        with self.assertRaises(AssertionError):
            open(os.path.join(tests.REAL_HOME, ".orca", "guard-probe"), "w")
        self.assertFalse(os.path.exists(probe))
        open(os.path.join(tests.TEST_HOME, "ok.txt"), "w").close()      # the temp home stays writable

    def test_real_conductor_files_are_unchanged(self):
        self.assertEqual(tests.INITIAL_CONDUCTOR, tests.conductor_snapshot())


if __name__ == "__main__":
    unittest.main()
