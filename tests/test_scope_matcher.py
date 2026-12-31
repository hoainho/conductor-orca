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
        self.run_file = os.path.join(self.dispatch, "run.json")
        self.run_record(self.checkpoint)
        self.env = {"HOME": self.home, "PATH": os.environ["PATH"], "CONDUCTOR_SCOPE_FILE": self.scope_file,
                    "CONDUCTOR_SCOPE_MODE": "exact", "CONDUCTOR_SCOPE_REQUIRED": "1", "CONDUCTOR_DISPATCH_ID": RUN_ID,
                    "CONDUCTOR_SCRATCH_DIR": self.scratch, "CONDUCTOR_RUN_FILE": self.run_file}

    def run_record(self, checkpoint, run_id=RUN_ID, mode=0o600):
        with open(self.run_file, "w") as handle:
            json.dump({"schema_version": 1, "dispatch_id": run_id, "checkpoint": checkpoint}, handle)
        os.chmod(self.run_file, mode)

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

    # (scope entries, repo-relative path, may it be written). Both gates must give this answer, in every scope mode.
    GATE_CASES = [
        (["src"], "src/a.ts", False), (["src/"], "src/a.ts", False), (["src/**"], "src/a.ts", True),
        (["src/*"], "src/deep/a.ts", False), (["src/a.ts"], "src/a.ts", True), (["./src/a.ts"], "src/a.ts", False),
        (["src//a.ts"], "src/a.ts", False), (["src/a.ts", "lib/"], "src/a.ts", False),
        (["src/**", "../x"], "src/a.ts", False), (["/abs", "src/**"], "src/a.ts", False),
        (["**/*.md"], "docs/a.md", True), (["*.md"], "docs/a.md", False),
        ([" "], " ", False), (["  ", "\t"], "  ", False), ([""], "src/a.ts", False),
        ([" ", "src/a.ts"], "src/a.ts", False), ([" a.txt "], " a.txt ", True)]

    def test_both_gates_give_the_same_answer(self):
        self.commit_base()
        for entries, rel, allowed in self.GATE_CASES:
            path = os.path.join(self.wt, rel)
            self.scope(entries)
            for mode in ("exact", "glob"):
                with self.subTest(entries=entries, path=rel, gate="hook", mode=mode):
                    self.env["CONDUCTOR_SCOPE_MODE"] = mode
                    self.assertEqual(self.write(path) == [], allowed)
            with self.subTest(entries=entries, path=rel, gate="report-check"):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as handle:
                    handle.write("x\n")
                self.assertEqual(self.report_check([rel], entries) == [], allowed)
                os.unlink(path)

    def commit_base(self):
        subprocess.run(["git", "-C", self.wt, "-c", "user.name=F", "-c", "user.email=f@example.test",
                        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                        "commit", "-q", "--allow-empty", "-m", "base"], check=True, env=GIT_ENV)

    def report_check(self, files_changed, entries=SCOPE):
        spec = {"schema_version": 1, "task": "T", "profile": "p", "repo": "r", "role": "implement",
                "budget": {"max_cost_usd": 1, "max_time": "1m"}, "files_in_scope": entries, "context_pack": "", "rules": "r",
                "criteria": [{"id": "c1", "text": "t", "level": "e2e", "test": "t"}]}
        worker = {"schema_version": 1, "result": "done", "criteria": [{"id": "c1", "status": "met"}],
                  "files_changed": files_changed, "tests_added": 0, "tests_removed": 0, "risks": [],
                  "nano_brain_queries": 0}
        result = report.check_report(worker, spec, self.wt, "HEAD")
        return [(e["code"], e.get("path")) for e in result["errors"]]

    def test_report_check_accepts_what_the_hook_accepted(self):
        self.commit_base()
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

    def test_a_moved_checkpoint_root_is_read_from_the_run_file(self):
        moved = os.path.join(self.outside, "ledger", "checkpoints", RUN_ID + ".md")
        self.run_record(moved)
        self.assertEqual(self.write(moved), [])
        self.assertEqual(self.bash("echo x >> '%s'" % moved), [])
        self.assertEqual(self.write(self.checkpoint), ["file_out_of_scope"], "no guessed path")

    def test_a_run_file_that_cannot_be_trusted_names_no_checkpoint(self):
        evil = os.path.join(self.outside, "notes.md")
        for name, arrange in (("not this run's name", lambda: self.run_record(evil)),
                              ("another run", lambda: self.run_record(self.checkpoint, run_id="x")),
                              ("group writable", lambda: self.run_record(self.checkpoint, mode=0o620)),
                              ("missing", lambda: os.unlink(self.run_file))):
            with self.subTest(name):
                arrange()
                self.assertEqual(self.write(evil), ["file_out_of_scope"])
                self.assertEqual(self.write(self.checkpoint), ["file_out_of_scope"])
        del self.env["CONDUCTOR_RUN_FILE"]
        self.assertEqual(self.write(self.checkpoint), ["file_out_of_scope"])

    def test_the_run_file_is_guarded(self):
        self.assertEqual(self.write(self.run_file), ["guard_tamper"])

    def victim(self):
        path = os.path.join(self.outside, "victim")
        with open(path, "w") as handle:
            handle.write("keep\n")
        return path

    def test_hard_linked_run_files_are_not_overwritten(self):
        victim = self.victim()
        os.makedirs(self.checkpoints)
        inside = os.path.join(self.scratch, "log.txt")
        for path in (self.checkpoint, inside):
            os.link(victim, path)
            with self.subTest(path=path):
                self.assertEqual(self.write(path), ["file_out_of_scope"])
                for command in ("echo x > '%s'", "echo x >> '%s'", "echo x | tee '%s'", "truncate -s 0 '%s'"):
                    self.assertEqual(self.bash(command % path), ["file_out_of_scope"], command)
        for command in ("cp '%s' '%s/'" % (os.path.join(self.wt, "log.txt"), self.scratch),
                        "cp log.txt '%s'" % self.scratch):
            self.assertIn("file_out_of_scope", self.bash(command), command)
        self.assertEqual(self.bash("rm '%s'" % inside), [], "removing one name changes no other file")
        renamed = inside + ".2"
        self.assertIn("file_out_of_scope", self.bash("mv '%s' '%s' && echo x > '%s'" % (inside, renamed, renamed)),
                      "a rename must not carry the link to a name the guard has not seen yet")

    def test_links_are_not_created_through_the_run_paths(self):
        victim = self.victim()
        os.makedirs(self.checkpoints)
        name = os.path.join(self.scratch, "x")
        for command in ("ln '%s' '%s'" % (victim, name), "ln -s '%s' '%s'" % (victim, name),
                        "ln -sf '%s' '%s'" % (victim, self.checkpoint), "link '%s' '%s'" % (victim, name),
                        "cp -l '%s' '%s'" % (victim, name), "cp -as '%s' '%s'" % (victim, name),
                        "cp --link '%s' '%s'" % (victim, name), "ln -t '%s' log.txt" % self.scratch,
                        "ln --target-directory='%s' log.txt" % self.scratch,
                        "ln '%s' '%s' && echo x > '%s'" % (victim, name, name)):
            with self.subTest(command=command):
                self.scope(["log.txt"])
                self.assertIn("file_out_of_scope", self.bash(command))
        self.assertEqual(self.bash("cp log.txt '%s'" % name), [], "a plain copy into scratch is still fine")

    def tree(self, root, *files):
        for rel in files:
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as handle:
                handle.write("new\n")
        return root

    RECURSIVE = ("cp -R src/. '%s'", "cp -r src/deep '%s'", "cp -a src/. '%s'", "cp -pR src/. '%s'",
                 "cp --recursive src/. '%s'")

    def destinations(self):
        yield "scratch", os.path.join(self.scratch, "out")
        yield "worktree glob", os.path.join(self.wt, "proposals", "infistar", "out")

    def test_a_recursive_copy_checks_every_existing_leaf(self):
        victim = self.victim()
        self.tree(os.path.join(self.wt, "src"), "deep/leaf")
        for where, dest in self.destinations():
            self.tree(dest, "deep/other")
            for command in self.RECURSIVE:
                with self.subTest("no links", where=where, command=command):
                    self.assertEqual(self.bash(command % dest), [])
            leaf = os.path.join(dest, "deep", "leaf")
            for kind, plant in (("hard link", os.link), ("symlink", os.symlink)):
                plant(victim, leaf)
                for command in self.RECURSIVE:
                    with self.subTest(kind, where=where, command=command):
                        self.assertIn("file_out_of_scope", self.bash(command % dest))
                os.unlink(leaf)
            os.link(victim, leaf)
            with self.subTest("GNU target directory", where=where):
                self.assertIn("file_out_of_scope", self.bash("cp -R -t '%s' src/deep" % dest))
            os.unlink(leaf)
            os.symlink(self.outside, os.path.join(dest, "deep", "dir"))
            with self.subTest("directory symlink", where=where):
                self.assertIn("file_out_of_scope", self.bash("cp -R src/. '%s'" % dest))
            os.unlink(os.path.join(dest, "deep", "dir"))

    def test_a_destination_the_shell_expands_is_checked_or_refused(self):
        # Round 2 review, item 3: the literal name does not exist, so it looked like a fresh scratch path (or a glob
        # covered by the scope) while the shell writes into a real tree that holds a link to a file outside.
        victim = self.victim()
        self.tree(os.path.join(self.wt, "src"), "deep/leaf")
        trees = (("scratch", self.scratch, "'%s'" % self.scratch),
                 ("worktree glob", os.path.join(self.wt, "proposals", "infistar"), "proposals/infistar"))
        for where, root, quoted in trees:
            dest = self.tree(os.path.join(root, "out"), "deep/other")
            for kind, plant in (("hard link", os.link), ("symlink", os.symlink)):
                plant(victim, os.path.join(dest, "deep", "leaf"))
                for spelled in ("o*", "o?t", "[o]ut", "{out,none}", "$NAME", "`echo out`"):
                    for command in ("cp -R src/. %s/%s", "cp -R -t %s/%s src/deep"):
                        with self.subTest(kind, where=where, command=command % (quoted, spelled)):
                            self.assertIn("file_out_of_scope", self.bash(command % (quoted, spelled)))
                os.unlink(os.path.join(dest, "deep", "leaf"))
        os.link(victim, os.path.join(self.scratch, "log.txt"))
        with self.subTest("a plain copy onto an expanded scratch name"):
            self.assertIn("file_out_of_scope", self.bash("cp log.txt '%s'/lo*" % self.scratch))
        with self.subTest("a redirect onto an expanded scratch name"):
            self.assertIn("file_out_of_scope", self.bash("echo x > '%s'/l?g.txt" % self.scratch))
        os.unlink(os.path.join(self.scratch, "log.txt"))
        self.assertEqual(self.bash("cp -R src/. '%s/out'" % self.scratch), [], "a named destination is still fine")

    def test_a_recursive_copy_after_an_unresolved_cwd_is_refused(self):
        # Round 3 review, item 3: a relative tree is only known when the directory it starts from is.
        self.scope(["**"])
        self.tree(os.path.join(self.wt, "src"), "deep/leaf")
        self.tree(os.path.join(self.wt, "sub"), "keep")
        unresolved = (
            'cd "$DIR" && cp -R ../src/. out', "cd s?b && cp -R ../src/. out", "cd `echo sub`; cp -R src/. out",
            'cd "$(echo sub)"; cp -R src/. out', "cd - && cp -R src/. out", "cd && cp -R src/. out",
            "cd -P sub && cp -R ../src/. out", "cd ~+/sub && cp -R ../src/. out", "cd nowhere; cp -R src/. out",
            "pushd sub && cp -R ../src/. out", "popd; cp -R src/. out", "(cd sub) && cp -R src/. out",
            "{ cd sub; cp -R src/. out; }", "cd sub || cp -R src/. out", "true || cd sub; cp -R src/. out",
            "false && cd sub; cp -R src/. out", "cd sub | cat; cp -R src/. out", "cd sub & cp -R src/. out",
            "bash -c 'cd sub'; cp -R src/. out", "eval \"$STEP\"; cp -R src/. out", ". ./env.sh && cp -R src/. out",
            "source env.sh; cp -R src/. out", "CDPATH=/x cd sub && cp -R ../src/. out",
            "env --chdir=sub cp -R ../src/. out", "env -C sub cp -R ../src/. out", 'cd "$DIR"; cp -R -t out src/deep',
            "cd \"$DIR\"; cd sub && cp -R ../src/. out", "cp -R src/. ~+/out",
        )
        for command in unresolved:
            with self.subTest(command=command):
                self.assertIn("file_out_of_scope", self.bash(command))
        with self.subTest("relative source into scratch"):
            self.assertIn("file_out_of_scope", self.bash("cd \"$DIR\" && cp -R src '%s/new'" % self.scratch))
        resolved = (
            "cd sub && cp -R ../src/. out", "cd sub; cp -R ../src/. out", "cd sub\ncp -R ../src/. out",
            "mkdir -p x && cd sub && cp -R ../src/. out", "cp -R src/. out && cd \"$DIR\"",
            'cd "$DIR" && cp -R src/. \'%s/new\'' % self.wt, 'cd "$DIR"; cd \'%s/sub\' && cp -R ../src/. out' % self.wt,
            'cd "$DIR"; cp notes.txt other.txt',
        )
        for command in resolved:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), [])
        self.tree(os.path.join(self.wt, "sub", "inner"), "keep")
        os.symlink(os.path.join("sub", "inner"), os.path.join(self.wt, "alias"))
        with self.subTest("the shell takes .. after a link by name, the filesystem by target"):
            self.assertIn("file_out_of_scope", self.bash("cd alias/.. && cp -R src/. out"))

    def test_a_recursive_copy_creates_no_link_in_scratch(self):
        src = self.tree(os.path.join(self.wt, "src"), "deep/leaf")
        os.symlink(self.victim(), os.path.join(src, "deep", "out"))
        os.symlink("src", os.path.join(self.wt, "alias"))
        for command in ("cp -R src '%s'", "cp -a src/. '%s/new'", "cp -R alias '%s/new'",
                        "cp -R no-such-dir '%s/new'", 'cp -R "$SOMEWHERE" \'%s/new\''):
            with self.subTest(command=command):
                self.assertIn("file_out_of_scope", self.bash(command % self.scratch))
        os.unlink(os.path.join(src, "deep", "out"))
        self.assertEqual(self.bash("cp -R src/de* '%s/new'" % self.scratch), [])

    def test_a_directory_holding_links_is_not_renamed_inside_scratch(self):
        old = self.tree(os.path.join(self.scratch, "old"), "a")
        self.assertEqual(self.bash("mv '%s' '%s2'" % (old, old)), [])
        os.link(self.victim(), os.path.join(old, "leaf"))
        self.assertIn("file_out_of_scope", self.bash("mv '%s' '%s2' && cp -R src/. '%s2'" % (old, old, old)))
        self.assertEqual(self.bash("rm -r '%s'" % old), [], "removing names changes no other file")

    def test_delete_patterns_are_allowed_only_at_the_end_of_own_scratch_paths(self):
        parent = os.path.join(self.scratch, "film")
        os.mkdir(parent)
        for suffix in ("plate_*.png", "plate_?.png", "plate_[ab].png", "{first,last}.png", "*"):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.bash("rm -f '%s'/%s" % (parent, suffix)), [])
        self.assertIn("file_out_of_scope", self.bash("cd '%s' && rm -f ./plate_*.png" % parent))

    def test_delete_patterns_cannot_leave_scratch_or_target_dot_entries(self):
        parent = os.path.join(self.scratch, "film")
        os.mkdir(parent)
        os.symlink(self.outside, os.path.join(parent, "escape"))
        other = os.path.join(os.path.dirname(self.dispatch), "other", "scratch")
        os.makedirs(other)
        os.mkdir(self.scratch + "-keep")
        for pattern in (f"{parent}/escape/*", f"{parent}/{{a,../../x}}", "$X/*", f"{parent}/*/x",
                        f"{parent}/.*", f"{parent}/.?", f"{parent}/.[^a]", f"{parent}/.[a[:punct:]]",
                        f"{parent}/{{.,frames}}", f"{parent}/{{frames,..}}", f"{parent}/.cache*",
                        f"{other}/*", f"{self.scratch}-keep/*", f"{parent}/**",
                        f"{parent}/$X*", f"{parent}/`pwd`*", f"{parent}/`echo x`*", "~/x/*"):
            with self.subTest(pattern=pattern):
                self.assertIn("file_out_of_scope", self.bash("rm -f " + pattern))
        relative = os.path.relpath(parent, self.wt)
        self.assertIn("file_out_of_scope", self.bash("cd \"$X\" && rm -f %s/*.png" % relative))
        for command in ("touch %s/*.png", "cp note %s/*.png", "mv note %s/*.png", "ln -s note %s/*.png"):
            with self.subTest(command=command):
                self.assertIn("file_out_of_scope", self.bash(command % parent))

    def test_relative_delete_patterns_are_never_granted_scratch_access(self):
        parent = os.path.join(self.scratch, "film")
        self.tree(parent, "build/image.png")
        os.mkdir(os.path.join(self.wt, "src"))
        os.mkdir(os.path.join(self.outside, "film"))
        os.symlink(os.path.join(parent, "build"), os.path.join(self.wt, "src/link"))
        for command in (
            "cd src/link && cd .. && cd .. && rm -rf ./*",
            f"cd {parent} && env -C {self.outside} bash -c 'rm -rf ./*'",
            f"cd {parent}; chdir {self.wt}; rm -rf ./*",
            f"cd {parent} && true & rm -rf ./*",
            f"cd {self.scratch}; export CDPATH={self.outside}; cd film && rm -f ./*",
        ):
            with self.subTest(command=command):
                self.assertIn("file_out_of_scope", self.bash(command))

    def test_delete_patterns_do_not_use_a_partially_tokenized_word(self):
        parent = os.path.join(self.scratch, "film")
        os.mkdir(parent)
        for suffix in ("*(:h:h:h)", "*(|x)/../../..", "*(|x)/", "*<->/dev/../..", "*<(true)/../.."):
            with self.subTest(suffix=suffix):
                self.assertIn("file_out_of_scope", self.bash(f"rm -rf {parent}/{suffix}"))
        self.assertIn("guard_tamper", self.bash("rm -f .git/config(|x)"))

    def test_delete_patterns_do_not_select_a_nested_worktree(self):
        self.wt = os.path.join(self.scratch, "wt")
        subprocess.run(["git", "init", "-q", self.wt], check=True, env=GIT_ENV)
        self.assertIn("file_out_of_scope", self.bash(f"rm -rf {self.scratch}/w*"))

    def test_scratch_pattern_refusal_explains_how_to_retry(self):
        command = f"mkdir -p {self.scratch}/new && rm -f {self.scratch}/new/*.png"
        [finding] = guard_rules.evaluate_pre({"cwd": self.wt, "tool_name": "Bash",
                                             "tool_input": {"command": command}}, self.env)
        self.assertEqual(finding["flag"], "file_out_of_scope")
        for phrase in ("absolute path", "final component", "separately"):
            self.assertIn(phrase, finding["reason"])
        self.assertNotIn("widen", finding["reason"])

    def test_scratch_cannot_reach_the_scope_list_or_the_worktree(self):
        self.assertEqual(self.write(os.path.join(self.scratch, "..", "scope.json")), ["guard_tamper"])
        self.scope([])
        self.env["CONDUCTOR_SCRATCH_DIR"] = self.wt
        self.assertEqual(self.write(os.path.join(self.wt, "src", "a.py")), ["file_out_of_scope"])


if __name__ == "__main__":
    unittest.main()
