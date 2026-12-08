"""Infistar tier, offline: gate order and evidence, parks, isolated config, usage, and the installed OMP against a
loopback fake. No test contacts Infistar or reads a real key. Dispatch-level cases are in test_dispatch.py.
InstalledOmpTest needs the OMP version the replay guard is pinned to and fails without it: after an OMP update these
tests are the re-verification, so they are never passed over."""
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from conductor_orca import cli_quota, common, infistar, ledger, otel, quota, routing
from tests.fixtures.infistar.fake_transport import FAKE_KEY, FakeTransport
from tests.quota_fixtures import DAY, HOUR, NOW, RULES, usage

ROOT = Path(__file__).resolve().parents[1]
SONNET = "anthropic/claude-sonnet-5-5:high"
SOL = "openai-codex/gpt-6.2-sol:high"
MAP = {"schema_version": 1, "models": {
    "claude-sonnet-5-5": {"id": "claude-sonnet-5-5", "context_tokens": 200000, "max_output_tokens": 8000},
    "gpt-6.2-sol": {"id": "gpt-6.2-sol", "context_tokens": 200000, "max_output_tokens": 8000}}}
SPENT_DEVIN = (("one@example.test", 0.05, 6 * DAY), ("two@example.test", 0.10, 6 * DAY))
SPENT_CODEX = (("hoainho.work@example.test", 0.05, 3 * DAY), ("hoangtam.le@example.test", 0.05, 3 * DAY))
CLAUDE_SPENT = {"anthropic": (0.9, 0.91, 6 * DAY)}
LANES = (("claude", SONNET, "infistar/claude-sonnet-5-5:high", "devin/claude-sonnet-5-5:high", CLAUDE_SPENT),
         ("gpt", SOL, "infistar/gpt-6.2-sol:high", "devin/gpt-6-2-sol:high", {"codex": SPENT_CODEX}))


def fresh(value, age=10):
    for report in value["reports"]:
        report["fetchedAt"] = int((NOW - age) * 1000)
    return value


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.map = self.home / "map.json"
        self.map.write_text(json.dumps(MAP))
        self.enterContext(patch.object(common, "HOME", str(self.home)))
        self.enterContext(patch.dict(os.environ, {"INFISTAR_MODELS": str(self.map)}))
        os.environ.pop("QUOTA_PROFILE", None)

    def gate(self, family="claude", current=SONNET, reading=None, profile="personal", task="T1", boundary=True, **kw):
        decision, detail = quota.run_gate(
            kw.pop("role", "implement"), family, current, task, fresh(usage()) if reading is None else reading, RULES,
            state_path=str(self.home / "quota.json"), now=NOW, with_detail=True, profile=profile, boundary=boundary,
            notify=False, **kw)
        return decision["action"], decision["target"], decision["reason"], detail["flags"]

    def attempt(self, task="T1", status=None, answers=()):
        directory = infistar.run_directory(f"{task}-{status}")
        infistar.render(directory, "gpt-6.2-sol", infistar.load_map(RULES),
                        {"task": task, "item": 237, "role": "implement", "attempt": 1, "requested": SOL})
        if status is not None:
            (directory / "agent" / infistar.LATCH).write_text(json.dumps({"status": status, "ts": NOW}))
        if answers:
            sessions = directory / "agent" / "sessions" / "x"
            sessions.mkdir(parents=True)
            rows = [{"type": "message", "message": dict({"role": "assistant", "provider": "infistar",
                                                          "model": "gpt-6.2-sol"}, **answer)} for answer in answers]
            (sessions / "s.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        return directory


class ModelMapTest(HomeCase):
    def test_shipped_map_is_empty_so_the_route_parks(self):
        del os.environ["INFISTAR_MODELS"]
        self.assertEqual(infistar.load_map(RULES), {})
        action, target, _, flags = self.gate(reading=fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT)))
        self.assertEqual((action, target), ("wait", None))
        self.assertIn("infistar_model_unmapped", flags)

    def test_an_entry_can_never_name_another_model_or_a_smaller_one(self):
        entry = {"context_tokens": 100, "max_output_tokens": 10}
        self.map.write_text(json.dumps({"schema_version": 1, "models": {
            "claude-opus-5-5": dict(entry, id="claude-sonnet-5-5"),
            "gpt-6.2-sol": dict(entry, id="gpt-6.2-sol-mini"),
            "MiniMax-M4": dict(entry, id="MiniMax-M4"),
            "claude-fable-5-2": dict(entry, id="anthropic/claude-fable-5-2"),
            "gpt-6.1-terra": {"id": "gpt-6.1-terra", "context_tokens": "big", "max_output_tokens": 10},
            "claude-sonnet-5-5": dict(entry, id="claude-sonnet-5-5-20260929")}}))
        self.assertEqual(list(infistar.load_map(RULES)), ["claude-sonnet-5-5"])

    def test_unreadable_or_malformed_map_maps_nothing(self):
        for text in ("{", "[]", '{"schema_version": 2, "models": {}}', '{"schema_version": 1, "models": []}'):
            with self.subTest(text=text):
                self.map.write_text(text)
                self.assertEqual(infistar.load_map(RULES), {})


