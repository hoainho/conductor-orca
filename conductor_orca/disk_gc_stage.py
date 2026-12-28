"""Journaled, no-overwrite moves for disk-gc sweep."""
from contextlib import contextmanager, ExitStack
import ctypes
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import uuid

from .disk_gc import directory_at
from .disk_gc_references import Unverified
from .disk_gc_git import identity

STAGE = ".sweep-stage"


def scope_path(path):
    parts = path.parts
    if not parts or path.is_absolute() or ".." in parts:
        return False
    root = parts[0]
    if root in ("claude-dispatch", "scratch", "checkpoints"):
        return len(parts) >= 2 and not (root == "checkpoints" and len(parts) == 2 and path.suffix == ".md")
    return root.startswith(("nick-", "nho-")) or (len(parts) == 1 and hook_state(root))


def hook_state(name):
    return name.startswith("hook-flags.jsonl.calls-") and name.endswith(".json")


@contextmanager
def open_parent(base, relative):
    with ExitStack() as stack:
        parent = base
        for part in relative.parts[:-1]:
            parent = stack.enter_context(directory_at(part, parent))
        yield parent, relative.name


def move_exclusive(src, dst, src_fd, dst_fd):
    # os.rename() can silently overwrite a recreated original during rollback.
    # The no-replace variants make the vacancy check and the move one operation.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        move, flag = libc.renameatx_np, 0x00000004  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        move, flag = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        raise Unverified("no no-replace rename on this platform")
    if move(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), flag):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), dst)


def mkdir_at(parent, name):
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
        os.fsync(parent)
    except FileExistsError:
        pass


def owned_stage(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise Unverified("sweep stage must be owned and private")


def regular_fd(parent, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
        os.close(fd)
        raise Unverified("unsafe sweep journal or hook lock")
    return fd


def present(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


@contextmanager
def hook_lock(parent, name, *, create):
    try:
        fd = regular_fd(parent, name + ".lock", os.O_RDWR | (os.O_CREAT if create else 0))
    except FileNotFoundError:
        if create:
            raise
        yield
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Unverified("hook-lock-busy") from exc
        yield
    finally:
        os.close(fd)


class Stage:
    def __init__(self, root, root_fd, report):
        self.root = root
        self.root_fd = root_fd
        self.log = report

    def restore(self, relative, token, run_fd, expected, *, hook_locked=False):
        info = present(run_fd, token)
        if info is not None:
            if (info.st_dev, info.st_ino) != tuple(expected):
                raise Unverified("staged inode changed")
            with open_parent(self.root_fd, relative) as (parent, name):
                if hook_state(name) and not hook_locked:
                    with hook_lock(parent, name, create=True):
                        move_exclusive(token, name, run_fd, parent)
                else:
                    move_exclusive(token, name, run_fd, parent)
                os.fsync(parent)
        os.unlink(token + ".json", dir_fd=run_fd)
        os.fsync(run_fd)

    def recover(self):
        conflicts = set()
        if present(self.root_fd, STAGE) is None:
            return conflicts
        with directory_at(STAGE, self.root_fd) as stage_fd:
            owned_stage(stage_fd)
            for name in os.listdir(stage_fd):
                try:
                    with directory_at(name, stage_fd) as run_fd:
                        owned_stage(run_fd)
                        for journal in os.listdir(run_fd):
                            if not journal.endswith(".json"):
                                continue
                            token = journal.removesuffix(".json")
                            relative = None
                            try:
                                with os.fdopen(regular_fd(run_fd, journal, os.O_RDONLY), "rb") as handle:
                                    record = json.load(handle)
                                relative = Path(record["source"])
                                expected = record["inode"]
                                if not scope_path(relative) or not isinstance(expected, list) or len(expected) != 2:
                                    raise Unverified("invalid sweep journal record")
                                self.restore(relative, token, run_fd, expected)
                                self.log["recovered"].append(str(self.root / relative))
                            except (OSError, Unverified, ValueError, KeyError, TypeError) as exc:
                                if relative and scope_path(relative):
                                    conflicts.add(self.root / relative)
                                self.log["errors"].append(f"stage recovery {name}/{journal}: {exc}")
                    try:
                        os.rmdir(name, dir_fd=stage_fd)
                    except OSError as exc:
                        if exc.errno != errno.ENOTEMPTY:
                            raise
                except (OSError, Unverified) as exc:
                    self.log["errors"].append(f"stage recovery {name}: {exc}")
        return conflicts

    @contextmanager
    def run(self):
        mkdir_at(self.root_fd, STAGE)
        with directory_at(STAGE, self.root_fd) as stage_fd:
            owned_stage(stage_fd)
            name = uuid.uuid4().hex
            mkdir_at(stage_fd, name)
            path = self.root / STAGE / name
            with directory_at(name, stage_fd) as run_fd:
                owned_stage(run_fd)
                yield path, run_fd
            try:
                os.rmdir(name, dir_fd=stage_fd)
                os.fsync(stage_fd)
            except OSError as exc:
                if exc.errno != errno.ENOTEMPTY:
                    raise

    def stage(self, relative, info, token, run_fd, *, renamed_links):
        with open_parent(self.root_fd, relative) as (parent, name):
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            key = info.st_dev, info.st_ino
            old, new = identity(info), identity(current)
            if (old != new and not (key in renamed_links and old[:6] == new[:6] and old[7:] == new[7:])):
                raise Unverified("changed-before-stage")
            if current.st_dev != os.fstat(run_fd).st_dev:
                raise Unverified("different filesystem")
            with os.fdopen(regular_fd(run_fd, token + ".json", os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w") as handle:
                json.dump({"source": str(relative), "inode": key}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.fsync(run_fd)
            move_exclusive(name, token, parent, run_fd)
            os.fsync(run_fd)
            os.fsync(parent)
            if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
                renamed_links.add(key)

    def delete(self, relative, token, run_fd, is_dir):
        with open_parent(self.root_fd, relative) as (parent, name):
            if present(parent, name) is not None:
                raise Unverified("original recreated during sweep")
            if is_dir:
                if not shutil.rmtree.avoids_symlink_attacks:
                    raise Unverified("fd-safe rmtree unavailable")
                shutil.rmtree(token, dir_fd=run_fd)
            else:
                os.unlink(token, dir_fd=run_fd)
        os.unlink(token + ".json", dir_fd=run_fd)
        os.fsync(run_fd)
