"""Scheduled turns must be visible without any alert, dispatch or model replay."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_audit_panel as panel
import test_panel_regressions as helpers

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')


class Projection(unittest.TestCase):
    job = helpers.PanelRegressions.job
    web = helpers.PanelRegressions.web

    def setUp(self):
        helpers.PanelRegressions.setUp(self)
        self.home = (self.host.path / 'dsh').resolve()
        scope = patch.dict(os.environ, DSH_HOME=str(self.home), TEST_DSH_SYNC=str(self.home))
        scope.start()
        self.addCleanup(scope.stop)
        self.job('a','room','local',5,session_id='session-sync',workdir=str(self.host.path),
                 final_message='original',dsh_request='monitor-1',dsh_delivery='finished',dsh_end_seq=4)
        with self.server.routing.connection(True) as db:
            db.execute("UPDATE jobs SET native_session_id='session-sync',cwd=? WHERE id='a'",(str(self.host.path),))

    def test_segment_filter_and_busy_during_silent_turn(self):
        import dsh_context
        import dispatch_status
        p = self.home / 'antigravity-monitor/live/session-sync.json'
        p.parent.mkdir(parents=True)
        other = dict(request='',seq=10,time=42,anchor='monitor-foreign',reply='private')
        bad = dict(request=None,seq=11,time=43)
        mixed = dict(request='monitor-1',seq=12,time=44,scheduled=True,reply='original',status='completed')
        entry = dict(request='',anchor='monitor-1',seq=13,time=45,reply='here',source='schedule',status='running')
        def save():
            p.write_text(json.dumps(dict(conversation='room',turns=[other,bad,mixed,entry])))
            os.utime(p, ns=(1000000,1000000))
        save()
        stamp = self.host.dashboard.compute_fingerprint()
        first = self.server.get_codex_state(conversation_id='room').structuredContent
        session = first['sessions'][0]
        turn = session['turns'][0]
        self.assertEqual(session['status'],'running')
        self.assertEqual(turn['status'],'completed')
        self.assertTrue(turn['can_continue'])
        self.assertTrue(turn['dsh_external_running'])
        self.assertNotIn('compact_action',turn)
        self.assertNotIn('private',json.dumps(first))
        self.assertTrue(turn['dsh_scheduled'])
        self.assertEqual(turn['dsh_external'],[entry])
        status = dispatch_status.summary('room','a')
        self.assertEqual(status['final_message'],'original')
        self.assertEqual(status['dsh_latest_turn']['source'],'schedule')
        self.assertTrue(status['can_resume'])
        entry.update(status='completed',end=16,reply='done',updated=82)
        save()
        self.assertNotEqual(self.host.dashboard.compute_fingerprint(),stamp)
        second = self.server.get_codex_state(conversation_id='room',last_fingerprint=first['fingerprint']).structuredContent
        self.assertTrue(second['changed'])
        self.assertEqual(second['sessions'][0]['updated_ms'],82)
        follow = second['sessions'][0]['turns'][0]
        self.assertEqual(follow['compact_action']['turn_id'],'monitor-1-17')
        self.assertTrue(follow['can_continue'])
        self.assertEqual(follow['dsh_external'][-1]['reply'],'done')
        self.assertEqual(dsh_context.live('other','session-sync'),{})

    def schedule_panel(self):
        import dsh_context
        self.control = dict(key="1"*64, instance="sdk-1", role="sdk")
        self.tail = dict(request="", anchor="monitor-1", seq=15, time=70, source="schedule", status="running")
        self.snapshot = dict(conversation="room", scheduleControl=self.control, turns=[self.tail])
        reader = patch.object(dsh_context, "_snapshot", return_value=self.snapshot)
        reader.start()
        self.addCleanup(reader.stop)
        def token():
            data = self.server.get_codex_state(conversation_id='room').structuredContent
            turn = data['sessions'][0]['turns'][-1]
            self.assertNotIn("scheduleControl", turn)
            self.assertNotIn("cancel_token", turn)
            return turn.get("dsh_schedule_token")
        return token

    def test_schedule_stop_rejects_foreign_mixed_ended_and_replaced_turns(self):
        import dsh_automation
        token = self.schedule_panel()
        old = token()
        self.assertRegex(old, r'^schedule:[a-f0-9]{64}$')
        self.tail.update(reply='streaming', updated=80)
        self.assertEqual(token(), old)
        stop = self.host.dashboard.stop_dispatch
        with patch.object(dsh_automation, 'sdk_descriptor', side_effect=AssertionError('unrelated host')):
            for did, run, owner in [('a', old, 'other'), ('missing', old, 'room'), ('a', 'schedule:unknown', 'room')]:
                with self.assertRaises(ValueError):
                    stop(did, run, owner)
            for change in [dict(status='completed'), dict(source='user', scheduled=True),
                           dict(request='monitor-1'), dict(owner='other')]:
                with patch.dict(self.tail, change):
                    self.assertIsNone(token())
                    with self.assertRaises(ValueError):
                        stop('a', old, 'room')
            for change in [dict(sync_issue='retry'), dict(conversation='other'), dict(scheduleControl=None)]:
                with patch.dict(self.snapshot, change):
                    self.assertIsNone(token())
                    with self.assertRaises(ValueError):
                        stop('a', old, 'room')
            self.control['key'] = '2'*64
            self.assertNotEqual(token(), old)
            with self.assertRaises(ValueError):
                stop('a', old, 'room')

    def test_schedule_stop_only_contacts_the_original_live_scheduler(self):
        import dsh_automation
        import dsh_native
        token = self.schedule_panel()
        run = token()
        with (patch.object(dsh_automation, 'resident', side_effect=AssertionError('must not launch')),
              patch.object(dsh_native, 'descriptor', side_effect=AssertionError('must not switch')),
              patch.object(dsh_automation, 'sdk_descriptor') as descriptor,
              patch.object(dsh_native, 'desktop_rows') as send):
            host = dict(role='sdk', instance='sdk-1', scheduleStop=1)
            for unavailable in [None, dict(host, role='desktop'), dict(host, instance='sdk-2'),
                                dict(host, scheduleStop=0)]:
                descriptor.return_value = unavailable
                with self.assertRaises(ValueError):
                    self.host.dashboard.stop_dispatch('a', run, 'room')
            send.assert_not_called()
            descriptor.return_value = host
            send.side_effect = TimeoutError()
            with self.assertRaises(ValueError):
                self.host.dashboard.stop_dispatch('a', run, 'room')
            send.assert_called_once()
            send.side_effect = None
            send.return_value = [dict(type='closed', ok=True)]
            with self.assertRaises(ValueError):
                self.host.dashboard.stop_dispatch('a', run, 'room')
            send.return_value = [dict(type='result', data=dict(requested=True)), dict(type='closed', ok=True)]
            result = self.server.cancel_monitor_dispatch('a', run, 'room')
            self.assertTrue(result.structuredContent['requested'])
            self.assertEqual(send.call_args.args[0], dict(host=host, sid='session-sync', owner='room',
                action='stopScheduleTurn', instance='sdk-1', key=self.control['key']))
        with self.server.routing.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT status,cancel_requested FROM jobs WHERE id='a'").fetchone()),
                             ('completed', 0))

    def test_panel_reply_during_schedule_is_bound_to_the_same_occurrence(self):
        import dispatch_status
        routing = self.server.routing
        path = self.home / 'antigravity-monitor/live/session-sync.json'
        path.parent.mkdir(parents=True)
        entry = dict(request='', anchor='monitor-1', seq=13, time=45, reply='checking',
                     source='schedule', status='running')

        def publish(**changes):
            entry.update(changes)
            path.write_text(json.dumps(dict(conversation='room', turns=[entry])))
            state = self.server.get_codex_state(conversation_id='room').structuredContent
            return state['sessions'][0]['turns'][0]

        revision = publish()['continue_revision']
        initial = dispatch_status.summary('room','a')['revision']
        self.assertEqual(publish(reply='more output', updated=55)['continue_revision'], revision)
        self.assertNotEqual(dispatch_status.summary('room','a')['revision'], initial)

        def submit():
            return routing.continue_dispatch('room','a','next','check again',origin='panel',
                                             expected_parent_revision=revision)

        # A user turn that also contains a reminder is not a schedule-only turn.
        mixed = publish(source='user', scheduled=True)
        self.assertFalse(mixed['can_continue'])
        self.assertFalse(dispatch_status.summary('room','a')['can_resume'])
        with self.assertRaises(routing.ParentRevisionError):
            submit()
        publish(source='schedule', scheduled=False, seq=15)
        with self.assertRaises(routing.ParentRevisionError):
            submit()
        # The same check can finish between the last panel refresh and the click.
        publish(seq=13, status='completed', reply='done', updated=70)
        with patch.object(routing, 'start_job') as start:
            self.assertEqual(submit()['parent_dispatch_id'], 'a')
            self.assertTrue(submit()['replayed'])
            start.assert_called_once()
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT resume FROM jobs WHERE id='next'").fetchone()[0],'session-sync')

    def test_uncommitted_preview_is_not_a_legacy_history(self):
        import dsh_context
        p = self.home / 'antigravity-monitor/live/session-sync.json'
        p.parent.mkdir(parents=True)
        stale = dict(request='',seq=10,time=42,anchor='monitor-1',reply='stale')
        p.write_text(json.dumps(dict(conversation='room',version=2,turns=[stale])))
        self.assertEqual(dsh_context.live('room','session-sync'),{})

    @unittest.skipUnless(NODE,'requires Node')
    def test_projector(self):
        version = subprocess.check_output([NODE,'--version'],text=True)
        if int(version.split('.')[0][1:]) < 22:
            self.skipTest('requires Node SQLite')
        subprocess.run([NODE, str(ROOT/'tests/dsh-sync.mjs')],check=True,timeout=15)

    @unittest.skipUnless(NODE,'requires Node')
    def test_first_read_failure_keeps_only_bound_history_until_recovery(self):
        import dsh_context
        version = subprocess.check_output([NODE,'--version'],text=True)
        if int(version.split('.')[0][1:]) < 22:
            self.skipTest('requires Node SQLite')
        def run(mode):
            subprocess.run([NODE,str(ROOT/'tests/dsh-sync.mjs'),'--fixture',mode],check=True,timeout=10)
        def live(owner='room'):
            return dsh_context.live(owner,'session-sync')
        path = self.home/'antigravity-monitor/live/session-sync.json'
        run('conflict')
        self.assertFalse(live())
        self.assertFalse(live('other'))
        before = self.server.get_codex_state(conversation_id='room').structuredContent
        run('absent')
        missing = self.server.get_codex_state(conversation_id='room',last_fingerprint=before['fingerprint']).structuredContent
        self.assertTrue(missing['changed'])
        turn = missing['sessions'][0]['turns'][0]
        self.assertEqual(turn['dsh_sync_issue'],'missing')
        self.assertFalse(turn.get('dsh_synced_ms'))
        self.assertNotIn('dsh_external',turn)
        self.assertFalse(path.exists())
        self.assertFalse(live('other'))
        old = dict(time=45,seq=9,request='',reply='prior reply')
        path.write_text(json.dumps(dict(conversation='other',turns=[old])))
        self.assertFalse(live('other'))
        self.assertEqual(live()['turns'],[])
        path.write_text(json.dumps(dict(conversation='room',turns=[old])))
        run('retry')
        self.assertEqual(live()['sync_issue'],'retry')
        self.assertEqual(live()['turns'],[old])
        run('recover')
        self.assertNotIn('sync_issue',live())
        self.assertEqual([t['reply'] for t in live()['turns']],['original','restored'])
        self.assertFalse(live('other'))
        dsh_context.forget_owner('room')
        run('deleted')
        self.assertFalse(live())
        self.assertFalse(path.exists())

    @unittest.skipUnless(NODE,'requires Node')
    def test_split_batch_counts_original_and_reissued_delivery(self):
        import dsh_context
        import dsh_automation
        version = subprocess.check_output([NODE,'--version'],text=True)
        if int(version.split('.')[0][1:]) < 22:
            self.skipTest('requires Node SQLite')
        with dsh_automation.ledger(True) as db:
            for plan,message in [('first','long'),('second','reissued')]:
                db.execute("INSERT INTO runs VALUES(?,1,'session-sync',?,'completed',1,2,'host')",(plan,message))
            db.execute("INSERT INTO run_inputs VALUES('session-sync','reissued','long')")
        subprocess.run([NODE,str(ROOT/'tests/dsh-sync.mjs'),'--fixture'],check=True,timeout=10)
        turn = dsh_context.live('room','session-sync')['turns'][-1]
        self.assertEqual(turn['plan_count'],2)

    @unittest.skipUnless(NODE,'requires Node')
    def test_publisher_process_exits(self):
        import dsh_context
        version = subprocess.check_output([NODE,'--version'],text=True)
        if int(version.split('.')[0][1:]) < 22:
            self.skipTest('requires Node SQLite')
        cmd = [NODE, str(ROOT/'tests/dsh-sync.mjs'),'--fixture']
        path = self.home/'antigravity-monitor/live/session-sync.json'
        for phase in ('temp','rename','commit'):
            subprocess.run(cmd,check=True,timeout=10)
            self.assertFalse(list(path.parent.glob('session-sync.json.*')))
            prior = json.loads(path.read_bytes())['revision']
            killed = subprocess.run([*cmd,phase],timeout=10)
            self.assertEqual(killed.returncode,97)
            preview = json.loads(path.read_bytes())['revision']
            self.assertEqual(preview==prior,phase=='temp')
            # Opening the index writable after a forced process exit lets SQLite
            # recover its hot journal exactly as the next host does at startup.
            with dsh_context._index(True) as db:
                db.execute('SELECT count(*) FROM heads').fetchone()
            result = dsh_context.live('room','session-sync')
            self.assertEqual(result['revision'],preview if phase=='commit' else prior)
            self.assertEqual(len(result['turns']),100)

    @unittest.skipUnless(NODE,'requires Node')
    def test_native_pages_and_both_state_transports(self):
        import dsh_context
        import state_payload
        version = subprocess.check_output([NODE,'--version'],text=True)
        if int(version.split('.')[0][1:]) < 22:
            self.skipTest('requires Node SQLite')
        with self.web() as get:
            before = get('state')['fingerprint']
            subprocess.run([NODE, str(ROOT/'tests/dsh-sync.mjs'),'--fixture'],check=True,timeout=15)
            web = get('state',last_fingerprint=before)
            self.assertTrue(web['changed'])
            state = self.server.get_codex_state(conversation_id='room').structuredContent
            turn = state['sessions'][0]['turns'][0]
            self.assertEqual(turn['dsh_history'],web['sessions'][0]['turns'][0]['dsh_history'])
            self.assertTrue(turn['dsh_earlier'])
            before = dsh_context.fingerprint()
            with dsh_context._index(True) as db, db:
                db.execute("INSERT INTO sync_issues VALUES('session-sync','missing')")
            self.assertNotEqual(before,dsh_context.fingerprint())
            trouble = self.server.get_codex_state(conversation_id='room').structuredContent
            affected = trouble['sessions'][0]['turns'][0]
            self.assertEqual(affected['dsh_sync_issue'],'missing')
            self.assertEqual(affected['dsh_external'],turn['dsh_external'])
            with dsh_context._index(True) as db, db:
                db.execute("DELETE FROM sync_issues")
            self.assertEqual(before,dsh_context.fingerprint())
            latest = turn['dsh_external'][-1]
            self.assertTrue(latest['truncated'])
            self.assertEqual(len(latest['reply']),4000)
            budget = 6500
            state_payload._fit_state(state,budget)
            self.assertLessEqual(state_payload._payload_size(state),budget)
            self.assertEqual(turn['dsh_external'][-1]['seq'],latest['seq'])
            args=dict(session_id='session-sync',dispatch_id='a',turn_id='a',revision=turn['dsh_history'],field='dsh:5',start=0)
            self.assertEqual(get('text',**args)['text'],'very first wake')
            args['field']='dsh:latest'
            read=self.server.get_monitor_text
            self.assertTrue(read(**args,conversation_id='other').isError)
            self.assertTrue(read(**dict(args,revision='expired'),conversation_id='room').isError)
            parts=[]
            while True:
                page=read(**args,conversation_id='room').structuredContent
                self.assertEqual(page,get('text',**args))
                self.assertTrue(page['previous_seq'])
                self.assertIsNone(page['next_seq'])
                parts.append(page['text'])
                if page['next'] is None:
                    break
                args['start']=page['next']
            self.assertEqual(''.join(parts),'🌲目\n<b>x</b>'*10000+'end🔔')
            dsh_context.forget_owner('room')
            self.assertFalse(dsh_context.live('room','session-sync'))
            self.assertTrue(read(**args,conversation_id='room').isError)


@unittest.skipUnless(panel.chromium(),'requires Chromium')
class ProjectionUI(unittest.TestCase):
    def test_schedule_wait_keeps_reply_draft_and_sends_one_continuation(self):
        prefix=panel.PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='continue_monitor_dispatch'||name==='steer_monitor_dispatch'){
    sent.push([name,data.params.arguments]);
    return; // Hold the request open through the second click.
  }
""")
        page=prefix+r"""
const sent=[];
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  Object.assign(t,{status:'completed',native_session_id:'session-test',session_owner:'chat',owner_revision:3,
    goal:{phase:'paused',rounds:1,limit:3}});
  const input=()=>q('.reply-compose textarea'), button=()=>q('.reply-compose [type=submit]');
  const type=value=>{input().value=value;input().dispatchEvent(new Event('input',{bubbles:true}))};
  for(const language of ['zh-CN','en'])for(const width of [320,780,781,1080]){
    frame.style.width=width+'px';frame.style.height='540px';state.language=language;
    first.status='completed';
    Object.assign(t,{can_continue:true,continue_revision:'idle',dsh_external_running:false,dsh_external:[]});
    await new Promise(resolve=>{frame.onload=resolve;frame.src='panel.html?'+language+width});
    await until(()=>q('.reply-drawer')&&q('[data-goal-action=resume]'),'idle');
    q('.reply-drawer > summary').click();
    type('Continue');
    first.status='running';
    Object.assign(t,{dsh_external_running:true,continue_revision:'scheduled',
      dsh_external:[{source:'schedule',seq:13,status:'running',time:Date.now(),reply:'Checking'}]});
    push();
    await until(()=>q('.reply-actions small')?.textContent.includes(language==='en'?'120 seconds':'120 秒'),'wait hint');
    check(input().value==='Continue'&&!button().disabled&&!q('[data-goal-action=resume]'),'draft and ordinary reply only');
    type('/goal resume');check(button().disabled,'busy goal');
    type('Continue');const submit=button(),n=sent.length;
    submit.scrollIntoView({block:'center',behavior:'instant'});
    const box=submit.getBoundingClientRect();
    check(box.width&&box.left>=0&&box.right<=width+1&&submit.contains(doc().elementFromPoint(
      box.left+box.width/2,box.top+box.height/2)),'blocked '+width);
    submit.click();submit.click();
    await until(()=>sent.length>n,'send');await wait(40);
    const [name,args]=sent[n];
    check(sent.length===n+1&&name==='continue_monitor_dispatch'&&args.reply==='Continue'
      &&args.parent_dispatch_id==='first'&&args.expected_parent_revision==='scheduled'
      &&args.expected_owner_revision===3&&args.origin==='panel','one continuation');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(panel.exercise_panel(ROOT/'plugin/ui/app.html',page),'passed')

    def test_native_pages_and_labels(self):
        prefix=panel.PAGE.split('async function run(){',1)[0].replace('  const name=data.params?.name;',r"""
  const name=data.params?.name;
  if(name==='get_monitor_text'){
    const a=data.params.arguments;
    const seq=a.field==='dsh:latest'?40:Number(a.field.split(':')[1]);
    return reply(data.id,{entry:{...entry,seq},length:4004,start:a.start,next:a.start?null:4000,
      previous_seq:seq>39?39:null,next_seq:seq<40?40:null,text:a.start?'END🔔':seq===40?'page one':'previous turn'});
  }
