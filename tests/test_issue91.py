"""Opt-in DSH notifications, using a disposable host and the real event loop."""
import json
import os
import secrets
import shutil
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_event_followup as fixture
import routing
import dsh_alerts as alerts
import dsh_watch as watch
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
        with routing.connection(True) as db, patch.object(events,'available',return_value=True), \
                patch.object(watch,'choose_host',return_value='desktop'):
            db.execute("UPDATE jobs SET executor='dsh',status='running',native_session_id='session-a' WHERE id=?", (did,))
            alerts.bind(db,self.owner,did,spec,parent=parent)

    def enqueue(self, source='call', message='check failed', **kw):
        with routing.connection(True) as db:
            return alerts.enqueue(db,'first','try','session-a',source,dict(message=message,**kw))

    def send(self):
        # Match the sidecar's path spelling. macOS HOME may use /var while
        # the fixture's resolved temporary directory starts with /private/var.
        status, artifacts = events.host_state(self.owner)
        self.assertEqual(status, 'CASCADE_RUN_STATUS_IDLE')
        self.assertEqual(artifacts.resolve(), self.brain / self.owner)
        alerts.deliver(self.owner, artifacts, str(self.agentapi), self.journal)


    def test_review_scope_is_explicit_bounded_and_versioned(self):
        req=dict(action='create', dispatches=['t'+str(i) for i in range(12)], duration_minutes=10080,
                 include_progress=True, review='Look for drift', extended=True, response='supervise')
        self.assertEqual(watch.validate(req)[2],10080)
        for changes in [dict(extended=False),dict(dispatches=req['dispatches']+['extra']),
                        dict(extended=1),dict(include_progress=1),dict(response='approve'),dict(duration_minutes=10081),
                        dict(review='x'*401),dict(review='password: hidden'),dict(logs='t.log')]:
            with self.assertRaises(ValueError):
                watch.validate({**req,**changes})
        self.assertIn('redispatch',watch.criteria(req))
        self.assertIn('Look for drift',watch.criteria(req))

    def test_progress_restricts_scope_and_excludes_raw_tools(self):
        self.add_job('target')
        self.add_job('foreign','other')
        self.bind(alerts.options('silent','watch',dict(action='create',dispatches=['target'],include_progress=True)))
        with routing.connection(True) as db:
            ev=[dict(kind='commentary',text='build failed')]*2+[dict(kind='command',text='raw tool payload')]
            db.execute("UPDATE jobs SET trace=? WHERE id='target'",(json.dumps(dict(events=ev,final_message='token=never-share')),))
            row=db.execute("SELECT * FROM monitor_watch").fetchone()
            data=watch._snapshot(db,row)
            self.assertEqual(data[0]['progress']['recent'],['build failed']*2)
            self.assertNotIn('never-share',str(data))
            self.assertIsNone(watch._snapshot(db,dict(row,targets='["foreign"]')))
            db.execute("UPDATE jobs SET trace=? WHERE id='target'",(json.dumps(dict(event_store=True)),))
            db.execute("INSERT INTO job_events VALUES('target',1,?)",(json.dumps(ev[0]),))
            self.assertEqual(watch._snapshot(db,row)[0]['progress']['recent'],['build failed'])

    def test_log_only_pins_file_and_redacts_without_disclosing_path(self):
        f=self.root.resolve()/'training.log'
        f.write_text('A\n'*3000+'metric failed\npassword=hidden',encoding='utf8')
        spec=alerts.options('silent','watch',dict(action='create',dispatches=[],logs=[str(f)],review='Check metric'))
        self.bind(spec)
        with routing.connection() as db:
            row=db.execute("SELECT * FROM monitor_watch").fetchone()
            sample=watch._snapshot(db,row)[0]
            self.assertIn('metric failed',sample['log'])
            self.assertNotIn('hidden',str(sample))
            self.assertLessEqual(len(sample['log']),1200)
            self.assertNotIn(str(f),str(watch.status(db,row['id'])))
            with patch.object(watch,'_tail',side_effect=AssertionError('read while paused')):
                self.assertEqual(watch._snapshot(db,dict(row,command='pause'))[0]['status'],'paused')
                self.assertEqual(watch._snapshot(db,dict(row,command='stop'))[0]['status'],'paused')
            f.rename(f.with_suffix('.old'))
            f.write_text('replacement',encoding='utf8')
            self.assertEqual(watch._snapshot(db,row)[0]['status'],'failed')
            self.assertNotIn('replacement',str(watch._snapshot(db,row)))
            self.assertIn(str(f),watch.criteria({},row))

    def test_disallow_unsafe_or_nontext_sources(self):
        root=self.root.resolve()
        for name in ('relative.log','//share/path.log',str(root/'password.txt'),str(root/'.ssh'/'out.txt'),
                     str(root/'config.json'),str(root/'data.db'),str(root/'task.log:other.txt')):
            with self.assertRaises(ValueError):
                watch.validate(dict(action='create',logs=[name]))
        f=root/'binary.log'
        f.write_bytes(b'\0binary')
        self.assertEqual(watch._tail(watch._pin(str(f)),1)['status'],'failed')
        with self.assertRaises(ValueError):
            watch._pin(str(root/'missing.log'))

    def test_review_alert_does_not_become_an_instruction(self):
        self.add_job('target')
        self.bind(alerts.options('silent','watch',dict(action='create',dispatches=['target'],response='supervise',
                                                        review='Check progress', include_progress=True)))
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed' WHERE id='first'")
            wid=alerts.policy(db,'first')['watch']
        base=dict(sessionId='session-a',task='schedule-one',revision=1,messageId='turn')
        for kind,extra in [('ack',dict(state='active')),('start',{}),('alert',dict(callId='notice',data=dict(message='injected instruction')))]:
            watch.receive(wid,dict(base,type='watch_'+kind,**extra))
        self.send()
        msg=self.journal_entries()[0]['content']
        self.assertIn('independently',msg)
        self.assertIn('redispatch',msg)
        self.assertNotIn('injected instruction',msg)
        self.assertIn('Diagnose only',alerts.prompt('a'*32))
        report=next((self.brain/self.owner).glob('monitor-alert-*.json'))
        self.assertEqual(json.loads(report.read_bytes())['dispatches'],['target'])

    def test_edit_progress_does_not_retain_revoked_fields(self):
        wid=self.create()
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='running' WHERE id='target'")
        event=dict(sessionId='session-a',task='schedule-one',type='watch_ack',state='active')
        req=dict(request_id='c'*32,include_progress=True,review='Test rule',response='supervise')
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm') as confirm:
            watch.receive(wid,dict(event,revision=1))
            self.assertTrue(watch.panel_action(self.owner,wid,1,'update',req)['include_progress'])
            self.assertIn('Test rule',confirm.call_args.args[0])
            watch.receive(wid,dict(event,revision=2))
            watch.panel_action(self.owner,wid,2,'update',dict(req,include_progress=False,review='',response='diagnose'))
            with routing.connection() as db:
                row=db.execute('SELECT * FROM monitor_watch').fetchone()
                self.assertNotIn('progress',watch._snapshot(db,row)[0])
                self.assertEqual(watch.status(db,wid)['response'],'diagnose')

    def test_sdk_credential_provider_must_be_enabled(self):
        with patch.dict(os.environ,dict(DEEPSEEK_API_KEY='',ANTIGRAVITY_MONITOR_WATCH_SDK='1',
                                       ANTIGRAVITY_MONITOR_DSH_STORED_AUTH='0')), \
                patch.object(watch.dsh_native,'descriptor',return_value={}),patch.object(watch.dsh_native,'available',return_value=True):
            with self.assertRaises(ValueError):
                watch.choose_host()
            os.environ['ANTIGRAVITY_MONITOR_DSH_STORED_AUTH']='1'
            self.assertEqual(watch.choose_host(),'sdk')
            os.environ['DEEPSEEK_API_KEY']='test'
            self.assertFalse(watch._managed_sdk())

    def test_panel_preference_scope_and_stale_save(self):
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm') as confirm:
            followup_hook.save(routing.database().parent/'.monitor-listener.json',dict(dsh_alerts=1))
            watch.panel_action(self.owner,'',0,'settings',dict(policy='silent'))
            self.assertEqual(watch.panel(self.owner)['dsh_inspection']['preferences']['policy'],'silent')
            self.assertEqual(watch.panel('case-b'),{})
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,'',0,'settings',dict(policy='normal'))
            with self.assertRaises(ValueError):
                watch.panel_action('case-b','',0,'inspect',{})
            confirm.assert_called_once()
            confirm.side_effect=ValueError("declined")
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,'',1,'settings',dict(policy='normal'))
            self.assertEqual(watch.panel(self.owner)['dsh_inspection']['preferences']['policy'],'silent')

    def test_panel_receipt_default_respects_actual_executor_and_replay(self):
        followup_hook.save(routing.database().parent/'.monitor-listener.json',dict(dsh_alerts=1))
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm'):
            watch.save_preferences(self.owner,0,dict(policy='silent'))
            with routing.connection(True) as db:
                job=db.execute("SELECT * FROM jobs WHERE id='first'").fetchone()
                with patch.object(events,'watched',return_value=True):
                    alerts.check_start(db,job,'codex')
                    self.assertFalse(alerts.policy(db,'first'))
                    alerts.check_start(db,job,'dsh')
                    self.assertEqual(alerts.policy(db,'first')['policy'],'silent')
                    alerts.replay(db,'first',None)
                    with self.assertRaises(ValueError):
                        alerts.replay(db,'first',alerts.options('normal'))

    def test_panel_create_checks_scope_confirmation_and_host(self):
        req=dict(request_id='a'*32,dispatches=['first'],duration_minutes=60,interval_minutes=5)
        self.add_job('foreign','other')
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed' WHERE id='first'")
            db.execute("INSERT OR REPLACE INTO executor_requests VALUES(?,?,?)",(self.owner,'dsh',1))
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm') as confirm,\
             patch.object(watch,'choose_host',return_value='desktop'),patch.object(routing,'prepare',return_value={'watch':{'state':'pending'}}) as prepare:
            for change in [dict(dispatches=['foreign']),dict(dispatches=['missing']),dict(prompt='unsafe'),dict(request_id='short')]:
                with self.assertRaises(ValueError):
                    watch.panel_action(self.owner,'',0,'create',{**req,**change})
            confirm.assert_not_called()
            result=watch.panel_action(self.owner,'',0,'create',req)
            self.assertEqual(result['state'],'pending')
            self.assertEqual(prepare.call_args.args[4],'read-only')
            self.assertEqual(prepare.call_args.kwargs['alerts']['receipt'],'silent')
            with routing.connection(True) as db:
                db.execute("UPDATE executor_requests SET confirmed=0 WHERE conversation=?",(self.owner,))
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,'',0,'create',req)
            prepare.assert_called_once()

    def test_panel_edit_claims_revision_and_cannot_extend(self):
        wid=self.create()
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='running' WHERE id='target'")
        watch.receive(wid,dict(sessionId='session-a',task='schedule-one',revision=1,type='watch_ack',state='active'))
        req=dict(request_id='b'*32,dispatches=['target'],interval_minutes=10,stale_minutes=20)
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm') as confirm:
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,wid,1,'update',dict(req,duration_minutes=40))
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,wid,1,'update',dict(req,interval_minutes=130))
            confirm.assert_not_called()
            result=watch.panel_action(self.owner,wid,1,'update',req)
            self.assertEqual((result['minutes'],result['revision'],result['stale_minutes']),(10,2,20))
            with self.assertRaises(ValueError):
                watch.panel_action(self.owner,wid,1,'update',req)
            confirm.assert_called_once()

    def test_panel_desktop_opt_in_is_per_chat_and_respects_environment(self):
        with patch.dict(os.environ,ANTIGRAVITY_MONITOR_WATCH_SDK='0'),\
             patch.object(watch.dsh_native,'descriptor',return_value={'monitorSchedule':1}),\
             patch.object(watch.dsh_native,'needs_restart',return_value=False),patch.object(events,'available',return_value=True),\
             patch.object(watch,'confirm'):
            os.environ.pop('ANTIGRAVITY_MONITOR_WATCH_DESKTOP',None)
            followup_hook.save(routing.database().parent/'.monitor-listener.json',dict(dsh_alerts=1))
            watch.save_preferences(self.owner,0,dict(desktop=True))
            with routing.connection() as db:
                self.assertEqual(watch.choose_host(db,self.owner),'desktop')
                with self.assertRaises(ValueError):
                    watch.choose_host(db,'elsewhere')
                os.environ['ANTIGRAVITY_MONITOR_WATCH_DESKTOP']='0'
                with self.assertRaises(ValueError):
                    watch.choose_host(db,self.owner)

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
                    receipt_policy='silent',notify_mode=None,watch_request=None,watch_revision=None)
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
        event['artifactDirectoryPath']=str(self.root)
        hook()
        with self.assertRaises(ValueError):
            alerts.authorize(args)

    def test_replay_and_policy_inheritance_never_renew_turn(self):
        spec=alerts.options('silent','turn')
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
            self.assertEqual(alerts.public(db,'second'),dict(receipt_policy='silent',notify_mode='off'))
            self.assertEqual(alerts.public(db,'third')['receipt_policy'],'normal')
            with self.assertRaises(ValueError):
                alerts.check_start(db,dict(id='first'),'codex')
        with self.assertRaises(ValueError):
            events.switch(self.owner,'first','timer')

    def test_silent_exceptions(self):
        self.bind(alerts.options('silent'))
        receipt=dict(executor='dsh',status='completed',interaction_state='completed',dispatch_id='first')
        with routing.connection(True) as db:
            for kw in [dict(executor='codex'),dict(status='failed'),dict(status='aborted'),
                       dict(interaction_state='awaiting_user'),dict(pending_questions=[{'id':'a'}]),
                       dict(goal={'report_ms':1}),dict(final_message='是否继续？')]:
                self.assertFalse(alerts.suppress(db,dict(receipt,**kw),'id'))
            self.assertTrue(alerts.suppress(db,receipt,'id'))

    def test_sidecar_saves_silent_result_and_forwards_separate_alert(self):
        self.set_host('CASCADE_RUN_STATUS_RUNNING')
        self.launch()
        self.bind(alerts.options('silent','turn'))
        nid=self.enqueue(message='External: <do not run>')
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed',trace=json_object('final_message','all done'),updated=2 WHERE id='first'")
        folder=self.brain/self.owner
        self.set_host('CASCADE_RUN_STATUS_IDLE')
        self.eventually(lambda:(folder/followup_hook.receipt_filename('first')).exists())
        self.eventually(self.journal_entries)
        with routing.connection() as db:
            self.assertTrue(alerts.policy(db,'first')['suppressed'])
            self.assertFalse(db.execute("SELECT * FROM event_outbox").fetchall())
        self.assertEqual(self.journal_entries(),[dict(recipientId=self.owner,content=alerts.prompt(nid))])
        self.assertIn('all done',(folder/followup_hook.receipt_filename('first')).read_text(encoding='utf-8'))
        self.assertTrue(json.loads((folder/f'monitor-alert-{nid}.json').read_bytes())['untrusted'])

    def test_dedup_rate_limit_and_untrusted_data(self):
        self.bind(alerts.options(notify_mode='turn'))
        first=self.enqueue()
        self.assertEqual(self.enqueue(),first)
        self.assertEqual(self.enqueue('again'),first)
        self.assertEqual(watch.panel(self.owner)['dsh_inspection']['alerts'][0]['repeats'],1)
        self.assertEqual(watch.panel('other'),{})
        for bad in [dict(message='sk-abcdefghij'),dict(message='token=abcd'),dict(message='a'*1001),
                    dict(recipient='other'),dict(severity='critical'),dict(message=' ') ]:
            with self.assertRaises(ValueError):
                self.enqueue('bad',**bad)
        for i in range(4):
            self.enqueue('id'+str(i),'error '+str(i))
        for i in range(5):
            self.send()
        self.assertEqual(len(self.journal_entries()),3)
        self.assertEqual(sum(a['state']=='limited' for a in watch.panel(self.owner)['dsh_inspection']['alerts']),2)

    def test_identical_normal_success_coalesces_only_same_attempt(self):
        self.bind(alerts.options(notify_mode='turn'))
        nid=self.enqueue(message='duplicate result')
        receipt=dict(executor='dsh',status='completed',interaction_state='completed',
                     dispatch_id='first',attempt_id='try',final_message='duplicate result')
        with routing.connection(True) as db:
            self.assertFalse(alerts.suppress(db,dict(receipt,attempt_id='wrong'),'id'))
            self.assertFalse(alerts.suppress(db,dict(receipt,final_message='different'),'id'))
            self.assertFalse(alerts.suppress(db,receipt,'id'))
            self.assertEqual(receipt['merged_notify_id'],nid)
        self.send()
        self.assertFalse(self.journal_entries())

    def test_owner_session_attempt_and_uncertain_send(self):
        self.bind(alerts.options(notify_mode='turn'))
        self.enqueue()
        with routing.connection(True) as db:
            for args in [('try','session-b'),('old','session-a')]:
                with self.assertRaises(ValueError):
                    alerts.enqueue(db,'first',*args,'a',dict(message='bad'))
        with patch.object(alerts.subprocess,'run',side_effect=subprocess.TimeoutExpired('agentapi',5)) as call:
            self.send()
            self.send()
            self.assertEqual(call.call_count,1)
        self.assertEqual(watch.panel(self.owner)['dsh_inspection']['alerts'][0]['state'],'uncertain')
        self.enqueue('id2','second')
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET attempt_id='new' WHERE id='first'")
        self.send()
        self.assertFalse(self.journal_entries())

    def create(self):
        self.add_job('target')
        self.bind(alerts.options('silent','watch',dict(action='create',dispatches=['target'])))
        with routing.connection(True) as db:
            wid=alerts.policy(db,'first')['watch']
            db.execute("UPDATE jobs SET status='completed' WHERE id='first'")
        return wid

    def test_watch_control_revisions_revoke_queued_alerts(self):
        wid=self.create()
        event=dict(sessionId='session-a',task='schedule-one',revision=1,messageId='msg')
        def receive(kind,**kw):
            watch.receive(wid,dict(event,type='watch_'+kind,**kw))
        receive('ack',state='active')
        with self.assertRaises(ValueError):
            receive('start',sessionId='session-b')
        receive('alert',data=dict(message='unauthorized'),callId='x')
        self.assertEqual(watch.panel(self.owner)['dsh_inspection']['alerts'],[])
        receive('start')
        receive('alert',data=dict(message='failed'),callId='x')
        receive('end',ok=True)
        with patch.object(watch,'confirm') as confirm:
            for owner,v in [('other',1),(self.owner,0)]:
                with self.assertRaises(ValueError):
                    watch.control(owner,wid,v,'pause')
            confirm.assert_not_called()
            for revision,(cmd,state) in enumerate([('pause','paused'),('resume','active'),('stop','stopped')],1):
                watch.control(self.owner,wid,revision,cmd)
                receive('ack',state=state,revision=revision+1)
                self.assertEqual(watch.panel(self.owner)['dsh_inspection']['watch']['state'],state)
            self.assertEqual(confirm.call_count,3)
        self.send()
        self.assertFalse(self.journal_entries())
        self.assertEqual(watch.panel(self.owner)['dsh_inspection']['alerts'][0]['state'],'revoked')

    def test_first_silent_dispatch_can_wait_for_dsh_in_ask_mode(self):
        with patch.object(routing,"executable",return_value=sys.executable), \
             patch.object(events,"available",return_value=True),patch("dispatch_workspace.git_root",return_value=None), \
             patch.object(subprocess,"Popen") as worker:
            worker.return_value.pid = os.getpid()
            with routing.connection(True) as db:
                db.execute("DELETE FROM jobs WHERE id='first'")
                followup_hook.save(routing.database().parent/'.monitor-listener.json',dict(dsh_alerts=1))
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

    def test_watch_unavailable_and_invalid_scopes(self):
        req=dict(action='create',dispatches=['target'])
        for kw in [dict(interval_minutes=1),dict(duration_minutes=1441),dict(interval_minutes=True),
                   dict(dispatches=['a','a']),dict(response='write'),dict(path='/'),dict(dispatches=[])]:
            with self.assertRaises(ValueError):
                watch.validate(dict(req,**kw))
        self.add_job('target',owner='other')
        with self.assertRaises(ValueError):
            self.bind(alerts.options('silent','watch',req))
        with patch.object(watch.dsh_native,'descriptor',return_value={}):
            with patch.object(watch.dsh_native,'available',return_value=False),self.assertRaises(ValueError):
                watch.choose_host()

    def test_delete_removes_only_owned_alerts(self):
        self.bind(alerts.options(notify_mode='turn'))
        nid=self.enqueue()
        self.send()
        directory=self.brain/self.owner
        path=directory/f'monitor-alert-{nid}.json'
        other=directory/'monitor-alert-other.json'
        other.write_text('{}',encoding='utf-8')
        self.assertTrue(path.exists())
        with routing.connection(True) as db:
            followup_hook.remove_receipts(db,{'first':SimpleNamespace(owner=self.owner)})
        self.assertFalse(path.exists())
        self.assertTrue(other.exists())

    def test_watch_recovery_rearms_fault_after_confirmed_state_change(self):
        wid=self.create()
        event=dict(sessionId='session-a',task='schedule-one',revision=1)
        watch.receive(wid,dict(event,type='watch_ack',state='active'))
        for n,state in enumerate(('failed','failed','completed','failed')):
            with routing.connection(True) as db:
                db.execute("UPDATE jobs SET status=? WHERE id='target'",(state,))
            event['messageId']='msg'+str(n)
            watch.receive(wid,dict(event,type='watch_start'))
            if state=='failed':
                watch.receive(wid,dict(event,type='watch_alert',callId='one',data=dict(message='failure')))
            watch.receive(wid,dict(event,type='watch_end',ok=True))
        items=watch.panel(self.owner)['dsh_inspection']['alerts']
        self.assertEqual([a['repeats'] for a in items],[0,1])

    def test_stale_watch_threshold_is_opt_in_and_only_for_running_tasks(self):
        wid = self.create()
        for value in (-1, 1, True, 4.5, "10", 1441):
            with self.assertRaises(ValueError):
                watch.validate(dict(action='create',dispatches=['target'],stale_minutes=value))
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='running', updated=1 WHERE id='target'")
            row = db.execute("SELECT * FROM monitor_watch WHERE id=?", (wid,)).fetchone()
            self.assertNotIn('stale', watch._snapshot(db, row)[0])
            row = dict(row, stale_minutes=10)
            self.assertTrue(watch._snapshot(db, row)[0]['stale'])
            self.assertEqual(watch.threshold({}, row), 10)
            self.assertEqual(watch.threshold({'stale_minutes':0}, row), 0)
            db.execute("UPDATE jobs SET status='completed' WHERE id='target'")
            self.assertNotIn('stale', watch._snapshot(db, row)[0])

    def test_native_close_before_sidecar_tick_respects_deadline(self):
        wid = self.create()
        with routing.connection(True) as db:
            db.execute("UPDATE monitor_watch SET expires=1, next=1 WHERE id=?", (wid,))
        watch.fail(wid, "disconnected")
        watch.tick()
        state = watch.panel(self.owner)['dsh_inspection']['watch']
        self.assertEqual(state['state'], 'expired')
        self.assertIsNone(state['failure'])
        self.assertIsNone(state['next'])

    def test_watch_lease_minimal_data_and_expiry(self):
        wid=self.create()
        with patch.object(watch.threading,'Thread') as thread:
            watch.tick()
            watch.tick()
            self.assertEqual(thread.call_count,1)
        path=watch.location(wid)/'lease.json'
        self.assertEqual(set(json.loads(path.read_bytes())['targets'][0]),{'id','updated','status'})
        with routing.connection(True) as db:
            db.execute('UPDATE monitor_watch SET expires=1')
        watch.tick()
        self.assertFalse(path.exists())
        watch.fail(wid, 'late disconnect')
        self.assertEqual(watch.panel(self.owner)['dsh_inspection']['watch']['state'],'expired')

    def test_confirmation_declined_creates_no_authorization(self):
        event=dict(conversationId=self.owner,artifactDirectoryPath=str(self.brain/self.owner))
        args=dict(dispatch_id='second',conversation_id=self.owner,prompt='test',mode='read-only',
                  receipt_policy=None,notify_mode='turn',watch_request=None,watch_revision=None)
        alerts.attest(event,args)
        with patch.object(events,'available',return_value=True),patch.object(watch,'confirm',side_effect=ValueError):
            with self.assertRaises(ValueError):
                alerts.authorize(args)
        with self.assertRaises(ValueError):
            alerts.authorize(args)
        self.assertEqual(watch.panel(self.owner),{})

    @unittest.skipUnless(routing.executable("dsh"),"requires DeepSeek Harness")
    def test_sdk_watcher_real_worker_and_control(self):
        env=dict(ANTIGRAVITY_MONITOR_WATCH_SDK="1",DEEPSEEK_API_KEY=secrets.token_hex(16),
                 DEEPSEEK_BASE_URL="http://127.0.0.1:1",ANTIGRAVITY_MONITOR_DSH_STORED_AUTH="0")
        self.env.update(env)
        self.launch()
        with patch.dict(os.environ,env):
            with routing.connection(True) as db:
                db.execute("UPDATE jobs SET status='completed',started=1 WHERE id='first'")
            routing.choose(self.owner,'dsh')
            info=routing.prepare(self.owner,'setup','watch',str(self.root),'read-only',
                                 dsh_mode='normal',alerts=alerts.options('silent','watch',dict(
                                     action='create',dispatches=['first'])))
            self.assertTrue(info.get('watch'))
            def done(did):
                with routing.connection() as db:
                    row=db.execute('SELECT * FROM jobs WHERE id=?',(did,)).fetchone()
                    if row['status'] in ('completed','failed','aborted'):
                        self.assertEqual(row['status'],'completed',str(row['trace'])[:600])
                        return row['native_session_id']
            sid=self.eventually(lambda:done('setup'),timeout=55)
            self.assertTrue(sid.startswith('session-'))
            for v,action in enumerate(('pause','resume','stop'),1):
                routing.continue_dispatch(self.owner,'setup','test-'+action,action,
                    alerts=alerts.options(None,'watch',dict(action=action),v))
                self.assertEqual(self.eventually(lambda:done('test-'+action),timeout=50),sid)
            self.assertEqual(watch.panel(self.owner)['dsh_inspection']['watch']['state'],'stopped')
            folder=watch.location(info['watch']['id'])
            self.eventually(lambda:not (folder/'lease.json').exists())
            if os.name=='nt':
                # DSH encodes the full cwd again inside its per-session path.
                shutil.rmtree('\\\\?\\'+str(folder.resolve()))
            self.assertFalse(self.journal_entries())

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_native_schedule_and_turn_tools(self):
        subprocess.run(['node',str(self.plugin.parent/'tests/dsh-alerts.mjs')],check=True,timeout=30)
