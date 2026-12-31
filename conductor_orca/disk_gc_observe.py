"""Read-only worker, open-item, and process observations for disk-gc sweep."""
from bisect import bisect_left
from collections import defaultdict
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
    terminal: str | None
    transferred: bool
    company: str | None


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
            return Workers(rows, previous.full_at if previous is not None and not attempt else time.monotonic(), local)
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
            terminal = row.get("agentTerminalHandle")
            rows[ident] = Worker(roots, status not in TERMINAL_DISPATCH or state not in SETTLED_WORKER,
                                 checkpoint.lower() if isinstance(checkpoint, str) else None,
                                 terminal if isinstance(terminal, str) and terminal else None,
                                 any(object_field(row, *keys) == 'transferred' for keys in (
                                     ('projection', 'resource', 'state'), ('resource', 'state'))),
                                 ownership_company(row))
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
    def __init__(self, rows, full_at, local):
        self.rows, self.full_at, self.local = rows, full_at, local
        self.handoffs = {}
        active = [w for w in rows.values() if w.active]
        self.active_roots = {root for w in active for root in w.roots}
        self.active_checkpoints = {w.checkpoint for w in active if w.checkpoint}
        self.unbound = any(not w.roots and not w.checkpoint for w in active)
        self.terminals, self.worktrees = defaultdict(set), defaultdict(set)
        for ident, worker in rows.items():
            if worker.terminal:
                self.terminals[worker.terminal].add(ident)
            for root in worker.roots:
                self.worktrees[root].add(ident)

    def handed_on_to(self, ident):
        if ident not in self.handoffs:
            try:
                result = self.local.orca('orchestration', 'worker-show', '--dispatch', ident, '--full', timeout=10)
                successor = result.get('handedOnTo')
                if (object_field(result, 'worker', 'dispatchId') != ident
                        or not isinstance(successor, str) or not successor):
                    successor = None
            except Unverified:
                successor = None
            self.handoffs[ident] = successor
        return self.handoffs[ident]

    def followups(self, dispatches, linked):
        pending, related, unknown = list(dispatches), set(), False
        while pending:
            ident = pending.pop()
            chain = set()
            while ident not in related:
                related.add(ident)
                chain.add(ident)
                worker = self.rows.get(ident)
                if not worker:
                    unknown = True
                    break
                if worker.terminal:
                    pending.extend(self.terminals[worker.terminal] - related)
                for root in worker.roots:
                    pending.extend(peer for peer in self.worktrees[root].intersection(linked) - related
                                   if not worker.terminal or not self.rows[peer].terminal)
                if not worker.transferred:
                    break
                ident = self.handed_on_to(ident)
                if not ident or ident in chain:
                    unknown = True
                    break
        return related, unknown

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


def under(paths, key):
    at = bisect_left(paths, key)
    if at < len(paths) and paths[at] == key:
        return True
    prefix = key.rstrip("/") + "/"
    at = bisect_left(paths, prefix, at)
    return at < len(paths) and paths[at].startswith(prefix)

class Paths:
    def __init__(self, paths, args=(), inodes=(), cwd=()):
        self.paths = sorted(paths)
        self.args = args
        self.inodes = inodes
        self.cwd = sorted(cwd)

    def working_in(self, roots):
        return any(under(self.cwd, str(root)) for root in roots)

    def touches(self, path):
        key = str(References.key(path))
        return (under(self.paths, key)
                or any(text.startswith(key) and (len(text) == len(key) or text[len(key)] in "/ \t\"'`,;:)}]")
                       for text in self.args))


SHELL_NAMES = {b"zsh", b"bash", b"sh", b"fish", b"login"}

