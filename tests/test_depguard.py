import json
import os
import stat
import tempfile
import unittest

from conductor_orca import depguard as dg
from tests.fakes import make_repo, sh

FAKE_NPM = '''#!/usr/bin/env python3
import os, sys
open(os.environ["FAKE_NPM_LOG"], "a").write(" ".join(sys.argv[1:]) + " @" + os.getcwd() + "\\n")
fail = os.environ.get("FAKE_NPM_FAIL", "")
if fail and fail in sys.argv[1:]:
    print("npm ERR! missing: left-pad@^1.0.0, required by app", file=sys.stderr); sys.exit(1)
'''


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(self.tmp.name, "t@example.com")
        write(os.path.join(self.repo, "package.json"), json.dumps({"name": "app", "scripts": {"build": "echo build"}}))
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "src/a.js"), "x\n")
        write(os.path.join(self.repo, "requirements.txt"), "")
        sh(["git", "add", "-A"], self.repo)
        sh(["git", "commit", "-qm", "init"], self.repo)
        self.base = sh(["git", "rev-parse", "HEAD"], self.repo)
        self.npm = os.path.join(self.tmp.name, "npm")
        write(self.npm, FAKE_NPM)
        os.chmod(self.npm, os.stat(self.npm).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp.name, "npm.log")
        os.environ["FAKE_NPM_LOG"] = self.log
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("FAKE_NPM_LOG", "FAKE_NPM_FAIL")])
        self.addCleanup(self.tmp.cleanup)

    def spec(self, scope):
        path = os.path.join(self.tmp.name, "spec.yaml")
        write(path, "files_in_scope:\n" + "".join("  - %s\n" % json.dumps(s) for s in scope))
        return path

    def tree_state(self):
        return sh(["git", "status", "--porcelain", "--ignored"], self.repo), open(os.path.join(self.repo, "package.json")).read()


