"""One files_in_scope matcher for the Claude hooks and report-check, and the run's own writable paths."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

from conductor_orca import report

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "hooks", "claude-code"))
import guard_rules  # noqa: E402

SCOPE = ["docs/infistar-fallback.md", "proposals/infistar/**"]
RUN_ID = "31ec56fc-d13f-4bab-a4eb-a736849f67e5"
GIT_ENV = dict(os.environ, GIT_ALLOW_PROTOCOL="none")


class Box(unittest.TestCase):
    def setUp(self):
        root = os.path.realpath(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = os.path.join(root, "home")
        self.wt = os.path.join(root, "wt")
        self.dispatch = os.path.join(self.home, ".conductor", "claude-dispatch", RUN_ID)
        self.scratch = os.path.join(self.dispatch, "scratch")
        self.checkpoints = os.path.join(self.home, ".conductor", "checkpoints")
        self.checkpoint = os.path.join(self.checkpoints, RUN_ID + ".md")
        self.outside = os.path.join(root, "outside")
        for path in (self.wt, self.scratch, self.outside):
            os.makedirs(path)
        subprocess.run(["git", "init", "-q", self.wt], check=True, env=GIT_ENV)
        self.scope_file = os.path.join(self.dispatch, "scope.json")
        self.scope(SCOPE)
        self.env = {"HOME": self.home, "PATH": os.environ["PATH"], "CONDUCTOR_SCOPE_FILE": self.scope_file,
                    "CONDUCTOR_SCOPE_MODE": "exact", "CONDUCTOR_SCOPE_REQUIRED": "1", "CONDUCTOR_DISPATCH_ID": RUN_ID,
                    "CONDUCTOR_SCRATCH_DIR": self.scratch}

    def scope(self, entries):
        with open(self.scope_file, "w") as handle:
            json.dump({"schema_version": 1, "files_in_scope": entries}, handle)
        os.chmod(self.scope_file, 0o600)

    def flags(self, tool, **tool_input):
        payload = {"session_id": "s", "cwd": self.wt, "hook_event_name": "PreToolUse", "tool_name": tool,
                   "tool_input": tool_input}
        return [f["flag"] for f in guard_rules.evaluate_pre(payload, self.env)]

    def write(self, path):
        return self.flags("Write", file_path=path, content="x\n")

    def bash(self, command):
        return self.flags("Bash", command=command)


class GlobScopeTest(Box):
    def test_a_glob_covers_files_in_directories_that_do_not_exist_yet(self):
        for rel in ("proposals/infistar/credit.example.yml", "proposals/infistar/deep/er/new.yml"):
            self.assertEqual(self.write(os.path.join(self.wt, rel)), [], rel)
            self.assertEqual(self.bash("echo x > " + rel), [], rel)
        self.assertFalse(os.path.exists(os.path.join(self.wt, "proposals")))

    def test_the_glob_stays_inside_its_directory(self):
        for rel in ("proposals/other/a.yml", "proposals/infistarx/a.yml", "proposals/infistar",
                    "proposals/infistar/../../secrets.txt", "docs/infistar-fallback.md.bak"):
            self.assertEqual(self.write(os.path.join(self.wt, rel)), ["file_out_of_scope"], rel)

    def test_a_symlink_out_of_the_glob_is_judged_by_where_it_points(self):
        os.makedirs(os.path.join(self.wt, "proposals", "infistar"))
        os.symlink(self.outside, os.path.join(self.wt, "proposals", "infistar", "out"))
        self.assertEqual(self.write(os.path.join(self.wt, "proposals/infistar/out/a")), ["file_out_of_scope"])

    def test_post_check_accepts_new_files_under_the_glob(self):
        os.makedirs(os.path.join(self.wt, "proposals", "infistar", "new"))
        for rel in ("proposals/infistar/new/a.yml", "stray.txt"):
            with open(os.path.join(self.wt, rel), "w") as handle:
                handle.write("x\n")
        payload = {"session_id": "s", "cwd": self.wt, "hook_event_name": "PostToolUse", "tool_name": "Bash",
                   "tool_input": {"command": "true"}}
        [finding] = guard_rules.evaluate_post(payload, self.env)
        self.assertEqual(finding["paths"], ["stray.txt"])


class SharedMatcherTest(Box):
    CASES = [("proposals/infistar/a/b.yml", True), ("docs/infistar-fallback.md", True), ("docs/other.md", False),
             ("proposals/infistar/../../x", False), ("/proposals/infistar/a", False), ("./proposals/infistar/a", False),
             ("proposals/infistar//a", False)]

    def test_hooks_and_report_check_call_the_same_function(self):
        from conductor_orca import scope
        self.assertIs(guard_rules._scope, scope)
        self.assertIs(report.scope_rules, scope)
        for path, expected in self.CASES:
            self.assertEqual(scope.matches(path, SCOPE), expected, path)
            self.assertEqual(guard_rules.scope_match(path, SCOPE, {}), expected, path)

    def test_wildcards(self):
        from conductor_orca import scope
        self.assertTrue(scope.matches("README.md", ["*.md"]))
        self.assertFalse(scope.matches("docs/a.md", ["*.md"]))
        self.assertTrue(scope.matches("docs/a.md", ["**/*.md"]))
        self.assertTrue(scope.matches("a/b1.py", ["a/b?.py"]))
        self.assertFalse(scope.matches("src/a.ts/x", ["src/a.ts"]), "a literal entry stays one file")
        self.assertFalse(scope.matches("src/a.ts", ["src/"]), "a directory needs dir/**")
        self.assertTrue(scope.matches("app/[id].tsx", ["app/[id].tsx"]))

    def report_check(self, files_changed):
        spec = {"schema_version": 1, "task": "T", "profile": "p", "repo": "r", "role": "implement",
                "budget": {"max_cost_usd": 1, "max_time": "1m"}, "files_in_scope": SCOPE, "context_pack": "", "rules": "r",
                "criteria": [{"id": "c1", "text": "t", "level": "e2e", "test": "t"}]}
        worker = {"schema_version": 1, "result": "done", "criteria": [{"id": "c1", "status": "met"}],
                  "files_changed": files_changed, "tests_added": 0, "tests_removed": 0, "risks": [],
                  "nano_brain_queries": 0}
        result = report.check_report(worker, spec, self.wt, "HEAD")
        return [(e["code"], e.get("path")) for e in result["errors"]]

    def test_report_check_accepts_what_the_hook_accepted(self):
        subprocess.run(["git", "-C", self.wt, "-c", "user.name=F", "-c", "user.email=f@example.test",
                        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                        "commit", "-q", "--allow-empty", "-m", "base"], check=True, env=GIT_ENV)
        new = "proposals/infistar/new/a.yml"
        os.makedirs(os.path.join(self.wt, os.path.dirname(new)))
        with open(os.path.join(self.wt, new), "w") as handle:
            handle.write("x\n")
        self.assertEqual(self.report_check([new]), [])
        sneaky = "proposals/infistar/../../secrets.txt"
        self.assertEqual(self.report_check([new, sneaky]), [("file_out_of_scope", sneaky)])


class RunPathsTest(Box):
    """The run's checkpoint and scratch are writable whatever the scope list says."""

    def broken_scopes(self):
        yield "listed", lambda: self.scope(SCOPE)
        yield "read-only task", lambda: self.scope([])
        yield "unreadable", lambda: os.unlink(self.scope_file)

    def test_checkpoint_and_scratch_are_always_writable(self):
        for name, arrange in self.broken_scopes():
            arrange()
            for path in (self.checkpoint, os.path.join(self.scratch, "new", "log.txt")):
                with self.subTest(name, path=path):
                    self.assertEqual(self.write(path), [])
                    self.assertEqual(self.bash("echo x >> '%s'" % path), [])

    def test_only_this_runs_checkpoint(self):
        other = os.path.join(self.checkpoints, "00000000-0000-0000-0000-000000000000.md")
        for path in (other, self.checkpoint + ".bak", os.path.join(self.checkpoints, "sub", RUN_ID + ".md"),
                     os.path.join(self.home, ".conductor", "orca-ledger.jsonl")):
            self.assertEqual(self.write(path), ["file_out_of_scope"], path)
        for value in ("ctx_123", "../" + RUN_ID, ""):
            self.env["CONDUCTOR_DISPATCH_ID"] = value
            self.assertEqual(self.write(self.checkpoint), ["file_out_of_scope"], value)

    def test_links_cannot_widen_either_path(self):
        os.makedirs(self.checkpoints)
        os.symlink(os.path.join(self.outside, "target"), self.checkpoint)
        self.assertEqual(self.write(self.checkpoint), ["file_out_of_scope"])
        os.symlink(self.outside, os.path.join(self.scratch, "out"))
        self.assertEqual(self.write(os.path.join(self.scratch, "out", "a")), ["file_out_of_scope"])
        os.unlink(os.path.join(self.scratch, "out"))
        os.rmdir(self.scratch)
        os.symlink(self.outside, self.scratch)
        self.assertEqual(self.write(os.path.join(self.outside, "a")), ["file_out_of_scope"],
                         "a link planted at the scratch path allows nothing new")

    def test_scratch_cannot_reach_the_scope_list_or_the_worktree(self):
        self.assertEqual(self.write(os.path.join(self.scratch, "..", "scope.json")), ["guard_tamper"])
        self.scope([])
        self.env["CONDUCTOR_SCRATCH_DIR"] = self.wt
        self.assertEqual(self.write(os.path.join(self.wt, "src", "a.py")), ["file_out_of_scope"])


if __name__ == "__main__":
    unittest.main()
