import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from unittest import mock

from conductor_orca import health_scan as hs
from conductor_orca import health_sources as src
from tests.health_fixtures import (CFG, NOW, FakeRun, POLICY, ago, base_inputs, dispatch_link, item, line, ms, usage,
                                   usage_report)


def ids(report, level=None):
    return sorted(f["id"] for f in report["findings"] if level in (None, f["level"]))


class SystemSignals(unittest.TestCase):
    def test_all_green(self):
        report = hs.evaluate(base_inputs(), CFG)
        self.assertEqual(report["status"], "GREEN")
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["system"]["phoenix"], "ok")

    def test_each_service_down_is_red(self):
        inputs = base_inputs(http={"phoenix": None, "collector": 500, "nano_brain": 200, "nano_brain_text": '{"ready":false}'},
                             docker_rc=1)
        report = hs.evaluate(inputs, CFG)
        self.assertEqual(ids(report, "red"), ["collector_down", "docker_down", "nano_brain_down", "phoenix_down"])
        self.assertEqual(report["status"], "RED")

    def test_provider_blocked_only_when_every_account_is_blocked(self):
        one = usage(usage_report("devin", limit_reached=True, email="a@x.io"), usage_report("devin", limit_reached=False))
        both = usage(usage_report("devin", limit_reached=True, email="a@x.io"), usage_report("devin", limit_reached=True, email="b@x.io"))
        self.assertNotIn("provider_blocked", ids(hs.evaluate(base_inputs(usage=one), CFG)))
        report = hs.evaluate(base_inputs(usage=both), CFG)
        self.assertEqual(ids(report, "red"), ["provider_blocked"])

    def test_account_near_limit_is_yellow_and_masks_email(self):
        report = hs.evaluate(base_inputs(usage=usage(usage_report(remaining=0.05, email="hoainho@example.com"))), CFG)
        self.assertEqual(ids(report), ["quota_low"])
        self.assertEqual(report["status"], "YELLOW")
        message = report["findings"][0]["message"]
        self.assertIn("5%", message)
        self.assertNotIn("hoainho@example.com", message)

    def test_unreadable_usage_is_yellow_not_red(self):
        report = hs.evaluate(base_inputs(usage=None), CFG)
        self.assertEqual(ids(report), ["usage_unreadable"])
        self.assertEqual(report["status"], "YELLOW")

    def test_jev_probe_failure_is_red_and_success_is_not(self):
        bad = base_inputs(jev={"last_success": None, "probe": {"ok": False, "error": "HTTP 401"}})
        self.assertEqual(ids(hs.evaluate(bad, CFG), "red"), ["jev_unreachable"])
        good = base_inputs(jev={"last_success": NOW, "probe": {"ok": True}})
        self.assertEqual(hs.evaluate(good, CFG)["findings"], [])


