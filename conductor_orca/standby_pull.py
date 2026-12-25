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
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import uuid


GIT = ("git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c",
       "core.hooksPath=/dev/null", "-c", "maintenance.auto=false", "-c", "fetch.fsckObjects=true")
SSH = ("ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
       "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", "-o",
       "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes")
UPLOAD = ('env -i PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null '
          'GIT_ALLOW_PROTOCOL= GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1 '
          'git --no-optional-locks -c core.hooksPath=/dev/null '
          '-c uploadpack.hideRefs=refs/orca -c uploadpack.allowAnySHA1InWant=true '
          'upload-pack --strict --timeout=60')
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
SKIP_REASONS = {"secret-name", "excluded-state", "gitleaks", "scanner-unavailable",
                "scanner-error", "too-large", "nested-repository", "unsupported-type",
                "overlaps-skipped-path"}
EXPECTED = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, subprocess.SubprocessError)


class Failure(ValueError):
    """A diagnostic safe to return without echoing command output or file content."""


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


def git_env(source=False, transport=""):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL=transport, GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    if not source:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    if transport == "ssh":
        env.update(GIT_SSH_COMMAND=shlex.join(SSH), GIT_SSH_VARIANT="ssh")
    return env


def run(argv, *, env=None, data=None, cwd=None, timeout=60, accepted=(0,), label="command"):
    options = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    try:
        proc = subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, **options)
    except subprocess.TimeoutExpired:
        raise Failure(label + " timed out") from None
    except OSError:
        raise Failure(label + " could not start") from None
    require(proc.returncode in accepted, label + " failed")
    return proc.stdout


def git(cwd, *args, source=False, transport="", **kwargs):
    return run((*GIT, *args), cwd=cwd, env=git_env(source, transport), label="git " + args[0], **kwargs)


def git_line(cwd, *args, **kwargs):
    return os.fsdecode(git(cwd, *args, **kwargs).removesuffix(b"\n"))


def refs(cwd, prefixes, *, source=False):
    result = {}
    for line in git(cwd, "for-each-ref", "--format=%(refname) %(objectname)", *prefixes,
                    source=source).split(b"\n"):
        if line:
            name, oid = os.fsdecode(line).split(" ")
            result[name] = oid
    return result


def source_inventory(path):
    common = git_line(path, "rev-parse", "--path-format=absolute", "--git-common-dir", source=True)
    fmt = git_line(path, "rev-parse", "--show-object-format", source=True)
    trees = []
    record = {}
    for field in git(path, "worktree", "list", "--porcelain", "-z", source=True).split(b"\0"):
        key, _, value = os.fsdecode(field).partition(" ")
        if key:
            record[key] = value
        elif record:
            if "bare" not in record:
                head = record.get("HEAD", "")
                trees.append({"path": record["worktree"], "head": head if head.strip("0") else None,
                              "branch": record.get("branch")})
            record = {}
    return {"common": common, "format": fmt, "refs": refs(path, HEADS, source=True), "trees": trees}


def head_tree(cwd, head, *, source=False):
    result = {}
    if head:
        for item in git(cwd, "ls-tree", "-rz", head, source=source).split(b"\0"):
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


