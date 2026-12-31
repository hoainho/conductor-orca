import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.quota_fixtures import DAY, NOW, make_db, usage

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAKE_ORCA = """#!/bin/sh
printf '%s\\n' "$@" >> "$ORCA_LOG"
"""


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.usage = os.path.join(d, "usage.json")
        self.agent_dir = Path(d) / "omp-agent"
        self.write_usage(usage())
        self.orca_log = os.path.join(d, "orca.log")
        self.orca = os.path.join(d, "orca")
        with open(self.orca, "w") as f:
            f.write(FAKE_ORCA)
        os.chmod(self.orca, 0o755)
        self.env = dict(os.environ, QUOTA_STATE=os.path.join(d, "state", "pacing.json"),
                        QUOTA_ALERT_STATE=os.path.join(d, "state", "alert.json"), QUOTA_NOW=str(NOW),
                        PI_CODING_AGENT_DIR=str(self.agent_dir), OMP_PROFILE="",
                        ORCA=self.orca, ORCA_LOG=self.orca_log, OMP=os.path.join(d, "no-omp"),
                        ROUTE_LOG=os.path.join(d, ".conductor", "route-decisions.jsonl"), JEV_LOG=os.path.join(d, "judge.log"),
                        CONDUCTOR_OTEL_LOG=os.path.join(d, "otel.log"),
                        OTEL_EXPORTER_OTLP_TRACES_ENDPOINT="http://invalid.test/")  # never reach the live collector

    def tearDown(self):
        self.tmp.cleanup()

    def write_usage(self, raw):
        with open(self.usage, "w") as f:
            json.dump(raw, f)
        make_db(self.agent_dir, raw=raw)

    def run_bin(self, name, *args):
        return subprocess.run([sys.executable, "-I", os.path.join(ROOT, "bin", name)] + list(args),
                              capture_output=True, text=True, env=self.env)

    def gate(self, *extra):
        return self.run_bin("quota-gate", "--role", "implement", "--family", "claude",
                            "--current", "anthropic/claude-sonnet-5-6:high", "--task", "T1",
                            "--usage-file", self.usage, *extra)


class QuotaGateCliTest(CliTest):
    def test_prints_the_contract_json(self):
        r = self.gate()
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual((d["schema"], d["action"], d["role"], d["family"]), (1, "handoff", "implement", "claude"))
        self.assertEqual((d["target"], d["reason"]), ("devin/claude-sonnet-5-6:high", "devin_share"))
        self.assertTrue(os.path.exists(self.env["QUOTA_STATE"]))

    def test_dry_run_is_read_only(self):
        self.write_usage(usage(anthropic=(0.9, 0.95, 6 * DAY)))
        r = self.gate("--dry-run", "--verbose")
        d = json.loads(r.stdout)
        self.assertEqual((d["action"], d["reason"]), ("handoff", "window_5h"))
        self.assertIn("detail", d)
        self.assertFalse(os.path.exists(os.path.dirname(self.env["QUOTA_STATE"])))
        self.assertFalse(os.path.exists(self.orca_log))

    def test_rejected_legacy_notice_is_retried_to_bot_boss(self):
        five = lambda left: usage(anthropic=(left, 0.1, 4 * DAY), fable=(left, 4 * DAY), minimax=(left, 0.1, 4 * DAY),
                                  codex=(("hoainho.work@x", left, 4 * DAY),), devin=(("d@x", left, 4 * DAY),))
        self.write_usage(five(0.8))
        self.assertEqual(self.gate().returncode, 0)
        self.write_usage(five(0.6))
        with open(self.orca, "w") as f:
            f.write("#!/bin/sh\necho '{\"ok\": false}'\nexit 1\n")   # Orca refuses the message explicitly
        r = self.gate()
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertEqual(json.loads(r.stdout)["action"], "rotate_day")
        state_path = Path(self.env["QUOTA_STATE"])
        state = json.loads(state_path.read_text())
        (notice_id, notice), = state["notices"].items()
        self.assertEqual((notice["status"], notice["attempts"]), ("pending", 1))
        notice["to"] = "bot:Nho"
        state_path.write_text(json.dumps(state))

        with open(self.orca, "w") as f:
            f.write(FAKE_ORCA)
        r = self.gate()
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.orca_log) as f:
            args = f.read().splitlines()
        self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--to"], ["bot:BOSS"])
        self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--subject"], ["Xoay ngày ảo 1"])
        stored = json.loads(state_path.read_text())["notices"][notice_id]
        self.assertEqual((stored["status"], stored["attempts"]), ("delivered", 2))

    def test_bad_input_is_exit_2(self):
        r = self.run_bin("quota-gate", "--role", "implement", "--family", "grok", "--current", "x/y", "--task", "T",
                         "--usage-file", self.usage)
        self.assertEqual(r.returncode, 2)
        r = self.run_bin("quota-gate", "--role", "implement", "--family", "claude",
                         "--current", "openai-codex/gpt-6.2-sol:high", "--task", "T", "--usage-file", self.usage)
        self.assertEqual(r.returncode, 2)  # current model is not of the given family
        self.assertIn("family", r.stderr)

    def test_unreadable_usage_is_exit_3(self):
        r = self.run_bin("quota-gate", "--role", "implement", "--family", "claude",
                         "--current", "anthropic/claude-sonnet-5-6:high", "--task", "T")
        self.assertEqual(r.returncode, 3)


