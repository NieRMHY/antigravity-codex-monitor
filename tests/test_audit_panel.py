"""Exercise the shipped iframe at narrow widths and during interleaved host events."""
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

from test_multitask_ui import chromium, QuietHandler, ResultParser


def exercise_panel(panel, page=None):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        shutil.copyfile(panel, root/"panel.html")
        (root/"index.html").write_text(PAGE if page is None else page, encoding="utf-8")
        with ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=directory)) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = subprocess.run([chromium(), "--headless", "--disable-gpu", "--disable-background-networking",
                    "--no-first-run", "--no-proxy-server", "--no-sandbox", "--user-data-dir=" + str(root/"profile"),
                    "--virtual-time-budget=40000", "--dump-dom", f"http://127.0.0.1:{server.server_port}/index.html"],
                    capture_output=True, encoding="utf-8", errors="replace", timeout=65, check=True)
            finally:
                server.shutdown()
                thread.join()
        parser = ResultParser()
        parser.feed(result.stdout)
        return parser.result


@unittest.skipUnless(chromium(), "requires Chromium")
class BrowserAudit(unittest.TestCase):
    def test_cli_version_does_not_restart_idle_polls_or_check_for_updates_each_poll(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        prefix = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='check_monitor_update'){
    checks++;
    return reply(data.id,{installed_version:'2.7.2',cli:{current:'0.177.3',terminal:'0.177.3',latest:'0.177.3'}});
  }
  if(name==='list_codex_models') catalogs++;
""")
        self.assertEqual(exercise_panel(panel, prefix + POLLING), "passed")

    def test_export_destination_and_result_actions(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        prefix = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='export_monitor_logs'){
    const a=data.params.arguments;
    requests.push(a);
    const fail=()=>post({id:data.id,result:{isError:true,content:[],structuredContent:{error:'Try again'}}});
    if(a.action==='pick_folder'){
      if(pick==='wait'){held=data.id;return;}
      if(pick==='error')return fail();
      return reply(data.id,pick==='cancel'?{cancelled:true}:{path:folder,folder_token:'chosen'});
    }
    if(a.action==='open_folder')return failOpen?fail():reply(data.id,{opened:true});
    if(failSave)return fail();
    return reply(data.id,{path:folder+'/report.zip',count:2,missing:['one'],folder_token:'saved'});
  }
""")
        page = prefix + r"""
const folder='D:/导出 & Test/'+('very-long-name-'.repeat(6))+'/末尾';
let pick,failOpen,requests=[],copied;
async function run(){
  frame.src='panel.html';await until(()=>q('#chat-feed .round-pair'),'initial');
  Object.defineProperty(frame.contentWindow.navigator,'clipboard',{value:{writeText:async s=>{copied=s}}});
  const hit=sel=>{
    const el=q(sel);el.scrollIntoView({block:'nearest'});
    const r=el.getBoundingClientRect();
    check(!el.disabled&&r.width&&el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),
        'blocked '+frame.clientWidth+' '+sel);
    el.click();
  };
  const open=()=>{hit('#more-btn');hit('#menu-export-all')};
  const browse=async mode=>{
    pick=mode;hit('.pick-folder');
    check(q('#tools-body .primary').disabled&&q('#include-native').disabled,'pending picker');
    await until(()=>!q('.pick-folder').disabled,'picker complete');
  };
  const fits=()=>{for(const s of ['#dispatch-tools','#tools-body','#tools-message','.pv-export-footer','.export-actions','.tools-path','#export-path']){
    const el=q(s);if(el&&el.clientWidth)check(el.scrollWidth<=el.clientWidth+1,'clipped '+s+' '+frame.clientWidth);
  }};
  for(const language of ['zh-CN','en'])for(const width of [320,360,361,480,481,780,781,1080]){
    frame.style.width=width+'px';frame.style.height=width===320?'410px':'660px';
    state.language=language;push();
    await until(()=>doc().documentElement.lang===language,'export language '+language);
    await wait(85);
    const en=language==='en', save='.pv-export-footer .primary';
    requests=[];copied='';open();fits();
    check(q('.pick-folder span').textContent===(en?'Choose folder':'选择保存位置')&&q('.export-location').hidden,'default '+language+' '+width);
    check(q('.pick-folder span').offsetHeight<24&&q(save).offsetHeight<45,'wrapped export buttons '+width);
    await browse('cancel');check(q('.export-location').hidden,'initial cancel');
    await browse('choose');fits();
    check(q('#export-path').textContent===folder&&!q('.export-location').hidden,'custom location');
    hit('.reset-location');check(q('.export-location').hidden,'reset');
    await browse('choose');await browse('cancel');
    check(q('#export-path').textContent===folder&&requests.at(-1).folder_token==='chosen','cancel retains selection');
    await browse('error');check(q('#tools-message').textContent==='Try again'&&q('#export-path').textContent===folder,'picker failed');
    hit('#include-native');failSave=true;hit(save);
    await until(()=>!q(save).disabled,'export failure');
    check(q('#include-native').checked&&q(save).textContent===(en?'Retry':'重试'),'retry state');
    failSave=false;hit(save);await until(()=>q('.open-folder'),'export restored');fits();
    const result=requests.at(-1);
    check(result.folder_token==='chosen'&&result.raw&&!result.dispatch_id&&!result.expected_session_id&&
      result.conversation_id==='chat'&&!JSON.stringify(result).includes('D:/'),'saved scope');
    const warning=q('#tools-message').textContent;
    check(warning&&q('.tools-path').textContent===folder+'/report.zip','status');
    failOpen=true;hit('.open-folder');await until(()=>!q('.open-folder').disabled,'open error');
    check(q('#tools-message').textContent.includes('Try again')&&requests.at(-1).folder_token==='saved','open result only');
    hit('.copy-path');check(copied===folder+'/report.zip','copy on open error');
    failOpen=false;hit('.open-folder');await until(()=>!q('.open-folder').disabled,'open retry');
    check(q('#tools-message').textContent===warning,'missing logs retained');fits();
    hit('#dispatch-tools .choice-later');open();check(q('.export-location').hidden,'new export starts in Downloads');
    pick='wait';held=null;hit('.pick-folder');await until(()=>held,'delayed selection');
    hit('#dispatch-tools .choice-later');open();reply(held,{folder_token:'stale',path:folder});await wait(40);
    check(q('.export-location').hidden&&!q(save).disabled,'late selection ignored');
    hit(save);await until(()=>q('.open-folder'),'default export');
    check(!requests.at(-1).folder_token&&!requests.at(-1).raw,'default payload');
    hit('#dispatch-tools .choice-later');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(panel, page), "passed")

    def test_waiting_history_and_export_feedback(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        page = PAGE.split("async function run(){", 1)[0].replace(
            "  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='export_monitor_logs')return reply(data.id,{...result,path:'D:/example.zip',folder_token:'saved'});
""") + r"""
let result;
async function run(){
  first.executor=t.executor=state.route_executor='dsh';
  frame.src='panel.html';await until(()=>q('#chat-feed .round-pair'),'initial');
  for(const lang of ['zh-CN','en'])for(const width of [320,360,940]){
    const en=lang==='en',label=lang+' '+width;
    frame.style.width=width+'px';frame.style.height='740px';state.language=lang;push();
    await until(()=>doc().documentElement.lang===lang,'language '+label);await wait(100);
    const trace=q('.trace-drawer');
    check(!q('.thinking-line'),'no extra waiting line '+label);
    check(trace.querySelectorAll('.live-timer').length===1&&!trace.querySelector('.quiet-time,.step-wait,.trace-chevron'),
      'single waiting status '+label);
    check(trace.innerText.includes(en?'Waiting for DSH activity':'等待 DSH 返回执行记录'),'waiting label '+label);
    const route=q('[data-route-pick=dsh]');
    check(route.getAttribute('aria-label').includes(en?'new tasks in this chat':'本对话后续新任务'),'scope '+label);
    const save='.pv-export-footer .primary';
    for(const [count,host,raw,missing,expected] of [
      [0,true,false,[],en?'Exported the main chat':'已导出主聊天'],
      [1,true,false,[],en?'Exported the main chat and 1 dispatch':'已导出主聊天和 1 笔派单'],
      [1,false,false,['Antigravity'],en?'Exported 1 dispatch':'已导出 1 笔派单'],
      [2,false,true,['Antigravity','two'],en?'Exported 2 dispatches':'已导出 2 笔派单'],
      [2,true,true,['Antigravity'],en?'Exported the main chat and 2 dispatches':'已导出主聊天和 2 笔派单']]){
      result={count,host_included:host,missing};
      q('#more-btn').click();q('#menu-export-all').click();
      if(raw)q('#include-native').click();
      q(save).click();await until(()=>q('.open-folder'),'saved '+label);
      const note=q('#tools-message').textContent;
      check(q('.pv-success').textContent===expected,'summary '+label+' '+q('.pv-success').textContent);
      check(note.includes(en?'Main chat unavailable':'未找到主聊天')===!host,'missing chat '+label);
      check(note.includes(en?'native logs':'原生日志')===raw,'native logs '+label);
      for(const id of ['#dispatch-tools','#tools-body','#tools-message','.pv-success']){
        const el=q(id);check(!el.clientWidth||el.scrollWidth<=el.clientWidth+1,'overflow '+id+' '+label);
      }
      q('#dispatch-tools .choice-later').click();
    }
  }
  const search=q('#side-search');
  search.value='nothingmatches';search.dispatchEvent(new Event('input',{bubbles:true}));
  Object.assign(state,{supports_session_detail:true,history_total:0,history_query:'nothingmatches',
    history_more:false,history_keys:[],history_session_ids:[]});
  push();await until(()=>q('#side-list').textContent.includes('No matching tasks'),'wide search');
  check(q('#task-options').textContent.includes('No matching tasks'),'narrow search');
  check(!q('#side-list').textContent.includes('No task history'),'search not first use');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(panel, page), "passed")

    def test_responsive_more_menu(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        page = PAGE.split("async function run(){", 1)[0].replace(
            "    polls++;", "    polls++; refreshes.push(!!data.params.arguments.refresh_executors);"
        ) + r"""