def worktree_metadata(path):
    return (git_line(path, "rev-parse", "--verify", "HEAD", source=True, accepted=(0, 128)) or None,
            git_line(path, "symbolic-ref", "-q", "HEAD", source=True, accepted=(0, 1)) or None,
            git(path, "ls-files", "--stage", "-z", source=True),
            git(path, "ls-files", "--others", "--exclude-standard", "-z", source=True))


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
    if not scanner:
        return "scanner-unavailable"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GITLEAKS_")}
    try:
        proc = subprocess.run([scanner, "stdin", "--redact=100", "--exit-code=42", "--no-banner",
                               "--ignore-gitleaks-allow", "--gitleaks-ignore-path", os.devnull],
                              cwd="/", env=env, input=data, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "scanner-error"
    return {0: None, 42: "gitleaks"}.get(proc.returncode, "scanner-error")


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def collides(path, skipped, parents):
    return path in skipped or path in parents or any(
        path[:i] in skipped for i, char in enumerate(path) if char == "/")


def source_snapshot(path, common, limit, algorithm):
    actual = git_line(path, "rev-parse", "--path-format=absolute", "--git-common-dir", source=True)
    top = git_line(path, "rev-parse", "--show-toplevel", source=True)
    require(os.path.realpath(actual) == os.path.realpath(common) and os.path.realpath(path) ==
            os.path.realpath(top), "worktree no longer belongs to repository")
    for attempt in range(2):
        try:
            snapshot = collect(path, limit, algorithm)
            return {"snapshot": snapshot, "retried": bool(attempt)}
        except Changed as exc:
            if attempt:
                return {"changed": exc.path}


def collect(root, limit, algorithm):
    metadata = worktree_metadata(root)
    head, branch, index_raw, other = metadata
    base = head_tree(root, head, source=True)
    index = index_tree(index_raw)
    untracked = set(os.fsdecode(p) for p in other.split(b"\0") if p)
    scanner = shutil.which("gitleaks")
    staged, working, skipped, marks = {}, {}, {}, {}
    for nested in sorted(p for p in untracked if p.endswith("/")):
        parts(nested[:-1])
        skipped[nested[:-1]] = "nested-repository"
        untracked.remove(nested)
    fd = os.open(root, DIR_FLAGS)
    try:
        for path in sorted(set(base) | index.keys() | untracked):
            entries = index.get(path, [])
            before = base.get(path)
            normal = entries[0] if entries and entries[0][0] == 0 else None
            reason = excluded(path)
            if path in untracked and reason:
                skipped[path] = reason
                continue
            if entries != ([before] if before else []):
                changes = []
                for stage, mode, oid in entries:
                    data = None
                    if mode != "160000" and (not before or oid != before[2]):
                        reason = reason or blob_reason(root, oid, limit)
                        if not reason:
                            data = git(root, "cat-file", "blob", oid, source=True)
                            reason = scan(scanner, data)
                    if reason:
                        break
                    changes.append([stage, mode, oid, encoded(data) if data is not None else None])
                if reason:
                    skipped[path] = reason
                else:
                    staged[path] = changes
            if (normal and normal[1] == "160000") or (not entries and path not in untracked):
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
                    reason = reason or scan(scanner, data)
                    if reason:
                        skipped[path] = reason
                    else:
                        working[path] = [mode, permissions, encoded(data)]
        if worktree_metadata(root) != metadata:
            raise Changed("(Git index, HEAD or file list)")
        for path, mark in marks.items():
            if observe(fd, path, None, None, algorithm)[0] != mark:
                raise Changed(path)
        if fingerprint(os.fstat(fd))[:2] != fingerprint(os.stat(root, follow_symlinks=False))[:2]:
            raise Changed("(worktree root)")
    finally:
        os.close(fd)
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
    return {"head": head, "branch": branch, "staged": staged, "working": working, "skipped": skipped}


def blob_reason(root, oid, limit):
    size = int(git(root, "cat-file", "-s", oid, source=True))
    return "too-large" if size > limit else None


def source_main(argv):
    action, path, *args = argv
    try:
        if action == "inventory":
            result = source_inventory(path)
        else:
            common, limit, algorithm = args
            result = source_snapshot(path, common, int(limit), algorithm)
    except EXPECTED as exc:
        result = {"error": error_text(exc, "source read failed")}
    print(wire(result).decode("ascii"))


# Destination side. Only validated paths, object IDs and known formats cross the
# boundary into Git refs, the filesystem, or the recovery index.


def remote(host, action, *args):
    command = shlex.join(("python3", "-I", "-B", "-", action, *args))
    raw = run((*SSH, "--", host, command), data=Path(__file__).read_bytes(), timeout=600, label="SSH source read")
    result = json.loads(raw)
    require(isinstance(result, dict), "invalid source response")
    require("error" not in result, "source could not " + ("list repository" if action == "inventory" else "read worktree"))
    return result


def inventory(config, repo):
    item = remote(config["ssh_host"], "inventory", repo["path"])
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
                require(mode in FILE_MODES and not excluded(path), "excluded staged file")
                decode_blob(blob, limit, symlink=mode == "120000")
        require(0 not in stages or len(stages) == 1, "mixed index stages")
    for path, entry in snapshot["working"].items():
        parts(path)
        if entry is not None:
            mode, permissions, blob = entry
            require(mode in FILE_MODES and type(permissions) is int and 0 <= permissions <= 0o777
                    and not excluded(path), "invalid worktree entry")
            decode_blob(blob, limit, symlink=mode == "120000")
    return snapshot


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


def write_json(path, data):
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=path.parent) as temp:
        new = Path(temp) / "report"
        new.write_bytes(wire(data))
        new.replace(path)


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex[:12]