class Scope(Fixture):
    def test_manifest_detection_covers_every_ecosystem(self):
        for name in ("package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "requirements.txt", "requirements-dev.txt",
                     "pyproject.toml", "poetry.lock", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock"):
            self.assertTrue(dg.MANIFEST_RE.match(name), name)
        for name in ("package.jsonl", "requirements.md", "main.go", "README.md"):
            self.assertFalse(dg.MANIFEST_RE.match(name), name)

    def test_unchanged_dependencies_pass(self):
        write(os.path.join(self.repo, "src/a.js"), "y\n")
        result = dg.check(self.repo, self.base, self.spec(["src/a.js"]))
        self.assertEqual((result["status"], result["exit"], result["changed"]), ("no_dependency_changes", 0, []))

    def test_changed_manifest_outside_scope_fails_exit_2(self):
        write(os.path.join(self.repo, "package.json"), json.dumps({"name": "app", "dependencies": {"left-pad": "1"}}))
        write(os.path.join(self.repo, "package-lock.json"), '{"changed": true}')
        write(os.path.join(self.repo, "sub/go.mod"), "module x\n")
        result = dg.check(self.repo, self.base, self.spec(["package.json", "src/"]))
        self.assertEqual((result["status"], result["exit"]), ("out_of_scope", 2))
        self.assertEqual(result["out_of_scope"], ["package-lock.json", "sub/go.mod"])
        self.assertEqual(result["changed"], ["package-lock.json", "package.json", "sub/go.mod"])

    def test_in_scope_by_exact_prefix_or_glob(self):
        write(os.path.join(self.repo, "package-lock.json"), '{"c":1}')
        write(os.path.join(self.repo, "sub/Cargo.toml"), "[package]\n")
        for scope in (["package-lock.json", "sub/Cargo.toml"], ["sub/", "package-*.json"], ["*"]):
            result = dg.check(self.repo, self.base, self.spec(scope))
            self.assertEqual((result["status"], result["exit"]), ("ok", 0), scope)

    def test_deleted_lockfile_counts_and_no_spec_only_lists(self):
        os.remove(os.path.join(self.repo, "package-lock.json"))
        result = dg.check(self.repo, self.base)
        self.assertEqual((result["changed"], result["exit"]), (["package-lock.json"], 0))
        self.assertIn("no --spec", result["note"])

    def test_bad_spec_and_bad_base_are_tool_errors(self):
        self.assertEqual(dg.check(self.repo, self.base, os.path.join(self.tmp.name, "missing.yaml"))["exit"], 3)
        write(os.path.join(self.tmp.name, "empty.yaml"), "task: x\n")
        self.assertEqual(dg.check(self.repo, self.base, os.path.join(self.tmp.name, "empty.yaml"))["exit"], 3)
        self.assertEqual(dg.check(self.repo, "0" * 40)["exit"], 3)


class Install(Fixture):
    def test_npm_ci_ls_and_build_run_in_a_copy_and_never_touch_the_worktree(self):
        write(os.path.join(self.repo, "package-lock.json"), '{"changed": true}')
        before = self.tree_state()
        result = dg.check(self.repo, self.base, self.spec(["package-lock.json"]), install=True, npm=self.npm)
        self.assertEqual((result["status"], result["exit"]), ("ok", 0))
        calls = open(self.log).read().splitlines()
        self.assertEqual([c.split(" @")[0] for c in calls], ["ci --no-audit --no-fund", "ls --all", "run build"])
        for call in calls:
            self.assertNotIn(os.path.realpath(self.repo), call.split(" @")[1])
        self.assertEqual(self.tree_state(), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "node_modules")))

    def test_missing_dependency_is_exit_2_with_command_and_output(self):
        write(os.path.join(self.repo, "package-lock.json"), '{"changed": true}')
        os.environ["FAKE_NPM_FAIL"] = "ls"
        result = dg.check(self.repo, self.base, self.spec(["package-lock.json"]), install=True, npm=self.npm)
        self.assertEqual((result["status"], result["exit"]), ("install_failed", 2))
        failure = result["install_failures"][0]
        self.assertEqual(failure["step"], "deps")
        self.assertIn("npm ls --all", failure["command"])
        self.assertIn("missing: left-pad", failure["output"])
        self.assertNotIn("build", [s["step"] for s in result["install"][0]["steps"]])

    def test_install_failure_stops_before_ls_and_scope_violation_is_combined(self):
        write(os.path.join(self.repo, "package-lock.json"), '{"changed": true}')
        os.environ["FAKE_NPM_FAIL"] = "ci"
        result = dg.check(self.repo, self.base, self.spec(["src/"]), install=True, npm=self.npm)
        self.assertEqual((result["status"], result["exit"]), ("out_of_scope+install_failed", 2))
        self.assertEqual([s["step"] for s in result["install"][0]["steps"]], ["install"])

    def test_python_requirements_pip_install_and_check_in_temp_venv(self):
        write(os.path.join(self.repo, "requirements.txt"), "# no packages\n")
        result = dg.check(self.repo, self.base, self.spec(["requirements.txt"]), install=True, timeout=300)
        self.assertEqual((result["status"], result["exit"]), ("ok", 0), json.dumps(result["install"], indent=1)[:600])
        self.assertEqual([s["step"] for s in result["install"][0]["steps"]], ["venv", "install", "deps"])
        self.assertTrue(result["install"][0]["steps"][-1]["command"].endswith("pip check"))
        broken = os.path.join(self.repo, "requirements.txt")
        write(broken, "./definitely-not-a-package-dir\n")
        failed = dg.check(self.repo, self.base, self.spec(["requirements.txt"]), install=True, timeout=300)
        self.assertEqual((failed["status"], failed["exit"]), ("install_failed", 2))
        self.assertEqual(failed["install_failures"][0]["step"], "install")

    def test_untracked_manifest_is_installed_from_the_copy(self):
        write(os.path.join(self.repo, "pkg/package.json"), json.dumps({"name": "pkg"}))
        result = dg.check(self.repo, self.base, self.spec(["pkg/"]), install=True, npm=self.npm)
        self.assertEqual(result["exit"], 0)
        self.assertTrue(open(self.log).read().splitlines()[0].split(" @")[1].endswith("copy/pkg"))

    def test_unsupported_ecosystem_is_listed_not_failed(self):
        write(os.path.join(self.repo, "go.mod"), "module x\n")
        result = dg.check(self.repo, self.base, self.spec(["go.mod"]), install=True, npm=self.npm)
        self.assertEqual(result["exit"], 0)
        self.assertTrue(result["install"][0]["steps"][0]["skipped"])


if __name__ == "__main__":
    unittest.main()
