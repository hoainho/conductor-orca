"""Report and, only on request, reclaim local Conductor scratch and Orca worktrees."""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
from heapq import nsmallest
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

from . import common, ledger
from .disk_gc_references import Unverified, protection_sources
from .dispatch import SETTLED_WORKER, TERMINAL_DISPATCH

DAY = 86400
TEXT_LIMIT = 1_000_000
REMOVABLE = frozenset(("clean-pushed", "clean-unpushed", "tool-artifacts-only"))
ARTIFACT_DIRS = (b".claude/", b".omc/", b".omp/", b".conductor/", b"node_modules/", b".serena/")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Local:
    def __init__(self, home):
        self.home = home
        self.orca_bin = os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca"
        # Worker and automation shells may carry Orca's caller capability and remote routing.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCA_", "GIT_"))}
        self.env.update(GIT_ALLOW_PROTOCOL="none", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
                        GIT_NO_LAZY_FETCH="1")

    def run(self, *argv, cwd=None, timeout=60):
        try:
            result = subprocess.run(argv, cwd=self.home if cwd is None else cwd, env=self.env,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Unverified(f"{Path(argv[0]).name}: {type(exc).__name__}") from exc
        if result.returncode:
            raise Unverified(f"{Path(argv[0]).name}: exit {result.returncode}")
        return result.stdout

    def orca(self, group, verb, *args, timeout=60, action=None):
        raw = self.run(self.orca_bin, group, verb, *((action,) if action else ()),
                       "--environment", "local", *args, "--json", timeout=timeout)
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise Unverified(f"Orca {group} {verb}: invalid JSON") from exc
        if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("result"), dict):
            raise Unverified(f"Orca {group} {verb}: no confirmed result")
        return data["result"]

    def git(self, *args, cwd):
        return self.run("git", "-c", "core.fsmonitor=false", *args, cwd=cwd)


def object_field(value, *keys):
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def old_dispatch(local, dispatch_id, cutoff):
    shown = local.orca("orchestration", "worker-show", "--dispatch", dispatch_id, "--full")
    ctx, worker = shown.get("dispatch"), shown.get("worker")
    if (object_field(ctx, "id") != dispatch_id or object_field(worker, "dispatchId") != dispatch_id
            or object_field(ctx, "hostScope", "kind") != "local"):
        return "dispatch-unverified"
    status, state = ctx.get("status"), worker.get("state")
    if (not isinstance(status, str) or status not in TERMINAL_DISPATCH or
            not isinstance(state, str) or state not in SETTLED_WORKER or
            object_field(shown, "projection", "liveness", "verdict") != "exited"):
        return "dispatch-not-proven-exited"
    try:
        ended = datetime.fromisoformat(ctx["completedAt"].replace("Z", "+00:00"))
    except (AttributeError, KeyError, ValueError):
        return "dispatch-completion-unverified"
    if ended.tzinfo is None:
        return "dispatch-completion-unverified"
    return "recent" if ended.timestamp() > cutoff else None


def item_number(value):
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"#?[1-9][0-9]{0,15}", value):
        return int(value.removeprefix("#"))
    return None


def ledger_time(value):
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return when.astimezone(timezone.utc) if when.tzinfo else None
    except (AttributeError, ValueError, OverflowError):
        return None


