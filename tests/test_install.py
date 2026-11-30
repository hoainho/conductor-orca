import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.d = os.path.realpath(tempfile.mkdtemp())
        self.home = os.path.join(self.d, "home")
        self.proj = os.path.join(self.d, "proj")
        os.makedirs(self.home)
        os.makedirs(self.proj)
        subprocess.run(["git", "init", "-q", self.proj], check=True)
        with open(os.path.join(self.proj, "notes.txt"), "w") as f:
            f.write("mine")

    def run_cli(self, *args, **extra):
        env = {"PATH": os.environ["PATH"], "HOME": self.home, "POLICY_DIR": os.path.join(FIX, "policy"),
               "OMP_CONFIG": os.path.join(FIX, "omp.yml"), "PYTHONDONTWRITEBYTECODE": "1"}
        env.update(extra)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "conductor-install")] + list(args),
                           env=env, capture_output=True, text=True)
        return r.returncode, json.loads(r.stdout)

    def tree(self):
        out = set()
        for base, dirs, files in os.walk(self.proj):
            dirs[:] = [x for x in dirs if x != ".git"]
            out.update(os.path.relpath(os.path.join(base, n), self.proj) for n in dirs + files)
        return out

    def test_plan_writes_nothing_install_is_idempotent_and_verifies(self):
        before = self.tree()
        rc, plan = self.run_cli("plan", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((rc, plan["verdict"]), (0, "planned"))
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.run_cli("install", "--target", self.proj, "--with-omp-rules")[1]["verdict"], "installed")
        rc, again = self.run_cli("install", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((rc, again["verdict"]), (0, "unchanged"))
        self.assertEqual(self.run_cli("install", "--target", self.proj)[1]["verdict"], "unchanged")  # options are additive
        rc, ver = self.run_cli("verify", "--target", self.proj)
        self.assertEqual((rc, ver["verdict"]), (0, "pass"), ver)
        self.assertEqual(os.listdir(self.home), [])

    def test_conflict_refuses_everything_and_preserves_user_files(self):
        os.makedirs(os.path.join(self.proj, ".omp", "rules"))
        mine = os.path.join(self.proj, ".omp", "rules", "test-guard.md")
        with open(mine, "w") as f:
            f.write("MINE")
        before = self.tree()
        rc, out = self.run_cli("install", "--target", self.proj, "--with-omp-rules")
        self.assertEqual((rc, out["verdict"]), (2, "refused"))
        self.assertIn("test-guard.md", out["error"])
        self.assertEqual(self.tree(), before)
        with open(mine) as f:
            self.assertEqual(f.read(), "MINE")

    def test_unsafe_targets_are_refused(self):
        plain = os.path.join(self.d, "plain")
        os.makedirs(plain)
        for target in ("/", self.home, os.path.join(self.proj, ".git"), ROOT, plain, os.path.join(self.d, "absent")):
            with self.subTest(target=target):
                rc, out = self.run_cli("install", "--target", target)
                self.assertEqual((rc, out["verdict"]), (2, "refused"), out)
        self.assertEqual(os.listdir(plain), [])

    def test_missing_input_is_exit_3_and_writes_nothing(self):
        before = self.tree()
        rc, out = self.run_cli("install", "--target", self.proj, POLICY_DIR=os.path.join(self.d, "nope"))
        self.assertEqual((rc, out["verdict"]), (3, "missing_prerequisite"))
        self.assertEqual(self.tree(), before)

    def test_uninstall_removes_only_unmodified_entries(self):
        self.run_cli("install", "--target", self.proj, "--with-omp-rules")
        wrapper = os.path.join(self.proj, ".conductor-orca", "bin", "pick")
        with open(wrapper, "a") as f:
            f.write("# user edit\n")
        rc, ver = self.run_cli("verify", "--target", self.proj)
        self.assertEqual((rc, ver["verdict"]), (1, "fail"))
        rc, out = self.run_cli("uninstall", "--target", self.proj)
        self.assertEqual((rc, out["verdict"]), (4, "partial"))
        self.assertTrue(os.path.exists(wrapper))
        os.unlink(wrapper)
        self.assertEqual(self.run_cli("uninstall", "--target", self.proj)[0], 0)
        self.assertEqual(self.tree(), {"notes.txt"})

    def test_tampered_manifest_cannot_escape_target(self):
        self.run_cli("install", "--target", self.proj)
        path = os.path.join(self.proj, ".conductor-orca", "manifest.json")
        with open(path) as f:
            manifest = json.load(f)
        manifest["entries"].append({"path": "../evil", "kind": "file", "sha256": "0" * 64})
        with open(path, "w") as f:
            json.dump(manifest, f)
        for verb in ("install", "uninstall", "verify"):
            with self.subTest(verb=verb):
                rc, out = self.run_cli(verb, "--target", self.proj)
                self.assertEqual((rc, out["verdict"]), (2, "refused"), out)

    def test_interrupted_install_is_completed_by_rerun(self):
        self.run_cli("install", "--target", self.proj, "--with-omp-rules")
        path = os.path.join(self.proj, ".conductor-orca", "manifest.json")
        with open(path) as f:
            manifest = json.load(f)
        manifest["status"] = "pending"
        with open(path, "w") as f:
            json.dump(manifest, f)
        os.unlink(os.path.join(self.proj, ".conductor-orca", "bin", "pick"))
        self.assertEqual(self.run_cli("verify", "--target", self.proj)[0], 1)
        self.assertEqual(self.run_cli("install", "--target", self.proj)[1]["verdict"], "installed")
        self.assertEqual(self.run_cli("verify", "--target", self.proj)[0], 0)

    def test_detect_levels_follow_evidence_and_require_gates_exit(self):
        rc, out = self.run_cli("detect", "--target", self.proj)
        self.assertEqual(rc, 0)
        self.assertEqual(out["components"]["toolkit"]["level"], "available")
        self.assertEqual(out["components"]["policy"]["level"], "configured")
        self.assertEqual(out["components"]["orca"]["level"], "available")  # CLI present, never probed
        self.run_cli("install", "--target", self.proj)
        rc, out = self.run_cli("detect", "--target", self.proj, "--require", "toolkit:usable")
        self.assertEqual((rc, out["components"]["toolkit"]["level"]), (0, "usable"))
        rc, out = self.run_cli("detect", "--target", self.proj, "--require", "orca:proven")
        self.assertEqual(rc, 1)
        self.assertEqual(out["requirements_unmet"], ["orca:proven: have available"])


if __name__ == "__main__":
    unittest.main()
