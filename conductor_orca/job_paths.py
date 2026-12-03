"""Filesystem identity checks shared by job policy and the offline sandbox profile."""
from dataclasses import dataclass
import os
from pathlib import Path
import stat

SCRATCH = ".job-tmp"
TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp",
              "/Users/Shared", "/var/folders", "/private/var/folders")


@dataclass(frozen=True)
class PathIdentity:
    path: str
    stat: os.stat_result
    lineage: tuple

    @property
    def key(self):
        return self.lineage[0]


def identify(path, *, aliases=False):
    if not isinstance(path, str) or not os.path.isabs(path) or path != os.path.normpath(path):
        raise ValueError("job path is not canonical")
    try:
        resolved = os.path.realpath(path, strict=True)
        if not aliases and resolved != path:
            raise ValueError("job path is not canonical")
        paths = (Path(resolved), *Path(resolved).parents)
        stats = tuple(os.stat(part, follow_symlinks=False) for part in paths)
    except OSError as exc:
        raise ValueError("job filesystem identity unavailable") from exc
    if any(not info.st_ino or stat.S_ISLNK(info.st_mode) for info in stats):
        raise ValueError("job filesystem identity unavailable")
    return PathIdentity(resolved, stats[0], tuple((info.st_dev, info.st_ino) for info in stats))


def canonical(path):
    try:
        identify(path)
    except ValueError:
        return False
    return True


def contains(root, path):
    return root.key in path.lineage


def overlaps(left, right):
    return contains(left, right) or contains(right, left)


def check_outside_temp(path):
    for name in TEMP_ROOTS:
        try:
            os.lstat(name)
        except FileNotFoundError:
            continue  # This platform has no entry at this protected root.
        except OSError as exc:
            raise ValueError("temporary root filesystem identity unavailable") from exc
        if overlaps(path, identify(name, aliases=True)):
            raise ValueError("job scope overlaps a protected temporary root")


def coordinator_identity(path):
    root = identify(path)
    check_outside_temp(root)
    if (not stat.S_ISDIR(root.stat.st_mode) or root.stat.st_uid != os.getuid()
            or stat.S_IMODE(root.stat.st_mode) != 0o700):
        raise ValueError("coordinator policy root must be private and coordinator-owned")
    return root


def worktree_identity(path, coordinator):
    worktree = identify(path)
    check_outside_temp(worktree)
    if overlaps(worktree, coordinator):
        raise ValueError("job worktree overlaps coordinator authority")
    if not stat.S_ISDIR(worktree.stat.st_mode):
        raise ValueError("job worktree must be a directory")
    scratch = identify(os.path.join(worktree.path, SCRATCH))
    check_outside_temp(scratch)
    if (not stat.S_ISDIR(scratch.stat.st_mode) or scratch.key == worktree.key
            or not contains(worktree, scratch) or overlaps(scratch, coordinator)):
        raise ValueError("job scratch must stay inside the worktree and outside coordinator authority")
    return worktree