def dispatch_index(path, contexts):
    """Join ledger evidence by run/dispatch keys, but require a recorded launch for deletion."""
    rows, keys = [], []
    by_key = defaultdict(list)
    launches = set()
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)  # An unreadable row could hide a retry. Do not skip it.
            if not isinstance(row, dict):
                raise ValueError("malformed ledger row")
            ids = {value for key in ("checkpoint_id", "hook_context_id", "run_id", "dispatch")
                   if isinstance(value := row.get(key), str) and value}
            if not ids:
                continue
            for value in ids:
                by_key[value].append(len(rows))
            keys.append(ids)
            event = row.get("dispatch_event")
            if event in ("dispatch", "handoff"):
                context = row.get("hook_context_id") or row.get("checkpoint_id")
                if isinstance(context, str):
                    launches.add(context)
            rows.append((item_number(row.get("item")), row.get("bot"), row.get("company"),
                         ledger_time(row.get("ts")), row.get("dispatch") if event in ("dispatch", "handoff") else None,
                         event in ("dispatch", "handoff")))

    index, components = {}, {}
    for context in contexts:
        if context not in by_key:
            continue
        if context not in components:
            pending, seen_keys, seen_rows = [context], {context}, set()
            while pending:
                for i in by_key[pending.pop()]:
                    if i in seen_rows:
                        continue
                    seen_rows.add(i)
                    extra = keys[i] - seen_keys
                    pending.extend(extra)
                    seen_keys.update(extra)
            # Latest values are chosen by timestamp, not append order (imported rows can be out of order).
            order = sorted(seen_rows, key=lambda i: (rows[i][3] is not None, rows[i][3], i), reverse=True)
            items, dispatches = set(), set()
            bot = company = last = None
            for i in order:
                item, row_bot, row_company, when, dispatch, launch_event = rows[i]
                if item is not None:
                    items.add(item)
                if launch_event:
                    dispatches.add(dispatch if isinstance(dispatch, str) else "")
                bot = bot or (row_bot if isinstance(row_bot, str) else None)
                company = company or (row_company if isinstance(row_company, str) else None)
                last = last or when
            info = {"item": next(iter(items)) if len(items) == 1 else None, "bot": bot, "company": company,
                    "last_activity_at": last.isoformat() if last else None}
            component = (info, sorted(dispatches))
            for key in seen_keys:
                components[key] = component
        info, dispatches = components[context]
        index[context] = (info, dispatches if context in launches else [])
    return index


def lookup_item(local, number):
    try:
        shown = local.orca("bot", "item", str(number), action="show", timeout=10).get("item")
        status = object_field(shown, "status")
        if item_number(object_field(shown, "number")) == number and isinstance(status, str) and status.strip():
            return status
    except Unverified:
        pass
    return None


def is_text(raw):
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = raw.decode(encoding)
    except UnicodeError:
        return False
    return all(ch.isprintable() or ch in "\t\r\n\f\v\x1b" for ch in text)


@contextmanager
def directory_at(name, parent=None):
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def raise_walk_error(exc):
    raise exc


def file_identity(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_blocks


def dir_identity(info):
    if not stat.S_ISDIR(info.st_mode):
        raise Unverified("scratch-directory-changed")
    return info.st_dev, info.st_ino


def hash_record(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def scratch_manifest(run_fd, row, capture):
    run = dir_identity(os.fstat(run_fd))
    digest = sha256(hash_record(run))
    dirs, files = {}, {}
    with directory_at("scratch", run_fd) as scratch_fd:
        for folder, children, names, parent in os.fwalk(".", dir_fd=scratch_fd, onerror=raise_walk_error):
            children.sort()
            directory = dir_identity(os.fstat(parent))
            digest.update(hash_record((folder, directory)))
            if capture:
                dirs[folder] = directory
            # fwalk lists symlinks to directories in children without traversing them.
            for name in children:
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    digest.update(hash_record((folder, name, info.st_mode, file_identity(info))))
            for name in sorted(names):
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                digest.update(hash_record((folder, name, info.st_mode, file_identity(info))))
                if name in ("scope.json", "run.json") or not stat.S_ISREG(info.st_mode):
                    continue
                if info.st_size < TEXT_LIMIT:
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    with os.fdopen(fd, "rb") as handle:
                        if file_identity(info) != file_identity(os.fstat(handle.fileno())):
                            raise Unverified("scratch-file-changed")
                        if is_text(handle.read(TEXT_LIMIT)):
                            continue
                if capture:
                    files.setdefault(folder, {})[name] = file_identity(info)
                row["files"] += 1
                row["size_bytes"] += info.st_blocks * 512
    return digest.hexdigest(), (run, dirs, files)


def approval_rows(path, root):
    if path is None:
        raise Unverified("scratch-approval-required: use --approve-file")
    approved = {}
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), encoding="utf-8") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise Unverified("scratch-approval-not-a-regular-file")
        for line_no, line in enumerate(handle, 1):
            fields = line.rstrip("\n").split("\t")
            if len(fields) != 2 or not fields[0] or not re.fullmatch(r"[0-9a-f]{64}", fields[1]):
                raise Unverified(f"scratch-approval-invalid-tsv: line {line_no}; expected path<TAB>sha256")
            raw, digest = fields
            entry = Path(raw)
            if (str(entry) != raw or not entry.is_relative_to(root) or
                    ".." in entry.parts or entry == root):
                raise Unverified(f"scratch-approval-outside-root: {raw!r}")
            if raw in approved:
                raise Unverified(f"scratch-approval-duplicate-path: {raw!r}")
            approved[raw] = digest
    if not approved:
        raise Unverified("scratch-approval-empty")
    return approved