class ProfileSignals(unittest.TestCase):
    def test_worker_failed_without_worker_done_is_red_but_report_or_age_clears_it(self):
        items = [item(1, links=[dispatch_link("ctx_a", "failed", settled_hours=2)]),
                 item(2, links=[dispatch_link("ctx_b", "stopped", report={"subject": "done"}, settled_hours=2)]),
                 item(3, links=[dispatch_link("ctx_c", "failed", settled_hours=90)])]
        report = hs.evaluate(base_inputs(items={"personal": items, "__nho__": []}), CFG)
        self.assertEqual(ids(report, "red"), ["worker_failed"])
        self.assertEqual(report["findings"][0]["data"]["dispatch"], "ctx_a")

    def test_idle_item_threshold_and_live_worker_exemption(self):
        items = [item(1, "in_progress", hours_idle=30), item(2, "in_progress", hours_idle=3),
                 item(3, "in_progress", hours_idle=30, links=[dispatch_link("ctx_x", "working")]),
                 item(4, "planned", hours_idle=30), item(5, "planned", hours_idle=100)]
        report = hs.evaluate(base_inputs(items={"personal": items}), CFG)
        idle = sorted(f["data"]["item"] for f in report["findings"] if f["id"] == "item_idle")
        self.assertEqual(idle, [1, 5])

    def test_ledger_flags_rounds_weakening_and_scope(self):
        ledger = [line(item=1, dispatch="a", outcome="send_back", attempt=3),
                  line(item=2, dispatch="b", flags=["test_weakening"]),
                  line(item=3, dispatch="c", flags=[{"code": "file_out_of_scope"}]),
                  line(item=4, dispatch="old", hours=60, flags=["test_weakening"]),
                  line(company="playpark", item=9, dispatch="z", flags=["test_weakening"])]
        report = hs.evaluate(base_inputs(ledger=ledger), CFG)
        by = {f["id"]: f for f in report["findings"]}
        self.assertEqual(sorted(by), ["fix_rounds_exhausted", "scope_violation", "test_weakening"])
        self.assertEqual(by["test_weakening"]["level"], "red")
        self.assertEqual(by["scope_violation"]["level"], "yellow")
        self.assertEqual(by["test_weakening"]["data"]["item"], 2)

    def test_token_spike_against_own_median(self):
        history = [line(item=i, dispatch="h%d" % i, hours=24 * 3 + i, tokens=1000) for i in range(6)]
        spike = line(item=50, dispatch="s", hours=1, tokens={"input": 9000, "output": 1000})
        normal = line(item=51, dispatch="n", hours=2, tokens=1500)
        report = hs.evaluate(base_inputs(ledger=history + [spike, normal]), CFG)
        self.assertEqual([f["data"]["item"] for f in report["findings"] if f["id"] == "token_spike"], [50])
        few = hs.evaluate(base_inputs(ledger=history[:2] + [spike]), CFG)
        self.assertNotIn("token_spike", ids(few))

    def test_ttsr_spike_is_relative_to_own_baseline(self):
        def span(hours):
            return {"name": "ttsr.rule.fired", "start_time": ago(hours=hours), "attributes": {}}
        quiet_week = [span(h) for h in range(10, 160, 25)]            # about 6 in 7 days
        burst = [span(0.5 + i / 10) for i in range(8)]                 # 8 in the last 3 h
        report = hs.evaluate(base_inputs(spans={"personal": quiet_week + burst}), CFG)
        self.assertEqual(ids(report), ["ttsr_spike"])
        noisy_profile = [span(h / 2.0) for h in range(0, 330)]         # constant high rate: no spike relative to itself
        steady = hs.evaluate(base_inputs(spans={"personal": noisy_profile}), CFG)
        self.assertNotIn("ttsr_spike", ids(steady))
        below_min = hs.evaluate(base_inputs(spans={"personal": [span(1), span(2)]}), CFG)
        self.assertNotIn("ttsr_spike", ids(below_min))

    def test_missing_sources_are_reported_not_invented(self):
        report = hs.evaluate(base_inputs(ledger=None, spans={"personal": None}, items={"personal": None}), CFG)
        self.assertEqual(report["findings"], [])
        self.assertIn("ledger", report["unavailable"])
        self.assertIn("phoenix:conductor-personal", report["unavailable"])
        self.assertIn("items:personal", report["unavailable"])

    def test_inactive_profiles_are_skipped(self):
        report = hs.evaluate(base_inputs(), CFG)
        self.assertIn("chưa hoạt động", report["profiles"]["playpark"]["note"])

    def test_config_threshold_override(self):
        cfg = json.loads(json.dumps(CFG))
        cfg["idle_hours"]["in_progress"] = 2
        report = hs.evaluate(base_inputs(items={"personal": [item(1, hours_idle=3)]}), cfg)
        self.assertEqual(ids(report), ["item_idle"])
        cfg["severity"]["item_idle"] = "red"
        self.assertEqual(ids(hs.evaluate(base_inputs(items={"personal": [item(1, hours_idle=3)]}), cfg), "red"), ["item_idle"])


