"""Exercise the loading dialog through the real panel's host messages."""
from html.parser import HTMLParser
import unittest

from test_audit_panel import exercise_panel
from test_language import PAGE, ROOT
from test_multitask_ui import chromium

SETUP = PAGE.split("async function start(){", 1)[0].replace(
    "if(name==='check_monitor_update')return", "if(name==='check_monitor_update')checks++;if(name==='check_monitor_update')return")
DIALOG = r'''
let checks=0, copied='';
async function start(){
  state.runtime={installed_version:'2.8.15',tool_loading:{status:'config_only',mode:'recommended',
    eager:['open_codex_monitor','continue_monitor_dispatch'],lazy:['open_codex_monitor_batch','get_dispatch_status',
      'set_monitor_executor','reply_to_monitor_question','steer_monitor_dispatch','cancel_monitor_dispatch',
      'list_codex_models','list_dsh_workspaces','manage_dsh_workspace','list_codex_sessions','list_dsh_sessions',
      'read_session','notify_conversation','future_tool','respond_to_dsh_delegation'],
    disabled:['list_dsh_models'],migrated:true,undo_available:true}};
  frame.src='panel.html';
  await until(()=>q('textarea[data-editor]'),'task');
  Object.defineProperty(frame.contentWindow.navigator,'clipboard',{value:{writeText:async s=>{copied=s;}}});
  for (let lang of ['zh-CN','en']){
    if(lang==='en')await change(lang);
    for(let width of [320,344,345,346,360,390,391,424,425,480,481,780,781,1050,1051,1080]){
      frame.style.width=width+'px'; await wait(40);
      const label=lang+width, old=checks;
      const key=(el,key)=>el.dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{key,bubbles:true}));
      const more=q('#more-btn'), item=q('#menu-tools');
      check(more.getBoundingClientRect().width,'hidden menu '+label);
      more.focus();key(more,'ArrowDown');
      check(item.getBoundingClientRect().width,'hidden entry '+label);
      for(let i=0;i<20&&doc().activeElement!==item;i++)key(doc().activeElement,'ArrowDown');
      check(doc().activeElement===item,'keyboard '+label);
      item.click();
      const dialog=q('#tools-dialog');
      check(dialog.open&&q('#more-menu').hidden,'open '+label);
      check(dialog.querySelector('#tools-loading-title').textContent===(lang==='en'?'Tool loading and recovery':'工具加载与恢复'),'title '+label);
      dialog.getAnimations().forEach(a=>a.finish());
      const visible = selector=>{
        const el=q(selector),r=el.getBoundingClientRect();
        check(r.width && r.left>=0 && r.right<=width+1 && r.bottom<=700 &&
          el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),selector+' covered '+label);
      };
      const fits = ()=>{
        check(dialog.scrollWidth<=dialog.clientWidth+1&&dialog.getBoundingClientRect().right<=width,'overflow '+label);
        for(const el of dialog.querySelectorAll('#tools-list, .tl-cmd, .tl-foot, #tools-tabs, button, .tl-words')){
          check(el.scrollWidth<=el.clientWidth+1,'clipped '+(el.id||el.className)+' '+label);
        }
      };
      check(q('#tools-eager b').textContent==='2'&&q('#tools-lazy b').textContent==='15'&&
        q('#tools-disabled b').textContent==='1'&&!q('#tools-migration').hidden,'preferences '+label);
      check(q('#tools-list h3').textContent===(lang==='en'?'Start a task':'发起派单'),'localized tool '+label);
      fits();visible('#tools-recover');visible('#tools-lazy');visible('#tools-close');
      key(q('#tools-eager'),'ArrowRight');
      const list=q('#tools-list');
      check(doc().activeElement===q('#tools-lazy')&&list.querySelectorAll('code').length===15&&
        list.scrollHeight>list.clientHeight,'group keyboard and scroll '+label);
      list.scrollTop=list.scrollHeight;
      const last=list.lastElementChild;
      check(last.querySelector('code').innerText==='respond_to_dsh_delegation','names '+label);
      fits();visible('#tools-list .tl-row:last-child button');
      last.querySelector('button').click();
      check(copied==='respond_to_dsh_delegation','tool copy '+label);
      q('#tools-disabled').click();
      check(list.querySelector('code').textContent==='list_dsh_models'&&
        list.querySelector('h3').textContent===(lang==='en'?'List DSH models':'查看 DSH 模型'),'disabled '+label);
      check(q('#tools-status').textContent.includes(lang==='en'?'cannot enable':'不会解除'),'restriction '+label);
      q('#tools-recover').click();
      check(doc().activeElement===q('#tools-back')&&!q('#tools-guide').hidden,'guide focus '+label);
      fits();visible('#tools-copy');visible('#tools-back');visible('#tools-preview button');
      q('#tools-preview button').click();
      check(copied==='python install.py tools --mode lazy','single preview '+label);
      q('#tools-hint summary').click();
      check(!q('#tools-undo').hidden&&q('#tools-hint').textContent.includes('--apply'),'instructions '+label);
      q('#tools-rollback button').click();
      check(copied==='python install.py tools --undo','undo preview '+label);
      copied='';q('#tools-copy').click();await wait(1);
      check(copied==='python install.py doctor --host\npython install.py tools --mode lazy','copy '+label);
      q('#tools-back').click();
      check(q('#tools-disabled').getAttribute('aria-selected')==='true'&&
        doc().activeElement===q('#tools-recover'),'back '+label);
      q('#tools-close').click();check(!dialog.open&&old===checks,'close or extra network check '+label);
    }
  }
  q('#more-btn').click();q('#menu-tools').click();
  state.runtime.tool_loading={status:'config_only',mode:'lazy',eager:[],lazy:['open_codex_monitor'],disabled:[]};
  push();await until(()=>q('#tools-lazy b').textContent==='1','live counts');
  q('#tools-disabled').click();
  check(q('#tools-list .tl-empty').textContent.includes('No disabled tools'),'empty disabled');
  q('#tools-recover').click();
  check(q('#tools-undo').hidden&&!q('#tools-hint').textContent.includes('--undo'),'no rollback');
  q('#tools-copy').click();
  check(copied.endsWith('--mode recommended'),'recommended preview');
  q('#tools-back').click();
  state.runtime={installed_version:'2.8.15',tool_loading:{status:'invalid'}};
  push();
  await until(()=>q('#tools-details').hidden,'stale configuration');
  check(!q('#tools-list').textContent&&q('#tools-migration').hidden,'stale names');
  q('#tools-recover').click();
  frame.contentWindow.navigator.clipboard.writeText=async()=>{throw Error('denied')};
  q('#tools-doctor button').click();await wait(1);
  check(frame.contentWindow.getSelection().toString()==='python install.py doctor --host','single fallback');
  q('#tools-copy').click();
  await until(()=>frame.contentWindow.getSelection().toString().includes('--mode recommended'),'manual copy');
  check(writes.join()==='set_monitor_language','unexpected action '+writes.join());
  document.body.dataset.result='passed';
}
start().catch(e=>{document.body.dataset.result=e.message;});
</script>'''


class ShellMarkup(unittest.TestCase):
    def test_bundled_ids_are_unique(self):
        ids = []
        class Shell(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if "id" in dict(attrs):
                    ids.append(dict(attrs)["id"])
        Shell().feed((ROOT/"plugin/ui/app.html").read_text(encoding="utf-8"))
        self.assertIn("tools-loading-title", ids)
        self.assertIn("tools-title", ids)
        self.assertEqual(len(ids), len(set(ids)), {key for key in ids if ids.count(key) > 1})


@unittest.skipUnless(chromium(), "requires Chromium")
class ToolLoadingDialog(unittest.TestCase):
    def test_local_summary_copy_language_and_keyboard(self):
        self.assertEqual(exercise_panel(ROOT/"plugin/ui/app.html", SETUP+DIALOG), "passed")