def scratch_row(root, name, index, item_status):
    info, ids = index.get(name, ({}, ()))
    item = info.get("item")
    return {"path": str(root / name / "scratch"), "files": 0, "size_bytes": 0,
            "item": item, "item_status": item_status(item) if item is not None else None,
            "bot": info.get("bot"), "company": info.get("company"), "last_activity_at": info.get("last_activity_at"),
            "dispatches": ids, "removed": False}


def inspect_scratch(run_fd, row, dispatch_reason, capture=False):
    tree_sha, plan = scratch_manifest(run_fd, row, capture)
    if row["item_status"] is None:
        row["reason"] = "item-unverified"
    elif row["item_status"].strip().casefold() != "done":
        row["reason"] = "item-open"
    elif not row["dispatches"] or any(not re.fullmatch(r"ctx_[\w-]+", d) for d in row["dispatches"]):
        row["reason"] = "dispatch-mapping-unverified"
    else:
        for dispatch_id in row["dispatches"]:
            reason = dispatch_reason(dispatch_id)
            if reason:
                row.update(reason=reason, dispatch=dispatch_id)
                break
        else:
            row["reason"] = "eligible" if row["files"] else "nothing-to-reclaim"
    row["sha256"] = sha256(hash_record((row, tree_sha))).hexdigest()
    return plan


def scratch_checks(local, cutoff):
    statuses, dispatches = {}, {}

    def item_status(item):
        if item not in statuses:
            statuses[item] = lookup_item(local, item)
        return statuses[item]

    def dispatch_reason(dispatch):
        if dispatch not in dispatches:
            try:
                dispatches[dispatch] = old_dispatch(local, dispatch, cutoff)
            except Unverified as exc:
                dispatches[dispatch] = str(exc)
        return dispatches[dispatch]

    return item_status, dispatch_reason