@contextlib.contextmanager
def lock(root, *, shared=False):
    flags = os.O_RDONLY if shared else os.O_WRONLY | os.O_CREAT
    fd = os.open(root / ".pull.lock", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "invalid pull lock")
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("another pull or restore holds the lock") from None
        yield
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


def fetch(mirror, config, item, desired):
    # No fetch destination refs: only objects enter the old mirror until the
    # selected ref changes (including dated predecessor refs) can be applied.
    wants = sorted(set(desired.values()))
    if wants:
        git(mirror, "fetch", "--no-tags", "--no-recurse-submodules",
            "--no-auto-maintenance", "--no-write-fetch-head", "--upload-pack=" + UPLOAD,
            "--stdin", config["ssh_host"] + ":" + item["common"], transport="ssh",
            data=("\n".join(wants) + "\n").encode("ascii"), timeout=600)
    old = refs(mirror, (*HEADS, PRIVATE + "worktrees/"))
    now = stamp()
    backup = []
    deleted = []
    updated = []
    for ref, oid in old.items():
        target = desired.get(ref)
        if target == oid:
            continue
        if not target:
            deleted.append(f"delete {ref} {oid}")
        # Fast-forwards already retain the old commit. Do not rotate actual
        # rewrites out of the backup refs to make room for redundant ancestors.
        if target and not ref.startswith("refs/tags/"):
            ancestors = git(mirror, "merge-base", "--all", oid, target, accepted=(0, 1))
            if oid.encode("ascii") in ancestors.splitlines():
                continue
        name = PRIVATE + "backups/" + digest(os.fsencode(ref)) + "/" + now
        backup.append(f"create {name} {oid}")
    for ref, oid in desired.items():
        if old.get(ref) != oid:
            updated.append(f"update {ref} {oid}")
    # A delete may free a ref namespace for a new branch or tag of that name.
    update_refs(mirror, backup + deleted)
    update_refs(mirror, updated)


def sync_mirror(repo_dir, config, item, desired):
    mirror = repo_dir / "mirror.git"
    check_space(config)
    if path_type(mirror, directory=True):
        require(git_line(mirror, "rev-parse", "--show-object-format") == item["format"], "Git object format changed")
        fetch(mirror, config, item, desired)
    else:
        with tempfile.TemporaryDirectory(prefix=".pending-", dir=repo_dir) as name:
            temp = Path(name) / "mirror.git"
            git(repo_dir, "init", "--bare", "--template=", "--object-format=" + item["format"], str(temp))
            fetch(temp, config, item, desired)
            temp.rename(mirror)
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
        (pending / "snapshot.json").write_bytes(data)
        if snapshot["head"]:
            update_refs(mirror, [f"create {PRIVATE}snapshots/{tree_id}/{name} {snapshot['head']}"])
        pending.rename(path / name)
    return name, True


def rotate(repo_dir, mirror, trees, config):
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
    update_refs(mirror, [f"delete {ref}" for ref in refs(mirror, (PRIVATE + "snapshots/",)) if ref not in keep_refs])
    groups = collections.defaultdict(list)
    for ref in refs(mirror, (PRIVATE + "backups/",)):
        groups[ref.rsplit("/", 1)[0]].append(ref)
    update_refs(mirror, [f"delete {ref}" for group in groups.values()
                         for ref in sorted(group, reverse=True)[config["keep_backup_refs"]:]])


