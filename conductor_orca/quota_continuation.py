"""Event-driven subscription continuation for enrolled local Orca @implement tasks."""
import argparse
import fcntl
import hashlib
import json
import ctypes
import os
from pathlib import Path
import re
import pwd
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
CALLER_KEYS = ('ORCA_AGENT_SESSION_ID', 'ORCA_AGENT_SESSION_SPAWN_TOKEN')
LOCAL_CLI = '/Applications/Orca.app/Contents/Resources/bin/orca'
SYSTEM_PATH = '/usr/bin:/bin:/usr/sbin:/sbin'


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


def ancestry(rows, leaf=None):
    """Return a single native branch. No inferred branch when the runtime did not attest a leaf."""
    indexed = {}
    previous = None
    linear = True
    for row in rows:
        if row.get('type') == 'session':
            continue
        ident, parent = row.get('id'), row.get('parentId')
        if (not isinstance(ident, str) or ident in indexed or 'parentId' not in row
                or (parent is not None and parent not in indexed)):
            raise Unavailable('ambiguous OMP journal ancestry')
        linear = linear and parent == previous
        indexed[ident] = row
        previous = ident
    if leaf is None:
        return list(indexed.values()) if linear else []
    if leaf not in indexed:
        raise Unavailable('runtime leaf is missing from the native journal')
    branch = []
    while leaf is not None:
        entry = indexed[leaf]
        branch.append(entry)
        leaf = entry['parentId']
    return branch[::-1]


def evidence(rows, terminal):
    """Only a known native quota transition followed by a served response is a switch."""
    if any('parentId' in row for row in rows):
        rows = ancestry(rows)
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
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'r', encoding='utf-8') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Unavailable('quota state is not a private regular file')
        return json.load(stream)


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
    directory = path.parent.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise Unavailable('quota state directory must be private to the local user')
    fd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield read_state(path)


def continue_attempt(path, state, event, orca):
    binding = state['binding']
    if event['kind'] == 'switched' or event['id'] in state.get('recovered', ()):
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


def run(args, cwd=None, check=True, env=None):
    try:
        proc = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable(f'{Path(args[0]).name}: {type(exc).__name__}') from None
    if check and proc.returncode:
        raise Unavailable(f'{Path(args[0]).name}: exit {proc.returncode}')
    return proc


def git(cwd, *args):
    return run(['/usr/bin/git', '--no-optional-locks', '-C', cwd, *args],
               env=process_env()).stdout


def snapshot(binding, cwd):
    base = binding['base']
    git(cwd, 'merge-base', '--is-ancestor', base, 'HEAD')
    head = git(cwd, 'rev-parse', 'HEAD').decode().strip()
    ref = run(['/usr/bin/git', '--no-optional-locks', '-C', cwd, 'symbolic-ref', '-q', 'HEAD'],
              env=process_env(), check=False)
    if ref.returncode not in (0, 1):
        raise Unavailable('cannot identify checkout branch')
    branch = ref.stdout.decode().strip() if ref.returncode == 0 else None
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
    return dict(base=base, head=head, branch=branch, dirty=pieces.hexdigest(),
                next=binding['next'], tests=binding['tests'], pr=binding['pr'])


def process_env():
    home = pwd.getpwuid(os.getuid()).pw_dir
    return {'HOME': home, 'PATH': f'{home}/.local/bin:{home}/.bun/bin:/opt/homebrew/bin:{SYSTEM_PATH}',
            'LANG': 'en_US.UTF-8'}


