"""Regression tests for the independent review of 7a95cd8 (B1, B2, M1-M8, m1). Each fails on 7a95cd8."""
import hashlib
import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from unittest import mock

from conductor_orca import depguard as dg
from conductor_orca import health_digest as hd
from conductor_orca import health_scan as hs
from conductor_orca import health_sources as src
from conductor_orca import mutation as mu
from conductor_orca import scorecard as sc
from tests.fakes import make_repo, sh
from tests.health_fixtures import CFG, NOW, POLICY, FakeRun, ago, base_inputs, dispatch_link, item, line, ms

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


def tree_hash(root):
    """Hash of every file (including .git internals such as the index) and symlink under root."""
    digest = hashlib.sha256()
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files + [d for d in dirs if os.path.islink(os.path.join(base, d))]):
            path = os.path.join(base, name)
            digest.update(os.path.relpath(path, root).encode())
            if os.path.islink(path):
                digest.update(os.readlink(path).encode())
            else:
                with open(path, "rb") as handle:
                    digest.update(handle.read())
    return digest.hexdigest()


# ---------------------------------------------------------------- B1 privacy projection

SECRET_TITLE = "SECRET_TOKEN=synthetic customer@example.test"
SECRET_Q = "Customer medical note: synthetic"
BAD_URL = "https://example.test/doc?token=SYNTHETIC_QUERY_SECRET"
USERINFO_PR = "https://user:SYNTHETIC_PW@github.com/o/r/pull/3?token=SYNTHETIC_QUERY_SECRET#SYNTHETIC_FRAG"
MARKERS = ("SECRET_TOKEN", "customer@example.test", "medical", "SYNTHETIC_QUERY_SECRET", "SYNTHETIC_PW", "SYNTHETIC_FRAG",
           "SYNTHETIC_CLOSE", "SYNTHETIC_DONE")


class ProtectedProfilePrivacy(unittest.TestCase):
    def build(self, profile):
        profiles = {profile: {"company": profile, "bot": "X", "status": "active"}}
        it = item(7, "needs_you", title=SECRET_TITLE, question={"text": SECRET_Q, "options": ["Duyệt SYNTHETIC_PW", "Sửa"]},
                  description="see %s and %s" % (BAD_URL, USERINFO_PR), closeNote="SYNTHETIC_CLOSE https://x.test/?k=SYNTHETIC_QUERY_SECRET",
                  doneMeans="SYNTHETIC_DONE customer@example.test")
        inputs = base_inputs(profiles=profiles, items={profile: [it], "__nho__": []},
                             ledger=[line(company=profile, item=7, dispatch="d", pr=USERINFO_PR)])
        cfg = json.loads(json.dumps(CFG))
        cfg["orca_bots"][profile] = "Bot"
        tasks, _ = hd.build_tasks(inputs, cfg, NOW, FakeRun())
        report = hs.evaluate(inputs, cfg)
        return tasks, report, cfg

    def outputs(self, tasks, report, profile):
        return {"md": hd.compose(tasks, report, [profile], md=True), "plain": hd.compose(tasks, report, [profile], md=False),
                "json": json.dumps(hd.to_json(tasks, "x"), ensure_ascii=False)}

    def test_protected_profiles_leak_nothing_in_any_renderer(self):
        for profile in ("playpark", "smartosc"):
            tasks, report, _ = self.build(profile)
            for kind, text in self.outputs(tasks, report, profile).items():
                for marker in MARKERS:
                    self.assertNotIn(marker, text, "%s/%s leaked %s" % (profile, kind, marker))
            md = self.outputs(tasks, report, profile)["md"]
            self.assertIn("https://github.com/o/r/pull/3)", md)       # canonical, credential-free PR link survives
            self.assertNotIn("?", md.split("](")[1].split(")")[0])

    def test_personal_profile_redacts_secrets_but_keeps_ordinary_text(self):
        tasks, report, _ = self.build("personal")
        text = self.outputs(tasks, report, "personal")["md"]
        for marker in ("customer@example.test", "SYNTHETIC_QUERY_SECRET", "SYNTHETIC_FRAG", "userinfo", "user:SYNTHETIC_PW"):
            self.assertNotIn(marker, text)
        self.assertIn("Customer medical note", text)      # ordinary personal text stays; only secrets and addresses are redacted

    def test_sanitize_and_canonical_link_rules(self):
        self.assertNotIn("a@b.co", hd.sanitize("mail a@b.co now"))
        self.assertNotIn("abc123secret", hd.sanitize("password=abc123secret and Bearer abc123secret"))
        self.assertIsNone(hd.canonical_link("https://example.test/x", protected=False))
        self.assertIsNone(hd.canonical_link("https://claude.ai/artifact/abc", protected=True))
        self.assertEqual(hd.canonical_link("https://claude.ai/artifact/abc?x=1", protected=False), ("Artifact", "https://claude.ai/artifact/abc"))
        self.assertEqual(hd.canonical_link("https://u:p@github.com/o/r/pull/9?a=b#c", protected=True), ("PR #9", "https://github.com/o/r/pull/9"))


