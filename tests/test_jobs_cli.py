import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.fakes import make_repo, sh
from tests.test_o2_cli import FIXTURES, ROOT


ITEM = "134"
EMAIL = "canonical@example.invalid"
SELECTOR = "openai-codex/gpt-6.1-sol"
PROFILE_NAMES = ("company-a-one", "company-a-two", "company-b")


def job_fixture_directory():
    return tempfile.TemporaryDirectory(prefix="conductor-job-test-", dir=pwd.getpwuid(os.getuid()).pw_dir)


class JobFixture:
    def __init__(self, root, policy_root=None):
        self.root = root
        self.policy = policy_root or root / "policy"
        shutil.copytree(Path(FIXTURES) / "policy", self.policy)
        self.policy.chmod(0o700)
        self.aliases = self.read("aliases.json")
        self.profiles = {}
        self.worktrees = {}
        self.grants = {}
        self.items, self.targets = {}, {}
        self.numbers = dict(zip(PROFILE_NAMES, ("134", "133", "132")))
        author = {"name": "T", "email": EMAIL}
        self.document = {"schema_version": 2, "coordinator_root": str(self.policy),
                         "author_slots": {"shared": {"company": "company-a", "profiles": list(PROFILE_NAMES[:2]),
                                                      "git_author": author}}, "jobs": {}}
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
            number = self.numbers[name]
            uid = "c0000000-0000-4000-8000-%012d" % int(number)
            bot_id = "b0000000-0000-4000-8000-%012d" % int(number)
            chat_id = "d0000000-0000-4000-8000-%012d" % int(number)
            self.grants[name] = {
                "bot": bot, "sender": "orca_session_id:" + chat_id, "repo": name, "origin": remote,
                "worktree": str(wt), "orca_worktree": "id:" + repo_id + "::" + str(wt),
                "git_dir": str(wt / ".git"), "git_common_dir": str(wt / ".git"),
            }
            self.items[uid] = {"uid": uid, "number": int(number), "owner": {"botId": bot_id, "name": bot},
                               "chat": {"id": chat_id}}
            self.bind_target(self.grants[name])
            if i < 2:
                self.document["jobs"][number] = {"author_slot": "shared", "selector": SELECTOR,
                    "item_ref": {"uid": uid, "bot_id": bot_id, "chat_id": chat_id},
                    "grants": {name: self.grants[name]}}
        self.write("aliases.json", self.aliases)
        self.job = self.document["jobs"][ITEM]
        self.legacy_job = {"git_author": author, "selector": SELECTOR,
                           "grants": {name: dict(self.grants[name]) for name in PROFILE_NAMES[:2]}}
        self.runtime = self.policy / "pinned-orca"
        self.runtime_data = self.policy / "invented-orca-response.json"
        self.runtime.write_text(f"#!{sys.executable}\nimport json, pathlib, sys\n"
            f"data=json.loads(pathlib.Path({str(self.runtime_data)!r}).read_text())\n"
            "args=sys.argv[1:]\n"
            "if args[:3] == ['bot','item','show'] and args[4:] == ['--environment','local','--json']:\n"
            "    reply={'item':data['items'][args[3]]}\n"
            "elif args[:5] == ['worktree','show','--environment','local','--worktree'] and args[6:] == ['--json']:\n"
            "    reply={'worktree':data['targets'][args[5]]}\n"
            "elif args[:2] == ['orchestration','worker-list'] and args[-1] == '--json':\n"
            "    reply={'workers':[]}\n"
            "else: sys.exit(1)\n"
            "print(json.dumps({'ok':True,'result':reply}))\n")
        self.runtime.chmod(0o700)
        self.document["orca_runtime"] = {"executable": str(self.runtime),
                                         "sha256": hashlib.sha256(self.runtime.read_bytes()).hexdigest()}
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
        self.write("jobs.json", self.document)
        self.runtime_data.write_text(json.dumps({"items": self.items, "targets": self.targets}))

    def bind_target(self, grant):
        target = grant["orca_worktree"]
        self.targets[target] = {"id": target[3:], "repoId": target[3:].split("::", 1)[0],
                                "path": grant["worktree"], "environment": {"id": "local"}, "isBare": False}

    def args(self, name, *, item=None, sender=None, bot=None):
        grant = self.grants[name]
        return ("--job", item or self.numbers[name], "--sender", sender or grant["sender"],
                "--bot", bot or grant["bot"])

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
        temp = job_fixture_directory()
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
                self.f.document["author_slots"]["shared"]["profiles"] = [first, second, bad]
                self.f.write_jobs()
                errors = self.result(self.f.run("policy-check", "--json"), 2)["errors"]
                self.assertTrue(any("same-company" in e["message"] for e in errors))
                self.result(self.f.pick(), 2)
        self.f.document["author_slots"]["shared"]["profiles"] = [first, second]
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
        self.f.bind_target(grant)
        self.f.write_jobs()
        self.result(self.f.guard(name, linked), 0)
        self.result(self.f.pick(name, linked), 0)
        self.result(self.f.guard(name, source), 2)
