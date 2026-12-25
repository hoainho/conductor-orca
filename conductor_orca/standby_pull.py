"""Pull code-only Git backups and raw worktree overlays over SSH.

The source runs this file from stdin in isolated Python. Only the functions above
`source_main` and their shared helpers run there; neither Git nor Python installs
anything on the source. Git objects and uncommitted bytes take separate paths.
"""

import argparse
import base64
import bisect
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
import select
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import zlib


GIT = ("git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c",
       "core.hooksPath=/dev/null", "-c", "maintenance.auto=false", "-c", "fetch.fsckObjects=true",
       "-c", "log.showSignature=false")
NO_FSCK = ("-c", "fetch.fsckObjects=false")
FETCH_TIMEOUT = 6 * 60 * 60
READ_TIMEOUT = 30 * 60  # without any byte or progress from the source
SSH = ("ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
       "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", "-o",
       "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes")
UPLOAD = ('env -i PATH="$PATH" LC_ALL=C GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null '
          'GIT_ALLOW_PROTOCOL= GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1 '
          'git --no-optional-locks -c core.hooksPath=/dev/null '
          '-c uploadpack.hideRefs=refs/orca -c uploadpack.allowAnySHA1InWant=true '
          'upload-pack --strict --timeout=600')
HEADS = ("refs/heads/", "refs/tags/")
PRIVATE = "refs/standby/"
NEWER_HEAD = PRIVATE + "latest-worktree-head"
FILE_MODES = {"100644", "100755", "120000"}
MODES = FILE_MODES | {"160000"}
LINK_MODE = 0o755 if sys.platform == "darwin" else 0o777
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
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
                             "overlaps-skipped-path", "case-collision", "submodule-changed",
                             "submodule-not-copied"}
# Fixed texts that may cross from the source into a report. Warnings make a copy
# incomplete; notes only count what is left out by design.
OPERATION = "Git operation in progress not copied"
LFS = "Git LFS objects not copied"
LFS_STORAGE = "custom Git LFS storage (lfs.storage) not copied"
UNRESTORABLE = "commits outside branches, tags and worktrees cannot be restored"
UNCOUNTED = "uncopied commits could not be counted"
UNCOUNTED_PATHS = "ignored paths could not be counted"
UNLISTED = "unreadable linked worktree record not copied"
WARNING = re.compile(r"git [a-z-]+ warned|" + "|".join(map(re.escape, (
    OPERATION, LFS, LFS_STORAGE, UNRESTORABLE, UNCOUNTED, UNCOUNTED_PATHS, UNLISTED))))
UNAVAILABLE = "worktree directory is not available"
MOVED = "worktree no longer belongs to repository"
# Found on the standby itself, whatever the last report says.
UNPUBLISHED = "unfinished publication; results of the last pull may be missing"
QUEUED = "capture waiting to be published; the copy has older files"
SWAPPED = "interrupted mirror repair; using the old damaged mirror"
NOTES = {"other-ref": "ref outside branches and tags not copied",
         "unreferenced-commit": "commit outside copied refs not copied",
         "stored-submodule": "stored submodule repository not copied",
         "local-hook": "local Git hook not copied",
         "ignored-path": "Git-ignored path not copied",
         "empty-directory": "empty directory not copied",
         "no-commit": "repository without any commit"}
MIRROR_NOTES = {"malformed-history": "malformed Git history copied as is",
                "repaired-mirror": "damaged mirror repaired",
                "damaged-mirror": "damaged old mirror kept aside"}
RECORDS = ("recovery.json", "report.json")
PUBLISHING = ".publishing"  # exists while a pull changes the mirror or the records
OPERATIONS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "MERGE_AUTOSTASH",
              "rebase-merge", "rebase-apply", "sequencer")
EXPECTED = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, subprocess.SubprocessError)


class Failure(ValueError):
    """A diagnostic safe to return without echoing command output or file content."""


class Unreachable(Failure):
    """The SSH connection is gone; do not retry it in this run."""


class Malformed(Failure):
    """Git can read the history, but the strict object format check rejects it."""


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


def git_env(source=False, transport="", ssh=None, cwd=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL=transport, GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    if not source:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        if cwd is not None:
            # A damaged mirror must not resolve to a repository around it.
            env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.fspath(cwd))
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
    if warnings is not None and any(line.lower().startswith((b"warning:", b"error:"))
                                    for line in proc.stderr.splitlines()):
        warnings.add(label + " warned")
    require(proc.returncode in accepted, label + " failed")
    return proc.stdout


def run_fetch(argv, cwd, env, data, timeout, label, warnings):
    # Stream numeric Git progress, not arbitrary remote sideband messages.
    malformed = threading.Event()
    heard = time.monotonic()
    deadline = heard + timeout
    with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, start_new_session=True, text=True,
                          encoding="utf-8", errors="replace") as proc:
        def drain():
            nonlocal heard
            for line in iter(lambda: proc.stderr.readline(4096), ""):
                heard = time.monotonic()
                line = line.rstrip()
                if re.fullmatch(r"(?:remote: )?(?:(?:Enumerating|Counting|Compressing|Receiving) objects|"
                                r"Resolving deltas): (?:[0-9 ()%,./|]|done|[KMG]iB|s)+\.?", line):
                    print(line, file=sys.stderr, flush=True)
                elif re.match(r"(?:remote: )?warning:", line, re.IGNORECASE):
                    warnings.add("git fetch warned")
                elif re.match(r"fatal: fsck error", line):
                    malformed.set()

        reader = threading.Thread(target=drain)
        reader.start()
        try:
            with proc.stdin as stream:
                with contextlib.suppress(BrokenPipeError):
                    stream.write(data.decode("ascii"))
                    stream.flush()
            while proc.poll() is None:
                remaining = min(deadline, heard + READ_TIMEOUT) - time.monotonic()
                require(remaining > 0, label + " timed out")
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=remaining)
        finally:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            reader.join()
        if proc.returncode and malformed.is_set():
            raise Malformed(label + " rejected malformed history")
        require(proc.returncode == 0, label + " failed")
    return b""


