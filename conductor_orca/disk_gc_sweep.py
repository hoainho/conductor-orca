"""Seven-day Conductor storage retention. Inventory and policy precede any mutation."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time
from urllib.parse import unquote
import uuid

from . import common
from .disk_gc import DAY, directory_at, disk_lock, dispatch_index, ledger_time
from .disk_gc_git import (DurableObjects, STORE_MARKERS, checkout_clean, create_bundle, identity,
                          regular_file, repo_proof, worktree_gitdir)
from .disk_gc_observe import Paths, dispatched_time, open_item_paths, process_snapshot, worker_inventory
from .disk_gc_references import References, Unverified
from .disk_gc_stage import Stage, hook_lock, hook_state, open_parent, scope_path

ROOTS = ("claude-dispatch", "scratch", "checkpoints")
PRIVATE = ("playpark", "smartosc")
DEPENDENCIES = frozenset(("node_modules", ".venv", "venv", "_cacache", ".pnpm-store", "__pycache__"))
LOCKS = frozenset(("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock",
                   "bun.lockb", "uv.lock", "poetry.lock", "Pipfile.lock", "requirements.txt", "Cargo.lock"))
BUILDS = frozenset((".next", "dist", "out", "target", "DerivedData", ".build"))
BUILD_MARKERS = frozenset(("package.json", "Cargo.toml", "pyproject.toml"))
EXPORT_MARKERS = BUILD_MARKERS | {"index.html"}
MEDIA = frozenset((".f32le", ".raw", ".pcm", ".exr", ".png", ".jpg", ".webp", ".gif", ".mp4", ".mov", ".webm"))
PERMANENT = frozenset(("keep.tsv", "scope.json", "run.json", "hook-flags.jsonl", "orca-ledger.jsonl"))
BUDGET = 60 * 1024**3
MAX_LOCK_BYTES = 16 * 1024**2
DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config/retention.json"
LOCAL_SPEC = re.compile(rb'''(?:file|link):(?:"([^"\r\n]+)"|'([^'\r\n]+)'|([^\s"'#,}\]]+))''')
ITEM_TOKENS = re.compile(r"(?:^|[-_])(?:[a-z]+)?([1-9][0-9]{0,15})(?=[-_.]|$)", re.I)
UUID_NAME = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", re.I)
TEMP_SUFFIX = re.compile(r"\.[a-zA-Z0-9]{8,10}\Z")
HASHED_ASSET = re.compile(r".+-[A-Za-z0-9_-]{8,}\.(?:js|css)\Z")
SOURCE_SUFFIXES = {".ts", ".tsx", ".vue", ".py", ".blend"}
LEGACY_BUILD = re.compile(r"(?:^(?:dist|build)-|-(?:dist|build)$)")
HANDLED_ERRORS = (OSError, Unverified, ValueError, RuntimeError)


def when(info):
    return max(info.st_mtime, info.st_ctime)


def overlap(left, right):
    left, right = References.key(left), References.key(right)
    return left.is_relative_to(right) or right.is_relative_to(left)


def json_at(path):
    with regular_file(path) as handle:
        return json.load(handle)


def atomic_report(destination, data):
    fd, name = common.exclusive_temp(destination.parent, ".storage-report-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, ensure_ascii=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, destination)
        with directory_at(destination.parent) as parent:
            os.fsync(parent)
    finally:
        Path(name).unlink(missing_ok=True)


def named_items(name):
    stem = TEMP_SUFFIX.sub("", name)
    return frozenset() if UUID_NAME.fullmatch(stem) else frozenset(map(int, ITEM_TOKENS.findall(stem)))


@dataclass(frozen=True, slots=True)
class Keep:
    paths: frozenset
    numbers: frozenset
    problems: tuple

    def matches(self, path, items):
        return (not self.numbers.isdisjoint(items) or not self.numbers.isdisjoint(named_items(path.name))
                or any(overlap(path, protected) for protected in self.paths))


def read_keep(path):
    # Keep any valid rows even when another row prevents apply.
    problems, paths, items = [], set(), set()
    try:
        with regular_file(path) as handle:
            rows = handle.read().decode("utf-8").splitlines()
        for k, line in enumerate(rows, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                key, why, who, stamp = line.split("\t")
                if not all(value.strip() for value in (key, why, who, stamp)) or date.fromisoformat(stamp).isoformat() != stamp:
                    raise ValueError
                if (match := re.fullmatch(r"item:([1-9][0-9]{0,15})", key)):
                    items.add(int(match[1]))
                else:
                    entry = Path(key)
                    if not entry.is_absolute() or str(entry) != key or ".." in entry.parts:
                        raise ValueError
                    paths.add(entry)
                    paths.add(entry.resolve(strict=True))
            except HANDLED_ERRORS:
                problems.append(f"keep.tsv: invalid or missing target at line {k}")
    except HANDLED_ERRORS as exc:
        problems.append(f"keep.tsv: {type(exc).__name__}")
    if not paths and not items:
        problems.append("keep.tsv: no valid rows")
    return Keep(frozenset(paths), frozenset(items), tuple(problems))


@dataclass(frozen=True, slots=True)
class Retention:
    approved: bool
    durable: tuple
    patterns: dict
    slots_expire_from: datetime | None
    slot_quiet_days: int

    def private_name(self, name):
        lower = name.casefold()
        return next((company for company, patterns in self.patterns.items()
                     if company in lower or any(pattern.search(name) for pattern in patterns)), None)


def retention(path):
    raw = json_at(path)
    if not isinstance(raw, dict):
        raise Unverified("invalid retention.json")
    policy = raw.get("report_only_patterns", {})
    if not isinstance(policy, dict) or set(policy) - set(PRIVATE):
        raise Unverified("invalid retention privacy patterns")

    def strings(values):
        if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
            raise Unverified("invalid retention.json list")
        return tuple(dict.fromkeys(values))

    try:
        patterns = {company: tuple(re.compile(pattern, re.I) for pattern in strings(policy.get(company, [company])))
                    for company in PRIVATE}
    except re.error as exc:
        raise Unverified("invalid retention privacy pattern") from exc
    approved = all(isinstance(raw.get(k), str) and raw[k].strip() for k in ("approved_by", "approved_ref"))
    expiry = raw.get("slots_expire_from", "")
    days = raw.get("slot_quiet_days", 7)
    if expiry != "" and ledger_time(expiry) is None:
        raise Unverified("slots_expire_from must be empty or ISO 8601 with a timezone")
    if type(days) is not int or days < 7:
        raise Unverified("slot_quiet_days must be an integer >= 7")
    return Retention(approved, tuple(map(Path, strings(raw.get("durable_repos", [])))), patterns, ledger_time(expiry), days)


@dataclass(frozen=True, slots=True)
class Binding:
    company: str
    items: frozenset
    workspaces: frozenset
    dispatches: frozenset
    first_launch: tuple | None


class Bindings:
    def __init__(self, index, policy):
        self.index = index
        self.policy = policy
        self.by_item, self.by_name = defaultdict(list), {}
        seen = set()
        for info, dispatches in index.values():
            key = tuple(dispatches)
            if key not in seen and dispatches:
                seen.add(key)
                for item in info["items"]:
                    self.by_item[item].append((info, dispatches))

    def get(self, path):
        name = path.name
        if name in self.by_name:
            return self.by_name[name]
        first, ids = self.index.get(name, ({}, ()))
        named = named_items(name)
        linked = [(first, ids)] if first else []
        if not ids:
            for num in named:
                linked.extend(self.by_item.get(num, ()))
        companies, items, workspaces, dispatches = set(), set(named), set(), set()
        for info, ids in linked:
            companies.update(info["companies"])
            items.update(info["items"])
            workspaces.update(References.key(Path(name)) for name in info["worktrees"])
            dispatches.update(ids)
        private = next((company for company in PRIVATE if company in companies), None) or self.policy.private_name(name)
        binding = Binding(private or (next(iter(companies)) if len(companies) == 1 else "unknown"),
                          frozenset(items), frozenset(workspaces), frozenset(dispatches), first.get("first_launch"))
        self.by_name[name] = binding
        return binding


def read_bindings(policy):
    path = Path(common.ledger_path())
    if not stat.S_ISREG(path.lstat().st_mode):
        raise Unverified("ledger is not a physical regular file")
    return Bindings(dispatch_index(path, None), policy)


@dataclass(slots=True)
class Node:
    info: os.stat_result
    children: dict | None = None
    newest: float = 0
    git: bool = False
    complete: bool = True
    latest: float = 0

    @property
    def kind(self):
        return stat.S_IFMT(self.info.st_mode)


def inventory(path, dev, info=None, parent=None):
    if info is None:
        info = os.stat(path, dir_fd=parent, follow_symlinks=False)
    kind = stat.S_IFMT(info.st_mode)
    if info.st_dev != dev:
        return Node(info, complete=False)
    if kind != stat.S_IFDIR:
        return Node(info, newest=when(info), latest=when(info))
    with directory_at(path, parent) as fd, os.scandir(fd) as entries:
        if identity(os.fstat(fd)) != identity(info):
            raise Unverified("directory changed at inventory")
        children = {e.name: inventory(e.name, dev, e.stat(follow_symlinks=False), fd) for e in entries}
        if identity(os.fstat(fd)) != identity(info):
            raise Unverified("directory changed during inventory")
    # An in-scope directory may contain an unrelated bare store, regardless of its name.
    git_dir = (STORE_MARKERS <= children.keys() and children["HEAD"].kind == stat.S_IFREG
               and all(children[name].kind == stat.S_IFDIR for name in ("objects", "refs")))
    newest = max((c.newest for name, c in children.items() if name not in DEPENDENCIES and not c.git and name != ".git"),
                 default=0) if not git_dir else 0
    return Node(info, children, newest, git_dir, all(child.complete for child in children.values()),
                max(when(info), max((child.latest for child in children.values()), default=0)))


def targets(state, errors):
    for name in ROOTS:
        root = state / name
        try:
            if not stat.S_ISDIR(root.lstat().st_mode):
                raise Unverified("scope is not a physical directory")
            with os.scandir(root) as entries:
                yield from sorted(Path(e.path) for e in entries)
        except FileNotFoundError:
            pass
        except HANDLED_ERRORS as exc:
            errors.append(f"{root}: {exc}")
    with os.scandir(state) as entries:
        yield from sorted(Path(e.path) for e in entries if e.name.startswith(("nick-", "nho-")) or hook_state(e.name))


def manifest(node, *, relocated=False, link_times=False, excluded=None):
    # The root ctime can change on rename. Never ignore any child ctime except for
    # hard links whose sibling name can itself be renamed during this transaction.
    digest = hashlib.sha256()
    changed_dirs = {parts[:i] for parts in excluded or () for i in range(len(parts))}

    def collect(n, parts):
        if excluded is not None and parts in excluded:
            return
        values = identity(n.info)
        if parts in changed_dirs:
            # Removing a direct child changes the parent's directory mtime/ctime,
            # blocks and link count, but not its identity. Children are checked instead.
            values = (*values[:3], values[-1])
        elif (relocated and not parts) or (link_times and n.kind != stat.S_IFDIR and n.info.st_nlink > 1):
            values = (*values[:6], 0, *values[7:])
        digest.update(repr((parts[-1] if parts else "", values, n.complete)).encode("utf-8", "backslashreplace"))
        if n.children is not None:
            for child, meta in sorted(n.children.items()):
                collect(meta, (*parts, child))

    collect(node, ())
    return digest.digest()


def allocated(info):
    return info.st_blocks * 512


def node_parts(path, node):
    yield path, node
    if node.children is not None:
        for name, child in node.children.items():
            yield from node_parts(path / name, child)


@dataclass(slots=True, eq=False)
class Candidate:
    path: Path
    node: Node
    kind: str
    proof: object = None
    row: dict = field(init=False)
    token: str = ""
    post: bytes = b""

    def __post_init__(self):
        self.row = {"path": str(self.path), "kind": self.kind, "allocated_bytes": 0, "removed": False}


@dataclass(slots=True, eq=False)
class Entry:
    path: Path
    binding: Binding
    node: Node
    signatures: tuple
    row: dict = field(init=False)
    classified: list = field(default_factory=list)
    candidates: list = field(default_factory=list)

    def __post_init__(self):
        self.row = {"path": str(self.path), "company": self.binding.company, "items": sorted(self.binding.items),
                    "newest_at": (self.node.newest or when(self.node.info)), "allocated_bytes": 0, "keep": False}


class Planner:
    def __init__(self, state, policy, bindings, keep, workers, processes, refs, durable, report, now, metadata_only):
        self.state, self.policy, self.bindings, self.keep = state, policy, bindings, keep
        self.workers, self.processes, self.refs, self.durable = workers, processes, refs, durable
        self.report, self.now, self.cutoff, self.metadata_only = report, now, now - 7 * DAY, metadata_only
        self.lockfiles = {}
        self.pinned = set()

    def recent(self, node):
        return (node.newest or when(node.info)) > self.cutoff

    def keep_tree(self, entry, path, node, why):
        entry.classified.append((path, node, why, None))

    def add(self, entry, path, node, kind, proof=None):
        plan = Candidate(path, node, kind, proof)
        entry.candidates.append(plan)
        entry.classified.append((path, node, None, plan))

    def lock_targets(self, parent, children):
        if parent in self.lockfiles:
            return self.lockfiles[parent]
        result = None
        locks = LOCKS & children.keys()
        if locks and self.metadata_only:
            result = "payload-not-read"
        else:
            for name in sorted(locks):
                node = children[name]
                if node.kind != stat.S_IFREG or node.info.st_size > MAX_LOCK_BYTES or name == "bun.lockb":
                    result = "lockfile-unverified"
                    continue
                with regular_file(parent / name) as handle:
                    if identity(os.fstat(handle.fileno())) != identity(node.info):
                        raise Unverified("lockfile changed during inventory")
                    raw = handle.read(MAX_LOCK_BYTES + 1)
                    if len(raw) > MAX_LOCK_BYTES or identity(os.fstat(handle.fileno())) != identity(node.info):
                        raise Unverified("lockfile changed during inventory")
                if name == "package-lock.json" or name == "npm-shrinkwrap.json":
                    json.loads(raw)
                matches = list(LOCAL_SPEC.finditer(raw))
                if len(matches) != len(re.findall(rb"(?:file|link):", raw)):
                    result = "local-lock-dependency"
                for match in matches:
                    text = next(value for value in match.groups() if value is not None)
                    if not text:
                        continue
                    literal = Path(os.path.normpath(parent / unquote(os.fsdecode(text))))
                    target = literal.resolve()
                    self.pinned.update((literal, target))
                    if (not literal.is_relative_to(parent) or not target.is_relative_to(parent)
                            or b"%" in text or b"\\" in text):
                        result = "local-lock-dependency"
        self.lockfiles[parent] = result
        return result

    def protection(self, path, node, *, symlinks=True):
        name = path.name
        if self.policy.private_name(name) or (node.children is not None and self.bindings.get(path).company in PRIVATE):
            return "report-only-company"
        if (name in PERMANENT or path.suffix == ".bundle" or name.endswith(".json.lock")
                or (name == "scratch" and node.children == {})):
            return "permanent"
        if node.info.st_dev != self.dev:
            return "filesystem-boundary"
        if node.kind not in (stat.S_IFDIR, stat.S_IFREG) and (symlinks or node.kind != stat.S_IFLNK):
            return "symlink" if node.kind == stat.S_IFLNK else "special-file"
        if self.keep.matches(path, self.bindings.get(path).items if node.children is not None else ()):
            return "keep-list"
        if self.refs is not None and References.key(path) in self.refs:
            return "open-item-reference"
        return None

    def classify(self, entry, path, node, parent, exported=None, checkout=False):
        name, kids = path.name, node.children
        if reason := self.protection(path, node):
            self.keep_tree(entry, path, node, reason)
            return
        if not node.complete:
            reason = "filesystem-boundary"
        elif node.git and (self.metadata_only or not self.durable.stores):
            reason = "payload-not-read" if self.metadata_only else "no-durable-repos"
        elif node.git:
            try:
                root, tree = (path.parent, Node(node.info, parent)) if name == ".git" else (path, node)
                if self.directory_fence(root, tree, markers={path}):
                    reason = "contains-protected-data"
                elif (proof := self.git_proof(path)) is None:
                    reason = "git-stash"
                elif name == ".git" and not checkout_clean(self.durable.local, path):
                    reason = "checkout-unique-data"
                else:
                    self.add(entry, path, node, "git-repo", proof)
                    return
            except HANDLED_ERRORS as exc:
                reason = self.git_failure(path, exc)
        elif name == ".git":
            reason = "git-unverified"
        elif kids is not None:
            checkout = checkout or ".git" in kids
            deps = name in DEPENDENCIES
            hashed_name = LEGACY_BUILD.search(name) is not None
            hashed = hashed_name and self.hashed_build(node)
            build = name in BUILDS or hashed
            if hashed_name and not hashed:
                exported = "unverified-static-build"
            elif not exported and self.markers(kids, EXPORT_MARKERS):
                exported = "exported-source"
            if checkout and (deps or build):
                reason = "checkout-data"
            elif deps and not self.markers(parent, LOCKS):
                reason = "missing-lockfile"
            elif build and not hashed and not self.markers(parent, BUILD_MARKERS):
                reason = "missing-build-manifest"
            elif deps or build:
                reason = self.lock_targets(path.parent, parent) or self.directory_fence(path, node)
                if reason is None:
                    self.add(entry, path, node, "dependency" if deps else "build")
                    return
            else:
                self.directory(entry, path, node)
                for child, meta in kids.items():
                    self.classify(entry, path / child, meta, kids, exported, checkout)
                return
        elif hook_state(name):
            if when(node.info) <= self.cutoff:
                self.add(entry, path, node, "hook-state")
                return
            reason = "recent"
        elif checkout:
            reason = "checkout-data"
        elif name in EXPORT_MARKERS or name in LOCKS:
            # Keep evidence used to distinguish generated directories and source
            # exports on the next run, even if the marker's blob exists elsewhere.
            reason = "source-or-lock-manifest"
        elif path.suffix.lower() in MEDIA and self.refs is None:
            reason = "item-references-unverified"
        elif path.suffix.lower() in MEDIA and not exported:
            self.add(entry, path, node, "media")
            return
        else:
            reason = exported or "unknown-content"
        self.keep_tree(entry, path, node, reason)

    def directory(self, entry, path, node):
        if allocated(node.info):
            self.keep_tree(entry, path, Node(node.info), "directory")

    def git_proof(self, path, linked=()):
        return repo_proof(self.durable.local, path, self.durable, linked=linked)

    def git_failure(self, path, exc):
        self.report["errors"].append(f"{path}: {exc}")
        return "git-unverified"

    def hashed_build(self, node):
        kids = node.children
        assets = kids.get("assets")
        return (self.markers(kids, {"index.html"}) and assets is not None and assets.children is not None
                and sum(m.kind == stat.S_IFREG and bool(HASHED_ASSET.fullmatch(p.name))
                        for p, m in node_parts(Path("assets"), assets)) >= 5
                and not any(p.name in {"package.json", ".git", "src"} or n.git or p.suffix.lower() in SOURCE_SUFFIXES
                            for p, n in node_parts(Path(), node)))

    @staticmethod
    def markers(children, names):
        return any(name in children and children[name].kind == stat.S_IFREG for name in names)

    def directory_fence(self, path, node, *, markers=()):
        for child, meta in node_parts(path, node):
            if child == path:
                continue
            if (self.protection(child, meta, symlinks=bool(markers))
                    or ((child.name == ".git" or meta.git) and child not in markers)):
                return "contains-protected-data"
            if not markers and (child.name == "scratch" and meta.children is not None
                                or child.parent == path and path.name in BUILDS
                                and meta.children and self.markers(meta.children, EXPORT_MARKERS)):
                return "contains-exported-source"
        return None

    def slot(self, entry, path, node, first):
        stamp, company = first
        reason = (self.protection(path, node) or
                  ("slot-company-or-launch-unverified" if stamp is None or company not in ("personal", "pixelforge")
                   or entry.binding.company != company else None) or
                  ("slot-recent" if node.latest > self.now - self.policy.slot_quiet_days * DAY else None) or
                  ("item-references-unverified" if self.refs is None else None))
        if reason:
            self.keep_tree(entry, path, node, reason)
            return

        held, stores, linked, plans = {}, {}, defaultdict(dict), {}

        def discover(root, meta):
            if reason := self.protection(root, meta):
                held[root] = reason
            elif meta.git:
                stores[root] = (root, meta)
            elif meta.children is not None:
                marker, gitdir = meta.children.get(".git"), root / ".git"
                if marker and marker.git:
                    stores[gitdir] = (root, meta)
                elif marker and marker.kind == stat.S_IFREG and not self.metadata_only:
                    try:
                        admin = worktree_gitdir(gitdir)
                        peers = linked[admin.parent.parent]
                        peers[admin] = None if admin in peers else (root, meta)
                        held[root] = "git-linked-unverified"
                    except HANDLED_ERRORS as exc:
                        held[root] = self.git_failure(gitdir, exc)
                elif marker:
                    held[root] = "git-unverified"
                for name, child in meta.children.items():
                    if name != ".git":
                        discover(root / name, child)

        discover(path, node)
        for gitdir, (root, meta) in stores.items():
            peers = linked.get(gitdir, {})
            members = [(root, meta), *filter(None, peers.values())]
            markers = {gitdir, *(p / ".git" for p, _ in members[1:])}
            try:
                store = meta if gitdir == root else meta.children[".git"]
                admins = store.children.get("worktrees")
                reason = ("payload-not-read" if self.metadata_only else "no-durable-repos" if not self.durable.stores
                          else "git-linked-outside-slot" if (None in peers.values() or (admins is not None and (
                              admins.children is None or set(peers) != {gitdir / "worktrees" / k for k in admins.children})))
                          else "contains-protected-data" if any(self.directory_fence(p, n, markers=markers)
                                                                for p, n in members) else None)
                if reason is None:
                    for admin, (peer, _) in peers.items():
                        if os.path.lexists(admin / "config.worktree"):
                            raise Unverified("unsupported linked Git worktree config")
                        for key, target in (("gitdir", peer / ".git"), ("commondir", gitdir)):
                            with regular_file(admin / key) as handle:
                                if Path(os.path.normpath(admin / os.fsdecode(handle.read().rstrip(b"\r\n")))) != target:
                                    raise Unverified("invalid linked Git back-reference")
                    proof = self.git_proof(gitdir, tuple(peers))
                    if proof is None:
                        reason = "git-stash"
            except HANDLED_ERRORS as exc:
                reason = self.git_failure(gitdir, exc)
            for member, _ in members:
                if reason:
                    held[member] = reason
                else:
                    held.pop(member, None)
                    plans[member] = proof

        split = {parent for fence in (held.keys() | plans.keys()) for parent in fence.parents if parent.is_relative_to(path)}

        def emit(root, meta):
            if root in held:
                self.keep_tree(entry, root, meta, held[root])
            elif root != path and (root in plans or root not in split):
                self.add(entry, root, meta, "slot", plans.get(root))
            else:
                self.directory(entry, root, meta)
                for name, child in meta.children.items():
                    child_path = root / name
                    if root in plans:
                        self.add(entry, child_path, child, "slot", plans[root])
                    else:
                        emit(child_path, child)

        emit(path, node)

    def entry(self, path, node, conflicts):
        bound = self.bindings.get(path)
        sig = self.workers.signature(path, bound) if self.workers else (True, (), ())
        entry = Entry(path, bound, node, sig)
        entry.row["keep"] = self.keep.matches(path, bound.items)
        reason = None
        if bound.company in PRIVATE:
            reason = "report-only-company"
        elif entry.row["keep"]:
            reason = "keep-list"
        elif not scope_path(path.relative_to(self.state)) or (path.parent == self.state / "checkpoints" and node.children is None):
            reason = "permanent"
        elif any(overlap(path, conflict) for conflict in conflicts):
            reason = "stage-conflict"
        elif sig[0]:
            reason = "worker-active-or-unverified"
        elif self.processes is None or self.processes.touches(path):
            reason = "process-active-or-unverified"
        if reason:
            self.keep_tree(entry, path, node, reason)
            return entry
        try:
            first, expiry = bound.first_launch, self.policy.slots_expire_from
            if (path.parent == self.state / "claude-dispatch" and node.children and "scratch" in node.children
                    and expiry and first and (first[0] is None or first[0] >= expiry)):
                self.directory(entry, path, node)
                for name, child in node.children.items():
                    if name == "scratch" and child.children is not None:
                        self.slot(entry, path / name, child, first)
                    elif self.recent(node):
                        self.keep_tree(entry, path / name, child, "recent")
                    else:
                        self.classify(entry, path / name, child, node.children)
            elif self.recent(node):
                self.keep_tree(entry, path, node, "recent")
            else:
                self.classify(entry, path, node, {})
        except HANDLED_ERRORS as exc:
            self.report["errors"].append(f"{path}: {exc}")
            entry.classified.clear()
            entry.candidates.clear()
            self.keep_tree(entry, path, node, "entry-unverified")
        return entry


def reclassify(entry, candidate, reason):
    candidate.row["reason"] = reason
    candidate.row["removed"] = False


def candidate_inode_busy(proc, node):
    if node.kind != stat.S_IFDIR and node.info.st_nlink > 1 and (node.info.st_dev, node.info.st_ino) in proc.inodes:
        return True
    return node.children is not None and any(candidate_inode_busy(proc, child) for child in node.children.values())


def rollback(stage, entry, candidate, run_fd, hook_locked=False):
    info = candidate.node.info
    try:
        stage.restore(candidate.path.relative_to(stage.root), candidate.token, run_fd, (info.st_dev, info.st_ino),
                      hook_locked=hook_locked)
    except HANDLED_ERRORS as exc:
        stage.log["errors"].append(f"{candidate.path}: stage retained: {exc}")


def remaining_changed(entry, removed):
    if any(c.path == entry.path for c in removed):
        return os.path.lexists(entry.path)
    skipped = {c.path.relative_to(entry.path).parts for c in removed}
    for c in removed:
        if bundle := c.row.get("bundle"):
            path = Path(bundle)
            if path.is_relative_to(entry.path):
                skipped.add(path.relative_to(entry.path).parts)
    current = inventory(entry.path, entry.node.info.st_dev)
    return (manifest(current, excluded=skipped, link_times=True)
            != manifest(entry.node, excluded=skipped, link_times=True))


def synchronize_git_groups(pairs):
    reasons = {c.proof: c.row["reason"] for _, c in pairs if c.proof and "reason" in c.row}
    for _, c in pairs:
        if c.proof in reasons:
            c.row.setdefault("reason", reasons[c.proof])


def execute(planner, stage, entries, config, config_path):
    candidates = [(e, c) for e in entries for c in e.candidates]
    local, state = planner.durable.local, planner.state
    renamed_links, bundled, staged = set(), set(), []
    for entry, c in candidates:
        if "reason" in c.row:
            continue
        try:
            before = inventory(c.path, c.node.info.st_dev)
            if manifest(c.node) != manifest(before):
                raise Unverified("changed-before-stage")
        except HANDLED_ERRORS as exc:
            reclassify(entry, c, str(exc))
            stage.log["errors"].append(f"{c.path}: {exc}")
    synchronize_git_groups(candidates)
    if all("reason" in c.row for _, c in candidates):
        return
    with stage.run() as (folder, run_fd), ExitStack() as locks:
        for entry, c in candidates:
            if "reason" in c.row:
                continue
            relative = c.path.relative_to(state)
            lock = ExitStack()
            try:
                if c.kind == "hook-state":
                    with open_parent(stage.root_fd, relative) as (parent, name):
                        lock.enter_context(hook_lock(parent, name, create=True))
                before = inventory(c.path, c.node.info.st_dev)
                if manifest(c.node, link_times=True) != manifest(before, link_times=True):
                    raise Unverified("changed-before-stage")
                if c.proof and c.proof.bundle_refs and c.proof not in bundled:
                    parent = c.path.parent if c.path == entry.path else entry.path
                    destination = parent / ("sweep-recovery-" + uuid.uuid4().hex + ".bundle")
                    create_bundle(local, c.proof.root, c.proof, folder, destination)
                    with directory_at(parent) as fd:
                        os.fsync(fd)
                    c.row["bundle"] = str(destination)
                    bundled.add(c.proof)
                c.token = uuid.uuid4().hex
                stage.stage(relative, c.node.info, c.token, run_fd, renamed_links=renamed_links)
                staged.append((entry, c))
                locks.enter_context(lock)
            except HANDLED_ERRORS as exc:
                lock.close()
                reclassify(entry, c, str(exc))
                if str(exc) != "hook-lock-busy":
                    stage.log["errors"].append(f"{c.path}: {exc}")
        synchronize_git_groups(candidates)
        if not staged:
            return
        try:
            for entry, c in staged:
                try:
                    after = inventory(folder / c.token, c.node.info.st_dev)
                    if manifest(c.node, relocated=True, link_times=True) != manifest(after, relocated=True, link_times=True):
                        raise Unverified("changed-during-stage")
                    c.post = manifest(after)
                except HANDLED_ERRORS as exc:
                    reclassify(entry, c, str(exc))
            reference_keys = open_item_paths(local, state)
            fresh_refs = Paths(reference_keys)
            fresh_keep = read_keep(state / "keep.tsv")
            fresh_bindings = read_bindings(config)
            if fresh_keep != planner.keep or config != retention(config_path):
                raise Unverified("retention or keep list changed during sweep")
            needed = {}
            for _, c in staged:
                if c.proof:
                    needed.update(c.proof.durable_needed)
            durable_present = planner.durable.matching(needed, fresh=True)
            with ThreadPoolExecutor(max_workers=2) as readers:
                worker_read = readers.submit(worker_inventory, local)
                process_read = readers.submit(process_snapshot, local, state)
                fresh_workers, fresh_processes = worker_read.result(), process_read.result()
        except HANDLED_ERRORS as exc:
            stage.log["errors"].append(f"sweep recheck: {exc}")
            for entry, c in staged:
                reclassify(entry, c, "recheck-unverified")
                rollback(stage, entry, c, run_fd, hook_locked=c.kind == "hook-state")
            return
        # Validate all staged identities before unlinking any name. Removing one hard link
        # legitimately changes another name's ctime and nlink, even across entries.
        by_entry = defaultdict(list)
        for entry, c in staged:
            by_entry[entry].append(c)
        for entry, plans in by_entry.items():
            try:
                if remaining_changed(entry, plans):
                    raise Unverified("entry-changed-after-stage")
            except HANDLED_ERRORS as exc:
                for c in plans:
                    reclassify(entry, c, str(exc))
        for entry, c in staged:
            try:
                if "reason" in c.row:
                    continue
                if (fresh_bindings.get(entry.path) != entry.binding
                        or fresh_workers.signature(entry.path, entry.binding) != entry.signatures):
                    raise Unverified("worker-changed-after-stage")
                if (fresh_processes.touches(entry.path) or fresh_processes.touches(folder / c.token)
                        or candidate_inode_busy(fresh_processes, c.node)):
                    raise Unverified("process-active-after-stage")
                if fresh_refs.touches(c.path) or any(References.key(p) in reference_keys for p in c.path.parents):
                    raise Unverified("open-item-reference-after-stage")
                if any(n.children is not None and (binding := fresh_bindings.get(p)) != planner.bindings.get(p)
                       and (binding.company in PRIVATE or fresh_keep.matches(p, binding.items))
                       for p, n in node_parts(c.path, c.node)):
                    raise Unverified("protection-changed-after-stage")
                if c.proof and not durable_present.issuperset(c.proof.durable_needed):
                    raise Unverified("durable-git-history-changed")
                after = inventory(folder / c.token, c.node.info.st_dev)
                if c.post != manifest(after):
                    raise Unverified("changed-after-stage")
            except HANDLED_ERRORS as exc:
                reclassify(entry, c, str(exc))
        synchronize_git_groups(staged)
        for entry, c in staged:
            if "reason" not in c.row:
                try:
                    stage.delete(c.path.relative_to(state), c.token, run_fd, c.node.kind == stat.S_IFDIR)
                    c.row["removed"] = True
                    continue
                except HANDLED_ERRORS as exc:
                    reclassify(entry, c, "delete-unconfirmed")
                    stage.log["errors"].append(f"{c.path}: {exc}")
            rollback(stage, entry, c, run_fd, hook_locked=c.kind == "hook-state")


class Accounting:
    def __init__(self, now):
        self.now = now
        self.summary = {"allocated_bytes": 0, "outside_keep_bytes": 0, "would_delete_by_kind": Counter(),
                        "kept_by_reason": Counter(), "removed_bytes": 0}
        self.companies = defaultdict(Counter)
        self.unknown = defaultdict(Counter)
        self.old, self.review = [], {}
        self.hardlinks = defaultdict(list)

    def count(self, path, node, entry, reason, candidate, *, shared=False):
        size = allocated(node.info)
        entry.row["allocated_bytes"] += size
        self.summary["allocated_bytes"] += size
        self.companies[entry.binding.company]["allocated_bytes"] += size
        if reason != "keep-list" and not entry.row["keep"]:
            self.summary["outside_keep_bytes"] += size
        if candidate is not None and not shared:
            candidate.row["allocated_bytes"] += size
            if candidate.row["removed"]:
                self.summary["removed_bytes"] += size
        if reason is None and not shared:
            self.summary["would_delete_by_kind"][candidate.kind] += size
            self.companies[entry.binding.company]["would_delete_bytes"] += size
        else:
            self.summary["kept_by_reason"][reason or "hardlink-retained"] += size
            self.companies[entry.binding.company]["kept_bytes"] += size
        if size and not entry.row["keep"] and entry.binding.company not in PRIVATE and reason in {
            "unknown-content", "exported-source", "checkout-data", "checkout-unique-data", "missing-lockfile",
            "missing-build-manifest", "unverified-static-build", "no-durable-repos", "git-stash", "git-unverified",
            "git-linked-outside-slot", "git-linked-unverified", "slot-company-or-launch-unverified",
        }:
            relative = path.relative_to(entry.path)
            group = entry.path / relative.parts[0] if len(relative.parts) > 1 or node.children is not None else entry.path
            stamp = (entry.node.newest or when(entry.node.info)) if group == entry.path else (
                entry.node.children[group.name].newest or when(entry.node.children[group.name].info))
            age = (self.now - stamp) / DAY
            if age >= 7:
                row = self.review.setdefault(group, {"path": str(group), "items": entry.row["items"], "age_days": int(age),
                                                     "allocated_bytes": 0, "reasons": Counter()})
                row["allocated_bytes"] += size
                row["reasons"][reason] += size
        if node.kind == stat.S_IFREG and reason in ("unknown-content", "exported-source", "unverified-static-build"):
            self.unknown[path.suffix.lower() or "(no extension)"].update(allocated_bytes=size, files=1)
            if when(node.info) <= self.now - 30 * DAY:
                self.old.append({"path": str(path), "allocated_bytes": size})

    def entry(self, entry):
        for path, node, reason, candidate in entry.classified:
            if candidate is not None:
                reason = candidate.row.get("reason", reason)
            for child_path, child in node_parts(path, node):
                args = (child_path, child, entry, reason, candidate)
                info = child.info
                if child.kind == stat.S_IFREG and info.st_nlink > 1:
                    self.hardlinks[(info.st_dev, info.st_ino)].append(args)
                else:
                    self.count(*args)

    def finish(self):
        for names in self.hardlinks.values():
            chosen = max(names, key=lambda args: (args[2].row["keep"] or args[3] == "keep-list", args[3] is not None))
            all_planned = len(names) == chosen[1].info.st_nlink and all(args[3] is None for args in names)
            self.count(*chosen, shared=not all_planned)


def observe(report, label, call, fallback=None):
    try:
        return call()
    except HANDLED_ERRORS as exc:
        report["errors"].append(f"{label}: {exc}")
        return fallback


def scan(local, args, state, report, config, config_path, keep, now, previous):
    barriers = report["apply_refused"]
    if not config.approved:
        barriers.append("retention.json: owner approval required")
    barriers.extend(keep.problems)
    if previous_at := previous.get("generated_at"):
        elapsed = (datetime.fromtimestamp(now, timezone.utc) - dispatched_time(previous_at)).total_seconds()
        if not 0 <= elapsed <= 8 * DAY:
            barriers.append("last sweep older than 8 days or clock moved backwards; review a fresh report first")
    with (directory_at(state) as fd, ThreadPoolExecutor(max_workers=3) as readers):
        # Recovery is an apply operation, not a dry-run side effect. Never move
        # anything before the preconditions (including complete worker/process data).
        wf = readers.submit(observe, report, "worker inventory", lambda: worker_inventory(local))
        pf = readers.submit(observe, report, "process inventory", lambda: process_snapshot(local, state))
        rf = readers.submit(observe, report, "open items", lambda: open_item_paths(local, state))
        bindings = observe(report, "ledger", lambda: read_bindings(config))
        if bindings is None:
            # Company identity is unknown; report metadata, never inspect payloads.
            barriers.append("ledger unavailable")
            bindings = Bindings({}, config)
            args.metadata_only = True
        durable = observe(report, "durable Git", lambda: DurableObjects(local, () if args.metadata_only else config.durable,
                                                                        state, config.private_name))
        if durable is None:
            durable = DurableObjects(local, (), state, config.private_name)
        workers, processes, refs = wf.result(), pf.result(), rf.result()
        if workers is None or processes is None:
            barriers.append("worker or process inventory unavailable")
        if refs is None:
            barriers.append("local bots or open items unavailable")
        stage = Stage(state, fd, report)
        conflicts = stage.recover() if args.apply and not barriers else set()
        conflicts.update(map(Path, report["recovered"]))
        planner = Planner(state, config, bindings, keep, workers, processes, refs, durable, report, now, args.metadata_only)
        dev = planner.dev = os.fstat(fd).st_dev
        entries = []
        for path in targets(state, report["errors"]):
            try:
                relative = path.relative_to(state)
                with open_parent(fd, relative) as (parent, name):
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                    node = inventory(path, dev, info) if len(relative.parts) == 1 else inventory(name, dev, info, parent)
                entries.append(planner.entry(path, node, conflicts))
            except FileNotFoundError:
                report["errors"].append(f"{path}: disappeared during inventory")
            except HANDLED_ERRORS as exc:
                report["errors"].append(f"{path}: {exc}")
        pinned = Paths(planner.pinned)
        for entry in entries:
            for candidate in entry.candidates:
                if pinned.touches(candidate.path) or any(overlap(candidate.path, path) for path in planner.pinned):
                    reclassify(entry, candidate, "local-lock-dependency")
                elif processes and candidate_inode_busy(processes, candidate.node):
                    reclassify(entry, candidate, "process-active-or-unverified")
                elif candidate.kind == "hook-state":
                    try:
                        with open_parent(fd, candidate.path.relative_to(state)) as (parent, name):
                            with hook_lock(parent, name, create=False):
                                pass
                    except HANDLED_ERRORS as exc:
                        reclassify(entry, candidate, str(exc))
        if args.apply and not barriers:
            execute(planner, stage, entries, config, config_path)
        else:
            synchronize_git_groups([(entry, c) for entry in entries for c in entry.candidates if c.proof])
        return entries


def sweep(local, args):
    start, now = time.monotonic(), time.time()
    state = local.home / ".conductor"
    local.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1",
                     GIT_ATTR_NOSYSTEM="1")
    destination = args.report or state / "storage-report.json"
    config_path = args.retention or DEFAULT_CONFIG
    report = {"mode": "sweep", "apply": args.apply, "metadata_only": args.metadata_only,
              "generated_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
              "units": "allocated bytes (st_blocks × 512); APFS clones may reclaim less", "entries": [],
              "deletions": [], "errors": [], "apply_refused": [], "recovered": []}
    try:
        with disk_lock(state, args.apply):
            entries, previous = [], {}
            try:
                if os.path.lexists(destination):
                    previous = json_at(destination)
                    if not isinstance(previous, dict):
                        raise Unverified("invalid previous storage report")
                config = retention(config_path)
                report["durable_repos_configured"] = len(config.durable)
                keep = read_keep(state / "keep.tsv")
                report["keep_paths"] = sorted(map(str, keep.paths))
                report["keep_items"] = sorted(keep.numbers)
                entries = scan(local, args, state, report, config, config_path, keep, now, previous)
            except HANDLED_ERRORS as exc:
                report["errors"].append(f"sweep: {exc}")
            summarize(report, entries, previous if isinstance(previous, dict) else {}, now, start, state)
            try:
                if destination.parent.resolve() != destination.parent.absolute():
                    raise Unverified("report directory is not physical")
                atomic_report(destination, report)
            except HANDLED_ERRORS as exc:
                report["errors"].append(f"write storage report: {exc}")
    except HANDLED_ERRORS as exc:
        report["errors"].append(f"sweep lock: {exc}")
        summarize(report, [], {}, now, start, state)
    print_summary(report, destination)
    return int(bool(report["errors"] or (args.apply and report["apply_refused"])))


def summarize(report, entries, previous, now, start, state):
    account = Accounting(now)
    for entry in entries:
        account.entry(entry)
    account.finish()
    all_entries = [entry.row for entry in entries]
    report["entries"] = all_entries
    report["deletions"] = [c.row for entry in entries for c in entry.candidates if "reason" not in c.row]
    report["deferred"] = [c.row for entry in entries for c in entry.candidates if "reason" in c.row]
    report["summary"] = summary = account.summary
    report["by_company"] = dict(account.companies)
    report["unknown_by_extension"] = dict(account.unknown)
    def largest(row):
        return -row["allocated_bytes"], row["path"]

    report["over_30_days"] = sorted(account.old, key=largest)
    report["owner_review"] = sorted((row for row in account.review.values() if row["allocated_bytes"] >= 20 * 1024**2),
                                    key=largest)
    report["top_10"] = sorted(all_entries, key=largest)[:10]
    free = shutil.disk_usage(state if state.is_dir() and not state.is_symlink() else state.parent).free
    budget = {"limit_bytes": BUDGET, "outside_keep_over": summary["outside_keep_bytes"] > BUDGET,
              "free_under": free < BUDGET}
    old_budget = previous.get("budget")
    old_budget = old_budget if isinstance(old_budget, dict) else {}
    budget["changed"] = any(budget[k] != old_budget.get(k, False) for k in ("outside_keep_over", "free_under"))
    report["budget"], report["free_bytes"] = budget, free
    report["elapsed_seconds"] = round(time.monotonic() - start, 3)


def print_summary(report, destination):
    def gib(size):
        return f"{size / 1024**3:.3f} GiB"

    def breakdown(counter):
        return ", ".join(f"{k}={gib(v)}" for k, v in counter.most_common() if v) or "không"

    totals, budget = report["summary"], report["budget"]
    print(f"Sweep: {gib(totals['allocated_bytes'])} cấp phát; APFS có thể thu hồi ít hơn; "
          f"đã xóa {gib(totals['removed_bytes'])}; {report['elapsed_seconds']:.2f} s.")
    print("Sẽ xóa theo loại: " + breakdown(totals["would_delete_by_kind"]))
    print("Giữ theo lý do: " + breakdown(totals["kept_by_reason"]))
    print("10 mục lớn nhất: " + ", ".join(f"{Path(e['path']).name}={gib(e['allocated_bytes'])}" for e in report["top_10"]))
    print("Tệp chưa rõ: " + breakdown(Counter({k: v["allocated_bytes"] for k, v in report["unknown_by_extension"].items()}))
          + f"; quá 30 ngày (chỉ báo cáo): {len(report['over_30_days'])}; "
          f"nhóm cần owner duyệt: {len(report['owner_review'])}.")
    print(f"Ổ trống: {gib(report['free_bytes'])}; ngoài keep: {gib(totals['outside_keep_bytes'])}; "
          f"ngân sách: vượt={budget['outside_keep_over']}, thiếu chỗ={budget['free_under']}. {destination}")
    if budget["changed"] and (budget["outside_keep_over"] or budget["free_under"]):
        print("Cảnh báo: trạng thái ngân sách lưu trữ vừa đổi.")
    if report["errors"] or report["apply_refused"]:
        print(f"Lỗi: {len(report['errors'])}; chặn apply: " + ("; ".join(report["apply_refused"]) or "không"))
