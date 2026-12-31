"""Regression probes for parallel Post attribution and effective Git push refspecs."""
import json
import shutil
import subprocess
import unittest
from unittest.mock import patch

from tests.test_claude_hooks import Sandbox, _write


class OverlapAttributionTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox({
            "repo": {"init_branch": "feature/work", "commit": {"README.md": "before\n", "package.json": "{}\n", "src/a.ts": "before\n"}},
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

    def turn_boundary(self, event, **fields):
        payload = {"session_id": self.box.payload["session_id"], "cwd": self.box.wt, "hook_event_name": event, **fields}
        self.assertEqual(self.box.run(event="PostToolUse", payload=payload), (0, "", ""))

    def assert_writer_is_flagged(self, call_id, path):
        writer = {"tool_input": {"command": "node tools/rewrite.js"}}
        self.assertIsNone(self.call("PreToolUse", call_id, **writer))
        _write(self.box.wt, path, "{\"changed\": true}\n")
        finding = self.call("PostToolUse", call_id, **writer)
        self.assertIsNotNone(finding, self.box.flag_lines())
        self.assertEqual(finding["decision"], "block")
        self.assertIn(path, finding["reason"])

    def test_interrupted_call_is_retired_before_the_next_prompt(self):
        self.call("PreToolUse", "toolu_interrupted", tool_input={"command": "node tools/interrupted.js"})
        _write(self.box.wt, "src/a.ts", "partial result\n")
        self.turn_boundary("UserPromptSubmit", prompt="continue")
        self.turn_boundary("UserPromptSubmit", prompt="continue again")
        self.assert_writer_is_flagged("toolu_readme", "README.md")
        self.assert_writer_is_flagged("toolu_package", "package.json")
        self.assertEqual([(r["hook_event"], r["flag"], r["decision"], r["paths"]) for r in self.box.flag_lines()], [
            ("UserPromptSubmit", "unattributed_change", "note", ["src/a.ts"]),
            ("PostToolUse", "file_out_of_scope", "flag", ["README.md"]),
            ("PostToolUse", "file_out_of_scope", "flag", ["package.json"]),
        ])

    def test_stop_retires_denied_ask_even_if_the_batch_omits_it(self):
        ask = self.call("PreToolUse", "toolu_ask_denied", tool_input={"command": "python3 -c 'import subprocess'"})
        self.assertEqual(ask["hookSpecificOutput"]["permissionDecision"], "ask")
        self.call("PostToolBatch", None, tool_calls=[])
        _write(self.box.wt, "src/a.ts", "changed during the abandoned interval\n")
        self.turn_boundary("Stop", stop_hook_active=False)
        self.assert_writer_is_flagged("toolu_next", "README.md")
        self.assertEqual([(r["hook_event"], r["flag"], r["decision"]) for r in self.box.flag_lines()], [
            ("PreToolUse", "unverifiable_command", "ask"),
            ("Stop", "unattributed_change", "note"),
            ("PostToolUse", "file_out_of_scope", "flag"),
        ])

    def test_expired_call_does_not_poison_a_new_call_without_a_turn_hook(self):
        with patch("conductor_guard.monotonic", return_value=1000, create=True):
            self.call("PreToolUse", "toolu_abandoned")
        _write(self.box.wt, "src/a.ts", "changed before the next call\n")
        with patch("conductor_guard.monotonic", return_value=1900, create=True):
            self.assert_writer_is_flagged("toolu_next", "README.md")
        note, finding = self.box.flag_lines()
        self.assertEqual((note["flag"], note["decision"], note["paths"]), ("unattributed_change", "note", ["src/a.ts"]))
        self.assertIn("expired", note["reason"])
        self.assertEqual(finding["flag"], "file_out_of_scope")

    def test_long_call_with_matching_post_and_no_other_pre_is_still_checked(self):
        with patch("conductor_guard.monotonic", return_value=1000):
            self.call("PreToolUse", "toolu_long")
        _write(self.box.wt, "README.md", "changed by isolated long call\n")
        with patch("conductor_guard.monotonic", return_value=1900):
            finding = self.call("PostToolUse", "toolu_long")
        self.assertEqual(finding["decision"], "block")
        self.assertIn("README.md", finding["reason"])

    def test_late_duplicate_post_does_not_create_an_overlap(self):
        self.call("PreToolUse", "toolu_done")
        self.assertIsNone(self.call("PostToolUse", "toolu_done"))
        writer = {"tool_input": {"command": "node tools/rewrite.js"}}
        self.call("PreToolUse", "toolu_writer", **writer)
        _write(self.box.wt, "README.md", "changed by writer\n")
        self.assertIsNone(self.call("PostToolUse", "toolu_done"))
        finding = self.call("PostToolUse", "toolu_writer", **writer)
        self.assertIsNotNone(finding, self.box.flag_lines())
        self.assertEqual(finding["decision"], "block")
        self.assertEqual([r["flag"] for r in self.box.flag_lines()], ["file_out_of_scope"])

    def test_unpaired_post_does_not_poison_the_rest_of_an_isolated_call(self):
        self.call("PreToolUse", "toolu_writer")
        _write(self.box.wt, "src/a.ts", "unattributed before the unpaired Post\n")
        self.assertIsNone(self.call("PostToolUse", "toolu_no_pre"))
        _write(self.box.wt, "README.md", "written after the unpaired Post\n")
        finding = self.call("PostToolUse", "toolu_writer")
        self.assertEqual(finding["decision"], "block")
        self.assertEqual([(r["flag"], r["paths"]) for r in self.box.flag_lines()], [
            ("unattributed_change", ["src/a.ts"]), ("file_out_of_scope", ["README.md"]),
        ])

    def test_parent_turn_end_does_not_discard_another_agents_active_call(self):
        self.call("PreToolUse", "toolu_child", agent_id="child")
        self.turn_boundary("Stop", stop_hook_active=False)
        self.call("PreToolUse", "toolu_parent")
        _write(self.box.wt, "README.md", "ambiguous shared-worktree change\n")
        self.assertIsNone(self.call("PostToolUse", "toolu_parent"))
        self.assertIsNone(self.call("PostToolUse", "toolu_child", agent_id="child"))
        self.assertEqual([(r["flag"], r["decision"]) for r in self.box.flag_lines()], [("unattributed_change", "note")])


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
