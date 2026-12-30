"""Selective retention for closed slots. Move only planned inodes into reversible quarantine."""
from collections import defaultdict
from contextlib import suppress
from copy import copy
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import unquote

from .disk_gc import directory_at
from .disk_gc_git import OID, alternate_sources, git, git_history, history, sensitive_path
from .disk_gc_observe import collect_references
from .disk_gc_references import References, Unverified
from .disk_gc_space import private_bytes
from .disk_gc_stage import move_exclusive, open_parent, present, wipe

MANIFEST = 'purge.json'
COMMITTED = 'purge-delete'
AUDIT = '.sweep-purge.jsonl'
DELIVERY = {'delivery', 'for-owner', 'deliverables', 'giao'}
SCRIPTS = {'.bash', '.cjs', '.fish', '.js', '.jsx', '.lua', '.mjs', '.pl', '.ps1', '.py', '.rb', '.sh', '.ts', '.tsx', '.zsh'}
SOURCE = SCRIPTS | {'.cfg', '.csv', '.html', '.ini', '.json', '.jsonl', '.log', '.md', '.markdown', '.rst', '.toml',
                    '.txt', '.yaml', '.yml', '.xml'}
REMOTE = re.compile(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+)\Z', re.A)
LINE = re.compile(r':\d+(?::\d+)?\Z')
LINK = re.compile(r'\]\(<?([^<#\n)]+)>?\)')
REPORT = re.compile(r'(^|[._ -])(report|review|recheck|summary|verdict|checkpoint|handoff)([._ -]|$)')


def inode(s):
    return s.st_dev, s.st_ino


def signature(s, relocated=False, directory=False):
    return (*inode(s), s.st_mode, s.st_size if not directory else 0,
            s.st_mtime_ns if not directory else 0, s.st_ctime_ns if not (relocated or directory) else 0,
            getattr(s, 'st_flags', 0))


def snapshot(root):
    seen = {}
    def scan(fd, path, info):
        if info.st_dev != device:
            raise Unverified('filesystem boundary inside partial-purge slot')
        seen[path] = info
        if not stat.S_ISDIR(info.st_mode):
            return
        with os.scandir(fd) as children:
            for child in children:
                st = child.stat(follow_symlinks=False)
                p = path / child.name
                if stat.S_ISDIR(st.st_mode):
                    with directory_at(child.name, fd) as sub:
                        if inode(os.fstat(sub)) != inode(st):
                            raise Unverified('directory changed while planning partial purge')
                        scan(sub, p, st)
                else:
                    scan(fd, p, st)
        if signature(os.fstat(fd)) != signature(info):
            raise Unverified('tree changed while planning partial purge')
    device = os.fstat(root).st_dev
    scan(root, Path('.'), os.fstat(root))
    return seen


def compare(expected, actual, removed=(), *, relocated=False):
    return len(actual) + len(removed) == len(expected) and all(
        path in expected and path not in removed and signature(st, relocated and path == Path('.'),
            bool(removed) and stat.S_ISDIR(st.st_mode)) == signature(expected[path], relocated and path == Path('.'),
            bool(removed) and stat.S_ISDIR(st.st_mode)) for path, st in actual.items())


def prefixes(path):
    return (path, *path.parents)


def reference_targets(path, seen, traversed=None):
    """Keep both the literal symlink chain and the actual object, identified by inode."""
    if path in seen:
        return
    seen.add(path)
    with suppress(FileNotFoundError, NotADirectoryError):
        for part in reversed(prefixes(path)):
            st = part.lstat()
            if stat.S_ISLNK(st.st_mode):
                if traversed is not None and part != path:
                    traversed.add(inode(st))
                else:
                    yield inode(st)
                next_path = part.parent / os.readlink(part) / path.relative_to(part)
                yield from reference_targets(Path(os.path.normpath(next_path)), seen, traversed)
                return
        yield inode(st)


def is_report(name):
    return REPORT.search(name) is not None