class PrecheckAndGather(unittest.TestCase):
    def test_render_precheck_red_and_green(self):
        red = hs.evaluate(base_inputs(docker_rc=1), CFG)
        text = hs.render_precheck(red)
        self.assertEqual(text.splitlines()[1], "RED: docker_down")
        green = hs.render_precheck(hs.evaluate(base_inputs(), CFG))
        self.assertEqual(green.splitlines()[1], "GREEN")

    def test_gather_with_fakes_and_jev_probe_only_when_stale(self):
        run = FakeRun({"docker info": (0, "", ""), "worker-list": {"ok": True, "result": {"workers": [{"dispatchId": "d"}]}},
                       "bot item list": {"ok": True, "result": {"items": [item(1)]}}, "usage --json": usage(usage_report())})
        http = lambda method, url, timeout=4, body=None: (200, '{"ready":true}')
        probes = []

        def probe():
            probes.append(1)
            return {"ok": True}

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = json.loads(json.dumps(CFG))
        cfg["cache_path"] = os.path.join(tmp.name, "cache.json")
        quiet = lambda cmd, cwd, timeout: (0, "OK", "")
        fresh = [{"ts": ago(minutes=10), "profile": "personal"}]
        inputs = hs.gather(cfg, POLICY, NOW, run=run, http=http, ledger=[], judge_log=fresh, jev_probe=probe, toolkit_runner=quiet,
                           profiles={"personal": {"company": "personal", "bot": "Nick", "status": "active"}})
        self.assertEqual(probes, [])
        self.assertEqual(inputs["http"]["phoenix"], 200)
        self.assertEqual(inputs["workers"], [{"dispatchId": "d"}])
        stale = [{"ts": ago(hours=3), "profile": "personal"}, {"ts": ago(minutes=5), "error": "HTTP 500"}]
        inputs = hs.gather(cfg, POLICY, NOW, run=run, http=http, ledger=[], judge_log=stale, jev_probe=probe, toolkit_runner=quiet,
                           profiles={"personal": {"company": "personal", "bot": "Nick", "status": "active"}})
        self.assertEqual(probes, [1])
        self.assertTrue(inputs["jev"]["probe"]["ok"])

    def test_scan_profiles_skips_legacy_duplicate_file(self):
        policy = {"profiles": {"personal": {"company": "personal"}, "img2threejs": {"company": "personal"}}}
        self.assertEqual(list(hs.scan_profiles(policy)), ["personal"])


class CliExitConvention(unittest.TestCase):
    def run_main(self, report):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "last.txt")
            with mock.patch.object(hs, "run_scan", return_value=(report, {})), redirect_stdout(io.StringIO()):
                code = hs.main(["--precheck", "--out", out])
            with open(out) as handle:
                return code, handle.read()

    def test_exit_0_on_red_and_1_on_green_or_yellow(self):
        code, text = self.run_main(hs.evaluate(base_inputs(docker_rc=1), CFG))
        self.assertEqual(code, 0)
        self.assertIn("RED: docker_down", text)
        code, text = self.run_main(hs.evaluate(base_inputs(), CFG))
        self.assertEqual((code, text.splitlines()[1]), (1, "GREEN"))
        code, _ = self.run_main(hs.evaluate(base_inputs(usage=None), CFG))
        self.assertEqual(code, 1)

    def test_scanner_crash_wakes_nho(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "last.txt")
            with mock.patch.object(hs, "run_scan", side_effect=ValueError("boom")):
                self.assertEqual(hs.main(["--precheck", "--out", out]), 0)
            self.assertIn("RED: health-scan-error", open(out).read())

    def test_json_output(self):
        buf = io.StringIO()
        with mock.patch.object(hs, "run_scan", return_value=(hs.evaluate(base_inputs(), CFG), {})), redirect_stdout(buf):
            self.assertEqual(hs.main(["--json"]), 0)
        self.assertEqual(json.loads(buf.getvalue())["status"], "GREEN")