def pull_repo(config, repo, dry_run):
    root = config["destination_root"]
    repo_dir = root / repo["name"]
    report_path = repo_dir / "report.json"
    identity = [config["ssh_host"], repo["path"]]
    report = {"source": identity, "last_good": None, "worktrees": {}}
    prior = (read_json(report_path) if path_type(repo_dir, directory=True) else None) or {}
    require(prior.get("source", identity) == identity, "backup belongs to a different source")
    report.update(prior)
    report.update(ok=False, error="pull interrupted")
    if not dry_run:
        ensure_dir(repo_dir)
        remove_pending(repo_dir)
        write_json(report_path, report)
    mirror = None
    try:
        check_space(config)
        item, width = inventory(config, repo)
        report["primary"] = item["trees"][0]["id"] if item["trees"] else None
        trees = {key: dict(row, active=False) for key, row in report["worktrees"].items()}
        report["worktrees"] = trees
        desired = dict(item["refs"])
        captured = {}
        for tree in item["trees"]:
            key = tree["id"]
            row = trees.setdefault(key, {})
            row.update(name=tree["name"], path=tree["path"], active=True, ok=False, skipped={})
            if tree["head"]:
                desired[PRIVATE + "worktrees/" + key] = tree["head"]
            try:
                check_space(config)
                response = remote(config["ssh_host"], "snapshot", tree["path"], item["common"],
                                  str(config["file_limit"]), item["format"])
                if "changed" in response:
                    path = response["changed"]
                    parts(path)
                    row.update(error="source changed during both copy attempts", changed=path)
                    continue
                snapshot = validate_snapshot(response["snapshot"], width, config["file_limit"])
                row.update(skipped=snapshot["skipped"], retried=response.get("retried") is True)
                captured[key] = snapshot
                if snapshot["head"]:
                    desired[PRIVATE + "worktrees/" + key] = snapshot["head"]
            except EXPECTED as exc:
                row["error"] = error_text(exc, "worktree capture failed")
        mirror = None if dry_run else sync_mirror(repo_dir, config, item, desired)
        for key, snapshot in captured.items():
            row = trees[key]
            try:
                if not dry_run:
                    check_space(config)
                    name, created = save_snapshot(repo_dir, mirror, key, row, snapshot)
                    row.update(snapshot=name, created=created, last_good=time.time())
                row.update(ok=True, error=None, changed=None)
            except EXPECTED as exc:
                row["error"] = error_text(exc, "snapshot publication failed")
        report["ok"] = all(row["ok"] for row in trees.values() if row["active"])
        report["error"] = None if report["ok"] else "one or more worktrees failed"
        if report["ok"] and not dry_run:
            report["last_good"] = time.time()
    except EXPECTED as exc:
        report.update(ok=False, error=error_text(exc, "repository pull failed"))
    if not dry_run:
        write_json(report_path, report)
        if mirror is not None:
            try:
                rotate(repo_dir, mirror, report["worktrees"], config)
            except EXPECTED as exc:
                report.update(ok=False, error=error_text(exc, "rotation failed"))
                write_json(report_path, report)
    return {"repo": repo["name"], **report}


def pull(config, dry_run):
    root = config["destination_root"]
    guard = contextlib.nullcontext()
    if not dry_run:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        path_type(root, directory=True)
        guard = lock(root)
    with guard:
        rows = []
        for repo in config["repos"]:
            try:
                rows.append(pull_repo(config, repo, dry_run))
            except EXPECTED as exc:
                rows.append({"repo": repo["name"], "ok": False, "error": error_text(exc, "repository pull failed")})
    print(wire({"dry_run": dry_run, "repos": rows}).decode("ascii"))
    return int(any(not row["ok"] for row in rows))