def remove_scratch(root_fd, name, plan, row, check_root):
    run, dirs, files = plan
    row.update(removed_files=0, removed_bytes=0)
    with directory_at(name, root_fd) as run_fd, directory_at("scratch", run_fd) as scratch_fd:
        if dir_identity(os.fstat(run_fd)) != run or dir_identity(os.fstat(scratch_fd)) != dirs["."]:
            raise Unverified("scratch-directory-changed")
        for folder, _, _, parent in os.fwalk(".", dir_fd=scratch_fd, onerror=raise_walk_error):
            if folder not in files:
                continue
            check_root()
            if (dir_identity(os.stat(name, dir_fd=root_fd, follow_symlinks=False)) != run or
                    dir_identity(os.stat("scratch", dir_fd=run_fd, follow_symlinks=False)) != dirs["."] or
                    dir_identity(os.fstat(parent)) != dirs[folder] or
                    dir_identity(os.stat(folder, dir_fd=scratch_fd, follow_symlinks=False)) != dirs[folder]):
                raise Unverified("scratch-directory-changed")
            before = row["removed_files"]
            try:
                for filename, expected in files[folder].items():
                    info = os.stat(filename, dir_fd=parent, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or file_identity(info) != expected:
                        raise Unverified("scratch-file-changed")
                    os.unlink(filename, dir_fd=parent)
                    row["removed_files"] += 1
                    row["removed_bytes"] += info.st_blocks * 512
                    row["removed"] = True
            finally:
                if row["removed_files"] != before:
                    os.fsync(parent)
    if (row["removed_files"], row["removed_bytes"]) != (row["files"], row["size_bytes"]):
        raise Unverified("scratch-removal-count-changed")


def apply_scratch(local, cutoff, root, root_fd, approved, report, check_root):
    # Reject the entire list before the first unlink, including a bad entry after a valid one.
    rows = {row["path"]: row for row in report["items"]}
    for path, digest in approved.items():
        row = rows.get(path)
        if row is None:
            raise Unverified(f"scratch-approval-path-not-reported: {path!r}")
        if row["reason"] != "eligible":
            raise Unverified(f"scratch-approval-ineligible: {path!r}: {row['reason']}")
        if row["sha256"] != digest:
            raise Unverified(f"scratch-approval-report-changed: {path!r}")
    if report["errors"]:
        raise Unverified("scratch-approval-scan-incomplete")

    paths = {path: Path(path).parent.name for path in approved}
    index = dispatch_index(Path(common.ledger_path()), paths.values())
    item_status, dispatch_reason = scratch_checks(local, cutoff)
    plans = {}
    check_root()
    for path, name in paths.items():
        before = scratch_row(root, name, index, item_status)
        with directory_at(name, root_fd) as run_fd:
            plans[name] = inspect_scratch(run_fd, before, dispatch_reason, capture=True)
        if before["sha256"] != approved[path]:
            raise Unverified(f"scratch-approval-report-changed: {path!r}: {before['reason']}")
    for path, name in paths.items():
        try:
            remove_scratch(root_fd, name, plans[name], rows[path], check_root)
        except (OSError, Unverified) as exc:
            raise Unverified(f"scratch-incomplete: {path!r}: {exc}") from exc


def scratch(local, args, report):
    cutoff = time.time() - args.days * DAY
    root = local.home / ".conductor" / "claude-dispatch"
    approved = approval_rows(args.approve_file, root) if args.apply else None
    try:
        with directory_at(root.parent) as state_fd, directory_at(root.name, state_fd) as root_fd:
            names = sorted(os.listdir(root_fd))
            if not names and approved is None:
                return
            try:
                index = dispatch_index(Path(common.ledger_path()), names)
            except (OSError, ValueError):
                index = {}
                report["errors"].append("scratch-ledger-unverified")
            item_status, dispatch_reason = scratch_checks(local, cutoff)
            for name in names:
                row = scratch_row(root, name, index, item_status)
                try:
                    with directory_at(name, root_fd) as run_fd:
                        inspect_scratch(run_fd, row, dispatch_reason)
                except FileNotFoundError:
                    if not row["files"] and not (root / name / "scratch").exists():
                        continue
                    row["reason"] = "scratch-changed"
                    report["errors"].append(f"scratch-changed: {name}")
                except (OSError, Unverified) as exc:
                    row["reason"] = "unsafe-or-unreadable-scratch" if isinstance(exc, OSError) else str(exc)
                    report["errors"].append(f"scratch-incomplete: {name}: {exc}")
                if "sha256" not in row:
                    row["sha256"] = sha256(hash_record((row, None))).hexdigest()
                report["items"].append(row)

            if approved is not None:
                state_id, root_id = dir_identity(os.fstat(state_fd)), dir_identity(os.fstat(root_fd))

                def check_root():
                    if dir_identity(root.parent.lstat()) != state_id or dir_identity(root.lstat()) != root_id:
                        raise Unverified("scratch-directory-changed")

                apply_scratch(local, cutoff, root, root_fd, approved, report, check_root)
    except FileNotFoundError as exc:
        if approved is not None:
            raise Unverified(f"scratch-approval-path-not-reported-or-changed: {exc}") from exc


def worktree_inventory(local):
    result = local.orca("worktree", "ps", "--limit", "10000")
    rows = result.get("worktrees")
    hosts = object_field(result, "hostScope", "hostIds")
    if (not isinstance(rows, list) or result.get("truncated") is not False
            or result.get("totalCount") != len(rows)
            or not isinstance(hosts, list) or "local" not in hosts
            or any(not isinstance(r, dict) or not isinstance(r.get("hostId"), str) for r in rows)):
        raise Unverified("Orca worktree inventory incomplete")
    by_path = defaultdict(list)
    for row in rows:
        if row["hostId"] != "local":
            continue
        path = row.get("path")
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise Unverified("Orca worktree path unverified")
        by_path[Path(path).resolve()].append(row)
    return by_path


def physical_directory(path):
    return path.resolve() == path and stat.S_ISDIR(path.lstat().st_mode)


def worktree_paths(root, inventory):
    try:
        repos = list(root.iterdir())
    except FileNotFoundError:
        return []
    paths = {path for path in inventory if path != root and path.is_relative_to(root) and path.is_dir()}
    for repo in repos:
        if physical_directory(repo):
            paths.update(path for path in repo.iterdir() if physical_directory(path))
    return sorted(paths)


def disk_bytes(local, path):
    try:
        return int(local.run("du", "-skx", str(path), timeout=300).split(maxsplit=1)[0]) * 1024
    except (Unverified, IndexError, ValueError):
        return None


def status_paths(raw):
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        raise Unverified("incomplete Git status")
    result = []
    fields = iter(raw[:-1].split(b"\0"))
    for field in fields:
        if len(field) < 4 or field[2:3] != b" ":
            raise Unverified("invalid Git status")
        if b"U" in field[:2] or field[:2] in (b"AA", b"DD"):
            raise Unverified("unmerged Git changes")
        result.append(field[3:])
        if b"R" in field[:2] or b"C" in field[:2]:
            source = next(fields, None)
            if not source:
                raise Unverified("incomplete Git rename or copy")
            result.append(source)
    return result


def artifact(path):
    return path in (b".conductor", b".DS_Store") or path.startswith(ARTIFACT_DIRS)


def git_state(local, path):
    # A standalone checkout, a symlink, or a .git file pointing at someone else's index is not a deletion candidate.
    if (not stat.S_ISREG((path / ".git").lstat().st_mode) or
            Path(os.fsdecode(local.git("rev-parse", "--show-toplevel", cwd=path).removesuffix(b"\n"))).resolve() != path):
        raise Unverified("not a linked Git worktree")
    common_dir = Path(os.fsdecode(local.git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=path)
                                  .removesuffix(b"\n"))).resolve()
    branch = local.git("symbolic-ref", "HEAD", cwd=path).removesuffix(b"\n")
    sha = local.git("rev-parse", "--verify", "HEAD^{commit}", cwd=path).strip()
    registered = local.git("worktree", "list", "--porcelain", "-z", cwd=path).split(b"\0\0")
    entry = next((e.split(b"\0") for e in registered if e.startswith(b"worktree " + os.fsencode(path) + b"\0")), ())
    if (not branch.startswith(b"refs/heads/") or b"branch " + branch not in entry or b"HEAD " + sha not in entry
            or any(line == b"locked" or line.startswith(b"locked ") for line in entry)
            or common_dir.is_relative_to(path)):
        raise Unverified("Git worktree registration or branch unverified")
    if branch in (b"refs/heads/main", b"refs/heads/master"):
        return "main", None
    flags = local.git("ls-files", "-v", "-z", cwd=path)
    if re.search(rb"(?:^|\0)[a-zS] ", flags):
        raise Unverified("Git has assume-unchanged or skip-worktree files")
    changes = status_paths(local.git("status", "--porcelain=v1", "-z", "--untracked-files=all",
                                     "--ignored=matching", "--ignore-submodules=none", cwd=path))
    if changes:
        category = "tool-artifacts-only" if all(map(artifact, changes)) else "real-changes"
    else:
        unpushed = local.git("rev-list", "--count", "HEAD", "--not", "--remotes", cwd=path).strip()
        if not unpushed.isdigit():
            raise Unverified("Git remote-tracking reachability unknown")
        category = "clean-unpushed" if int(unpushed) else "clean-pushed"
    return category, (branch, sha, common_dir)


