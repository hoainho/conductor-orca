"""Review round 1 (PR #7): installer safety/rollback, flag-ledger confinement, scope trust, Post baseline, Git/Bash rules."""
import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

from tests.test_claude_hooks import HOOKS, ROOT, Sandbox, _git, _load_cases, _post_fixture, _write  # noqa: F401

import conductor_guard  # noqa: E402
import flag_writer  # noqa: E402
import guard_rules  # noqa: E402
import install_claude_hooks as inst  # noqa: E402


def sha(b):
    return hashlib.sha256(b).hexdigest()


class InstallBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="claude-install-r1-")
        self.home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(self.home, ".claude"))
        self.wt = os.path.join(self.root, "wt")
        subprocess.run(["git", "init", "-q", "-b", "feat/x", self.wt], check=True, capture_output=True)
        self.dir = os.path.join(self.wt, ".claude")
        self.settings = os.path.join(self.dir, "settings.json")

    def put(self, text, mode=None):
        os.makedirs(self.dir, exist_ok=True)
        with open(self.settings, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode())
        if mode:
            os.chmod(self.settings, mode)

    def read(self):
        with open(self.settings, "rb") as f:
            return f.read()


class InstallerTargetTest(InstallBase):
    def test_claude_dir_symlink_to_another_directory_is_refused(self):
        elsewhere = os.path.join(self.root, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, self.dir)
        with self.assertRaises(inst.InstallError):
            inst.apply(self.wt, home=self.home)
        self.assertEqual(os.listdir(elsewhere), [])

    def test_settings_file_symlink_to_another_file_is_refused(self):
        victim = os.path.join(self.root, "victim.json")
        with open(victim, "w") as f:
            f.write("{}")
        os.makedirs(self.dir)
        os.symlink(victim, self.settings)
        with self.assertRaises(inst.InstallError):
            inst.apply(self.wt, home=self.home)
        with open(victim) as f:
            self.assertEqual(f.read(), "{}")

    def test_a_subdirectory_of_a_repo_is_not_a_worktree_root(self):
        sub = os.path.join(self.wt, "pkg")
        os.makedirs(sub)
        with self.assertRaises(inst.InstallError):
            inst.apply(sub, home=self.home)
        self.assertFalse(os.path.exists(os.path.join(sub, ".claude")))

    def test_flags_path_must_live_under_home_conductor(self):
        with self.assertRaises(inst.InstallError):
            inst.apply(self.wt, home=self.home, flags_path="/etc/passwd")
        with self.assertRaises(inst.InstallError):
            inst.apply(self.wt, home=self.home, flags_path=os.path.join(self.home, ".conductor", "..", "x.jsonl"))
        self.assertFalse(os.path.exists(self.settings))

    def test_temp_file_name_is_not_predictable_or_followed(self):
        victim = os.path.join(self.root, "victim.txt")
        with open(victim, "w") as f:
            f.write("keep")
        os.makedirs(self.dir)
        for name in ("settings.json.tmp", "settings.json.conductor.tmp"):
            os.symlink(victim, os.path.join(self.dir, name))
        inst.apply(self.wt, home=self.home)
        with open(victim) as f:
            self.assertEqual(f.read(), "keep")


