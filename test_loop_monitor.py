import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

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

    def test_stale_label_does_not_change_native_status(self):
        self.assertEqual(m.freshness(1000, 122), (121, 'stale timestamp'))
        self.assertEqual(m.freshness(1000, 121), (120, 'recent timestamp'))
        self.assertNotIn('/', m.local_key('../unsafe'))


if __name__ == '__main__':
    unittest.main()
