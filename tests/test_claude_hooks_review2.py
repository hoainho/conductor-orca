"""Review round 2 (PR #7 @41ad63c): installer state per target, ledger root trust, scope contract, Post attribution, Bash gaps."""
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

from tests.test_claude_hooks import HOOKS, ROOT, Sandbox, _write  # noqa: F401
from tests.test_claude_hooks_review1 import InstallBase  # noqa: F401

import conductor_guard  # noqa: E402
import flag_writer  # noqa: E402
import guard_rules  # noqa: E402
import install_claude_hooks as inst  # noqa: E402


class InstallerStateTest(InstallBase):
    def test_reapply_after_an_independent_edit_keeps_that_edit_on_remove(self):
        self.put('{"permissions": {"allow": ["Bash(ls)"]}}\n')
        inst.apply(self.wt, home=self.home)
        data = json.loads(self.read())
        data["model"] = "opus"
        with open(self.settings, "w") as f:
            json.dump(data, f)
        inst.apply(self.wt, home=self.home)
        inst.remove(self.wt, home=self.home)
        after = json.loads(self.read())
        self.assertEqual(after, {"permissions": {"allow": ["Bash(ls)"]}, "model": "opus"})

    def test_a_reapply_that_changed_nothing_still_restores_exact_bytes(self):
        self.put('{ "a" :1 }')
        inst.apply(self.wt, home=self.home)
        inst.apply(self.wt, home=self.home)
        inst.remove(self.wt, home=self.home)
        self.assertEqual(self.read(), b'{ "a" :1 }')

    def test_project_and_local_installs_do_not_share_state(self):
        self.put('{"env": {"CONDUCTOR_SCOPE_FILE": "/own/scope.json"}}\n')
        project_before = self.read()
        inst.apply(self.wt, home=self.home, scope_file=os.path.join(self.root, "p.json"))
        inst.apply(self.wt, home=self.home, scope_file=os.path.join(self.root, "l.json"), local=True)
        local = os.path.join(self.dir, "settings.local.json")
        self.assertEqual(json.loads(open(local).read())["env"]["CONDUCTOR_SCOPE_FILE"], os.path.join(self.root, "l.json"))
        inst.remove(self.wt, home=self.home, local=True)
        self.assertFalse(os.path.exists(local))
        self.assertIn("conductor_guard.py", self.read().decode(), "project install must survive removing the local one")
        self.assertTrue(inst.remove(self.wt, home=self.home)["changed"], "project remove must see its own install")
        self.assertEqual(self.read(), project_before)

    def test_state_that_belongs_to_the_other_target_is_rejected(self):
        inst.apply(self.wt, home=self.home, local=True)
        names = [n for n in os.listdir(self.dir) if n.endswith(".state.json")]
        self.assertEqual(len(names), 1)
        os.makedirs(self.dir, exist_ok=True)
        self.put("{}")
        project_state = inst._target(self.wt, self.home, False)["state"]
        with open(os.path.join(self.dir, names[0])) as f:
            data = f.read()
        with open(project_state, "w") as f:
            f.write(data)
        with self.assertRaises(inst.InstallError):
            inst.remove(self.wt, home=self.home)
        self.assertEqual(self.read(), b"{}")

    def test_a_user_hook_with_the_same_file_name_elsewhere_is_never_ours(self):
        other = "python3 -I /opt/other/tool/conductor_guard.py pre"
        self.put(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": other}]}]}}))
        inst.apply(self.wt, home=self.home)
        commands = [h["command"] for g in json.loads(self.read())["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertIn(other, commands)
        self.assertEqual(len(commands), 2)
        inst.remove(self.wt, home=self.home)
        commands = [h["command"] for g in json.loads(self.read())["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertEqual(commands, [other])

    def test_handlers_installed_from_a_moved_checkout_are_replaced_not_duplicated(self):
        old = inst.GUARD
        try:
            inst.GUARD = "/old/checkout/hooks/claude-code/conductor_guard.py"
            inst.apply(self.wt, home=self.home)
        finally:
            inst.GUARD = old
        inst.apply(self.wt, home=self.home)
        data = json.loads(self.read())
        for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            commands = [h["command"] for g in data["hooks"][event] for h in g["hooks"]]
            self.assertEqual(len(commands), 1, event)
            self.assertIn(old, commands[0])


class LedgerRootTrustTest(unittest.TestCase):
    REC = {"flag": "f", "rule": "r", "decision": "deny", "tool": "Bash", "reason": "r"}

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="ledger-r2-")
        self.root = os.path.join(self.home, ".conductor")
        self.env = {"HOME": self.home}

    def test_preexisting_wide_files_are_tightened_to_private(self):
        os.makedirs(self.root)
        os.chmod(self.root, 0o755)
        path = os.path.join(self.root, "hook-flags.jsonl")
        with open(path, "w") as f:
            f.write("")
        os.chmod(path, 0o644)
        flag_writer.append_flag(self.REC, env=self.env)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        flag_writer.mark_seen("s", ["k"], env=self.env)
        for name in os.listdir(self.root):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, name)).st_mode) & 0o077, 0, name)

    def test_a_group_writable_root_is_refused(self):
        os.makedirs(self.root)
        os.chmod(self.root, 0o775)
        with self.assertRaises(flag_writer.FlagPathError):
            flag_writer.append_flag(self.REC, env=self.env)
        self.assertEqual(os.listdir(self.root), [])

    def test_a_symlinked_root_is_refused_even_when_the_target_is_a_real_directory(self):
        elsewhere = tempfile.mkdtemp()
        os.symlink(elsewhere, self.root)
        with self.assertRaises(flag_writer.FlagPathError):
            flag_writer.append_flag(self.REC, env=self.env)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_no_directory_is_created_outside_the_root_before_the_check(self):
        outside = os.path.join(self.home, "created-by-mistake")
        with self.assertRaises(flag_writer.FlagPathError):
            flag_writer.append_flag(self.REC, env=dict(self.env, CONDUCTOR_HOOK_FLAGS=os.path.join(outside, "x", "f.jsonl")))
        self.assertFalse(os.path.exists(outside))

    def test_a_hardlinked_flag_file_is_refused(self):
        os.makedirs(self.root)
        victim = os.path.join(self.home, "victim.txt")
        with open(victim, "w") as f:
            f.write("keep\n")
        os.link(victim, os.path.join(self.root, "hook-flags.jsonl"))
        with self.assertRaises(flag_writer.FlagPathError):
            flag_writer.append_flag(self.REC, env=self.env)
        with open(victim) as f:
            self.assertEqual(f.read(), "keep\n")

    def test_dispatcher_metadata_names_are_recorded(self):
        env = dict(self.env, CONDUCTOR_DISPATCH_TASK="add the gate", CONDUCTOR_DISPATCH_BOT="nick", CONDUCTOR_DISPATCH_ITEM="12",
                   CONDUCTOR_DISPATCH_ROLE="implement")
        row = flag_writer.append_flag(self.REC, env=env)
        self.assertEqual((row["dispatch_task"], row["dispatch_bot"], row["dispatch_item"], row["dispatch_role"]),
                         ("add the gate", "nick", "12", "implement"))


