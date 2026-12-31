"""Claude Code native lane: PreToolUse/PostToolUse guard hooks, flag writer and project-level installer.

Every rule is driven by a payload fixture under tests/fixtures/claude-code-hooks/ (the documented hook JSON contract:
session_id, cwd, hook_event_name, tool_name, tool_input[, tool_response]). Nothing touches the real home directory,
~/.claude or ~/.conductor: HOME and the flag ledger path are injected.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HOOKS = os.path.join(ROOT, "hooks", "claude-code")
FIXTURES = os.path.join(HERE, "fixtures", "claude-code-hooks")
sys.path.insert(0, HOOKS)

import conductor_guard  # noqa: E402
import flag_writer  # noqa: E402
import guard_rules  # noqa: E402
import install_claude_hooks  # noqa: E402

GIT_ID = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false"]


def _git(cwd, *args):
    subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True, text=True)


def _subst(value, wt):
    if isinstance(value, str):
        return value.replace("{WT}", wt)
    if isinstance(value, list):
        return [_subst(v, wt) for v in value]
    if isinstance(value, dict):
        return {k: _subst(v, wt) for k, v in value.items()}
    return value


def _write(base, rel, content):
    path = os.path.normpath(os.path.join(base, rel))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


class Sandbox:
    """A temp worktree (optionally a git repo), a fake HOME and an injected flag ledger."""

    def __init__(self, case):
        self.root = tempfile.mkdtemp(prefix="claude-hooks-")
        self.wt = os.path.join(self.root, "wt")
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.wt)
        os.makedirs(self.home)
        self.flags = os.path.join(self.home, ".conductor", "hook-flags.jsonl")
        repo = case.get("repo")
        if repo:
            subprocess.run(["git", "init", "-q", "-b", repo.get("init_branch", "main"), self.wt], check=True, capture_output=True)
            for rel, content in (repo.get("commit") or {}).items():
                _write(self.wt, rel, content)
            _git(self.wt, "add", "-A")
            subprocess.run(["git", "-C", self.wt] + GIT_ID + ["commit", "-q", "--allow-empty", "-m",
                                                             repo.get("commit_message", "base")], check=True, capture_output=True)
            for key, value in (repo.get("config") or {}).items():
                _git(self.wt, "config", "--local", key, value)
            for key, value in (repo.get("add_config") or {}).items():
                _git(self.wt, "config", "--local", "--add", key, value)
            for rel, content in (repo.get("dirty") or {}).items():
                if content is None:
                    os.remove(os.path.join(self.wt, rel))
                else:
                    _write(self.wt, rel, content)
        for rel, content in (case.get("files") or {}).items():
            _write(self.wt, rel, content)
        env = {"PATH": os.environ.get("PATH", ""), "HOME": self.home, "CONDUCTOR_HOOK_FLAGS": self.flags,
               "GIT_CONFIG_NOSYSTEM": "1"}
        env.update(_subst(case.get("env") or {}, self.wt))
        self.env = env
        self.payload = _subst(case["payload"], self.wt)

    def run(self, event=None, payload=None):
        out, err = io.StringIO(), io.StringIO()
        arg = {"PreToolUse": "pre", "PostToolUse": "post", "PostToolBatch": "post"}[event or self.payload["hook_event_name"]]
        code = conductor_guard.main([arg], io.StringIO(json.dumps(payload or self.payload)), out, err, self.env)
        return code, out.getvalue(), err.getvalue()

    def flag_lines(self):
        if not os.path.exists(self.flags):
            return []
        with open(self.flags, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]


def _load_cases():
    cases = {}
    for name in sorted(os.listdir(FIXTURES)):
        if name.endswith(".json"):
            with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
                cases[name[:-5]] = json.load(handle)
    return cases


def _post_fixture(case, env=None):
    """Post-only probes simulate an effect even when its original command would be stopped by Pre."""
    repo = dict(case["repo"])
    dirty = repo.pop("dirty", {})
    box = Sandbox(dict(case, repo=repo))
    if env is not None:
        box.env = env
        box.flags = env["CONDUCTOR_HOOK_FLAGS"]
    pre = dict(box.payload, hook_event_name="PreToolUse", tool_input={"command": "pwd"})
    code, out, err = box.run(payload=pre, event="PreToolUse")
    if code != 0 or out:
        raise AssertionError((code, out, err))
    for rel, content in dirty.items():
        if content is None:
            os.remove(os.path.join(box.wt, rel))
        else:
            _write(box.wt, rel, content)
    return box


class FixtureRuleTest(unittest.TestCase):
    """One generated test per recorded payload fixture (see _make_fixture_test below)."""

    def check(self, name, case):
        box = _post_fixture(case) if case["event"] == "PostToolUse" else Sandbox(case)
        code, out, err = box.run()
        expect = case["expect"]
        lines = box.flag_lines()
        if expect["decision"] == "allow":
            self.assertEqual(code, 0, err)
            self.assertEqual(lines, [], "allowed call must not write a ledger flag")
            if out.strip():
                body = json.loads(out)
                self.assertNotEqual(body.get("decision"), "block")
                self.assertNotEqual(body.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
            return
        self.assertEqual(code, 0, err)
        body = json.loads(out)
        if expect["decision"] in ("deny", "ask"):
            hso = body["hookSpecificOutput"]
            self.assertEqual(hso["hookEventName"], "PreToolUse")
            self.assertEqual(hso["permissionDecision"], expect["decision"])
            reason = hso["permissionDecisionReason"]
            ledger_decision = expect["decision"]
        else:
            self.assertEqual(body["decision"], "block")
            reason = body["reason"]
            ledger_decision = "flag"
        self.assertTrue(reason.strip())
        for needle in expect["reason_contains"]:
            self.assertIn(needle.lower(), reason.lower())
        flags = [line["flag"] for line in lines]
        self.assertIn(expect["flag"], flags)
        line = [item for item in lines if item["flag"] == expect["flag"]][0]
        self.assertEqual(line["schema_version"], 1)
        self.assertEqual(line["decision"], ledger_decision)
        self.assertEqual(line["tool"], case["payload"]["tool_name"])
        self.assertEqual(line["session_id"], "sess-fixture-1")
        self.assertTrue(line["ts"].endswith("Z"))
        self.assertTrue(line["reason"].strip())


def _make_fixture_test(name, case):
    def test(self):
        self.check(name, case)
    test.__name__ = "test_fixture_" + name
    return test


for _name, _case in _load_cases().items():
    setattr(FixtureRuleTest, "test_fixture_" + _name, _make_fixture_test(_name, _case))


class FixtureCoverageTest(unittest.TestCase):
    def test_every_rule_has_a_block_fixture_and_an_allow_control(self):
        cases = _load_cases()
        flags = {c["expect"]["flag"] for c in cases.values() if c["expect"]["flag"]}
        self.assertEqual(flags, {"test_weakening", "file_out_of_scope", "guard_tamper", "forbidden_git_push",
                                 "forbidden_git_merge", "identity_tamper", "ai_trailer", "unverifiable_command"})
        for flag in flags:
            self.assertGreaterEqual(sum(1 for c in cases.values() if c["expect"]["flag"] == flag), 2, flag)
        self.assertGreaterEqual(sum(1 for c in cases.values() if c["expect"]["decision"] == "allow"), 20)
        self.assertTrue(any(c["event"] == "PostToolUse" for c in cases.values()))

    def test_every_post_payload_carries_a_tool_response(self):
        for name, case in _load_cases().items():
            if case["event"] == "PostToolUse":
                self.assertIn("tool_response", case["payload"], name)

    def test_fixtures_follow_the_documented_payload_shape(self):
        for name, case in _load_cases().items():
            p = case["payload"]
            for key in ("session_id", "cwd", "hook_event_name", "tool_name", "tool_input"):
                self.assertIn(key, p, name)
            self.assertEqual(p["hook_event_name"], case["event"], name)


class ScopeGlobTest(unittest.TestCase):
    def test_patterns(self):
        ok = guard_rules.scope_match
        self.assertTrue(ok("src/a/b.ts", ["src/**"]))
        # Contract change (item 201 review, blocker 5): the hook has no forms of its own; report-check refuses these too.
        self.assertFalse(ok("src/a.ts", ["src/"]))
        self.assertFalse(ok("src/a/b.ts", ["src"]))
        self.assertTrue(ok("README.md", ["*.md"]))
        self.assertFalse(ok("docs/a.md", ["*.md"]))
        self.assertTrue(ok("docs/a.md", ["**/*.md"]))
        self.assertTrue(ok("docs/readme.md", ["docs/readme.md"]))
        self.assertFalse(ok("docs/readme.md.bak", ["docs/readme.md"]))
        self.assertFalse(ok("srcx/a.ts", ["src/**"]))
        self.assertFalse(ok("lib/a.ts", ["src/**", "tests/**"]))

    def test_load_scope_sources(self):
        d = tempfile.mkdtemp()
        text = os.path.join(d, "scope.txt")
        with open(text, "w") as f:
            f.write("# comment\nsrc/**\n\ntests/**\n")
        patterns, error = guard_rules.load_scope({"CONDUCTOR_SCOPE_MODE": "glob", "CONDUCTOR_SCOPE_FILE": text})
        self.assertEqual((patterns, error), (["src/**", "tests/**"], None))
        patterns, error = guard_rules.load_scope({"CONDUCTOR_SCOPE_MODE": "glob", "CONDUCTOR_FILES_IN_SCOPE": "tests/"})
        self.assertIsNone(patterns, "glob mode refuses a non-canonical entry like every other mode")
        self.assertIn("tests/", error)
        patterns, error = guard_rules.load_scope({"CONDUCTOR_SCOPE_MODE": "glob", "CONDUCTOR_FILES_IN_SCOPE": "a/**, b.txt"})
        self.assertEqual((patterns, error), (["a/**", "b.txt"], None))
        self.assertEqual(guard_rules.load_scope({}), (None, None))
        patterns, error = guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": os.path.join(d, "nope")})
        self.assertIsNone(patterns)
        self.assertTrue(error)
        empty = os.path.join(d, "empty.json")
        with open(empty, "w") as f:
            json.dump({"files_in_scope": []}, f)
        patterns, error = guard_rules.load_scope({"CONDUCTOR_SCOPE_FILE": empty})
        self.assertTrue(error, "an empty scope list is a dispatcher bug, not 'everything allowed'")


class FlagWriterTest(unittest.TestCase):
    def test_default_path_is_under_home_conductor(self):
        self.assertEqual(flag_writer.flags_path({"HOME": "/h"}), "/h/.conductor/hook-flags.jsonl")
        self.assertEqual(flag_writer.flags_path({"HOME": "/h", "CONDUCTOR_HOOK_FLAGS": "/x/f.jsonl"}), "/x/f.jsonl")

    def test_append_one_json_line_with_context_and_redaction(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, ".conductor", "a", "f.jsonl")
        env = {"HOME": d, "CONDUCTOR_HOOK_FLAGS": path, "CONDUCTOR_TASK_ID": "task_1", "CONDUCTOR_DISPATCH_ID": "ctx_1"}
        flag_writer.append_flag({"flag": "test_weakening", "rule": "r", "decision": "deny", "tool": "Bash",
                                 "reason": "why", "command": "curl -H 'Authorization: Bearer abcdef123456' ghp_" + "a" * 36},
                                env=env)
        flag_writer.append_flag({"flag": "file_out_of_scope", "rule": "r2", "decision": "flag", "tool": "Edit", "reason": "x"}, env=env)
        with open(path) as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual([r["flag"] for r in rows], ["test_weakening", "file_out_of_scope"])
        self.assertEqual(rows[0]["task"], "task_1")
        self.assertEqual(rows[0]["dispatch"], "ctx_1")
        self.assertEqual(rows[0]["schema_version"], 1)
        self.assertNotIn("abcdef123456", rows[0]["command"])
        self.assertNotIn("a" * 36, rows[0]["command"])

    def test_long_command_is_truncated(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, ".conductor", "f.jsonl")
        flag_writer.append_flag({"flag": "x", "rule": "r", "decision": "deny", "tool": "Bash", "reason": "r", "command": "x" * 5000},
                                env={"HOME": d, "CONDUCTOR_HOOK_FLAGS": path})
        with open(path) as f:
            self.assertLessEqual(len(json.loads(f.readline())["command"]), 400)

    def test_concurrent_appends_stay_one_json_per_line(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, ".conductor", "f.jsonl")
        env = {"HOME": d, "CONDUCTOR_HOOK_FLAGS": path}

        def work(i):
            for j in range(20):
                flag_writer.append_flag({"flag": "f", "rule": "r", "decision": "deny", "tool": "Bash", "reason": "%d-%d" % (i, j)}, env=env)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        with open(path) as f:
            self.assertEqual(len([json.loads(line) for line in f]), 120)


class CliContractTest(unittest.TestCase):
    """Run the hook script as Claude Code does: JSON on stdin, JSON/exit code back."""

    def run_hook(self, arg, stdin, env_extra=None):
        d = tempfile.mkdtemp()
        env = {"PATH": os.environ.get("PATH", ""), "HOME": d, "CONDUCTOR_HOOK_FLAGS": os.path.join(d, ".conductor", "flags.jsonl")}
        env.update(env_extra or {})
        proc = subprocess.run([sys.executable, "-I", os.path.join(HOOKS, "conductor_guard.py")] + arg, input=stdin,
                              capture_output=True, text=True, env=env)
        return proc, os.path.join(d, ".conductor", "flags.jsonl")

    def payload(self, command):
        return json.dumps({"session_id": "s", "cwd": tempfile.mkdtemp(), "hook_event_name": "PreToolUse", "tool_name": "Bash",
                           "tool_input": {"command": command}})

    def test_deny_json_on_stdout_exit_zero(self):
        proc, flags = self.run_hook(["pre"], self.payload("git push --force origin x"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        body = json.loads(proc.stdout)
        self.assertEqual(body["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("force", body["hookSpecificOutput"]["permissionDecisionReason"].lower())
        self.assertTrue(os.path.exists(flags))

    def test_allow_is_silent(self):
        proc, flags = self.run_hook(["pre"], self.payload("ls -la"))
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ""))
        self.assertFalse(os.path.exists(flags))

    def test_unparseable_stdin_fails_closed_with_exit_2(self):
        proc, _ = self.run_hook(["pre"], "not json")
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(proc.stderr.strip())

    def test_fail_open_switch(self):
        proc, _ = self.run_hook(["pre"], "not json", {"CONDUCTOR_GUARD_FAIL_OPEN": "1"})
        self.assertEqual(proc.returncode, 0)

    def test_unknown_mode_is_a_usage_error(self):
        proc, _ = self.run_hook(["sideways"], "{}")
        self.assertEqual(proc.returncode, 2)

    def test_internal_error_fails_closed(self):
        box = Sandbox({"payload": {"session_id": "s", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                   "tool_input": {"command": ["not", "a", "string"]}}})
        code, out, err = box.run()
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())

    def test_unwritable_ledger_still_blocks_and_warns(self):
        box = Sandbox({"payload": {"session_id": "s", "cwd": "{WT}", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                                   "tool_input": {"command": "git push -f"}}})
        blocker = os.path.join(box.home, ".conductor")
        with open(blocker, "w") as f:
            f.write("x")
        box.env["CONDUCTOR_HOOK_FLAGS"] = os.path.join(blocker, "sub", "flags.jsonl")
        code, out, err = box.run()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("ledger", err.lower())

    def test_other_tools_and_events_pass_through(self):
        proc, _ = self.run_hook(["pre"], json.dumps({"session_id": "s", "cwd": "/", "hook_event_name": "PreToolUse",
                                                     "tool_name": "Grep", "tool_input": {"pattern": "git push -f"}}))
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, ""))


class PostDedupeTest(unittest.TestCase):
    def test_same_finding_is_reported_once_per_session(self):
        case = _load_cases()["post_bash_out_of_scope_change"]
        box = _post_fixture(case)
        code, out, err = box.run()
        self.assertEqual(json.loads(out)["decision"], "block")
        code2, out2, err2 = box.run()
        self.assertEqual((code2, out2.strip()), (0, ""))
        self.assertEqual(len(box.flag_lines()), 1)
        other = dict(case, payload=dict(case["payload"], session_id="sess-other"))
        other_box = _post_fixture(other, box.env)
        code3, out3, _ = other_box.run()
        self.assertEqual(json.loads(out3)["decision"], "block")
        self.assertEqual(len(box.flag_lines()), 2)


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="claude-install-")
        self.home = os.path.join(self.root, "home")
        os.makedirs(os.path.join(self.home, ".claude"))
        self.global_settings = os.path.join(self.home, ".claude", "settings.json")
        with open(self.global_settings, "w") as f:
            f.write('{"theme": "global-sentinel"}\n')
        self.wt = os.path.join(self.root, "wt")
        subprocess.run(["git", "init", "-q", "-b", "feat/x", self.wt], check=True, capture_output=True)
        self.settings = os.path.join(self.wt, ".claude", "settings.json")

    def global_unchanged(self):
        with open(self.global_settings) as f:
            self.assertEqual(f.read(), '{"theme": "global-sentinel"}\n')

    def test_dry_run_writes_nothing_and_shows_the_snippet(self):
        result = install_claude_hooks.plan(self.wt, home=self.home)
        self.assertFalse(os.path.exists(self.settings))
        self.assertEqual(result["path"], self.settings)
        self.assertTrue(result["changed"])
        hooks = result["after"]["hooks"]
        self.assertEqual(set(hooks), {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "UserPromptSubmit", "Stop"})
        for event in ("PostToolBatch", "UserPromptSubmit", "Stop"):
            self.assertNotIn("matcher", hooks[event][0])
            self.assertTrue(hooks[event][0]["hooks"][0]["command"].endswith(" post"))
        self.assertEqual(hooks["PreToolUse"][0]["hooks"][0]["onFailure"], "block")
        cmd = hooks["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn(os.path.join(HOOKS, "conductor_guard.py"), cmd)
        self.assertTrue(cmd.rstrip().endswith(" pre"))
        self.assertIn("Bash", hooks["PreToolUse"][0]["matcher"])
        self.assertIn("Edit", hooks["PreToolUse"][0]["matcher"])
        self.global_unchanged()

    def test_apply_writes_project_settings_only(self):
        install_claude_hooks.apply(self.wt, home=self.home)
        with open(self.settings) as f:
            data = json.load(f)
        self.assertEqual(set(data["hooks"]), {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "UserPromptSubmit", "Stop"})
        self.global_unchanged()
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, ".claude"))), ["settings.json"])

    def test_apply_is_idempotent_and_merges_existing_settings(self):
        os.makedirs(os.path.dirname(self.settings))
        existing = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
        with open(self.settings, "w") as f:
            json.dump(existing, f)
        install_claude_hooks.apply(self.wt, home=self.home)
        install_claude_hooks.apply(self.wt, home=self.home)
        with open(self.settings) as f:
            data = json.load(f)
        self.assertEqual(data["permissions"], existing["permissions"])
        pre = data["hooks"]["PreToolUse"]
        self.assertEqual(len(pre), 2)
        self.assertEqual(pre[0]["hooks"][0]["command"], "echo mine")
        self.assertEqual(len(data["hooks"]["PostToolUse"]), 1)
        self.assertFalse(install_claude_hooks.plan(self.wt, home=self.home)["changed"])

    def test_scope_and_flag_paths_go_into_project_env(self):
        flags = os.path.join(self.home, ".conductor", "flags.jsonl")
        install_claude_hooks.apply(self.wt, home=self.home, scope_file="/abs/scope.json", flags_path=flags)
        with open(self.settings) as f:
            data = json.load(f)
        self.assertEqual(data["env"]["CONDUCTOR_SCOPE_FILE"], "/abs/scope.json")
        self.assertEqual(data["env"]["CONDUCTOR_HOOK_FLAGS"], flags)

    def test_remove_restores_the_users_own_entries(self):
        os.makedirs(os.path.dirname(self.settings))
        existing = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
        with open(self.settings, "w") as f:
            json.dump(existing, f)
        install_claude_hooks.apply(self.wt, home=self.home, scope_file="/abs/scope.json")
        install_claude_hooks.remove(self.wt, home=self.home)
        with open(self.settings) as f:
            self.assertEqual(json.load(f), existing)

    def test_remove_deletes_a_file_we_created(self):
        install_claude_hooks.apply(self.wt, home=self.home)
        install_claude_hooks.remove(self.wt, home=self.home)
        self.assertFalse(os.path.exists(self.settings))

    def test_refuses_the_users_global_settings(self):
        for target in (self.home, os.path.join(self.home, ".claude")):
            with self.assertRaises(install_claude_hooks.InstallError):
                install_claude_hooks.apply(target, home=self.home)
        link = os.path.join(self.root, "link")
        os.symlink(os.path.join(self.home, ".claude"), link)
        with self.assertRaises(install_claude_hooks.InstallError):
            install_claude_hooks.apply(link, home=self.home)
        self.global_unchanged()

    def test_refuses_when_settings_dir_resolves_to_global(self):
        os.symlink(os.path.join(self.home, ".claude"), os.path.join(self.wt, ".claude"))
        with self.assertRaises(install_claude_hooks.InstallError):
            install_claude_hooks.apply(self.wt, home=self.home)
        self.global_unchanged()

    def test_refuses_a_non_worktree_and_broken_json(self):
        plain = os.path.join(self.root, "plain")
        os.makedirs(plain)
        with self.assertRaises(install_claude_hooks.InstallError):
            install_claude_hooks.apply(plain, home=self.home)
        os.makedirs(os.path.dirname(self.settings))
        with open(self.settings, "w") as f:
            f.write("{broken")
        with self.assertRaises(install_claude_hooks.InstallError):
            install_claude_hooks.apply(self.wt, home=self.home)
        with open(self.settings) as f:
            self.assertEqual(f.read(), "{broken")

    def test_local_flag_targets_settings_local_json(self):
        result = install_claude_hooks.apply(self.wt, home=self.home, local=True)
        self.assertEqual(result["path"], os.path.join(self.wt, ".claude", "settings.local.json"))
        self.assertFalse(os.path.exists(self.settings))

    def test_installed_command_really_blocks_when_run_through_a_shell(self):
        install_claude_hooks.apply(self.wt, home=self.home, flags_path=os.path.join(self.home, ".conductor", "flags.jsonl"))
        with open(self.settings) as f:
            cmd = json.load(f)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        payload = {"session_id": "s", "cwd": self.wt, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": "git merge main"}}
        env = {"PATH": os.environ["PATH"], "HOME": self.home, "CLAUDE_PROJECT_DIR": self.wt}
        proc = subprocess.run(cmd, shell=True, input=json.dumps(payload), capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_cli_dry_run_then_apply(self):
        script = os.path.join(ROOT, "bin", "install-claude-hooks")
        env = {"PATH": os.environ["PATH"], "HOME": self.home}
        dry = subprocess.run([sys.executable, script, self.wt], capture_output=True, text=True, env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("dry run", dry.stdout.lower())
        self.assertFalse(os.path.exists(self.settings))
        done = subprocess.run([sys.executable, script, self.wt, "--apply"], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.exists(self.settings))
        refused = subprocess.run([sys.executable, script, self.home, "--apply"], capture_output=True, text=True, env=env)
        self.assertEqual(refused.returncode, 2)
        self.global_unchanged()


if __name__ == "__main__":
    unittest.main()
