"""Review round 3 (PR #7 @b0bfc1c): rollback keeps tightened modes, one scope definition, no blame between calls."""
import json
import os
import stat
import subprocess
import tempfile
import unittest

from tests.test_claude_hooks import Sandbox, _write  # noqa: F401
from tests.test_claude_hooks_review1 import InstallBase  # noqa: F401
from tests.test_claude_hooks import ROOT

import guard_rules  # noqa: E402
import install_claude_hooks as inst  # noqa: E402


class ModeTest(InstallBase):
    def test_remove_never_widens_a_mode_the_user_tightened(self):
        self.put('{"a": 1}\n', 0o644)
        inst.apply(self.wt, home=self.home)
        os.chmod(self.settings, 0o600)
        inst.remove(self.wt, home=self.home)
        self.assertEqual(stat.S_IMODE(os.stat(self.settings).st_mode), 0o600)

    def test_same_after_a_reapply(self):
        self.put('{"a": 1}\n', 0o644)
        inst.apply(self.wt, home=self.home)
        os.chmod(self.settings, 0o600)
        inst.apply(self.wt, home=self.home)
        inst.remove(self.wt, home=self.home)
        self.assertEqual(stat.S_IMODE(os.stat(self.settings).st_mode), 0o600)
        self.assertEqual(self.read(), b'{"a": 1}\n')


class OneScopeDefinitionTest(unittest.TestCase):
    def report_says_out_of_scope(self, entries, changed):
        from conductor_orca import report
        with open(os.path.join(ROOT, "tests", "fixtures", "worker-report.json")) as f:
            worker = json.load(f)
        import yaml
        with open(os.path.join(ROOT, "tests", "fixtures", "task-spec.yaml")) as f:
            spec = yaml.safe_load(f)
        spec["files_in_scope"] = entries
        worker["files_changed"] = changed
        result = report.check_report(worker, spec)
        return any(e.get("code") == "file_out_of_scope" for e in result["errors"])

    def test_a_non_canonical_entry_is_refused_by_the_hook_and_rejected_by_report_check(self):
        entries, changed = ["./src/a.py"], ["src/a.py"]
        self.assertTrue(self.report_says_out_of_scope(entries, changed))
        patterns, error = guard_rules.load_scope({"CONDUCTOR_FILES_IN_SCOPE": "./src/a.py"})
        self.assertIsNone(patterns)
        self.assertIn("canonical", error)
        for bad in ("/abs/a.py", "src//a.py", "src/../a.py", "src/./a.py", "src/a.py/"):
            self.assertTrue(guard_rules.load_scope({"CONDUCTOR_FILES_IN_SCOPE": bad})[1], bad)

    def test_a_canonical_entry_passes_both_gates(self):
        self.assertFalse(self.report_says_out_of_scope(["src/a.py"], ["src/a.py"]))
        self.assertEqual(guard_rules.load_scope({"CONDUCTOR_FILES_IN_SCOPE": "src/a.py"}), (["src/a.py"], None))
        self.assertTrue(guard_rules.scope_match("src/a.py", ["src/a.py"], {}))

    def test_hook_edit_with_a_non_canonical_list_is_denied_loudly(self):
        box = Sandbox({"payload": {"session_id": "s", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Edit",
                                   "tool_input": {"file_path": "{WT}/src/a.py", "old_string": "a", "new_string": "b"}},
                       "env": {"CONDUCTOR_FILES_IN_SCOPE": "./src/a.py"}})
        code, out, err = box.run()
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("canonical", json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"])


class BetweenCallsTest(unittest.TestCase):
    CASE = {"repo": {"init_branch": "feat/z", "commit": {"README.md": "r\n", "src/a.ts": "a\n"}},
            "env": {"CONDUCTOR_FILES_IN_SCOPE": "src/a.ts"},
            "payload": {"session_id": "sess-r3", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_input": {"command": "pwd"}}}

    def post(self, box):
        pl = dict(box.payload, hook_event_name="PostToolUse", tool_response={"stdout": "", "stderr": "", "interrupted": False, "isImage": False})
        return box.run(payload=pl, event="PostToolUse")

    def test_a_change_made_between_two_calls_is_not_charged_to_the_second_call(self):
        box = Sandbox(self.CASE)
        box.run(event="PreToolUse")
        self.assertEqual(self.post(box)[1].strip(), "")
        _write(box.wt, "README.md", "someone else edited this\n")  # between call 1 and call 2
        box.run(event="PreToolUse")
        code, out, err = self.post(box)
        self.assertEqual((code, out.strip()), (0, ""), "pwd changed nothing, so nothing may be blamed on it")
        flags = {line["flag"] for line in box.flag_lines()}
        self.assertNotIn("file_out_of_scope", flags)
        self.assertIn("unattributed_change", flags)
        line = [l for l in box.flag_lines() if l["flag"] == "unattributed_change"][0]
        self.assertIn("README.md", line["paths"])
        self.assertEqual(line["decision"], "note")

    def test_a_change_made_inside_the_call_is_still_charged(self):
        box = Sandbox(self.CASE)
        box.run(event="PreToolUse")
        self.post(box)
        box.run(event="PreToolUse")
        _write(box.wt, "README.md", "edited by this call\n")
        self.assertIn("README.md", json.loads(self.post(box)[1])["reason"])


if __name__ == "__main__":
    unittest.main()
