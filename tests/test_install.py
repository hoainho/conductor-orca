import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from conductor_orca import install
from tests.fakes import sh

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
FAKE_DEPS = {"CONDUCTOR": os.path.join(FIX, "bin", "fake-conductor"), "ORCA": os.path.join(FIX, "bin", "fake-orca"),
             "OMP": os.path.join(FIX, "bin", "fake-omp")}


def tree(base, skip=(".git",)):
    out = {}
    for dirpath, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in skip]
        for name in dirs + files:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, base)
            if os.path.islink(path):
                out[rel] = ("link", os.readlink(path))
            elif os.path.isdir(path):
                out[rel] = ("dir",)
            else:
                with open(path, "rb") as f:
                    out[rel] = ("file", hashlib.sha256(f.read()).hexdigest())
    return out


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Base(unittest.TestCase):
    """Disposable HOME, project and PATH. PATH holds only python3 and git, so Orca/omp/docker are absent."""

    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.home = os.path.join(self.d, "home")
        self.proj = os.path.join(self.d, "proj")
        self.bindir = os.path.join(self.d, "path")
        for p in (self.home, self.proj, self.bindir):
            os.makedirs(p)
        os.symlink(sys.executable, os.path.join(self.bindir, "python3"))
        os.symlink(shutil.which("git"), os.path.join(self.bindir, "git"))
        subprocess.run(["git", "init", "-q", self.proj], check=True)
        with open(os.path.join(self.proj, "notes.txt"), "w") as f:
            f.write("mine")

    def env(self, **extra):
        env = {"PATH": self.bindir, "HOME": self.home, "POLICY_DIR": os.path.join(FIX, "policy"),
               "OMP_CONFIG": os.path.join(FIX, "omp.yml")}
        env.update(extra)
        return {k: v for k, v in env.items() if v is not None}

    def cli(self, *args, toolkit=ROOT, **extra):
        r = subprocess.run([sys.executable, os.path.join(toolkit, "bin", "conductor-install")] + list(args),
                           env=self.env(**extra), capture_output=True, text=True)
        return r.returncode, json.loads(r.stdout)

    def inproc(self, *args, **extra):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, self.env(**extra), clear=True), contextlib.redirect_stdout(buf):
            code = install.main(list(args))
        return code, json.loads(buf.getvalue())

    def gate(self, tool, *args, project=None, **extra):
        path = os.path.join(project or self.proj, ".conductor-orca", "bin", tool)
        return subprocess.run([path] + list(args), env=self.env(**extra), capture_output=True, text=True)

    def installed(self, *flags):
        code, out = self.cli("install", "--target", self.proj, *flags)
        self.assertEqual((code, out["verdict"]), (0, "installed"), out)

    def manifest_path(self, project=None):
        return os.path.join(project or self.proj, ".conductor-orca", "manifest.json")

    def edit_manifest(self, fn):
        with open(self.manifest_path()) as f:
            m = json.load(f)
        fn(m)
        with open(self.manifest_path(), "w") as f:
            json.dump(m, f)


