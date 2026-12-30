"""Native imports, cross-chat receipt routing and the shipped panel."""
import json
import os
import sys
import shutil
import sqlite3
import unittest
import uuid
from unittest.mock import patch

import test_continue_dispatch as base
import test_audit_panel as audit
import routing
import dsh_native
import session_routes as routes


@unittest.skipUnless(shutil.which("node"), "requires node")
class RetiredReplica(unittest.TestCase):
    def test_cleanup_requires_the_same_definition_and_proven_slot(self):
        import subprocess
        subprocess.run(['node','--input-type=module','-e',"""
          import assert from 'node:assert/strict';
          import {createHash} from 'node:crypto';
          import {completedReplica,transferredDefinition} from './dsh-schedules.mjs';
          const s='2026-12-21T08:00:00Z',d='2026-12-21T08:00:11Z';
          const raw={record:{id:'id',title:'Title',rrule:'FREQ=DAILY',prompt:'hello'},target:{kind:'session',sessionId:'sid'},
            createdAt:'2026-12-20T00:00:00Z',involvedSessionIds:['sid'],status:'ended',updatedAt:d,
            lastDelivery:{targetSessionId:'sid',scheduledAt:s,deliveredAt:d}};
          const proof=createHash('sha256').update(JSON.stringify(
            [raw.record,raw.target,raw.createdAt,raw.involvedSessionIds])).digest('hex');
          const valid=slot=>slot===Date.parse(s);
          assert.ok(completedReplica(raw,proof,valid));
          for(const patch of [{status:'active'},{pendingDelivery:{}},{updatedAt:s},{record:{prompt:'changed'}},
            {lastDelivery:{...raw.lastDelivery,targetSessionId:'other'}},{createdAt:s}]){
            assert.ok(!completedReplica({...raw,...patch},proof,valid));
          }
          assert.ok(!completedReplica(raw,proof,()=>false));
          assert.ok(!completedReplica(raw,null,valid));
          const current={...raw,updatedAt:s,lastDelivery:{...raw.lastDelivery,deliveredAt:s,messageId:'msg'}};
          const plan={id:'id',title:'Title',prompt:'hello',rule:'FREQ=DAILY',modified:s,
            sid:'sid',message:'msg',slot:Date.parse(s)};
          assert.ok(completedReplica(raw,transferredDefinition(current,plan),valid));
          for(const change of [{message:'different'},{slot:0},{sid:'other'},{modified:d},{prompt:'edited'}]){
            assert.equal(transferredDefinition(current,{...plan,...change}),undefined);
          }
          assert.equal(transferredDefinition({...current,status:'active'},plan),undefined);
        """], cwd=base.PLUGIN/'scripts',check=True)