def idle_shells(local):
    try:
        table = local.run("ps", "-ww", "-axo", "pid=,ppid=,stat=,ucomm=,args=", timeout=10, reject_stderr=True)
    except Unverified:
        return set()
    parents, shells = set(), set()
    for line in table.splitlines():
        fields = line.split(None, 4)
        if len(fields) < 2 or not all(value.isdigit() for value in fields[:2]):
            return set()  # A missing parent could make an active shell look idle.
        pid, parent = fields[:2]
        parents.add(parent)
        if len(fields) == 5 and fields[2].startswith(b"S") and b"+" in fields[2] and fields[3] in SHELL_NAMES:
            argv = fields[4].split()
            if (argv and argv[0].rsplit(b"/", 1)[-1].lstrip(b"-") in SHELL_NAMES
                    and all(arg == b"--login" or re.fullmatch(rb"-[fil]+", arg) for arg in argv[1:])):
                shells.add(pid)
    return shells - parents


def process_snapshot(local, state):
    utf8 = copy(local)
    utf8.env = local.env | {"LC_ALL": "en_US.UTF-8"}
    opened = utf8.run("lsof", "-nP", "-p", f"^{os.getpid()}", "-F0fniD", timeout=30, reject_stderr=True)
    # A reused worker can be reading scratch without a new dispatch or an open descriptor.
    commands = local.run("ps", "eww", "-axo", "command=", timeout=10)
    if not opened.startswith(b"p") or not commands.strip():
        raise Unverified("empty process inventory")
    key = str(References.key(state))
    prefix, paths, inodes, cwds = key + "/", set(), set(), set()
    idle = idle_shells(local)
    ino = dev = pid = None
    cwd = False
    for field in opened.split(b"\0"):
        field = field.removeprefix(b"\n")
        if field.startswith(b"p"):
            pid, ino, dev, cwd = field[1:], None, None, False
        elif field.startswith(b"f"):
            cwd = field == b"fcwd"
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
                text = normalize("NFD", name).casefold() if CASEFOLD else name
                inside = text.startswith(prefix) or text == key
                if inside:
                    paths.add(text)
                if cwd and (inside or pid not in idle):
                    cwds.add(text)
            if dev is not None and ino is not None:
                inodes.add((dev, ino))
    starts = re.compile(re.escape(key) + r"(?=/|$)")
    args = [text[m.start():] for line in os.fsdecode(commands).splitlines()
            for text in (str(References.key(Path(line.replace("\\ ", " ")))),) for m in starts.finditer(text)]
    return Paths(paths, args, inodes, cwds)


def collect_references(data, state, paths):
    if isinstance(data, (dict, list)):
        for value in data.values() if isinstance(data, dict) else data:
            collect_references(value, state, paths)
    elif isinstance(data, str) and ("/" in data or "%" in data):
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

@dataclass(slots=True)
class Items:
    closed_at: dict
    linked: dict
    ownership: dict
    activity: dict
    exact: set
    ordered: list
    wild: set

    def protects(self, key):
        text = str(key)
        return (under(self.ordered, text) or any(str(parent) in self.exact for parent in key.parents)
                or mentions(self.wild, key))

def ownership_company(row):
    for value in (row.get('company'), object_field(row, 'dispatch', 'company'),
                  object_field(row, 'projection', 'company')):
        if isinstance(value, str) and value:
            return value
    return None

def ownership_fields(item):
    for key in ('company', 'worktree', 'worktree_path', 'worktreePath', 'workspace', 'title'):
        if isinstance(value := item.get(key), str):
            yield value
    links = item.get('links')
    for link in links if isinstance(links, list) else ():
        if isinstance(link, dict) and link.get('kind') in ('worktree', 'workspace'):
            if isinstance(ref := link.get('ref'), str):
                yield ref

def dispatch_links(data):
    if isinstance(data, dict):
        if data.get("kind") == "dispatch" and isinstance(ref := data.get("ref"), str):
            yield ref
        for value in data.values():
            yield from dispatch_links(value)
    elif isinstance(data, list):
        for value in data:
            yield from dispatch_links(value)

def item_version(item):
    event = item.get('lastEventId')
    return (event, item.get('status'), item.get('closedAt')) if isinstance(event, str) and event else None


