"""Isolation helpers shared by mutation-check and dep-guard: one total deadline and a copy with no route back to the source."""
import os
import multiprocessing
import shutil
import subprocess
import time


class ToolError(Exception):
    """Unsupported stack, bad input, missing tool, time-box hit: exit 3 in the CLIs."""


class Deadline:
    """One monotonic budget for a whole operation. remaining() refuses to hand out time that is gone."""

    def __init__(self, seconds):
        self.end = time.monotonic() + float(seconds)
        self.seconds = float(seconds)

    def remaining(self, cap=None):
        left = self.end - time.monotonic()
        if left <= 0:
            raise ToolError("time-box of %ds reached" % round(self.seconds))
        return min(left, cap) if cap else left


def _inside(path, root):
    return path == root or path.startswith(root + os.sep)


def _copy_file(src_path, target):
    shutil.copy2(src_path, target)


def copy_tree(worktree, dest, deadline=None, include_dirs=()):
    """Copy tracked + untracked (non-ignored) working-tree files, never .git, into dest, within the deadline.

    A separate process permits terminating a blocked copy before the scratch directory is removed.
    Symlinks: a link resolving outside the source tree or into .git is refused (ToolError). In-tree links are recreated as
    relative links inside dest, so relative module resolution (node_modules/.bin/*) keeps working and nothing can write back.
    include_dirs (e.g. node_modules) are copied whole; their links that leave the tree are dropped instead of refused.
    """
    context = multiprocessing.get_context("fork")
    reader, writer = context.Pipe(duplex=False)
    process = context.Process(target=_copy_worker, args=(writer, worktree, dest, deadline, include_dirs))
    budget = deadline.remaining() if deadline else None
    process.start()
    writer.close()
    process.join(max(0, deadline.end - time.monotonic()) if deadline else budget)
    if process.is_alive():
        process.terminate()
        process.join()
        reader.close()
        raise ToolError("time-box of %ds reached while copying the working tree" % round(deadline.seconds if deadline else 0))
    error = reader.recv() if reader.poll() else ("copy process failed" if process.exitcode else None)
    reader.close()
    if error:
        raise ToolError(error)


def _copy_worker(writer, worktree, dest, deadline, include_dirs):
    try:
        _copy_tree_now(worktree, dest, deadline, include_dirs)
        writer.send(None)
    except BaseException as exc:
        writer.send(str(exc))
    finally:
        writer.close()


def _copy_tree_now(worktree, dest, deadline, include_dirs):
    root = os.path.realpath(worktree)
    git_dir = os.path.join(root, ".git")
    cmd = ["git", "--no-optional-locks", "-C", worktree, "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    listing = subprocess.run(cmd, capture_output=True, text=True, timeout=deadline.remaining(60) if deadline else 60)
    if listing.returncode:
        raise ToolError("git ls-files failed: %s" % listing.stderr.strip()[:200])
    for rel in filter(None, listing.stdout.split("\0")):
        if deadline:
            deadline.remaining()
        _copy_one(root, git_dir, rel, dest, strict=True)
    for name in include_dirs:
        top = os.path.join(root, name)
        if not os.path.isdir(top):
            continue
        for base, dirs, files in os.walk(top):
            for entry in files + [d for d in dirs if os.path.islink(os.path.join(base, d))]:
                if deadline:
                    deadline.remaining()
                _copy_one(root, git_dir, os.path.relpath(os.path.join(base, entry), root), dest, strict=False)


def _copy_one(root, git_dir, rel, dest, strict):
    src_path = os.path.join(root, rel)
    target = os.path.join(dest, rel)
    if os.path.islink(src_path):
        real = os.path.realpath(src_path)
        if not _inside(real, root) or _inside(real, git_dir):
            if strict:
                raise ToolError("refusing symlink %s -> %s: it leaves the source tree or points into .git" % (rel, os.readlink(src_path)))
            return
        os.makedirs(os.path.dirname(target), exist_ok=True)
        link = os.path.relpath(os.path.join(dest, os.path.relpath(real, root)), os.path.dirname(target))
        if os.path.lexists(target):
            os.remove(target)
        os.symlink(link, target)
        return
    if os.path.isfile(src_path):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        _copy_file(src_path, target)