def settled_agent(agent):
    """An agent session counts as idle only in the terminal 'done' state, with its main agent and children too."""
    if not isinstance(agent, dict) or agent.get("state") != "done":
        return False
    main, children = agent.get("mainAgent"), agent.get("children", [])
    return ((main is None or isinstance(main, dict) and main.get("state") == "done")
            and isinstance(children, list) and all(map(settled_agent, children)))


def classify(local, path, inventory, refs, cutoff, root=None):
    """Return (public decision, identity evidence private to this run)."""
    rows = inventory.get(path, [])
    worktree = rows[0] if len(rows) == 1 else {}
    doc = {"bot": worktree.get("bot"), "worktree_id": worktree.get("worktreeId")}
    unresolved = refs.unresolved_for(path.relative_to(root).parts) if root and path.is_relative_to(root) else ()
    if unresolved:
        # The variable's value is unknown to this run, so the reference may be live: never eligible.
        doc.update(unresolved_by=nsmallest(3, unresolved), unresolved_by_count=len(unresolved))
    protections = refs.matches(path)
    if protections:
        return dict(doc, **{"class": "protected", "reason": "referenced",
                            "protected_by": nsmallest(3, protections), "protected_by_count": len(protections)}), None
    if unresolved:
        return dict(doc, **{"class": "protected", "reason": "unresolved-reference"}), None
    wt_id = doc["worktree_id"]
    reason = None
    if (worktree.get("workspaceKind") != "git" or not isinstance(wt_id, str) or
            wt_id != f"{worktree.get('repoId')}::{worktree.get('path')}" or
            not isinstance(worktree.get("repoId"), str) or not worktree["repoId"] or
            sum(r.get("worktreeId") == wt_id for group in inventory.values() for r in group) != 1):
        category, reason = "not-in-Orca", "no-unique-local-git-workspace"
    elif (worktree.get("isPinned") is not False or worktree.get("isMainWorktree") is not False
          or worktree.get("defaultBranch") is True):
        category = reason = "pinned-or-main"
    elif (worktree.get("status") != "inactive" or worktree.get("isActive") is not False
          or not isinstance(worktree.get("agents"), list) or not all(map(settled_agent, worktree["agents"]))
          or worktree.get("terminalVerdict") != "none"
          or type(worktree.get("liveTerminalCount")) is not int or worktree["liveTerminalCount"] != 0
          or type(worktree.get("unverifiableTerminalCount")) is not int or worktree["unverifiableTerminalCount"] != 0):
        category, reason = "active", "open-agent-terminal-or-unknown"
    elif (type(worktree.get("lastActivityAt")) is not int or worktree["lastActivityAt"] <= 0
          or any(type(worktree.get(field)) is int and worktree[field] > cutoff for field in
                 ("lastActivityAt", "lastOutputAt", "createdAt"))):
        category, reason = "recent", "recent-or-unverified-activity"
    elif refs.errors:
        category, reason = "protected", "protection-sources-unverified"
    elif any(other != path and other.is_relative_to(path) for other in inventory):
        category, reason = "protected", "contains-another-Orca-workspace"
    else:
        try:
            if not physical_directory(path):
                raise Unverified("worktree path changed or is a symlink")
            info = path.lstat()
            category, git = git_state(local, path)
            if category in REMOVABLE:
                return dict(doc, **{"class": category, "reason": "eligible"}), (
                    wt_id, worktree.get("worktreeInstanceId"), info.st_dev, info.st_ino, *git)
            if category == "main":
                category = "pinned-or-main"
        except (OSError, Unverified) as exc:
            category, reason = "real-changes", f"git-or-path-unverified: {exc}"
    return dict(doc, **{"class": category, "reason": reason or category}), None


