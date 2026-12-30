"""Exercise the panel-only approval flow against the actual built UI."""
from pathlib import Path
import unittest

from test_audit_panel import PAGE, chromium, exercise_panel


@unittest.skipUnless(chromium(),"requires Chromium")
class ApprovalUi(unittest.TestCase):
    def test_delegated_questions_are_distinct_from_human_answers(self):
        page=PAGE.split("async function run(){",1)[0]+r"""
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial');
  for(const language of ['zh-CN','en'])for(const width of [320,1080]){
    frame.style.width=width+'px';
    state.language=language;
    const qid='ordinary-'+language+width;
    t.pending_questions=[{question_id:qid,kind:'user_input',source:'dsh_question',revision:1,attempt_id:'try',
        reply_route:'dsh_bridge',answer_until:Date.now()+60000,
        questions:[{id:'q',question:'Color?',options:[{label:'Blue'}]}]}];
    state.history_version++;push();
    await until(()=>q('form[data-open="true"] .question-route')?.textContent.includes(
      language==='en'?'You can still reply':'仍可直接回复'),'pending '+qid);
    const form=q('form[data-open="true"]');
    check(!form.hasAttribute('data-native-approval'),'not an approval');
    form.querySelector('[data-choice]').click();
    check(!form.querySelector('[type=submit]').disabled,'personal answer available');
    t.pending_questions=[];
    t.question_replies=[{dispatch_id:t.dispatch_id,conversation_id:t.conversation_id,question_id:qid,
      attempt_id:'try',reply_id:qid,origin:'delegate',delivery_state:'delivered',
      answer_items:[{question:'Color?',values:['Blue']}]}];
    state.history_version++;push();
    await until(()=>[...doc().querySelectorAll('.question-reply')].some(el=>el.getAttribute('data-question')?.includes(qid)&&
      el.textContent.includes(language==='en'?'Answered by Antigravity':'反重力代答')&&el.textContent.includes('Blue')),
      'author and answer '+qid);
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page),'passed')

    def test_late_decision_and_delegation_do_not_rebind_to_new_chat(self):
        prefix=PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;",r"""
  const name=data.params?.name, args=data.params?.arguments;
  if(name==='approve_dsh_action'){
    decisions.push(args);
    if(args.conversation_id==='chat'){held=data.id;return}
    return reply(data.id,{reply_receipt:{...args,delivery_state:'accepted'}});
  }
  if(name==='control_dsh_approvals'){
    if(args.data.action==='inspect')return reply(data.id,view(args.conversation_id));
    actions.push(args);delayed=data.id;return;
  }
""")
        page=prefix+r"""