class GateOrderTest(HomeCase):
    def test_devin_available_is_chosen_before_infistar(self):
        for family, current, _, devin, spent in LANES:
            with self.subTest(family=family):
                action, target, _, _ = self.gate(family, current, fresh(usage(**spent)), task=family)
                self.assertEqual((action, target), ("handoff", devin))

    def test_devin_exhausted_by_provider_evidence_uses_the_same_model_on_infistar(self):
        for family, current, chosen, _, spent in LANES:
            with self.subTest(family=family):
                reading = fresh(usage(devin=SPENT_DEVIN, **spent))
                self.assertEqual(self.gate(family, current, reading, task=family)[:3],
                                 ("handoff", chosen, "weekly_reserve"))

    def test_devin_limit_reached_or_five_hour_window_is_evidence(self):
        def one_account():
            return fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),), **CLAUDE_SPENT))

        reached, window = one_account(), one_account()
        for report in reached["reports"]:
            if report["provider"] == "devin":
                report["limits"], report["metadata"]["limitReached"] = [], True
        self.assertEqual(self.gate(reading=reached)[1], "infistar/claude-sonnet-5-5:high")
        for report in window["reports"]:
            if report["provider"] == "devin":
                report["limits"].append({"window": {"id": "5h"}, "amount": {"remainingFraction": 0.01}})
        (self.home / "quota.json").unlink()
        self.assertEqual(self.gate(reading=window)[1:3], ("infistar/claude-sonnet-5-5:high", "window_5h"))

    def test_devin_unknown_never_selects_infistar(self):
        def spent():
            return fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))

        absent = spent()
        absent["reports"] = [r for r in absent["reports"] if r["provider"] != "devin"]
        partial = spent()
        partial["accountsWithoutUsage"] = [{"provider": "devin"}]
        stale = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT), age=3600)
        undated = usage(devin=SPENT_DEVIN, **CLAUDE_SPENT)
        auth = spent()                         # refused account, no quota number: an auth/plan problem, not quota
        for report in auth["reports"]:
            if report["provider"] == "devin":
                report["limits"], report["metadata"]["allowed"] = [], False
        past = fresh(usage(devin=(("one@example.test", 0.05, -HOUR),), **CLAUDE_SPENT))
        for name, reading in (("absent", absent), ("without_usage", partial), ("stale", stale),
                              ("undated", undated), ("auth", auth), ("past_reset", past)):
            with self.subTest(name=name):
                (self.home / "quota.json").unlink(missing_ok=True)
                self.assertEqual(self.gate(reading=reading)[:2], ("wait", None))

    def test_a_known_devin_account_that_disappears_blocks_infistar(self):
        self.gate(reading=fresh(usage()))
        reading = fresh(usage(devin=SPENT_DEVIN[:1], **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=reading, task="T2")[:2], ("wait", None))

    def test_one_devin_account_with_quota_keeps_devin(self):
        reading = fresh(usage(devin=(SPENT_DEVIN[0], ("two@example.test", 0.9, 6 * DAY)), **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=reading)[1], "devin/claude-sonnet-5-5:high")

    def test_devin_daily_threshold_is_not_evidence(self):
        devin = "devin/claude-sonnet-5-5:high"
        self.gate(current=devin, reading=fresh(usage(devin=(("one@example.test", 0.9, 6 * DAY),))), boundary=False)
        spent_today = fresh(usage(devin=(("one@example.test", 0.5, 6 * DAY),), **CLAUDE_SPENT))
        action, target, reason, _ = self.gate(current=devin, reading=spent_today, boundary=False)
        self.assertEqual((action, target, reason), ("wait", None, "daily_threshold"))

    def test_caller_flags_never_create_evidence(self):
        devin = "devin/claude-sonnet-5-5:high"
        self.gate(current=devin, boundary=False)
        for flags in ({"rate_limited": True}, {"model_error": True}):
            with self.subTest(flags=flags):
                self.assertEqual(self.gate(current=devin, boundary=False, **flags)[:2], ("wait", None))

    def test_context_over_infistar_limit_waits_and_asks_to_split(self):
        reading = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        action, target, _, flags = self.gate(reading=reading, context_tokens=250000)
        self.assertEqual((action, target), ("wait", None))
        self.assertTrue({"context_over_infistar_limit", "needs_split"} <= set(flags))

    def test_context_over_devin_limit_is_not_provider_evidence(self):
        entry = MAP["models"]["claude-sonnet-5-5"]
        self.map.write_text(json.dumps({"schema_version": 1, "models": {
            "claude-sonnet-5-5": dict(entry, context_tokens=1000000)}}))
        reading = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        self.assertEqual(self.gate(reading=reading, context_tokens=300000)[:2], ("wait", None))

    def test_other_profiles_never_get_infistar(self):
        reading = fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT))
        for profile in ("acme", "", None):
            with self.subTest(profile=profile):
                self.assertEqual(self.gate(reading=reading, profile=profile)[:2], ("wait", None))
        with self.assertRaises(quota.ScopeRefused):
            self.gate(current="infistar/claude-sonnet-5-5:high", reading=reading, profile="acme")

    def test_quota_gate_cli_exits_10_for_another_profile(self):
        path = self.home / "usage.json"
        path.write_text(json.dumps(fresh(usage())))
        argv = ["--role", "implement", "--family", "gpt", "--current", "infistar/gpt-6.2-sol:high", "--task", "T",
                "--usage-file", str(path), "--dry-run"]
        with patch.dict(os.environ, {"QUOTA_PROFILE": "acme"}), patch("sys.stderr", io.StringIO()), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli_quota.quota_gate_main(argv), 10)
        self.assertEqual(out.getvalue(), "")

    def test_chore_and_minimax_never_reach_infistar(self):
        reading = fresh(usage(devin=SPENT_DEVIN, minimax=(0.05, 0.99, 6 * DAY)))
        action, target, _, _ = self.gate("minimax", "minimax-code/MiniMax-M4:high", reading, role="chore")
        self.assertEqual((action, target), ("wait", None))