class OwnershipTests(unittest.TestCase):
    setUp = base.ContinueTests.setUp
    parent = base.ContinueTests.parent
    job = base.ContinueTests.job
    turns = base.ContinueTests.turns

    @unittest.skipUnless(shutil.which('node'), 'requires node')
    def test_goal_only_handover_after_one_time_grant(self):
        import subprocess
        import dsh_alerts
        import dsh_automation as auto
        import event_followup
        sid='session-a'
        self.parent('orig','dsh',sid)
        with routing.connection(True) as db:
            db.execute("""UPDATE jobs SET native_session_id=?,
                trace=json_set(trace,'$.goal',json(?),'$.prompt_received',1) WHERE id='orig'""",
                (sid,json.dumps(dict(id='g',phase='paused',rounds=3,limit=10))))
        with patch.object(event_followup,'available',return_value=True):
            with routing.connection(True) as db:
                event_followup.install_schema(db)
                event_followup.register_in_transaction(db,'chat','orig')
                dsh_alerts.bind(db,'chat','orig',dict(dsh_alerts.options(notify_mode='session'),_grant=('turn','0.0.0')))
            ticket=auto.goal_route(dict(id='orig',conversation='chat',attempt_id='create'),{})
        def drive(ticket,resume):
            subprocess.run(['node','--input-type=module','-e',"""
            import {driveGoal} from './plugin/scripts/dsh-goal.mjs';
            const ownerTicket=JSON.parse(process.argv[1]),resuming=JSON.parse(process.argv[2]);
            const session={id:'session-a',header:{},seq:10},hooks={},services={sessions:{flush(){}}};
            const ctx={get:k=>services[k],on(k,f){hooks[k]=f;return ()=>{};}};
            const agent={ctx,session,whenIdle() {}};
            const view={id:'g',phase:resuming?'paused':'active',roundsStarted:3,maxGoalRounds:10};
            let tool;services.tools={register(def){tool=def;return ()=>{};},get(){return tool;}};
            const event=(type,data)=>hooks['session/event'](session,{type,data});
            const run=()=>{
                view.phase='active';
                event('goal/change',{goal:view,operation:resuming?'resume':'create',roundsStarted:3});
                event('user/message',{id:'m',source:{kind:'goal',goalId:'g',round:resuming?4:3}});
                event('turn/end',{reason:{kind:'completed'}});
                view.phase=resuming?'complete':'paused';
                event('goal/change',{goal:view,roundsStarted:resuming?4:3});
            };
            services.goals={get:()=>view,create:run,resume:run};
            await driveGoal(ctx,agent,{ownerTicket,rounds:10,dir:process.argv[3],resume_goal:resuming?'g':null},'check',()=>{});
            """,json.dumps(ticket),json.dumps(resume),str(self.root)],cwd=base.PLUGIN.parent,timeout=12,check=True)
        drive(ticket,False)
        info=dict(session_id=sid,cwd=str(self.cwd),workdir=str(self.cwd))
        with (patch.object(dsh_native,'query',return_value=info),
              patch.object(routing.dsh_options,'bound_folders',return_value=[self.cwd]),
              patch.object(routing,'executable',return_value=sys.executable),
              patch.object(event_followup,'available',return_value=True)):
            routing.continue_dispatch('other','orig','res','/goal resume',ownership='switch',expected_owner_revision=1)
            job=self.job('res')
            trace=json.loads(job['trace'])
            ticket=auto.goal_route(job, trace)
            self.assertIsNotNone(ticket)
            self.assertFalse(ticket['enabled'])
            with auto.ledger() as db:
                self.assertEqual(routes.binding(db,sid),('chat',1))
            drive(ticket,True)
            self.finish('res',sid)
            with self.assertRaises(routing.ParentRevisionError):
                routing.continue_dispatch('chat','res','stale','follow',ownership='switch',expected_owner_revision=1)
        with self.assertRaisesRegex(ValueError,'Only the recipient'):
            auto.request_scope('chat',dict(resume_session_id=sid,ownership='keep'))
        with auto.ledger() as db:
            self.assertIsNone(db.execute('SELECT sid FROM sessions').fetchone())
            self.assertEqual(routes.binding(db,sid),('other',2))
            self.assertFalse(auto.policy(db,'other',sid)['allowed'])
        self.assertNotIn(sid,[s['sid'] for s in auto.panel('chat')['sessions']])
        self.assertIn(sid,[s['sid'] for s in auto.panel('other')['sessions']])
        with auto.ledger(True) as db:
            with self.assertRaisesRegex(ValueError,'original conversation'):
                auto.change(db,'chat',sid,'session','deny',auto.policy(db,'chat',sid)['stamp'])
            auto.change(db,'other',sid,'session','deny',auto.policy(db,'other',sid)['stamp'])

    def rollout(self, folder=None, **meta):
        sid = str(uuid.uuid4())
        file = self.root / 'sessions' / '2026' / ('rollout-2026-10-30-' + sid + '.jsonl')
        file.parent.mkdir(parents=True, exist_ok=True)
        rows = [dict(type='session_meta', payload=dict(id=sid, cwd=str(folder or self.cwd), **meta)),
                dict(type='response_item', payload=dict(type='message', role='user',
                     content=[dict(type='input_text', text='# AGENTS.md instructions\nsecret')])),
                dict(type='event_msg', payload=dict(type='user_message', message='  hello\n world '))]
        file.write_text(''.join(json.dumps(r)+'\n' for r in rows), encoding='utf8')
        return sid, file

    def finish(self, did, sid, accepted=True):
        job = self.job(did)
        trace = dict(json.loads(job['trace']), workdir=str(self.cwd))
        if accepted:
            trace.update(prompt_received=True, session_id=sid)
        with routing.connection(True) as db:
            routing.release_resources(db, did, job['attempt_id'])
            db.execute('UPDATE jobs SET status=?,native_session_id=?,trace=?,ended_ms=? WHERE id=?',
                       ('completed' if accepted else 'failed', sid if accepted else None,
                        json.dumps(trace), routing.now_ms(), did))

    @unittest.skipUnless(os.name == "nt", "Win32 extended paths")
    def test_extended_rollout_path_matches_regular_project(self):
        sid, _ = self.rollout("\\\\?\\" + str(self.cwd.resolve()))
        self.assertEqual([s["session_id"] for s in routes.list_codex(self.cwd)["sessions"]], [sid])
        self.assertEqual(routes.codex_session(sid, self.cwd)["cwd"], str(self.cwd.resolve()))

    def test_codex_discovery_is_read_only_scoped_and_paged(self):
        self.rollout(self.root)
        self.rollout(source={'subagent':{}})
        self.rollout(parent_thread_id='x')
        _, bad = self.rollout()
        bad.write_text('not-json', encoding='utf8')
        first, old = self.rollout()
        os.utime(old, (1, 1))
        second, new = self.rollout()
        page = routes.discover('codex', str(self.cwd), 0, 1)
        row, = page['sessions']
        self.assertEqual((row['session_id'], row['prompt'], row['session_owner']), (second,'hello world',''))
        self.assertEqual(row['updated_ms'], new.stat().st_mtime_ns//1000000)
        self.assertIn('idle',row['warning'])
        tail = routes.list_codex(self.cwd, page['next_offset'], 1)
        self.assertIsNone(tail['next_offset'])
        self.assertEqual(tail['sessions'][0]['session_id'], first)
        self.assertFalse(tail['sessions'][0]['warning'])
        self.assertFalse(routing.database().exists())
        with self.assertRaises(ValueError):
            routes.codex_session(second, self.root)
        old.write_bytes(new.read_bytes())
        with self.assertRaises(ValueError):
            routes.codex_session(first, '')

    @patch.object(routing,'executable',return_value=sys.executable)
    def test_codex_import_keep_switch_and_failed_launch(self, _):
        sid, _ = self.rollout()
        with patch.object(routing.dsh_options, 'bound_folders', return_value=[self.cwd]):
            args = dict(conversation='chat', job_id='start', prompt='one', cwd='', resume=sid,
                        codex_model='explicit', effort='high')
            with self.assertRaises(ValueError):
                routing.prepare(**dict(args, cwd=str(self.root)))
            receipt = routing.prepare(**args)
            self.assertIn('idle',receipt['session_warning'])
            self.assertEqual(self.job('start')['launch_codex_model'],'explicit')
            self.assertTrue(routing.prepare(**args)['replayed'])
            self.finish('start',sid)
            route = dict(args,conversation='other',job_id='keep',ownership='keep',codex_model='new')
            routing.prepare(**route)
            self.assertEqual(self.job('keep')['conversation'],'chat')
            self.assertEqual(self.job('keep')['launch_codex_model'],'new')
            self.assertTrue(routing.prepare(**route)['replayed'])
            self.finish('keep',sid)
            routing.continue_dispatch('other','keep','failed','two')
            self.finish('failed',sid,False)
            with routing.connection() as db:
                self.assertEqual(routes.current(db,'codex',sid),('chat',1))
            routing.continue_dispatch('other','keep','switched','three',expected_owner_revision=1)
            self.finish('switched',sid)
            with routing.connection() as db:
                self.assertEqual(routes.current(db,'codex',sid),('other',2))
            self.assertTrue(routing.prepare(**route)['replayed'])
            with self.assertRaises(ValueError):
                routing.prepare(**dict(route,ownership='switch'))
            self.assertEqual(self.launches,['start','keep','failed','switched'])

    @patch.object(routing,'executable',return_value=sys.executable)
    def test_dsh_switch_keep_stale_busy_and_switch_back(self, _):
        sid='session-a'
        self.parent('p','dsh',sid)
        info = dict(session_id=sid, cwd=str(self.cwd), workdir=str(self.cwd))
        with patch.object(dsh_native,'query',return_value=info), \
                patch.object(routing.dsh_options,'bound_folders',return_value=[self.cwd]):
            def submit(did='k', **kwargs):
                return routing.continue_dispatch('other','p',did,'follow',origin='panel',**kwargs)
            for opts in [{},{'ownership':'bogus'},{'ownership':'switch','expected_owner_revision':0}]:
                with self.assertRaises(ValueError):
                    submit(**opts)
            args = dict(ownership='keep',expected_owner_revision=1,dsh_model='provider/other')
            submit(**args)
            self.assertTrue(submit(**args)['replayed'])
            job = self.job('k')
            self.assertEqual(job['conversation'],'chat')
            self.assertEqual(json.loads(job['trace'])['initiated_by'],'other')
            with routing.connection() as db:
                self.assertEqual(routing.dsh_conversation_settings(db,'other')[0],'allow_override')
                self.assertEqual(routing.dsh_conversation_settings(db,'chat')[0],'inherit_only')
                self.assertEqual(db.execute("SELECT owner FROM event_watches WHERE dispatch='k'").fetchone()[0],'chat')
                self.assertEqual(db.execute("SELECT model FROM dsh_launch_settings WHERE id='k'").fetchone()[0],'provider/other')
            with self.assertRaises(ValueError):
                submit('busy',ownership='switch',expected_owner_revision=1)
            self.finish('k',sid)
            routing.continue_dispatch('other','k','switched','two')
            self.finish('switched',sid)
            self.assertEqual(self.job('switched')['conversation'],'other')
            with self.assertRaises(ValueError):
                submit('stale',ownership='keep',expected_owner_revision=1)
            self.assertTrue(submit(**args)['replayed'])
            with self.assertRaises(ValueError):
                submit(ownership='switch',expected_owner_revision=1)
            with routing.connection(True) as db:
                routing.dsh_alerts.install(db)
                db.execute("INSERT INTO monitor_receipt_policy VALUES ('k','silent','off','test',NULL)")
            turn = self.turns('k')['k']
            self.assertEqual(turn['receipt_policy'], 'silent')
            self.assertEqual(turn['continue_receipt_policy'], 'normal')
            self.assertEqual((turn['session_owner'],turn['latest_parent']),('other','switched'))
            routing.continue_dispatch('chat',turn['latest_parent'],'back','three',origin='panel',
                ownership='switch',expected_owner_revision=turn['owner_revision'],
                expected_parent_revision=turn['continue_revision'])
            self.finish('back',sid)
            with routing.connection() as db:
                self.assertEqual(routes.current(db,'dsh',sid),('chat',3))
            self.assertEqual(self.launches,['k','switched','back'])

    def test_foreign_session_wrong_workdir_rejected_and_no_new_policy(self):
        sid='session-a'
        self.parent('p','dsh',sid)
        other=self.root/'outside'
        other.mkdir()
        with patch.object(routing.dsh_options,'bound_folders',return_value=[other]), \
                patch.object(dsh_native,'query',return_value=dict(session_id=sid,cwd=str(self.cwd),workdir=str(other))) as inspect:
            with self.assertRaisesRegex(ValueError,'Unverified'):
                routing.continue_dispatch('outside','p','new','prompt',dsh_model='m')
            inspect.assert_called_once()
            with self.assertRaisesRegex(ValueError,'Unverified'):
                routing.prepare('outside','direct','prompt','',resume=sid)
            inspect.return_value = dict(session_id='session-unused',cwd=str(self.cwd),workdir=str(self.cwd))
            with self.assertRaisesRegex(ValueError, 'outside'):
                routing.prepare('outside','import','prompt','',resume='session-unused')
        self.assertIsNone(self.job('new'))
        with routing.connection() as db:
            self.assertEqual(routing.dsh_conversation_settings(db,'outside')[0],'inherit_only')

    def app_project(self, app='antigravity'):
        base=self.root/'.gemini'
        (base/app).mkdir(parents=True,exist_ok=True)
        projects=base/'config/projects'
        projects.mkdir(parents=True,exist_ok=True)
        pid=str(uuid.uuid4())
        cfg=projects/(pid+'.json')
        cfg.write_text(json.dumps(dict(id=pid,projectResources={})),encoding='utf8')
        path=base/app/'conversation_summaries.db'
        db=sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute('CREATE TABLE conversation_summaries(conversation_id PRIMARY KEY,workspace_uris,project_id)')
        db.executemany('INSERT INTO conversation_summaries VALUES(?,?,?)',
                       [(name,'',pid) for name in ('chat','fresh','third')])
        db.commit()
        return db,cfg,pid

    @patch.object(routing,'executable',return_value=sys.executable)
    def test_folderless_project_dsh_first_reply_then_switch(self,_):
        self.app_project()
        sid='session-fresh'
        self.parent('root','dsh',sid)
        info=dict(session_id=sid,cwd=str(self.cwd),workdir=str(self.cwd))
        with patch.object(dsh_native,'query',return_value=info) as inspect:
            routing.continue_dispatch('fresh','root','kept','reply',origin='panel',ownership='keep',
                                      expected_owner_revision=1)
            self.assertEqual(self.job('kept')['conversation'],'chat')
            self.finish('kept',sid)
            routing.prepare('fresh','taken','reply','',resume=sid,mode='read-only',ownership='switch')
            self.assertEqual(self.job('taken')['conversation'],'fresh')
            self.finish('taken',sid)
            routing.continue_dispatch('third','root','again','reply')
            self.assertEqual(self.job('again')['conversation'],'third')
            self.assertGreaterEqual(inspect.call_count,3)
        self.assertEqual(self.launches,['kept','taken','again'])

    @patch.object(routing,'executable',return_value=sys.executable)
    def test_folderless_project_codex_first_import_and_continuation(self,_):
        self.app_project('antigravity-cli')
        sid,_=self.rollout()
        self.parent('root','codex',sid)
        routing.prepare('fresh','proxy','reply','',resume=sid,mode='read-only',ownership='keep')
        self.assertEqual(self.job('proxy')['conversation'],'chat')
        self.finish('proxy',sid)
        routing.continue_dispatch('third','root','taken','reply',ownership='switch')
        self.assertEqual(self.job('taken')['conversation'],'third')
        self.assertEqual(self.launches,['proxy','taken'])

    def test_standalone_panel_first_reply_tokens_are_project_scoped(self):
        host,cfg,pid=self.app_project()
        self.parent('root','dsh','session-root')
        other=str(uuid.uuid4())
        host.execute("INSERT INTO conversation_summaries VALUES('outside','',?)",(other,))
        host.commit()
        state=dict(sessions=[dict(conversation_id='chat')])
        tokens=routes.web_chats(state)
        self.assertEqual(set(tokens),{'chat','fresh','third'})
        args=dict(conversation_id='fresh',chat_token=tokens['fresh'])
        self.assertEqual(routes.web_owner(args),'fresh')
        with self.assertRaises(ValueError):
            routes.web_owner(dict(args,chat_token=tokens['third']))
        with routing.connection() as db:
            routes.check_project(db,'fresh',self.cwd,require=True)
            with self.assertRaises(ValueError):
                routes.check_project(db,'fresh',self.root,require=True)
            with self.assertRaises(ValueError):
                routes.check_project(db,'outside',self.cwd,require=True)
            with self.assertRaises(ValueError):
                routes.check_project(db,'fresh',self.cwd,require=True,owner='outside')
        host.execute("UPDATE conversation_summaries SET project_id=? WHERE conversation_id='fresh'",(other,))
        host.commit()
        self.assertNotIn('fresh',routes.web_chats(state))
        with self.assertRaises(ValueError):
            routes.web_owner(args)
        host.execute("DELETE FROM conversation_summaries WHERE conversation_id='third'")
        host.commit()
        with self.assertRaises(ValueError):
            routes.web_owner(dict(conversation_id='third',chat_token=tokens['third']))

    def test_folderless_membership_must_match_the_verified_session(self):
        host,cfg,pid=self.app_project()
        self.parent('root','dsh','session-fresh')
        other=self.root/'outside'
        other.mkdir()
        with routing.connection() as db:
            prior=routes.latest(db,'dsh','session-fresh')
            def check(path=self.cwd):
                routes.check_project(db,'fresh',path,prior,require=True)
            check()
            with self.assertRaises(ValueError):check(other)
            with self.assertRaises(ValueError):
                routes.check_project(db,'fresh',self.cwd,dict(prior,status='failed'),require=True)
            for changed in ('',None,'not-a-project',str(uuid.uuid4())):
                host.execute("UPDATE conversation_summaries SET project_id=? WHERE conversation_id='fresh'",(changed,))
                host.commit()
                with self.assertRaises(ValueError):check()
            host.execute("UPDATE conversation_summaries SET project_id=?",(pid,))
            host.commit()
            for uri in [other.as_uri(),(other/'missing').as_uri()]:
                cfg.write_text(json.dumps(dict(id=pid,projectResources=dict(resources=[dict(folderUri=uri)]))))
                with self.assertRaises(ValueError):check()
            cfg.write_text('bad json')
            with self.assertRaises(ValueError):check()
        self.assertEqual(self.launches,[])

    @patch.object(routing,'executable',return_value=sys.executable)
    def test_external_dsh_cross_project_preserves_both_routes_and_scope(self,_):
        host,_,_=self.app_project()
        other = self.root / 'unrelated'
        other.mkdir()
        host.execute("UPDATE conversation_summaries SET project_id=?, workspace_uris=? WHERE conversation_id='fresh'",
                     (str(uuid.uuid4()), json.dumps([other.as_uri()])))
        host.commit()
        sid='session-elsewhere'
        self.parent('root','dsh',sid)
        info=dict(session_id=sid,cwd=str(self.root),workdir=str(self.cwd))
        with patch.object(dsh_native,'query',return_value=info):
            kept=routing.continue_dispatch('fresh','root','kept','reply',ownership='keep')
            self.assertEqual((kept['recipient'],kept['initiated_by'],kept['owner_revision']),('chat','fresh',1))
            self.finish('kept',sid)
            taken=routing.prepare('fresh','taken','follow','',resume=sid,ownership='switch')
            self.assertEqual((taken['recipient'],taken['previous_owner'],taken['owner_revision']),('fresh','chat',2))
            self.assertEqual(taken['resume_session_id'],sid)
            self.assertEqual(self.job('taken')['mode'],'read-only')
            self.assertEqual(json.loads(self.job('taken')['trace'])['workspace_plan']['directory'],str(self.cwd))
            with routing.connection() as db, self.assertRaisesRegex(ValueError, 'outside'):
                routes.check_project(db,'fresh',self.cwd,require=True,owner='chat')
            self.assertEqual(self.launches,['kept','taken'])

    @patch.object(routing,'executable',return_value=sys.executable)
    def test_dsh_owner_rechecked_after_inspect(self,_):
        host,_,_=self.app_project()
        sid='session-changed'
        self.parent('root','dsh',sid)
        def inspect(*args,**kwargs):
            with routing.connection(True) as db:
                db.execute("UPDATE jobs SET conversation='third' WHERE id='root'")
            return dict(session_id=sid,cwd=str(self.cwd),workdir=str(self.cwd))
        with patch.object(dsh_native,'query',side_effect=inspect) as native:
            with self.assertRaises(routing.ParentRevisionError):
                routing.continue_dispatch('fresh','root','changed','reply',ownership='switch')
            native.assert_called_once()
        self.assertIsNone(self.job('changed'))
        self.assertEqual(self.launches,[])

    def test_bound_dsh_directory_identity_with_and_without_prior_job(self):
        sid = 'session-bound'
        evidence = dict(session_id=sid, workdir=str(self.cwd))
        identity = json.dumps(dict(dir=str(self.cwd),dev='123',ino='456',git=''))
        self.assertTrue(routes._recorded_dsh_resume(None,sid,evidence,'owner',identity))
        self.assertFalse(routes._recorded_dsh_resume(None,sid,evidence,'owner',None))
        prior = dict(status='completed',trace=json.dumps(dict(workdir=str(self.cwd))))
        with self.assertRaisesRegex(ValueError,'bound DSH working directory'):
            routes._recorded_dsh_resume(prior,sid,evidence,'owner',json.dumps(dict(dir=str(self.root))))
        prior['trace'] = json.dumps(dict(workdir=str(self.cwd),workspace_plan=dict(directory=str(self.root))))
        with self.assertRaisesRegex(ValueError,'recorded DSH checkout'):
            routes._recorded_dsh_resume(prior,sid,evidence,'owner',identity)

    def test_folderless_app_and_cli_chats_share_only_the_matching_project(self):
        host,_,pid=self.app_project()
        cli,_,_=self.app_project('antigravity-cli')
        host.execute("DELETE FROM conversation_summaries WHERE conversation_id='fresh'")
        host.commit()
        self.parent('root','dsh','session-fresh')
        with routing.connection() as db:
            prior=routes.latest(db,'dsh','session-fresh')
            with self.assertRaisesRegex(ValueError,'outside'):
                routes.check_project(db,'fresh',self.cwd,prior,require=True)
            cli.execute("UPDATE conversation_summaries SET project_id=? WHERE conversation_id='fresh'",(pid,))
            cli.commit()
            routes.check_project(db,'fresh',self.cwd,prior,require=True)


@unittest.skipUnless(audit.chromium(), "requires Chromium")
class PanelTests(unittest.TestCase):
    def test_owner_header_and_two_explicit_choices(self):
        prefix=audit.PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='list_dsh_sessions'||name==='list_codex_sessions')return reply(data.id,{sessions:[{
    session_id:'session-test',session_owner:holder,owner_revision:4,prompt:'example',cwd:'/repo'}]});
  if(name==='open_codex_monitor'||name==='continue_monitor_dispatch'){
    const args=data.params.arguments;
    sent.push(args);
    return reply(data.id,{...state,dispatch_receipt:{dispatch_id:args.dispatch_id}});
  }
