"""One same-volume move per unit; the durable delete marker commits the move."""
from contextlib import contextmanager, ExitStack, suppress
import ctypes
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import uuid

from .disk_gc import directory_at
from .disk_gc_references import Unverified

STAGE = '.sweep-stage'

def hook_state(name):
    return name.startswith('hook-flags.jsonl.calls-') and name.endswith('.json')

def scope_path(path, *, hooks=True):
    p = path.parts
    return bool(p and not path.is_absolute() and '..' not in p and (
        len(p) == 3 and p[0] == 'claude-dispatch' and p[2] == 'scratch'
        or len(p) == 2 and p[0] in ('scratch', 'checkpoints')
        or hooks and len(p) == 1 and hook_state(p[0])))


@contextmanager
def open_parent(base, relative, *, create=False):
    with ExitStack() as stack:
        for part in relative.parts[:-1]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=base)
                    os.fsync(base)
            base = stack.enter_context(directory_at(part, base))
        yield base, relative.name


def move_exclusive(src, dst, src_fd, dst_fd):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        move, flag = libc.renameatx_np, 4
    elif sys.platform.startswith('linux'):
        move, flag = libc.renameat2, 1
    else:
        raise Unverified('no exclusive rename on this platform')
    if move(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), dst)
    os.fsync(dst_fd)
    if src_fd != dst_fd:
        os.fsync(src_fd)


def present(parent, name):
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None

@contextmanager
def hook_lock(parent, name, create):
    try:
        fd = os.open(name + '.lock', os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW | (os.O_CREAT if create else 0),
                     0o600, dir_fd=parent)
    except FileNotFoundError:
        if create:
            raise
        yield
        return
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1:
            raise Unverified('unsafe hook lock')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def wipe(parent, name):
    info = present(parent, name)
    if info is None:
        return
    if info.st_dev != os.fstat(parent).st_dev:
        raise Unverified('mount inside staged unit')
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=parent)
        return
    with directory_at(name, parent) as fd:
        if os.fstat(fd).st_ino != info.st_ino:
            raise Unverified('staged directory changed')
        if info.st_mode & 0o700 != 0o700:
            os.fchmod(fd, stat.S_IMODE(info.st_mode) | 0o700)
        for child in os.listdir(fd):
            wipe(fd, child)
    os.rmdir(name, dir_fd=parent)


@contextmanager
def private_dir(name, parent):
    with directory_at(name, parent) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise Unverified('stage must be owned and private')
        yield fd


class Stage:
    def __init__(self, state, root):
        self.state, self.root = state, root

    @contextmanager
    def transaction(self):
        if present(self.root, STAGE) is None:
            os.mkdir(STAGE, 0o700, dir_fd=self.root)
            os.fsync(self.root)
        with private_dir(STAGE, self.root) as stage:
            name = uuid.uuid4().hex
            os.mkdir(name, 0o700, dir_fd=stage)
            os.fsync(stage)
            with private_dir(name, stage) as fd:
                try:
                    yield self.state / STAGE / name, fd
                finally:
                    if not present(fd, 'payload'):
                        wipe(stage, name)
                        os.fsync(stage)

    def move(self, parent, name, path, inode, fd):
        current = present(parent, name)
        if current is None or list((current.st_dev, current.st_ino)) != inode or current.st_dev != os.fstat(fd).st_dev:
            raise Unverified('unit changed before staging')
        with os.fdopen(os.open('intent', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd), 'w') as journal:
            json.dump({'source': str(path), 'inode': inode}, journal)
            journal.flush()
            os.fsync(journal.fileno())
        os.fsync(fd)
        move_exclusive(name, 'payload', parent, fd)

    @staticmethod
    def mark(fd):
        move_exclusive('intent', 'delete', fd, fd)

    @staticmethod
    def restore(parent, name, fd):
        move_exclusive('payload', name, fd, parent)

    def leftovers(self, apply, processes):
        remaining, restored = [], set()
        if present(self.root, STAGE) is None:
            return remaining, restored
        with private_dir(STAGE, self.root) as stage:
            for name in os.listdir(stage):
                folder, relative = self.state / STAGE / name, None
                try:
                    with private_dir(name, stage) as fd:
                        from .disk_gc_purge import COMMITTED, MANIFEST, finish
                        partial = present(fd, MANIFEST) is not None
                        committed = present(fd, COMMITTED) is not None
                        marker = COMMITTED if committed else 'delete' if present(fd, 'delete') else 'intent'
                        info = present(fd, 'payload')
                        if info or partial and committed:
                            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                            with os.fdopen(os.open(marker, flags, dir_fd=fd), 'rb') as handle:
                                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                                    raise Unverified('not a regular stage journal')
                                record = json.load(handle)
                            relative = Path(record['source'])
                            if (not scope_path(relative) or info and [info.st_dev, info.st_ino] != record['inode']
                                    or partial and (len(relative.parts) != 3 or marker == 'delete')):
                                raise Unverified('stage journal does not match payload')
                            if not apply or processes.touches(folder):
                                remaining.append({'path': str(folder), 'state': marker, 'source': str(relative)})
                                continue
                            if partial:
                                finish(self, fd, relative, committed)
                                restored.add(self.state / relative)
                            elif marker == 'intent':
                                with open_parent(self.root, relative) as (parent, leaf):
                                    self.restore(parent, leaf, fd)
                                restored.add(self.state / relative)
                        elif any(n not in ('delete', 'intent', 'intent.tmp', 'uncommitted.tar.gz')
                                 and not n.startswith('bundle-') and not n.endswith('.json') for n in os.listdir(fd)):
                            raise Unverified('unrecognized stage payload')
                    if apply:
                        wipe(stage, name)
                    else:
                        remaining.append({'path': str(folder), 'state': 'temporary'})
                except (OSError, ValueError, KeyError, TypeError, Unverified) as exc:
                    remaining.append({'path': str(folder), 'state': 'retained', 'reason': str(exc),
                                      'source': str(relative) if relative and scope_path(relative) else None})
            if apply:
                os.fsync(stage)
        return remaining, restored
