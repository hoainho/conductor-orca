"""Event-driven subscription continuation for enrolled local Orca @implement tasks."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager

from .common import load_policy

PRIMARY = 'devin/claude-sonnet-5-5:high'
BACKUP = 'openai-codex/gpt-6.2-sol:high'
BOOTSTRAP = 'Before any other tool, call quota_checkpoint. If unavailable or blocked, do not write.'
SUCCESS = {'stop', 'toolUse', 'length'}
TEST_STATES = ('not run', 'running', 'passed', 'failed', 'blocked', 'baseline passed')
QUOTA = re.compile(r'\b(?:usage limit|quota (?:exhausted|exceeded)|weekly limit|all eligible accounts are quota-exhausted)\b', re.I)


class Unavailable(RuntimeError):
    """An external effect has no usable receipt."""


def selector(message, effort):
    return f'{message.get("provider")}/{message.get("model")}:{effort}'


def served(message, effort):
    return (selector(message, effort) == BACKUP and message.get('api') == 'openai-codex-responses'
            and message.get('stopReason') in SUCCESS)


def quota(message):
    code = str(message.get('errorId', '')).lower().replace('-', '_')
    return code in {'usage_limit', 'usage_preflight', 'quota_exhausted'} or bool(
        QUOTA.search(str(message.get('errorMessage', ''))))


def evidence(rows, terminal):
    """Only a known native quota transition followed by a served response is a switch."""
    found, pending, last, effort = [], None, None, None
    last_served = None
    for entry in rows:
        kind = entry.get('type')
        if kind == 'thinking_level_change':
            effort = entry.get('thinkingLevel')
        elif kind == 'model_change':
            fallback = entry.get('fallback') or {}
            reason = fallback.get('reason', '')
            cause = fallback.get('trigger')
            pending = None
            if (entry.get('role') == 'fallback' and entry.get('resolvedModelIsFallback') is True
                    and fallback.get('from') == PRIMARY and entry.get('model') == BACKUP.rsplit(':', 1)[0]):
                if cause == 'usage-preflight' and re.search(r'quota|reserve', str(reason), re.I):
                    pending = (entry['id'], 'reserve/quota preflight')
                elif cause == 'request-error' and QUOTA.search(str(reason)):
                    pending = (entry['id'], 'provider quota exhausted')
        elif kind == 'message':
            msg = entry.get('message') or {}
            if msg.get('role') != 'assistant':
                continue
            last = (entry['id'], msg, effort)
            if served(msg, effort):
                if pending and last_served != BACKUP:
                    ident, reason = pending
                    found.append(dict(id=ident, response=entry['id'], kind='switched', reason=reason))
                pending = None
                last_served = BACKUP
            elif (selector(msg, effort) == PRIMARY and msg.get('api') == 'devin-agent'
                    and msg.get('stopReason') in SUCCESS):
                last_served = PRIMARY
    if terminal and last:
        ident, msg, effort = last
        if (msg.get('timestamp') == terminal
                and msg.get('stopReason') == 'error' and selector(msg, effort) == PRIMARY
                and msg.get('retryRecovery') is None and quota(msg)):
            found.append(dict(id=ident, kind='exhausted', reason='provider quota exhausted'))
    return found


def read_state(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def save(path, state):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(state, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def edit_state(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield read_state(path)


def continue_attempt(path, state, event, orca):
    binding = state['binding']
    boundary = False
    for observed in state['events'].values():
        if observed['id'] == event['id']:
            boundary = True
        if boundary and observed['kind'] == 'switched':
            return 'in-session'
    handoff = state.setdefault('handoff', {})
    if handoff.get('successor'):
        return 'handoff-started'
    current = orca.latest(binding)
    if current:
        if handoff.get('launch_intent') and current.get('retryOfDispatchId') == binding['dispatch']:
            handoff['successor'] = current['id']
            save(path, state)
            return 'handoff-started'
        return 'different-attempt'
    if handoff.get('launch_intent'):
        return 'launch-unconfirmed'
    if not orca.eligible(binding):
        return 'waiting-quota'
    if not orca.terminal_quota(binding, state, event):
        return 'quota-no-longer-terminal'
    if not orca.prepared(binding):
        return 'bootstrap-not-prepared'
    if not orca.exited(binding):
        if not handoff.get('stop_intent'):
            handoff['stop_intent'] = True
            save(path, state)
            try:
                orca.stop(binding)
            except Unavailable:
                pass  # reconciliation below requires physical exit, not the stop RPC's acceptance
        if not orca.exited(binding):
            return 'stop-unconfirmed'
    checkpoint = orca.checkpoint(binding)
    handoff.update(checkpoint=checkpoint, launch_intent=True)
    save(path, state)  # the successor's pre-write hook can read it before the launch returns
    try:
        handoff['successor'] = orca.launch(binding)
        save(path, state)
        return 'handoff-started'
    except Unavailable:
        return 'launch-unconfirmed'  # never issue a new launch after an ambiguous acceptance


def deliver_notice(path, state, event, orca):
    binding = state['binding']
    key = f'{binding["dispatch"]}:{event["id"]}'
    notice = event.setdefault('notice', {})
    if notice.get('delivered'):
        return {'status': 'delivered'}
    checkpoint = state.get('handoff', {}).get('checkpoint') if event['kind'] == 'handoff' else None
    continuation = (f'continued via {event["successor"]} at {checkpoint["head"]} '
                    f'(dirty digest {checkpoint["dirty"]}, tests: {checkpoint["tests"]})'
                    if checkpoint else f'continued in {binding["dispatch"]} (response {event["response"]})')
    text = (f'Item {binding["item"]} / {binding["task"]} · @implement: {PRIMARY} → {BACKUP}. '
            f'{event["reason"]}; {continuation}. No action required.')
    if not notice.get('item_event'):
        try:
            notice['item_event'] = orca.record(binding, key, text)
        except Unavailable:
            notice['retry'] = True
            save(path, state)
            return {'status': 'pending-item'}
        save(path, state)
    marker = f'[quota-switch:{key}]'
    try:
        delivered, turn = orca.read_fyi(binding, marker, notice.get('turn'))
    except Unavailable:
        delivered, turn = False, None
    if delivered:
        notice.update(retry=False, delivered=True)
        save(path, state)
        return {'status': 'delivered'}
    notice['retry'] = True
    if not turn:
        save(path, state)
        return {'status': 'pending-fyi'}
    notice['turn'] = turn
    save(path, state)
    return {'status': 'publish-fyi', 'text': f'{text} {marker}'}


def run(args, cwd=None, check=True):
    try:
        proc = subprocess.run(args, cwd=cwd, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable(f'{Path(args[0]).name}: {type(exc).__name__}') from None
    if check and proc.returncode:
        raise Unavailable(f'{Path(args[0]).name}: exit {proc.returncode}')
    return proc


def git(cwd, *args):
    return run(['git', '--no-optional-locks', '-C', cwd, *args]).stdout


def snapshot(binding, cwd):
    base = binding['base']
    git(cwd, 'merge-base', '--is-ancestor', base, 'HEAD')
    head = git(cwd, 'rev-parse', 'HEAD').decode().strip()
    status = git(cwd, 'status', '--porcelain=v2', '-z', '--ignore-submodules=none', '--untracked-files=all')
    records = iter(status.split(b'\0'))
    for record in records:
        kind = record[:1]
        if kind in (b'1', b'2', b'u'):
            submodule = record.split(b' ', 3)[2]
            if submodule.startswith(b'S') and submodule[2:] != b'..':
                raise Unavailable('cannot checkpoint dirty nested submodule')
        if kind == b'2':
            next(records, None)  # the original rename path is a separate NUL record
    pieces = hashlib.sha256()

    def add(data):
        pieces.update(len(data).to_bytes(8, 'big'))
        pieces.update(data)

    for index in ((), ('--cached',)):
        add(git(cwd, 'diff', '--no-ext-diff', '--no-textconv', '--binary', '--ignore-submodules=none', *index))
    untracked = git(cwd, 'ls-files', '-z', '--others', '--exclude-standard')
    add(untracked)
    for entry in untracked.split(b'\0')[:-1]:
        file = Path(cwd) / os.fsdecode(entry)
        mode = file.lstat().st_mode
        add(str(mode).encode())
        if stat.S_ISLNK(mode):
            add(os.fsencode(os.readlink(file)))
        elif stat.S_ISREG(mode):
            with file.open('rb') as data:
                add(hashlib.file_digest(data, 'sha256').digest())
        else:
            raise Unavailable('cannot checkpoint non-file untracked entry')
    return dict(base=base, head=head, dirty=pieces.hexdigest(), next=binding['next'], tests=binding['tests'], pr=binding['pr'])


class Orca:
    def __init__(self, toolkit, health):
        self.cli = os.environ.get('ORCA_CLI_COMMAND') or 'orca'
        self.toolkit, self.health = toolkit, health

    def call(self, *args):
        reply = run([self.cli, *args, '--json'], check=False)
        try:
            data = json.loads(reply.stdout)
            if reply.returncode == 0 and data.get('ok') is True:
                return data['result']
            code = (data.get('error') or {}).get('code')
        except (ValueError, KeyError, AttributeError):
            code = None
        raise Unavailable(f'{args[0]} {args[1]}: {code or "no receipt"}')

    def worker(self, dispatch):
        return self.call('orchestration', 'worker-show', '--dispatch', dispatch, '--full')

    def item(self, item):
        return self.call('bot', 'item', 'show', str(item))

    def bound(self, binding):
        worker = self.worker(binding['dispatch'])
        ctx, work = worker['dispatch'], worker['worker']
        found = self.item(binding['item'])['item']
        launch = work['startOptions']['launch']['effective']
        if (ctx['id'], ctx['taskId'], ctx['runId'], work['worktreeId'], found['uid'], found['chat']['id']) != (
                binding['dispatch'], binding['task'], binding['run'], binding['worktree'], binding['item_uid'], binding['chat']):
            raise Unavailable('Orca binding changed')
        if (ctx.get('hostScope', {}).get('kind') != 'local' or launch.get('agent') != 'omp'
                or launch.get('model') != '@implement' or launch.get('effort') not in (None, 'high')
                or not any(link.get('kind') == 'dispatch' and link.get('ref') == ctx['id'] for link in found['links'])):
            raise Unavailable('dispatch is not an enrolled local @implement writer on this Item')
        return worker

    def terminal_quota(self, binding, state, event):
        source = state.get('sessions', {}).get('source')
        if not source:
            return False
        rows = journal(source['file'], binding['cwd'])
        last = next((r for r in reversed(rows) if r.get('type') == 'message'
                     and r.get('message', {}).get('role') in ('user', 'assistant')), {})
        return (last.get('id') == event['id']
                and any(e['id'] == event['id'] for e in evidence(rows, event['terminal'])))

    def latest(self, binding):
        ctx = self.call('orchestration', 'dispatch-show', '--task', binding['task'], '--full')['dispatch']
        return ctx if ctx and ctx['id'] != binding['dispatch'] else None

    def preflight(self, binding):
        run([self.toolkit / 'bin/policy-check', '--json'])
        run([self.toolkit / 'bin/alias-guard', binding['profile'], binding['cwd']])
        policy = load_policy()
        profile = policy['profiles'].get(binding['profile'], {})
        allowed = profile.get('providers_allowed') or ()
        providers = policy['providers']['providers']
        if profile.get('status') != 'active' or any(
                route not in allowed or 'implement' not in providers[route]['allowed_roles']
                for route in ('devin', 'openai-codex')):
            raise Unavailable('subscription routes are not approved for this profile and role')

    def eligible(self, binding):
        self.preflight(binding)
        if (Path.home() / '.omp/agent/extensions/quota-continuation.ts').resolve() != (
                self.toolkit / 'ops/quota-continuation.ts').resolve():
            raise Unavailable('successor bootstrap extension is not installed')
        pick = run([self.health / 'bin/pick', binding['profile'], 'implement', '--json'], check=False)
        return pick.returncode == 0 and json.loads(pick.stdout).get('selector') == BACKUP

    def prepared(self, binding):
        tasks = self.call('orchestration', 'task-list', '--run', binding['run'], '--full')['tasks']
        target = next((task for task in tasks if task['id'] == binding['task']), {})
        return BOOTSTRAP in (target.get('spec') or '')

    def exited(self, binding):
        worker = self.bound(binding)
        return (worker['dispatch'].get('capabilityRevokedAt') is not None
                and worker['projection']['liveness'].get('verdict') == 'exited'
                and worker['projection']['liveness'].get('source') == 'execution_host'
                and self.no_helpers(binding))


    def no_helpers(self, binding):
        page = self.call('orchestration', 'worker-list', '--run', binding['run'], '--limit', '100', '--full')
        current = self.latest(binding)
        successor = current['id'] if current and current.get('retryOfDispatchId') == binding['dispatch'] else None
        for w in page['workers']:
            if w['dispatchId'] in (binding['dispatch'], successor):
                continue
            projection = w['projection']
            parent = projection.get('parent') or {}
            if (parent.get('dispatchId') == binding['dispatch']
                    or projection['workspace'].get('id') == binding['worktree']):
                if projection['liveness'].get('verdict') != 'exited':
                    return False
        return not page['page'].get('nextCursor')

    def stop(self, binding):
        if not self.no_helpers(binding):
            raise Unavailable('additional writer or helper ownership is unresolved')
        return self.call('orchestration', 'worker-stop', '--dispatch', binding['dispatch'], '--full')

    def checkpoint(self, binding):
        return snapshot(binding, binding['cwd'])

    def launch(self, binding):
        result = self.call('orchestration', 'worker-start', '--task', binding['task'], '--run', binding['run'],
                           '--retry-of', binding['dispatch'], '--worktree', 'id:' + binding['worktree'],
                           '--agent', 'omp', '--model', '@implement', '--effort', 'high', '--item',
                           str(binding['item']), '--full')
        receipt = result.get('worker') or result
        dispatch = receipt.get('dispatchId')
        if not dispatch or dispatch == binding['dispatch']:
            raise Unavailable('no distinct successor receipt')
        return dispatch

    def wake(self, binding, key, generation):
        # This private Run mail only points to local state. It is not the owner FYI.
        subject = 'Subscription continuation event'
        body = f'Item {binding["item"]}, dispatch {binding["dispatch"]}; receipt {key}/{generation}.'
        inbox = self.call('orchestration', 'inbox', '--terminal', f'run:{binding["run"]}',
                          '--limit', '100', '--full')
        for message in inbox['messages']:
            if (message.get('subject'), message.get('body'), message.get('type')) == (subject, body, 'status'):
                payload = json.loads(message.get('payload') or '{}')
                if (payload.get('taskId'), payload.get('dispatchId')) == (binding['task'], binding['dispatch']):
                    return message['id']
        result = self.call('orchestration', 'send', '--to', f'run:{binding["run"]}', '--type', 'status',
                           '--subject', subject, '--body', body,
                           '--task-id', binding['task'], '--dispatch-id', binding['dispatch'])
        if not result.get('messageId'):
            raise Unavailable('no Run wake receipt')
        return result['messageId']

    def record(self, binding, key, text):
        marker = f'[quota-receipt:{key}]'
        item = self.item(binding['item'])
        if item['item']['uid'] != binding['item_uid']:
            raise Unavailable('Item identity changed')
        for event in item['events']:
            if (event.get('kind') == 'commented' and marker in event.get('data', {}).get('text', '')
                    and event.get('actor', {}).get('chatId') == binding['chat']):
                return event['id']
        self.call('bot', 'item', 'comment', str(binding['item']), '--text', f'{text} {marker}')
        # Some Orca versions return the item rather than the appended event.
        for event in self.item(binding['item'])['events']:
            if (event.get('kind') == 'commented' and marker in event.get('data', {}).get('text', '')
                    and event.get('actor', {}).get('chatId') == binding['chat']):
                return event['id']
        raise Unavailable('no persisted Item receipt')

    def read_fyi(self, binding, marker, previous_turn):
        chat = self.call('agent', 'read', 'orca_session_id:' + binding['chat'], '--limit', '100')
        if chat.get('source') != 'chat':
            raise Unavailable('no source chat transcript')
        if any(e.get('role') == 'assistant' and marker in e.get('text', '') for e in chat['entries']):
            return True, None
        turns = [hashlib.sha256(e['text'].encode()).hexdigest() for e in chat['entries']
                 if e.get('role') == 'user' and isinstance(e.get('text'), str)]
        # Only retry from a different turn if the old turn is still in view; absence in truncated history is not proof.
        return False, (turns[-1] if turns and (not previous_turn or
                      (previous_turn in turns and previous_turn != turns[-1])) else None)


def state_path(root, cwd):
    return root / (hashlib.sha256(str(Path(cwd).resolve()).encode()).hexdigest() + '.json')


def journal(file, cwd):
    file = Path(file)
    if not file.is_file() or file.suffix != '.jsonl':
        raise Unavailable('OMP journal unavailable')
    with file.open('rb') as source:
        rows = [json.loads(line) for line in source if line.endswith(b'\n')]
    header = next((entry for entry in rows if entry.get('type') == 'session'), {})
    if header.get('cwd') != cwd or header.get('parentSession'):
        raise Unavailable('OMP journal is not the local root session')
    return [header, *(row for row in rows if row.get('type') != 'session')]


def worker_session(worker):
    incarnation = worker['dispatch'].get('processIncarnation') or ''
    return incarnation.removeprefix('structured:') if incarnation.startswith('structured:') else None


def observe(path, state, orca, file, session, terminal):
    binding = state['binding']
    old = orca.bound(binding)
    if session == worker_session(old):
        route = 'source'
    else:
        current = orca.latest(binding)
        if not current or current.get('retryOfDispatchId') != binding['dispatch'] or not state.get('handoff', {}).get('launch_intent'):
            return
        successor = orca.worker(current['id'])
        if session != worker_session(successor) or successor['worker']['worktreeId'] != binding['worktree']:
            return
        route = 'successor'
    rows = journal(file, binding['cwd'])
    source = dict(id=rows[0]['id'], file=str(Path(file).resolve()))
    sessions = state.setdefault('sessions', {})
    if sessions.setdefault(route, source) != source:
        raise Unavailable('OMP session changed under enrolled dispatch')
    events = state['events']
    if route == 'source':
        for event in evidence(rows, terminal):
            if event['kind'] == 'exhausted':
                event['terminal'] = terminal
            events.setdefault(event['id'], event)
    else:
        confirmed = read_state(path.with_suffix('.checkpoint'))
        if confirmed and confirmed['session'] == session and confirmed['dispatch'] == current['id']:
            key = 'handoff-' + current['id']
            events.setdefault(key, dict(id=key, response=confirmed['response'], kind='handoff', successor=current['id'],
                                        reason='provider quota exhausted; old writer exited'))
    save(path, state)  # preserve evidence even when Orca mail fails
    generation = next((row['id'] for row in reversed(rows) if row.get('id')), source['id'])
    for event in events.values():
        if not event.get('wake') or (event.get('notice', {}).get('retry') and event.get('generation') != generation):
            pending = event.setdefault('pending_generation', generation)
            save(path, state)
            try:
                event['wake'] = orca.wake(binding, event['id'], pending)
            except Unavailable:
                continue
            event['generation'] = event.pop('pending_generation')
            save(path, state)


def bootstrap(state, orca, session, file):
    if not state:
        raise Unavailable('dispatch enrollment is not available')
    binding = state['binding']
    old = orca.bound(binding)
    if session == worker_session(old) and not state.get('handoff', {}).get('launch_intent'):
        return {'status': 'initial'}
    handoff = state.get('handoff', {})
    current = orca.latest(binding)
    if not handoff.get('launch_intent') or not current or current.get('retryOfDispatchId') != binding['dispatch']:
        raise Unavailable('no verified handoff attempt')
    successor = orca.worker(current['id'])
    launch = successor['worker']['startOptions']['launch']['effective']
    if (session != worker_session(successor) or successor['worker']['worktreeId'] != binding['worktree']
            or launch.get('agent') != 'omp' or launch.get('model') != '@implement' or launch.get('effort') != 'high'
            or not orca.exited(binding)):
        raise Unavailable('successor/stop receipt mismatch')
    rows = journal(file, binding['cwd'])
    effort = next((r.get('thinkingLevel') for r in reversed(rows) if r.get('type') == 'thinking_level_change'), None)
    latest = next((r for r in reversed(rows) if r.get('type') == 'message'
                   and r.get('message', {}).get('role') == 'assistant'), {})
    if not served(latest.get('message', {}), effort) or orca.checkpoint(binding) != handoff['checkpoint']:
        raise Unavailable('serving route or checkpoint differs from handoff evidence')
    return {'status': 'verified', 'checkpoint': handoff['checkpoint'],
            'proof': dict(session=session, dispatch=current['id'], response=latest['id'])}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--toolkit', type=Path, required=True)
    p.add_argument('--health', type=Path, required=True)
    p.add_argument('--cwd', required=True)
    sub = p.add_subparsers(dest='action', required=True)
    enroll = sub.add_parser('enroll')
    for name in ('dispatch', 'profile', 'base', 'next'):
        enroll.add_argument('--' + name, required=True)
    enroll.add_argument('--tests', required=True, choices=TEST_STATES)
    enroll.add_argument('--item', type=int, required=True)
    enroll.add_argument('--pr', type=int, default=0)
    for name in ('observe', 'bootstrap'):
        action = sub.add_parser(name)
        action.add_argument('--session', required=True)
        action.add_argument('--journal', required=True)
        if name == 'observe':
            action.add_argument('--terminal', type=int)
    drain = sub.add_parser('drain')
    drain.add_argument('--dispatch', required=True)
    a = p.parse_args(argv)
    path = state_path(a.state, a.cwd)
    orca = Orca(a.toolkit, a.health)
    try:
        if a.action == 'bootstrap':
            result = bootstrap(read_state(path), orca, a.session, a.journal)
            proof = result.pop('proof', None)
            if proof:
                save(path.with_suffix('.checkpoint'), proof)
            print(json.dumps(result))
            return 0
        with edit_state(path) as state:
            if a.action == 'enroll':
                worker = orca.worker(a.dispatch)
                item = orca.item(a.item)['item']
                worktree = worker['worker']['worktreeId']
                ctx = worker['dispatch']
                binding = dict(dispatch=a.dispatch, profile=a.profile, item=a.item, item_uid=item['uid'],
                               chat=item['chat']['id'], task=ctx['taskId'], run=ctx['runId'], worktree=worktree,
                               cwd=str(Path(a.cwd).resolve()), base=a.base, next=a.next, tests=a.tests, pr=a.pr)
                if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', a.base):
                    raise Unavailable('base must be a full commit ID')
                if not worktree.endswith('::' + binding['cwd']):
                    raise Unavailable('worktree does not match dispatch')
                if os.environ.get('ORCA_AGENT_SESSION_ID', '').removeprefix('orca_session_id:') != binding['chat']:
                    raise Unavailable('enroll from the owning Item chat')
                orca.bound(binding)
                orca.preflight(binding)
                if not orca.prepared(binding):
                    raise Unavailable('original Task spec must include the pre-write bootstrap')
                if state:
                    original = state['binding']
                    if (state.get('handoff', {}).get('stop_intent') or state.get('handoff', {}).get('launch_intent')
                            or any(original[k] != binding[k] for k in binding if k not in ('next', 'tests', 'pr'))):
                        raise Unavailable('cannot replace the enrolled writer or change a fenced checkpoint')
                    state['binding'] = binding
                save(path, state or dict(binding=binding, events={}))
            elif state and a.action == 'observe':
                observe(path, state, orca, a.journal, a.session, a.terminal)
            elif state and a.action == 'drain':
                binding = state['binding']
                if a.dispatch != binding['dispatch'] or os.environ.get('ORCA_AGENT_SESSION_ID', '').removeprefix('orca_session_id:') != binding['chat']:
                    raise Unavailable('drain from the owning Item chat for the exact enrolled dispatch')
                orca.bound(binding)
                results = []
                for event in state['events'].values():
                    if event['kind'] == 'exhausted':
                        try:
                            status = continue_attempt(path, state, event, orca)
                        except Unavailable:
                            status = 'recovery-unavailable'
                        results.append({'status': status})
                        if status not in ('in-session', 'handoff-started', 'quota-no-longer-terminal'):
                            try:
                                orca.record(binding, f'{binding["dispatch"]}:{event["id"]}:{status}',
                                            f'Item {binding["item"]} / {binding["task"]} · @implement paused: '
                                            f'{status}. Do not start another writer; independent lanes are unchanged.')
                            except Unavailable:
                                event.setdefault('notice', {})['retry'] = True
                                save(path, state)
                for event in state['events'].values():
                    if event['kind'] in ('switched', 'handoff'):
                        results.append(deliver_notice(path, state, event, orca))
                print(json.dumps(results))
            elif a.action == 'drain':
                raise Unavailable('unknown enrollment')
        return 0
    except (Unavailable, OSError, ValueError, KeyError) as exc:
        print(str(exc) if isinstance(exc, Unavailable) else f'invalid evidence: {type(exc).__name__}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
