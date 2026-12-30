"""Opt-in DSH notifications, using a disposable host and the real event loop."""
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_event_followup as fixture
import dispatch_status
import routing
import dsh_alerts as alerts
import dsh_receipts as watch
import event_followup as events
import followup_hook


class Notifications(unittest.TestCase):
    setUp = fixture.EventFollowupTests.setUp
    add_job = fixture.EventFollowupTests.add_job
    set_host = fixture.EventFollowupTests.set_host
    launch = fixture.EventFollowupTests.launch
    eventually = fixture.EventFollowupTests.eventually
    journal_entries = fixture.EventFollowupTests.journal_entries

    def bind(self, spec, did='first', parent=None):
        with routing.connection(True) as db, patch.object(events,'available',return_value=True):
            db.execute("UPDATE jobs SET executor='dsh',status='running',native_session_id='session-a' WHERE id=?", (did,))
            alerts.bind(db,self.owner,did,spec,parent=parent)

    def test_panel_preference_scope_and_stale_save(self):
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm') as confirm:
            followup_hook.save(routing.database().parent/'.monitor-listener.json',dict(dsh_alerts=2))
            watch.panel_action(self.owner,0,'settings',dict(policy='silent'))
            self.assertEqual(watch.panel(self.owner)['dsh_inspection']['preferences']['policy'],'silent')
            self.assertEqual(watch.panel('case-b'),{})
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,0,'settings',dict(policy='normal'))
            with self.assertRaises(ValueError):
                watch.panel_action('case-b',0,'inspect',{})
            confirm.assert_called_once()
            confirm.side_effect=ValueError("declined")
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,1,'settings',dict(policy='normal'))
            self.assertEqual(watch.panel(self.owner)['dsh_inspection']['preferences']['policy'],'silent')

    def test_panel_receipt_default_respects_actual_executor_and_replay(self):
        followup_hook.save(routing.database().parent/'.monitor-listener.json',dict(dsh_alerts=2))
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm'):
            watch.save_preferences(self.owner,0,dict(policy='silent'))
            with routing.connection(True) as db:
                job=db.execute("SELECT * FROM jobs WHERE id='first'").fetchone()
                with patch.object(events,'watched',return_value=True):
                    alerts.check_start(db,job,'codex')
                    self.assertFalse(alerts.policy(db,'first'))
                    alerts.check_start(db,job,'dsh')
                    self.assertEqual(alerts.policy(db,'first')['policy'],'silent')
                    self.assertEqual(alerts.public(db,'first')['notify_mode'],'inherit')
                    alerts.replay(db,'first',None)
                    with self.assertRaises(ValueError):
                        alerts.replay(db,'first',alerts.options('normal'))

    def test_default_storage_and_event_guard(self):
        with routing.connection(True) as db:
            alerts.bind(db,self.owner,'first',None)
            self.assertFalse(alerts.exists(db))
            self.assertEqual(alerts.public(db,'first'),{})
            for mode in ('timer','auto'):
                with self.assertRaises(ValueError):
                    alerts.bind(db,self.owner,'first',alerts.options('silent'),followup_mode=mode)
        self.assertEqual(watch.panel(self.owner),{})

    def test_hook_uses_actual_owner_and_single_use(self):
        args = dict(dispatch_id='first',conversation_id=self.owner,prompt='test',mode='read-only',
                    receipt_policy='silent',notify_mode=None)
        event = dict(conversationId=self.owner,artifactDirectoryPath=str(self.brain/self.owner),
                     toolCall=dict(name='mcp_antigravity-codex-monitor_monitor_open_codex_monitor',args=args))
        def hook():
            script = self.plugin/'scripts/conversation.py'
            proc = subprocess.run([sys.executable,str(script)],input=json.dumps(event).encode(),
                                  capture_output=True,timeout=15,env=self.env)
            self.assertEqual(proc.returncode,0,proc.stderr)
        with self.assertRaises(ValueError):
            alerts.authorize(args)
        hook()
        with self.assertRaises(ValueError):
            alerts.authorize(dict(args,prompt='different'))
        self.assertEqual(alerts.authorize(args),alerts.options('silent'))
        with self.assertRaises(ValueError):
            alerts.authorize(args)
        event['toolCall']['args'] = dict(Arguments=json.dumps(dict(args, conversation_id="wrong")))
        hook()
        self.assertEqual(alerts.authorize(args), alerts.options('silent'))
        with self.assertRaises(ValueError):
            alerts.authorize(args)
        event['artifactDirectoryPath']=str(self.root)
        hook()
        with self.assertRaises(ValueError):
            alerts.authorize(args)

    def test_replay_and_policy_inheritance_never_renew_turn(self):
        spec=dict(alerts.options('silent','session'),_grant=('turn','0.0.0'))
        self.bind(spec)
        self.add_job('second',parent='first')
        self.bind(None,'second','first')
        self.add_job('third',parent='second')
        self.bind(alerts.options('normal'),'third','second')
        with routing.connection() as db:
            alerts.replay(db,'first',spec)
            alerts.replay(db,'second',None)
            with self.assertRaises(ValueError):
                alerts.replay(db,'first',alerts.options('silent'))
            self.assertEqual(alerts.public(db,'second'),dict(receipt_policy='silent',notify_mode='inherit'))
            self.assertEqual(alerts.public(db,'third')['receipt_policy'],'normal')
            with self.assertRaises(ValueError):
                alerts.check_start(db,dict(id='first'),'codex')
        with self.assertRaises(ValueError):
            events.switch(self.owner,'first','timer')

    def test_receipt_and_status_report_notification_mode(self):
        for did, spec, expected in [
            ('silent', alerts.options('silent'), 'inherit'),
            ('normal', alerts.options('normal'), 'inherit'),
            ('off', alerts.options(notify_mode='off'), 'off'),
            ('both', alerts.options('silent','off'), 'off'),
            ('session', dict(alerts.options('silent','session'), _grant=('turn','0.0.0')), 'session'),
        ]:
            with self.subTest(dispatch=did):
                self.add_job(did)
                self.bind(spec, did)
                with routing.connection() as db:
                    receipt = routing._dispatch_receipt(db, self.owner, did, replayed=False)
                    status = dispatch_status.summary(self.owner, did, db=db)
                self.assertEqual(receipt['notify_mode'], expected)
                self.assertEqual(status['notify_mode'], expected)

    def test_silent_exceptions(self):
        self.bind(alerts.options('silent'))
        receipt=dict(executor='dsh',status='completed',interaction_state='completed',dispatch_id='first')
        with routing.connection(True) as db:
            for kw in [dict(executor='codex'),dict(status='failed'),dict(status='aborted'),
                       dict(interaction_state='awaiting_user'),dict(pending_questions=[{'id':'a'}]),
                       dict(goal={'report_ms':1}),dict(final_message='是否继续？')]:
                self.assertFalse(alerts.suppress(db,dict(receipt,**kw),'id'))
            self.assertTrue(alerts.suppress(db,receipt,'id'))

    def test_first_silent_dispatch_can_wait_for_dsh_in_ask_mode(self):
        with patch.object(routing,"executable",return_value=sys.executable), \
             patch.object(events,"available",return_value=True),patch("dispatch_workspace.git_root",return_value=None), \
             patch.object(subprocess,"Popen") as worker:
            worker.return_value.pid = os.getpid()
            with routing.connection(True) as db:
                db.execute("DELETE FROM jobs WHERE id='first'")
                followup_hook.save(routing.database().parent/'.monitor-listener.json',dict(dsh_alerts=2))
            rec=routing.prepare(self.owner,'ask-silent','local',str(self.root),'read-only',
                                alerts=alerts.options('silent'))
            self.assertEqual((rec['status'],rec['receipt_policy']),('pending','silent'))
            with self.assertRaisesRegex(ValueError,'require DSH'):
                routing.choose(self.owner,'codex','ask-silent')
            worker.assert_not_called()
            started=routing.choose(self.owner,'dsh','ask-silent')
            self.assertEqual((started['executor'],started['receipt_policy']),('dsh','silent'))
            worker.assert_called_once()

    def test_authorization_helper_fails_closed(self):
        for code,reply in [(1,b'yes'),(0,b'no'),(0,b''),(0,b'yes please')]:
            with patch.object(subprocess,'run',return_value=subprocess.CompletedProcess([],code,reply)), \
                    self.assertRaises(ValueError):
                watch.confirm('test')

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_session_notice_contract(self):
        subprocess.run(['node',str(self.plugin.parent/'tests/dsh-alerts.mjs')],check=True,timeout=30)