class Orca:
    def __init__(self, toolkit, health, profile=None, runtime=None):
        self.cli = LOCAL_CLI
        self.toolkit, self.health = toolkit, health
        self.profile, self.runtime = profile, runtime

    def caller(self, expected):
        if not all(os.environ.get(key) for key in CALLER_KEYS):
            raise Unavailable('Orca launch credentials are missing')
        status = self.call('status')
        caller = status.get('caller') or {}
        runtime = status.get('runtime') or {}
        ident = str(caller.get('orcaSessionId', '')).removeprefix('orca_session_id:')
        if (caller.get('live') is not True or ident != expected or not expected
                or status.get('target', {}).get('kind') != 'local' or not runtime.get('runtimeId')):
            raise Unavailable('the local Orca runtime did not authenticate the exact caller')
        if self.runtime and self.runtime != runtime['runtimeId']:
            raise Unavailable('local Orca runtime incarnation changed')
        self.runtime = runtime['runtimeId']
        return self.runtime

    def call(self, *args):
        env = process_env()
        env.update({key: os.environ[key] for key in CALLER_KEYS if key in os.environ})
        if self.profile:
            env['ORCA_USER_DATA_PATH'] = self.profile
        reply = run([self.cli, *args, '--environment', 'local', '--json'], check=False, env=env)
        try:
            data = json.loads(reply.stdout)
            if reply.returncode == 0 and data.get('ok') is True:
                if self.runtime and (data.get('_meta') or {}).get('runtimeId') != self.runtime:
                    raise Unavailable('Orca receipt was not issued by the enrolled runtime')
                return data['result']
            code = (data.get('error') or {}).get('code')
        except (ValueError, KeyError, AttributeError):
            code = None
        command = ' '.join(args[:2])
        raise Unavailable(f'{command}: {code or "no receipt"}')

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
        if worker_session(worker) != binding['source_session']:
            raise Unavailable('enrolled source incarnation changed')
        if (ctx.get('hostScope', {}).get('kind') != 'local' or launch.get('agent') != 'omp'
                or launch.get('model') != '@implement' or launch.get('effort') not in (None, 'high')
                or not any(link.get('kind') == 'dispatch' and link.get('ref') == ctx['id'] for link in found['links'])):
            raise Unavailable('dispatch is not an enrolled local @implement writer on this Item')
        return worker

    def terminal_quota(self, binding, state, event):
        source = state.get('sessions', {}).get('source')
        if not source:
            return False
        rows, tail = read_native(source, binding['cwd'])
        if tail != source['tail'] or event['id'] != source.get('terminal_id'):
            return False  # a newer turn or append requires current hook evidence
        last = next((r for r in reversed(rows) if r.get('type') == 'message'
                     and r.get('message', {}).get('role') in ('user', 'assistant')), {})
        return (last.get('id') == event['id']
                and any(e['id'] == event['id'] for e in evidence(rows, event['terminal'])))

    def latest(self, binding):
        ctx = self.call('orchestration', 'dispatch-show', '--task', binding['task'], '--full')['dispatch']
        if ctx and ctx.get('runId') != binding['run']:
            raise Unavailable('latest attempt belongs to a different Run')
        return ctx if ctx and ctx['id'] != binding['dispatch'] else None

    def preflight(self, binding):
        env = process_env()
        run([self.toolkit / 'bin/policy-check', '--json'], env=env)
        run([self.toolkit / 'bin/alias-guard', binding['profile'], binding['cwd']], env=env)
        policy = load_policy(os.path.join(env['HOME'], '.orca', 'bots', 'nho', 'policy'))
        profile = policy['profiles'].get(binding['profile'], {})
        allowed = profile.get('providers_allowed') or ()
        providers = policy['providers']['providers']
        if profile.get('status') != 'active' or any(
                route not in allowed or 'implement' not in providers[route]['allowed_roles']
                for route in ('devin', 'openai-codex')):
            raise Unavailable('subscription routes are not approved for this profile and role')

    def eligible(self, binding):
        self.preflight(binding)
        if not self.adapter_installed():
            raise Unavailable('successor bootstrap extension is not installed')
        pick = run([self.health / 'bin/pick', binding['profile'], 'implement', '--json'],
                   env=process_env(), check=False)
        return pick.returncode == 0 and json.loads(pick.stdout).get('selector') == BACKUP

    def adapter_installed(self):
        extension = Path(process_env()['HOME']) / '.omp/agent/extensions/quota-continuation.ts'
        return extension.is_file() and extension.resolve() == (self.toolkit / 'ops/quota-continuation.ts').resolve()

    def prepared(self, binding):
        tasks = self.call('orchestration', 'task-list', '--run', binding['run'], '--full')['tasks']
        target = next((task for task in tasks if task['id'] == binding['task']), {})
        return BOOTSTRAP in (target.get('spec') or '').splitlines()

    def exited(self, binding):
        worker = self.bound(binding)
        return (worker['dispatch'].get('capabilityRevokedAt') is not None
                and worker['projection']['liveness'].get('verdict') == 'exited'
                and worker['projection']['liveness'].get('source') == 'execution_host'
                and self.no_helpers(binding))

    def retired(self, binding, candidate=None):
        worker = self.bound(binding)
        liveness = worker['projection']['liveness']
        if (worker['dispatch'].get('status') not in ('completed', 'failed', 'stopped')
                or (liveness.get('verdict'), liveness.get('source')) != ('exited', 'execution_host')):
            return False
        if candidate:
            incoming = self.bound(candidate)
            dispatch, live = incoming['dispatch'], incoming['projection']['liveness']
            if (candidate['worktree'] != binding['worktree'] or candidate['task'] == binding['task']
                    or candidate['source_session'] == binding['source_session']
                    or dispatch.get('retryOfDispatchId') or dispatch.get('capabilityRevokedAt') is not None
                    or dispatch.get('status') != 'dispatched'
                    or (live.get('verdict'), live.get('source')) != ('live', 'execution_host')
                    or not self.adapter_installed() or not self.prepared(candidate)):
                return False
        same_run = candidate if candidate and candidate['run'] == binding['run'] else None
        return self.no_helpers(binding, ignore_successor=False, candidate=same_run)

    def no_helpers(self, binding, ignore_successor=True, candidate=None):
        page = self.call('orchestration', 'worker-list', '--run', binding['run'], '--limit', '100', '--full')
        if page['page'].get('nextCursor'):
            return False
        current = self.latest(binding) if ignore_successor else None
        successor = current['id'] if current and current.get('retryOfDispatchId') == binding['dispatch'] else None
        candidate_seen = False
        for w in page['workers']:
            if w['dispatchId'] in (binding['dispatch'], successor):
                continue
            projection = w['projection']
            parent = projection.get('parent') or {}
            workspace = (projection.get('workspace') or {}).get('id')
            dispatch_id, task_id = parent.get('dispatchId'), parent.get('taskId')
            child = dispatch_id == binding['dispatch'] or task_id == binding['task']
            if candidate:
                child = child or dispatch_id == candidate['dispatch'] or task_id == candidate['task']
            live = projection['liveness']
            # Retirement may exempt one fresh, separately authenticated launch, never a helper/retry.
            if candidate and w['dispatchId'] == candidate['dispatch']:
                if (candidate_seen or child or workspace != candidate['worktree']
                        or (projection.get('dispatchId'), projection.get('taskId'), projection.get('runId'))
                        != (candidate['dispatch'], candidate['task'], candidate['run'])
                        or (live.get('verdict'), live.get('source')) != ('live', 'execution_host')):
                    return False
                candidate_seen = True
            elif child or workspace == binding['worktree'] or (not ignore_successor and workspace is None):
                if live.get('verdict') != 'exited' or (not ignore_successor and live.get('source') != 'execution_host'):
                    return False
        return not candidate or candidate_seen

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

    def wake(self, binding, key, generation, sender):
        # This private Run mail only points to local state. It is not the owner FYI.
        subject = 'Subscription continuation event'
        body = f'Item {binding["item"]}, dispatch {binding["dispatch"]}; receipt {key}/{generation}.'
        inbox = self.call('orchestration', 'inbox', '--terminal', f'run:{binding["run"]}',
                          '--limit', '100', '--full')
        for message in inbox['messages']:
            if ((message.get('subject'), message.get('body'), message.get('type')) == (subject, body, 'status')
                    and message.get('from_handle') == sender):
                payload = json.loads(message.get('payload') or '{}')
                if (payload.get('taskId'), payload.get('dispatchId')) == (binding['task'], binding['dispatch']):
                    return message['id']
        result = self.call('orchestration', 'send', '--to', f'run:{binding["run"]}', '--type', 'status',
                           '--subject', subject, '--body', body,
                           '--task-id', binding['task'], '--dispatch-id', binding['dispatch'], '--full')
        receipt = result.get('message') or {}
        if not receipt.get('id') or receipt.get('from_handle') != sender or receipt.get('to_handle') != f'run:{binding["run"]}':
            raise Unavailable('no exact Run wake receipt')
        return receipt['id']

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
    return root / (hashlib.sha256(str(Path(cwd).resolve()).encode()).hexdigest() + '.active')


