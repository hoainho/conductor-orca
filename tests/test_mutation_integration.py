"""Real npm/Stryker regression; requires Node >=20 and npm registry access."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which("npm") and shutil.which("node"), "Node and npm required")
class TypeScriptIntegration(unittest.TestCase):
    def test_typescript_vitest_score_without_changing_target(self):
        with tempfile.TemporaryDirectory(prefix="mutation-ts-fixture-") as directory:
            repo = Path(directory)
            env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            env.pop("CI", None)
            env.pop("GITHUB_ACTIONS", None)

            def run(*args, timeout=120):
                return subprocess.run(args, cwd=repo, env=env, text=True, capture_output=True, timeout=timeout)

            def setup(*args):
                result = run(*args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout.strip()

            setup("git", "init", "-q")
            setup("git", "-c", "user.name=hoainho", "-c", "user.email=nhoxtvt@gmail.com",
                  "commit", "-q", "--allow-empty", "-m", "fixture base")
            base = setup("git", "rev-parse", "HEAD")
            (repo / ".gitignore").write_text("node_modules/\n")
            (repo / "package.json").write_text(json.dumps({
                "name": "mutation-ts-fixture", "private": True, "type": "module",
                "scripts": {
                    "pretest": "node -e \"if (process.env.CI || process.env.GITHUB_ACTIONS) process.exit(1)\"",
                    "test": "vitest run --maxWorkers=1 --no-file-parallelism",
                },
                "devDependencies": {"typescript": "5.9.3", "vitest": "3.2.4"},
            }))
            (repo / "tsconfig.json").write_text(json.dumps({
                "compilerOptions": {"target": "ES2022", "module": "ESNext", "strict": True},
            }))
            (repo / "value.ts").write_text("export const positive = (n: number): boolean => n > 0;\n")
            (repo / "value.test.ts").write_text(
                "import { expect, test } from 'vitest';\n"
                "import { execFileSync } from 'node:child_process';\n"
                "import { positive } from './value';\n"
                "test('positive', () => { expect(positive(1)).toBe(true); expect(positive(0)).toBe(false); });\n"
                "test('git revision', () => { expect(execFileSync('git', ['rev-parse', 'HEAD'], "
                "{ encoding: 'utf8' }).trim()).toBe('" + base + "'); });\n"
            )
            setup("npm", "install", "--ignore-scripts", "--no-audit", "--no-fund")
            setup("npm", "test", "--silent")
            protected = ["package.json", "package-lock.json", "value.ts", "tsconfig.json", ".git/index", ".git/HEAD", ".git/config",
                         "node_modules/typescript/package.json", "node_modules/vitest/package.json"]
            before = {name: hashlib.sha256((repo / name).read_bytes()).hexdigest() for name in protected}
            status = setup("git", "status", "--porcelain")
            cli = Path(__file__).resolve().parents[1] / "bin" / "mutation-check"
            result = run(str(cli), str(repo), "--base", base, "--min-score", "0.6", timeout=240)
            self.assertIn(result.returncode, (0, 2), result.stdout + result.stderr)
            report = json.loads(result.stdout)
            self.assertIsInstance(report["score"], (int, float), report)
            self.assertGreater(report["killed"], 0, report)
            self.assertEqual(before, {name: hashlib.sha256((repo / name).read_bytes()).hexdigest() for name in protected})
            self.assertEqual(setup("git", "status", "--porcelain"), status)
            self.assertFalse((repo / ".stryker-tmp-mc").exists())


if __name__ == "__main__":
    unittest.main()
