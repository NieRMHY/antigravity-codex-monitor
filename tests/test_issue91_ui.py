from pathlib import Path
import unittest

import test_audit_panel as audit


@unittest.skipUnless(audit.chromium(), 'requires Chromium')
class WatchPanel(unittest.TestCase):
    def test_narrow_wide_both_languages_and_controls(self):
        prefix=audit.PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;", """
  const name=data.params?.name;
  if(name==='control_dsh_watch'){
    const a=data.params.arguments;
    if(a.action==='inspect') reads.push(a.conversation_id);
    if(a.action==='inspect')return reply(data.id,{...pref,host:pref.desktop?'desktop':'',events:true,selected:true,ready:true,
      items:Array.from({length:6},(_,i)=>({id:'task'+i,label:'<img src="error">'+'a'.repeat(100),status:'completed',executor:'dsh'}))});
    calls.push(a);
    if(a.action==='settings')return reply(data.id,pref={...pref,...a.data,revision:pref.revision+1});
    if(a.action==='create')return reply(data.id,watch);
    if(hold){waiting=data.id;return}
    return reply(data.id,{});
  }
""")
        page=prefix+r"""
let calls=[],reads=[],pref,watch,hold=false,waiting;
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
  pref={policy:'normal',desktop:false,revision:0};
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
  for(const language of ['zh-CN','en'])for(const width of [320,360,1080]){
    frame.style.width=width+'px';frame.style.height='540px';
    state.language=language;pref={policy:'normal',desktop:false,revision:0};
    watch={id:'watch',revision:1,minutes:5,state:'active',host:'desktop',targets:['task0'],expires:Date.now()+7200000};
    delete state.dsh_inspection; push();
    await until(()=>!q(entry).hidden&&doc().documentElement.lang===language,'entry');
    check(q(entry).closest('#more-menu'),'no separate row');
    await hit('#more-btn');await hit(entry);
    await until(()=>q('[value="silent"]')&&q(dialog).open,'open');
    const cs=frame.contentWindow.getComputedStyle(q(dialog));
    check(cs.backgroundColor!=='rgba(0, 0, 0, 0)'&&cs.borderLeftWidth!==undefined,'opaque');
    await hit('[name=iw-policy][value=silent]');await hit(op('settings'));
    await until(()=>pref.policy==='silent'&&q('[name=iw-policy][value=silent]')?.checked,'saved');
    await hit('#inspection-dialog nav button:nth-child(2)');await hit(op('enable'));
    await until(()=>q('.iw-list input'),'picker');
    check(!q(dialog+' img')&&q(dialog).textContent.includes('<img'),'plain text only');
    const inputs=doc().querySelectorAll('.iw-list input');for(const el of inputs)el.click();
    check(inputs[5].disabled && inputs[0].checked,'limit');
    const fields=doc().querySelectorAll('#iw-content input[type=number]');
    fields[0].value=4;fields[0].dispatchEvent(new Event('input'));check(q(op('create')).disabled,'limits');
    fields[0].value=10;fields[0].dispatchEvent(new Event('input'));
    push();await wait(80);check(fields[0].isConnected&&fields[0].value==='10','draft intact');
    check(q('#iw-content').scrollWidth<=q('#iw-content').clientWidth+1&&q(dialog).getBoundingClientRect().right<=width+1,'layout '+width);
    await hit('.iw-options summary');await hit('#iw-extended');await hit('#iw-progress');await hit('#iw-supervise');
    inputs[5].click();check(inputs[5].checked,'extended targets');
    for(const [selector,value] of [['#iw-review','Detect repeated failures'],['#iw-logs','/local/run.log\n/local/train.csv']]){
      const elem=q(selector);elem.value=value;elem.dispatchEvent(new Event('input'));
    }
    check(q('#iw-content').scrollWidth<=q('#iw-content').clientWidth+1,'advanced overflow');
    await hit(op('create'));await until(()=>calls.at(-1)?.action==='create','create sent');
    const opts=calls.at(-1).data;
    check(opts.extended&&opts.include_progress&&opts.response==='supervise'&&opts.review==='Detect repeated failures'&&opts.logs.length===2,'scope');
    check(calls.at(-1).data.dispatches.length===6 && calls.at(-1).data.interval_minutes===10,'request');
    state.dsh_inspection={watch,preferences:pref,alerts:[{dispatch:'job',severity:'error',state:'delivered',created:Date.now(),
        body:'<img src="error">'+'x'.repeat(500),repeats:2}]};push();await wait(80);
    for(const action of ['edit','pause','resume','stop']){
      await hit(op(action));
      if(action==='edit')await hit(op('update'));
      await until(()=>calls.at(-1)?.action===(action==='edit'?'update':action),'control '+action);
      const a=calls.at(-1);
      check(a.conversation_id==='chat' && a.watch_id==='watch' && a.watch_revision===watch.revision,'scope');
      watch.revision++;watch.state=action==='pause'?'paused':action==='stop'?'stopped':'active';push();await wait(80);
    }
    check(!q(op('stop')),'stopped');
    await hit('#inspection-dialog nav button:nth-child(3)');
    check(!q(dialog+' img') && q(dialog).textContent.includes('<img'),'inert evidence');
    check(q(dialog).textContent.includes(language==='en'?'Host accepted':'宿主已接收'),'translation');
    await hit('#iw-close');check(!q(dialog).open,'close');
    watch.state='active';push();await wait(80);
    await hit('#more-btn');await hit(entry);await hit('#inspection-dialog nav button:nth-child(2)');
    hold=true;waiting=null;await hit(op('pause'));await until(()=>waiting,'pending');
    await hit('#iw-close');check(!q(dialog).open,'close while busy');
    hold=false;reply(waiting,{});await wait(40);
    check(!q(dialog).open&&!q(dialog).textContent.includes('<img'),'cleared');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(audit.exercise_panel(Path(__file__).resolve().parents[1]/'plugin/ui/app.html',page),'passed')
