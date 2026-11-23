import hashlib
import json
import os
import stat
import tempfile
import unittest

from conductor_orca import mutation as mu
from tests.fakes import make_repo, sh

FAKE_NPX = '''#!/usr/bin/env python3
import json, os, sys, time
cfg_path = sys.argv[-1]
cfg = json.load(open(cfg_path))
mode = open(os.path.join(os.path.dirname(cfg_path), "..", "mode")).read().strip() if False else os.environ.get("FAKE_STRYKER_MODE", "ok")
open(os.environ["FAKE_STRYKER_LOG"], "w").write(json.dumps({"argv": sys.argv[1:], "cfg": cfg, "cwd": os.getcwd()}))
os.makedirs(os.path.join(os.getcwd(), cfg["tempDirName"]), exist_ok=True)   # Stryker leaves a sandbox behind
if mode == "hang":
    time.sleep(60)
if mode == "crash":
    print("ERROR Stryker Please correct this configuration error", file=sys.stderr); sys.exit(1)
statuses = {"ok": ["Killed", "Killed", "Timeout", "Survived"], "low": ["Killed", "Survived", "NoCoverage", "Survived"],
            "none": []}[mode]
muts = [{"id": str(i), "mutatorName": "ConditionalExpression", "replacement": "false", "status": s,
         "location": {"start": {"line": 10 + i, "column": 1}, "end": {"line": 10 + i, "column": 5}}} for i, s in enumerate(statuses)]
muts.append({"id": "x", "status": "CompileError", "location": {"start": {"line": 1}}})
json.dump({"files": {os.path.join(os.getcwd(), "src/a.js"): {"language": "javascript", "mutants": muts}}}, open(cfg["jsonReporter"]["fileName"], "w"))
'''


