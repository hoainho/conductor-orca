"""Deterministic worker-report acceptance gate and test-weakening detector."""
import codecs
import json
import os
import re
from array import array
from . import _native, _blood
from ._command import Command
import sys

from . import scope as scope_rules
from .common import load_json, load_yaml
from .schema import validate


TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|spec)/|[._-](test|spec)\.[A-Za-z0-9]+$|(^|/)test_[^/]+\.py$")
ASSERT_RE = re.compile(r"\bexpect\s*\(|\bassert\w*\b|\.should\b|\bto(?:Be|Equal|Throw|Match|Contain)\w*\s*\(|"
                       r"(?:^|[\s;])(?:it|test)\s*\(|\bt\.(?:Error|Fatal)f?\s*\(")
SKIP_RE = re.compile(r"\.(?:skip|only|todo)(?:\s*\.\s*[A-Za-z]+)*\s*(?:[(`]|(?://.*|/\*.*?\*/\s*)?$)|"
                     r"\b(?:xit|xdescribe|xtest)\s*\(|@pytest\.mark\.(?:skip|xfail)|@unittest\.skip|"
                     r"\bt\.Skip\s*\(|#\[ignore\]")
TEST_NAME_RE = re.compile(r"[._-](?:test|spec)\.[A-Za-z0-9]+$|^test_[^/]+\.py$|_test\.[A-Za-z0-9]+$")
COMMENT_RE = re.compile(r"^\s*(?://|#|/\*|\*|--|<!--)")
BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
HEADER_RE = re.compile(r'^diff --git ("(?:[^"\\]|\\.)*"|\S+) ("(?:[^"\\]|\\.)*"|\S+)$')


def _error(errors, code, message, **details):
    errors.append(dict({"code": code, "message": message}, **details))


def unquote_git_path(path):
    if len(path) >= 2 and path[0] == path[-1] == '"':
        return codecs.escape_decode(path[1:-1].encode("utf-8", "surrogateescape"))[0].decode("utf-8", "surrogateescape")
    return path


def header_path(line):
    rest = line[len("diff --git "):]
    match = HEADER_RE.match(line)
    if match and (match.group(1).startswith('"') or match.group(2).startswith('"')):
        return unquote_git_path(match.group(2))[2:]
    length = (len(rest) - 5) // 2
    if length > 0 and rest == "a/" + rest[2:2 + length] + " b/" + rest[2:2 + length]:
        return rest[2:2 + length]
    return unquote_git_path(match.group(2))[2:] if match else None


def _line_mask(body, tag):
    assertion = bool(ASSERT_RE.search(body))
    mask = (2 if assertion else 0) | int(assertion and not COMMENT_RE.match(body))
    if "*/" in body:
        mask |= 4
        if tag == "+":
            rest = BLOCK_COMMENT_RE.sub(" ", body.split("*/", 1)[1])
            if ASSERT_RE.search(rest) and not COMMENT_RE.match(rest):
                mask |= 8
            if SKIP_RE.search(rest):
                mask |= 16
    if tag == "+":
        if "/*" in body and "*/" not in body.split("/*", 1)[1]:
            mask |= 32
            if SKIP_RE.search(BLOCK_COMMENT_RE.sub("", body.split("/*", 1)[0])):
                mask |= 64
        elif SKIP_RE.search(BLOCK_COMMENT_RE.sub(" ", body)) or SKIP_RE.search(body):
            mask |= 128
    return mask


def quality_flags(patch):
    # The shared hook regexes tokenize lines. The native scanner owns
    # hunk state, block transitions, counts, path identity and flag order.
    names, ids, rows = [None], {}, array("Q")
    for line in patch.split("\n"):
        if line.startswith(("diff --git ", "rename from ", "rename to ")):
            if line.startswith("diff --git "):
                kind, path = 1, header_path(line)
            elif line.startswith("rename from "):
                kind, path = 2, unquote_git_path(line[12:])
            else:
                kind, path = 3, unquote_git_path(line[10:])
            if path is None:
                rows.extend((kind, 0, 0))
                continue
            if path not in ids:
                ids[path] = len(names)
                names.append(path)
            mask = int(bool(TEST_PATH_RE.search(path))) | (2 if TEST_NAME_RE.search(os.path.basename(path)) else 0)
            rows.extend((kind, ids[path], mask))
        elif line.startswith("deleted file mode"):
            rows.extend((4, 0, 0))
        elif line.startswith("@@"):
            rows.extend((5, 0, 0))
        elif not line.startswith(("---", "+++", "index ", "new file", "similarity", "rename ", "Binary")):
            tag = line[:1]
            rows.extend(({"-": 6, "+": 7, " ": 8}.get(tag, 0), 0, _line_mask(line[1:], tag)))
    records = array("Q", _native.findings(rows.tobytes(), len(ids)))
    flags = []
    for n in range(0, len(records), 4):
        kind, i, x, y = records[n:n+4]
        path = names[i]
        if kind == 1:
            flags.append(dict(kind="test_moved_out_of_tests", path=path, to=names[x]))
        elif kind == 2:
            flags.append(dict(kind="test_file_deleted", path=path))
        elif kind == 3:
            flags.append(dict(kind="assertions_removed", path=path, removed=x, added=y))
        elif kind == 4:
            flags.append(dict(kind="skip_or_only_added", path=path, count=x))
        else:
            raise RuntimeError("unknown native finding")
    return flags