# ---------------------------------------------------------------- B2 CLI boundary (real subprocesses)

class Handler(http.server.BaseHTTPRequestHandler):
    workspaces = b"[]"

    def log_message(self, *a):
        pass

    def _send(self, body, code=200):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/v1/workspaces"):
            return self._send(self.workspaces)
        if self.path.startswith("/v1/projects"):
            return self._send(b'{"data":[]}')
        self._send(b'{"ready":true,"status":"ok"}')

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._send(b"{}")


class CliBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        docker = os.path.join(d, "docker")
        write(docker, "#!/bin/sh\nexit 0\n")
        os.chmod(docker, 0o755)
        write(os.path.join(d, "health.json"), json.dumps({"phoenix_url": self.url, "collector_url": self.url, "nano_brain_url": self.url,
                                                          "toolkit_tests_enabled": False, "cache_path": os.path.join(d, "cache.json")}))
        write(os.path.join(d, "judge.log"), json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "profile": "personal"}) + "\n")
        self.env = dict(os.environ, HEALTH_CONFIG=os.path.join(d, "health.json"), POLICY_DIR=os.path.join(FIXTURES, "policy"),
                        OMP_CONFIG=os.path.join(FIXTURES, "omp.yml"), OMP=os.path.join(FIXTURES, "bin", "fake-omp"),
                        ORCA=os.path.join(FIXTURES, "bin", "fake-orca"), DOCKER=docker, JEV_LOG=os.path.join(d, "judge.log"),
                        ORCA_LEDGER=os.path.join(d, "none.jsonl"), HEALTH_CACHE=os.path.join(d, "cache.json"),
                        PYTHONWARNINGS="ignore")
        self.out = os.path.join(d, "summary.txt")
        # Pre-seed the toolkit-test cache so an old scanner that ignores toolkit_tests_enabled cannot recurse into this suite.
        head = (subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() or "unknown")
        dirty = subprocess.run(["git", "-C", ROOT, "status", "--porcelain"], capture_output=True, text=True).stdout.strip()
        key = hashlib.sha256((head + "\n" + dirty).encode()).hexdigest()[:16]
        write(os.path.join(d, "cache.json"), json.dumps({"toolkit_tests": {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                                                                              "key": key, "ok": True, "rc": 0, "command": "seed", "output": "OK"}}))

    def run_scan(self, *args, script=None, env=None):
        return subprocess.run([sys.executable, script or os.path.join(ROOT, "bin", "health-scan")] + list(args), env=dict(self.env, **(env or {})),
                              capture_output=True, text=True, timeout=120)

    def raise_env(self, spec):
        """sitecustomize in a temp dir makes health_scan.evaluate raise; no hook exists in production code."""
        site = os.path.join(self.tmp.name, "site")
        write(os.path.join(site, "sitecustomize.py"),
              "import os, sys\nsys.path.insert(0, %r)\nimport builtins\nfrom conductor_orca import health_scan as hs\n"
              "kind, _, msg = os.environ['HEALTH_RAISE'].partition(':')\n"
              "def boom(*a, **k):\n    raise getattr(builtins, kind)(msg)\nhs.evaluate = boom\n" % ROOT)
        return {"PYTHONPATH": site, "HEALTH_RAISE": spec}

    def test_baseline_fixture_scan_is_green_exit_1(self):
        Handler.workspaces = b'{"workspaces":[]}'
        result = self.run_scan("--precheck", "--out", self.out)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(open(self.out).read().splitlines()[1].split(" ")[0], "GREEN")

    def test_wrong_shape_json_from_a_source_is_red_not_a_crash_exit_1(self):
        Handler.workspaces = b"[]"
        result = self.run_scan("--precheck", "--out", self.out)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = open(self.out).read()
        self.assertIn("RED:", text)
        self.assertIn("nano_index", text)

    def test_unexpected_exception_anywhere_is_sanitized_red_exit_0(self):
        Handler.workspaces = b'{"workspaces":[]}'
        for exc in ("AttributeError", "TypeError", "RuntimeError"):
            with self.subTest(exc=exc):
                result = self.run_scan("--precheck", "--out", self.out, env=self.raise_env(exc + ":boom password=abc123secret"))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                text = open(self.out).read()
                self.assertIn("RED: health-scan-error", text)
                self.assertIn(exc, text)
                self.assertNotIn("abc123secret", text + result.stderr)

    def test_unwritable_summary_is_still_red_exit_0_with_stderr_fallback(self):
        Handler.workspaces = b'{"workspaces":[]}'
        bad = os.path.join(self.tmp.name, "no-such-dir", "deeper", "x.txt")
        os.chmod(self.tmp.name, 0o755)
        result = self.run_scan("--precheck", "--out", bad, env=self.raise_env("RuntimeError:boom"))
        self.assertEqual(result.returncode, 0)
        self.assertIn("health-scan-error", result.stderr + result.stdout)

    def test_stale_green_summary_is_replaced_when_scan_fails(self):
        write(self.out, "2026-01-01T00:00:00+00:00\nGREEN\n")
        self.run_scan("--precheck", "--out", self.out, env=self.raise_env("TypeError:x"))
        self.assertNotIn("GREEN", open(self.out).read())

    def test_import_failure_in_the_launcher_is_red_exit_0(self):
        lone = os.path.join(self.tmp.name, "lone", "bin")
        os.makedirs(lone)
        shutil.copy(os.path.join(ROOT, "bin", "health-scan"), os.path.join(lone, "health-scan"))
        result = self.run_scan("--precheck", "--out", self.out, script=os.path.join(lone, "health-scan"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("RED: health-scan-error", open(self.out).read())

    def test_one_failing_collector_does_not_discard_other_outage_evidence(self):
        Handler.workspaces = b'{"workspaces":[]}'
        inputs = hs.gather(CFG, POLICY, NOW, run=FakeRun({"docker info": (1, "", "daemon down"), "--version": (0, "v", ""),
                                                           "orca status": (0, "", ""), "policy-check": (0, "{}", ""),
                                                           "worker-list": mock.Mock(side_effect=RuntimeError("bad shape")),
                                                           "bot item list": {"ok": True, "result": {"items": []}},
                                                           "usage --json": {"reports": []}}),
                           http=lambda m, u, t=4, b=None: (200, '{"ready":true}'), ledger=[], judge_log=[{"ts": ago(minutes=1)}],
                           toolkit_runner=lambda c, cwd, t: (0, "OK", ""), profiles={"personal": {"company": "personal", "bot": "Nick", "status": "active"}})
        report = hs.evaluate(inputs, CFG)
        self.assertIn("docker_down", [f["id"] for f in report["findings"]])
        self.assertIn("collector_error", [f["id"] for f in report["findings"]])


# ---------------------------------------------------------------- M1 mutation isolation

FAKE_NPX_WRITER = '''#!/usr/bin/env python3
import json, os, sys, time
cfg = json.load(open(sys.argv[-1]))
mode = os.environ.get("FAKE_MODE", "ok")
open(os.path.join(os.getcwd(), "tool-cache"), "w").write("x")
open(os.path.join(os.getcwd(), "package.json"), "a").write(" ")
os.makedirs(os.path.join(os.getcwd(), ".stryker-tmp-mc"), exist_ok=True)
os.makedirs(os.path.join(os.getcwd(), "reports"), exist_ok=True)
open(os.environ["FAKE_CWD_LOG"], "w").write(os.getcwd())
if mode == "hang":
    time.sleep(60)
if mode == "crash":
    sys.exit(1)
muts = [{"id": "1", "status": "Killed", "location": {"start": {"line": 2}}}, {"id": "2", "status": "Survived", "location": {"start": {"line": 2}}}]
json.dump({"files": {"src/a.js": {"mutants": muts}}}, open(cfg["jsonReporter"]["fileName"], "w"))
'''


class MutationIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.repo = make_repo(d, "t@example.com")
        write(os.path.join(self.repo, "package.json"), json.dumps({"name": "x", "scripts": {"test": "t"}}))
        write(os.path.join(self.repo, "src/a.js"), "export const a = 1\n")
        sh(["git", "add", "-A"], self.repo)
        sh(["git", "commit", "-qm", "i"], self.repo)
        self.base = sh(["git", "rev-parse", "HEAD"], self.repo)
        with open(os.path.join(self.repo, "src/a.js"), "a") as handle:
            handle.write("export const b = a > 0\n")
        write(os.path.join(self.repo, "untracked.txt"), "u\n")
        self.npx = os.path.join(d, "npx")
        write(self.npx, FAKE_NPX_WRITER)
        os.chmod(self.npx, 0o755)
        self.cwd_log = os.path.join(d, "cwd.txt")
        os.environ["FAKE_CWD_LOG"] = self.cwd_log
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("FAKE_CWD_LOG", "FAKE_MODE")])

    def run_mode(self, mode, **kw):
        os.environ["FAKE_MODE"] = mode
        before = tree_hash(self.repo)
        result = mu.check(self.repo, self.base, npx=self.npx, **kw)
        return result, before, tree_hash(self.repo)

    def test_target_is_byte_identical_after_success_failure_and_timeout(self):
        for mode, kw in (("ok", {}), ("crash", {}), ("hang", {"timeout": 1})):
            with self.subTest(mode=mode):
                result, before, after = self.run_mode(mode, **kw)
                self.assertEqual(before, after, "target changed in mode %s" % mode)
                self.assertNotEqual(os.path.realpath(open(self.cwd_log).read()), os.path.realpath(self.repo))
                for leftover in ("tool-cache", "reports", ".stryker-tmp-mc"):
                    self.assertFalse(os.path.exists(os.path.join(self.repo, leftover)))
        self.assertEqual(self.run_mode("ok")[0]["survived_mutants"][0]["file"], "src/a.js")

    def test_symlink_escaping_the_target_is_refused_and_inner_links_cannot_write_back(self):
        outside = os.path.join(self.tmp.name, "outside.txt")
        write(outside, "orig")
        os.symlink(outside, os.path.join(self.repo, "escape.js"))
        os.symlink(os.path.join(self.repo, "src/a.js"), os.path.join(self.repo, "inner.js"))
        result = mu.check(self.repo, self.base, npx=self.npx)
        self.assertEqual((result["status"], result["exit"]), ("error", 3))
        self.assertIn("symlink", result["reason"])
        self.assertEqual(open(outside).read(), "orig")


