"""Cross-feature acceptance cases with one disposable profile per test."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import unittest
from unittest.mock import patch

import test_issue122
import test_issue99
import test_project_messages
import dashboard_server
import dispatch_worker
import dsh_alerts
import dsh_automation as auto
import dsh_context
import dsh_control
import dsh_native
import event_followup as events
import routing
import server


class Interactions(unittest.TestCase):
    def setUp(self):
        self.c = c = test_project_messages.ProjectMessages()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.owner = c.owner

    def test_mixed_wakes_keep_decisions_separate_and_batch_only_ordinary_results(self):
        c = self.c
        f = test_issue122.TerminalEvents()
        f.case, f.owner, f.folder = c, c.owner, c.brain/c.owner
        f.idle, f.send = {}, (c.owner, str(c.agentapi), c.journal)
        c.setting()
        nid = c.send(c.owner,'untrusted project update',source=c.target)['id']
        f.finish('first','completed')
        f.finish('second','completed')
        f.finish('read-failure','failed')
        f.confirm('read-failure')
        f.finish('stopped','pending')
        routing.cancel_pending(c.owner,'stopped')
        for did in ('question','approval','warning','quiet'):
            f.finish(did,'running')
        routing.record_question(c.owner,'question','ask',attempt_id='try',kind='user_input',
            source='codex_rpc',source_event_key='ask',reply_route='live_rpc',
            payload={'questions':[{'id':'k','question':'Continue?','allow_free_text':True}]})
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='dsh' WHERE id IN ('approval','warning','quiet')")
            db.execute("UPDATE jobs SET mode='write',native_session_id='session-A' WHERE id='approval'")
            db.execute("UPDATE jobs SET trace=?,cancel_requested=1 WHERE id='warning'",
                       (json.dumps(dict(dsh_stop='offline')),))
            dsh_control.record_pending(db,'warning','try','offline',routing.now_ms())
            dsh_alerts.bind(db,c.owner,'quiet',dict(receipt='silent'))
            db.execute("UPDATE jobs SET status='completed',trace=? WHERE id='quiet'",
                       (json.dumps(dict(final_message='silent success')),))
        approval = test_issue99.Approvals()
        approval.job = dict(id='approval',conversation=c.owner,attempt_id='try')
        approval.root = c.root/'reports'
        approval.root.mkdir()
        decision = approval.ask()
        self.assertFalse(decision['grant_id'])
        f.stage()
        with routing.connection(True) as db:
            self.assertEqual({r[0] for r in db.execute("SELECT dispatch FROM event_outbox")},
                             {'first','second','question','approval','warning'})
            db.execute("UPDATE event_terminals SET ready=ready-11000")
        for _ in range(8):
            f.process(idle=True)
        journal = c.journal_entries()
        self.assertEqual(len(journal),5,[m['content'][:100] for m in journal])
        self.assertEqual({m['recipientId'] for m in journal},{c.owner})
        prompts = [m['content'] for m in journal]
        for fragment in ('Dispatch question','Dispatch approval','Monitor stop ','Monitor event batch ',nid):
            self.assertEqual(sum(fragment in p for p in prompts),1,fragment)
        self.assertFalse(any('untrusted project update' in p for p in prompts))
        self.assertFalse((approval.root/'report.md').exists())
        index, = f.folder.glob('monitor-batch-*.json')
        results = json.loads(index.read_bytes())['results']
        self.assertEqual({r['dispatch_id']:r['requested_abort'] for r in results},
                         dict(first=False,second=False,stopped=True))
        self.assertTrue(json.loads((f.folder/f'monitor-alert-{nid}.json').read_bytes())['untrusted'])
        with routing.connection() as db:
            self.assertFalse(db.execute('SELECT 1 FROM event_outbox').fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM event_confirmations").fetchone()[0],5)
            self.assertEqual(db.execute("SELECT count(*) FROM questions WHERE state='open'").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM dsh_stop_pending").fetchone()[0],1)

    def test_concurrent_panel_and_mcp_stop_preserve_completion_and_next_attempt(self):
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='dsh',status='running',trace=?",
                       (json.dumps(dict(dsh_control=dict(run_token='signal'))),))
        gate = threading.Barrier(3)
        def panel():
            gate.wait(timeout=8)
            return dashboard_server.stop_dispatch('first','try',self.owner)
        def tool():
            gate.wait(timeout=8)
            reply = server.cancel_monitor_dispatch('first',conversation_id=self.owner)
            return reply.model_dump(by_alias=True)['structuredContent']
        with patch.object(dsh_control,'request_stop') as signal, ThreadPoolExecutor(2) as pool:
            requests = [pool.submit(fn) for fn in (panel,tool)]
            gate.wait(timeout=8)
            for req in requests:
                self.assertTrue(req.result(10)['requested'])
            self.assertTrue(dashboard_server.stop_dispatch('first','try',self.owner)['requested'])
            signal.assert_called_once_with('signal')
        job = dict(id='first',attempt_id='try',conversation=self.owner)
        dispatch_worker.save(job,dict(final_message='already complete'),'completed')
        with routing.connection(True) as db:
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT attempt,outcome FROM monitor_stop_requests")],[('try','completed')])
            self.assertEqual(db.execute("SELECT status FROM jobs").fetchone()[0],'completed')
            db.execute("UPDATE jobs SET status='running',attempt_id='next',cancel_requested=0,trace='{}'")
        with self.assertRaises(ValueError):
            dashboard_server.stop_dispatch('first','try',self.owner)
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT cancel_requested FROM jobs").fetchone()[0],0)

    def test_completion_races_cancellation_on_separate_connections(self):
        gate = threading.Barrier(2)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='dsh',status='running',trace='{}'")
        def complete():
            gate.wait(timeout=10)
            dispatch_worker.save(dict(id='first',attempt_id='try',conversation=self.owner),
                                 dict(final_message='verified result'),'completed')
        with ThreadPoolExecutor(1) as pool:
            done = pool.submit(complete)
            gate.wait(timeout=10)
            reply = server.cancel_monitor_dispatch('first',run_token='try',conversation_id=self.owner)
            done.result(12)
        with routing.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT status,json_extract(trace,'$.final_message') FROM jobs").fetchone()),
                             ('completed','verified result'))
            if not reply.model_dump(by_alias=True)['isError']:
                self.assertEqual(db.execute("SELECT outcome FROM monitor_stop_requests").fetchone()[0],'completed')
            else:
                self.assertFalse(db.execute("SELECT cancel_requested FROM jobs").fetchone()[0])

    def test_stop_while_closing_a_question_and_queued_compaction_and_steers(self):
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='dsh',status='running',native_session_id='session-A'")
            dsh_context.reserve(db,'first',dict(state='queued',ticket='compact'))
        for mode in ('steer','followup'):
            routing.submit_steer(self.owner,'first',mode,'message',delivery_mode=mode)
        routing.record_question(self.owner,'first','open',attempt_id='try',kind='user_input',
            source='codex_rpc',source_event_key='open',reply_route='live_rpc',
            payload={'questions':[{'id':'k','question':'Continue?','allow_free_text':True}]})
        self.assertTrue(dashboard_server.stop_dispatch('first','try',self.owner)['requested'])
        with self.assertRaises(ValueError):
            routing.submit_question_reply(self.owner,'first','open','late',{'k':{'answers':['yes']}})
        job = dict(id='first',attempt_id='try',conversation=self.owner)
        with patch.object(dsh_context,'run') as compact, patch.object(routing,'start_job') as launch:
            dispatch_worker.save(job,dict(dsh_request='original',dsh_stop='aborted',
                                          session_id='session-A',workdir=str(self.c.root)),'aborted')
            with routing.connection(True) as db:
                routing.finish_question_attempt(db,'first','try')
                self.assertEqual([tuple(r) for r in db.execute('SELECT status,context_action FROM jobs')],
                                 [('aborted',None)])
                self.assertEqual([r[0] for r in db.execute('SELECT state FROM dispatch_steers')],['failed']*2)
                self.assertFalse(db.execute("SELECT 1 FROM questions WHERE state='open'").fetchone())
            launch.assert_not_called()
            compact.assert_not_called()

    def test_late_completion_does_not_forward_pending_input_after_stop(self):
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='dsh',status='running',native_session_id='session-A',started=1")
        routing.submit_steer(self.owner,'first','steer','deferred',delivery_mode='followup')
        routing.record_question(self.owner,'first','ask',attempt_id='try',kind='user_input',
            source='dsh_question',source_event_key='ask',reply_route='live_rpc',
            payload={'questions':[{'id':'k','question':'Continue?','allow_free_text':True}]})
        routing.submit_question_reply(self.owner,'first','ask','reply',{'k':{'answers':['yes']}})
        self.assertTrue(dashboard_server.stop_dispatch('first','try',self.owner)['requested'])
        self.assertIsNone(routing.claim_pending_steer('first','try'))
        self.assertIsNone(routing.claim_pending_reply('first','try'))
        with self.assertRaises(ValueError):
            routing.mark_reply_fallback_continue('reply')
        with self.assertRaises(ValueError):
            routing.mark_steer_fallback_continue('steer')
        job = dict(id='first',attempt_id='try',conversation=self.owner)
        with patch.object(routing,'_continue_dispatch_in_tx') as forward:
            dispatch_worker.save(job,dict(final_message='complete',workdir=str(self.c.root),
                                          session_id='session-A',dsh_request='request'),'completed')
            forward.assert_not_called()
        with routing.connection() as db:
            self.assertEqual(db.execute('SELECT status FROM jobs').fetchone()[0],'completed')
            self.assertEqual(db.execute('SELECT state FROM question_replies').fetchone()[0],'failed')
            self.assertEqual(db.execute('SELECT state FROM dispatch_steers').fetchone()[0],'failed')

    def test_schedule_control_offline_replaced_old_host_wrong_chat_and_newer_head(self):
        owner, sid = self.owner, self.c.sid
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='dsh',status='completed',native_session_id=?,started=1",(sid,))
        with auto.ledger(True) as db:
            db.execute("UPDATE sessions SET generation='first-instance' WHERE sid=?",(sid,))
        def control():
            return dsh_context.schedule_control(owner,'first','pause_and_stop',ids=['plan'],
                                                revision='a'*64,operation='pause')
        with (patch.object(auto,'resident',side_effect=AssertionError('unexpected start')),
              patch.object(auto,'sdk_descriptor',side_effect=AssertionError('wrong scheduler')),
              patch.object(dsh_native,'descriptor') as choose,patch.object(dsh_native,'desktop_rows') as rpc):
            host = dict(role='desktop',instance='first-instance')
            for old in (None,host,dict(host,scheduleControl=0),dict(host,scheduleControl=1,role='sdk'),
                        dict(host,scheduleControl=1,instance='new')):
                choose.return_value=old
                with self.assertRaisesRegex(ValueError,'Refresh'):
                    control()
            choose.return_value=dict(host,scheduleControl=1)
            with self.assertRaisesRegex(ValueError,'this chat'):
                dsh_context.schedule_control('case-b','first')
            with auto.ledger(True) as db:
                db.execute("UPDATE sessions SET owner='case-b' WHERE sid=?",(sid,))
            with self.assertRaisesRegex(ValueError,'this chat'):
                control()
            self.c.add_job('later')
            with routing.connection(True) as db:
                db.execute("UPDATE jobs SET executor='dsh',status='completed',native_session_id=?,started=2 WHERE id='later'",(sid,))
            with self.assertRaisesRegex(ValueError,'latest'):
                control()
            rpc.assert_not_called()