class InstallerRoundTripTest(InstallBase):
    ORIGINAL = ('{\t"permissions": {"allow": ["Bash(ls)"]},\n  "env": {"CONDUCTOR_SCOPE_FILE": "/users/own/scope.json", "KEEP": "1"},\n'
                '"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"},\n'
                '{"type": "command", "command": "echo conductor_guard.py is mine"}]}]}}')

    def test_apply_then_remove_restores_the_original_bytes(self):
        self.put(self.ORIGINAL, 0o600)
        before = self.read()
        inst.apply(self.wt, home=self.home, scope_file=os.path.join(self.root, "scope.json"))
        data = json.loads(self.read())
        self.assertEqual(data["env"]["CONDUCTOR_SCOPE_FILE"], os.path.join(self.root, "scope.json"))
        groups = data["hooks"]["PreToolUse"]
        self.assertEqual(groups[0]["hooks"][1]["command"], "echo conductor_guard.py is mine", "a look-alike user hook is not ours")
        self.assertEqual(stat.S_IMODE(os.stat(self.settings).st_mode), 0o600)
        inst.remove(self.wt, home=self.home)
        self.assertEqual(self.read(), before)
        self.assertEqual(stat.S_IMODE(os.stat(self.settings).st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(self.dir)), ["settings.json"])

    def test_reapplying_keeps_the_first_original_for_rollback(self):
        self.put(self.ORIGINAL)
        before = self.read()
        inst.apply(self.wt, home=self.home)
        inst.apply(self.wt, home=self.home, scope_file=os.path.join(self.root, "s.json"))
        inst.apply(self.wt, home=self.home, scope_file=os.path.join(self.root, "s.json"))
        inst.remove(self.wt, home=self.home)
        self.assertEqual(self.read(), before)

    def test_an_existing_empty_object_survives_install_and_remove(self):
        self.put("{}")
        inst.apply(self.wt, home=self.home)
        inst.remove(self.wt, home=self.home)
        self.assertTrue(os.path.exists(self.settings))
        self.assertEqual(self.read(), b"{}")

    def test_remove_without_install_is_a_no_op(self):
        self.put(self.ORIGINAL)
        before = self.read()
        result = inst.remove(self.wt, home=self.home)
        self.assertFalse(result["changed"])
        self.assertEqual(self.read(), before)
        self.assertFalse(inst.remove(self.wt, home=self.home)["changed"])

    def test_remove_on_a_worktree_with_no_settings_creates_nothing(self):
        inst.remove(self.wt, home=self.home)
        self.assertFalse(os.path.exists(self.dir))

    def test_remove_after_independent_edits_keeps_them_and_restores_old_env(self):
        self.put(self.ORIGINAL)
        inst.apply(self.wt, home=self.home, scope_file=os.path.join(self.root, "scope.json"))
        data = json.loads(self.read())
        data["permissions"]["allow"].append("Bash(pwd)")
        data["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "echo added later"})
        with open(self.settings, "w") as f:
            json.dump(data, f)
        inst.remove(self.wt, home=self.home)
        after = json.loads(self.read())
        self.assertEqual(after["permissions"]["allow"], ["Bash(ls)", "Bash(pwd)"])
        self.assertEqual(after["env"], {"CONDUCTOR_SCOPE_FILE": "/users/own/scope.json", "KEEP": "1"})
        commands = [h["command"] for g in after["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertEqual(commands, ["echo mine", "echo conductor_guard.py is mine", "echo added later"])
        self.assertNotIn("PostToolUse", after["hooks"])
        self.assertEqual(sorted(os.listdir(self.dir)), ["settings.json"])

    def test_an_env_value_the_user_changed_after_install_is_left_alone(self):
        self.put("{}")
        inst.apply(self.wt, home=self.home, scope_file=os.path.join(self.root, "scope.json"))
        data = json.loads(self.read())
        data["env"]["CONDUCTOR_SCOPE_FILE"] = "/users/own/other.json"
        with open(self.settings, "w") as f:
            json.dump(data, f)
        inst.remove(self.wt, home=self.home)
        self.assertEqual(json.loads(self.read())["env"], {"CONDUCTOR_SCOPE_FILE": "/users/own/other.json"})

    def test_a_file_we_created_is_deleted_on_remove(self):
        inst.apply(self.wt, home=self.home)
        inst.remove(self.wt, home=self.home)
        self.assertFalse(os.path.exists(self.settings))
        self.assertFalse(os.path.exists(self.dir))

    def test_handlers_are_ours_by_exact_command_shape(self):
        ours = {"type": "command", "command": inst._command("pre")}
        self.assertTrue(inst._is_ours(ours))
        for cmd in ("echo conductor_guard.py", "python3 -I /x/conductor_guard.py pre; rm -rf /", "python3 /x/other.py pre",
                    "python3 -I /x/conductor_guard.py"):
            self.assertFalse(inst._is_ours({"type": "command", "command": cmd}), cmd)

    def test_failure_policy_and_events(self):
        inst.apply(self.wt, home=self.home)
        hooks = json.loads(self.read())["hooks"]
        self.assertEqual(hooks["PreToolUse"][0]["hooks"][0]["onFailure"], "block")
        self.assertNotIn("onFailure", hooks["PostToolUse"][0]["hooks"][0])
        self.assertTrue(hooks["PostToolUseFailure"][0]["hooks"][0]["command"].endswith(" post"))

    def test_cli_remove_is_a_dry_run_without_apply(self):
        inst.apply(self.wt, home=self.home)
        before = self.read()
        env = {"PATH": os.environ["PATH"], "HOME": self.home}
        out = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "install-claude-hooks"), self.wt, "--remove"],
                             capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("dry run", out.stdout.lower())
        self.assertEqual(self.read(), before)


class FlagConfinementTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="flags-home-")
        self.root = os.path.join(self.home, ".conductor")
        self.env = {"HOME": self.home}
        self.rec = {"flag": "f", "rule": "r", "decision": "deny", "tool": "Bash", "reason": "r"}

    def test_env_path_outside_the_conductor_root_is_refused(self):
        outside = os.path.join(tempfile.mkdtemp(), "x.jsonl")
        for target in (outside, os.path.join(self.root, "..", "esc.jsonl"), "/etc/conductor-flags"):
            with self.assertRaises(flag_writer.FlagPathError):
                flag_writer.append_flag(self.rec, env=dict(self.env, CONDUCTOR_HOOK_FLAGS=target))
        self.assertFalse(os.path.exists(outside))

    def test_explicit_path_argument_stays_injectable_for_tests(self):
        path = os.path.join(tempfile.mkdtemp(), "x.jsonl")
        flag_writer.append_flag(self.rec, path=path, env=self.env)
        self.assertTrue(os.path.exists(path))

    def test_symlinked_ledger_file_is_not_followed(self):
        os.makedirs(self.root)
        victim = os.path.join(self.home, "victim.txt")
        with open(victim, "w") as f:
            f.write("keep\n")
        link = os.path.join(self.root, "hook-flags.jsonl")
        os.symlink(victim, link)
        with self.assertRaises(OSError):
            flag_writer.append_flag(self.rec, env=self.env)
        with open(victim) as f:
            self.assertEqual(f.read(), "keep\n")

    def test_symlinked_ledger_directory_is_not_followed(self):
        os.makedirs(self.root)
        elsewhere = tempfile.mkdtemp()
        os.symlink(elsewhere, os.path.join(self.root, "sub"))
        with self.assertRaises(flag_writer.FlagPathError):
            flag_writer.append_flag(self.rec, env=dict(self.env, CONDUCTOR_HOOK_FLAGS=os.path.join(self.root, "sub", "f.jsonl")))
        self.assertEqual(os.listdir(elsewhere), [])

    def test_files_are_private(self):
        flag_writer.append_flag(self.rec, env=self.env)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, "hook-flags.jsonl")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode) & 0o077, 0)

    def test_seen_state_lives_under_the_same_confinement(self):
        os.makedirs(self.root)
        victim = os.path.join(self.home, "v.txt")
        open(victim, "w").close()
        os.symlink(victim, os.path.join(self.root, "hook-flags.jsonl.seen.json"))
        with self.assertRaises(OSError):
            flag_writer.mark_seen("s", ["k"], env=self.env)
        self.assertEqual(os.path.getsize(victim), 0)


