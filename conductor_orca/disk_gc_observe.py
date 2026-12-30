"""Read-only worker, open-item, and process observations for disk-gc sweep."""
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time
from unicodedata import normalize
from urllib.parse import unquote

from .disk_gc import item_number, object_field
from .disk_gc_references import CASEFOLD, HOME_PREFIX, PATHS, References, Unverified
from .dispatch import SETTLED_WORKER, TERMINAL_DISPATCH


def dispatched_time(value):
    if not isinstance(value, str):
        raise Unverified("invalid Orca/report timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.astimezone(timezone.utc) if result.tzinfo else result.replace(tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class Worker:
    roots: frozenset
    active: bool
    checkpoint: str | None


def workspace_path(value):
    if not isinstance(value, str):
        return None
    path = Path(value.partition("::")[2] if "::" in value else value)
    return References.key(path) if path.is_absolute() else None

class InventoryDrift(Unverified):
    pass

def worker_inventory(local, previous=None):
    for attempt in range(3 + (previous is not None)):
        try:
            rows = worker_pages(local, previous if not attempt else None)
            return Workers(rows, previous.full_at if previous is not None and not attempt else time.monotonic())
        except InventoryDrift:
            if attempt == 2 + (previous is not None):
                raise

def worker_pages(local, previous):
    known = previous.rows if previous is not None else {}
    rows, cursors = {}, set()
    cursor = total = None
    while True:
        response = local.orca("orchestration", "worker-list", "--limit", "100", "--full",
                              *(("--cursor", cursor) if cursor else ()), timeout=15)
        count = object_field(response, "page", "total")
        batch = response.get("workers")
        if (object_field(response, "scope", "source") != "all" or not isinstance(batch, list) or len(batch) > 100
                or type(count) is not int or count < 0):
            raise Unverified("Orca worker inventory scope or total is unverified")
        if total not in (None, count):
            raise InventoryDrift("Orca worker total changed during pagination")
        total = count
        for row in batch:
            ident = object_field(row, "dispatchId")
            status, state = object_field(row, "dispatchStatus"), object_field(row, "workerState")
            if not all(isinstance(v, str) and v for v in (ident, status, state)):
                raise Unverified("Orca worker entry invalid")
            if ident in rows:
                raise InventoryDrift("Orca worker entry duplicated")
            roots = frozenset(path for value in (row.get("worktreeId"), object_field(row, "resource", "worktreeId"),
                                                object_field(row, "projection", "workspace", "id"))
                              if (path := workspace_path(value)) is not None)
            checkpoint = row.get("checkpointId") or row.get("checkpoint_id") or object_field(row, "dispatch", "checkpointId")
            rows[ident] = Worker(roots, status not in TERMINAL_DISPATCH or state not in SETTLED_WORKER,
                                 checkpoint.lower() if isinstance(checkpoint, str) else None)
        cursor = object_field(response, "page", "nextCursor")
        more = object_field(response, "page", "hasMore")
        if cursor and (not isinstance(cursor, str) or cursor in cursors or not batch or len(rows) >= total or more is False):
            raise InventoryDrift("invalid Orca worker page cursor")
        if not cursor or (known and not rows.keys().isdisjoint(known)):
            if len(known) + sum(k not in known for k in rows) != total or not cursor and more is True:
                raise InventoryDrift("Orca worker inventory incomplete")
            return known | rows if known else rows
        cursors.add(cursor)

class Workers:
    def __init__(self, rows, full_at):
        self.rows, self.full_at = rows, full_at
        active = [w for w in rows.values() if w.active]
        self.active_roots = {root for w in active for root in w.roots}
        self.active_checkpoints = {w.checkpoint for w in active if w.checkpoint}
        self.unbound = any(not w.roots and not w.checkpoint for w in active)

    def busy(self, path, entry):
        if self.unbound or not self.active_checkpoints.isdisjoint(entry.checkpoints):
            return True
        key = References.key(path)
        roots = entry.workspaces | {key, *key.parents}
        for ident in entry.dispatches:
            w = self.rows.get(ident)
            if w is None or w.active or not (w.roots or entry.workspaces):
                return True
            roots.update(w.roots)
        return not roots.isdisjoint(self.active_roots) or any(p.is_relative_to(key) for p in self.active_roots)


class Paths:
    def __init__(self, paths, args=(), inodes=()):
        self.paths = sorted(paths)
        self.args = args
        self.inodes = inodes

    def touches(self, path):
        key = str(References.key(path))
        prefix = key + "/"
        at = bisect_left(self.paths, key)
        if at < len(self.paths) and self.paths[at] == key:
            return True
        at = bisect_left(self.paths, prefix, at)
        return (at < len(self.paths) and self.paths[at].startswith(prefix)
                or any(text.startswith(key) and (len(text) == len(key) or text[len(key)] in "/ \t\"'`,;:)}]")
                       for text in self.args))


def process_snapshot(local, state):
    utf8 = copy(local)
    utf8.env = local.env | {"LC_ALL": "en_US.UTF-8"}
    opened = utf8.run("lsof", "-nP", "-p", f"^{os.getpid()}", "-F0fniD", timeout=30, reject_stderr=True)
    commands = local.run("ps", "-ww", "-axo", "command=", timeout=10)
    if not opened.startswith(b"p") or not commands.strip():
        raise Unverified("empty process inventory")
    key = str(References.key(state))
    prefix, paths, inodes, ino, dev = key + "/", set(), set(), None, None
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
            names = (value, value.replace("^J", "\n").replace("^I", "\t")) if "^" in value else (value,)
            for name in names:
                if (text := normalize("NFD", name).casefold() if CASEFOLD else name).startswith(prefix) or text == key:
                    paths.add(text)
            if dev is not None and ino is not None:
                inodes.add((dev, ino))
    starts = re.compile(re.escape(key) + r"(?=/|$)")
    args = [text[m.start():] for line in os.fsdecode(commands).splitlines()
            for text in (str(References.key(Path(line.replace("\\ ", " ")))),) for m in starts.finditer(text)]
    return Paths(paths, args, inodes)


def collect_references(data, state, paths):
    if isinstance(data, (dict, list)):
        for value in data.values() if isinstance(data, dict) else data:
            collect_references(value, state, paths)
    elif isinstance(data, str):
        text = unquote(data).replace("file://localhost/", "/").replace("file:///", "/")
        text = re.sub(r"(?<!\w)_+(?=(?:~|\$\{?HOME\}?)?/)", " ", text)
        key = References.key(state)
        roots = {key, *(key / n for n in ("scratch", "checkpoints", "claude-dispatch"))}
        for raw in (m["path"] or m[0] for m in PATHS.finditer(text)):
            raw = raw[:-2] if raw.endswith("**") and "**" + raw in text else raw
            raw = HOME_PREFIX.sub(lambda _: str(state.parent), raw.replace("\\ ", " ")).rstrip(".!?")
            literal, star, _ = raw.partition("*")
            for value in References.bounded(literal.rstrip("_"), 1):
                path = References.key(Path(os.path.normpath(value)))
                if path.is_relative_to(key) and path not in roots:
                    wild = bool(star) and value == literal
                    paths.add((str(path) + ("/" if wild and value.endswith("/") else ""), wild))

def mentions(refs, key):
    unit = str(key)
    return any((wild and unit.startswith(value)) or unit == value or unit.startswith(value + "/")
               or value.startswith(unit + "/") for value, wild in refs)

CLOSED = ("done", "canceled", "cancelled")

def item_page(local, number, *args):
    return local.orca("bot", "item", str(number), *args, action="show", timeout=10)

def item_is_closed(local, number):
    item = item_page(local, number).get("item")
    return item_number(object_field(item, "number")) == number and item.get("status") in CLOSED

def open_item_paths(local, state):
    paths, opened = set(), set()
    rows = local.orca("bot", "list", timeout=10).get("bots")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise Unverified("local bot list unavailable")
    bots = [row.get("id") for row in rows if row.get("server") is None]
    if not bots or any(not isinstance(bot, str) or not bot for bot in bots):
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
                if not (num := item_number(object_field(item, "number"))) or not isinstance(item.get("status"), str):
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
            response = item_page(local, num, *(("--after", after) if after else ()))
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
