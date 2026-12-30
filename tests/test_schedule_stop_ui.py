"""Exercise DSH scheduled-round stop in the packaged MCP and browser panels."""
from pathlib import Path
import unittest

from test_audit_panel import PAGE, chromium, exercise_panel

PANEL = Path(__file__).resolve().parents[1] / "plugin/ui/app.html"


@unittest.skipUnless(chromium(), "requires Chromium")
class ScheduleStopUI(unittest.TestCase):
    def test_unconfirmed_stop_and_real_wait_budget(self):
        page = PAGE.split("async function run(){",1)[0] + r"""
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  Object.assign(t,{status:'running',native_session_id:'sid',session_owner:'chat',stop_state:'unknown'});
  state.sessions=[first];state.focus_dispatch_id='first';
  for(const language of ['zh-CN','en'])for(const width of [320,330,331,360,480,481,780,781,1080]){
    const en=language==='en';
    frame.style.width=width+'px';frame.style.height='640px';state.language=language;
    t.stop_state='unknown';delete t.waiting_for_idle;
    await new Promise(resolve=>{frame.onload=resolve;frame.src='panel.html?pending='+language+width});
    await until(()=>q('.receipt-delivery')?.textContent.includes(en?'Stop unconfirmed':'中止未确认'),'stop status');
    check(q('.receipt-delivery').getBoundingClientRect().right<=width+1,'status width');
    delete t.stop_state;
    t.waiting_for_idle={reason:'running',since:Date.now()-1000,limit_ms:86000};
    t.updated_ms=Date.now();
    push();
    await until(()=>q('.receipt-delivery')?.textContent.includes('/ 86 '),'actual wait budget');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        for theme in ("light","dark"):
            with self.subTest(theme=theme):
                self.assertEqual(exercise_panel(PANEL,page.replace("theme:'light'",f"theme:'{theme}'")), "passed")

    def test_scheduled_round_confirmation_and_feedback_are_token_bound(self):
        prefix = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", r"""
  const name=data.params?.name;
  if(name==='cancel_monitor_dispatch'){
    sent.push({id:data.id,args:data.params.arguments});
    return;
  }
""")
        page = prefix + r"""
