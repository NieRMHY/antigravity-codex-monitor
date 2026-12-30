"""Click through the actual packaged panel in Chromium, with a fake MCP transport."""
from pathlib import Path
import unittest

import test_audit_panel as audit


@unittest.skipUnless(audit.chromium(), 'requires Chromium')
class SessionPanel(unittest.TestCase):
    def test_stale_controls_and_late_reply_cannot_cross_chats(self):
        prefix=audit.PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='control_dsh_watch'){
    const a=data.params.arguments;
    if(a.action==='inspect')return reply(data.id,{events:true,policy:'normal',revision:1,automation});
    writes.push(a);
    if(a.action==='automation'){held=data.id;return}
    return reply(data.id,{...a.data,revision:2});
  }
""")
        page=prefix+r"""
const writes=[],automation={policy:{choices:['inherit','inherit','inherit']},sessions:[],notices:[]};
async function run(){
  frame.src='panel.html';await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const op=k=>'[data-operation="'+k+'"]';
  const open=async()=>{
    q('#more-btn').click();q('#inspection-entry').click();
    await until(()=>q(op('settings')),'receipt settings');
  };
  await open();
  const oldRadio=q('#iw-content input[value=silent]');
  q(op('schedules')).click();
  await until(()=>q(op('policy-chat')),'notification settings');
  const stale=q(op('policy-chat'));
  q(op('refresh-plans')).click();
  await until(()=>!stale.isConnected&&q(op('policy-chat')),'refreshed controls');
  stale.click();await wait(60);
  check(!writes.length,'stale action after refresh');
  q(op('policy-chat')).click();await until(()=>held!=null,'pending change');
  check(writes.length===1&&writes[0].conversation_id==='chat','original action');
  state.conversation_id=first.conversation_id=t.conversation_id='other';push();
  await until(()=>!q('#inspection-dialog').open,'close on chat switch');
  await open();
  const submit=q(op('settings'));
  q('#iw-content input[value=inherit]').click();
  reply(held,automation);await wait(100);
  check(submit.isConnected&&!submit.disabled,'late response replaced the new form');
  stale.click();oldRadio.dispatchEvent(new Event('change'));await wait(60);
  check(writes.length===1,'old control called new chat');
  submit.click();await until(()=>writes.length===2,'receipt change');
  check(writes[1].conversation_id==='other'&&writes[1].data.policy==='inherit','new chat settings');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page),'passed')

    def test_goal_archive_and_owner_titles(self):
        prefix=audit.PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='monitor_goal_history'){
    const a=data.params.arguments;
    if(a.conversation_id!=='chat'||a.dispatch_id!=='first')throw Error('wrong owner');
    return reply(data.id,{items:[{goal:{rounds:a.before?1:2,phase:a.before?'paused':'active',report_ms:baseline,
      changed_count:a.before?2:1,changed_files:a.before?['OLD.txt','src/main.ts']:['<img src=invalid>']}}],before:a.before?0:2});
  }
""")
        page=prefix+r"""