class SourceHelpers(unittest.TestCase):
    def test_parse_and_tokens(self):
        self.assertEqual(src.parse_ts("2026-11-23T22:58:30+0700").utcoffset(), timedelta(hours=7))
        self.assertEqual(src.parse_ts(1795450364183).year, 2026)
        self.assertIsNone(src.parse_ts("nope"))
        self.assertEqual(src.tokens_total({"input": 10, "output": 5}), 15)
        self.assertEqual(src.tokens_total({"total": 7, "input": 1}), 7)
        self.assertIsNone(src.tokens_total(None))
        self.assertEqual(src.parse_duration("7d"), 604800)
        with self.assertRaises(ValueError):
            src.parse_duration("abc")

    def test_orca_paging_and_failure(self):
        pages = iter([{"ok": True, "result": {"workers": [{"a": 1}], "nextCursor": "c1"}},
                      {"ok": True, "result": {"workers": [{"b": 2}]}}])
        run = lambda cmd, timeout=45, stdin=None: (0, json.dumps(next(pages)), "")
        self.assertEqual(src.orca_workers(run), [{"a": 1}, {"b": 2}])
        self.assertIsNone(src.orca_workers(lambda c, t=45, stdin=None: (1, "", "down")))
        self.assertIsNone(src.orca_items("Nick", lambda c, t=45, stdin=None: (0, "not json", "")))

    def test_read_jsonl_skips_bad_lines(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "l.jsonl")
            open(path, "w").write('{"a":1}\nnot json\n\n[1]\n{"b":2}\n')
            self.assertEqual(src.read_jsonl(path), [{"a": 1}, {"b": 2}])
            self.assertIsNone(src.read_jsonl(os.path.join(d, "missing")))


if __name__ == "__main__":
    unittest.main()