def git(cwd, *args, source=False, transport="", ssh=None, config=(), **kwargs):
    sync = () if source else ("-c", "core.fsync=all")
    return run((*GIT, *sync, *config, *args), cwd=cwd, env=git_env(source, transport, ssh, cwd),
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


def oid_lines(oids):
    return ("\n".join(oids) + "\n").encode("ascii")


def connected(cwd, oids, known=(), **kwargs):
    """Whether every object reachable from these tips exists."""
    if not oids:
        return True
    try:
        # A commit-graph can hide a lost commit, so do not consult it.
        git(cwd, "rev-list", "--objects", "--quiet", "--stdin", config=("-c", "core.commitGraph=false"),
            data=oid_lines([*oids, *("^" + oid for oid in known)]), **kwargs)
    except Failure:
        return False
    return True


def connected_tips(cwd, oids, known=(), **kwargs):
    """Yield each tip with its verdict. Tips share history, so verify it only once."""
    oids = sorted(oids)
    whole = connected(cwd, oids, known, **kwargs)
    good = list(known)
    for oid in oids:
        fine = whole or connected(cwd, [oid], good, **kwargs)
        if fine:
            good.append(oid)
        yield oid, fine


def source_trees(path, options):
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
                              "branch": record.get("branch"), "prunable": "prunable" in record, "bare": False})
            elif not git_line(record["worktree"], "symbolic-ref", "-q", "HEAD", accepted=(0, 1), **options):
                # Git lists no HEAD for a bare repository, but a detached one can hold the only copy.
                head = git_line(record["worktree"], "rev-parse", "--verify", "HEAD", **options)
                trees.append({"path": record["worktree"], "head": head, "branch": None, "prunable": False,
                              "bare": True})
            record = {}
    return trees


def source_inventory(path, warnings):
    options = {"source": True, "warnings": warnings}
    common = git_line(path, "rev-parse", "--path-format=absolute", "--git-common-dir", **options)
    fmt = git_line(path, "rev-parse", "--show-object-format", **options)
    require(git_line(path, "rev-parse", "--is-shallow-repository", **options) == "false",
            "shallow source repositories are not supported")
    trees = source_trees(path, options)
    names = [os.fsdecode(name) for name in
             git(path, "for-each-ref", "--format=%(refname)", source=True).splitlines()]
    stashes = 0
    if "refs/stash" in names:
        # Without a reflog Git lists no stash, but the latest one is still there.
        stashes = max(1, int(git(path, "rev-list", "--walk-reflogs", "--count", "refs/stash", **options)))
    linked = os.path.join(common, "worktrees")
    records = [entry.path for entry in os.scandir(linked) if entry.is_dir()] if os.path.isdir(linked) else []
    for record in records:
        # Git lists nothing at all, not even a warning, for a record without this file.
        location = os.path.join(record, "gitdir")
        if not os.path.isfile(location) or not os.path.getsize(location):
            warnings.add(UNLISTED)
    notes = {"other-ref": sum(not name.startswith((*HEADS, "refs/stash")) for name in names),
             "stored-submodule": stored_submodules([common, *records]), "local-hook": local_hooks(common)}
    try:
        # Reflogs, stashes, notes and remote branches can hold the only copy of a commit.
        notes["unreferenced-commit"] = int(git(
            path, "rev-list", "--count", "--ignore-missing", "--all", "--reflog", "--not", "--branches", "--tags",
            *(tree["head"] for tree in trees if tree["head"]), source=True, timeout=600))
    except Failure:
        warnings.add(UNCOUNTED)
    if any(files for _, _, files in os.walk(os.path.join(common, "lfs", "objects"))):
        warnings.add(LFS)
    folders = {path, *(tree["path"] for tree in trees)}
    if any(custom_lfs(folder, common) for folder in folders if os.path.isdir(folder)):
        warnings.add(LFS_STORAGE)
    heads = refs(path, HEADS, **options)
    if not heads and not any(tree["head"] for tree in trees):
        kinds = git(path, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype)", timeout=600, **options)
        if b"commit" in kinds.split():
            warnings.add(UNRESTORABLE)
        else:
            notes["no-commit"] = 1
    return {"common": common, "format": fmt, "refs": heads, "trees": trees, "stashes": stashes, "notes": notes}


def custom_lfs(path, common):
    # A worktree can have its own setting; one with a broken Git link fails its capture instead.
    value = git_line(path, "config", "--get", "lfs.storage", source=True, accepted=(0, 1, 128))
    default = os.path.realpath(os.path.join(common, "lfs"))
    return bool(value) and os.path.realpath(os.path.join(common, value)) != default


def stored_submodules(owners):
    count = 0
    for owner in owners:
        for _, dirs, files in os.walk(os.path.join(owner, "modules")):
            if "HEAD" in files and "objects" in dirs:
                count += 1
                dirs.clear()
    return count


def local_hooks(common):
    folder = os.path.join(common, "hooks")
    return sum(not name.endswith(".sample") for name in os.listdir(folder)) if os.path.isdir(folder) else 0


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
    result, sparse = collections.defaultdict(list), set()
    for item in raw.split(b"\0"):
        if item:
            meta, path = os.fsdecode(item).split("\t", 1)
            tag, mode, oid, stage = meta.split(" ")
            parts(path)
            result[path].append((int(stage), mode, oid))
            if tag == "S":
                sparse.add(path)
    return result, sparse


def worktree_metadata(path, options):
    return (git_line(path, "rev-parse", "--verify", "HEAD", accepted=(0, 128), **options) or None,
            git_line(path, "symbolic-ref", "-q", "HEAD", accepted=(0, 1), **options) or None,
            git(path, "ls-files", "-t", "--stage", "-z", **options),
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
            os.path.realpath(top), MOVED)
    for attempt in range(2):
        try:
            snapshot = collect(path, limit, algorithm, options)
            private = git_line(path, "rev-parse", "--absolute-git-dir", **options)
            if any(os.path.lexists(os.path.join(private, name)) for name in OPERATIONS):
                warnings.add(OPERATION)
            notes = {}
            try:
                notes = worktree_notes(path)
            except Failure:
                warnings.add(UNCOUNTED_PATHS)
            return {"snapshot": snapshot, "retried": bool(attempt), "notes": notes}
        except Changed as exc:
            if attempt:
                return {"changed": exc.path}


def worktree_notes(path):
    """Count what Git itself does not consider work, without reading any of it."""
    def listed(*args):
        return sorted(filter(None, git(path, "ls-files", "--others", "--exclude-standard", *args, "-z",
                                       source=True).split(b"\0")))

    def holds(names, folder, start=0):
        i = bisect.bisect_left(names, folder) + start
        return i < len(names) and names[i].startswith(folder)

    untracked = listed()
    ignored = listed("--ignored", "--directory")
    folders = [name for name in listed("--directory") if name.endswith(b"/")]
    return {"ignored-path": sum(not (name.endswith(b"/") and holds(ignored, name, 1)) for name in ignored),
            "empty-directory": sum(not holds(untracked, name) and not holds(ignored, name) for name in folders)}


