"""Run the packaged panel's workspace actions in Chromium against the MCP test host."""
from pathlib import Path
import unittest

import test_audit_panel as audit


@unittest.skipUnless(audit.chromium(), "requires Chromium")
class WorkspacePanel(unittest.TestCase):
    def test_workspace_settings_receipt_migration_and_override(self):
        prefix = audit.PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", r"""
  const name=data.params?.name, args=data.params?.arguments;
  if(name==='save_workspace_mode'){
    writes.push(args);
    if(fail)return post({id:data.id,result:{isError:true,content:[],structuredContent:{error:'Busy checkout'}}});
    if ('parallel_writes' in args) state.workspace_location.parallel_writes=args.parallel_writes;
    else state.workspace_location.enabled=args.external;
    if(args.migrate_dispatch_id)state.workspace_location.candidates=[];
    return reply(data.id,state);
  }
  if(name==='confirm_monitor_dispatch'){
    writes.push(args);
    state.pending_choice=null;
    return reply(data.id,{...state,focus_dispatch_id:args.dispatch_id});
  }
""")
        page = prefix + r"""
let writes=[],fail=false;
async function run(){
  t.workspace_kind='in-place'; t.cwd='/repo';
  t.workspace={requested:'in-place',policy:'auto',actual:'in-place',directory:'/repo',source:'/repo',
      shared_with:['other-1'],related:[{dispatch_id:'other-1',executor:'dsh',directory:'/repo/sub',conversation_id:'chat-B'}],ready:true,
      snapshot:'none',waiting_for:[]};
  state.chat_titles={'chat-B':'B <safe>'};
  t.terminal_delivery={state:'confirming',batch:'ab'.repeat(32)};
  t.dispatch_notices=[{sender:'monitor-1',target:'other-1',state:'received',created_ms:1700000000000},
                      {sender:'monitor-2',target:'other-1',state:'uncertain',reason:'<safe>',created_ms:1700000000001}];
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel');
  const hit=async s=>{
    await until(()=>q(s)&&!q(s).disabled&&q(s).getClientRects().length,'missing '+s);
    q(s).scrollIntoView({block:'center',behavior:'instant'});
    await until(()=>{
      const el=q(s),r=el.getBoundingClientRect();
      return r.width && r.left>=0 && r.right<=frame.clientWidth+.5 &&
             el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2));
    },'blocked '+s+' '+frame.clientWidth);
    q(s).click();
  };
  for(const language of ['zh-CN','en']) for(const width of [320,360,480,481,780,781,1000,1001,1080]){
    frame.style.width=width+'px';frame.style.height='540px';
    Object.assign(state,{language,workspace_mode:'worktree',workspace_location:{enabled:false,parallel_writes:false,
       root:'/home/user/.monitor-workspaces/'+'a'.repeat(90),candidates:[{
           dispatch_id:'old',directory:'/scratch/<safe>/old',target:'/new',retry:true}]}});
    push();await wait(100);
    await until(()=>doc().documentElement.lang===language,'language '+language);
    await until(()=>q('.exec-content .workspace-warning')?.textContent.includes('1'),'writer count');
    const detail='.exec-content details[data-key$=":inplace"]';
    if(!q(detail)?.open)await hit(detail+' summary');
    check(q(detail).textContent.includes('other-1'),'peer details missing');
    check(q('.receipt-delivery')?.textContent.includes(language==='en'?'Check delivery · Batch ababababab':'投递待核对 · 汇总 ababababab'),
      'missing batch status');
    check(q(detail).textContent.includes('B <safe> · chat-B · /repo/sub')&&!q(detail+' safe'),'peer chat or path missing');
    const notices='details[data-key$=":notices"]';
    if(!q(notices)?.open)await hit(notices+' summary');
    check(q(notices).textContent.includes('monitor-1 → other-1') &&
      q(notices).textContent.includes(language==='en'?'Received':'已接收') &&
      q(notices).textContent.includes(language==='en'?'Check delivery':'待核对') &&
      !q(notices+' safe') && q(notices).scrollWidth<=q(notices).clientWidth+1,'notice detail at '+width);
    await hit('#workspace-btn');
    const advanced='#workspace-advanced', toggleWrites='#parallel-writes';
    if(!q(advanced).open)await hit(advanced+' summary');
    check(!q(toggleWrites).checked && q(advanced).textContent.includes(language==='en'?'staging area':'暂存区冲突'),'risk and default '+width);
    check(q(advanced).scrollWidth<=q(advanced).clientWidth+1,'advanced fits '+width);
    await hit(toggleWrites);
    await until(()=>q(toggleWrites).checked&&!q(toggleWrites).disabled,'enabled '+width);
    check(writes.at(-1).conversation_id==='chat'&&writes.at(-1).parallel_writes===true,'chat opt-in');
    await hit(toggleWrites);
    await until(()=>!q(toggleWrites).checked&&!q(toggleWrites).disabled,'disabled '+width);
    await hit(advanced+' summary');
    const location='#workspace-location';
    if(!q(location).open)await hit(location+' summary');
    const path=q(location+' .location-path code'), toggle=q('[data-location=toggle]');
    check(path.textContent===state.workspace_location.root && path.scrollWidth<=path.clientWidth+1,
      'external path must be complete and wrap at '+width);
    check(q(location+' summary small').textContent===(language==='en'?'Default':'默认') &&
      path.getBoundingClientRect().bottom < toggle.getBoundingClientRect().top,'location status and action');
    check(q(location).textContent.includes('<safe>')&&!q(location+' safe'),'unescaped path');
    check(q('[data-location=copy]').textContent.includes(language==='en'?'Retry':'重新复制'),'retry action');
    check(q(location).textContent.includes('/new'),'preserved copy path');
    check(q(location).scrollWidth<=q(location).clientWidth+1,'external location overflow');
    if(width===360){
      fail=true;await hit('[data-location=copy]');
      await until(()=>q('#workspace-status').textContent==='Busy checkout','migration error');
      fail=false;
    }
    await hit('[data-location=copy]');
    await until(()=>!q('[data-location=copy]'),'migration write');
    check(writes.at(-1).migrate_dispatch_id==='old'&&writes.at(-1).external===true,'migration argument');
    await hit('[data-location=toggle]');
    await until(()=>state.workspace_location.enabled===false,'default location');
    await hit('#workspace-dialog form button');
    state.pending_choice={dispatch_id:'new-'+writes.length,prompt:'Write in place?',mode:'write',
        cwd:'/repo',requested_workspace_mode:'in-place',workspace_confirmation:true};
    push();await until(()=>q('#first-choice').open,'confirmation');
    check(!q('#workspace-exception').checked,'default exception');
    if(width%2===0)await hit('#workspace-exception');
    await hit('[data-pick=codex]');
    await until(()=>!state.pending_choice,'launch');
    check(writes.at(-1).workspace_choice===(width%2===0?'in-place':'worktree'),'wrong exception');
    await wait(80);
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/"plugin/ui/app.html", page),"passed")
