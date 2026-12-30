"""DSH receipt selection, scoped to disposable chats and SQLite databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_issue91 as legacy
from test_issue91 import routing, alerts, watch, events, followup_hook
import dsh_automation as automation


class Receipts(unittest.TestCase):
    add_job = legacy.Notifications.add_job

    def setUp(self):
        legacy.Notifications.setUp(self)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.confirm = stack.enter_context(patch.object(watch, 'confirm'))
        self.available = stack.enter_context(patch.object(events, 'available', return_value=True))
        followup_hook.save(routing.database().parent / '.monitor-listener.json', dict(dsh_alerts=2))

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
        self.assertNotIn('desktop',self.select(policy='inherit'))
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
            self.assertEqual(self.start(spec=dict(alerts.options(notify_mode='session'),_grant=('turn','0.0.0'))), 'silent')
        self.add_job('second')
        self.select(next_policy='silent')
        self.assertEqual(self.start('second', alerts.options('normal')), 'normal')
        self.assertIsNone(self.prefs()['next_policy'])
        with routing.connection() as db:
            alerts.replay(db, 'second', alerts.options('normal'))
            self.assertEqual(alerts.policy(db, 'first')['notify'], 'session')

    def test_goal_receipt_selection_preserves_notification_policy(self):
        with automation.ledger(True) as db:
            automation.change(db, self.owner, '', 'chat', 'allow', '0.0.0')
        self.select(policy='silent')
        for did, spec, enabled in [
            ('saved', None, True),
            ('normal', alerts.options('normal'), True),
            ('silent', alerts.options('silent'), True),
            ('off', alerts.options(notify_mode='off'), False),
            ('both', alerts.options('normal', 'off'), False),
            ('denied', alerts.options('silent'), False),
        ]:
            with self.subTest(dispatch=did):
                if did == 'denied':
                    with automation.ledger(True) as db:
                        stamp = automation.policy(db, self.owner)['stamp']
                        automation.change(db, self.owner, '', 'chat', 'deny', stamp)
                self.add_job(did)
                self.start(did, spec)
                ticket = automation.goal_route(dict(id=did, conversation=self.owner, attempt_id='try'), {})
                self.assertEqual(bool(ticket and ticket['enabled']), enabled)
                if enabled:
                    with automation.ledger() as db:
                        row = db.execute("SELECT mode,grant_scope FROM tickets WHERE token=?", (ticket['token'],)).fetchone()
                        self.assertEqual(tuple(row), ('inherit', 'inherit'))

    def test_scope_prompt_uses_actual_goal_mode_without_opening_dialog(self):
        routing.save_global_defaults(conversation=self.owner, chat_dsh=dict(mode='goal',rounds=10))
        for args,goal in [
            (dict(prompt='check'),True),
            (dict(prompt='check',dsh_mode='normal'),False),
            (dict(prompt='/goal check',dsh_mode='normal'),False),
            (dict(prompt='/goal check'),True),
            (dict(parent_dispatch_id='first',reply='continue'),False),
            (dict(parent_dispatch_id='first',reply='/goal resume'),True),
        ]:
            with self.subTest(args=args), patch.object(automation.subprocess,'run',
                    return_value=subprocess.CompletedProcess([],0,b'turn')) as dialog:
                self.assertEqual(automation.request_scope(self.owner,args),('turn','0.0.0'))
                script=dialog.call_args.args[0][-1]
                self.assertEqual('仅本次 Goal 执行 / This Goal run' in script,goal)
                self.assertEqual('仅本次 / This turn' in script,not goal)
                self.assertEqual('全部自动轮次' in dialog.call_args.kwargs['input'].decode(),goal)

    def test_goal_rounds_survive_added_allow_but_not_revocation(self):
        for once in (False,True):
            did = 'once' if once else 'standing'
            self.add_job(did)
            if once:
                with automation.ledger(True) as db:
                    db.execute("DELETE FROM settings")
                spec=dict(alerts.options(notify_mode='session'),_grant=('turn','0.0.0'))
            else:
                with automation.ledger(True) as db:
                    automation.change(db,self.owner,'','chat','allow','0.0.0')
                spec=None
            with patch('dsh_native.descriptor', return_value=None), patch('dsh_native.available', return_value=True):
                self.start(did,spec)
            ticket=automation.goal_route(dict(id=did,conversation=self.owner,attempt_id=did),{})
            subprocess.run(['node','--input-type=module','-e',"""
import {driveGoal} from './plugin/scripts/dsh-goal.mjs';
import {DatabaseSync} from 'node:sqlite';
import assert from 'node:assert/strict';
const ownerTicket=JSON.parse(process.argv[1]), db=new DatabaseSync(ownerTicket.file);
const session={id:'session-'+ownerTicket.attempt,header:{},seq:0};
const view={id:'goal',phase:'active'}, hooks={}, services={sessions:{flush() {}}};
const ctx={get:k=>services[k],on(k,f){hooks[k]=f;return ()=>{};}};
const agent={ctx,session,whenIdle() {}};
let tool, steps;
services.tools={register(def){tool=def;return ()=>{};},get(){return tool;}};
const event=(type,data)=>hooks['session/event'](session,{type,data});
async function round(n) {
  event('user/message',{id:'m'+n,source:{kind:'goal',goalId:view.id,round:n}});
  const result=await tool.execute({message:'round '+n},{agent,callId:'call'+n});
  event('turn/end',{reason:{kind:'completed'}});
  return result;
}
async function exercise() {
  try {
    assert.equal(await round(1),'queued');
    db.prepare("INSERT INTO settings VALUES(?,'allow',1)").run('session/'+session.id);
    assert.equal(await round(2),'queued');
    db.exec("INSERT INTO settings VALUES('global','allow',1)");
    assert.equal(await round(3),'queued');
    db.exec("UPDATE settings SET choice='deny',rev=rev+1 WHERE scope='global'");
    assert.match(await round(4),/permission_revoked/);
    db.exec("UPDATE settings SET choice='allow',rev=rev+1 WHERE scope='global'");
    assert.match(await round(5),/permission_revoked/);
  } finally {
    view.phase='complete';
    event('goal/change',{goal:view});
  }
}
services.goals={get:()=>view,create(){event('goal/change',{goal:view});steps=exercise();}};
const driver=driveGoal(ctx,agent,{ownerTicket,rounds:5,dir:process.argv[2]},'check',()=>{});
await Promise.all([driver,steps]);
db.close();
""",json.dumps(ticket),str(self.root)],cwd=Path(automation.__file__).parent.parent,check=True,timeout=12)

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