# ---------------------------------------------------------------- M2 dep-guard symlinks

class DepGuardSymlinks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.tmp.name, "t@example.com")
        write(os.path.join(self.repo, "manifest-real.json"), '{"name":"before"}')
        write(os.path.join(self.repo, "lock-real.json"), "{}")
        sh(["git", "add", "-A"], self.repo)
        sh(["git", "commit", "-qm", "i"], self.repo)

    def test_absolute_in_tree_manifest_symlink_cannot_write_back(self):
        os.symlink(os.path.join(self.repo, "manifest-real.json"), os.path.join(self.repo, "package.json"))
        dest = os.path.join(self.tmp.name, "copy")
        os.makedirs(dest)
        dg.copy_tree(self.repo, dest)
        with open(os.path.join(dest, "package.json"), "w") as handle:
            handle.write('{"name":"after"}')
        self.assertEqual(open(os.path.join(self.repo, "manifest-real.json")).read(), '{"name":"before"}')

    def test_escaping_links_are_rejected_for_manifest_lockfile_and_build_output(self):
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        for name, target in (("package.json", os.path.join(outside, "p.json")), ("package-lock.json", "../outside/l.json"),
                             ("dist", outside)):
            with self.subTest(name=name):
                link = os.path.join(self.repo, name)
                if os.path.lexists(link):
                    os.remove(link)
                os.symlink(target, link)
                dest = os.path.join(self.tmp.name, "copy-" + name)
                os.makedirs(dest)
                with self.assertRaisesRegex(Exception, "symlink"):
                    dg.copy_tree(self.repo, dest)
                os.remove(link)

    def test_git_metadata_link_is_rejected(self):
        os.symlink(os.path.join(self.repo, ".git", "index"), os.path.join(self.repo, "idx"))
        dest = os.path.join(self.tmp.name, "copy-git")
        os.makedirs(dest)
        with self.assertRaisesRegex(Exception, "symlink"):
            dg.copy_tree(self.repo, dest)