def record_path(active, dispatch):
    if not re.fullmatch(r'ctx_[A-Za-z0-9]+', dispatch):
        raise Unavailable('invalid dispatch identifier')
    return active.with_suffix(f'.{dispatch}.json')


def authorize_enrollment(active, binding, session, orca):
    pointer = read_state(active)
    path = record_path(active, binding['dispatch'])
    state = read_state(path)
    if pointer and pointer['dispatch'] != binding['dispatch']:
        prior = read_state(record_path(active, pointer['dispatch']))
        if (not prior or session == pointer['session']
                or (binding['run'] == prior['binding']['run'] and session not in prior.get('guarded_candidates', ()))
                or not orca.retired(prior['binding'], binding)):
            raise Unavailable('previous writer exit or candidate fence is not proven')
    if state:
        original = state['binding']
        if (not pointer or pointer['dispatch'] != binding['dispatch']
                or any(state.get('handoff', {}).get(k) for k in ('stop_intent', 'launch_intent'))
                or any(original[k] != binding[k] for k in binding if k not in ('next', 'tests', 'pr'))):
            raise Unavailable('cannot reactivate old history or alter a fenced checkpoint')
        state['binding'] = binding
    save(path, state or dict(binding=binding, events={}))
    save(active, dict(dispatch=binding['dispatch'], role='implement', session=session))


