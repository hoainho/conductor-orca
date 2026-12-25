"""Pull code-only Git backups and raw worktree overlays over SSH.

The source runs this file from stdin in isolated Python. Only the functions above
`source_main` and their shared helpers run there; neither Git nor Python installs
anything on the source. Git objects and uncommitted bytes take separate paths.
"""

import argparse
import base64
import collections
import contextlib
import datetime
import errno
import fcntl
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid


GIT = ("git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c",
       "core.hooksPath=/dev/null", "-c", "maintenance.auto=false", "-c", "fetch.fsckObjects=true")
FETCH_TIMEOUT = 6 * 60 * 60
SSH = ("ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
       "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", "-o",
       "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes")
UPLOAD = ('env -i PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null '
          'GIT_ALLOW_PROTOCOL= GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1 '
          'git --no-optional-locks -c core.hooksPath=/dev/null '
          '-c uploadpack.hideRefs=refs/orca -c uploadpack.allowAnySHA1InWant=true '
          'upload-pack --strict --timeout=600')
HEADS = ("refs/heads/", "refs/tags/")
PRIVATE = "refs/standby/"
FILE_MODES = {"100644", "100755", "120000"}
MODES = FILE_MODES | {"160000"}
LINK_MODE = 0o755 if sys.platform == "darwin" else 0o777
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
HOST = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9.-]*\Z")
STAMP = re.compile(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{12}\Z")
SECRET = (".env*", "*.pem", "*.key", "*.p12", "id_*", "*credentials*", "*token*",
          "wp-config.php", "*.ovpn", "*cookie*")
STATE = (".conductor", ".conductor-orca", ".orca", ".omp", ".claude", ".codex",
         ".config", ".ssh", ".gnupg", ".aws", ".kube", ".netrc", ".gitleaks*",
         "bots", "bot-folders", "nanobrain", "nano-brain", ".nano-brain", "*keychain*",
         "login data", "local storage", "session storage", "sessions", "chat-history",
         "transcripts", "*.db", "*.db-*", "*.sqlite*", "*.duckdb*", "*.mdb", "*.realm")
RULE_SKIPS = {"secret-name", "excluded-state", "gitleaks"}
SKIP_REASONS = RULE_SKIPS | {"too-large", "nested-repository", "unsupported-type",
                             "overlaps-skipped-path", "case-collision", "submodule-changed"}
EXPECTED = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, subprocess.SubprocessError)


class Failure(ValueError):
    """A diagnostic safe to return without echoing command output or file content."""


class Unreachable(Failure):
    """The SSH connection is gone; do not retry it in this run."""


class Changed(Failure):
    def __init__(self, path):
        super().__init__("source changed during copy")
        self.path = path


def require(condition, message):
    if not condition:
        raise Failure(message)


def error_text(exc, default):
    return str(exc) if isinstance(exc, Failure) else default


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def is_oid(oid, width):
    return isinstance(oid, str) and bool(re.fullmatch(r"[a-f0-9]{%d}" % width, oid))


def absolute(path):
    require(isinstance(path, str) and path.startswith("/") and "\0" not in path
            and ".." not in path.split("/"), "invalid absolute path")
    return path


def mac_name(component):
    # HFS+ ignores format characters in names, including spellings of .git.
    return "".join(c for c in unicodedata.normalize("NFD", component).casefold()
                   if unicodedata.category(c) != "Cf")


def parts(path):
    require(isinstance(path, str) and "\0" not in path, "invalid file path")
    names = path.split("/")
    require(all(mac_name(n) not in {"", ".", "..", ".git", "git~1"} for n in names),
            "unsafe file path")
    return names


