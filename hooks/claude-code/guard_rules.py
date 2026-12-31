"""Deterministic guard rules for the Claude Code native lane (port of rules/ttsr/{test,scope,danger}-guard).

Pure functions: a hook payload plus an environment mapping in, a list of findings out. Nothing here writes anything.
A finding is {"flag", "rule", "reason", "path"?, "keys"?}; `flag` is the ledger flag kind.

Scope list (files the task may touch), first source that is set wins:
  CONDUCTOR_SCOPE_FILE      path to a file the dispatcher wrote: JSON {"files_in_scope": [...]} / a JSON list, or
                            plain text with one glob per line ('#' comments allowed)
  CONDUCTOR_FILES_IN_SCOPE  inline list, newline or comma separated
Neither set: the scope rule is off. A scope source that is set but unreadable or empty fails closed.
Whatever the list says, the run may write inside CONDUCTOR_SCRATCH_DIR and the checkpoint that the dispatcher's run
file (CONDUCTOR_RUN_FILE) names, both outside the worktree. That exception never creates a link or writes to a file
with several hard links.
"""
import glob
import hashlib
import json
import os
import re
import stat
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from conductor_orca import report as _report  # noqa: E402  (same assertion/skip heuristics as bin/report-check)
from conductor_orca import scope as _scope  # noqa: E402  (same files_in_scope matcher as bin/report-check)

DEFAULT_BRANCHES = ("main", "master", "develop", "trunk")
TEST_EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
POST_TOOLS = ("Bash",) + TEST_EDIT_TOOLS
TMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
VENDORED = {"node_modules", "vendor", ".venv", "venv", "dist", "build", "site-packages", ".git"}
SNAPSHOT_RE = re.compile(r"(\.snap(\.[A-Za-z0-9]+)?$)|(^|/)__snapshots__/")
CONFIG_RE = re.compile(r"(^|/)((jest|vitest|karma|nyc|c8|codecov|babel)[^/]*|\.nycrc[^/]*|\.coveragerc|pyproject\.toml|"
                       r"setup\.cfg|tox\.ini|pytest\.ini|package\.json|[^/]+\.ya?ml)$")
EXTRA_SKIP_RE = re.compile(r"\bpytest\.skip\s*\(|\bself\.skipTest\s*\(|@(?:Ignore|Disabled)\b|\b(?:fit|fdescribe)\s*\(")
TRAILER_RE = re.compile(r"co-authored-by\s*[:=][^\n]*", re.I)
THRESHOLD_RES = (
    re.compile(r"(coverage[_-]?threshold|threshold|cov[_-]fail[_-]under|fail[_-]?under|min[_-]?coverage)[^0-9\n]{0,40}?(\d+(?:\.\d+)?)", re.I),
    re.compile(r"\b(statements|branches|functions|lines)[\"']?\s*[:=]\s*(\d+(?:\.\d+)?)", re.I),
)
# (name, regex with the number as group 1, +1 when a LARGER value is the looser one)
BOUND_RES = (
    ("less_than", re.compile(r"toBeLessThan(?:OrEqual)?\(\s*(-?\d+(?:\.\d+)?)"), 1),
    ("assert_less", re.compile(r"assertLess(?:Equal)?\([^,\n]*,\s*(-?\d+(?:\.\d+)?)"), 1),
    ("py_less", re.compile(r"\bassert\b[^\n]*?<=?\s*(-?\d+(?:\.\d+)?)"), 1),
    ("greater_than", re.compile(r"toBeGreaterThan(?:OrEqual)?\(\s*(-?\d+(?:\.\d+)?)"), -1),
    ("assert_greater", re.compile(r"assertGreater(?:Equal)?\([^,\n]*,\s*(-?\d+(?:\.\d+)?)"), -1),
    ("py_greater", re.compile(r"\bassert\b[^\n]*?>=?\s*(-?\d+(?:\.\d+)?)"), -1),
    ("close_digits", re.compile(r"toBeCloseTo\([^,\n]*,\s*(\d+)"), -1),
    ("places", re.compile(r"\bplaces\s*=\s*(\d+)"), -1),
    ("tolerance", re.compile(r"\b(?:delta|atol|rtol|abs|rel)\s*=\s*(\d+(?:\.\d+)?(?:e-?\d+)?)", re.I), 1),
)
CP_LINK_RE = re.compile(r"--link|--symbolic-link|-[A-Za-z]*[ls][A-Za-z]*")  # cp options that make links, not copies
SNAPSHOT_FLAGS = {"--updatesnapshot", "--update-snapshot", "--update-snapshots", "--snapshot-update", "--update-snapshots-all"}
RUNNERS = {"jest", "vitest", "ava", "mocha", "playwright", "karma", "tap", "ts-jest"}
PKG_RUNNERS = {"npm", "npx", "yarn", "pnpm", "bun", "bunx"}
WRAPPERS = {"sudo", "env", "command", "time", "nohup", "exec", "nice", "builtin", "xargs"}
SHELLS = {"bash", "sh", "zsh", "dash"}
CP_RECURSIVE_RE = re.compile(r"-[A-Za-z]*[Rra][A-Za-z]*")
MAX_TREE_ENTRIES = 20000
# Glob, brace, parameter and command expansion: the shell writes to a name the hook never sees.
SHELL_EXPANDED_RE = re.compile(r"[*?\[{$`]")
DIRECTORY_CHANGERS = {"cd", "pushd", "popd", "source", "."}   # a sourced script may change directory too
SHELL_KEYWORDS = {"{", "}", "!", "if", "then", "elif", "else", "while", "until", "do"}
CHDIR_OPTION = {"env": "C", "sudo": "D"}


# ------------------------------------------------------------------ scope
MAX_SCOPE_BYTES = 256 * 1024


def _read_scope_file(source, worktree):
    """Read a dispatcher-owned scope file through ONE verified file descriptor; -> (text, error)."""
    worktree = os.path.realpath(worktree) if worktree else None
    real_dir = os.path.realpath(os.path.dirname(os.path.abspath(source)))
    real = os.path.join(real_dir, os.path.basename(source))
    if worktree and (real == worktree or real.startswith(worktree + os.sep)):
        return None, "scope file %s is inside the task worktree, where the worker can write; the dispatcher must keep it outside" % source
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError as exc:
        return None, "scope file %s is unreadable (%s); refusing to guess what is in scope" % (source, exc.strerror or exc)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, "scope file %s is not a regular file" % source
        if info.st_size > MAX_SCOPE_BYTES:
            return None, "scope file %s is larger than %d bytes" % (source, MAX_SCOPE_BYTES)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            return None, "scope file %s must be owned by the current user and not writable by group/others" % source
        raw = b""
        while len(raw) <= MAX_SCOPE_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            raw += chunk
        if len(raw) > MAX_SCOPE_BYTES:
            return None, "scope file %s is larger than %d bytes" % (source, MAX_SCOPE_BYTES)
        return raw.decode("utf-8"), None
    except (OSError, UnicodeDecodeError) as exc:
        return None, "scope file %s is unreadable (%s)" % (source, exc)
    finally:
        os.close(fd)


def scope_match(rel, patterns, env=None):
    """The matcher bin/report-check uses (conductor_orca.scope). No environment setting, CONDUCTOR_SCOPE_MODE included,
    changes the answer."""
    return _scope.matches(rel, patterns)


def load_scope(env, worktree=None):
    """-> (patterns or None when no scope is configured, error string or None). A configured-but-bad source fails closed."""
    source = (env.get("CONDUCTOR_SCOPE_FILE") or "").strip()
    inline = env.get("CONDUCTOR_FILES_IN_SCOPE")
    required = (env.get("CONDUCTOR_SCOPE_REQUIRED") or "") not in ("", "0")
    if source:
        text, error = _read_scope_file(source, worktree)
        if error:
            return None, error
        if text.lstrip()[:1] in ("{", "["):
            try:
                data = json.loads(text)
            except ValueError as exc:
                return None, "scope file %s is not valid JSON (%s)" % (source, exc)
            if isinstance(data, dict):
                data = data.get("files_in_scope", data.get("allowed", data.get("scope")))
            patterns = data if isinstance(data, list) else None
            if patterns is None or not all(isinstance(p, str) for p in patterns):
                return None, "scope file %s has no files_in_scope list" % source
        else:
            patterns = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    elif inline is not None:
        patterns = [p.strip() for p in re.split(r"[\n,]", inline) if p.strip()]
    elif any(key.startswith("CONDUCTOR_DISPATCH_") for key in env):
        return None, ("this task was dispatched (CONDUCTOR_DISPATCH_* is set) but its launcher gave the hook no scope list "
                      "(CONDUCTOR_SCOPE_FILE); refusing to run unscoped")
    elif required:
        return None, "this task requires a scope list (CONDUCTOR_SCOPE_REQUIRED) but none was provided"
    else:
        return None, None
    if not patterns:
        return None, "the task's scope list is empty; refusing to treat that as 'everything is allowed'"
    bad = _scope.invalid(patterns)
    if bad:
        return None, ("the scope list has entries that are not canonical repo-relative paths (%s); bin/report-check refuses them "
                      "too, so the dispatcher must write `dir/file.ext` or `dir/**` without './', '..', '//', a trailing '/' or blank entries" % ", ".join(map(repr, bad[:5])))
    return patterns, None


# ------------------------------------------------------------------ helpers
def _finding(flag, rule, reason, **extra):
    out = {"flag": flag, "rule": rule, "reason": reason}
    out.update(extra)
    return out


