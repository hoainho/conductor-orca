"""mutation-check: mutation testing restricted to the source files (and lines) a change touched.

JS/TS -> StrykerJS (npx, pinned, plus the installed TypeScript version, command test runner) and Python -> mutmut (temp venv, pinned): both run entirely in a scratch
copy of the working tree (no shared objects or writable links back), so the target is only ever read. One deadline covers the whole run.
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
import xml.etree.ElementTree as ET

from .isolate import Deadline, ToolError, copy_tree

STRYKER_PACKAGE = "@stryker-mutator/core@9.6.1"
MUTMUT_PIN = "mutmut==2.5.1"
JS_EXT = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
PY_EXT = (".py",)
TEST_PATTERNS = [r"(^|/)(tests?|__tests__|spec|specs|e2e|fixtures?|__mocks__)/", r"\.(test|spec)\.[cm]?[jt]sx?$",
                 r"-test\.[cm]?[jt]sx?$", r"(^|/)test_[^/]*\.py$", r"_test\.py$", r"(^|/)conftest\.py$", r"\.d\.ts$",
                 r"\.config\.[cm]?[jt]s$", r"(^|/)(node_modules|dist|build|vendor|coverage|\.venv|venv)/", r"(^|/)setup\.py$"]
EXIT_PASS, EXIT_LOW, EXIT_UNSUPPORTED = 0, 2, 3


def git(worktree, *args, deadline=None, check=True):
    """Read-only git (no optional locks, so the index is never rewritten) under the operation deadline."""
    timeout = deadline.remaining(60) if deadline else 60
    try:
        result = subprocess.run(["git", "--no-optional-locks", "-C", worktree] + list(args), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError("git %s timed out (time-box)" % " ".join(args[:2]))
    if check and result.returncode:
        raise ToolError("git %s failed: %s" % (" ".join(args[:2]), result.stderr.strip()[:300]))
    return result.stdout


def is_test_or_generated(path):
    return any(re.search(p, path) for p in TEST_PATTERNS)


def changed_files(worktree, base, deadline=None):
    """Added/modified/renamed/copied files vs base (committed + staged + unstaged) plus untracked, repo-relative."""
    tracked = git(worktree, "diff", "--name-only", "--diff-filter=ACMR", base, deadline=deadline).splitlines()
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard", deadline=deadline).splitlines()
    return sorted(set(tracked) | set(untracked))


def changed_ranges(worktree, base, path, deadline=None):
    """[(start, end)] of added/changed lines vs base, or None for an untracked file (= whole file)."""
    tracked = git(worktree, "ls-files", "--", path, deadline=deadline).strip()
    if not tracked:
        return None
    diff = git(worktree, "diff", "-U0", base, "--", path, deadline=deadline)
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
    """Run in its own process group; kill the whole group on timeout. (rc, stdout, stderr, timed_out). OSError -> ToolError."""
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    except OSError as exc:
        raise ToolError("cannot start %s: %s" % (cmd[0], exc))
    try:
        out, err = proc.communicate(timeout=max(timeout, 0.05))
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

COUNTED_KILLED = ("Killed", "Timeout")
COUNTED_SURVIVED = ("Survived", "NoCoverage")
EXCLUDED = ("CompileError", "Ignored")


def parse_stryker(report, root):
    """Strict: every mutant status must be known. RuntimeError/Pending/unknown mean an incomplete run -> ToolError."""
    if not isinstance(report, dict) or not isinstance(report.get("files"), dict):
        raise ToolError("stryker report has no files object")
    killed = survived = no_cov = timeouts = ignored = 0
    survivors = []
    for path, data in report["files"].items():
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root)) if os.path.isabs(path) else path
        for mutant in (data or {}).get("mutants") or []:
            status = mutant.get("status")
            line = ((mutant.get("location") or {}).get("start") or {}).get("line")
            if status in COUNTED_KILLED:
                killed += 1
                timeouts += status == "Timeout"
            elif status in COUNTED_SURVIVED:
                survived += 1
                no_cov += status == "NoCoverage"
                survivors.append({"file": rel, "line": line, "mutator": mutant.get("mutatorName"),
                                  "replacement": (mutant.get("replacement") or "")[:80], "status": status})
            elif status in EXCLUDED:
                ignored += 1
            else:
                raise ToolError("stryker reported mutant status %r in %s:%s: the run is incomplete or failed" % (status, rel, line))
    return {"killed": killed, "survived": survived, "no_coverage": no_cov, "timeout_killed": timeouts,
            "ignored": ignored, "survived_mutants": sorted(survivors, key=lambda m: (m["file"], m["line"] or 0))}


def mutate_patterns(worktree, base, files, whole, deadline=None):
    patterns = []
    for path in files:
        ranges = None if whole else changed_ranges(worktree, base, path, deadline)
        if not ranges:
            patterns.append(path)
        else:
            patterns += ["%s:%d-%d" % (path, a, b) for a, b in ranges]
    return patterns


def run_stryker(worktree, base, files, deadline, test_command, whole, npx="npx"):
    """Everything (sources, node_modules, npx cache, sandbox, report) lives in a scratch copy; the target is only read."""
    manifest_path = os.path.join(worktree, "package.json")
    if not os.path.isfile(manifest_path):
        raise ToolError("no package.json: cannot run the JS test command")
    with open(manifest_path, encoding="utf-8") as handle:
        manifest = json.load(handle)
    if not isinstance(manifest, dict):
        raise ToolError("package.json is not a JSON object")
    needs_modules = bool(manifest.get("dependencies") or manifest.get("devDependencies"))
    if needs_modules and not os.path.isdir(os.path.join(worktree, "node_modules")):
        raise ToolError("node_modules missing: install the repo's own dependencies first (npm ci); mutation-check never installs them")
    if test_command is None:
        scripts = manifest.get("scripts") or {}
        if not isinstance(scripts, dict) or not scripts.get("test"):
            raise ToolError("package.json has no test script and --test-command was not given")
        test_command = "npm test --silent"
    patterns = mutate_patterns(worktree, base, files, whole, deadline)
    scratch = tempfile.mkdtemp(prefix="mutation-check-")
    started = time.time()
    try:
        work = os.path.join(scratch, "work")
        # Independent objects/refs preserve Git HEAD for tests, including from Stryker's nested sandbox.
        # No checkout: copy_tree must preserve the actual working files, including unstaged changes/deletions.
        for args in (["clone", "--quiet", "--no-hardlinks", "--no-checkout", "--", worktree, work],
                     ["-C", work, "remote", "remove", "origin"], ["-C", work, "read-tree", "HEAD"]):
            code, out, err, timed_out = run_boxed(["git", "--no-optional-locks"] + args, scratch, deadline.remaining())
            if code or timed_out:
                raise ToolError("cannot prepare isolated git metadata: %s" %
                                ("time-box" if timed_out else (err or out).strip()[-300:]))
        copy_tree(worktree, work, deadline, include_dirs=("node_modules",) if needs_modules else ())
        packages = ["-p", STRYKER_PACKAGE]
        typescript_manifest = os.path.join(work, "node_modules", "typescript", "package.json")
        if os.path.isfile(typescript_manifest):
            with open(typescript_manifest, encoding="utf-8") as handle:
                typescript_version = json.load(handle)["version"]
            # Node's ESM resolver starts at Stryker's npx cache, not the target's node_modules.
            packages += ["-p", "typescript@" + typescript_version]
        report_path = os.path.join(scratch, "mutation.json")
        config = {"testRunner": "command", "commandRunner": {"command": test_command}, "mutate": patterns, "reporters": ["json"],
                  "jsonReporter": {"fileName": report_path}, "coverageAnalysis": "off", "concurrency": 2, "timeoutMS": 15000,
                  "timeoutFactor": 2, "cleanTempDir": True, "disableTypeChecks": True, "tempDirName": ".stryker-tmp-mc",
                  "checkers": [], "plugins": []}
        config_path = os.path.join(scratch, "stryker.conf.json")
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump(config, handle)
        env = dict(os.environ, npm_config_update_notifier="false", npm_config_cache=os.path.join(scratch, "npm-cache"),
                   HOME=os.environ.get("HOME", scratch))
        # An empty prefix prevents npm from treating the copied project's TypeScript as already provided.
        code, out, err, timed_out = run_boxed([npx, "--yes", "--prefix", scratch] + packages + ["stryker", "run", config_path], work,
                                              deadline.remaining(), env)
        if timed_out:
            raise ToolError("time-box of %ds reached (partial run discarded)" % round(deadline.seconds))
        errors = [l for l in (out + err).splitlines() if "ERROR" in l or "Error:" in l]
        summary = re.sub(r"\x1b\[[0-9;]*m", "", " | ".join(errors[:4]) or (err or out).strip()[-300:])
        if code != 0:
            raise ToolError("stryker exited %s (the run is not trusted even if a report exists): %s" % (code, summary))
        if not os.path.isfile(report_path):
            raise ToolError("stryker produced no report: %s" % summary)
        with open(report_path, encoding="utf-8") as handle:
            parsed = parse_stryker(json.load(handle), work)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    parsed.update({"tool": "stryker " + STRYKER_PACKAGE.split("@")[-1], "duration_s": round(time.time() - started, 1),
                   "test_command": test_command, "mutate": patterns})
    return parsed


# ---- mutmut ---------------------------------------------------------------------------------------------------

def parse_mutmut_junit(xml_text):
    """Strict reader of `mutmut junitxml --suspicious-policy error --untested-policy error` (mutmut 2.5.1 format).

    plain testcase = killed; <failure> = survived; <error type="timeout"> = killed by timeout; any other <error>
    (untested/suspicious) or <skipped> means the run is incomplete -> ToolError.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ToolError("mutmut junit report is not valid XML: %s" % exc)
    killed = survived = timeouts = 0
    survivors = []
    for case in root.iter("testcase"):
        kinds = [(child.tag, child.get("type")) for child in case if child.tag in ("failure", "error", "skipped")]
        if not kinds:
            killed += 1
        elif kinds[0][0] == "failure":
            survived += 1
            survivors.append({"file": case.get("file") or case.get("classname") or "?", "line": int(case.get("line") or 0) or None,
                              "mutator": case.get("name"), "replacement": "", "status": "Survived"})
        elif kinds[0] == ("error", "timeout"):
            killed += 1
            timeouts += 1
        else:
            raise ToolError("mutmut left %s in state %s: the run is incomplete" % (case.get("name"), kinds[0][0]))
    return {"killed": killed, "survived": survived, "no_coverage": 0, "timeout_killed": timeouts, "ignored": 0,
            "survived_mutants": sorted(survivors, key=lambda m: (m["file"], m["line"] or 0))}