def worktrees(local, args, report):
    root = local.home / "orca" / "workspaces"
    if root.resolve() != root:
        raise Unverified("workspace root is a symlink")
    cutoff = (time.time() - 2 * DAY) * 1000
    try:
        inventory = worktree_inventory(local)
    except Unverified as exc:
        inventory = {}
        report["errors"].append(str(exc))
    refs = protection_sources(local, inventory)
    report["errors"].extend(refs.errors)
    report["errors"].extend(sorted(refs.unresolved))
    halted = bool(refs.unresolved)
    for path in worktree_paths(root, inventory):
        row = {"path": str(path), "size_bytes": disk_bytes(local, path), "removed": False}
        decision, identity = classify(local, path, inventory, refs, cutoff, root)
        row.update(decision)
        report["items"].append(row)
        if not args.apply or identity is None:
            continue
        if halted:
            row["reason"] = "apply-halted"
            continue
        try:
            fresh = worktree_inventory(local)
            current_refs = protection_sources(local, fresh)
            report["errors"].extend(e for e in current_refs.errors if e not in report["errors"])
            if current_refs.unresolved:
                report["errors"].extend(e for e in sorted(current_refs.unresolved) if e not in report["errors"])
                halted = True
            decision, now = classify(local, path, fresh, current_refs, cutoff, root)
            if now is None:
                row.update(decision)
                continue
            if halted:
                row["reason"] = "apply-halted"
                continue
            if now != identity or decision["class"] != row["class"]:
                row.update(decision, reason="changed-since-inventory")
                continue
            wt_id, _, _, _, branch, sha, common_dir = identity
            flags = ("--force",) if decision["class"] == "tool-artifacts-only" else ()
            local.orca("worktree", "rm", "--worktree", "id:" + wt_id, *flags, timeout=300)
            if os.path.lexists(path):
                raise Unverified("Orca did not remove the checkout")
            row["removed"] = True
            row["reason"] = "removed"
            kept = local.git(f"--git-dir={common_dir}", "show-ref", "--verify", "--hash", os.fsdecode(branch),
                             cwd=local.home).strip()
            if kept != sha:
                raise Unverified("local branch no longer points to the original commit")
        except (OSError, Unverified) as exc:
            row["reason"] = "apply-unconfirmed"
            report["errors"].append(f"{path}: {exc}")
            halted = True


