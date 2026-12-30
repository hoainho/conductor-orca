"""Whole-unit retention: observe, plan, recheck, then stage exactly one unit."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time

from . import common, ledger
from .disk_gc import DAY, atomic_report, directory_at, disk_lock, dispatch_index, ledger_time
from .disk_gc_dedupe import dedupe, recover as recover_dedupe
from .disk_gc_git import (ARCHIVE_GLOB, ARCHIVE_NAME, Durable, ShallowUnpushed, alternate_sources, durable_refs, git, git_history,
                          publish_bundles, publish_uncommitted, regular_file, verify_uncommitted)
from .disk_gc_observe import dispatched_time, item_activity, item_inventory, mentions, process_snapshot, worker_inventory
from .disk_gc_purge import GitHub, apply_partial, cross_references, kept_git, plan_files, snapshot
from .disk_gc_references import References, Unverified
from .disk_gc_space import children, private_bytes
from .disk_gc_stage import Stage, hook_lock, hook_state, open_parent, present, wipe

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / 'config/retention.json'
PRIVATE = ('playpark', 'smartosc')
PERSONAL = ('personal', 'pixelforge')
UUID = r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}'
PREFIX = re.compile(rf'^({UUID}|[a-f0-9]{{8}})(?=$|[-_.])', re.I)
ITEM = re.compile(r'(?:^|[-_])[a-z]*([1-9][0-9]{0,15})(?=$|[-_.])', re.I)
RANDOM_SUFFIX = re.compile(r'\.[a-z0-9]{6,12}$', re.I)
FINGERPRINT = re.compile(r'[a-f0-9]{64}\Z')
ERRORS = (OSError, ValueError, RuntimeError, Unverified)
BUDGET = 60 * 1024**3
EMPTY_DURABLE = Durable(set(), {}, [])
LOCKED_FLAGS = sum(getattr(stat, name, 0) for name in ('UF_IMMUTABLE', 'SF_IMMUTABLE', 'UF_APPEND', 'SF_APPEND'))

@dataclass(frozen=True)
class Policy:
    approved: bool
    durable: tuple
    patterns: dict
    expiry: datetime | None
    done_hours: int

    def private(self, value):
        return next((c for c, ps in self.patterns.items() if c in value.casefold() or any(p.search(value) for p in ps)), None)

def retention(path):
    with regular_file(path) as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict) or not isinstance(patterns := raw.get('report_only_patterns', {}), dict):
        raise Unverified('invalid retention.json')
    def strings(rows):
        if not isinstance(rows, list) or any(not isinstance(s, str) or not s.strip() for s in rows):
            raise Unverified('invalid retention list')
        return rows
    expiry = raw.get('slots_expire_from', '')
    done_hours = raw.get('done_quiet_hours', 24)
    if type(done_hours) is not int or done_hours < 24:
        raise Unverified('done_quiet_hours must be an integer of at least 24')
    stamp = ledger_time(expiry)
    if expiry != '' and stamp is None or set(patterns) - set(PRIVATE):
        raise Unverified('invalid retention cutoff or privacy patterns')
    approved = all(isinstance(raw.get(k), str) and raw[k].strip() for k in ('approved_by', 'approved_ref'))
    try:
        return Policy(approved, tuple(map(Path, strings(raw.get('durable_repos', [])))),
                      {c: tuple(re.compile(p, re.I) for p in strings(patterns.get(c, []))) for c in PRIVATE},
                      stamp, done_hours)
    except re.error as exc:
        raise Unverified('invalid privacy pattern') from exc

def absolute(value):
    path = Path(value)
    if not path.is_absolute() or str(path) != value or '..' in path.parts:
        raise Unverified('expected a canonical absolute path')
    return path

def read_keep(path):
    paths, items = set(), set()
    with regular_file(path) as handle:
        for line in handle.read().decode().split('\n'):
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            key, reason, owner, stamp = line.rstrip('\r').split('\t')
            if not reason.strip() or not owner.strip() or date.fromisoformat(stamp).isoformat() != stamp:
                raise Unverified('invalid keep.tsv row')
            if m := re.fullmatch(r'item:([1-9][0-9]{0,15})', key):
                items.add(int(m[1]))
            else:
                p = absolute(key)
                paths.update((References.key(p), References.key(p.resolve(strict=True))))
    if not paths and not items:
        raise Unverified('empty keep.tsv')
    return frozenset(paths), frozenset(items)

def approvals(path, units):
    if path is None:
        return {}
    with regular_file(path) as handle:
        rows = handle.read().decode().splitlines()
    result = {}
    for p, f, *flags in (line.split('\t') for line in rows):
        unit = absolute(p)
        if unit not in units or unit in result or not FINGERPRINT.fullmatch(f) or flags not in ([], ['drop-git']):
            raise Unverified('approval file contains an invalid, duplicate or non-unit row')
        result[unit] = (f, bool(flags))
    if not result:
        raise Unverified('empty approval file')
    return result

@dataclass(frozen=True)
class Owner:
    company: str
    items: set
    workspaces: set
    dispatches: set
    checkpoints: set
    first: tuple | None = None
    origins: frozenset = frozenset()

class Bindings:
    def __init__(self, policy):
        self.policy, self.index = policy, dispatch_index(common.ledger_path(), None)
        self.by_item, self.prefixes = defaultdict(list), defaultdict(set)
        seen = set()
        for context, (info, ids) in self.index.items():
            if re.fullmatch(UUID, context, re.I) and 'first_launch' in info:
                self.prefixes[context[:8].lower()].add(context)
            key = tuple(ids) if ids else id(info)
            if key not in seen:
                seen.add(key)
                for item in info['items']:
                    self.by_item[item].append((info, ids))

    def owner(self, name):
        token = PREFIX.match(name)
        checkpoint, suffix = name, name
        if token:
            key, suffix = token[1].lower(), name[token.end():]
            choices = self.prefixes.get(key, ()) if len(key) == 8 else (key,)
            checkpoint = next(iter(choices)) if len(choices) == 1 else ''
        info, ids = self.index.get(checkpoint, ({}, ()))
        items = set(info.get('items', ())) | set(map(int, ITEM.findall(RANDOM_SUFFIX.sub('', suffix))))
        sources = [(info, ids)] if info else []
        sources.extend(source for item in items for source in self.by_item[item])
        companies = {s.strip().casefold() for value, _ in sources for s in value['companies']}
        roots = {s for value, _ in sources for s in value['worktrees']}
        signals = {self.policy.private(s) for s in companies | roots | {name}}
        company = next((c for c in PRIVATE if c in signals), None)
        if not company:
            company = next(iter(companies)) if len(companies) == 1 and (not token or ids) else 'unknown'
            if company not in PERSONAL:
                company = 'unknown'
        return Owner(company, items, {References.key(Path(p)) for p in roots},
                     {d for _, ds in sources for d in ds}, {checkpoint.lower()} if ids else set(), info.get('first_launch'),
                     frozenset(ids))

    def followup_owner(self, owner, workers, items):
        related, unknown = workers.followups(owner.origins, items.linked)
        signals = set(related)
        for dispatch in related:
            ledger, _ = self.index.get(dispatch, ({}, ()))
            matches = set(ledger.get('items', ())) | items.linked.get(dispatch, set())
            owner.items.update(matches)
            if dispatch not in owner.origins and not matches:
                unknown = True
            signals.update(ledger.get('companies', ()))
            signals.update(ledger.get('worktrees', ()))
            if worker := workers.rows.get(dispatch):
                signals.update(map(str, worker.roots))
                if worker.company:
                    signals.add(worker.company)
        for number in owner.items:
            signals.update(items.ownership.get(number, ()))
            for info, _ in self.by_item.get(number, ()):
                signals.update(info['companies'])
                signals.update(info['worktrees'])
        owner.dispatches.update(related)
        private = {self.policy.private(value) for value in signals}
        return next((c for c in PRIVATE if c in private), owner.company), unknown

@dataclass
class Tree:
    info: os.stat_result
    size: int = 0
    private_size: int = 0
    files: int = 0
    newest: int = 0
    unsafe: set = field(default_factory=set)
    stores: set = field(default_factory=set)
    markers: set = field(default_factory=set)
    links: set = field(default_factory=set)
    signature: bytes = b''

    def fingerprint(self):
        return sha256(f'{self.files}:{self.size}:{self.newest}'.encode()).hexdigest()

def mount_points():
    if not sys.platform.startswith('linux'):
        return set()
    with open('/proc/self/mountinfo', 'rb') as handle:
        return {Path(os.fsdecode(re.sub(rb'\\([0-7]{3})', lambda m: bytes([int(m[1], 8)]), row.split()[4])))
                for row in handle}

class InventoryChanged(Unverified):
    pass

def inventory(path, parent, name, policy, mounts, *, strong=False, hook=False, measure=False):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    tree, dev = Tree(info), os.fstat(parent).st_dev
    digest = sha256() if strong else None

    def walk(fd, leaf, current, s, root=False):
        key, mode = (s.st_dev, s.st_ino), stat.S_IFMT(s.st_mode)
        tree.newest = max(tree.newest, s.st_mtime_ns, s.st_ctime_ns if mode != stat.S_IFREG else 0)
        if digest is not None:
            digest.update(repr(('' if root else leaf, key, s.st_mode, s.st_size, s.st_blocks, s.st_nlink, s.st_mtime_ns,
                                0 if root else s.st_ctime_ns, getattr(s, 'st_flags', 0))).encode('utf-8', 'backslashreplace'))
        if s.st_dev != dev or mounts and Path(current) in mounts:
            tree.unsafe.add('filesystem-boundary')
            return
        if getattr(s, 'st_flags', 0) & LOCKED_FLAGS:
            tree.unsafe.add('immutable')
        if mode == stat.S_IFDIR or s.st_nlink < 2 or key not in tree.links:
            tree.size += s.st_blocks * 512
            if measure:
                tree.private_size += private_bytes(current, s)
        if mode != stat.S_IFDIR:
            tree.files += 1
            if s.st_nlink > 1:
                tree.links.add(key)
            if leaf == '.git':
                if mode != stat.S_IFREG:
                    tree.unsafe.add('git-unverified')
                else:
                    tree.markers.add(Path(current))
            folded = leaf.casefold()
            if mode == stat.S_IFREG and folded.endswith('.bundle'):
                tree.unsafe.add('git-bundle-file')
            if 'playpark' in folded or 'smartosc' in folded:
                tree.unsafe.add('report-only-company')
            if mode in (stat.S_IFCHR, stat.S_IFBLK):
                tree.unsafe.add('device-node')
            return
        with directory_at(leaf, fd) as sub:
            names = set()
            for child_name, child in children(sub, strong):
                if stat.S_ISDIR(child.st_mode):
                    if child_name in ('objects', 'refs'):
                        names.add(child_name)
                    if leaf != '.git' and policy.private(child_name):
                        tree.unsafe.add('report-only-company')
                walk(sub, child_name, current + '/' + child_name, child)
            if leaf == '.git' or len(names) == 2:
                tree.stores.add(Path(current))
            end = os.fstat(sub)
            if (end.st_dev, end.st_ino, end.st_mtime_ns, end.st_ctime_ns) != (*key, s.st_mtime_ns, s.st_ctime_ns):
                raise InventoryChanged('unit changed during inventory')

    if stat.S_IFMT(info.st_mode) != (stat.S_IFREG if hook else stat.S_IFDIR):
        tree.unsafe.add('not-a-physical-unit')
    walk(parent, name, str(path), info, True)
    if digest is not None:
        tree.signature = digest.digest()
    return tree

def targets(state, fd):
    for root in ('claude-dispatch', 'scratch', 'checkpoints'):
        if present(fd, root) is None:
            continue
        with directory_at(root, fd) as folder:
            for name in sorted(os.listdir(folder)):
                if not (info := present(folder, name)) or not stat.S_ISDIR(info.st_mode):
                    continue
                path = state / root / name
                if root != 'claude-dispatch':
                    yield path
                else:
                    with directory_at(name, folder) as checkpoint:
                        if (scratch := present(checkpoint, 'scratch')) and stat.S_ISDIR(scratch.st_mode):
                            yield path / 'scratch'
    yield from (state / n for n in sorted(os.listdir(fd)) if hook_state(n))

def observe(report, label, call, default=None):
    try:
        return call()
    except ERRORS as exc:
        report['errors'].append(f'{label}: {exc}')
        return default

class Observations:
    def __init__(self, local, state, policy, report):
        self.local, self.state, self.policy, self.report = local, state, policy, report
        self.read_at = self.process_at = float('-inf')
        self.slow, self.workers, self.processes = (None, None), None, None

    def refresh_item(self, number):
        try:
            prior = self.slow[0]
            _, refs, _, stamp, ownership = item_activity(self.local, self.state, number,
                                                        prior.activity.get(number) if prior is not None else None)
            return refs, stamp, ownership
        except ERRORS:
            return (), None, ()

    def read(self, after=None, *, hook=False):
        local, state, report = self.local, self.state, self.report
        calls, now = {}, time.monotonic()
        if not hook:
            previous = self.workers if self.workers and now - self.workers.full_at < 600 else None
            calls['workers'] = lambda: worker_inventory(local, previous)
        if (after is None and not hook) or (hook and now - self.process_at >= 60):
            calls['processes'] = lambda: process_snapshot(local, state)
        if after is None:
            calls['keep.tsv'] = lambda: read_keep(state / 'keep.tsv')
        if now - self.read_at >= 60:
            calls.update({'open items': lambda: item_inventory(local, state, self.slow[0]),
                          'ledger': lambda: Bindings(self.policy)})
        fresh = {}
        if calls:
            with ThreadPoolExecutor(max_workers=len(calls)) as pool:
                fresh = dict(zip(calls, pool.map(lambda pair: observe(report, *pair), calls.items())))
        if 'open items' in fresh:
            self.read_at, self.slow = time.monotonic(), (fresh['open items'], fresh['ledger'])
        if 'processes' in fresh:
            self.process_at, self.processes = now, fresh['processes']
        workers = fresh.get('workers', self.workers)
        if 'ledger' not in fresh and workers and self.workers and not workers.rows.keys() <= self.workers.rows.keys():
            self.slow = self.slow[0], observe(report, 'ledger', lambda: Bindings(self.policy))
        self.workers = workers
        refs, binding = self.slow
        obs = binding, fresh['keep.tsv'] if after is None else after[1], self.workers, self.processes, refs
        if None in obs or not any(ds for _, ds in binding.index.values()):
            report['apply_refused'].append('required observation unavailable' if None in obs else 'ledger has no launches')
        return obs

def process_busy(processes, path, tree, workspaces=()):
    return (processes is None or processes.touches(path) or not processes.inodes.isdisjoint(tree.links)
            or processes.working_in(workspaces))

def plan(path, tree, state, policy, obs, approved, now, refresh_item=None, *, partial=False):
    bindings, keep, workers, processes, items = obs
    hook, slot = path.parent == state, path.parent.parent == state / 'claude-dispatch'
    item = path.parent.name if slot else path.name
    owner = bindings.owner(item) if bindings else Owner(policy.private(item) or 'unknown', set(), set(), set(), set())
    company = 'system' if hook else owner.company
    unknown_followup = False
    if slot and workers and items and bindings:
        company, unknown_followup = bindings.followup_owner(owner, workers, items)
    reasons = set(tree.unsafe)
    if company in PRIVATE or 'report-only-company' in reasons:
        reasons.add('report-only-company')
    elif not hook and company == 'unknown':
        reasons.add('unknown-company')
    age = now - tree.newest / 1e9
    source = 'hook-state' if hook else 'approval' if path in approved else None
    if slot and policy.expiry is not None and owner.first:
        stamp, first_company = owner.first
        if first_company in PERSONAL and owner.company == first_company and stamp is not None and stamp >= policy.expiry:
            source = source or 'slot'
    fingerprint, drop = approved.get(path, (None, False))
    if fingerprint and fingerprint != tree.fingerprint():
        reasons.add('approval-changed')
    key = References.key(path)
    if slot and unknown_followup:
        reasons.add('unknown-followup')
    if keep and (not owner.items.isdisjoint(keep[1]) or any(key.is_relative_to(p) or p.is_relative_to(key) for p in keep[0])):
        reasons.add('keep-list')
    if workers is None or not hook and workers.busy(path, owner):
        reasons.add('worker-active-or-unverified')
    if process_busy(processes, path, tree, owner.workspaces if slot else ()):
        reasons.add('process-active-or-unverified')
    if items is None or items.protects(key):
        reasons.add('item-reference')
    count = None if tree.stores or tree.markers else 0
    blockers = reasons.intersection({'git-unverified', 'git-bundle-file'})
    git_reason = '; '.join(r if r == 'git-bundle-file' else 'nonphysical .git marker' for r in sorted(blockers)) or None
    if drop:
        reasons -= blockers
    rule = 'slot-done' if source == 'slot' else source
    quiet = policy.done_hours * 3600 if source == 'slot' else 3600 if source == 'approval' else 7 * DAY
    if source == 'slot':
        read_item = refresh_item if not reasons or partial else None
        if items is None or not owner.items:
            reasons.add('open-item')
        elif items:
            for number in sorted(owner.items):
                if read_item is not None:
                    refs, stamp, ownership = read_item(number)
                    signals = set(map(policy.private, ownership))
                    if private := next((c for c in PRIVATE if c in signals), None):
                        company = private
                        reasons.add('report-only-company')
                    if mentions(refs, key):
                        reasons.add('item-reference')
                else:
                    stamp = items.closed_at.get(number)
                if stamp is None:
                    reasons.add('open-item')
                elif now - stamp < quiet:
                    reasons.add('recently-closed')
    if source and age < quiet:
        reasons.add('recent')
    return dict(path=str(path), company=company, items=sorted(owner.items), age_days=age / DAY, drop_git=drop, git_reason=git_reason,
                allocated_bytes=tree.private_size, files=tree.files, fingerprint=tree.fingerprint(), kind=source, rule=rule,
                git_repos=len(tree.stores), unbacked_commits=count, modified_files=count, untracked_files=count,
                removed=False, reasons=sorted(reasons))

def scan_unit(fd, path, state, policy, mounts, apply):
    for retry in (False, True):
        try:
            with open_parent(fd, path.relative_to(state)) as (parent, name):
                return inventory(path, parent, name, policy, mounts, strong=apply, hook=path.parent == state, measure=True)
        except (InventoryChanged, FileNotFoundError, NotADirectoryError):
            if retry:
                raise

def dry_inventory(fd, state, units, policy, mounts, cache):
    scanned = {}
    with ThreadPoolExecutor(max_workers=1) as reader:
        pending = reader.submit(cache.read)
        for path in sorted(units):
            try:
                scanned[path] = scan_unit(fd, path, state, policy, mounts, False)
            except ERRORS as exc:
                scanned[path] = exc.with_traceback(None)
        return pending.result(), scanned

def changing_borrowers(path):
    """A moving child is not evidence that every repository is an alternate lender."""
    def handle(exc):
        if not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            raise exc

    result = set()
    for directory, dirs, _, fd in os.fwalk(path, follow_symlinks=False, onerror=handle):
        if 'objects' in dirs:
            dirs.remove('objects')
            try:
                os.stat('objects/info/alternates', dir_fd=fd, follow_symlinks=False)
            except (FileNotFoundError, NotADirectoryError):
                continue
            result.add(Path(directory))
    return result

def git_visible(tree, row):
    return (bool(tree.stores or tree.markers) and row['company'] in PERSONAL and not {
        'report-only-company', 'filesystem-boundary', 'not-a-physical-unit',
    }.intersection(row['reasons']))

def read_durable(local, policy, state, report):
    result = durable_refs(local, policy.durable, state, policy.private)
    report['durable_unavailable'] = sorted(set(report['durable_unavailable']).union(result.unavailable))
    return result

def evidence(local, tree, row, durable, allowed, metadata=False):
    if not git_visible(tree, row):
        return []
    if metadata:
        row['reasons'].append('git-not-inspected')
        return []
    if durable.unavailable and not durable.stores:
        row['git_reason'] = 'durable Git unavailable'
        row['reasons'].append('git-unverified')
        return []
    proofs, errors = [], []
    for proof in git_history(local, tree.stores, tree.markers, durable.commits, allowed):
        if isinstance(proof, Exception):
            errors.append((str(proof) or type(proof).__name__).splitlines()[0])
        else:
            proofs.append(proof)
    git_reasons = {p.reason for p in proofs if p.reason}
    if errors or git_reasons:
        reason = 'git-shallow-unpushed' if git_reasons == {'git-shallow-unpushed'} and not errors else 'git-unverified'
        row['git_reason'] = '; '.join(filter(None, (row['git_reason'], *sorted(set(errors) | git_reasons))))
        if not row['drop_git'] and reason not in row['reasons']:
            row['reasons'].append(reason)
    row.update(unbacked_commits=len(set().union(*(p.missing for p in proofs))) if proofs else None,
               modified_files=sum(p.modified for p in proofs), untracked_files=sum(p.untracked for p in proofs))
    return proofs

def apply_one(local, state, stage, original, row, policy, config_path, approved, approval_path, units, report,
              cache, allowed):
    path = Path(row['path'])
    relative, now = path.relative_to(state), time.time()
    hook = path.parent == state
    def check_authorization():
        if retention(config_path) != policy or approvals(approval_path, units) != approved:
            raise Unverified('retention or approval changed during sweep')

    check_authorization()
    obs = cache.read(hook=hook)
    if report['apply_refused']:
        return ['required-observation-changed']
    mounts = mount_points()
    with open_parent(stage.root, relative) as (parent, name):
        with hook_lock(parent, name, True) if hook else nullcontext():
            tree = inventory(path, parent, name, policy, mounts, strong=True, hook=hook)
            fresh = plan(path, tree, state, policy, obs, approved, now)
            row.update(company=fresh['company'], items=fresh['items'])
            if tree.signature != original.signature or tree.newest != original.newest:
                return [*fresh['reasons'], 'changed-before-stage']
            if fresh['reasons'] or fresh['kind'] != row['kind']:
                return fresh['reasons'] or ['source-changed']
            proofs, durable = [], EMPTY_DURABLE
            if git_visible(tree, fresh):
                durable = read_durable(local, policy, state, report)
                proofs = evidence(local, tree, fresh, durable, allowed)
                row.update({key: fresh[key] for key in ('git_reason', 'unbacked_commits', 'modified_files', 'untracked_files')})
            if fresh['reasons']:
                return fresh['reasons']
            with stage.transaction() as (folder, fd):
                bundles_at = path.parent if relative.parts[0] == 'claude-dispatch' else state / 'bundles' / name
                if bundles := publish_bundles(local, proofs, folder, state, bundles_at, relative, row, durable):
                    row['bundles'] = bundles
                archive = publish_uncommitted(proofs, folder, state, bundles_at, path, row)
                check = inventory(path, parent, name, policy, mount_points(), strong=True, hook=hook)
                if check.signature != tree.signature or check.newest != tree.newest or check.unsafe - tree.unsafe:
                    return ['changed-before-stage']
                inode = [tree.info.st_dev, tree.info.st_ino]
                with open_parent(stage.root, relative) as (current_parent, _):
                    if os.fstat(current_parent).st_ino != os.fstat(parent).st_ino:
                        return ['changed-before-stage']
                    check_authorization()
                    obs = (obs[0], read_keep(state / 'keep.tsv'), *obs[2:])
                    checked = plan(path, tree, state, policy, obs, approved, now, cache.refresh_item)
                    row.update(company=checked['company'], items=checked['items'])
                    if checked['reasons']:
                        return checked['reasons']
                    stage.move(parent, name, relative, inode, fd)
                try:
                    last = cache.read(after=obs, hook=hook)
                    final = plan(path, tree, state, policy, last, approved, now, cache.refresh_item)
                    row.update(company=final['company'], items=final['items'])
                    processes = last[3] if hook else observe(report, 'processes', lambda: process_snapshot(local, state))
                    after = inventory(folder / 'payload', fd, 'payload', policy, mount_points(), strong=True, hook=hook)
                    reasons = set(final['reasons'])
                    workspaces = (last[0].owner(path.parent.name).workspaces if last[0] and
                                  relative.parts[0] == 'claude-dispatch' else ())
                    if process_busy(processes, path, tree, workspaces):
                        reasons.add('process-active-or-unverified')
                    if report['apply_refused'] or final['kind'] != row['kind']:
                        reasons.add('protection-changed-after-stage')
                    if processes and processes.touches(folder):
                        reasons.add('process-active-after-stage')
                    if tree.signature != after.signature or after.unsafe - tree.unsafe or present(parent, name):
                        reasons.add('changed-after-stage')
                    if not reasons:
                        verify_uncommitted(archive, fd)
                    if not reasons and row['drop_git']:
                        ledger.append_once(common.ledger_path(), dict(event_type='disk_gc_sweep', ts=datetime.now(timezone.utc).isoformat(),
                                           drop_git=True, path=row['path'], fingerprint=row['fingerprint'], git_reason=row['git_reason'],
                                           approved_ref=report['approved_ref']))
                except ERRORS:
                    stage.restore(parent, name, fd)
                    raise
                if reasons:
                    stage.restore(parent, name, fd)
                    return sorted(reasons)
                stage.mark(fd)
                wipe(fd, 'payload')
                row.update(removed=True, rule=final['rule'])
    return []

def purge_retained(local, stage, plans, cache, approved, config_path, approval_path, units, report, allowed, now, deadline):
    policy, state = cache.policy, stage.state
    def eligible(row):
        reasons = row['reasons']
        return (row['kind'] == 'slot' and row['company'] in PERSONAL and not row['removed']
                and all(r == 'item-reference' or r.startswith('git-') for r in reasons))
    candidates = [(tree, row) for tree, row in plans if row['reasons'] and eligible(row)]
    if not candidates or report['apply_refused'] or time.monotonic() >= deadline:
        return
    sources = {Path(row['path']): row['company'] in PERSONAL and 'report-only-company' not in row['reasons']
               for _, row in plans if not row['removed'] and Path(row['path']).parent != state}
    try:
        links, attached = cross_references(state, sources, deadline)
    except ERRORS as exc:
        report['partial_purge_deferred'] = type(exc).__name__
        return
    github = GitHub(local)
    for tree, row in sorted(candidates, key=lambda pair: -pair[1]['allocated_bytes']):
        path = Path(row['path'])
        if time.monotonic() >= deadline or report['apply_refused']:
            break
        try:
            with open_parent(stage.root, path.relative_to(state)) as (parent, leaf):
                if inventory(path, parent, leaf, policy, mount_points(), strong=True).signature != tree.signature:
                    continue
                with directory_at(leaf, parent) as folder:
                    initial = snapshot(folder)
            obs = cache.read()
            if not eligible(plan(path, tree, state, policy, obs, approved, now)) or report['apply_refused']:
                continue
            refs = obs[-1].paths
            external = set().union(*(rows for unit, rows in links.items() if unit != path)) | attached[path]
            lender = any(r in row['reasons'] for r in ('git-lends-objects', 'git-lending-unverified'))
            git_keep, git_roots = kept_git(local, github, path, tree, lender, allowed)
            roots = {p.parent if p.name == '.git' else p for p in tree.stores} | {p.parent for p in tree.markers}
            files = plan_files(path, initial, refs | external, roots, git_keep)
            if not files:
                continue
            heads = {}
            for root in git_roots:
                try:
                    heads[root] = git(local, root, 'rev-parse', '--verify', 'HEAD')
                except Unverified:
                    pass  # A broken or unborn repository is still kept untouched.
            def recheck(staged):
                if time.monotonic() >= deadline or retention(config_path) != policy or approvals(approval_path, units) != approved:
                    return False
                fresh = cache.read(after=obs)
                if report['apply_refused'] or fresh[-1].paths != refs:
                    return False
                fresh = (fresh[0], read_keep(state / 'keep.tsv'), *fresh[2:])
                seen = set()
                def items(number):
                    events, stamp, ownership = cache.refresh_item(number)
                    seen.update(events)
                    return events, stamp, ownership
                checked = plan(path, tree, state, policy, fresh, approved, now, items, partial=True)
                if not eligible(checked) or not seen.issubset(refs):
                    return False
                processes = process_snapshot(local, state)
                workspaces = fresh[0].owner(path.parent.name).workspaces
                return not process_busy(processes, path, tree, workspaces) and (staged is None or not processes.touches(staged))
            count, saved = apply_partial(stage, path, initial, files, recheck)
            if count:
                report['partial_purges'].append(dict(path=str(path), files=count, allocated_bytes=saved))
                for root, head in heads.items():
                    if git(local, root, 'rev-parse', '--verify', 'HEAD') != head:
                        raise Unverified('retained Git HEAD changed after partial purge')
                with open_parent(stage.root, path.relative_to(state)) as (parent, leaf):
                    refreshed = inventory(path, parent, leaf, policy, mount_points(), measure=True)
                row.update(allocated_bytes=refreshed.private_size, files=refreshed.files)
        except ERRORS as exc:
            report['errors'].append(f'{path}: partial purge: {exc}')

def dedupe_retained(state, root, plans, cache, approved, config_path, approval_path, units, report, now, deadline):
    if not plans:
        return
    policy = cache.policy
    blockers = {'worker-active-or-unverified', 'process-active-or-unverified', 'report-only-company',
                'unknown-company', 'unknown-followup', 'recovered-stage', 'stage-conflict'}
    def eligible(row, path):
        reasons = set(row['reasons'])
        return (path.parent.parent == state / 'claude-dispatch' and row['company'] in PERSONAL
                and path not in approved and not row['removed'] and not reasons.intersection(blockers)
                and any(r in ('open-item', 'keep-list', 'item-reference') or r.startswith('git-') for r in reasons))
    kept = {Path(row['path']): (tree, row) for tree, row in plans if eligible(row, Path(row['path']))}
    def check(batch):
        if (retention(config_path) != policy or approvals(approval_path, units) != approved
                or report['apply_refused']):
            return None, set()
        obs = cache.read()
        if report['apply_refused']:
            return None, set()
        allowed = set()
        for path in batch:
            tree, old = kept[path]
            row = plan(path, tree, state, policy, obs, approved, now)
            if not blockers.intersection(row['reasons']) and (eligible(row, path) or old['git_reason']):
                allowed.add(path)
        return obs[3], allowed
    order = list(kept)
    if order:
        offset = int(now // DAY * 2654435761) % len(order)
        order = order[offset:] + order[:offset]  # Do not starve later slots when a scan hits its time limit.
    count, changed = dedupe(root, state, order, check, deadline, private=policy.private)
    report['deduped_files'] = count
    delta = 0
    for path in changed:
        with open_parent(root, path.relative_to(state)) as (parent, leaf):
            tree = inventory(path, parent, leaf, policy, set(), measure=True)
            row = kept[path][1]
            delta += row['allocated_bytes'] - tree.private_size
            row['allocated_bytes'] = tree.private_size
    report['dedupe_private_bytes_saved'] = delta

def bundle_bytes(state):
    seen = {}
    roots = [state / 'bundles']
    dispatches = state / 'claude-dispatch'
    if dispatches.is_dir() and not dispatches.is_symlink():
        roots.extend(p for p in dispatches.iterdir() if not p.is_symlink())
    for root in roots:
        if root.is_symlink():
            continue
        glob = root.rglob if root == state / 'bundles' else root.glob
        for pattern in ('*.bundle', ARCHIVE_NAME, ARCHIVE_GLOB):
            for path in glob(pattern):
                if stat.S_ISREG((s := path.lstat()).st_mode):
                    identity = s.st_dev, s.st_ino
                    if identity not in seen:
                        seen[identity] = private_bytes(path, s)
    return sum(seen.values())

def summarize(report, state, previous):
    saved = observe(report, 'bundle sizes', lambda: bundle_bytes(state), 0)
    deleted, kept, sizes = Counter(), Counter(), Counter(allocated_bytes=0, bundle_bytes=saved, budget_bytes=saved)
    attention = defaultdict(lambda: dict(slots=0, allocated_bytes=0))
    for row in report['entries']:
        size = row['allocated_bytes']
        sizes['allocated_bytes'] += size
        if row['company'] not in PRIVATE and not {'report-only-company', 'keep-list'}.intersection(row['reasons']):
            sizes['budget_bytes'] += size
        if row['company'] == 'unknown':
            sizes['unknown_bytes'] += size
        if row['kind'] and not row['reasons'] and (not report['apply'] or row['removed']):
            deleted[row['kind']] += size
            report['deletions'].append(row)
            if row['removed']:
                sizes['removed_bytes'] += size
        else:
            row['reason'] = next(iter(row['reasons']), 'apply-not-run' if row['kind'] else 'no-removal-source')
            kept[row['reason']] += size
            if row['kind'] == 'slot' and row['company'] in PERSONAL:
                reasons = {'open-item', 'item-reference', 'unknown-followup'}.intersection(row['reasons'])
                for reason in sorted(reasons):
                    attention[reason]['slots'] += 1
                    attention[reason]['allocated_bytes'] += size
                if reasons and size >= 1024**3:
                    report['item_attention'].append(row)
            if (row['company'] in PERSONAL and row['age_days'] >= 7 and size >= 20 * 1024**2 and
                    not {'report-only-company', 'keep-list', 'worker-active-or-unverified'}.intersection(row['reasons'])):
                report['owner_review'].append(row)
    report['item_attention'].sort(key=lambda row: (-row['allocated_bytes'], row['path']))
    report['item_attention_totals'] = dict(attention)
    partial_bytes = sum(row['allocated_bytes'] for row in report['partial_purges'])
    report['summary'] = dict(sizes, removed_bytes=sizes['removed_bytes'] + partial_bytes,
                             partial_removed_bytes=partial_bytes, budget_bytes=sizes['budget_bytes'],
                             unknown_bytes=sizes['unknown_bytes'], would_delete_by_kind=deleted, kept_by_reason=kept)
    report['free_bytes'] = shutil.disk_usage(state if state.is_dir() else state.parent).free
    old = previous.get('budget')
    budget = dict(outside_keep_over=sizes['budget_bytes'] > BUDGET, free_under=report['free_bytes'] < BUDGET)
    report['budget'] = dict(budget, changed=any(v != (old.get(k, False) if isinstance(old, dict) else False)
                                               for k, v in budget.items()))

def sweep(local, args):
    start, now = time.monotonic(), time.time()
    state = local.home / '.conductor'
    destination, config_path = args.report or state / 'storage-report.json', args.retention or DEFAULT_CONFIG
    approval_path = args.approve_file
    report = dict(mode='sweep', apply=args.apply, metadata_only=args.metadata_only, approved_ref=args.approved_ref, deferred_units=0,
                  generated_at=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                  units='private allocation on APFS; allocated blocks where unavailable',
                  entries=[], errors=[], apply_refused=[], deletions=[], owner_review=[], item_attention=[], partial_purges=[],
                  stage_leftovers=[], durable_unavailable=[])
    local.env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS='1', GIT_ATTR_NOSYSTEM='1')
    previous = {}
    try:
        with disk_lock(state, args.apply), directory_at(state) as fd:
            policy = retention(config_path)
            if not policy.approved:
                report['apply_refused'].append('owner approval required')
            if os.path.lexists(destination):
                with regular_file(destination) as handle:
                    previous = json.load(handle)
                if not isinstance(previous, dict):
                    raise Unverified('invalid previous report')
                if stamp := previous.get('generated_at'):
                    age = (datetime.fromtimestamp(now, timezone.utc) - dispatched_time(stamp)).total_seconds()
                    if not 0 <= age <= 8 * DAY:
                        report['apply_refused'].append('previous sweep older than 8 days or clock reversed')
            cache = Observations(local, state, policy, report)
            mounts = mount_points()
            if args.apply:
                obs, scanned = cache.read(), {}
                units = set(targets(state, fd))
            else:
                units = set(targets(state, fd))
                obs, scanned = dry_inventory(fd, state, units, policy, mounts, cache)
            if obs[1]:
                report['keep_paths'], report['keep_items'] = sorted(map(str, obs[1][0])), sorted(obs[1][1])
            stage = Stage(state, fd)
            apply = args.apply and not report['apply_refused']
            pending, _ = stage.leftovers(False, None)
            staged = {state / r['source'] for r in pending if r.get('source')}
            approved = observe(report, 'approval file',
                               lambda: approvals(approval_path, {p for p in units | staged if p.parent != state}))
            if approved is None:
                report['apply_refused'].append('invalid approval file')
                approved, apply = {}, False
            leftovers, restored = stage.leftovers(True, obs[3]) if apply else (pending, set())
            dedupe_leftovers = recover_dedupe(fd, state, obs[3], apply)
            report['stage_leftovers'] = leftovers + dedupe_leftovers
            if apply and any(r['state'] == 'dedupe' and not r.get('source') for r in dedupe_leftovers):
                report['apply_refused'].append('unidentified dedupe journal')
                apply = False
            conflicts = {state / r['source'] for r in report['stage_leftovers'] if r.get('source')}
            plans, changing, blind = [], [], False
            for path in sorted(units | restored):
                try:
                    tree = scanned.pop(path, None)
                    if isinstance(tree, Exception):
                        raise tree
                    if tree is None:
                        tree = scan_unit(fd, path, state, policy, mounts, apply)
                    row = plan(path, tree, state, policy, obs, approved, now)
                    if path.parent == state and not row['reasons']:
                        try:
                            with hook_lock(fd, path.name, False):
                                pass
                        except BlockingIOError:
                            row['reasons'].append('hook-lock-busy')
                    if path in conflicts or path in restored:
                        row['reasons'].append('stage-conflict' if path in conflicts else 'recovered-stage')
                    report['entries'].append(row)
                    if apply or tree.stores or tree.markers:
                        plans.append((tree, row))
                except (InventoryChanged, FileNotFoundError, NotADirectoryError):
                    changing.append(path)
                    try:
                        s = path.lstat()
                    except (FileNotFoundError, NotADirectoryError):
                        continue
                    tree = Tree(s, unsafe={'inventory-changed'})
                    report['entries'].append(plan(path, tree, state, policy, obs, approved, now))
                except ERRORS as exc:
                    blind = True
                    report['errors'].append(f'{path}: {exc}')
            visible = {Path(row['path']) for tree, row in plans if git_visible(tree, row)}
            def unit_for(path, base=state):
                parts = path.relative_to(base).parts
                return base.joinpath(*parts[:3 if parts and parts[0] == 'claude-dispatch' else 2])
            def allowed(path):
                return (not any(map(policy.private, path.parts)) and
                        (not path.is_relative_to(state) or unit_for(path) in visible))
            eligible_git = [(tree, row) for tree, row in plans if Path(row['path']) in visible and row['kind'] and not row['reasons']]
            durable = read_durable(local, policy, state, report) if eligible_git and not args.metadata_only else EMPTY_DURABLE
            with ThreadPoolExecutor(max_workers=4) as readers:
                for _ in readers.map(lambda pair: evidence(local, *pair, durable, allowed, args.metadata_only), eligible_git):
                    pass
            if not args.metadata_only and visible:
                base, lenders = References.key(state), set()
                origins = [(r, References.key(Path(row['path']))) for tree, row in plans for r in tree.stores]
                for path in changing:
                    try:
                        origins.extend((r, References.key(path)) for r in changing_borrowers(path))
                    except ERRORS:
                        blind = True
                for root, origin in origins:
                    try:
                        lenders.update(unit_for(p, base) for alt in alternate_sources(root)
                                       if (p := References.key(alt)).is_relative_to(base) and not p.is_relative_to(origin))
                    except ERRORS:
                        blind = True  # Never report pointer contents or paths.
                for _, row in plans:
                    unit = Path(row['path'])
                    if reason := ('git-lends-objects' if References.key(unit) in lenders else
                                  'git-lending-unverified' if blind and unit in visible else None):
                        row['reasons'].append(reason)
                        row['git_reason'] = '; '.join(filter(None, (row['git_reason'], reason)))
            candidates = sorted(((tree, row) for tree, row in plans if apply and row['kind'] and not row['reasons']),
                                key=lambda pair: (pair[1]['kind'] != 'hook-state', -pair[1]['allocated_bytes']))
            for index, (tree, row) in enumerate(candidates):
                if report['apply_refused']:
                    break
                if time.monotonic() - start >= 1800:
                    report['deferred_units'] = len(candidates) - index
                    break
                try:
                    row['reasons'] = apply_one(local, state, stage, tree, row, policy, config_path, approved,
                                               approval_path, units | staged | restored, report, cache, allowed)
                except BlockingIOError:
                    row['reasons'].append('hook-lock-busy')
                except ShallowUnpushed:
                    row['git_reason'] = 'git-shallow-unpushed'
                    row['reasons'].append('git-shallow-unpushed')
                except ERRORS as exc:
                    row['reasons'].append('apply-error')
                    report['errors'].append(f"{row['path']}: {exc}")
            if apply:
                if not args.metadata_only:
                    purge_retained(local, stage, plans, cache, approved, config_path, approval_path,
                                   units | staged | restored, report, allowed, now, start + 1800)
                    observe(report, 'dedupe', lambda: dedupe_retained(
                        state, fd, plans, cache, approved, config_path, approval_path, units | staged | restored,
                        report, now, min(start + 1800, time.monotonic() + 120)))
                remaining, _ = stage.leftovers(False, None)
                report['stage_leftovers'] = remaining + recover_dedupe(fd, state, None, False)
    except ERRORS as exc:
        report['errors'].append(str(exc))
    summarize(report, state, previous if isinstance(previous, dict) else {})
    report['elapsed_seconds'] = round(time.monotonic() - start, 3)
    observe(report, 'report', lambda: atomic_report(destination, report))
    for key in ('would_delete_by_kind', 'kept_by_reason'):
        print(key + ': ' + ', '.join(f'{k}={v/1024**3:.3f} GiB' for k, v in report['summary'][key].most_common()))
    print(' '.join(f'git_{field}={sum(row[field] or 0 for row in report["deletions"])}'
                   for field in ('modified_files', 'untracked_files')))
    print(f'bundle_bytes={report["summary"]["bundle_bytes"]} deferred_units={report["deferred_units"]}')
    pending = len(report['stage_leftovers'])
    if pending:
        print(f'stage_leftovers={pending}')
    print(f"Dung lượng riêng trên APFS; {report['elapsed_seconds']:.2f}s; {destination}")
    if report['budget']['changed'] and (report['budget']['outside_keep_over'] or report['budget']['free_under']):
        print('Cảnh báo: ngân sách lưu trữ vừa đổi.')
    return int(bool(report['errors'] or args.apply and (pending or report['apply_refused'])))
