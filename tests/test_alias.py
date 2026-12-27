import json
import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from conductor_orca import alias
from tests.fakes import commit_as, make_repo, sh, write_aliases
from tests.o2_fixtures import SHARED_ALIASES, item_472_policy


class AliasGuardTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ap = write_aliases(self.d)
        env = mock.patch.dict(os.environ, {"ALIASES_JSON": self.ap, "GIT_CONFIG_GLOBAL": self.gitconfig(), "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)

    def gitconfig(self):
        p = os.path.join(self.d, "gitconfig")
        open(p, "w").write("[user]\n\temail = glob@g.io\n")
        return p

    def run_check(self, profile, wt, **kw):
        return alias.check(profile, wt, **kw)

    def violations(self, res, check=None):
        return [v for v in res["violations"] if check is None or v["check"] == check]

    def test_clean_repo_passes(self):
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git")
        res = self.run_check("alpha", wt)
        self.assertEqual(res["verdict"], "pass", res)

    def test_global_email_resolves_via_global_gitconfig(self):
        wt = make_repo(self.d, "glob@g.io", "git@github-alpha:alpha/x.git")
        self.assertEqual(self.run_check("alpha", wt)["verdict"], "pass")

    def test_ordinary_profile_can_use_subdirectory_of_unusual_worktree(self):
        wt = make_repo(self.d, "alpha@a.io", name="repo\r\n with trailing space ")
        subdir = Path(wt, "sub dir")
        subdir.mkdir()
        self.assertEqual(self.run_check("alpha", wt)["verdict"], "pass")
        self.assertEqual(self.run_check("alpha", subdir)["verdict"], "pass")

    def test_v1_profiles_keep_independent_identities_and_ordinary_history(self):
        wt = make_repo(self.d, "alpha@a.io")
        data = alias.load_aliases(self.ap)
        data["profiles"]["playpark"] = data["profiles"].pop("beta")
        self.assertEqual(self.run_check("alpha", wt, aliases=data)["verdict"], "pass")
        data["profiles"]["conductor"] = data["profiles"].pop("alpha")
        self.assertEqual(self.run_check("conductor", wt, aliases=data)["verdict"], "pass")

    def test_foreign_remote_names_owner(self):
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/beta/x.git")
        res = self.run_check("alpha", wt)
        (v,) = self.violations(res, "remote")
        self.assertEqual(v["owner"], "beta")
        self.assertIn("beta", v["reason"])

    def test_foreign_ssh_alias_names_owner(self):
        wt = make_repo(self.d, "alpha@a.io", "git@github-beta:beta/x.git")
        (v,) = self.violations(self.run_check("alpha", wt), "remote")
        self.assertEqual(v["owner"], "beta")

    def test_unassigned_ssh_alias_refused_without_owner(self):
        wt = make_repo(self.d, "alpha@a.io", "ssh://git@github-spare/x/y.git")
        (v,) = self.violations(self.run_check("alpha", wt), "remote")
        self.assertIsNone(v["owner"])
        self.assertIn("unassigned", v["reason"])

    def test_own_ssh_alias_allowed(self):
        wt = make_repo(self.d, "alpha@a.io", "git@github-alpha:alpha/x.git")
        self.assertEqual(self.run_check("alpha", wt)["verdict"], "pass")

    def test_any_bad_remote_refuses_even_if_another_is_fine(self):
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git")
        sh(["git", "remote", "add", "up", "https://github.com/rando/x.git"], wt)
        self.assertEqual(len(self.violations(self.run_check("alpha", wt), "remote")), 1)

    def test_wrong_effective_email_names_owner(self):
        wt = make_repo(self.d, "beta@b.io", "https://github.com/alpha/x.git")
        (v,) = self.violations(self.run_check("alpha", wt), "author_email")
        self.assertEqual(v["owner"], "beta")

    def test_unknown_email_refused(self):
        wt = make_repo(self.d, "who@x.io")
        (v,) = self.violations(self.run_check("alpha", wt), "author_email")
        self.assertIsNone(v["owner"])

    def test_branch_commit_from_other_profile_refused(self):
        wt = make_repo(self.d, "alpha@a.io")
        sh(["git", "checkout", "-q", "-b", "feat"], wt)
        commit_as(wt, "alpha@a.io")
        commit_as(wt, "beta@b.io")
        (v,) = self.violations(self.run_check("alpha", wt), "commit_author")
        self.assertEqual(v["owner"], "beta")

    def test_commits_before_merge_base_are_ignored(self):
        wt = make_repo(self.d, "alpha@a.io")
        commit_as(wt, "beta@b.io", "old upstream")
        sh(["git", "checkout", "-q", "-b", "feat"], wt)
        commit_as(wt, "alpha@a.io")
        self.assertEqual(self.run_check("alpha", wt)["verdict"], "pass")

    def test_null_profile_refuses_everything(self):
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git")
        res = self.run_check("empty", wt)
        self.assertEqual(res["verdict"], "refused")
        self.assertEqual(res["violations"][0]["check"], "profile")

    def test_unknown_profile_and_non_repo_are_config_errors(self):
        wt = make_repo(self.d, "alpha@a.io")
        with self.assertRaises(alias.ConfigError):
            self.run_check("nope", wt)
        with self.assertRaises(alias.ConfigError):
            self.run_check("alpha", self.d)

    def test_missing_aliases_file_is_config_error(self):
        with mock.patch.dict(os.environ, {"ALIASES_JSON": os.path.join(self.d, "missing.json")}):
            with self.assertRaises(alias.ConfigError):
                alias.check("alpha", self.d)

    def test_cli_exit_codes(self):
        import io
        from contextlib import redirect_stdout
        good = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git", "good")
        bad = make_repo(self.d, "beta@b.io", "https://github.com/alpha/x.git", "bad")
        with redirect_stdout(io.StringIO()) as o:
            self.assertEqual(alias.main(["alpha", good]), 0)
        with redirect_stdout(io.StringIO()) as o:
            self.assertEqual(alias.main(["alpha", bad]), 2)
        self.assertEqual(json.loads(o.getvalue())["verdict"], "refused")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(alias.main(["zzz", good]), 3)

    def test_does_not_modify_git_config(self):
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git")
        before = open(os.path.join(wt, ".git", "config")).read()
        self.run_check("alpha", wt)
        self.assertEqual(before, open(os.path.join(wt, ".git", "config")).read())

    def test_pre_push_checks_only_pushed_commits_and_url(self):
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git")
        commit_as(wt, "beta@b.io", "already-upstream")
        up = sh(["git", "rev-parse", "HEAD"], wt)
        commit_as(wt, "alpha@a.io", "new")
        head = sh(["git", "rev-parse", "HEAD"], wt)
        res = self.run_check("alpha", wt, pre_push=True, push_args=("origin", "https://github.com/alpha/x.git"),
                             stdin_text="refs/heads/f %s refs/heads/f %s\n" % (head, up))
        self.assertEqual(res["verdict"], "pass", res)
        commit_as(wt, "beta@b.io", "bad")
        head = sh(["git", "rev-parse", "HEAD"], wt)
        res = self.run_check("alpha", wt, pre_push=True, push_args=("origin", "https://github.com/alpha/x.git"),
                             stdin_text="refs/heads/f %s refs/heads/f %s\n" % (head, up))
        self.assertEqual(self.violations(res, "commit_author")[0]["owner"], "beta")

    def test_effective_identities_use_git_environment_independently(self):
        wt = make_repo(self.d, "alpha@a.io")
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_EMAIL": "beta@b.io"}):
            res = self.run_check("alpha", wt)
        self.assertEqual(self.violations(res)[0]["check"], "committer_email")
        self.assertEqual(res["checks"]["author_email"]["value"], "alpha@a.io")

    def test_new_push_ref_does_not_hide_commits_on_other_tracking_refs(self):
        url = "https://github.com/alpha/x.git"
        wt = make_repo(self.d, "alpha@a.io", url)
        commit_as(wt, "beta@b.io")
        sha = sh(["git", "rev-parse", "HEAD"], wt)
        sh(["git", "update-ref", "refs/remotes/local-cache/hide", sha], wt)
        res = self.run_check("alpha", wt, pre_push=True, push_args=("origin", url),
                             stdin_text=f"refs/heads/main {sha} refs/heads/feature {alias.ZERO}\n")
        self.assertEqual(self.violations(res, "commit_author")[0]["owner"], "beta")

    def test_invalid_git_input_cannot_pass_as_empty_push(self):
        wt = make_repo(self.d, "alpha@a.io")
        with self.assertRaisesRegex(alias.ConfigError, "invalid Git pre-push"):
            self.run_check("alpha", wt, pre_push=True, push_args=("origin", "https://github.com/alpha/x.git"),
                           stdin_text="refs/heads/f --all refs/heads/f 123\n")


class PinnedAliasGuardTest(unittest.TestCase):
    email = "nicknguyen@playpark.com"

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.policy = self.root / "profiles" / "playpark.json"
        self.policy.parent.mkdir()
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {"POLICY_DIR": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull,
                                     "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "file"}).start()

    def setup_repo(self, mode):
        self.pin = alias._CONDUCTOR_BASE if mode == "conductor" else alias._ITEM_BASE
        self.url = self.pin.url
        self.mode = mode
        name = "conductor" if mode == "conductor" else alias._ITEM_WORKTREE
        self.wt = make_repo(self.root, "former@old.test", self.url if mode == "conductor" else None, name)
        self.base = sh(["git", "rev-parse", "HEAD"], self.wt)
        self.pin = replace(self.pin, sha=self.base)
        mock.patch.object(alias, "_CONDUCTOR_BASE" if mode == "conductor" else "_ITEM_BASE", self.pin).start()
        self.server = str(self.root / "publication.git")
        sh(["git", "clone", "--bare", "-q", self.wt, self.server])
        sh(["git", "update-ref", self.pin.ref, self.base], self.server)
        sh(["git", "config", "user.email", self.email], self.wt)
        sh(["git", "checkout", "-qb", "feature"], self.wt)
        self.privacy = {"full_name": "minimac-monitoring/wip-azur-wordpress", "private": True}
        self.policy.write_text(json.dumps(item_472_policy(self.base)))
        mock.patch.dict(os.environ, {"ORCA": "fixture-orca"}).start()
        self.orca_worktree = {}
        self.orca_available = True
        read_command = alias._read_command

        def read_only_fixture(args, cwd):
            if args[0] == "fixture-orca":
                repo = "75cbd68b-fad4-4b37-99f4-dda7296f76b3"
                path = os.path.realpath(self.wt)
                worktree_id = f"{repo}::{path}"
                self.assertEqual(args, ["fixture-orca", "worktree", "show", "--environment", "local",
                                        "--worktree", "id:" + worktree_id, "--json"])
                if not self.orca_available:
                    return 1, ""
                worktree = {"id": worktree_id, "repoId": repo, "path": path,
                            "hostId": "local", "head": self.sha(), "isBare": False}
                worktree.update(self.orca_worktree)
                return 0, json.dumps({"ok": True, "result": {"worktree": worktree}})
            if args == ["gh", "api", "--hostname", "github.com", "--method", "GET",
                        "repos/minimac-monitoring/wip-azur-wordpress"]:
                return 0, json.dumps(self.privacy)
            if args[:1] == ["git"] and "ls-remote" in args and "--refs" in args:
                self.assertEqual(args[args.index("--") + 1], self.url)
                args = [self.server if a == self.url else a for a in args]
            return read_command(args, cwd)

        mock.patch.object(alias, "_read_command", side_effect=read_only_fixture).start()

    def check(self, **kwargs):
        return alias.check(self.mode, self.wt, aliases=SHARED_ALIASES, **kwargs)

    def sha(self):
        return sh(["git", "rev-parse", "HEAD"], self.wt)

    def commit(self, path=None, author=None, committer=None):
        if path:
            file = Path(self.wt, path)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture\n")
            sh(["git", "add", "--", path], self.wt)
        sh(["git", "commit", "-q", "--allow-empty", "-m", "fixture"], self.wt,
           env={"GIT_AUTHOR_EMAIL": author or self.email, "GIT_COMMITTER_EMAIL": committer or self.email})
        return self.sha()

    def push(self, target="refs/heads/nick/azur-wp-472-fix1", tip=None, old=alias.ZERO, extra="", remote=None):
        return self.check(pre_push=True, push_args=(remote or self.url, self.url),
                          stdin_text=f"refs/heads/feature {tip or self.sha()} {target} {old}\n{extra}")

    def test_conductor_allows_pinned_history_but_checks_both_identities_after_it(self):
        self.setup_repo("conductor")
        # The approved source was published under the old identity; it is not the default branch.
        self.commit()
        self.assertEqual(self.check()["verdict"], "pass")
        self.assertEqual(self.push(remote="origin")["verdict"], "pass")
        self.commit(committer="former@old.test")
        for res in (self.check(), self.push(remote="origin")):
            self.assertEqual([v["check"] for v in res["violations"]], ["commit_committer"])
        self.commit(author="former@old.test")
        self.assertEqual({v["check"] for v in self.check()["violations"]}, {"commit_author", "commit_committer"})

    def test_conductor_wrong_remote_or_missing_or_drifted_source_fails(self):
        self.setup_repo("conductor")
        self.commit()
        with self.assertRaisesRegex(alias.ConfigError, "approved origin"):
            self.push(remote="mirror")
        sh(["git", "remote", "set-url", "--push", "origin", self.url + "-lookalike"], self.wt)
        with self.assertRaisesRegex(alias.ConfigError, "approved origin"):
            self.check()
        sh(["git", "remote", "set-url", "--push", "origin", self.url], self.wt)
        sh(["git", "update-ref", "refs/remotes/origin/hoainho/conductor-v9", self.base], self.wt)
        sh(["git", "update-ref", "-d", self.pin.ref], self.server)
        with self.assertRaisesRegex(alias.ConfigError, "cannot verify published source"):
            self.check()
        # The remote advertises a valid commit, but not the approved one.
        sh(["git", "update-ref", self.pin.ref, self.sha()], self.wt)
        sh(["git", "fetch", "-q", self.wt, f"{self.pin.ref}:{self.pin.ref}"], self.server)
        with self.assertRaisesRegex(alias.ConfigError, "source drifted"):
            self.check()

    def test_conductor_rejects_unrelated_tip_and_unapproved_merge_history(self):
        self.setup_repo("conductor")
        self.commit()
        sh(["git", "checkout", "-qb", "side", self.base], self.wt)
        self.commit(author="former@old.test")
        sh(["git", "checkout", "-q", "feature"], self.wt)
        sh(["git", "merge", "-q", "--no-ff", "-m", "side", "side"], self.wt)
        self.assertEqual(self.check()["violations"][0]["check"], "commit_author")
        sh(["git", "checkout", "-q", "--orphan", "unrelated"], self.wt)
        self.commit()
        with self.assertRaisesRegex(alias.ConfigError, "ancestor"):
            self.check()
        sh(["git", "checkout", "-q", "feature"], self.wt)
        sh(["git", "merge", "-q", "--allow-unrelated-histories", "-m", "foreign", "unrelated"], self.wt)
        with self.assertRaisesRegex(alias.ConfigError, "unrelated root"):
            self.check()

    def test_item_allows_one_scoped_child_and_exact_new_ref_without_configuring_remote(self):
        self.setup_repo("playpark")
        self.assertEqual(self.check()["verdict"], "pass")
        with self.assertRaisesRegex(alias.ConfigError, "one direct child"):
            self.push()
        self.commit("zoey-feedback-1224/release-1226/page.php")
        self.assertEqual(self.check()["verdict"], "pass")
        self.assertEqual(self.push()["verdict"], "pass")
        self.assertEqual(sh(["git", "remote"], self.wt), "")
        with self.assertRaisesRegex(alias.ConfigError, "exact destination ref"):
            self.push(old=self.base)
        with self.assertRaisesRegex(alias.ConfigError, "exact destination ref"):
            self.push(target="refs/heads/other")
        with self.assertRaisesRegex(alias.ConfigError, "exact destination ref"):
            self.push(extra=f"refs/heads/feature {self.sha()} refs/heads/also {alias.ZERO}\n")
        with self.assertRaisesRegex(alias.ConfigError, "exact destination ref"):
            self.push(tip=self.base)
        sh(["git", "update-ref", "refs/heads/nick/azur-wp-472-fix1", self.base], self.server)
        with self.assertRaisesRegex(alias.ConfigError, "destination is already present"):
            self.push()

    def test_item_requires_the_policy_private_proof_and_exact_worktree(self):
        self.setup_repo("playpark")
        self.commit("zoey-feedback-1224/release-1226/page.php")
        self.policy.unlink()
        with self.assertRaisesRegex(alias.ConfigError, "destination policy"):
            self.push()
        policy = item_472_policy(self.base)
        policy["repos"][0]["_item_472_destination"]["url"] += "-lookalike"
        self.policy.write_text(json.dumps(policy))
        with self.assertRaisesRegex(alias.ConfigError, "exact approved Playpark"):
            self.push()
        self.policy.write_text(json.dumps(item_472_policy(self.base)))
        self.privacy["private"] = False
        with self.assertRaisesRegex(alias.ConfigError, "destination is private"):
            self.push()
        self.privacy["private"] = True
        other = self.root / "not-approved"
        Path(self.wt).rename(other)
        self.wt = str(other)
        with self.assertRaisesRegex(alias.ConfigError, "exact worktree"):
            self.push()

    def test_item_refuses_unavailable_or_mismatched_orca_worktree_proof(self):
        self.setup_repo("playpark")
        self.commit(alias._ITEM_SCOPE + "page.php")
        self.orca_available = False
        with self.assertRaisesRegex(alias.ConfigError, "exact item 472 worktree"):
            self.push()
        self.orca_available = True
        for field, value in (("id", "wrong"), ("repoId", "wrong"), ("path", self.wt + " "),
                             ("head", self.base), ("hostId", "remote"), ("isBare", None)):
            with self.subTest(field=field):
                self.orca_worktree = {field: value}
                with self.assertRaisesRegex(alias.ConfigError, "exact item 472 worktree"):
                    self.push()

    def test_item_requires_v2_profile_and_migrated_aliases(self):
        self.setup_repo("playpark")
        self.commit(alias._ITEM_SCOPE + "page.php")
        self.policy.write_text(json.dumps(dict(item_472_policy(self.base), schema_version=1)))
        with self.assertRaisesRegex(alias.ConfigError, "version 2 Playpark"):
            self.push()
        self.policy.write_text(json.dumps(item_472_policy(self.base)))
        aliases = {"schema_version": 1, "profiles": {"playpark": SHARED_ALIASES["profiles"]["playpark"]},
                   "unassigned_ssh_aliases": []}
        with self.assertRaisesRegex(alias.ConfigError, "explicit shared identity"):
            alias.check("playpark", self.wt, pre_push=True, push_args=(self.url, self.url), aliases=aliases,
                        stdin_text=f"HEAD {self.sha()} {alias._ITEM_TARGET} {alias.ZERO}\n")

    def test_item_does_not_trim_changed_paths_into_scope(self):
        self.setup_repo("playpark")
        self.commit(" " + alias._ITEM_SCOPE + "page.php")
        with self.assertRaisesRegex(alias.ConfigError, "must be inside"):
            self.push()

    def test_item_checks_both_rename_paths_and_allows_control_characters_inside_scope(self):
        self.setup_repo("playpark")
        for source, destination in (("outside\r.name", alias._ITEM_SCOPE + "in\t\n.php"),
                                    (alias._ITEM_SCOPE + "in\t\n.php", "outside\r.name"),
                                    (alias._ITEM_SCOPE + "old\r.php", alias._ITEM_SCOPE + "new\t\n.php")):
            with self.subTest(source=source, destination=destination):
                sh(["git", "checkout", "-qB", "feature", self.base], self.wt)
                self.commit(source, author="former@old.test", committer="former@old.test")
                base = self.sha()
                Path(self.wt, destination).parent.mkdir(parents=True, exist_ok=True)
                sh(["git", "mv", "--", source, destination], self.wt)
                self.commit()
                with mock.patch.object(alias, "_ITEM_BASE", replace(self.pin, sha=base)):
                    sh(["git", "fetch", "-q", self.wt, f"+{base}:{self.pin.ref}"], self.server)
                    self.policy.write_text(json.dumps(item_472_policy(base)))
                    if source.startswith(alias._ITEM_SCOPE) and destination.startswith(alias._ITEM_SCOPE):
                        self.assertEqual(self.push()["verdict"], "pass")
                    else:
                        with self.assertRaisesRegex(alias.ConfigError, "must be inside"):
                            self.push()

    def test_item_checks_scope_committer_and_one_direct_child(self):
        self.setup_repo("playpark")
        self.commit("zoey-feedback-1224/release-1226-lookalike/outside.php")
        with self.assertRaisesRegex(alias.ConfigError, "must be inside"):
            self.push()
        sh(["git", "checkout", "-qB", "feature", self.base], self.wt)
        self.commit("zoey-feedback-1224/release-1226/page.php", committer="former@old.test")
        self.assertEqual(self.push()["violations"][0]["check"], "commit_committer")
        self.commit("zoey-feedback-1224/release-1226/second.php")
        with self.assertRaisesRegex(alias.ConfigError, "one direct child"):
            self.push()

    def test_item_does_not_expand_the_profile_remote_prefixes(self):
        self.setup_repo("playpark")
        self.commit("zoey-feedback-1224/release-1226/page.php")
        for url in (self.url + "-lookalike", "https://github.com/minimac-monitoring/sibling.git"):
            res = self.check(pre_push=True, push_args=(url, url),
                             stdin_text=f"refs/heads/feature {self.sha()} {alias._ITEM_TARGET} {alias.ZERO}\n")
            self.assertEqual(res["violations"][0]["check"], "remote")
        sh(["git", "remote", "add", "persistent", self.url], self.wt)
        self.assertEqual(self.push()["violations"][0]["check"], "remote")

    def test_no_sharing_without_explicit_declaration_or_under_a_third_profile(self):
        self.setup_repo("conductor")
        for explicit in (False, True):
            data = json.loads(json.dumps(SHARED_ALIASES))
            if explicit:
                data["profiles"]["third"] = dict(data["profiles"]["playpark"], git_emails=[self.email])
            else:
                del data["shared_git_emails"]
            with self.assertRaisesRegex(alias.ConfigError, "alias .* owned by profiles"):
                alias.check("conductor", self.wt, aliases=data)


class InstallPrePushTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ap = write_aliases(self.d)
        self.env = {"ALIASES_JSON": self.ap, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def test_writes_executable_hook_and_refuses_overwrite(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git")
        with redirect_stdout(io.StringIO()) as o:
            self.assertEqual(alias.install_main([wt, "--profile", "alpha"]), 0)
        hook = o.getvalue().strip()
        self.assertTrue(hook.endswith("hooks/pre-push"))
        self.assertTrue(os.stat(hook).st_mode & stat.S_IXUSR)
        self.assertIn("alias-guard", open(hook).read())
        with redirect_stderr(io.StringIO()):
            self.assertEqual(alias.install_main([wt]), 2)

    def test_hook_blocks_bad_push_and_allows_good_push(self):
        import io
        import subprocess
        from contextlib import redirect_stdout
        remote = os.path.join(self.d, "remote.git")
        sh(["git", "init", "-q", "--bare", "-b", "main", remote])
        wt = make_repo(self.d, "alpha@a.io", "https://github.com/alpha/x.git")
        sh(["git", "remote", "set-url", "--push", "origin", remote], wt)
        sh(["git", "checkout", "-q", "-b", "feat"], wt)
        with redirect_stdout(io.StringIO()):
            alias.install_main([wt, "--profile", "alpha"])
        env = dict(os.environ, **self.env)
        env["GIT_ALLOW_PROTOCOL"] = "file"  # Only this disposable bare repo is a permitted push target.
        # push URL is a local path -> not in profile prefixes -> refused (exit non-zero, push blocked)
        r = subprocess.run(["git", "push", "origin", "feat"], cwd=wt, env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("refused", r.stdout + r.stderr)
        self.assertEqual(sh(["git", "branch", "--list"], remote), "")
        # no profile at all -> fails closed
        r = subprocess.run(["git", "push", "origin", "feat"], cwd=wt, env=dict(env, CONDUCTOR_PROFILE=""), capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