@contextmanager
def apply_lock(home):
    state = home / ".conductor"
    state.mkdir(mode=0o700, exist_ok=True)
    with directory_at(state) as parent:
        fd = os.open("disk-gc.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
        with os.fdopen(fd, "rb+") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Unverified("apply lock is not a regular file")
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = Path(common.ledger_path())
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise Unverified("ledger is not a regular file")
            finally:
                os.close(fd)
            yield path


def summarize(report):
    rows = report["items"]
    eligible = [r for r in rows if r["reason"] == "eligible"]
    removed = [r for r in rows if r["removed"]]
    skipped, skipped_bytes = Counter(), Counter()
    for row in rows:
        if not row["removed"] and row["reason"] != "eligible":
            reason = row["reason"].split(":", 1)[0]
            skipped[reason] += 1
            skipped_bytes[reason] += row["size_bytes"] or 0
    return {"items": len(rows), "eligible": len(eligible), "removed": len(removed),
            "unresolved_references": sum(1 for r in rows if r.get("unresolved_by_count")),
            "files": sum(r.get("files", 0) for r in eligible),
            "eligible_bytes": sum(r["size_bytes"] or 0 for r in eligible),
            "removed_files": sum(r.get("removed_files", 0) for r in removed),
            "removed_bytes": sum(r.get("removed_bytes", r["size_bytes"]) or 0 for r in removed),
            "skipped_by_reason": dict(skipped), "skipped_bytes_by_reason": dict(skipped_bytes)}


def scan(local, args, report):
    try:
        (scratch if args.mode == "scratch" else worktrees)(local, args, report)
    except (OSError, Unverified, ValueError, RuntimeError) as exc:
        report["errors"].append(str(exc))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("scratch", "worktrees"):
        cmd = modes.add_parser(mode)
        cmd.add_argument("--apply", action="store_true",
                         help=("remove only approved scratch for Done items; requires --approve-file" if mode == "scratch"
                               else "actually remove data; owner approval required"))
        if mode == "scratch":
            cmd.epilog = ("Save the report from stdout as JSON, then copy path and sha256 from its approved eligible rows "
                          "into the TSV. Do not type them by hand. A stale or invalid entry rejects the whole list.")
            cmd.add_argument("--days", type=int, default=2, help="minimum days since dispatch completion (default: 2)")
            cmd.add_argument("--approve-file", type=Path, metavar="TSV",
                             help="owner-approved path<TAB>sha256 per line, copied from a saved scratch JSON report")
    args = parser.parse_args(argv)
    if args.mode == "scratch":
        if not 1 <= args.days <= 36500:
            parser.error("--days must be between 1 and 36500")
        if args.approve_file is not None and not args.apply:
            parser.error("--approve-file requires --apply")
    local = Local(Path.home().resolve())
    report = {"mode": args.mode, "apply": args.apply, "items": [], "errors": []}
    if args.apply:
        run_id = str(uuid.uuid4())
        try:
            with apply_lock(local.home) as path:
                scan(local, args, report)
                ledger.append_record({"run_id": run_id, "event_type": "update", "maintenance_event": "disk_gc",
                                      "ts": datetime.now(timezone.utc).isoformat(), "company": "local", "item": 273,
                                      "dispatch": None, "role": "maintenance", "model_requested": "none",
                                      "model_actual": "none", "provider": "local", "attempt": 1,
                                      "outcome": "failed" if report["errors"] else "accepted",
                                      "mode": args.mode, "disk_gc": summarize(report), "errors": report["errors"]},
                                     path=path, require_provenance=False)
            report["ledger_run_id"] = run_id
        except (OSError, Unverified, ledger.LedgerError, ValueError) as exc:
            report["errors"].append(f"apply/ledger: {exc}")
    else:
        scan(local, args, report)
    summary = report["summary"] = summarize(report)
    print(json.dumps(report, ensure_ascii=True))
    skipped = ", ".join(f"{reason}={count} ({summary['skipped_bytes_by_reason'][reason] / 1e9:.3f} GB)"
                        for reason, count in sorted(summary["skipped_by_reason"].items()))
    print(f"{args.mode}: {summary['items']} mục; đủ điều kiện {summary['eligible']} "
          f"({summary['eligible_bytes'] / 1e9:.3f} GB); đã dọn {summary['removed']} "
          f"({summary['removed_bytes'] / 1e9:.3f} GB); tệp {summary['files']}; "
          f"bỏ qua: {skipped or 'không'}; tham chiếu qua biến chưa giải: {summary['unresolved_references']}; "
          f"lỗi: {len(report['errors'])}.", file=sys.stderr)
    return 1 if report["errors"] else 0