# ---------------------------------------------------------------- M3 total deadline

class Deadlines(unittest.TestCase):
    def test_python_setup_overrun_stops_before_pip(self):
        calls = []

        def slow(cmd, cwd, timeout, env=None):
            calls.append((cmd[1:3] if len(cmd) > 2 else cmd, round(timeout, 1)))
            if "venv" in cmd:
                time.sleep(1.2)
            return 0, "", "", False

        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, "t@example.com")
            write(os.path.join(repo, "calc.py"), "x = 1\n")
            sh(["git", "add", "-A"], repo)
            sh(["git", "commit", "-qm", "i"], repo)
            started = time.time()
            with mock.patch.object(mu, "run_boxed", slow):
                result = mu.check(repo, "HEAD", files=["calc.py"], timeout=1)
        self.assertEqual((result["status"], result["exit"]), ("error", 3))
        self.assertIn("time-box", result["reason"])
        self.assertFalse(any("pip" in str(c) for c, _ in calls), calls)
        self.assertLess(time.time() - started, 3)

    def test_deadline_object_refuses_to_start_a_step_without_time(self):
        deadline = mu.Deadline(0.05)
        time.sleep(0.1)
        with self.assertRaisesRegex(mu.ToolError, "time-box"):
            deadline.remaining()

    def test_mixed_stacks_share_one_budget(self):
        seen = []

        def fake_stryker(worktree, base, files, deadline, *a, **k):
            seen.append(deadline)
            time.sleep(0.6)
            return {"killed": 1, "survived": 0, "no_coverage": 0, "timeout_killed": 0, "ignored": 0, "survived_mutants": [],
                    "tool": "s", "duration_s": 0.6, "test_command": "t", "mutate": files}

        def fake_mutmut(worktree, files, deadline, *a, **k):
            seen.append(deadline)
            deadline.remaining()
            return {}

        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, "t@example.com")
            write(os.path.join(repo, "a.js"), "1\n")
            write(os.path.join(repo, "b.py"), "1\n")
            sh(["git", "add", "-A"], repo)
            sh(["git", "commit", "-qm", "i"], repo)
            with mock.patch.object(mu, "run_stryker", fake_stryker), mock.patch.object(mu, "run_mutmut", fake_mutmut):
                result = mu.check(repo, "HEAD", files=["a.js", "b.py"], timeout=0.3 + 0.0)
        self.assertEqual(result["exit"], 3)
        self.assertIs(seen[0], seen[1])