const refreshes=[];
async function run(){
  Object.assign(state,{workspace_mode:'auto', dsh_model_policy:'inherit_only',
    global_defaults:{default_executor:'ask',workspace_mode:'auto',dsh_receipt:'normal',
      codex:{policy:'inherit_only',speed:'inherit'},dsh:{policy:'inherit_only',allow_subagents:true}}});
  frame.src='panel.html';await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const menu=q('#more-menu'), more=q('#more-btn'), win=frame.contentWindow;
  const key=k=>doc().activeElement.dispatchEvent(new win.KeyboardEvent('keydown',{key:k,bubbles:true,cancelable:true}));
  const items=()=>[...menu.querySelectorAll('button')].filter(b=>b.offsetWidth);
  const hit=b=>{
    b.scrollIntoView({block:'nearest',behavior:'instant'});
    const r=b.getBoundingClientRect();
    check(r.width&&r.height&&b.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),'blocked '+b.textContent);
    b.click();
  };
  for(const language of ['zh-CN','en'])for(const width of [320,360,480,481,780,781,1050,1051,1200]){
    const narrow=width<=780, label=language+' '+width;
    frame.style.width=width+'px';frame.style.height=width===320||width===781?'328px':'560px';
    Object.assign(state,{language,route_executor:width%2?'codex':'dsh'});
    push();await wait(80);
    await until(()=>doc().documentElement.lang===language,'language '+label);
    more.focus(); key('ArrowDown');
    const buttons=items(), box=menu.getBoundingClientRect();
    // Endfield slim 2-row header tucks check-update/language/theme into #more-menu on wide panes too (9 items wide, 12 narrow)
    check(buttons.length===(narrow?12:9)&&doc().activeElement===buttons[0],'menu entry count '+label);
    check(box.left>=0&&box.right<=width+.5&&box.bottom<=frame.clientHeight+.5&&menu.scrollWidth<=menu.clientWidth+1,'menu clip '+label);
    check(buttons.every(b=>b.scrollWidth<=b.clientWidth+1&&b.offsetHeight<=44),'clipped label '+label);
    const top=q('#check-update-btn'), update=q('#menu-check-update');
    check(!top.offsetWidth&&!!update.offsetWidth,'endfield update in menu '+label);
    const color=el=>win.getComputedStyle(el).color;
    check(color(update)!==color(q('#menu-tools')),'update accent '+label);
    if(narrow){
      const lang=q('#more-menu [data-target=language-btn]'), theme=q('#menu-theme');
      const reload=q('#more-menu [data-target=refresh-btn]'), detect=q('#menu-detect');
      check(lang.offsetTop===theme.offsetTop&&reload.offsetTop===detect.offsetTop&&
        lang.getBoundingClientRect().right<theme.getBoundingClientRect().left,'paired actions '+label);
      key('End'); check(doc().activeElement===detect,'detect last');
      key('ArrowLeft'); check(doc().activeElement===reload,'left');
      key('ArrowRight');check(doc().activeElement===detect,'right');
      const before=doc().documentElement.dataset.theme, prior=theme.textContent;
      hit(theme);
      check(menu.hidden&&doc().documentElement.dataset.theme!==before&&theme.textContent!==prior,'switch theme '+label);
      hit(more);hit(lang);check(q('#language-dialog').open,'language dialog');q('#language-dialog').close();
      hit(more);
      if(width===360){
        const start=refreshes.length;
        hit(reload);await until(()=>refreshes.length>start,'refresh');
        check(!refreshes[start],'refresh does not redetect');
        hit(more);hit(detect);await until(()=>refreshes.slice(start+1).includes(true),'redetect');
        hit(more);
      }
    }
    const exp=q('#menu-export-all');
    check(exp.title.includes('Antigravity')&&exp.title===exp.getAttribute('aria-label'),'full export name');
    hit(exp);
    check(menu.hidden&&q('#dispatch-tools').open&&q('#include-native')&&q('#tools-title').textContent.includes('Antigravity'),'whole chat '+label);
    q('#dispatch-tools').close();more.focus();key('ArrowUp');
    check(doc().activeElement===q('#menu-detect'),'open at end');
    key('Escape');check(menu.hidden&&doc().activeElement===more,'restore focus');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(panel, page), "passed")

    def test_audit_scenarios_in_packaged_panel(self):
        self.assertEqual(exercise_panel(Path(__file__).resolve().parents[1]/"plugin/ui/app.html"), "passed")

    def test_configured_model_picker_and_older_catalog(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        self.assertEqual(exercise_panel(panel, PAGE.split("async function run(){", 1)[0] + MODEL_PICKER), "passed")

    def test_choose_model_before_first_dispatch(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        self.assertEqual(exercise_panel(panel, PAGE.split("async function run(){", 1)[0] + EMPTY_PANEL), "passed")

    def test_global_defaults_and_bound_chat_have_distinct_scopes(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        prefix = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  const args=data.params?.arguments;
  if(name==='configure_dsh_project'){
    if(args.action==='pick_folder')return reply(data.id,{path:'/test/new-folder'});
    projectWrites.push(args);
    if(args.action==='preview')return reply(data.id,{token:'proof',path:'/test/repo',title:args.draft.title,
      roots:['/test/project','/test/other'],files:[{name:'AGENTS.md',change:'overwrite'}],stats:{busy:1,manual:0,imported:0,unavailable:1},
      items:[{session:'session-old',dispatch:'old',cwd:'/worktree',imported:true},
        {session:'session-failed',dispatch:'failed',cwd:'/other'},
        {session:'session-independent',standalone:true,imported:true,cwd:'/test/from',title:'Original chat'}]});
    return reply(data.id,{saved:true,copied:['AGENTS.md'],path:'/test/repo',
      results:[{session:'session-failed',reason:'ledger_rollback'}],success:1,skipped:1,failed:1});
  }
  if(name==='list_dsh_workspaces')return reply(data.id,{project_path:'/test/project',folders:['/test/project','/test/other'],bridge:true,agents:['standard','ptc'],permissions:['read-only','workspace-write'],workspaces:[{id:'w',title:'Demo',path:'/test/repo'}]});
  if(name==='save_global_defaults'||name==='save_workspace_mode'){
    writes.push({name,args});
    if(failSave)return post({id:data.id,result:{isError:true,content:[],structuredContent:{error:'Retry workspace'}}});
    if(name==='save_global_defaults'){
      if(args.default_executor)state.global_defaults.default_executor=args.default_executor;
      if(args.workspace_mode)state.global_defaults.workspace_mode=args.workspace_mode;
      if(args.codex_speed)state.global_defaults.codex.speed=args.codex_speed;
      if(args.codex_transport)state.global_defaults.codex_transport=args.codex_transport;
      if('codex_auto_read' in args)state.global_defaults.codex_auto_read=args.codex_auto_read;
      if(args.dispatch_policy)state.global_defaults.dispatch_policy=args.dispatch_policy;
    }else state.workspace_mode=args.workspace_mode;
    return reply(data.id,state);
  }
  if(name==='save_new_chat_models'&&args.conversation_id){
    Object.assign(state.global_defaults[args.executor],args);
    modelWrites.push(args);return reply(data.id,state);
  }
""")
        self.assertEqual(exercise_panel(panel, prefix + DEFAULTS_PANEL), "passed")

    def test_dsh_model_picker_and_route_slider(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        self.assertEqual(exercise_panel(panel, PAGE.split("async function run(){", 1)[0] + DSH_PAGE), "passed")

    def test_rename_paths_and_diff_at_both_panel_widths(self):
        panel = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
        self.assertEqual(exercise_panel(panel, PAGE.split("async function run(){", 1)[0] + RENAME_PAGE), "passed")


PAGE = r'''<!doctype html><meta charset="utf-8"><body data-result="loading">
<iframe style="width:360px;height:640px;border:0"></iframe><script>
const frame=document.querySelector('iframe'), wait=ms=>new Promise(r=>setTimeout(r,ms));
const doc=()=>frame.contentDocument, q=s=>doc().querySelector(s);
const baseline=Date.now()-60000;
function job(id,start) {
  const turn={turn_id:id,dispatch_id:id,conversation_id:'chat',executor:'codex',status:'running',
    started_ms:start,started_fmt:'10:00',prompt:'检查 '+id,final_message:'',events:[],files:[],cancel_token:'token-'+id};
  return {session_id:id,dispatch_ids:[id],conversation_id:'chat',executor:'codex',status:'running',
    project:'窄侧栏测试项目',cwd:'/repo',updated_ms:start,turns:[turn]};
}
const first=job('first',baseline), t=first.turns[0];
const state={sessions:[first],conversation_id:'chat',route_executor:'codex',codex_model_policy:'allow_override',
  configured_fast:true,history_version:3,executors:{codex:{available:true},dsh:{available:true}}};
let held, cancelId, polls=0, failPoll=false, unchanged=false;
const modelWrites=[];let failSave=false;
const post=message=>frame.contentWindow.postMessage({jsonrpc:'2.0',...message},location.origin);
const reply=(id,data)=>post({id,result:{content:[],structuredContent:data}});
const push=()=>post({method:'ui/notifications/tool-result',params:{content:[],structuredContent:state}});
window.addEventListener('message',({source,data})=>{
  if(source!==frame.contentWindow||data.id==null)return;
  if(data.method==='ui/initialize')return post({id:data.id,result:{protocolVersion:data.params.protocolVersion,
    hostInfo:{name:'audit',version:'1'},hostCapabilities:{serverTools:{}},hostContext:{theme:'light'}}});
  const name=data.params?.name;
  if(name==='get_codex_state'){
    polls++;
    if(failPoll)return post({id:data.id,result:{isError:true,content:[]}});
    return reply(data.id,unchanged?{changed:false,fingerprint:'stable'}:state);
  }
  if(name==='set_codex_dispatch_speed'){held=data.id;return;}
  if(name==='save_new_chat_models'){
    const args=data.params.arguments, key=args.executor;
    modelWrites.push(args);
    if('policy' in args)state[key+'_model_policy']=args.policy;
    if('model' in args)state['default_'+key+'_model']=args.model;
    const {sessions,...settings}=state;
    return reply(data.id,settings);
  }
  if(name==='save_codex_model_settings'){
    const args=data.params.arguments;modelWrites.push(args);
    if(failSave)return post({id:data.id,result:{isError:true,content:[],structuredContent:{error:'保存失败，请重试'}}});
    if(args.dispatch_id&&args.dispatch_id===state.pending_choice?.dispatch_id){
      state.pending_choice.effort=args.effort;
      return reply(data.id,state);
    }
    if('policy' in args)state.codex_model_policy=args.policy;
    if('model' in args)state.default_codex_model=args.model;
    if('effort' in args)state.next_codex_effort=args.effort;
    return reply(data.id,state);
  }
  if(['set_codex_model_policy','set_default_codex_model','set_next_codex_effort'].includes(name))modelWrites.push(name);
  if(name==='cancel_monitor_dispatch'){cancelId=data.id;return;}
  if(name==='list_codex_models')return reply(data.id,window.catalog || {models:[{model:'one',displayName:'One',configured:true,efforts:['medium','max','ultra']},{model:'two',efforts:['medium','max']}]});
  if(['set_monitor_executor','list_dsh_models','save_dsh_model_settings'].includes(name))return;
  reply(data.id,{installed_version:'2.3.5'});
});
function check(value,label){if(!value)throw Error(label);}
async function until(fn,label){for(let i=0;i<180;i++){if(fn())return;await wait(20);}throw Error(label);}
async function run(){
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel'); push();
  await until(()=>q('#model-settings-btn')&&!q('#model-settings-btn').hidden,'model picker');
  state.codex_model_policy='inherit_only';
  state.pending_choice={dispatch_id:'pending-settings',prompt:'查看当前项目'};push();
  await until(()=>q('#first-choice').open,'first dispatch');
  q('#choice-effort').click();
  await until(()=>q('#model-settings').open && !q('#next-effort').disabled,'settings from first dispatch');
  check(!q('#defer-choice'),'redundant defer button');
  q('[data-model-policy="allow_override"]').click();q('#model-picker-btn').click();
  const modelRows=[...doc().querySelectorAll('#model-options [role="option"]')];
  check(q('#model-picker-value').textContent==='选择模型' &&
    modelRows.map(option=>option.textContent).join(',')==='one,two' &&
    modelRows.every(option=>option.textContent===option.dataset.model && frame.contentWindow.getComputedStyle(option).whiteSpace==='nowrap'),
    'one model ID per row and no policy option');
  check(!q('#model-settings .model-scope') && q('#route-fast .fast-word').textContent==='Fast' &&
    q('#effort-title').textContent==='思考强度' && q('#model-preset-label').title==='仅当前对话生效' &&
    q('#effort-title').title==='仅当前对话生效' && q('#next-effort').title===q('#effort-title').title,'scope shown on hover');
  q('[data-model="one"]').click();
  q('#next-effort').click();q('[data-effort="max"]').click();
  push();await wait(50);
  check(!modelWrites.length && q('#model-picker-value').textContent==='one' && q('#effort-value').textContent==='max'
    && q('#model-entry-value').textContent==='跟随配置' && q('#model-entry-effort').textContent==='智能分档','edits must stay local across refresh');
  failSave=true;q('#model-confirm').click();
  await until(()=>q('#model-status').textContent.includes('保存失败'),'failed confirm');
  check(q('#model-settings').open && state.codex_model_policy==='inherit_only','failed save should preserve draft');
  failSave=false;
  q('#model-confirm').click();
  await until(()=>!q('#model-settings').open && q('#first-choice').open,'confirm returns to first dispatch');
  check(q('#choice-effort').textContent.includes('max') && q('#choice-effort svg') && q('#cancel-pending svg'),'dispatch actions');
  check(modelWrites.length===2 && modelWrites.every(a=>a.model==='one' && a.effort==='max' && a.policy==='allow_override'),'one combined write per confirm');
  q('#choice-effort').click();await until(()=>!q('#next-effort').disabled,'reopen');
  q('[data-model-policy="inherit_only"]').click();q('#next-effort').click();q('[data-effort=""]').click();
  q('#model-settings .choice-later').click();
  q('#choice-effort').click();await until(()=>!q('#next-effort').disabled,'reopen after close');
  check(q('[data-model-policy="allow_override"]').getAttribute('aria-pressed')==='true' &&
    q('#effort-value').textContent==='max','close discards edits');
  q('#model-confirm').click();await wait(40);check(modelWrites.length===2,'unchanged confirm wrote settings');
  state.pending_choice=null;push();await until(()=>!q('#first-choice').open,'clear pending fixture');
  t.pending_questions=[{question_id:'Q',attempt_id:'A',kind:'text_question',source:'text',reply_route:'live_steer',
    revision:1,questions:[{question:'选择哪个？',options:[{label:'甲'},{label:'乙'}]}]}];
  push();await until(()=>q('#thread-meta .question-badge'),'waiting badge');
  for(const width of [320,335,360,390,780]){
    frame.style.width=width+'px'; await wait(45);
    const rect=el=>el.getBoundingClientRect();
    // Endfield slim 2-row header intentionally hides #thread-meta
    for(const s of ['#model-settings-btn','#route-fast [data-fast]','#more-btn']){
      const box=rect(q(s));check(box.width>0&&box.left>=0&&box.right<=width+.5,'outside '+width+' '+s+' '+box.right);
    }
    const model=q('#model-settings-btn');
    check(rect(q('.model-entry-label')).right<=rect(model).right+.5,'model text overflow at '+width);
  }
  for(const width of [780,781,1280]){
    frame.style.width=width+'px';await wait(40);
    const glyph=q('#follow-btn .follow-glyph').getBoundingClientRect();
    check(glyph.width>0 && glyph.left>=0 && glyph.right<=width,'follow icon missing at '+width);
    check((q('#follow-btn .follow-label').getBoundingClientRect().width>0)===(width>780),'follow label at '+width);
  }
  frame.style.width='960px';t.pending_questions=[];push();await wait(100);
  q('#model-settings-btn').click();
  await until(()=>!q('#next-effort').disabled && !q('[data-effort="ultra"]').hidden,'ultra for configured model');
  const effort=q('#next-effort'), modelPicker=q('#model-picker-btn');
  const rect=el=>el.getBoundingClientRect();
  check(q('[data-model-policy="allow_override"]').textContent==='自定义','custom policy label');
  check(q('#check-update-btn').textContent==='检查更新' && q('#menu-check-update').textContent==='检查更新','update controls');
  const geometry=()=>[rect(q('#model-settings')).top,rect(q('#model-settings')).height,rect(q('#model-policy')).top,
    rect(modelPicker).top,rect(effort).top];
  for(const width of [320,960]){
    frame.style.width=width+'px';await wait(40);
    const title=rect(q('#effort-title')), button=rect(effort), gap=button.left-title.right;
    check(title.left===rect(modelPicker).left && gap>=8 && gap<=18 &&
      Math.abs((title.top+title.bottom-button.top-button.bottom)/2)<1,'effort label beside control '+width);
    const before=geometry(), steady=()=>geometry().every((value,i)=>Math.abs(value-before[i])<.5);
    for(const policy of ['inherit_only','allow_override']){
      const mode=q('[data-model-policy="'+policy+'"]');mode.click();
      check(steady(),'layout shifted while saving mode '+width);
      await until(()=>mode.getAttribute('aria-pressed')==='true' && mode.getAttribute('aria-disabled')==='false','saved mode');
      check(steady(),'layout shifted after mode '+width);
      if(policy==='inherit_only')check(modelPicker.disabled && q('#model-picker-value').textContent==='one','local default');
    }
    for(const [button,menu] of [[modelPicker,q('#model-options')],[effort,q('#effort-options')]]){
      button.click();await wait(30);
      const box=rect(menu), option=menu.querySelector('button:not([hidden])'), hit=rect(option);
      check(steady()&&!menu.hidden && box.left>=0 && box.right<=width+.5,'open menu layout '+width);
      check(option.contains(doc().elementFromPoint(hit.left+4,hit.top+hit.height/2)), 'menu is clickable '+width);
      option.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
      check(steady() && menu.hidden && doc().activeElement===button,'close menu layout '+width);
    }
  }
  effort.click();q('[data-effort="ultra"]').click();
  check(q('#model-entry-effort').textContent==='max','toolbar must show confirmed effort');
  q('#model-confirm').click();
  await until(()=>q('#model-entry-effort').textContent==='ultra'&&!q('#model-settings').open,'save effort');
  for(const width of [320,390,780,960]){
    frame.style.width=width+'px';await wait(40);
    const label=q('#model-entry-effort'),box=label.getBoundingClientRect(),parent=q('#model-settings-btn').getBoundingClientRect();
    check(label.textContent==='ultra'&&box.width>0&&box.left>=parent.left&&box.right<=parent.right+.5&&box.right<=width,'toolbar effort at '+width);
  }
  q('#model-settings-btn').click();
  await until(()=>!q('[data-effort="ultra"]').hidden,'reopened catalog');
  effort.click();q('[data-effort=""]').click();
  check(q('#effort-value').textContent==='智能分档' && q('#model-entry-effort').textContent==='ultra','preview clear effort');
  state.default_codex_model='two';push();
  await until(()=>!q('[data-effort="max"]').hidden&&q('[data-effort="ultra"]').hidden,'only supported levels');
  q('#model-manual-toggle').click();
  q('#model-id').value='-invalid';q('#model-confirm').click();
  await until(()=>q('#model-status').textContent.includes('模型 ID'),'local validation');
  check(q('#model-settings').open,'invalid manual input closed dialog');
  q('#model-id').value='manual/A';q('#model-id').dispatchEvent(new Event('input'));
  const beforeConfirm=modelWrites.length;q('#model-manual').requestSubmit();await wait(30);
  check(q('#model-settings').open && modelWrites.length===beforeConfirm,'typing a model must wait for Confirm');
  q('#model-confirm').click();
  await until(()=>!q('#model-settings').open && q('#model-entry-value').textContent==='manual/A','confirm saves typed model');
  check(!q('#route-notice').textContent.includes('模型 ID'),'error escaped dialog');

  q('#route-fast [data-fast]').click();await until(()=>held!=null,'setting request');
  // Advance the view epoch with a new tool result before the save returns.
  push();await wait(30);reply(held,state);
  const before=polls;await until(()=>polls>before&&!q('#route-fast [data-fast]').disabled,'settings locked polling');

  q('.side-item-wrap [data-more-session], .sidebar [data-more-session]').click();
  q('[data-menu-stop]').click();
  q('#chat-scroll').dispatchEvent(new Event('scroll'));
  check(q('[data-stop-label]').textContent==='确认中止本单'&&!q('[data-menu-stop]').closest('[hidden]'),'menu closed on chat scroll');
  q('[data-menu-stop]').click();await until(()=>cancelId!=null,'confirmed stop');
  reply(cancelId,{requested:true});await wait(100);
  cancelId=null;
  q('[data-stop-job]').closest('details').open=true;q('[data-stop-job]').click();
  await until(()=>cancelId!=null,'inline stop');
  t.events.push({kind:'commentary',text:'输出发生变化'});push();await wait(60);
  check(q('[data-stop-job]').disabled&&q('[data-stop-job]').textContent.includes('正在中止'),'lost busy stop');
  reply(cancelId,{error:'暂时无法中止'});await wait(60);
  t.events.push({kind:'commentary',text:'第二次变化'});push();await wait(60);
  check(!q('[data-stop-job]').disabled&&q('[data-stop-job]').textContent.includes('暂时无法中止'),'lost stop error');

  const range=doc().createRange(), selection=frame.contentWindow.getSelection();
  range.selectNodeContents(q('#chat-feed .bubble-dispatch .rich-body'));selection.removeAllRanges();selection.addRange(range);
  const selected=selection.toString();check(selected.length>0,'test selection');
  t.events.push({kind:'commentary',text:'复制时的更新'});push();await wait(80);
  check(selection.toString()===selected,'selection interrupted');selection.removeAllRanges();await wait(60);

  t.status=first.status='completed';t.final_message='可以看到最终回复';t.duration_s=1;push();
  const finalVisible=()=>q('#chat-feed .reply-card')?.textContent.includes(t.final_message);
  if(frame.contentWindow.matchMedia('(prefers-reduced-motion: reduce)').matches){
    await until(finalVisible,'immediate final reply with reduced motion');
  }else{
    await until(()=>q('.finishing-turn'),'finish animation');
  }
  failPoll=true;q('#refresh-btn').click();await until(()=>doc().documentElement.dataset.syncLabel==='重连中','failed poll');
  await wait(1550);failPoll=false;unchanged=true;
  await until(finalVisible,'final reply after disconnect');
  unchanged=false;const second=job('second',baseline+20000);state.sessions.unshift(second);
  await until(()=>q('#chat-feed')?.textContent.includes('检查 second'),'follow second dispatch');
  const receipt={conversation_id:'chat',dispatch_id:'second',question_id:'q2',reply_id:'r2',attempt_id:'a2',
    delivery_state:'continued',child_dispatch_id:'new-child',answer_items:[{question:'问题',values:['答案']}],updated_ms:10};
  second.turns[0].question_replies=[receipt];push();await until(()=>q('.question-reply'),'continued card');
  check(!q('.question-reply [role=status]').textContent.includes('已送达'),'premature delivery');
  receipt.delivery_state='delivered';receipt.updated_ms++;push();
  await until(()=>q('.question-reply [role=status]').textContent==='已送达','confirmed delivery');
  const hiddenCount=polls;Object.defineProperty(doc(),'hidden',{configurable:true,value:true});
  doc().dispatchEvent(new Event('visibilitychange'));await wait(1800);check(polls===hiddenCount,'background polling');
  Object.defineProperty(doc(),'hidden',{configurable:true,value:false});doc().dispatchEvent(new Event('visibilitychange'));
  await until(()=>polls>hiddenCount,'foreground refresh');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>'''


RENAME_PAGE = r"""const oldPath = '/repo/archive/' + 'source-'.repeat(8) + 'old.txt';
const newPath = '/repo/current/' + 'target-'.repeat(8) + 'new.txt';
const rename = {path:oldPath, move_path:newPath, kind:'rename', diff:'@@ -1 +1 @@\n-before\n+after'};
const update = {path:oldPath, kind:'update', diff:'-original\n+before'};
t.events = [{kind:'file_change', ts:'', changes:[update, rename]}];
t.files = [update, rename];
t.status = first.status = 'completed';
async function run(){
  frame.src='panel.html';
  await until(()=>q('.file-name[data-move]') && q('.touched-chip[data-move]'), 'renamed file');
  q('.trace-drawer > summary').click();
  const expected = oldPath.slice(6) + ' → ' + newPath.slice(6);
  for (const [locale, badge] of [['zh-CN','重命名'],['en','Renamed']]) {
    state.language = locale;
    q('#refresh-btn').click();
    await until(()=>doc().documentElement.lang===locale, 'language '+locale);
    for (const width of [320,960]) {
      frame.style.width=width+'px';
      await wait(40);
      const names=q('.file-name[data-move]'), step=names.closest('details');
      const chip=q('.touched-chip[data-move]');
      check(step.querySelector('.file-kind').textContent===badge, 'rename badge');
      check(names.textContent===expected && chip.lastElementChild.textContent===expected, 'both paths');
      check(doc().querySelectorAll('.touched-chip').length===2, 'earlier update preserved');
      for (const el of [names,chip]) {
        check(el.getBoundingClientRect().right<=width && el.scrollWidth<=el.clientWidth+1, 'path overflows '+locale+' '+width);
      }
      if(width===320)check(names.getBoundingClientRect().top>=step.querySelector('.file-kind').getBoundingClientRect().bottom &&
        names.clientWidth>=step.clientWidth-24,'narrow rename needs a separate row');
      const diff=step.querySelector('.diff-view');
      step.querySelector('summary').click();
      check(step.open && diff.getBoundingClientRect().height>0 && diff.textContent.includes('-before') &&
        diff.textContent.includes('+after'), 'diff is visible');
      step.querySelector('summary').click();
    }
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""

POLLING = r'''
let checks=0,catalogs=0;
async function run(){
  state.executors.codex.version='0.177.3';
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel');
  state.fingerprint='streaming';push();await wait(180);
  let start=polls;await wait(4400);
  check(polls-start>=3 && polls-start<=4,'streaming refresh cadence '+(polls-start));
  unchanged=true;start=polls;await wait(6500);
  check(polls-start>=2 && polls-start<=3,'quiet running task backs off '+(polls-start));
  first.status=t.status='completed';t.final_message='done';push();await wait(40);
  start=polls;await wait(21500);
  check(polls-start>=4 && polls-start<=6,'idle refresh cadence');
  start=polls;Object.defineProperty(doc(),'hidden',{value:true,configurable:true});
  doc().dispatchEvent(new Event('visibilitychange'));await wait(5900);
  check(polls===start,'hidden refresh');
  Object.defineProperty(doc(),'hidden',{value:false,configurable:true});
  doc().dispatchEvent(new Event('visibilitychange'));await wait(100);
  check(polls===start+1 && checks===1 && catalogs===0,'resume or repeated CLI check');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>'''

MODEL_PICKER = r'''
async function run(){
  const model='gpt-6.3-astra', levels=['low','medium','high','xhigh','max','ultra','persistent'];
  const older={model:'previous',efforts:['medium','high']};
  const hit=async s=>{
    const b=q(s); b.scrollIntoView({block:'nearest'});await wait(25);
    const r=b.getBoundingClientRect();
    check(!b.disabled && r.width>0 && r.left>=0 && r.right<=frame.clientWidth+.5 &&
      b.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)), 'not clickable '+s);
    b.click();
  };
  state.codex_model_policy='inherit_only';
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel');
  for(const language of ['zh-CN','en']) for(const width of [360,960]){
    frame.style.width=width+'px';
    Object.assign(state,{language,codex_model_policy:'inherit_only',default_codex_model:null,next_codex_effort:null});
    window.catalog={models:[{model,configured:true,efforts:levels},older]};
    push();await until(()=>doc().documentElement.lang===language && q('#model-settings-btn').classList.contains('follows-config'),'locale and policy');
    await hit('#model-settings-btn');
    await until(()=>q('#model-picker-value').textContent===model && !q('#next-effort').disabled,'configured model');
    check(!q('#effort-model').textContent,'unexpected missing tier notice');
    await hit('[data-model-policy="allow_override"]');await hit('#model-picker-btn');
    await hit('[data-model="'+model+'"]');await hit('#next-effort');
    check(levels.every(level=>!q('[data-effort="'+level+'"]').hidden),'full tier list');
    await hit('[data-effort="persistent"]');await hit('#model-confirm');
    await until(()=>!q('#model-settings').open && state.default_codex_model===model && state.next_codex_effort==='persistent','save model and effort');
    await hit('#model-settings-btn');await until(()=>!q('#model-picker-btn').disabled,'reopen');
    check(q('#effort-value').textContent==='persistent','saved tier');
    await hit('#model-picker-btn');await hit('[data-model="previous"]');
    check(q('[data-effort="persistent"]').hidden && q('#effort-value').textContent!=='persistent','unsupported tier cleared');
    await hit('#model-settings .choice-later');
    state.pending_choice={dispatch_id:'override-'+language+width,requested_codex_model:'previous',effort:'high',prompt:'review'};
    push();await until(()=>q('#first-choice').open,'one-off model choice');
    check(q('#choice-effort-label').textContent.includes('high'),'task level on pending button');
    await hit('#choice-effort');
    await until(()=>q('#model-settings').open && q('[data-model="previous"]'),'one-off catalog');
    check(q('#model-picker-value').textContent==='previous'&&q('#model-picker-btn').disabled,'one-off model locked');
    check(q('#effort-model').textContent===(language==='en'?'This task only':'仅本单生效'),'task scope');
    check(q('#effort-value').textContent==='high'&&q('[data-effort="persistent"]').hidden,'pending task inherited persistent');
    await hit('#next-effort');await hit('[data-effort="medium"]');await hit('#model-confirm');
    await until(()=>!q('#model-settings').open&&state.pending_choice.effort==='medium','one-off effort edit');
    check(modelWrites.at(-1).dispatch_id===state.pending_choice.dispatch_id&&state.next_codex_effort==='persistent'
      && state.default_codex_model===model,'one-off edit changed the chat preset');
    delete state.pending_choice;push();await until(()=>!q('#first-choice').open,'clear pending choice');
    window.catalog={models:[older],unlistedConfiguredModel:model};
    Object.assign(state,{codex_model_policy:'inherit_only',default_codex_model:null,next_codex_effort:null});push();
    await until(()=>q('#model-settings-btn').classList.contains('follows-config'),'old config');
    await hit('#model-settings-btn');
    await until(()=>q('#effort-model').textContent.includes('CLI'),'old CLI notice');
    check(q('#model-picker-value').textContent===model && q('#next-effort').disabled && !q('[data-model="'+model+'"]'),'no invented option');
    window.catalog={models:[{model,configured:true,efforts:levels},older]};
    state.executors.codex.version='0.177.'+width+language.length;push();
    await until(()=>!q('#next-effort').disabled && !q('[data-effort="persistent"]').hidden,'catalog refresh after CLI change');
    check(!q('#effort-model').textContent && q('#model-settings').open,'old catalog warning remained');
    await hit('#model-settings .choice-later');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>'''

DEFAULTS_PANEL = r'''
let writes=[],projectWrites=[];
async function run(){
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const hit=async selector=>{
    const el=q(selector);
    el.scrollIntoView({block:'nearest'});
    await until(()=>{
      const r=el.getBoundingClientRect();
      return !el.disabled && r.width && r.left>=0 && r.right<=frame.clientWidth+.5 &&
        el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2));
    }, 'not clickable at '+frame.clientWidth+' '+selector);
    el.click();
  };
  const open=async()=>{
    if(frame.clientWidth<=780){
      await hit('#more-btn');
      const items=[...doc().querySelectorAll('#more-menu button:not([hidden])')];
      check(items.at(-1).id==='menu-detect','detection must be last');
      for(const item of items){
        const icon=item.querySelector('svg').getBoundingClientRect();
        check(icon.width===14&&icon.height===14&&item.clientHeight<=44&&item.scrollWidth<=item.clientWidth+1,
          'oversize menu item '+item.textContent);
      }
      await hit('[data-target="defaults-btn"]');
    }
    else await hit('#defaults-btn');
    check(q('#defaults-dialog').open,'defaults closed');
    check(q('#defaults-tab-general').ariaSelected==='true'&&q('#defaults-page-codex').hidden&&q('#defaults-page-dsh').hidden,'general first');
  };
  for(const language of ['zh-CN','en']) for(const width of [320,360,480,481,780,781,1100,1240]){
    frame.style.width=width+'px';
    t.workspace_kind=width<=780?'in-place':'worktree';t.cwd='/repo';t.followup_mode='event';
    state.dsh_defaults={group:'original',mode:'normal',target:'',name:'',rounds:10,minutes:0};
    state.dsh_options={...state.dsh_defaults, group:'existing', target:'w'};
    Object.assign(state,{language,workspace_mode:'worktree',global_defaults:{codex_transport:'app-server',codex_auto_read:false,
      dispatch_policy:'proactive',has_personal_rule:width===320||width===1100,
      default_executor:'ask',workspace_mode:'worktree',
      codex:{policy:'inherit_only',speed:'inherit'},dsh:{policy:'inherit_only',allow_subagents:true}}});
    push();await wait(80);
    await until(()=>doc().documentElement.lang===language,'language '+language+' at '+width);
    for(const selector of ['#model-settings-btn','#workspace-btn','#followup-help','#route-fast .fast-switch','[data-route-pick=codex]','[data-route-pick=dsh]']){
      const btn=q(selector),r=btn.getBoundingClientRect();
      check(!btn.disabled && r.width>0 && r.left>=0 && r.right<=frame.clientWidth+.5 &&
        btn.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),
        'lost quick control '+selector+' at '+width);
    }
    if(width<=780)check(q('.chat-header').offsetHeight<100,'extra toolbar row '+width);
    const label=width<=780?(language==='en'?'In-place':'原地'):'Worktree';
    check(q('.speaker-line .ws-tag')?.textContent===label,'turn label '+width);
    check(q(width<=780?'#task-trigger .ws-tag':'#side-list .ws-tag')?.textContent===label,'history label '+width);
    await open();
    const en=language==='en';
    const hint=(selector,text)=>{
      const el=q(selector);
      check(el.textContent===text && el.getBoundingClientRect().height>0 && el.scrollWidth<=el.clientWidth+1,
        'incorrect or clipped hint '+selector+' '+language+' '+width+' '+el.textContent);
    };
    const workspaceHint=mode=>{
      check(q('[data-default-ws="'+mode+'"]').ariaPressed==='true','selected workspace '+mode);
      hint('#defaults-ws-note',{
        auto:en?'Edit in place when idle. Use a worktree for concurrent edits.':'项目空闲时原地编辑，并发写入时使用 Worktree。',
        'in-place':en?'Changes are written directly to project files.':'直接修改当前项目中的文件。',
        worktree:en?'Edit in an isolated Git working copy.':'在独立的 Git 工作副本中编辑。'
      }[mode]);
    };
    const transportHint=(mode,checked)=>{
      const exec=mode==='exec', read=q('#codex-auto-read');
      check(q('[data-codex-transport="'+mode+'"]').ariaPressed==='true' && read.disabled===exec &&
        read.ariaChecked===String(checked),'transport and auto-read '+mode);
      const scope=en?'Applies to new and resumed tasks in every chat.':'所有对话的新派单和续派都生效。';
      const detail=exec
        ? (en?'Use exec for CLI-only providers. Mid-run steering is unavailable.':'仅支持命令行的服务商可用 exec，运行中不支持插话。')
        : (en?'The default app-server mode supports mid-run steering.':'默认方式支持运行中插话。');
      hint('#defaults-transport-note',scope+' '+detail);
      hint('#auto-read-note',exec
        ? (en?'Unavailable in exec. Switch back to restore the selection.':'exec 下不可用，切回 app-server 可恢复原选择。')
        : (en?'Only for new and resumed app-server tasks. Existing unread messages and manual flags stay intact.':'仅用于 app-server 新派单和续派。保留已有未读消息和手动标记。'));
    };
    workspaceHint('worktree');
    const beforeCancel=writes.length;
    await hit('[data-default-ws=in-place]');workspaceHint('in-place');
    await hit('#defaults-tab-codex');transportHint('app-server',false);
    await hit('[data-codex-transport=exec]');transportHint('exec',false);
    await hit('#defaults-tab-general');workspaceHint('in-place');
    await hit('#defaults-dialog .choice-later');
    await until(()=>!q('#defaults-dialog').open,'cancel defaults');
    await open();workspaceHint('worktree');
    check(writes.length===beforeCancel,'cancel wrote defaults');
    check(!q('#defaults-dialog [data-chat-ws]'),'chat workspace in defaults');
    check(q('#defaults-policy-label').textContent===(language==='en'?'Dispatch policy':'派单策略'),'policy language');
    const policy=mode=>'[data-dispatch-policy="'+mode+'"]';
    const policySelected=mode=>q(policy(mode)).getAttribute('aria-pressed')==='true';
    check(policySelected('proactive')&&!policySelected('on-demand'),'proactive default');
    await hit(policy('on-demand'));
    const note=q('#defaults-policy-note').textContent;
    check(policySelected('on-demand')&&note.includes(language==='en'?'reload Monitor':'重新加载 Monitor'),'reload instructions');
    check(note.includes('AGENTS.local.md')===state.global_defaults.has_personal_rule,'personal rule priority');
    for (const el of doc().querySelectorAll('#defaults-policy button, #defaults-policy-note'))
      check(el.clientWidth>0 && el.scrollWidth<=el.clientWidth+1,'policy clipped '+width);
    check(q('#defaults-transport-label').textContent===(language==='en'?'Codex transport':'Codex 传输模式'),'transport language');
    await hit('#defaults-tab-codex');
    check(!q('#defaults-page-codex').hidden&&q('#defaults-page-general').hidden,'switch page');
    transportHint('app-server',false);
    const autoRead=q('#codex-auto-read');
    check(autoRead.getAttribute('aria-checked')==='false' && q('#auto-read-label').textContent===
      (language==='en'?'Mark successful Codex tasks as read':'Codex 派单成功后自动标为已读'),'auto read default');
    await hit('#codex-auto-read');
    check(autoRead.scrollWidth<=autoRead.clientWidth+1,'auto read '+width);
    transportHint('app-server',true);
    await hit('[data-codex-transport=exec]');transportHint('exec',true);
    await hit('[data-codex-transport=app-server]');transportHint('app-server',true);
    await hit('[data-codex-transport=exec]');transportHint('exec',true);
    check(q('#defaults-title').textContent===(language==='en'?'New chat defaults':'新对话默认配置'),'title');
    check(q('#defaults-body').scrollWidth<=q('#defaults-body').clientWidth+1,'defaults overflow '+width);
    if(width===320 || width===360 || width===480 || width===1100){
      await hit('#defaults-tab-dsh');
      await hit('[data-dsh-options=global]');
      await until(()=>!q('#dsh-group').disabled && !q('#dsh-agent').disabled,'loaded DSH presets');
      const fields = ['group','agent','permission','mode'].map(key=>(q('#dsh-'+key+'-segments')||q('#dsh-'+key)).getBoundingClientRect());
      const form = q('.dsh-pages');
      check(fields.every((box,i)=>box.width>=form.clientWidth-18 &&
        Math.abs(box.left-fields[0].left)<1 && (!i||box.top>fields[i-1].bottom)),
        'DSH defaults must stack and fill the form '+width);
      const pick=async(key,value)=>{
        const trigger='#dsh-'+key;
        if(q(trigger+'-segments')){
          await hit(trigger+'-segments [data-value="'+value+'"]');
          check(q(trigger+'-segments [aria-checked=true]').dataset.value===value&&q(trigger).value===value,'selection '+key);
          return;
        }
        await hit(trigger);
        const menu=q(trigger+'-options'), box=menu.getBoundingClientRect();
        check(menu.matches(':popover-open') && box.top>=0 && box.bottom<=frame.clientHeight &&
          box.left>=0 && box.right<=frame.clientWidth+.5,'picker outside viewport '+key);
        await hit(trigger+'-options [data-value="'+value+'"]');
        check(menu.hidden && q(trigger).value===value,'selection '+key);
      };
      check(q('#dsh-group').value==='project','project default');
      check(q('#workspace-tools').hidden,'project writes unavailable in global defaults');
      await pick('agent','ptc');await pick('permission','read-only');
      const tag=q('[for=dsh-group] .picker-badge');
      check(tag.textContent.includes(language==='en'?'Recommended':'推荐') && tag.parentElement.scrollWidth<=tag.parentElement.clientWidth+1,'recommended badge');
      await pick('group','existing');
      await until(()=>!q('#dsh-target').disabled,'load existing workspaces');
      check(q('#tools-body .primary').disabled,'choose a workspace before saving');
      await pick('target','w');
      await pick('mode','goal');
      check(q('#dsh-target small').textContent==='/test/repo' && !q('.goal-fields').hidden,'path and goal');
      check(!q('#tools-body .primary').disabled,'ready to save');
      await hit('#dispatch-tools .choice-later');
    }
    await hit('#defaults-tab-general');
    await hit('[data-default-exec=dsh]');await hit('[data-default-ws=auto]');
    workspaceHint('auto');
    await hit('#defaults-tab-codex');
    transportHint('exec',true);
    await hit('[data-default-speed=fast]');
    await hit('[data-open-global-model=codex]');
    await until(()=>q('#model-settings').open&&q('[data-model="two"]'),'model dialog');
    await hit('[data-model-policy="allow_override"]');await hit('#model-picker-btn');
    await hit('[data-model="two"]');await hit('#model-confirm');
    await until(()=>!q('#model-settings').open,'save model');
    check(q('#defaults-dialog').open&&q('#defaults-codex-summary').textContent.includes('two'),'return to draft');
    check(q('[data-default-exec=dsh]').getAttribute('aria-pressed')==='true'&&
      q('[data-default-ws=auto]').getAttribute('aria-pressed')==='true','draft lost');
    await hit('#defaults-confirm');await until(()=>!q('#defaults-dialog').open,'save');
    const {name,args}=writes.at(-1);
    check(name==='save_global_defaults' && args.dispatch_policy==='on-demand' && args.default_executor==='dsh' && args.workspace_mode==='auto' &&
      args.codex_speed==='fast'&&args.codex_transport==='exec'&&args.codex_auto_read===true&&
      !('chat_workspace_mode' in args)&&args.conversation_id==='chat','defaults only');
    check(modelWrites.at(-1).conversation_id==='chat' && !state.default_codex_model,'chat model changed');
    await open();
    workspaceHint('auto');
    check(policySelected('on-demand')&&!policySelected('proactive'),'policy reopened');
    await hit(policy('proactive'));
    check(q('[data-codex-transport=exec]').getAttribute('aria-pressed')==='true','transport reopened');
    check(autoRead.disabled && autoRead.getAttribute('aria-checked')==='true','auto read reopened');
    await hit('#defaults-tab-codex');
    transportHint('exec',true);
    await hit('[data-codex-transport=app-server]');
    transportHint('app-server',true);
    await hit('#codex-auto-read');
    await hit('#defaults-confirm');
    await until(()=>!q('#defaults-dialog').open,'reset transport');
    check(writes.at(-1).args.codex_transport==='app-server'&&writes.at(-1).args.dispatch_policy==='proactive'&&
      writes.at(-1).args.codex_auto_read===false,'defaults restored');
    check(q('#workspace-current').textContent==='Worktree','defaults changed chat');
    await hit('#workspace-btn');
    check(q('#workspace-title').textContent===(language==='en'?'Workspace for this chat':'当前对话的工作区'),'workspace title');
    check(q('[data-chat-ws=worktree]').getAttribute('aria-pressed')==='true','current workspace');
    check(q('#workspace-dialog').scrollWidth<=q('#workspace-dialog').clientWidth+1,'workspace dialog overflow');
    if([320,360,480,481,780,781,1100].includes(width)){
      await hit('#workspace-dialog [data-dsh-options=chat]');
      await until(()=>q('#dsh-target small')?.textContent==='/test/repo','load DSH workspace');
      const n=projectWrites.length;
      const choose=async (k,v)=>{
        if(k==='mode'){await hit('#dsh-mode-segments [data-value="'+v+'"]');return}
        await hit('#dsh-'+k);await hit('#dsh-'+k+'-options [data-value="'+v+'"]')};
      check(q('#dispatch-tools #tools-title').textContent===(language==='en'?'DSH settings':'DSH 设置'),'workspace language');
      check(q('#tools-dialog h2').textContent===(language==='en'?'Tool loading and recovery':'工具加载与恢复'),'recovery title intact');
      check(q('#dsh-run').hidden && !q('#dsh-workspace').hidden, 'workspace first');
      check(q('#dsh-instructions').hidden && q('#history-hint').hidden, 'notes collapsed by default');
      await hit('[aria-controls=dsh-instructions]');
      check(!q('#dsh-instructions').hidden && q('#dsh-instructions').textContent.includes('AGENTS.local.md'),'instruction files');
      await hit('[aria-controls=dsh-instructions]');
      const tabsTop=q('#dsh-tabs').getBoundingClientRect().top;
      await hit('#tab-execution');
      check(Math.abs(q('#dsh-tabs').getBoundingClientRect().top-tabsTop)<2,'stable tabs');
      check(q('#dsh-agent').offsetWidth>=q('.dsh-pages').clientWidth-18,'full execution controls');
      check(q('#dsh-workspace').hidden && !q('#dsh-run').hidden,'execution tab');
      await choose('agent','standard');
      await choose('mode','goal');
      check(!q('.goal-fields').hidden,'goal controls');
      await choose('mode','normal');
      await hit('#tab-workspace');
      check(q('#dsh-agent').value==='standard' && q('#dsh-history').value==='move','tab preserves draft');
      check(q('#tools-body .primary').textContent===(language==='en'?'Review changes':'预览更改'),'review action');
      check(q('#workspace-tools').scrollWidth<=q('#workspace-tools').clientWidth+1,'workspace overflow');
      check(q('#dsh-history').value==='move','preview history even for the current workspace');
      await hit('#tools-body .primary');
      await until(()=>!q('#dsh-review').hidden,'preview unchanged workspace');
      check(q('#dsh-review').textContent.includes(language==='en'?'Standard':'标准模式'),'show changed execution settings');
      check(projectWrites.at(-1).action==='preview'&&projectWrites.at(-1).draft.history==='move','preview without applying');
      await hit('#dsh-back');
      await choose('group','new');
      check(q('input[name=folder]').offsetWidth>0,'create form visible');
      await hit('#dsh-browse');
      await until(()=>q('#dsh-folder').value==='/test/new-folder','folder selected');
      check(q('#dsh-history').value==='move','preview migration on changing workspace');
      check(!q('input[name=allow_workspace_override]'),'per-task Git needs no permission switch');
      await choose('history','none');
      await choose('group','project');
      check(q('#dsh-history').value==='none','explicit new tasks only survives a change');
      check(q('#dsh-destination').textContent.includes('/test/project'),'unlink draft');
      await choose('group','existing');
      q('#workspace-tools input[name=workspaceTitle]').value='Renamed';
      for (const name of ['copy','sync'])await hit('#workspace-tools input[name='+name+']');
      await choose('history','move');
      check(q('#workspace-tools input[name=native]').checked && q('#workspace-tools input[name=local]').checked,
        'default local instructions and native sessions');
      await choose('source','w');
      check(projectWrites.length===n+1,'editing a draft caused a write');
      await hit('#tools-body .primary');
      await until(()=>!q('#dsh-review').hidden,'preview visible');
      check(q('#dsh-review').textContent.includes('AGENTS.md')&&q('#dsh-review').textContent.includes('/worktree'),'confirm details');
      check(q('#dsh-review').scrollWidth<=q('#dsh-review').clientWidth+1,'preview overflow');
      check(q('#tools-body .primary').textContent===(language==='en'?'Overwrite and save':'确认覆盖并保存'),'overwrite prompt');
      await hit('#dsh-back'); await hit('#tools-body .primary');
      await until(()=>!q('#dsh-review').hidden,'updated preview');
      const all = '#dsh-review input[data-select-all]';
      check(q(all).checked && q('#dsh-review input[data-native]').checked,'default bulk native selection');
      await hit(all);
      check(!q('#dsh-review input[data-session]:checked'),'deselect all sessions');
      await hit(all);
      check(!q('#dsh-review input[data-session]:not(:checked)'),'reselect all sessions');
      await hit('#dsh-review input[data-session]');
      check(q(all).indeterminate,'partial selection');
      await hit('#tools-body .primary');
      await until(()=>q('#dsh-review').textContent.includes(language==='en'?'Copied':'已复制'),'copy result');
      check(q('#dsh-review').textContent.includes(language==='en'?'were restored':'已恢复这条会话'),'rollback result');
      check(q('#dsh-review').scrollWidth<=q('#dsh-review').clientWidth+1,'rollback message overflow');
      const request=projectWrites.at(-1);
      check(request.action==='apply'&&request.options.agent==='standard'&&request.draft.title==='Renamed'&&request.draft.local&&request.draft.imported&&
        request.draft.manual&&request.draft.sync&&request.token==='proof'&&request.exclude[0]==='session-old'&&
        !('allow_workspace_override' in request.options)&&request.draft.native&&request.draft.native_source==='w'&&
        request.native_selection[0]==='session-independent','reviewed changes');
      await hit('#tools-body .primary');
    }
    await hit('[data-chat-ws="in-place"]');
    await until(()=>!q('#workspace-dialog').open,'save workspace');
    const write=writes.at(-1);
    check(write.name==='save_workspace_mode'&&write.args.workspace_mode==='in-place'&&write.args.conversation_id==='chat'&&
      state.global_defaults.workspace_mode==='auto','workspace changed defaults');
    check(q('.speaker-line .ws-tag').textContent===label,'changed running task');
    const selected=language==='en'?'In-place':'原地';
    check(q('#workspace-current').textContent===selected,'toolbar workspace after save');
    if(width<=780){
      await hit('#more-btn');
      check(q('#menu-workspace-value').textContent===selected,'menu workspace after save');
      await hit('[data-target="workspace-btn"]');
      check(q('#workspace-dialog').open&&q('#more-menu').hidden,'open workspace from menu');
      const count=writes.length;
      await hit('[data-chat-ws="in-place"]');
      check(!q('#workspace-dialog').open&&writes.length===count,'unchanged workspace should not save');
    }
  }
  failSave=true;
  await hit('#workspace-btn');await hit('[data-chat-ws=auto]');
  await until(()=>q('#workspace-status').textContent==='Retry workspace','workspace error');
  check(q('#workspace-dialog').open&&q('#workspace-current').textContent==='In-place','failed save changed workspace');
  failSave=false;await hit('[data-chat-ws=auto]');
  await until(()=>!q('#workspace-dialog').open&&q('#workspace-current').textContent==='Auto','retry');
  await hit('#workspace-btn');
  const count=writes.length;
  state.conversation_id='another';state.sessions=[];push();
  await until(()=>!q('#workspace-dialog').open,'stale workspace picker');
  await open();await hit('[data-default-ws=worktree]');await hit('#defaults-tab-codex');await hit('[data-open-global-model=codex]');
  state.conversation_id='';state.new_chat_defaults=true;push();
  await until(()=>!q('#defaults-dialog').open&&!q('#model-settings').open,'stale dialog');
  check(q('#workspace-btn').hidden&&q('[data-target="workspace-btn"]').hidden,'workspace without chat');
  check(count===writes.length,'draft leaked');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>'''


EMPTY_PANEL = r'''
Object.assign(state,{sessions:[],new_chat_defaults:true,codex_model_policy:'inherit_only',dsh_model_policy:'inherit_only'});
delete state.conversation_id; delete state.route_executor;
window.addEventListener('message',({source,data})=>{
  if(source===frame.contentWindow && data.params?.name==='list_dsh_models')
    reply(data.id,{models:[{model:'flash',configured:true},{model:'pro'}]});
});
async function run(){
  frame.src='panel.html';
  await until(()=>q('[data-empty-model]') && !q('#empty-model-actions').hidden,'empty panel');
  for(const [lang,width,executor,model] of [['zh-CN',320,'codex','one'],['en',320,'dsh','pro'],
                                            ['zh-CN',1100,'dsh','flash'],['en',1100,'codex','two']]){
    frame.style.width=width+'px';
    state.language=lang; q('#refresh-btn').click();
    await until(()=>doc().documentElement.lang===lang,'language '+lang);
    const btn=q('[data-empty-model='+executor+']'), box=btn.getBoundingClientRect();
    check(box.width>0 && box.right<=width && doc().elementFromPoint(box.x+5,box.y+5)===btn,'clickable '+width);
    check(q('#empty-model-label').textContent===(lang==='en'?'Default model for new chats':'新对话的默认模型'),'scope');
    btn.click(); await until(()=>q('[data-model="'+model+'"]'),'catalog '+executor);
    q('[data-model-policy="allow_override"]').click(); q('#model-picker-btn').click();
    q('[data-model="'+model+'"]').click(); q('#model-confirm').click();
    await until(()=>!q('#model-settings').open,'saved');
    const write=modelWrites.at(-1);
    check(write.executor===executor && write.model===model && !('conversation_id' in write),'scoped save');
  }
  state.executors.codex.available=false; push();
  await until(()=>q('[data-empty-model=codex]').hidden,'DSH only');
  q('[data-empty-model=dsh]').click(); await until(()=>q('#model-settings').open,'reopen');
  delete state.new_chat_defaults; state.conversation_id='bound'; push();
  await until(()=>!q('#model-settings').open,'scope changed');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>'''


DSH_PAGE = r'''
Object.assign(state,{dsh_model_policy:'inherit_only',default_codex_model:'one',next_codex_effort:'medium'});
let chosen;
window.addEventListener('message', ({source,data})=>{
  if(source!==frame.contentWindow||data.id==null)return;
  const args=data.params?.arguments;
  if(data.params?.name==='set_monitor_executor'){
    state.route_executor=args.executor;
    setTimeout(()=>reply(data.id,state),100);
  }
  if(data.params?.name==='list_dsh_models')reply(data.id,{models:['flash','pro'].map((model,i)=>
    ({model,configured:!i,efforts:['off','low','high','max']}))});
  if(data.params?.name==='save_dsh_model_settings'){
    chosen=args; Object.assign(state,{dsh_model_policy:args.policy,default_dsh_model:args.model,next_dsh_effort:args.effort});
    reply(data.id,state);
  }
});
async function run(){
  frame.src='panel.html'; await until(()=>q('#model-settings-btn')&&!q('#model-settings-btn').hidden,'toolbar');
  const rail=q('#route-options'), css=()=>frame.contentWindow.getComputedStyle(rail,'::before');
  q('[data-route-pick="dsh"]').click();
  await until(()=>rail.dataset.slide==='dsh','immediate slider response');
  await until(()=>q('#model-entry-brand').textContent.trim()==='DSH','route saved');
  const view=frame.contentWindow;
  // Headless virtual timers can advance while the compositor clock stays at zero.
  void css().transform;
  for(const transition of rail.getAnimations({subtree:true})){
    if(transition.transitionProperty==='transform')transition.finish();
  }
  await until(()=>new view.DOMMatrixReadOnly(css().transform==='none'?'':css().transform).m41>0,'thumb reaches DSH');
  if(view.matchMedia('(prefers-reduced-motion: reduce)').matches){
    check(css().transitionDuration.split(',').every(value=>parseFloat(value)===0),'reduced-motion switch');
  }else{
    check(css().transitionProperty.includes('transform') && parseFloat(css().transitionDuration)>0,'animated switch');
  }
  q('#model-settings-btn').click();await until(()=>q('[data-model="pro"]'),'DSH catalog');
  check(q('#model-title').textContent==='DSH 模型','dialog brand');
  q('[data-model-policy="allow_override"]').click();
  q('#model-picker-btn').click();q('[data-model="pro"]').click();
  q('#next-effort').click();q('[data-effort="off"]').click();q('#model-confirm').click();
  await until(()=>!q('#model-settings').open,'saved');
  check(chosen.model==='pro'&&chosen.effort==='off'&&q('#model-entry-value').textContent==='pro','DSH save');
  q('[data-route-pick="codex"]').click();
  await until(()=>q('#model-entry-brand').textContent.trim()==='Codex','Codex switch');
  check(q('#model-entry-value').textContent==='one'&&q('#model-entry-effort').textContent==='medium','independent settings');
  state.pending_choice={dispatch_id:'pending',prompt:'Test'};push();
  await until(()=>q('#first-choice').open,'first dispatch');
  q('#choice-dsh-settings').click();await until(()=>q('#model-title').textContent==='DSH 模型','first choice DSH');
}
run().then(()=>document.body.dataset.result='passed').catch(e=>document.body.dataset.result=String(e));
</script>'''