async function run(){
  const a='12345678a-original',b='12345678b-source';
  t.session_owner=a;t.initiated_by=b;
  state.chat_titles={[a]:'<img src=invalid> 同名',[b]:'<img src=invalid> 同名'};
  frame.src='panel.html';
  await until(()=>q('#single-owner')?.textContent.includes('12345678b'),'Codex sender');
  check(q('#single-owner').title.includes(a)&&q('#single-owner').title.includes(b),'full IDs');
  check(!q('#single-owner img')&&q('#single-owner').textContent.includes('12345678a'),'owner collision');
  t.goal={phase:'active',rounds:2};t.executor=first.executor=state.route_executor='dsh';
  state.chat_titles[a]='改名 '+ 'x'.repeat(100);
  for(const lang of ['zh-CN','en'])for(const width of [320,330,331,360,480,481,780,781,1080]){
    frame.style.width=width+'px';state.language=lang;push();
    await until(()=>q('[data-checkpoints]')&&q('#single-owner').textContent.includes('改名')&&doc().documentElement.lang===lang,'renamed DSH owner');
    q('[data-checkpoints]').click();
    await until(()=>q('.goal-history .pv-record'),'first checkpoint');
    const view=q('.goal-history'),more=view.querySelector(".pv-more");
    check(!view.querySelector('img')&&view.textContent.includes('<img src=invalid>'),'plain text');
    check(view.getBoundingClientRect().right<=width+1,'history width');
    more.click();await until(()=>more.hidden&&view.textContent.includes('OLD.txt'),'older checkpoint');
    const [current,older]=view.querySelectorAll('.pv-record');
    check(current.querySelector('.pv-phase').textContent===(lang==='en'?'Running':'执行中')&&
      current.querySelector('summary').textContent===(lang==='en'?'1 file':'1 个文件'),'checkpoint status and singular count');
    check(older.querySelector('.pv-phase').textContent===(lang==='en'?'Paused':'已暂停')&&
      older.querySelector('summary').textContent===(lang==='en'?'2 files':'2 个文件'),'older status and plural count');
    check(current.querySelector('details').open&&!older.querySelector('details').open,'latest expanded');
    older.querySelector('summary').click();
    check(older.querySelector('details').open&&older.querySelectorAll('li').length===2,'expand files');
    view.querySelector('button').click();await until(()=>!q('.goal-history'),'close');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page),'passed')

    def test_automation(self):
        prefix=audit.PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name,a=data.params?.arguments;
  if(name==='control_dsh_watch'){
    if(a.action==='inspect')return reply(data.id,{items:[],events:true,selected:true,revision:0,automation});
    const d=a.data;
    if(a.action!=='automation'||a.conversation_id!=='chat')throw Error('wrong scope');
    writes.push(d);
    if(d.operation==='policy')policy.choices[2]=d.choice;
    if(d.operation==='pause')plan.status='paused';
    if(d.operation==='resume')plan.status='active';
    if(d.operation==='delete')automation.sessions[0].plans=[];
    if(d.operation==='cancel')automation.notices[0].state='cancelled';
    if(d.operation==='review')automation.sessions[0].pending=[];
    return reply(data.id,automation);
  }
""")
        page=prefix+r"""