def adapter_witness():
    """Read the native hook witness only from a direct child of the installed OMP executable."""
    if sys.platform != 'darwin' or sys.stdin.isatty():
        raise Unavailable('native OMP hook parent is not provable')
    parent = os.getppid()
    buf = ctypes.create_string_buffer(4096)
    libproc = ctypes.CDLL('/usr/lib/libproc.dylib')
    count = libproc.proc_pidpath(parent, buf, len(buf))
    binary = Path(process_env()['HOME']) / '.local/bin/omp'
    if count <= 0 or parent != os.getppid() or Path(os.fsdecode(buf.value)).resolve() != binary.resolve():
        raise Unavailable('native witness did not originate in the installed OMP process')
    mode = os.fstat(sys.stdin.fileno()).st_mode
    if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        raise Unavailable('native witness requires the adapter pipe')
    witness = json.loads(sys.stdin.buffer.read(16384))
    if parent != os.getppid() or not isinstance(witness, dict):
        raise Unavailable('native hook parent exited or witness is invalid')
    return witness


def read_native(proof, cwd):
    file = Path(proof['file'])
    if file.suffix != '.jsonl' or file != file.resolve():
        raise Unavailable('unexpected OMP journal path')
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or (str(info.st_dev), str(info.st_ino)) != (proof['device'], proof['inode'])):
            raise Unavailable('OMP journal was replaced')
        rows = [json.loads(line) for line in stream if line.endswith(b'\n')]
    if rows and rows[0].get('type') == 'title':
        rows.pop(0)
    if not rows:
        raise Unavailable('OMP journal header is missing')
    header, *rows = rows
    if (header.get('type'), header.get('id'), header.get('cwd'), bool(header.get('parentSession'))) != (
            'session', proof['id'], cwd, False):
        raise Unavailable('native OMP session identity changed')
    branch = ancestry(rows, proof['leaf']) if proof['leaf'] else []
    return branch, rows[-1]['id'] if rows else None


SOURCE_KEYS = ('session', 'dispatch', 'id', 'file', 'device', 'inode')


def bind_native(state, orca, worker, route, file, session, witness):
    if not witness or not all(isinstance(witness.get(key), str) and witness[key] for key in
                              ('id', 'file', 'device', 'inode', 'sequence')):
        raise Unavailable('native OMP journal has no authenticated hook witness')
    dispatch = worker['dispatch']['id']
    if (witness.get('session') != session or witness.get('file') != str(file)
            or worker_session(worker) != session):
        raise Unavailable('journal witness does not name the exact Orca process')
    orca.caller(session)
    proof = {**witness, 'dispatch': dispatch}
    sessions = state.setdefault('sessions', {})
    previous = sessions.get(route)
    if previous and any(previous[k] != proof[k] for k in SOURCE_KEYS):
        raise Unavailable('native journal changed under the same Orca incarnation')
    if previous and int(proof['sequence']) <= int(previous['sequence']):
        return None, []
    rows, proof['tail'] = read_native(proof, state['binding']['cwd'])
    sessions[route] = proof
    return proof, rows


