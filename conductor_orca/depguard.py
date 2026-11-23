"""dep-guard: dependency manifest/lockfile changes must be in scope; optional clean install + build + dependency check.

Never modifies the worktree: the install runs in a temporary copy. Exit 0 ok, 2 violation or broken dependencies, 3 tooling error.
"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

from .common import load_yaml
from .isolate import Deadline, ToolError, copy_tree
from .mutation import git, run_boxed

MANIFEST_RE = re.compile(r"^(package\.json|package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|yarn\.lock|requirements[^/]*\.txt|"
                         r"pyproject\.toml|poetry\.lock|Pipfile|Pipfile\.lock|go\.mod|go\.sum|Cargo\.toml|Cargo\.lock)$")
EXIT_OK, EXIT_FAIL, EXIT_TOOL = 0, 2, 3


def changed_manifests(worktree, base, deadline=None):
    """Dependency files changed vs base (committed, staged, unstaged, deleted, untracked)."""
    tracked = git(worktree, "diff", "--name-only", "--diff-filter=ACMRD", base, deadline=deadline).splitlines()
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard", deadline=deadline).splitlines()
    return sorted(p for p in set(tracked) | set(untracked) if MANIFEST_RE.match(os.path.basename(p)))


def in_scope(path, scope):
    """Exact path, directory prefix ('src/') or glob."""
    for entry in scope:
        if path == entry or (entry.endswith("/") and path.startswith(entry)) or fnmatch.fnmatchcase(path, entry):
            return True
    return False


def load_scope(spec_path):
    try:
        spec = load_yaml(spec_path)
    except Exception as exc:  # yaml.YAMLError is not an OSError
        raise ToolError("cannot read spec: %s" % str(exc)[:200])
    if not isinstance(spec, dict):
        raise ToolError("spec root is not a mapping")
    scope = spec.get("files_in_scope")
    if not isinstance(scope, list) or not scope:
        raise ToolError("spec has no files_in_scope list")
    return [str(s) for s in scope]


def _step(name, cmd, cwd, deadline, env=None, cap=None):
    started = time.time()
    code, out, err, timed_out = run_boxed(cmd, cwd, deadline.remaining(cap), env)
    tail = "\n".join((err + "\n" + out).strip().splitlines()[-8:])
    return {"step": name, "command": " ".join(cmd), "exit": code, "timed_out": timed_out, "seconds": round(time.time() - started, 1),
            "ok": code == 0 and not timed_out, "output": "time-box reached" if timed_out else tail}


def install_node(copy_dir, rel_dir, deadline, npm):
    cwd = os.path.join(copy_dir, rel_dir)
    steps = []
    with open(os.path.join(cwd, "package.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    if not isinstance(manifest, dict):
        raise ToolError("%s/package.json is not a JSON object" % (rel_dir or "."))
    env = dict(os.environ, npm_config_update_notifier="false", npm_config_fund="false", npm_config_audit="false", CI="1")
    lock = any(os.path.exists(os.path.join(cwd, name)) for name in ("package-lock.json", "npm-shrinkwrap.json"))
    if os.path.exists(os.path.join(cwd, "pnpm-lock.yaml")) or os.path.exists(os.path.join(cwd, "yarn.lock")):
        return [{"step": "install", "command": "-", "ok": True, "skipped": True,
                 "output": "pnpm/yarn lockfile: only npm is verified here; run the repo's own installer in CI"}]
    steps.append(_step("install", [npm, "ci" if lock else "install", "--no-audit", "--no-fund"], cwd, deadline, env))
    if steps[-1]["ok"]:
        steps.append(_step("deps", [npm, "ls", "--all"], cwd, deadline, env))
        if steps[-1]["ok"] and (manifest.get("scripts") or {}).get("build"):
            steps.append(_step("build", [npm, "run", "build"], cwd, deadline, env))
    return steps


def install_python(copy_dir, rel_dir, scratch, deadline):
    cwd = os.path.join(copy_dir, rel_dir)
    venv = os.path.join(scratch, "venv-" + re.sub(r"\W", "_", rel_dir or "root"))
    steps = [_step("venv", [sys.executable, "-m", "venv", venv], scratch, deadline, cap=120)]
    if not steps[-1]["ok"]:
        return steps
    py = os.path.join(venv, "bin", "python")
    names = sorted(os.listdir(cwd))
    reqs = [n for n in names if re.match(r"requirements[^/]*\.txt$", n)]
    if reqs:
        for name in reqs:
            steps.append(_step("install", [py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", name], cwd,
                               deadline))
            if not steps[-1]["ok"]:
                return steps
    elif "pyproject.toml" in names:
        steps.append(_step("install", [py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "."], cwd, deadline))
        if not steps[-1]["ok"]:
            return steps
    steps.append(_step("deps", [py, "-m", "pip", "check"], cwd, deadline))
    return steps


def run_installs(worktree, manifests, deadline, npm="npm"):
    dirs = {}
    for path in manifests:
        base = os.path.basename(path)
        folder = os.path.dirname(path)
        if base in ("package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock"):
            dirs.setdefault(("node", folder), []).append(path)
        elif base.startswith("requirements") or base in ("pyproject.toml", "poetry.lock", "Pipfile", "Pipfile.lock"):
            dirs.setdefault(("python", folder), []).append(path)
        else:
            dirs.setdefault(("other", folder), []).append(path)
    scratch = tempfile.mkdtemp(prefix="dep-guard-")
    results = []
    try:
        copy = os.path.join(scratch, "copy")
        os.makedirs(copy)
        copy_tree(worktree, copy, deadline)
        for (kind, folder), files in sorted(dirs.items()):
            entry = {"kind": kind, "dir": folder or ".", "files": files}
            target = os.path.join(copy, folder)
            if kind == "node" and os.path.exists(os.path.join(target, "package.json")):
                entry["steps"] = install_node(copy, folder, deadline, npm)
            elif kind == "python" and os.path.isdir(target):
                entry["steps"] = install_python(copy, folder, scratch, deadline)
            elif kind == "node":
                entry["steps"] = [{"step": "install", "ok": False, "output": "package.json is missing in %s" % (folder or ".")}]
            else:
                entry["steps"] = [{"step": "install", "ok": True, "skipped": True,
                                   "output": "no installer for %s here; list only" % ", ".join(sorted({os.path.basename(f) for f in files}))}]
            results.append(entry)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return results


def check(worktree, base, spec=None, install=False, timeout=900, npm="npm"):
    result = {"schema_version": 1, "worktree": worktree, "base": base, "changed": [], "out_of_scope": [], "install": None,
              "status": None, "exit": EXIT_OK}
    try:
        deadline = Deadline(timeout)
        git(worktree, "rev-parse", "--verify", base + "^{commit}", deadline=deadline)
        manifests = changed_manifests(worktree, base, deadline)
        result["changed"] = manifests
        if spec:
            scope = load_scope(spec)
            result["out_of_scope"] = [m for m in manifests if not in_scope(m, scope)]
        else:
            result["note"] = "no --spec: changed manifests are listed but scope cannot be judged"
        status = "ok" if manifests else "no_dependency_changes"
        if result["out_of_scope"]:
            status, result["exit"] = "out_of_scope", EXIT_FAIL
        if install and manifests:
            result["install"] = run_installs(worktree, manifests, deadline, npm)
            failed = [(e["dir"], s) for e in result["install"] for s in e["steps"] if not s.get("ok")]
            result["install_failures"] = [{"dir": d, "step": s["step"], "command": s.get("command"), "output": s.get("output")} for d, s in failed]
            timed_out = any(s.get("timed_out") for _d, s in failed)
            if failed:
                kind = "install_timeout" if timed_out else "install_failed"
                if status == "out_of_scope":
                    status = "out_of_scope+" + kind
                else:
                    status = kind
                if not timed_out or result["exit"] == EXIT_FAIL:
                    result["exit"] = EXIT_FAIL
                else:
                    result["exit"] = EXIT_TOOL
        result["status"] = status
    except ToolError as exc:
        result.update(status="error", reason=str(exc), exit=EXIT_TOOL)
    except Exception as exc:  # malformed manifests/specs must still give the documented structured result
        result.update(status="error", reason="%s: %s" % (type(exc).__name__, str(exc)[:200]), exit=EXIT_TOOL)
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="dep-guard", description="Dependency manifest scope and install check.")
    parser.add_argument("worktree")
    parser.add_argument("--base", required=True)
    parser.add_argument("--spec", help="task spec YAML; changed manifests must be in its files_in_scope")
    parser.add_argument("--install", action="store_true", help="clean install + build + dependency check in a temporary copy")
    parser.add_argument("--timeout", type=float, default=900)
    args = parser.parse_args(argv)
    result = check(os.path.abspath(args.worktree), args.base, args.spec, args.install, args.timeout)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return result["exit"]


if __name__ == "__main__":
    sys.exit(main())
