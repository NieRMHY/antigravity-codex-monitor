"""DSH receipt selection, scoped to disposable chats and SQLite databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_issue91 as legacy
from test_issue91 import routing, alerts, watch, events, followup_hook


class Receipts(unittest.TestCase):
    add_job = legacy.Notifications.add_job

    def setUp(self):
        legacy.Notifications.setUp(self)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.confirm = stack.enter_context(patch.object(watch, 'confirm'))
        self.available = stack.enter_context(patch.object(events, 'available', return_value=True))
        followup_hook.save(routing.database().parent / '.monitor-listener.json', dict(dsh_alerts=1))

    def prefs(self, owner=None):
        with routing.connection() as db:
            return watch.preferences(db, owner or self.owner)

    def select(self, **changes):
        return watch.save_preferences(self.owner, self.prefs()['revision'], changes)

    def start(self, did='first', spec=None, *, executor='dsh', retry=False, timer=False, panel=None):
        with routing.connection(True) as db:
            job = db.execute('SELECT * FROM jobs WHERE id=?', (did,)).fetchone()
            if not timer:
                events.register_in_transaction(db, job['conversation'], did)
            if not retry:
                alerts.bind(db, job['conversation'], did, spec, parent=job['parent_dispatch_id'])
            alerts.check_start(db, job, executor, retry=retry, panel_receipt=panel)
            p = alerts.policy(db, did)
            return p['policy'] if p else 'normal'

    def test_legacy_default_inheritance_and_stale_settings(self):
        self.assertEqual(self.prefs()['policy'], 'normal')
        with routing.connection(True) as db:
            db.execute('CREATE TABLE monitor_watch_preferences(owner TEXT PRIMARY KEY,policy TEXT,desktop INTEGER,revision INTEGER)')
            db.execute('INSERT INTO monitor_watch_preferences VALUES(?,?,1,5)', (self.owner,'normal'))
        routing.save_global_defaults(dsh_receipt='silent', receipt_revision=0)
        self.assertEqual(self.prefs('other')['policy'], 'silent')
        self.assertEqual(self.prefs()['policy'], 'normal')
        with self.assertRaisesRegex(ValueError, 'Refresh'):
            routing.save_global_defaults(dsh_receipt='normal', receipt_revision=0)
        self.assertTrue(self.select(policy='inherit')['desktop'])
        self.assertEqual(self.start(), 'silent')
        self.assertEqual(self.select(policy='normal')['policy'], 'normal')
        with self.assertRaisesRegex(ValueError, 'Refresh'):
            watch.save_preferences(self.owner, 5, {'policy':'silent'})
        self.assertEqual(self.start(retry=True), 'silent')

    def test_only_one_concurrent_launch_gets_the_override(self):
        self.add_job('second')
        version = self.select(next_policy='silent')['revision']
        self.assertIsNone(self.prefs('other')['next_policy'])
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(self.start, ['first','second']), ['normal','silent'])
        self.assertIsNone(self.prefs()['next_policy'])
        self.assertEqual(self.prefs()['revision'], version+1)
        with self.assertRaisesRegex(ValueError, 'Refresh'):
            watch.save_preferences(self.owner, version, {'next_policy':'silent'})

    def test_turn_only_inherits_and_explicit_wins(self):
        self.select(policy='silent')
        with patch('dsh_native.descriptor', return_value=None), patch('dsh_native.available', return_value=True):
            self.assertEqual(self.start(spec=alerts.options(notify_mode='turn')), 'silent')
        self.add_job('second')
        self.select(next_policy='silent')
        self.assertEqual(self.start('second', alerts.options('normal')), 'normal')
        self.assertIsNone(self.prefs()['next_policy'])
        with routing.connection() as db:
            alerts.replay(db, 'second', alerts.options('normal'))
            self.assertEqual(alerts.policy(db, 'first')['notify'], 'turn')

    def test_retry_parent_and_codex_leave_next_intact(self):
        self.assertEqual(self.start(), 'normal')
        self.select(policy='silent')
        self.select(next_policy='silent')
        self.assertEqual(self.start(retry=True), 'normal')
        self.add_job('reply', parent='first')
        self.assertEqual(self.start('reply'), 'normal')
        self.add_job('other')
        self.start('other', executor='codex')
        self.assertEqual(self.prefs()['next_policy'], 'silent')
        self.add_job('resume')
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET resume='session-a' WHERE id='resume'")
        self.assertEqual(self.start('resume'), 'silent')
        self.assertIsNone(self.prefs()['next_policy'])
        self.select(policy='normal')
        self.add_job('child', parent='resume')
        self.assertEqual(self.start('child'), 'silent')
        self.add_job('edited', parent='resume')
        self.assertEqual(self.start('edited', alerts.options('normal')), 'normal')

    def test_timer_and_failed_launch_do_not_lose_an_override(self):
        self.select(next_policy='silent')
        with self.assertRaisesRegex(ValueError, 'App events'):
            self.start(timer=True)
        self.available.return_value = False
        with patch.object(events,'watched',return_value=True), self.assertRaisesRegex(ValueError,'unavailable'):
            self.start()
        self.available.return_value = True
        self.assertEqual(self.prefs()['next_policy'], 'silent')
        self.select(next_policy='inherit')
        self.select(policy='silent')
        self.assertEqual(self.start(timer=True), 'normal')

    def test_pending_cancel_override_and_replay(self):
        self.select(next_policy='silent')
        routing.cancel_pending(self.owner, 'first')
        self.assertEqual(self.prefs()['next_policy'], 'silent')
        with routing.connection(True) as db:
            db.execute("DELETE FROM jobs WHERE id='first'")
        with patch.object(routing,'executable',return_value=sys.executable), \
                patch('dispatch_workspace.git_root',return_value=None), patch.object(subprocess,'Popen') as worker:
            worker.return_value.pid = os.getpid()
            args = self.owner, 'pending-dsh', 'local', str(self.root), 'read-only'
            self.assertEqual(routing.prepare(*args)['status'], 'pending')
            with self.assertRaises(ValueError):
                routing.choose(self.owner, 'codex', 'pending-dsh', panel_receipt='normal')
            self.confirm.reset_mock()
            def launch():
                return routing.choose(self.owner, 'dsh', 'pending-dsh', panel_receipt='normal')
            self.assertEqual(launch()['receipt_policy'], 'normal')
            self.assertIsNone(self.prefs()['next_policy'])
            self.assertEqual(launch()['receipt_policy'], 'normal')
            self.confirm.assert_called_once()
            worker.assert_called_once()

    def test_pending_explicit_and_launch_failure(self):
        self.select(next_policy='silent')
        with routing.connection(True) as db:
            db.execute("DELETE FROM jobs WHERE id='first'")
        with patch.object(routing,'executable',return_value=sys.executable), \
                patch('dispatch_workspace.git_root',return_value=None), patch.object(subprocess,'Popen') as worker:
            worker.return_value.pid = os.getpid()
            routing.prepare(self.owner, 'typed', 'local', str(self.root), 'read-only', alerts=alerts.options('normal'))
            with patch.object(routing, '_availability_with_cli', return_value=(
                    {'codex':{'available':True}, 'dsh':{'available':True}}, None)):
                pending = routing.context_with_cli(self.owner)[0]['pending_choice']
            self.assertEqual(pending['receipt_policy'], 'normal')
            with self.assertRaisesRegex(ValueError,'already specifies'):
                routing.choose(self.owner, 'dsh', 'typed', panel_receipt='silent')
            worker.assert_not_called()
            worker.side_effect = OSError('simulated launch failure')
            with self.assertRaises(OSError):
                routing.choose(self.owner, 'dsh', 'typed')
            self.assertEqual(self.prefs()['next_policy'], 'silent')
            worker.side_effect = None
            self.assertEqual(routing.choose(self.owner, 'dsh', 'typed')['receipt_policy'], 'normal')
            self.assertIsNone(self.prefs()['next_policy'])
