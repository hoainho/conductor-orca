import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from tests.fakes import commit_as, sh
from tests.test_jobs_cli import EMAIL, PROFILE_NAMES, SELECTOR, JobFixture
from tests.test_o2_cli import ROOT


class ItemJobTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.f = JobFixture(Path(temp.name).resolve())
        self.a, self.b, self.foreign = PROFILE_NAMES
        self.first, self.second = "134", "133"
        self.local = self.f.worktrees[self.a]
        sh(["git", "remote", "remove", "origin"], self.local)
        self.items, self.targets = {}, {}
        self.document = {"schema_version": 2, "author_slots": {"shared": {
            "company": "company-a", "profiles": [self.a, self.b],
            "git_author": {"name": "T", "email": EMAIL}
        }}, "jobs": {}}
        for number, name in ((self.first, self.a), (self.second, self.b)):
            uid = "c0000000-0000-4000-8000-%012d" % int(number)
            bot_id = "b0000000-0000-4000-8000-%012d" % int(number)
            chat_id = "d0000000-0000-4000-8000-%012d" % int(number)
            grant = dict(self.f.grants[name], sender="orca_session_id:" + chat_id)
            if name == self.a:
                del grant["origin"]
                grant["local_only"] = True
            self.document["jobs"][number] = {
                "author_slot": "shared", "selector": SELECTOR,
                "item_ref": {"uid": uid, "bot_id": bot_id, "chat_id": chat_id},
                "grants": {name: grant}
            }
            self.items[uid] = {"uid": uid, "number": int(number),
                               "owner": {"botId": bot_id, "name": grant["bot"]}, "chat": {"id": chat_id}}
            target = grant["orca_worktree"]
            self.targets[target] = {"id": target[3:], "repoId": target[3:].split("::", 1)[0],
                                    "path": grant["worktree"], "environment": {"id": "local"}, "isBare": False}
        runtime = self.f.root / "orca"
        runtime.write_text("#!/usr/bin/env python3\nimport json, os, sys\n"
                           "data=json.load(open(os.environ['SYNTHETIC_RUNTIME']))\n"
                           "args=sys.argv[1:]\n"
                           "if args[:3] == ['bot','item','show'] and args[4:] == ['--environment','local','--json']:\n"
                           "  reply={'item':data['items'][args[3]]}\n"
                           "elif args[:5] == ['worktree','show','--environment','local','--worktree'] and args[6:] == ['--json']:\n"
                           "  reply={'worktree':data['targets'][args[5]]}\n"
                           "else: sys.exit(1)\n"
                           "print(json.dumps({'ok':True,'result':reply}))\n")
        runtime.chmod(0o700)
        self.f.env["PATH"] = str(self.f.root) + ":" + self.f.env["PATH"]
        self.f.env["SYNTHETIC_RUNTIME"] = str(self.f.root / "runtime.json")
        self.write()

    def write(self):
        self.f.write("jobs.json", self.document)
        Path(self.f.env["SYNTHETIC_RUNTIME"]).write_text(json.dumps({"items": self.items, "targets": self.targets}))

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

    def test_native_dry_run_is_metadata_only_and_valid_flags_cannot_authenticate(self):
        args = (*self.args(), "--policy", self.f.policy, "--worktree", self.local,
                "--settings", self.f.root / "settings-do-not-read.json")
        for extra, target_verified in ((("--dry-run",), True), ((), False)):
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
                self.assertIs(receipt["target_verified"], target_verified)
                self.assertFalse(receipt["thread_verified"])
                self.assertFalse(receipt["turn_requested"])
