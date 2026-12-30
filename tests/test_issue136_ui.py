"""Live, non-selected cards in the shipped MCP app."""
import unittest
from test_issue128_ui import PREFIX, END, PANEL, chromium, exercise_panel


@unittest.skipUnless(chromium(), "requires Chromium")
class LiveBatchPanel(unittest.TestCase):
    def test_parallel_receipt_arrival_and_activity(self):
        prefix = PREFIX.replace("  return s;\n}\nfunction makePage",r"""
  s.turns=[t];s.dispatch_ids=[t.dispatch_id];s.history_preview=false;
  t.status=s.status='running';t.final_message='';t.prompt='task '+i;
  t.events=[];delete t.prompt_revision;
  if(i===1)t.activity_preview={kind:'commentary',text:'LIVE-'+generation};
  else if(i===2)t.events=[{kind:'command',cmd:'check-'+generation,output:'',exit_code:generation?1:null}];
  else if(i===3)t.events=[{kind:'file_change',changes:[{kind:'edit',path:'file-'+generation+'.py',diff:''}]}];
  else if(i===4)t.launch_state=generation?'starting':'queued';
  else t.events=[{kind:'commentary',text:'card '+i+' @'+generation}];
  return s;
}
function makePage""").replace("deck_status_counts:{completed:count}","deck_status_counts:{running:count}")
        prefix=prefix.replace("requests.push(args.history_page);",r"""
    requests.push(args.history_page);
    if(args.conversation_id!=='chat'){
      return reply(data.id,{sessions:[],conversation_id:'',history_version:3,language:state.language});
    }
""")
        page=prefix+r"""
let generation=0;
count=38;
function notify(){
  post({method:'ui/notifications/tool-result',params:{content:[],structuredContent:{
    result_kind:'dispatch_batch',conversation_id:'chat',batch_id:'b',items:[{dispatch_id:'s0'}]}}});
}
async function run(){
  const cards=()=>qa('.mt-card');
  const activity=i=>q('.mt-card[data-sid="s'+i+'"] .mt-activity')?.textContent||'';
  for(const lang of ['zh-CN','en'])for(const width of [320,360,780,781,1080]){
    generation=0;
    frame.style.width=width+'px';frame.style.height='820px';state.language=lang;
    await new Promise(done=>{frame.onload=done;frame.src='panel.html?width='+width+'&lang='+lang});
    await wait(120);notify();
    const label=lang+width;
    try {await until(()=>cards().length===38&&activity(1).includes('LIVE-0')&&doc().documentElement.lang===lang,'receipt '+label);} catch(e){throw Error([label,cards().length,activity(1),requests.length,doc().documentElement.lang,q('#chat-feed')?.textContent.slice(0,50)].join('/'))}
    check(activity(4).includes(lang==='en'?'Queued':'等待启动'),'queue '+label);
    q('#mt-expand-btn').click();
    check(cards().at(-1).offsetHeight>0,'expanded '+label);
    const prior=requests.length;
    generation=1;
    for(let i=0;i<38;i++)notify();
    await until(()=>activity(1).includes('LIVE-1')&&activity(2).includes('check-1')&&activity(3).includes('file-1.py')
       &&activity(37).includes('@1'),'activity '+label+' '+activity(1));
    check(requests.length-prior<=3,'poll burst '+label);
    check(activity(4).includes(lang==='en'?'Starting':'正在启动'),'starting '+label);
    check(q('#chat-feed').textContent.includes('task 0'),'focus '+label);
    q('.mt-card[data-sid="s1"]').click();
    await until(()=>q('#chat-feed').textContent.includes('task 1'),'select '+label);
    generation=2;
    await until(()=>activity(0).includes('@2')&&activity(37).includes('@2'),'poll '+label);
    check(q('#chat-feed').textContent.includes('task 1'),'selection changed '+label);
  }
}
"""+END
        self.assertEqual(exercise_panel(PANEL,page),"passed")