def collect(root, limit, algorithm, options):
    metadata = worktree_metadata(root, options)
    head, branch, index_raw, other = metadata
    base = head_tree(root, head, **options)
    index, sparse = index_tree(index_raw)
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
            reason = excluded(path) if path in untracked else None
            if reason:
                skipped[path] = reason
                continue
            if (before and before[1] == "160000") or any(entry[1] == "160000" for entry in entries):
                reason = ("submodule-changed" if entries != [before] else
                          submodule_omission(fd, root, path, normal[2], options))
                if reason:
                    skipped[path] = reason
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
                    # A sparse checkout leaves files out on purpose; Git does not call them deleted.
                    outside = mark is None and path in sparse and not any(
                        path[:i] in untracked or path[:i] in index for i, c in enumerate(path) if c == "/")
                    if normal and not outside:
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


def submodule_omission(fd, root, path, expected, options):
    """Submodule files and commits are never copied, so any content here is an omission."""
    try:
        with directory_at(fd, parts(path)) as child:
            names = os.listdir(child)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in {errno.ENOTDIR, errno.ELOOP}:
            return "submodule-changed"
        raise
    if not names:
        return None  # not initialized
    if ".git" in names and expected != git_line(os.path.join(root, path), "rev-parse", "--verify", "HEAD",
                                                accepted=(0, 128), **options):
        return "submodule-changed"
    return "submodule-not-copied"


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


def source_check(path):
    """Tell which copied tips are complete according to the source's own Git."""
    options = {"source": True}
    tips = set(refs(path, HEADS, **options).values())
    tips.update(tree["head"] for tree in source_trees(path, options) if tree["head"])
    for oid, fine in connected_tips(path, tips, source=True, timeout=600):
        print(wire({"oid": oid, "complete": fine}).decode("ascii"), flush=True)


def source_main(argv):
    mode, path, limit = argv
    if mode == "check":
        return source_check(path)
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
            if tree["prunable"] or tree["bare"]:
                result = {"committed": True}
            else:
                # Git keeps a locked worktree, for example on a disk that is not mounted.
                require(os.path.lexists(path), UNAVAILABLE)
                result = source_snapshot(path, item["common"], int(limit), item["format"], warnings)
        except EXPECTED as exc:
            result = {"error": error_text(exc, "worktree capture failed")}
        print(wire(dict(result, warnings=sorted(warnings))).decode("ascii"), flush=True)


# Destination side. Only validated paths, object IDs and known formats cross the
# boundary into Git refs, the filesystem, or the recovery index.


