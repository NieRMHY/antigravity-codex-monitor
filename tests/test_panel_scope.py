"""Exercise duplicate native rows in the built iframe, including nested menu actions."""
from pathlib import Path
import unittest
import json

import test_language
from test_audit_panel import exercise_panel
from test_multitask_ui import chromium


def run(widths):
    page = test_language.PAGE.split("async function start(){",1)[0].replace(
        "if(name==='get_codex_state')return reply({...state,language:saved});",
        """if(name==='get_codex_state'){ready=true;return reply({...state,language:saved});}
        if(name==='delete_monitor_chat'){
          requests.push(args);
          return reply({confirmation:'test',native:true,executor:'dsh',count:2,owners:['CHAT-A','CHAT-B'],independent_worktrees:1});
        }
        if(name==='get_monitor_text'){
          if(args.dispatch_id!=='jobB'||args.field!=='question:q')throw Error('wrong question');
          return reply({text:JSON.stringify([{id:'q',question:'FULL DETAIL',options:[{label:'OK'}]}]),next:null});
        }""")
    page += r"""
let ready=false;
const requests=[], tested=[];
state.conversation_id='';
state.supports_overview_owner=true;
state.sessions=['A','B'].map((owner,i)=>({session_id:'session-same',conversation_id:owner,dispatch_ids:['job'+owner],
  executor:'dsh',direction:'ag_to_dsh',project:'Project',project_key:'p',updated_ms:5000-i,status:'completed',
  turns:[{...turn,executor:'dsh',turn_id:'job'+owner,dispatch_id:'job'+owner,conversation_id:owner,status:'completed',worker_running:false,
    prompt:'PROMPT-'+owner,final_message:'ANSWER-'+owner,native_session_id:'session-same'}]}));
async function start(){
  for(const size of WIDTHS)for(const language of ['zh-CN','en']){
    ready=false;saved=language;
    const key=size+'/'+language;
    delete state.sessions[1].turns[0].pending_questions;
    frame.style.width=size+'px';frame.src='panel.html?dups='+size+language;
    await until(()=>ready&&doc().documentElement.lang===language,'load '+key);
    push();await until(()=>doc().querySelectorAll('.task-option[data-sid="session-same"]').length===2,'no duplicate rows '+key);
    const narrow=size<=780;
    const getB=()=>[...doc().querySelectorAll(narrow?'.task-option':'.side-item')].find(x=>x.textContent.includes('PROMPT-B'));
    if(narrow&&!q('#task-picker').open)q('#task-trigger').click();
    const target=getB();
    check(target&&target.getClientRects().length,'hidden B '+key);
    target.click();
    await until(()=>q('#chat-feed').innerText.includes('ANSWER-B'),'wrong detail '+key);
    check(!q('#chat-feed').innerText.includes('ANSWER-A'),'foreign turn '+key);
    if(narrow&&!q('#task-picker').open)q('#task-trigger').click();
    const menu=getB().closest('.conversation-row').querySelector('[data-more-session]');
    check(menu.getBoundingClientRect().width>=20,'no menu '+key);
    menu.click();
    await until(()=>!q('#conversation-menu').hidden,'not open '+key);
    q('[data-menu-delete]').click();
    await until(()=>q('#delete-dialog').open&&q('[data-delete-detail]').textContent.includes('CHAT-B'),'shared warning '+key);
    const request=requests.at(-1);
    check(request.dispatch_id==='jobB' && request.session_id==='session-same' && !request.confirmation,'wrong target '+key);
    const box=q('#delete-dialog');
    check(box.textContent.includes(language==='en'?'Unchanged parallel worktrees':'并行工作树'),'worktree warning '+key);
    check(box.scrollWidth<=box.clientWidth+1,'dialog overflow '+key);
    q('[data-delete-cancel]').click();
    if(size===360||size===1000){
      state.sessions[1].turns[0].pending_questions=[{question_id:'q',attempt_id:'attempt',kind:'approval',source:'dsh_question',
        revision:1,detail_revision:'detail',notification_state:'pending',questions:[{id:'q',question:'Short preview'}]}];
      state.focus_dispatch_id='jobB';push();delete state.focus_dispatch_id;
      await until(()=>q('[data-text-field="question:q"]'),'no form link '+key);
      q('[data-text-field="question:q"]').click();
      await until(()=>q('#chat-feed').innerText.includes('FULL DETAIL'),'no full question '+key);
    }
    tested.push(key);
  }
  document.body.dataset.result='OK '+tested.join(' ');
}
start().catch(e=>{document.body.dataset.result=String(e)+' after '+tested.join(' ');});</script>""".replace('WIDTHS',json.dumps(widths))
    return exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page)


@unittest.skipUnless(chromium(), "requires Chromium")
class PanelScope(unittest.TestCase):
    def test_same_native_id_selects_only_the_clicked_conversation(self):
        widths=[360,780,781,1000]
        self.assertEqual(run(widths),'OK '+' '.join(f'{w}/{lang}' for w in widths for lang in ('zh-CN','en')))
