"""Role admission against what OMP itself reports at the launch worktree, with the real home config as input."""
import json
import os
import shutil
import subprocess
import unittest

from tests.fleet import FIXTURES, Fleet, jdump, jload, put, row, retained

HOME_CONFIG = os.path.join(FIXTURES, "omp-home.yml")        # copy of the owner's real ~/.omp/agent/config.yml (no secrets)
SCOPE = os.path.join(FIXTURES, "omp-scope.json")
CLAUDE = "devin/claude-sonnet-5-5:high"


class RuntimeRoleTest(Fleet):
    def setUp(self):
        super().setUp()
        shutil.copy(HOME_CONFIG, self.omp_config)            # FAKE_OMP_GLOBAL points at it: the layer OMP reads globally
        data = jload(os.path.join(self.policy, "providers.json"))
        data["providers"]["openai-codex"] = {"allowed_roles": ["implement", "verify", "review", "chore"]}
        data["providers"]["devin"]["allowed_roles"] = sorted(set(data["providers"]["devin"]["allowed_roles"]) | {"implement", "plan", "debug", "verify", "review"})
        jdump(data, os.path.join(self.policy, "providers.json"))
        profile = jload(os.path.join(self.policy, "profiles", "personal.json"))
        profile["providers_allowed"] = ["openai-codex", "devin", "anthropic"]
        profile["roles_needed"] = ["implement"]
        jdump(profile, os.path.join(self.policy, "profiles", "personal.json"))
        self.usage["reports"].append({"provider": "openai-codex", "metadata": {"allowed": True},
                                      "limits": [{"amount": {"remainingFraction": 0.9}, "window": {"resetsAt": 3000}}]})
        self.write()
        self.wt = os.path.join(self.root, "target-wt")
        self.git_clone(self.wt)

    def stage(self, scope=True):
        if scope:
            shutil.copy(SCOPE, os.path.join(self.policy, "omp-scope.json"))

    def go(self, role, *extra, wt=None, env=None):
        wt = wt or self.wt
        return self.dispatch(role, "--worktree", "path:" + wt, "--repo", "path:" + wt, "--against", CLAUDE, "--read-only", *extra, env=env)

    def test_home_config_alone_refuses_review_and_verify_after_claude_work(self):
        for role in ("review", "verify"):
            got = self.go(role, "--item", "9")
            self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "role_target_ineligible"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_staged_scope_requires_provisioning_and_then_admits_both_roles_with_proof(self):
        self.stage()
        for role in ("review", "verify"):
            got = self.go(role, "--item", "9")
            self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "omp_scope_unproven"), got.stdout)
        self.assertEqual(self.starts(), [])
        got = self.admit("omp-scope", "provision", "--worktree", self.wt, env={"OMP": self.env["OMP"]})
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertEqual(json.loads(got.stdout)["evidence"]["source"], "project-layer")
        for item, role in (("9", "review"), ("10", "verify")):
            got = self.go(role, "--item", item)
            receipt = self.receipt(got)
            self.assertEqual((got.returncode, receipt["verdict"]), (0, "launched"), got.stdout)
            evidence = receipt["omp_runtime"]
            self.assertEqual((evidence["source"], evidence["omp_version"], evidence["fallback_flags"]),
                             ("project-layer", "19.1.1", {"modelFallback": False, "usageAwareFallback": False, "rateLimitWalksChain": False}))
            self.assertEqual(receipt["eligibility"]["role_targets"], [json.load(open(SCOPE))["overlay"]["modelRoles"][role]])
            self.assertEqual(receipt["eligibility"]["vendor"], "openai")
            self.rows(*self.state["rows"][:0])
        self.assertEqual(len(self.starts()), 2)

    def test_disallowed_control_unapproved_selector_in_the_scoped_file_fails_closed(self):
        self.stage()
        self.admit("omp-scope", "provision", "--worktree", self.wt)
        path = os.path.join(self.wt, ".omp", "config.yml")
        put(path, open(path).read().replace("openai-codex/gpt-6-astra:high", "anthropic/claude-sonnet-5-5:high"))
        got = self.go("review", "--item", "9")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "omp_scope_mismatch"), got.stdout)
        self.assertEqual(self.starts(), [])

    def test_fallback_re_enabled_in_the_project_file_or_other_directory_is_not_the_staged_profile(self):
        self.stage()
        self.admit("omp-scope", "provision", "--worktree", self.wt)
        path = os.path.join(self.wt, ".omp", "config.yml")
        put(path, open(path).read().replace("modelFallback: false", "modelFallback: true"))
        got = self.go("verify", "--item", "9")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "omp_scope_mismatch"), got.stdout)
        other = os.path.join(self.root, "unprovisioned")
        self.git_clone(other)
        got = self.go("verify", "--item", "9", wt=other)
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "omp_scope_unproven"))
        self.assertEqual(self.starts(), [])

    def test_version_pin_mismatch_is_refused(self):
        self.stage()
        self.admit("omp-scope", "provision", "--worktree", self.wt)
        got = self.go("review", "--item", "9", env={"FAKE_OMP_VERSION": "19.2.0"})
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "omp_version_mismatch"), got.stdout)

    def test_new_worktree_cannot_use_a_scoped_role_and_an_unreadable_source_is_unprovable(self):
        self.stage()
        got = self.dispatch("review", "--worktree", "new-child", "--repo", "path:" + self.repo, "--against", CLAUDE, "--item", "9")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (4, "omp_runtime_unprovable"), got.stdout)
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "9")
        self.assertEqual(got.returncode, 0, got.stdout)       # implement is not scoped; the global layer is the proven source
        self.assertEqual(self.receipt(got)["omp_runtime"]["source"], "global")
        git = ["git", "-C", self.repo]
        os.makedirs(os.path.join(self.repo, ".omp"))
        put(os.path.join(self.repo, ".omp", "config.yml"), "retry:\n  modelFallback: true\n")
        subprocess.run(git + ["add", "-f", ".omp/config.yml"], check=True, capture_output=True, env=dict(os.environ, GIT_CONFIG_GLOBAL=self.gitconfig))
        subprocess.run(git + ["commit", "-q", "-m", "cfg"], check=True, capture_output=True, env=dict(os.environ, GIT_CONFIG_GLOBAL=self.gitconfig))
        got = self.dispatch("implement", "--worktree", "new-child", "--repo", "path:" + self.repo, "--item", "11")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (4, "omp_runtime_unprovable"), got.stdout)

    def test_staged_scope_file_must_disable_fallback_and_pin_one_selector_per_role(self):
        bad = json.load(open(SCOPE))
        bad["overlay"]["retry"]["modelFallback"] = True
        put(os.path.join(self.policy, "omp-scope.json"), json.dumps(bad))
        got = self.go("review", "--item", "9")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "policy_invalid"), got.stdout)
        bad = json.load(open(SCOPE))
        bad["overlay"]["modelRoles"]["review"] = "openai-codex/gpt-6-astra:high,anthropic/claude-sonnet-5-5:high"
        put(os.path.join(self.policy, "omp-scope.json"), json.dumps(bad))
        self.assertEqual(self.receipt(self.go("review", "--item", "9"))["code"], "policy_invalid")

    def test_omp_config_toolkit_variable_is_not_runtime_evidence(self):
        # the toolkit variable points at a permissive file, but OMP (the fixture reads FAKE_OMP_GLOBAL) decides
        permissive = os.path.join(self.root, "toolkit-only.yml")
        put(permissive, "modelRoles:\n  review: openai-codex/gpt-6-astra:high\nretry:\n  modelFallback: false\n")
        got = self.go("review", "--item", "9", env={"OMP_CONFIG": permissive})
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "role_target_ineligible"), got.stdout)

    def test_identity_preflight_is_bound_to_the_selected_target(self):
        bad = os.path.join(self.root, "foreign")
        self.git_clone(bad)
        subprocess.run(["git", "-C", bad, "remote", "set-url", "origin", "https://github.com/other-company/x"], check=True)
        got = self.dispatch("implement", "--worktree", "path:" + bad, "--repo", "path:" + bad, "--item", "9")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "alias_refused"), got.stdout)
        self.assertEqual(self.starts(), [])
        got = self.dispatch("implement", "--worktree", "path:" + self.wt, "--repo", "path:" + self.wt, "--item", "9")
        self.assertEqual(self.receipt(got)["identity"]["checkout"], self.wt if os.path.realpath(self.wt) == self.wt else os.path.realpath(self.wt))

    def test_unsupported_worktree_entry_shapes_are_labelled(self):
        got = self.dispatch("implement", "--worktree", "branch:main", "--item", "9")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "shape_unsupported"))
        got = self.dispatch("implement", "--worktree", "new-child", "--item", "9")
        self.assertEqual((got.returncode, self.receipt(got)["code"]), (2, "shape_unsupported"))


if __name__ == "__main__":
    unittest.main()