class ConductorDependencies(unittest.TestCase):
    def probe(self, rc=0, out="ok", cmd="x"):
        return {"rc": rc, "command": cmd, "output": out}

    def test_each_dependency_failure_is_red_with_exact_command_and_output(self):
        inputs = base_inputs(omp_version=self.probe(127, "omp: command not found", "omp --version"),
                             orca_status=self.probe(1, "runtimeReachable: false", "orca status"),
                             policy_check=self.probe(2, "verdict fail: alias owner clash", "python3 bin/policy-check"),
                             toolkit_tests={"ok": False, "rc": 1, "cached": False, "command": "python3 -I -m unittest discover", "output": "FAILED (failures=2)"},
                             docker={"rc": 1, "output": "Cannot connect to the Docker daemon"},
                             http={"phoenix": 503, "collector": None, "collector_text": "refused", "nano_brain": 200,
                                   "nano_brain_text": '{"ready":true}'})
        report = hs.evaluate(inputs, CFG)
        self.assertEqual(ids(report, "red"), ["collector_down", "docker_down", "omp_down", "orca_down", "phoenix_down",
                                              "policy_check_failed", "toolkit_tests_failed"])
        by = {f["id"]: f for f in report["findings"]}
        self.assertEqual(by["omp_down"]["command"], "omp --version")
        self.assertIn("command not found", by["omp_down"]["output"])
        self.assertEqual(by["phoenix_down"]["output"], "HTTP 503")
        self.assertIn("refused", by["collector_down"]["output"])
        self.assertIn("Cannot connect", by["docker_down"]["output"])
        text = hs.render_precheck(report)
        self.assertIn("$ omp --version  →  exit 127: omp: command not found", text)
        self.assertIn("FAILED (failures=2)", text)

    def test_all_dependencies_ok_is_green(self):
        inputs = base_inputs(omp_version=self.probe(0, "omp/19.1.0"), orca_status=self.probe(0), policy_check=self.probe(0),
                             toolkit_tests={"ok": True, "rc": 0, "cached": True, "command": "t", "output": "OK"}, docker={"rc": 0, "output": ""})
        self.assertEqual(hs.evaluate(inputs, CFG)["findings"], [])

    def test_nano_index_stall_needs_old_index_changed_files_and_flat_doc_count(self):
        def ws(indexed_h, changed_h, doc=100, prev=100):
            return {"name": "repo", "root": "/r", "doc_count": doc, "prev_doc_count": prev,
                    "indexed_at": NOW - timedelta(hours=indexed_h) if indexed_h is not None else None,
                    "changed_at": NOW - timedelta(hours=changed_h) if changed_h is not None else None}
        stalled = hs.evaluate(base_inputs(nano_index=[ws(40, 1)]), CFG)
        self.assertEqual(ids(stalled, "red"), ["nano_index_stalled"])
        self.assertIn("doc_count=100", stalled["findings"][0]["output"])
        self.assertEqual(hs.evaluate(base_inputs(nano_index=[ws(40, 1, doc=105)]), CFG)["findings"], [])    # count grew
        self.assertEqual(hs.evaluate(base_inputs(nano_index=[ws(2, 1)]), CFG)["findings"], [])               # index is fresh
        self.assertEqual(hs.evaluate(base_inputs(nano_index=[ws(40, None)]), CFG)["findings"], [])           # no file change known
        self.assertEqual(hs.evaluate(base_inputs(nano_index=[ws(40, 1, prev=None)]), CFG)["findings"], [])   # no baseline yet

    def test_toolkit_tests_cached_per_code_state_and_rerun_after_a_day(self):
        calls = []

        def runner(cmd, cwd, timeout):
            calls.append(cwd)
            return 0, "Ran 5 tests\\nOK", ""

        with tempfile.TemporaryDirectory() as d:
            cache = hs.HealthCache(os.path.join(d, "cache.json"))
            first = hs.toolkit_tests_result(CFG, d, NOW, cache, runner)
            self.assertIn("-B", first["command"])
            self.assertEqual((first["ok"], first["cached"]), (True, False))
            second = hs.toolkit_tests_result(CFG, d, NOW + timedelta(hours=5), cache, runner)
            self.assertTrue(second["cached"])
            self.assertEqual(len(calls), 1)
            third = hs.toolkit_tests_result(CFG, d, NOW + timedelta(hours=25), cache, runner)
            self.assertFalse(third["cached"])
            self.assertEqual(len(calls), 2)
            cache.save()
            self.assertTrue(hs.HealthCache(os.path.join(d, "cache.json")).data["toolkit_tests"]["ok"])
            failing = hs.toolkit_tests_result(CFG, d, NOW + timedelta(hours=60), cache, lambda c, cwd, t: (1, "", "FAILED (errors=1)"))
            self.assertEqual((failing["ok"], failing["output"]), (False, "FAILED (errors=1)"))

    def test_gather_runs_the_dependency_probes(self):
        run = FakeRun({"docker info": (0, "", ""), "worker-list": {"ok": True, "result": {"workers": []}},
                       "bot item list": {"ok": True, "result": {"items": []}}, "usage --json": usage(usage_report()),
                       "--version": (0, "omp/19.1.0", ""), "orca status": (0, "runtimeReachable: true", ""), "policy-check": (0, "{}", "")})

        def http(method, url, timeout=4, body=None):
            if url.endswith("/api/v1/workspaces"):
                return 200, json.dumps({"workspaces": []})
            return 200, '{"ready":true}'

        with tempfile.TemporaryDirectory() as d:
            cfg = json.loads(json.dumps(CFG))
            cfg["cache_path"] = os.path.join(d, "cache.json")
            inputs = hs.gather(cfg, POLICY, NOW, run=run, http=http, ledger=[], judge_log=[{"ts": ago(minutes=1)}], toolkit_runner=lambda c, cwd, t: (0, "OK", ""),
                               profiles={"personal": {"company": "personal", "bot": "Nick", "status": "active"}})
        self.assertEqual(inputs["omp_version"]["rc"], 0)
        self.assertEqual(inputs["omp_version"]["command"], "omp --version")
        self.assertEqual(inputs["orca_status"]["command"], src.orca_cli() + " status")
        self.assertTrue(inputs["toolkit_tests"]["ok"])
        self.assertEqual(inputs["nano_index"], [])
        self.assertEqual(hs.evaluate(inputs, CFG)["system"]["omp_version"], "ok")
