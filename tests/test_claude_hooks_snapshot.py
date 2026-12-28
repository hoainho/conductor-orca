"""Snapshot regressions through the guard's PreToolUse and PostToolUse entry points."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from time import monotonic, process_time
from unittest.mock import patch

from tests.test_claude_hooks import GIT_ID, Sandbox, flag_writer, guard_rules


STRONG = "def test_cart():\n    assert cart() == 3\n"
WEAK = "def test_cart():\n    pass\n"


class SnapshotCacheTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox({
            "repo": {"init_branch": "feature/work", "commit": {"src/a.py": "initial\n"}},
            "env": {"CONDUCTOR_FILES_IN_SCOPE": "src/a.py,zz/**"},
            "payload": {"session_id": "snapshot", "cwd": "{WT}", "tool_name": "Bash", "tool_input": {"command": "pwd"}},
        })
        self.addCleanup(shutil.rmtree, self.box.root)
        self.wt = Path(self.box.wt)
        self.rogue = self.wt / "rogue.txt"
        self.rogue.write_bytes(b"before")
        self.state_name = "calls-" + flag_writer.session_token(self.box.payload["session_id"])

    def event(self, phase, call_id, **extra):
        payload = dict(self.box.payload, hook_event_name=phase, tool_use_id=call_id, **extra)
        code, out, err = self.box.run(event=phase, payload=payload)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)["reason"] if out else ""

    def pre(self, call_id, **extra):
        self.assertEqual(self.event("PreToolUse", call_id, **extra), "")

    def post(self, call_id, **extra):
        return self.event("PostToolUse", call_id, **extra)

    def git(self, *args):
        return subprocess.run(["git", *GIT_ID, *args], cwd=self.wt, env=self.box.env,
                              check=True, capture_output=True, text=True).stdout.strip()

    def put(self, rel, text):
        path = self.wt / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def commit(self, *paths):
        self.git("add", "--", *paths)
        self.git("commit", "-qm", "fixture")

    def assert_flag_paths(self, flag, *paths):
        self.assertEqual(self.box.flag_lines()[-1]["flag"], flag)
        self.assertEqual(self.box.flag_lines()[-1]["paths"], list(paths))

    def budget(self, bytes_, files=100):
        for name, value in (("SNAPSHOT_READ_BYTES", bytes_), ("SNAPSHOT_READ_FILES", files)):
            patcher = patch.object(guard_rules, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_unchanged_files_are_not_reread_and_post_enumerates_once(self):
        self.pre("observe")
        with patch("hashlib.sha1", wraps=hashlib.sha1) as sha, patch.object(
            guard_rules._report, "git_changes", wraps=guard_rules._report.git_changes
        ) as changes:
            self.assertEqual(self.post("observe"), "")
            self.assertEqual((sha.call_count, changes.call_count), (0, 1))
            self.pre("next")
            self.assertEqual(sha.call_count, 0)

    def test_content_changed_with_original_mtime_is_still_found(self):
        self.pre("rewrite")
        original = self.rogue.stat()
        self.rogue.write_bytes(b"change")
        os.utime(self.rogue, ns=(original.st_atime_ns, original.st_mtime_ns))
        now = self.rogue.stat()
        self.assertEqual((now.st_mtime_ns, now.st_size, now.st_ino), (original.st_mtime_ns, original.st_size, original.st_ino))
        self.assertNotEqual(now.st_ctime_ns, original.st_ctime_ns)
        self.assertIn("file_out_of_scope", self.post("rewrite"))

    def test_replacement_by_rename_with_same_size_is_found(self):
        original = self.rogue.stat()
        self.pre("rename")
        replacement = self.wt / "temp"
        replacement.write_bytes(b"change")
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
        replacement.replace(self.rogue)
        self.assertNotEqual(original.st_ino, self.rogue.stat().st_ino)
        self.assertIn("file_out_of_scope", self.post("rename"))

    def test_touch_of_previously_hashed_file_is_not_a_change(self):
        self.pre("touch")
        original = self.rogue.stat()
        os.utime(self.rogue, ns=(original.st_atime_ns, original.st_mtime_ns - 1_000_000_000))
        self.assertEqual(self.post("touch"), "")
        self.pre("next")
        self.assertEqual(self.box.flag_lines(), [])

    def test_metadata_only_edits_and_recreation_flag_but_warned_undo_does_not(self):
        self.budget(6)
        (self.wt / "a-fills-budget").write_bytes(b"abcdef")
        with patch("hashlib.sha1", wraps=hashlib.sha1) as sha:
            self.pre("rewrite")
            self.assertEqual(sha.call_count, 1)
        original = self.rogue.stat()
        self.rogue.write_bytes(b"change")
        os.utime(self.rogue, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertIn("rogue.txt", self.post("rewrite"))
        self.pre("delete")
        self.rogue.unlink()
        self.assertEqual(self.post("delete"), "")
        self.pre("recreate")
        self.rogue.write_bytes(b"change")
        self.assertIn("rogue.txt", self.post("recreate"))
        self.pre("quiet")
        self.assertEqual(self.post("quiet"), "")
        self.assertEqual([(r["flag"], r["decision"]) for r in self.box.flag_lines()], [
            ("snapshot_metadata_only", "note"), ("file_out_of_scope", "flag"),
            ("file_out_of_scope", "flag"),
        ])

    def test_file_modified_while_both_snapshots_are_over_budget_is_attributed(self):
        self.budget(0)
        self.pre("rewrite")
        original = self.rogue.stat()
        self.rogue.write_bytes(b"change")
        os.utime(self.rogue, ns=(original.st_atime_ns, original.st_mtime_ns))
        with patch("hashlib.sha1", wraps=hashlib.sha1) as sha:
            self.assertIn("rogue.txt", self.post("rewrite"))
            self.assertEqual(sha.call_count, 0)
        self.pre("second-session", session_id="other")
        self.assertEqual([r["session_id"] for r in self.box.flag_lines() if r["flag"] == "snapshot_metadata_only"],
                         ["snapshot", "other"])

    def test_restoring_a_dirty_test_to_base_does_not_flag_scope_or_weakening(self):
        self.box.env["CONDUCTOR_FILES_IN_SCOPE"] = "src/**"
        test = self.put("zz/test_cart.py", STRONG)
        self.commit("zz/test_cart.py")
        test.write_text(STRONG + "    assert other() == 4\n")
        self.pre("restore")
        self.git("checkout", "--", "zz/test_cart.py")
        self.assertEqual(self.post("restore"), "")

    def test_rollback_to_base_content_and_mode_is_not_flagged(self):
        self.box.env["CONDUCTOR_FILES_IN_SCOPE"] = "src/**"
        test = self.put("zz/test_cart.py", STRONG)
        self.commit("zz/test_cart.py")
        stronger = STRONG + "    assert other() == 4\n"
        self.pre("edit")
        test.write_text(stronger)
        self.assertIn("file_out_of_scope", self.post("edit"))

        self.pre("restore-wrong-mode")
        test.write_text(STRONG)
        test.chmod(0o755)
        reason = self.post("restore-wrong-mode")
        self.assertIn("file_out_of_scope", reason)
        self.assertIn("test_weakening", reason)

        self.pre("restore-both")
        self.git("checkout", "--", "zz/test_cart.py")
        self.assertEqual(self.post("restore-both"), "")

        self.pre("edit-again")
        test.write_text(stronger)
        self.post("edit-again")
        self.pre("stash")
        self.git("stash", "-q")
        self.assertEqual(self.post("stash"), "")

    def test_transient_deletion_only_flags_paths_not_already_warned(self):
        self.box.env["CONDUCTOR_FILES_IN_SCOPE"] = "src/**"
        unwarned = self.put("unwarned.txt", "same\n")
        own_test = self.put("test_own.py", STRONG)
        self.pre("create")
        warned = self.put("unwarned.txt.bak", "same\n")
        self.assertIn("file_out_of_scope", self.post("create"))

        self.pre("delete")
        for path in (unwarned, warned, own_test):
            path.unlink()
        reason = self.post("delete")
        self.assertIn("file_out_of_scope", reason)
        self.assertNotIn("test_weakening", reason)
        self.assert_flag_paths("file_out_of_scope", "test_own.py", "unwarned.txt")

    @patch.object(flag_writer, "SEEN_LIMIT", 1)
    def test_scope_warning_path_survives_eviction_of_the_finding(self):
        self.pre("first")
        warned = self.put("warned|path.txt", "first\n")
        self.assertIn("file_out_of_scope", self.post("first"))
        self.pre("second")
        self.put("another.txt", "second\n")
        self.assertIn("file_out_of_scope", self.post("second"))
        self.pre("undo")
        warned.unlink()
        self.assertEqual(self.post("undo"), "")

    def test_weakening_a_test_then_committing_in_one_call_still_flags(self):
        command = {"tool_input": {"command": "git commit -qam fixture"}}
        for kind in ("clean", "dirty"):
            with self.subTest(kind=kind):
                rel = "zz/test_" + kind + ".py"
                test = self.put(rel, STRONG)
                self.commit(rel)
                if kind == "dirty":
                    test.write_text(STRONG + "    assert other() == 4\n")
                self.pre(kind, **command)
                test.write_text(WEAK)
                self.commit(rel)
                self.assertIn("test_weakening", self.post(kind, **command))
                self.assert_flag_paths("test_weakening", rel)

    def test_dedupe_of_many_warned_paths_does_not_scan_the_history_per_key(self):
        paths = ["vendor/%05d.txt" % i for i in range(40000)]
        flag_writer.mark_seen("snapshot", ["file_out_of_scope|%s|one" % p for p in paths], env=self.box.env)
        again = ["file_out_of_scope|%s|two" % p for p in paths]
        started = process_time()
        self.assertEqual(flag_writer.peek_unseen("snapshot", again, env=self.box.env), again)
        self.assertLess(process_time() - started, 2)

    def test_test_replaced_with_unresolvable_link_is_weakening_after_unavailable(self):
        large = "x: 1\n" * (guard_rules.MAX_KEPT_TEXT // 5 + 1)
        big = self.put("zz/big.yml", large)
        closed = Path(self.box.root) / "closed"
        closed.mkdir()
        targets = {"loop": "test_loop.py"}
        if os.geteuid():
            targets["no_permission"] = closed / "test_cart.py"
        for kind in targets:
            self.put("zz/test_%s.py" % kind, STRONG)
            self.commit("zz/test_%s.py" % kind)
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        self.pre("unavailable")
        big.write_text(large + "# updated\n")
        self.assertIn("check_unavailable", self.post("unavailable"))
        for kind, target in targets.items():
            with self.subTest(kind=kind):
                test = self.wt / ("zz/test_%s.py" % kind)
                self.pre(kind)
                test.unlink()
                test.symlink_to(target)
                self.assertIn("test_weakening", self.post(kind))
                self.assert_flag_paths("test_weakening", "zz/test_%s.py" % kind)

    def upstream(self, edit):
        """Commit `edit` on origin/main without moving the worker's HEAD."""
        other = Path(self.box.root) / "upstream"
        self.git("worktree", "add", "-q", "--detach", str(other))
        edit(other)
        self.git("-C", str(other), "add", "-A")
        self.git("-C", str(other), "commit", "-qm", "upstream")
        self.git("update-ref", "refs/remotes/origin/main", self.git("-C", str(other), "rev-parse", "HEAD"))
        self.git("worktree", "remove", str(other))

    def head_move_boxes(self):
        """A fresh box per base mode: base test, out-of-scope files, one unpushed local commit, a newer origin/main."""
        for base in (False, True):
            self.setUp()
            strong = "".join("def test_%d():\n    assert cart(%d) == 3\n\n\n" % (i, i) for i in range(6))
            self.put("zz/test_cart.py", strong)
            self.put("zz/test_up.py", STRONG)
            self.put("lib/up.txt", "one\n")
            self.put("lib/removed.txt", "one\n")
            self.put("lib/swap", "one\n")
            self.put("zz/test_gone.py", STRONG)
            self.commit("zz", "lib")
            self.git("update-ref", "refs/remotes/origin/main", "HEAD")
            if base:
                self.box.env["CONDUCTOR_BASE_SHA"] = self.git("rev-parse", "HEAD")

            def edit(other):
                (other / "lib/up.txt").write_text("two\n")
                (other / "lib/new.txt").write_text("new\n")
                (other / "lib/removed.txt").unlink()
                (other / "zz/test_gone.py").unlink()
                (other / "lib/swap").unlink()  # a directory takes the place of the file
                (other / "lib/swap").mkdir()
                (other / "lib/swap/in.txt").write_text("new\n")
                (other / "zz/test_up.py").write_text(WEAK)
                (other / "zz/test_cart.py").write_text(strong.replace("cart(0) == 3", "cart(0) == 4"))
            self.upstream(edit)
            self.put("src/a.py", "local\n")
            self.put("zz/test_own.py", STRONG)
            self.commit("src", "zz/test_own.py")
            yield base, strong

    def test_files_from_remote_commits_are_not_charged_when_head_moves(self):
        moves = {
            "merge": [("merge", "-q", "--no-edit", "origin/main")],
            "rebase": [("rebase", "-q", "origin/main")],
            "rebase-pushed": [("rebase", "-q", "origin/main"), ("update-ref", "refs/remotes/origin/work", "HEAD")],
            "checkout": [("checkout", "-q", "origin/main")],
            "fast-forward": [("reset", "-q", "--hard", "HEAD~1"), ("merge", "-q", "--ff-only", "origin/main")],
        }
        for name, commands in moves.items():
            for base, _ in self.head_move_boxes():
                with self.subTest(move=name, base=base):
                    self.pre("move")
                    for command in commands:
                        self.git(*command)
                    self.assertEqual((self.wt / "lib/up.txt").read_text(), "two\n")
                    self.assertEqual(self.post("move"), "")
                    self.assertEqual(self.box.flag_lines(), [])
                    # The files that came in are the baseline of the next call.
                    self.pre("next")
                    self.put("lib/up.txt", "three\n")
                    self.assertIn("file_out_of_scope", self.post("next"))
                    self.assert_flag_paths("file_out_of_scope", "lib/up.txt")

    def test_worker_changes_are_charged_when_head_moves(self):
        merge = ("merge", "-q", "--no-edit", "origin/main")

        def weaken_commit(_):
            self.git(*merge)
            self.put("zz/test_own.py", WEAK)
            self.commit("zz/test_own.py")

        def weaken_amend(_):
            self.git("rebase", "-q", "origin/main")
            self.put("zz/test_own.py", WEAK)
            self.git("commit", "-qa", "--amend", "--no-edit")

        def amend_away(_):  # the amended commit no longer touches the test at all
            self.git("rm", "-q", "zz/test_own.py")
            self.git("commit", "-q", "--amend", "--no-edit")

        def weaken_commit_push(_):
            weaken_commit(_)
            self.git("update-ref", "refs/remotes/origin/work", "HEAD")

        def weaken_incoming(_):
            self.git(*merge)
            self.put("zz/test_cart.py", WEAK)

        def weaken_in_merge(strong):
            self.git("merge", "-q", "--no-commit", "origin/main")
            self.put("zz/test_cart.py", strong.replace("cart(0) == 3", "cart(0) == 4").replace("    assert cart(5) == 3\n", "    pass\n"))
            self.commit("zz/test_cart.py")

        def scope_commit(_):
            self.git(*merge)
            self.put("lib/up.txt", "mine\n")
            self.commit("lib/up.txt")

        for change, flag, path in (
            (weaken_commit, "test_weakening", "zz/test_own.py"),
            (weaken_amend, "test_weakening", "zz/test_own.py"),
            (amend_away, "test_weakening", "zz/test_own.py"),
            (weaken_commit_push, "test_weakening", "zz/test_own.py"),
            (weaken_incoming, "test_weakening", "zz/test_cart.py"),
            (weaken_in_merge, "test_weakening", "zz/test_cart.py"),
            (scope_commit, "file_out_of_scope", "lib/up.txt"),
        ):
            for base, strong in self.head_move_boxes():
                # Against a fixed base, a file the worker added itself is not a protected test when it goes away.
                if base and change is amend_away:
                    continue
                with self.subTest(change=change.__name__, base=base):
                    self.pre("move")
                    change(strong)
                    self.assertIn(flag, self.post("move"))
                    self.assertEqual({r["flag"]: r["paths"] for r in self.box.flag_lines()}[flag], [path])

    def test_file_recreated_after_upstream_deleted_it_is_charged(self):
        def recreate(path, kind):
            if kind == "dangling":
                path.symlink_to("nowhere")
            else:
                path.write_text(WEAK)

        for move, kind in (("pull", None), ("pull", "untracked"), ("pull", "ignored"), ("pull", "dangling"),
                           ("reset", None), ("reset", "untracked")):
            for base, _ in self.head_move_boxes():
                with self.subTest(move=move, kind=kind, base=base):
                    if move == "pull":
                        self.git("reset", "-q", "--hard", "HEAD~1")
                    if kind == "ignored":
                        with open(self.wt / ".git/info/exclude", "a") as handle:
                            handle.write("removed.txt\ntest_gone.py\n")
                    self.pre("move")
                    self.git(*(("merge", "-q", "--ff-only", "origin/main") if move == "pull" else ("reset", "-q", "--hard", "origin/main")))
                    if kind:
                        recreate(self.wt / "lib/removed.txt", kind)
                        recreate(self.wt / "zz/test_gone.py", kind)
                    self.post("move")
                    self.assertEqual({r["flag"]: r["paths"] for r in self.box.flag_lines()},
                                     {"file_out_of_scope": ["lib/removed.txt"], "test_weakening": ["zz/test_gone.py"]} if kind else {})

    def test_own_pushed_commit_is_charged_after_head_returns_to_the_old_commit(self):
        own = {"file_out_of_scope": ["lib/up.txt"], "test_weakening": ["zz/test_own.py"]}
        for how in ("switch", "reset", "earlier-call", "merged-upstream", "before-session", "lost-mark", "first-reflog-entry"):
            for base, _ in self.head_move_boxes():
                with self.subTest(how=how, base=base):
                    before = self.git("rev-parse", "HEAD")
                    if how == "first-reflog-entry":
                        # The commit a worktree was created at is not one the worker made.
                        linked = Path(self.box.root) / "linked"
                        self.git("worktree", "add", "-q", "-b", "linked", str(linked), "origin/main")
                        self.wt = linked
                        self.box.payload["cwd"] = str(linked)
                        self.git("checkout", "-q", "--detach", "HEAD~1")
                        self.pre("move")
                        self.git("checkout", "-q", "linked")
                        self.assertEqual((self.post("move"), self.box.flag_lines()), ("", []))
                        continue
                    if how not in ("before-session", "lost-mark"):
                        self.pre("move")
                    if how != "reset":
                        self.git("checkout", "-q", "-b", "side")
                    self.put("zz/test_own.py", WEAK)
                    self.put("lib/up.txt", "mine\n")
                    self.commit("zz/test_own.py", "lib/up.txt")
                    pushed = self.git("rev-parse", "HEAD")
                    self.git("update-ref", "refs/remotes/origin/side", pushed)
                    self.git(*(("reset", "-q", "--hard", before) if how == "reset" else ("checkout", "-q", "-")))
                    if how in ("earlier-call", "merged-upstream"):
                        self.assertEqual(self.post("move"), "")
                        self.pre("pull")
                    if how == "merged-upstream":
                        # Files of other people's commits in the same pull stay exempt.
                        other = Path(self.box.root) / "upstream"
                        self.git("worktree", "add", "-q", "--detach", str(other), pushed)
                        self.git("-C", str(other), "merge", "-q", "--no-edit", "-X", "ours", "origin/main")
                        self.git("update-ref", "refs/remotes/origin/side", self.git("-C", str(other), "rev-parse", "HEAD"))
                    if how in ("before-session", "lost-mark"):
                        self.pre("move")
                    if how == "lost-mark":  # a state from an older guard, or an expired reflog entry
                        with flag_writer.edit_state(self.state_name, env=self.box.env) as (state, save):
                            state["observed"].pop("marks", None)
                            save(state)
                    self.git("merge", "-q", "--ff-only", "origin/side")
                    self.post("pull" if how in ("earlier-call", "merged-upstream") else "move")
                    # A commit from before this session came from the remote as far as this worker is concerned.
                    self.assertEqual({r["flag"]: r["paths"] for r in self.box.flag_lines()}, {} if how == "before-session" else own)

    def test_own_commit_from_an_earlier_call_is_charged_without_a_usable_reflog_mark(self):
        for how in ("upgraded", "upgraded-then-idle-call", "reflog-cleared", "mark-and-commit-entries-deleted"):
            for base, _ in self.head_move_boxes():
                with self.subTest(how=how, base=base):
                    self.pre("make")
                    # Reflog times differ from the mark's, as they do when calls are more than a second apart.
                    self.box.env["GIT_COMMITTER_DATE"] = "1700000000 +0000"
                    self.git("checkout", "-q", "-b", "side")
                    self.put("zz/test_own.py", WEAK)
                    self.put("lib/up.txt", "mine\n")
                    self.commit("zz/test_own.py", "lib/up.txt")
                    self.git("update-ref", "refs/remotes/origin/side", "HEAD")
                    self.git("checkout", "-q", "-")
                    self.assertEqual((self.post("make"), self.box.flag_lines()), ("", []))
                    if how.startswith("upgraded"):  # the guard that saw the first call kept no marks
                        with flag_writer.edit_state(self.state_name, env=self.box.env) as (state, save):
                            state["observed"].pop("marks", None)
                            save(state)
                    if how == "upgraded-then-idle-call":
                        self.pre("idle")
                        self.assertEqual(self.post("idle"), "")
                    if how == "reflog-cleared":
                        self.git("reflog", "expire", "--expire=all", "--all")
                    if how == "mark-and-commit-entries-deleted":
                        self.git("reflog", "delete", "HEAD@{3}")
                        self.git("reflog", "delete", "HEAD@{1}")
                    self.pre("pull")
                    self.git("merge", "-q", "--ff-only", "origin/side")
                    self.post("pull")
                    self.assertEqual({r["flag"]: r["paths"] for r in self.box.flag_lines()},
                                     {"file_out_of_scope": ["lib/up.txt"], "test_weakening": ["zz/test_own.py"]})

    def test_malformed_reflog_marks_count_as_missing(self):
        # The own commit is older than the mark: only a guard that drops the malformed mark still charges it.
        malformed = {
            "null": lambda wt, row: None, "list": lambda wt, row: [], "string": lambda wt, row: "bad",
            "no count": lambda wt, row: {wt: [row]}, "text count": lambda wt, row: {wt: [row, "1"]},
            "zero count": lambda wt, row: {wt: [row, 0]}, "boolean count": lambda wt, row: {wt: [row, True]},
        }
        for base, _ in self.head_move_boxes():
            before = self.git("rev-parse", "HEAD")
            self.box.env["GIT_COMMITTER_DATE"] = "1700000000 +0000"
            self.git("checkout", "-q", "-b", "side")
            self.put("zz/test_own.py", WEAK)
            self.put("lib/up.txt", "mine\n")
            self.commit("zz/test_own.py", "lib/up.txt")
            self.git("update-ref", "refs/remotes/origin/side", "HEAD")
            del self.box.env["GIT_COMMITTER_DATE"]
            self.git("checkout", "-q", "-")
            for kind, make in malformed.items():
                for when in ("between calls", "during the call"):
                    with self.subTest(kind=kind, when=when, base=base):
                        self.git("reset", "-q", "--hard", before)
                        session = kind + when
                        name = "calls-" + flag_writer.session_token(session)

                        def corrupt():
                            with flag_writer.edit_state(name, env=self.box.env) as (state, save):
                                wt = str(self.wt.resolve())  # the guard's key; the macOS temp directory is a symlink
                                row = state["observed"]["marks"][wt][0]
                                state["observed"]["marks"] = make(wt, row)
                                save(state)

                        self.pre("first", session_id=session)
                        self.assertEqual(self.post("first", session_id=session), "")
                        if when == "between calls":
                            corrupt()
                        self.pre("pull", session_id=session)
                        if when == "during the call":
                            corrupt()
                        self.git("merge", "-q", "--ff-only", "origin/side")
                        self.post("pull", session_id=session)
                        self.assertEqual({r["flag"]: r["paths"] for r in self.box.flag_lines() if r["session_id"] == session},
                                         {"file_out_of_scope": ["lib/up.txt"], "test_weakening": ["zz/test_own.py"]})

    def test_untracked_file_deleted_during_a_merge_is_charged(self):
        for base, _ in self.head_move_boxes():
            with self.subTest(base=base):
                self.pre("move")
                self.git("merge", "-q", "--no-edit", "origin/main")
                self.rogue.unlink()
                self.assertIn("file_out_of_scope", self.post("move"))
                self.assert_flag_paths("file_out_of_scope", "rogue.txt")

    def test_head_move_from_local_commits_or_with_git_errors_is_still_charged(self):
        real = guard_rules.run_git
        for kind in ("local-branch", "rev-list", "log", "diff", "no-reflog"):
            for base, _ in self.head_move_boxes():
                with self.subTest(kind=kind, base=base):
                    if kind == "local-branch":
                        self.git("branch", "other", "origin/main")
                        self.git("update-ref", "refs/remotes/origin/main", "origin/main~1")
                    self.pre("move")
                    self.git("merge", "-q", "--no-edit", "other" if kind == "local-branch" else "origin/main")
                    if kind == "no-reflog":
                        self.git("reflog", "expire", "--expire=all", "--all")

                    def failing(cwd, args, env=None):
                        return (1, "") if args[0] == kind else real(cwd, args, env)
                    with patch.object(guard_rules, "run_git", failing):
                        reason = self.post("move")
                    self.assertIn("file_out_of_scope", reason)
                    self.assertIn("lib/up.txt", reason)

    def test_head_move_costs_no_git_calls_until_head_moves(self):
        calls = []
        real = guard_rules.run_git

        def counted(cwd, args, env=None):
            calls.append(args[0])
            return real(cwd, args, env)
        for base, _ in self.head_move_boxes():
            with self.subTest(base=base), patch.object(guard_rules, "run_git", counted):
                self.pre("first")  # reads the reflog once per session
                self.post("first")
                calls.clear()
                self.pre("edit")
                self.put("zz/more.txt", "x\n")
                self.assertEqual(self.post("edit"), "")
                self.assertEqual(set(calls), {"rev-parse"})
                self.assertEqual(calls.count("rev-parse"), 4)  # worktree and HEAD, for Pre and for Post

    def test_regular_test_replaced_with_symlink_compares_target_text(self):
        test = self.put("zz/test_cart.py", STRONG)
        self.commit("zz/test_cart.py")
        target = Path(self.box.root) / "outside"
        target.write_text(STRONG + "    assert other() == 4\n")
        self.pre("link-stronger")
        test.unlink()
        test.symlink_to(target)
        self.assertEqual(self.post("link-stronger"), "")
        self.pre("weaken-target")
        target.write_text(WEAK)
        self.assertIn("test_weakening", self.post("weaken-target"))
        self.assert_flag_paths("test_weakening", "zz/test_cart.py")

    def test_untracked_links_observe_ignored_and_external_targets(self):
        self.put(".gitignore", "generated/\n")
        self.commit(".gitignore")
        ignored = self.put("generated/test_cart.py", STRONG)
        outside = Path(self.box.root) / "external"
        outside.write_text("before\n")
        (self.wt / "zz").mkdir()
        (self.wt / "zz/test_link.py").symlink_to("../generated/test_cart.py")
        (self.wt / "outside.txt").symlink_to(outside)

        self.pre("targets")
        ignored.write_text(WEAK)
        outside.write_text("change\n")
        reason = self.post("targets")
        self.assertIn("file_out_of_scope", reason)
        self.assertIn("test_weakening", reason)
        scope, weakening = self.box.flag_lines()
        self.assertEqual((scope["paths"], weakening["paths"]), (["outside.txt"], ["zz/test_link.py"]))

    def test_test_directory_replaced_with_link_still_names_weakened_test(self):
        self.put("zz/test_cart.py", STRONG)
        self.commit("zz/test_cart.py")
        target = Path(self.box.root) / "outside"
        target.mkdir()
        (target / "test_cart.py").write_text(WEAK)

        self.pre("directory-link")
        shutil.rmtree(self.wt / "zz")
        (self.wt / "zz").symlink_to(target)
        self.assertIn("test_weakening", self.post("directory-link"))
        self.assertIn("zz/test_cart.py", self.box.flag_lines()[-1]["paths"])

    @unittest.skipIf(os.geteuid() == 0, "root can read a mode-000 target")
    def test_link_to_unreadable_regular_file_is_not_read(self):
        target = Path(self.box.root) / "outside"
        target.write_text(STRONG)
        (self.wt / "zz").mkdir()
        (self.wt / "zz/test_link.py").symlink_to(target)
        self.pre("unreadable")
        target.chmod(0)
        self.assertIn("check_unavailable", self.post("unreadable"))

    def test_links_never_open_nonregular_targets(self):
        fifo = Path(self.box.root) / "fifo"
        os.mkfifo(fifo, 0o600)
        directory = Path(self.box.root) / "directory"
        directory.mkdir()
        for i, target in enumerate((fifo, directory, Path("/dev/null"))):
            (self.wt / ("link%d" % i)).symlink_to(target)
        with patch.object(guard_rules, "_open_snapshot_file", wraps=guard_rules._open_snapshot_file) as opened:
            self.pre("special-targets")
            fifo.chmod(0o400)
            (directory / "new.txt").touch()
            self.assertEqual(self.post("special-targets"), "")
        self.assertEqual([Path(call.args[0]) for call in opened.call_args_list], [self.rogue.resolve()])

    def test_unavailable_is_session_wide_but_does_not_hide_a_later_weakening(self):
        large = "x: 1\n" * (guard_rules.MAX_KEPT_TEXT // 5 + 1)
        first = self.put("zz/first.yml", large)
        second = self.put("zz/second.yml", large)
        target = Path(self.box.root) / "strong"
        weaker = Path(self.box.root) / "weak"
        target.write_text(STRONG)
        weaker.write_text(WEAK)
        link = self.wt / "zz/test_link.py"
        link.symlink_to(target)

        self.pre("first-unavailable")
        first.write_text(large + "# updated\n")
        self.assertIn("check_unavailable", self.post("first-unavailable"))
        self.pre("second-unavailable")
        second.write_text(large + "# updated\n")
        self.assertEqual(self.post("second-unavailable"), "")

        self.pre("retarget")
        link.unlink()
        link.symlink_to(weaker)
        self.assertIn("test_weakening", self.post("retarget"))
        self.assert_flag_paths("test_weakening", "zz/test_link.py")

    def test_recreated_protected_files_are_compared_to_base(self):
        config = "module.exports = {coverageThreshold: {global: {statements: 90}}};\n"
        for kind, rel, old, new in (
            ("same-call", "zz/test_same.py", STRONG, WEAK),
            ("later-call", "zz/test_later.py", STRONG, WEAK),
            ("overlap", "zz/jest.config.js", config, config.replace("90", "1")),
            ("between-calls", "zz/cart.snap", "expected = 3\n", "expected = 4\n"),
        ):
            with self.subTest(kind=kind):
                path = self.put(rel, old)
                self.commit(rel)
                if kind in ("same-call", "later-call", "overlap"):
                    self.pre(kind + "-first")
                if kind == "overlap":
                    self.pre(kind + "-second")
                path.unlink()
                if kind == "same-call":
                    path.write_text(new)
                    reason = self.post(kind + "-first")
                else:
                    if kind in ("later-call", "overlap"):
                        self.post(kind + "-first")
                    if kind == "overlap":
                        self.assertEqual(self.post(kind + "-second"), "")
                    self.pre(kind + "-recreate")
                    path.write_text(new)
                    reason = self.post(kind + "-recreate")
                self.assertIn("test_weakening", reason)
                self.assert_flag_paths("test_weakening", rel)

    def test_recreating_exact_base_is_quiet_and_unavailable_base_is_reported(self):
        test = self.put("zz/test_cart.py", STRONG)
        self.commit("zz/test_cart.py")
        test.unlink()
        self.pre("exact-base")
        test.write_text(STRONG)
        self.assertEqual(self.post("exact-base"), "")

        test.unlink()
        self.pre("unavailable-base")
        test.write_text(WEAK)
        with patch.object(guard_rules, "_base_text", return_value=None):
            self.assertIn("check_unavailable", self.post("unavailable-base"))

    def test_binary_protected_files_are_not_rehashed_to_refill_the_text_cache(self):
        path = self.put("zz/cart.snap", "")
        path.write_bytes(b"\0binary snapshot\n")
        self.pre("first")
        with patch("hashlib.sha1", wraps=hashlib.sha1) as sha:
            self.assertEqual(self.post("first"), "")
            self.pre("again")
            self.assertEqual(sha.call_count, 0)

    def test_text_recovers_after_first_hundred_tests_leave_snapshot(self):
        for i in range(100):
            self.put("zz/a%03d_test.py" % i, STRONG)
        test = self.put("zz/test_z.py", STRONG)
        self.pre("populate-cache")
        self.assertEqual(self.post("populate-cache"), "")
        self.git("add", "--", "zz/a*_test.py")
        self.git("commit", "-qm", "first hundred tests")
        self.pre("weaken-overflow")
        test.write_text(WEAK)
        self.assertIn("test_weakening", self.post("weaken-overflow"))
        self.assert_flag_paths("test_weakening", "zz/test_z.py")

    def test_tests_config_and_snapshots_take_priority_when_the_file_budget_runs_out(self):
        self.budget(64 * 1024, files=1)
        noise = self.wt / "a-noise"
        noise.mkdir()
        for i in range(1200):
            (noise / str(i)).touch()
        test = self.wt / "zz" / "test_cart.py"
        test.parent.mkdir()
        test.write_text("def test_cart():\n    assert cart() == 3\n")
        config = test.with_name("jest.config.js")
        config.write_text("module.exports = {coverageThreshold: {global: {statements: 90}}};\n")
        snap = test.with_name("cart.snap")
        snap.write_text("expected = 3\n")
        with patch("hashlib.sha1", wraps=hashlib.sha1) as sha:
            self.pre("weaken")
            self.assertEqual(sha.call_count, 4)
        test.write_text("def test_cart():\n    pass\n")
        config.write_text("module.exports = {coverageThreshold: {global: {statements: 60}}};\n")
        snap.write_text("expected = 4\n")
        self.assertIn("test_weakening", self.post("weaken"))
        budget, weakening = self.box.flag_lines()
        self.assertEqual(budget["flag"], "snapshot_metadata_only")
        self.assertIn("metadata", budget["reason"])
        self.assertEqual(weakening["paths"], ["zz/cart.snap", "zz/jest.config.js", "zz/test_cart.py"])

    def test_protected_file_over_the_old_per_file_limit_is_fully_hashed(self):
        self.budget(0)
        config = self.wt / "jest.large.js"
        config.write_bytes(b"\n" * (5 * 1024 * 1024) + b"before")
        before = config.stat()
        self.pre("large-config")
        with config.open("r+b") as handle:
            handle.seek(-6, os.SEEK_END)
            handle.write(b"change")
        os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertIn("jest.large.js", self.post("large-config"))
        self.assertEqual([r["flag"] for r in self.box.flag_lines()],
                         ["snapshot_metadata_only", "file_out_of_scope", "check_unavailable"])

    def test_legacy_snapshot_can_finish_its_pending_post(self):
        test = self.wt / "zz" / "test_cart.py"
        test.parent.mkdir()
        content = "def test_cart():\n    assert cart() == 3\n"
        test.write_text(content)
        previous = {"digests": {"zz/test_cart.py": hashlib.sha1(content.encode()).hexdigest(),
                                "rogue.txt": hashlib.sha1(b"before").hexdigest()},
                    "texts": {"zz/test_cart.py": content}}
        with flag_writer.edit_state(self.state_name, env=self.box.env) as (_, save):
            save({"calls": {"legacy": {"started": monotonic(), "before": previous, "agent_id": None}},
                  "observed": previous, "overlap": False})
        test.write_text("def test_cart():\n    pass\n")
        reason = self.post("legacy")
        self.assertIn("test_weakening", reason)
        self.assertNotIn("rogue.txt", reason)
        with patch("hashlib.sha1", wraps=hashlib.sha1) as sha:
            self.pre("next")
            self.assertEqual(sha.call_count, 0)

    def test_overlap_still_does_not_attribute_drift_and_stores_one_copy(self):
        self.pre("first")
        self.pre("second")
        state = flag_writer.load_state(self.state_name, env=self.box.env)
        self.assertEqual(json.dumps(state).count(hashlib.sha1(b"before").hexdigest()), 1)
        self.rogue.write_bytes(b"overlap")
        self.assertEqual(self.post("second"), "")
        self.assertEqual(self.post("first"), "")
        note, = self.box.flag_lines()
        self.assertEqual((note["flag"], note["paths"]), ("unattributed_change", ["rogue.txt"]))


if __name__ == "__main__":
    unittest.main()