class SourceConnection:
    def __init__(self, host, socket, persist="yes"):
        self.host = host
        self.persist = persist
        self.socket = socket
        self.master = (*SSH, "-S", str(socket).replace("%", "%%"))
        # Without this, ssh falls back to opening a new connection when the
        # control socket disappears between requests.
        self.client = (*self.master, "-o", "ControlMaster=no", "-o", "ProxyCommand=false")
        self.dead = False
        self.program = Path(__file__).read_bytes()

    def open(self):
        try:
            run((*self.master, "-M", "-N", "-f", "-o", "ControlPersist=" + self.persist, "--", self.host),
                timeout=20, label="SSH connection")
        except Failure as exc:
            raise Unreachable(str(exc)) from None

    def close(self):
        """Whether no connection is left behind."""
        if not os.path.lexists(self.socket):
            return True
        try:
            run((*self.master, "-O", "exit", "--", self.host), timeout=10, label="SSH close")
        except Failure:
            return socket_refuses(self.socket)
        return True

    def unavailable(self):
        if not self.dead:
            try:
                run((*self.master, "-O", "check", "--", self.host), timeout=10, label="SSH check")
            except Failure:
                self.dead = True
        return self.dead

    @contextlib.contextmanager
    def session(self, mode, path, limit=0):
        command = shlex.join(("python3", "-I", "-B", "-", mode, path, str(limit)))
        with subprocess.Popen((*self.client, "--", self.host, command), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            watchdog = threading.Timer(READ_TIMEOUT, proc.kill)
            try:
                watchdog.start()
                proc.stdin.write(self.program)
                proc.stdin.close()
                watchdog.cancel()
                responses = (json.loads(line) for line in read_lines(proc.stdout))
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
                watchdog.cancel()
                if proc.poll() is None:
                    proc.kill()

    def broken_tips(self, path):
        with self.session("check", path) as responses:
            rows = list(responses)
        require(all(isinstance(row["oid"], str) and type(row["complete"]) is bool for row in rows),
                "invalid source history check")
        return {row["oid"] for row in rows if not row["complete"]}


def socket_refuses(path):
    """Whether the process behind a control socket is gone."""
    try:
        if stat.S_ISSOCK(os.lstat(path).st_mode):
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(5)
                probe.connect(os.fspath(path))
    except (FileNotFoundError, ConnectionRefusedError):
        return True
    except OSError:
        pass
    return False


@contextlib.contextmanager
def ssh_connection(host, root):
    """One connection for a whole pull; root is None for a dry run."""
    folder = Path(tempfile.mkdtemp(prefix=".s-", dir=root))
    # Local work between two requests of a pull can take longer than any idle limit.
    # A dry run does none, and no later run would find what it left.
    connection = SourceConnection(host, folder / "s", "60" if root is None else "yes")
    try:
        connection.open()
        yield connection
    finally:
        discard_connection(connection)


def discard_connection(connection):
    """Close it and remove its folder, or keep the socket so that the next pull can retry."""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        if connection.close():
            shutil.rmtree(connection.socket.parent)
        else:
            print(f"standby-pull: SSH connection could not be closed; socket kept at {connection.socket}",
                  file=sys.stderr)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def read_lines(stream):
    pending = b""
    while True:
        require(select.select([stream], [], [], READ_TIMEOUT)[0], "SSH source read timed out")
        chunk = os.read(stream.fileno(), 1 << 20)
        if not chunk:
            if pending:
                raise EOFError
            return
        *lines, rest = chunk.split(b"\n")
        if lines:
            yield pending + lines[0]
            yield from lines[1:]
            pending = rest
        else:
            pending += rest


def source_warnings(value):
    require(isinstance(value, list) and all(isinstance(text, str) and WARNING.fullmatch(text) for text in value),
            "invalid source warnings")
    return value


def source_notes(value):
    require(isinstance(value, dict) and value.keys() <= NOTES.keys() and
            all(type(count) is int and count >= 0 for count in value.values()), "invalid source counts")
    return value


def inventory(item):
    require(isinstance(item, dict), "invalid source inventory")
    if "error" in item:
        message = "shallow source repositories are not supported"
        raise Failure(message if item["error"] == message else "source inventory failed")
    require(item["format"] in {"sha1", "sha256"}, "unsupported Git object format")
    width = 40 if item["format"] == "sha1" else 64
    absolute(item["common"])
    source_warnings(item["warnings"])
    source_notes(item["notes"])
    require(type(item["stashes"]) is int and item["stashes"] >= 0, "invalid source stash count")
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
        require(type(tree["prunable"]) is bool and type(tree["bare"]) is bool, "invalid worktree type")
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
    """Return the newest valid record. Both hold a whole publication; the higher generation counts."""
    if not path_type(base, directory=True):
        return {}
    damaged, newest = False, {}
    # Before generations, recovery.json was written first, so it was the newer one if they differed.
    for name, default in (("report.json", 0), ("recovery.json", 1)):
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
            require(type(report.setdefault("generation", default)) is int, "invalid report generation")
        except EXPECTED:
            damaged = True
            continue
        require(report["source"] == identity, "backup belongs to a different source")
        if not newest or report["generation"] > newest["generation"]:
            newest = report
    require(newest or not damaged, "no readable backup report")
    return newest


def publish_report(base, report):
    report["generation"] = report.get("generation", 0) + 1
    data = wire(report)
    for name in RECORDS:
        write_atomic(base / name, data)


def unfinished(base):
    """What an interrupted or failed pull left behind. Only meaningful while no pull runs."""
    first, second = (path.read_bytes() if path_type(path) else None for path in (base / name for name in RECORDS))
    if first != second or path_type(base / PUBLISHING):
        return {UNPUBLISHED}
    return {QUEUED} if queued_keys(base) else set()


def queued_keys(base):
    folder = base / "overlays"
    return sorted(path.stem for path in folder.glob("*.json")) if path_type(folder, directory=True) else []


def find_mirror(base):
    """The mirror, or the old one if a repair stopped between its two renames."""
    mirror = base / "mirror.git"
    kept = [] if path_type(mirror, directory=True) else kept_mirrors(base)
    return kept[-1] if kept else mirror


def kept_mirrors(base):
    return sorted(base.glob("damaged-*.git"))


def published(root, base, identity):
    """The current record and mirror, plus every later failure that can be seen on the standby.

    Also return whether expected refs are lost, and whether a pull is running. A
    running pull changes refs before it publishes, so nothing is concluded then.
    """
    if not path_type(base, directory=True):
        return {}, None, False, False
    with lock(root, shared=True) as idle:
        report = load_report(base, identity)
        mirror = find_mirror(base)
        problems = unfinished(base) if report and idle else set()
        lost = bool(report and idle and UNPUBLISHED not in problems and lost_refs(mirror, report))
    if report:
        kept = [path.name for path in kept_mirrors(base) if path != mirror]
        if mirror.name != "mirror.git":
            problems.add(SWAPPED)
        report.update(warnings=sorted(problems.union(report.get("warnings") or ())), kept_mirrors=kept,
                      notes={**(report.get("notes") or {}), "damaged-mirror": len(kept)})
    return report, mirror, lost, not idle


def lost_refs(mirror, report):
    """Whether a ref that the record expects is gone or differs, or Git skipped a broken one."""
    expected = {current_ref(ref): oid for ref, oid in (report.get("refs") or {}).items()}
    expected.update({PRIVATE + "worktrees/" + key: row["tip"] for key, row in report["worktrees"].items()
                     if row.get("tip")})
    warnings = set()
    try:
        have = refs(mirror, ("refs/",), warnings=warnings)
    except Failure:
        return True
    return bool(warnings) or any(have.get(name) != oid for name, oid in expected.items())


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex[:12]


@contextlib.contextmanager
def lock(root, *, readers=False, shared=False):
    """Yield whether the lock is held. Readers wait for each other, a second pull fails."""
    name = ".read.lock" if readers else ".pull.lock"
    fd = os.open(root / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "invalid backup lock")
        flags = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (0 if readers and shared else fcntl.LOCK_NB)
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(fd, flags)
                held = True
            except BlockingIOError:
                held = False
            if held or readers or shared:
                break
            # Status and restore hold it for a moment only.
            require(time.monotonic() < deadline, "another pull holds the lock")
            time.sleep(0.05)
        yield held
    finally:
        os.close(fd)


@contextlib.contextmanager
def no_readers(root):
    for _ in range(600):
        with lock(root, readers=True) as exclusive:
            if exclusive:
                yield
                return
        time.sleep(1)
    raise Failure("Git mirror is damaged; repair must wait for a running restore")


def check_space(config, extra=0):
    path = config["destination_root"]
    while not path.exists():
        path = path.parent
    require(shutil.disk_usage(path).free >= config["min_free_gb"] * 1024**3 + extra, "insufficient free space")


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


def fetch_objects(mirror, connection, common, oids, pinned, warnings):
    """Return the types of complete tips, and whether malformed history was accepted.

    A few sessions at most: one bad object can sit below every tip, so splitting
    the request does not isolate it. The source says which tips are complete.
    """
    malformed = False

    def complete(tips):
        kinds = {oid: kind for oid, kind in object_types(mirror, tips).items() if kind != "missing"}
        verdicts = dict(connected_tips(mirror, kinds.keys() - pinned, pinned, timeout=FETCH_TIMEOUT))
        return {oid: kind for oid, kind in kinds.items() if verdicts.get(oid, True)}

    def fetch(batch, config=()):
        # No destination refs: a rejected pack cannot move a recovery ref.
        git(mirror, "fetch", "--progress", "--no-tags", "--no-recurse-submodules",
            "--no-auto-maintenance", "--no-write-fetch-head", "--upload-pack=" + UPLOAD,
            "--stdin", connection.host + ":" + common, transport="ssh", ssh=connection.client,
            data=oid_lines(sorted(batch)), timeout=FETCH_TIMEOUT, warnings=warnings, progress=True, config=config)

    def attempt(batch):
        nonlocal malformed
        try:
            fetch(batch)
        except Malformed:
            # Hashes and completeness are still verified. Git on the source could
            # read all of it, or it would not have sent the pack.
            fetch(batch, NO_FSCK)
            malformed = True

    usable = complete(oids)
    missing = set(oids) - usable.keys()
    if missing and not connection.dead:
        try:
            try:
                attempt(missing)
            except Failure as exc:
                if str(exc).endswith("timed out") or connection.unavailable():
                    raise
                healthy = missing - connection.broken_tips(common)
                if healthy:
                    attempt(healthy)
        except Failure:
            connection.unavailable()
        usable.update(complete(missing))
    return usable, malformed


def copy_objects(target, origin, oids, first=None, known=()):
    """Copy between local repositories, around damaged tips.

    Return the tips that could not be copied, and whether only the latest commit
    of `first` could be read.
    """
    pins = PRIVATE + "copied/"

    def pin(batch):
        update_refs(target, [f"update {pins}{oid} {oid}" for oid in batch])

    def fetch(batch, *options):
        try:
            git(target, "fetch", "--no-tags", "--no-auto-maintenance", "--no-recurse-submodules",
                "--no-write-fetch-head", *options, "--stdin", str(origin), transport="file",
                timeout=FETCH_TIMEOUT, data=oid_lines(batch), config=NO_FSCK)
        except Failure:
            return False
        pin(batch)  # do not copy the same history again for the next batch
        return True

    def split(batch):
        if not batch or fetch(batch):
            return set()
        if len(batch) == 1:
            return set(batch)
        half = len(batch) // 2
        return split(batch[:half]) | split(batch[half:])

    pin(known)
    oids = sorted(set(oids))
    broken, shallow = set(), False
    if oids and not fetch(oids):
        if first:
            shallow = not fetch([first])
            require(not shallow or fetch([first], "--depth=1"), "snapshot commit could not be copied")
            oids.remove(first)
        broken = split(oids)
    update_refs(target, [f"delete {ref}" for ref in refs(target, (pins,))])
    return broken, shallow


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


def init_mirror(folder, algorithm):
    mirror = folder / "mirror.git"
    git(folder, "init", "--bare", "--template=", "--object-format=" + algorithm, str(mirror))
    return mirror


def open_mirror(root, repo_dir, algorithm, report, interrupted):
    """Return the mirror and whether it is damaged."""
    mirror = repo_dir / "mirror.git"
    old = find_mirror(repo_dir)
    if old != mirror:
        with no_readers(root):
            old.rename(mirror)
            sync_dir(repo_dir)
    if path_type(mirror, directory=True):
        try:
            actual = git_line(mirror, "rev-parse", "--show-object-format")
        except Failure:
            return mirror, True
        require(actual == algorithm, "Git object format changed")
        # An interrupted pull can leave newer refs than its record.
        return mirror, mirror_damaged(mirror, algorithm) or (not interrupted and lost_refs(mirror, report))
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=repo_dir) as name:
        init_mirror(Path(name), algorithm).rename(mirror)
        sync_dir(repo_dir)
    return mirror, False


