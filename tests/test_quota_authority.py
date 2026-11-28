import json
import os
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
            prior = dict(dispatch='ctx_prev')
            successor = dict(dispatch='ctx_next')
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
            binding = dict(cwd=tmp, worktree='id::' + tmp, dispatch='ctx_old')
            checkpoint = {'head': 'fixed', 'dirty': 'unchanged'}
            state = {'binding': binding, 'handoff': {'launch_intent': True, 'checkpoint': checkpoint}, 'events': {}}
            api = Mock()
            api.bound.return_value = {'dispatch': {'id': 'ctx_old', 'processIncarnation': 'structured:old'}}
            api.latest.return_value = {'id': 'ctx_new', 'retryOfDispatchId': 'ctx_old'}
            api.worker.return_value = {
                'dispatch': {'id': 'ctx_new', 'processIncarnation': 'structured:new'},
                'worker': {'worktreeId': binding['worktree'], 'startOptions': {'launch': {'effective': {
                    'agent': 'omp', 'model': '@implement', 'effort': 'high'}}}}}
            api.exited.return_value = True
            api.checkpoint.return_value = checkpoint
            with self.assertRaises(q.Unavailable):
                q.bootstrap(state, api, 'new', file)
            with self.assertRaises(q.Unavailable):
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


if __name__ == '__main__':
    unittest.main()