def read_links(state, path, info, parent, deadline):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    refs = set()
    with os.fdopen(os.open(path.name, flags, dir_fd=parent), 'rb') as handle:
        if signature(os.fstat(handle.fileno())) != signature(info):
            raise Unverified('cross-slot reference source changed')
        if b'\0' in handle.read(8192):
            return refs
        handle.seek(0)
        overlap = b''
        while line := handle.readline(256 * 1024):
            if time.monotonic() >= deadline:
                raise Unverified('cross-slot reference scan exceeded its time limit')
            text = (overlap + line).decode('utf-8-sig', 'surrogateescape')
            overlap = line[-4096:] if not line.endswith(b'\n') else b''
            collect_references(text, state, refs)
            if path.suffix.casefold() in ('.md', '.markdown'):
                for match in LINK.finditer(text):
                    value = LINE.sub('', unquote(match[1].rstrip('> ')))
                    if value and not value.startswith(('~', '$', '/')) and '://' not in value:
                        target = References.key(Path(os.path.normpath(path.parent / value)))
                        refs.add((str(target), False))
        if signature(os.fstat(handle.fileno())) != signature(info):
            raise Unverified('cross-slot reference source changed')
    return refs


def cross_references(state, units, deadline):
    """Read text only in personal/pixelforge sources; symlinks are metadata."""
    paths, attached = defaultdict(set), defaultdict(set)
    for unit, may_read in units.items():
        for directory, dirs, names, parent in os.fwalk(unit, follow_symlinks=False):
            if time.monotonic() >= deadline:
                raise Unverified('cross-slot references deferred')
            current = Path(directory)
            for name in (*dirs, *names):
                child = current / name
                st = child.lstat()
                refs = set()
                if stat.S_ISLNK(st.st_mode):
                    refs.add((str(References.key(Path(os.path.realpath(child)))), False))
                    paths[unit].update(refs)
                    continue
                if (not may_read or not stat.S_ISREG(st.st_mode) or not st.st_size or name == '.git'
                        or (child.suffix.casefold() not in SOURCE and child.suffix and st.st_mode & 0o111 == 0)):
                    continue
                refs = read_links(state, child, st, parent, deadline)
                paths[unit].update(refs)
                if is_report(name.casefold()) or any(p.casefold() in DELIVERY for p in child.relative_to(unit).parts):
                    attached[unit].update(refs)
            dirs[:] = [d for d in dirs if d != '.git']
    checkpoints = state / 'checkpoints'
    if os.path.lexists(checkpoints):
        with directory_at(checkpoints) as folder:
            for unit, may_read in units.items():
                if not may_read or unit.parent.parent != state / 'claude-dispatch':
                    continue
                document = checkpoints / (unit.parent.name + '.md')
                if (s := present(folder, document.name)) is not None and stat.S_ISREG(s.st_mode):
                    refs = read_links(state, document, s, folder, deadline)
                    paths[unit].update(refs)
                    attached[unit].update(refs)
    return paths, attached


class GitHub:
    """Only a live GitHub ref advertisement is push evidence, not local refs."""
    def __init__(self, local):
        self.local = local
        self.remote = copy(local)
        self.remote.env = local.env | {'GIT_ALLOW_PROTOCOL': 'https'}
        self.advertised = {}

    def available(self, root):
        raw = git(self.local, root, 'config', '--local', '--null', '--get-regexp', r'^remote\..*\.url$')
        urls = set()
        for line in raw.split(b'\0')[:-1]:
            _, _, value = line.partition(b'\n')
            if match := REMOTE.fullmatch(os.fsdecode(value)):
                slug = match[1].removesuffix('.git')
                if all(part not in ('.', '..') for part in slug.split('/')):
                    urls.add('https://github.com/' + slug + '.git')
        tips = set()
        for url in sorted(urls):
            if url not in self.advertised:
                output = self.remote.run('git', '-C', '/', 'ls-remote', '--refs', url, timeout=15)
                rows = [line.split(b'\t', 1) for line in output.splitlines()]
                if not all(len(row) == 2 and OID.fullmatch(row[0]) and row[1].startswith(b'refs/') for row in rows):
                    raise Unverified('invalid GitHub reference advertisement')
                self.advertised[url] = {row[0] for row in rows}
            tips.update(self.advertised[url])
        if not tips:
            return set()
        present = git(self.local, root, 'cat-file', '--batch-check=%(objectname) %(objecttype)',
                      input_data=b'\n'.join(tips) + b'\n').splitlines()
        known = {oid for row in present for oid, _, kind in (row.partition(b' '),) if kind in (b'commit', b'tag')}
        return {line.removeprefix(b'commit ') for line in history(self.local, root, known, objects=True)}