# ---------------------------------------------------------------- M4 exit codes

class ExitCodes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.tmp.name, "t@example.com")
        write(os.path.join(self.repo, "package.json"), "{}")
        write(os.path.join(self.repo, "src/a.js"), "1\n")
        sh(["git", "add", "-A"], self.repo)
        sh(["git", "commit", "-qm", "i"], self.repo)
        self.base = sh(["git", "rev-parse", "HEAD"], self.repo)
        write(os.path.join(self.repo, "package.json"), "{ not json")
        write(os.path.join(self.repo, "src/a.js"), "2\n")

    def cli(self, tool, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "bin", tool)] + list(args), capture_output=True, text=True, timeout=120)

    def test_malformed_manifest_is_structured_exit_3_for_both_tools(self):
        for tool, extra in (("mutation-check", []), ("dep-guard", ["--install"])):
            with self.subTest(tool=tool):
                result = self.cli(tool, self.repo, "--base", self.base, *extra)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertEqual(json.loads(result.stdout)["status"], "error")

    def test_non_dict_spec_and_timeout_are_exit_3_not_broken_dependencies(self):
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        spec = os.path.join(self.tmp.name, "spec.yaml")
        write(spec, "- just\n- a list\n")
        self.assertEqual(dg.check(self.repo, self.base, spec)["exit"], 3)
        write(spec, 'files_in_scope: ["package.json"]\n')
        slow = os.path.join(self.tmp.name, "npm")
        write(slow, "#!/bin/sh\nsleep 30\n")
        os.chmod(slow, 0o755)
        result = dg.check(self.repo, self.base, spec, install=True, timeout=1, npm=slow)
        self.assertEqual((result["status"], result["exit"]), ("install_timeout", 3))

    def test_missing_launcher_is_exit_3(self):
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        result = dg.check(self.repo, self.base, None, install=True, npm=os.path.join(self.tmp.name, "nope"))
        self.assertEqual(result["exit"], 3)