def mirror_damaged(mirror, algorithm):
    """Verify the stored bytes and that no object below any ref is missing."""
    try:
        for folder in (mirror / "objects").iterdir():
            if folder.name == "pack":
                for path in folder.iterdir():
                    if path.suffix in {".pack", ".idx"}:
                        require(pack_intact(path, algorithm), "damaged pack")
            elif re.fullmatch(r"[0-9a-f]{2}", folder.name):
                for path in folder.iterdir():
                    if re.fullmatch(r"[0-9a-f]{38}(?:[0-9a-f]{24})?", path.name):
                        require(loose_intact(path, algorithm), "damaged object")
        warnings = set()
        tips = set(refs(mirror, ("refs/",), warnings=warnings).values())
        return bool(warnings) or not connected(mirror, tips, timeout=FETCH_TIMEOUT)
    except (Failure, OSError, zlib.error):
        return True


def pack_intact(path, algorithm):
    # Packs and their indexes end with a hash of everything before it.
    h = hashlib.new(algorithm)
    with path.open("rb") as stream:
        remaining = os.fstat(stream.fileno()).st_size - h.digest_size
        while remaining > 0:
            chunk = stream.read(min(remaining, 1 << 20))
            if not chunk:
                return False
            h.update(chunk)
            remaining -= len(chunk)
        return stream.read() == h.digest()


def loose_intact(path, algorithm):
    h, z = hashlib.new(algorithm), zlib.decompressobj()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 16), b""):
            h.update(z.decompress(chunk))
    return z.eof and h.hexdigest() == path.parent.name + path.name


def rebuild_mirror(config, mirror, algorithm, connection, common, wants, warnings):
    """Replace a damaged mirror by a new copy from the source, plus readable old recovery refs.

    The old mirror is never deleted: Git cannot prove what a damaged one still holds.
    """
    repo_dir = mirror.parent
    check_space(config, sum(path.lstat().st_size for path in mirror.rglob("*")))
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=repo_dir) as name:
        fresh = init_mirror(Path(name), algorithm)
        usable, malformed = fetch_objects(fresh, connection, common, wants, set(), warnings)
        require(not connection.dead, "Git mirror is damaged; SSH connection lost during repair")
        try:
            old = refs(mirror, ("refs/",))
        except Failure:
            old = {}
        broken, _ = copy_objects(fresh, mirror, set(old.values()) - usable.keys(), known=usable)
        update_refs(fresh, [f"create {ref} {oid}" for ref, oid in old.items() if oid not in broken])
        with no_readers(config["destination_root"]):
            kept = repo_dir / f"damaged-{stamp()}.git"
            mirror.rename(kept)
            try:
                fresh.rename(mirror)
            except BaseException:
                kept.rename(mirror)  # find_mirror covers a crash before this
                raise
            sync_dir(repo_dir)
    return malformed


def snapshot_dir(repo_dir, tree_id):
    require(is_oid(tree_id, 64), "invalid worktree ID")
    parent = repo_dir / "snapshots"
    path_type(parent, directory=True)
    return parent / tree_id


