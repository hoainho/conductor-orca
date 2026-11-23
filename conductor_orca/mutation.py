"""mutation-check: mutation testing restricted to the source files (and lines) a change touched.

JS/TS -> StrykerJS (npx, pinned, command test runner, run in the worktree with a throwaway config outside the repo).
Python -> mutmut (temp venv, pinned, run in a scratch COPY because mutmut rewrites sources while it works).
Other stacks -> "unsupported". Never installs globally, never edits the repo's package files.
Exit: 0 pass (or nothing to mutate), 2 score below --min-score, 3 unsupported / tooling error / time-box hit.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

STRYKER_PACKAGE = "@stryker-mutator/core@9.6.1"
MUTMUT_PIN = "mutmut==2.5.1"
JS_EXT = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
PY_EXT = (".py",)
TEST_PATTERNS = [r"(^|/)(tests?|__tests__|spec|specs|e2e|fixtures?|__mocks__)/", r"\.(test|spec)\.[cm]?[jt]sx?$",
                 r"-test\.[cm]?[jt]sx?$", r"(^|/)test_[^/]*\.py$", r"_test\.py$", r"(^|/)conftest\.py$", r"\.d\.ts$",
                 r"\.config\.[cm]?[jt]s$", r"(^|/)(node_modules|dist|build|vendor|coverage|\.venv|venv)/", r"(^|/)setup\.py$"]
EXIT_PASS, EXIT_LOW, EXIT_UNSUPPORTED = 0, 2, 3


class ToolError(Exception):
    pass


def git(worktree, *args, check=True):
    result = subprocess.run(["git", "-C", worktree] + list(args), capture_output=True, text=True)
    if check and result.returncode:
        raise ToolError("git %s failed: %s" % (" ".join(args[:2]), result.stderr.strip()[:300]))
    return result.stdout


def is_test_or_generated(path):
    return any(re.search(p, path) for p in TEST_PATTERNS)


def changed_files(worktree, base):
    """Added/modified/renamed/copied files vs base (committed + staged + unstaged) plus untracked, repo-relative."""
    tracked = git(worktree, "diff", "--name-only", "--diff-filter=ACMR", base).splitlines()
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted(set(tracked) | set(untracked))


def changed_ranges(worktree, base, path):
    """[(start, end)] of added/changed lines vs base, or None for an untracked file (= whole file)."""
    tracked = git(worktree, "ls-files", "--", path).strip()
    if not tracked:
        return None
    diff = git(worktree, "diff", "-U0", base, "--", path)
    out = []
    for match in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.M):
        start, count = int(match.group(1)), int(match.group(2) if match.group(2) is not None else 1)
        if count:
            out.append((start, start + count - 1))
    return out


def classify(files):
    js = [f for f in files if f.endswith(JS_EXT) and not is_test_or_generated(f)]
    py = [f for f in files if f.endswith(PY_EXT) and not is_test_or_generated(f)]
    other = [f for f in files if not f.endswith(JS_EXT + PY_EXT) and not is_test_or_generated(f)
             and re.search(r"\.(go|rs|java|kt|rb|php|cs|swift|c|cc|cpp|h|hpp|scala)$", f)]
    return js, py, other


def run_boxed(cmd, cwd, timeout, env=None):
    """Run in its own process group; kill the whole group on timeout. (rc, stdout, stderr, timed_out)."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)
    try:
        out, err = proc.communicate(timeout=max(timeout, 1))
        return proc.returncode, out, err, False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        out, err = proc.communicate()
        return -9, out or "", err or "", True


def score_of(killed, survived):
    total = killed + survived
    return None if not total else round(killed / total, 4)


# ---- StrykerJS ------------------------------------------------------------------------------------------------

def parse_stryker(report, root):
    killed = survived = no_cov = timeouts = ignored = 0
    survivors = []
    for path, data in (report.get("files") or {}).items():
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root)) if os.path.isabs(path) else path
        for mutant in data.get("mutants") or []:
            status = mutant.get("status")
            line = ((mutant.get("location") or {}).get("start") or {}).get("line")
            if status in ("Killed", "Timeout"):
                killed += 1
                timeouts += status == "Timeout"
            elif status in ("Survived", "NoCoverage"):
                survived += 1
                no_cov += status == "NoCoverage"
                survivors.append({"file": rel, "line": line, "mutator": mutant.get("mutatorName"),
                                  "replacement": (mutant.get("replacement") or "")[:80], "status": status})
            else:
                ignored += 1
    return {"killed": killed, "survived": survived, "no_coverage": no_cov, "timeout_killed": timeouts,
            "ignored": ignored, "survived_mutants": sorted(survivors, key=lambda m: (m["file"], m["line"] or 0))}


def mutate_patterns(worktree, base, files, whole):
    patterns = []
    for path in files:
        ranges = None if whole else changed_ranges(worktree, base, path)
        if not ranges:
            patterns.append(path)
        else:
            patterns += ["%s:%d-%d" % (path, a, b) for a, b in ranges]
    return patterns


