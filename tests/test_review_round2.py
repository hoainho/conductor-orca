"""Regression tests for re-review 67ef0b3 (B1, M3, M6, M7, M8, pick, N1, N2, Orca CLI lookup). Each fails on 67ef0b3."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import timedelta
from unittest import mock

from conductor_orca import health_digest as hd
from conductor_orca import health_scan as hs
from conductor_orca import health_sources as src
from conductor_orca import isolate
from conductor_orca import mutation as mu
from conductor_orca import picker
from conductor_orca import redact
from conductor_orca import scorecard as sc
from tests.fakes import make_repo, sh
from tests.health_fixtures import CFG, NOW, POLICY, FakeRun, ago, base_inputs, dispatch_link, item, line
from tests.o2_fixtures import OMP_CONFIG, PROFILE, PROVIDERS


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


class B1ErrorChannels(unittest.TestCase):
    def test_page_failure_secret_never_reaches_the_protected_digest(self):
        page = {"ok": True, "result": {"items": [item(1, title="x")], "nextCursor": "c"}}
        replies = iter([(0, json.dumps(page), ""), (1, "", "token=SYNTHETIC_PAGE_SECRET")])
        items = src.orca_items("Yara", lambda cmd, timeout=45, stdin=None: next(replies))
        profiles = {"smartosc": {"company": "smartosc", "bot": "X", "status": "active"}}
        inputs = base_inputs(profiles=profiles, items={"smartosc": items, "__nho__": []}, spans={"smartosc": []})
        cfg = json.loads(json.dumps(CFG))
        cfg["orca_bots"]["smartosc"] = "Yara"
        report = hs.evaluate(inputs, cfg)
        tasks, _ = hd.build_tasks(inputs, cfg, NOW, FakeRun())
        text = hd.compose(tasks, report, ["smartosc"]) + json.dumps(hd.to_json(tasks, "x")) + json.dumps(report)
        self.assertNotIn("SYNTHETIC_PAGE_SECRET", text)
        self.assertIn("incomplete", text)

    def test_common_credential_encodings_are_redacted(self):
        cases = ["Authorization: Bearer SYNTHETIC_CREDENTIAL", '{"token":"SYNTHETIC_CREDENTIAL"}', 'password="SYNTHETIC TWO WORDS"',
                 "api_key = 'SYNTHETIC TWO WORDS'", "curl -H 'Authorization: Basic SYNTHETIC_CREDENTIAL' x", "X-Api-Key: SYNTHETIC_CREDENTIAL"]
        for case in cases:
            with self.subTest(case=case):
                out = redact.sanitize(case)
                self.assertNotIn("SYNTHETIC_CREDENTIAL", out)
                self.assertNotIn("TWO WORDS", out)
                self.assertNotIn("TWO", out)

    def test_digest_cli_error_is_sanitized(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with mock.patch.object(hd, "run_digest", side_effect=ValueError("password=SYNTHETIC_PASSWORD")), redirect_stderr(buf):
            self.assertEqual(hd.main([]), 2)
        self.assertNotIn("SYNTHETIC_PASSWORD", buf.getvalue())

    def test_unavailable_entries_are_sanitized_at_the_source(self):
        items = src.PagedList([item(1)], complete=False, reason="page 2 failed: password=SYNTHETIC_PASSWORD")
        report = hs.evaluate(base_inputs(items={"personal": items}), CFG)
        self.assertNotIn("SYNTHETIC_PASSWORD", json.dumps(report))

    def test_protected_error_does_not_expose_arbitrary_private_text(self):
        private = "Private internal customer details"
        items = src.PagedList([item(1)], complete=False, reason=private)
        profiles = {"smartosc": {"company": "smartosc", "bot": "Yara", "status": "active"}}
        inputs = base_inputs(profiles=profiles, items={"smartosc": items, "__nho__": []}, spans={"smartosc": []})
        inputs["collector_errors"] = [{"name": "items:smartosc", "error": private}]
        self.assertNotIn(private, json.dumps(hs.evaluate(inputs, CFG)))


class M3CopyDeadline(unittest.TestCase):
    def test_blocking_copy_is_cut_off_at_the_deadline(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, "t@example.com")
            for n in range(3):
                write(os.path.join(repo, "f%d.js" % n), "1\n")
            sh(["git", "add", "-A"], repo)
            sh(["git", "commit", "-qm", "i"], repo)
            write(os.path.join(repo, "f0.js"), "2\n")
            write(os.path.join(repo, "package.json"), '{"scripts":{"test":"t"}}')
            real = shutil.copy2

            def slow(src_path, target):
                time.sleep(1.2)
                return real(src_path, target)

            started = time.time()
            with mock.patch.object(shutil, "copy2", slow):
                result = mu.check(repo, "HEAD", files=["f0.js"], timeout=0.25)
            self.assertLess(time.time() - started, 0.8)
            self.assertEqual((result["status"], result["exit"]), ("error", 3))
            self.assertIn("time-box", result["reason"])


class M6WorkerOnlyIncomplete(unittest.TestCase):
    def test_incomplete_worker_list_is_a_visible_non_green_finding(self):
        workers = src.PagedList([{"dispatchId": "a"}], complete=False, reason="cursor still present after 10 pages")
        report = hs.evaluate(base_inputs(workers=workers), CFG)
        self.assertIn("source_incomplete", [f["id"] for f in report["findings"]])
        self.assertNotEqual(report["status"], "GREEN")


class M7Identity(unittest.TestCase):
    def test_explicit_chain_across_the_window_boundary_keeps_its_predecessor(self):
        ledger = [line(item=1, dispatch="a1", subtask="S", attempt=1, outcome="send_back", hours=180, duration_s=100),
                  line(item=1, dispatch="a2", subtask="S", attempt=2, hours=2, duration_s=200)]
        out = sc.scorecard(ledger, [], POLICY, CFG, NOW, 7 * 86400, use_gh=False)
        self.assertEqual(out["profiles"]["personal"]["current"]["lead_time_p50_s"], 300)

    def test_lone_later_attempt_without_predecessor_is_unknown_not_its_own_duration(self):
        lone = [line(item=1, dispatch="a2", subtask="S", attempt=2, duration_s=200)]
        self.assertEqual(sc.lead_times(lone), [])
        out = sc.scorecard(lone, [], POLICY, CFG, NOW, 7 * 86400, use_gh=False)
        cur = out["profiles"]["personal"]["current"]
        self.assertIsNone(cur["lead_time_p50_s"])
        self.assertEqual(cur["lead_time_unknown"], 1)

    def test_same_local_subtask_label_on_two_items_is_two_chains(self):
        rows = [line(item=1, dispatch="a", subtask="backend", duration_s=100), line(item=2, dispatch="b", subtask="backend", duration_s=900)]
        self.assertEqual(sorted(sc.lead_times(rows)), [100, 900])


class M8NewerVerifierWins(unittest.TestCase):
    def test_later_verify_pass_supersedes_older_code_row_verify_fail(self):
        ledger = [line(item=9, dispatch="p", role="plan"),
                  line(item=9, dispatch="c1", subtask="S", attempt=1, hours=4, tests={"red": True, "green": True, "verify": "fail"}),
                  line(item=9, dispatch="v1", role="verify", subtask="S", attempt=2, hours=1, tests={"verify": "pass"})]
        inputs = base_inputs(items={"personal": [item(9)], "__nho__": []}, ledger=ledger)
        tasks, _ = hd.build_tasks(inputs, CFG, NOW, FakeRun())
        test = [s for s in tasks[0]["view"]["stages"] if s["label"].startswith("Test")][0]
        self.assertEqual(test["sym"], "☑", test)
        self.assertIn("L2✓", test["label"])

    def test_verifier_rows_are_authoritative_and_a_later_verify_fail_still_fails(self):
        ledger = [line(item=9, dispatch="p", role="plan"),
                  line(item=9, dispatch="c1", hours=4, tests={"red": True, "green": True, "verify": "pass"}),
                  line(item=9, dispatch="v1", role="verify", hours=1, tests={"verify": "fail"})]
        inputs = base_inputs(items={"personal": [item(9)], "__nho__": []}, ledger=ledger)
        tasks, _ = hd.build_tasks(inputs, CFG, NOW, FakeRun())
        test = [s for s in tasks[0]["view"]["stages"] if s["label"].startswith("Test")][0]
        self.assertEqual(test["sym"], "✗")


def usage_reports(*rows):
    """rows: (provider, remaining or None, extra metadata dict)"""
    out = []
    for provider, remaining, meta in rows:
        report = {"provider": provider, "limits": [], "metadata": dict(meta)}
        if remaining is not None:
            report["limits"] = [{"amount": {"remainingFraction": remaining}, "window": {"resetsAt": 1}}]
        out.append(report)
    return {"reports": out}


class PickAccountEligibility(unittest.TestCase):
    def choose(self, usage):
        return picker.choose(PROFILE, "implement", providers=PROVIDERS, omp_config=OMP_CONFIG, status={"blocked": []}, workers=[],
                             conductor_running=[], usage=usage)

    def test_one_low_account_plus_one_unknown_account_keeps_the_primary(self):
        got = self.choose(usage_reports(("devin", 0.10, {}), ("devin", None, {}), ("openai-codex", 0.9, {})))
        self.assertEqual(got["selector"], "devin/claude-sonnet-5-5:high")

    def test_every_known_account_low_and_none_unknown_still_moves_off_with_reserve_reason(self):
        got = self.choose(usage_reports(("devin", 0.10, {}), ("devin", 0.05, {}), ("openai-codex", 0.9, {})))
        self.assertEqual(got["primary"]["rule"], "reserve")

    def test_account_level_block_beats_a_positive_fraction(self):
        for meta in ({"limitReached": True}, {"allowed": False}):
            with self.subTest(meta=meta):
                got = self.choose(usage_reports(("devin", 0.8, meta), ("openai-codex", 0.9, {})))
                self.assertEqual(got["provider"], "openai-codex")
                self.assertEqual(got["primary"]["rule"], "blocked")

    def test_a_blocked_account_does_not_hide_a_healthy_second_account(self):
        got = self.choose(usage_reports(("devin", 0.8, {"limitReached": True}), ("devin", 0.6, {}), ("openai-codex", 0.9, {})))
        self.assertEqual(got["provider"], "devin")


class N1ExecutableLinks(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_copied_npm_bin_symlink_still_resolves_its_modules(self):
        with tempfile.TemporaryDirectory() as d:
            repo = make_repo(d, "t@example.com")
            write(os.path.join(repo, "package.json"), '{"name":"x"}')
            sh(["git", "add", "-A"], repo)
            sh(["git", "commit", "-qm", "i"], repo)
            write(os.path.join(repo, "node_modules/compiler/bin/cli.js"), "console.log(require('../lib/impl.js'))\n")
            write(os.path.join(repo, "node_modules/compiler/lib/impl.js"), "module.exports = 'OK'\n")
            os.makedirs(os.path.join(repo, "node_modules/.bin"))
            os.symlink("../compiler/bin/cli.js", os.path.join(repo, "node_modules/.bin/compiler"))
            dest = os.path.join(d, "copy")
            os.makedirs(dest)
            isolate.copy_tree(repo, dest, include_dirs=("node_modules",))
            link = os.path.join(dest, "node_modules/.bin/compiler")
            self.assertTrue(os.path.islink(link))
            result = subprocess.run(["node", link], capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "OK"), result.stderr)
            self.assertTrue(os.path.realpath(link).startswith(os.path.realpath(dest)))
            # writing through the copied link cannot reach the source
            with open(link, "a") as handle:
                handle.write("// changed\n")
            with open(os.path.join(repo, "node_modules/compiler/bin/cli.js")) as handle:
                self.assertNotIn("changed", handle.read())


class OrcaCliLookup(unittest.TestCase):
    def test_resolution_order_and_clear_error(self):
        with tempfile.TemporaryDirectory() as d:
            mk = lambda name: (write(os.path.join(d, name), "#!/bin/sh\n"), os.chmod(os.path.join(d, name), 0o755), os.path.join(d, name))[2]
            a, b, c, app = mk("a"), mk("b"), mk("c"), mk("app")
            which = lambda name: c
            self.assertEqual(src.orca_cli(env={"ORCA": a, "ORCA_CLI_COMMAND": b}, which=which, app_path=app), a)
            self.assertEqual(src.orca_cli(env={"ORCA_CLI_COMMAND": b}, which=which, app_path=app), b)
            self.assertEqual(src.orca_cli(env={}, which=which, app_path=app), c)
            self.assertEqual(src.orca_cli(env={}, which=lambda n: None, app_path=app), app)
            with self.assertRaisesRegex(src.ConfigError, "orca CLI not found"):
                src.orca_cli(env={}, which=lambda n: None, app_path=os.path.join(d, "missing"))

    def test_missing_cli_is_a_config_error_finding_not_orca_down(self):
        with mock.patch.object(src, "orca_cli", side_effect=src.ConfigError("orca CLI not found (tried ORCA, ORCA_CLI_COMMAND, PATH, app bundle)")):
            run = FakeRun({"docker info": (0, "", ""), "usage --json": {"reports": []}, "--version": (0, "v", ""), "policy-check": (0, "{}", "")})
            cfg = json.loads(json.dumps(CFG))
            cfg["toolkit_tests_enabled"] = False
            inputs = hs.gather(cfg, POLICY, NOW, run=run, http=lambda m, u, t=4, b=None: (200, '{"ready":true,"workspaces":[]}'),
                               ledger=[], judge_log=[{"ts": ago(minutes=1)}], profiles={"personal": {"company": "personal", "bot": "Nick", "status": "active"}})
        ids = [f["id"] for f in hs.evaluate(inputs, CFG)["findings"]]
        self.assertIn("config_error", ids)
        self.assertNotIn("orca_down", ids)
        self.assertFalse(any("orca" in str(c) and "status" in str(c) for c in run.calls))

    def test_minimal_path_uses_the_app_bundle_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            fake = os.path.join(d, "orca")
            write(fake, "#!/bin/sh\necho ok\n")
            os.chmod(fake, 0o755)
            self.assertEqual(src.orca_cli(env={"PATH": "/usr/bin:/bin"}, which=lambda n: None, app_path=fake), fake)


if __name__ == "__main__":
    unittest.main()