def digest(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


class Detection(unittest.TestCase):
    def test_test_and_generated_files_are_not_mutated(self):
        for path in ("tests/a.test.js", "src/a.spec.ts", "bin/x.mjs-test.mjs", "pkg/test_foo.py", "pkg/foo_test.py", "types/a.d.ts",
                     "vite.config.js", "dist/a.js", "node_modules/x/i.js", "src/__tests__/a.js", "conftest.py"):
            self.assertTrue(mu.is_test_or_generated(path), path)
        for path in ("src/a.js", "bin/img2threejs.mjs", "pkg/foo.py", "lib/index.ts"):
            self.assertFalse(mu.is_test_or_generated(path), path)

    def test_classify_by_extension(self):
        js, py, other = mu.classify(["src/a.js", "b.ts", "c.py", "d.go", "README.md", "e.test.js"])
        self.assertEqual((js, py, other), (["src/a.js", "b.ts"], ["c.py"], ["d.go"]))


class GitHelpers(unittest.TestCase):
    def test_changed_files_and_line_ranges(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, "t@example.com")
            os.makedirs(os.path.join(repo, "src"))
            open(os.path.join(repo, "src/a.js"), "w").write("".join("line%d\n" % i for i in range(1, 11)))
            open(os.path.join(repo, "README.md"), "w").write("hi\n")
            sh(["git", "add", "-A"], repo)
            sh(["git", "commit", "-qm", "init"], repo)
            base = sh(["git", "rev-parse", "HEAD"], repo)
            lines = open(os.path.join(repo, "src/a.js")).read().splitlines()
            lines[2] = "changed3"
            lines += ["added11", "added12"]
            open(os.path.join(repo, "src/a.js"), "w").write("\n".join(lines) + "\n")
            open(os.path.join(repo, "src/new.js"), "w").write("x\n")
            self.assertEqual(mu.changed_files(repo, base), ["src/a.js", "src/new.js"])
            self.assertEqual(mu.changed_ranges(repo, base, "src/a.js"), [(3, 3), (11, 12)])
            self.assertIsNone(mu.changed_ranges(repo, base, "src/new.js"))
            self.assertEqual(mu.mutate_patterns(repo, base, ["src/a.js", "src/new.js"], False),
                             ["src/a.js:3-3", "src/a.js:11-12", "src/new.js"])
            self.assertEqual(mu.mutate_patterns(repo, base, ["src/a.js"], True), ["src/a.js"])


class Parsing(unittest.TestCase):
    def test_stryker_report_counts_and_survivors(self):
        report = {"files": {"/r/src/a.js": {"mutants": [
            {"status": "Killed", "location": {"start": {"line": 1}}}, {"status": "Timeout", "location": {"start": {"line": 2}}},
            {"status": "Survived", "mutatorName": "EqualityOperator", "replacement": "<=", "location": {"start": {"line": 7}}},
            {"status": "NoCoverage", "mutatorName": "StringLiteral", "location": {"start": {"line": 3}}},
            {"status": "CompileError", "location": {"start": {"line": 9}}}]}}}
        out = mu.parse_stryker(report, "/r")
        self.assertEqual((out["killed"], out["survived"], out["ignored"]), (2, 2, 1))
        self.assertEqual([(m["file"], m["line"]) for m in out["survived_mutants"]], [("src/a.js", 3), ("src/a.js", 7)])
        self.assertEqual(mu.score_of(2, 2), 0.5)
        self.assertIsNone(mu.score_of(0, 0))

    def test_mutmut_junit(self):
        xml = ('<testsuites><testsuite><testcase classname="x.py" file="x.py" line="4" name="mutmut 1"/>'
               '<testcase classname="x.py" file="x.py" line="9" name="mutmut 2"><failure message="survived"/></testcase></testsuite></testsuites>')
        out = mu.parse_mutmut_junit(xml)
        self.assertEqual((out["killed"], out["survived"]), (1, 1))
        self.assertEqual(out["survived_mutants"][0]["line"], 9)


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.repo = make_repo(d, "t@example.com")
        os.makedirs(os.path.join(self.repo, "src"))
        open(os.path.join(self.repo, "package.json"), "w").write(json.dumps({"name": "x", "scripts": {"test": "node --test"}}))
        open(os.path.join(self.repo, "src/a.js"), "w").write("export const a = 1\n")
        sh(["git", "add", "-A"], self.repo)
        sh(["git", "commit", "-qm", "init"], self.repo)
        self.base = sh(["git", "rev-parse", "HEAD"], self.repo)
        open(os.path.join(self.repo, "src/a.js"), "a").write("export const b = () => a > 0\n")
        self.npx = os.path.join(d, "npx")
        open(self.npx, "w").write(FAKE_NPX)
        os.chmod(self.npx, os.stat(self.npx).st_mode | stat.S_IEXEC)
        self.log = os.path.join(d, "log.json")
        os.environ["FAKE_STRYKER_LOG"] = self.log
        self.pkg_hash = digest(os.path.join(self.repo, "package.json"))

    def tearDown(self):
        os.environ.pop("FAKE_STRYKER_MODE", None)
        os.environ.pop("FAKE_STRYKER_LOG", None)
        self.tmp.cleanup()

    def run_check(self, mode, **kw):
        os.environ["FAKE_STRYKER_MODE"] = mode
        return mu.check(self.repo, self.base, npx=self.npx, **kw)

    def test_pass_with_pinned_npx_changed_lines_only_and_clean_repo(self):
        result = self.run_check("ok")
        self.assertEqual((result["status"], result["exit"], result["score"]), ("pass", 0, 0.75))
        self.assertEqual([(m["file"], m["line"]) for m in result["survived_mutants"]], [("src/a.js", 13)])
        logged = json.load(open(self.log))
        self.assertIn(mu.STRYKER_PACKAGE, logged["argv"])
        self.assertEqual(logged["argv"][0], "--yes")
        self.assertEqual(logged["cfg"]["mutate"], ["src/a.js:2-2"])
        self.assertEqual(logged["cfg"]["commandRunner"]["command"], "npm test --silent")
        self.assertNotEqual(os.path.realpath(logged["cwd"]), os.path.realpath(self.repo))     # runs in an isolated copy
        self.assertEqual(digest(os.path.join(self.repo, "package.json")), self.pkg_hash)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".stryker-tmp-mc")))
        self.assertEqual(sh(["git", "status", "--porcelain"], self.repo).split(), ["M", "src/a.js"])

    def test_below_threshold_exits_2_and_threshold_is_configurable(self):
        result = self.run_check("low")
        self.assertEqual((result["status"], result["exit"], result["score"]), ("below_threshold", 2, 0.25))
        self.assertEqual(len(result["survived_mutants"]), 3)
        self.assertEqual(self.run_check("low", min_score=0.2)["exit"], 0)

    def test_no_mutants_is_skipped_pass(self):
        result = self.run_check("none")
        self.assertEqual((result["status"], result["exit"], result["score"]), ("skipped", 0, None))

    def test_tool_crash_and_time_box_are_exit_3(self):
        crash = self.run_check("crash")
        self.assertEqual((crash["status"], crash["exit"]), ("error", 3))
        self.assertIn("configuration error", crash["reason"])
        hang = self.run_check("hang", timeout=1)
        self.assertEqual((hang["status"], hang["exit"]), ("error", 3))
        self.assertIn("time-box", hang["reason"])
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".stryker-tmp-mc")))

    def test_unsupported_stack_and_docs_only(self):
        sh(["git", "checkout", "--", "."], self.repo)
        open(os.path.join(self.repo, "main.go"), "w").write("package main\n")
        result = mu.check(self.repo, self.base, npx=self.npx)
        self.assertEqual((result["status"], result["exit"]), ("unsupported", 3))
        self.assertIn(".go", result["reason"])
        os.remove(os.path.join(self.repo, "main.go"))
        open(os.path.join(self.repo, "README.md"), "w").write("docs\n")
        docs = mu.check(self.repo, self.base, npx=self.npx)
        self.assertEqual((docs["status"], docs["exit"]), ("skipped", 0))

    def test_dependencies_must_already_be_installed(self):
        open(os.path.join(self.repo, "package.json"), "w").write(json.dumps({"scripts": {"test": "t"}, "devDependencies": {"x": "1"}}))
        result = self.run_check("ok")
        self.assertEqual((result["status"], result["exit"]), ("error", 3))
        self.assertIn("never installs", result["reason"])

    def test_bad_base_is_an_error_not_a_pass(self):
        result = mu.check(self.repo, "deadbeef" * 5, npx=self.npx)
        self.assertEqual((result["status"], result["exit"]), ("error", 3))

    def test_explicit_files_override_diff(self):
        result = self.run_check("ok", files=["src/a.js"], whole_files=True)
        self.assertEqual(json.load(open(self.log))["cfg"]["mutate"], ["src/a.js"])
        self.assertEqual(result["files"], ["src/a.js"])


if __name__ == "__main__":
    unittest.main()