def run_stryker(worktree, base, files, timeout, test_command, whole, npx="npx"):
    if not os.path.isfile(os.path.join(worktree, "package.json")):
        raise ToolError("no package.json: cannot run the JS test command")
    with open(os.path.join(worktree, "package.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    needs_modules = bool(manifest.get("dependencies") or manifest.get("devDependencies"))
    if needs_modules and not os.path.isdir(os.path.join(worktree, "node_modules")):
        raise ToolError("node_modules missing: install the repo's own dependencies first (npm ci); mutation-check never installs them")
    if test_command is None:
        scripts = manifest.get("scripts") or {}
        if not scripts.get("test"):
            raise ToolError("package.json has no test script and --test-command was not given")
        test_command = "npm test --silent"
    scratch = tempfile.mkdtemp(prefix="mutation-check-")
    report_path = os.path.join(scratch, "mutation.json")
    config = {"testRunner": "command", "commandRunner": {"command": test_command}, "mutate": mutate_patterns(worktree, base, files, whole),
              "reporters": ["json"], "jsonReporter": {"fileName": report_path}, "coverageAnalysis": "off", "concurrency": 2,
              "timeoutMS": 15000, "timeoutFactor": 2, "cleanTempDir": True, "disableTypeChecks": True,
              "tempDirName": ".stryker-tmp-mc", "checkers": [], "plugins": []}
    config_path = os.path.join(scratch, "stryker.conf.json")
    with open(config_path, "w", encoding="utf-8") as handle:
        json.dump(config, handle)
    leftovers = [os.path.join(worktree, name) for name in (".stryker-tmp-mc", "reports")]
    existing = {p: os.path.exists(p) for p in leftovers}
    started = time.time()
    try:
        env = dict(os.environ, npm_config_update_notifier="false", CI="1")
        code, out, err, timed_out = run_boxed([npx, "--yes", "-p", STRYKER_PACKAGE, "stryker", "run", config_path], worktree, timeout, env)
        elapsed = round(time.time() - started, 1)
        if timed_out:
            raise ToolError("time-box of %ds reached (partial run discarded)" % timeout)
        if not os.path.isfile(report_path):
            errors = [l for l in (out + err).splitlines() if "ERROR" in l or "Error:" in l]
            raise ToolError("stryker produced no report (exit %s): %s" % (code, re.sub(r"\x1b\[[0-9;]*m", "", " | ".join(errors[:4]) or (err or out).strip()[-300:])))
        with open(report_path, encoding="utf-8") as handle:
            parsed = parse_stryker(json.load(handle), worktree)
    finally:
        for path, was_there in existing.items():
            if not was_there and os.path.exists(path):
                shutil.rmtree(path, ignore_errors=True)
        shutil.rmtree(scratch, ignore_errors=True)
    parsed.update({"tool": "stryker " + STRYKER_PACKAGE.split("@")[-1], "duration_s": elapsed, "test_command": test_command,
                   "mutate": config["mutate"]})
    return parsed


# ---- mutmut ---------------------------------------------------------------------------------------------------

def parse_mutmut_junit(xml_text):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    killed = survived = 0
    survivors = []
    for case in root.iter("testcase"):
        state = "killed"
        for child in case:
            if child.tag in ("failure", "skipped"):
                state = "survived" if child.tag == "failure" else "skipped"
        if state == "killed":
            killed += 1
        elif state == "survived":
            survived += 1
            survivors.append({"file": case.get("file") or case.get("classname") or "?", "line": int(case.get("line") or 0) or None,
                              "mutator": case.get("name"), "replacement": "", "status": "Survived"})
    return {"killed": killed, "survived": survived, "no_coverage": 0, "timeout_killed": 0, "ignored": 0,
            "survived_mutants": sorted(survivors, key=lambda m: (m["file"], m["line"] or 0))}


def run_mutmut(worktree, files, timeout, test_command):
    scratch = tempfile.mkdtemp(prefix="mutation-check-py-")
    copy = os.path.join(scratch, "repo")
    started = time.time()
    try:
        shutil.copytree(worktree, copy, ignore=shutil.ignore_patterns(".git", "node_modules", ".venv", "venv", "__pycache__",
                                                                      ".mutmut-cache", ".stryker-tmp*"))
        venv = os.path.join(scratch, "venv")
        code, out, err, _ = run_boxed([sys.executable, "-m", "venv", "--system-site-packages", venv], scratch, 120)
        if code:
            raise ToolError("cannot create temp venv: %s" % (err or out).strip()[-300:])
        py = os.path.join(venv, "bin", "python")
        code, out, err, _ = run_boxed([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", MUTMUT_PIN], scratch, 180)
        if code:
            raise ToolError("cannot install %s into the temp venv: %s" % (MUTMUT_PIN, (err or out).strip()[-300:]))
        if test_command is None:
            has_pytest = os.path.exists(os.path.join(copy, "pytest.ini")) or os.path.exists(os.path.join(copy, "conftest.py"))
            has_pytest = has_pytest or "pytest" in (open(os.path.join(copy, "pyproject.toml")).read() if os.path.exists(os.path.join(copy, "pyproject.toml")) else "")
            test_command = "%s -m pytest -x -q" % py if has_pytest else "%s -m unittest discover -s tests -t ." % py
        deadline = started + timeout
        for path in files:
            remaining = deadline - time.time()
            if remaining <= 5:
                raise ToolError("time-box of %ds reached before all files were mutated" % timeout)
            code, out, err, timed_out = run_boxed([py, "-m", "mutmut", "run", "--paths-to-mutate", path, "--runner", test_command,
                                                    "--no-progress"], copy, remaining)
            if timed_out:
                raise ToolError("time-box of %ds reached while mutating %s (partial run discarded)" % (timeout, path))
            if code not in (0, 2, 4, 8, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30):  # mutmut ORs 1/2/4/8/16 flags
                if "Traceback" in err or "Error" in err:
                    raise ToolError("mutmut failed on %s: %s" % (path, err.strip()[-300:]))
        code, xml_text, err, _ = run_boxed([py, "-m", "mutmut", "junitxml"], copy, 60)
        if code:
            raise ToolError("mutmut junitxml failed: %s" % err.strip()[-300:])
        parsed = parse_mutmut_junit(xml_text)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    parsed.update({"tool": "mutmut " + MUTMUT_PIN.split("==")[1], "duration_s": round(time.time() - started, 1),
                   "test_command": test_command, "mutate": files})
    return parsed


# ---- orchestration --------------------------------------------------------------------------------------------

def check(worktree, base, files=None, min_score=0.6, timeout=600, test_command=None, whole_files=False, npx="npx"):
    result = {"schema_version": 1, "worktree": worktree, "base": base, "min_score": min_score, "status": None, "stack": None,
              "score": None, "killed": 0, "survived": 0, "survived_mutants": [], "files": []}
    try:
        git(worktree, "rev-parse", "--verify", base + "^{commit}")
        candidates = [f for f in (files or changed_files(worktree, base))]
        js, py, other = classify(candidates)
        result["files"] = js + py
        if not js and not py:
            if other:
                result.update(status="unsupported", reason="no mutation tool for: " + ", ".join(sorted(os.path.splitext(f)[1] for f in other)),
                              exit=EXIT_UNSUPPORTED)
            else:
                result.update(status="skipped", reason="no changed source files (tests, docs and config are not mutated)", exit=EXIT_PASS)
            return result
        parts = []
        if js:
            result["stack"] = "javascript"
            parts.append(run_stryker(worktree, base, js, timeout, test_command, whole_files, npx))
        if py:
            result["stack"] = "python" if not js else "javascript+python"
            parts.append(run_mutmut(worktree, py, timeout, test_command))
        for key in ("killed", "survived", "no_coverage", "timeout_killed", "ignored"):
            result[key] = sum(p[key] for p in parts)
        result["survived_mutants"] = [m for p in parts for m in p["survived_mutants"]]
        result["tools"] = [{k: p[k] for k in ("tool", "duration_s", "test_command", "mutate")} for p in parts]
        result["score"] = score_of(result["killed"], result["survived"])
        if result["score"] is None:
            result.update(status="skipped", reason="no mutants generated in the changed code", exit=EXIT_PASS)
        elif result["score"] >= min_score:
            result.update(status="pass", exit=EXIT_PASS)
        else:
            result.update(status="below_threshold", exit=EXIT_LOW)
    except ToolError as exc:
        result.update(status="error", reason=str(exc), exit=EXIT_UNSUPPORTED)
    except OSError as exc:
        result.update(status="error", reason=str(exc), exit=EXIT_UNSUPPORTED)
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="mutation-check", description="Mutation testing on the source files a change touched.")
    parser.add_argument("worktree")
    parser.add_argument("--base", required=True, help="git revision the change is measured against")
    parser.add_argument("--files", nargs="*", help="repo-relative source files (default: changed files vs --base)")
    parser.add_argument("--min-score", type=float, default=0.6)
    parser.add_argument("--timeout", type=int, default=600, help="time-box in seconds (default 600)")
    parser.add_argument("--test-command", help="override the test command (default: npm test / pytest / unittest)")
    parser.add_argument("--whole-files", action="store_true", help="mutate whole files instead of only changed lines (JS)")
    args = parser.parse_args(argv)
    result = check(os.path.abspath(args.worktree), args.base, args.files, args.min_score, args.timeout, args.test_command, args.whole_files)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return result["exit"]


if __name__ == "__main__":
    sys.exit(main())
