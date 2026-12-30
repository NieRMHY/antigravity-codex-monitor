"""Attempt, approval revision, host identity and filesystem invariants."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import threading
import json
from pathlib import Path
import sqlite3
import subprocess
import time
import unittest
import uuid
from unittest.mock import patch

import test_v284
from native_approvals import accept_event, answer_event
import dsh_approvals as a
import dsh_receipts
import event_followup
import followup_hook
import report_writer
import routing
import run_models


class Approvals(unittest.TestCase):
    def setUp(self):
        test_v284.LocalProfile.setUp(self)
        self.job=dict(id="job",attempt_id="try",conversation="room")
        self.root=self.home/"work"/"报告"
        self.root.mkdir(parents=True)
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,executor,mode,status,attempt_id,cwd,native_session_id,
                       prompt,effort,resume,created,started,updated)
                       VALUES ('job','room','dsh','write','running','try',?,'session-A','test','high','',1,1,1)""",
                       (str(self.cwd),))
            event_followup.install_schema(db)
            db.execute("INSERT INTO event_watches(dispatch,owner) VALUES('job','room')")
        mock=patch.object(routing,'reap_interrupted')
        mock.start()
        self.addCleanup(mock.stop)

    def grant(self,scope="session",action="grant",count=1,size=65536):
        with patch.object(a,'select_directory',return_value=str(self.root)),patch.object(dsh_receipts,'confirm'):
            row=a.control("room",dict(action=action,scope=scope,sid='session-A',operation="create_text_report",
                                      minutes=30,count=count,max_bytes=size))
        return row['grants'][0]

    def ask(self,name='report.md',text='hello 🌿',tool="create_text_report"):
        self.qid=str(uuid.uuid4())
        report=dict(directory=str(self.root),filename=name,text=text,bytes=len(text.encode()),
                    digest=hashlib.sha256(text.encode()).hexdigest())
        native=dict(native_id=self.qid,tool=tool,call_id=self.qid,policy="ask",sandbox="workspace-write",
                    report=report,expires=routing.now_ms()+300000)
        req=dict(question_id=self.qid,attempt_id="try",session_id="session-A",approval=True,native=native,
                 questions=[dict(id="decision",question="Create report?",options=[dict(label=x) for x in a.LABELS.values()])])
        self.report=a.register(self.job,req)
        self.request=dict(call_id=self.qid,native_id=self.qid,
                          **{k:report[k] for k in ('directory','filename','bytes','digest')})
        return self.row()

    def row(self):
        with routing.connection() as db:
            return db.execute("SELECT * FROM dsh_decisions WHERE qid=?",(self.qid,)).fetchone()

    def propose(self,choice="allow"):
        row=accept_event("room")
        answer_event(row,choice)
        a.consider(self.qid)

    def human(self,choice="deny",revision=1,attempt="try",owner="room",reply="reply"):
        return routing.submit_question_reply(owner,"job",self.qid,reply,{"decision":[a.LABELS[choice]]},
                 attempt_id=attempt,dsh_approval=True,expected_question_revision=revision)

    @unittest.skipUnless(os.name == 'nt', 'Windows native directory picker')
    def test_directory_picker_separators_match_the_verified_report_root(self):
        # Windows Tk returns forward slashes. Previously persisted grants
        # need to work without changing their scope, revision or quota.
        with patch.object(a, 'select_directory', return_value=self.root.as_posix()), \
                patch.object(dsh_receipts, 'confirm'):
            a.control('room', dict(action='grant',scope='chat',operation='create_text_report',
                                   minutes=15,count=4,max_bytes=64))
        with routing.connection(True) as db:
            db.execute("UPDATE dsh_grants SET directory=? WHERE owner='room'",(self.root.as_posix(),))
        row=self.ask()
        self.assertIsNotNone(row['nonce'])
        self.propose()
        self.assertEqual(self.row()['choice'], 'allow')
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT remaining FROM dsh_grants WHERE owner='room'").fetchone()[0],3)

    def grant_files(self, operations, extensions=('.csv',), size=1024):
        with patch.object(a,'select_directory',return_value=str(self.root)),patch.object(dsh_receipts,'confirm'):
            return a.control('room',dict(action='grant',scope='session',sid='session-A',operations=operations,
                extensions=list(extensions),minutes=15,count=5,max_bytes=size))['grants'][0]

    def file_call(self, tool='write', filename='metrics.csv', **args):
        return a.prepare_file(self.job,dict(tool=tool,session_id='session-A',call_id='file-test',
            args=dict(file_path=str(self.root/filename),**args)))

    def test_legacy_and_individual_file_permissions_are_distinct(self):
        self.grant()
        with routing.connection(True) as db:
            db.execute('DELETE FROM dsh_grant_actions')
        self.assertIsNone(self.file_call(filename='report.txt',content='new'))
        self.assertTrue(self.ask()['nonce'])
        self.grant_files(['create'])
        self.assertIsNone(self.ask()['nonce'])
        self.assertIsNone(self.file_call(filename='notes.md',content='hello'))
        with self.assertRaises(ValueError):
            self.file_call(content='hello',sandbox_permissions='danger-full-access')
        plan=self.file_call(content='line 1')
        report_writer.apply_file(plan,report_writer.describe_file(plan))
        with self.assertRaises((OSError,ValueError)):
            self.file_call(content='another')
        self.assertIsNone(self.file_call('edit',old_string='line',new_string='title'))
        self.assertEqual((self.root/'metrics.csv').read_text(),'line 1')
        for operations in ([],['shell'],['delete_directory'],['danger-full-access'],['network']):
            with self.assertRaises(ValueError):
                self.grant_files(operations)

    def test_edit_is_bound_to_original_target_content_and_size(self):
        self.grant_files(['edit'],size=14)
        path=self.root/'metrics.csv'
        path.write_bytes(b'one one')
        with self.assertRaises(ValueError):
            self.file_call('edit',old_string='one',new_string='two')
        with self.assertRaises(ValueError):
            self.file_call('edit',old_string='one',new_string='eight!!!',replace_all=True)
        plan=self.file_call('edit',old_string='one',new_string='two',replace_all=True)
        meta=report_writer.describe_file(plan)
        path.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            report_writer.apply_file(plan,meta)
        self.assertEqual(path.read_bytes(),b'changed')
        link=self.root/'other.csv'
        os.link(path,link)
        with self.assertRaises(ValueError):
            self.file_call('edit',old_string='changed',new_string='two')
        link.unlink()
        self.grant_files(['replace'])
        plan=self.file_call(content='verified')
        with self.assertRaises(ValueError):
            report_writer.apply_file(dict(plan,text='tampered'),report_writer.describe_file(plan))
        self.assertEqual(path.read_bytes(),b'changed')

    def test_ordinary_edit_rechecks_revocation_and_never_consumes_twice(self):
        grant=self.grant_files(['edit'])
        path=self.root/'metrics.csv'
        path.write_bytes(b'one')
        plan=self.file_call('edit',old_string='one',new_string='two')
        self.qid=str(uuid.uuid4())
        native=dict(native_id=self.qid,call_id=plan['call_id'],policy='ask',sandbox='workspace-write',
                    tool='edit',report=report_writer.describe_file(plan),expires=routing.now_ms()+300000)
        req=dict(question_id=self.qid,session_id='session-A',attempt_id='try',native=native,approval=True,
                 questions=[dict(id='decision',question='edit',options=[dict(label=x) for x in a.LABELS.values()])])
        a.register(self.job,req,plan)
        self.assertTrue(self.row()['nonce'])
        self.propose()
        a.native_decision(self.qid,'allowed-once')
        a.control('room',dict(action='revoke',id=grant['id'],revision=grant['revision']))
        request=dict(call_id=plan['call_id'],native_id=self.qid,**report_writer.describe_file(plan))
        self.assertIn('revoked',a.consume(self.qid,plan,request))
        self.assertEqual(path.read_bytes(),b'one')

    def test_no_grant_wrong_attempt_wrong_owner_or_tool(self):
        self.assertIsNone(self.ask()['nonce'])
        for args in (dict(attempt="old"),dict(owner="wrong"),dict(revision=2)):
            with self.assertRaises(ValueError):
                self.human(**args)
        with self.assertRaises(ValueError):
            routing.submit_question_reply("room","job",self.qid,"a",{"decision":["允许本次操作"]},origin="agent")
        self.human()
        self.assertEqual(self.human()['reply_id'],'reply')
        self.assertEqual(self.row()["choice"],"deny")
        self.grant()
        self.assertIsNone(self.ask(tool='write')["nonce"])
        self.assertIsNone(self.ask(tool='shell')["nonce"])

    def test_confirmation_declined_and_read_only_never_grant(self):
        with patch.object(a,"select_directory",return_value=str(self.root)),patch.object(
                dsh_receipts,'confirm',side_effect=ValueError("declined")),self.assertRaises(ValueError):
            a.control('room',dict(action='grant',scope='global',minutes=1,count=1,max_bytes=100,operation='create_text_report'))
        self.assertFalse(a.control("room",dict(action="inspect"))['grants'])
        self.grant(scope='global')
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET mode='read-only'")
        self.assertIsNone(self.ask()['nonce'])
        with self.assertRaises(ValueError):
            self.human('allow')

    def test_coverage_limits_and_local_prohibition(self):
        self.grant(scope='global')
        self.grant(scope='chat',size=4)
        self.assertIsNone(self.ask()['nonce'])
        self.assertTrue(self.ask(text='yes')['nonce'])
        self.grant(action='block')
        self.assertIsNone(self.ask(text='yes')['nonce'])
        self.assertFalse(a.control('other',dict(action='inspect'))['audit'])

    def queued_delegation(self,attempted=False):
        self.grant()
        self.ask()
        folder=self.home/'room'
        folder.mkdir()
        with routing.connection(True) as db:
            event_followup.stage(db,'room',folder)
            if attempted:
                db.execute("UPDATE event_outbox SET attempted_ms=1")
        row=self.row()
        self.assertIn(row['nonce'],row['prompt'])
        return folder,row

    def deliver_idle(self,folder,accepted=False):
        sent=[]
        def send(api,owner,prompt,**options):
            # The external call must be made outside any Monitor writer lock.
            with routing.connection(True,timeout=.2):
                pass
            sent.append(prompt)
            delivery=dict(recipientId=owner,content=prompt)
            return subprocess.CompletedProcess([],0,stdout=json.dumps(dict(response=dict(sendMessage=delivery))))
        with patch.object(event_followup,'host_state',return_value=('CASCADE_RUN_STATUS_IDLE',folder)), \
                patch.object(event_followup,'accepted',return_value=accepted), \
                patch.object(event_followup,'send_agentapi',side_effect=send):
            event_followup.process_owner('room',{'room':time.monotonic()-2},'test',folder)
        return sent

    def test_revoked_delegation_before_first_send_becomes_manual(self):
        folder,row=self.queued_delegation()
        grant=a.control('room',dict(action='inspect'))['grants'][0]
        a.control('room',dict(action='revoke',id=grant['id'],revision=grant['revision']))
        self.assertEqual(self.deliver_idle(folder),[])
        self.assertIsNone(self.row()['nonce'])
        reminder,=self.deliver_idle(folder)
        self.assertNotIn(row['nonce'],reminder)
        self.assertIn("awaiting_user",reminder)
        self.assertEqual(self.deliver_idle(folder),[])

    def test_expired_delegation_after_uncertain_delivery_is_not_resent(self):
        folder,row=self.queued_delegation(attempted=True)
        with routing.connection(True) as db:
            db.execute("UPDATE dsh_decisions SET deadline=0")
        self.assertEqual(self.deliver_idle(folder),[])
        self.assertIsNone(self.row()['nonce'])
        reminder,=self.deliver_idle(folder)
        self.assertNotIn(row['nonce'],reminder)
        self.assertIn("awaiting_user",reminder)
        self.assertEqual(self.deliver_idle(folder),[])

    def test_answered_delegation_is_never_retried(self):
        folder,row=self.queued_delegation(attempted=True)
        self.human('deny')
        self.assertEqual(self.deliver_idle(folder),[])
        self.assertEqual(self.deliver_idle(folder),[])
        with routing.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM event_outbox").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM event_confirmations WHERE id=?",(row['event_id'],)).fetchone())

    def test_prior_acceptance_reconciles_before_fallback(self):
        folder,row=self.queued_delegation(attempted=True)
        a.control('room',dict(action="take",qid=self.qid,attempt='try'))
        self.assertEqual(self.deliver_idle(folder,accepted=True),[])
        with routing.connection() as db:
            self.assertTrue(db.execute("SELECT 1 FROM event_confirmations WHERE id=?",(row['event_id'],)).fetchone())
        reminder,=self.deliver_idle(folder)
        self.assertNotIn(row['nonce'],reminder)
        self.assertIn("awaiting_user",reminder)

    def test_current_offer_still_observes_in_flight_window(self):
        folder,row=self.queued_delegation()
        with routing.connection(True) as db:
            db.execute("UPDATE event_outbox SET attempted_ms=?",(routing.now_ms(),))
        self.assertEqual(self.deliver_idle(folder),[])
        with routing.connection(True) as db:
            self.assertTrue(db.execute("SELECT 1 FROM event_outbox WHERE id=?",(row['event_id'],)).fetchone())
            db.execute("UPDATE event_outbox SET attempted_ms=1")
        self.assertEqual(self.deliver_idle(folder),[row['prompt']])
        self.assertEqual(self.deliver_idle(folder),[])

    def test_only_original_system_message_and_proposal(self):
        self.grant()
        self.ask()
        row=accept_event("room")
        answer_event(row,"allow","other")
        a.consider(self.qid)
        self.assertIsNone(self.row()['choice'])
        answer_event(row,"allow")
        path=run_models.transcript_paths('room')[0]
        saved=path.read_text(encoding='utf8')
        for wrong in (saved.replace("SYSTEM_MESSAGE","USER_INPUT"),saved.replace("allow","deny"),
                      saved+json.dumps(dict(type='USER_INPUT',content='a new turn'))):
            path.write_text(wrong,encoding='utf8')
            a.consider(self.qid)
            self.assertIsNone(self.row()['choice'])
        path.write_text(saved,encoding='utf8')
        a.consider(self.qid)
        self.assertEqual(self.row()['choice'],'allow')

    def test_human_takes_over_and_closes_offer(self):
        self.grant()
        self.ask()
        row=accept_event("room")
        answer_event(row,'allow')
        a.control('room',dict(action="take",qid=self.qid,attempt='try'))
        a.consider(self.qid)
        self.assertIsNone(self.row()['choice'])
        with self.assertRaises(ValueError):
            self.human()
        self.human(revision=2)
        self.assertEqual(self.row()['actor'],'user')

    def test_single_use_and_rollback(self):
        self.grant()
        self.ask()
        self.propose()
        self.assertEqual(self.row()['choice'],'allow')
        a.native_decision(self.qid,'allowed-once')
        self.assertIn('Created',a.consume(self.qid,self.report,self.request))
        (self.root/'report.md').unlink()
        self.assertNotIn('Created',a.consume(self.qid,self.report,self.request))
        self.assertFalse(list(self.root.iterdir()))
        self.assertIsNone(self.ask()['nonce'])
        self.grant()
        self.assertEqual(a.approval_status()['remaining'],1)
        a.revoke_profile()
        self.assertEqual(a.approval_status()['remaining'],0)
        self.assertIsNone(self.ask()['nonce'])

    def goal_progress(self):
        goal=dict(id='goal-one',phase='active',rounds=2,report_ms=50,changed_count=1,changed_files=['A.txt'])
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace=?",(json.dumps(dict(goal=goal)),))
        folder=self.home/'room'
        folder.mkdir()
        return folder,folder/followup_hook.receipt_filename("job")

    def test_silent_goal_does_not_delay_or_overwrite_question(self):
        folder,path=self.goal_progress()
        with routing.connection(True) as db:
            event_followup.stage(db,'room',folder)
            self.assertIsNone(db.execute("SELECT * FROM event_outbox").fetchone())
        self.assertFalse(path.exists())
        self.ask()
        with routing.connection(True) as db:
            event_followup.stage(db,'room',folder)
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox").fetchone()[0],1)
            original=path.read_bytes()
            db.execute("UPDATE event_watches SET dirty=1")
            event_followup.stage(db,'room',folder)
            self.assertEqual(path.read_bytes(),original)
        receipt=json.loads(path.read_bytes())
        self.assertEqual(receipt["interaction_state"],"awaiting_user")
        self.assertEqual(receipt["pending_questions"][0]["question_id"],self.qid)
        self.assertEqual(receipt["goal"]["rounds"],2)

    def test_timer_progress_includes_current_approval(self):
        folder,path=self.goal_progress()
        with routing.connection(True) as db:
            db.execute("DELETE FROM event_watches")
        watches=folder/'.monitor-followup'
        watches.mkdir()
        followup_hook.save(watches/(followup_hook.key("job")+".json"),dict(id="job"))
        self.ask()
        wake=dict(conversationId="room",artifactDirectoryPath=str(folder),
                  hookEventName="PreInvocation",lastUserInput="Monitor-Dispatch: job")
        with patch.object(followup_hook,"use_server_home"):
            response=followup_hook.deliver(wake)
            self.assertEqual(len(response["injectSteps"]),1)
            self.assertEqual(followup_hook.deliver(wake),{})
        receipt=json.loads(path.read_bytes())
        self.assertEqual(receipt["interaction_state"],"awaiting_user")
        self.assertEqual(receipt["pending_questions"][0]["question_id"],self.qid)
        self.assertEqual(receipt["goal"]["rounds"],2)

    def test_last_quota_race_and_takeover(self):
        self.grant(count=1)
        proposals={}
        for index in range(2):
            row=self.ask(name=f"report-{index}.md")
            vote=dict(nonce=row['nonce'],decision='allow',reason='Approval')
            proposals[self.qid]=vote
            with routing.connection(True) as db:
                db.execute("UPDATE dsh_decisions SET event_id=? WHERE qid=?",(self.qid,self.qid))
                db.execute("INSERT INTO event_confirmations VALUES(?,?)",(self.qid,'job'))
                db.execute("INSERT INTO dsh_proposals VALUES(?,?,?)",
                           (self.qid,a.vote_key(vote),routing.now_ms()))
        gate=threading.Barrier(2,timeout=8)
        def simultaneous_answers(row):
            gate.wait()
            return proposals[row['qid']]
        # Both offers see an available use, then try to reserve it together.
        with patch.object(a,'host_answer',side_effect=simultaneous_answers),ThreadPoolExecutor(2) as pool:
            list(pool.map(a.consider,proposals))
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dsh_decisions WHERE actor='agent'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM dsh_decisions WHERE nonce IS NULL AND choice IS NULL").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT remaining FROM dsh_grants").fetchone()[0],0)

    def test_scope_expiry_owner_isolation_and_audit_filters(self):
        grant=self.grant()
        self.assertTrue(self.ask()['nonce'])
        with self.assertRaises(ValueError):
            a.control("other",dict(action="revoke",id=grant["id"],revision=grant["revision"]))
        self.assertTrue(a.control("room",dict(action="inspect",filter_sid="session-A",filter_grant=grant["id"]))["audit"])
        self.assertFalse(a.control("room",dict(action="inspect",filter_sid="not-this-session"))["audit"])
        with routing.connection(True) as db:
            db.execute("UPDATE dsh_grants SET expires=?", (routing.now_ms()-1,))
        a.consider(self.qid)
        self.assertIsNone(self.row()['nonce'])
        self.assertIsNone(self.ask()['nonce'])
        self.grant()
        self.root=self.home/'different'
        self.root.mkdir()
        self.assertIsNone(self.ask()['nonce'])

    def test_request_identity_before_execution(self):
        self.grant()
        self.ask()
        self.propose()
        a.native_decision(self.qid,"allowed-once")
        for field in self.request:
            with self.subTest(field=field):
                changed=dict(self.request)
                changed[field]="different"
                self.assertNotIn("Created",a.consume(self.qid,self.report,changed))
                self.assertFalse(list(self.root.iterdir()))

    def test_revocation_before_execution(self):
        grant=self.grant()
        self.ask()
        self.propose()
        a.native_decision(self.qid,"allowed-once")
        a.control("room",dict(action='revoke',id=grant["id"],revision=grant['revision']))
        self.assertNotIn("Created",a.consume(self.qid,self.report,self.request))
        self.assertFalse(list(self.root.iterdir()))

    def test_return_to_user_on_timeout_or_explicit_handback(self):
        self.grant()
        self.ask()
        self.propose('hand_back')
        self.assertIsNone(self.row()['nonce'])
        self.assertIsNone(self.row()['choice'])
        self.human("cancel",revision=2)
        self.ask()
        with routing.connection(True) as db:
            db.execute("UPDATE dsh_decisions SET deadline=0")
        a.consider(self.qid)
        self.assertIsNone(self.row()['nonce'])
        self.assertIsNone(self.row()['choice'])

    def test_interrupted_action_and_unwritable_audit(self):
        self.grant()
        self.ask()
        self.propose()
        a.native_decision(self.qid,"allowed-once")
        with patch.object(a,'audit',side_effect=sqlite3.OperationalError),self.assertRaises(sqlite3.OperationalError):
            a.consume(self.qid,self.report,self.request)
        self.assertFalse(any(self.root.iterdir()))
        with patch.object(report_writer,'create_report',side_effect=RuntimeError),self.assertRaises(RuntimeError):
            a.consume(self.qid,self.report,self.request)
        self.assertEqual(a.approval_status()['unknown'],1)
        self.assertNotIn("Created",a.consume(self.qid,self.report,self.request))

    def test_root_replacement_traversal_conflict_changed_contents(self):
        self.grant()
        for filename in ('../a.txt','C:\\\\p.txt','existing.json','test.txt:ads','NUL.txt'):
            self.assertIsNone(self.ask(name=filename)['nonce'])
        self.ask()
        metadata=json.loads(self.row()['action'])
        with self.assertRaises(ValueError):
            report_writer.create_report(dict(self.report,text='changed'),metadata)
        (self.root/'report.md').write_bytes(b'existing')
        with self.assertRaises(FileExistsError):
            report_writer.create_report(self.report,metadata)
        self.assertEqual((self.root/'report.md').read_bytes(),b'existing')
        self.root.rename(self.home/'original')
        self.root.mkdir()
        with self.assertRaises(ValueError):
            report_writer.create_report(self.report,metadata)
        self.assertFalse(any(self.root.iterdir()))

    def test_moved_workspace_and_revoked_request(self):
        self.grant()
        self.assertTrue(self.ask()['nonce'])
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET cwd=?",(str(self.home),))
        a.consider(self.qid)
        self.assertIsNone(self.row()['nonce'])
        self.assertIsNone(self.ask()['nonce'])
