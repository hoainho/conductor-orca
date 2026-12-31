"""APFS copy-on-write deduplication; a swap is provisional until lsof clears it."""
from collections import defaultdict
from contextlib import ExitStack, contextmanager, suppress
import ctypes
from dataclasses import dataclass
import errno
import fcntl
from hashlib import blake2b
import json
import os
from pathlib import Path
import stat
import struct
import sys
import time
import uuid

from .disk_gc_references import Unverified
from .disk_gc_stage import move_exclusive, open_parent, present, private_dir, scope_path

STAGE = '.sweep-dedupe'
MINIMUM = 1024**2
BATCH = 256
SQLITE_HEADERS = (b'SQLite format 3\0', b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83')
TESTED = sys.platform == 'darwin'
FAILURES = (OSError, ValueError, KeyError, TypeError, Unverified)
_LIB = ctypes.CDLL(None, use_errno=True)
if TESTED:
    _LIB.acl_get_fd_np.argtypes = (ctypes.c_int, ctypes.c_int)
    _LIB.acl_get_fd_np.restype = ctypes.c_void_p
    _LIB.acl_free.argtypes = (ctypes.c_void_p,)
    _LIB.flistxattr.restype = _LIB.fgetxattr.restype = ctypes.c_ssize_t


def syscall(func, *args):
    if func(*args):
        raise OSError(ctypes.get_errno(), func.__name__)


def xattrs(fd):
    acl = _LIB.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
    if acl:
        _LIB.acl_free(acl)
        raise Unverified('ACL present')
    if ctypes.get_errno() != errno.ENOENT:
        raise Unverified('ACL unavailable')
    length = _LIB.flistxattr(fd, None, 0, 0)
    if length < 0 or length > 65536:
        raise Unverified('xattr names unavailable')
    names = ctypes.create_string_buffer(length)
    if length and _LIB.flistxattr(fd, names, length, 0) != length:
        raise Unverified('xattr names changed')
    digest = blake2b()
    for name in sorted(names.raw.split(b'\0')[:-1]):
        size = _LIB.fgetxattr(fd, name, None, 0, 0, 0)
        if not 0 <= size <= MINIMUM:
            raise Unverified('xattr unavailable')
        value = ctypes.create_string_buffer(size)
        if _LIB.fgetxattr(fd, name, value, size, 0, 0) != size:
            raise Unverified('xattr changed')
        digest.update(name + b'\0' + struct.pack('!I', size))
        digest.update(value)
    return digest.hexdigest()


def identity(s):
    return (s.st_dev, s.st_ino)


def signature(s):
    # Darwin changes ctime on rename; compare it separately whenever the inode has not moved.
    return (*identity(s), s.st_mode, s.st_size, s.st_mtime_ns, s.st_uid, s.st_gid, s.st_nlink,
            getattr(s, 'st_flags', 0))


def stable(a, b):
    return signature(a) == signature(b) and a.st_ctime_ns == b.st_ctime_ns


@contextmanager
def opened(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Unverified('not a regular dedupe file')
        yield fd
    finally:
        os.close(fd)


def contents(fd):
    digest = blake2b()
    os.lseek(fd, 0, os.SEEK_SET)
    while chunk := os.read(fd, 1024**2):
        digest.update(chunk)
    return digest.hexdigest()


def physical(fd, size):
    offsets = (0, size // 4, size // 2, 3 * size // 4, size - 1)
    blocks = tuple(struct.unpack('=Iqq', fcntl.fcntl(fd, 65, struct.pack('=Iqq', 0, 4096, offset & ~4095)))[2]
                   for offset in offsets)  # F_LOG2PHYS_EXT
    return blocks if all(b > 0 for b in blocks) else None


@dataclass(frozen=True)
class File:
    unit: Path
    path: Path
    info: os.stat_result


@contextmanager
def open_file(root, file):
    with open_parent(root, file.path) as (parent, name), opened(parent, name) as fd:
        if not stable(file.info, os.fstat(fd)):
            raise Unverified('dedupe source changed')
        yield parent, name, fd


def files(root, state, units, deadline, private):
    groups = defaultdict(list)
    device = os.fstat(root).st_dev
    for unit in units:
        entries = []
        with suppress(FileNotFoundError, NotADirectoryError):
            for directory, dirs, names, parent in os.fwalk(unit, follow_symlinks=False):
                if time.monotonic() >= deadline:
                    return groups
                if (os.fstat(parent).st_dev != device or any(private(name) for name in dirs)
                        or any('playpark' in (key := name.casefold()) or 'smartosc' in key for name in names)):
                    break
                for name in names:
                    with suppress(FileNotFoundError):
                        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                        if (stat.S_ISREG(info.st_mode) and info.st_size >= MINIMUM and info.st_nlink == 1
                                and not getattr(info, 'st_flags', 0)):
                            entries.append(File(unit, (Path(directory) / name).relative_to(state), info))
            else:
                for file in entries:
                    groups[file.info.st_size].append(file)
    return groups


def pairs(root, groups, deadline):
    for size, candidates in groups.items():
        if time.monotonic() >= deadline:
            return
        if len(candidates) < 2:
            continue
        physical_groups = defaultdict(list)
        for file in candidates:
            with suppress(OSError, Unverified):
                with open_file(root, file) as (_, _, fd):
                    location = physical(fd, size)
                    if location is not None and stable(file.info, os.fstat(fd)):
                        physical_groups[location].append(file)
        if len(physical_groups) < 2:
            continue  # Neither samples nor a full digest for an already-shared group.
        sizes = defaultdict(list)
        for siblings in sorted(physical_groups.values(), key=len, reverse=True):
            if time.monotonic() >= deadline:
                return
            file = siblings[0]
            with suppress(OSError, Unverified):
                with open_file(root, file) as (_, _, fd):
                    sample = tuple(os.pread(fd, 65536, offset) for offset in (0, size // 2, size - 65536))
                    if not sample[0].startswith(SQLITE_HEADERS):
                        sizes[blake2b(b''.join(sample), digest_size=16).digest()].append(siblings)
        for matches in sizes.values():
            if len(matches) < 2:
                continue
            digests = {}
            for siblings in matches:
                for file in siblings:
                    if time.monotonic() >= deadline:
                        return
                    with suppress(OSError, Unverified):
                        with open_file(root, file) as (_, _, fd):
                            digest = contents(fd), xattrs(fd)
                            if not stable(file.info, os.fstat(fd)):
                                continue
                        group, source = digests.setdefault(digest, (siblings, file))
                        if group is siblings:
                            break  # Preserve this extent group; hash each destination in other groups.
                        yield source, file, digest


def exchange(src_fd, src, dst_fd, dst):
    syscall(_LIB.renameatx_np, src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), 2)  # RENAME_SWAP
    os.fsync(src_fd)
    os.fsync(dst_fd)


def unlink(parent, name):
    os.unlink(name, dir_fd=parent)
    os.fsync(parent)


def attempt(root, parent, name, source, target, digest):
    with open_file(root, source) as (_, _, src), open_file(root, target) as (dst_parent, leaf, dst):
        if not os.access('.', os.W_OK, dir_fd=dst_parent):
            raise Unverified('dedupe destination directory is read-only')
        if any(os.pread(fd, 16, 0).startswith(SQLITE_HEADERS) for fd in (src, dst)):
            raise Unverified('SQLite files cannot be swapped safely')
        xattrs(dst_parent)  # Do not introduce inherited ACL semantics at the target.
        syscall(_LIB.fclonefileat, src, parent, os.fsencode(name), 1)
        with opened(parent, name) as cloned:
            syscall(_LIB.fcopyfile, dst, cloned, None, 2)  # COPYFILE_STAT, not data
            os.utime(cloned, ns=(target.info.st_atime_ns, target.info.st_mtime_ns))
            os.fsync(cloned)
            fresh = os.fstat(cloned)
            if ((contents(cloned), xattrs(cloned)) != digest or not stable(fresh, os.fstat(cloned))
                    or not stable(source.info, os.fstat(src)) or not stable(target.info, os.fstat(dst))
                    or signature(fresh)[2:] != signature(target.info)[2:]
                    or (current := present(dst_parent, leaf)) is None or not stable(current, target.info)):
                raise Unverified('dedupe metadata changed')
        record = dict(path=str(target.path), original=signature(target.info), clone=signature(fresh),
                      content=digest[0], attrs=digest[1], verified=True)
        with os.fdopen(os.open(name + '.tmp', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent), 'w') as handle:
            json.dump(record, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(name + '.tmp', name + '.json', src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
        exchange(parent, name, dst_parent, leaf)
        return record


def matches(fd, expected, record):
    info = os.fstat(fd)
    # st_dev can change across a reboot; the live device is still used for lsof.
    return (signature(info)[1:] == tuple(expected[1:]) and xattrs(fd) == record['attrs']
            and contents(fd) == record['content'] and stable(info, os.fstat(fd)))


def record_path(record):
    path = Path(record['path'])
    if (path.is_absolute() or '..' in path.parts or not scope_path(Path(*path.parts[:3]), hooks=False)
            or path.parts[0] != 'claude-dispatch' or len(path.parts) <= 3):
        raise Unverified('invalid dedupe record')
    return path


def settle(root, parent, name, record, processes, conflicts=None):
    path = record_path(record)
    staged = present(parent, name)
    if staged is None:
        return False
    old, clone = record['original'], record['clone']
    if not all(isinstance(e, (tuple, list)) and len(e) == len(signature(staged)) for e in (old, clone)):
        raise Unverified('invalid dedupe inode record')
    expected = old if staged.st_ino == old[1] else clone if staged.st_ino == clone[1] else None
    clean = False
    if expected is not None and identity(staged) not in processes.inodes:
        with suppress(OSError, Unverified), opened(parent, name) as fd:
            clean = matches(fd, expected, record)
    if clean and (expected is clone or record.get('verified') is True):
        # The public name holds the verified bytes or newer user work; an unchanged
        # private copy need not be restored, even if the public name is gone.
        unlink(parent, name)
        return expected is old
    with ExitStack() as stack:
        try:
            dst_parent, leaf = stack.enter_context(open_parent(root, path))
        except (FileNotFoundError, NotADirectoryError):
            dst_parent, leaf = parent, None

        if leaf is not None and expected is not clone:
            current = None
            with suppress(OSError, Unverified), opened(dst_parent, leaf) as dst:
                info = os.fstat(dst)
                if (info.st_dev == staged.st_dev and matches(dst, clone, record)
                        and stable(info, os.stat(leaf, dir_fd=dst_parent, follow_symlinks=False))):
                    current = info
            if current is not None:
                if clean:  # An older journal did not verify the clone before swapping.
                    unlink(parent, name)
                    return True
                if identity(current) in processes.inodes:
                    raise Unverified('dedupe target in use; both copies retained')
                exchange(parent, name, dst_parent, leaf)
                # The clone may have been opened just after lsof; do not unlink it in this pass.
                return False

        if identity(staged) in processes.inodes:
            raise Unverified('staged dedupe copy in use; retained')
        token = name
        while True:
            suffix = '.sweep-conflict-' + token
            if leaf is None:
                dest = Path(STAGE) / ('conflict-' + token)
            else:
                limit = os.fpathconf(dst_parent, 'PC_NAME_MAX') - len(suffix)
                prefix = os.fsencode(leaf)[:limit].decode('utf-8', 'ignore')
                dest = path.with_name(prefix + suffix)
            try:
                move_exclusive(name, dest.name, parent, dst_parent)
                break
            except FileExistsError:
                token = uuid.uuid4().hex
        if conflicts is not None:
            conflicts.add(dest)
    return False


@contextmanager
def staging(root):
    if present(root, STAGE) is None:
        os.mkdir(STAGE, 0o700, dir_fd=root)
        os.fsync(root)
    with private_dir(STAGE, root) as parent:
        yield parent


def recover(root, state, processes, apply, *, conflicts=None):
    leftovers = []
    if present(root, STAGE) is None:
        return leftovers
    with private_dir(STAGE, root) as parent:
        entries = []
        for entry in os.listdir(parent):
            if entry.startswith('conflict-'):
                if conflicts is not None:
                    conflicts.add(Path(STAGE) / entry)
            elif entry != '.DS_Store':
                entries.append(entry)
        if entries and apply and callable(processes):
            processes = processes()
        for entry in entries:
            if not present(parent, entry):
                continue
            if entry.endswith('.json'):
                name, source = entry[:-5], None
                try:
                    with opened(parent, entry) as journal, os.fdopen(os.dup(journal), 'r') as stream:
                        record = json.load(stream)
                    source = str(Path(*record_path(record).parts[:3]))
                    if not apply or processes is None:
                        raise Unverified('pending dedupe swap')
                    settle(root, parent, name, record, processes, conflicts)
                    if present(parent, name):
                        raise Unverified('original restored; clone needs a fresh process observation')
                    unlink(parent, entry)
                except FAILURES as exc:
                    leftovers.append({'path': str(state / STAGE / entry), 'state': 'dedupe',
                                      'source': source, 'reason': str(exc)})
            elif not present(parent, entry + '.json') and not (entry.endswith('.tmp') and present(parent, entry[:-4] + '.json')):
                token = entry.removesuffix('.tmp')
                if (apply and processes and not processes.touches(state / STAGE)
                        and len(token) == 32 and all(c in '0123456789abcdef' for c in token)):
                    unlink(parent, entry)
                else:
                    leftovers.append({'path': str(state / STAGE / entry), 'state': 'dedupe-temporary'})
    return leftovers


def dedupe(root, state, units, observe, deadline, *, private=lambda _: False, conflicts=None):
    changed, replaced = set(), 0
    if not TESTED or not units:
        return replaced, changed
    start = time.monotonic()
    # Leave time to swap even if collecting candidates reaches its deadline.
    candidates = iter(pairs(root, files(root, state, units, (start + deadline) / 2, private), deadline))
    while time.monotonic() < deadline:
        batch = []
        for entry in candidates:
            batch.append(entry)
            if len(batch) == BATCH:
                break
        if not batch:
            break
        involved = {f.unit for source, target, _ in batch for f in (source, target)}
        processes, allowed = observe(involved)
        if processes is None:
            break
        if not allowed:
            continue
        with staging(root) as parent:
            staged = []
            for source, target, digest in batch:
                if (source.unit not in allowed or target.unit not in allowed
                        or identity(target.info) in processes.inodes or identity(source.info) in processes.inodes):
                    continue
                name = uuid.uuid4().hex
                try:
                    record = attempt(root, parent, name, source, target, digest)
                    staged.append((name, record))
                    changed.update((source.unit, target.unit))
                except FAILURES:
                    if present(parent, name + '.json'):
                        changed.update((source.unit, target.unit))
                    else:
                        for entry in (name, name + '.tmp'):
                            with suppress(FileNotFoundError):
                                unlink(parent, entry)
            if not staged:
                continue
            processes, _ = observe(involved)
            if processes is None:
                break  # Recover from the persisted swap intent when observation returns.
            for name, record in staged:
                with suppress(*FAILURES):
                    if settle(root, parent, name, record, processes, conflicts):
                        replaced += 1
                    if not present(parent, name):
                        unlink(parent, name + '.json')
    return replaced, changed