const decisions=[],actions=[];
let delayed;
const view=owner=>({sessions:['session-'+owner],grants:[],audit:[],
  pending:owner==='chat'?[{qid:'old',attempt:'original',sid:'session-chat',deadline:Date.now()+60000}]:[]});
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  frame.src='panel.html';await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const form='form[data-native-approval][data-open="true"]';
  const decision=owner=>{
    state.conversation_id=first.conversation_id=t.conversation_id=owner;
    t.pending_questions=[{question_id:'same',kind:'approval',source:'dsh_question',attempt_id:owner,
      reply_route:'dsh_bridge',revision:1,native:{policy:'ask',sandbox:'workspace-write',expires:Date.now()+300000},
      questions:[{id:'decision',question:'write '+owner,options:[{label:'allow'},{label:'deny'}]}]}];
    state.history_version++;push();
  };
  const open=async owner=>{
    q('#more-btn').click();q('#inspection-entry').click();q('[data-operation=approvals]').click();
    await until(()=>q('#approval-sid')?.textContent.includes('session-'+owner),'approval settings '+owner);
  };
  decision('chat');await until(()=>q(form),'first request');
  const old=q(form);
  old.querySelector('[data-choice="0"]').click();old.querySelector('[type=submit]').click();
  await until(()=>held!=null,'pending native decision');
  await open('chat');
  const take=q('[data-approval=take]');take.click();await until(()=>delayed!=null,'pending takeover');
  decision('other');
  await until(()=>!q('#inspection-dialog').open&&q(form)?.textContent.includes('write other'),'switched');
  await open('other');
  reply(delayed,view('chat'));reply(held,{reply_receipt:{...decisions[0],delivery_state:'accepted'}});
  await wait(100);
  check(q('#approval-sid').textContent.includes('session-other')&&!q('[data-approval=take]'),'old view returned');
  take.click();q('#iw-close').click();await wait(60);
  check(actions.length===1&&actions[0].conversation_id==='chat'&&decisions.length===1,'old action repeated');
  check(q(form+' [type=submit]').disabled,'old decision selected');
  q(form+' [data-choice="1"]').click();q(form+' [type=submit]').click();
  await until(()=>decisions.length===2,'new decision');
  check(decisions[1].conversation_id==='other'&&decisions[1].attempt_id==='other'&&
      decisions[1].answers.decision.answers[0]==='deny','new decision bound to old request');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page),'passed')

    def test_human_approval_card_with_countdown(self):
        prefix = PAGE.split("async function run(){",1)[0].replace('  const name=data.params?.name;',r"""
  const name=data.params?.name;
  if(name==='approve_dsh_action'){
    const a=data.params.arguments;
    writes.push(a);
    t.pending_questions=[];
    return reply(data.id,{reply_receipt:{...a,delivery_state:'accepted'}});
  }
""")
        page=prefix+r"""
const writes=[];
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const choices=['允许本次操作','拒绝本次操作','取消本次操作'];
  for(let index=0;index<3;index++){
    const id='q'+index;
    state.language=index===1?'en':'zh-CN';
    frame.style.width=(index===1?1080:320)+'px';
    t.pending_questions=[{question_id:id,kind:'approval',source:'dsh_question',
      reply_route:'dsh_bridge',attempt_id:'try',revision:index+1,native:{
      policy:'ask',sandbox:'workspace-write',expires:Date.now()+300000},
      questions:[{id:'decision',header:'DSH 原生审批',question:'write <b>request</b>',
        options:choices.map(label=>({label}))}]}];
    push();
    const selector='form[data-native-approval][data-open="true"]';
    await until(()=>q(selector+' [data-countdown] span')?.textContent,'time left '+id);
    const form=q(selector),submit=form.querySelector('button[type=submit]');
    check(!form.querySelector('legend b')&&submit.disabled,'no automatic approval');
    const button=form.querySelector('[data-choice="'+index+'"]');
    button.scrollIntoView({block:'center',behavior:'instant'});
    const r=button.getBoundingClientRect();
    check(r.width>0&&r.left>=0&&r.right<=frame.clientWidth+.5,'choice visible');
    button.click();submit.click();submit.click();
    await until(()=>writes.length===index+1,'single submission '+id);
    const args=writes[index];
    check(args.attempt_id==='try'&&args.question_id===id&&args.expected_question_revision===index+1&&
      args.answers.decision.answers[0]===choices[index],'current attempt and decision');
    push();await wait(100);
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page), "passed")

    def test_delegate_take_over_revoke(self):
        self.maxDiff=None
        prefix = PAGE.split("async function run(){",1)[0].replace('  const name=data.params?.name;',r"""
  const name=data.params?.name;
  if(name==='control_dsh_approvals'){
    const a=data.params.arguments.data;
    writes.push(a);
    if(a.action==='grant') grants=[{id:'g1',revision:1,sid:a.sid,status:'active',scope:'session',operations:a.operations,extensions:a.extensions,
        expires:Date.now()+60000,directory:'/reports/'+'long-folder-'.repeat(60),remaining:3,max_bytes:a.max_bytes}];
    if(a.action==='edit') grants=[{...grants[0],revision:2,id:'g2',remaining:-1,max_bytes:-1,
        operations:a.operations,ceiling:a.ceiling}];
    if(a.action==='revoke')grants=[];
    if(a.action==='take')pending=[];
    return reply(data.id,{sessions:['session-x'],grants,pending,audit:[{stamp:Date.now(),event:'file',
              detail:'<b>not markup</b>',grant_id:'g1',qid:'q'}]});
  }
""")
        page = prefix+r"""
