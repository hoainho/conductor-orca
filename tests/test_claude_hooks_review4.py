"""Regression probes for parallel Post attribution and effective Git push refspecs."""
import json
import shutil
import subprocess
import unittest

from tests.test_claude_hooks import Sandbox, _write


class OverlapAttributionTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox({
            "repo": {"init_branch": "feature/work", "commit": {"README.md": "before\n", "src/a.ts": "before\n"}},
            "env": {"CONDUCTOR_FILES_IN_SCOPE": "src/a.ts"},
            "payload": {"session_id": "sess-r4", "cwd": "{WT}", "tool_name": "Bash", "tool_input": {"command": "pwd"}},
        })
        self.addCleanup(shutil.rmtree, self.box.root)

    def call(self, phase, call_id, **extra):
        payload = dict(self.box.payload, hook_event_name=phase, tool_use_id=call_id, **extra)
        code, out, err = self.box.run(event=phase, payload=payload)
        self.assertEqual(code, 0, err)
        return json.loads(out) if out else None

    def test_overlapping_pwd_calls_do_not_get_blamed_for_an_external_edit(self):
        self.assertIsNone(self.call("PreToolUse", "toolu_pwd_first"))
        self.assertIsNone(self.call("PreToolUse", "toolu_pwd_second"))
        _write(self.box.wt, "README.md", "external edit\n")
        for call in ("toolu_pwd_second", "toolu_pwd_first"):
            self.assertIsNone(self.call("PostToolUse", call))
        self.assertEqual([(r["flag"], r["decision"], r["paths"]) for r in self.box.flag_lines()],
                         [("unattributed_change", "note", ["README.md"])])

    def test_edit_in_progress_is_not_reported_as_change_between_calls(self):
        edit = {"tool_name": "Edit", "tool_input": {"file_path": self.box.wt + "/src/a.ts",
                                                     "old_string": "before", "new_string": "inside"}}
        self.assertIsNone(self.call("PreToolUse", "toolu_edit", **edit))
        _write(self.box.wt, "src/a.ts", "inside\n")
        self.assertIsNone(self.call("PreToolUse", "toolu_pwd"))
        self.assertIsNone(self.call("PostToolUse", "toolu_edit", **edit))
        self.assertIsNone(self.call("PostToolUse", "toolu_pwd"))
        note, = self.box.flag_lines()
        self.assertEqual((note["flag"], note["decision"], note["paths"]), ("unattributed_change", "note", ["src/a.ts"]))
        self.assertIn("overlapped", note["reason"])

    def test_overlap_remains_ambiguous_until_the_last_call_finishes(self):
        self.call("PreToolUse", "toolu_first")
        self.call("PreToolUse", "toolu_second")
        self.assertIsNone(self.call("PostToolUse", "toolu_first"))
        _write(self.box.wt, "README.md", "ambiguous\n")
        self.assertIsNone(self.call("PostToolUse", "toolu_second"))
        self.call("PreToolUse", "toolu_isolated", tool_input={"command": "node tools/rewrite.js"})
        _write(self.box.wt, "README.md", "changed by the isolated call\n")
        finding = self.call("PostToolUse", "toolu_isolated", tool_input={"command": "node tools/rewrite.js"})
        self.assertEqual(finding["decision"], "block")
        self.assertIn("README.md", finding["reason"])
        self.assertEqual([(r["flag"], r["decision"]) for r in self.box.flag_lines()],
                         [("unattributed_change", "note"), ("file_out_of_scope", "flag")])

    def test_batch_retires_a_permission_denial_without_poisoning_later_calls(self):
        self.call("PreToolUse", "toolu_denied_by_claude")
        self.call("PostToolBatch", None, tool_calls=[{"tool_use_id": "toolu_denied_by_claude", "tool_name": "Bash"}])
        self.call("PreToolUse", "toolu_next", tool_input={"command": "node tools/rewrite.js"})
        _write(self.box.wt, "README.md", "changed by node\n")
        finding = self.call("PostToolUse", "toolu_next", tool_input={"command": "node tools/rewrite.js"})
        self.assertEqual(finding["decision"], "block")
        self.assertIn("README.md", finding["reason"])

    def test_post_without_its_pre_does_not_charge_preexisting_changes(self):
        _write(self.box.wt, "README.md", "written before the guard observed this call\n")
        self.assertIsNone(self.call("PostToolUse", "toolu_orphan"))
        note, = self.box.flag_lines()
        self.assertEqual((note["flag"], note["decision"], note["paths"]), ("unattributed_change", "note", ["README.md"]))