def kept_git(local, github, unit, tree, lender, allowed):
    keep, repos = set(), set()
    stores, markers = tree.stores, tree.markers
    borrowed = set()
    for store in stores:
        try:
            borrowed.update(References.key(alt.parent) for alt in alternate_sources(store))
        except (OSError, ValueError, Unverified):
            lender = True
    proofs = {p.root: p for p in git_history(local, stores, markers, set(), allowed)
              if not isinstance(p, Exception)}
    for root in sorted(stores):
        # Linked worktrees share index/admin state; keep the complete family even when pushed.
        linked = os.path.lexists(root / 'worktrees')
        proof = proofs.get(root)
        local_checkout = root.parent if root.name == '.git' else root
        if (lender or linked or References.key(root) in borrowed or not proof
                or proof.reason not in (None, 'git-shallow-unpushed')):
            keep.add(local_checkout)
        else:
            try:
                remote = github.available(root)
                if not proof.missing <= remote or not set(proof.refs.values()) <= remote:
                    keep.add(local_checkout)
                else:
                    for checkout, (_, statuses) in proof.dirty.items():
                        keep.update(checkout / os.fsdecode(line[3:]) for line in statuses)
                    if root.name == '.git':
                        index = git(local, root, 'ls-files', '-v', '-z').split(b'\0')[:-1]
                        keep.update(local_checkout / os.fsdecode(line[2:]) for line in index
                                    if line[:1] == b'S' or line[:1].islower())
            except (OSError, ValueError, Unverified):
                keep.add(local_checkout)
        if local_checkout in keep:
            repos.add(root)
    keep.update(marker.parent for marker in markers)
    return keep, repos


def plan_files(unit, files, references, git_roots, git_keep):
    exact, traversed = set(), set()
    paths = defaultdict(list)
    for p in files:
        paths[References.key(unit / p)].append(p)
    wild = []
    for raw, wildcard in references:
        if wildcard:
            wild.append(raw)
        else:
            target = Path(LINE.sub('', raw))
            actual = (unit / path for path in paths[target]) if target in paths else (target,)
            exact.update(key for path in actual for key in reference_targets(path, set(), traversed))
    exact.update(key for path in git_keep for key in reference_targets(path, set()))
    roots = {References.key(root) for root in git_roots}
    links = {inode(st): p for p, st in files.items() if stat.S_ISLNK(st.st_mode)}
    # A report, delivery directory, referenced path or any ancestor protected by inode is kept whole.
    for p, st in files.items():
        name, suffix = p.name.casefold(), p.suffix.casefold()
        key = References.key(unit / p)
        script = (stat.S_ISREG(st.st_mode) and st.st_size <= 256 * 1024
                  and (suffix in SCRIPTS or bool(st.st_mode & 0o111))
                  and not any(parent in roots for parent in key.parents))
        if name == '.git' and not stat.S_ISDIR(st.st_mode):
            exact.add(inode(files[p.parent]))
        recovery = name.endswith('.bundle') or name.startswith('uncommitted') and name.endswith('.tar.gz')
        if (name in DELIVERY or is_report(name) or script or recovery or sensitive_path(p)
                or any(str(key).startswith(prefix) for prefix in wild)):
            exact.add(inode(st))
    def preserved(p):
        return any(inode(files[parent]) in exact for parent in prefixes(p) if parent in files)
    # Closure matters for delivery symlinks (including directory symlinks) and chains.
    while True:
        extra = {key for path in links.values() if preserved(path) for key in reference_targets(unit / path, set())}
        if extra.issubset(exact):
            break
        exact.update(extra)
    return {path: st for path, st in files.items()
            if not stat.S_ISDIR(st.st_mode) and inode(st) not in traversed and not preserved(path)}