def item_activity(local, state, num, previous=None):
    paths, linked, seen, ownership = set(), set(), set(), set()
    after, version, closed, latest_close, latest_open = None, None, True, 0, 0
    while True:
        response = local.orca("bot", "item", str(num), *(("--after", after) if after else ()),
                              action="show", timeout=10)
        item, events = response.get("item"), response.get("events")
        if item_number(object_field(item, "number")) != num or not isinstance(events, list):
            raise Unverified("item activity unavailable")
        if after is None:
            version = item_version(item)
            if version is not None and previous and previous[0] == version:
                _, refs, dispatches, stamp, signals = previous
                collect_references(item, state, paths)
                return version, paths | refs, set(dispatch_links(item)) | dispatches, stamp, set(ownership_fields(item)) | signals
        elif item_version(item) != version:
            version = None  # Use this observation, but do not cache a mixed version.
        closed &= item.get("status") in CLOSED
        ownership.update(ownership_fields(item))
        if type(stamp := item.get("closedAt")) is int and stamp > 0:
            latest_close = max(latest_close, stamp)
        for event in events:
            if object_field(event, "kind") == "status":
                at, status = event.get("at"), object_field(event, "data", "to")
                if type(at) is not int or at <= 0 or not isinstance(status, str):
                    raise Unverified("invalid item status event")
                if status in CLOSED:
                    latest_close = max(latest_close, at)
                else:
                    latest_open = max(latest_open, at)
        for data in (item, events):
            collect_references(data, state, paths)
            linked.update(dispatch_links(data))
        after = response.get("nextCursor")
        if not after:
            return version, paths, linked, latest_close / 1000 if closed and latest_close > latest_open else None, ownership
        if not isinstance(after, str) or after in seen or not events:
            raise Unverified("item activity cursor invalid")
        seen.add(after)

def item_inventory(local, state, prior=None):
    paths, numbers, closed_at, linked, ownership = set(), {}, {}, defaultdict(set), defaultdict(set)
    rows = local.orca("bot", "list", timeout=10).get("bots")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise Unverified("local bot list unavailable")
    bots = [row.get("id") for row in rows if row.get("server") is None]
    if not bots or any(not isinstance(bot, str) or not bot for bot in bots):
        raise Unverified("invalid local bot ID")
    for bot in bots:
        cursor, seen = None, set()
        while True:
            response = local.orca("bot", "item", "--bot", bot, "--all", "--limit", "100",
                                  *(("--cursor", cursor) if cursor else ()), action="list", timeout=10)
            items = response.get("items")
            if not isinstance(items, list):
                raise Unverified("open item list unavailable")
            for item in items:
                if not (num := item_number(object_field(item, "number"))) or not isinstance(item.get("status"), str):
                    raise Unverified("invalid open item")
                version = item_version(item)
                numbers[num] = version if numbers.get(num, version) == version else None
                ownership[num].update(ownership_fields(item))
                collect_references(item, state, paths)
                for ident in dispatch_links(item):
                    linked[ident].add(num)
            cursor = response.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in seen or not items:
                raise Unverified("open item list cursor invalid")
            seen.add(cursor)

    def read(num):
        previous = prior.activity.get(num) if prior is not None else None
        return previous if previous and numbers[num] and previous[0] == numbers[num] else item_activity(local, state, num)
    activity = {}
    with ThreadPoolExecutor(max_workers=4) as readers:
        for num, record in zip(numbers, readers.map(read, numbers)):
            version, refs, dispatches, stamp, signals = record
            if version is not None:
                activity[num] = record
            paths.update(refs)
            closed_at[num] = stamp
            ownership[num].update(signals)
            for ident in dispatches:
                linked[ident].add(num)
    exact = {p for p, wildcard in paths if not wildcard}
    return Items(closed_at, linked, ownership, activity, exact, sorted(exact), {r for r in paths if r[1]})