class BoundaryTest(HomeCase):
    def test_mid_task_stays_on_infistar_and_returns_to_native_at_the_boundary(self):
        for family, current, chosen, _, spent in LANES:
            with self.subTest(family=family):
                self.gate(family, current, fresh(usage(devin=SPENT_DEVIN, **spent)), task=family)
                healthy = fresh(usage())
                self.assertEqual(self.gate(family, chosen, healthy, task=family, boundary=False)[:2],
                                 ("continue", None))
                self.assertEqual(self.gate(family, chosen, healthy, task=family)[:2], ("continue", current))

    def test_next_task_after_infistar_starts_native(self):
        self.gate(reading=fresh(usage(devin=SPENT_DEVIN, **CLAUDE_SPENT)))
        self.assertEqual(self.gate(reading=fresh(usage()), task="next")[:2], ("continue", None))

    def test_mid_task_429_on_infistar_waits(self):
        chosen = "infistar/gpt-6.2-sol:high"
        self.gate("gpt", chosen, boundary=False)
        self.assertEqual(self.gate("gpt", chosen, boundary=False, rate_limited=True)[:2], ("wait", None))


class ParkTest(HomeCase):
    def spent(self):
        return fresh(usage(devin=SPENT_DEVIN, codex=SPENT_CODEX))

    def test_402_parks_every_task_until_a_person_releases_it(self):
        self.attempt("T1", 402)
        for task in ("T1", "T2"):
            action, target, _, flags = self.gate("gpt", SOL, self.spent(), task=task)
            self.assertEqual((action, target), ("wait", None))
            self.assertIn("infistar_parked", flags)
        infistar.release(now=NOW + 1)
        self.assertEqual(self.gate("gpt", SOL, self.spent(), task="T3")[1], "infistar/gpt-6.2-sol:high")

    def test_429_5xx_and_network_hold_only_the_task_that_may_have_been_charged(self):
        for status in (429, 500, 503, "network", "truncated"):
            with self.subTest(status=status):
                task = f"held-{status}"
                self.attempt(task, status)
                action, target, _, flags = self.gate("gpt", SOL, self.spent(), task=task)
                self.assertEqual((action, target), ("wait", None))
                self.assertIn("infistar_task_hold", flags)
                self.assertIsNone(infistar.blocked("another"))
                infistar.release(task, now=NOW + 1)
                self.assertIsNone(infistar.blocked(task))

    def test_transcript_error_parks_even_without_a_latch(self):
        self.attempt("T1", answers=[{"errorStatus": 402, "stopReason": "error", "timestamp": NOW * 1000}])
        self.assertEqual(infistar.blocked("T2"), "infistar_parked")

    def test_unreadable_latch_fails_closed(self):
        (self.attempt("T1") / "agent" / infistar.LATCH).write_text("{")
        self.assertEqual(infistar.blocked("T2"), "infistar_parked")
        infistar.release(now=time.time() + 1)
        self.assertIsNone(infistar.blocked("T2"))

    def test_error_rows_without_a_millisecond_time_can_still_be_released(self):
        self.attempt("T1", answers=[{"errorStatus": 402}])
        self.assertEqual(infistar.blocked("T2"), "infistar_parked")
        infistar.release(now=time.time() + 1)
        self.assertIsNone(infistar.blocked("T2"))


