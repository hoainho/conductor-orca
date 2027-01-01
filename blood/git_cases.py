"""Differential CLI and library checks for ordered report findings in a disposable repository."""
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "blood")]
from differential import load


def lexer(reference, candidate):
    randomizer = random.Random(502)
    lines = ["diff --git a/tests/test_a.py b/tests/test_a.py", "diff --git a/spec/b.py b/spec/b.py",
             "diff --git a/plain b/plain", "diff --git a/tests/b c b/tests/b c", "rename from tests/test_a.py",
             "rename to foo", "rename to spec/bar", "deleted file mode 100644", "+++ b/a", "--- a/a", "@@",
             "+/*", " assert a", "+*/ assert 1", "+*/ it.skip(", "-assert 1", "-# assert x", "+assert x",
             "+it.only()", "+@pytest.mark.skip", "+/* test.skip() */", "+test.skip() /*", "+/*foo*/",
             "+// it.only(", "+#[ignore]", "-test()", "+assert漢", " */", "+# comment", "Binary files", ""]
    for i in range(2000):
        patch = lines[0] + "\n" + "\n".join(randomizer.choices(lines, k=i%90))
        expected = reference.quality_flags(patch)
        actual = candidate.quality_flags(patch)
        assert actual == expected, (patch, expected, actual)
    print("matched 2000 seeded patches")


def exercise(candidate, standalone=None):
    with tempfile.TemporaryDirectory(prefix="report parity ") as directory:
        home = Path(directory).resolve()
        wt = home / "repo"
        wt.mkdir()
        env = dict(HOME=str(home), TMPDIR=str(home), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                   PATH="/usr/bin:/bin", GIT_ALLOW_PROTOCOL="file", GIT_OPTIONAL_LOCKS="0", LC_ALL="C",
                   GIT_TERMINAL_PROMPT="0", PYTHONUTF8="1", COLUMNS="160")
        def call(*args, check=True):
            return subprocess.run(args, cwd=home, env=env, capture_output=True, check=check,
                                  stdin=subprocess.DEVNULL, timeout=15)
        def git(*args):
            return call("git", "-C", wt, *args).stdout
        git("init", "-q", "-b", "main")
        tests = wt / "tests"
        tests.mkdir()
        files = {"test_alpha.py": "assert True\nassert 2\n", "test_β.py": "assert 3\n",
                 "test space.py": "assert 4\n", "test_move.py": "assert 56\n",
                 "test_whole.py": "assert 5\n", "test_\npath.py": "assert 6\n"}
        for name, body in files.items():
            (tests / name).write_text(body)
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
        shutil.copyfile(ROOT / "tests/fixtures/task-spec.yaml", home / "spec.yaml")
        report = json.loads((ROOT / "tests/fixtures/worker-report.json").read_text())
        (home / "worker.json").write_text(json.dumps(report))
        (home / "bad.json").write_text("{")
        (home / "bad-schema.json").write_text("{}")
        (home / "version.yaml").write_text("schema_version: 2\n")

        def compare(label, *options, report="worker.json", spec="spec.yaml", code=2):
            index = wt / ".git/index"
            before = hashlib.sha256(index.read_bytes()).digest()
            runs = [call(sys.executable, "-I", "-B", ROOT / "bin/report-check", report, spec, *options, check=False)]
            if standalone is None:
                runs.append(call(sys.executable,"-I","-B",candidate / "bin/report-check",report,spec,*options,check=False))
                runs.append(call(candidate / "native-bin/report-check", report, spec, *options, check=False))
                runs.append(call(candidate / "bin/report-check", report, spec, *options, check=False))
            else:
                runs.append(standalone(home,env,["report-check",report,spec,*options]))
            for r in runs:
                assert (r.stdout, r.stderr) == (runs[0].stdout, runs[0].stderr), (label, runs)
                assert r.returncode == code, (label, r.returncode, r.stderr, r.stdout)
            assert before == hashlib.sha256(index.read_bytes()).digest()
            print(label, code)
            if runs[0].stdout.startswith(b"{"):
                return json.loads(runs[0].stdout)

        args = ["--worktree", wt, "--base", "HEAD"]
        compare("clean", *args, code=0)
        compare("missing base", *args[:2])
        compare("unknown revision", *args[:3], "bad-revision")
        compare("missing worktree", "--worktree", "absent", "--base=HEAD")
        compare("missing file", report="absent", code=3)
        compare("malformed report", report="bad.json", code=3)
        compare("schema precedence", *args, report="bad-schema.json", spec="version.yaml")
        compare("abbreviated flags", "--work", wt, "--ba", "HEAD", code=0)
        compare("unknown option", "--other")
        compare("missing option value", "--base")
        git("mv", "tests/test_move.py", "moved.py")
        (tests / "test_alpha.py").write_text("assert True\n@pytest.mark.skip\n")
        (tests / "test_β.py").unlink()
        (tests / "test space.py").write_text("assert 4\nit.only()\n")
        (tests / "test_\npath.py").write_text("assert 6\n# extra\n")
        # A same-file comment adds no live assertion.
        (tests / "test_whole.py").write_text("/* assert XX */\nassert 5\n")
        (tests / "test_new.py").write_text("it.skip()\n")
        (tests / "test_raw.py").write_bytes(b"\0it.skip()")
        (wt / "extra").write_text("new\n")
        mixed = compare("tracked and untracked", *args)
        kinds = [row["kind"] for row in mixed["quality_flags"]]
        print("ordered findings", kinds)
        assert kinds[0] == "test_moved_out_of_tests" and kinds[-1] == "skip_or_only_added"
        assert "test_file_deleted" in kinds and "assertions_removed" in kinds
        assert mixed["quality_flags"][-1]["path"] == "tests/test_new.py"
        git("add", ".")
        compare("staged", *args)
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "changes")
        compare("committed", *args[:3], "HEAD^")
        # Preserve assertion-like text inside a complete block on the replacement
        # line. Patch additions balance removals, but live assertions decrease.
        (tests / "test_whole.py").write_text("v = 1 /* assert 5 */\n")
        full = compare("whole-file fallback", *args)
        assert any(f.get("how") == "whole-file count" for f in full["quality_flags"]), full
        print("matched 14 CLI cases and index contents")


if __name__ == "__main__":
    tree = Path(sys.argv[1]).resolve()
    lexer(load("reference", ROOT).report, load("candidate", tree).report)
    exercise(tree)