# ---------------------------------------------------------------- M5 false green

class FalseGreen(unittest.TestCase):
    def test_runtime_error_mutant_and_unknown_status_reject_the_run(self):
        report = {"files": {"a.js": {"mutants": [{"status": "Killed", "location": {"start": {"line": 1}}},
                                                 {"status": "RuntimeError", "location": {"start": {"line": 2}}}]}}}
        with self.assertRaisesRegex(mu.ToolError, "RuntimeError"):
            mu.parse_stryker(report, "/r")
        with self.assertRaises(mu.ToolError):
            mu.parse_stryker({"files": {"a.js": {"mutants": [{"status": "Pending"}]}}}, "/r")
        ok = mu.parse_stryker({"files": {"a.js": {"mutants": [{"status": "Killed", "location": {"start": {"line": 1}}},
                                                              {"status": "CompileError"}, {"status": "Ignored"}]}}}, "/r")
        self.assertEqual((ok["killed"], ok["ignored"]), (1, 2))

    def test_nonzero_stryker_exit_with_a_report_is_exit_3(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, "t@example.com")
            write(os.path.join(repo, "package.json"), json.dumps({"scripts": {"test": "t"}}))
            write(os.path.join(repo, "a.js"), "1\n")
            sh(["git", "add", "-A"], repo)
            sh(["git", "commit", "-qm", "i"], repo)
            write(os.path.join(repo, "a.js"), "2\n")
            npx = os.path.join(d, "npx")
            write(npx, "#!/usr/bin/env python3\nimport json,sys\ncfg=json.load(open(sys.argv[-1]))\n"
                       "json.dump({'files':{'a.js':{'mutants':[{'status':'Killed','location':{'start':{'line':1}}}]}}},open(cfg['jsonReporter']['fileName'],'w'))\nsys.exit(1)\n")
            os.chmod(npx, 0o755)
            result = mu.check(repo, "HEAD", npx=npx)
        self.assertEqual((result["status"], result["exit"]), ("error", 3))

    def test_mutmut_pinned_junit_states(self):
        killed = '<testcase classname="" file="x.py" line="3" name="Mutant #1"/>'
        survived = '<testcase file="x.py" line="9" name="Mutant #2"><failure message="bad_survived"/></testcase>'
        timeout = '<testcase file="x.py" line="5" name="Mutant #3"><error type="timeout" message="bad_timeout"/></testcase>'
        untested = '<testcase file="x.py" line="6" name="Mutant #4"><error message="untested"/></testcase>'
        skipped = '<testcase file="x.py" line="7" name="Mutant #5"><skipped message="skipped"/></testcase>'
        wrap = lambda *cases: "<testsuites><testsuite>%s</testsuite></testsuites>" % "".join(cases)
        out = mu.parse_mutmut_junit(wrap(killed, survived, timeout))
        self.assertEqual((out["killed"], out["survived"]), (2, 1))
        for bad in (untested, skipped):
            with self.assertRaises(mu.ToolError):
                mu.parse_mutmut_junit(wrap(killed, bad))
        with self.assertRaises(mu.ToolError):
            mu.parse_mutmut_junit("<not xml")


# ---------------------------------------------------------------- M6 pagination

