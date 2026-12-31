"""Git evidence for whole-unit retention. No fetch, hooks, or worktree writes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from gzip import GzipFile
from hashlib import file_digest, sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
import tarfile
import tempfile

from .disk_gc import directory_at
from .disk_gc_references import References, Unverified
from .disk_gc_stage import open_parent

OID = re.compile(rb'(?:[a-f0-9]{40}|[a-f0-9]{64})\Z')
UNSAFE_CONFIG = re.compile(rb'(?im)^\s*\[\s*(?:include|filter)|^\s*(?:partialclone|promisor)\s*=')
UNSAFE_STATE = ('modules', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'REBASE_HEAD',
                'rebase-merge', 'rebase-apply', 'sequencer', 'BISECT_START', 'info/grafts')


@contextmanager
def regular_file(path):
    path = Path(os.path.abspath(path))
    with directory_at(path.anchor) as root, open_parent(root, path.relative_to(path.anchor)) as (parent, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Unverified('not a regular file')
        yield handle

def read(path, limit=-1):
    with regular_file(path) as handle:
        return handle.read(limit)

def git(local, root, *args, input_data=None, quiet=True):
    return local.run('git', '-c', 'core.fsmonitor=false', f'--git-dir={root}', *args, input_data=input_data,
                     reject_stderr=quiet)

def ref_map(local, root):
    refs = {}
    for line in git(local, root, 'for-each-ref', '--format=%(objectname) %(refname)').splitlines():
        oid, ref = line.split(b' ', 1)
        if not OID.fullmatch(oid) or not ref.startswith(b'refs/'):
            raise Unverified('invalid Git ref')
        refs[ref] = oid
    return refs


def alternates(objects):
    try:
        data = read(objects / 'info/alternates', 1_048_577)
    except FileNotFoundError:
        return ()
    if len(data) > 1_048_576 or b'\0' in data:
        raise Unverified('invalid Git alternate pointer')
    return (Path(os.path.normpath(objects / os.fsdecode(line))) for line in data.split(b'\n') if line and not line.startswith(b'#'))

def alternate_sources(root, resolve=os.path.realpath):
    seen, pending = {References.key(objects := root / 'objects')}, list(alternates(objects))
    while pending:
        alt = Path(resolve(pending.pop()))
        if (key := References.key(alt)) not in seen:
            if key.name != 'objects':
                raise Unverified('invalid Git alternate directory')
            seen.add(key)
            yield alt
            pending.extend(alternates(alt))

def physical_git_tree(start):
    pending = [start]
    while pending:
        folder = pending.pop()
        with directory_at(folder) as fd, os.scandir(fd) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(folder / entry.name)
                elif not entry.is_file(follow_symlinks=False) or entry.name.endswith('.promisor') or entry.name == 'http-alternates':
                    raise Unverified('nonphysical or partial Git store')

def check_metadata(root, allowed, *, admin=False):
    for name in UNSAFE_STATE:
        if os.path.lexists(root / name):
            raise Unverified('git-' + name.partition('/')[0].lower())
    for name in ('config', 'config.worktree', 'HEAD', 'packed-refs', 'index', 'FETCH_HEAD', 'shallow'):
        file = root / name
        if name == 'HEAD' or os.path.lexists(file):
            if not stat.S_ISREG(file.lstat().st_mode) or name.startswith('config') and UNSAFE_CONFIG.search(read(file)):
                raise Unverified('unsafe Git metadata')
    if not admin and os.path.lexists(root / 'commondir'):
        raise Unverified('unexpected Git commondir')
    for part in ('objects', 'refs', 'logs', 'worktrees'):
        if os.path.lexists(start := root / part) or not (admin or part in ('logs', 'worktrees')):
            physical_git_tree(start)
    for alt in alternate_sources(root, Path):
        if not allowed(alt) or alt.resolve(strict=True) != alt:
            raise Unverified('Git alternate is private, unknown or not physical')
        physical_git_tree(alt)

def history(local, root, tips, objects=False):
    if not tips:
        return []
    flags = ('--objects', '--no-object-names', '--missing=error', '--format=') if objects else ()
    return git(local, root, 'rev-list', *flags, '--stdin', input_data=b'\n'.join(set(tips)) + b'\n').splitlines()

@dataclass
class Durable:
    commits: set
    stores: dict
    unavailable: list

def durable_refs(local, paths, state, private):
    def reachable(path):
        try:
            if (not path.is_absolute() or path.resolve() != path or path.is_relative_to(state)
                    or state.is_relative_to(path) or any(private(p) for p in path.parts)):
                raise Unverified('unsafe durable Git path')
            root = path / '.git' if os.path.lexists(path / '.git') else path
            check_metadata(root, lambda _: False)  # A verifier must not inherit loans from a durable store.
            if os.path.lexists(root / 'index') and any(line.startswith(b'160000 ') for line in
                                                      git(local, root, 'ls-files', '--stage', '-z').split(b'\0')):
                raise Unverified('durable Git has submodules')
            return (root / 'objects', git(local, root, 'rev-parse', '--show-object-format').strip().decode(),
                    history(local, root, ref_map(local, root).values()))
        except (OSError, ValueError, Unverified):
            return None

    snapshot = Durable(set(), {}, [])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for path, result in zip(paths, pool.map(reachable, paths)):
            if result is None:
                snapshot.unavailable.append(str(path))
            else:
                objects, fmt, commits = result
                snapshot.stores.setdefault(fmt, []).append(objects)
                snapshot.commits.update(commits)
    return snapshot

def gitdir(marker, prefix=b''):
    value = read(marker).rstrip(b'\r\n')
    if not value.startswith(prefix) or b'\0' in value or not value[len(prefix):]:
        raise Unverified('invalid Git worktree metadata')
    return Path(os.path.normpath(marker.parent / os.fsdecode(value[len(prefix):])))

@dataclass(slots=True)
class Proof:
    root: Path
    refs: dict
    missing: set
    bundle: bool
    modified: int
    untracked: int
    reason: str | None
    prerequisites: set
    shallow: bool
    dirty: dict

class ShallowUnpushed(Unverified):
    pass

def git_history(local, stores, markers, durable, allowed):
    linked = {root: {} for root in stores}
    for marker in markers:
        try:
            admin = gitdir(marker, b'gitdir: ')
            root = admin.parent.parent
            if root not in linked or admin.parent != root / 'worktrees' or admin in linked[root]:
                raise Unverified('Git worktree linked outside unit')
            linked[root][admin] = marker
        except (OSError, ValueError, Unverified) as exc:
            yield exc
    for root, admins in linked.items():
        try:
            yield prove(local, root, admins, durable, allowed)
        except (OSError, ValueError, Unverified) as exc:
            yield exc

def prove(local, root, admins, durable, allowed):
    check_metadata(root, allowed)
    if (directory := root / 'worktrees').exists():
        with directory_at(directory) as fd:
            if set(os.listdir(fd)) != {p.name for p in admins}:
                raise Unverified('Git worktree linked outside unit')
    for admin, marker in admins.items():
        check_metadata(admin, allowed, admin=True)
        if gitdir(admin / 'gitdir') != marker or gitdir(admin / 'commondir') != root:
            raise Unverified('invalid Git worktree back-reference')
    refs, extra, staged = {}, set(), set()
    modified = untracked = 0
    dirty = {}
    stashed = os.path.lexists(root / 'logs/refs/stash')
    checkouts = {root: root.parent if root.name == '.git' else None, **{p: m.parent for p, m in admins.items()}}
    for store, checkout in checkouts.items():
        found = ref_map(local, store)
        stashed |= b'refs/stash' in found
        extra.update(oid for ref, oid in found.items() if refs.setdefault(ref, oid) != oid)
        head = git(local, store, 'rev-parse', '--verify', 'HEAD').strip()
        extra.add(head)
        extra.update(git(local, store, 'rev-list', '--reflog', '--not', '--all').splitlines())
        if os.path.lexists(store / 'FETCH_HEAD'):
            extra.update(line.split(b'\t', 1)[0] for line in read(store / 'FETCH_HEAD').splitlines() if line)
        if checkout is None:
            continue
        for line in git(local, store, 'ls-files', '--stage', '-z').split(b'\0')[:-1]:
            mode, oid, stage = line.split(b'\t', 1)[0].split()
            if mode == b'160000' or stage != b'0':
                raise Unverified('Git submodule or unmerged index')
            staged.add(oid)
        statuses = git(local, store, f'--work-tree={checkout}', 'status', '--porcelain=v1', '-z',
                       '--untracked-files=all', '--no-renames', '--ignore-submodules=all').split(b'\0')[:-1]
        new = sum(line.startswith(b'?? ') for line in statuses)
        untracked, modified = untracked + new, modified + len(statuses) - new
        if statuses:
            dirty[checkout] = (head, statuses)
    extra.update(line.split()[2] for line in git(local, root, 'fsck', '--connectivity-only', '--no-reflogs',
                                                 '--unreachable').splitlines() if line.startswith(b'unreachable commit '))
    if not all(map(OID.fullmatch, extra)):
        raise Unverified('malformed Git HEAD, reflog or FETCH_HEAD')
    refs.update({b'refs/sweep-recovery/' + oid: oid for oid in extra - set(refs.values())})
    closure = history(local, root, refs.values(), objects=True)
    commits = {line[7:] for line in closure if line.startswith(b'commit ')}
    if not staged.issubset(closure):
        raise Unverified('Git index has uncommitted staged objects')
    missing, prerequisites = commits - durable, commits & durable
    shallow = (root / 'shallow').exists()
    reason = 'git-shallow-unpushed' if missing and shallow and not prerequisites else 'git-stash' if stashed else None
    return Proof(root, refs, missing, bool(missing or set(refs.values()) - commits),
                 modified, untracked, reason, prerequisites, shallow, dirty)

FILE_LIMIT = 1024**2
ARCHIVE_LIMIT = 20 * FILE_LIMIT
ARCHIVE_NAME = 'uncommitted.tar.gz'
ARCHIVE_GLOB = 'uncommitted-*.tar.gz'
TOKEN_SOURCE_SUFFIXES = frozenset(
    '.asm .bash .c .cc .cjs .cpp .cs .css .dart .ex .exs .fish .go .h .hpp .html .java .js .jsx '
    '.kt .kts .lua .m .mjs .mm .php .pl .ps1 .py .rb .rs .scss .sh .sql .svelte .swift .ts .tsx .vue .zsh'.split()
)

def sensitive_path(path):
    for part in path.parts:
        name = part.casefold()
        if (name in {'id_rsa', 'id_ed25519', '.npmrc', '.netrc', 'auth.json', 'kubeconfig'}
                or name.startswith(('.env', 'credentials', 'secrets.'))
                or name.endswith(('.pem', '.key', '.p12'))
                or name.startswith('service-account') and name.endswith('.json')):
            return True
    return path.name.casefold().startswith('token') and path.suffix.casefold() not in TOKEN_SOURCE_SUFFIXES

def archive_digest(path):
    with regular_file(path) as handle:
        return file_digest(handle, 'sha256').hexdigest()

def publish_uncommitted(proofs, folder, state, dest, unit, row):
    dirty = {repo: record for proof in proofs for repo, record in proof.dirty.items()}
    if not dirty:
        return None
    tmp = folder / ARCHIVE_NAME
    manifests, skipped, checks, symlinks = {}, [], {}, {}
    remaining = ARCHIVE_LIMIT
    with directory_at(unit) as root, tmp.open('xb') as output:
        os.fchmod(output.fileno(), 0o600)
        with GzipFile(filename='', mode='wb', fileobj=output, mtime=0) as compressed, tarfile.open(
                fileobj=compressed, mode='w|') as tar:
            def add(name, data, mode=0o600):
                entry = tarfile.TarInfo(name)
                entry.mode, entry.size = mode, len(data)
                tar.addfile(entry, BytesIO(data))

            for checkout, (head, statuses) in sorted(dirty.items()):
                repo = checkout.relative_to(unit)
                manifests[str(repo)] = head.decode('ascii')
                for status in sorted(statuses, key=lambda line: line[3:]):
                    relative = Path(os.fsdecode(status[3:]))
                    if not relative.parts or relative.is_absolute() or {'..', '.git'}.intersection(relative.parts):
                        raise Unverified('invalid uncommitted Git path')
                    path = repo / relative
                    reason = 'secret-like' if sensitive_path(path) else None
                    if reason is None:
                        with open_parent(root, path) as (parent, name):
                            try:
                                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                            except FileNotFoundError:
                                if b'D' not in status[:2]:
                                    raise
                                reason = 'deleted'
                            else:
                                if stat.S_ISLNK(info.st_mode):
                                    link = os.readlink(name, dir_fd=parent)
                                    data = os.fsencode(link)
                                    if len(data) > FILE_LIMIT or len(data) > remaining:
                                        reason = 'size-limit'
                                    else:
                                        symlinks[str(path)] = link
                                        checks[path] = (None, sha256(data).hexdigest())
                                        remaining -= len(data)
                                elif not stat.S_ISREG(info.st_mode):
                                    raise Unverified('cannot archive a non-regular uncommitted file')
                                elif info.st_size > FILE_LIMIT or info.st_size > remaining:
                                    reason = 'size-limit'
                                else:
                                    data = uncommitted_data(parent, name, info.st_size)
                                    checks[path] = (len(data), sha256(data).hexdigest())
                                    add(str(Path('files') / path), data, stat.S_IMODE(info.st_mode) & 0o777)
                                    remaining -= len(data)
                    if reason is not None:
                        skipped.append(dict(path=str(path), reason=reason))
            add('manifest.json', json.dumps(dict(repositories=manifests, skipped=skipped, symlinks=symlinks,
                sha256={str(p): digest for p, (_, digest) in checks.items()}), sort_keys=True).encode())
        output.flush()
        os.fsync(output.fileno())
    row['uncommitted_skipped'] = skipped
    expected = archive_digest(tmp)
    target = dest / f'uncommitted-{expected}.tar.gz'
    with directory_at(state) as base, open_parent(base, target.relative_to(state), create=True) as (parent, name):
        try:
            os.link(tmp, name, dst_dir_fd=parent, follow_symlinks=False)
        except FileExistsError:
            if archive_digest(target) != expected:
                raise Unverified('existing uncommitted archive differs')
        os.fsync(parent)
    row['uncommitted_archive'] = str(target)
    return target, expected, checks

def uncommitted_data(parent, name, size):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Unverified('uncommitted file changed type')
        data = handle.read(size + 1)
    if len(data) != size:
        raise Unverified('uncommitted file changed size')
    return data

def verify_uncommitted(snapshot, stage_fd):
    if snapshot is None:
        return
    archive, expected, checks = snapshot
    if archive_digest(archive) != expected:
        raise Unverified('uncommitted archive changed before deletion')
    with directory_at('payload', stage_fd) as root:
        for path, (size, digest) in checks.items():
            with open_parent(root, path) as (parent, name):
                data = os.fsencode(os.readlink(name, dir_fd=parent)) if size is None else uncommitted_data(parent, name, size)
                if sha256(data).hexdigest() != digest:
                    raise Unverified('uncommitted file changed before deletion')

def publish_bundles(local, proofs, folder, state, dest, unit, row, durable):
    published = []
    for proof in (p for p in proofs if p.bundle):
        try:
            fmt = 'sha256' if len(next(iter(proof.refs.values()))) == 64 else 'sha1'
            stores = durable.stores.get(fmt, ())
            if stores and proof.prerequisites:
                with suppress(Unverified):
                    published.append(publish_bundle(local, proof, folder, state, dest, unit, fmt, stores))
                    continue
            if proof.shallow and proof.missing:
                raise ShallowUnpushed('git-shallow-unpushed')
            published.append(publish_bundle(local, proof, folder, state, dest, unit, fmt))
        except Unverified as exc:
            if not row['drop_git']:
                raise
            row['git_reason'] = '; '.join(filter(None, (row['git_reason'], str(exc).splitlines()[0])))
    return published

def write_alternates(root, paths):
    entries = tuple(map(os.fsencode, paths))
    if any(b'\n' in path or b'\r' in path for path in entries):
        raise Unverified('newline in Git objects path')
    (root / 'objects/info/alternates').write_bytes(b'\n'.join(entries) + b'\n')

def publish_bundle(local, proof, folder, state, dest, unit, fmt, stores=()):
    refs = {ref: oid for ref, oid in proof.refs.items() if not stores or oid not in proof.prerequisites}
    updates = b''.join(b'create ' + ref + b' ' + oid + b'\n' for ref, oid in sorted(refs.items()))
    exclude = b''.join(b'^' + oid + b'\n' for oid in sorted(proof.prerequisites)) if stores else b''
    name = 'sweep-' + sha256(os.fsencode(unit) + b'\0' + os.fsencode(proof.root) + b'\0' + updates + exclude).hexdigest() + '.bundle'
    init = ('git', 'init', '--bare', '--quiet', f'--object-format={fmt}')
    with (tempfile.TemporaryDirectory(prefix='bundle-', dir=folder) as temp, directory_at(state) as base,
          open_parent(base, (dest / name).relative_to(state), create=True) as (parent, _)):
        verify, proxy, bundle = (Path(temp) / n for n in ('verify', 'proxy', 'repo.bundle'))
        local.run(*init, str(verify))
        if stores:
            write_alternates(verify, stores)
        existing = dest / name
        if os.path.lexists(existing):
            with regular_file(existing):
                bundle = existing
        else:
            local.run(*init, str(proxy))
            write_alternates(proxy, (proof.root / 'objects', *stores))
            git(local, proxy, 'update-ref', '--stdin', input_data=updates)
            git(local, proxy, 'bundle', 'create', str(bundle), '--all', '--stdin', quiet=False, input_data=exclude)
        git(local, verify, 'bundle', 'verify', str(bundle), quiet=False)
        actual = dict((ref, oid) for oid, ref in (line.split(b' ', 1) for line in
                      git(local, verify, 'bundle', 'unbundle', str(bundle)).splitlines()))
        if actual != refs:
            raise Unverified('wrong refs in recovery bundle')
        history(local, verify, proof.refs.values() if stores else actual.values(), objects=True)
        if bundle != existing:
            with regular_file(bundle) as handle:
                os.fchmod(handle.fileno(), 0o600)
                os.fsync(handle.fileno())
            os.link(bundle, name, dst_dir_fd=parent, follow_symlinks=False)
            os.fsync(parent)
        return str(existing)

