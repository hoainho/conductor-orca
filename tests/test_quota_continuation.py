import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from conductor_orca import quota_continuation as q
from tests.fakes import make_repo


def row(kind, **values):
    return {"type": kind, **values}


def response(ident, route=q.BACKUP, **values):
    provider, model = route.split(':')[0].split('/')
    return row('message', id=ident, message={'role': 'assistant', 'provider': provider,
               'model': model, 'api': 'openai-codex-responses', 'stopReason': 'stop', **values})


class Evidence(unittest.TestCase):
    def setUp(self):
        self.rows = [row('thinking_level_change', thinkingLevel='high'),
                     row('model_change', id='switch', model=q.BACKUP.rsplit(':', 1)[0],
                         role='fallback', resolvedModelIsFallback=True,
                         fallback={'from': q.PRIMARY, 'trigger': 'usage-preflight',
                                   'reason': 'quota exhausted; secret should not leave the journal'})]

    def test_picker_or_model_change_without_served_response_is_not_a_switch(self):
        self.assertEqual(q.evidence(self.rows, None), [])
        self.assertEqual(q.evidence(self.rows + [response('bad', stopReason='error')], None), [])
        self.assertEqual(q.evidence(self.rows + [response('bad', api='openai-responses')], None), [])

    def test_one_switch_with_stable_key_after_success_even_on_replay(self):
        rows = self.rows + [response('good'), response('another')]
        got = q.evidence(rows, None)
        self.assertEqual(got, [dict(id='switch', response='good', kind='switched', reason='reserve/quota preflight')])
        self.assertEqual(q.evidence(rows, None), got)
        self.assertNotIn('secret', json.dumps(got))

    def test_reselecting_an_unserved_primary_on_the_next_turn_is_not_another_switch(self):
        rows = self.rows + [response('first'), row('model_change', role='default', model=q.PRIMARY.rsplit(':', 1)[0])]
        again = dict(self.rows[1], id='fallback-again')
        self.assertEqual([item['id'] for item in q.evidence(rows + [again, response('next')], None)], ['switch'])
        rows.append(response('real-primary', q.PRIMARY, api='devin-agent'))
        self.assertEqual([item['id'] for item in q.evidence(rows + [again, response('next')], None)],
                         ['switch', 'fallback-again'])

    def test_unrelated_or_manual_route_does_not_receive_confirmation(self):
        for change in [dict(role='default'), dict(fallback={'from': q.PRIMARY, 'trigger': 'missing-credential'}),
                       dict(model='openai-codex/gpt-6.1-sol')]:
            self.assertEqual(q.evidence([self.rows[0], dict(self.rows[1], **change), response('good')], None), [])
        self.assertEqual(q.evidence([dict(self.rows[0], thinkingLevel='low'), self.rows[1], response('good')], None), [])

    def test_terminal_quota_requires_its_own_final_error_and_no_continuation(self):
        bad = response('last', q.PRIMARY, stopReason='error', errorId='usage_limit', timestamp=10)
        rows = [self.rows[0], bad]
        self.assertEqual(q.evidence(rows, False), [])
        self.assertEqual(q.evidence(rows, 9), [])
        self.assertEqual(q.evidence(rows, 10), [dict(id='last', kind='exhausted', reason='provider quota exhausted')])
        self.assertEqual(q.evidence(rows + [response('good')], 10), [])
        self.assertEqual(q.evidence([rows[0], response('last', q.PRIMARY, stopReason='error',
                                                     errorId='overloaded', timestamp=10)], 10), [])