def ref_allowed(ref, tags=True):
    prefixes = HEADS if tags else HEADS[:1]
    require(isinstance(ref, str) and ref.startswith(prefixes) and
            not re.search(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{", ref) and not ref.endswith(".")
            and all(p and not p.startswith(".") and not p.endswith(".lock") for p in ref.split("/")),
            "invalid Git ref")
    return ref


def git_env(source=False, transport="", ssh=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL=transport, GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    if not source:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    if ssh is not None:
        env.update(GIT_SSH_COMMAND=shlex.join(ssh), GIT_SSH_VARIANT="ssh")
    return env


def run(argv, *, env=None, data=None, cwd=None, timeout=60, accepted=(0,), label="command",
        warnings=None, progress=False):
    options = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    try:
        if progress:
            return run_fetch(argv, cwd, env, data, timeout, label, warnings)
        stderr = subprocess.PIPE if warnings is not None else subprocess.DEVNULL
        proc = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=stderr,
                              timeout=timeout, **options)
    except subprocess.TimeoutExpired:
        raise Failure(label + " timed out") from None
    except OSError:
        raise Failure(label + " could not start") from None
    if warnings is not None and any(line.lower().startswith(b"warning:") for line in proc.stderr.splitlines()):
        warnings.add(label + " warned")
    require(proc.returncode in accepted, label + " failed")
    return proc.stdout


def run_fetch(argv, cwd, env, data, timeout, label, warnings):
    # Stream numeric Git progress, not arbitrary remote sideband messages.
    with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, start_new_session=True, text=True,
                          encoding="utf-8", errors="replace") as proc:
        def drain():
            for line in iter(lambda: proc.stderr.readline(4096), ""):
                line = line.rstrip()
                if re.fullmatch(r"(?:remote: )?(?:(?:Enumerating|Counting|Compressing|Receiving) objects|"
                                r"Resolving deltas): (?:[0-9 ()%,./|]|done|[KMG]iB|s)+\.?", line):
                    print(line, file=sys.stderr, flush=True)
                elif re.match(r"(?:remote: )?warning:", line, re.IGNORECASE):
                    warnings.add("git fetch warned")

        reader = threading.Thread(target=drain)
        reader.start()
        try:
            with proc.stdin as stream:
                with contextlib.suppress(BrokenPipeError):
                    stream.write(data.decode("ascii"))
                    stream.flush()
            require(proc.wait(timeout=timeout) == 0, label + " failed")
        finally:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            reader.join()
    return b""


def git(cwd, *args, source=False, transport="", ssh=None, **kwargs):
    sync = () if source else ("-c", "core.fsync=all")
    return run((*GIT, *sync, *args), cwd=cwd, env=git_env(source, transport, ssh),
               label="git " + args[0], **kwargs)


def git_line(cwd, *args, **kwargs):
    return os.fsdecode(git(cwd, *args, **kwargs).removesuffix(b"\n"))


def refs(cwd, prefixes, **kwargs):
    result = {}
    for line in git(cwd, "for-each-ref", "--format=%(refname) %(objectname)", *prefixes,
                    **kwargs).split(b"\n"):
        if line:
            name, oid = os.fsdecode(line).split(" ")
            result[name] = oid
    return result


def source_inventory(path, warnings):
    options = {"source": True, "warnings": warnings}
    common = git_line(path, "rev-parse", "--path-format=absolute", "--git-common-dir", **options)
    fmt = git_line(path, "rev-parse", "--show-object-format", **options)
    require(git_line(path, "rev-parse", "--is-shallow-repository", **options) == "false",
            "shallow source repositories are not supported")
    trees = []
    record = {}
    for field in git(path, "worktree", "list", "--porcelain", "-z", **options).split(b"\0"):
        key, _, value = os.fsdecode(field).partition(" ")
        if key:
            record[key] = value
        elif record:
            if "bare" not in record:
                head = record.get("HEAD", "")
                trees.append({"path": record["worktree"], "head": head if head.strip("0") else None,
                              "branch": record.get("branch"), "prunable": "prunable" in record})
            record = {}
    return {"common": common, "format": fmt, "refs": refs(path, HEADS, **options), "trees": trees,
            "stashes": len(git(path, "stash", "list", "--format=%H", **options).splitlines())}


def head_tree(cwd, head, **kwargs):
    result = {}
    if head:
        for item in git(cwd, "ls-tree", "-rz", head, **kwargs).split(b"\0"):
            if item:
                meta, path = os.fsdecode(item).split("\t", 1)
                mode, _, oid = meta.split(" ")
                parts(path)
                result[path] = (0, mode, oid)
    return result


def index_tree(raw):
    result = collections.defaultdict(list)
    for item in raw.split(b"\0"):
        if item:
            meta, path = os.fsdecode(item).split("\t", 1)
            mode, oid, stage = meta.split(" ")
            parts(path)
            result[path].append((int(stage), mode, oid))
    return result


def worktree_metadata(path, options):
    return (git_line(path, "rev-parse", "--verify", "HEAD", accepted=(0, 128), **options) or None,
            git_line(path, "symbolic-ref", "-q", "HEAD", accepted=(0, 1), **options) or None,
            git(path, "ls-files", "--stage", "-z", **options),
            git(path, "ls-files", "--others", "--exclude-standard", "-z", **options))


@contextlib.contextmanager
def directory_at(root, dirs, *, create=False):
    """Never traverse a symlink, even if a file's parent changes while open."""
    fd = os.dup(root)
    try:
        for name in dirs:
            created = False
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, 0o700, dir_fd=fd)
                    created = True
            child = os.open(name, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            if created:
                os.fchmod(fd, 0o755)
        yield fd
    finally:
        os.close(fd)


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def observe(root, path, limit, base, algorithm):
    """Return identity and raw data; never open oversized untracked files or link targets."""
    *dirs, name = parts(path)
    mark = None
    try:
        with directory_at(root, dirs) as fd:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            mark = fingerprint(info)
            if limit is None or stat.S_ISDIR(info.st_mode):
                return mark, None, None
            permissions = stat.S_IMODE(info.st_mode) & 0o777
            if stat.S_ISLNK(info.st_mode):
                mode, data = "120000", os.fsencode(os.readlink(name, dir_fd=fd))
                if len(data) > limit:
                    return mark, None, "too-large"
            elif stat.S_ISREG(info.st_mode):
                mode = "100755" if permissions & stat.S_IXUSR else "100644"
                large = info.st_size > limit
                if large and (not base or base[1] != mode):
                    return mark, None, "too-large"
                handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(handle, "rb") as stream:
                    if fingerprint(os.fstat(handle)) != mark:
                        raise Changed(path)
                    if large:
                        h = hashlib.new(algorithm, b"blob %d\0" % info.st_size)
                        remaining = info.st_size
                        while remaining:
                            chunk = stream.read(min(remaining, 1 << 20))
                            if not chunk:
                                raise Changed(path)
                            h.update(chunk)
                            remaining -= len(chunk)
                        data = None
                        result = None if h.hexdigest() == base[2] else "too-large"
                    else:
                        data = stream.read(limit + 1)
                        result = None
                    if fingerprint(os.fstat(handle)) != mark or (not large and len(data) != info.st_size):
                        raise Changed(path)
                if large:
                    return mark, None, result
            else:
                return mark, None, "unsupported-type"
            if fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)) != mark:
                raise Changed(path)
            return mark, (mode, permissions, data), None
    except OSError as exc:
        if exc.errno in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
            if mark is not None:
                raise Changed(path) from None
            return None, None, None
        raise


def excluded(path):
    for name in parts(path):
        name = mac_name(name)
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET):
            return "secret-name"
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in STATE):
            return "excluded-state"
    return None


