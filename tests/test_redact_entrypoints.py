"""Credential masking through the real bin/daily-digest and bin/health-scan processes, with wholly synthetic canaries.

Only collection is replaced (a sitecustomize in a temp dir feeds fixture inputs); argument parsing, projection, sanitizing,
rendering and the exit paths are the shipped code. Assertions report labels only, never matched values.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRE, MID, SUF = "CANARY_PRE_71", "CANARY_MID_72", "CANARY_SUF_73"
CANARIES = (PRE, MID, SUF)
SITE = '''
import json, os, socket, sys
from datetime import datetime, timezone
def _deny(*a, **k):
    raise AssertionError("network forbidden")
socket.socket.connect = _deny
socket.create_connection = _deny
sys.path.insert(0, os.environ["F1_REPO"])
from conductor_orca import health_sources as src, health_scan as hs, health_digest as hd
case = json.load(open(os.environ["F1_FIXTURE"]))
now = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
policy = {"profiles": {"personal": {"company": "personal", "bot": "Nick", "status": "active"}}}
def gather(*a, **k):
    if case.get("error"):
        raise ValueError(case["error"])
    return {"now": now, "profiles": policy["profiles"], "http": {"phoenix": 200, "collector": 200, "nano_brain": 200,
            "nano_brain_text": '{"ready":true}'}, "docker_rc": 0, "usage": {"reports": []}, "workers": [],
            "items": {"personal": [{"number": 9, "title": case["title"], "status": "needs_you", "question": case["question"],
                                    "links": []}], "__nho__": []},
            "spans": {"personal": []}, "ledger": [], "judge_log": [], "jev": {"last_success": now, "probe": None}}
hd.gather = hs.gather = gather
hd.load_policy = hs.load_policy = lambda *a: policy
src.now_utc = lambda: now
def _forbidden(*a, **k):
    raise AssertionError("live source forbidden")
src.run_cmd = _forbidden
src.http_request = _forbidden
hd.gh_pr_state = _forbidden
'''


def values():
    """Synthetic sensitive values whose three segments are separated by quotes, backslashes, brackets and spaces."""
    url = "https://example.invalid/path"
    cases = {
        "url query in escaped JSON quote": json.dumps({"token": url + "?key=" + PRE + '"' + MID + '"' + SUF}),
        "url fragment in escaped JSON quote": json.dumps({"password": url + "#" + PRE + '"' + MID + '"' + SUF}),
        "url query with backslash then quote": json.dumps({"secret": url + "?k=" + PRE + '\\"' + MID + '"' + SUF}),
        "url userinfo with quote": json.dumps({"api_key": "https://" + PRE + '"' + MID + "@example.invalid/" + SUF}),
        "url query with bracket": "token=" + url + "?k=" + PRE + ")" + MID + "]" + SUF,
        "bare url with quote in query": "see " + url + "?k=" + PRE + '"' + MID + "&z=" + SUF,
        "bare url with bracket in fragment": "see " + url + "#" + PRE + ")" + MID + SUF,
        "escaped JSON": json.dumps({"token": PRE + '"' + MID + '"' + SUF}),
        "single quoted": "secret='%s\\'%s\\'%s' tail" % (PRE, MID, SUF),
        "quoted with spaces": 'password="%s %s %s"' % (PRE, MID, SUF),
        "unterminated": 'token="%s %s %s' % (PRE, MID, SUF),
    }
    nested = cases["url query in escaped JSON quote"]
    for depth in (1, 2):
        nested = json.dumps({"payload": nested})
        cases["url query nested %d" % depth] = nested
    return cases


def leaked(text):
    return [name for name in CANARIES if name in text]


class Entrypoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.site = os.path.join(cls.tmp.name, "site")
        os.mkdir(cls.site)
        with open(os.path.join(cls.site, "sitecustomize.py"), "w", encoding="utf-8") as handle:
            handle.write(SITE)
        for sub in ("home", "conductor", "cache"):
            os.mkdir(os.path.join(cls.tmp.name, sub))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_cli(self, name, args, fixture):
        path = os.path.join(self.tmp.name, "fixture.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(fixture, handle)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(self.tmp.name, "home"),
               "CONDUCTOR_HOME": os.path.join(self.tmp.name, "conductor"), "XDG_CACHE_HOME": os.path.join(self.tmp.name, "cache"),
               "TMPDIR": self.tmp.name, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": self.site, "F1_REPO": ROOT, "F1_FIXTURE": path}
        return subprocess.run([sys.executable, "-B", os.path.join(ROOT, "bin", name)] + args, cwd=self.tmp.name, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_successful_digest_outputs_hide_every_segment_in_every_format(self):
        for label, value in values().items():
            for fmt, args in (("md", ["--format", "md"]), ("plain", ["--format", "plain"]), ("json", ["--json"])):
                with self.subTest(case=label, format=fmt):
                    done = self.run_cli("daily-digest", args, {"title": "Synthetic task", "question": value})
                    self.assertEqual(done.returncode, 0)
                    self.assertEqual(leaked(done.stdout), [], "stdout leaked a canary segment")
                    self.assertEqual(leaked(done.stderr), [], "stderr leaked a canary segment")
                    if fmt == "json":
                        json.loads(done.stdout)

    def test_digest_title_and_error_exit_hide_every_segment(self):
        for label, value in values().items():
            with self.subTest(case=label, field="title"):
                done = self.run_cli("daily-digest", ["--format", "md"], {"title": value, "question": None})
                self.assertEqual(done.returncode, 0)
                self.assertEqual(leaked(done.stdout + done.stderr), [], "title leaked a canary segment")
            with self.subTest(case=label, field="error"):
                done = self.run_cli("daily-digest", ["--format", "md"], {"error": value})
                self.assertEqual(done.returncode, 2)
                self.assertEqual(leaked(done.stdout + done.stderr), [], "error exit leaked a canary segment")

    def test_health_scan_error_summary_and_stderr_hide_every_segment(self):
        for label, value in values().items():
            with self.subTest(case=label):
                out = os.path.join(self.tmp.name, "summary.txt")
                done = self.run_cli("health-scan", ["--precheck", "--out", out], {"error": value, "title": "x", "question": None})
                with open(out, encoding="utf-8") as handle:
                    summary = handle.read()
                self.assertEqual(done.returncode, 0)
                self.assertIn("RED: health-scan-error", summary)
                self.assertEqual(leaked(done.stdout + done.stderr + summary), [], "scanner error leaked a canary segment")

    def test_public_content_around_safe_urls_is_kept(self):
        question = "Review https://example.invalid/d?page=2 (see https://example.invalid/o) ok"
        for fmt, args in (("md", ["--format", "md"]), ("plain", ["--format", "plain"]), ("json", ["--json"])):
            with self.subTest(format=fmt):
                done = self.run_cli("daily-digest", args, {"title": "Synthetic public task", "question": question})
                self.assertEqual(done.returncode, 0)
                self.assertIn("Synthetic public task", done.stdout)
                self.assertIn("Review https://example.invalid/d (see https://example.invalid/o) ok", done.stdout)
                self.assertNotIn("page=2", done.stdout)


if __name__ == "__main__":
    unittest.main()
