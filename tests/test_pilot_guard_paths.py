import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
GUARD = os.path.join(ROOT, "ops", "omp-pilot", "pilot-guard.ts")

DRIVER = r"""
import { pathCheck, shapeError } from %(guard)s;
const root = %(root)s;
const cases = %(cases)s;
const out = cases.map(([label, kind, scope, value, write]: any) =>
  kind === "path" ? [label, pathCheck(root, scope, value, write).error] : [label, shapeError(scope, value)]);
console.log(JSON.stringify(out));
"""

CASES = [
    # label, kind, scope|tool, value|input, write
    ["read in scope", "path", ["fixture"], "fixture/a.txt", False],
    ["read with line selector", "path", ["fixture"], "fixture/a.txt:1-5", False],
    ["read archive/sqlite alternate form", "path", ["fixture"], "fixture/a.txt:member", False],
    ["read scheme", "path", ["fixture"], "local://x", False],
    ["read absolute", "path", ["fixture"], "/etc/hosts", False],
    ["read dot-dot", "path", ["fixture"], "fixture/../private/secret.txt", False],
    ["read .git", "path", ["fixture"], "fixture/.git/config", False],
    ["read symlink leaf out of scope", "path", ["fixture"], "fixture/leak.txt", False],
    ["read dir that holds an escaping link", "path", ["fixture"], "fixture", False],
    ["read dir without links", "path", ["clean"], "clean", False],
    ["write new file in own scope", "path", ["work/c1"], "work/c1/new.txt", True],
    ["write outside own scope", "path", ["work/c1"], "work/c2/new.txt", True],
    ["write through symlinked directory", "path", ["work/c1"], "work/c1/linkdir/new.txt", True],
    ["write to symlink leaf", "path", ["work/c1"], "work/c1/leaf", True],
    ["write glob", "path", ["work/c1"], "work/c1/*", True],
    ["write two terms", "path", ["work/c1"], "work/c1/a;work/c1/b", True],
    ["write line-selector form", "path", ["work/c1"], "work/c1/a.txt:1-2", True],
    ["write into .omp", "path", ["work/c1"], "work/c1/.omp/x", True],
    ["shape ok read", "shape", "read", {"path": "a"}, None],
    ["shape unknown field", "shape", "read", {"path": "a", "sel": "1"}, None],
    ["shape array path", "shape", "read", {"path": ["a"]}, None],
    ["shape missing path", "shape", "grep", {"pattern": "x"}, None],
    ["shape glob limit float", "shape", "glob", {"path": "a", "limit": 1.5}, None],
    ["shape write content type", "shape", "write", {"path": "a", "content": 1}, None],
    ["shape unknown tool", "shape", "bash", {"command": "id"}, None],
    ["shape non-object", "shape", "read", "a", None],
]


@unittest.skipUnless(shutil.which("bun"), "needs bun to execute the TypeScript guard")
class GuardBoundaryTest(unittest.TestCase):
    """Exercises the exact guard functions the native OMP tool_call hook uses, against a real directory tree."""

    @classmethod
    def setUpClass(cls):
        cls.work = os.path.realpath(tempfile.mkdtemp())
        cls.outside = os.path.realpath(tempfile.mkdtemp())
        root = cls.root = os.path.join(cls.work, "wt")
        for rel, text in (("fixture/a.txt", "a\n"), ("private/secret.txt", "SECRET\n"), ("clean/ok.txt", "ok\n"),
                          ("work/c1/keep.txt", "keep\n"), ("work/c2/keep.txt", "keep\n")):
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as f:
                f.write(text)
        os.symlink("../private/secret.txt", os.path.join(root, "fixture", "leak.txt"))
        os.symlink(cls.outside, os.path.join(root, "work", "c1", "linkdir"))
        os.symlink("../../private/secret.txt", os.path.join(root, "work", "c1", "leaf"))
        driver = os.path.join(cls.work, "driver.ts")
        with open(driver, "w") as f:
            f.write(DRIVER % {"guard": json.dumps(GUARD), "root": json.dumps(root), "cases": json.dumps(CASES)})
        out = subprocess.run(["bun", "run", driver], capture_output=True, text=True, timeout=60, env=dict(os.environ))
        assert out.returncode == 0, out.stderr
        cls.result = {label: error for label, error in json.loads(out.stdout.strip().splitlines()[-1])}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, True)
        shutil.rmtree(cls.outside, True)

    def test_normal_supported_reads_and_writes_inside_their_own_scope_are_allowed(self):
        for label in ("read in scope", "read with line selector", "read dir without links", "write new file in own scope", "shape ok read"):
            self.assertIsNone(self.result[label], label)

    def test_forbidden_paths_and_alternate_input_forms_are_denied(self):
        for label in ("read archive/sqlite alternate form", "read scheme", "read absolute", "read dot-dot", "read .git",
                      "read symlink leaf out of scope", "read dir that holds an escaping link", "write outside own scope",
                      "write through symlinked directory", "write to symlink leaf", "write glob", "write two terms",
                      "write line-selector form", "write into .omp"):
            self.assertIsNotNone(self.result[label], label)

    def test_unknown_fields_wrong_types_and_unknown_tools_are_rejected(self):
        for label in ("shape unknown field", "shape array path", "shape missing path", "shape glob limit float",
                      "shape write content type", "shape unknown tool", "shape non-object"):
            self.assertIsNotNone(self.result[label], label)

    def test_denied_decisions_perform_no_io(self):
        self.assertEqual(os.listdir(self.outside), [])                                       # nothing created through the link
        with open(os.path.join(self.root, "private", "secret.txt")) as f:
            self.assertEqual(f.read(), "SECRET\n")
        self.assertFalse(os.path.exists(os.path.join(self.root, "work", "c2", "new.txt")))


if __name__ == "__main__":
    unittest.main()