def worker_session(worker):
    incarnation = worker['dispatch'].get('processIncarnation') or ''
    return incarnation.removeprefix('structured:') if incarnation.startswith('structured:') else None


def observe(path, state, orca, file, session, terminal, witness=None):
    binding = state['binding']
    old = orca.bound(binding)
    if session == worker_session(old):
        route = 'source'
        actor = old
    else:
        current = orca.latest(binding)
        if not current or current.get('retryOfDispatchId') != binding['dispatch'] or not state.get('handoff', {}).get('launch_intent'):
            return
        successor = orca.worker(current['id'])
        if not matches_successor(binding, current, successor, session):
            return
        actor = successor
        route = 'successor'
    source, rows = bind_native(state, orca, actor, route, file, session, witness)
    if source is None:
        return
    events = state['events']
    if route == 'source':
        current = evidence(rows, terminal)
        positions = {r['id']: i for i, r in enumerate(rows)}
        confirmed = [positions[e['response']] for e in current if e['kind'] == 'switched']
        state['recovered'] = [e['id'] for e in events.values() if e['kind'] == 'exhausted'
                              and e['id'] in positions and any(i > positions[e['id']] for i in confirmed)]
        for event in current:
            if event['kind'] == 'exhausted':
                event['terminal'] = terminal
                source['terminal_id'] = event['id']
            events.setdefault(event['id'], event)
    else:
        confirmed = read_state(path.with_suffix('.checkpoint'))
        if (confirmed and confirmed['session'] == session and confirmed['dispatch'] == current['id']
                and any(row['id'] == confirmed['response'] for row in rows)):
            key = 'handoff-' + current['id']
            events.setdefault(key, dict(id=key, response=confirmed['response'], kind='handoff', successor=current['id'],
                                        reason='provider quota exhausted; old writer exited'))
    save(path, state)  # preserve evidence even when Orca mail fails
    generation = source['leaf'] or source['id']
    for event in events.values():
        if not event.get('wake') or (event.get('notice', {}).get('retry') and event.get('generation') != generation):
            pending = event.setdefault('pending_generation', generation)
            save(path, state)
            try:
                event['wake'] = orca.wake(binding, event['id'], pending, actor['dispatch']['assigneeHandle'])
            except Unavailable:
                continue
            event['generation'] = event.pop('pending_generation')
            save(path, state)


def matches_successor(binding, current, successor, session):
    dispatch, worker = successor['dispatch'], successor['worker']
    launch = worker['startOptions']['launch']['effective']
    return (session == worker_session(successor) and worker['worktreeId'] == binding['worktree']
            and dispatch['id'] == current['id']
            and dispatch.get('taskId') == binding.get('task') and dispatch.get('runId') == binding.get('run')
            and dispatch.get('retryOfDispatchId') == binding['dispatch']
            and dispatch.get('hostScope', {}).get('kind') == 'local'
            and launch.get('agent') == 'omp' and launch.get('model') == '@implement'
            and launch.get('effort') == 'high')