def save_snapshot(repo_dir, mirror, tree_id, old, snapshot, pins):
    path = snapshot_dir(repo_dir, tree_id)
    ensure_dir(path.parent)
    ensure_dir(path)
    remove_pending(path)
    data = wire(snapshot)
    current = old.get("snapshot")
    prefix = f"{PRIVATE}snapshots/{tree_id}/"
    if current:
        require(bool(STAMP.fullmatch(current)), "invalid snapshot ID")
        previous = path / current / "snapshot.json"
        if path_type(previous.parent, directory=True) and path_type(previous) and previous.read_bytes() == data:
            if snapshot["head"] and prefix + current not in pins:
                update_refs(mirror, [f"update {prefix}{current} {snapshot['head']}"])
            return current, False
    name = stamp()
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=path) as temp:
        pending = Path(temp) / "snapshot"
        pending.mkdir(mode=0o700)
        write_synced(pending / "snapshot.json", data)
        sync_dir(pending)
        if snapshot["head"]:
            update_refs(mirror, [f"create {prefix}{name} {snapshot['head']}"])
        pending.rename(path / name)
        sync_dir(path)
        sync_dir(path.parent)
        sync_dir(repo_dir)
    return name, True


def rotate(repo_dir, mirror, trees, config):
    """Expire old copies; return the marker of a due garbage collection."""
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
        return marker
    return None


def repo_problems(report):
    found = collections.Counter(report.get("warnings") or ())
    if report.get("stashes"):
        found["stash not copied"] += report["stashes"]
    if report.get("error"):
        found[report["error"]] += 1
    return found


def row_problems(row):
    found = collections.Counter(row.get("warnings") or ())
    found.update(reason for reason in row.get("skipped", {}).values() if reason not in RULE_SKIPS)
    if row.get("error"):
        found[row["error"]] += 1
    return found


def noted(*entries):
    """Texts for what a complete copy still leaves out by design."""
    found = collections.Counter()
    for entry in entries:
        for key, count in (entry.get("notes") or {}).items():
            found[(NOTES | MIRROR_NOTES).get(key, "unknown omission")] += count
    return +found


def report_state(report):
    active = [row for row in report["worktrees"].values() if row["active"]]
    if report.get("error") or (active and not any(row.get("ok") or row.get("snapshot") for row in active)):
        return "failed"
    if repo_problems(report) or any(map(row_problems, active)):
        return "incomplete"
    return "good"


def pull_repo(config, repo, dry_run, connection, scanner, blocked=None):
    root = config["destination_root"]
    repo_dir = root / repo["name"]
    identity = [config["ssh_host"], repo["path"]]
    report = {"source": identity, "last_good": None, "worktrees": {}}
    report.update(load_report(repo_dir, identity))
    # What the last inventory left out still applies to a copy that cannot be renewed.
    report.update(error=blocked)
    for key, empty in (("warnings", []), ("stashes", 0), ("notes", {})):
        report.setdefault(key, empty)
    warnings = set()
    malformed = report["notes"].get("malformed-history", 0)
    trees = report["worktrees"]
    started = time.time()
    report["attempted_at"] = started
    item = None
    captured = {}
    queued = repo_dir / "overlays"
    publishing = repo_dir / PUBLISHING
    if not dry_run:
        ensure_dir(repo_dir)
        remove_pending(repo_dir)
    try:
        if not blocked:
            with connection.session("capture", repo["path"], config["file_limit"]) as responses:
                info, width = inventory(next(responses))
                item = info
                warnings.update(item["warnings"])
                report.update(stashes=item["stashes"], notes=dict(item["notes"]))
                for row in trees.values():
                    row.update(active=False, prunable=False, bare=False)
                for tree in item["trees"]:
                    row = trees.setdefault(tree["id"], {})
                    row.update(name=tree["name"], path=tree["path"], branch=tree["branch"], active=True,
                               prunable=False, notes={}, ok=False, skipped={}, warnings=[], changed=None,
                               error="worktree capture interrupted")
                active = []
                for tree in item["trees"]:
                    key = tree["id"]
                    row = trees[key]
                    response = next(responses)
                    taken_at = time.time()
                    if response.get("committed"):
                        # A deleted worktree or a bare repository: only its HEAD is left to copy.
                        row.update(active=False, prunable=tree["prunable"], bare=tree["bare"], error=None)
                        if tree["head"] is None and tree["branch"] is None:
                            warnings.add("HEAD of a prunable worktree not copied")
                        continue
                    active.append(key)
                    try:
                        row["warnings"] = source_warnings(response["warnings"])
                        if "changed" in response:
                            parts(response["changed"])
                            row.update(error="source changed during both copy attempts", changed=response["changed"])
                            continue
                        if "error" in response:
                            row["error"] = (response["error"] if response["error"] in (UNAVAILABLE, MOVED)
                                            else "source worktree capture failed")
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
                                   notes=source_notes(response["notes"]), ok=True, error=None)
                    except EXPECTED as exc:
                        row["error"] = error_text(exc, "worktree capture failed")
                bare = [tree["id"] for tree in item["trees"] if tree["bare"]]
                report["primary"] = next(iter(active + bare), report.get("primary"))
    except EXPECTED as exc:
        report["error"] = error_text(exc, "repository capture failed")

    mirror, done = None, []
    if not dry_run:
        interrupted = path_type(publishing)
        publishing.touch()
        sync_dir(repo_dir)
    if item is not None and not dry_run:
        try:
            check_space(config)
            desired = dict(item["refs"])
            for tree in item["trees"]:
                key = tree["id"]
                head = captured[key]["snapshot"]["head"] if trees[key]["ok"] else tree["head"]
                if head:
                    desired[PRIVATE + "worktrees/" + key] = head
            for key in trees.keys() & set(queued_keys(repo_dir)) - captured.keys():
                # Captured by an earlier pull that could not publish it.
                with contextlib.suppress(*EXPECTED):
                    cached = read_json(queued / (key + ".json"))
                    validate_snapshot(cached["snapshot"], width, config["file_limit"])
                    captured[key] = cached
            wants = set(desired.values()) | {record["snapshot"]["head"] for record in captured.values()}
            wants.discard(None)
            found, damaged = open_mirror(root, repo_dir, item["format"], report, interrupted)
            if damaged:
                malformed = rebuild_mirror(config, found, item["format"], connection, item["common"], wants,
                                           warnings)
            mirror = found
            old_refs = report.get("refs")
            if old_refs is None:
                old_refs = refs(mirror, HEADS)  # migrate the old layout
            old = old_refs | refs(mirror, (PRIVATE + "worktrees/",))
            pinned = refs(mirror, ("refs/",))
            have, accepted = fetch_objects(mirror, connection, item["common"], wants, set(pinned.values()), warnings)
            report["notes"].update({"malformed-history": int(malformed or accepted), "repaired-mirror": int(damaged)})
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
            for key, row in trees.items():
                row["tip"] = current.get(PRIVATE + "worktrees/" + key)
            bases = {}
            for key, record in captured.items():
                row, snapshot = trees[key], record["snapshot"]
                try:
                    require(snapshot["head"] is None or snapshot["head"] in have,
                            "Git objects of the captured HEAD unavailable")
                    base = readable_base(mirror, snapshot["head"], bases)
                    snapshot["skipped"].update({p: "case-collision" for p in collision_paths(base, snapshot)})
                    verified_checkout(mirror, base, snapshot)
                    name, created = save_snapshot(repo_dir, mirror, key, row, snapshot, pinned)
                    row.update(snapshot=name, created=created, skipped=snapshot["skipped"],
                               checksum=digest(wire(snapshot)), last_good=record["captured_at"])
                    done.append(key)
                except EXPECTED as exc:
                    row.update(ok=False, error=error_text(exc, "snapshot publication failed"))
        except EXPECTED as exc:
            report["error"] = error_text(exc, "repository publication failed")
    if item is not None:
        if not dry_run and any(not trees.get(key, {}).get("active") for key in set(queued_keys(repo_dir)) - set(done)):
            warnings.add(QUEUED)
        report["warnings"] = sorted(warnings)
        if not report["error"]:
            report["checked_at"] = started
    report["state"] = report_state(report)
    report["ok"] = report["state"] == "good"
    if not dry_run:
        if report["ok"]:
            report["last_good"] = min((row["last_good"] for row in trees.values() if row["active"]), default=started)
        publish_report(repo_dir, report)
        for key in done:
            (queued / (key + ".json")).unlink(missing_ok=True)
        if mirror is not None:
            try:
                marker = None
                with lock(root, readers=True) as exclusive:
                    if exclusive:
                        # Legacy restores can still read the old refs until publication.
                        update_refs(mirror, [f"delete {ref}" for ref in refs(mirror, HEADS)])
                        marker = rotate(repo_dir, mirror, trees, config)
                if marker:
                    # No reader needed the expired refs when the lock was held, and later
                    # ones only use refs that still exist, so they need not wait for this.
                    git(mirror, "gc", "--prune=now", "--quiet", timeout=FETCH_TIMEOUT, warnings=warnings)
                    marker.unlink()
            except EXPECTED as exc:
                report["error"] = error_text(exc, "rotation failed")
            if report["error"] or warnings != set(report["warnings"]):
                report.update(warnings=sorted(warnings), state=report_state(report))
                report["ok"] = report["state"] == "good"
                publish_report(repo_dir, report)
        publishing.unlink()
        sync_dir(repo_dir)
    return {"repo": repo["name"], **report}


