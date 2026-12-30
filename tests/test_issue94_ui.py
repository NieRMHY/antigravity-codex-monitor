from pathlib import Path
import unittest

import test_audit_panel as audit


@unittest.skipUnless(audit.chromium(), 'requires Chromium')
class ReceiptControls(unittest.TestCase):
    def test_receipt_scopes(self):
        prefix = audit.PAGE.split('async function run(){',1)[0].replace('  const name=data.params?.name;', r"""
  const name=data.params?.name, a=data.params?.arguments;
  if(name==='control_dsh_watch'){
    if(a.action==='inspect')return reply(data.id,{...pref,events:true,selected:true,items:[]});
    writes.push(a);
    if(a.action==='settings'){
      Object.assign(pref,a.data,{revision:pref.revision+1});
      if(a.data.policy)pref.choice=a.data.policy;
    }
    return reply(data.id,pref);
  }
  if(name==='save_global_defaults'){
    writes.push(a);
    Object.assign(state.global_defaults,{dsh_receipt:a.dsh_receipt,receipt_revision:a.receipt_revision+1});
    return reply(data.id,state);
  }
  if(name==='confirm_monitor_dispatch'){
    writes.push(a); state.pending_choice=null;
    return reply(data.id,{...state,focus_dispatch_id:a.dispatch_id});
  }
""")
        page = prefix + r"""
let writes=[],pref;
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  t.followup_mode='event';t.workspace_kind='worktree';t.cwd='/repo';
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const op=a=>'[data-operation="'+a+'"]', radio=v=>'[name=iw-policy][value='+v+']';
  const visible=el=>{
    if(!el||el.disabled)return false;
    const r=el.getBoundingClientRect();
    return r.width>0 && r.left>=0 && r.right<=frame.clientWidth+.5 &&
      el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2));
  };
  const hit=async s=>{
    await until(()=>q(s)&&!q(s).disabled&&q(s).getClientRects().length,'missing '+s+' '+frame.clientWidth);
    q(s).scrollIntoView({block:'nearest',behavior:'instant'});
    await until(()=>visible(q(s)),'blocked '+s+' '+frame.clientWidth);
    q(s).click();
  };
  for(const language of ['zh-CN','en']) for(const width of [320,360,480,481,780,781,1000,1001,1080]){
    frame.style.width=width+'px';frame.style.height='540px';
    pref={choice:'inherit',policy:'normal',global_policy:'normal',revision:0,next_policy:null};
    Object.assign(state,{language,dsh_model_policy:'inherit_only',workspace_mode:'worktree',
      dsh_inspection:{preferences:pref,alerts:[]},global_defaults:{
        default_executor:'ask',workspace_mode:'worktree',dsh_receipt:'normal',receipt_revision:5,
        codex:{policy:'inherit_only',speed:'inherit'},dsh:{policy:'inherit_only',allow_subagents:true}}});
    push();await wait(80);
    await until(()=>doc().documentElement.lang===language,'language '+language);
    for(const s of ['#model-settings-btn','#workspace-btn','#followup-help',
                    '[data-route-pick=codex]','[data-route-pick=dsh]'])
      check(visible(q(s)),'lost control '+s+' '+width+' '+language);
    const bell=q('#followup-help'), tip=q('#followup-tip');
    check(!q('#route-control #route-receipt')&&tip.hidden&&!visible(q('#route-receipt')),'duplicate receipt control');
    check(bell.querySelectorAll('svg').length===2&&[...bell.querySelectorAll('svg')].filter(el=>el.getClientRects().length).length===1,'one toolbar glyph');
    const header=q('.chat-header').offsetHeight;
    if(width<=780)check(header<100,'extra toolbar row '+width);
    await hit('#followup-help');
    check(visible(q('#route-receipt'))&&visible(q('#inspection-shortcut'))&&visible(q('#followup-current')),'merged menu '+width);
    check(q('#followup-detail').textContent.includes(language==='en'?'questions':'问题'),'method');
    check(tip.getBoundingClientRect().right<=width+.5&&tip.scrollWidth<=tip.clientWidth+1&&header===q('.chat-header').offsetHeight,'overflow '+width);
    await hit('#route-receipt');
    check(tip.hidden,'popover must close before opening settings');
    await until(()=>q(radio('inherit'))?.checked,'inherit');
    check(q(op('next-receipt')).getAttribute('aria-pressed')==='true','next scope');
    await hit(radio('silent'));await hit(op('settings'));
    await until(()=>pref.next_policy==='silent'&&bell.dataset.silent==='true','next saved');
    await hit(op('chat-receipt'));await hit(radio('normal'));await hit(op('settings'));
    await until(()=>pref.choice==='normal'&&q(op('settings'))?.disabled,'chat saved');
    check(writes.at(-1).conversation_id==='chat'&&writes.at(-1).revision===1,'chat revision');
    await hit('#iw-close');
    check(tip.hidden&&doc().activeElement===bell,'return focus without reopening the hint');
    await hit('#followup-help');
    check(q('#route-receipt small').textContent===(language==='en'?'Silent':'静默完成'),'silent status');
    await hit('#inspection-shortcut');
    await until(()=>q(op('chat-receipt'))?.getAttribute('aria-pressed')==='true','DSH controls opens chat settings');
    await hit('#iw-close');
    check(tip.hidden,'no tooltip over the panel after closing DSH controls');
    if(width<=780){await hit('#more-btn');await hit('[data-target=defaults-btn]')}
    else await hit('#defaults-btn');
    await hit('#defaults-tab-dsh');await hit('[data-default-receipt=silent]');await hit('#defaults-confirm');
    await until(()=>!q('#defaults-dialog').open,'defaults saved');
    check(writes.at(-1).dsh_receipt==='silent'&&writes.at(-1).receipt_revision===5,'global receipt revision');
    for(const ex of ['dsh','codex']){
      const timer=width===360;
      state.pending_choice={dispatch_id:'task-'+writes.length,prompt:'receipt test',followup_mode:timer?'timer':'event'};push();
      await until(()=>q('#first-choice').open,'pending');
      const picker=q('#pending-receipt-value');
      check(!picker.disabled&&!picker.value&&q('#pending-receipt-value-picker').getClientRects().length,'pending scope '+width);
      check(q('[data-pick=dsh]').disabled===timer && picker.options[2].disabled===timer,'timer silent');
      await hit('#pending-receipt-value-picker');
      check(q('#pending-receipt-value-picker-options [data-value=silent]').disabled===timer,'disabled row');
      await hit('#pending-receipt-value-picker-options [data-value=normal]');
      await hit('[data-pick='+ex+']');
      await until(()=>!state.pending_choice,'launch '+ex);
      check(writes.at(-1).dsh_receipt===(ex==='dsh'?'normal':undefined),'wrong executor');
      await wait(80);
    }
    if(width===360){
      await hit('#followup-help');
      q('#route-receipt').focus();
      check(!tip.hidden,'keyboard focus stays in popover');
      q('#route-receipt').dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
      check(tip.hidden&&doc().activeElement===bell,'escape returns to the bell');
      t.followup_mode='timer';push();
      await until(()=>q('#dispatch-followup').dataset.mode==='timer','timer');
      await hit('#followup-help');
      check(visible(q('#route-receipt'))&&q('#followup-detail').textContent.includes(language==='en'?'timer':'定时'),'timer plus receipts');
      delete t.followup_mode;push();
      await until(()=>tip.hidden&&!q('#dispatch-followup').dataset.mode,'changed task closes popover');
      await hit('#followup-help');
      check(!visible(q('#followup-summary'))&&visible(q('#route-receipt')),'receipts without a follow-up mode');
      state.route_executor='codex';push();
      await until(()=>tip.hidden&&!visible(bell),'clear stale DSH action');
      state.route_executor='dsh';t.followup_mode='event';
    }
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        for theme in ['light','dark']:
            with self.subTest(theme=theme):
                self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',
                    page.replace("theme:'light'", "theme:'"+theme+"'")), 'passed')

    def test_reply_picker_keeps_confirmation_before_continuing(self):
        prefix = audit.PAGE.split('async function run(){',1)[0].replace('  const name=data.params?.name;', r"""
  const name=data.params?.name, a=data.params?.arguments;
  if(name==='control_dsh_watch'||name==='continue_monitor_dispatch'){
    calls.push([name,a]);
    return reply(data.id,name==='control_dsh_watch'?{confirmed:true}:{...state,dispatch_receipt:{dispatch_id:a.dispatch_id}});
  }
