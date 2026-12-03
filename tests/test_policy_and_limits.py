#!/usr/bin/env python3
"""Isolated CLI regressions for policy startup and independent worker count limits."""
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
CONDUCTOR = HERE.parent / "scripts" / "conductor.py"
A, B, C = "devin", "openai-codex", "anthropic"
SECRET = "fixture-value-must-not-leak"


class ConductorCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="conductor-policy-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.task = self.root / "task.md"
        self.task.write_text("Fake worker fixture.\n")
        self.state = self.root / "state"
        self.calls = self.root / "omp-calls"
        self.worker_log = self.root / "workers.jsonl"
        self.policy = self.root / "override.json"
        self.procs = []
        self.worker_timeout = "15s"
        self.cli = CONDUCTOR
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.root), "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            "CONDUCTOR_HOME": str(self.state), "CONDUCTOR_OMP": str(HERE / "fake_omp.py"),
            "CONDUCTOR_GRACE_S": "1", "CONDUCTOR_QUEUE_S": "12", "FAKE_MODE": "noop",
            "FAKE_CALL_LOG": str(self.calls), "FAKE_LOG": str(self.worker_log), "FAKE_RELEASE_DIR": str(self.root),
        }
        self.addCleanup(self.finish_owned)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, env=self.env, timeout=5)
        self.git("commit", "-q", "--allow-empty", "-m", "fixture")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], env=self.env, text=True, timeout=5)

    def set_policy(self, data):
        self.policy.write_text(json.dumps(data))
        self.env["CONDUCTOR_POLICY"] = str(self.policy)

    def relocate_cli(self):
        self.cli = self.root / "install" / "scripts" / "conductor.py"
        self.cli.parent.mkdir(parents=True)
        shutil.copyfile(CONDUCTOR, self.cli)
        return self.cli.parent.parent / "policy.json"

    def run_args(self, tid, provider=A):
        return ["run", "--id", tid, "--role", "verify", "--model", provider + "/fixture",
                "--repo", str(self.repo), "--task", str(self.task), "--readonly", "--max-time", self.worker_timeout]

    def run_cli(self, *args, **env):
        return subprocess.run([sys.executable, self.cli, *args], env=dict(self.env, **env),
                              capture_output=True, text=True, timeout=7)

    def status(self):
        result = self.run_cli("status", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assert_limits(self, total, per_provider):
        self.assertEqual(self.status()["limits"], {"max_workers": total, "per_provider": per_provider})
        plain = self.run_cli("status")
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(plain.stdout.splitlines()[0],
                         f"limits: {total or 'unlimited'} workers, {per_provider or 'unlimited'} per provider")

    def assert_rejected(self, source, reason):
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            state, calls = Path(folder) / "state", Path(folder) / "calls"
            result = self.run_cli(*self.run_args("never-reserve"), CONDUCTOR_HOME=str(state),
                                  FAKE_CALL_LOG=str(calls), CONDUCTOR_QUEUE_S="0")
            observed = (result.returncode != 0, state.exists(), calls.exists())
            self.assertEqual(observed, (True, False, False), f"{source} {reason}: rejected/state/omp")
        self.assertEqual(result.stdout, "")
        self.assertIn(source, result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertNotIn(SECRET, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_missing_default_policy_allows_run(self):
        self.relocate_cli()
        self.assert_limits(0, 0)
        result = self.run_cli(*self.run_args("default"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "ok")
        self.assert_clean(["default"])

    def test_explicit_policy_must_exist(self):
        for path in (str(self.policy), ""):
            with self.subTest(path="missing" if path else "empty"):
                self.env["CONDUCTOR_POLICY"] = path
                self.assert_rejected("CONDUCTOR_POLICY", "not found" if path else "empty")

    def test_bad_json_and_encoding(self):
        self.env["CONDUCTOR_POLICY"] = str(self.policy)
        for data in (f'{{"{SECRET}":'.encode(), b"\xff", b'{"max_workers": NaN}'):
            with self.subTest(case=data):
                self.policy.write_bytes(data)
                self.assert_rejected("CONDUCTOR_POLICY", "invalid JSON")

    def test_bad_default_policy_is_not_missing(self):
        default = self.relocate_cli()
        with self.subTest(case="invalid JSON"):
            default.write_text(f'{{"{SECRET}":')
            self.assert_rejected("default policy.json", "invalid JSON")
        with self.subTest(case="dangling link"):
            default.unlink()
            default.symlink_to("missing-target.json")
            self.assert_rejected("default policy.json", "not found")

    def test_unreadable_policy(self):
        default = self.relocate_cli()
        default.mkdir()  # open(2) cannot read a directory as a file, even as root
        with self.subTest(source="default"):
            self.assert_rejected("default policy.json", "cannot read")
        with self.subTest(source="override"):
            self.env["CONDUCTOR_POLICY"] = str(default)
            self.assert_rejected("CONDUCTOR_POLICY", "cannot read")
        if os.geteuid() != 0:  # root can read chmod(000); the directory cases above remain portable
            with self.subTest(source="override EACCES"):
                self.set_policy({})
                self.policy.chmod(0)
                self.addCleanup(self.policy.chmod, 0o600)
                with self.assertRaises(OSError) as caught:
                    self.policy.read_bytes()
                self.assertEqual(caught.exception.errno, errno.EACCES)
                self.assert_rejected("CONDUCTOR_POLICY", "Permission denied")

    def test_bad_policy_types(self):
        for value, field in (([], "policy must be an object"), ({"limits": None}, "limits"),
                             ({"limits": []}, "limits"), ({"quota": []}, "quota"),
                             ({"quota": {"auto_switch": "false"}}, "quota.auto_switch"),
                             ({"independence": {"alternate_roles": [7]}}, "independence.alternate_roles"),
                             ({"quota": {"switch_to": SECRET}}, "quota.switch_to"),
                             ({"quota": {"max_switches": True}}, "quota.max_switches"),
                             ({"worktree": {"link_untracked": SECRET}}, "worktree.link_untracked"),
                             ({"roles": {"verify": "review"}}, "roles entries"),
                             ({"worker_timeout": SECRET}, "worker_timeout"),
                             ({"worker_max_cost_usd": SECRET}, "worker_max_cost_usd"),
                             ({"worker_max_cost_usd": "NaN"}, "worker_max_cost_usd"),
                             ({"worker_flags": SECRET}, "worker_flags")):
            with self.subTest(field=field, value=value):
                self.set_policy(value)
                self.assert_rejected("CONDUCTOR_POLICY", field)

    def test_bad_count_values(self):
        for field in ("max_workers", "per_provider"):
            for value in (None, False, True, 0.0, 1.5, "2", -1):
                with self.subTest(field=field, value=value):
                    self.set_policy({"limits": {field: value}})
                    self.assert_rejected("CONDUCTOR_POLICY", "limits." + field)

    def test_optional_count_fields_preserve_other_policy(self):
        policy = {"quota": {"auto_switch": False, "switch_to": [B + "/fallback"]},
                  "worker_flags": ["--fixture-policy-flag"], "worker_max_cost_usd": 1.25}
        self.env["FAKE_BLOCKED"] = A
        for limits, pair in ((None, (0, 0)), ({}, (0, 0)), ({"max_workers": 4}, (4, 0)), ({"per_provider": 2}, (0, 2))):
            with self.subTest(limits=limits):
                self.set_policy(policy if limits is None else dict(policy, limits=limits))
                self.assert_limits(*pair)
        result = self.run_cli(*self.run_args("partial"))
        self.assertEqual(result.returncode, 0, result.stderr)
        rec = json.loads(result.stdout)
        self.assertEqual(rec["resolved_models"], [A + "/fixture"])
        self.assertEqual(rec["switches"], [])
        launch = json.loads(self.worker_log.read_text())
        self.assertIn("--fixture-policy-flag", launch["argv"])
        self.assertEqual(launch["argv"][launch["argv"].index("--max-cost") + 1], "1.25")
        self.assert_clean(["partial"])

    def start(self, tid, provider):
        err = self.root / f"wrapper-{len(self.procs)}.stderr"
        with err.open("w") as stderr:
            proc = subprocess.Popen([sys.executable, self.cli, *self.run_args(tid, provider), "--no-observe", "--no-switch"],
                                    env=dict(self.env, FAKE_MODE="barrier"), stdout=subprocess.DEVNULL, stderr=stderr)
        self.procs.append((tid, proc, err))
        return proc, err

    def release(self, *ids):
        for tid in ids:
            (self.root / tid).touch()

    def finish_owned(self):
        self.release(*(tid for tid, _, _ in self.procs))
        for _, proc, _ in self.procs:
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.terminate()  # the wrapper reaps its own fake worker group
                proc.wait(timeout=6)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.04)
        self.fail([(tid, proc.poll(), err.read_text()) for tid, proc, err in self.procs])

    def launches(self):
        if not self.worker_log.exists():
            return []
        rows = map(json.loads, self.worker_log.read_text().splitlines())
        return [(Path(row["argv"][row["argv"].index("--cwd") + 1]).name, row["provider"]) for row in rows]

    def wait_for_barriers(self, ready_dir, running):
        timeout = 15
        deadline = time.monotonic() + timeout
        missing = running.keys()
        while (remaining := deadline - time.monotonic()) > 0:
            missing = running.keys() - {path.name for path in ready_dir.iterdir()}
            if not missing:
                return
            time.sleep(min(0.04, remaining))
        wrappers = [(tid, proc.poll(), bool(err.stat().st_size)) for tid, proc, err in self.procs]
        self.fail(f"barrier readiness timeout ({timeout}s): {len(running) - len(missing)}/{len(running)} ready; "
                  f"missing={sorted(missing)}; wrappers (id, exit, stderr present)={wrappers}")

    def assert_live(self, running, queued, *, ready_dir=None):
        if ready_dir is None:
            self.wait_for(lambda: running.items() <= set(self.launches()))
        else:
            self.wait_for_barriers(ready_dir, running)
        for tid, _, err in self.procs:
            if tid in queued:
                self.wait_for(lambda: "conductor: queued:" in err.read_text())
        report = self.status()
        self.assertEqual({row["id"]: row["provider"] for row in report["running"]}, running)
        self.assertEqual({row["id"] for row in report["queued"]}, set(queued))
        self.assertEqual(sorted(self.launches()), sorted(running.items()))

    def assert_clean(self, ids):
        self.assertEqual(sorted(p.name for p in (self.state / "ledger").iterdir()), sorted(ids))
        for tid in ids:
            record = json.loads((self.state / "ledger" / tid / "result.json").read_text())
            self.assertEqual(record["status"], "ok", record.get("error"))
        for name in ("running", "wrappers"):
            self.assertEqual(list((self.state / name).iterdir()), [])
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 1)
        for line in self.worker_log.read_text().splitlines():
            self.assertRaises(ProcessLookupError, os.kill, json.loads(line)["pid"], 0)

    def test_uncapped_shipped_policy(self):
        self.exercise_uncapped()

    def test_uncapped_explicit_with_duplicate_race(self):
        self.set_policy({"limits": {"max_workers": 0, "per_provider": 0}})
        self.exercise_uncapped(duplicate=True)

    def exercise_uncapped(self, duplicate=False):
        ready_dir = self.root / "ready"
        ready_dir.mkdir()
        self.env["FAKE_READY_DIR"] = str(ready_dir)
        # Allow for serialized slot bookkeeping; held fakes must outlive the readiness window.
        self.worker_timeout = "30s"
        wanted = {f"worker-{i}": A if i < 7 else B for i in range(12)}
        for tid, provider in wanted.items():
            self.start(tid, provider)
        if duplicate:
            self.start("worker-0", A)
        self.assert_live(wanted, [], ready_dir=ready_dir)
        if duplicate:
            contenders = [(proc, err) for tid, proc, err in self.procs if tid == "worker-0"]
            self.wait_for(lambda: any(proc.poll() is not None for proc, _ in contenders))
            self.assertEqual([proc.poll() for proc, _ in contenders if proc.poll() is not None], [1])
            self.assertEqual(sum("already used" in err.read_text() for _, err in contenders), 1)
            owner = json.loads((self.state / "wrappers" / "worker-0.json").read_text())["wrapper"]["pid"]
            self.assertEqual([proc.pid for proc, _ in contenders if proc.poll() is None], [owner])
        self.assertTrue(all("conductor: queued:" not in err.read_text() for _, _, err in self.procs))
        self.release(*wanted)
        self.assertEqual(sorted(proc.wait(timeout=7) for _, proc, _ in self.procs), [0] * 12 + ([1] if duplicate else []))
        self.assert_clean(wanted)
        self.assert_limits(0, 0)

    def exercise_cap(self, total, per_provider, running, waiter_provider, release):
        self.set_policy({"limits": {"max_workers": total, "per_provider": per_provider}})
        for tid, provider in running.items():
            self.start(tid, provider)
        self.assert_live(running, [])
        self.start("waiting", waiter_provider)
        self.assert_live(running, ["waiting"])
        self.release(release)
        self.wait_for(lambda: ("waiting", waiter_provider) in self.launches())
        self.release(*running, "waiting")
        self.assertEqual([proc.wait(timeout=7) for _, proc, _ in self.procs], [0] * (len(running) + 1))
        self.assert_clean([*running, "waiting"])
        self.assert_limits(total, per_provider)

    def test_provider_only(self):
        self.exercise_cap(0, 1, {"a": A, "b": B, "c": C}, A, "a")

    def test_total_only(self):
        self.exercise_cap(2, 0, {"a": A, "b": A}, B, "a")

    def test_positive_total_with_provider_room(self):
        self.exercise_cap(2, 2, {"a": A, "b": B}, B, "a")

    def test_positive_provider_with_total_room(self):
        self.exercise_cap(4, 2, {"a": A, "b": A}, A, "a")


if __name__ == "__main__":
    unittest.main(verbosity=2)