def _post_box():
    return _post_fixture(_load_cases()["post_bash_out_of_scope_change"])


class LedgerFailureTest(unittest.TestCase):
    def test_post_warning_is_returned_when_the_ledger_is_broken_and_nothing_is_marked_seen(self):
        box = _post_box()
        os.mkdir(box.flags)  # Break the ledger append without hiding the already-recorded Pre snapshot.
        code, out, err = box.run()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["decision"], "block")
        self.assertIn("package.json", json.loads(out)["reason"])
        self.assertIn("ledger", err.lower())
        os.rmdir(box.flags)
        code, out, err = box.run()
        self.assertEqual(json.loads(out)["decision"], "block", "the finding must not have been swallowed by the failed write")
        self.assertEqual(len(box.flag_lines()), 1)
        self.assertEqual(box.flag_lines()[0]["flag"], "file_out_of_scope")

    def test_flag_line_has_no_raw_command_text(self):
        box = Sandbox({"payload": {"session_id": "s", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                   "tool_input": {"command": "git push --force origin feat/x  # secret-marker-123"}}})
        box.run()
        line = box.flag_lines()[0]
        self.assertNotIn("secret-marker-123", json.dumps(line))
        self.assertNotIn("command", line)
        self.assertEqual(line["command_sha256"], sha(b"git push --force origin feat/x  # secret-marker-123"))
        self.assertEqual(line["command_name"], "git")


