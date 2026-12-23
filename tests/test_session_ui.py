"""Click through the actual packaged panel in Chromium, with a fake MCP transport."""
from pathlib import Path
import unittest

import test_audit_panel as audit


@unittest.skipUnless(audit.chromium(), 'requires Chromium')
class SessionPanel(unittest.TestCase):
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
    const r=el.getBoundingClientRect();
    check(r.left>=0&&r.right<=frame.clientWidth+.5&&el.contains(doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2)),
       'blocked '+s+' at '+frame.clientWidth+' '+r.left+'/'+r.right);
    el.click();
  };
  const write=async (s,what)=>{
    const n=writes.length;await hit(op(s));await until(()=>writes.length>n,what);
    await wait(50);check(writes.at(-1).operation===what,'expected '+what);
  };
  for(const language of ['zh-CN','en'])for(const width of [320,360,480,481,780,781,1080]){
    frame.style.width=width+'px';frame.style.height='540px';
    policy={choices:['inherit','inherit','inherit'],source:'',response:'diagnose',allowed:false,stamp:'0.0.0'};
    plan={id:'schedule-1',title:'<img src=invalid>'+'a'.repeat(150),prompt:'test',rule:'RRULE:COUNT=5',status:'active',modified:'version1'};
    automation={policy,sessions:[{sid:'session-a',host:'sdk',preset:'ptc',tools:'program',online:true,policy,plans:[plan],pending:['attempt']}],
      notices:[{id:'n',state:'queued',body:'<img src=invalid>',created:Date.now(),repeats:0,sid:'session-a'}]};
    state.language=language;push();await wait(80);
    await until(()=>doc().documentElement.lang===language,'language');
    await hit('#more-btn');await hit('#inspection-entry');await hit(op('schedules'));
    await hit('details[data-key=defaults] summary');
    await write('policy-chat','policy');check(writes.at(-1).scope==='chat','chat');
    await write('policy-global','policy');check(writes.at(-1).scope==='global','global');
    await hit('details[data-key=session-a] summary');
    await write('review-creation','review');
    check(writes.at(-1).key==='attempt'&&writes.at(-1).sid==='session-a','review ownership');
    for(const value of ['allow','deny','inherit']){
      const picker=q('select[data-scope=session]');picker.value=value;picker.onchange();
      await write('policy-session','policy');
      check(writes.at(-1).choice===value&&writes.at(-1).sid==='session-a','session');
    }
    check(!q('#iw-content img'),'unsafe title');
    await hit('details[data-key=schedule-1] summary');
    q('details[data-key=schedule-1] textarea').value='new instructions';
    await write('schedule-update','update');
    check(writes.at(-1).prompt==='new instructions'&&writes.at(-1).modified==='version1','version');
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