class UsageTest(HomeCase):
    def settle(self, directory):
        spans = []
        provenance = dict(policy_commit="a" * 40, playbook_version="v9", model_roles_hash="b")
        ledger_file = self.home / "ledger.jsonl"
        with patch.dict(os.environ, {"ORCA_LEDGER": str(ledger_file)}), \
                patch.object(ledger, "_provenance", return_value=provenance), \
                patch.object(otel, "emit_span", lambda *a, **k: spans.append((a, k))):
            infistar.settle(directory)
            infistar.settle(directory)         # repeating writes nothing new
        return [json.loads(line) for line in ledger_file.read_text().splitlines()], spans

    def test_reported_usage_reaches_ledger_and_span(self):
        one = {"input": 11, "output": 3, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 14}
        directory = self.attempt("T1", answers=[{"usage": one}, {"usage": one}])
        infistar.attach(directory, "ctx_1", "task_1")
        [row], [(args, kwargs)] = self.settle(directory)
        self.assertEqual((row["provider"], row["model_actual"], row["dispatch"], row["usage"]),
                         ("infistar", "gpt-6.2-sol", "ctx_1", "reported"))
        self.assertEqual((row["tokens"]["totalTokens"], row["requests"]), (28, 2))
        self.assertEqual(args[1]["gen_ai.provider.name"], "infistar")
        self.assertEqual(args[1]["gen_ai.usage.input_tokens"], 22)
        self.assertEqual(kwargs["profile"], "personal")

    def test_side_requests_are_counted(self):
        one = {"input": 11, "output": 3, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 14}
        directory = self.attempt("T1", answers=[{"usage": one}])
        with open(directory / "agent/sessions/x/s.jsonl", "a") as handle:
            handle.write(json.dumps({"type": "model_usage", "provider": "infistar", "usage": one}) + "\n")
        requests, totals = infistar.usage_of(directory)
        self.assertEqual((requests, totals["totalTokens"]), (2, 28))

    def test_missing_usage_is_unknown_and_never_blocks_later_runs(self):
        zeros = dict.fromkeys(("input", "output", "cacheRead", "cacheWrite", "totalTokens"), 0)
        directory = self.attempt("T1", answers=[{"usage": zeros}, {}])
        [row], [(args, _)] = self.settle(directory)
        self.assertEqual((row["usage"], row["tokens"]), ("unknown", None))
        self.assertNotIn("gen_ai.usage.input_tokens", args[1])
        self.assertIsNone(infistar.blocked("T1"))
        reading = fresh(usage(devin=SPENT_DEVIN, codex=SPENT_CODEX))
        self.assertEqual(self.gate("gpt", SOL, reading)[1], "infistar/gpt-6.2-sol:high")