@contextlib.contextmanager
def unwind_on_signals():
    """Leave through the cleanup code, which closes the persistent SSH connection."""
    def stop(number, _):
        for other in SIGNALS:
            signal.signal(other, signal.SIG_IGN)
        raise SystemExit(128 + number)

    previous = {number: signal.getsignal(number) for number in SIGNALS}
    for number, handler in previous.items():
        if handler is not signal.SIG_IGN:
            signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def close_stale_connections(root, host):
    # Left by a killed pull. The pull lock proves that no other run uses them.
    for folder in root.glob(".s-*"):
        if path_type(folder, directory=True):
            discard_connection(SourceConnection(host, folder / "s"))


def pull(config, dry_run):
    root = config["destination_root"]
    if not dry_run:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        path_type(root, directory=True)
    guard = contextlib.nullcontext() if dry_run else lock(root)
    with guard, unwind_on_signals(), contextlib.ExitStack() as stack:
        scanner = shutil.which("gitleaks")
        blocked, connection = None, None
        try:
            require(scanner, "gitleaks is required on the standby host")
            check_space(config)
            if not dry_run:
                close_stale_connections(root, config["ssh_host"])
            connection = stack.enter_context(ssh_connection(config["ssh_host"], None if dry_run else root))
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


def age_minutes(taken, now):
    if taken is None:
        return None
    require(type(taken) in (int, float) and math.isfinite(taken) and taken <= now, "invalid last-good capture time")
    return (now - taken) / 60


def copied_at(report):
    """When the oldest part of the current copy was really taken, not when a pull last tried."""
    taken = [row.get("last_good") for row in report["worktrees"].values() if row["active"] and row.get("snapshot")]
    return min(taken) if taken else report.get("checked_at")


def status(config, as_json):
    rows = []
    now = time.time()
    root = config["destination_root"]
    with (lock(root, readers=True, shared=True) if path_type(root, directory=True) else contextlib.nullcontext()):
        for repo in config["repos"]:
            base = root / repo["name"]
            report, running = {}, False
            ages = dict.fromkeys(("age_minutes", "copy_age_minutes", "attempt_age_minutes"))
            try:
                report, mirror, lost, running = published(root, base, [config["ssh_host"], repo["path"]])
                require(report, "no backup report")
                state = report_state(report)
                for key, taken in zip(ages, (report.get("last_good"), copied_at(report), report.get("attempted_at"))):
                    ages[key] = age_minutes(taken, now)
                if state != "failed":
                    verify_copy(config, base, mirror, report)
                    require(not lost, "mirrored refs are missing or damaged")
                    age = ages["copy_age_minutes"]
                    require(age is not None and age <= config["max_age_minutes"], "backup is stale")
            except EXPECTED as exc:
                state = "failed"
                report["error"] = error_text(exc, "could not verify backup copy")
            rows.append({**report, **ages, "repo": repo["name"], "state": state, "ok": state == "good",
                         "pull_running": running})
    if as_json:
        print(wire({"repos": rows}).decode("ascii"))
    else:
        for row in rows:
            age = row["age_minutes"]
            details = ["no good copy" if age is None else f"{age:.1f} min since last good copy"]
            details += [f"{row[key]:.1f} min since last {name}" for key, name in
                        (("copy_age_minutes", "real copy"), ("attempt_age_minutes", "attempt")) if row[key] is not None]
            if row["pull_running"]:
                details.append("a pull is running")
            reasons, skipped, entries = repo_problems(row), collections.Counter(), [row]
            for tree in row.get("worktrees", {}).values():
                if tree.get("prunable"):
                    reasons["prunable worktree"] += 1
                if tree["active"]:
                    entries.append(tree)
                    skipped.update(tree.get("skipped", {}).values())
                    reasons += row_problems(dict(tree, skipped={}))
            reasons += noted(*entries)
            if row.get("error"):
                details.append(row["error"])
                del reasons[row["error"]]
            count = sum(skipped.values())
            state = row["state"] + (f" with {count} skipped" if count else "")
            details.extend(f"{n} {reason}" for reason, n in sorted((reasons + skipped).items()))
            details.extend(f"{name} may hold commits that exist nowhere else" for name in row.get("kept_mirrors", ()))
            print(f"{row['repo']}: {state} ({'; '.join(details)})")
    return int(any(row["state"] != "good" for row in rows))


