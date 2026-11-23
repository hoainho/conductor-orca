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
from .mutation import ToolError, git, run_boxed

MANIFEST_RE = re.compile(r"^(package\.json|package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|yarn\.lock|requirements[^/]*\.txt|"
                         r"pyproject\.toml|poetry\.lock|Pipfile|Pipfile\.lock|go\.mod|go\.sum|Cargo\.toml|Cargo\.lock)$")
EXIT_OK, EXIT_FAIL, EXIT_TOOL = 0, 2, 3


def changed_manifests(worktree, base):
    """Dependency files changed vs base (committed, staged, unstaged, deleted, untracked)."""
    tracked = git(worktree, "diff", "--name-only", "--diff-filter=ACMRD", base).splitlines()
    untracked = git(worktree, "ls-files", "--others", "--exclude-standard").splitlines()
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
    scope = (spec or {}).get("files_in_scope")
    if not isinstance(scope, list) or not scope:
        raise ToolError("spec has no files_in_scope list")
    return [str(s) for s in scope]


def copy_tree(worktree, dest):
    """Copy tracked + untracked (non-ignored) files, working-tree content, no .git."""
    listing = subprocess.run(["git", "-C", worktree, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, text=True)
    if listing.returncode:
        raise ToolError("git ls-files failed: %s" % listing.stderr.strip()[:200])
    for rel in filter(None, listing.stdout.split("\0")):
        src = os.path.join(worktree, rel)
        if not os.path.isfile(src):
            continue
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(src, target, follow_symlinks=False)


def _step(name, cmd, cwd, budget, env=None):
    started = time.time()
    code, out, err, timed_out = run_boxed(cmd, cwd, budget, env)
    tail = "\n".join((err + "\n" + out).strip().splitlines()[-8:])
    return {"step": name, "command": " ".join(cmd), "exit": code, "timed_out": timed_out, "seconds": round(time.time() - started, 1),
            "ok": code == 0 and not timed_out, "output": "time-box reached" if timed_out else tail}


def install_node(copy_dir, rel_dir, deadline, npm):
    cwd = os.path.join(copy_dir, rel_dir)
    steps = []
    with open(os.path.join(cwd, "package.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    env = dict(os.environ, npm_config_update_notifier="false", npm_config_fund="false", npm_config_audit="false", CI="1")
    lock = any(os.path.exists(os.path.join(cwd, name)) for name in ("package-lock.json", "npm-shrinkwrap.json"))
    if os.path.exists(os.path.join(cwd, "pnpm-lock.yaml")) or os.path.exists(os.path.join(cwd, "yarn.lock")):
        return [{"step": "install", "command": "-", "ok": True, "skipped": True,
                 "output": "pnpm/yarn lockfile: only npm is verified here; run the repo's own installer in CI"}]
    steps.append(_step("install", [npm, "ci" if lock else "install", "--no-audit", "--no-fund"], cwd, deadline - time.time(), env))
    if steps[-1]["ok"]:
        steps.append(_step("deps", [npm, "ls", "--all"], cwd, deadline - time.time(), env))
        if steps[-1]["ok"] and (manifest.get("scripts") or {}).get("build"):
            steps.append(_step("build", [npm, "run", "build"], cwd, deadline - time.time(), env))
    return steps


def install_python(copy_dir, rel_dir, scratch, deadline):
    cwd = os.path.join(copy_dir, rel_dir)
    venv = os.path.join(scratch, "venv-" + re.sub(r"\W", "_", rel_dir or "root"))
    steps = [_step("venv", [sys.executable, "-m", "venv", venv], scratch, min(120, deadline - time.time()))]
    if not steps[-1]["ok"]:
        return steps
    py = os.path.join(venv, "bin", "python")
    names = sorted(os.listdir(cwd))
    reqs = [n for n in names if re.match(r"requirements[^/]*\.txt$", n)]
    if reqs:
        for name in reqs:
            steps.append(_step("install", [py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", name], cwd,
                               deadline - time.time()))
            if not steps[-1]["ok"]:
                return steps
    elif "pyproject.toml" in names:
        steps.append(_step("install", [py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "."], cwd, deadline - time.time()))
        if not steps[-1]["ok"]:
            return steps
    steps.append(_step("deps", [py, "-m", "pip", "check"], cwd, deadline - time.time()))
    return steps


def run_installs(worktree, manifests, timeout, npm="npm"):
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
    results, deadline = [], time.time() + timeout
    try:
        copy = os.path.join(scratch, "copy")
        os.makedirs(copy)
        copy_tree(worktree, copy)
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
        git(worktree, "rev-parse", "--verify", base + "^{commit}")
        manifests = changed_manifests(worktree, base)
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
            result["install"] = run_installs(worktree, manifests, timeout, npm)
            failed = [(e["dir"], s) for e in result["install"] for s in e["steps"] if not s.get("ok")]
            result["install_failures"] = [{"dir": d, "step": s["step"], "command": s.get("command"), "output": s.get("output")} for d, s in failed]
            if failed:
                status, result["exit"] = ("install_failed" if status != "out_of_scope" else "out_of_scope+install_failed"), EXIT_FAIL
        result["status"] = status
    except (ToolError, OSError) as exc:
        result.update(status="error", reason=str(exc), exit=EXIT_TOOL)
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="dep-guard", description="Dependency manifest scope and install check.")
    parser.add_argument("worktree")
    parser.add_argument("--base", required=True)
    parser.add_argument("--spec", help="task spec YAML; changed manifests must be in its files_in_scope")
    parser.add_argument("--install", action="store_true", help="clean install + build + dependency check in a temporary copy")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args(argv)
    result = check(os.path.abspath(args.worktree), args.base, args.spec, args.install, args.timeout)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return result["exit"]


if __name__ == "__main__":
    sys.exit(main())
