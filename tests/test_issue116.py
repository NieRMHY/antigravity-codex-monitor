"""Delegated answers use the ordinary question delivery and only the grant's quota."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import uuid
from unittest.mock import patch

import test_issue99
from native_approvals import accept_event
import dsh_answers
import dsh_bridge
import dsh_approvals as approvals
import dsh_receipts
import dispatch_status
import event_followup
import followup_hook
import routing
import run_models
from scripts import conversation


class AnswerDelegation(unittest.TestCase):
    setUp = test_issue99.Approvals.setUp
    ask_file = test_issue99.Approvals.ask
    row = test_issue99.Approvals.row

    def grant(self, **kw):
        data = dict(action='grant',scope='session',sid='session-A',operations=['answer_question'],count=1,hours=1)
        with patch.object(approvals,'select_directory') as picker, patch.object(dsh_receipts,'confirm') as confirm:
            result = approvals.control('room',dict(data,**kw))['grants'][0]
            picker.assert_not_called()
            self.assertIn('普通提问', confirm.call_args.args[0])
            return result

    def ask(self, qid='question', text=False, **kw):
        self.qid=qid
        args = dict(kind='text_question' if text else 'user_input',source='text' if text else 'dsh_question',
                    reply_route='continue_session' if text else 'dsh_bridge',attempt_id='try',source_event_key=qid,
                    questions=[dict(question='Choose one',options=[dict(label='Red'),dict(label='Blue')],
                                    **({} if text else dict(id='color')))])
        routing.record_question('room','job',qid,**dict(args,**kw))
        with routing.connection() as db:
            if dsh_answers.available(db):
                return db.execute("SELECT * FROM dsh_decisions WHERE qid=?",(qid,)).fetchone()

    def event(self):
        row=accept_event('room')
        self.assertIn('reply_to_monitor_question',row['prompt'])
        self.assertNotIn('respond_to_dsh_delegation',row['prompt'])
        return dict(dispatch_id='job',question_id=self.qid,attempt_id='try',expected_question_revision=1,
                    delegation_nonce=row['nonce'],reply_id='answer',answers=['Blue'])

    def bind(self, args, owner='room', wrapped=True):
        folder = run_models.brain_roots()[0]/owner
        call = dict(name='reply_to_monitor_question',args=args)
        if wrapped:
            call = dict(name='call_mcp_tool',args=dict(ToolName=call['name'],ServerName='antigravity-codex-monitor_monitor',
                                                       Arguments=json.dumps(args)))
        with patch.object(event_followup,'host_state',return_value=('active',folder)):
            return conversation.bind(dict(conversationId=owner,artifactDirectoryPath=str(folder),toolCall=call))['decision']

    def submit(self, args):
        return routing.submit_question_reply('room',origin='agent',**args)

    def receipt(self):
        folder = run_models.brain_roots()[0] / 'room'
        return json.loads((folder / followup_hook.receipt_filename('job')).read_bytes())

    def test_busy_chat_gets_the_full_window_after_confirmed_delivery(self):
        grant = self.grant()
        row = self.ask()
        self.assertEqual(row['deadline'],grant['expires'])
        folder = run_models.brain_roots()[0]/'room'
        folder.mkdir(parents=True,exist_ok=True)
        with patch.object(event_followup,'host_state',return_value=('busy',folder)):
            event_followup.process_owner('room',{},'unused',folder)
        with patch.object(routing,'now_ms',return_value=row['asked']+420000):
            dsh_answers.tick()
            with routing.connection(True) as db:
                event_followup.stage(db,'room',folder)
            self.assertTrue(approvals.control('room',dict(action='inspect'))['pending'][0]['queued'])
            self.assertEqual(self.row()['deadline'],grant['expires'])
            queued = self.receipt()
            self.assertEqual(queued['pending_question']['answer_grant_expires'], grant['expires'])
            self.assertNotIn('answer_until', queued['pending_questions'][0])
        delivered = row['asked']+510000
        with patch.object(routing,'now_ms',return_value=delivered):
            args = self.event()
            pending = approvals.control('room',dict(action='inspect'))['pending'][0]
            self.assertFalse(pending['queued'])
            self.assertEqual(pending['deadline'],delivered+60000)
            sent = self.receipt()
            self.assertEqual(sent['pending_question'], sent['pending_questions'][0])
            self.assertEqual(sent['pending_question']['answer_until'], delivered + 60000)
            self.assertNotIn('answer_grant_expires', sent['pending_question'])
            with routing.connection() as db:
                live = dispatch_status.summary('room', 'job', db=db, reconcile=False)
                self.assertEqual(sent['revision'], live['revision'])
                self.assertFalse(db.execute("SELECT 1 FROM event_outbox").fetchone())
        with patch.object(routing,'now_ms',return_value=delivered+59000):
            event_followup.acknowledge(self.row()['event_id'])
            self.assertEqual(self.row()['deadline'],delivered+60000)
            self.assertEqual(self.receipt(), sent)
            self.assertEqual(self.bind(args),'allow')
            self.assertEqual(self.submit(args)['origin'],'delegate')

    def test_timeout_after_delivery_and_expiry_while_queued(self):
        grant = self.grant(count=3)
        self.ask()
        args=self.event()
        with patch.object(routing,'now_ms',return_value=self.row()['deadline']):
            dsh_answers.tick()
            self.assertEqual(self.bind(args),'deny')
        self.ask('short')
        with patch.object(routing,'now_ms',return_value=grant['expires']-5000):
            self.event()
            self.assertEqual(self.row()['deadline'],grant['expires'])
            short = next(q for q in self.receipt()['pending_questions'] if q['question_id'] == 'short')
            self.assertEqual(short['answer_until'], grant['expires'])
            self.ask('queued')
        with patch.object(routing,'now_ms',return_value=grant['expires']):
            dsh_answers.tick()
            self.assertIsNone(self.row()['nonce'])
            state=approvals.control('room',dict(action='inspect'))
            self.assertEqual(state['grants'][0]['remaining'],3)
            self.assertEqual(state['pending'],[])

    def test_locked_receipt_does_not_retry_host_delivery_or_extend_window(self):
        self.grant()
        self.ask()
        folder = run_models.brain_roots()[0] / 'room'
        folder.mkdir(parents=True, exist_ok=True)
        with routing.connection(True) as db:
            event_followup.stage(db, 'room', folder)
        with patch.object(followup_hook, 'save_receipt', side_effect=PermissionError('busy')) as save:
            args = self.event()
            save.assert_called_once()
        self.assertNotIn('answer_until', self.receipt()['pending_question'])
        with routing.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM event_outbox").fetchone())
        self.assertEqual(self.bind(args), 'allow')
        with patch.object(routing, 'now_ms', return_value=self.row()['deadline']):
            self.assertEqual(self.bind(args), 'deny')

    def test_timed_native_question_waits_only_for_live_delegation(self):
        self.grant()
        qid=str(uuid.uuid4())
        bridge=dsh_bridge.QuestionBridge(self.home,self.job)
        request=dict(question_id=qid,session_id='session-A',attempt_id='try',timed=True,
                     questions=[dict(id='color',question='Choose')])
        (self.home/f'req-{qid}.json').write_text(json.dumps(request),encoding='utf8')
        marker=self.home/f'waiting-{qid}'
        bridge.poll('session-A')
        self.assertTrue(marker.exists())
        marker.unlink()
        approvals.control('room',dict(action='take',qid=qid,attempt='try'))
        bridge.timed_questions[qid]=0
        bridge.poll('session-A')
        self.assertFalse(marker.exists())

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_native_manual_timeout_and_delegated_wait(self):
        subprocess.run(['node','--input-type=module','-e',"""
