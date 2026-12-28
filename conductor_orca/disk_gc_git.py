"""Git evidence for whole-unit retention. No fetch, hooks, or worktree writes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import tempfile

from .disk_gc import directory_at
from .disk_gc_references import Unverified
from .disk_gc_stage import open_parent

OID = re.compile(rb'(?:[a-f0-9]{40}|[a-f0-9]{64})\Z')
UNSAFE_CONFIG = re.compile(rb'(?im)^\s*\[\s*(?:include|filter)|^\s*(?:partialclone|promisor)\s*=')
UNSAFE_STATE = ('shallow', 'modules', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'REBASE_HEAD',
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


def read(path):
    with regular_file(path) as handle:
        return handle.read()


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


def check_metadata(root, stores, *, admin=False):
    with directory_at(root):
        pass
    for name in UNSAFE_STATE:
        if os.path.lexists(root / name):
            raise Unverified('git-' + name.partition('/')[0].lower())
    for name in ('config', 'config.worktree', 'HEAD', 'packed-refs', 'index', 'FETCH_HEAD'):
        file = root / name
        if name == 'HEAD' or os.path.lexists(file):
            if not stat.S_ISREG(file.lstat().st_mode) or name.startswith('config') and UNSAFE_CONFIG.search(read(file)):
                raise Unverified('unsafe Git metadata')
    if not admin and os.path.lexists(root / 'commondir'):
        raise Unverified('unexpected Git commondir')
    for part in ('objects', 'refs', 'logs', 'worktrees'):
        start = root / part
        if not os.path.lexists(start) and (admin or part in ('logs', 'worktrees')):
            continue
        pending = [start]
        while pending:
            folder = pending.pop()
            with directory_at(folder) as fd, os.scandir(fd) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(folder / entry.name)
                    elif not entry.is_file(follow_symlinks=False) or entry.name.endswith('.promisor') or entry.name == 'http-alternates':
                        raise Unverified('nonphysical or partial Git store')
    if os.path.lexists(root / 'objects/info/alternates'):
        for line in read(root / 'objects/info/alternates').splitlines():
            alt = Path(os.path.normpath(root / 'objects' / os.fsdecode(line)))
            if not line or alt.parent not in stores or alt != alt.parent / 'objects' or alt.resolve(strict=True) != alt:
                raise Unverified('Git alternates outside unit or broken')
    if os.path.lexists(root / 'logs/refs/stash'):
        raise Unverified('git-stash')


def history(local, root, tips, objects=False):
    if not tips:
        return []
    flags = ('--objects', '--no-object-names', '--format=') if objects else ()
    return git(local, root, 'rev-list', *flags, '--stdin', input_data=b'\n'.join(set(tips)) + b'\n').splitlines()


def durable_refs(local, paths, state, private):
    def reachable(path):
        if (not path.is_absolute() or path.resolve() != path or path.is_relative_to(state)
                or state.is_relative_to(path) or any(private(p) for p in path.parts)):
            raise Unverified('unsafe durable Git path')
        root = path / '.git' if os.path.lexists(path / '.git') else path
        check_metadata(root, ())
        return history(local, root, ref_map(local, root).values())

    with ThreadPoolExecutor(max_workers=4) as pool:
        return {oid for commits in pool.map(reachable, paths) for oid in commits}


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

def git_history(local, stores, markers, durable):
    linked = {root: {} for root in stores}
    for marker in markers:
        admin = gitdir(marker, b'gitdir: ')
        root = admin.parent.parent
        if root not in linked or admin.parent != root / 'worktrees' or admin in linked[root]:
            raise Unverified('Git worktree linked outside unit')
        linked[root][admin] = marker
    for root, admins in linked.items():
        directory = root / 'worktrees'
        entries = set()
        if os.path.lexists(directory):
            with directory_at(directory) as fd:
                entries = {directory / n for n in os.listdir(fd)}
        if entries != admins.keys():
            raise Unverified('Git worktree linked outside unit')
        check_metadata(root, stores)
        for admin, marker in admins.items():
            check_metadata(admin, stores, admin=True)
            if gitdir(admin / 'gitdir') != marker or gitdir(admin / 'commondir') != root:
                raise Unverified('invalid Git worktree back-reference')
    for root, admins in linked.items():
        refs, extra, staged = {}, set(), set()
        modified = untracked = 0
        checkouts = {root: root.parent if root.name == '.git' else None, **{p: m.parent for p, m in admins.items()}}
        for gitdir_path, checkout in checkouts.items():
            for ref, oid in ref_map(local, gitdir_path).items():
                if ref == b'refs/stash':
                    raise Unverified('git-stash')
                if refs.setdefault(ref, oid) != oid:
                    extra.add(oid)
            extra.add(git(local, gitdir_path, 'rev-parse', '--verify', 'HEAD').strip())
            extra.update(git(local, gitdir_path, 'rev-list', '--reflog', '--not', '--all').splitlines())
            if os.path.lexists(gitdir_path / 'FETCH_HEAD'):
                extra.update(line.split(b'\t', 1)[0] for line in read(gitdir_path / 'FETCH_HEAD').splitlines() if line)
            if checkout is None:
                continue
            index = git(local, gitdir_path, 'ls-files', '--stage', '-z').split(b'\0')[:-1]
            for line in index:
                mode, oid, stage = line.split(b'\t', 1)[0].split()
                if mode == b'160000' or stage != b'0':
                    raise Unverified('Git submodule or unmerged index')
                staged.add(oid)
            for line in git(local, gitdir_path, f'--work-tree={checkout}', 'status', '--porcelain=v1', '-z',
                            '--untracked-files=all', '--no-renames', '--ignore-submodules=all').split(b'\0')[:-1]:
                untracked += line.startswith(b'?? ')
                modified += not line.startswith(b'?? ')
        extra.update(line.split()[2] for line in git(local, root, 'fsck', '--connectivity-only', '--no-reflogs',
                                                     '--unreachable').splitlines()
                     if line.startswith(b'unreachable commit '))
        if not all(map(OID.fullmatch, extra)):
            raise Unverified('malformed Git HEAD, reflog or FETCH_HEAD')
        tips = set(refs.values())
        refs.update({b'refs/sweep-recovery/' + oid: oid for oid in extra - tips})
        closure = history(local, root, refs.values(), objects=True)
        commits = {line[7:] for line in closure if line.startswith(b'commit ')}
        if not staged.issubset(closure):
            raise Unverified('Git index has uncommitted staged objects')
        missing = commits - durable
        yield Proof(root, refs, missing, bool(missing or set(refs.values()) - commits), modified, untracked)


def publish_bundles(local, proofs, folder, state, dest, unit):
    published = []
    for proof in proofs:
        if not proof.bundle:
            continue
        updates = b''.join(b'create ' + ref + b' ' + oid + b'\n' for ref, oid in sorted(proof.refs.items()))
        name = 'sweep-' + sha256(os.fsencode(unit) + b'\0' + os.fsencode(proof.root) + b'\0' + updates).hexdigest() + '.bundle'
        fmt = 'sha256' if len(next(iter(proof.refs.values()))) == 64 else 'sha1'
        with tempfile.TemporaryDirectory(prefix='bundle-', dir=folder) as temp, ExitStack() as stack:
            parent = stack.enter_context(directory_at(state))
            for part in dest.relative_to(state).parts:
                try:
                    os.mkdir(part, 0o700, dir_fd=parent)
                    os.fsync(parent)
                except FileExistsError:
                    pass
                parent = stack.enter_context(directory_at(part, parent))
            verify, proxy, bundle = (Path(temp) / n for n in ('verify', 'proxy', 'repo.bundle'))
            local.run('git', 'init', '--bare', '--quiet', f'--object-format={fmt}', str(verify))
            existing = dest / name
            if os.path.lexists(existing):
                with regular_file(existing):
                    pass
                bundle = existing
            else:
                local.run('git', 'init', '--bare', '--quiet', f'--object-format={fmt}', str(proxy))
                if b'\n' in os.fsencode(proof.root):
                    raise Unverified('newline in Git objects path')
                (proxy / 'objects/info/alternates').write_bytes(os.fsencode(proof.root / 'objects') + b'\n')
                git(local, proxy, 'update-ref', '--stdin', input_data=updates)
                git(local, proxy, 'bundle', 'create', str(bundle), '--all', quiet=False)
            git(local, verify, 'bundle', 'verify', str(bundle), quiet=False)
            actual = dict((ref, oid) for oid, ref in (line.split(b' ', 1) for line in
                          git(local, verify, 'bundle', 'unbundle', str(bundle)).splitlines()))
            if actual != proof.refs:
                raise Unverified('wrong refs in recovery bundle')
            if bundle != existing:
                with regular_file(bundle) as handle:
                    os.fchmod(handle.fileno(), 0o600)
                    os.fsync(handle.fileno())
                os.link(bundle, name, dst_dir_fd=parent, follow_symlinks=False)
                os.fsync(parent)
            published.append(str(existing))
    return published