def status(config, as_json):
    rows = []
    now = time.time()
    for repo in config["repos"]:
        base = config["destination_root"] / repo["name"]
        try:
            report = (read_json(base / "report.json") if path_type(base, directory=True) else None) or {}
            if report and report["source"] != [config["ssh_host"], repo["path"]]:
                raise Failure("backup belongs to a different source")
            mirror = path_type(base / "mirror.git", directory=True)
            complete = all(
                isinstance(row.get("snapshot"), str) and STAMP.fullmatch(row["snapshot"]) and
                path_type(snapshot_dir(base, key) / row["snapshot"], directory=True) and
                path_type(snapshot_dir(base, key) / row["snapshot"] / "snapshot.json")
                for key, row in report.get("worktrees", {}).items() if row["active"])
            last = report.get("last_good")
            age = max(0, now - last) / 60 if last is not None else None
            if not report or (report["ok"] and (not mirror or not complete)):
                state = "missing"
            elif not report["ok"]:
                state = "failed"
            else:
                state = "stale" if age is None or age > config["max_age_minutes"] else "good"
            rows.append({"repo": repo["name"], "age_minutes": age, "state": state, **report})
        except EXPECTED as exc:
            rows.append({"repo": repo["name"], "age_minutes": None, "state": "failed",
                         "error": error_text(exc, "could not read backup status")})
    if as_json:
        print(wire({"repos": rows}).decode("ascii"))
    else:
        for row in rows:
            age = row["age_minutes"]
            minutes = "no good copy" if age is None else f"{age:.1f} min since last good copy"
            print(f"{row['repo']}: {row['state']} ({minutes})")
    return int(any(row["state"] != "good" for row in rows))


def checkout_plan(base, snapshot):
    files = {path: (mode, None, oid) for path, (_, mode, oid) in base.items()}
    for path, entries in snapshot["staged"].items():
        files.pop(path, None)
        if entries and entries[0][0] == 0:
            _, mode, oid, _ = entries[0]
            files[path] = (mode, None, oid)
    for path, entry in snapshot["working"].items():
        if entry is None:
            files.pop(path, None)
        else:
            files[path] = tuple(entry)
    seen = {}
    leaves = set()
    for path in files:
        names = parts(path)
        key = tuple(map(mac_name, names))
        leaves.add(key)
        for i in range(1, len(names) + 1):
            prefix = key[:i]
            spelling = tuple(names[:i])
            require(seen.setdefault(prefix, spelling) == spelling, "paths collide on a Mac filesystem")
    require(not any(key[:i] in leaves for key in leaves for i in range(1, len(key))),
            "file or symlink overlaps a directory")
    return files


def populate_index(target, snapshot, width, limit):
    head = snapshot["head"]
    git(target, "read-tree", head or "--empty")
    removes, entries = [], []
    for path, staged in snapshot["staged"].items():
        removes.append(os.fsencode(f"0 {'0' * width}\t{path}\0"))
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
    path_type(root, directory=True)
    repo = next((entry for entry in config["repos"] if entry["name"] == repo_name), None)
    require(repo is not None, "unknown repository")
    require(".." not in target.parts, "invalid restore destination")
    require(not os.path.lexists(target), "restore destination already exists")
    with lock(root, shared=True):
        repo_dir = root / repo_name
        require(path_type(repo_dir, directory=True), "no repository backup")
        report = read_json(repo_dir / "report.json")
        require(report and report["source"] == [config["ssh_host"], repo["path"]], "no backup for this source")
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
        sid = row.get("snapshot")
        require(isinstance(sid, str) and STAMP.fullmatch(sid), "no good worktree snapshot")
        directory = snapshot_dir(repo_dir, key)
        require(path_type(directory, directory=True) and path_type(directory / sid, directory=True), "missing snapshot")
        snapshot = read_json(directory / sid / "snapshot.json")
        algorithm = git_line(mirror, "rev-parse", "--show-object-format")
        width = 40 if algorithm == "sha1" else 64
        limit = config["file_limit"]
        validate_snapshot(snapshot, width, limit)
        files = checkout_plan(head_tree(mirror, snapshot["head"]), snapshot)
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
        refspec = ["+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*"]
        if snapshot["head"]:
            refspec.append(snapshot["head"])
        git(target, "fetch", "--no-tags", "--no-auto-maintenance", "--no-recurse-submodules",
            "--no-write-fetch-head", "--update-head-ok", str(mirror), *refspec, transport="file", timeout=600)
        head, branch = snapshot["head"], snapshot["branch"]
        if branch:
            git(target, "symbolic-ref", "HEAD", branch)
            if head:
                update_refs(target, [f"update {branch} {head}"])
            else:
                update_refs(target, [f"delete {branch}"])
        else:
            update_refs(target, [f"update HEAD {head}"])
        populate_index(target, snapshot, width, limit)
        materialize(target, files, limit)
    print(wire({"repo": repo_name, "worktree": row["name"], "to": str(target),
                "skipped": snapshot["skipped"]}).decode("ascii"))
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