def audit(root, relative, action, count):
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(AUDIT, flags, 0o600, dir_fd=root), 'a') as stream:
        s = os.fstat(stream.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise Unverified('unsafe partial-purge audit log')
        stream.write(json.dumps(dict(unit=str(relative), event=action, files=count, time_ns=time.time_ns())) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(root)


def journal(fd, candidates):
    with os.fdopen(os.open(MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd), 'w') as stream:
        json.dump([str(path) for path in candidates], stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)


def finish(stage, fd, relative, committed):
    """Resume a marked purge or roll its quarantine back before restoring the unit."""
    with os.fdopen(os.open(MANIFEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'r') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise Unverified('invalid partial-purge manifest')
        paths = json.load(stream)
    if (not isinstance(paths, list) or len(set(paths)) != len(paths) or any(not isinstance(s, str)
            or not (p := Path(s)).parts or p.is_absolute() or '..' in p.parts for s in paths)):
        raise Unverified('invalid partial-purge manifest')
    with open_parent(stage.root, relative) as (origin, leaf):
        if not committed and present(fd, 'trash'):
            with directory_at('payload', fd) as body, directory_at('trash', fd) as trash:
                for token in os.listdir(trash):
                    if not token.isdecimal() or int(token) >= len(paths) or str(int(token)) != token:
                        raise Unverified('unknown partial-purge payload')
                    with open_parent(body, Path(paths[int(token)])) as (parent, name):
                        move_exclusive(token, name, trash, parent)
        if present(fd, 'payload'):
            stage.restore(origin, leaf, fd)
        if committed:
            wipe(fd, 'trash')
        audit(stage.root, relative, 'finished' if committed else 'rolled-back', len(paths))


def apply_partial(stage, unit, initial, candidates, valid):
    relative = unit.relative_to(stage.state)
    with open_parent(stage.root, relative) as (parent, leaf), directory_at(leaf, parent) as origin:
        if not compare(initial, snapshot(origin)) or not valid(None):
            return 0, 0
        with stage.transaction() as (folder, fd):
            audit(stage.root, relative, 'intent', len(candidates))
            journal(fd, candidates)
            stage.move(parent, leaf, relative, list(inode(initial[Path('.')])), fd)
            try:
                freed, quarantined = 0, []
                os.mkdir('trash', 0o700, dir_fd=fd)
                os.fsync(fd)
                with directory_at('payload', fd) as payload, directory_at('trash', fd) as trash:
                    if not compare(initial, snapshot(payload), relocated=True):
                        return 0, 0
                    for index, (path, before) in enumerate(candidates.items()):
                        with open_parent(payload, path) as (source, name):
                            if signature(os.stat(name, dir_fd=source, follow_symlinks=False)) != signature(before):
                                raise Unverified('partial-purge entry changed')
                            freed += private_bytes(folder / 'payload' / path, before)
                            move_exclusive(name, str(index), source, trash)
                            moved = os.stat(str(index), dir_fd=trash, follow_symlinks=False)
                            if signature(moved, True) != signature(before, True):
                                raise Unverified('partial-purge entry replaced during quarantine')
                            quarantined.append(signature(moved))
                    if not valid(folder) or present(parent, leaf) or not compare(initial, snapshot(payload), candidates, relocated=True):
                        return 0, 0
                    for index, expected in enumerate(quarantined):
                        if signature(os.stat(str(index), dir_fd=trash, follow_symlinks=False)) != expected:
                            raise Unverified('partial-purge entry changed while quarantined')
                    move_exclusive('intent', COMMITTED, fd, fd)
            finally:
                committed = present(fd, COMMITTED) is not None
                finish(stage, fd, relative, committed)
            return len(candidates), freed