class LifecycleTest(Base):
    def test_plan_writes_nothing_install_is_idempotent_and_verifies(self):
        before = tree(self.proj)
        code, plan = self.cli("plan", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((code, plan["verdict"]), (0, "planned"))
        self.assertEqual(tree(self.proj), before)
        self.installed("--with-omp-rules")
        code, again = self.cli("install", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((code, again["verdict"]), (0, "unchanged"))
        self.assertEqual(self.cli("install", "--target", self.proj)[1]["verdict"], "unchanged")  # options are additive
        code, ver = self.cli("verify", "--target", self.proj)
        self.assertEqual((code, ver["verdict"]), (0, "pass"), ver)
        self.assertEqual(os.listdir(self.home), [])

    def test_conflict_refuses_everything_and_preserves_user_files(self):
        os.makedirs(os.path.join(self.proj, ".omp", "rules"))
        mine = os.path.join(self.proj, ".omp", "rules", "test-guard.md")
        with open(mine, "w") as f:
            f.write("MINE")
        before = tree(self.proj)
        code, out = self.cli("install", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((code, out["verdict"]), (2, "refused"))
        self.assertIn("test-guard.md", out["error"])
        self.assertEqual(tree(self.proj), before)

    def test_unsafe_targets_are_refused(self):
        plain = os.path.join(self.d, "plain")
        os.makedirs(plain)
        for target in ("/", self.home, os.path.join(self.proj, ".git"), ROOT, plain, os.path.join(self.d, "absent")):
            with self.subTest(target=target):
                code, out = self.cli("install", "--target", target)
                self.assertEqual((code, out["verdict"]), (2, "refused"), out)
        self.assertEqual(os.listdir(plain), [])

    def test_missing_input_is_exit_3_and_writes_nothing(self):
        before = tree(self.proj)
        code, out = self.cli("install", "--target", self.proj, POLICY_DIR=os.path.join(self.d, "nope"))
        self.assertEqual((code, out["verdict"]), (3, "missing_prerequisite"))
        self.assertEqual(tree(self.proj), before)

    def test_uninstall_removes_only_unmodified_entries(self):
        self.installed("--with-omp-rules")
        wrapper = os.path.join(self.proj, ".conductor-orca", "bin", "pick")
        with open(wrapper, "a") as f:
            f.write("# user edit\n")
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 1)
        code, out = self.cli("uninstall", "--target", self.proj)
        self.assertEqual((code, out["verdict"]), (4, "partial"))
        self.assertTrue(os.path.exists(wrapper))
        os.unlink(wrapper)
        self.assertEqual(self.cli("uninstall", "--target", self.proj)[0], 0)
        self.assertEqual(set(tree(self.proj)), {"notes.txt"})

    def test_installed_wrapper_runs_a_synthetic_task_end_to_end(self):
        self.installed()
        r = self.gate("report-check", os.path.join(FIX, "worker-report.json"), os.path.join(FIX, "task-spec.yaml"))
        self.assertEqual((r.returncode, json.loads(r.stdout)["verdict"]), (0, "pass"), r.stderr)
        r = self.gate("ledger-append", os.path.join(FIX, "ledger-record.json"),
                      POLICY_DIR=None, OMP_CONFIG=None)  # inputs come from the install, not the caller
        self.assertEqual(r.returncode, 0, r.stderr)
        ledger = os.path.join(self.proj, ".conductor-orca", "state", "orca-ledger.jsonl")
        with open(ledger) as f:
            self.assertEqual(len(f.read().splitlines()), 1)
        r = self.gate("policy-check", "--json", POLICY_DIR=None, OMP_CONFIG=None)
        self.assertEqual((r.returncode, json.loads(r.stdout)["verdict"]), (0, "pass"), r.stderr)
        self.assertEqual(os.listdir(self.home), [])


class ShellInjectionTest(Base):
    """Input paths are data. Benign control: `echo` stands in for a command; if it ever ran, its output would
    appear in the path the installed gate reports."""

    def test_paths_with_shell_syntax_and_spaces_are_literal(self):
        weird = os.path.join(self.d, "po licy $(echo expanded) `echo expanded` 'q\" ;&|")
        shutil.copytree(os.path.join(FIX, "policy"), weird)
        proj = os.path.join(self.d, "my proj $(echo expanded)")
        os.makedirs(proj)
        subprocess.run(["git", "init", "-q", proj], check=True)
        code, out = self.cli("install", "--target", proj, "--policy-dir", weird)
        self.assertEqual((code, out["verdict"]), (0, "installed"), out)
        r = self.gate("policy-check", "--json", project=proj, POLICY_DIR=None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(r.stdout)["policy_dir"], weird)
        self.assertEqual(self.cli("verify", "--target", proj)[0], 0)

    def test_wrappers_carry_no_input_paths(self):
        weird = os.path.join(self.d, "po licy")
        shutil.copytree(os.path.join(FIX, "policy"), weird)
        self.installed()
        before = {n: digest(os.path.join(self.proj, ".conductor-orca", "bin", n)) for n in os.listdir(
            os.path.join(self.proj, ".conductor-orca", "bin"))}
        text = open(os.path.join(self.proj, ".conductor-orca", "bin", "pick")).read()
        for needle in (FIX, self.d, ROOT, "POLICY_DIR"):
            self.assertNotIn(needle, text)
        code, out = self.cli("install", "--target", self.proj, "--policy-dir", weird)
        self.assertEqual((code, out["verdict"]), (0, "installed"), out)
        after = {n: digest(os.path.join(self.proj, ".conductor-orca", "bin", n)) for n in before}
        self.assertEqual(before, after)  # a different input changes data, never the executable text

    def test_pre_push_hook_treats_profile_and_paths_as_data(self):
        from conductor_orca import alias
        guard, wt, profile = "/tmp/a b/$(echo expanded)/alias-guard", "/tmp/w `echo expanded` 'x\"", "pro $(echo expanded)"
        script = alias.render_hook(profile, guard, wt).replace("exec ", "printf '%s\\n' ", 1)
        path = os.path.join(self.d, "hook.sh")
        with open(path, "w") as f:
            f.write(script)
        r = subprocess.run(["/bin/sh", path, "remote", "url"], env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
        self.assertEqual(r.stdout.splitlines(), [guard, profile, wt, "--pre-push", "remote", "url"], r.stderr)


class IntegrityBeforeExecutionTest(Base):
    def tamper(self, name="policy-check"):
        marker = os.path.join(self.d, "executed-marker")
        path = os.path.join(self.proj, ".conductor-orca", "bin", name)
        with open(path) as f:
            lines = f.read().splitlines(True)
        lines.insert(1, ": > '%s'\n" % marker)  # spy: records execution, does nothing else
        with open(path, "w") as f:
            f.writelines(lines)
        return marker

    def test_verify_and_detect_never_run_a_modified_wrapper(self):
        self.installed()
        marker = self.tamper()
        code, out = self.cli("verify", "--target", self.proj, "--live")
        self.assertEqual((code, out["verdict"]), (1, "fail"))
        self.assertFalse(os.path.exists(marker), "verify executed a wrapper whose hash was rejected")
        code, out = self.cli("detect", "--target", self.proj)
        self.assertFalse(os.path.exists(marker), "detect executed a wrapper whose hash was rejected")
        self.assertNotIn(out["components"]["toolkit"]["level"], ("usable", "proven"))
        code, out = self.cli("detect", "--target", self.proj, "--probe", "--profile", "personal")
        self.assertFalse(os.path.exists(marker), "detect --probe executed a wrapper whose hash was rejected")

    def test_dangling_or_redirected_toolkit_link_blocks_execution(self):
        self.installed()
        marker = os.path.join(self.d, "decoy-ran")
        os.makedirs(os.path.join(self.d, "decoy", "conductor_orca"))
        with open(os.path.join(self.d, "decoy", "conductor_orca", "launch.py"), "w") as f:
            f.write("open(%r, 'w').close()\n" % marker)  # spy: records execution only
        link = os.path.join(self.proj, ".conductor-orca", "toolkit")
        os.unlink(link)
        os.symlink(os.path.join(self.d, "decoy"), link)
        for args in (("verify",), ("verify", "--live"), ("detect", "--probe", "--profile", "personal")):
            code, out = self.cli(*args, "--target", self.proj)
            self.assertFalse(os.path.exists(marker), args)
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 1)


class ManifestAuthorityTest(Base):
    """The manifest is repository-writable data; it must not authorize deletion or ownership by itself."""

    def test_unowned_or_unhashed_entries_are_refused_everywhere(self):
        self.installed("--with-omp-rules")
        victim = os.path.join(self.proj, "user-owned.txt")
        with open(victim, "w") as f:
            f.write("keep")
        digest_ok = hashlib.sha256(b"keep").hexdigest()
        bad = [{"path": "user-owned.txt", "kind": "file", "created": False},
               {"path": "user-owned.txt", "kind": "file", "created": True, "sha256": digest_ok},
               {"path": ".git/config", "kind": "file", "created": True, "sha256": "0" * 64},
               {"path": ".omp/rules/../../user-owned.txt", "kind": "symlink", "target": "x", "created": True},
               {"path": ".conductor-orca/state/orca-ledger.jsonl", "kind": "file", "created": True, "sha256": "0" * 64},
               {"path": ".conductor-orca/manifest.json", "kind": "file", "created": True, "sha256": "0" * 64},
               {"path": "notes.txt", "kind": "dir", "created": True}]
        with open(self.manifest_path()) as f:
            good = f.read()
        for entry in bad:
            for key in ("entries", "next"):
                with self.subTest(entry=entry["path"], where=key, kind=entry["kind"]):
                    m = json.loads(good)
                    if key == "entries":
                        m["entries"].append(entry)
                    else:
                        m["status"] = "pending"
                        m["next"] = {k: m[k] for k in ("toolkit", "inputs", "options")}
                        m["next"]["entries"] = m["entries"] + [entry]
                    with open(self.manifest_path(), "w") as f:
                        json.dump(m, f)
                    for verb in ("uninstall", "install", "verify"):
                        code, out = self.cli(verb, "--target", self.proj)
                        self.assertEqual((code, out["verdict"]), (2, "refused"), (verb, out))
                    with open(victim) as f:
                        self.assertEqual(f.read(), "keep")
                    self.assertTrue(os.path.exists(os.path.join(self.proj, ".git", "config")))
        with open(self.manifest_path(), "w") as f:
            f.write(good)
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 0)
        self.assertEqual(self.cli("uninstall", "--target", self.proj)[0], 0)
        with open(victim) as f:
            self.assertEqual(f.read(), "keep")

    def test_tampered_manifest_cannot_escape_target(self):
        self.installed()
        self.edit_manifest(lambda m: m["entries"].append(
            {"path": "../evil", "kind": "file", "sha256": "0" * 64, "created": True}))
        for verb in ("install", "uninstall", "verify"):
            with self.subTest(verb=verb):
                code, out = self.cli(verb, "--target", self.proj)
                self.assertEqual((code, out["verdict"]), (2, "refused"), out)


class InterruptionTest(Base):
    def failing_materialize(self, nth):
        real, calls = install._materialize, []

        def spy(target, ent):
            calls.append(ent["path"])
            if len(calls) == nth:
                raise OSError("injected failure")
            return real(target, ent)
        return mock.patch.object(install, "_materialize", spy)

    def test_interrupted_install_is_completed_by_rerun(self):
        self.cli("install", "--target", self.proj, "--with-omp-rules")
        path = os.path.join(self.proj, ".conductor-orca", "manifest.json")
        with open(path) as f:
            manifest = json.load(f)
        manifest["status"] = "pending"
        with open(path, "w") as f:
            json.dump(manifest, f)
        os.unlink(os.path.join(self.proj, ".conductor-orca", "bin", "pick"))
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 1)
        self.assertEqual(self.cli("install", "--target", self.proj)[1]["verdict"], "installed")
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 0)

    def test_interrupted_update_keeps_old_state_working_and_rerun_finishes(self):
        self.installed()
        other = os.path.join(self.d, "omp-other.yml")
        shutil.copy(os.path.join(FIX, "omp.yml"), other)
        args = ("install", "--target", self.proj, "--with-omp-rules", "--omp-config", other)
        with self.failing_materialize(2):
            code, out = self.inproc(*args)
        self.assertEqual((code, out["verdict"]), (5, "interrupted"), out)
        r = self.gate("policy-check", "--json", OMP_CONFIG=None)
        self.assertEqual((r.returncode, json.loads(r.stdout)["verdict"]), (0, "pass"), r.stdout + r.stderr)
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 1)  # pending is reported, not hidden
        code, out = self.cli(*args)
        self.assertEqual((code, out["verdict"]), (0, "installed"), out)
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 0)
        with open(self.manifest_path()) as f:
            self.assertEqual(json.load(f)["inputs"]["omp_config"], other)

    def test_interrupted_first_install_is_not_runnable_then_completes(self):
        with self.failing_materialize(5):
            code, out = self.inproc("install", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((code, out["verdict"]), (5, "interrupted"), out)
        r = self.gate("policy-check", "--json", POLICY_DIR=None)
        self.assertNotEqual(r.returncode, 0)  # refuses instead of guessing half-installed inputs
        code, out = self.cli("install", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((code, out["verdict"]), (0, "installed"), out)
        self.assertEqual(self.cli("verify", "--target", self.proj)[0], 0)

    def test_rollback_after_interruption_removes_only_what_was_created(self):
        with self.failing_materialize(5):
            self.inproc("install", "--target", self.proj, "--with-omp-rules")
        with open(os.path.join(self.proj, "notes.txt"), "a") as f:
            f.write("!")
        code, out = self.cli("uninstall", "--target", self.proj)
        self.assertEqual((code, out["verdict"]), (0, "uninstalled"), out)
        self.assertEqual(set(tree(self.proj)), {"notes.txt"})


class ClaimsTest(Base):
    def test_verify_separates_fixture_gate_logic_from_real_routing_dependencies(self):
        self.installed()
        code, out = self.cli("verify", "--target", self.proj, CONDUCTOR=os.path.join(self.d, "missing.py"))
        self.assertEqual((code, out["verdict"]), (0, "pass"))
        self.assertFalse(out["routing"]["ready"])
        self.assertTrue(all(c["name"].startswith(("fixture:", "manifest", "entries", "toolkit")) for c in out["checks"]))
        code, out = self.cli("verify", "--target", self.proj, "--require-routing", CONDUCTOR=os.path.join(self.d, "missing.py"))
        self.assertEqual((code, out["verdict"]), (1, "fail"))
        failed = {c["name"] for c in out["checks"] if not c["ok"]}
        self.assertEqual(failed, {"routing:conductor.py", "routing:orca", "routing:omp"})

    def test_installed_routing_task_with_declared_dependencies(self):
        self.installed()
        code, out = self.cli("verify", "--target", self.proj, "--require-routing", "--profile", "personal", **FAKE_DEPS)
        self.assertEqual((code, out["verdict"]), (0, "pass"), out)
        self.assertTrue(out["routing"]["ready"])
        self.assertIn("routing:installed-pick", {c["name"] for c in out["checks"]})
        r = self.gate("pick", "personal", "implement", "--json", **FAKE_DEPS)
        self.assertEqual(json.loads(r.stdout)["selector"], "anthropic/claude-sonnet-5-5:high", r.stderr)

    def test_detect_levels_follow_evidence_and_require_gates_exit(self):
        code, out = self.cli("detect", "--target", self.proj)
        self.assertEqual(code, 0)
        self.assertEqual(out["components"]["toolkit"]["level"], "available")
        self.assertEqual(out["components"]["policy"]["level"], "configured")
        self.assertEqual(out["components"]["orca"]["level"], "absent")  # not on this PATH
        self.assertEqual(out["components"]["routing"]["level"], "absent")
        self.installed()
        code, out = self.cli("detect", "--target", self.proj, "--require", "toolkit:usable")
        self.assertEqual((code, out["components"]["toolkit"]["level"]), (0, "usable"))
        code, out = self.cli("detect", "--target", self.proj, "--require", "orca:proven")
        self.assertEqual((code, out["requirements_unmet"]), (1, ["orca:proven: have absent"]))

    def run_detect(self, responses, dispatch, **flags):
        """detect with every external command and HTTP response mocked; nothing real is contacted."""
        if not os.path.exists(self.manifest_path()):
            self.installed()

        real_run = install._run

        def fake_run(cmd, cwd=None, env=None, timeout=20):
            if cmd[0] == "git":
                return real_run(cmd, cwd=cwd, env=env, timeout=timeout)
            key = " ".join(cmd[:3])
            for prefix, reply in responses.items():
                if key.startswith(prefix):
                    return reply
            return 1, "unmocked: " + key
        gets = {"/healthz": (200, "ok"), "/v1/projects": (200, json.dumps({"data": [{"name": "conductor-personal"}]}))}
        args = ["detect", "--target", self.proj, "--probe", "--profile", "personal"]
        if dispatch:
            args += ["--dispatch", "ctx_x"]
        with mock.patch.object(install, "_run", fake_run), mock.patch.object(install, "smoke", lambda d: []), \
                mock.patch.object(install, "_port_open", lambda p: True), \
                mock.patch.object(install, "_get", lambda url: gets[url.replace(install.PHOENIX, "")]), \
                mock.patch.object(install.shutil, "which", lambda n: "/mock/" + os.path.basename(n)):
            code, out = self.inproc(*args)
        return out["components"]

    def responses(self, state="succeeded", worktree=None, agent="omp"):
        wt = worktree or self.proj
        worker = {"result": {"worker": {"worktreeId": "repo::" + wt, "state": state,
                                        "startOptions": {"launch": {"effective": {"agent": agent}}}}}}
        status = {"ok": True, "result": {"runtime": {"reachable": True}}}
        return {"orca --version": (0, "1.0"), "omp --version": (0, "1.0"),
                "orca status --json": (0, json.dumps(status)),
                "orca worktree current": (0, json.dumps({"ok": True})),
                "orca orchestration worker-list": (0, json.dumps({"ok": True, "result": {"workers": []}})),
                "orca orchestration worker-show": (0, json.dumps(dict(worker, ok=True))),
                "omp ttsr list": (0, "[]"),
                "docker compose -f": (0, "a\nb\n")}

    def test_dispatch_for_another_worktree_or_a_failed_run_does_not_prove_orca(self):
        for label, kw in (("other worktree", {"worktree": os.path.join(self.d, "elsewhere")}), ("failed", {"state": "failed"})):
            with self.subTest(label):
                comps = self.run_detect(self.responses(**kw), dispatch=True)
                self.assertEqual(comps["orca"]["level"], "usable")

    def test_matching_succeeded_dispatch_proves_orca_but_nothing_proves_omp_or_phoenix(self):
        comps = self.run_detect(self.responses(), dispatch=True)
        self.assertEqual(comps["orca"]["level"], "proven")
        self.assertEqual(comps["omp_adapter"]["level"], "usable")
        self.assertEqual(comps["phoenix"]["level"], "usable")
        listed = [c for c in comps["phoenix"]["checks"] if c["check"] == "project_listed"][0]
        self.assertTrue(listed["info"] and listed["level"] == "usable")


class DefaultEnvironmentSideEffectsTest(Base):
    """Run in the default environment: no PYTHONDONTWRITEBYTECODE, no env tweaks, on a copy of the toolkit."""

    def setUp(self):
        super().setUp()
        self.tk = os.path.join(self.d, "toolkit")
        shutil.copytree(ROOT, self.tk, ignore=shutil.ignore_patterns("__pycache__", ".git"))
        sh(["git", "init", "-q"], self.tk)
        sh(["git", "add", "-A"], self.tk)  # disposable copy, never the shared worktree
        sh(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"], self.tk)

    def snapshot(self):
        return (tree(self.tk, skip=()), digest(os.path.join(self.tk, ".git", "index")), tree(self.proj, skip=()),
                tree(self.home))

    def test_plan_leaves_toolkit_target_and_home_unchanged(self):
        # a stat-dirty tracked file makes plain `git status` rewrite .git/index; the installer must not
        os.utime(os.path.join(self.tk, "AGENTS.md"), (1, 1))
        before = self.snapshot()
        code, out = self.cli("plan", "--target", self.proj, "--with-omp-rules", toolkit=self.tk)
        self.assertEqual((code, out["verdict"]), (0, "planned"))
        after = self.snapshot()
        self.assertEqual(after, before)
        self.assertEqual([p for p in after[0] if "__pycache__" in p or p.endswith(".pyc")], [])

    def test_install_verify_detect_never_write_bytecode_into_the_toolkit(self):
        self.assertEqual(self.cli("install", "--target", self.proj, toolkit=self.tk)[0], 0)
        self.assertEqual(self.cli("verify", "--target", self.proj, "--live", toolkit=self.tk)[0], 0)
        self.assertEqual(self.cli("detect", "--target", self.proj, "--probe", "--profile", "personal", toolkit=self.tk)[0], 0)
        r = self.gate("policy-check", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        found = [os.path.join(b, f) for b, _, fs in os.walk(self.tk) for f in fs if f.endswith(".pyc")]
        self.assertEqual(found, [])
        self.assertEqual(os.listdir(self.home), [])


if __name__ == "__main__":
    unittest.main()