def live_assertions(text):
    text = BLOCK_COMMENT_RE.sub(lambda match: "\n" * match.group(0).count("\n"), text)
    return sum(1 for line in text.splitlines() if ASSERT_RE.search(line) and not COMMENT_RE.match(line))


def _git(worktree, *args):
    import subprocess
    return subprocess.run(["git", "-C", worktree] + list(args), capture_output=True, text=True)


def _git_paths(worktree, description, *args):
    import subprocess
    result = subprocess.run(["git", "-C", worktree] + list(args), capture_output=True)
    if result.returncode:
        raise ValueError("%s failed: %s" %
                         (description, result.stderr.decode("utf-8", "replace").strip()[:300]))
    return [raw.decode("utf-8", "surrogateescape") for raw in result.stdout.split(b"\0") if raw]


def git_changes(worktree, base):
    """Return (all changed paths, untracked paths) without modifying the caller's index."""
    tracked = _git_paths(worktree, "git diff --name-only", "diff", "--name-only", "-z",
                         "--no-ext-diff", "--no-textconv", base)
    untracked = _git_paths(worktree, "git ls-files --others", "ls-files", "--others",
                           "--exclude-standard", "-z")
    return set(tracked) | set(untracked), untracked


def _untracked_test_flags(worktree, paths):
    flags = []
    placeholder = "tests/__untracked__.py"
    header = ("diff --git a/%s b/%s\nnew file mode 100644\n--- /dev/null\n+++ b/%s\n"
              % (placeholder, placeholder, placeholder))
    for path in paths:
        if not TEST_PATH_RE.search(path):
            continue
        current = os.path.join(worktree, path)
        if not os.path.isfile(current):
            continue
        with open(current, "rb") as handle:
            raw = handle.read()
        if b"\0" in raw:
            continue
        text = raw.decode("utf-8", "replace")
        patch = header + "@@ -0,0 +1,%d @@\n" % len(text.splitlines())
        patch += "\n".join("+" + line for line in text.split("\n"))
        for flag in quality_flags(patch):
            flag["path"] = path
            flags.append(flag)
    return flags


def _originals(worktree, base, paths):
    """Read raw blobs in one binary-safe request, including paths with LF."""
    if not paths:
        return []
    import subprocess
    requests = [os.fsencode(f"{base}:{path}") for path in paths]
    result = subprocess.run(["git", "-C", worktree, "cat-file", "--batch", "-Z"],
                            input=b"\0".join(requests) + b"\0", capture_output=True)
    if result.returncode:
        raise ValueError("git cat-file failed: %s" % result.stderr.decode("utf-8", "replace").strip()[:300])
    data, pos, blobs = result.stdout, 0, []
    for request in requests:
        boundary = data.index(b"\0", pos)
        header = data[pos:boundary]
        pos = boundary + 1
        if header == request + b" missing":
            blobs.append(None)
            continue
        _, kind, size = header.split(b" ")
        end = pos + int(size)
        if end < pos or data[end:end+1] != b"\0":
            raise ValueError("incomplete Git batch response")
        blobs.append(data[pos:end] if kind == b"blob" else None)
        pos = end + 1
    if pos != len(data):
        raise ValueError("unexpected Git batch response")
    return blobs


