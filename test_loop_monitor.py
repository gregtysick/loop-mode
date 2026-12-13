import json
import io
import subprocess
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import sys
import uuid
import unittest
from unittest import mock
import quota_reader
import quota_policy
import quota_wait
import learning
import monitor_config
import native_goal_reader
import session_usage
import launch_monitor
import staged_workflow

import loop_monitor as m


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'goals.sqlite'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE thread_goals (thread_id TEXT, goal_id TEXT, objective TEXT, '
                       'status TEXT, token_budget INTEGER, tokens_used INTEGER, '
                       'time_used_seconds INTEGER, created_at_ms INTEGER, updated_at_ms INTEGER)')
            db.execute('INSERT INTO thread_goals VALUES (?,?,?,?,?,?,?,?,?)',
                       ('thread', 'goal', '[Loop Mode] private objective', 'active', 500, 21, 10, 1000, 2000))

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_does_not_expose_objective_and_missing_goal(self):
        rows, error = m.read_goals(self.path)
        self.assertIsNone(error)
        self.assertTrue(rows[0]['eligible'])
        self.assertNotIn('objective', rows[0])
        self.assertEqual(m.observe('missing', self.path)[1], 'Goal not found')

    def test_native_states_preserved(self):
        for status in ('active', 'paused', 'blocked', 'complete', 'budgetLimited', 'usage_limited'):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE thread_goals SET status=?', (status,))
            self.assertEqual(m.observe('thread', self.path)[0]['status'], status)

    def test_missing_and_changed_schema_fail_closed(self):
        self.assertIn('unavailable', m.read_goals(self.path.parent / 'absent')[1])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DROP TABLE thread_goals')
        self.assertIn('schema', m.read_goals(self.path)[1])

    def test_replay_deduplicates_and_preserves_actual_times(self):
        row, _ = m.observe('thread', self.path, now=0)
        path = None
        for seconds, tokens in [(0, 0), (21, 17217), (156, 74172), (302, 100083), (393, 118664)]:
            row.update(sampled_at=seconds, time_used_seconds=seconds, tokens_used=tokens,
                       status='blocked' if seconds == 393 else 'active')
            path = m.append_sample(row, self.path.parent)
            m.append_sample(row, self.path.parent)
        samples = m.load_history(path)
        self.assertEqual([s['sampled_at'] for s in samples], [0, 21, 156, 302, 393])
        self.assertEqual(samples[-1]['tokens_used'], 118664)
        self.assertIn('Native status: blocked', m.summary(samples))
        self.assertIn('118664', m.summary(samples))
        self.assertNotIn('private objective', path.read_text())

    def test_auto_marker_is_explicit(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE thread_goals SET objective='ordinary native goal'")
        self.assertFalse(m.read_goals(self.path)[0][0]['eligible'])

    def test_title_inventory_sorts_and_keeps_unknown(self):
        rows = [dict(thread_id='b-thread', status='blocked'),
                dict(thread_id='a-thread', status='active')]
        labels = m.inventory(rows, {'b-thread': 'Real title'})
        self.assertEqual([tid for _, tid in labels], ['a-thread', 'b-thread'])
        self.assertIn('Unknown title', labels[0][0])
        self.assertIn('Real title', labels[1][0])
        self.assertEqual(m.read_titles(self.path.parent / 'missing'), {})
        collisions = m.inventory([dict(thread_id='12345678-one', status='active'), dict(thread_id='12345678-two', status='active')], {})
        self.assertEqual(len(dict(collisions)), 2)

    def test_title_reader_rejects_missing_schema(self):
        self.assertEqual(m.read_titles(self.path), {})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE threads (id TEXT, title TEXT)')
            db.execute('INSERT INTO threads VALUES (?,?)', ('thread', 'A local title'))
        self.assertEqual(m.read_titles(self.path), {'thread': 'A local title'})

    def test_quota_unknown_warning_and_stale_are_honest(self):
        data = {'sampled_at': 100, 'windows': [{'name': 'primary', 'used_percent': 91},
                                              {'name': 'secondary', 'used_percent': None}]}
        self.assertIn('warning', quota_reader.quota_message(data, now=101))
        self.assertIn('unknown', quota_reader.quota_message(data, now=101))
        self.assertIn('unverified', quota_reader.quota_message(data, now=101))
        self.assertIn('stale', quota_reader.quota_message(data, now=1001))
        self.assertIn('unavailable', quota_reader.quota_message(None))
        self.assertIn('stale', quota_reader.quota_message({**data, 'sampled_at':float('nan')}, now=101))
        self.assertIn('unknown', quota_reader.quota_message({**data, 'windows':[{'name':'primary','used_percent':float('nan')}]}, now=101))

    def test_launch_failure_is_nonblocking(self):
        with mock.patch.object(launch_monitor.Path, 'exists', return_value=True), \
             mock.patch.object(launch_monitor.subprocess, 'Popen', side_effect=OSError):
            self.assertFalse(launch_monitor.launch())

    def test_terminal_packet_deduplicates_and_distinguishes_resume_cycles(self):
        row, _ = m.observe('thread', self.path, now=1)
        samples = [dict(row), dict(row, status='blocked', sampled_at=2),
                   dict(row, status='blocked', sampled_at=3)]
        first = m.write_terminal_packet(samples, self.path.parent)
        self.assertEqual(first, m.write_terminal_packet(samples, self.path.parent))
        samples.extend([dict(row, status='active', sampled_at=4),
                        dict(row, status='blocked', sampled_at=5)])
        second = m.write_terminal_packet(samples, self.path.parent)
        self.assertNotEqual(first, second)
        self.assertIn('no completion inferred', first.read_text())
        self.assertEqual(len(list(self.path.parent.glob('review-*.txt'))), 2)

    def test_window_switch_and_missing_goal_clear(self):
        rows = [dict(thread_id='first', goal_id='g1', status='active', eligible=False,
                     token_budget=None, tokens_used=5, time_used_seconds=1,
                     created_at_ms=1000, updated_at_ms=1000),
                dict(thread_id='second', goal_id='g2', status='paused', eligible=False,
                     token_budget=None, tokens_used=7, time_used_seconds=2,
                     created_at_ms=1000, updated_at_ms=1000)]
        root = m.tk.Tk()
        root.withdraw()
        try:
            real_append = m.append_sample
            with mock.patch.object(m, 'WAIT_FILE', self.path.parent / 'waits.json'), \
                 mock.patch.object(m, 'read_goals', return_value=(rows, None)) as reader, \
                 mock.patch.object(m, 'read_titles', return_value={'first': 'One', 'second': 'Two'}), \
                 mock.patch.object(m.Monitor, 'check_quota'), \
                 mock.patch.object(m.session_usage, 'read_usage', return_value=None), \
                 mock.patch.object(m.learning, 'read_events', return_value=[]), \
                 mock.patch.object(m.Monitor, 'check_native_fallback'), \
                 mock.patch.object(m, 'append_sample', side_effect=lambda sample: real_append(sample, self.path.parent)):
                window = m.Monitor(root, 'first')
                window.selection.set(next(label for label, tid in window.choices.items() if tid == 'second'))
                window.select_thread()
                self.assertEqual(window.current, 'second')
                self.assertIn('7 /', window.details.get())
                reader.return_value = ([rows[0]], None)
                window.poll()
                self.assertIn('unavailable', window.details.get())
                self.assertIn('completion is unknown', window.message.get())
                root.after_cancel(window.timer)
        finally:
            root.destroy()

    def test_preapproval_marker_is_idempotent(self):
        objective = staged_workflow.prepare_objective('Keep the approved boundaries')
        self.assertEqual(objective, '[Loop Mode] Keep the approved boundaries')
        self.assertEqual(staged_workflow.prepare_objective(objective), objective)
        with self.assertRaises(ValueError):
            staged_workflow.prepare_objective('  ')
        with mock.patch.object(launch_monitor, 'launch', return_value=False):
            self.assertFalse(staged_workflow.launch_observer())

    def test_quota_schedule_uses_latest_reset_or_bounded_fallback(self):
        self.assertEqual(quota_policy.next_quota_check([{'resets_at': 120}, {'resets_at': 200}], 100), 260)
        self.assertEqual(quota_policy.next_quota_check([{'resets_at': None}], 100), 1000)
        self.assertEqual(quota_policy.next_quota_check([{'resets_at': 99}], 100), 1000)

    def test_quota_recovery_fails_closed_for_owner_and_identity_holds(self):
        wait = dict(opt_in=True, reason='quota', thread_id='t', goal_id='g',
                    account_binding_verified=True, account_key='acct', model_key='model', contract_hash='hash', token_budget=None, repair_count=1, monitor_imposed=True)
        actual = dict(thread_id='t', goal_id='g', account_binding_verified=True, account_key='acct', model_key='model', contract_hash='hash', token_budget=None, repair_count=1, other_hold=False, owner_pause=False, budget_exhausted=False, status='paused')
        quota = dict(account_key='acct', model_key='model', model_applicability_verified=True, windows_complete=True, sampled_at=100, ordinary_usage_allowed=True, spend_control_reached=False, reached_type=None, windows=[{'used_percent': 2}])
        self.assertEqual(quota_policy.recovery_decision(wait, actual, quota, 101), 'qualified-control-required')
        self.assertEqual(quota_policy.recovery_decision(wait, {**actual, 'owner_pause': None}, quota, 101), 'protected-hold')
        self.assertEqual(quota_policy.recovery_decision({**wait, 'thread_id': None}, {**actual, 'thread_id': None}, quota, 101), 'identity-mismatch')
        self.assertEqual(quota_policy.recovery_decision({**wait, 'contract_hash': None}, {**actual, 'contract_hash': None}, quota, 101), 'manual-contract-verification')
        self.assertEqual(quota_policy.recovery_decision({**wait, 'opt_in': 'yes'}, actual, quota, 101), 'no-action')
        for extra, expected in [({'owner_pause': True}, 'protected-hold'),
                                ({'budget_exhausted': True}, 'protected-hold'),
                                ({'goal_id': 'other'}, 'identity-mismatch'),
                                ({'account_binding_verified': False}, 'manual-account-verification'),
                                ({'status': 'complete'}, 'no-action'),
                                ({'contract_hash': 'different'}, 'manual-contract-verification'),
                                ({'repair_count': 0}, 'manual-contract-verification')]:
            self.assertEqual(quota_policy.recovery_decision(wait, {**actual, **extra}, quota, 101), expected)
        self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'ordinary_usage_allowed': False}, 101), 'wait-quota')
        self.assertEqual(quota_policy.recovery_decision(wait, actual, quota, 2000), 'check-quota')
        self.assertEqual(quota_policy.recovery_decision(wait, actual, None, 101), 'check-quota')
        self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'account_key': 'wrong'}, 101), 'manual-account-verification')
        self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'spend_control_reached':True}, 101), 'protected-hold')
        self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'reached_type':'workspace_owner_credits_depleted'}, 101), 'protected-hold')
        self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'reached_type':'rate_limit_reached'}, 101), 'wait-quota')
        self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'model_applicability_verified': False}, 101), 'manual-model-verification')
        self.assertEqual(quota_policy.recovery_decision({**wait, 'monitor_imposed': False}, {**actual, 'status': 'usageLimited'}, quota, 101), 'qualified-control-required')
        self.assertEqual(quota_policy.recovery_decision({**wait, 'monitor_imposed': False}, actual, quota, 101), 'manual-state-verification')

    def test_account_binding_only_displays_observed_match(self):
        data = dict(account_key='x', sampled_at=100, windows=[], ordinary_usage_allowed=True)
        self.assertIn('matches selected thread', quota_reader.quota_message(data, now=101, thread_account='x'))
        self.assertIn('account mismatch', quota_reader.quota_message(data, now=101, thread_account='y'))
        self.assertIn('unverified', quota_reader.quota_message(data, now=101))
        self.assertEqual(m.read_thread_accounts(self.path), {})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE threads (id TEXT, creator_account_id TEXT)')
            db.execute('INSERT INTO threads VALUES (?,?)', ('thread', 'private-account'))
        self.assertEqual(m.read_thread_accounts(self.path), {'thread': m.local_key('private-account')})

    def test_quota_wait_restart_and_coalesced_overdue_checks(self):
        one = dict(opt_in=True, reason='quota', account_key='acct', thread_id='one', next_check=120)
        two = {**one, 'thread_id': 'two'}
        path = self.path.parent / 'waits.json'
        quota_wait.save_waits(path, [one, two])
        restored = quota_wait.load_waits(path)
        self.assertEqual(restored, [one, two])
        self.assertEqual(quota_wait.due_accounts(restored, now=119), [])
        self.assertEqual(quota_wait.due_accounts(restored, now=200), ['acct'])
        self.assertEqual(quota_wait.due_accounts([one, {**one, 'account_key':17}, {**one, 'opt_in':'yes'}], now=200), ['acct'])
        self.assertEqual(quota_wait.schedule_wait(one, [], 200, error=True)['next_check'], 1100)
        self.assertEqual(quota_wait.schedule_wait({**one, 'connection_errors': 2}, [], 200, error=True)['next_check'], 3800)
        self.assertEqual(quota_wait.schedule_wait(one, [{'resets_at': 500, 'used_percent': 100}, {'resets_at': 800, 'used_percent': 99}], 200)['next_check'], 860)
        path.write_text('{bad', encoding='utf8')
        self.assertIsNone(quota_wait.load_waits(path))
        path.write_text(json.dumps({'version':1,'waits':[{'next_check':1e308}]}), encoding='utf8')
        self.assertIsNone(quota_wait.load_waits(path, now=100))
        path.write_text(json.dumps({'version':1,'waits':[{'next_check':100 + quota_policy.MAX_RESET_HORIZON + 3600}]}), encoding='utf8')
        self.assertIsNotNone(quota_wait.load_waits(path, now=100))
        path.write_text(json.dumps({'version':1,'waits':[{'wait_started':-1}]}), encoding='utf8')
        self.assertIsNone(quota_wait.load_waits(path, now=100))
        path.write_text('{\"version\":1,\"waits\":[{\"next_check\":NaN}]}', encoding='utf8')
        self.assertIsNone(quota_wait.load_waits(path))
        path.write_text(json.dumps({'version':1,'waits':[{'observe_only':True,'thread_id':'t','goal_id':'g','account_key':'a','wait_started':None}]}), encoding='utf8')
        self.assertIsNone(quota_wait.load_waits(path))
        path.write_text('{"version":1,"waits":["bad"]}', encoding='utf8')
        self.assertIsNone(quota_wait.load_waits(path))

    def test_quota_wait_observation_requires_authoritative_matched_evidence(self):
        row = dict(thread_id='t', goal_id='g', eligible=True, status='usageLimited')
        quota = dict(account_key='a', sampled_at=100, ordinary_usage_allowed=False,
                     reached_type='rate_limit_reached', spend_control_reached=False,
                     windows=[dict(resets_at=500,used_percent=100), dict(resets_at=800,used_percent=99)])
        self.assertEqual(quota_wait.observe_quota_waits([], [row], {'t': 'wrong'}, quota, 100), [])
        self.assertEqual(quota_wait.observe_quota_waits([], [row], {'t': 'a'}, {**quota, 'spend_control_reached': True}, 100), [])
        waits = quota_wait.observe_quota_waits([], [row], {'t': 'a'}, quota, 100)
        self.assertEqual(waits[0]['next_check'], 860)
        self.assertTrue(waits[0]['observe_only'])
        self.assertEqual(quota_policy.recovery_decision(waits[0], {}, {}, 100), 'no-action')
        self.assertIsNone(quota_wait.reconcile_native_status(waits, [{**row, 'status':'complete'}])[0]['next_check'])
        self.assertIsNone(quota_wait.reconcile_native_status(waits, [])[0]['next_check'])
        self.assertEqual(quota_wait.reconcile_native_status(waits, [row])[0]['next_check'], 860)
        self.assertEqual(quota_wait.observe_quota_waits(waits, [row], {'t': 'a'}, quota, 101), waits)
        later = quota_wait.reconcile_observed_waits(waits, {**quota, 'sampled_at': 861, 'ordinary_usage_allowed': True, 'reached_type':None, 'windows':[dict(used_percent=5)]}, 861)
        self.assertIsNone(later[0]['next_check'])
        self.assertIn('unverified', later[0]['observation_state'])
        still_high = quota_wait.reconcile_observed_waits(waits, {**quota, 'sampled_at':861, 'ordinary_usage_allowed':True, 'reached_type':None}, 861)
        self.assertEqual(still_high[0]['observation_state'], 'window-availability-unknown-or-high')
        self.assertGreater(still_high[0]['next_check'], 861)
        missing = quota_wait.reconcile_observed_waits(waits, {**quota, 'sampled_at':861, 'ordinary_usage_allowed':True, 'reached_type':None, 'windows':[]}, 861)
        self.assertEqual(missing[0]['next_check'], 1761)
        spend_hold = quota_wait.reconcile_observed_waits(waits, {**quota, 'sampled_at':861, 'ordinary_usage_allowed':True, 'spend_control_reached':True}, 861)
        self.assertEqual(spend_hold[0]['observation_state'], 'other-or-unknown-hold-manual-review')
        lingering = quota_wait.reconcile_observed_waits(waits, {**quota, 'sampled_at':861, 'ordinary_usage_allowed':True}, 861)
        self.assertEqual(lingering[0]['observation_state'], 'waiting')

    def test_window_persists_observed_wait_and_schedules_without_control(self):
        row = dict(thread_id='t', goal_id='g', status='usageLimited', eligible=True,
                   token_budget=None, tokens_used=5, time_used_seconds=1,
                   created_at_ms=1000, updated_at_ms=1000)
        quota = dict(account_key='a', sampled_at=100, ordinary_usage_allowed=False,
                     reached_type='rate_limit_reached', spend_control_reached=False,
                     windows=[dict(name='primary', used_percent=100, resets_at=500)])
        root = m.tk.Tk(); root.withdraw()
        real_append, real_packet = m.append_sample, m.write_terminal_packet
        try:
            with mock.patch.object(m, 'WAIT_FILE', self.path.parent / 'private-waits.json'), \
                 mock.patch.object(m, 'read_goals', return_value=([row], None)), \
                 mock.patch.object(m, 'read_titles', return_value={'t': 'Example'}), \
                 mock.patch.object(m, 'read_thread_accounts', return_value={'t': 'a'}), \
                 mock.patch.object(m.Monitor, 'check_quota'), \
                 mock.patch.object(m.session_usage, 'read_usage', return_value=None), \
                 mock.patch.object(m.learning, 'read_events', return_value=[]), \
                 mock.patch.object(m.Monitor, 'check_native_fallback'), \
                 mock.patch.object(m, 'append_sample', side_effect=lambda x: real_append(x, self.path.parent)), \
                 mock.patch.object(m, 'write_terminal_packet', side_effect=lambda x: real_packet(x, self.path.parent)), \
                 mock.patch.object(m.time, 'time', return_value=100):
                window = m.Monitor(root, 't')
                window.quota_data = quota
                window.poll()
                self.assertEqual(window.quota_next, 560)
                self.assertIn('Manual recovery only', window.wait_message.get())
                saved = quota_wait.load_waits(m.WAIT_FILE)
                self.assertEqual(saved[0]['goal_id'], 'g')
                self.assertTrue(saved[0]['observe_only'])
                window.current = None
                window.thread.set('')
                window.quota_next = 0
                window.update_quota_waits([row], {'t': 'a'}, None)
                self.assertEqual(window.quota_next, 560)
                root.after_cancel(window.timer)
        finally:
            root.destroy()

    def test_staged_activation_preserves_exact_approval_even_if_monitor_fails(self):
        objective = staged_workflow.prepare_objective('Do the authorized work.')
        activate = mock.Mock(return_value='native result')
        result = staged_workflow.activate_approved(objective, objective, activate, launch=lambda: False)
        self.assertEqual(result, ('native result', False))
        activate.assert_called_once_with(objective)
        activate.reset_mock()
        with self.assertRaises(ValueError):
            staged_workflow.activate_approved(objective, objective + ' changed', activate, launch=lambda: True)
        activate.assert_not_called()
        def failing_launch():
            raise RuntimeError('observer unavailable')
        self.assertEqual(staged_workflow.activate_approved(objective, objective, activate, launch=failing_launch), ('native result', False))

    def test_explicit_learning_deduplicates_and_distinguishes_wait_from_retry(self):
        event = dict(id='one', kind='waiting', timestamp=10, fingerprint='a' * 64, summary='Await receipt')
        self.assertTrue(learning.append_event(self.path.parent, 'goal', event))
        self.assertFalse(learning.append_event(self.path.parent, 'goal', event))
        path = learning.event_path(self.path.parent, 'goal')
        self.assertIn('Waiting explicitly', learning.assess(learning.read_events(path)))
        for n in (2, 3):
            learning.append_event(self.path.parent, 'goal', dict(id=str(n), kind='retry', timestamp=n, fingerprint='a' * 64, summary='Attempt recorded'))
        self.assertIn('Repeated retry', learning.assess(learning.read_events(path)))
        self.assertNotIn('private objective', path.read_text())
        path.write_text('{broken', encoding='utf8')
        with self.assertRaises(ValueError):
            learning.append_event(self.path.parent, 'goal', event)

    def test_corrupt_history_is_not_silently_appended(self):
        row, _ = m.observe('thread', self.path, now=1)
        path = self.path.parent / ('history-' + m.local_key(row['goal_id']) + '.jsonl')
        path.write_text('{broken', encoding='utf8')
        with self.assertRaises(OSError):
            m.append_sample(row, self.path.parent)
        self.assertEqual(path.read_text(encoding='utf8'), '{broken')

    def test_persisted_future_wait_does_not_check_early_on_restart(self):
        wait = dict(thread_id='t', goal_id='g', account_key='a', reason='quota',
                    opt_in=True, observe_only=True, wait_started=20, next_check=560)
        wait_file = self.path.parent / 'restart-waits.json'
        quota_wait.save_waits(wait_file, [wait])
        row = dict(thread_id='t', goal_id='g', status='usageLimited', eligible=True,
                   token_budget=None, tokens_used=5, time_used_seconds=1,
                   created_at_ms=1000, updated_at_ms=1000)
        root = m.tk.Tk(); root.withdraw(); real_append=m.append_sample; real_packet=m.write_terminal_packet
        try:
            with mock.patch.object(m, 'WAIT_FILE', wait_file), \
                 mock.patch.object(m, 'read_goals', return_value=([row], None)), \
                 mock.patch.object(m, 'read_titles', return_value={}), \
                 mock.patch.object(m, 'read_thread_accounts', return_value={'t':'a'}), \
                 mock.patch.object(m.threading, 'Thread') as worker, \
                 mock.patch.object(m.session_usage, 'read_usage', return_value=None), \
                 mock.patch.object(m.learning, 'read_events', return_value=[]), \
                 mock.patch.object(m, 'append_sample', side_effect=lambda x: real_append(x, self.path.parent)), \
                 mock.patch.object(m, 'write_terminal_packet', side_effect=lambda x: real_packet(x, self.path.parent)), \
                 mock.patch.object(m.time, 'time', return_value=100):
                window = m.Monitor(root)
                self.assertEqual(window.quota_next, 560)
                worker.assert_not_called()
                root.after_cancel(window.timer)
        finally:
            root.destroy()

    def test_new_marked_goal_attaches_to_existing_observer_once(self):
        base = dict(thread_id='old', goal_id='old-goal', status='active', eligible=True,
                    token_budget=None, tokens_used=5, time_used_seconds=1,
                    created_at_ms=1000, updated_at_ms=1000)
        new = dict(base, thread_id='new', goal_id='new-goal')
        root = m.tk.Tk(); root.withdraw(); real_append=m.append_sample
        try:
            with mock.patch.object(m, 'WAIT_FILE', self.path.parent / 'waits.json'), \
                 mock.patch.object(m, 'read_goals', return_value=([base], None)) as reader, \
                 mock.patch.object(m, 'read_titles', return_value={}), \
                 mock.patch.object(m.Monitor, 'check_quota'), \
                 mock.patch.object(m.session_usage, 'read_usage', return_value=None), \
                 mock.patch.object(m.learning, 'read_events', return_value=[]), \
                 mock.patch.object(m.Monitor, 'check_native_fallback'), \
                 mock.patch.object(m, 'append_sample', side_effect=lambda x: real_append(x, self.path.parent)):
                window=m.Monitor(root, 'old')
                reader.return_value=([base, new], None)
                window.poll()
                self.assertEqual(window.current, 'new')
                self.assertIn('new', window.selection.get())
                window.thread.set('old'); window.attach()
                self.assertEqual(window.current, 'old')
                window.poll()
                self.assertEqual(window.current, 'old')
                reader.return_value = ([base, new, dict(base, thread_id='third', goal_id='g3'), dict(base, thread_id='fourth', goal_id='g4')], None)
                window.poll()
                self.assertEqual(window.current, 'old')
                self.assertIn('Multiple new marked goals', window.message.get())
                root.after_cancel(window.timer)
        finally:
            root.destroy()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows mutex')
    def test_windows_mutex_reports_existing_instance(self):
        name = 'Local\\LoopMonitor-test-' + uuid.uuid4().hex
        kernel, first, exists1 = m.create_windows_mutex(name)
        kernel2, second, exists2 = m.create_windows_mutex(name)
        try:
            self.assertFalse(exists1)
            self.assertTrue(exists2)
        finally:
            kernel2.CloseHandle(second)
            kernel.CloseHandle(first)

    def test_monitor_settings_are_bounded_and_optional(self):
        self.assertEqual(monitor_config.read_config({})['fallback_seconds'], 900)
        c = monitor_config.read_config({'LOOP_MONITOR_WARN_PERCENT':'85', 'LOOP_MONITOR_HOLD_PERCENT':'94',
                                        'LOOP_MONITOR_RESET_GRACE_SECONDS':'120', 'LOOP_MONITOR_UNKNOWN_CHECK_SECONDS':'3600'})
        self.assertEqual((c['warn_percent'], c['hold_percent'], c['grace_seconds'], c['fallback_seconds']), (85, 94, 120, 3600))
        c = monitor_config.read_config({'LOOP_MONITOR_WARN_PERCENT':'99', 'LOOP_MONITOR_HOLD_PERCENT':'50',
                                        'LOOP_MONITOR_UNKNOWN_CHECK_SECONDS':'1'})
        self.assertEqual((c['warn_percent'], c['hold_percent'], c['fallback_seconds']), (90, 95, 900))

    def test_native_fallback_never_invents_identity_or_persists_objective(self):
        goal = dict(threadId='t', status='active', tokensUsed=20, timeUsedSeconds=3,
                    updatedAt=100, tokenBudget=None, objective='private text')
        snapshot = native_goal_reader.normalize_goal(goal, 't', '0.170.0', 101)
        self.assertEqual(snapshot['updated_at_ms'], 100000)
        self.assertNotIn('objective', snapshot)
        self.assertNotIn('goal_id', snapshot)
        self.assertIsNone(native_goal_reader.normalize_goal(goal, 'wrong', '0.170.0', 101))
        self.assertIsNone(native_goal_reader.normalize_goal({**goal, 'tokensUsed': None}, 't', '0.170.0', 101))

    def test_native_timestamp_only_churn_does_not_grow_history(self):
        row, _ = m.observe('thread', self.path, now=1)
        path = m.append_sample(row, self.path.parent)
        m.append_sample({**row, 'updated_at_ms': row['updated_at_ms'] + 1000, 'sampled_at': 2}, self.path.parent)
        self.assertEqual(len(m.load_history(path)), 1)

    def test_new_marked_goal_seen_paused_attaches_when_first_active(self):
        base = dict(thread_id='old', goal_id='g-old', status='active', eligible=True,
                    token_budget=None, tokens_used=5, time_used_seconds=1,
                    created_at_ms=1000, updated_at_ms=1000)
        staged = dict(base, thread_id='new', goal_id='g-new', status='paused')
        root=m.tk.Tk();root.withdraw();real_append=m.append_sample
        try:
            with mock.patch.object(m, 'WAIT_FILE', self.path.parent / 'waits.json'), \
                 mock.patch.object(m, 'read_goals', return_value=([base, staged], None)) as reader, \
                 mock.patch.object(m, 'read_titles', return_value={}), \
                 mock.patch.object(m.Monitor, 'check_quota'), \
                 mock.patch.object(m.session_usage, 'read_usage', return_value=None), \
                 mock.patch.object(m.learning, 'read_events', return_value=[]), \
                 mock.patch.object(m, 'append_sample', side_effect=lambda x: real_append(x, self.path.parent)):
                window=m.Monitor(root, 'old')
                reader.return_value=([base, {**staged, 'status':'active'}], None)
                window.poll()
                self.assertEqual(window.current, 'new')
                root.after_cancel(window.timer)
        finally:
            root.destroy()

    def test_failed_reader_workers_reset_flags_and_report_unavailable(self):
        window = object.__new__(m.Monitor)
        window.quota_running=False;window.quota_next=0;window.quota_data={'old':True};window.quota_error_at=0
        window.current='thread';window.fallback_running=False;window.fallback_thread=None
        window.fallback_data={'old':True};window.fallback_next=0
        class ImmediateThread:
            def __init__(self, target, daemon): self.target=target
            def start(self): self.target()
        with mock.patch.object(m.threading, 'Thread', ImmediateThread), \
             mock.patch.object(m.time, 'time', return_value=100), \
             mock.patch.object(m.quota_reader, 'read_local_quota', side_effect=RuntimeError('reader failed')), \
             mock.patch.object(m.native_goal_reader, 'read_goal', side_effect=RuntimeError('reader failed')):
            window.check_quota();window.check_native_fallback()
        self.assertFalse(window.quota_running);self.assertIsNone(window.quota_data)
        self.assertEqual(window.quota_error_at, 100)
        self.assertFalse(window.fallback_running);self.assertIsNone(window.fallback_data)

    def test_reader_cleanup_bounds_post_kill_wait(self):
        goal = dict(threadId='t', status='active', tokensUsed=1, timeUsedSeconds=2, updatedAt=3)
        streams = [
            (quota_reader, [dict(id=1,result={}), dict(id=2,result={'account':{}}),
                            dict(id=3,result={'rateLimits':{}})], lambda: quota_reader.read_local_quota()),
            (native_goal_reader, [dict(id=1,result={'userAgent':'codex/0.170.0'}),
                                  dict(id=2,result={'goal':goal})], lambda: native_goal_reader.read_goal('t')),
        ]
        for module, responses, call in streams:
            proc=mock.Mock();proc.stdin=io.StringIO()
            proc.stdout=io.StringIO(''.join(json.dumps(x)+'\n' for x in responses))
            proc.wait.side_effect=subprocess.TimeoutExpired('fixture',2)
            with mock.patch.object(module.subprocess, 'Popen', return_value=proc):
                self.assertIsNotNone(call())
            proc.terminate.assert_called_once();proc.kill.assert_called_once()
            self.assertEqual(proc.wait.call_count, 3)

    def test_session_usage_reads_only_minimal_matching_event_and_fails_closed(self):
        root = self.path.parent / 'codex'; sessions = root / 'sessions'; sessions.mkdir(parents=True)
        log = sessions / 'fixture.jsonl'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE threads (id TEXT, rollout_path TEXT)')
            db.execute('INSERT INTO threads VALUES (?,?)', ('thread', str(log)))
        counts = dict(input_tokens=100, cached_input_tokens=20, output_tokens=10,
                      reasoning_output_tokens=3, total_tokens=110)
        event = dict(type='event_msg', timestamp='2026-12-13T00:00:00Z',
                     payload=dict(type='token_count', info=dict(total_token_usage=counts)))
        log.write_text(json.dumps({'type':'response_item','payload':{'text':'private message'}})+'\n'+json.dumps(event)+'\n',encoding='utf8')
        result = session_usage.read_usage('thread', self.path, root)
        self.assertEqual(result['total_tokens'], 110)
        self.assertIsNone(result['cache_write_input_tokens'])
        self.assertNotIn('private message', str(result))
        self.assertIsNone(session_usage.read_usage('missing', self.path, root))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE threads SET rollout_path=?', (str(self.path),))
        self.assertIsNone(session_usage.read_usage('thread', self.path, root))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE threads SET rollout_path=?', (str(log),))
        log.write_text(json.dumps({**event, 'payload':{'type':'token_count','info':{'total_token_usage':{'total_tokens':2}}}}),encoding='utf8')
        self.assertIsNone(session_usage.read_usage('thread', self.path, root))
        log.write_text('x' * 300000 + '\n' + json.dumps(event) + '\n', encoding='utf8')
        self.assertEqual(session_usage.read_usage('thread', self.path, root)['total_tokens'], 110)
        bad = {**event, 'payload': {'type': 'token_count', 'info': {'total_token_usage': {'total_tokens': 2}}}}
        log.write_text(json.dumps(event) + '\n' + json.dumps(bad) + '\n', encoding='utf8')
        self.assertIsNone(session_usage.read_usage('thread', self.path, root))

    def test_correction_notice_is_identity_scoped_and_never_auto_resumes(self):
        events = [dict(kind='resolution', id='one', timestamp=1, fingerprint='a'*64, summary='Reported')]
        notice = learning.correction_notice(events, 'blocked', True)
        self.assertIn('Verify the current blocker and all other holds', notice)
        self.assertIn('no automatic action', notice)
        self.assertEqual(learning.correction_notice(events, 'paused', True), '')
        self.assertEqual(learning.correction_notice(events, 'active', True), '')
        self.assertEqual(learning.correction_notice(events, 'blocked', False), '')
        self.assertIn('unavailable', learning.correction_notice(None, 'blocked', True))
        self.assertEqual(learning.correction_notice([], 'blocked', True), '')

    def test_window_correction_notice_is_cleared_for_owner_pause(self):
        row = dict(thread_id='thread', goal_id='g', status='blocked', eligible=True,
                   token_budget=None, tokens_used=5, time_used_seconds=1,
                   created_at_ms=1000, updated_at_ms=1000)
        events = [dict(id='resolved', kind='resolution', timestamp=1, fingerprint='a'*64, summary='Reported')]
        root=m.tk.Tk();root.withdraw();real_append=m.append_sample
        try:
            with mock.patch.object(m, 'WAIT_FILE', self.path.parent / 'waits.json'), \
                 mock.patch.object(m, 'read_goals', return_value=([row], None)) as reader, \
                 mock.patch.object(m, 'read_titles', return_value={}), \
                 mock.patch.object(m.Monitor, 'check_quota'), \
                 mock.patch.object(m.session_usage, 'read_usage', return_value=None), \
                 mock.patch.object(m.learning, 'read_events', return_value=events) as evidence_reader, \
                 mock.patch.object(m, 'write_terminal_packet'), \
                 mock.patch.object(m, 'append_sample', side_effect=lambda x:real_append(x, self.path.parent)):
                window=m.Monitor(root, 'thread')
                self.assertIn('Correction recorded', window.evidence.get())
                window.poll();self.assertIn('no automatic action', window.evidence.get())
                evidence_reader.return_value=[dict(kind='waiting',fingerprint='a'*64)]
                window.poll();self.assertIn('Waiting explicitly', window.evidence.get())
                evidence_reader.return_value=[dict(kind='retry',fingerprint='a'*64),dict(kind='retry',fingerprint='a'*64)]
                window.poll();self.assertIn('Repeated retry', window.evidence.get())
                reader.return_value=([{**row, 'status':'paused'}], None)
                window.poll();self.assertNotIn('Correction recorded', window.evidence.get())
                root.after_cancel(window.timer)
        finally:
            root.destroy()

    def test_quota_policy_rejects_nonfinite_and_out_of_range_data(self):
        wait = dict(opt_in=True, reason='quota', thread_id='t', goal_id='g', account_binding_verified=True,
                    account_key='a', model_key='m', contract_hash='h', token_budget=None, repair_count=1, monitor_imposed=True)
        actual = dict(thread_id='t', goal_id='g', account_binding_verified=True, account_key='a', model_key='m',
                      contract_hash='h', token_budget=None, repair_count=1, other_hold=False, owner_pause=False,
                      budget_exhausted=False, status='paused')
        quota = dict(account_key='a', model_key='m', model_applicability_verified=True, windows_complete=True,
                     sampled_at=100, ordinary_usage_allowed=True, spend_control_reached=False, reached_type=None, windows=[dict(used_percent=5)])
        for value in (float('nan'), float('inf'), -1, 101, True, 10**400):
            self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'windows':[dict(used_percent=value)]}, 101), 'check-quota')
        self.assertEqual(quota_policy.next_quota_check([dict(resets_at=float('nan'))], 100), 1000)
        self.assertEqual(quota_policy.next_quota_check(['invalid'], 100), 1000)
        self.assertEqual(quota_policy.next_quota_check([dict(resets_at=10**100)], 100), 1000)
        self.assertEqual(quota_policy.recovery_decision(wait, actual, {**quota, 'windows':['invalid']}, 101), 'check-quota')
        self.assertEqual(quota_policy.recovery_decision({**wait,'account_binding_verified':'yes'}, actual, quota, 101), 'manual-account-verification')
        self.assertEqual(quota_policy.recovery_decision({**wait,'repair_count':True}, {**actual,'repair_count':True}, quota, 101), 'manual-contract-verification')
        observed = [dict(observe_only=True, account_key='a', last_verified=10, next_check=200)]
        self.assertEqual(quota_wait.reconcile_observed_waits(observed, {**quota,'sampled_at':-1000}, 101), observed)
        self.assertEqual(quota_wait.reconcile_observed_waits(observed, {**quota,'sampled_at':102}, 101), observed)

    def test_window_does_not_clear_wait_when_ordinary_allowed_but_window_high(self):
        root_dir = self.path.parent
        wait = dict(thread_id='t', goal_id='g', account_key='a', reason='quota', opt_in=True,
                    observe_only=True, wait_started=50, last_verified=60, next_check=100)
        state_path = root_dir / 'waits-gui.json'; quota_wait.save_waits(state_path, [wait])
        row = dict(thread_id='t', goal_id='g', status='usageLimited', eligible=True,
                   token_budget=None, tokens_used=5, time_used_seconds=1, created_at_ms=1000, updated_at_ms=1000)
        quota = dict(account_key='a', sampled_at=100, ordinary_usage_allowed=True, reached_type=None,
                     spend_control_reached=False, windows=[dict(name='primary', used_percent=98, resets_at=500)])
        root=m.tk.Tk();root.withdraw();real_append=m.append_sample
        try:
            with mock.patch.object(m, 'WAIT_FILE', state_path), \
                 mock.patch.object(m, 'read_goals', return_value=([row], None)), \
                 mock.patch.object(m, 'read_titles', return_value={}), \
                 mock.patch.object(m, 'read_thread_accounts', return_value={'t':'a'}), \
                 mock.patch.object(m.Monitor, 'check_quota'), \
                 mock.patch.object(m.session_usage, 'read_usage', return_value=None), \
                 mock.patch.object(m.learning, 'read_events', return_value=[]), \
                 mock.patch.object(m, 'write_terminal_packet'), \
                 mock.patch.object(m, 'append_sample', side_effect=lambda x:real_append(x, root_dir)), \
                 mock.patch.object(m.time, 'time', return_value=100):
                window=m.Monitor(root, 't');window.quota_data=quota;window.poll()
                self.assertIn('window-availability-unknown-or-high', window.wait_message.get())
                self.assertIn('Manual recovery only', window.wait_message.get())
                self.assertEqual(window.quota_next, 560)
                root.after_cancel(window.timer)
        finally:
            root.destroy()

    def test_malformed_rpc_shapes_fail_closed_without_worker_exception(self):
        responses = [dict(id=1,result={}), dict(id=2,result={'account':{}}),
                     dict(id=3,result={'rateLimits':{'primary':'not-an-object'}})]
        proc=mock.Mock();proc.stdin=io.StringIO()
        proc.stdout=io.StringIO(''.join(json.dumps(x)+'\n' for x in responses));proc.wait.return_value=0
        with mock.patch.object(quota_reader.subprocess, 'Popen', return_value=proc):
            self.assertIsNone(quota_reader.read_local_quota())
        proc=mock.Mock();proc.stdin=io.StringIO()
        proc.stdout=io.StringIO(json.dumps(dict(id=1,result={'userAgent':None}))+'\n');proc.wait.return_value=0
        with mock.patch.object(native_goal_reader.subprocess, 'Popen', return_value=proc):
            self.assertIsNone(native_goal_reader.read_goal('thread'))

    def test_stale_label_does_not_change_native_status(self):
        self.assertEqual(m.freshness(1000, 122), (121, 'stale timestamp'))
        self.assertEqual(m.freshness(1000, 121), (120, 'recent timestamp'))
        self.assertNotIn('/', m.local_key('../unsafe'))


if __name__ == '__main__':
    unittest.main()