""")
        page = prefix + r"""
const calls=[];
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  first.status=t.status='completed';t.can_continue=true;t.continue_revision='rev';
  frame.src='panel.html';
  await until(()=>q('.reply-compose .receipt-choice .field-picker'),'receipt');
  const form=q('.reply-compose');form.closest('details').open=true;
  const trigger=form.querySelector('.receipt-choice .field-picker');
  trigger.click();
  const menu=trigger.nextElementSibling;
  check(menu.offsetHeight&&parseFloat(frame.contentWindow.getComputedStyle(menu).borderRadius)===0,'sharp endfield receipt');
  menu.querySelector('[data-value=silent]').click();
  check(!calls.length&&form.querySelector('[data-receipt]').value==='silent','pick without sending');
  const input=form.querySelector('textarea');input.value='continue';
  input.dispatchEvent(new frame.contentWindow.Event('input',{bubbles:true}));
  form.querySelector('[type=submit]').click();
  await until(()=>calls.length===2,'continue');
  check(calls[0][0]==='control_dsh_watch'&&calls[0][1].action==='override'&&
    calls[0][1].data.receipt_policy==='silent'&&calls[1][0]==='continue_monitor_dispatch'&&
    calls[0][1].data.dispatch_id===calls[1][1].dispatch_id,'unchanged receipt confirmation');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html', page), 'passed')