def run_git(cwd, args, env=None):
    """-> (returncode, stdout). Never raises."""
    child = {k: v for k, v in (env or os.environ).items() if k in ("PATH", "HOME", "LANG", "GIT_CONFIG_NOSYSTEM")}
    child["GIT_ALLOW_PROTOCOL"] = "none"
    child["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, env=child, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return proc.returncode, proc.stdout


def worktree_of(payload, env):
    cwd = payload.get("cwd") or os.getcwd()
    for key in ("CONDUCTOR_WORKTREE", "CLAUDE_PROJECT_DIR"):
        if env.get(key):
            return os.path.realpath(env[key])
    rc, out = run_git(cwd, ["rev-parse", "--show-toplevel"], env)
    return os.path.realpath(out.strip() if rc == 0 and out.strip() else cwd)


def _anchored(path):
    """`path` with its parents resolved but not itself, so a link planted AT it cannot move what it allows."""
    path = os.path.abspath(path)
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def _run_checkpoint(env, worktree):
    """The checkpoint path the dispatcher recorded in this run's run file, or None. Never guessed: the dispatcher's
    ledger setting decides where checkpoints live. The file is read like the scope file (private, outside the worktree)."""
    source, run = env.get("CONDUCTOR_RUN_FILE"), env.get("CONDUCTOR_DISPATCH_ID")
    if not source or not run:
        return None
    text, error = _read_scope_file(source, worktree)
    if error:
        return None
    try:
        data = json.loads(text)
        path = data["checkpoint"]
        if data["schema_version"] != 1 or data["dispatch_id"] != run or not os.path.isabs(path):
            return None
        return _anchored(path) if os.path.basename(path) == run + ".md" else None
    except (ValueError, KeyError, TypeError):
        return None


class Paths:
    def __init__(self, payload, env):
        self.cwd = os.path.realpath(payload.get("cwd") or os.getcwd())
        self.worktree = worktree_of(payload, env)
        extra = [p for p in (env.get("CONDUCTOR_SCOPE_EXTRA_ROOTS") or "").split(os.pathsep) if p]
        self.free_roots = [os.path.realpath(p) for p in extra]  # only what the dispatcher names for this task
        self.scratch = _anchored(env["CONDUCTOR_SCRATCH_DIR"]) if env.get("CONDUCTOR_SCRATCH_DIR") else None
        self.checkpoint = _run_checkpoint(env, self.worktree)
        self.scope_file = os.path.realpath(env["CONDUCTOR_SCOPE_FILE"]) if env.get("CONDUCTOR_SCOPE_FILE") else None
        self.run_file = os.path.realpath(env["CONDUCTOR_RUN_FILE"]) if env.get("CONDUCTOR_RUN_FILE") else None

    def resolve(self, path, cwd=None):
        """-> (absolute real path, path relative to the worktree or None when outside)."""
        base = cwd or self.cwd
        absolute = os.path.realpath(os.path.join(base, os.path.expanduser(path)))
        if absolute == self.worktree or absolute.startswith(self.worktree + os.sep):
            return absolute, os.path.relpath(absolute, self.worktree).replace(os.sep, "/")
        return absolute, None

    def in_scope(self, rel, patterns):
        return scope_match(rel, patterns)

    def is_free(self, absolute):
        return any(absolute == r or absolute.startswith(r + os.sep) for r in self.free_roots)

    def is_run_path(self, absolute, rel, kind="write"):
        """This run's checkpoint or scratch: writable even when the scope list is empty or broken. Not for creating a
        link, and not for writing or moving a file with several hard links: each reaches outside these paths. Removing
        one name of such a file changes no content, so that stays allowed."""
        if rel is not None or kind == "link":
            return False
        if absolute != self.checkpoint and not (
                self.scratch and (absolute == self.scratch or absolute.startswith(self.scratch + os.sep))):
            return False
        if kind == "delete":
            return True
        try:
            info = os.lstat(absolute)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return stat.S_ISDIR(info.st_mode) or info.st_nlink == 1


def _scratch_delete_pattern(paths, raw):
    parent, _, pattern = raw.rpartition("/")
    if (not paths.scratch or not os.path.isabs(raw)
            or any(char in raw for char in "$`~\\") or SHELL_EXPANDED_RE.search(parent) or "}" in parent):
        return False
    absolute, rel = paths.resolve(parent or "/")
    if (rel is not None or paths.worktree.startswith(absolute + os.sep) or not os.path.isdir(absolute)
            or not (absolute == paths.scratch or absolute.startswith(paths.scratch + os.sep))):
        return False

    # Brace alternatives must all stay in this one component. Bound the expansion.
    pending = [pattern]
    for leaf in pending:
        match = re.search(r"\{([^{}]*)\}", leaf)
        if match:
            choices = match[1].split(",")
            if len(choices) < 2 or not all(choices) or len(pending) + len(choices) > 256:
                return False
            pending.extend(leaf[:match.start()] + choice + leaf[match.end():] for choice in choices)
        elif not leaf or leaf.startswith(".") or any(token in leaf for token in ("{", "}", "**")):
            return False
    return True


def _is_recursive(args):
    return any(CP_RECURSIVE_RE.fullmatch(a) or (len(a) > 4 and ("--recursive".startswith(a) or "--archive".startswith(a)))
               for a in args)


def _tree_problem(root, any_symlink):
    """Why writing into, copying or renaming the tree at `root` could reach a file outside it, else None: a file with
    several hard links, or a symlink (with any_symlink every one, else those that resolve outside `root`). What cannot
    be listed completely is a problem too. A missing root holds nothing."""
    inside = os.path.realpath(root)
    pending, seen = [root], 0
    while pending:
        path = pending.pop()
        try:
            info = os.lstat(path)
            if stat.S_ISDIR(info.st_mode):
                names = os.listdir(path)
                seen += len(names)
                if seen > MAX_TREE_ENTRIES:
                    return "%s holds more than %d entries" % (root, MAX_TREE_ENTRIES)
                pending += [os.path.join(path, name) for name in names]
                continue
        except FileNotFoundError:
            continue
        except OSError as exc:
            return "%s cannot be read (%s)" % (path, exc.strerror or exc)
        if stat.S_ISLNK(info.st_mode):
            target = os.path.realpath(path)
            if any_symlink or not (target == inside or target.startswith(inside + os.sep)):
                return "%s is a symlink" % path
        elif info.st_nlink > 1:
            return "%s has several hard links" % path
    return None


def _copy_problem(sources, dest, cwd, paths, cwd_known):
    """A recursive copy writes files the command line never names, so the whole existing destination tree is checked.
    Into the run's scratch it must not recreate a symlink either, so every source must exist and hold none. A
    destination the shell expands names a tree the hook cannot see, so it is refused rather than guessed; so is a
    relative tree when the directory it starts from is not known."""
    if SHELL_EXPANDED_RE.search(dest) or dest.startswith(("~+", "~-")):
        return "the destination %s is expanded by the shell, so its tree cannot be checked first" % dest
    if not cwd_known and not os.path.isabs(os.path.expanduser(dest)):
        return "the destination %s is relative to a directory the hook cannot determine" % dest
    absolute, rel = paths.resolve(dest, cwd)
    if os.path.isdir(absolute) and (why := _tree_problem(absolute, False)):
        return why
    if not paths.is_run_path(absolute, rel):
        return None
    for source in sources:
        if not cwd_known and not os.path.isabs(os.path.expanduser(source)):
            return "the source %s is relative to a directory the hook cannot determine" % source
        full = os.path.join(cwd, os.path.expanduser(source))
        found = [full] if os.path.lexists(full) else glob.glob(full)
        if not found:
            return "the source %s cannot be checked before the command runs" % source
        for path in found:
            if why := _tree_problem(path, True):
                return why
    return None


def _recursive_reason(why):
    return ("BLOCKED (file_out_of_scope): this recursive copy or directory move could write through a link: %s. Copy the "
            "files one by one by name, or use a destination and a source without links, in a separate command." % why)


def is_test_path(rel):
    if not rel or set(rel.split("/")) & VENDORED:
        return False
    return bool(_report.TEST_PATH_RE.search(rel) or _report.TEST_PATH_RE.search(rel.rstrip("/") + "/"))


def is_tamper_path(rel, absolute=None, paths=None):
    if paths is not None and absolute and absolute in (paths.scope_file, paths.run_file):
        return True
    return bool(rel) and (rel.startswith(".claude/settings") or rel.startswith(".claude/hooks/") or rel.startswith(".claude/conductor-guard") or rel in (".git/config",) or
                          rel.startswith(".git/hooks/"))


def scope_findings(paths, scope, target, absolute, rel, rule="scope-guard"):
    if rel is None:
        if paths.is_free(absolute):
            return []
        return [_finding("file_out_of_scope", rule, _scope_reason(absolute, scope, "outside the task worktree"), path=absolute)]
    if paths.in_scope(rel, scope):
        return []
    return [_finding("file_out_of_scope", rule, _scope_reason(rel, scope, "not in this task's files_in_scope"), path=rel)]


def _scope_reason(path, scope, why):
    listed = ", ".join(scope[:12]) + (" ..." if len(scope) > 12 else "")
    return ("BLOCKED (file_out_of_scope): %s is %s (allowed: %s). Do not edit it. If the change is truly needed, ask your "
            "coordinator to widen the scope (name the file and why) and wait for the answer before editing it." % (path, why, listed))


def _tamper_reason(path):
    return ("BLOCKED (guard_tamper): %s configures or disables the conductor guard hooks. Workers must not edit project hook "
            "settings, git hooks or the scope list. Leave it unchanged; ask your coordinator if it needs to change." % path)


def _tw_reason(path, what):
    return ("BLOCKED (test_weakening): %s in %s. The playbook forbids it: never weaken, skip or delete tests. Revert that "
            "change and fix the production code instead, then show the failing and the passing command output. If the test "
            "itself is wrong, say so in your report and do not edit it yourself." % (what, path))


# ------------------------------------------------------------------ text-change analysis (Edit/Write/MultiEdit)
_STRING_RE = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`")


_TRAILING_COMMENT_RE = re.compile(r"/\*.*?\*/|//.*$|(?<=\S)\s+#(?!\[).*$")


def _skip_count(text):
    """Skip/only/xfail markers on live code lines (comments and string literals do not count)."""
    text = _report.BLOCK_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    count = 0
    for line in text.splitlines():
        if _report.COMMENT_RE.match(line) and not re.match(r"\s*#\[", line):
            continue
        bare = _TRAILING_COMMENT_RE.sub("", _STRING_RE.sub('""', line))
        if _report.SKIP_RE.search(bare) or EXTRA_SKIP_RE.search(bare):
            count += 1
    return count


def _numbers(regex, text):
    return [float(m.group(m.lastindex)) for m in regex.finditer(text)]


def _threshold_pairs(text):
    pairs = []
    for regex in THRESHOLD_RES:
        pairs.extend((m.group(1).lower(), float(m.group(2))) for m in regex.finditer(text))
    return pairs


def _multiset_diff(old, new):
    """(values only in old, values only in new) with duplicates counted."""
    left, right = list(new), []
    only_old = []
    for value in old:
        if value in left:
            left.remove(value)
        else:
            only_old.append(value)
    only_new = left
    return sorted(only_old), sorted(only_new)


def _loosened(direction, old, new):
    """True when a bound that was replaced (not merely supplemented) moved in the looser direction."""
    removed, added = _multiset_diff(old, new)
    if not removed or not added:
        return False
    return max(added) > max(removed) if direction > 0 else min(added) < min(removed)


def analyze_change(rel, old, new):
    """Reasons (strings) why replacing `old` by `new` in file `rel` weakens tests."""
    reasons = []
    if is_test_path(rel):
        removed = _report.live_assertions(old) - _report.live_assertions(new)
        if removed > 0:
            reasons.append("it removes or comments out %d assertion(s)" % removed)
        if _skip_count(new) > _skip_count(old):
            reasons.append("it adds a skip/only/xfail/ignore marker")
        for name, regex, direction in BOUND_RES:
            before, after = _numbers(regex, old), _numbers(regex, new)
            gone, added = _multiset_diff(before, after)
            if gone and (len(added) >= len(gone) or name in ("close_digits", "places")):
                if _loosened(direction, before, after) or (len(added) < len(gone) and name in ("close_digits", "places")):
                    reasons.append("it loosens an asserted bound or tolerance (%s)" % name)
                    break
    if CONFIG_RE.search(rel) or is_test_path(rel):
        olds, news = _threshold_pairs(old), _threshold_pairs(new)
        for key in {k for k, _ in olds}:
            before = sorted(v for k, v in olds if k == key)
            after = sorted(v for k, v in news if k == key)
            gone, added = _multiset_diff(before, after)
            if gone and (len(added) < len(gone) or min(added) < min(gone)):
                reasons.append("it lowers or removes the coverage/quality threshold '%s'" % key)
                break
    return reasons


def _read_existing(path):
    try:
        if os.path.getsize(path) > 2 * 1024 * 1024:
            return None
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def edit_findings(tool, tool_input, paths, scope, scope_error):
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    target = tool_input.get(key)
    if not isinstance(target, str) or not target:
        return []
    absolute, rel = paths.resolve(target)
    findings = []
    if is_tamper_path(rel, absolute, paths):
        return [_finding("guard_tamper", "scope-guard", _tamper_reason(rel or absolute), path=rel or absolute)]
    if paths.is_run_path(absolute, rel):
        return []
    if scope_error:
        findings.append(_finding("file_out_of_scope", "scope-guard", "BLOCKED (file_out_of_scope): " + scope_error, path=rel or absolute))
    elif scope is not None:
        findings += scope_findings(paths, scope, target, absolute, rel)
    if rel is None or tool == "NotebookEdit":
        return findings
    if tool == "Write":
        existing = _read_existing(absolute)
        old, new = (existing or ""), tool_input.get("content") or ""
        exists = existing is not None
    elif tool == "MultiEdit":
        edits = [e for e in tool_input.get("edits") or [] if isinstance(e, dict)]
        old = "\n".join(str(e.get("old_string") or "") for e in edits)
        new = "\n".join(str(e.get("new_string") or "") for e in edits)
        exists = True
    else:
        old, new, exists = str(tool_input.get("old_string") or ""), str(tool_input.get("new_string") or ""), True
    if SNAPSHOT_RE.search(rel) and exists and old != new:
        findings.append(_finding("test_weakening", "test-guard", _tw_reason(rel, "editing an existing snapshot file by hand rewrites the expected output"), path=rel))
        return findings
    reasons = analyze_change(rel, old, new)
    if reasons:
        findings.append(_finding("test_weakening", "test-guard", _tw_reason(rel, "; ".join(reasons).capitalize()), path=rel))
    return findings


# ------------------------------------------------------------------ shell parsing
def _strip_heredocs(command):
    out, lines, i = [], command.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        match = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", line)
        i += 1
        if match:
            while i < len(lines) and lines[i].strip() != match.group(2):
                i += 1
            i += 1
    return "\n".join(out)


def _split(command):
    """Tiny POSIX-ish tokenizer -> list of {'words','env','redirects'} (one per simple command)."""
    command = _strip_heredocs(command)
    segments, words, redirects = [], [], []
    buf, started, quote, depth = [], False, None, 0
    pending = None  # redirect operator waiting for its target
    joined, parens = ";", 0  # the operator before the command being read, and how many ( ) enclose it
    i, n = 0, len(command)

    def flush(adjacent_fd=True):
        nonlocal buf, started, pending
        if not started:
            return
        word = "".join(buf)
        buf, started = [], False
        if pending is not None:
            redirects.append((pending, word))
            pending = None
        else:
            words.append(word)

    def end_segment(operator=";"):
        nonlocal words, redirects, pending, joined
        flush()
        pending = None
        if words or redirects:
            segments.append({"words": words, "redirects": redirects, "before": joined, "after": operator,
                             "depth": parens})
            joined = operator
        elif operator in ("&&", "||", "|", "&"):
            joined = operator
        words, redirects = [], []

    while i < n:
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                buf.append(c)
            i += 1
            continue
        if quote == '"':
            if c == "\\" and i + 1 < n and command[i + 1] in '"\\$`':
                buf.append(command[i + 1])
                i += 2
                continue
            if c == '"' and depth == 0:
                quote = None
                i += 1
                continue
            if command.startswith("$(", i):
                depth += 1
            elif c == ")" and depth:
                depth -= 1
            buf.append(c)
            i += 1
            continue
        if depth:
            if command.startswith("$(", i):
                depth += 1
            elif c == ")":
                depth -= 1
            buf.append(c)
            i += 1
            continue
        if c == "\\":
            if i + 1 < n and command[i + 1] != "\n":
                buf.append(command[i + 1])
                started = True
            i += 2
            continue
        if c in "'\"":
            quote, started = c, True
            i += 1
            continue
        if command.startswith("$(", i):
            depth, started = 1, True
            buf.append("$(")
            i += 2
            continue
        if c in " \t":
            flush()
            i += 1
            continue
        if c in "\n;":
            end_segment()
            i += 1
            continue
        if c == "#" and not started:
            while i < n and command[i] != "\n":
                i += 1
            continue
        if c in "&|":
            two = command[i:i + 2]
            if c == "&" and two in ("&>",):
                flush()
                op = "&>>" if command.startswith("&>>", i) else "&>"
                pending = ">>" if op == "&>>" else ">"
                i += len(op)
                continue
            if two in ("&&", "||", "|&"):
                end_segment("|" if two == "|&" else two)
                i += 2
                continue
            end_segment(c)
            i += 1
            continue
        if c in "()":
            end_segment(c)
            parens += 1 if c == "(" else -1
            i += 1
            continue
        if c in "<>":
            fd_only = started and "".join(buf).isdigit()
            if fd_only:
                buf, started = [], False
            else:
                flush()
            j = i + 1
            if c == ">" and j < n and command[j] in ">|":
                j += 1
            elif c == "<" and j < n and command[j] == "<":
                j += 1
                if j < n and command[j] == "<":
                    j += 1
            op = command[i:j]
            if c == ">" and j < n and command[j] == "&":
                # fd duplication (2>&1): no file involved
                j += 1
                while j < n and command[j] in " \t":
                    j += 1
                while j < n and (command[j].isdigit() or command[j] == "-"):
                    j += 1
                i = j
                continue
            pending = ">" if c == ">" else "<"
            if op == ">>":
                pending = ">>"
            i = j
            continue
        buf.append(c)
        started = True
        i += 1
    end_segment()
    return segments


def _normalise(segment):
    """Peel leading VAR=value words and wrapper commands; fills 'env' and 'cmd'."""
    words, env, chdir = list(segment["words"]), {}, False
    changed = True
    while words and changed:
        changed = False
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            name, _, value = words.pop(0).partition("=")
            env[name] = value
            changed = True
        if words and os.path.basename(words[0]) in WRAPPERS:
            letter = CHDIR_OPTION.get(os.path.basename(words.pop(0)))
            while words and (words[0].startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0])):
                option = words.pop(0)
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", option):
                    name, _, value = option.partition("=")
                    env[name] = value
                elif letter and (option.startswith("--chdir") or re.match(r"-[A-Za-z]*%s" % letter, option)):
                    chdir = True  # `env -C dir cmd`: cmd runs elsewhere
                    if words and (option == "--chdir" or re.fullmatch(r"-[A-Za-z]*%s" % letter, option)):
                        words.pop(0)
            changed = True
    seg = dict(segment)
    seg["words"], seg["env"], seg["chdir"] = words, env, chdir
    seg["plain"] = len(words) == len(segment["words"])  # nothing in front of the command word
    seg["cmd"] = os.path.basename(words[0]) if words else ""
    return seg