def verify_copy(config, base, mirror, report):
    """Check that everything a restore of the current copy starts from is there."""
    require(path_type(mirror, directory=True), "no Git mirror")
    width = 40 if git_line(mirror, "rev-parse", "--show-object-format") == "sha1" else 64
    current = report.get("refs") or {}
    have = object_types(mirror, current.values())
    require(all(have[oid] != "missing" for oid in current.values()), "missing mirrored refs")
    bases = {}
    for key, row in report["worktrees"].items():
        if row.get("tip"):
            readable_base(mirror, row["tip"], bases)
        if (row.get("snapshot") and (row["active"] or row.get("prunable"))) or (row["active"] and not row.get("error")):
            snapshot = load_snapshot(base, key, row, width, config["file_limit"])
            verified_checkout(mirror, readable_base(mirror, snapshot["head"], bases), snapshot)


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


def restore_warnings(config, report, key, row, snapshot):
    """Everything known to be wrong, missing or old in the copy being restored."""
    taken, now = row.get("last_good"), time.time()
    known = type(taken) in (int, float) and math.isfinite(taken) and taken <= now
    when = (datetime.datetime.fromtimestamp(taken, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if known else "at an unknown time")
    texts = [f"{count} {reason}" if count > 1 else reason for reason, count in sorted(repo_problems(report).items())]
    texts += [f"{count} {reason}" if count > 1 else reason for reason, count in
              sorted(row_problems(dict(row, skipped=snapshot["skipped"])).items())]
    if not known or now - taken > config["max_age_minutes"] * 60:
        texts.append("copy is stale" + (f", {(now - taken) / 60:.1f} min old" if known else ""))
    if row.get("prunable"):
        texts.append("worktree directory is missing on the source")
    elif key is not None and not row["active"] and not row.get("bare"):
        texts.append("worktree no longer exists on the source")
    for other, tree in report["worktrees"].items():
        if other != key and tree["active"]:
            texts += [f"other worktree {tree['name']}: {reason}" for reason in sorted(row_problems(tree))]
    return (when if known else None), [f"copy captured {when}: {text}" for text in texts]


def restore(config, repo_name, worktree, target):
    root = config["destination_root"]
    repo = next((entry for entry in config["repos"] if entry["name"] == repo_name), None)
    require(repo is not None, "unknown repository")
    require(".." not in target.parts, "invalid restore destination")
    require(not os.path.lexists(target), "restore destination already exists")
    require(path_type(root, directory=True), "no backup directory")
    with lock(root, readers=True, shared=True):
        repo_dir = root / repo_name
        report, mirror, lost, running = published(root, repo_dir, [config["ssh_host"], repo["path"]])
        require(report, "no backup for this source")
        require(path_type(mirror, directory=True), "no Git mirror")
        if worktree is None:
            primary = report["worktrees"].get(report.get("primary"), {})
            selected = [report["primary"] if primary.get("snapshot") or primary.get("tip") else None]
        else:
            selected = [key for key, row in report["worktrees"].items()
                        if worktree in {row["name"], row["path"]}]
        if selected == [None]:
            row = {"name": "(no worktree)"}
        else:
            require(len(selected) == 1 and selected[0] in report["worktrees"], "unknown or ambiguous worktree")
            row = report["worktrees"][selected[0]]
        key = selected[0]
        algorithm = git_line(mirror, "rev-parse", "--show-object-format")
        width = 40 if algorithm == "sha1" else 64
        limit = config["file_limit"]
        tip = refs(mirror, (f"{PRIVATE}worktrees/{key}",)).get(f"{PRIVATE}worktrees/{key}")
        warnings = []
        if running:
            warnings.append("a pull is running; restored the copy published before it")
        if lost:
            warnings.append("mirrored refs are missing or damaged; used the recorded commits")
            tip = tip or row.get("tip")
        if row.get("snapshot"):
            snapshot = load_snapshot(repo_dir, key, row, width, limit)
        else:
            require(tip or key is None, "no restorable worktree snapshot")
            row = dict(row, last_good=report.get("checked_at"))
            warnings.append("no files were captured from this worktree; restored committed history only")
            branch = ref_allowed(row["branch"], tags=False) if row.get("branch") else None
            snapshot = {"head": tip, "branch": branch, "staged": {}, "working": {}, "skipped": {}}
        head, branch = snapshot["head"], snapshot["branch"]
        files, omitted = verified_checkout(mirror, readable_base(mirror, head, {}), snapshot)
        current = report.get("refs")
        if current is None:
            current = refs(mirror, HEADS)
        require(key is not None or current, "no copied worktree or branch")
        for ref, oid in current.items():
            ref_allowed(ref)
            require(is_oid(oid, width), "invalid mirrored ref object")
        if tip and tip != head:
            current[NEWER_HEAD] = tip
        elif tip is None and key is not None and head:
            warnings.append("the latest mirrored HEAD of this worktree is missing")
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
        broken, shallow = copy_objects(target, mirror, (set(current.values()) | {head}) - {None}, head)
        lost = sorted(ref for ref, oid in current.items() if oid in broken)
        for ref in lost:
            del current[ref]
        if lost:
            warnings.append("damaged in the mirror and not restored: " + ", ".join(lost))
        if shallow:
            warnings.append("history of the snapshot HEAD is damaged in the mirror; restored only its latest commit")
        attached = branch
        if branch and branch in current and current[branch] != head:
            warnings.append(f"{branch} kept at its mirrored tip; restored the snapshot on its own HEAD")
            attached = None
        elif branch and head:
            current.setdefault(branch, head)
        if NEWER_HEAD in current:
            warnings.append(f"the source worktree HEAD differs from this copy; that commit is kept at {NEWER_HEAD}")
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
        captured, problems = restore_warnings(config, report, key, row, snapshot)
    print(wire({"repo": repo_name, "worktree": row["name"], "to": str(target), "captured_at": captured,
                "skipped": snapshot["skipped"], "warnings": warnings + problems,
                "notes": noted(report, row)}).decode("ascii"))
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
