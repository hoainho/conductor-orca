import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from tests.fakes import make_repo, sh
from tests.test_o2_cli import FIXTURES, ROOT


ITEM = "synthetic-135"
EMAIL = "canonical@example.invalid"
SENDER = "orca_session_id:synthetic-coordinator"
SELECTOR = "openai-codex/gpt-6.1-sol"
PROFILE_NAMES = ("company-a-one", "company-a-two", "company-b")


class JobFixture:
    def __init__(self, root):
        self.root = root
        self.policy = root / "policy"
        shutil.copytree(Path(FIXTURES) / "policy", self.policy)
        self.aliases = self.read("aliases.json")
        self.profiles = {}
        self.worktrees = {}
        self.grants = {}
        for i, name in enumerate(PROFILE_NAMES):
            company = "company-a" if i < 2 else "company-b"
            bot = "Invented Bot %d" % i
            repo_id = "synthetic-repo-%d" % i
            remote = "git@synthetic-%d:invented/project.git" % i
            wt = Path(make_repo(str(root), EMAIL, remote, name)).resolve()
            sh(["git", "switch", "-qc", "synthetic-job"], wt)
            sh(["git", "commit", "-q", "--allow-empty", "-m", "synthetic branch author"], wt)
            self.worktrees[name] = wt
            profile = {
                "schema_version": 1, "company": company, "bot": bot,
                "status": "active", "workspace_root": str(root),
                "nano_brain_tags": ["company:" + company],
                "providers_allowed": ["openai-codex"] if i < 2 else ["devin"],
                "roles_needed": ["implement"],
                "implement_job_required": i < 2,
                "repos": [{"name": name, "orca_repo": "id:" + repo_id,
                           "tests": {}, "nano_brain_workspace": "synthetic-" + name}],
            }
            self.profiles[name] = profile
            self.write("profiles/" + name + ".json", profile)
            self.aliases["profiles"][name] = {
                "bot": bot, "status": "active", "git_emails": [name + "@example.invalid"],
                "ssh_aliases": ["synthetic-%d" % i], "remote_prefixes": [],
                "gh_account": "synthetic-%d" % i,
            }
            self.grants[name] = {
                "bot": bot, "sender": SENDER, "repo": name, "origin": remote,
                "worktree": str(wt), "orca_worktree": "id:" + repo_id + "::" + str(wt),
                "git_dir": str(wt / ".git"), "git_common_dir": str(wt / ".git"),
            }
        self.write("aliases.json", self.aliases)
        self.job = {
            "git_author": {"name": "T", "email": EMAIL},
            "selector": SELECTOR,
            "grants": {name: self.grants[name] for name in PROFILE_NAMES[:2]},
        }
        self.write_jobs()
        fixture_bin = Path(FIXTURES) / "bin"
        self.env = dict(os.environ, POLICY_DIR=str(self.policy), ALIASES_JSON=str(self.policy / "aliases.json"),
                        GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM="1", OMP_CONFIG=str(Path(FIXTURES) / "omp.yml"),
                        CONDUCTOR=str(fixture_bin / "fake-conductor"), ORCA=str(fixture_bin / "fake-orca"),
                        OMP=str(fixture_bin / "fake-omp"), PYTHONDONTWRITEBYTECODE="1")

    def read(self, path):
        return json.loads((self.policy / path).read_text())

    def write(self, path, value):
        (self.policy / path).write_text(json.dumps(value))

    def write_jobs(self):
        self.write("jobs.json", {"schema_version": 1, "jobs": {ITEM: self.job}})

    def args(self, name, *, item=ITEM, sender=SENDER, bot=None):
        return ("--job", item, "--sender", sender, "--bot", bot or self.grants[name]["bot"])

    def run(self, command, *args):
        return subprocess.run([str(Path(ROOT) / "bin" / command), *map(str, args)], env=self.env,
                              cwd=ROOT, capture_output=True, text=True)

    def guard(self, name=PROFILE_NAMES[0], wt=None, **kwargs):
        return self.run("alias-guard", name, wt or self.worktrees[name], *self.args(name, **kwargs))

    def pick(self, name=PROFILE_NAMES[0], wt=None, **kwargs):
        return self.run("pick", name, "implement", "--json", "--worktree", wt or self.worktrees[name],
                        *self.args(name, **kwargs))


class JobCliTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.f = JobFixture(Path(temp.name).resolve())

    def result(self, run, code):
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return json.loads(run.stdout or run.stderr)

    def test_both_independently_granted_profiles_pass_and_pick_sole_native_route(self):
        self.assertEqual(self.result(self.f.run("policy-check", "--json"), 0)["verdict"], "pass")
        for name in PROFILE_NAMES[:2]:
            with self.subTest(profile=name):
                self.assertEqual(self.result(self.f.guard(name), 0)["verdict"], "pass")
                picked = self.result(self.f.pick(name), 0)
                self.assertEqual([row["selector"] for row in picked["considered"]], [SELECTOR])
                self.assertEqual(picked["launch"], "native-codex-stdio")

    def test_missing_or_wrong_grant_sender_bot_target_and_symlink_refuse(self):
        name = PROFILE_NAMES[0]
        symlink = self.f.root / "symlink"
        symlink.symlink_to(self.f.worktrees[name])
        for method in (self.f.guard, self.f.pick):
            for kwargs in (
                {"item": "other-item"}, {"sender": "wrong-sender"}, {"bot": "wrong-bot"},
                {"name": PROFILE_NAMES[2]}, {"wt": self.f.worktrees[PROFILE_NAMES[1]]},
                {"wt": symlink},
            ):
                with self.subTest(method=method.__name__, kwargs=kwargs):
                    self.result(method(**kwargs), 2)
        self.result(self.f.run("alias-guard", name, self.f.worktrees[name]), 2)
        self.result(self.f.run("pick", name, "implement", "--json"), 2)
        self.assertEqual(self.result(self.f.run("pick", "personal", "implement", "--json"), 0)["provider"],
                         "anthropic")

    def test_no_remote_or_git_identity_sharing_and_no_fallback(self):
        name = PROFILE_NAMES[0]
        wt = self.f.worktrees[name]
        # Remotes remain owned individually even though this task's author is shared.
        sh(["git", "remote", "add", "foreign", self.f.grants[PROFILE_NAMES[1]]["origin"]], wt)
        self.result(self.f.guard(), 2)
        self.result(self.f.pick(), 2)
        sh(["git", "remote", "remove", "foreign"], wt)
        self.f.env["GIT_AUTHOR_EMAIL"] = "foreign@example.invalid"
        self.result(self.f.guard(), 2)
        del self.f.env["GIT_AUTHOR_EMAIL"]
        self.f.env["CONDUCTOR"] = str(self.f.root / "unavailable")
        self.result(self.f.pick(), 2)

    def test_authority_rejects_foreign_or_unlisted_profile_and_disallowed_provider(self):
        first, second, third = PROFILE_NAMES
        self.f.profiles[third].update(implement_job_required=True, providers_allowed=["openai-codex"])
        self.f.write("profiles/" + third + ".json", self.f.profiles[third])
        for bad in (third, "absent"):
            with self.subTest(bad=bad):
                self.f.job["grants"] = {first: self.f.grants[first], bad: self.f.grants[third]}
                self.f.write_jobs()
                errors = self.result(self.f.run("policy-check", "--json"), 2)["errors"]
                if bad == third:
                    self.assertTrue(any("within one company" in e["message"] for e in errors))
                self.result(self.f.pick(), 2)
        self.f.job["grants"] = {n: self.f.grants[n] for n in (first, second)}
        self.f.job["selector"] = "devin/gpt-6.1-sol"
        self.f.write_jobs()
        self.result(self.f.run("policy-check", "--json"), 2)
        self.result(self.f.pick(), 2)

    def test_wrong_origin_and_wrong_git_dir_refuse(self):
        wt = self.f.worktrees[PROFILE_NAMES[0]]
        sh(["git", "remote", "set-url", "origin", "git@synthetic-0:invented/other.git"], wt)
        self.result(self.f.guard(), 2)
        sh(["git", "remote", "set-url", "origin", self.f.grants[PROFILE_NAMES[0]]["origin"]], wt)
        self.f.grants[PROFILE_NAMES[0]]["git_dir"] = str(self.f.root / "mismatched")
        self.f.write_jobs()
        self.result(self.f.pick(), 2)

    def test_existing_provider_block_or_quota_refuses_without_fallback(self):
        conductor = self.f.root / "blocked-conductor.py"
        conductor.write_text('print(\'{"blocked":[{"provider":"openai-codex"}],"running":[]}\')\n')
        old_conductor = self.f.env["CONDUCTOR"]
        self.f.env["CONDUCTOR"] = str(conductor)
        self.assertIn("blocked by conductor status", self.result(self.f.pick(), 2)["error"])
        self.f.env["CONDUCTOR"] = old_conductor
        omp = self.f.root / "quota"
        omp.write_text("#!/usr/bin/env python3\nimport sys\n"
                       "assert sys.argv[1:] == ['usage', '--json', '--provider', 'openai-codex', '--no-extensions', '--redact']\n"
                       """print('{"reports":[{"provider":"openai-codex","metadata":{"allowed":false}},{"provider":"anthropic","metadata":{"allowed":true}}]}')\n""")
        omp.chmod(0o700)
        self.f.env["OMP"] = str(omp)
        self.assertIn("quota is exhausted", self.result(self.f.pick(), 2)["error"])

    def test_wrong_author_name_and_author_slot_overlap_are_refused(self):
        self.f.env["GIT_AUTHOR_NAME"] = "Wrong Name"
        result = self.result(self.f.guard(), 2)
        self.assertFalse(result["checks"]["author_ident"]["ok"])
        del self.f.env["GIT_AUTHOR_NAME"]
        self.f.aliases["profiles"][PROFILE_NAMES[2]]["git_emails"] = [EMAIL.upper()]
        self.f.write("aliases.json", self.f.aliases)
        result = self.result(self.f.run("policy-check", "--json"), 2)
        self.assertIn("ordinary profile", result["errors"][0]["message"])

    def test_worktree_dotgit_and_policy_document_symlinks_refuse(self):
        wt = self.f.worktrees[PROFILE_NAMES[0]]
        (wt / ".git").rename(wt / ".real-git")
        (wt / ".git").symlink_to(self.f.worktrees[PROFILE_NAMES[1]] / ".git")
        self.result(self.f.guard(), 2)
        jobs = self.f.policy / "jobs.json"
        jobs.rename(self.f.root / "outside-jobs.json")
        jobs.symlink_to(self.f.root / "outside-jobs.json")
        result = self.result(self.f.run("policy-check", "--json"), 3)
        self.assertIn("not canonical", result["error"])

    def test_exact_linked_worktree_and_common_directory_are_supported(self):
        name = PROFILE_NAMES[0]
        source = self.f.worktrees[name]
        linked = self.f.root / "linked worktree"
        sh(["git", "worktree", "add", "-qb", "linked-job", str(linked)], source)
        grant = self.f.grants[name]
        grant.update(worktree=str(linked), git_dir=sh(["git", "rev-parse", "--absolute-git-dir"], linked),
                     orca_worktree=grant["orca_worktree"].split("::")[0] + "::" + str(linked))
        self.f.write_jobs()
        self.result(self.f.guard(name, linked), 0)
        self.result(self.f.pick(name, linked), 0)
        self.result(self.f.guard(name, source), 2)
