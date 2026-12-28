"""Read-only worker, open-item, and process observations for disk-gc sweep."""
from bisect import bisect_left
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import re
from urllib.parse import unquote

from .disk_gc import item_number, object_field
from .disk_gc_references import PATHS, References, Unverified
from .dispatch import SETTLED_WORKER, TERMINAL_DISPATCH


def dispatched_time(value):
    if not isinstance(value, str):
        raise Unverified("invalid Orca/report timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.astimezone(timezone.utc) if result.tzinfo else result.replace(tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class Worker:
    ident: str
    roots: frozenset
    status: str
    state: str
    dispatched: datetime | None

    @property
    def active(self):
        return self.status not in TERMINAL_DISPATCH or self.state not in SETTLED_WORKER


def workspace_path(value):
    if not isinstance(value, str):
        return None
    path = Path(value.partition("::")[2] if "::" in value else value)
    return References.key(path) if path.is_absolute() else None


def worker_inventory(local):
    rows, cursors = {}, set()
    cursor = total = None
    while True:
        response = local.orca("orchestration", "worker-list", "--limit", "100", "--full",
                              *(("--cursor", cursor) if cursor else ()), timeout=15)
        count = object_field(response, "page", "total")
        batch = response.get("workers")
        if (object_field(response, "scope", "source") != "all" or not isinstance(batch, list) or len(batch) > 100
                or type(count) is not int or count < 0 or total not in (None, count)):
            raise Unverified("Orca worker inventory scope or total is unverified")
        total = count
        for row in batch:
            ident = object_field(row, "dispatchId")
            status, state = object_field(row, "dispatchStatus"), object_field(row, "workerState")
            if not all(isinstance(v, str) and v for v in (ident, status, state)) or ident in rows:
                raise Unverified("Orca worker entry invalid or duplicated")
            roots = frozenset(path for value in (row.get("worktreeId"), object_field(row, "resource", "worktreeId"),
                                                object_field(row, "projection", "workspace", "id"))
                              if (path := workspace_path(value)) is not None)
            stamp = row.get("dispatchedAt") or object_field(row, "dispatch", "dispatchedAt")
            rows[ident] = Worker(ident, roots, status, state, dispatched_time(stamp) if stamp else None)
        cursor = object_field(response, "page", "nextCursor")
        more = object_field(response, "page", "hasMore")
        if not cursor:
            if len(rows) != total or more is True:
                raise Unverified("Orca worker inventory incomplete")
            return Workers(rows)
        if not isinstance(cursor, str) or cursor in cursors or not batch or len(rows) >= total or more is False:
            raise Unverified("invalid Orca worker page cursor")
        cursors.add(cursor)


class Workers:
    def __init__(self, rows):
        self.rows = rows
        self.by_root = defaultdict(set)
        for row in rows.values():
            for path in row.roots:
                self.by_root[path].add(row)
        self.unbound = any(w.active and not w.roots for w in rows.values())

    def signature(self, path, entry):
        workspaces = set(entry.workspaces)
        missing = False
        for ident in entry.dispatches:
            row = self.rows.get(ident)
            if not row or (not row.roots and not workspaces):
                missing = True
            if row:
                workspaces.update(row.roots)
        key = References.key(path)
        workspaces.update(p for p in (key, *key.parents) if p in self.by_root)
        candidates = frozenset(w for root in workspaces for w in self.by_root.get(root, ()))
        return self.unbound or missing or any(w.active for w in candidates), candidates, frozenset(workspaces)


class Paths:
    def __init__(self, paths, args=(), inodes=()):
        self.paths = sorted(str(References.key(path)) for path in paths)
        self.args = args
        self.inodes = inodes

    def touches(self, path):
        key = str(References.key(path))
        prefix = key + "/"
        at = bisect_left(self.paths, key)
        if at < len(self.paths) and self.paths[at] == key:
            return True
        at = bisect_left(self.paths, prefix, at)
        if at < len(self.paths) and self.paths[at].startswith(prefix):
            return True
        return any(text.startswith(key) and (len(text) == len(key) or text[len(key)] in "/ \t\"'`,;:)}]")
                   for text in self.args)


def process_snapshot(local, state):
    opened = local.run("lsof", "-nP", "-F0fniD", timeout=30, reject_stderr=True)
    commands = local.run("ps", "-ww", "-axo", "command=", timeout=10)
    if not opened.startswith(b"p") or not commands.strip():
        raise Unverified("empty process inventory")
    state_key = References.key(state)
    paths, inodes = set(), set()
    ino = dev = None
    for field in opened.split(b"\0"):
        field = field.removeprefix(b"\n")
        if field.startswith(b"f"):
            ino = dev = None
        elif field.startswith(b"D0x"):
            dev = int(field[1:], 16)
        elif field.startswith(b"i") and field[1:].isdigit():
            ino = int(field[1:])
        elif field.startswith(b"n/"):
            value = os.fsdecode(field[1:]).removesuffix(" (deleted)")
            # lsof renders newline and tab as ^J/^I; include literal and decoded names.
            for name in (value, value.replace("^J", "\n").replace("^I", "\t")):
                path = Path(name)
                if References.key(path).is_relative_to(state_key):
                    paths.add(path)
            if dev is not None and ino is not None:
                inodes.add((dev, ino))
    starts = re.compile(re.escape(str(state_key)) + r"(?=/|$)")
    args = [text[m.start():] for line in os.fsdecode(commands).splitlines()
            for text in (str(References.key(Path(line.replace("\\ ", " ")))),) for m in starts.finditer(text)]
    return Paths(paths, args, inodes)


def collect_references(data, state, paths):
    if isinstance(data, (dict, list)):
        for value in data.values() if isinstance(data, dict) else data:
            collect_references(value, state, paths)
    elif isinstance(data, str):
        text = unquote(data).replace("file://localhost/", "/").replace("file:///", "/")
        for raw in (text, *((m["path"] or m[0].rstrip(".!?")) for m in PATHS.finditer(text))):
            raw = raw.replace("\\ ", " ")
            if raw.startswith(("~/", "$HOME/", "${HOME}/")):
                raw = str(state.parent) + raw[raw.index("/"):]
            path = References.key(Path(os.path.normpath(raw)))
            if path.is_relative_to(References.key(state)):
                paths.add(path)


CLOSED = ("done", "canceled", "cancelled")


def open_item_paths(local, state):
    paths, opened = set(), set()
    rows = local.orca("bot", "list", timeout=10).get("bots")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise Unverified("local bot list unavailable")
    bots = [row.get("id") for row in rows if row.get("server") is None]
    if any(not isinstance(bot, str) or not bot for bot in bots):
        raise Unverified("invalid local bot ID")
    for bot in bots:
        cursor, seen = None, set()
        while True:
            response = local.orca("bot", "item", "--bot", bot, "--limit", "100",
                                  *(("--cursor", cursor) if cursor else ()), action="list", timeout=10)
            items = response.get("items")
            if not isinstance(items, list):
                raise Unverified("open item list unavailable")
            for item in items:
                if not (num := item_number(object_field(item, "number"))):
                    raise Unverified("invalid open item")
                if item.get("status") not in CLOSED:
                    opened.add(num)
                    collect_references(item, state, paths)
            cursor = response.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in seen or not items:
                raise Unverified("open item list cursor invalid")
            seen.add(cursor)

    def activity(num):
        found, seen, after = set(), set(), None
        while True:
            response = local.orca("bot", "item", str(num), *(("--after", after) if after else ()),
                                  action="show", timeout=10)
            item, events = response.get("item"), response.get("events")
            if item_number(object_field(item, "number")) != num or not isinstance(events, list):
                raise Unverified("open item activity unavailable")
            if item.get("status") in CLOSED:
                return found
            collect_references(item, state, found)
            collect_references(events, state, found)
            after = response.get("nextCursor")
            if not after:
                return found
            if not isinstance(after, str) or after in seen or not events:
                raise Unverified("open item activity cursor invalid")
            seen.add(after)

    if opened:
        with ThreadPoolExecutor(max_workers=4) as readers:
            for found in readers.map(activity, sorted(opened)):
                paths.update(found)
    return paths
