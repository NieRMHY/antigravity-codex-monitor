"""Checks for a Chinese first run, live English switching and the release ZIP's language contract."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_audit_panel import exercise_panel
from test_multitask_ui import chromium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
import followup_hook
import monitor_language as locale
import updates


class LanguageTests(unittest.TestCase):
    def test_global_preference_and_installer_override(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, CODEX_HOME=directory, LANG="en_US.UTF-8"):
            self.assertEqual(locale.preferred_language(), "zh-CN")
            locale.save_language("en")
            with locale.use_language("zh-CN"):
                self.assertEqual(locale.localize("无效的更新版本"), "无效的更新版本")
            self.assertEqual(locale.localize("无效的更新版本"), "Invalid update version")
            with self.assertRaises(ValueError):
                locale.save_language("auto")
            self.assertEqual(locale.preferred_language(), "en")
            receipt = followup_hook.terminal_notice("task", {"status": "completed", "executor": "dsh"}, Path("receipt.json"))
            self.assertIn("Monitor receipt for dispatch task: completed.", receipt["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_bilingual_release_body(self):
        notes = "## 简体中文\n- 中文摘要\n\n## English\n- English summary"
        self.assertEqual(updates.localized_highlights(notes), {"zh-CN": ["中文摘要"], "en": ["English summary"]})
        self.assertEqual(updates.localized_highlights("- 旧版中文摘要")["en"], [])
        self.assertEqual(updates.localized_highlights("- 中文摘要\n## English\n- English summary"),
                         {"zh-CN": ["中文摘要"], "en": ["English summary"]})

    @unittest.skipUnless(chromium(), "requires Chromium")
    def test_live_switch_and_reopen(self):
        self.assertEqual(exercise_panel(ROOT / "plugin/ui/app.html", PAGE), "passed")

    @unittest.skipUnless(chromium(), "requires Chromium")
    def test_global_history_scope_and_live_build_status(self):
        setup = PAGE.split("async function start(){", 1)[0].replace(
            "if(name==='get_codex_state')return reply({...state,language:saved});", """
            if(name==='get_codex_state'){
              polls.push(args);
              if(heartbeat && stale==='manifest')return reply({changed:false,fingerprint:'same',
                runtime:{installed_version:'',reload_required:true,runtime_error:'manifest'}});
              if(heartbeat && stale==='files')return reply({changed:false,fingerprint:'same',
                runtime:{installed_version:'2.4.0',reload_required:true,runtime_error:'files'}});
              if(heartbeat) return reply({changed:false,fingerprint:'same',runtime:{installed_version:'2.4.0',reload_required:stale}});
              return reply({...state,sessions:args.all_history||args.conversation_id==='chat'?state.sessions:[],language:saved});
            }""")
        self.assertEqual(exercise_panel(ROOT/"plugin/ui/app.html", setup + HISTORY_RELOAD), "passed")

    @unittest.skipUnless(chromium(), "requires Chromium")
    def test_global_poll_resumes_after_filter_and_preserves_host_and_manual_choices(self):
        setup = PAGE.split("async function start(){", 1)[0].replace(
            "if(name==='get_codex_state')return reply({...state,language:saved});", """
            if(name==='get_codex_state'){
              polls.push(args);
              const pending=offered && args.all_history && !args.conversation_id;
              return reply({...state,language:saved,supports_overview_owner:true,
                conversation_id:pending?'other':'chat',
                pending_choice:pending?{prompt:'task B',dispatch_id:'other-id',mode:'read-only',cwd:''}:null});
            }
            if(name==='confirm_monitor_dispatch'){
              confirms.push(args);offered=false;
              return reply({...state,language:saved,conversation_id:'other',focus_dispatch_id:'other-id'});
            }""")
        self.assertEqual(exercise_panel(ROOT/"plugin/ui/app.html", setup + HISTORY_CHOICES), "passed")

    @unittest.skipUnless(chromium(), "requires Chromium")
    def test_reconnect_after_update_without_replaying_install(self):
        setup = PAGE.split("async function start(){", 1)[0].replace(
            "  if(name==='check_monitor_update')return reply(", """
  if(name==='install_monitor_update'){
    calls++;
    return post({id:data.id,error:{code:-32603,message:'failed to call MCP tool install_monitor_update: EOF'}});
  }
  if(name==='check_monitor_update' && calls){
    checks++;
    if(!recover || checks===1)return post({id:data.id,error:{code:-32603,message:'connection closed'}});
    return reply({installed_version:'2.5.0',reload_required:true});
  }
  if(name==='check_monitor_update')return reply(""")
        self.assertEqual(exercise_panel(ROOT/"plugin/ui/app.html", setup + INTERRUPTED), "passed")


HISTORY_CHOICES = r'''
let polls=[],confirms=[],offered=false;
async function start(){
  for(const size of [360,1000])for(const lang of ['zh-CN','en']){
    saved=lang;polls=[];confirms=[];offered=false;
    frame.style.width=size+'px';
    frame.src='panel.html?scope='+size+lang;
    await until(()=>polls.length && doc().documentElement.lang===lang,'initial '+size+lang);
    const scope=()=>q(size===360?'#compact-scope':'#side-scope');
    const picker=()=>{if(size===360&&!q('#task-picker').open)q('#task-trigger').click();};
    const switchTo=async value=>{
      polls=[];picker();scope().click();
      const item=q('#'+scope().id+'-options [data-value='+value+']');
      const rect=item.getBoundingClientRect();
      check(rect.width>0&&rect.left>=0&&rect.right<=size+1&&rect.bottom<=700,'scope bounds '+size);
      check(item.contains(doc().elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2)),'scope covered');
      item.click();
      await until(()=>polls.some(p=>p.all_history===(value==='all')),'scope request '+value);
      await wait(60);
      return polls.at(-1);
    };
    const overview=()=>post({method:'ui/notifications/tool-result',params:{content:[],
      structuredContent:{...state,language:lang,supports_overview_owner:true,conversation_id:''}}});
    overview();
    await until(()=>scope().value==='all' && q('.task-option[data-sid=native]'),'global overview');
    check((await switchTo('current')).conversation_id==='chat','missing automatic owner');
    const global=await switchTo('all');
    check(!global.conversation_id&&!global.overview_owner,'temporary filter leaked into all history');
    picker();polls=[];
    q(size===360?'.task-option[data-sid=native]':'.side-item[data-sid=native]').click();
    await until(()=>polls.some(p=>p.overview_owner==='chat'&&!p.conversation_id),'manual history preference');
    check((await switchTo('current')).conversation_id==='chat','manual owner');
    offered=true;
    const restored=await switchTo('all');
    check(!restored.conversation_id&&restored.overview_owner==='chat','manual pin hid global notification');
    await until(()=>q('#first-choice').open && q('#choice-summary').textContent==='task B','missing choice');
    q('#first-choice [data-pick=dsh]').click();
    await until(()=>confirms.length===1 && !q('#first-choice').open,'choice delivery');
    check(confirms[0].conversation_id==='other'&&confirms[0].dispatch_id==='other-id','wrong owner');
    push();
    await until(()=>scope().value==='current','bound host');
    offered=true;
    const bound=await switchTo('all');
    check(bound.conversation_id==='chat'&&!bound.overview_owner&&!q('#first-choice').open,'host binding lost');
  }
  document.body.dataset.result='passed';
}
start().catch(e=>{document.body.dataset.result=e.message;});
</script>'''


HISTORY_RELOAD = r'''
let polls=[], heartbeat=false, stale=false;
async function start(){
  for(const size of [360,1000])for(const lang of ['zh-CN','en']){
    saved=lang;heartbeat=false;polls=[];
    frame.style.width=size+'px';
    frame.src='panel.html?history='+size+lang;
    await until(()=>polls.length && doc().documentElement.lang===lang,'initial poll '+size+lang);
    const overview=(owner)=>post({method:'ui/notifications/tool-result',params:{content:[],
      structuredContent:{...state,language:lang,conversation_id:'',sessions:state.sessions.map(s=>({...s,conversation_id:owner}))}}});
    const scope=()=>q(size===360?'#compact-scope':'#side-scope');
    const open=()=>{
      if(size===360&&!q('#task-picker').open)q('#task-trigger').click();
      scope().click();
      const item=q('#'+scope().id+'-options [data-value=current]');
      const rect=item.getBoundingClientRect();
      check(rect.width>0&&rect.left>=0&&rect.right<=size+1&&rect.bottom<=700,'picker off screen '+size);
      check(item.contains(doc().elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2)),'option covered');
      item.click();
    };
    overview('chat');
    await until(()=>scope().value==='all' && q('.task-option[data-sid=native]'),'auto selected '+lang);
    polls=[];open();
    await until(()=>polls.some(a=>!a.all_history && a.conversation_id==='chat'),'missing selected owner '+size+lang);
    check(scope().textContent===(lang==='en'?'This chat':'当前对话'),'scope translation');
    await wait(60);
    check(q('.task-option[data-sid=native]'),'lost chat history');
    overview('');
    await until(()=>scope().value==='all','standalone');
    open();
    check(scope().value==='all' && q('#release-toast').textContent,'standalone unexpectedly entered chat');
    if(q('#task-picker').open)q('#task-trigger').click();
    heartbeat=true;stale=true;
    q('#refresh-btn').click();
    await until(()=>!q('#release-update').hidden,'same version reload not reported');
    check(q('#release-message').textContent.includes('2.4.0'),'missing current version');
    for(const reason of ['manifest','files']){
      stale=reason;q('#refresh-btn').click();
      const wording = reason==='manifest'?'plugin.json':lang==='en'?'installation folder':'安装目录';
      const warning=q('#release-message');
      await until(()=>warning.textContent.includes(wording),'missing '+reason+' at '+size+lang);
      const box=warning.getBoundingClientRect();
      check(warning.textContent.includes(lang==='en'?'paused':'暂停') && !q('#release-update').hidden
        && box.width>0 && box.left>=0 && box.right<=size+1 && box.top>=0 && box.bottom<=700
        && warning.scrollWidth<=warning.clientWidth+1 && warning.scrollHeight<=warning.clientHeight+1,
        'clipped warning '+reason+size+lang);
    }
    stale=true;q('#refresh-btn').click();
    await until(()=>q('#release-message').textContent.includes('2.4.0'),'did not return to reload warning');
    stale=false;q('#refresh-btn').click();
    await until(()=>q('#release-update').hidden,'reload warning not cleared');
  }
  document.body.dataset.result='passed';
}
start().catch(e=>{document.body.dataset.result=e.message;});
</script>'''


INTERRUPTED = r'''
let calls, checks, recover;
async function start(){
  for(const size of [360,1000])for(const lang of ['zh-CN','en']){
    calls=checks=0;recover=false;saved=lang;offer=true;
    frame.style.width=size+'px';
    frame.src='panel.html?case='+size+lang;
    await until(()=>q('#release-dialog')?.open,'update dialog '+size+lang);
    await until(()=>doc().documentElement.lang===lang,'language');
    for(const success of [false,true]){
      recover=success;calls=checks=0;
      if(success)q('#release-action').click();
      await until(()=>q('#release-dialog').open,'manual retry');
      const install=q('#release-install'), r=install.getBoundingClientRect();
      check(r.width>0 && r.left>=0 && r.right<=size+1,'install clipped');
      install.click();
      const expected=success?'2.5.0':lang==='en'?'Reload Monitor':'重载 Monitor';
      await until(()=>q('#release-message').textContent.includes(expected),'feedback '+size+lang+success);
      const msg=q('#release-message');
      check(!msg.textContent.includes('EOF') && msg.scrollWidth<=msg.clientWidth+1,'raw or clipped message');
      check(calls===1 && checks===(success?2:3),'duplicate install or poll count '+calls+'/'+checks);
      check(q('#release-action').hidden===success,'retry visibility');
    }
    frame.src='about:blank';
    await until(()=>!q('#release-dialog'),'reset');
  }
  document.body.dataset.result='passed';
}
start().catch(e=>{document.body.dataset.result=e.message;});
</script>'''


PAGE = r'''<!doctype html><meta charset="utf-8"><body data-result="loading">
<iframe style="width:360px;height:700px;border:0"></iframe><script>
const frame = document.querySelector('iframe');
const doc = () => frame.contentDocument, q = selector => doc().querySelector(selector);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(fn, label) {
  for(let i=0;i<220;i++){ if(fn()) return; await wait(20); } throw Error(label);
}
const check = (ok, label) => { if (!ok) throw Error(label); };
const raw = '查看日志';
const turn = {turn_id:'round',dispatch_id:'running-task',conversation_id:'chat',executor:'codex',
  followup_mode:'event',status:'running',worker_running:true,started_ms:Date.now(),started_fmt:'10:00',
  prompt:raw,final_message:'',files:[],events:[{kind:'command',cmd:'echo '+raw,output:raw,exit_code:0,ts:'10:00'}]};
const state = {history_version:3,conversation_id:'chat',route_executor:'codex',codex_model_policy:'allow_override',
  executors:{codex:{available:true},dsh:{available:true}},sessions:[{session_id:'native',conversation_id:'chat',
  dispatch_ids:['running-task'],executor:'codex',status:'running',project:'项目',turns:[turn]}]};
let saved='zh-CN', writes=[], offer=false;
const post = data => frame.contentWindow.postMessage({jsonrpc:'2.0',...data}, location.origin);
const push = () => post({method:'ui/notifications/tool-result',params:{content:[],structuredContent:state}});
window.addEventListener('message',({source,data})=>{
  if(source!==frame.contentWindow || data.id==null)return;
  if(data.method==='ui/initialize')return post({id:data.id,result:{protocolVersion:data.params.protocolVersion,
    hostInfo:{name:'language-test',version:'1'},hostContext:{locale:'en-US'},hostCapabilities:{serverTools:{}}}});
  const name=data.params?.name, args=data.params?.arguments;
  const reply=result=>post({id:data.id,result:{content:[],structuredContent:result}});
  if(name==='get_codex_state')return reply({...state,language:saved});
  if(name==='set_monitor_language'){writes.push(name);saved=args.language;return reply({language:saved});}
  if(name==='check_monitor_update')return reply({installed_version:'2.4.0',...(offer?{available_version:'2.5.0',
    localized_highlights:{'zh-CN':['中文摘要'],en:['English summary']}}:{})});
  if(name==='list_codex_models')return reply({models:[]});
  if(name)writes.push(name);
});
async function change(lang){
  if(q('#language-btn').getBoundingClientRect().width)q('#language-btn').click();
  else {q('#more-btn').click();q('[data-target=language-btn]').click();}
  check(q('#language-dialog').open,'language menu did not open');
  const english=doc().documentElement.lang==='en';
  check(q('#language-title').textContent===(english?'Language':'语言'),'language heading');
  check(q('.language-close').getAttribute('aria-label')===(english?'Close':'关闭'),'close button label');
  check(q('.language-options [aria-pressed=true]').dataset.language===doc().documentElement.lang,'selected language');
  const dialog=q('#language-dialog');
  check(dialog.scrollWidth<=dialog.clientWidth&&dialog.getBoundingClientRect().right<=frame.clientWidth,'language picker overflow');
  q('[data-language="'+lang+'"]').click();
  await until(()=>doc().documentElement.lang===lang&&!q('#language-dialog').open,'language switch');
}
function checkFollowup(method){
  const bar=q('#dispatch-followup'), button=q('#followup-help'), tip=q('#followup-tip');
  check(q('#followup-current').textContent===method&&tip.hidden,'follow-up header');
  check(q('.followup-method')?.textContent===method,'per-round method');
  const icons=[...button.querySelectorAll('svg')].filter(svg=>svg.getBoundingClientRect().width);
  const timer=method==='定时跟进'||method==='Timer follow-up';
  check(bar.parentElement.matches('.header-controls')&&icons.length===1&&icons[0].getBoundingClientRect().width===16&&
    icons[0]===(timer?button.lastElementChild:button.firstElementChild)&&button.getBoundingClientRect().width>=24,'inline icon and hit target');
  check(!q('#followup-current').getClientRects().length&&button.getAttribute('aria-labelledby')==='followup-current','visible method row');
  const height=bar.getBoundingClientRect().height;
  button.dispatchEvent(new frame.contentWindow.PointerEvent('pointerenter',{pointerType:'mouse'}));
  const rect=tip.getBoundingClientRect();
  check(!tip.hidden&&rect.width>0&&rect.width<=235&&rect.left>=0&&rect.right<=frame.clientWidth&&bar.getBoundingClientRect().height===height,'hover follow-up layout');
  check(q('#followup-detail').textContent.includes(timer?(doc().documentElement.lang==='en'?'timer':'定时'):
    (doc().documentElement.lang==='en'?'questions':'问题')),'wrong follow-up explanation');
  const header=bar.closest('.chat-header').getBoundingClientRect(), icon=button.getBoundingClientRect();
  check(icon.left>=header.left&&icon.right<=Math.min(header.right,frame.clientWidth)&&icon.bottom<=header.bottom,'icon outside toolbar');
  check(button.contains(doc().elementFromPoint(icon.left+icon.width/2,icon.top+icon.height/2)),'another toolbar control covers icon');
  const text=q('#followup-current'), box=text.getBoundingClientRect();
  check(text.contains(doc().elementFromPoint(box.left+box.width/2,box.top+box.height/2)),'another toolbar control covers method');
  check(tip.matches(':popover-open'),'hint must use the browser top layer');
  for(const y of [rect.top+4,rect.top+rect.height/2,rect.bottom-4]){
    check(tip.contains(doc().elementFromPoint(rect.left+rect.width/2,y)),'another panel row covers the hint');
  }
  bar.dispatchEvent(new frame.contentWindow.PointerEvent('pointerleave',{pointerType:'mouse'}));
  check(tip.hidden,'hide on pointer exit');
  button.focus();check(!tip.hidden,'focus opens tip');
  button.dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  check(tip.hidden,'escape closes tip');
  button.click();check(!tip.hidden,'tap opens tip');
  button.click();check(tip.hidden,'tap closes tip');button.blur();
}
async function start(){
  frame.src='panel.html';
  await until(()=>q('textarea[data-editor]'),'running task');
  check(doc().documentElement.lang==='zh-CN'&&q('#choice-title').textContent==='这次任务派给谁？','English host changed first-use default');
  checkFollowup('事件通知');
  const draft=q('textarea[data-editor]');draft.value='中文草稿 · draft';
  draft.dispatchEvent(new frame.contentWindow.Event('input',{bubbles:true}));
  await change('en');
  checkFollowup('Event notification');
  check(q('textarea[data-editor]').value==='中文草稿 · draft','draft lost');
  check(q('#choice-title').textContent==='Who should run this task?'&&q('#chat-feed').textContent.includes(raw),'prompt or labels changed incorrectly');
  check(q('[data-pick=dsh]').getAttribute('aria-label')==='Send to DSH','accessible label');
  check(writes.join()==='set_monitor_language','changing language triggered a task action');
  state.pending_choice={dispatch_id:'next',prompt:raw,followup_mode:'timer'};push();
  await until(()=>q('#first-choice').open,'picker');
  for(const b of q('#first-choice').querySelectorAll('button:not([hidden])')){
    const rect=b.getBoundingClientRect();if(rect.width)check(rect.left>=0&&rect.right<=361,'clipped first-dispatch action');
  }
  check(q('#choice-followup').textContent==='Follow-up: Timer follow-up','pending dispatch mode');
  check(q('#choice-summary').textContent===raw,'prompt translated');
  q('#first-choice [data-open-language]').click();q('[data-language="en"]').click();
  delete state.pending_choice;push();
  await until(()=>!q('#first-choice').open,'close picker');
  offer=true;q('#more-btn').click();q('#menu-check-update').click();
  await until(()=>q('#release-dialog').open,'release dialog');
  check(q('#release-notes').textContent==='English summary','wrong release notes');
  q('#release-later').click();
  const reloaded=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
  frame.contentWindow.location.reload();
  await reloaded;
  await until(()=>q('textarea[data-editor]')&&doc().documentElement.lang==='en','persist after reload');
  await change('zh-CN');
  check(q('#choice-title').textContent==='这次任务派给谁？','switch back');
  frame.style.width='1000px';
  // Endfield slim 2-row header keeps language switch inside #more-menu on wide panes too
  await until(()=>q('#more-btn').getBoundingClientRect().width>0,'wide language entry');
  turn.followup_mode='timer';push();
  await until(()=>q('#followup-current').textContent==='定时跟进','update after changing method');
  checkFollowup('定时跟进');
  await change('en');
  checkFollowup('Timer follow-up');
  const sizes=[320,344,345,346,359,360,361,390,391,480,600,779,780,781,900,1019,1020,1021,1280,1350,1351,1440];
  for(const width of sizes){
    frame.style.width=width+'px';await wait(24);checkFollowup('Timer follow-up');
  }
  await change('zh-CN');
  turn.followup_mode='event';push();
  await until(()=>q('#followup-current').textContent==='事件通知','event mode in toolbar');
  for(const width of [...sizes].reverse()){
    frame.style.width=width+'px';await wait(24);checkFollowup('事件通知');
  }
  delete turn.followup_mode;push();
  await until(()=>!q('#dispatch-followup').getClientRects().length,'hide follow-up with no method');
  post({method:'ui/notifications/tool-input',params:{arguments:{conversation_id:'other',monitor_upgrade_followup:{'running-task':'event'}}}});
  push();await wait(30);
  check(!q('#dispatch-followup').getClientRects().length,'upgrade method leaked across chats');
  post({method:'ui/notifications/tool-input',params:{arguments:{conversation_id:'chat',monitor_upgrade_followup:{'running-task':'event'}}}});
  push();await until(()=>q('#followup-current').textContent==='事件通知','event mode from retained MCP');
  turn.followup_mode='timer';push();
  await until(()=>q('#followup-current').textContent==='定时跟进','current server decision takes precedence');
  document.body.dataset.result='passed';
}
start().catch(e=>{document.body.dataset.result=e.message;});
</script>'''