def scan(scanner, data):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GITLEAKS_")}
    try:
        proc = subprocess.run([scanner, "stdin", "--redact=100", "--exit-code=42", "--no-banner",
                               "--ignore-gitleaks-allow", "--gitleaks-ignore-path", os.devnull],
                              cwd="/", env=env, input=data, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise Failure("gitleaks could not screen the worktree") from None
    require(proc.returncode in (0, 42), "gitleaks could not screen the worktree")
    return "gitleaks" if proc.returncode == 42 else None


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def collides(path, skipped, parents):
    return path in skipped or path in parents or any(
        path[:i] in skipped for i, char in enumerate(path) if char == "/")


def source_snapshot(path, common, limit, algorithm, warnings):
    options = {"source": True, "warnings": warnings}
    actual = git_line(path, "rev-parse", "--path-format=absolute", "--git-common-dir", **options)
    top = git_line(path, "rev-parse", "--show-toplevel", **options)
    require(os.path.realpath(actual) == os.path.realpath(common) and os.path.realpath(path) ==
            os.path.realpath(top), "worktree no longer belongs to repository")
    for attempt in range(2):
        try:
            snapshot = collect(path, limit, algorithm, options)
            return {"snapshot": snapshot, "retried": bool(attempt)}
        except Changed as exc:
            if attempt:
                return {"changed": exc.path}


def collect(root, limit, algorithm, options):
    metadata = worktree_metadata(root, options)
    head, branch, index_raw, other = metadata
    base = head_tree(root, head, **options)
    index = index_tree(index_raw)
    untracked = set(os.fsdecode(p) for p in other.split(b"\0") if p)
    staged, working, skipped, marks = {}, {}, {}, {}
    for nested in sorted(p for p in untracked if p.endswith("/")):
        parts(nested[:-1])
        skipped[nested[:-1]] = excluded(nested[:-1]) or "nested-repository"
        untracked.remove(nested)
    fd = os.open(root, DIR_FLAGS)
    try:
        for path in sorted(set(base) | index.keys() | untracked):
            entries = index.get(path, [])
            before = base.get(path)
            normal = entries[0] if entries and entries[0][0] == 0 else None
            reason = excluded(path) if path in untracked and not (before or entries) else None
            if reason:
                skipped[path] = reason
                continue
            if (before and before[1] == "160000") or any(entry[1] == "160000" for entry in entries):
                if entries != [before] or submodule_dirty(fd, root, path, normal[2], limit, options):
                    skipped[path] = "submodule-changed"
                continue
            if entries != ([before] if before else []):
                changes = []
                for stage, mode, oid in entries:
                    data = None
                    if mode != "160000" and (not before or oid != before[2]):
                        reason = blob_reason(root, oid, limit, options)
                        if reason:
                            break
                        data = git(root, "cat-file", "blob", oid, **options)
                    changes.append([stage, mode, oid, encoded(data) if data is not None else None])
                if reason:
                    skipped[path] = reason
                else:
                    staged[path] = changes
            if not entries and path not in untracked:
                continue
            mark, captured, problem = observe(fd, path, limit, normal, algorithm)
            marks[path] = mark
            if problem:
                skipped.setdefault(path, reason or problem)
            elif captured is None:
                if mark is None or stat.S_ISDIR(mark[2]):
                    if normal:
                        working[path] = None
            else:
                mode, permissions, data = captured
                usual_mode = {"120000": LINK_MODE, "100755": 0o755}.get(mode, 0o644)
                if normal and mode == normal[1] and permissions == usual_mode:
                    h = hashlib.new(algorithm, b"blob %d\0" % len(data))
                    h.update(data)
                    if h.hexdigest() == normal[2]:
                        continue
                if path not in skipped:
                    working[path] = [mode, permissions, encoded(data)]
        if worktree_metadata(root, options) != metadata:
            raise Changed("(Git index, HEAD or file list)")
        for path, mark in marks.items():
            if observe(fd, path, None, None, algorithm)[0] != mark:
                raise Changed(path)
        if fingerprint(os.fstat(fd))[:2] != fingerprint(os.stat(root, follow_symlinks=False))[:2]:
            raise Changed("(worktree root)")
    finally:
        os.close(fd)
    snapshot = {"head": head, "branch": branch, "staged": staged, "working": working, "skipped": skipped}
    suppress_skipped(snapshot)
    return snapshot


def submodule_dirty(fd, root, path, expected, limit, options):
    # Do not use status/diff: checking a dirty submodule that way can run its
    # clean filters. Use the same read-only metadata and raw-file comparison.
    try:
        with directory_at(fd, parts(path)) as child:
            os.stat(".git", dir_fd=child, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return False  # not initialized
    sub = os.path.join(root, path)
    head = git_line(sub, "rev-parse", "--verify", "HEAD", **options)
    if head != expected:
        return True
    algorithm = git_line(sub, "rev-parse", "--show-object-format", **options)
    snapshot = collect(sub, limit, algorithm, options)
    return any(snapshot[key] for key in ("staged", "working", "skipped"))


def suppress_skipped(snapshot):
    staged, working, skipped = (snapshot[key] for key in ("staged", "working", "skipped"))
    # Skipping one side of a file/directory transition must not create an
    # impossible checkout or leave the opposite side looking complete.
    suppressed = set(skipped)
    while True:
        parents = {p[:i] for p in suppressed for i, c in enumerate(p) if c == "/"}
        overlapping = {p for p in staged.keys() | working.keys() if collides(p, suppressed, parents)}
        if not overlapping:
            break
        for path in overlapping:
            staged.pop(path, None)
            working.pop(path, None)
            skipped.setdefault(path, "overlaps-skipped-path")
        suppressed.update(overlapping)


def blob_reason(root, oid, limit, options):
    size = int(git(root, "cat-file", "-s", oid, **options))
    return "too-large" if size > limit else None


def source_main(argv):
    _, path, limit = argv
    warnings = set()
    try:
        item = source_inventory(path, warnings)
    except EXPECTED as exc:
        print(wire({"error": error_text(exc, "source inventory failed")}).decode("ascii"), flush=True)
        return
    print(wire(dict(item, warnings=sorted(warnings))).decode("ascii"), flush=True)
    for tree in item["trees"]:
        path = tree["path"]
        warnings.clear()
        try:
            if tree["prunable"] or not os.path.lexists(path):
                result = {"prunable": True}
            else:
                result = source_snapshot(path, item["common"], int(limit), item["format"], warnings)
        except EXPECTED as exc:
            result = {"error": error_text(exc, "worktree capture failed")}
        print(wire(dict(result, warnings=sorted(warnings))).decode("ascii"), flush=True)


# Destination side. Only validated paths, object IDs and known formats cross the
# boundary into Git refs, the filesystem, or the recovery index.


class SourceConnection:
    def __init__(self, host, socket):
        self.host = host
        self.master = (*SSH, "-S", str(socket).replace("%", "%%"))
        # Without this, ssh falls back to opening a new connection when the
        # control socket disappears between requests.
        self.client = (*self.master, "-o", "ControlMaster=no", "-o", "ProxyCommand=false")
        self.dead = False
        self.program = Path(__file__).read_bytes()

    def __enter__(self):
        try:
            run((*self.master, "-M", "-N", "-f", "-o", "ControlPersist=60", "--", self.host),
                timeout=20, label="SSH connection")
        except Failure as exc:
            raise Unreachable(str(exc)) from None
        return self

    def __exit__(self, *_):
        with contextlib.suppress(Failure):
            run((*self.master, "-O", "exit", "--", self.host), timeout=10, label="SSH close")

    def unavailable(self):
        if not self.dead:
            try:
                run((*self.master, "-O", "check", "--", self.host), timeout=10, label="SSH check")
            except Failure:
                self.dead = True
        return self.dead

    @contextlib.contextmanager
    def capture(self, path, limit):
        command = shlex.join(("python3", "-I", "-B", "-", "capture", path, str(limit)))
        with subprocess.Popen((*self.client, "--", self.host, command), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                proc.stdin.write(self.program)
                proc.stdin.close()
                responses = (json.loads(line) for line in proc.stdout)
                yield responses
                require(next(responses, None) is None, "unexpected SSH source response")
                if proc.wait(timeout=30) != 0:
                    raise EOFError
            except (BrokenPipeError, StopIteration, EOFError):
                if proc.poll() == 255 or self.unavailable():
                    self.dead = True
                    raise Unreachable("SSH connection lost") from None
                raise Failure("SSH source read failed") from None
            finally:
                if proc.poll() is None:
                    proc.kill()


def inventory(item):
    require(isinstance(item, dict), "invalid source inventory")
    if "error" in item:
        message = "shallow source repositories are not supported"
        raise Failure(message if item["error"] == message else "source inventory failed")
    require(item["format"] in {"sha1", "sha256"}, "unsupported Git object format")
    width = 40 if item["format"] == "sha1" else 64
    absolute(item["common"])
    for ref, oid in item["refs"].items():
        ref_allowed(ref)
        require(is_oid(oid, width), "invalid source object ID")
    paths = set()
    for tree in item["trees"]:
        path = absolute(tree["path"])
        require(path not in paths and path.rstrip("/"), "invalid worktree path")
        paths.add(path)
        if tree["head"] is not None:
            require(is_oid(tree["head"], width), "invalid worktree HEAD")
        if tree["branch"] is not None:
            ref_allowed(tree["branch"], tags=False)
    counts = collections.Counter(Path(path).name for path in paths)
    for tree in item["trees"]:
        path = tree["path"]
        tree["id"] = digest(os.fsencode(path))
        name = Path(path).name
        tree["name"] = name if counts[name] == 1 else path
    return item, width


def decode_blob(text, limit, *, symlink=False):
    require(isinstance(text, str) and len(text) <= 4 * ((limit + 2) // 3), "invalid snapshot blob size")
    data = base64.b64decode(text, validate=True)
    require(len(data) <= limit and (not symlink or (data and b"\0" not in data)), "invalid snapshot blob")
    return data


def validate_snapshot(snapshot, width, limit):
    require(set(snapshot) == {"head", "branch", "staged", "working", "skipped"}, "invalid snapshot fields")
    head, branch = snapshot["head"], snapshot["branch"]
    require(head is None or is_oid(head, width), "invalid snapshot HEAD")
    require(head or branch, "snapshot has no HEAD or branch")
    if branch is not None:
        ref_allowed(branch, tags=False)
    for path, reason in snapshot["skipped"].items():
        parts(path)
        require(reason in SKIP_REASONS, "invalid skip reason")
    for path, entries in snapshot["staged"].items():
        parts(path)
        require(isinstance(entries, list), "invalid staged overlay")
        stages = set()
        for stage, mode, oid, blob in entries:
            require(type(stage) is int and 0 <= stage <= 3 and stage not in stages and mode in MODES
                    and is_oid(oid, width), "invalid staged entry")
            stages.add(stage)
            if blob is not None:
                require(mode in FILE_MODES, "invalid staged file")
                data = decode_blob(blob, limit, symlink=mode == "120000")
                algorithm = "sha1" if width == 40 else "sha256"
                h = hashlib.new(algorithm, b"blob %d\0" % len(data))
                h.update(data)
                require(h.hexdigest() == oid, "snapshot blob does not match Git index")
        require(0 not in stages or len(stages) == 1, "mixed index stages")
    for path, entry in snapshot["working"].items():
        parts(path)
        if entry is not None:
            mode, permissions, blob = entry
            require(mode in FILE_MODES and type(permissions) is int and 0 <= permissions <= 0o777,
                    "invalid worktree entry")
            decode_blob(blob, limit, symlink=mode == "120000")
    return snapshot


def screen_snapshot(snapshot, scanner, limit):
    staged, working, skipped = (snapshot[key] for key in ("staged", "working", "skipped"))
    for path in staged.keys() | working.keys():
        blobs = [entry[3] for entry in staged.get(path, ()) if entry[3] is not None]
        if working.get(path) is not None:
            blobs.append(working[path][2])
        if any(scan(scanner, decode_blob(blob, limit)) for blob in blobs):
            skipped[path] = "gitleaks"
    suppress_skipped(snapshot)


def path_type(path, *, directory=False):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    require((stat.S_ISDIR if directory else stat.S_ISREG)(mode), "unexpected backup path type")
    return True


def ensure_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    path_type(path, directory=True)


def read_json(path):
    if path_type(path):
        with path.open("rb") as stream:
            return json.load(stream)
    return None


def remove_pending(path):
    for child in path.iterdir():
        if re.fullmatch(r"\.pending-[a-z0-9_]{8}", child.name) and stat.S_ISDIR(child.lstat().st_mode):
            shutil.rmtree(child)


def sync_dir(path):
    fd = os.open(path, DIR_FLAGS)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_synced(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def write_atomic(path, data):
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=path.parent) as temp:
        new = Path(temp) / "data"
        write_synced(new, data)
        sync_dir(new.parent)
        new.replace(path)
        sync_dir(path.parent)


def load_report(base, identity):
    if not path_type(base, directory=True):
        return {}
    damaged = False
    for name in ("report.json", "recovery.json"):
        try:
            report = read_json(base / name)
            if report is None:
                continue
            require(type(report.get("ok")) is bool and isinstance(report.get("worktrees"), dict)
                    and isinstance(report.get("source"), list), "invalid backup report")
            require(report.get("primary") is None or report["primary"] in report["worktrees"],
                    "invalid primary worktree")
            require(all(is_oid(key, 64) and type(row.get("active")) is bool
                        for key, row in report["worktrees"].items()), "invalid report worktree")
        except EXPECTED:
            damaged = True
            continue
        require(report["source"] == identity, "backup belongs to a different source")
        return report
    require(not damaged, "no readable backup report")
    return {}


def publish_report(base, report):
    data = wire(report)
    write_atomic(base / "recovery.json", data)
    write_atomic(base / "report.json", data)


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex[:12]


@contextlib.contextmanager
def lock(root, *, readers=False, shared=False):
    name = ".read.lock" if readers else ".pull.lock"
    fd = os.open(root / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "invalid backup lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not readers:
                raise Failure("another pull holds the lock") from None
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def check_space(config):
    path = config["destination_root"]
    while not path.exists():
        path = path.parent
    require(shutil.disk_usage(path).free >= config["min_free_gb"] * 1024**3, "insufficient free space")


def update_refs(mirror, commands):
    if commands:
        git(mirror, "update-ref", "--no-deref", "--stdin",
            data=os.fsencode("\n".join(commands) + "\n"))


def object_types(mirror, oids):
    oids = sorted(set(oids))
    if not oids:
        return {}
    data = ("\n".join(oids) + "\n").encode("ascii")
    output = git(mirror, "cat-file", "--batch-check=%(objectname) %(objecttype)", data=data)
    return dict(line.split() for line in output.decode("ascii").splitlines())


def fetch_objects(mirror, connection, common, oids, warnings):
    known = object_types(mirror, oids)
    missing = sorted(oid for oid, kind in known.items() if kind == "missing")

    def fetch(batch):
        try:
            # No destination refs: a rejected pack cannot move a recovery ref.
            git(mirror, "fetch", "--progress", "--no-tags", "--no-recurse-submodules",
                "--no-auto-maintenance", "--no-write-fetch-head", "--upload-pack=" + UPLOAD,
                "--stdin", connection.host + ":" + common, transport="ssh", ssh=connection.client,
                data=("\n".join(batch) + "\n").encode("ascii"), timeout=FETCH_TIMEOUT,
                warnings=warnings, progress=True)
        except Failure as exc:
            if connection.unavailable():
                return
            if len(batch) > 1 and not str(exc).endswith("timed out"):
                half = len(batch) // 2
                fetch(batch[:half])
                if not connection.dead:
                    fetch(batch[half:])

    if missing and not connection.dead:
        fetch(missing)
    return object_types(mirror, missing) | {oid: kind for oid, kind in known.items() if kind != "missing"}


def current_ref(ref):
    return PRIVATE + "current/" + digest(os.fsencode(ref))


def sync_refs(mirror, old, desired):
    now = stamp()
    commands = []
    pins = refs(mirror, (PRIVATE + "current/", PRIVATE + "worktrees/"))
    for ref in old.keys() | desired.keys():
        oid, target = old.get(ref), desired.get(ref)
        name = current_ref(ref) if ref.startswith(HEADS) else ref
        if oid != target:
            if oid and (not target or ref.startswith("refs/tags/") or oid.encode("ascii") not in
                        git(mirror, "merge-base", "--all", oid, target, accepted=(0, 1, 128)).splitlines()):
                if object_types(mirror, [oid])[oid] != "missing":
                    backup = PRIVATE + "backups/" + digest(os.fsencode(ref)) + "/" + now
                    commands.append(f"create {backup} {oid}")
            if not target:
                commands.append(f"delete {name}")
        if target and pins.get(name) != target:
            commands.append(f"update {name} {target}")
    update_refs(mirror, commands)


def ensure_mirror(repo_dir, algorithm):
    mirror = repo_dir / "mirror.git"
    if path_type(mirror, directory=True):
        require(git_line(mirror, "rev-parse", "--show-object-format") == algorithm, "Git object format changed")
    else:
        with tempfile.TemporaryDirectory(prefix=".pending-", dir=repo_dir) as name:
            temp = Path(name) / "mirror.git"
            git(repo_dir, "init", "--bare", "--template=", "--object-format=" + algorithm, str(temp))
            temp.rename(mirror)
            sync_dir(repo_dir)
    return mirror


def snapshot_dir(repo_dir, tree_id):
    require(is_oid(tree_id, 64), "invalid worktree ID")
    parent = repo_dir / "snapshots"
    path_type(parent, directory=True)
    return parent / tree_id


def save_snapshot(repo_dir, mirror, tree_id, old, snapshot):
    path = snapshot_dir(repo_dir, tree_id)
    ensure_dir(path.parent)
    ensure_dir(path)
    remove_pending(path)
    data = wire(snapshot)
    current = old.get("snapshot")
    if current:
        require(bool(STAMP.fullmatch(current)), "invalid snapshot ID")
        previous = path / current / "snapshot.json"
        if path_type(previous.parent, directory=True) and path_type(previous) and previous.read_bytes() == data:
            return current, False
    name = stamp()
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=path) as temp:
        pending = Path(temp) / "snapshot"
        pending.mkdir(mode=0o700)
        write_synced(pending / "snapshot.json", data)
        sync_dir(pending)
        if snapshot["head"]:
            update_refs(mirror, [f"create {PRIVATE}snapshots/{tree_id}/{name} {snapshot['head']}"])
        pending.rename(path / name)
        sync_dir(path)
        sync_dir(path.parent)
        sync_dir(repo_dir)
    return name, True


def rotate(repo_dir, mirror, trees, config, warnings):
    keep_refs = set()
    for tree_id, row in trees.items():
        path = snapshot_dir(repo_dir, tree_id)
        if not path_type(path, directory=True):
            continue
        versions = sorted((p for p in path.iterdir() if STAMP.fullmatch(p.name)
                           and stat.S_ISDIR(p.lstat().st_mode)), reverse=True)
        keep = {p.name for p in versions[:config["keep_snapshots"]]} | {row.get("snapshot")}
        for version in versions:
            if version.name in keep:
                keep_refs.add(f"{PRIVATE}snapshots/{tree_id}/{version.name}")
            else:
                shutil.rmtree(version)
    expired = [ref for ref in refs(mirror, (PRIVATE + "snapshots/",)) if ref not in keep_refs]
    groups = collections.defaultdict(list)
    for ref in refs(mirror, (PRIVATE + "backups/",)):
        groups[ref.rsplit("/", 1)[0]].append(ref)
    expired.extend(ref for group in groups.values()
                   for ref in sorted(group, reverse=True)[config["keep_backup_refs"]:])
    # Retry a failed collection even if the expired pins are already gone.
    marker = repo_dir / ".gc-needed"
    if expired or path_type(marker):
        if not path_type(marker):
            write_atomic(marker, b"")
        update_refs(mirror, [f"delete {ref}" for ref in expired])
        git(mirror, "gc", "--prune=now", "--quiet", timeout=FETCH_TIMEOUT, warnings=warnings)
        marker.unlink()


def report_state(report):
    active = [row for row in report["worktrees"].values() if row["active"]]
    if report.get("error") or (active and not any(row.get("ok") or row.get("snapshot") for row in active)):
        return "failed"
    if (report.get("warnings") or report.get("stashes") or any(row.get("error") or
            row.get("warnings") or set(row.get("skipped", {}).values()) - RULE_SKIPS for row in active)):
        return "incomplete"
    return "good"


def pull_repo(config, repo, dry_run, connection, scanner, blocked=None):
    root = config["destination_root"]
    repo_dir = root / repo["name"]
    identity = [config["ssh_host"], repo["path"]]
    report = {"source": identity, "last_good": None, "worktrees": {}}
    report.update(load_report(repo_dir, identity))
    report.update(error=blocked, warnings=[], stashes=0)
    warnings = set()
    trees = report["worktrees"]
    started = time.time()
    item = None
    captured = {}
    queued = repo_dir / "overlays"
    if not dry_run:
        ensure_dir(repo_dir)
        remove_pending(repo_dir)
    try:
        if not blocked:
            with connection.capture(repo["path"], config["file_limit"]) as responses:
                info, width = inventory(next(responses))
                item = info
                warnings.update(item["warnings"])
                report["stashes"] = item["stashes"]
                for row in trees.values():
                    row.update(active=False, prunable=False)
                for tree in item["trees"]:
                    row = trees.setdefault(tree["id"], {})
                    row.update(name=tree["name"], path=tree["path"], active=True, prunable=False,
                               ok=False, skipped={}, warnings=[], changed=None, error="worktree capture interrupted")
                active = []
                for tree in item["trees"]:
                    key = tree["id"]
                    row = trees[key]
                    response = next(responses)
                    taken_at = time.time()
                    row["warnings"] = response.get("warnings", [])
                    if response.get("prunable"):
                        row.update(active=False, prunable=True, error=None)
                        continue
                    active.append(key)
                    try:
                        if "changed" in response:
                            parts(response["changed"])
                            row.update(error="source changed during both copy attempts", changed=response["changed"])
                            continue
                        if "error" in response:
                            row["error"] = "source worktree capture failed"
                            continue
                        snapshot = validate_snapshot(response["snapshot"], width, config["file_limit"])
                        screen_snapshot(snapshot, scanner, config["file_limit"])
                        envelope = {"snapshot": snapshot, "captured_at": taken_at}
                        if not dry_run:
                            check_space(config)
                            ensure_dir(queued)
                            write_atomic(queued / (key + ".json"), wire(envelope))
                            sync_dir(repo_dir)
                        captured[key] = envelope
                        row.update(skipped=snapshot["skipped"], retried=response.get("retried") is True,
                                   ok=True, error=None)
                    except EXPECTED as exc:
                        row["error"] = error_text(exc, "worktree capture failed")
                report["primary"] = active[0] if active else report.get("primary")
    except EXPECTED as exc:
        report["error"] = error_text(exc, "repository capture failed")

    mirror = None
    if item is not None and not dry_run:
        try:
            check_space(config)
            mirror = ensure_mirror(repo_dir, item["format"])
            old_refs = report.get("refs")
            if old_refs is None:
                old_refs = refs(mirror, HEADS)  # migrate the old layout
            old = old_refs | refs(mirror, (PRIVATE + "worktrees/",))
            desired = dict(item["refs"])
            for tree in item["trees"]:
                key = tree["id"]
                row = trees[key]
                if not row["active"]:
                    continue
                if key not in captured and path_type(queued, directory=True):
                    with contextlib.suppress(*EXPECTED):
                        cached = read_json(queued / (key + ".json"))
                        validate_snapshot(cached["snapshot"], width, config["file_limit"])
                        captured[key] = cached
                head = tree["head"]
                if key in captured and not row["error"]:
                    head = captured[key]["snapshot"]["head"]
                if head:
                    desired[PRIVATE + "worktrees/" + key] = head
            wants = set(desired.values()) | {record["snapshot"]["head"] for record in captured.values()}
            have = fetch_objects(mirror, connection, item["common"], wants - {None}, warnings)
            if connection.dead:
                report["error"] = "SSH connection lost"
            current = {}
            for ref, oid in desired.items():
                kind = have.get(oid)
                if kind == "commit" or (ref.startswith("refs/tags/") and kind in {"tag", "tree", "blob"}):
                    current[ref] = oid
                else:
                    warnings.add("Git objects unavailable")
                    if ref in old and object_types(mirror, [old[ref]])[old[ref]] != "missing":
                        current[ref] = old[ref]
            sync_refs(mirror, old, current)
            report["refs"] = {ref: oid for ref, oid in current.items() if ref.startswith(HEADS)}
            bases = {}
            for key, record in captured.items():
                row, snapshot = trees[key], record["snapshot"]
                try:
                    base = readable_base(mirror, snapshot["head"], bases)
                    snapshot["skipped"].update({p: "case-collision" for p in collision_paths(base, snapshot)})
                    verified_checkout(mirror, base, snapshot)
                    name, created = save_snapshot(repo_dir, mirror, key, row, snapshot)
                    row.update(snapshot=name, created=created, skipped=snapshot["skipped"],
                               checksum=digest(wire(snapshot)), last_good=record["captured_at"])
                    (queued / (key + ".json")).unlink(missing_ok=True)
                except EXPECTED as exc:
                    row.update(ok=False, error=error_text(exc, "snapshot publication failed"))
        except EXPECTED as exc:
            report["error"] = error_text(exc, "repository publication failed")
    report["warnings"] = sorted(warnings)
    report["state"] = report_state(report)
    report["ok"] = report["state"] == "good"
    if not dry_run:
        if report["ok"]:
            report["last_good"] = min((row["last_good"] for row in trees.values() if row["active"]), default=started)
        publish_report(repo_dir, report)
        if mirror is not None:
            try:
                with lock(root, readers=True) as exclusive:
                    if exclusive:
                        # Legacy restores can still read the old refs until publication.
                        update_refs(mirror, [f"delete {ref}" for ref in refs(mirror, HEADS)])
                        rotate(repo_dir, mirror, trees, config, warnings)
            except EXPECTED as exc:
                report["error"] = error_text(exc, "rotation failed")
            if report["error"] or warnings != set(report["warnings"]):
                report.update(warnings=sorted(warnings), state=report_state(report))
                report["ok"] = report["state"] == "good"
                publish_report(repo_dir, report)
    return {"repo": repo["name"], **report}


def pull(config, dry_run):
    root = config["destination_root"]
    if not dry_run:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        path_type(root, directory=True)
    guard = contextlib.nullcontext() if dry_run else lock(root)
    with guard, contextlib.ExitStack() as stack:
        scanner = shutil.which("gitleaks")
        blocked, connection = None, None
        try:
            require(scanner, "gitleaks is required on the standby host")
            check_space(config)
            private = stack.enter_context(tempfile.TemporaryDirectory(prefix=".s-", dir=None if dry_run else root))
            connection = stack.enter_context(SourceConnection(config["ssh_host"], Path(private) / "s"))
        except EXPECTED as exc:
            blocked = error_text(exc, "could not prepare pull")
        rows = []
        for repo in config["repos"]:
            try:
                rows.append(pull_repo(config, repo, dry_run, connection, scanner, blocked))
                if connection is not None and connection.dead:
                    blocked = "SSH connection lost; repository not attempted"
            except EXPECTED as exc:
                rows.append({"repo": repo["name"], "ok": False, "state": "failed",
                             "error": error_text(exc, "repository pull failed")})
    print(wire({"dry_run": dry_run, "repos": rows}).decode("ascii"))
    return int(any(not row["ok"] for row in rows))


def status(config, as_json):
    rows = []
    now = time.time()
    root = config["destination_root"]
    with (lock(root, readers=True, shared=True) if path_type(root, directory=True) else contextlib.nullcontext()):
        for repo in config["repos"]:
            base = root / repo["name"]
            report = {}
            age = None
            try:
                report = load_report(base, [config["ssh_host"], repo["path"]])
                require(report, "no backup report")
                state = report.get("state", "good" if report["ok"] else "failed")
                last = report.get("last_good")
                require(last is None or (type(last) in (int, float) and math.isfinite(last) and last <= now),
                        "invalid last-good capture time")
                age = (now - last) / 60 if last is not None else None
                if state != "failed":
                    mirror = base / "mirror.git"
                    require(path_type(mirror, directory=True), "no Git mirror")
                    algorithm = git_line(mirror, "rev-parse", "--show-object-format")
                    width = 40 if algorithm == "sha1" else 64
                    current = report.get("refs", {})
                    have = object_types(mirror, current.values())
                    require(all(have[oid] != "missing" for oid in current.values()), "missing mirrored refs")
                    bases = {}
                    for key, row in report["worktrees"].items():
                        if row["active"] and (row.get("snapshot") or not row.get("error")):
                            snapshot = load_snapshot(base, key, row, width, config["file_limit"])
                            verified_checkout(mirror, readable_base(mirror, snapshot["head"], bases), snapshot)
                    if state == "good":
                        require(age is not None and age <= config["max_age_minutes"], "backup is stale")
            except EXPECTED as exc:
                state = "failed"
                report["error"] = error_text(exc, "could not verify backup copy")
            rows.append({**report, "repo": repo["name"], "age_minutes": age, "state": state, "ok": state == "good"})
    if as_json:
        print(wire({"repos": rows}).decode("ascii"))
    else:
        for row in rows:
            age = row["age_minutes"]
            details = ["no good copy" if age is None else f"{age:.1f} min since last good copy"]
            reasons = collections.Counter()
            skipped = collections.Counter()
            for tree in row.get("worktrees", {}).values():
                if tree.get("prunable"):
                    reasons["prunable worktree"] += 1
                if tree["active"]:
                    skipped.update(tree.get("skipped", {}).values())
                    reasons.update(tree.get("warnings", []))
                    if tree.get("error"):
                        reasons[tree["error"]] += 1
            reasons.update(row.get("warnings", []))
            if row.get("stashes"):
                reasons["stash not copied"] += row["stashes"]
            if row.get("error"):
                details.append(row["error"])
            count = sum(skipped.values())
            state = row["state"] + (f" with {count} skipped" if count else "")
            details.extend(f"{n} {reason}" for reason, n in sorted((reasons + skipped).items()))
            print(f"{row['repo']}: {state} ({'; '.join(details)})")
    return int(any(row["state"] != "good" for row in rows))


def load_snapshot(repo_dir, key, row, width, limit):
    sid = row.get("snapshot")
    require(isinstance(sid, str) and STAMP.fullmatch(sid), "no restorable worktree snapshot")
    directory = snapshot_dir(repo_dir, key)
    require(path_type(directory, directory=True) and path_type(directory / sid, directory=True), "missing snapshot")
    manifest = directory / sid / "snapshot.json"
    require(path_type(manifest), "missing snapshot")
    data = manifest.read_bytes()
    require(row.get("checksum") is None or digest(data) == row["checksum"], "snapshot checksum mismatch")
    return validate_snapshot(json.loads(data), width, limit)


def readable_base(mirror, head, bases):
    if head not in bases:
        if head:
            require(object_types(mirror, [head])[head] == "commit", "snapshot HEAD is not a readable commit")
        base = head_tree(mirror, head)
        oids = {oid for _, mode, oid in base.values() if mode in FILE_MODES}
        require(all(kind == "blob" for kind in object_types(mirror, oids).values()), "missing snapshot Git blob")
        bases[head] = base
    return bases[head]


def index_plan(base, snapshot):
    files = {path: (mode, None, oid) for path, (_, mode, oid) in base.items()}
    for path, entries in snapshot["staged"].items():
        files.pop(path, None)
        if entries and entries[0][0] == 0:
            _, mode, oid, _ = entries[0]
            files[path] = (mode, None, oid)
    return files


def overlay_working(files, snapshot):
    for path, entry in snapshot["working"].items():
        if entry is None:
            files.pop(path, None)
        else:
            files[path] = tuple(entry)


def path_conflicts(paths):
    groups = collections.defaultdict(set)
    prefixes, leaves = {}, {}
    for path in paths:
        names = parts(path)
        key = tuple(map(mac_name, names))
        leaves[key] = path
        for i in range(1, len(names) + 1):
            prefix = key[:i]
            spelling = tuple(names[:i])
            groups[prefix].add(path)
            if prefixes.setdefault(prefix, spelling) != spelling:
                prefixes[prefix] = None
    for key in leaves:
        if len(groups[key]) > 1 and prefixes[key] is not None:
            # Same literal component used as both a file and a directory.
            raise Failure("file or symlink overlaps a directory")
    return {path for prefix, group in groups.items() if prefixes[prefix] is None for path in group}


def collision_paths(base, snapshot):
    files = index_plan(base, snapshot)
    unmerged = {path for path, entries in snapshot["staged"].items() if entries and entries[0][0] != 0}
    collisions = path_conflicts(files.keys() | unmerged)
    overlay_working(files, snapshot)
    return collisions | path_conflicts(files)


def verified_checkout(mirror, base, snapshot):
    skipped = {p for p, reason in snapshot["skipped"].items() if reason == "case-collision"}
    require(skipped == collision_paths(base, snapshot), "unreported paths collide on a Mac filesystem")
    files = index_plan(base, snapshot)
    overlay_working(files, snapshot)
    unstored = {oid for path, entries in snapshot["staged"].items() if path not in skipped
                for _, mode, oid, blob in entries if mode in FILE_MODES and blob is None
                and (path not in base or oid != base[path][2])}
    require(all(kind == "blob" for kind in object_types(mirror, unstored).values()), "missing staged Git blob")
    for path in skipped:
        files.pop(path, None)
    return files, skipped


def populate_index(target, snapshot, width, limit, omitted):
    head = snapshot["head"]
    git(target, "read-tree", head or "--empty")
    removes = [os.fsencode(f"0 {'0' * width}\t{path}\0") for path in omitted | snapshot["staged"].keys()]
    entries = []
    for path, staged in snapshot["staged"].items():
        if path in omitted:
            continue
        for stage, mode, oid, blob in staged:
            if blob is not None:
                data = decode_blob(blob, limit, symlink=mode == "120000")
                written = git_line(target, "hash-object", "-w", "--no-filters", "--stdin", data=data)
                require(written == oid, "snapshot blob does not match Git index")
            entries.append(os.fsencode(f"{mode} {oid} {stage}\t{path}\0"))
    if removes:
        git(target, "update-index", "-z", "--index-info", data=b"".join(removes + entries))


def materialize(target, files, limit):
    root = os.open(target, DIR_FLAGS)
    try:
        # One local Git process for all committed blobs. The index (including
        # staged-only blobs) is populated before writing the working tree.
        with subprocess.Popen((*GIT, "cat-file", "--batch"), cwd=target, env=git_env(),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                for path, (mode, permissions, payload) in files.items():
                    *dirs, name = parts(path)
                    with directory_at(root, dirs, create=True) as fd:
                        if mode == "160000":
                            os.mkdir(name, 0o755, dir_fd=fd)
                            continue
                        if permissions is None:
                            permissions = 0o755 if mode == "100755" else 0o644
                            proc.stdin.write(payload.encode("ascii") + b"\n")
                            proc.stdin.flush()
                            header = proc.stdout.readline().split()
                            require(len(header) == 3 and header[1] == b"blob", "missing Git blob")
                            size = int(header[2])
                            if mode == "120000":
                                target_path = proc.stdout.read(size)
                                require(target_path and b"\0" not in target_path, "invalid Git symlink")
                                write_link(fd, name, LINK_MODE, target_path)
                            else:
                                write_file(fd, name, permissions, proc.stdout, size)
                            require(proc.stdout.read(1) == b"\n", "truncated Git blob")
                        else:
                            data = decode_blob(payload, limit, symlink=mode == "120000")
                            if mode == "120000":
                                write_link(fd, name, permissions, data)
                            else:
                                write_file(fd, name, permissions, data)
            finally:
                proc.stdin.close()
                proc.stdout.close()
    finally:
        os.close(root)


def write_link(parent, name, permissions, data):
    # Darwin applies umask to the link inode, not to its target. The CLI is
    # single-threaded; only relax the mask for this exclusive creation.
    mask = os.umask(0o777 ^ permissions)
    try:
        os.symlink(data, name, dir_fd=parent)
    finally:
        os.umask(mask)


def write_file(parent, name, permissions, data, size=None):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    with os.fdopen(fd, "wb") as stream:
        if size is None:
            stream.write(data)
        else:
            while size:
                chunk = data.read(min(size, 1 << 20))
                require(chunk, "truncated Git blob")
                stream.write(chunk)
                size -= len(chunk)
        os.fchmod(fd, permissions)


def restore(config, repo_name, worktree, target):
    root = config["destination_root"]
    repo = next((entry for entry in config["repos"] if entry["name"] == repo_name), None)
    require(repo is not None, "unknown repository")
    require(".." not in target.parts, "invalid restore destination")
    require(not os.path.lexists(target), "restore destination already exists")
    require(path_type(root, directory=True), "no backup directory")
    with lock(root, readers=True, shared=True):
        repo_dir = root / repo_name
        report = load_report(repo_dir, [config["ssh_host"], repo["path"]])
        require(report, "no backup for this source")
        mirror = repo_dir / "mirror.git"
        require(path_type(mirror, directory=True), "no Git mirror")
        if worktree is None:
            selected = [report.get("primary")]
        else:
            selected = [key for key, row in report["worktrees"].items()
                        if worktree in {row["name"], row["path"]}]
        require(len(selected) == 1 and selected[0] in report["worktrees"], "unknown or ambiguous worktree")
        key = selected[0]
        row = report["worktrees"][key]
        algorithm = git_line(mirror, "rev-parse", "--show-object-format")
        width = 40 if algorithm == "sha1" else 64
        limit = config["file_limit"]
        snapshot = load_snapshot(repo_dir, key, row, width, limit)
        head, branch = snapshot["head"], snapshot["branch"]
        files, omitted = verified_checkout(mirror, readable_base(mirror, head, {}), snapshot)
        current = report.get("refs")
        if current is None:
            current = refs(mirror, HEADS)
        for ref, oid in current.items():
            ref_allowed(ref)
            require(is_oid(oid, width), "invalid mirrored ref object")
        warnings = []
        attached = branch
        if branch and branch in current and current[branch] != head:
            warnings.append(f"{branch} kept at its mirrored tip; restored the snapshot on its own HEAD")
            attached = None
        elif branch and head:
            current.setdefault(branch, head)
        # mkdirat is exclusive. Do not remove arbitrary restore paths on error.
        target = Path(os.path.abspath(target))
        anchor = os.open(target.anchor, DIR_FLAGS)
        try:
            with directory_at(anchor, target.parts[1:-1]) as parent:
                os.mkdir(target.name, 0o700, dir_fd=parent)
        finally:
            os.close(anchor)
        git(target, "init", "--template=", "--object-format=" + algorithm)
        # Local fetch copies the selected history and all current branches/tags;
        # neither source settings nor a network remote is configured on restore.
        wants = (set(current.values()) | {head}) - {None}
        if wants:
            git(target, "fetch", "--no-tags", "--no-auto-maintenance", "--no-recurse-submodules",
                "--no-write-fetch-head", "--stdin", str(mirror), transport="file", timeout=FETCH_TIMEOUT,
                data=("\n".join(sorted(wants)) + "\n").encode("ascii"))
        if current:
            # Git's packed-ref format has no filesystem case folding. Installing
            # it into a fresh repo avoids creating conflicting loose paths.
            packed = [b"# pack-refs with: sorted\n"]
            for ref in sorted(current, key=os.fsencode):
                packed.append(current[ref].encode("ascii") + b" " + os.fsencode(ref) + b"\n")
            write_atomic(target / ".git" / "packed-refs", b"".join(packed))
        if attached or not head:
            git(target, "symbolic-ref", "HEAD", attached or "refs/heads/standby-unborn")
        else:
            update_refs(target, [f"update HEAD {head}"])
        populate_index(target, snapshot, width, limit, omitted)
        materialize(target, files, limit)
    print(wire({"repo": repo_name, "worktree": row["name"], "to": str(target),
                "skipped": snapshot["skipped"], "warnings": warnings}).decode("ascii"))
    return 0


def read_config(path):
    with open(path, "rb") as stream:
        config = json.load(stream)
    require(isinstance(config["ssh_host"], str) and HOST.fullmatch(config["ssh_host"]), "invalid SSH host")
    root = Path(absolute(config["destination_root"]))
    require(not root.is_symlink() and root != Path("/"), "invalid destination root")
    config["destination_root"] = root.resolve()
    for key, minimum in (("max_age_minutes", 0), ("min_free_gb", 0), ("max_file_mb", 0)):
        value = config[key]
        require(type(value) in (int, float) and math.isfinite(value) and value >= minimum, "invalid " + key)
    config["file_limit"] = int(config["max_file_mb"] * 1024**2)
    require(config["file_limit"] > 0, "max_file_mb must allow at least one byte")
    for key in ("keep_snapshots", "keep_backup_refs"):
        require(type(config[key]) is int and config[key] >= 1, "invalid " + key)
    require(isinstance(config["repos"], list) and config["repos"], "no repositories configured")
    names = set()
    for repo in config["repos"]:
        name = repo["name"]
        require(isinstance(name, str) and NAME.fullmatch(name) and name.casefold() not in names,
                "invalid or duplicate repository name")
        names.add(name.casefold())
        absolute(repo["path"])
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="action", required=True)
    for command in ("pull", "status", "restore"):
        sub = commands.add_parser(command)
        sub.add_argument("--config", required=True)
        if command == "pull":
            sub.add_argument("--dry-run", action="store_true")
        elif command == "status":
            sub.add_argument("--json", action="store_true")
        else:
            sub.add_argument("--repo", required=True)
            sub.add_argument("--worktree")
            sub.add_argument("--to", type=Path, required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        config = read_config(args.config)
        if args.action == "pull":
            return pull(config, args.dry_run)
        if args.action == "status":
            return status(config, args.json)
        return restore(config, args.repo, args.worktree, args.to)
    except EXPECTED as exc:
        print("standby-pull: " + error_text(exc, "invalid configuration or filesystem operation failed"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    source_main(sys.argv[1:])
