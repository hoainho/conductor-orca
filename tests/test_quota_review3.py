"""Regressions from the cross-vendor re-review of PR #5 (round 3, router-review-r2.md). Each test is built from one of the
reviewer's probes (/private/tmp/conductor-pr5-r2.E2J6RZ/routing-probes.py and apply-probe.py)."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml

from conductor_orca import picker, quota
from tests.o2_fixtures import PROFILE, PROVIDERS
from tests.quota_fixtures import DAY, NOW, RULES, _limit, fixture_gate, pools, usage
from tests.test_quota_review2 import A, B, G, M, S, five, go

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parsed(u):
    return quota.parse_usage(u, RULES)


class WaiverEvidenceTest(unittest.TestCase):          # change 1
    def low(self, codex):
        return usage(anthropic=(.09, .05, 4 * DAY), codex=codex, devin=(("one@x", .10, 4 * DAY),))

    def review(self, state, u):
        return picker.choose(PROFILE, "review", against=G, providers=PROVIDERS, status={}, workers=[],
                             conductor_running=[], omp_config={"modelRoles": {"review": G}}, usage=u, quota_mode=state)

    def test_no_waiver_when_a_known_account_is_missing_from_the_reading(self):
        _, state, _, _ = go(parsed(self.low(((A, .12, 4 * DAY), (B, .10, 1)))))
        self.assertTrue(state["exhaustion_mode"])
        got = self.review(state, self.low(((A, .12, 4 * DAY),)))            # B omitted after its reset
        self.assertEqual(got["ledger_flags"], [])
        self.assertNotEqual(got["vendor"], "openai")

    def test_proven_exhaustion_passes_reserve_zero_to_chain_order(self):
        u = self.low(((A, .12, 4 * DAY), (B, .10, 4 * DAY)))
        _, state, _, _ = go(parsed(u))
        d, _, _, x = go(parsed(u), state, cur=G, fam="gpt")
        self.assertEqual((d["action"], x["reserve"]), ("continue", 0.0))
        got = picker.choose(PROFILE, "implement", providers=PROVIDERS, status={}, workers=[], conductor_running=[],
                            usage=u, quota_mode=state, chain_order=True,
                            omp_config={"modelRoles": {"implement": G},
                                        "retry": {"fallbackChains": {G.split(":")[0]: ["devin/gpt-6-2-sol:high"]}}})
        self.assertEqual(got["selector"], G)


class ChoreRoleTest(unittest.TestCase):               # change 2
    def test_minimax_outside_chore_is_refused_before_any_state_change(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "s.json")
        for role in ("implement", "review"):
            with self.subTest(role=role), self.assertRaises(quota.GateError):
                quota.run_gate(role, "minimax", M, "t", usage(), RULES, state_path=path, now=NOW, model_error=True)
            self.assertFalse(os.path.exists(path))
        with self.assertRaises(quota.GateError):
            go(pools(), cur="minimax-code/MiniMax-M3.1-Flash:high", fam="minimax", role="plan")
        d, _, _, _ = go(pools(), cur=M, fam="minimax", role="chore", model_error=True)
        self.assertEqual(d["target"], "minimax-code/MiniMax-M3.1-Flash:high")


class RotationCommitTest(unittest.TestCase):          # change 3
    def test_no_virtual_day_when_the_waiting_task_still_cannot_run(self):
        _, s, _, _ = go(five(.8), cur=G, fam="gpt", context_tokens=300000)
        d, s2, e, _ = go(five(.6), s, NOW + 1, cur=G, fam="gpt", context_tokens=300000, rate_limited=True)
        self.assertEqual((d["action"], d["reason"], d["virtual_day"], e), ("wait", "rate_limit_429", 0, []))
        self.assertAlmostEqual(d["pools"]["openai-codex"]["used_today"], .2, places=4)   # baseline kept
        d, _, e, _ = go(five(.6), s2, NOW + 2, cur=G, fam="gpt", context_tokens=300000)  # 429 gone: now it runs
        self.assertEqual((d["action"], d["virtual_day"]), ("rotate_day", 1))


class InFlightTest(unittest.TestCase):                # change 4
    def test_a_sender_dying_after_delivery_is_not_resent_and_is_reported(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path, receipt = os.path.join(tmp, "state"), os.path.join(tmp, "receipt")
        u = lambda left: usage(anthropic=(left, .1, 4 * DAY), codex=((A, left, 4 * DAY),),
                               devin=(("one@x", left, 4 * DAY),))

        def record(key):
            with open(receipt, "a") as h:
                h.write(key + "\n")

        def gate(left, sender):
            return fixture_gate("implement", "claude", S, "task", u(left), RULES, state_path=path, now=NOW,
                                  sender=sender, with_detail=True)
        gate(.8, lambda *a: True)
        child = os.fork()
        if child == 0:                                     # the recipient records, then the sender process dies
            try:
                gate(.6, lambda s, b, k: record(k) or os._exit(78))
            finally:
                os._exit(79)
        _, status = os.waitpid(child, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 78)
        _, x = gate(.6, lambda s, b, k: record(k) or True)
        with open(receipt) as f:
            self.assertEqual(f.read().splitlines(), ["rotate:2026-12-07:1"])
        self.assertEqual(x["notify_unconfirmed"], ["Xoay ngày ảo 1"])


def anon_minimax(lefts):
    u = usage()
    u["reports"] = [r for r in u["reports"] if r["provider"] != "minimax-code"]
    u["reports"] += [{"provider": "minimax-code", "metadata": {}, "limits": [_limit("general:7d", "7d", left, NOW + 4 * DAY)]}
                     for left in lefts]
    return parsed(u)


class IdentityTest(unittest.TestCase):                # change 5
    def test_row_order_of_anonymous_credentials_is_not_usage(self):
        _, s, _, _ = go(anon_minimax([.90, .17]), role="chore", fam="minimax", cur=M)
        d, _, _, x = go(anon_minimax([.17, .90]), s, NOW + 1, role="chore", fam="minimax", cur=M)
        self.assertEqual(d["pools"]["minimax-code"]["used_today"], 0.0)
        self.assertIsNone(x["account"])                                   # no account told apart by position

    def test_aggregate_spend_of_anonymous_credentials_still_counts(self):
        _, s, _, _ = go(anon_minimax([.90, .70]), role="chore", fam="minimax", cur=M)
        d, _, _, _ = go(anon_minimax([.50, .70]), s, NOW + 1, role="chore", fam="minimax", cur=M)
        self.assertNotEqual(d["action"], "continue")                      # mean .8 -> .6 is over the .1625 budget
        self.assertEqual(d["reason"], "daily_threshold")

    def alert_run(self, path, u):
        rc = quota.run_alert(u, RULES, path=path, now=NOW, send=True, sender=lambda *a: True)[0]
        s = quota.load_state(path)
        return rc, s["low"], s["window_5h_high"]

    def test_alert_keys_follow_identity_not_labels(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "a")
        du = lambda *xs: usage(devin=tuple((n, v, 4 * DAY) for n, v in xs))
        a, b = ("a@x", .1), ("b@x", .8)
        runs = [self.alert_run(path, u) for u in (du(a, b), du(a), du(a, b), du(("a@x", .8), b))]
        self.assertEqual([r[0] for r in runs], [0, 1, 1, 0])
        self.assertEqual(runs[-1][1], [])

    def test_a_missing_5h_window_keeps_its_alert(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "w")
        high = usage(anthropic=(.8, .9, 4 * DAY))
        no5h = json.loads(json.dumps(high))
        row = next(r for r in no5h["reports"] if r["provider"] == "anthropic")
        row["limits"] = [i for i in row["limits"] if i["window"]["id"] != "5h"]
        self.assertEqual([self.alert_run(path, u)[0] for u in (high, no5h, high)], [0, 1, 1])


FAKE_OMP = r'''#!/usr/bin/env python3
"""Fake omp: reads <agent dir>/config.yml like omp 19.4 (PI_CODING_AGENT_DIR, else $HOME/.omp/agent), or a fixed
decoy dir when FAKE_OMP_DECOY is set (an omp that reads another file). Logs the agent dir it used."""
import json, os, sys
import yaml
agent = os.environ.get("FAKE_OMP_DECOY") or os.environ.get("PI_CODING_AGENT_DIR") or os.path.join(os.environ["HOME"], ".omp", "agent")
with open(os.environ["FAKE_OMP_TRACE"], "a") as t:
    t.write(agent + "\n")
args = sys.argv[1:]
if args[:2] == ["config", "path"]:
    print(agent); sys.exit(0)
if args[:2] == ["config", "get"]:
    value = yaml.safe_load(open(os.path.join(agent, "config.yml")))
    for part in args[2].split("."):
        if not isinstance(value, dict) or part not in value:
            sys.exit(1)
        value = value[part]
    if os.environ.get("FAKE_OMP_LIE") == args[2]:
        value = {"tampered": True}
    print(json.dumps({"key": args[2], "value": value}) if "--json" in args else
          (str(value).lower() if isinstance(value, bool) else json.dumps(value)))
    sys.exit(0)
sys.exit(2)
'''


class ApplyReadsTheCandidateTest(unittest.TestCase):  # change 6
    def run_apply(self, **env):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        os.makedirs(os.path.join(home, ".omp", "agent"))
        live = os.path.join(home, ".omp", "agent", "config.yml")
        shutil.copy(os.path.join(ROOT, "tests", "fixtures", "omp.yml"), live)
        os.chmod(live, 0o600)
        with open(live) as f:
            before = f.read()
        fakebin = os.path.join(home, "fakebin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "omp"), "w") as f:
            f.write(FAKE_OMP)
        os.chmod(os.path.join(fakebin, "omp"), 0o755)
        other = os.path.join(home, "unrelated-agent")                 # an ambient/decoy agent dir with a "good" config
        os.makedirs(other)
        with open(os.path.join(other, "config.yml"), "w") as f:
            yaml.safe_dump({"modelRoles": {"x": "y"}, "retry": {"fallbackChains": {}}, "update": {"auto": False}}, f)
        trace = os.path.join(home, "trace")
        full = dict(os.environ, HOME=home, PATH=fakebin + os.pathsep + os.environ["PATH"], FAKE_OMP_TRACE=trace,
                    POLICY_DIR=os.path.join(ROOT, "tests", "fixtures", "policy"))
        full.update({k: (other if v == "OTHER" else v) for k, v in env.items()})
        r = subprocess.run(["sh", os.path.join(ROOT, "proposals", "apply-omp-config.sh")], capture_output=True,
                           text=True, env=full, cwd=home)
        with open(live) as f:
            after = f.read()
        with open(trace) if os.path.exists(trace) else open(os.devnull) as f:
            used = f.read().split()
        return r, before, after, used, live

    def test_ambient_agent_dir_is_overridden_and_the_candidate_is_read(self):
        r, before, after, used, live = self.run_apply(PI_CODING_AGENT_DIR="OTHER")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(used and all(".candidate-home." in u for u in used), used)
        self.assertNotEqual(after, before)
        self.assertEqual(stat.S_IMODE(os.stat(live).st_mode), 0o600)

    def test_an_omp_that_reads_another_file_is_refused(self):
        r, before, after, _, _ = self.run_apply(FAKE_OMP_DECOY="OTHER")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(after, before)

    def test_values_not_loaded_from_the_candidate_are_refused(self):
        for key in ("modelRoles", "retry.fallbackChains", "update.auto"):
            with self.subTest(key=key):
                r, before, after, _, _ = self.run_apply(FAKE_OMP_LIE=key)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
