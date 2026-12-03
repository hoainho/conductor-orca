"""Named permission profile for the offline macOS containment canary."""
import json

from .job_paths import TEMP_ROOTS, coordinator_identity, worktree_identity

PERMISSIONS = "conductor_job"


def sandbox_profile(worktree, coordinator_root):
    """Allow the worktree and explicitly deny out-of-scope temp and coordinator storage."""
    coordinator = coordinator_identity(coordinator_root)
    workspace = worktree_identity(worktree, coordinator)
    filesystem = {":minimal": "read", workspace.path: "write", ":slash_tmp": "none", coordinator.path: "none"}
    filesystem.update({root: "none" for root in TEMP_ROOTS})
    rules = "".join(f"{json.dumps(path, ensure_ascii=False)} = {json.dumps(mode)}\n"
                    for path, mode in filesystem.items())
    return (f'default_permissions = "{PERMISSIONS}"\n[permissions.{PERMISSIONS}.filesystem]\n'
            f"{rules}[permissions.{PERMISSIONS}.network]\nenabled = false\n")