let writes=[],pending=[],grants=[];
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const button=s=>'[data-approval="'+s+'"]';
  const hit=async s=>{
    await until(()=>q(s)&&!q(s).disabled&&!q(s).closest('[inert]')&&q(s).getClientRects().length,'missing '+s);
    const el=q(s);
    el.scrollIntoView({block:'center',behavior:'instant'});
    const r=el.getBoundingClientRect();
    check(r.width>0&&r.left>=0&&r.right<=frame.clientWidth+.5&&el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),
          'blocked '+s+' '+frame.clientWidth+' '+JSON.stringify(r));
    el.click();
  };
  for(const language of ['zh-CN','en'])for(const width of [320,330,331,360,480,481,780,781,1080]){
    frame.style.width=width+'px';frame.style.height=width===320?'365px':'590px';
    state.language=language; push(); await wait(90);
    await until(()=>doc().documentElement.lang===language&&q('#inspection-entry span')?.textContent===(language==='en'?'DSH controls':'DSH 管理'),'language');
    pending=[{qid:'q',attempt:'try',sid:'session-x',deadline:Date.now()+60000,action:'report'},
      {qid:'ordinary',attempt:'try',sid:'session-x',ordinary:true,queued:true,deadline:Date.now()+3600000,action:''}];
    await hit('#more-btn');
    check(!q('#approval-entry') && q('#more-menu button:first-child').id==='menu-check-update','menu structure');
    await hit('#inspection-entry');
    const tabs=[...doc().querySelectorAll('#inspection-dialog nav button')];
    check(tabs.length===4&&tabs.every(b=>b.clientWidth>=b.scrollWidth-1),'tabs '+width+' '+language);
    await hit('[data-operation=approvals]');
    await wait(80);check(q('#approval-form'),'opening '+language+' '+width+' '+writes.length+' '+q('#inspection-dialog').outerHTML.slice(0,350));
    check(q(button('grant')).disabled,'opt in required');
    check(q('#inspection-dialog').textContent.includes(language==='en'?'Queued. Grant expires':'等待送达，授权到期时间'),'busy chat');
    await hit(button('take'));
    await until(()=>!q(button('take')),'take over');
    check(writes.at(-1).qid==='q'&&writes.at(-1).attempt==='try','identity');
    await wait(50);check(q('#inspection-dialog').open&&q('#approval-operation')?.getClientRects().length,'closed '+language+' '+width+' '+q('#inspection-dialog').outerHTML.slice(0,330));
    await hit('#approval-scope-picker');
    await hit('#approval-scope-picker-options [data-value=chat]');
    check(q('#approval-session-label').hidden,'chat scope');
    await hit('#approval-scope-picker');
    await hit('#approval-scope-picker-options [data-value=session]');
    await hit('#approval-sid-picker');
    await hit('#approval-sid-picker-options [data-value=session-x]');
    check(!q('#approval-answer_question').checked,'ordinary answers off by default');
    await hit('#approval-answer_question');
    check(q('#approval-answers').textContent.includes(language==='en'?'60 seconds after delivery':'送达后 60 秒'),'delivery window');
    check(!q('#approval-answers').hidden && q('#approval-types').hidden && q('#approval-size').disabled &&
      !q('#approval-ceiling-picker').getClientRects().length,'answer scope without file settings');
    check(q(button('grant')).textContent===(language==='en'?'Confirm answer delegation':'确认代答授权'),'no folder');
    await hit(button('grant'));
    await until(()=>q(button('revoke')),'answer-only grant created');
    check(writes.at(-1).operations.join()==='answer_question','answer only');
    await hit(button('revoke'));
    await until(()=>!q(button('revoke')),'answer delegation revoked');
    await hit('#approval-sid-picker');
    await hit('#approval-sid-picker-options [data-value=session-x]');
    await hit('#approval-operation');
    check(q('#approval-types').hidden,'legacy report grant is isolated');
    await hit('#approval-create');await hit('#approval-edit');await hit('#approval-replace');
    check(!q('#approval-types').hidden,'native file controls');
    q('#approval-extensions').value='.csv, .TXT';
    q('#approval-count').value='3';
    await hit(button('grant'));
    await until(()=>q(button('revoke')),'created');
    check(writes.at(-1).sid==='session-x'&&writes.at(-1).count===3,'scope');
    check(writes.at(-1).operations.join()==='create_text_report,create,edit,replace'&&
      writes.at(-1).extensions.join()==='.csv,.txt','file limits');
    check(q('#approval-content').scrollWidth<=q('#approval-content').clientWidth+1,'overflow '+width);
    await hit(button('edit'));
    check(q('#approval-sid').disabled&&q('#approval-scope').disabled&&q('#approval-create').checked,'edit scope');
    await hit('#approval-unlimited-count');await hit('#approval-unlimited-size');
    await hit('#approval-answer_question');
    await hit('#approval-delete');
    check(!q('#approval-deletion').hidden&&q('#approval-size').disabled&&q('#approval-count').disabled,'file permissions');
    await hit('#approval-ceiling-picker');
    await hit('#approval-ceiling-picker-options [data-value=danger-full-access]');
    check(!q('#approval-full').hidden,'full access disclosure');
    const hours=q('#approval-hours');
    hours.value='';hours.dispatchEvent(new Event('input',{bubbles:true}));
    check(q(button('grant')).disabled,'expiry required');
    await hit('[data-approval=duration][data-index="48"]');
    check(hours.value==='48','duration');
    await hit(button('grant'));
    await until(()=>writes.at(-1).action==='edit'&&!q('#approval-scope').disabled,'edit complete');
    const edited=writes.at(-1);
    check(edited.id==='g1'&&edited.revision===1&&edited.ceiling==='danger-full-access'&&edited.count==='unlimited'&&
      edited.max_bytes==='unlimited'&&edited.hours===48&&edited.operations.includes('delete')&&edited.operations.includes('answer_question'),'revision and limits');
    check(q('#approval-content').scrollWidth<=q('#approval-content').clientWidth+1,'edit overflow '+width);
    await hit(button('filter'));await until(()=>writes.at(-1).filter_grant==='g2','filter');
    check(!q('#approval-content details b'),'escaped');
    await hit(button('revoke'));
    await until(()=>!q(button('revoke')),'revoked');
    check(writes.at(-1).id==='g2'&&writes.at(-1).revision===2,'revision');
    await hit('#iw-close');await wait(35);
    check(!q('#inspection-dialog').open,'dialog closed');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        for theme in ("light","dark"):
            with self.subTest(theme=theme):
                self.assertEqual(exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',
                    page.replace("theme:'light'","theme:'"+theme+"'")), "passed")
