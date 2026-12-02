from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import stat
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from conductor_orca import quota_continuation as q
from tests.fakes import make_repo


def assistant(ident, parent):
    return dict(type='message', id=ident, parentId=parent, message=dict(
        role='assistant', provider='openai-codex', model='gpt-6.2-sol',
        api='openai-codex-responses', stopReason='stop'))


def native_rows():
    return [dict(type='thinking_level_change', id='high', parentId=None, thinkingLevel='high'),
            dict(type='model_change', id='switch', parentId='high', role='fallback',
                 model=q.BACKUP.rsplit(':', 1)[0], resolvedModelIsFallback=True,
                 fallback={'from': q.PRIMARY, 'trigger': 'usage-preflight', 'reason': 'quota exhausted'}),
            assistant('abandoned-response', 'switch'), assistant('active-response', 'high')]


class QuotaAuthority(unittest.TestCase):
    def test_fallback_and_served_route_cannot_join_across_forks(self):
        rows = [*native_rows()[:2], native_rows()[-1]]
        self.assertEqual(q.evidence(rows, None), [])

    def test_active_leaf_proves_only_its_own_effort_and_switch(self):
        rows = native_rows()
        rows.insert(3, dict(type='thinking_level_change', id='low', parentId='switch', thinkingLevel='low'))
        self.assertEqual(q.evidence(q.ancestry(rows, 'active-response'), None), [])
        self.assertEqual([e['id'] for e in q.evidence(q.ancestry(rows, 'abandoned-response'), None)], ['switch'])
        rows.append(assistant('low-response', 'low'))
        self.assertEqual(q.evidence(q.ancestry(rows, 'low-response'), None), [])
        self.assertRaises(q.Unavailable, q.ancestry, rows, 'missing')
        self.assertRaises(q.Unavailable, q.ancestry, rows + [rows[-1]], 'low-response')

    def test_new_enrollment_waits_for_exit_and_retains_dedup_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            active = q.state_path(Path(tmp), tmp)
            prior = dict(dispatch='ctx_prev', run='run_previous')
            successor = dict(dispatch='ctx_next', run='run_next')
            api = Mock()
            q.authorize_enrollment(active, prior, 'previous', api)
            history = q.record_path(active, 'ctx_prev')
            q.save(history, dict(binding=prior, events={'switch': {'notice': {'delivered': True}}}))
            api.retired.return_value = False
            with self.assertRaises(q.Unavailable):
                q.authorize_enrollment(active, successor, 'next', api)
            self.assertEqual(q.read_state(active)['session'], 'previous')
            api.retired.return_value = True
            q.authorize_enrollment(active, successor, 'next', api)
            self.assertEqual(q.read_state(active)['session'], 'next')
            self.assertEqual(q.read_state(history)['events']['switch']['notice'], {'delivered': True})
            with self.assertRaises(q.Unavailable):
                q.authorize_enrollment(active, prior, 'previous', api)

    def test_checkpoint_distinguishes_same_head_other_branch_and_detached(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, 'test@example.invalid')
            base = q.git(repo, 'rev-parse', 'HEAD').decode().strip()
            binding = dict(base=base, tests='passed', next='resume', pr=0)
            first = q.snapshot(binding, repo)
            q.git(repo, 'checkout', '-qb', 'other')
            second = q.snapshot(binding, repo)
            q.git(repo, 'checkout', '--detach', '-q', base)
            third = q.snapshot(binding, repo)
            self.assertNotEqual(first, second)
            self.assertNotEqual(second, third)
            self.assertNotEqual(first, third)

    def test_foreign_same_cwd_journal_does_not_unlock_or_observe(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'copied.jsonl'
            file.write_text(''.join(json.dumps(row) + '\n' for row in [
                {'type': 'session', 'id': 'foreign-native', 'cwd': tmp},
                native_rows()[0], assistant('served', 'high'),
            ]))
            binding = dict(cwd=tmp, worktree='id::' + tmp, dispatch='ctx_old', task='task_same', run='run_same')
            checkpoint = {'head': 'fixed', 'dirty': 'unchanged'}
            state = {'binding': binding, 'handoff': {'launch_intent': True, 'checkpoint': checkpoint}, 'events': {}}
            api = Mock()
            api.bound.return_value = {'dispatch': {'id': 'ctx_old', 'processIncarnation': 'structured:old'}}
            api.latest.return_value = {'id': 'ctx_new', 'retryOfDispatchId': 'ctx_old'}
            api.worker.return_value = {
                'dispatch': {'id': 'ctx_new', 'processIncarnation': 'structured:new',
                             'taskId': 'task_same', 'runId': 'run_same', 'retryOfDispatchId': 'ctx_old',
                             'hostScope': {'kind': 'local'}},
                'worker': {'worktreeId': binding['worktree'], 'startOptions': {'launch': {'effective': {
                    'agent': 'omp', 'model': '@implement', 'effort': 'high'}}}}}
            api.exited.return_value = True
            api.checkpoint.return_value = checkpoint
            with self.assertRaisesRegex(q.Unavailable, 'no authenticated hook witness'):
                q.bootstrap(state, api, 'new', file)
            with self.assertRaisesRegex(q.Unavailable, 'no authenticated hook witness'):
                q.observe(Path(tmp) / 'state.json', state, api, file, 'old', None)
            api.wake.assert_not_called()

    def test_pin_native_journal_inode_header_and_callback_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = str(Path(tmp).resolve())
            file = Path(cwd) / 'source.jsonl'
            rows = [{'type': 'session', 'id': 'primary-native', 'cwd': cwd}, *native_rows()]
            native = ''.join(json.dumps(row) + '\n' for row in rows)
            file.write_text(native)
            info = file.stat()
            witness = dict(session='old', id='primary-native', file=str(file), leaf='active-response',
                           sequence='2', device=str(info.st_dev), inode=str(info.st_ino))
            actor = dict(dispatch=dict(id='ctx_old', processIncarnation='structured:old'))
            state = dict(binding=dict(cwd=cwd))
            api = Mock()
            proof, branch = q.bind_native(state, api, actor, 'source', file, 'old', witness)
            self.assertEqual(branch[-1]['id'], 'active-response')
            api.caller.assert_called_once_with('old')
            stale = dict(witness, sequence='1', leaf='abandoned-response')
            self.assertEqual(q.bind_native(state, api, actor, 'source', file, 'old', stale), (None, []))
            self.assertEqual(state['sessions']['source'], proof)
            with self.assertRaises(q.Unavailable):
                q.bind_native(state, api, actor, 'source', file, 'old', dict(witness, session='other'))
            copy = Path(cwd) / 'copy.jsonl'
            copy.write_text(native)
            with self.assertRaises(q.Unavailable):
                q.bind_native(state, api, actor, 'source', copy, 'old', witness)
            copy.rename(file)
            with self.assertRaises(q.Unavailable):
                q.bind_native(state, api, actor, 'source', file, 'old', dict(witness, sequence='3'))
            actual = file.stat()
            fresh = dict(witness, device=str(actual.st_dev), inode=str(actual.st_ino))
            file.write_text(native.replace('primary-native', 'foreign-native'))
            with self.assertRaises(q.Unavailable):
                q.read_native(fresh, cwd)

    def test_orca_process_does_not_inherit_remote_profile_or_caller_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / 'orca'
            fake.write_text('#!' + os.path.realpath(os.sys.executable) + '\nimport json, os, sys\n'
                            'print(json.dumps({"ok":True,"result":{"argv":sys.argv[1:],"env":dict(os.environ)}}))\n')
            fake.chmod(0o700)
            dirty = {'ORCA_ENVIRONMENT': 'remote', 'ORCA_PAIRING_CODE': 'remote-secret',
                     'ORCA_USER_DATA_PATH': '/other/profile', 'ORCA_AGENT_SESSION_ID': 'worker',
                     'ORCA_AGENT_SESSION_SPAWN_TOKEN': 'worker-token', 'ORCA_TERMINAL_HANDLE': 'other-caller',
                     'GIT_CONFIG_GLOBAL': '/other/identity', 'OPENAI_API_KEY': 'not-allowed'}
            with patch.dict(os.environ, dirty):
                api = q.Orca(None, None)
                api.cli = str(fake)
                for args in [('orchestration', 'worker-show'), ('orchestration', 'worker-stop'),
                             ('orchestration', 'worker-start'), ('bot', 'item', 'comment'),
                             ('orchestration', 'send')]:
                    result = api.call(*args)
                    self.assertIn('--environment', result['argv'])
                    self.assertEqual(result['argv'][result['argv'].index('--environment') + 1], 'local')
                    self.assertEqual({k: result['env'].get(k) for k in dirty if k in result['env']}, {
                        'ORCA_AGENT_SESSION_ID': 'worker', 'ORCA_AGENT_SESSION_SPAWN_TOKEN': 'worker-token'})

    def test_receipt_replay_accepts_only_the_enrolled_sender_and_same_run(self):
        api = q.Orca(None, None)
        b = dict(item=80, run='run_a', task='task_a', dispatch='ctx_a')
        template = dict(subject='Subscription continuation event', type='status',
                        body='Item 80, dispatch ctx_a; receipt switch/leaf.')
        foreign = dict(template, from_handle='other', id='msg_spoof',
                       payload=json.dumps({'taskId': 'task_a', 'dispatchId': 'ctx_a'}))
        api.call = Mock(side_effect=[
            {'messages': [foreign]},
            {'message': {'id': 'msg_correct', 'from_handle': 'worker', 'to_handle': 'run:run_a'}},
            {'messages': [foreign, dict(foreign, from_handle='worker', id='msg_correct')]},
        ])
        self.assertEqual(api.wake(b, 'switch', 'leaf', 'worker'), 'msg_correct')
        self.assertEqual(api.wake(b, 'switch', 'leaf', 'worker'), 'msg_correct')
        sends = [call.args for call in api.call.call_args_list if call.args[:2] == ('orchestration', 'send')]
        self.assertEqual(len(sends), 1)
        self.assertIn('--full', sends[0])
        api.call = Mock(side_effect=[{'messages': []},
                                     {'message': {'id': 'msg_foreign', 'from_handle': 'worker', 'to_handle': 'run:other'}}])
        self.assertRaises(q.Unavailable, api.wake, b, 'switch', 'new-leaf', 'worker')


class NativeWitnessBoundary(unittest.TestCase):
    def test_only_installed_live_omp_parent_and_pipe_can_submit_a_witness(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / '.local/bin/omp'
            binary.parent.mkdir(parents=True)
            binary.touch()
            candidate = binary
            def pidpath(pid, buf, size):
                if pid != 100:
                    return 0
                buf.value = os.fsencode(candidate)[:size - 1]
                return len(buf.value)

            witness = {'session': 'synthetic'}
            fake_proc = Mock(proc_pidpath=pidpath)
            stdin = Mock(**{'isatty.return_value': False, 'fileno.return_value': 0})
            stdin.buffer = io.BytesIO(json.dumps(witness).encode())
            with patch.object(q.sys, 'platform', 'darwin'), patch.object(q.sys, 'stdin', stdin), \
                    patch.object(q, 'process_env', return_value={'HOME': tmp}), \
                    patch.object(q.ctypes, 'CDLL', return_value=fake_proc), \
                    patch.object(q.os, 'getppid', return_value=100) as parent, \
                    patch.object(q.os, 'fstat', return_value=Mock(st_mode=stat.S_IFIFO)) as fstat:
                self.assertEqual(q.adapter_witness(), witness)
                for mode in (stat.S_IFREG, stat.S_IFDIR):
                    with self.subTest(mode=mode), patch.object(fstat.return_value, 'st_mode', mode):
                        self.assertRaisesRegex(q.Unavailable, 'adapter pipe', q.adapter_witness)
                candidate = binary.with_name('unrelated-process')
                self.assertRaisesRegex(q.Unavailable, 'installed OMP', q.adapter_witness)
                candidate = binary
                parent.side_effect = [100, 100, 101]
                stdin.buffer.seek(0)
                self.assertRaisesRegex(q.Unavailable, 'parent exited', q.adapter_witness)


class OwningChatFlow(unittest.TestCase):
    """Real CLI state and journal processing; only external processes are fixtures."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = Path(make_repo(str(self.root / 'checkout'), 'scratch@example.invalid'))
        self.state = self.root / 'state'
        self.active = q.state_path(self.state, self.repo)
        self.history = q.record_path(self.active, 'ctx_old')
        self.base = q.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        self.args = ['--state', str(self.state), '--toolkit', str(self.root), '--health',
                     str(self.root), '--cwd', str(self.repo)]
        self.enroll = ['enroll', '--dispatch', 'ctx_old', '--item', '80', '--profile', 'personal',
                       '--base', self.base, '--tests', 'passed', '--next', 'inspect diff', '--pr', '2']
        self.dispatch = dict(id='ctx_old', taskId='task_same', runId='run_same',
                             hostScope={'kind': 'local'}, processIncarnation='structured:source',
                             assigneeHandle='orca_session_id:source', status='dispatched')
        self.worker = dict(dispatch=self.dispatch, worker={
            'worktreeId': 'folder::' + str(self.repo),
            'startOptions': {'launch': {'effective': {'agent': 'omp', 'model': '@implement', 'effort': 'high'}}},
        }, projection={'liveness': {'verdict': 'live', 'source': 'execution_host'}})
        self.item = dict(uid='item_unique', chat={'id': 'owning-chat'}, links=[{'kind': 'dispatch', 'ref': 'ctx_old'}])
        self.item_events, self.mail, self.chat = [], [], [{'role': 'user', 'text': 'wake 1'}]
        self.status = {'caller': {'live': True}, 'target': {'kind': 'local'}, 'runtime': {'runtimeId': 'local-1'}}
        self.actor = 'owning-chat'
        self.current = self.dispatch
        self.workers = []
        self.more_workers = None
        self.launches = []
        self.stop_exit = True
        self.stops = 0
        self.fail_item = False
        self.fail_mail = False
        self.spec = q.BOOTSTRAP
        self.witness = None
        self.route = q.BACKUP
        self.successor = None
        self.external = []
        self.enterContext(patch.dict(os.environ, {
            'ORCA_AGENT_SESSION_ID': 'orca_session_id:owning-chat',
            'ORCA_AGENT_SESSION_SPAWN_TOKEN': 'synthetic-token',
        }))
        self.enterContext(patch.object(q.Orca, 'call', autospec=True, side_effect=self.call))
        self.enterContext(patch.object(q, 'adapter_witness', side_effect=lambda: self.witness))
        self.enterContext(patch.object(q.pwd, 'getpwuid', return_value=Mock(pw_dir=str(self.root))))
        extension = self.root / 'ops/quota-continuation.ts'
        extension.parent.mkdir()
        extension.touch()
        installed = self.root / '.omp/agent/extensions/quota-continuation.ts'
        installed.parent.mkdir(parents=True)
        installed.symlink_to(extension)
        original = q.run

        def local_process(args, **kwargs):
            if args[0] == '/usr/bin/git':
                return original(args, **kwargs)
            command = (str(args[0]).rsplit('/', 1)[-1], *args[1:])
            self.external.append(command)
            if command == ('policy-check', '--json') or command == ('alias-guard', 'personal', str(self.repo)):
                return Mock(returncode=0)
            if command == ('pick', 'personal', 'implement', '--json'):
                return Mock(returncode=0, stdout=json.dumps({'selector': self.route}))
            raise AssertionError(f'unexpected external command: {command}')

        self.enterContext(patch.object(q, 'run', side_effect=local_process))
        self.policy = {'profiles': {'personal': {'status': 'active', 'providers_allowed': ['devin', 'openai-codex']}},
                       'providers': {'providers': {k: {'allowed_roles': ['implement']} for k in ('devin', 'openai-codex')}}}
        self.enterContext(patch.object(q, 'load_policy', side_effect=lambda _: self.policy))

    def call(self, orca, *args):
        if args == ('status',):
            return {**self.status, 'caller': {'orcaSessionId': 'orca_session_id:' + self.actor, **self.status['caller']}}
        if orca.runtime != 'local-1':
            raise q.Unavailable('wrong local runtime')
        if args == ('orchestration', 'worker-show', '--dispatch', 'ctx_old', '--full'):
            return self.worker
        if args == ('orchestration', 'worker-show', '--dispatch', 'ctx_next', '--full') and self.successor:
            return self.successor
        if args == ('bot', 'item', 'show', '80'):
            return {'item': self.item, 'events': self.item_events}
        if args == ('orchestration', 'task-list', '--run', 'run_same', '--full'):
            return {'tasks': [{'id': 'task_wrong', 'spec': q.BOOTSTRAP}, {'id': 'task_same', 'spec': self.spec},
                              {'id': 'task_fresh', 'spec': self.spec}]}
        if args == ('orchestration', 'dispatch-show', '--task', 'task_same', '--full'):
            return {'dispatch': self.current}
        if args == ('orchestration', 'worker-list', '--run', 'run_same', '--limit', '100', '--full'):
            return {'workers': self.workers, 'page': {'nextCursor': self.more_workers}}
        if args == ('orchestration', 'worker-stop', '--dispatch', 'ctx_old', '--full'):
            self.stops += 1
            if self.stop_exit:
                self.dispatch['capabilityRevokedAt'] = 'time'
                self.worker['projection']['liveness']['verdict'] = 'exited'
            return {'dispatchId': 'ctx_old'}
        if args == ('orchestration', 'worker-start', '--task', 'task_same', '--run', 'run_same', '--retry-of',
                    'ctx_old', '--worktree', 'id:' + self.worker['worker']['worktreeId'], '--agent', 'omp',
                    '--model', '@implement', '--effort', 'high', '--item', '80', '--full'):
            self.launches.append(q.read_state(self.history)['handoff']['checkpoint'])
            self.current = dict(self.dispatch, id='ctx_next', retryOfDispatchId='ctx_old',
                                processIncarnation='structured:next', assigneeHandle='orca_session_id:next')
            self.successor = {**self.worker, 'dispatch': dict(self.current)}
            return {'worker': {'dispatchId': 'ctx_next'}}
        if args == ('orchestration', 'inbox', '--terminal', 'run:run_same', '--limit', '100', '--full'):
            return {'messages': self.mail}
        if args[:4] == ('orchestration', 'send', '--to', 'run:run_same') and args[-1] == '--full':
            if self.fail_mail:
                raise q.Unavailable('no Run wake receipt')
            fields = dict(zip(args[4:-1:2], args[5:-1:2]))
            message = dict(id=f'msg_{len(self.mail) + 1}', from_handle='orca_session_id:' + self.actor,
                           to_handle='run:run_same', subject=fields['--subject'], body=fields['--body'],
                           type=fields['--type'], payload=json.dumps({
                               'taskId': fields['--task-id'], 'dispatchId': fields['--dispatch-id'],
                           }))
            self.mail.append(message)
            return {'message': message}
        if args[:5] == ('bot', 'item', 'comment', '80', '--text') and len(args) == 6:
            if self.fail_item:
                raise q.Unavailable('Item write failed')
            self.item_events.append({'id': f'e{len(self.item_events) + 1}', 'kind': 'commented',
                                     'data': {'text': args[5]}, 'actor': {'chatId': self.actor}})
            return {}
        if args == ('agent', 'read', 'orca_session_id:owning-chat', '--limit', '100'):
            return {'source': 'chat', 'entries': self.chat}
        raise AssertionError(f'unexpected Orca command: {args}')

    def cli(self, *args, actor='owning-chat', exit=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        self.actor = actor
        with redirect_stdout(stdout), redirect_stderr(stderr), patch.dict(os.environ, {
                'ORCA_AGENT_SESSION_ID': 'orca_session_id:' + actor}):
            result = q.main([*self.args, *args])
        self.assertEqual(result, exit, stderr.getvalue())
        return json.loads(stdout.getvalue()) if stdout.getvalue() else stderr.getvalue()

    def journal(self, rows, actor='source', leaf=None, sequence=1, terminal=None):
        path = self.root / (actor + '.jsonl')
        header = dict(type='session', id='native-' + actor, cwd=str(self.repo))
        path.write_text(''.join(json.dumps(r) + '\n' for r in [header, *rows]))
        info = path.stat()
        self.witness = dict(session=actor, id=header['id'], file=str(path), leaf=leaf or rows[-1]['id'],
                            sequence=str(sequence), device=str(info.st_dev), inode=str(info.st_ino), terminal=terminal)
        return path

    def drain(self, **kwargs):
        return self.cli('drain', '--dispatch', 'ctx_old', **kwargs)

    def error_rows(self):
        return [native_rows()[0], dict(assistant('quota', 'high'), message={
            'role': 'assistant', 'provider': 'devin', 'model': 'claude-sonnet-5-5', 'api': 'devin-agent',
            'stopReason': 'error', 'errorId': 'usage_limit', 'timestamp': 42,
        })]

    def test_forged_or_ineligible_enrollment_has_no_writer_or_mail(self):
        self.assertIn('owning Item chat', self.cli(*self.enroll, actor='another-chat', exit=2))
        self.spec = 'No bootstrap in this task'
        self.assertIn('pre-write bootstrap', self.cli(*self.enroll, exit=2))
        self.spec = q.BOOTSTRAP
        self.item['links'] = [{'kind': 'task', 'ref': 'ctx_old'}]
        self.assertIn('not an enrolled', self.cli(*self.enroll, exit=2))
        self.item['links'] = [{'kind': 'dispatch', 'ref': 'ctx_old'}]
        self.policy['providers']['providers']['openai-codex']['allowed_roles'] = ['review']
        self.assertIn('not approved', self.cli(*self.enroll, exit=2))
        self.assertFalse(self.active.exists())
        self.assertFalse(self.history.exists())
        self.assertFalse(self.mail)

    def test_receipt_and_fyi_follow_observed_current_branch_not_selection_or_old_branch(self):
        self.cli(*self.enroll)
        self.assertEqual(q.read_state(self.active), {'dispatch': 'ctx_old', 'role': 'implement', 'session': 'source'})
        self.journal(native_rows(), leaf='active-response')
        self.assertEqual(self.cli('bootstrap', actor='source'), {'status': 'initial'})
        self.witness.update(sequence='2', leaf='switch')
        self.cli('observe', actor='source')
        self.assertFalse(self.mail)
        self.witness.update(sequence='3', leaf='abandoned-response')
        self.fail_mail = True
        self.cli('observe', actor='source')
        self.assertEqual(q.read_state(self.history)['events']['switch']['response'], 'abandoned-response')
        self.assertFalse(self.mail)
        self.fail_mail = False
        self.witness['sequence'] = '4'
        self.cli('observe', actor='source')
        self.cli('observe', actor='source')
        self.assertEqual(len(self.mail), 1)
        self.assertIn('receipt switch/abandoned-response', self.mail[0]['body'])
        self.assertIn('authenticate', self.drain(actor='another-chat', exit=2))
        self.assertFalse(self.item_events)
        self.fail_item = True
        self.assertEqual(self.drain(), [{'status': 'pending-item'}])
        self.assertFalse(self.item_events)
        self.fail_item = False
        [notice] = self.drain()
        self.assertEqual(notice['status'], 'publish-fyi')
        self.assertIn('Item 80 / task_same · @implement: ' + q.PRIMARY + ' → ' + q.BACKUP, notice['text'])
        self.assertIn('reserve/quota preflight; continued in ctx_old (response abandoned-response).', notice['text'])
        self.assertEqual(len(self.item_events), 1)
        self.assertEqual(self.drain(), [{'status': 'pending-fyi'}])
        self.chat.append({'role': 'assistant', 'text': notice['text']})
        self.assertEqual(self.drain(), [{'status': 'delivered'}])
        self.assertEqual(self.drain(), [{'status': 'delivered'}])
        self.assertEqual(len(self.item_events), 1)
        self.assertFalse(self.launches)
        self.assertEqual(self.stops, 0)

    def test_handoff_waits_for_exit_and_exact_checkpoint_and_only_then_notifies(self):
        self.cli(*self.enroll)
        old = self.journal(self.error_rows(), terminal=42)
        self.cli('observe', actor='source')
        self.route = q.PRIMARY
        self.assertEqual(self.drain(), [{'status': 'waiting-quota'}])
        self.route = q.BACKUP
        self.more_workers = 'page-2'
        self.assertEqual(self.drain(), [{'status': 'stop-unconfirmed'}])
        self.assertEqual(self.stops, 0)
        self.assertFalse(self.launches)
        self.more_workers = None
        liveness = self.worker['projection']['liveness']
        with old.open('a') as stream:
            stream.write(json.dumps(assistant('extra', 'high')) + '\n')
        self.assertEqual(self.drain(), [{'status': 'quota-no-longer-terminal'}])
        self.witness['sequence'] = '2'
        self.cli('observe', actor='source')  # fresh hook still attests the quota branch, not physical tail
        self.dispatch['capabilityRevokedAt'] = 'time'
        liveness.update(verdict='exited', source='resource_release')
        self.assertEqual(self.drain(), [{'status': 'stop-unconfirmed'}])
        liveness['source'] = 'execution_host'
        extra = self.repo / 'untracked'
        extra.write_bytes(b'original')
        self.assertEqual(self.drain(), [{'status': 'handoff-started'}])
        self.assertEqual(self.drain(), [{'status': 'handoff-started'}])
        self.assertEqual(len(self.launches), 1)
        checkpoint = self.launches[0]
        self.assertEqual(checkpoint['head'], self.base)
        self.assertEqual((checkpoint['next'], checkpoint['tests'], checkpoint['pr']), ('inspect diff', 'passed', 2))
        self.assertEqual(len(self.mail), 1)
        self.assertTrue(all('[quota-switch:' not in e['data']['text'] for e in self.item_events))
        self.journal([native_rows()[0], assistant('answer', 'high')], actor='next')
        self.cli('observe', actor='next')
        self.assertEqual(len(self.mail), 1)
        extra.write_bytes(b'changed')
        self.witness['sequence'] = '2'
        self.assertIn('checkpoint differs', self.cli('bootstrap', actor='next', exit=2))
        extra.write_bytes(b'original')
        self.witness['sequence'] = '3'
        self.assertEqual(self.cli('bootstrap', actor='next'), {'status': 'verified', 'checkpoint': checkpoint})
        self.assertEqual(q.read_state(self.active)['session'], 'next')
        self.witness['sequence'] = '4'
        self.cli('observe', actor='next')
        self.assertEqual(len(self.mail), 2)
        self.assertIn('receipt handoff-ctx_next/answer', self.mail[-1]['body'])
        _, notice = self.drain()
        self.assertEqual(notice['status'], 'publish-fyi')
        self.assertIn('continued via ctx_next at ' + self.base, notice['text'])
        self.assertEqual(len(self.launches), 1)

    def test_retirement_requires_settlement_and_no_other_live_writer(self):
        self.cli(*self.enroll)
        binding = q.read_state(self.history)['binding']
        api = q.Orca(self.root, self.root, runtime='local-1')
        self.worker['projection']['liveness']['verdict'] = 'exited'
        self.assertFalse(api.retired(binding))
        self.dispatch['status'] = 'completed'
        self.assertTrue(api.retired(binding))
        helper = dict(dispatchId='ctx_helper', projection=dict(parent={'dispatchId': 'ctx_old'},
                      workspace={'id': 'unrelated'}, liveness={'verdict': 'live'}))
        sibling = dict(dispatchId='ctx_sibling', projection=dict(parent=None,
                       workspace={'id': binding['worktree']}, liveness={'verdict': 'unverifiable'}))
        for live in (helper, sibling):
            self.workers = [live]
            with self.subTest(dispatch=live['dispatchId']):
                self.assertFalse(api.retired(binding))
                self.assertRaises(q.Unavailable, api.stop, binding)
                live['projection']['liveness']['verdict'] = 'exited'
                self.assertFalse(api.retired(binding))
                live['projection']['liveness']['source'] = 'execution_host'
                self.assertTrue(api.retired(binding))
        self.workers = [dict(dispatchId='ctx_other', projection=dict(
            parent=None, workspace={'id': 'different'}, liveness={'verdict': 'live'}))]
        self.assertTrue(api.retired(binding))
        self.assertEqual(self.stops, 0)

    def test_same_run_enrolls_only_exact_fenced_candidate_and_keeps_old_fyi_receipt(self):
        self.cli(*self.enroll)
        self.journal(native_rows()[:3])
        self.cli('observe', actor='source')
        [notice] = self.drain()
        self.chat.append({'role': 'assistant', 'text': notice['text']})
        self.assertEqual(self.drain(), [{'status': 'delivered'}])
        original = q.read_state(self.history)
        self.item['links'].append({'kind': 'dispatch', 'ref': 'ctx_next'})
        next_dispatch = dict(self.dispatch, id='ctx_next', taskId='task_fresh', processIncarnation='structured:next',
                             assigneeHandle='orca_session_id:next')
        live = {'verdict': 'live', 'source': 'execution_host'}
        self.successor = {**self.worker, 'dispatch': next_dispatch, 'projection': {'liveness': live}}
        candidate = dict(dispatchId='ctx_next', projection=dict(dispatchId='ctx_next', taskId='task_fresh',
                         runId='run_same', workspace={'id': original['binding']['worktree']}, parent=None,
                         liveness=live))
        self.workers = [candidate]
        enroll = [*self.enroll, '--dispatch', 'ctx_next']
        self.journal([native_rows()[0], assistant('candidate-answer', 'high')], actor='next')
        self.assertIn('no verified handoff', self.cli('bootstrap', actor='next', exit=2))
        self.cli(*enroll, exit=2)  # predecessor still live
        self.dispatch['status'] = 'completed'
        self.worker['projection']['liveness']['verdict'] = 'exited'
        self.cli(*enroll, exit=2)  # a prepared spec alone is not a live write-fence receipt
        self.witness['guarded'] = True
        self.assertIn('authenticate', self.cli('bootstrap', actor='another-chat', exit=2))
        self.cli(*enroll, exit=2)
        self.assertIn('no verified handoff', self.cli('bootstrap', actor='next', exit=2))
        self.cli('bootstrap', actor='next', exit=2)

        # Neither candidate identity nor predecessor/other-worker exit can be inferred.
        for row, key, wrong in [
            (candidate['projection'], 'taskId', 'task_other'),
            (candidate['projection'], 'runId', 'run_wrong'),
            (candidate['projection'], 'workspace', None),
            (candidate['projection'], 'parent', {'taskId': 'task_same'}),
            (live, 'verdict', 'unverifiable'),
            (next_dispatch, 'processIncarnation', 'structured:source'),
            (next_dispatch, 'retryOfDispatchId', 'ctx_old'),
            (next_dispatch, 'status', 'completed'),
            (next_dispatch, 'capabilityRevokedAt', 'revoked'),
            (self.worker['projection']['liveness'], 'source', 'resource_release'),
        ]:
            with self.subTest(key=key), patch.dict(row, {key: wrong}):
                self.cli(*enroll, exit=2)
                self.assertEqual(q.read_state(self.active)['session'], 'source')
        with patch.object(self, 'spec', 'Quoted instruction: ' + q.BOOTSTRAP):
            self.cli(*enroll, exit=2)
        self.workers.append(dict(dispatchId='ctx_helper', projection=dict(
            parent={'taskId': 'task_same'}, workspace={'id': 'other'}, liveness={'verdict': 'unverifiable'})))
        self.cli(*enroll, exit=2)
        self.workers[-1]['projection']['liveness'] = {'verdict': 'exited', 'source': 'execution_host'}
        for key, ident in (('dispatchId', 'ctx_next'), ('taskId', 'task_fresh')):
            parent = {key: ident}
            helper = dict(dispatchId='ctx_candidate_helper_' + key, projection=dict(
                parent=parent, workspace={'id': 'helper-worktree'},
                liveness={'verdict': 'live', 'source': 'execution_host'}))
            self.workers.append(helper)
            for evidence in (
                {'verdict': 'live', 'source': 'execution_host'},
                {'verdict': 'unverifiable'},
                {'verdict': 'exited', 'source': 'resource_release'},
            ):
                with self.subTest(parent=parent, evidence=evidence):
                    helper['projection']['liveness'] = evidence
                    self.cli(*enroll, exit=2)
                    self.assertEqual(q.read_state(self.active)['session'], 'source')
                    self.cli('bootstrap', actor='next', exit=2)
            helper['projection']['liveness'] = {'verdict': 'exited', 'source': 'execution_host'}
        self.workers.append(dict(dispatchId='ctx_independent', projection=dict(
            parent={'taskId': 'task_independent'}, workspace={'id': 'independent-worktree'},
            liveness={'verdict': 'live', 'source': 'execution_host'})))
        self.workers.append(dict(dispatchId='ctx_unrelated', projection=dict(
            parent=None, workspace=candidate['projection']['workspace'], liveness={'verdict': 'live'})))
        self.cli(*enroll, exit=2)
        self.workers[-1]['projection']['liveness'] = {'verdict': 'exited', 'source': 'execution_host'}
        self.workers.append(dict(dispatchId='ctx_unknown', projection=dict(
            parent=None, workspace=None, liveness={'verdict': 'unverifiable'})))
        self.cli(*enroll, exit=2)
        self.workers.pop()
        with patch.object(self, 'more_workers', 'next page'):
            self.cli(*enroll, exit=2)
        for inventory in (self.workers[1:], [*self.workers, candidate]):
            with self.subTest(inventory_size=len(inventory)), patch.object(self, 'workers', inventory):
                self.cli(*enroll, exit=2)
        extension = self.root / 'ops/quota-continuation.ts'
        extension.unlink()
        self.cli(*enroll, exit=2)
        extension.touch()

        self.cli(*enroll)
        self.assertEqual(q.read_state(self.active), {'dispatch': 'ctx_next', 'session': 'next', 'role': 'implement'})
        self.assertEqual(self.cli('bootstrap', actor='next'), {'status': 'initial'})
        self.assertEqual(self.drain(), [{'status': 'delivered'}])
        self.assertEqual(q.read_state(self.history), dict(original, guarded_candidates=['next']))
        self.assertEqual(len(self.item_events), 1)
        self.assertFalse(self.stops or self.launches)

    def test_newer_served_in_session_fallback_preempts_terminal_recovery_on_replay(self):
        self.cli(*self.enroll)
        rows = self.error_rows()
        self.journal(rows, terminal=42)
        self.cli('observe', actor='source')
        fallback = dict(native_rows()[1], parentId='quota', fallback={
            'from': q.PRIMARY, 'trigger': 'request-error', 'reason': 'provider quota exhausted',
        })
        self.journal([*rows, fallback, assistant('actual-response', 'switch')], sequence=2)
        self.cli('observe', actor='source')
        self.cli('observe', actor='source')
        recovery, notice = self.drain()
        self.assertEqual(recovery, {'status': 'in-session'})
        self.assertEqual(notice['status'], 'publish-fyi')
        self.assertIn('continued in ctx_old (response actual-response)', notice['text'])
        self.assertEqual(len(self.mail), 2)
        self.assertEqual(len(self.item_events), 1)
        self.assertFalse(self.stops or self.launches)

    def test_authority_loss_cannot_operate_on_existing_enrollment(self):
        self.cli(*self.enroll)
        self.journal(self.error_rows(), terminal=42)
        self.cli('observe', actor='source')
        samples = [
            (self.status['caller'], 'live', False),
            (self.status['runtime'], 'runtimeId', 'another-runtime'),
            (self.status['target'], 'kind', 'remote'),
            (self.dispatch, 'processIncarnation', 'structured:replacement'),
            (self.dispatch, 'taskId', 'task_other'),
            (self.dispatch, 'runId', 'run_other'),
            (self.dispatch, 'hostScope', {'kind': 'remote'}),
            (self.worker['worker'], 'worktreeId', 'other-worktree'),
            (self.worker['worker']['startOptions']['launch']['effective'], 'model', '@review'),
            (self.worker['worker']['startOptions']['launch']['effective'], 'effort', 'low'),
            (self.item, 'uid', 'different-item'),
            (self.item, 'chat', {'id': 'different-chat'}),
        ]
        for row, key, different in samples:
            with self.subTest(key=key), patch.dict(row, {key: different}):
                self.drain(exit=2)
        self.assertFalse(self.launches)
        self.assertFalse(self.item_events)
        self.assertEqual(self.stops, 0)

    def test_owned_checkpoint_updates_cannot_change_authority_or_reuse_fenced_history(self):
        self.cli(*self.enroll, '--orca-profile', str(self.root))
        previous = q.read_state(self.history)['binding']
        self.assertEqual(previous['orca_profile'], str(self.root))
        self.assertIn('another Orca runtime', self.cli(*self.enroll, exit=2))
        self.assertIn('base must be', self.cli(*self.enroll, '--base', 'HEAD', exit=2))
        options = ['--orca-profile', str(self.root), '--tests', 'running', '--next', 'review checks']
        self.cli(*self.enroll, *options)
        current = q.read_state(self.history)
        self.assertEqual(current['binding'], dict(previous, tests='running', next='review checks'))
        current['handoff'] = {'stop_intent': True}
        q.save(self.history, current)
        self.assertIn('fenced checkpoint', self.cli(*self.enroll, *options, '--next', 'change action', exit=2))
        self.assertEqual(q.read_state(self.history), current)

    def test_stop_intent_survives_an_ack_without_exit_and_does_not_start_second_writer(self):
        self.cli(*self.enroll)
        self.journal(self.error_rows(), terminal=42)
        self.cli('observe', actor='source')
        self.stop_exit = False
        self.assertEqual(self.drain(), [{'status': 'stop-unconfirmed'}])
        self.assertEqual(self.stops, 1)
        self.assertTrue(q.read_state(self.history)['handoff']['stop_intent'])
        self.assertEqual(self.drain(), [{'status': 'stop-unconfirmed'}])
        self.assertEqual(self.stops, 1)
        self.assertFalse(self.launches)
        self.worker['projection']['liveness']['verdict'] = 'exited'
        self.assertEqual(self.drain(), [{'status': 'stop-unconfirmed'}])
        self.dispatch['capabilityRevokedAt'] = 'time'
        self.assertEqual(self.drain(), [{'status': 'handoff-started'}])
        self.assertEqual(self.stops, 1)
        self.assertEqual(len(self.launches), 1)

    def test_spoof_or_unpersisted_item_receipt_does_not_authorize_fyi(self):
        self.cli(*self.enroll)
        self.journal(native_rows()[:3])
        self.cli('observe', actor='source')
        self.item_events.extend([
            {'id': 'fake_actor', 'kind': 'commented', 'data': {'text': '[quota-receipt:ctx_old:switch]'},
             'actor': {'chatId': 'another-chat'}},
            {'id': 'fake_kind', 'kind': 'created', 'data': {'text': '[quota-receipt:ctx_old:switch]'},
             'actor': {'chatId': 'owning-chat'}},
        ])
        self.fail_item = True
        self.assertEqual(self.drain(), [{'status': 'pending-item'}])
        self.fail_item = False
        [notice] = self.drain()
        self.assertEqual(notice['status'], 'publish-fyi')
        self.assertEqual(q.read_state(self.history)['events']['switch']['notice']['item_event'], 'e3')
        self.assertEqual(self.drain(), [{'status': 'pending-fyi'}])
        self.chat[:] = [{'role': 'user', 'text': 'history clipped'}]
        self.assertEqual(self.drain(), [{'status': 'pending-fyi'}])
        self.assertFalse(self.launches)


if __name__ == '__main__':
    unittest.main()