""")
        body=r"""
const entry={source:'schedule',host:'sdk',status:'completed',reply:'<em>visible</em>',time:Date.now(),
           seq:40,plan_count:2,truncated:true};
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  t.status=first.status='completed';t.native_session_id=first.session_id;
  Object.assign(t,{dsh_history:'v1',dsh_external:[entry],dsh_earlier:true,dsh_scheduled:true});
  frame.src='panel.html';
  await until(()=>q('.dsh-external'),'initial history');
  async function hit(selector){
    await until(()=>q(selector)&&!q(selector).disabled,selector);
    q(selector).scrollIntoView({block:'center',behavior:'instant'});
    const r=q(selector).getBoundingClientRect();
    check(r.width>0&&r.left>=-.5&&r.right<=frame.clientWidth+.5,selector+' overflow '+frame.clientWidth);
    check(q(selector).contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),'blocked '+selector);
    q(selector).click();
  }
  for(const lang of ['zh-CN','en']) for(const width of [320,330,331,360,480,481,780,781,1080]){
    frame.style.width=width+'px'; frame.style.height='460px';state.language=lang;
    push();await wait(80);
    await until(()=>q('.dsh-external')?.textContent.includes(lang==='en'?'Scheduled wake':'定时唤醒'),'title');
    check(!q('.dsh-external em'),'unsafe markup');
    check(q('.dsh-external').textContent.includes('SDK'),'host');
    await hit('[data-native-seq="40"]');
    await until(()=>q('.dsh-reader')?.textContent.includes('page one'),'full');
    await hit('[data-native-seq="40"][data-start="4000"]');
    await until(()=>q('.dsh-reader')?.textContent.includes('END🔔'),'next page');
    await hit('[data-native-seq="39"]');
    await until(()=>q('.dsh-reader')?.textContent.includes('previous turn'),'previous turn');
    await hit('[data-native-seq="close"]');
    await until(()=>!q('.dsh-reader'),'close');
  }
  frame.contentWindow.dispatchEvent(new Event('pagehide'));
  t.dsh_external=[{...entry,seq:43,status:'cancelled',reply:'',truncated:false}];t.dsh_history='v2';
  t.dsh_sync_issue='missing';t.dsh_synced_ms=Date.now();
  frame.contentWindow.dispatchEvent(new Event('pageshow'));
  await until(()=>q('.dsh-external')?.textContent.includes('No text in this turn'),'poll');
  check(doc().body.innerText.includes('Native history unavailable'),'missing history');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        for theme in ('light','dark'):
            with self.subTest(theme=theme):
                result=panel.exercise_panel(ROOT/'plugin/ui/app.html',prefix.replace("theme:'light'","theme:'"+theme+"'")+body)
                self.assertEqual(result,'passed')