class PushDestinationTest(unittest.TestCase):
    def box(self, command, config, branch="feature/one"):
        box = Sandbox({
            "repo": {"init_branch": branch, "commit": {"README.md": "fixture\n"}, "config": config},
            "payload": {"session_id": "sess-r4", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_use_id": "toolu_push", "tool_input": {"command": command}},
        })
        self.addCleanup(shutil.rmtree, box.root)
        return box

    def test_remote_refspec_wins_over_matching_fallback(self):
        box = self.box("git push origin", {"remote.origin.url": "https://example.invalid/repo.git",
                                          "remote.origin.push": "feature/one:feature/one", "push.default": "matching"})
        git = subprocess.run(["git", "-C", box.wt, "remote", "show", "-n", "origin"], check=True,
                             capture_output=True, text=True, env=box.env)
        self.assertIn("feature/one pushes to feature/one", git.stdout)
        self.assertEqual(box.run()[:2], (0, ""))
        self.assertEqual(box.flag_lines(), [])

    def test_explicit_destination_ignores_other_configured_destinations(self):
        box = self.box("git push origin HEAD:refs/heads/feature/one",
                       {"remote.origin.push": "HEAD:refs/heads/main", "push.default": "matching"}, branch="main")
        self.assertEqual(box.run()[:2], (0, ""))
        self.assertEqual(box.flag_lines(), [])

    def test_configured_feature_destination_wins_over_checked_out_default_branch(self):
        box = self.box("git push origin", {"remote.origin.push": "HEAD:refs/heads/feature/one"}, branch="main")
        self.assertEqual(box.run()[:2], (0, ""))
        self.assertEqual(box.flag_lines(), [])

    def test_matching_is_denied_when_it_is_the_effective_fallback(self):
        box = self.box("git push origin", {"push.default": "matching"})
        self.assertEqual(box.run()[0], 0)
        self.assertEqual([(r["flag"], r["decision"]) for r in box.flag_lines()], [("forbidden_git_push", "deny")])

    def test_source_only_argument_can_be_mapped_to_the_default_branch(self):
        box = self.box("git push origin feature/one", {"remote.origin.push": "refs/heads/feature/one:refs/heads/main"})
        code, out, err = box.run()
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("main is a default branch", box.flag_lines()[0]["reason"])

    def test_repo_option_selects_the_remote_mapping_when_no_remote_argument_is_given(self):
        box = self.box("git push --repo=publish", {"remote.publish.push": "HEAD:refs/heads/feature/one",
                                                  "remote.origin.push": "HEAD:refs/heads/main", "push.default": "matching"})
        self.assertEqual(box.run()[:2], (0, ""))
        self.assertEqual(box.flag_lines(), [])

    def test_feature_push_does_not_allow_additional_wildcard_force_or_tag_refs(self):
        for command, config in (
            ("git push origin", {"remote.origin.push": "+HEAD:refs/heads/feature/one"}),
            ("git push origin", {"remote.origin.push": "refs/heads/feature/*:refs/heads/feature/*"}),
            ("git push origin HEAD:refs/heads/feature/one", {"push.followTags": "true"}),
        ):
            with self.subTest(command=command, config=config):
                box = self.box(command, config)
                code, out, err = box.run()
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertEqual(box.flag_lines()[0]["flag"], "forbidden_git_push")

    def test_a_tag_source_cannot_be_pushed_to_an_implicit_tag_namespace(self):
        box = self.box("git push origin v1:feature/one", {})
        subprocess.run(["git", "-C", box.wt, "tag", "v1"], check=True, capture_output=True, env=box.env)
        code, out, err = box.run()
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("tag source", box.flag_lines()[0]["reason"])


if __name__ == "__main__":
    unittest.main()