class ConcurrentCreateTest(unittest.TestCase):
    def test_many_threads_creating_the_ledger_at_once_lose_nothing(self):
        import threading
        errors = []
        old_hook = threading.excepthook
        threading.excepthook = lambda args: errors.append(repr(args.exc_value))
        try:
            for _ in range(40):
                home = tempfile.mkdtemp()
                env = {"HOME": home}

                def work(i):
                    for j in range(5):
                        flag_writer.append_flag({"flag": "f", "rule": "r", "decision": "deny", "tool": "Bash", "reason": "%d-%d" % (i, j)}, env=env)
                        flag_writer.mark_seen("s", ["k%d-%d" % (i, j)], env=env)

                threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
                [t.start() for t in threads]
                [t.join() for t in threads]
                with open(os.path.join(home, ".conductor", "hook-flags.jsonl")) as f:
                    self.assertEqual(len(f.readlines()), 30)
        finally:
            threading.excepthook = old_hook
        self.assertEqual(errors, [])


class ScopeContractTest(unittest.TestCase):
    def test_default_comparison_is_exact_like_report_check(self):
        patterns, error = guard_rules.load_scope({"CONDUCTOR_FILES_IN_SCOPE": "src/a.ts,tests/test_a.py"})
        self.assertIsNone(error)
        self.assertTrue(guard_rules.scope_match("src/a.ts", patterns, {}))
        self.assertFalse(guard_rules.scope_match("src/b.ts", patterns, {}))
        self.assertFalse(guard_rules.scope_match("src/a.ts/x", patterns, {}))
        # Contract change (task 31ec56fc): a pattern is a pattern in every mode, for the hooks and report-check alike.
        self.assertTrue(guard_rules.scope_match("src/a.ts", ["src/**"], {}))
        self.assertFalse(guard_rules.scope_match("lib/a.ts", ["src/**"], {}))
        self.assertFalse(guard_rules.scope_match("src/a.ts", ["src"], {}), "a literal entry never covers what is under it")
        self.assertTrue(guard_rules.scope_match("src/a.ts", ["src/**"], {"CONDUCTOR_SCOPE_MODE": "glob"}))
        self.assertFalse(guard_rules.scope_match("./src/a.ts", ["src/a.ts"], {}), "paths are compared as given, like report-check")

    def test_exact_mode_agrees_with_report_check_on_the_same_spec(self):
        import yaml
        from conductor_orca import report
        with open(os.path.join(ROOT, "tests", "fixtures", "task-spec.yaml")) as f:
            spec = yaml.safe_load(f)
        files = spec["files_in_scope"]
        for path in files + ["conductor_orca/other.py", "tests/test_example.pyc"]:
            self.assertEqual(guard_rules.scope_match(path, files, {}), path in set(files), path)

    def test_scope_file_symlink_and_fifo_are_refused(self):
        d = tempfile.mkdtemp()
        real = os.path.join(d, "real.txt")
        with open(real, "w") as f:
            f.write("src/a.ts\n")
        link = os.path.join(d, "link.txt")
        os.symlink(real, link)
        self.assertTrue(guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": link})[1])
        fifo = os.path.join(d, "fifo")
        os.mkfifo(fifo)
        self.assertTrue(guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": fifo})[1])
        self.assertEqual(guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": real}), (["src/a.ts"], None))

    def test_a_dispatched_task_needs_a_scope_source(self):
        for env in ({"CONDUCTOR_DISPATCH_TASK": "t"}, {"CONDUCTOR_DISPATCH_BOT": "nick"}):
            patterns, error = guard_rules.load_scope(env)
            self.assertIsNone(patterns)
            self.assertIn("dispatched", error)
        self.assertEqual(guard_rules.load_scope({"CONDUCTOR_DISPATCH_TASK": "t", "CONDUCTOR_FILES_IN_SCOPE": "a.py"}), (["a.py"], None))


TEST_TWO = 'it("totals", () => {\n  expect(total).toBe(3);\n  expect(items).toHaveLength(2);\n});\n'
TEST_ONE = 'it("totals", () => {\n  expect(total).toBe(3);\n});\n'


class PostAttributionTest(unittest.TestCase):
    def case(self, dirty_text, env=None):
        return {"repo": {"init_branch": "feat/z", "commit": {"tests/cart.test.ts": TEST_TWO, "src/a.ts": "a\n"},
                         "dirty": {"tests/cart.test.ts": dirty_text}},
                "env": env or {},
                "payload": {"session_id": "sess-r2", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Edit",
                            "tool_input": {"file_path": "{WT}/tests/cart.test.ts", "old_string": "x", "new_string": "y"}}}

    def post(self, box, name="PostToolUse", **extra):
        pl = dict(box.payload, hook_event_name=name, **extra)
        return box.run(payload=pl, event="PostToolUse")

    def test_a_comment_added_to_an_already_weak_test_is_not_blamed(self):
        box = Sandbox(self.case(TEST_ONE))
        box.run(event="PreToolUse")
        _write(box.wt, "tests/cart.test.ts", TEST_ONE + "// note: totals only\n")
        code, out, err = self.post(box, tool_response={})
        self.assertEqual((code, out.strip()), (0, ""), out)

    def test_removing_one_more_assertion_is_flagged_once_without_revert_advice(self):
        box = Sandbox(self.case(TEST_ONE))
        box.run(event="PreToolUse")
        _write(box.wt, "tests/cart.test.ts", 'it("totals", () => {\n});\n')
        code, out, err = self.post(box, tool_response={})
        reason = json.loads(out)["reason"]
        self.assertIn("tests/cart.test.ts", reason)
        self.assertNotIn("Revert that change", reason)
        self.assertEqual(self.post(box, tool_response={})[1].strip(), "", "reported once")

    def test_each_call_is_compared_with_the_state_before_it(self):
        box = Sandbox(self.case(TEST_TWO))
        box.run(event="PreToolUse")
        _write(box.wt, "tests/cart.test.ts", TEST_ONE)
        self.assertIn("assertion", json.loads(self.post(box, tool_response={})[1])["reason"])
        _write(box.wt, "tests/cart.test.ts", 'it("totals", () => {\n});\n')
        self.assertIn("assertion", json.loads(self.post(box, tool_response={})[1])["reason"], "the next removal is a new finding")

    def test_failure_event_payload_has_error_not_tool_response(self):
        box = Sandbox(self.case(TEST_TWO, {"CONDUCTOR_FILES_IN_SCOPE": "src/a.ts"}))
        box.run(event="PreToolUse")
        _write(box.wt, "scripts/new.sh", "x\n")
        out = io.StringIO()
        pl = dict(box.payload, hook_event_name="PostToolUseFailure", tool_name="Bash", tool_input={"command": "false"},
                  error="Exit code 1\nboom", is_interrupt=False, duration_ms=12)
        code = conductor_guard.main(["post"], io.StringIO(json.dumps(pl)), out, io.StringIO(), box.env)
        self.assertEqual(code, 0)
        hso = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PostToolUseFailure")
        self.assertIn("scripts/new.sh", hso["additionalContext"])

    def test_a_repo_without_commits_is_still_checked(self):
        d = {"payload": {"session_id": "s-unborn", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                         "tool_input": {"command": "ls"}}, "env": {"CONDUCTOR_FILES_IN_SCOPE": "src/a.ts"}}
        box = Sandbox(d)
        subprocess.run(["git", "init", "-q", "-b", "feat/new", box.wt], check=True, capture_output=True)
        box.run(event="PreToolUse")
        _write(box.wt, "rogue.txt", "x\n")
        code, out, err = self.post(box, tool_response={})
        self.assertIn("rogue.txt", json.loads(out)["reason"])

    def test_a_worktree_that_cannot_be_inspected_is_reported_not_silently_ok(self):
        d = {"payload": {"session_id": "s-nogit", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                         "tool_input": {"command": "ls"}}, "env": {}}
        box = Sandbox(d)
        box.run(event="PreToolUse")
        code, out, err = self.post(box, tool_response={})
        self.assertIn("could not inspect", json.loads(out)["reason"].lower())
        self.assertEqual(box.flag_lines()[0]["flag"], "check_unavailable")
        self.assertEqual(self.post(box, tool_response={})[1].strip(), "", "once per session")


class SkipMarkerTest(unittest.TestCase):
    def test_trailing_comments_do_not_count_but_attributes_do(self):
        a = guard_rules.analyze_change
        self.assertEqual(a("tests/test_a.py", "assert x", "assert x  # pytest.skip() elsewhere"), [])
        self.assertEqual(a("tests/a.test.ts", "expect(x).toBe(1);", "expect(x).toBe(1); // it.skip(...)"), [])
        self.assertEqual(a("tests/a.test.ts", "expect(x).toBe(1);", "expect(x).toBe(1); /* xit( */"), [])
        self.assertTrue(a("tests/a.rs", "fn t() {}", "#[ignore]\nfn t() {}"))
        self.assertTrue(a("tests/test_a.py", "def test_x():\n    assert 1", "def test_x():\n    pytest.skip('later')\n    assert 1"))


class CaptureHookTest(unittest.TestCase):
    def test_capture_records_a_redacted_copy_for_owner_smoke_runs(self):
        home = tempfile.mkdtemp()
        payload = {"session_id": "abc", "cwd": home + "/proj", "hook_event_name": "PostToolUseFailure", "tool_name": "Bash",
                   "tool_input": {"command": "curl -H 'Authorization: Bearer abcdef123456789' " + home + "/x"},
                   "error": "Exit code 1\n" + "x" * 5000, "is_interrupt": False}
        env = {"HOME": home, "PATH": os.environ["PATH"]}
        proc = subprocess.run([sys.executable, "-I", os.path.join(HOOKS, "capture_hook.py")], input=json.dumps(payload),
                              capture_output=True, text=True, env=env)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ""), proc.stderr)
        d = os.path.join(home, ".conductor", "captures")
        files = os.listdir(d)
        self.assertEqual(len(files), 1)
        text = open(os.path.join(d, files[0])).read()
        self.assertNotIn("abcdef123456789", text)
        self.assertNotIn(home, text)
        self.assertLess(len(text), 3000)
        self.assertEqual(json.loads(text)["hook_event_name"], "PostToolUseFailure")


if __name__ == "__main__":
    unittest.main()