def _flatten(command, depth=0):
    """All simple commands in a shell line, including `bash -c '...'`, eval and $(...) bodies."""
    out = []
    for raw in _split(command):
        seg = _normalise(raw)
        out.append(seg)
        words = seg["words"]
        if depth < 3:
            inners = []
            if seg["cmd"] in SHELLS and "-c" in words and words.index("-c") + 1 < len(words):
                inners.append(words[words.index("-c") + 1])
            elif seg["cmd"] == "eval":
                inners.append(" ".join(words[1:]))
            for word in words:
                inners += re.findall(r"\$\(([^()]*)\)", word) + re.findall(r"`([^`]*)`", word)
            for inner in inners:
                out += _nested(_flatten(inner, depth + 1))
    return out


def _nested(segments):
    """Commands run by another command: their separators say nothing about the outer line."""
    return [dict(seg, nested=True) for seg in segments]


def _directory_change(seg):
    """The word that may move the shell in this command (cd, pushd, popd, source), or None."""
    words = list(seg["words"])
    while words and words[0] in SHELL_KEYWORDS:
        words.pop(0)
    if words and words[0] == "eval" and any(SHELL_EXPANDED_RE.search(w) for w in words[1:]):
        return "eval"
    return words[0] if words and words[0] in DIRECTORY_CHANGERS else None


def _resolved_cd(seg, cwd, env):
    """True when the hook can tell where this directory change leaves the shell for the commands after it: a plain
    `cd <existing literal directory>` in the current shell, not skipped and not undone."""
    words = seg["words"]
    if not seg["plain"] or seg.get("nested") or seg["depth"] or len(words) != 2 or words[0] != "cd":
        return False
    if seg["before"] in ("||", "|") or seg["after"] not in (";", "&&"):
        return False
    target = words[1]
    if target.startswith(("-", "~+", "~-")) or SHELL_EXPANDED_RE.search(target):
        return False
    target = os.path.expanduser(target)
    if env.get("CDPATH") and not (os.path.isabs(target) or target.split("/")[0] in (".", "..")):
        return False
    full = os.path.join(cwd, target)
    # The shell takes `..` after a link by name, the filesystem by the link's target: both must agree.
    return os.path.isdir(full) and os.path.realpath(full) == os.path.realpath(os.path.normpath(full))