class ScopeTrustTest(unittest.TestCase):
    def test_blank_inline_scope_and_required_flag_fail_closed(self):
        for env in ({"CONDUCTOR_FILES_IN_SCOPE": ""}, {"CONDUCTOR_FILES_IN_SCOPE": "  \n "}, {"CONDUCTOR_SCOPE_REQUIRED": "1"}):
            patterns, error = guard_rules.load_scope(env)
            self.assertIsNone(patterns, env)
            self.assertTrue(error, env)
        self.assertEqual(guard_rules.load_scope({"CONDUCTOR_SCOPE_REQUIRED": "0"}), (None, None))

    def test_scope_file_must_be_a_small_regular_private_file_outside_the_worktree(self):
        d = tempfile.mkdtemp()
        big = os.path.join(d, "big.txt")
        with open(big, "w") as f:
            f.write("a\n" * 200000)
        self.assertTrue(guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": big})[1])
        self.assertTrue(guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": d})[1])
        loose = os.path.join(d, "loose.txt")
        with open(loose, "w") as f:
            f.write("src/**\n")
        os.chmod(loose, 0o666)
        self.assertTrue(guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": loose})[1])
        fine = os.path.join(d, "fine.txt")
        with open(fine, "w") as f:
            f.write("src/**\n")
        self.assertEqual(guard_rules.load_scope({"CONDUCTOR_SCOPE_MODE": "glob", "CONDUCTOR_SCOPE_FILE": fine}, worktree=d + "/wt"), (["src/**"], None))
        self.assertTrue(guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": fine}, worktree=d)[1], "inside the worktree")

    def test_dispatcher_to_hook_to_flag_with_real_task_spec(self):
        import yaml
        with open(os.path.join(ROOT, "tests", "fixtures", "task-spec.yaml")) as f:
            spec = yaml.safe_load(f)
        box = Sandbox({"payload": {"session_id": "s-int", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Edit",
                                   "tool_input": {"file_path": "{WT}/zzz/not-listed.py", "old_string": "a", "new_string": "b"}}})
        scope = os.path.join(box.root, "dispatch", "scope.json")
        os.makedirs(os.path.dirname(scope))
        with open(scope, "w") as f:
            json.dump({"schema_version": 1, "files_in_scope": spec["files_in_scope"]}, f)
        env = dict(box.env, CONDUCTOR_SCOPE_FILE=scope, CONDUCTOR_TASK_ID="task_real", CONDUCTOR_DISPATCH_ID="ctx_real")
        proc = subprocess.run([sys.executable, "-I", os.path.join(HOOKS, "conductor_guard.py"), "pre"], input=json.dumps(box.payload),
                              capture_output=True, text=True, env=env)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"], "deny", proc.stderr)
        line = box.flag_lines()[0]
        self.assertEqual((line["flag"], line["task"], line["dispatch"]), ("file_out_of_scope", "task_real", "ctx_real"))
        listed = spec["files_in_scope"][0]
        ok = dict(box.payload, tool_input={"file_path": os.path.join(box.wt, listed), "old_string": "a", "new_string": "b"})
        proc = subprocess.run([sys.executable, "-I", os.path.join(HOOKS, "conductor_guard.py"), "pre"], input=json.dumps(ok),
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.stdout.strip(), "", "an exact path from the spec is in scope")


class PostBaselineTest(unittest.TestCase):
    CASE = {"repo": {"init_branch": "feat/z", "commit": {"package.json": "{}\n", "src/a.ts": "a\n"},
                     "dirty": {"package.json": "{\"preexisting\":1}\n"}},
            "env": {"CONDUCTOR_SCOPE_MODE": "glob", "CONDUCTOR_FILES_IN_SCOPE": "src/**"},
            "payload": {"session_id": "sess-b", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_input": {"command": "git status"}}}

    def post(self, box, command="ls"):
        pl = dict(box.payload, hook_event_name="PostToolUse", tool_input={"command": command},
                  tool_response={"stdout": "", "stderr": "", "interrupted": False, "isImage": False})
        return box.run(payload=pl, event="PostToolUse")

    def test_changes_that_predate_the_session_are_not_blamed_on_the_agent(self):
        box = Sandbox(self.CASE)
        self.assertEqual(box.run(event="PreToolUse")[1].strip(), "")
        code, out, err = self.post(box)
        self.assertEqual((code, out.strip()), (0, ""), "pre-existing dirt must not be flagged")
        _write(box.wt, "scripts/new.sh", "x\n")
        code, out, err = self.post(box)
        body = json.loads(out)
        self.assertIn("scripts/new.sh", body["reason"])
        self.assertNotIn("package.json", body["reason"])
        for advice in ("git checkout", "delete untracked", "rm "):
            self.assertNotIn(advice, body["reason"])

    def test_a_pre_existing_file_edited_by_the_agent_is_flagged(self):
        box = Sandbox(self.CASE)
        box.run(event="PreToolUse")
        _write(box.wt, "package.json", "{\"agent\":1}\n")
        code, out, err = self.post(box)
        self.assertIn("package.json", json.loads(out)["reason"])

    def test_failed_tool_calls_are_inspected_too(self):
        box = Sandbox(self.CASE)
        box.run(event="PreToolUse")
        _write(box.wt, "scripts/new.sh", "x\n")
        pl = dict(box.payload, hook_event_name="PostToolUseFailure", tool_input={"command": "false"}, error="Exit code 1", is_interrupt=False)
        out = io.StringIO()
        code = conductor_guard.main(["post"], io.StringIO(json.dumps(pl)), out, io.StringIO(), box.env)
        self.assertEqual(code, 0)
        hso = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PostToolUseFailure")
        self.assertIn("scripts/new.sh", hso["additionalContext"])


class UnitRuleTest(unittest.TestCase):
    def test_bounds_are_compared_as_sets_not_by_position(self):
        old = "expect(ms).toBeLessThan(100);"
        self.assertEqual(guard_rules.analyze_change("tests/a.test.ts", old, "expect(ms).toBeLessThan(500);\n" + old), [])
        self.assertTrue(guard_rules.analyze_change("tests/a.test.ts", old, "expect(ms).toBeLessThan(500);"))

    def test_skip_words_in_string_literals_do_not_count(self):
        self.assertEqual(guard_rules.analyze_change("tests/test_a.py", "", "def test_x():\n    assert 'pytest.skip()' not in src\n"), [])
        self.assertTrue(guard_rules.analyze_change("tests/test_a.py", "", "def test_x():\n    pytest.skip('later')\n"))


if __name__ == "__main__":
    unittest.main()