let writes=[],automation,policy,plan;
async function run(){
  frame.src='panel.html';await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const op=k=>'[data-operation="'+k+'"]';
  const hit=async s=>{
    await until(()=>q(s)&&!q(s).disabled&&q(s).getClientRects().length,'missing '+s);
    const el=q(s);el.scrollIntoView({block:'nearest',behavior:'instant'});
    if(el.matches('summary,button:not(:disabled)')){
      el.focus({preventScroll:true});check(doc().activeElement===el,'focus lost '+s);
    }
    const r=el.getBoundingClientRect();
    check(r.left>=0&&r.right<=frame.clientWidth+.5&&el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),
       'blocked '+s+' at '+frame.clientWidth+' '+r.left+'/'+r.right);
    el.click();
  };
  const write=async (s,what)=>{
    const n=writes.length;await hit(op(s));await until(()=>writes.length>n,what);
    await wait(50);check(writes.at(-1).operation===what,'expected '+what);
  };
  for(const language of ['zh-CN','en'])for(const width of [320,330,331,360,480,481,780,781,1080]){
    frame.style.width=width+'px';frame.style.height='540px';
    policy={choices:['inherit','inherit','inherit'],source:'',allowed:false,stamp:'0.0.0'};
    plan={kind:'new_once',host:'sdk',history:[{host:'sdk',native:'schedule-1',state:'current',modified:'2026-12-23T01:00:00Z'}],id:'schedule-1',title:'<img src=invalid>'+'a'.repeat(150),prompt:'test',rule:'RRULE:COUNT=5',status:'active',modified:'version1'};
    automation={policy,messaging:{project:'project-1',enabled:false,revision:1,receive:true,inbox:0,peers:['peer'],titles:{peer:'<img src=invalid>'}},sessions:[{sid:'session-a',host:'sdk',preset:'ptc',tools:'program',online:true,policy,plans:[plan,{...plan,id:'local',kind:'this_session',history:[],report_revision:0,turn_key:'active-round',execution:'running'}],pending:['attempt']}],
      migrations:[{id:'legacy',state:'draft',host:'sdk',revision:1,minutes:5,expires:Date.now()+360000,
        targets:['owned'],logs:['very-long-log-path'.repeat(15)],review:'<img src=invalid>'}],
      notices:[{id:'n',state:'queued',body:'<img src=invalid>',created:Date.now(),repeats:0,sid:'session-a'}]};
    state.language=language;push();await wait(80);
    await until(()=>doc().documentElement.lang===language,'language');
    await hit('#more-btn');await hit('#inspection-entry');await hit(op('schedules'));
    await hit('details[data-key=project] summary');
    await write('project-messages','messaging');check(writes.at(-1).enabled===true,'project consent');
    await write('mute-inbox','messaging');check(writes.at(-1).enabled===false,'mute');
    await hit('details[data-key=legacy] summary');
    q('details[data-key=legacy] input[type=number]').value='10';
    await hit('details[data-key=legacy] input[type=checkbox]');
    await write('edit-draft','edit_draft');
    check(writes.at(-1).minutes===10&&writes.at(-1).keep.join(',')==='1','preserve scope');
    await write('convert','convert');
    check(writes.at(-1).id==='legacy'&&writes.at(-1).revision===1,'conversion revision');
    await hit('details[data-key=defaults] summary');
    await write('policy-chat','policy');check(writes.at(-1).scope==='chat','chat');
    await write('policy-global','policy');check(writes.at(-1).scope==='global','global');
    await hit('details[data-key=session-a] summary');
    await write('review-creation','review');
    check(writes.at(-1).key==='attempt'&&writes.at(-1).sid==='session-a','review ownership');
    for(const value of ['allow','deny','inherit']){
      const trigger=q('select[data-scope=session]').closest('label').querySelector('.field-picker');
      await hit('#'+trigger.id);await hit('#'+trigger.id+'-options [data-value='+value+']');
      await write('policy-session','policy');
      check(writes.at(-1).choice===value&&writes.at(-1).sid==='session-a','session');
    }
    check(!q('#iw-content img'),'unsafe title');
    await write('schedule-pause-stop','pause_and_stop');
    check(writes.at(-1).id==='local'&&writes.at(-1).turn_key==='active-round','bound pause and stop');
    await write('schedule-report','report');check(writes.at(-1).id==='local'&&writes.at(-1).enabled,'schedule grant');
    await hit('details[data-key=schedule-1-hosts] summary');
    await hit('details[data-key=schedule-1] summary');
    const picker=q('details[data-key=schedule-1] select');
    check(picker.value==='new_once'&&picker.options.length===3,'target');
    const target=picker.closest('label').querySelector('.field-picker');
    await hit('#'+target.id);await hit('#'+target.id+'-options [data-value=new]');
    q('details[data-key=schedule-1] textarea').value='new instructions';
    await write('schedule-update','update');
    check(writes.at(-1).target==='new'&&writes.at(-1).prompt==='new instructions'&&writes.at(-1).modified==='version1','version');
    await write('schedule-pause','pause');await write('schedule-resume','resume');
    await write('schedule-delete','delete');
    await hit('#inspection-dialog nav button:nth-child(3)');await hit('details[data-key=n] summary');
    check(!q('#iw-content img'),'unsafe notice');
    await write('cancel-notice','cancel');await hit('#iw-close');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        for theme in ('light','dark'):
            with self.subTest(theme=theme):
                self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',
                    page.replace("theme:'light'", "theme:'"+theme+"'")), 'passed')
