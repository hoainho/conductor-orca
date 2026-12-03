from dataclasses import replace
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from conductor_orca import job_paths
from conductor_orca.job_sandbox import sandbox_profile
from tests.test_jobs_cli import JobFixture, job_fixture_directory


class JobPathTest(unittest.TestCase):
    def setUp(self):
        temp = job_fixture_directory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.coordinator = self.root / "private"
        self.coordinator.mkdir(mode=0o700)
        self.worktree = self.root / "worktree"
        self.worktree.mkdir()

    def test_sandbox_accepts_existing_disjoint_scratch_and_rejects_missing_identity(self):
        with self.assertRaisesRegex(ValueError, "filesystem identity unavailable"):
            sandbox_profile(str(self.worktree), str(self.coordinator))
        (self.worktree / job_paths.SCRATCH).mkdir()
        profile = sandbox_profile(str(self.worktree), str(self.coordinator))
        self.assertIn(f'"{self.coordinator}" = "none"', profile)
        self.assertIn(f'"{self.worktree}" = "write"', profile)

    def test_identity_comparison_refuses_equivalent_spelling_and_scratch_overlap(self):
        scratch = self.worktree / job_paths.SCRATCH
        scratch.mkdir()
        coordinator = job_paths.coordinator_identity(str(self.coordinator))
        differently_spelled = replace(coordinator, path=str(self.coordinator).upper())
        self.assertTrue(job_paths.overlaps(coordinator, differently_spelled))
        original = job_paths.identify

        def compare(path, **options):
            return differently_spelled if path == str(scratch) else original(path, **options)

        with patch.object(job_paths, "identify", side_effect=compare):
            with self.assertRaisesRegex(ValueError, "scratch must stay"):
                sandbox_profile(str(self.worktree), str(self.coordinator))

    def test_protected_aliases_are_compared_by_identity(self):
        system_temp = job_paths.identify("/tmp", aliases=True)
        with self.assertRaisesRegex(ValueError, "protected temporary"):
            job_paths.check_outside_temp(replace(system_temp, path=system_temp.path.upper()))
        with self.assertRaisesRegex(ValueError, "protected temporary"):
            sandbox_profile(system_temp.path, str(self.coordinator))

    def test_policy_uses_the_same_shared_temp_rule_as_the_sandbox(self):
        fixture = JobFixture(self.root, self.coordinator / "policy")
        protected = job_paths.identify("/tmp", aliases=True).path
        self.assertTrue(os.path.isdir(protected))
        grant = fixture.job["grants"][next(iter(fixture.job["grants"]))]
        grant.update(worktree=protected, orca_worktree=grant["orca_worktree"].split("::")[0] + "::" + protected)
        fixture.write_jobs()
        result = fixture.run("policy-check", "--json")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("protected temporary root", result.stdout)