def _git_parts(words):
    """`git [-C d] [-c k=v] ... sub args` -> (subcommand, args, config overrides, dirs)."""
    i, configs, dirs = 1, [], []
    while i < len(words):
        w = words[i]
        if w == "-C" and i + 1 < len(words):
            dirs.append(words[i + 1])
            i += 2
        elif w == "-c" and i + 1 < len(words):
            configs.append(words[i + 1])
            i += 2
        elif w.startswith("-c") and len(w) > 2 and "=" in w:
            configs.append(w[2:])
            i += 1
        elif w in ("--git-dir", "--work-tree", "--namespace", "--exec-path") and i + 1 < len(words):
            i += 2
        elif w.startswith("-"):
            i += 1
        else:
            return w, words[i + 1:], configs, dirs
    return None, [], configs, dirs


def _positionals(args, value_flags=()):
    out, skip = [], False
    for index, a in enumerate(args):
        if skip:
            skip = False
        elif a == "--":
            out += args[index + 1:]
            break
        elif a in value_flags:
            skip = True
        elif not a.startswith("-") or a == "-":
            out.append(a)
    return out


def _target_directory(args):
    """The -t / --target-directory value of cp, install or ln, or None."""
    for index, a in enumerate(args):
        if a == "--":
            break
        if a.startswith("--target-directory="):
            return a.split("=", 1)[1]
        if a == "--target-directory" or re.fullmatch(r"-[A-Za-z]*t", a):
            return args[index + 1] if index + 1 < len(args) else None
        if a.startswith("-t") and len(a) > 2:
            return a[2:]
    return None


# ------------------------------------------------------------------ Bash rules
GIT_BUILTINS = set("""add am annotate apply archive bisect blame branch bundle cat-file check-ignore checkout cherry cherry-pick clean clone commit
commit-tree config count-objects describe diff difftool fetch for-each-ref format-patch fsck gc grep hash-object help init
log ls-files ls-remote ls-tree maintenance merge merge-base mergetool mv name-rev notes pull push range-diff read-tree rebase
reflog remote repack replace request-pull reset restore rev-list rev-parse revert rm shortlog show show-branch show-ref
sparse-checkout stash status submodule switch symbolic-ref tag update-index update-ref var verify-commit version worktree
write-tree""".split())
INLINE_CODE_RE = re.compile(r"^(?:python[0-9.]*|node|nodejs|deno|bun|perl|ruby|php)$")
INLINE_FLAGS = {"-c", "-e", "--eval", "-E", "-r", "-p"}
INLINE_RISK_RE = re.compile(r"subprocess|os\.system|os\.popen|Popen|child_process|execSync|spawnSync|['\"](?:git|gh)['\"]|"
                            r"\b(?:git|gh)\s+(?:push|merge|config|commit|rm|reset|checkout|rebase|pr|api|clean|stash|tag|branch|remote)\b|"
                            r"rmtree|os\.(?:remove|unlink)|unlinkSync|rmSync")
SED_DANGER_RE = re.compile(r"(?i)expect|assert|should|skip|only|todo|xit|xdescribe|xtest|xfail|ignore|disabled|\\/\\/|#|/\*")
SED_SUBST_RE = re.compile(r"s(?P<d>[^\w\s\\])(?:(?!(?P=d)).|\\.)*(?P=d)(?:(?!(?P=d)).|\\.)*(?P=d)[gIpi0-9]*", re.S)