const sent=[];
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  Object.assign(t,{status:'completed',native_session_id:'sid',session_owner:'chat',dsh_external_running:true,
    dsh_external:[{source:'schedule',seq:7,status:'running',time:baseline,reply:'Working'}]});
  const previous={...t,turn_id:'older',dispatch_id:'older',dsh_external_running:false,dsh_external:[]};
  first.dispatch_ids=['older','first'];first.turns=[previous,t];
  const next=job('worker',baseline+5000);
  state.sessions=[first,next];
  const stop=()=>q('[data-schedule-stop]'),menu=()=>q('[data-menu-stop]');
  function visible(button,why){
    button.scrollIntoView({block:'center',behavior:'instant'});
    const rect=button.getBoundingClientRect();
    check(rect.width&&rect.height>=24&&rect.left>=0&&rect.right<=frame.contentWindow.innerWidth+1&&
      button.contains(doc().elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2)),why);
  }
  const closeMenu=()=>{
    q('#conversation-menu').dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
    if(q('#task-picker').open)q('#mt-heading').click();
  };
  for(const language of ['zh-CN','en'])for(const width of [320,330,331,360,480,481,780,781,1080]){
    const key=language+width, en=language==='en';
    const label=en?'Stop current run':'中止当前轮次',confirm=en?'Confirm stop for this run':'确认中止当前轮次';
    const hint=en?'Future runs stay scheduled.':'后续计划仍会执行。';
    const openMenu=()=>{
      if(width<=780&&!q('#task-picker').open)q('#mt-heading').click();
      const more=q((width<=780?'#task-options':'#side-list')+' [data-more-session="first"]');
      visible(more,'unreachable menu '+key);more.click();
      check(!q('#conversation-menu').hidden&&menu().textContent===label,'wrong menu action '+key);
      check(!q('#schedule-stop-hint').hidden&&q('#schedule-stop-hint').textContent===hint,'menu hint '+key);
    };
    sent.length=0;frame.style.width=width+'px';frame.style.height='650px';state.language=language;
    t.dsh_external_running=true;t.dsh_schedule_token=crypto.randomUUID();
    state.focus_dispatch_id='first';
    await new Promise(resolve=>{frame.onload=resolve;frame.src='panel.html?round='+key});
    await until(()=>stop()&&doc().documentElement.lang===language,'initial state '+key);
    push();await wait(60);
    const old=stop(),drawer=old.closest('details');
    check(drawer.querySelector('summary').textContent===label&&old.textContent===confirm,'inline language '+key);
    drawer.querySelector('summary').click();
    visible(old,'inline button '+key);
    check(drawer.textContent.includes(hint),'inline hint '+key);
    openMenu();visible(menu(),'menu button '+key);menu().click();
    check(menu().textContent===confirm&&!sent.length,'confirmation '+key);
    t.dsh_schedule_token=crypto.randomUUID();push();
    await until(()=>stop()?.dataset.run===t.dsh_schedule_token,'new round '+key);
    check(!stop().closest('details').open&&!old.isConnected&&menu().disabled,'stale confirmation '+key);
    old.click();menu().click();await wait(30);
    check(!sent.length,'stale request '+key);closeMenu();
    openMenu();menu().click();visible(menu(),'confirm menu '+key);menu().click();menu().click();
    await until(()=>sent.length===1&&stop().disabled,'shared pending stop '+key);
    stop().click();await wait(30);
    const args=sent[0].args;
    check(sent.length===1&&args.dispatch_id==='first'&&args.conversation_id==='chat'&&!args.all_history&&
      args.run_token===t.dsh_schedule_token&&Object.keys(args).sort().join(',')==='all_history,conversation_id,dispatch_id,run_token',
      'menu payload '+key+' '+JSON.stringify(args));
    reply(sent[0].id,{requested:true});
    await until(()=>q('#conversation-menu').hidden,'menu acknowledgement '+key);
    if(q('#task-picker').open)q('#mt-heading').click();
    openMenu();check(menu().disabled&&stop().disabled,'accepted run retried '+key);closeMenu();
    t.dsh_schedule_token=crypto.randomUUID();push();
    await until(()=>stop()?.dataset.run===t.dsh_schedule_token&&!stop().disabled,'current token '+key);
    stop().closest('details').querySelector('summary').click();visible(stop(),'confirmed detail '+key);
    stop().click();stop().click();await until(()=>sent.length===2,'inline stop '+key);
    check(sent[1].args.dispatch_id==='first'&&sent[1].args.run_token===t.dsh_schedule_token,'inline token '+key);
    state.focus_dispatch_id='worker';push();
    await until(()=>q('[data-stop-job="worker"]')&&!stop(),'other selection '+key);
    reply(sent[1].id,{error:'stale C'});await wait(50);
    check(!q('#chat-feed').textContent.includes('stale C')&&!q('[data-stop-job="worker"]').disabled,'stale reply '+key);
    state.focus_dispatch_id='first';t.dsh_schedule_token=crypto.randomUUID();push();
    await until(()=>stop()?.dataset.run===t.dsh_schedule_token,'return '+key);
    check(!stop().disabled&&stop().textContent===confirm&&!stop().closest('details').open,'no old error '+key);
    delete t.dsh_schedule_token;push();
    await until(()=>!stop(),'token removed '+key);
    check(!q('[data-stop-job]')&&sent.length===2,'missing token cannot fall back to dispatch '+key);
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        for theme in ("light","dark"):
            with self.subTest(theme=theme):
                self.assertEqual(exercise_panel(PANEL,page.replace("theme:'light'",f"theme:'{theme}'")), "passed")

    def test_standalone_browser_posts_only_the_existing_stop_fields(self):
        setup = r"""<script>
const writes=[], scheduledRun=crypto.randomUUID();
const turn={turn_id:'scheduled',dispatch_id:'scheduled',conversation_id:'chat',executor:'dsh',prompt:'Monitor',
  status:'completed',dsh_external_running:true,dsh_schedule_token:scheduledRun,cancel_token:crypto.randomUUID(),
  events:[],files:[],final_message:'Finished',started_ms:Date.now()-10000};
const snapshot={conversation_id:'chat',history_version:3,sessions:[{session_id:'native',dispatch_ids:['scheduled'],
  conversation_id:'chat',executor:'dsh',status:'running',turns:[turn],cwd:'/repo',project:'Project'}]};
window.__INITIAL_STATE__=snapshot;
window.fetch=async (path,options={})=>{
  const stop=path==='/api/dispatch/stop';
  if(stop)writes.push({method:options.method,action:options.headers['X-Monitor-Action'],body:JSON.parse(options.body)});
  return new Response(JSON.stringify(stop?{requested:true}:path.startsWith('/api/state')?snapshot:{}));
};
</script>"""
        exercise = r"""<script>
(async()=>{
  const button=document.querySelector('[data-schedule-stop]');
  button.closest('details').open=true;button.click();button.click();
  await new Promise(resolve=>setTimeout(resolve,100));
  const sent=writes[0],args=sent?.body;
  if(writes.length!==1||sent.action!=='stop'||sent.method!=='POST'||args.run_token!==scheduledRun||
    args.dispatch_id!=='scheduled'||args.conversation_id!=='chat'||!args.all_history||Object.keys(args).length!==4)
    throw Error(JSON.stringify(writes));
  document.body.dataset.result='passed';
})().catch(error=>document.body.dataset.result=String(error.stack));
</script>"""
        page = PANEL.read_text(encoding="utf-8").replace("<head>", "<head>"+setup, 1)
        self.assertEqual(exercise_panel(PANEL, page.replace("</body>",exercise+"</body>")), "passed")
