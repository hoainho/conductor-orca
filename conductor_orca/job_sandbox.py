"""Named permission profile for the offline macOS containment canary."""
import json
import os

from .jobs import SHARED_ROOTS, canonical, overlaps, private_coordinator_root

PERMISSIONS = "conductor_job"
SCRATCH = ".job-tmp"
DENIED_TEMP_ROOTS = (*SHARED_ROOTS, "/var/folders", "/private/var/folders")


def sandbox_profile(worktree, coordinator_root):
    """Allow the worktree and explicitly deny out-of-scope temp and coordinator storage."""
    if (not canonical(worktree) or not os.path.isdir(worktree) or not private_coordinator_root(coordinator_root)
            or overlaps(worktree, coordinator_root) or any(overlaps(worktree, root) for root in DENIED_TEMP_ROOTS)):
        raise ValueError("sandbox requires disjoint canonical worktree and private coordinator roots")
    filesystem = {":minimal": "read", worktree: "write", ":slash_tmp": "none", coordinator_root: "none"}
    filesystem.update({root: "none" for root in DENIED_TEMP_ROOTS})
    rules = "".join(f"{json.dumps(path, ensure_ascii=False)} = {json.dumps(mode)}\n"
                    for path, mode in filesystem.items())
    return (f'default_permissions = "{PERMISSIONS}"\n[permissions.{PERMISSIONS}.filesystem]\n'
            f"{rules}[permissions.{PERMISSIONS}.network]\nenabled = false\n")