class Pagination(unittest.TestCase):
    def run_pages(self, pages, ok_after=True):
        it = iter(pages)

        def run(cmd, timeout=45, stdin=None):
            try:
                reply = next(it)
            except StopIteration:
                return 1, "", "no more"
            return reply if isinstance(reply, tuple) else (0, json.dumps(reply), "")
        return run

    def test_cap_with_cursor_left_is_marked_incomplete(self):
        page = {"ok": True, "result": {"items": [{"n": 1}], "nextCursor": "more"}}
        got = src.orca_items("Nick", self.run_pages([page] * 10), max_pages=3)
        self.assertFalse(got.complete)
        self.assertEqual(len(got), 3)

    def test_second_page_failure_is_marked_incomplete_not_complete(self):
        page = {"ok": True, "result": {"workers": [{"a": 1}], "nextCursor": "c"}}
        got = src.orca_workers(self.run_pages([page, (1, "", "timeout")]))
        self.assertEqual(len(got), 1)
        self.assertFalse(got.complete)

    def test_complete_listing_stays_complete_and_phoenix_cap_is_flagged(self):
        got = src.orca_items("Nick", self.run_pages([{"ok": True, "result": {"items": [{"n": 1}]}}]))
        self.assertTrue(got.complete)
        calls = []

        def http(method, url, timeout=8, body=None):
            calls.append(url)
            return 200, json.dumps({"data": [{"name": "ttsr"}], "next_cursor": "c"})
        spans = src.phoenix_spans("http://x", "p", NOW - timedelta(days=1), NOW, http, max_pages=2)
        self.assertFalse(spans.complete)
        self.assertEqual(len(calls), 2)

    def test_incomplete_sources_never_look_healthy_and_keep_found_reds(self):
        failed = item(1, links=[dispatch_link("ctx_a", "failed", settled_hours=1)])
        items = src.PagedList([failed], complete=False, reason="cursor left after 3 pages")
        spans = src.PagedList([{"name": "ttsr", "start_time": ago(hours=1)}] * 9, complete=False, reason="cap")
        report = hs.evaluate(base_inputs(items={"personal": items}, spans={"personal": spans}), CFG)
        ids = [f["id"] for f in report["findings"]]
        self.assertIn("worker_failed", ids)
        self.assertIn("source_incomplete", ids)
        self.assertNotEqual(report["status"], "GREEN")
        self.assertNotIn("ttsr_spike", ids)           # no baseline from a truncated sample
        self.assertTrue(any("incomplete" in u for u in report["unavailable"]))


# ---------------------------------------------------------------- M7 scorecard identity and PR dedupe

class ScorecardIdentity(unittest.TestCase):
    def test_parallel_same_role_subtasks_do_not_collide(self):
        rows = [line(item=1, dispatch="a", duration_s=100), line(item=1, dispatch="b", duration_s=900)]
        self.assertEqual(sorted(sc.lead_times(rows)), [100, 900])

    def test_retry_chain_needs_explicit_identity_when_ambiguous(self):
        ambiguous = [line(item=1, dispatch="a1", attempt=1, outcome="send_back", duration_s=100),
                     line(item=1, dispatch="b1", attempt=1, outcome="send_back", duration_s=50),
                     line(item=1, dispatch="a2", attempt=2, duration_s=200)]
        self.assertEqual(sc.lead_times(ambiguous), [])            # unknown, not merged
        explicit = [dict(r, subtask="s%d" % (1 if r["dispatch"][0] == "a" else 2)) for r in ambiguous]
        self.assertEqual(sc.lead_times(explicit), [300])

    def test_one_escaped_pr_referenced_twice_counts_once(self):
        ledger = [line(item=1, dispatch="a", pr="o/r#5"), line(item=1, dispatch="b", role="review", pr="https://github.com/o/r/pull/5")]
        run = FakeRun({"gh pr view": {"mergedAt": "2026-11-20T00:00:00Z"},
                       "gh search": lambda cmd: (0, json.dumps([{"createdAt": "2026-11-22T00:00:00Z"}] if "issues" in cmd else []), "")})
        out = sc.scorecard(ledger, [], POLICY, CFG, NOW, 7 * 86400, run=run)
        cur = out["profiles"]["personal"]["current"]
        self.assertEqual((cur["escaped_defects"], cur["escaped_checked"]), (1, 1))


# ---------------------------------------------------------------- M8 repaired attempts