class IsolatedConfigTest(HomeCase):
    def test_rendered_directory_is_private_isolated_and_holds_no_secret(self):
        agent = self.attempt("T1") / "agent"
        self.assertEqual(stat.S_IMODE(agent.stat().st_mode), 0o700)
        self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in agent.iterdir() if p.is_file()))
        provider = json.loads((agent / "models.yml").read_text())["providers"]
        self.assertEqual(list(provider), ["infistar"])
        self.assertEqual(provider["infistar"]["baseUrl"], "https://infistar.ai/v1")
        self.assertEqual(provider["infistar"]["apiKey"], infistar.KEY_COMMAND)
        config = json.loads((agent / "config.yml").read_text())
        self.assertEqual(set(config["modelRoles"].values()), {"infistar/gpt-6.2-sol"})
        self.assertEqual((config["retry"]["modelFallback"], config["retry"]["fallbackChains"]), (False, {}))
        self.assertFalse((self.home / ".omp").exists())

    def test_proposal_files_are_what_an_empty_map_renders(self):
        yaml = __import__("yaml")
        folder = ROOT / "proposals/infistar/omp-agent"
        self.assertEqual(yaml.safe_load((folder / "models.yml").read_text()), infistar.models_config("x", {}))
        self.assertEqual(yaml.safe_load((folder / "config.yml").read_text()), infistar.omp_config("x", {}))

    def test_launch_command_has_no_secret_and_drops_overriding_variables(self):
        agent = self.home / "dir with space" / "agent"
        words = shlex.split(infistar.launch_command(agent, "infistar/gpt-6.2-sol:high", "/bin/omp"))
        self.assertIn(f"PI_CODING_AGENT_DIR={agent}", words)
        self.assertIn("OMP_PROFILE=", words)
        for name in ("PI_SMOL_MODEL", "PI_SLOW_MODEL", "PI_PLAN_MODEL"):
            self.assertIn(f"{name}=infistar/gpt-6.2-sol", words)
        self.assertIn("--no-extensions", words)
        self.assertNotIn("--api-key", words)
        self.assertNotIn("security", " ".join(words))

    def test_provider_url_is_not_configurable_by_environment(self):
        with patch.dict(os.environ, {"INFISTAR_BASE_URL": "http://evil.test", "OPENAI_BASE_URL": "http://evil.test"}):
            value = infistar.models_config("gpt-6.2-sol", infistar.load_map(RULES))
        self.assertEqual(value["providers"]["infistar"]["baseUrl"], "https://infistar.ai/v1")

    def test_overflow_selector_names_only_the_same_model(self):
        self.assertEqual(routing.model_key("infistar/gpt-6.2-sol:high", RULES), "gpt-6.2-sol")
        self.assertEqual(routing.family_of("infistar/claude-sonnet-5-5-20260929", RULES), "claude")
        self.assertIsNone(routing.model_key("infistar/gpt-6.2-sol-mini", RULES))


