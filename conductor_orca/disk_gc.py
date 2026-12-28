"""Report and, only on request, reclaim local Conductor storage and Orca worktrees."""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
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

DAY = 86400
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

    def run(self, *argv, cwd=None, timeout=60, input_data=None, reject_stderr=False):
        stdin = {"stdin": subprocess.DEVNULL} if input_data is None else {"input": input_data}
        try:
            result = subprocess.run(argv, cwd=self.home if cwd is None else cwd, env=self.env,
                                    **stdin, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Unverified(f"{Path(argv[0]).name}: {type(exc).__name__}") from exc
        if result.returncode:
            raise Unverified(f"{Path(argv[0]).name}: exit {result.returncode}")
        if reject_stderr and result.stderr:
            raise Unverified(f"{Path(argv[0]).name}: diagnostic on stderr")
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
    """Join ledger rows by checkpoint, hook, run and dispatch ID, including non-hook launches."""
    rows, keys = [], []
    by_key = defaultdict(list)
    launches = set()
    first = {}
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), encoding="utf-8") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise Unverified("ledger is not a regular file")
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
            launch = event in ("dispatch", "handoff")
            stamp = ledger_time(row.get("ts"))
            if launch:
                launches.update(value for key in ("hook_context_id", "checkpoint_id")
                                if isinstance(value := row.get(key), str) and value)
                checkpoint = row.get("checkpoint_id")
                if isinstance(checkpoint, str) and checkpoint:
                    company = row.get("company")
                    company = company.casefold() if isinstance(company, str) else None
                    previous = first.get(checkpoint)
                    verified = event == "dispatch" and row.get("attempt", 1) == 1
                    if previous is None or stamp is None or (previous[0] is not None and stamp < previous[0]):
                        first[checkpoint] = (stamp, company if verified else None)
                    elif stamp == previous[0] and (not verified or company != previous[1]):
                        first[checkpoint] = (stamp, None)
            rows.append((item_number(row.get("item")), row.get("bot"), row.get("company"),
                         stamp, row.get("dispatch") if launch else None, launch, row.get("worktree_path")))

    index, components = {}, {}
    for context in by_key if contexts is None else contexts:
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
            items, dispatches, companies, worktrees = set(), set(), set(), set()
            bot = company = last = None
            for i in order:
                item, row_bot, row_company, when, dispatch, launch_event, worktree = rows[i]
                if item is not None:
                    items.add(item)
                if launch_event:
                    dispatches.add(dispatch if isinstance(dispatch, str) else "")
                    if isinstance(worktree, str) and Path(worktree).is_absolute():
                        worktrees.add(worktree)
                bot = bot or (row_bot if isinstance(row_bot, str) else None)
                company = company or (row_company if isinstance(row_company, str) else None)
                if isinstance(row_company, str):
                    companies.add(row_company.casefold())
                last = last or when
            info = {"item": next(iter(items)) if len(items) == 1 else None, "bot": bot, "company": company,
                    "last_activity_at": last.isoformat() if last else None, "items": frozenset(items),
                    "companies": frozenset(companies), "worktrees": frozenset(worktrees)}
            component = (info, sorted(dispatches))
            for key in seen_keys:
                components[key] = component
        info, dispatches = components[context]
        index[context] = (info, dispatches if context in launches else [])
        if context in first:
            # The shared component tracks all handoffs; expiration belongs to this checkpoint alone.
            index[context] = (info | {"first_launch": first[context]}, index[context][1])
    return index


@contextmanager
def directory_at(name, parent=None):
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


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
def disk_lock(state, apply):
    if apply:
        state.mkdir(mode=0o700, exist_ok=True)
    with directory_at(state) as parent:
        flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDWR | os.O_CREAT if apply else os.O_RDONLY)
        try:
            fd = os.open("disk-gc.lock", flags, 0o600, dir_fd=parent)
        except FileNotFoundError:
            if apply:
                raise
            yield
            return
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Unverified("disk-gc.lock is not a regular file")
            fcntl.flock(handle, (fcntl.LOCK_EX if apply else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            yield


@contextmanager
def apply_lock(home):
    with disk_lock(home / ".conductor", True):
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
        worktrees(local, args, report)
    except (OSError, Unverified, ValueError, RuntimeError) as exc:
        report["errors"].append(str(exc))


def atomic_report(destination, data):
    fd, name = common.exclusive_temp(destination.parent, '.storage-report-')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(data, handle, separators=(',', ':'))
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, destination)
        with directory_at(destination.parent) as parent:
            os.fsync(parent)
    finally:
        Path(name).unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    cmd = modes.add_parser("worktrees")
    cmd.add_argument("--apply", action="store_true", help="actually remove data; owner approval required")
    cmd = modes.add_parser("sweep", help="report storage quiet for at least seven days")
    cmd.add_argument("--apply", action="store_true", help="remove eligible data; owner approval required")
    cmd.add_argument("--retention", type=Path, help="dry-run override for config/retention.json")
    cmd.add_argument("--report", type=Path, help="write a dry-run report to this path instead")
    cmd.add_argument("--metadata-only", action="store_true", help="dry run without reading Git metadata")
    cmd.add_argument("--approve-file", type=Path, help="TSV: unit path, fingerprint, optional drop-git")
    cmd.add_argument("--approved-ref", help="owner approval reference for --approve-file")
    args = parser.parse_args(argv)
    local = Local(Path.home().resolve())
    if args.mode == "sweep":
        from .disk_gc_sweep import sweep
        if args.apply and (args.report is not None or args.retention is not None or args.metadata_only):
            parser.error("--retention, --report and --metadata-only are dry-run only")
        if bool(args.approve_file) != bool(args.approved_ref and args.approved_ref.strip()):
            parser.error("--approve-file and --approved-ref must be supplied together")
        return sweep(local, args)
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