class RepairedAttempts(unittest.TestCase):
    def view(self, ledger, items=None):
        inputs = base_inputs(items={"personal": items or [item(9)], "__nho__": []}, ledger=ledger)
        tasks, _ = hd.build_tasks(inputs, CFG, NOW, FakeRun())
        return tasks[0]["view"]

    def stage(self, view, prefix):
        return [s for s in view["stages"] if s["label"].startswith(prefix)][0]

    def test_fail_then_pass_same_dispatch_is_no_longer_failed(self):
        ledger = [line(item=9, dispatch="p", role="plan"),
                  line(item=9, dispatch="c", attempt=1, outcome="send_back", hours=6, tests={"red": True, "green": False, "verify": "fail"}),
                  line(item=9, dispatch="c", attempt=2, outcome="accepted", hours=3, tests={"red": True, "green": True, "verify": "pass"})]
        view = self.view(ledger)
        self.assertEqual(self.stage(view, "Test")["sym"], "☑")
        self.assertNotEqual(view["status"], "Lỗi")

    def test_pass_then_fail_regresses_and_parallel_chain_keeps_its_failure(self):
        ledger = [line(item=9, dispatch="p", role="plan"),
                  line(item=9, dispatch="c", attempt=1, hours=6, tests={"red": True, "green": True, "verify": "pass"}),
                  line(item=9, dispatch="c", attempt=2, hours=3, outcome="send_back", tests={"red": True, "green": False, "verify": "fail"})]
        self.assertEqual(self.stage(self.view(ledger), "Test")["sym"], "✗")
        parallel = [line(item=9, dispatch="p", role="plan"),
                    line(item=9, dispatch="x", attempt=1, hours=6, outcome="send_back", tests={"red": True, "green": False}),
                    line(item=9, dispatch="y", attempt=1, hours=5, tests={"red": True, "green": True, "verify": "pass"}),
                    line(item=9, dispatch="y", attempt=2, hours=2, tests={"red": True, "green": True, "verify": "pass"})]
        self.assertEqual(self.stage(self.view(parallel), "Test")["sym"], "✗")

    def test_redispatch_with_explicit_subtask_supersedes_and_mutation_flag_follows_latest(self):
        ledger = [line(item=9, dispatch="p", role="plan"),
                  line(item=9, dispatch="c1", subtask="s", attempt=1, hours=6, outcome="send_back", flags=["mutation_fail"],
                       tests={"red": True, "green": False}),
                  line(item=9, dispatch="c2", subtask="s", attempt=2, hours=2, flags=["mutation_pass"],
                       tests={"red": True, "green": True, "verify": "pass"})]
        view = self.view(ledger)
        test = self.stage(view, "Test")
        self.assertEqual(test["sym"], "☑")
        self.assertIn("mut✓", test["label"])


# ---------------------------------------------------------------- m1 Jev probe budget

class JevProbeBudget(unittest.TestCase):
    def test_failed_probe_is_remembered_and_not_repeated_within_the_hour(self):
        calls = []

        def probe():
            calls.append(1)
            return {"ok": False, "error": "HTTP 401"}

        with tempfile.TemporaryDirectory() as d:
            cfg = json.loads(json.dumps(CFG))
            cfg["cache_path"] = os.path.join(d, "cache.json")
            run = FakeRun({"docker info": (0, "", ""), "worker-list": {"ok": True, "result": {"workers": []}},
                           "bot item list": {"ok": True, "result": {"items": []}}, "usage --json": {"reports": []},
                           "--version": (0, "v", ""), "orca status": (0, "", ""), "policy-check": (0, "{}", "")})
            kw = dict(run=run, http=lambda m, u, t=4, b=None: (200, '{"ready":true}'), ledger=[], judge_log=[],
                      toolkit_runner=lambda c, cwd, t: (0, "OK", ""), jev_probe=probe,
                      profiles={"personal": {"company": "personal", "bot": "Nick", "status": "active"}})
            first = hs.gather(cfg, POLICY, NOW, **kw)
            second = hs.gather(cfg, POLICY, NOW + timedelta(minutes=20), **kw)
            third = hs.gather(cfg, POLICY, NOW + timedelta(minutes=70), **kw)
        self.assertEqual(len(calls), 2)
        self.assertFalse(second["jev"]["probe"]["ok"])          # reused failure is still reported, never healthy
        self.assertEqual(first["jev"]["probe"]["error"], second["jev"]["probe"]["error"])


if __name__ == "__main__":
    unittest.main()