def bootstrap(state, orca, session, file, witness=None):
    if not state:
        raise Unavailable('dispatch enrollment is not available')
    binding = state['binding']
    old = orca.bound(binding)
    if session == worker_session(old) and not any(
            state.get('handoff', {}).get(k) for k in ('stop_intent', 'launch_intent')):
        proof, _ = bind_native(state, orca, old, 'source', file, session, witness)
        if proof is None:
            raise Unavailable('stale source hook')
        return {'status': 'initial'}
    handoff = state.get('handoff', {})
    current = orca.latest(binding)
    if not handoff.get('launch_intent') or not current or current.get('retryOfDispatchId') != binding['dispatch']:
        raise Unavailable('no verified handoff attempt')
    successor = orca.worker(current['id'])
    if not matches_successor(binding, current, successor, session) or not orca.exited(binding):
        raise Unavailable('successor/stop receipt mismatch')
    proof, rows = bind_native(state, orca, successor, 'successor', file, session, witness)
    if proof is None:
        raise Unavailable('stale successor hook')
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
    enroll.add_argument('--orca-profile', type=Path)
    sub.add_parser('observe')
    sub.add_parser('bootstrap')
    drain = sub.add_parser('drain')
    drain.add_argument('--dispatch', required=True)
    a = p.parse_args(argv)
    active = state_path(a.state, a.cwd)
    try:
        witness = adapter_witness() if a.action in ('observe', 'bootstrap') else None
        with edit_state(active) as pointer:
            if a.action == 'enroll':
                profile = str(a.orca_profile.resolve(strict=True)) if a.orca_profile else None
                orca = Orca(a.toolkit.resolve(), a.health.resolve(), profile)
                chat = os.environ.get('ORCA_AGENT_SESSION_ID', '').removeprefix('orca_session_id:')
                runtime = orca.caller(chat)
                worker = orca.worker(a.dispatch)
                item = orca.item(a.item)['item']
                worktree = worker['worker']['worktreeId']
                ctx = worker['dispatch']
                session = worker_session(worker)
                binding = dict(dispatch=a.dispatch, profile=a.profile, item=a.item, item_uid=item['uid'],
                               chat=item['chat']['id'], task=ctx['taskId'], run=ctx['runId'], worktree=worktree,
                               cwd=str(Path(a.cwd).resolve()), base=a.base, next=a.next, tests=a.tests, pr=a.pr,
                               runtime=runtime, orca_profile=profile, toolkit=str(a.toolkit.resolve()),
                               health=str(a.health.resolve()), source_session=session)
                if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', a.base):
                    raise Unavailable('base must be a full commit ID')
                if not worktree.endswith('::' + binding['cwd']) or not session or chat != binding['chat']:
                    raise Unavailable('owning Item chat or structured worktree does not match')
                if pointer:
                    previous = read_state(record_path(active, pointer['dispatch']))
                    if previous and (previous['binding']['orca_profile'], previous['binding']['runtime']) != (profile, runtime):
                        raise Unavailable('cannot replace an active enrollment from another Orca runtime')
                orca.bound(binding)
                orca.preflight(binding)
                if not orca.prepared(binding):
                    raise Unavailable('original Task spec must include the pre-write bootstrap')
                authorize_enrollment(active, binding, session, orca)
                return 0
            dispatch = a.dispatch if a.action == 'drain' else (pointer or {}).get('dispatch')
            if not dispatch:
                raise Unavailable('unknown enrollment')
            path = record_path(active, dispatch)
            state = read_state(path)
            if not state:
                raise Unavailable('unknown enrollment')
            binding = state['binding']
            orca = Orca(Path(binding['toolkit']), Path(binding['health']), binding['orca_profile'], binding['runtime'])
            if witness is not None:
                session, file = witness['session'], witness['file']
                if a.action == 'observe':
                    observe(path, state, orca, file, session, witness.get('terminal'), witness)
                else:
                    # A fresh candidate can prove its local gate without acquiring any writer authority.
                    if (witness.get('guarded') is True and session != pointer['session']
                            and session != binding['source_session']):
                        orca.caller(session)
                        guarded = state.setdefault('guarded_candidates', [])
                        if session not in guarded:
                            guarded.append(session)
                            save(path, state)
                    result = bootstrap(state, orca, session, file, witness)
                    proof = result.pop('proof', None)
                    save(path, state)
                    if proof:
                        save(path.with_suffix('.checkpoint'), proof)
                        save(active, dict(dispatch=dispatch, role='implement', session=session))
                    print(json.dumps(result))
                return 0
            orca.caller(binding['chat'])
            orca.bound(binding)
            results = []
            if pointer and pointer['dispatch'] == dispatch:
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
        return 0
    except (Unavailable, OSError, ValueError, KeyError) as exc:
        print(str(exc) if isinstance(exc, Unavailable) else f'invalid evidence: {type(exc).__name__}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