class _Report(Command):
    def __init__(self, argv=None, worker=None, spec=None, worktree=None, base=None, untracked=None):
        super().__init__(argv)
        self.worker, self.spec = worker, spec
        self.worktree, self.base, self.untracked = worktree, base, untracked
        self.errors, self.flags, self.reports = [], [], {}

    def result(self, verdict):
        return dict(schema_version=1, verdict=verdict, errors=self.errors, quality_flags=self.flags)

    def step(self, op, text, i, unused):
        if op == "read_json":
            self.worktree, self.base = self.args.worktree, self.args.base
            self.worker = load_json(self.args.report)
            return 1
        if op == "read_yaml":
            self.spec = load_yaml(self.args.spec)
            return 1
        if op == "schema":
            self.messages = validate(self.worker if text == "worker-report" else self.spec, text)
            return len(self.messages)
        if op == "issue":
            self.issue(text, i)
        elif op == "done":
            return self.worker.get("result") == "done"
        elif op == "reports":
            self.items = self.worker.get("criteria") or []
            return len(self.items)
        elif op == "duplicate":
            item = self.items[i]
            return self.reports.setdefault(item["id"], i) != i
        elif op == "criteria":
            self.criteria = self.spec.get("criteria") or []
            self.masks = _blood.evidence(self.criteria, {k: self.items[j] for k,j in self.reports.items()})
            return len(self.criteria)
        elif op == "mask":
            return self.masks[i]
        elif op == "bad_scope":
            self.scope = set(self.spec.get("files_in_scope") or [])
            self.reported = set(self.worker.get("files_changed") or [])
            self.bad, self.outside = scope_rules.evaluate(self.scope, self.reported)
            return len(self.bad)
        elif op == "outside":
            return len(self.outside)
        elif op == "removed":
            return self.worker.get("tests_removed") != 0
        elif op == "worktree":
            return bool(self.worktree)
        elif op == "base":
            return bool(self.base)
        elif op == "changes":
            actual, self.untracked = git_changes(self.worktree, self.base)
            self.missing = sorted(actual - self.reported)
            self.outside = scope_rules.evaluate(self.scope, self.missing)[1]
            return 1
        elif op == "missing":
            return len(self.missing)
        elif op == "failed":
            return len(self.errors)
        elif op == "flags":
            return len(self.flags)
        elif op == "diff_error":
            _error(self.errors, op, str(self.error))
            self.flags, self.error = [], None
        else:
            return self.git(op, i)

    def git(self, op, i):
        if op == "patch":
            diff = _git(self.worktree, "diff", "--find-renames", "--no-color", "--no-ext-diff",
                        "--no-textconv", self.base)
            if diff.returncode:
                raise ValueError("git diff failed: %s" % diff.stderr.strip()[:300])
            self.flags = quality_flags(diff.stdout)
            return 1
        if op == "tracked":
            names = _git_paths(self.worktree, "git diff --name-only", "diff", "--name-only", "-z",
                               "--no-ext-diff", "--no-textconv", self.base)
            already = {f["path"] for f in self.flags if f["kind"] == "assertions_removed"}
            self.names = [p for p in names if TEST_PATH_RE.search(p) and p not in already]
            return 1
        if op == "originals":
            self.blobs = _originals(self.worktree, self.base, self.names)
            return len(self.names)
        if op == "count_file":
            old = self.blobs[i]
            current = os.path.join(self.worktree, self.names[i])
            if old is None or not os.path.isfile(current):
                return 0
            with open(current, "rb") as handle:
                new = handle.read().decode("utf-8", "replace")
            self.delta = live_assertions(old.decode("utf-8", "replace")) - live_assertions(new)
            return self.delta > 0
        if op == "whole_file":
            self.flags.append(dict(kind="assertions_removed", path=self.names[i],
                                   removed=self.delta, added=0, how="whole-file count"))
        elif op == "others":
            if self.untracked is None:
                self.untracked = _git_paths(self.worktree, "git ls-files --others", "ls-files",
                                            "--others", "--exclude-standard", "-z")
            return len(self.untracked)
        elif op == "untracked":
            self.flags.extend(_untracked_test_flags(self.worktree, (self.untracked[i],)))
        else:
            raise RuntimeError(op)

    def issue(self, code, i):
        def add(message, **details):
            _error(self.errors, code, message, **details)
        if code in ("report_schema", "spec_schema"):
            add(self.messages[i])
        elif code == "result_not_done":
            add("worker result is %r, not done" % self.worker.get("result"))
        elif code == "criterion_duplicate":
            key = self.items[i]["id"]
            add("criterion %s appears more than once" % key, criterion=key)
        elif code in ("criterion_missing", "criterion_not_met", "red_not_failing", "green_not_passing"):
            key = self.criteria[i]["id"]
            if code == "criterion_not_met":
                message = "criterion %s status is %s" % (key, self.items[self.reports[key]].get("status"))
            else:
                message = {"criterion_missing": "criterion %s is missing",
                           "red_not_failing": "unit criterion %s lacks non-zero red evidence",
                           "green_not_passing": "unit criterion %s lacks zero-exit green evidence"}[code] % key
            add(message, criterion=key)
        elif code == "invalid_scope":
            add("files_in_scope has entries that are not canonical repo-relative paths: %s"
                % ", ".join(self.bad[:5]), entries=self.bad)
        elif code == "file_out_of_scope":
            add("changed file %s is outside files_in_scope" % self.outside[i], path=self.outside[i])
        elif code == "tests_removed":
            add("tests_removed must be zero", count=self.worker.get("tests_removed"))
        elif code == "base_required":
            add("--base is required with --worktree")
        elif code == "actual_outside":
            code = "file_out_of_scope"
            add("actual Git change %s is outside files_in_scope" % self.outside[i], path=self.outside[i], source="git")
        elif code == "file_not_reported":
            add("actual Git change %s is missing from files_changed" % self.missing[i], path=self.missing[i])
        elif code == "test_weakening":
            flag = self.flags[i]
            add("%s in %s" % (flag["kind"], flag.get("path", "?")), flag=flag)
        else:
            raise RuntimeError(code)


def test_weakening_flags(worktree, base, untracked=None):
    host = _Report(worktree=worktree, base=base, untracked=untracked)
    _native.workflow(3, host)
    if host.error is not None:
        raise host.error
    return host.flags


def check_report(worker_report, task_spec, worktree=None, base=None):
    host = _Report(worker=worker_report, spec=task_spec, worktree=worktree, base=base)
    _native.workflow(2, host)
    if host.error is not None:
        raise host.error
    return host.result("fail" if host.errors else "pass")


def main(argv=None):
    return _native.workflow(1, _Report(argv))


if __name__ == "__main__":
    sys.exit(main())