def run_mutmut(worktree, files, deadline, test_command):
    scratch = tempfile.mkdtemp(prefix="mutation-check-py-")
    copy = os.path.join(scratch, "repo")
    started = time.time()
    try:
        os.makedirs(copy)
        copy_tree(worktree, copy, deadline)
        venv = os.path.join(scratch, "venv")
        code, out, err, _ = run_boxed([sys.executable, "-m", "venv", "--system-site-packages", venv], scratch, deadline.remaining(120))
        if code:
            raise ToolError("cannot create temp venv: %s" % (err or out).strip()[-300:])
        py = os.path.join(venv, "bin", "python")
        code, out, err, timed_out = run_boxed([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", MUTMUT_PIN], scratch,
                                              deadline.remaining(180))
        if code or timed_out:
            raise ToolError("cannot install %s into the temp venv: %s" % (MUTMUT_PIN, "time-box" if timed_out else (err or out).strip()[-300:]))
        if test_command is None:
            pyproject = os.path.join(copy, "pyproject.toml")
            has_pytest = os.path.exists(os.path.join(copy, "pytest.ini")) or os.path.exists(os.path.join(copy, "conftest.py"))
            if not has_pytest and os.path.exists(pyproject):
                with open(pyproject, encoding="utf-8") as handle:
                    has_pytest = "pytest" in handle.read()
            test_command = "%s -m pytest -x -q" % py if has_pytest else "%s -m unittest discover -s tests -t ." % py
        for path in files:
            code, out, err, timed_out = run_boxed([py, "-m", "mutmut", "run", "--paths-to-mutate", path, "--runner", test_command,
                                                    "--no-progress"], copy, deadline.remaining())
            if timed_out:
                raise ToolError("time-box of %ds reached while mutating %s (partial run discarded)" % (round(deadline.seconds), path))
            if code & 1:      # mutmut exit code is a bit mask; bit 1 = it failed, the others describe mutant outcomes
                raise ToolError("mutmut failed on %s (exit %s): %s" % (path, code, (err or out).strip()[-300:]))
        for state in ("untested", "skipped", "suspicious"):
            code, out, err, _ = run_boxed([py, "-m", "mutmut", "result-ids", state], copy, deadline.remaining(60))
            if code or out.strip():
                raise ToolError("mutmut has %s mutants (%s): the run is incomplete" % (state, out.strip()[:80] or "exit %s" % code))
        code, xml_text, err, _ = run_boxed([py, "-m", "mutmut", "junitxml", "--suspicious-policy", "error", "--untested-policy", "error"],
                                           copy, deadline.remaining(60))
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
        deadline = Deadline(timeout)
        git(worktree, "rev-parse", "--verify", base + "^{commit}", deadline=deadline)
        candidates = [f for f in (files or changed_files(worktree, base, deadline))]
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
            parts.append(run_stryker(worktree, base, js, deadline, test_command, whole_files, npx))
        if py:
            result["stack"] = "python" if not js else "javascript+python"
            parts.append(run_mutmut(worktree, py, deadline, test_command))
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
    except Exception as exc:  # malformed input or tool output must still produce the documented structured result
        result.update(status="error", reason="%s: %s" % (type(exc).__name__, str(exc)[:200]), exit=EXIT_UNSUPPORTED)
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="mutation-check", description="Mutation testing on the source files a change touched.")
    parser.add_argument("worktree")
    parser.add_argument("--base", required=True, help="git revision the change is measured against")
    parser.add_argument("--files", nargs="*", help="repo-relative source files (default: changed files vs --base)")
    parser.add_argument("--min-score", type=float, default=0.6)
    parser.add_argument("--timeout", type=float, default=600, help="time-box in seconds (default 600)")
    parser.add_argument("--test-command", help="override the test command (default: npm test / pytest / unittest)")
    parser.add_argument("--whole-files", action="store_true", help="mutate whole files instead of only changed lines (JS)")
    args = parser.parse_args(argv)
    result = check(os.path.abspath(args.worktree), args.base, args.files, args.min_score, args.timeout, args.test_command, args.whole_files)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return result["exit"]


if __name__ == "__main__":
    sys.exit(main())