class Continuation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.json'
        self.orca = Mock()
        self.orca.latest.return_value = None
        self.orca.terminal_quota.return_value = True
        self.binding = dict(item=80, dispatch='ctx_old', task='task_same', run='run_same',
                            chat='source', item_uid='expected', profile='personal', worktree='id::/tree',
                            base='base', next='continue the test', tests='passed', pr=0)
        self.event = dict(id='old', kind='exhausted', reason='quota')
        self.state = dict(binding=self.binding, events={'old': self.event})

    def step(self):
        return q.continue_attempt(self.path, self.state, self.event, self.orca)

    def test_no_eligible_route_does_not_stop_or_launch(self):
        self.orca.eligible.return_value = False
        self.assertEqual(self.step(), 'waiting-quota')
        self.orca.stop.assert_not_called()
        self.orca.launch.assert_not_called()

    def test_stop_ack_and_unverifiable_liveness_cannot_start_writer(self):
        self.orca.eligible.return_value = True
        self.orca.prepared.return_value = True
        self.orca.latest.return_value = None
        self.orca.exited.return_value = False
        self.assertEqual(self.step(), 'stop-unconfirmed')
        self.orca.stop.assert_called_once()
        self.orca.launch.assert_not_called()
        self.assertEqual(self.step(), 'stop-unconfirmed')
        self.orca.stop.assert_called_once()

    def test_handoff_stops_and_snapshots_once_then_reconciles_replay(self):
        self.orca.eligible.return_value = True
        self.orca.prepared.return_value = True
        self.orca.latest.return_value = None
        self.orca.exited.side_effect = [False, True]
        self.orca.checkpoint.return_value = dict(head='head', dirty='patch digest', pr=12, tests='pass')
        self.orca.launch.return_value = 'ctx_successor'
        self.assertEqual(self.step(), 'handoff-started')
        self.assertEqual(self.step(), 'handoff-started')
        self.assertEqual([c[0] for c in self.orca.mock_calls],
                         ['latest', 'eligible', 'terminal_quota', 'prepared', 'exited', 'stop', 'exited', 'checkpoint', 'launch'])
        self.assertEqual(json.loads(self.path.read_text())['handoff']['successor'], 'ctx_successor')

    def test_native_confirmation_preempts_handoff_and_has_no_approval_gate(self):
        self.state['events']['native'] = dict(id='native', kind='switched', reason='quota')
        self.state['recovered'] = [self.event['id']]  # produced only by a later response on current ancestry
        self.assertEqual(self.step(), 'in-session')
        self.orca.stop.assert_not_called()
        self.orca.launch.assert_not_called()

    def test_send_failure_leaves_a_retryable_notice_and_does_not_restart(self):
        self.event.update(kind='switched', response='reply')
        self.orca.record.side_effect = [q.Unavailable('send failed'), 'e901']
        self.orca.read_fyi.return_value = (False, 'first-wake')
        self.assertEqual(q.deliver_notice(self.path, self.state, self.event, self.orca)['status'], 'pending-item')
        self.assertEqual(q.deliver_notice(self.path, self.state, self.event, self.orca)['status'], 'publish-fyi')
        self.orca.read_fyi.return_value = (True, None)
        self.assertEqual(q.deliver_notice(self.path, self.state, self.event, self.orca)['status'], 'delivered')
        self.assertEqual(q.deliver_notice(self.path, self.state, self.event, self.orca)['status'], 'delivered')
        self.assertEqual(self.orca.record.call_count, 2)
        self.orca.launch.assert_not_called()

    def test_launch_reply_lost_is_not_a_second_launch(self):
        self.orca.exited.return_value = True
        self.orca.checkpoint.return_value = {}
        self.orca.launch.side_effect = q.Unavailable('reply lost')
        self.assertEqual(self.step(), 'launch-unconfirmed')
        self.assertEqual(self.step(), 'launch-unconfirmed')
        self.orca.latest.return_value = dict(id='ctx_second', retryOfDispatchId='ctx_old')
        self.assertEqual(self.step(), 'handoff-started')
        self.orca.launch.assert_called_once()

    def test_handoff_waits_for_checkpoint_and_actual_subscription(self):
        self.binding['cwd'] = str(Path(self.tmp.name).resolve())
        source = {'dispatch': {'id': 'ctx_old', 'processIncarnation': 'structured:old'}}
        successor = {'dispatch': {'id': 'ctx_new', 'processIncarnation': 'structured:new',
                                  'runId': self.binding['run'], 'taskId': self.binding['task'],
                                  'retryOfDispatchId': 'ctx_old', 'hostScope': {'kind': 'local'}},
                     'worker': {'worktreeId': self.binding['worktree'], 'startOptions': {'launch': {'effective':
                                {'agent': 'omp', 'model': '@implement', 'effort': 'high'}}}}}
        self.orca.bound.return_value = source
        self.orca.latest.return_value = dict(id='ctx_new', retryOfDispatchId='ctx_old')
        self.orca.worker.return_value = successor
        self.orca.exited.return_value = True
        checkpoint = {'dirty': 'verified bytes'}
        self.state['handoff'] = dict(launch_intent=True, checkpoint=checkpoint)
        entries = [row('title', v=1), row('session', id='omp-session', cwd=self.binding['cwd']),
                   row('thinking_level_change', id='effort', parentId=None, thinkingLevel='high'),
                   dict(response('answered'), parentId='effort')]
        journal = Path(self.binding['cwd']) / 'journal.jsonl'
        journal.write_text(''.join(json.dumps(e) + '\n' for e in entries))
        info = journal.stat()
        witness = dict(session='new', id='omp-session', file=str(journal), device=str(info.st_dev),
                       inode=str(info.st_ino), sequence='1', leaf='answered')
        self.orca.checkpoint.return_value = {'dirty': 'mismatching bytes'}
        with self.assertRaises(q.Unavailable):
            q.bootstrap(self.state, self.orca, 'new', journal, witness)
        self.orca.checkpoint.return_value = checkpoint
        witness['sequence'] = '2'
        result = q.bootstrap(self.state, self.orca, 'new', journal, witness)
        self.assertEqual(result['proof'], dict(dispatch='ctx_new', session='new', response='answered'))
        self.orca.exited.return_value = False
        with self.assertRaises(q.Unavailable):
            q.bootstrap(self.state, self.orca, 'new', journal, witness)

    def test_chat_evidence_checks_assistant_not_owner_response_and_retries_only_new_turn(self):
        api = q.Orca(None, None)
        api.call = Mock()
        marker = '[quota-switch:ctx_old:1]'
        api.call.return_value = dict(source='chat', entries=[{'role': 'user', 'text': marker}])
        sent, turn = api.read_fyi(self.binding, marker, None)
        self.assertFalse(sent)
        self.assertTrue(turn)
        self.assertEqual(api.read_fyi(self.binding, marker, turn), (False, None))
        api.call.return_value['entries'].append({'role': 'assistant', 'text': 'FYI ' + marker})
        self.assertEqual(api.read_fyi(self.binding, marker, turn), (True, None))

    def test_checkpoint_detects_untracked_content_and_stage_changes_without_touching_worktree(self):
        repo = Path(make_repo(self.tmp.name, 'scratch@example.invalid'))
        self.binding['base'] = q.git(repo, 'rev-parse', 'HEAD').decode().strip()
        extra = repo / 'temporary-file'
        extra.write_text('before')
        first = q.snapshot(self.binding, repo)
        extra.write_text('after')
        unstaged = q.snapshot(self.binding, repo)
        self.assertNotEqual(first['dirty'], unstaged['dirty'])
        q.git(repo, 'add', extra.name)
        staged = q.snapshot(self.binding, repo)
        self.assertNotEqual(unstaged['dirty'], staged['dirty'])
        self.assertEqual(staged, q.snapshot(self.binding, repo))


if __name__ == '__main__':
    unittest.main()
