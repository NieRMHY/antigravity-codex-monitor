"""Exercise the actual bundled panel and the app-only tool protocol."""
from pathlib import Path
import unittest

from test_audit_panel import PAGE, chromium, exercise_panel

PANEL = Path(__file__).resolve().parents[1]/"plugin/ui/app.html"
PREFIX = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", r"""
  const name=data.params?.name;
  const args=data.params?.arguments;
  if(name==='get_monitor_text'){
    reads++;
    if(hold){release=()=>reply(data.id,{text:body,next:null});return}
    if(broken && args.start){broken=false;return post({id:data.id,result:{isError:true,content:[]}})}
    return reply(data.id,args.start ? {text:body.slice(4),next:null} : {text:body.slice(0,4),next:3});
  }
  if(name==='get_codex_state'){
    requests.push(args.history_page);
    if(failCurrent && !args.detail_executor)return post({id:data.id,result:{isError:true,content:[]}});
    if(unchanged && !args.detail_executor)return reply(data.id,{changed:false,fingerprint:'stable'});
    if(failPoll && args.history_page===1)return post({id:data.id,result:{isError:true,content:[]}});
    const result=makePage(args.history_page||0);
    if(args.detail_executor){
      const s=task(Number(args.session_id.slice(1)));s.history_preview=false;
      return reply(data.id,{detail_only:true,sessions:[s]});
    }
    if(delay && args.history_page===1){late=()=>reply(data.id,result);return}
    return reply(data.id,result);
  }
""") + r"""
const qa=s=>Array.from(doc().querySelectorAll(s));
const body='首🙂行\n    代码\n'+'长'.repeat(4500)+'<script>尾';
let requests=[],reads=0, hold=false, release, broken=false, delay=false, late, count=123, failCurrent=false;
let preview='首🙂行', revision='v1', local='';
function task(i) {
  const s=job('s'+i,baseline-i);
  const t=s.turns[0];
  t.executor=s.executor='dsh';
  t.status=s.status='completed';
  t.final_message='answer '+i;
  t.prompt='task '+i;
  if(!i){
    t.receipt_policy='silent';t.prompt=local||preview;t.prompt_revision=local?undefined:revision;
    s.turns.push({...t,prompt:'follow-up',prompt_revision:undefined,dispatch_id:'next',turn_id:'next',receipt_policy:'normal'});
    s.dispatch_ids.push('next');
  }else s.history_preview=true;
  if (i===55 || i===99) {
    t.status=s.status='running';
    if(i===55)s.turns.push({...t,dispatch_id:'resume-55',turn_id:'resume-55',started_ms:baseline+50});
    else Object.assign(t,{dsh_external_running:true,dsh_external_started_ms:baseline+80});
  }
  return s;
}
function makePage(n){
  const rows=Array.from({length:Math.min(count-n*50,50)},(_,i)=>task(i+n*50));
  const keys=rows.map(s=>['dsh','chat',s.session_id]);
  return {...state,sessions:n?[...rows,task(0)]:rows,history_keys:keys,deck_keys:keys,
    selected_key:['dsh','chat','s0'],selected_page:0,selected_history_page:0,
    history_page:n,deck_page:n,history_total:count,deck_total:count,history_more:n<2,deck_more:n<2,
    deck_status_counts:{completed:count},list_revision:'one',supports_task_paging:true,
    supports_session_detail:true,supports_history_previews:true};
}
function pushPage(n=0){ post({method:'ui/notifications/tool-result',params:{content:[],structuredContent:makePage(n)}}); }
const toggle=()=>q('.more-prompt');
async function start(width,lang){
  frame.style.width=width+'px';frame.style.height='820px';state.language=lang;
  await new Promise(done=>{frame.onload=done;frame.src='panel.html?width='+width+'&lang='+lang});
  await until(()=>q('.round-pair')&&doc().documentElement.lang===lang,'initial render '+width);
  pushPage();await until(()=>q('#compact-scope').value==='current','bind '+width);await wait(80);
}
"""
END = r"""
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""


