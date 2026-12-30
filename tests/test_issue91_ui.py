from pathlib import Path
import unittest

import test_audit_panel as audit


@unittest.skipUnless(audit.chromium(), 'requires Chromium')
class NoticePanel(unittest.TestCase):
    def test_narrow_wide_both_languages_and_controls(self):
        prefix=audit.PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='control_dsh_watch'){
    const a=data.params.arguments;
    if(a.action==='inspect') reads.push(a.conversation_id);
    if(a.action==='inspect')return reply(data.id,{...pref,events:true,automation:{
      policy:{choices:['inherit','inherit','inherit']},sessions:[],failures:[{code:'invalid_delivery',updated:Date.now(),count:1,sid:'sid'}],
      notices:[{id:'notice',sid:'sid',state:'delivered',created:Date.now(),body:'<img src=bad>',length:4002,repeats:1}]}});
    calls.push(a);
    if(a.action==='settings')return reply(data.id,pref={...pref,...a.data,revision:pref.revision+1});

    if(hold){waiting=data.id;return}
    return reply(data.id,{id:'notice',page:a.data.page,length:4002,message:a.data.page?'尾🌧':'🌧'.repeat(4000)});
  }
""")
        page=prefix+r"""
let calls=[],reads=[],pref,hold=false,waiting;
async function run(){
  frame.src='panel.html';
  await until(()=>q('#chat-feed .round-pair'),'initial panel'); push();
  const entry='#inspection-entry', dialog='#inspection-dialog';
  const op=a=>'[data-operation="'+a+'"]';
  const hit=async selector=>{
    await until(()=>q(selector)&&!q(selector).disabled&&q(selector).getClientRects().length,selector);
    const el=q(selector);el.scrollIntoView({block:'nearest',behavior:'instant'});
    const r=el.getBoundingClientRect(),point=doc().elementFromPoint(r.left+r.width/2,r.top+r.height/2);
    check(point===el||el.contains(point),'blocked '+selector+' '+point?.outerHTML?.slice(0,100));el.click();
  };
  const overview=sessions=>post({method:'ui/notifications/tool-result',params:{
    content:[],structuredContent:{...state,conversation_id:'',sessions}}});
  pref={policy:'normal',revision:0};
  for(const language of ['zh-CN','en'])for(const width of [320,780,781,1080]){
    frame.style.width=width+'px';frame.style.height='540px';
    state.language=language;push();
    await until(()=>doc().documentElement.lang===language,'language');
    const before=reads.length;
    overview([{...first,conversation_id:''}]);await wait(110);
    await hit('#more-btn');await hit(entry);
    check(q(dialog).open&&!q(op('switch-chat'))&&!q('[name=iw-policy]'),'standalone task');
    await hit('#iw-close');
    overview([first]);await wait(110);
    await hit('#more-btn');await hit(entry);
    check(q('#iw-content').textContent.includes('chat') && q(dialog+' nav').getClientRects().length===0,'scope preview');
    check(q(op('switch-chat')).textContent===(language==='en'?'Switch and open':'切换并打开'),'localized scope');
    await hit('#iw-close');
    check(reads.length===before && !calls.length,'no access from overview');
    await hit('#more-btn');await hit(entry);await hit(op('switch-chat'));
    await until(()=>q(dialog).open && q('[name=iw-policy]') && reads.length===before+1,'scoped settings '+width);
    check(reads.at(-1)==='chat'&&!calls.length,'only inspect intended chat');
    await hit('#iw-close');
  }
  for(const language of ['zh-CN','en'])for(const width of [320,330,331,360,480,481,780,781,1080]){
    frame.style.width=width+'px';frame.style.height='540px';
    state.language=language;pref={policy:'normal',revision:0};
    delete state.dsh_inspection; push();
    await until(()=>!q(entry).hidden&&doc().documentElement.lang===language,'entry');
    check(q(entry).closest('#more-menu'),'no separate row');
    await hit('#more-btn');await hit(entry);
    await until(()=>q('[value="silent"]')&&q(dialog).open,'open');
    const cs=frame.contentWindow.getComputedStyle(q(dialog));
    check(cs.backgroundColor!=='rgba(0, 0, 0, 0)'&&cs.borderLeftWidth!==undefined,'opaque');
    await hit('[name=iw-policy][value=silent]');await hit(op('settings'));
    await until(()=>pref.policy==='silent'&&q('[name=iw-policy][value=silent]')?.checked,'saved');
    await hit('#inspection-dialog nav button:nth-child(3)');
    check(!q(dialog+' img') && q(dialog).textContent.includes('<img'),'inert evidence');
    check(q(dialog).textContent.includes(language==='en'?'Host accepted':'宿主已接收'),'translation');
    await hit('details[data-key=notice] summary');
    await hit(op('notice-full'));await until(()=>q(op('notice-next')),'next');
    await hit(op('notice-next'));await until(()=>q('#iw-content').textContent.includes('尾🌧'),'last');
    check(q('#iw-content').scrollWidth<=q('#iw-content').clientWidth+1,'overflow');
    hold=true;waiting=null;await hit(op('notice-prev'));await until(()=>waiting,'pending');
    await hit('#iw-close');check(!q(dialog).open,'close while busy');
    hold=false;reply(waiting,{});await wait(40);
    check(!q(dialog).open&&!q(dialog).textContent.includes('<img'),'cleared');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page),'passed')
