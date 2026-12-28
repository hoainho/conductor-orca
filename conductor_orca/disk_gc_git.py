"""Read-only Git evidence used by sweep, and self-contained recovery bundles."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from .disk_gc import directory_at
from .disk_gc_references import Unverified

STORE_MARKERS = frozenset(("HEAD", "objects", "refs"))
OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
KINDS = {b"commit", b"tree", b"blob", b"tag"}
BATCH = ("cat-file", "--batch-check=%(objectname) %(objecttype)")


@contextmanager
def regular_file(path):
    path = Path(os.path.abspath(path))
    with ExitStack() as stack:
        parent = stack.enter_context(directory_at(path.anchor))
        for name in path.parts[1:-1]:
            parent = stack.enter_context(directory_at(name, parent))
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Unverified("not a regular file")
        yield handle


def git(local, root, *args, input_data=None, reject_stderr=True):
    return local.run("git", "-c", "core.fsmonitor=false", f"--git-dir={root}", *args,
                     input_data=input_data, reject_stderr=reject_stderr)


def store(root):
    return (stat.S_ISDIR(root.lstat().st_mode) and stat.S_ISREG((root / "HEAD").lstat().st_mode)
            and all(stat.S_ISDIR((root / name).lstat().st_mode) for name in ("objects", "refs")))


def validate_store(root, allowed_alternates=()):
    if root.resolve() != root or not store(root):
        raise Unverified("Git store not physical")
    # Git resolves symlinks and config includes itself, so only give it self-contained
    # stores with physical metadata, and alternates explicitly named as durable.
    for name in ("config", "config.worktree", "commondir", "packed-refs", "shallow"):
        path = root / name
        if os.path.lexists(path) and (name == "commondir" or not stat.S_ISREG(path.lstat().st_mode)):
            raise Unverified("unsupported Git metadata")
        if name.startswith("config") and os.path.lexists(path):
            with regular_file(path) as handle:
                if re.search(rb"(?im)^\s*\[\s*include", handle.read()):
                    raise Unverified("Git config includes external data")
    info = root / "objects/info"
    if os.path.lexists(info) and not stat.S_ISDIR(info.lstat().st_mode):
        raise Unverified("Git objects/info is not physical")
    alternates = info / "alternates"
    if os.path.lexists(alternates):
        with regular_file(alternates) as handle:
            paths = [root / "objects" / os.fsdecode(line) for line in handle.read().splitlines() if line]
        if not paths or any(Path(os.path.normpath(p)) not in allowed_alternates or p.resolve(strict=True) not in allowed_alternates
                            for p in paths):
            raise Unverified("Git alternates broken or not durable")
    if os.path.lexists(info / "http-alternates"):
        raise Unverified("Git HTTP alternates are not durable")
    # In a normal store Git only looks in fanout directories, packs and refs.
    # Reject links there before Git gets a chance to open an outside object.
    for start in (root / "objects", root / "refs", root / "logs"):
        if not os.path.lexists(start):
            continue
        pending = [start]
        while pending:
            path = pending.pop()
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise Unverified("invalid Git store directory")
            with os.scandir(path) as entries:
                for child in entries:
                    if child.is_dir(follow_symlinks=False):
                        pending.append(Path(child.path))
                    elif not child.is_file(follow_symlinks=False):
                        raise Unverified("non-regular Git store member")


def object_types(local, root, ids):
    if not ids:
        return {}
    lines = git(local, root, *BATCH, input_data=b"\n".join(ids) + b"\n").splitlines()
    if len(lines) != len(ids):
        raise Unverified("incomplete Git object check")
    found = {}
    for oid, line in zip(ids, lines):
        parts = line.split()
        if len(parts) != 2 or parts[0] != oid or parts[1] not in KINDS | {b"missing"}:
            raise Unverified("invalid Git object check")
        if parts[1] != b"missing":
            found[oid] = parts[1]
    return found


class DurableObjects:
    def __init__(self, local, paths, state, private_name):
        self.local = local
        self.stores = []
        self.sizes = {}
        self.known = {}
        for path in paths:
            if (not path.is_absolute() or path.resolve() != path or path.is_relative_to(state)
                    or state.is_relative_to(path) or any(private_name(part) for part in path.parts)):
                raise Unverified(f"unsafe durable Git path: {path}")
            root = path / ".git" if os.path.lexists(path / ".git") else path
            validate_store(root)
            name = git(local, root, "rev-parse", "--show-object-format").strip().decode("ascii")
            if name not in ("sha1", "sha256"):
                raise Unverified("unsupported durable Git object format")
            self.stores.append((root, name))
        self.alternates = {root / "objects" for root, _ in self.stores}

    def matching(self, expected, *, fresh=False):
        cache = {} if fresh else self.known
        pending = {oid: kind for oid, kind in expected.items() if oid not in cache}
        for root, name in self.stores:
            ids = [oid for oid in pending if len(oid) == (40 if name == "sha1" else 64)]
            for oid, kind in object_types(self.local, root, ids).items():
                if kind != pending.pop(oid):
                    raise Unverified("unexpected durable Git object type")
                cache[oid] = kind
        cache.update(dict.fromkeys(pending))
        return {oid for oid, kind in expected.items() if cache[oid] == kind}

    def blob_sizes(self):
        if not self.sizes:
            for root, name in self.stores:
                sizes = self.sizes.setdefault(name, set())
                lines = git(self.local, root, "cat-file", "--batch-all-objects",
                            "--batch-check=%(objecttype) %(objectsize)", "--unordered").splitlines()
                sizes.update(int(line[5:]) for line in lines if line.startswith(b"blob "))
        return self.sizes

    def blob_ids(self, path, info):
        return blob_ids(path, info, (name for name, sizes in self.blob_sizes().items() if info.st_size in sizes))


def blob_ids(path, info, formats):
    digests = [hashlib.new(name, usedforsecurity=False) for name in formats]
    if not digests:
        return ()
    header = b"blob %d\0" % info.st_size
    for digest in digests:
        digest.update(header)
    with regular_file(path) as handle:
        if identity(os.fstat(handle.fileno())) != identity(info):
            raise Unverified("file changed before Git hash")
        while data := handle.read(1024 * 1024):
            for digest in digests:
                digest.update(data)
        if identity(os.fstat(handle.fileno())) != identity(info):
            raise Unverified("file changed during Git hash")
    return tuple(digest.hexdigest().encode("ascii") for digest in digests)


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_blocks, info.st_mtime_ns,
            info.st_ctime_ns, info.st_nlink, getattr(info, "st_flags", 0))


@dataclass(frozen=True, slots=True)
class RepoProof:
    durable_needed: dict
    bundle_refs: dict
    object_format: str
    checkout_index: dict


def repo_proof(local, root, durable):
    validate_store(root, durable.alternates)
    if os.path.lexists(root / "worktrees") or os.path.lexists(root / "modules"):
        raise Unverified("Git store owns linked checkout(s) or submodule(s)")
    lines = git(local, root, "for-each-ref", "--format=%(objectname) %(refname)").splitlines()
    refs = {}
    for line in lines:
        oid, _, ref = line.partition(b" ")
        if not OID.fullmatch(oid) or not ref.startswith(b"refs/"):
            raise Unverified("invalid Git ref")
        refs[ref] = oid
    if b"refs/stash" in refs or os.path.lexists(root / "logs/refs/stash"):
        return None
    head = git(local, root, "rev-parse", "--verify", "HEAD").strip()
    if not OID.fullmatch(head):
        raise Unverified("invalid Git HEAD")
    # Include detached HEAD and reflog-only commits, not just branch tips.
    if head not in refs.values():
        refs[b"refs/sweep-recovery/HEAD"] = head
    extra = git(local, root, "rev-list", "--reflog", "--not", "--all", "HEAD").splitlines()
    for oid in extra:
        if not OID.fullmatch(oid):
            raise Unverified("invalid Git reflog")
        refs.setdefault(b"refs/sweep-recovery/reflog/" + oid, oid)
    ids = tuple(dict.fromkeys(git(local, root, "rev-list", "--objects", "--no-object-names",
                                  "--all", "--reflog", "HEAD").splitlines() + list(refs.values())))
    if not all(OID.fullmatch(oid) for oid in ids):
        raise Unverified("invalid Git history")
    objects = object_types(local, root, ids)
    if len(objects) != len(ids):
        raise Unverified("Git history has missing objects")
    # The index may be the only owner of a staged blob, even if the file in the
    # checkout no longer has its bytes. Do not remove a store in that situation.
    index = {}
    if os.path.lexists(root / "index"):
        if not stat.S_ISREG((root / "index").lstat().st_mode):
            raise Unverified("Git index is not a regular file")
        names = git(local, root, "ls-files", "--stage", "-z").split(b"\0")
        index_blobs = {}
        for line in names[:-1]:
            header, path = line.split(b"\t", 1)
            mode, oid, stage = header.split()
            if not OID.fullmatch(oid) or mode == b"160000" or stage != b"0":
                raise Unverified("Git index has submodules or unmerged entries")
            index[path] = (mode, oid)
            if oid not in objects:
                index_blobs[oid] = b"blob"
        if len(durable.matching(index_blobs)) != len(index_blobs):
            raise Unverified("Git index has unique staged data")
    present = durable.matching(objects)
    missing = set(objects) - present
    bundle_refs = {ref: oid for ref, oid in refs.items() if oid in missing}
    covered = set()
    if missing:
        # Most copies only add new tips. Check that those histories cover all missing
        # objects; fall back to all local refs if a durable store has an incomplete tip.
        covered = set(git(local, root, "rev-list", "--objects", "--no-object-names", "--stdin",
                          input_data=b"\n".join(bundle_refs.values()) + b"\n").splitlines()) if bundle_refs else set()
        covered.update(bundle_refs.values())
        if not missing <= covered:
            bundle_refs = refs
            covered = objects.keys()
    required = {oid: kind for oid, kind in objects.items() if oid not in covered}
    return RepoProof(required, bundle_refs, "sha1" if len(head) == 40 else "sha256", index)


def create_bundle(local, root, proof, tmp_root, destination):
    """Create only selected recovery refs without writing to the candidate repository."""
    with tempfile.TemporaryDirectory(prefix="bundle-", dir=tmp_root) as temp:
        repo = Path(temp) / "repo"
        local.run("git", "init", "--bare", "--quiet", f"--object-format={proof.object_format}", str(repo))
        # The private temporary Git store borrows the original objects. The bundle
        # itself has no prerequisites and can be restored independently of either store.
        (repo / "objects/info/alternates").write_bytes(os.fsencode(root / "objects") + b"\n")
        updates = b"".join(b"create " + name + b" " + oid + b"\n" for name, oid in proof.bundle_refs.items())
        git(local, repo, "update-ref", "--stdin", input_data=updates)
        bundle = Path(temp) / "recovery.bundle"
        git(local, repo, "bundle", "create", str(bundle), "--all", reject_stderr=False)
        # Verify in an empty repository, independent of the proxy's alternates.
        verify = Path(temp) / "verify"
        local.run("git", "init", "--bare", "--quiet", f"--object-format={proof.object_format}", str(verify))
        git(local, verify, "bundle", "verify", str(bundle), reject_stderr=False)
        heads = dict((ref, oid) for oid, ref in (line.split(b" ", 1) for line in
                     git(local, verify, "bundle", "list-heads", str(bundle)).splitlines()))
        if heads != proof.bundle_refs:
            raise Unverified("Git bundle refs do not match recovery plan")
        with regular_file(bundle) as handle:
            os.fsync(handle.fileno())
        os.chmod(bundle, 0o600)
        os.link(bundle, destination, follow_symlinks=False)