@unittest.skipUnless(chromium(), "requires Chromium")
class RequestAndPageUI(unittest.TestCase):
    def test_continuation_distinguishes_native_record_from_prior_model(self):
        page = PREFIX.replace("prompt:'follow-up'", """prompt:'follow-up',model_display:'DeepSeek-V4.1-Flash',
            model_inherited:true,effort:'low',dispatcher_model:'gemini-4-neon',dispatcher_effort:'xhigh'""") + r"""
async function run(){
  for(const lang of ['zh-CN','en'])for(const width of [320,360,780,781,1080]){
    await start(width,lang);
    const rows=qa('.round-pair');
    const label=lang==='en'?'Previous turn':'上轮记录';
    const tags=Array.from(rows.at(-1).querySelectorAll('.model-tag')).map(t=>t.textContent);
    check(tags.some(t=>t.includes('gemini-4-neon')&&t.includes('Xhigh')),'dispatcher '+tags);
    check(tags.some(t=>t.includes(label)&&t.includes('DeepSeek-V4.1-Flash')&&t.includes('Low')),'executor '+tags);
    check(!rows[0].textContent.includes(label),'first turn');
    q('#mt-expand-btn').click();
    check(doc().documentElement.scrollWidth<=width+1,'width '+width);
  }
}
""" + END
        self.assertEqual(exercise_panel(PANEL,page),"passed")

    def test_three_pagers_and_receipt_labels(self):
        page = PREFIX + r"""
async function run(){
  for(const lang of ['zh-CN','en'])for(const width of [320,360,780,781,1080]){
    count=width===320?101:123;
    await start(width,lang);
    const label=lang+width;
    const resizeErrors=[];
    frame.contentWindow.addEventListener('error', e=>{
      if(e.message?.includes('ResizeObserver loop'))resizeErrors.push(e.message);
    });
    const cards=()=>qa('.mt-card');
    const checkPage=async n=>{
      try {await until(()=>cards()[0]?.dataset.sid==='s'+n*50,'page '+n+' '+label);}
      catch(e){throw Error([e,requests,cards()[0]?.dataset.sid,q('#deck-pages').textContent].join(' / '))}
      check(q('#multi-deck-summary').textContent.includes(count),'total '+label);
      const size=Math.min(50,count-n*50);
      for(const sel of ['.mt-card','.side-item','.task-option']) {
        const ids=qa(sel).map(el=>el.dataset.sid);
        check(ids.length===size&&ids.every((id,i)=>id==='s'+(n*50+i)),sel+' IDs '+label);
      }
      check(q('#chat-feed').textContent.includes('answer 0'),'focus '+label);
      check(q('#deck-pages').getBoundingClientRect().right<=width+1,'fits '+label);
    };
    await checkPage(0);
    check(qa('.receipt-policy').map(e=>e.textContent).join('|')===(lang==='en'?'Silent receipt|Normal receipt':'静默回执|正常回执'),'labels '+label);
    q('#mt-expand-btn').click();
    check(cards().at(-1).offsetHeight>0,'expand '+label);
    q('#deck-pages [data-page="1"]').click();await checkPage(1);
    if(width<=780) q('#mt-heading').click();
    const sel=width<=780?'#task-options':'#side-list';
    const next=q(sel+' [data-page="2"]');
    check(next.offsetWidth>0,'visible next '+label);
    next.click();await checkPage(2);
    if(q('#task-picker').open) q('#mt-heading').click();
    check(cards().at(-1).dataset.sid==='s'+(count-1),'last '+label);
    q('#deck-pages [data-page="1"]').click();await checkPage(1);
    q('#deck-pages [data-page="0"]').click();await checkPage(0);
    await wait(60);
    check(!resizeErrors.length,'resize during paging '+label+' '+resizeErrors);
  }
}
""" + END
        self.assertEqual(exercise_panel(PANEL, page), "passed")

    def test_retry_after_failure_and_late_page(self):
        page = PREFIX + r"""
async function run(){
  await start(360,'zh-CN');
  const firstCard=()=>q('.mt-card')?.dataset.sid;
  const next=()=>q('#deck-pages [data-page="1"]');
  failPoll=true;next().click();
  await until(()=>q('#deck-pages [data-action="retry"]'),'visible retry');
  check(firstCard()==='s0','failed page preserved');
  failPoll=false;
  q('#deck-pages [data-action="retry"]').click();
  await until(()=>firstCard()==='s50','retry success');
  q('#deck-pages [data-page="0"]').click();
  await until(()=>firstCard()==='s0','return');
  delay=true;next().click();
  await until(()=>late,'delayed response');
  q('#mt-expand-btn').click();
  q('.mt-card[data-sid="s2"]').click();
  await until(()=>q('#chat-feed').textContent.includes('answer 2'),'detail before late page');
  late();await wait(60);
  check(firstCard()==='s0'&&q('#chat-feed').textContent.includes('answer 2'),'no stale overwrite');
}
""" + END
        self.assertEqual(exercise_panel(PANEL, page), "passed")

    def test_reconnected_poll_and_selection_supersede_failed_page(self):
        page = PREFIX + r"""
async function run(){
  const retry=()=>q('#deck-pages [data-action="retry"]');
  for(const [width,lang] of [[360,'zh-CN'],[1080,'en']]){
    await start(width,lang);
    failCurrent=true;
    q('#refresh-btn').click();
    await until(retry,'current page error');
    failCurrent=false;unchanged=true;
    await until(()=>!retry(),'unchanged poll clears the error');
    unchanged=false;failPoll=true;
    q('#deck-pages [data-page="1"]').click();
    await until(retry,'failed next page');
    failPoll=false;
    q('#mt-expand-btn').click();
    const count=requests.length;
    q('.mt-card[data-sid="s2"]').click();
    await until(()=>q('#chat-feed').textContent.includes('answer 2'),'visible task detail');
    await until(()=>requests.slice(count).includes(0),'poll visible page');
    check(!retry()&&!requests.slice(count).includes(1)&&q('.mt-card').dataset.sid==='s0','jumped after failure');
  }
}
""" + END
        self.assertEqual(exercise_panel(PANEL, page), "passed")

    def test_foreign_deck_page_does_not_follow_home(self):
        prefix = PREFIX.replace("requests.push(args.history_page);", r"""
    requests.push(args);
    if(args.all_history){
      const result=makePage(args.deck_page||0);
      const foreign=s=>{
        s.conversation_id=s.display_owner=s.turns[0].conversation_id=s.turns[0].session_owner='B';
        s.history_preview=false;return s;
      };
      if(args.browse_owner==='B'){
        result.sessions=result.sessions.map(foreign);
        result.deck_keys=result.deck_keys.map(k=>['dsh','B',k[2]]);
      }
      result.sessions.push(foreign(task(200)));
      result.history_keys=[['dsh','B','s200']];
      result.history_page=0;result.history_total=1;result.history_more=false;
      result.deck_conversation=args.browse_owner||'chat';
      return reply(data.id,result);
    }""")
        page = prefix + r"""
function scope(mode){
  const c=q('#compact-scope');c.value=mode;c.dispatchEvent(new Event('change'));
}
async function run(){
  await start(1080,'en');
  scope('all');
  await until(()=>q('.side-item[data-sid="s200"]'),'foreign task');
  q('.side-item[data-sid="s200"]').click();
  await until(()=>requests.at(-1).browse_owner==='B'&&q('#mt-heading').textContent.includes('Other'),'foreign deck');
  q('#deck-pages [data-page="1"]').click();
  await until(()=>q('.mt-card')?.dataset.sid==='s50','second page');
  scope('current');
  await until(()=>!requests.at(-1).all_history&&q('.mt-card')?.dataset.sid==='s0','home deck');
  const r=requests.at(-1);
  check(r.conversation_id==='chat'&&r.history_page===0&&r.deck_page===0&&!r.list_revision,'foreign page retained');
}
""" + END
        self.assertEqual(exercise_panel(PANEL, page), "passed")

    def test_prompt_loading_retry_and_collapse(self):
        page = PREFIX + r"""
async function run(){
  await start(360,'zh-CN');
  const full=()=>q('.prompt-full');
  for(const [length,lines,fold] of [[420,1,false],[421,1,true],[42,7,false],[42,8,true],[4000,1,true]]){
    local='x'.repeat(length)+'\nY'.repeat(lines-1);pushPage();await wait(70);
    check(!!toggle()===fold,'threshold '+length+' '+lines);
    if(fold){
      toggle().click();
      check(full()?.textContent===local && toggle().getAttribute('aria-expanded')==='true','local full');
      toggle().click();check(!full() && doc().activeElement===toggle(),'collapse');
    }
  }
  check(!reads,'local read');
  local='';preview='';revision='v2';pushPage();await wait(60);
  hold=true;toggle().click();await until(()=>release,'deferred');
  toggle().click();release();await wait(60);check(!full(),'late after collapse');
  hold=false;broken=true;preview=body.slice(0,112);revision='v3';pushPage();await wait(60);
  toggle().click();await until(()=>toggle().textContent.includes('重试'),'retry');
  check(!full(),'no partial');
  toggle().click();await until(()=>full(),'one click');
  check(full().textContent===body && !full().closest('.bubble-dispatch').querySelector('.rich-body'),'single escaped copy');
  const before=reads;
  pushPage();await wait(60);check(full()?.textContent===body,'refresh');
  toggle().click();toggle().click();check(reads===before&&full()?.textContent===body,'cache');
  local='short';pushPage();await wait(60);check(!full()&&!toggle(),'new revision');
}
""" + END
        self.assertEqual(exercise_panel(PANEL, page), "passed")