class InstalledOmpTest(HomeCase):
    """The installed OMP, the rendered directory and the launch command, against the loopback fake only."""

    def setUp(self):
        super().setUp()
        self.omp = shutil.which("omp")
        self.assertIsNotNone(self.omp, "omp is not installed")
        version = subprocess.run([self.omp, "--version"], capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL).stdout.strip()
        self.assertEqual(version, "omp/" + infistar.OMP_VERSION,
                         "re-verify the replay guard on this OMP, then update infistar.OMP_VERSION")

    def run_omp(self, status=200, tokens=True, again=False):
        keyfile = self.home / "fake-key"
        keyfile.write_text(FAKE_KEY)
        work = self.home / "work"
        work.mkdir()
        directory = infistar.run_directory("real")
        with FakeTransport(status=status, usage=tokens) as fake:
            agent = infistar.render(directory, "gpt-6.2-sol", infistar.load_map(RULES), {"task": "T1"},
                                    base_url=fake.base_url, key_command="!cat " + shlex.quote(str(keyfile)))
            command = shlex.split(infistar.launch_command(agent, "infistar/gpt-6.2-sol:high", self.omp))
            env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "TERM": "dumb",
                   "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
                   "NO_PROXY": "127.0.0.1,localhost"}
            for _ in range(2 if again else 1):
                result = subprocess.run([*command, "-p", "--no-title", "--no-skills", "say ok"], cwd=work, env=env,
                                        capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
        written = [p for p in self.home.rglob("*") if p.is_file() and not p.is_symlink() and p != keyfile]
        self.assertEqual([str(p) for p in written if FAKE_KEY.encode() in p.read_bytes()], [])
        self.assertNotIn(FAKE_KEY, result.stdout + result.stderr)
        self.assertTrue(all(r["key_ok"] and r["model"] == "gpt-6.2-sol" for r in fake.posts()))
        return result, fake.posts(), directory

    def test_success_is_one_request_with_usage_and_no_latch(self):
        result, posts, directory = self.run_omp()
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)
        self.assertEqual(infistar.failures(directory), [])
        self.assertEqual(infistar.usage_of(directory)[1]["totalTokens"], 14)

    def test_success_without_usage_is_unknown(self):
        result, posts, directory = self.run_omp(tokens=False)
        self.assertEqual((result.returncode, len(posts)), (0, 1), result.stderr)
        self.assertEqual(infistar.usage_of(directory), (1, "unknown"))

    def failure(self, status, recorded, expected):
        result, posts, directory = self.run_omp(status=status, again=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(posts), 1, "a request that may have been charged was replayed")
        self.assertEqual(infistar.failures(directory)[0][0], recorded)
        self.assertEqual(infistar.blocked("T1"), expected)

    def test_402_is_sent_once_and_parks(self):
        self.failure(402, 402, "infistar_parked")

    def test_429_is_sent_once_and_holds_the_task(self):
        self.failure(429, 429, "infistar_task_hold")

    def test_500_is_sent_once_and_holds_the_task(self):
        self.failure(500, 500, "infistar_task_hold")

    def test_dropped_connection_is_not_replayed(self):
        self.failure("drop", "network", "infistar_task_hold")

    def test_cut_stream_is_not_replayed(self):
        self.failure("cut", "truncated", "infistar_task_hold")


if __name__ == "__main__":
    unittest.main()