""")
        self.assertEqual(audit.exercise_panel(base.PLUGIN/'ui/app.html',prefix+PANEL),'passed')


PANEL = r"""
const sent=[],holder='another-chat-'+'x'.repeat(80);
async function run(){
  const set=(el,value,event='change')=>{
    el.value=value;el.dispatchEvent(new frame.contentWindow.Event(event,{bubbles:true}));
  };
  first.status=t.status='completed';
  Object.assign(t,{can_continue:true,session_owner:holder,native_session_id:'session-test',
              owner_revision:2,continue_revision:'new',latest_parent:'latest'});
  state.catalog_cwd='/repo';
  frame.src='panel.html';
  await until(()=>q('.reply-compose [data-recipient-mode]'),'reply');
  for(const language of ['zh-CN','en'])for(const width of [320,360,780,781,1100]){
    frame.style.width=width+'px';state.language=language;
    first.executor=t.executor=width===780?'dsh':'codex';
    push();await wait(80);
    const title=q('#single-owner .session-owner');
    check(title?.textContent.includes(holder)&&title.offsetWidth>0,'single title '+width);
    const form=q('.reply-compose');form.closest('details').open=true;
    const field=form.querySelector('[data-recipient-mode]');
    const trigger=field.closest('label').querySelector('.field-picker');
    trigger.focus();
    check(field.hidden&&trigger===doc().activeElement&&trigger.getBoundingClientRect().right<=width+1,'choice '+width);
    check(field.value==='parent' && form.querySelector('[data-receipt]').value==='normal' && !form.querySelector('[data-ownership]'),'separate choices');
    trigger.click();
    const list=trigger.nextElementSibling;
    const radius=el=>parseFloat(frame.contentWindow.getComputedStyle(el).borderTopLeftRadius);
    check(radius(trigger)===0 && radius(list)===0 && radius(list.firstChild)===0 && list.offsetWidth && list.scrollWidth<=list.clientWidth+1,'sharp endfield choices '+width);
    list.dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{bubbles:true,key:'Escape'}));
    check(list.hidden&&trigger===doc().activeElement,'cancel picker');
    check(!q('#native-entry').hidden,'menu');
  }
  set(q('.reply-compose textarea'),'draft','input');
  set(q('.reply-compose [data-recipient-mode]'),'other');
  check(q('.reply-compose [type=submit]').disabled,'choose target first');
  t.owner_revision++;push();await wait(100);
  check(q('.reply-compose [data-recipient-mode]').value==='parent' && q('.reply-compose textarea').value==='draft','stale');
  q('.reply-compose [type=submit]').click();
  await until(()=>sent.length===1,'submit keep');
  check(sent[0].ownership==='keep' && sent[0].conversation_id==='chat' && sent[0].parent_dispatch_id==='latest'
    && sent[0].expected_owner_revision===3,'sender, owner and revision');
  for(const send of [false,true]){
    q('#more-btn').click();q('#native-entry').click();
    await until(()=>q('.native-resume [data-ownership]'),'native entry');
    const btn=q('.native-resume [type=submit]'),text=q('.native-resume textarea');
    check(btn.disabled,'cross-chat default');
    if(!send)set(text,'hello','input');
    else check(text.value==='hello','restore cancelled draft');
    const trigger=q('.native-resume [data-recipient] .field-picker');
    trigger.click();trigger.nextElementSibling.querySelector('[data-value=switch]').click();
    if(!send)q('.native-resume [data-close]').click();else btn.click();
    await until(()=>!q('.native-resume'),'close '+send+' '+q('.native-resume [role=status]')?.textContent+' '+sent.length);
  }
  check(sent.length===2&&sent[1].ownership==='switch'&&sent[1].expected_owner_revision===4,'switch');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
