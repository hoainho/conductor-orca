"""Snapshot regressions through the guard's PreToolUse and PostToolUse entry points."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import unittest
from time import monotonic
from unittest.mock import patch

from tests.test_claude_hooks import Sandbox, flag_writer, guard_rules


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

    def test_metadata_only_file_edit_delete_and_recreate_are_flagged_once_each(self):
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
        self.assertIn("rogue.txt", self.post("delete"))
        self.pre("recreate")
        self.rogue.write_bytes(b"change")
        self.assertIn("rogue.txt", self.post("recreate"))
        self.pre("quiet")
        self.assertEqual(self.post("quiet"), "")
        self.assertEqual([(r["flag"], r["decision"]) for r in self.box.flag_lines()], [
            ("snapshot_metadata_only", "note"), ("file_out_of_scope", "flag"),
            ("file_out_of_scope", "flag"), ("file_out_of_scope", "flag"),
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

    def test_restore_that_removes_a_file_from_the_git_diff_is_still_attributed(self):
        tracked = self.wt / "src" / "a.py"
        tracked.write_text("previous edit\n")
        self.box.env["CONDUCTOR_FILES_IN_SCOPE"] = "rogue.txt"
        self.pre("restore")
        tracked.write_text("initial\n")
        self.assertIn("src/a.py", self.post("restore"))

    def test_regular_test_replaced_with_a_symlink_does_not_use_the_target_text(self):
        test = self.wt / "zz" / "test_cart.py"
        test.parent.mkdir()
        content = "def test_cart():\n    assert cart() == 3\n"
        test.write_text(content)
        target = Path(self.box.root) / "outside"
        target.write_text(content)
        self.pre("link")
        test.unlink()
        test.symlink_to(target)
        self.assertIn("test_weakening", self.post("link"))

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