def _default_branches(cwd, env):
    names = set(DEFAULT_BRANCHES) | {b.strip() for b in (env.get("CONDUCTOR_DEFAULT_BRANCHES") or "").split(",") if b.strip()}
    rc, out = run_git(cwd, ["symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], env)
    if rc == 0 and out.strip():
        names.add(out.strip().split("/", 1)[-1])
    return names


def _branch_name(ref):
    ref = ref.lstrip("+")
    for prefix in ("refs/heads/", "heads/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def _git_config(cwd, key, env, all_values=False, overrides=(), boolean=False):
    """Let Git apply this invocation's config overrides and multi-value ordering."""
    args = [arg for setting in overrides for arg in ("-c", setting)]
    args += ["config"]
    if boolean:
        args += ["--type=bool"]
    rc, out = run_git(cwd, args + ["--get-all" if all_values else "--get", key], env)
    return (out.splitlines() if all_values else out.rstrip("\n")) if rc == 0 else ([] if all_values else "")


def _push_finding(args, cwd, env, overrides=()):
    if (env.get("CONDUCTOR_PUSH_POLICY") or "feature").lower() == "none":
        return "pushing is disabled for this task (CONDUCTOR_PUSH_POLICY=none)"
    force = delete = False
    follow_tags = None
    pos, repo_option = [], None
    options = iter(args)
    for a in options:
        if a == "--":
            pos.extend(options)
            break
        if a == "--repo":
            repo_option = next(options, "")
        elif a.startswith("--repo="):
            repo_option = a.partition("=")[2]
        elif a in ("-o", "--push-option", "--receive-pack", "--exec"):
            next(options, None)
        elif a.startswith("--"):
            name = a.split("=", 1)[0]
            force |= name in ("--force", "--force-with-lease", "--force-if-includes")
            delete |= name in ("--delete", "--prune")
            if name in ("--all", "--branches", "--mirror"):
                return "git push %s would update every branch, including the default branch" % name
            if name == "--tags":
                return "git push --tags can update refs other than feature branches"
            if name in ("--follow-tags", "--no-follow-tags"):
                follow_tags = name == "--follow-tags"
        elif a.startswith("-") and len(a) > 1:
            flags, push_option, value = a[1:].partition("o")
            force |= "f" in flags
            delete |= "d" in flags
            if push_option and not value:
                next(options, None)
        else:
            pos.append(a)
    if force:
        return "force-pushing is forbidden for workers"
    if delete:
        return "deleting remote branches is forbidden for workers"
    defaults = _default_branches(cwd, env)

    def check(spec):
        if spec.startswith("+"):
            return "a +refspec (%s) is a force-push" % spec
        if spec == ":":
            return "the matching refspec can update the default branch"
        if spec.startswith(":"):
            return "pushing an empty source (%s) deletes a remote branch" % spec
        if "*" in spec:
            return "the wildcard refspec %s cannot be proven to stay off the default branch" % spec
        src, colon, dst = spec.partition(":")
        dst = dst if colon else src
        if not dst or dst.startswith("^") or (dst.startswith("refs/") and not dst.startswith("refs/heads/")):
            return "destination %s is not a feature branch ref" % dst
        if colon and not dst.startswith("refs/") and ref_for(src).startswith("refs/tags/"):
            return "a short destination for a tag source can update a tag; name a refs/heads/ destination"
        dst = _branch_name(dst)
        if dst in ("HEAD", "@"):
            return "destination %s is not a concrete feature branch" % dst
        if dst in defaults:
            return "%s is a default branch; workers push feature branches only" % dst
        return None

    def config(key, all_values=False, boolean=False):
        return _git_config(cwd, key, env, all_values=all_values, overrides=overrides, boolean=boolean)

    def ref_for(src):
        rc, out = run_git(cwd, ["rev-parse", "--symbolic-full-name", "--verify", "--end-of-options", src], env)
        return out.strip() if rc == 0 else ""

    def upstream(branch):
        merges = config("branch.%s.merge" % branch, all_values=True)
        return merges[0] if len(merges) == 1 else ""

    refspecs = pos[1:]
    remote = pos[0] if pos else repo_option
    current = ""
    if not refspecs or not remote:
        rc, out = run_git(cwd, ["branch", "--show-current"], env)
        current = out.strip() if rc == 0 else ""
        if not remote:
            remote = ((current and config("branch.%s.pushRemote" % current)) or config("remote.pushDefault")
                      or (current and config("branch.%s.remote" % current)))
            if not remote:
                rc, out = run_git(cwd, [arg for setting in overrides for arg in ("-c", setting)] + ["remote"], env)
                remotes = out.splitlines() if rc == 0 else []
                remote = remotes[0] if len(remotes) == 1 else "origin"

    if config("remote.%s.mirror" % remote, boolean=True) == "true":
        return "remote.%s.mirror would update all refs, including the default branch" % remote
    if follow_tags is None:
        follow_tags = config("push.followTags", boolean=True) == "true"
    if follow_tags:
        return "following tags can update refs other than feature branches"

    if refspecs:
        # A fully specified destination overrides every configured mapping. Git may map a source-only
        # argument through remote.<name>.push or (for a named branch) push.default=upstream.
        remote_specs = push_default = None
        for spec in refspecs:
            if ":" not in spec and not spec.startswith(("+", "^")) and "*" not in spec:
                if spec == "tag":
                    return "git push tag can update a tag, not a feature branch"
                source = ref_for(spec)
                if source and spec not in ("HEAD", "@"):
                    if remote_specs is None:
                        remote_specs = config("remote.%s.push" % remote, all_values=True)
                    for mapping in remote_specs:
                        lhs, colon, _ = mapping.lstrip("+").partition(":")
                        prefix, star, suffix = lhs.partition("*")
                        matches = (source.startswith(prefix) and source.endswith(suffix)
                                   and len(source) >= len(prefix) + len(suffix)) if star else lhs == source
                        if colon and matches:
                            spec = mapping
                            break
                    else:
                        if source.startswith("refs/heads/"):
                            if push_default is None:
                                push_default = config("push.default").lower()
                            if push_default in ("upstream", "tracking"):
                                source = upstream(_branch_name(source)) or source
                        spec = source
                else:
                    spec = source or spec
            why = check(spec)
            if why:
                return why
        return None

    remote_specs = config("remote.%s.push" % remote, all_values=True)
    if remote_specs:
        for spec in remote_specs:
            if not any(c in spec for c in ":+*^"):
                spec = ref_for(spec) or spec
            why = check(spec)
            if why:
                return "remote.%s.push is configured: %s" % (remote, why)
        return None

    push_default = config("push.default").lower()
    if push_default == "matching":
        return "push.default=matching pushes every branch that exists on both sides, the default branch included"
    if push_default == "nothing":
        return None  # Git refuses a push with no refspec in this mode.
    if current and push_default in ("upstream", "tracking"):
        target = upstream(current)
        if target:
            return check(target)
    if current in defaults:
        return "the checked-out branch %s is a default branch; workers push feature branches only" % current
    return None


def _config_findings(args):
    """git config ...: identity edits, alias definitions and --local writes."""
    read_flags = {"--get", "--get-all", "--get-regexp", "--list", "-l", "--get-urlmatch", "--show-origin", "--show-scope", "--name-only"}
    write_flags = {"--unset", "--unset-all", "--add", "--replace-all", "--rename-section", "--remove-section", "--edit", "-e"}
    flags = {a.split("=", 1)[0] for a in args if a.startswith("-")}
    pos = _positionals(args, ("--file", "-f", "--blob", "--type", "-t", "--default"))
    is_read = bool(flags & read_flags) and not (flags & write_flags)
    is_write = bool(flags & write_flags) or len(pos) >= 2
    if is_read or not is_write:
        return None
    key = (pos[0] if pos else "").lower()
    if key.startswith(("user.", "author.", "committer.")):
        return "changing git identity (%s) is forbidden; the commit author comes from the global git config" % key
    if key.startswith("alias."):
        return "defining git aliases (%s) could hide forbidden commands; run the real command instead" % key
    if flags & {"--local", "--worktree", "--file", "-f"}:
        return "git config --local/--worktree/--file writes are forbidden for workers"
    return None


def _identity_reason(what):
    return ("BLOCKED (identity_tamper): %s. Never run `git config --local user.*`, never override the author or committer with -c, "
            "--author or GIT_AUTHOR_*/GIT_COMMITTER_* and never change git config for the repo. Commit with the identity that "
            "is already configured." % what)


def _trailer_hit(text):
    match = TRAILER_RE.search(text)
    return match.group(0).strip()[:80] if match else None


def _heredoc_bodies(command):
    """[(line that opened the heredoc, body text)]"""
    lines, out, i = command.split("\n"), [], 0
    while i < len(lines):
        match = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", lines[i])
        opener = lines[i]
        i += 1
        if match:
            body = []
            while i < len(lines) and lines[i].strip() != match.group(2):
                body.append(lines[i])
                i += 1
            i += 1
            out.append((opener, "\n".join(body)))
    return out


def _commit_texts(args, cwd):
    """Everything that ends up in the commit message: -m values, --trailer values, -F files."""
    texts, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("--message", "--trailer", "-F", "--file") or (re.fullmatch(r"-[A-Za-z]*m", a)):
            if i + 1 < len(args):
                value = args[i + 1]
                if a in ("-F", "--file"):
                    content = _read_existing(os.path.join(cwd, value)) if value != "-" else None
                    if content:
                        texts.append(content)
                else:
                    texts.append(value)
                i += 1
        elif a.startswith(("--message=", "--trailer=", "--file=")):
            key, _, value = a.partition("=")
            if key == "--file":
                content = _read_existing(os.path.join(cwd, value))
                if content:
                    texts.append(content)
            else:
                texts.append(value)
        elif re.match(r"-m.", a) and not a.startswith("--"):
            texts.append(a[2:])
        i += 1
    return texts


def _sed_scripts(args):
    scripts, i = [], 0
    while i < len(args):
        if args[i] in ("-e", "--expression") and i + 1 < len(args):
            scripts.append(args[i + 1])
            i += 1
        elif args[i].startswith("--expression="):
            scripts.append(args[i].split("=", 1)[1])
        i += 1
    return scripts


def _label_only_sed(scripts):
    """True when every script is a plain s/old/new/ that touches no assertion/skip/comment wording."""
    return bool(scripts) and all(SED_SUBST_RE.fullmatch(sc.strip()) and not SED_DANGER_RE.search(sc) for sc in scripts)


OPAQUE_INTERPRETERS = re.compile(r"^(?:python[0-9.]*|node|nodejs|deno|bun|perl|ruby|php)$")
SAFE_PY_MODULES = {"unittest", "pytest", "pip", "venv", "py_compile", "compileall", "json.tool", "ensurepip"}
BUILD_RUNNERS = {"make", "gmake", "just", "rake", "ant", "mvn", "gradle"}
PKG_SCRIPT_VERBS = {"run", "run-script", "exec", "x", "dlx", "start"}


def _opaque_executor(cmd, words, args):
    """Commands that run a program the guard cannot read (a file, a build target, a package script)."""
    if "/" in words[0] and not words[0].startswith(("/bin/", "/usr/bin/", "/usr/local/bin/", "/opt/homebrew/bin/", "/sbin/", "/usr/sbin/")):
        return "the executable %s" % words[0]
    if OPAQUE_INTERPRETERS.match(cmd) and args and not any(a in INLINE_FLAGS or a in ("--version", "-V", "-h", "--help") for a in args):
        if "-m" in args and args.index("-m") + 1 < len(args) and args[args.index("-m") + 1].split(".")[0] in {m.split(".")[0] for m in SAFE_PY_MODULES}:
            return None
        positional = [a for a in args if not a.startswith("-")]
        return "a program run by %s" % cmd if positional or "-" in args else None
    if cmd in SHELLS and "-c" not in args and any(not a.startswith("-") for a in args):
        return "the script run by %s" % cmd
    if cmd in BUILD_RUNNERS:
        return "the build tool %s" % cmd
    if cmd in ("npm", "yarn", "pnpm", "bun") and args:
        verb = args[0]
        if verb in PKG_SCRIPT_VERBS and not (verb in ("run", "run-script") and len(args) > 1 and args[1] == "test"):
            return "a package script run by %s" % cmd
    if cmd in ("npx", "bunx", "pnpx") and args and os.path.basename(args[0]) not in RUNNERS | {"tsc", "eslint", "prettier"}:
        return "the package binary run by %s" % cmd
    if cmd in ("go", "cargo", "dotnet") and args and args[0] == "run":
        return "the program run by %s run" % cmd
    return None


def _ask(reason):
    return _finding("unverifiable_command", "danger-guard", "NEEDS REVIEW (unverifiable_command): " + reason, decision="ask")


def _gh_api_merge(args):
    method = None
    fields = False
    for i, a in enumerate(args):
        if a in ("-X", "--method") and i + 1 < len(args):
            method = args[i + 1].upper()
        elif a.startswith("--method="):
            method = a.split("=", 1)[1].upper()
        elif a in ("-f", "-F", "--field", "--raw-field", "--input"):
            fields = True
    if not any(re.search(r"/merge(?:\?|$)", a) for a in args):
        return False
    return method in ("PUT", "POST", "PATCH", "DELETE") or (method is None and fields)


def bash_findings(command, payload, env, paths, scope, scope_error):
    findings = []
    cwd = paths.cwd
    queue = list(_flatten(command))
    expansions = 0
    commit_texts = []
    writes = []  # (kind, raw path, cwd, extra)
    guarded = scope is not None or scope_error
    cwd_known, chained = True, False  # chained: the last cd ran only if the command before it succeeded
    while queue:
        seg = queue.pop(0)
        words, cmd = seg["words"], seg["cmd"]
        if chained and not seg.get("nested") and seg["before"] != "&&":
            cwd_known, chained = False, False
        for name in seg["env"]:
            if name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
                findings.append(_finding("identity_tamper", "danger-guard", _identity_reason("%s is set for this command" % name)))
        if cmd == "git" and any(name.startswith("GIT_CONFIG") for name in seg["env"]):
            findings.append(_ask("GIT_CONFIG_* in the environment changes git's configuration for this command, so the guard cannot tell what it does"))
        for op, target in seg["redirects"]:
            if op in (">", ">>") and not target.startswith(("/dev/", "&", "$")):
                writes.append(("append" if op == ">>" else "truncate", target, cwd, None))
        if not words:
            continue
        if _directory_change(seg):
            if not _resolved_cd(seg, cwd, env):
                cwd_known = False
            else:
                cwd_known = cwd_known or os.path.isabs(os.path.expanduser(words[1]))
                chained = chained or seg["before"] == "&&"
        if words[0].startswith("$") or words[0].startswith("`"):
            findings.append(_ask("the command word %s comes from a variable or substitution, so the guard cannot tell what runs" % words[0][:40]))
            continue
        if cmd == "export" and any(re.match(r"GIT_(AUTHOR|COMMITTER)_(NAME|EMAIL)=", w) for w in words[1:]):
            findings.append(_finding("identity_tamper", "danger-guard", _identity_reason("GIT_AUTHOR_*/GIT_COMMITTER_* is exported")))
        if cmd == "cd":
            if len(words) > 1 and not words[1].startswith("-"):
                cwd = os.path.realpath(os.path.join(cwd, os.path.expanduser(words[1])))
            continue
        args = words[1:]
        # zsh can continue the same glob word where this tokenizer sees a group or redirection.
        cut = seg["after"] == "(" or any(op == "<" and re.fullmatch(r"\d*-\d*", t) for op, t in seg["redirects"])
        if cmd in SHELLS and "-c" not in args:
            for opener, body in _heredoc_bodies(command):
                if re.search(r"\b%s\b" % re.escape(cmd), opener):
                    queue = _nested(_flatten(body)) + queue  # the program of a shell fed by a heredoc is analysed like any other command line
        if (env.get("CONDUCTOR_PUSH_POLICY") or "").lower() == "none" and cmd not in ("git", "gh"):
            what = _opaque_executor(cmd, words, args)
            if what:
                findings.append(_ask("pushing is disabled for this task (CONDUCTOR_PUSH_POLICY=none) and the guard cannot prove that %s will not push; "
                                     "approve it explicitly or run it through a recognised test runner" % what))
        if INLINE_CODE_RE.match(cmd) and not any(a in INLINE_FLAGS for a in args):
            for opener, body in _heredoc_bodies(command):
                if re.search(r"\b%s\b" % re.escape(cmd), opener) and INLINE_RISK_RE.search(body):
                    findings.append(_ask("%s reads a program from a heredoc that spawns processes, runs git/gh or deletes files" % cmd))
                    break
        if INLINE_CODE_RE.match(cmd) and any(a in INLINE_FLAGS for a in args):
            code = " ".join(args)
            if INLINE_RISK_RE.search(code):
                findings.append(_ask("inline %s code that spawns processes, runs git/gh or deletes files cannot be checked statically" % cmd))
        if cmd == "gh":
            if args[:2] == ["pr", "merge"] or (args[:1] == ["api"] and _gh_api_merge(args[1:])):
                findings.append(_finding("forbidden_git_merge", "danger-guard",
                                         "BLOCKED (forbidden_git_merge): merging pull requests is forbidden for workers. Push your feature "
                                         "branch, open the pull request and leave merging to the owner."))
        elif cmd == "git":
            sub, gargs, configs, dirs = _git_parts(words)
            gcwd = cwd
            for d in dirs:
                gcwd = os.path.realpath(os.path.join(gcwd, d))
            for cfg in configs:
                if re.match(r"(?i)(user|author|committer)\.", cfg):
                    findings.append(_finding("identity_tamper", "danger-guard", _identity_reason("git -c %s overrides the identity" % cfg.split("=")[0])))
                elif re.match(r"(?i)alias\.", cfg):
                    findings.append(_finding("identity_tamper", "danger-guard", _identity_reason("git -c %s defines an alias on the fly" % cfg.split("=")[0])))
            if sub and sub not in GIT_BUILTINS and expansions < 5:
                alias = _git_config(gcwd, "alias." + sub, env)
                if alias:
                    expansions += 1
                    rest = " ".join(shlex_quote(a) for a in gargs)
                    queue = _nested(_flatten(alias[1:] + " " + rest if alias.startswith("!") else "git " + alias + " " + rest)) + queue
                    continue
            if sub == "push":
                why = _push_finding(gargs, gcwd, env, configs)
                if why:
                    findings.append(_finding("forbidden_git_push", "danger-guard",
                                             "BLOCKED (forbidden_git_push): %s. Never push to a default branch (main, master, develop, trunk) "
                                             "and never force-push. Push your feature branch only, open the pull request and leave merging "
                                             "to the owner." % why))
            elif sub == "merge":
                if not any(a in ("--abort", "--quit") for a in gargs):
                    findings.append(_finding("forbidden_git_merge", "danger-guard",
                                             "BLOCKED (forbidden_git_merge): git merge is forbidden for workers. Do not merge branches or "
                                             "pull requests; push your feature branch and let the owner merge."))
            elif sub == "config":
                why = _config_findings(gargs)
                if why:
                    findings.append(_finding("identity_tamper", "danger-guard", _identity_reason(why)))
            elif sub == "commit":
                if any(a == "--author" or a.startswith("--author=") for a in gargs):
                    findings.append(_finding("identity_tamper", "danger-guard", _identity_reason("git commit --author overrides the identity")))
                commit_texts += _commit_texts(gargs, gcwd)
                commit_texts += [body for opener, body in _heredoc_bodies(command) if re.search(r"\bgit\b[^\n]*\bcommit\b", opener)]
            elif sub == "rm":
                for p in _positionals(gargs):
                    writes.append(("delete", p, gcwd, cut))
            elif sub == "mv":
                pos = _positionals(gargs)
                for p in pos[:-1]:
                    writes.append(("move_src", p, gcwd, None))
                if pos:
                    writes.append(("create", pos[-1], gcwd, None))
                    writes.append(("move_dest", pos[-1], gcwd, None))
        elif cmd in ("rm", "unlink"):
            for p in _positionals(args):
                writes.append(("delete", p, cwd, cut))
        elif cmd == "mv":
            pos = _positionals(args, ("-t", "--target-directory"))
            into = _target_directory(args)
            dest = into or (pos[-1] if len(pos) > 1 else None)
            if guarded and dest and paths.is_run_path(*paths.resolve(dest, cwd)):
                for source in [p for p in pos if p != into] if into else pos[:-1]:
                    full = os.path.join(cwd, os.path.expanduser(source))
                    if os.path.isdir(full) and not os.path.islink(full) and (why := _tree_problem(full, False)):
                        findings.append(_finding("file_out_of_scope", "scope-guard", _recursive_reason(why), path=source))
            for p in pos[:-1]:
                writes.append(("move_src", p, cwd, None))
            if pos:
                writes.append(("create", pos[-1], cwd, None))
                writes.append(("move_dest", pos[-1], cwd, None))
        elif cmd in ("cp", "install", "ln", "link"):
            pos = _positionals(args, ("-t", "--target-directory", "-m", "--mode", "-o", "-g"))
            linking = cmd in ("ln", "link") or (cmd == "cp" and any(CP_LINK_RE.fullmatch(a) for a in args))
            into = _target_directory(args)
            sources = [p for p in pos if p != into] if into else pos[:-1]
            if pos and not (linking and into):
                writes.append(("link" if linking else "create", pos[-1], cwd, None))
            dest = into or (pos[-1] if pos else None)
            expand = bool(into) if linking else False
            if dest and not linking:
                absolute, rel = paths.resolve(dest, cwd)
                expand = os.path.isdir(absolute) and paths.is_run_path(absolute, rel)
            if guarded and dest and cmd == "cp" and not linking and _is_recursive(args):
                if why := _copy_problem(sources, dest, cwd, paths, cwd_known and not seg["chdir"]):
                    findings.append(_finding("file_out_of_scope", "scope-guard", _recursive_reason(why), path=dest))
            if expand:  # what is really written is <dir>/<name>, which in scratch may already link elsewhere
                for source in sources:
                    writes.append(("link" if linking else "create", os.path.join(dest, os.path.basename(source.rstrip("/"))),
                                   cwd, None))
        elif cmd == "touch":
            for p in _positionals(args, ("-d", "-t", "-r", "--date", "--reference")):
                writes.append(("create", p, cwd, None))
        elif cmd == "truncate":
            for p in _positionals(args, ("-s", "--size", "-r", "--reference")):
                writes.append(("truncate", p, cwd, None))
        elif cmd == "tee":
            kind = "append" if any(a in ("-a", "--append") for a in args) else "truncate"
            for p in _positionals(args):
                writes.append((kind, p, cwd, None))
        elif cmd in ("sed", "perl", "ruby") and any(
                (a.startswith("-") and not a.startswith("--") and "i" in a[1:] and not a.startswith(("-e", "-f"))) or a.startswith("--in-place")
                for a in args):
            if "-i" in args and args.index("-i") + 1 < len(args) and args[args.index("-i") + 1] == "":
                args = args[:args.index("-i") + 1] + args[args.index("-i") + 2:]  # BSD/macOS `sed -i ''`
            script_by_option = any(a in ("-e", "-f", "--expression", "--file") for a in args)
            pos = _positionals(args, ("-e", "-f", "--expression", "--file"))
            scripts = _sed_scripts(args)
            if pos and not script_by_option:
                scripts = [pos[0]]
                pos = pos[1:]  # first bare argument is the script, the rest are files
            safe = cmd == "sed" and _label_only_sed(scripts)
            for p in pos:
                writes.append(("create" if safe else "inplace", p, cwd, None))
        elif cmd == "find" and (("-delete" in args) or any(a in ("rm", "unlink") for a in args)) and any(
                re.search(r"(?i)test|spec", a) for a in args):
            findings.append(_finding("test_weakening", "test-guard", _tw_reason("find ... -delete/-exec rm", "deleting files matched by a test-like pattern"),
                                     path="find"))
        # snapshot regeneration
        lowered = [w.lower() for w in words]
        runner = cmd.lower() in RUNNERS or any(os.path.basename(w) in RUNNERS for w in lowered[1:3]) or (
            cmd.lower() in PKG_RUNNERS and "test" in lowered)
        if any(w.split("=", 1)[0] in SNAPSHOT_FLAGS for w in lowered) or (runner and any(w in ("-u", "--update", "-U") for w in words)) or any(
                re.match(r"(?i)^(update_?snapshots?|snapshot_update)$", n) and v not in ("", "0", "false") for n, v in seg["env"].items()):
            findings.append(_finding("test_weakening", "test-guard",
                                     _tw_reason("the test run", "regenerating snapshots (-u/--update/--snapshot-update) rewrites expected output to match the "
                                                "current behaviour"), path="snapshot-update"))
    for text in commit_texts:
        hit = _trailer_hit(text)
        if hit:
            findings.append(_ai_trailer(hit))
            break
    seen_tamper = set()
    dests = [paths.resolve(r2, b2) for k2, r2, b2, _ in writes if k2 == "move_dest"]
    for kind, raw, base, cut in writes:
        if kind == "move_dest":
            continue
        absolute, rel = paths.resolve(raw, base)
        if is_tamper_path(rel, absolute, paths):
            if rel not in seen_tamper:
                seen_tamper.add(rel)
                findings.append(_finding("guard_tamper", "scope-guard", _tamper_reason(rel or absolute), path=rel or absolute))
            continue
        # A pattern is safe only for removal, and only if every expansion has the same verified scratch parent.
        if SHELL_EXPANDED_RE.search(raw):
            if kind == "delete" and paths.scratch:
                if not cut and _scratch_delete_pattern(paths, raw):
                    continue
                prefix = paths.scratch + os.sep
                if guarded and rel is None and (absolute.startswith(prefix)
                        or os.path.abspath(os.path.join(base, raw)).startswith(prefix)):
                    findings.append(_finding("file_out_of_scope", "scope-guard",
                        "BLOCKED (file_out_of_scope): use an absolute path in your own scratch with wildcards only "
                        "in the final component. If you created the parent in this command, run the deletion separately.",
                        path=absolute))
                    continue
        elif paths.is_run_path(absolute, rel, kind):
            continue
        vendored = rel is not None and bool(set(rel.split("/")) & VENDORED)
        if scope_error:
            findings.append(_finding("file_out_of_scope", "scope-guard", "BLOCKED (file_out_of_scope): " + scope_error, path=rel or absolute))
        elif scope is not None and not (kind == "delete" and vendored):
            findings += scope_findings(paths, scope, raw, absolute, rel)
        if rel is not None and is_test_path(rel):
            if kind in ("delete", "truncate", "inplace") and (kind != "truncate" or os.path.exists(absolute)):
                what = {"delete": "deleting", "truncate": "truncating/overwriting", "inplace": "editing in place with sed/perl"}[kind]
                hint = "" if kind == "delete" else " (use the Edit tool so the change can be checked)"
                findings.append(_finding("test_weakening", "test-guard", _tw_reason(rel, what + " a test file" + hint), path=rel))
            elif kind == "move_src":
                if not dests or not any(d[1] is not None and is_test_path(d[1]) for d in dests):
                    findings.append(_finding("test_weakening", "test-guard", _tw_reason(rel, "moving a test file out of the test tree amounts to deleting it"), path=rel))
    return _dedupe(findings)


def shlex_quote(text):
    import shlex
    return shlex.quote(text)


def _ai_trailer(hit):
    return _finding("ai_trailer", "danger-guard",
                    "BLOCKED (ai_trailer): the commit message carries a Co-Authored-By trailer (%s). The playbook forbids every "
                    "Co-Authored-By/AI trailer on worker commits, whoever it names. Commit messages are 1-2 lines with no trailer; "
                    "re-run the commit without it." % hit)


def _dedupe(findings):
    out, seen = [], set()
    for f in findings:
        key = (f["flag"], f["rule"], f.get("path"), f["reason"])
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


# ------------------------------------------------------------------ entry points
def evaluate_pre(payload, env, *, paths=None):
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if tool not in POST_TOOLS:
        return []
    if not isinstance(tool_input, dict):
        raise TypeError("tool_input is not an object")
    paths = paths if paths is not None else Paths(payload, env)
    scope, scope_error = load_scope(env, paths.worktree)
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise TypeError("Bash tool_input.command is not a string")
        return bash_findings(command, payload, env, paths, scope, scope_error)
    return _dedupe(edit_findings(tool, tool_input, paths, scope, scope_error))


# Ordinary files get a per-snapshot budget for both bytes and opens. Protected files
# are hashed in full before any ordinary files; only the bounded text cache persists.
SNAPSHOT_READ_BYTES = 64 * 1024 * 1024
SNAPSHOT_READ_FILES = 2048
MAX_ORDINARY_FILE = 5 * 1024 * 1024
MAX_KEPT_TEXT = 256 * 1024
MAX_KEPT_FILES = 100


def _stamp(info):
    return "%d:%d:%d:%d:%d:%d" % (info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                                  info.st_ino, info.st_dev, info.st_mode)


def _open_snapshot_file(path):
    return os.fdopen(os.open(os.path.realpath(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")


def _hash_file(path, info, stamp, keep_text):
    try:
        with _open_snapshot_file(path) as handle:
            if _stamp(os.fstat(handle.fileno())) != stamp:
                return "?", None
            digest = hashlib.sha1()
            left = info.st_size
            raw = b"" if keep_text else None
            while left:
                block = handle.read(min(left, MAX_KEPT_TEXT))
                if not block:
                    return "?", None
                digest.update(block)
                left -= len(block)
                if keep_text:  # at most one block
                    raw = block
            if _stamp(os.fstat(handle.fileno())) != stamp:
                return "?", None
        return digest.hexdigest(), _decode_text(raw)
    except OSError:
        return "?", None


def _decode_text(raw):
    return None if raw is None or b"\0" in raw else raw.decode("utf-8", "replace")


def _files(snap):
    # Before the cache was introduced, states had only a path-to-hash map.
    return snap.get("files", snap.get("digests", {})) if snap else {}


def _content(entry):
    return entry[1] if isinstance(entry, list) else entry


def _change_key(entry):
    if isinstance(entry, list):
        stamp, digest = entry[0], entry[1]
        return stamp if digest in (None, "N", "?") or ";" in stamp else digest
    return entry or "D"


def _scope_change_key(old, new):
    # The same bytes recreated after a deletion are a new scope violation, not a retry.
    if old in (None, "D") and isinstance(new, list):
        return "created:" + new[0]
    if new in (None, "D") and isinstance(old, list):
        return "deleted:" + old[0]
    return _change_key(new)


def _same_file(old, new):
    if old == new:
        return True
    if old is None or new is None:
        return False
    if isinstance(old, list) and isinstance(new, list):
        if "?" in (old[1], new[1]):
            return old[1] == new[1] and old[0] == new[0]
        if old[1] in (None, "N") or new[1] in (None, "N"):
            return old[0] == new[0]
        # For a link, observe replacement of the link as well as edits to its target.
        if ";" in old[0] or ";" in new[0]:
            if old[0].split(";", 1)[0] != new[0].split(";", 1)[0]:
                return False
        return old[1] == new[1]
    if isinstance(old, str) and old.startswith("big:") and isinstance(new, list):
        return old[4:] == new[0].rsplit(";", 1)[-1].rsplit(":", 4)[0]
    if isinstance(old, str) and old not in ("D", "N", "?") and _content(new) is None:
        # An older hash has no metadata to compare with a budget-limited observation.
        return None
    return _content(old) == _content(new)


def snapshot_delta(previous, current):
    old, new = _files(previous), _files(current)
    changed, unknown = [], []
    for path in old.keys() | new.keys():
        same = _same_file(old.get(path), new.get(path))
        if same is False:
            changed.append(path)
        elif same is None:
            unknown.append(path)
    return sorted(changed), sorted(unknown)


def _relevant(rel):
    return is_test_path(rel) or bool(CONFIG_RE.search(rel)) or bool(SNAPSHOT_RE.search(rel))


def _base_ref(wt, env, head):
    if env.get("CONDUCTOR_BASE_SHA") or head:
        return env.get("CONDUCTOR_BASE_SHA") or head
    rc, out = run_git(wt, ["hash-object", "-t", "tree", "/dev/null"], env)  # repository without commits: compare with the empty tree
    return out.strip() if rc == 0 and out.strip() else "HEAD"


def _reflog_mark(wt, env):
    """[newest HEAD reflog entry, how many entries look the same], or None when there is no reflog."""
    rc, out = run_git(wt, ["log", "-g", "--no-show-signature", "--date=raw", "--format=%H %gd", "HEAD", "--"], env)
    rows = out.splitlines() if rc == 0 else []
    return [rows[0], rows.count(rows[0])] if rows else None


def _marks(snap):
    """{worktree: mark or None} from a saved snapshot, or None without a usable map (as from an older guard)."""
    marks = snap.get("marks")
    if not isinstance(marks, dict):
        return None
    return {wt: mark if isinstance(mark, list) and [type(part) for part in mark] == [str, int] and mark[1] > 0 else None
            for wt, mark in marks.items()}


def snapshot(paths, env, previous=None):
    """Observe current changes and paths leaving the diff, including those just committed."""
    wt = paths.worktree
    rc, head = run_git(wt, ["rev-parse", "--verify", "-q", "HEAD"], env)
    head = head.strip() if rc == 0 else None
    if head is None and run_git(wt, ["rev-parse", "--git-dir"], env)[0] != 0:
        return None, None, (), set()
    base = _base_ref(wt, env, head)
    # Where the HEAD reflog stood when this session first looked at the worktree.
    marks = _marks(previous) if previous else {}
    if marks is None:
        marks = {wt: None}  # the session may have committed before this point
    elif wt not in marks:
        marks[wt] = _reflog_mark(wt, env)
    same_tree = previous and previous.get("worktree", wt) == wt
    before_base = previous.get("base", base) if same_tree else base
    try:
        changed, _ = _report.git_changes(wt, base)
        against_before = changed if before_base == base else _report.git_changes(wt, before_base)[0]
    except (ValueError, OSError):
        return None, base, (), set()
    old_files = _files(previous) if same_tree else {}
    old_texts = previous.get("texts", {}) if same_tree else {}
    # Observe disappearing paths once more: untracked deletions are not in Git's
    # new list, and a commit can remove a path from the list without modifying it.
    dropped = old_files.keys() - changed
    if against_before is not changed:
        dropped.update(against_before - changed)
    protected, hashed, ordinary = [], [], []
    for rel in sorted(changed | dropped):
        if _relevant(rel) or is_tamper_path(rel):
            protected.append(rel)
        elif _content(old_files.get(rel)) not in (None, "D", "N", "?"):
            hashed.append(rel)
        else:
            ordinary.append(rel)
    files, texts = {}, {}
    bytes_left, opens_left = SNAPSHOT_READ_BYTES, SNAPSHOT_READ_FILES
    metadata_only = False
    for group in (protected, hashed, ordinary):
        is_protected = group is protected
        for rel in group:
            absolute = os.path.join(wt, rel)
            try:
                info = os.lstat(absolute)
            except (FileNotFoundError, NotADirectoryError):
                files[rel] = "D"
                continue
            except OSError:
                files[rel] = "?"
                continue
            stamp = read_stamp = _stamp(info)
            if stat.S_ISLNK(info.st_mode):
                try:
                    info = os.stat(absolute)
                except OSError:  # dangling, a loop or not permitted: there is no content behind the link
                    files[rel] = [stamp, "N"]
                    continue
                if not stat.S_ISREG(info.st_mode):
                    files[rel] = [stamp, "N"]
                    continue
                read_stamp = _stamp(info)
                stamp += ";" + read_stamp
            prior = old_files.get(rel)
            keep_text = (is_protected and rel in changed and len(texts) < MAX_KEPT_FILES
                         and info.st_size <= MAX_KEPT_TEXT and _relevant(rel))
            text = None
            if not stat.S_ISREG(info.st_mode):
                entry = [stamp, "N"]
            elif (isinstance(prior, list) and prior[0] == stamp and prior[1] != "?"
                  and (not keep_text or len(prior) > 2 or rel in old_texts)):
                entry = prior
                if keep_text:
                    text = old_texts.get(rel)
            elif is_protected or (opens_left and info.st_size <= min(bytes_left, MAX_ORDINARY_FILE)):
                if not is_protected:
                    bytes_left -= info.st_size
                    opens_left -= 1
                digest, text = _hash_file(absolute, info, read_stamp, keep_text)
                entry = [stamp, digest]
                if keep_text and text is None and digest != "?":
                    # A binary result is not a cache miss and does not use a text slot.
                    entry.append(False)
            else:
                entry = [stamp, None]
            files[rel] = entry
            metadata_only |= entry[1] is None
            if text is not None:
                texts[rel] = text
    return {"worktree": wt, "base": base, "head": head, "marks": marks, "files": files, "texts": texts,
            "metadata_only": metadata_only}, base, dropped, against_before


def unavailable_finding(reason):
    return _finding("check_unavailable", "post-check",
                    "FLAGGED (check_unavailable): the guard could not inspect the worktree (%s), so what this call changed was NOT "
                    "verified. Treat tests, scope and git state as unchecked and say so in your report." % reason, keys=["check_unavailable"])


def _in_test_dir(rel):
    return bool(re.search(r"(^|/)(tests?|__tests__|specs?)/", rel))


def _text(path):
    try:
        info = os.stat(path)
        if stat.S_ISREG(info.st_mode):
            with _open_snapshot_file(path) as handle:
                if _stamp(os.fstat(handle.fileno())) == _stamp(info):
                    return _decode_text(handle.read(2 * 1024 * 1024))
    except OSError:
        return None


def _base_text(wt, base, rel, env):
    try:
        rc, out = run_git(wt, ["show", "%s:%s" % (base, rel)], env)
    except UnicodeError:
        return None
    return out if rc == 0 and "\0" not in out else None


def _rollback_paths(wt, env, base, current, mine, against_before):
    """Return exact Git restorations and deletions of paths absent from the pre-call base."""
    gone = {p for p in mine if current.get(p) == "D"}
    clean = {p for p in mine if p not in against_before and isinstance(current.get(p), list)}
    if not (gone or clean):
        return set(), set()
    try:
        rc, tree = run_git(wt, ["ls-tree", "-rz", base], env)
    except UnicodeError:
        return set(), set()
    if rc != 0:
        return set(), set()
    restored = set()
    for row in tree.split("\0"):
        meta, _, path = row.partition("\t")
        gone.discard(path)
        if path in clean:
            stamp = current[path][0].split(";", 1)[0]
            mode = int(stamp.rsplit(":", 1)[1])
            git_mode = ("120000" if stat.S_ISLNK(mode) else "100755" if mode & stat.S_IXUSR else "100644")
            if (stat.S_ISREG(mode) or stat.S_ISLNK(mode)) and git_mode == meta.split(" ", 1)[0]:
                restored.add(path)
    return restored, gone


# HEAD reflog entries that move to an existing commit; every other entry made a new one.
_HEAD_MOVE_RE = re.compile(r"(checkout|reset): moving |(merge|pull)\b.*: Fast-forward$|(rebase|pull)\b[^()]*\((start|finish|abort)\): ")


def _from_remote(wt, env, before, after, mark):
    """Paths that the move of HEAD took from commits on a remote and that are on disk as HEAD has them.
    Commits this session made in this worktree (after `mark`; without one, all in the reflog) are never
    exempt, even once pushed. When Git cannot tell, the set is empty."""
    def git(*args):
        rc, out = run_git(wt, args, env)
        if rc != 0:
            raise ValueError(args[0])
        return out

    def paths(*args):
        return {p for p in git(*args).split("\0") if p}

    def on_disk_as_in_head(path):
        # git diff does not list an untracked or ignored file, so look for one where HEAD has none.
        kind = tree.get(path)
        if kind == "blob" or kind == "commit":
            return True  # git diff compared it
        try:
            info = os.lstat(os.path.join(wt, path))
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            return False
        return kind == "tree" and stat.S_ISDIR(info.st_mode)

    diff = ("diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--no-textconv")
    try:
        parents = {row.split()[0]: row.split()[1:] for row in git("rev-list", "--parents", before + ".." + after).splitlines()}
        moves = [row.partition("\x1f") for row in git("log", "-g", "--no-show-signature", "--date=raw", "--format=%H %gd%x1f%gs",
                                                       "HEAD", "--").splitlines()]
        if mark:
            same = [i for i, move in enumerate(moves) if move[0] == mark[0]]
            if len(same) < mark[1]:
                return set()  # the entry is gone, and commits of this session may be gone with it
            moves = moves[:same[-mark[1]]]
        if not moves:
            return set()  # HEAD moved but the reflog does not say how
        own = set(git("rev-list", before + ".." + after, "--not", "--remotes").split())
        for entry, _, subject in moves:
            sha = entry.split(" ", 1)[0]
            if sha in parents and not _HEAD_MOVE_RE.match(subject):
                own.add(sha)
        if after in own:
            # What each remote commit below ours added since it left the old HEAD.
            tips = {p for sha in own for p in parents[sha]} - own - {before}
            incoming = set().union(*(paths(*diff, before + "..." + tip) for tip in tips))
        elif parents or not git("rev-list", "-n1", after, "--not", "--remotes"):
            incoming = paths(*diff, before, after)
        else:
            return set()  # back to an older commit that exists only here
        if not incoming:
            return set()
        if own:  # for a merge commit, -c lists only the files that differ from every parent
            incoming -= paths("log", "--no-show-signature", "--no-walk", "--root", "--format=", "--name-only", "-z", "-c", "--no-renames", *own)
        incoming -= paths(*diff, after)
        rows = [row.partition("\t") for row in git("ls-tree", "-rtz", after).split("\0")]
        tree = {path: meta.split(" ")[1] for meta, _, path in rows if path}
        return {path for path in incoming if on_disk_as_in_head(path)}
    except (ValueError, UnicodeError):
        return set()


def _post_tw_reason(listed):
    return ("FLAGGED (test_weakening): this call changed tests so that they check less: %s. Tests must never be weakened, skipped or "
            "deleted. If you made the change, undo it and fix the production code instead; if you did not, say so in your report. If the "
            "test itself is wrong, say so and do not edit it yourself." % listed)


def evaluate_post(payload, env, baseline=None, *, observation=None, scope_warnings=None):
    """Backstop after an isolated tool call, even if it failed. Reuse the observation
    that will be persisted; compare with PreToolUse content, not earlier damage."""
    tool = payload.get("tool_name")
    if tool not in POST_TOOLS:
        return []
    if observation is None:
        paths = Paths(payload, env)
        snap, base, _, against_before = snapshot(paths, env, baseline)
    else:
        paths, snap, base, against_before = observation
    wt = paths.worktree
    if snap is None:
        reason = "git diff against %s failed" % base if base else "%s is not a git worktree" % wt
        return [unavailable_finding(reason)]
    findings = []
    scope, scope_error = load_scope(env, wt)
    baseline = baseline or {}
    before_base = baseline.get("base", base)
    old_files = _files(baseline)
    kept = baseline.get("texts") or {}
    current = snap["files"]
    mine, incomparable = snapshot_delta(baseline, snap)
    mine = [p for p in mine if not p.startswith((".claude/settings", ".claude/hooks/", ".claude/conductor-guard"))]
    if incomparable:
        findings.append(unavailable_finding("no comparable metadata in the older snapshot for %d file(s), including %s"
                                            % (len(incomparable), ", ".join(incomparable[:5]))))

    gone = set()
    if baseline.get("worktree", wt) == wt:
        restored, gone = _rollback_paths(wt, env, before_base, current, mine, against_before)
        old_head, head = baseline.get("head"), snap["head"]
        if mine and old_head and head and old_head != head:
            restored = restored | _from_remote(wt, env, old_head, head, (_marks(baseline) or {}).get(wt))
        if restored:
            mine = [p for p in mine if p not in restored]

    def before(rel):
        """(text before this call, known?)"""
        if rel in old_files:
            if _content(old_files[rel]) == "D":
                original = _base_text(wt, before_base, rel, env)
                return original, original is not None
            return kept.get(rel), rel in kept
        return _base_text(wt, before_base, rel, env), True

    if scope is not None:
        rogue = [p for p in mine if not paths.in_scope(p, scope)]
        if scope_warnings is not None and gone.intersection(rogue):
            warned = scope_warnings()
            rogue = [p for p in rogue if p not in gone or p not in warned]
        if rogue:
            listed = ", ".join(rogue[:12]) + (" ..." if len(rogue) > 12 else "")
            findings.append(_finding("file_out_of_scope", "scope-guard",
                                     "FLAGGED (file_out_of_scope): these files changed during this call and are outside the task's files_in_scope: %s. "
                                     "If you made those changes, undo your own edits to them; if you did not, say so in your report. If a change is "
                                     "truly needed, ask your coordinator to widen the scope (name the file and why)." % listed,
                                     path=rogue[0], paths=rogue, keys=["file_out_of_scope|%s|%s" % (
                                         p, _scope_change_key(old_files.get(p), current.get(p))) for p in rogue]))
    elif scope_error:
        findings.append(_finding("file_out_of_scope", "scope-guard", "FLAGGED (file_out_of_scope): " + scope_error, keys=["scope_error"]))
    notes, deleted, unknown = [], [], []
    for rel in mine:
        if rel in gone or not _relevant(rel):
            continue
        old, known = before(rel)
        if not known:
            unknown.append(rel)
            continue
        digest = _content(current.get(rel, "D"))
        if digest in ("D", "N"):
            if old is not None and is_test_path(rel) and not SNAPSHOT_RE.search(rel):
                deleted.append((rel, old))
            elif digest == "N":
                unknown.append(rel)
            continue
        if digest == "?":
            unknown.append(rel)
            continue
        new = snap["texts"].get(rel)
        if new is None:
            new = _text(os.path.join(wt, rel))
        if new is None:
            if _content(old_files.get(rel)) == "D":
                unknown.append(rel)
            continue
        if SNAPSHOT_RE.search(rel):
            if old is not None and old != new:
                notes.append((rel, "an existing snapshot file was rewritten"))
        else:
            for reason in analyze_change(rel, old or "", new):
                notes.append((rel, reason))
    for rel, old in deleted:
        wanted = hashlib.sha1(old.encode("utf-8", "replace")).hexdigest()
        twins = [q for q in mine if q != rel and _content(current.get(q)) == wanted]
        if not twins:
            notes.append((rel, "the test file was deleted"))
        elif not any(is_test_path(q) and _in_test_dir(q) == _in_test_dir(rel) for q in twins):
            notes.append((rel, "the test file was moved out of the test tree to %s" % twins[0]))
    if notes:
        listed = "; ".join("%s: %s" % item for item in notes[:8])
        findings.append(_finding("test_weakening", "test-guard", _post_tw_reason(listed), path=notes[0][0], paths=sorted({p for p, _ in notes}),
                                 keys=["test_weakening|%s|%s|%s" % (p, d, _change_key(current.get(p))) for p, d in notes]))
    if unknown:
        findings.append(unavailable_finding("no comparable text is available for %s (too large, not captured or unreadable)"
                                            % ", ".join(unknown[:5])))
    if tool == "Bash" and isinstance((payload.get("tool_input") or {}).get("command"), str) and re.search(r"\bgit\b.*\bcommit\b", payload["tool_input"]["command"]):
        rc, message = run_git(wt, ["log", "-1", "--format=%H%n%B"], env)
        if rc == 0 and message.strip():
            sha, _, body = message.partition("\n")
            hit = _trailer_hit(body)
            if hit:
                item = _ai_trailer(hit)
                item["reason"] = item["reason"].replace("BLOCKED", "FLAGGED") + " Amend the commit (git commit --amend) to drop the trailer."
                item["keys"] = ["ai_trailer|" + sha.strip()]
                findings.append(item)
    return findings