import {bridgeQuestion} from './plugin/scripts/dsh-questions.mjs';
import {writeFile,stat} from 'node:fs/promises';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {setTimeout as delay} from 'node:timers/promises';
const dir=process.argv[1], agent={id:'session-A'}, questions=[{id:'color'}];
const request={agent,questions,manualTimeoutMs:300000};
const base=Date.now();
let elapsed=0;
Date.now=()=>base+elapsed;
for(const id of ['manual','delegated']){
  elapsed=0;
  const pending=bridgeQuestion(dir,'try',request,false,id);
  while(!await stat(join(dir,'req-'+id+'.json')).catch(()=>false))await delay(5);
  if(id==='manual'){
    elapsed=301000;
    await assert.rejects(pending,{name:'TimeoutError'});
  } else {
    const marker=join(dir,'waiting-'+id);
    await writeFile(marker,'');
    const {utimes}=await import('node:fs/promises');
    await utimes(marker,new Date(base+390000),new Date(base+390000));
    elapsed=400000;
    assert.equal(await Promise.race([pending,delay(150,'pending')]),'pending');
    await writeFile(join(dir,'ans-'+id+'.json'),JSON.stringify({attempt_id:'try',session_id:agent.id,
      question_id:id,reply_id:'answer',answers:[{id:'color',selected:[],custom:'Blue'}]}));
    assert.equal((await pending).answers[0].custom,'Blue');
  }
}
""",str(self.home)],cwd=Path(__file__).resolve().parents[1],check=True,timeout=10)

    def test_read_only_multi_question_and_idempotent_live_delivery(self):
        self.grant()
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET mode='read-only'")
        self.ask(questions=[dict(id='a',question='Choose',options=[dict(label='Blue')]),
                            dict(id='b',question='More?',multiSelect=True,options=[dict(label='Yes')])])
        args = dict(self.event(),answers={'a':['Blue'],'b':['Yes','custom']})
        self.assertEqual(self.bind(args,'other'),'deny')
        with self.assertRaises(ValueError):
            self.submit(args)
        self.assertEqual(self.bind(args),'allow')
        with self.assertRaises(ValueError):
            self.submit(dict(args,answers={'a':['Red'],'b':['Yes']}))
        receipt = self.submit(args)
        self.assertEqual(self.bind(args),'allow')
        self.assertEqual(self.bind(dict(args,delegation_nonce='a'*32)),'deny')
        self.assertEqual(self.bind(dict(args,reply_id='other')),'deny')
        self.assertEqual(receipt,self.submit(args))
        self.assertEqual(receipt['origin'],'delegate')
        self.assertEqual(routing.claim_pending_reply('job','try')['answers'],args['answers'])
        routing.mark_reply_delivered('answer')
        state=approvals.control('room',dict(action='inspect'))
        self.assertEqual(state['grants'][0]['remaining'],0)
        self.assertIn('agent answer',[r['event'] for r in state['audit']])
        self.assertIsNone(self.ask('next'))

    def test_off_and_file_only_and_timer_remain_manual(self):
        self.assertIsNone(self.ask('off'))
        test_issue99.Approvals.grant(self)
        self.assertIsNone(self.ask('file'))
        self.grant()
        with routing.connection(True) as db:
            db.execute("DELETE FROM event_watches")
        self.assertIsNone(self.ask('timer'))

    def test_no_approval_and_no_intent(self):
        self.grant()
        self.assertIsNone(self.ask_file()['nonce'])
        with self.assertRaises(ValueError):
            self.submit(dict(dispatch_id='job',question_id=self.qid,reply_id='bad',attempt_id='try',
                         answers=['允许本次操作'],expected_question_revision=1,delegation_nonce='a'*32))
        self.assertIsNone(self.ask('intent',questions=[dict(id='q',intent='permission',question='?')]))

    def test_packed_native_answer_is_bound_to_the_original_grant(self):
        self.grant()
        self.ask()
        args=self.event()
        payload=dict(Arguments=json.dumps(args), toolSummary="Answer")
        self.assertEqual(self.bind(payload, owner="other", wrapped=False), "deny")
        self.assertEqual(self.bind(payload, wrapped=False), "allow")
        with self.assertRaises(ValueError):
            self.submit(dict(args, answers=["Red"]))
        receipt=self.submit(args)
        self.assertEqual(self.submit(args), receipt)

    def test_revoke_after_hook_and_user_takeover(self):
        g=self.grant()
        self.ask()
        args=self.event()
        self.assertEqual(self.bind(args,wrapped=False),'allow')
        approvals.control('room',dict(action='revoke',id=g['id'],revision=g['revision']))
        with self.assertRaises(ValueError):
            self.submit(args)
        receipt=routing.submit_question_reply('room','job',self.qid,'manual',['Red'])
        self.assertEqual(receipt['origin'],'panel')

    def test_changed_owner_or_expired_nonce_does_not_answer(self):
        self.grant()
        self.ask()
        args=self.event()
        self.assertEqual(self.bind(args),'allow')
        with routing.connection(True) as db:
            db.execute("""UPDATE jobs SET trace='{"owner_revision":2}'""")
        with self.assertRaises(ValueError):
            self.submit(args)
        dsh_answers.tick()
        self.assertIsNone(self.row()['nonce'])
        self.ask('timeout')
        with routing.connection(True) as db:
            db.execute('UPDATE dsh_decisions SET deadline=1')
        dsh_answers.tick()
        self.assertIsNone(self.row()['nonce'])
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT remaining FROM dsh_grants").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM questions WHERE revision=2 AND state='open'").fetchone()[0],2)

    def test_hand_back_and_personal_answer_win(self):
        self.grant()
        self.ask()
        args=self.event()
        self.assertEqual(self.bind(args),'allow')
        state=approvals.control('room',dict(action='take',qid=self.qid,attempt='try'))
        self.assertEqual(state['pending'],[])
        with self.assertRaises(ValueError):
            self.submit(args)
        self.ask('other')
        self.assertTrue(self.row()['nonce'])
        routing.submit_question_reply('room','job','other','person',['Red'],origin='agent')
        self.assertIsNone(self.row()['nonce'])
        self.assertEqual(approvals.control('room',dict(action='inspect'))['grants'][0]['remaining'],1)

    def test_two_open_questions_get_separate_bound_events(self):
        self.grant(count=2)
        self.ask('one')
        self.ask('two')
        self.qid='one'
        first=self.event()
        questions = {q['question_id']: q for q in self.receipt()['pending_questions']}
        self.assertIn('answer_until', questions['one'])
        self.assertNotIn('answer_until', questions['two'])
        self.assertIn('answer_grant_expires', questions['two'])
        self.assertEqual(self.bind(first),'allow')
        self.submit(first)
        self.qid='two'
        second=dict(self.event(),reply_id='second')
        self.assertNotEqual(first['delegation_nonce'],second['delegation_nonce'])
        self.assertEqual(self.bind(second),'allow')
        self.submit(second)
        self.assertEqual(approvals.control('room',dict(action='inspect'))['grants'][0]['remaining'],0)

    def test_transferred_session_is_rejected_even_with_the_original_prompt(self):
        self.grant()
        self.ask()
        args=self.event()
        self.assertEqual(self.bind(args),'allow')
        with patch.object(routing.session_routes,'binding',return_value=('other-chat',2)):
            with self.assertRaises(ValueError):
                self.submit(args)
            dsh_answers.tick()
        self.assertIsNone(self.row()['nonce'])

    def test_final_text_continues_once_without_promoting_to_user_permission(self):
        self.grant(scope='chat')
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed',trace=?",
                       (json.dumps(dict(workdir=str(self.cwd),session_id='session-A')),))
        self.ask(text=True)
        args=self.event()
        self.assertEqual(self.bind(args),'allow')
        with patch.object(routing,'start_job') as launch, patch.object(event_followup,'available',return_value=True):
            result=self.submit(args)
            self.assertEqual(self.submit(args),result)
            self.assertEqual(result['delivery_state'],'continued')
            launch.assert_called_once()
            with routing.connection() as db:
                child = db.execute("SELECT * FROM jobs WHERE id=?",(result['child_dispatch_id'],)).fetchone()
                self.assertIn('Delegated answer',child['prompt'])
                self.assertEqual((child['origin'],child['resume']),('agent','session-A'))
