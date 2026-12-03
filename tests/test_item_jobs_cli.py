import json
from pathlib import Path
import subprocess
import sys
import unittest

from tests.fakes import commit_as, sh
from tests.test_jobs_cli import PROFILE_NAMES, SELECTOR, JobFixture, job_fixture_directory
from tests.test_o2_cli import ROOT


class ItemJobTest(unittest.TestCase):
    def setUp(self):
        temp = job_fixture_directory()
        self.addCleanup(temp.cleanup)
        self.f = JobFixture(Path(temp.name).resolve())
        self.a, self.b, self.foreign = PROFILE_NAMES
        self.first, self.second = "134", "133"
        self.local = self.f.worktrees[self.a]
        sh(["git", "remote", "remove", "origin"], self.local)
        self.items, self.targets = self.f.items, self.f.targets
        self.document = self.f.document
        grant = self.document["jobs"][self.first]["grants"][self.a]
        del grant["origin"]
        grant["local_only"] = True
        self.write()

    def write(self):
        self.f.write_jobs()

    def args(self, item=None, bot=None, sender=None, *, grant=None):
        grant = grant or self.document["jobs"][self.first]["grants"][self.a]
        return ("--job", item or self.first, "--bot", bot or grant["bot"], "--sender", sender or grant["sender"])

    def guard(self, *flags, profile=None, path=None, **claims):
        return self.f.run("alias-guard", profile or self.a, path or self.local, *self.args(**claims), *flags)

    def pick(self, **claims):
        return self.f.run("pick", self.a, "implement", "--json", "--worktree", self.local, *self.args(**claims))

    def check(self, run, exit_code):
        self.assertEqual(run.returncode, exit_code, run.stdout + run.stderr)
        return json.loads(run.stdout or run.stderr)

    def test_local_only_and_separately_granted_remote_item_use_same_author(self):
        self.check(self.f.run("policy-check", "--json"), 0)
        self.check(self.guard(), 0)
        picked = self.check(self.pick(), 0)
        self.assertEqual([row["selector"] for row in picked["considered"]], [SELECTOR])
        for key in ("push_allowed", "deploy_allowed", "launch_ready"):
            self.assertIs(picked[key], False)
        second = self.document["jobs"][self.second]["grants"][self.b]
        self.check(self.guard(profile=self.b, path=self.f.worktrees[self.b], item=self.second, grant=second), 0)
        self.assertEqual(sh(["git", "remote"], self.local), "")
        self.assertEqual(sh(["git", "remote", "get-url", "origin"], self.f.worktrees[self.b]), second["origin"])

    def test_local_only_never_allows_push_or_unexpected_remote(self):
        refused = self.check(self.guard("--pre-push"), 2)
        self.assertIn("local-only", refused.get("error", ""))
        sh(["git", "remote", "add", "surprise", "git@synthetic-0:invented/another.git"], self.local)
        self.assertIn("zero remotes", self.check(self.guard(), 2)["error"])
        self.assertIn("zero remotes", self.check(self.pick(), 2)["error"])

    def test_local_only_unborn_has_zero_authors_but_existing_history_is_checked(self):
        sh(["git", "update-ref", "-d", "refs/heads/main"], self.local)
        sh(["git", "update-ref", "-d", "refs/heads/synthetic-job"], self.local)
        checked = self.check(self.guard(), 0)
        self.assertEqual(checked["checks"]["commit_authors"]["commits"], 0)
        commit_as(self.local, "foreign@example.invalid")
        refused = self.check(self.guard(), 2)
        self.assertEqual(refused["violations"][0]["check"], "commit_author")

    def test_wrong_claims_and_noncanonical_target_refuse(self):
        symlink = self.f.root / "alias"
        symlink.symlink_to(self.local)
        for claims in ({"item": self.second}, {"bot": "wrong-bot"},
                       {"sender": "orca_session_id:wrong-chat"}, {"profile": self.b},
                       {"path": self.f.worktrees[self.b]}, {"path": symlink}):
            with self.subTest(claims=claims):
                self.assertIn("does not match" if "path" in claims else "no matching item",
                              self.check(self.guard(**claims), 2)["error"])

    def test_runtime_must_match_registered_worktree_and_authoritative_item(self):
        grant = self.document["jobs"][self.first]["grants"][self.a]
        target = self.targets[grant["orca_worktree"]]
        item = self.items[self.document["jobs"][self.first]["item_ref"]["uid"]]
        for row, key, value in ((target, "id", "wrong"), (target, "repoId", "wrong"),
                                (target, "path", str(self.f.worktrees[self.b])),
                                (item, "number", 999), (item, "chat", {"id": "wrong"}),
                                (item, "owner", {"botId": "wrong", "name": grant["bot"]})):
            with self.subTest(key=key):
                previous, row[key] = row[key], value
                self.write()
                self.assertIn("Orca", self.check(self.guard(), 2)["error"])
                self.assertIn("Orca", self.check(self.pick(), 2)["error"])
                row[key] = previous

    def test_author_slot_does_not_widen_task_or_other_authority(self):
        slot = self.document["author_slots"]["shared"]
        slot["profiles"].append(self.foreign)
        self.write()
        self.check(self.f.run("policy-check", "--json"), 2)
        slot["profiles"].remove(self.foreign)
        slot["profiles"].remove(self.a)
        self.write()
        self.check(self.f.run("policy-check", "--json"), 2)
        slot["profiles"].append(self.a)
        job = self.document["jobs"][self.first]
        job["grants"][self.b] = self.document["jobs"][self.second]["grants"][self.b]
        self.write()
        self.check(self.f.run("policy-check", "--json"), 2)
        del job["grants"][self.b]
        job["grants"][self.a]["deploy_allowed"] = True
        self.write()
        self.check(self.f.run("policy-check", "--json"), 2)

    def test_remote_origin_remains_exact(self):
        grant = self.document["jobs"][self.second]["grants"][self.b]
        sh(["git", "remote", "set-url", "origin", "git@synthetic-1:invented/other.git"], self.f.worktrees[self.b])
        result = self.guard(profile=self.b, path=self.f.worktrees[self.b], item=self.second, grant=grant)
        self.assertIn("origin does not match", self.check(result, 2)["error"])

    def test_history_rejects_foreign_committers_for_both_repository_modes(self):
        for item, name in ((self.first, self.a), (self.second, self.b)):
            with self.subTest(item=item):
                grant = self.document["jobs"][item]["grants"][name]
                wt = self.f.worktrees[name]
                sh(["git", "commit", "-q", "--allow-empty", "-m", "invented committer case"], wt,
                   env={"GIT_COMMITTER_EMAIL": "other@example.invalid"})
                receipt = self.check(self.guard(profile=name, path=wt, item=item, grant=grant), 2)
                self.assertIn("commit_committer", {row["check"] for row in receipt["violations"]})

    def test_local_only_refuses_legacy_remote_descriptors(self):
        directory = self.local / ".git" / "remotes"
        directory.mkdir()
        (directory / "invented").write_text("URL: git@synthetic-0:invented/project.git\n")
        self.assertEqual(sh(["git", "remote"], self.local), "")
        self.assertIn("zero remotes", self.check(self.guard(), 2)["error"])

    def test_policy_rejects_a_second_item_on_the_same_worktree(self):
        first = self.document["jobs"][self.first]
        self.document["jobs"]["136"] = dict(first, item_ref=dict(
            first["item_ref"], uid="c0000000-0000-4000-8000-000000000136"))
        self.write()
        self.check(self.f.run("policy-check", "--json"), 2)

    def test_v2_rejects_legacy_unbound_numeric_item(self):
        self.document["jobs"][self.first] = self.f.legacy_job
        self.write()
        self.check(self.f.run("policy-check", "--json"), 2)

    def test_job_picker_requires_measured_quota(self):
        self.f.fixture["quota"] = {"reports": [{"provider": "openai-codex", "metadata": {"allowed": True}}]}
        self.write()
        self.assertIn("quota", self.check(self.pick(), 2)["error"])

    def test_fixture_digest_and_unsupported_runtime_refuse(self):
        self.check(self.guard(), 0)
        self.document["metadata_fixture"]["sha256"] = "0" * 64
        self.f.write("jobs.json", self.document)
        self.assertIn("digest", self.check(self.guard(), 2)["error"])
        self.assertIn("digest", self.check(self.pick(), 2)["error"])
        del self.document["metadata_fixture"]
        self.document["orca_runtime"] = {"executable": "/invented-wrapper", "sha256": "0" * 64}
        self.f.write("jobs.json", self.document)
        self.assertIn("runtime chain unavailable", self.check(self.guard(), 2)["error"])
        self.assertIn("runtime chain unavailable", self.check(self.pick(), 2)["error"])
        args = (*self.args(), "--policy", self.f.policy, "--worktree", self.local, "--dry-run")
        self.assertEqual(self.check(self.f.run("native-codex-job", self.a, *args), 2)["metadata_gate"],
                         "trusted_orca_runtime_unavailable")

    def test_policy_rejects_duplicate_json_and_overlapping_authority(self):
        self.document["coordinator_root"] = str(self.f.root)
        self.write()
        errors = self.check(self.f.run("policy-check", "--json"), 2)["errors"]
        self.assertIn("overlaps coordinator authority", errors[0]["message"])
        self.document["coordinator_root"] = str(self.f.policy)
        document = json.dumps(self.document)
        (self.f.policy / "jobs.json").write_text('{"schema_version":2,' + document[1:])
        self.assertIn("duplicate", self.check(self.f.run("policy-check", "--json"), 3)["error"])

    def test_picker_uses_all_pages_and_fixture_observations_only(self):
        for key in ("ORCA", "OMP", "CONDUCTOR"):
            self.f.env[key] = "/invented-not-executable"
        worker = {"provider": "openai-codex", "status": "running"}
        self.f.fixture["worker_pages"] = {
            "": {"workers": [worker], "nextCursor": "continued"},
            "continued": {"workers": [], "nextCursor": None},
        }
        self.write()
        picked = self.check(self.pick(), 0)
        self.assertEqual(picked["capacity"]["total"], 1)
        self.assertEqual(picked["verdict"], "compared")
        self.assertFalse(picked["authenticated"])
        self.f.fixture["worker_pages"]["continued"]["workers"] = [worker]
        self.write()
        self.assertIn("capacity", self.check(self.pick(), 3)["error"])
        del self.f.fixture["worker_pages"]["continued"]
        self.write()
        self.assertIn("pagination", self.check(self.pick(), 2)["error"])

    def test_normal_launch_has_no_input_file_socket_or_subprocess_activity(self):
        script = """
import argparse
import sys
from conductor_orca.native_job import main
# Warm argparse's lazy standard-library imports before watching command activity.
argparse.ArgumentParser()
class NoInput:
    def read(self, *args):
        raise AssertionError('stdin read on ordinary launch')
def audit(event, args):
    if event == 'open' or event.startswith(('subprocess.', 'socket.')):
        raise AssertionError(event)
sys.stdin = NoInput()
sys.addaudithook(audit)
raise SystemExit(main(['invented', '--policy', '/unused-policy', '--settings', '/unused-settings']))
"""
        run = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT, env=self.f.env, text=True,
                             capture_output=True, stdin=subprocess.DEVNULL, timeout=10)
        receipt = self.check(run, 2)
        self.assertEqual(receipt["launch_gate"], "authenticated_orca_request_unavailable")
        self.assertFalse(receipt["target_verified"])

    def test_native_dry_run_is_metadata_only_and_valid_flags_cannot_authenticate(self):
        args = (*self.args(), "--policy", self.f.policy, "--worktree", self.local,
                "--settings", self.f.root / "settings-do-not-read.json")
        for extra, target_compared in ((("--dry-run",), True), ((), False)):
            with self.subTest(extra=extra):
                command = [str(Path(ROOT) / "bin" / "native-codex-job"), self.a, *map(str, args), *extra]
                with subprocess.Popen(command, env=self.f.env, cwd=ROOT, text=True, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                    try:
                        # Leave stdin open and empty until the refusal arrives.
                        self.assertEqual(process.wait(timeout=10), 2)
                        receipt = json.load(process.stdout)
                    finally:
                        if process.poll() is None:
                            process.kill()
                self.assertEqual(receipt.get("launch_gate"), "authenticated_orca_request_unavailable")
                self.assertIs(receipt["target_compared"], target_compared)
                self.assertFalse(receipt["target_verified"])
                self.assertFalse(receipt["authenticated"])
                self.assertFalse(receipt["thread_verified"])
                self.assertFalse(receipt["turn_requested"])