class QuotaAlertCliTest(CliTest):
    def alert(self, *extra):
        return self.run_bin("quota-alert", "--usage-file", self.usage, *extra)

    def test_alerts_only_when_the_low_set_changes(self):
        first = self.alert()                   # review round 1: a healthy first run is a silent baseline
        self.assertEqual((first.returncode, first.stdout), (1, ""))
        again = self.alert()
        self.assertEqual((again.returncode, again.stdout), (1, ""))
        self.write_usage(usage(codex=(("hoainho.work@x", 0.1, 3 * DAY), ("hoangtam.le@x", 0.5, 3 * DAY))))
        changed = self.alert()
        self.assertEqual(changed.returncode, 0)
        self.assertIn("openai-codex:A", changed.stdout)
        self.assertEqual(self.alert().returncode, 1)

    def test_send_goes_to_bot_boss_only_on_change(self):
        self.write_usage(usage(anthropic=(0.1, 0.1, 4 * DAY)))
        self.alert("--send")
        self.alert("--send")
        with open(self.orca_log) as f:
            args = f.read().split("\n")
        self.assertEqual(args.count("bot:BOSS"), 1)
        self.assertIn("status", args)

    def test_print_never_writes_state(self):
        r = self.alert("--print")
        self.assertEqual(r.returncode, 0)
        self.assertIn("low", json.loads(r.stdout))
        self.assertFalse(os.path.exists(self.env["QUOTA_ALERT_STATE"]))

    def test_no_llm_is_called(self):
        self.alert()
        self.assertFalse(os.path.exists(self.env["JEV_LOG"]))


class ModelRouteCliTest(CliTest):
    def run_bin(self, name, *args):
        return subprocess.run([sys.executable, "-I", "-B", os.path.join(ROOT, "tests", "route_cli_fixture.py"),
                               self.tmp.name, name, *args], capture_output=True, text=True, env=self.env)

    def test_jev_down_refuses_without_requesting_approval_and_logs(self):
        task = os.path.join(self.tmp.name, "task.json")
        with open(task, "w") as f:
            json.dump({"role": "implement", "tier": "M", "tags": ["backend"]}, f)
        policy = os.path.join(self.tmp.name, "policy")
        os.makedirs(policy)
        with open(os.path.join(policy, "providers.json"), "w") as f:
            json.dump({"jev": {"min_confidence": 0.7, "decides": ["model_route"], "never_decides": ["merge"]}}, f)
        self.env.update(CONDUCTOR=os.path.join(self.tmp.name, "missing-conductor.py"), POLICY_DIR=policy)
        r = self.run_bin("model-route", "--task", task)
        self.assertEqual(r.returncode, 2, r.stderr)
        d = json.loads(r.stdout)
        self.assertIsNone(d["escalate_to"])
        self.assertIn("jev_unavailable", d["refusal_reasons"])
        with open(self.env["ROUTE_LOG"]) as f:
            self.assertEqual(len(f.readlines()), 1)


if __name__ == "__main__":
    unittest.main()
