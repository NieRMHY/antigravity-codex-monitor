// Drive the packaged, top-level browser view. No MCP or user browser profile.
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const {chromium}=require('playwright-core');
const html=readFileSync(join(__dirname,'../plugin/ui/app.html'),'utf8');
const endpoint='/api/dsh/schedules';
const op=k=>'#inspection-dialog [data-operation="'+k+'"]';

async function hit(el) {
  await el.waitFor({state:'visible'});
  await el.scrollIntoViewIfNeeded();
  await el.focus();
  assert(await el.evaluate(b=>{
    const r=b.getBoundingClientRect();
    return !b.disabled && document.activeElement===b && r.left>=-1 && r.right<=innerWidth+1 &&
      r.height>=18 && b.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
  }),'obscured or disabled '+el);
  await el.press('Enter');
}
async function task(page,width,sid) {
  if(width<=780)await page.locator('#mt-heading:visible,#single-heading:visible').click();
  const more=page.locator((width<=780?'#task-options':'#side-list')+' [data-more-session="'+sid+'"]');
  await hit(more);
  await hit(page.locator('#menu-watch-task'));
}
async function matrix(page,width,language,theme){
  const en=language==='en', q=sel=>page.locator(sel);
  const row=chat=>{
    const sid='session-'+chat;
    const turn={turn_id:chat,dispatch_id:chat,conversation_id:chat,executor:'dsh',native_session_id:sid,
      prompt:'Long title 标题 '.repeat(40),status:'completed',events:[],files:[],final_message:'Done',started_ms:Date.now()};
    return {session_id:sid,dispatch_ids:[chat],conversation_id:chat,executor:'dsh',status:'completed',
      turns:[turn],cwd:'/repo',project:'Project'};
  };
  const state={language,conversation_id:'alpha',history_version:3,sessions:[row('alpha'),row('beta')],
    chat_tokens:{alpha:'first',beta:'second',peer:'not-a-task'},chat_titles:{alpha:'Alpha',beta:'Beta 超长对话'.repeat(60)}};
  const policy={stamp:'1.2.3',allowed:true,choices:['inherit','allow','inherit'],source:'chat'};
  const plan={id:'task',title:'Schedule 定时'.repeat(60),modified:'v1',status:'active',kind:'this_session',
    execution:'running',turn_key:'round-1',report_revision:0,report:false,prompt:'check',rule:'FREQ=DAILY',
    history:[{host:'sdk',native:'original',state:'current',modified:'2026-01-01'}]};
  const session={sid:'session-beta',preset:'standard',host:'sdk',online:true,policy,pending:['pending-key'],plans:[plan]};
  const draft={id:'draft',state:'draft',host:'sdk',minutes:15,revision:2,targets:['target-1'],logs:[],expires:Date.now()+600000};
  const data={sessions:[{...session,sid:'another',plans:[],pending:[]},session],policy,migrations:[draft]};
  let fail='', version=1, block;
  const posts=[];
  await page.unrouteAll({behavior:'wait'});
  await page.route('**/*',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    if(path==='/'){
      const init='<script>localStorage.setItem("ag_cx_theme",'+JSON.stringify(theme)+');window.__INITIAL_STATE__='+JSON.stringify(state)+'</script>';
      return route.fulfill({contentType:'text/html',body:html.replace('<head>','<head>'+init)});
    }
    if(req.method()==='POST'){
      const body=req.postDataJSON(),d=body.data;
      posts.push({path,body,header:req.headers()['x-monitor-action']});
      if(block)await block;
      if(fail)return route.fulfill({status:400,json:{error:fail}});
      switch(d.operation){
        case 'pause_and_stop':plan.execution='aborted';delete plan.turn_key;
        case 'pause':plan.status='paused';break;
        case 'resume':plan.status='active';break;
        case 'report':plan.report=d.enabled;plan.report_revision++;break;
        case 'delete':session.plans=[];break;
        case 'update':plan.prompt=d.prompt;plan.rule=d.rule;plan.kind=d.target||plan.kind;break;
        case 'review':session.pending=[];break;
        case 'edit_draft':draft.minutes=d.minutes;draft.revision++;break;
        case 'convert':data.migrations=[];break;
      }
      if(d.modified && d.operation!=='report')plan.modified='v'+(++version);
      return route.fulfill({json:body.conversation_id==='alpha'?{sessions:[],policy}:data});
    }
    return route.fulfill({json:path==='/api/state'?state:{}});
  });
  await page.setViewportSize({width,height:680});
  await page.goto('http://127.0.0.1/');
  await page.waitForFunction(([lang,mode])=>document.documentElement.lang===lang &&
    document.documentElement.dataset.theme===mode,[language,theme]);
  const title=en?'Schedules':'定时管理';
  await hit(q('#more-btn'));
  assert.equal(await q('#inspection-entry span').textContent(),title);
  await hit(q('#inspection-entry'));
  await q('#iw-content .iw-empty').waitFor();
  assert.equal(posts[0].body.conversation_id,'alpha');
  assert.equal(posts[0].body.chat_token,'first');
  await page.keyboard.press('Escape');
  await task(page,width,'session-beta');
  await q(op('schedule-pause-stop')).waitFor();
  assert.equal(await q('#inspection-title').textContent(),title);
  assert.equal(await q('#iw-owner').getAttribute('title'),'beta');
  assert.equal(await q('#inspection-dialog nav').isVisible(),false);
  assert.equal(await q('#iw-content [data-scope],#iw-content [data-operation="project-messages"]').count(),0);
  assert.equal(await q('#iw-content').evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
  const action=async(name,operation,extra={},double=false)=>{
    const n=posts.length, el=q(op(name));
    const previous=await el.elementHandle();
    if(double){
      let release;block=new Promise(resolve=>release=resolve);
      await el.evaluate(b=>{b.click();b.click()});
      await page.waitForFunction(()=>document.querySelector('[data-operation="schedule-pause"]').disabled);
      release();block=null;
    }else await hit(el);
    await page.waitForFunction(b=>!b.isConnected,previous);
    assert.equal(posts.length,n+1);
    assert.deepEqual(posts.at(-1).body.data,{operation,...extra});
    await previous.evaluate(b=>b.click()); // detached controls cannot act on a newer state
  };
  const target=()=>({sid:session.sid,id:plan.id,modified:plan.modified});
  await action('refresh-plans','inspect');
  await hit(q('[data-key="task-hosts"] > summary'));
  assert((await q('[data-key="task-hosts"]').innerText()).includes('original'));
  await action('review-creation','review',{sid:session.sid,key:'pending-key'});
  await action('schedule-report','report',{...target(),enabled:true,revision:0,stamp:policy.stamp});
  await action('schedule-report','report',{...target(),enabled:false,revision:1,stamp:policy.stamp});
  await action('schedule-pause-stop','pause_and_stop',{...target(),turn_key:'round-1'});
  await action('schedule-resume','resume',target());
  await action('schedule-pause','pause',target(),true);
  await action('schedule-resume','resume',target());
  await hit(q('[data-key="task"] > summary'));
  const edit=q('[data-key="task"]');
  await edit.locator('textarea').first().fill('Revised 复查');
  await edit.locator('textarea').last().fill('FREQ=WEEKLY');
  await hit(edit.locator('.field-picker'));
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  assert.equal(await edit.locator('select').inputValue(),'new_once');
  await action('schedule-update','update',{...target(),prompt:'Revised 复查',rule:'FREQ=WEEKLY',target:'new_once'});
  await hit(q('[data-key="draft"] > summary'));
  await q('[data-key="draft"] input[type=number]').fill('30');
  await action('edit-draft','edit_draft',{id:'draft',minutes:30,review:'',keep:[0],revision:2});
  await action('convert','convert',{id:'draft',revision:3});
  fail='DSH notification authorization declined.';
  await action('schedule-delete','delete',target());
  assert((await q('#iw-status').textContent()).includes(en?'Cancelled':'已取消'));
  fail='Refresh schedules.';
  await action('schedule-delete','delete',target());
  assert((await q('#iw-status').textContent()).includes(en?'Unconfirmed':'未确认'));
  assert.equal(await q(op('schedule-delete')).count(),0);
  fail='';
  await hit(q('#iw-actions button'));
  await q(op('schedule-delete')).waitFor();
  await action('schedule-delete','delete',target());
  assert.equal(await q(op('schedule-delete')).count(),0);
  await hit(q('#iw-close'));
  for(const {path,body,header} of posts.slice(1)){
    assert.equal(path,endpoint);assert.equal(header,'schedules');
    assert.equal(body.conversation_id,'beta');assert.equal(body.chat_token,'second');
  }
  if(width===1080 && theme==='light'){
    // A late response from the closed task must never replace another chat's controls.
    let release;
    block=new Promise(resolve=>release=resolve);
    const loading=page.waitForRequest(r=>r.url().endsWith(endpoint));
    const arriving=page.waitForResponse(r=>r.url().endsWith(endpoint) && r.request().postDataJSON().conversation_id==='beta');
    await task(page,width,'session-beta');
    await loading;
    block=null;
    await hit(q('#iw-close'));
    await hit(q('#more-btn'));
    await hit(q('#inspection-entry'));
    await q('#iw-content .iw-empty').waitFor();
    release();
    await (await arriving).finished();
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    assert.equal(await q('#iw-owner').getAttribute('title'),'alpha');
    assert(await q('#iw-content .iw-empty').isVisible());
    delete state.chat_tokens.alpha;
    await q('#inspection-dialog').waitFor({state:'hidden',timeout:18000});
    assert.equal(await q('#inspection-entry').evaluate(el=>el.hidden),true);
    console.log('PASS',language,'late response isolated, revoked token closes dialog');
  }
}

async function native(page,origin,sid,role){
  assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
  const width=role==='desktop'?360:1080;
  await page.setViewportSize({width,height:680});
  const inflight=new Set();
  let finished=false;
  page.on('requestfinished',r=>inflight.delete(r));
  page.on('requestfailed',r=>inflight.delete(r));
  await page.route('**/*',route=>{
    const url=new URL(route.request().url());
    if(url.origin!==origin)return route.abort();
    if(url.pathname==='/api/state'){
      if(finished)return route.fulfill({json:{changed:false}});
      inflight.add(route.request());
    }
    if(['/',endpoint,'/api/state','/api/session'].includes(url.pathname))return route.continue();
    return route.fulfill({json:{}});
  });
  const q=s=>page.locator(s);
  const response=()=>page.waitForResponse(r=>r.url()===origin+endpoint);
  await page.goto(origin+'/');
  await q('#inspection-entry:not([hidden])').waitFor({state:'attached'});
  const initial=response();
  await task(page,width,sid);
  const read=async res=>{
    const body=await res.json();
    assert.equal(res.status(),200,body.error);
    assert.equal(body.sessions.length,1);
    assert.equal(body.sessions[0].sid,sid);
    assert.equal(body.sessions[0].host,role);
    return body.sessions[0].plans[0];
  };
  let plan=await read(await initial);
  assert(plan.turn_key);
  const change=async(name,denied=false)=>{
    const el=q(op(name)), previous=await el.elementHandle(), pending=response();
    await hit(el);
    const res=await pending;
    await page.waitForFunction(b=>!b.isConnected,previous);
    if(denied){
      assert.equal(res.status(),400);
      assert.match((await res.json()).error,/declined/);
    }else plan=await read(res);
    console.log('PASS',role,name,denied?'declined':plan?.status||'deleted');
  };
  await change('schedule-pause-stop');
  assert.equal(plan.execution,'aborted');assert.equal(plan.status,'paused');
  await change('schedule-delete',true);
  await change('refresh-plans');
  assert.equal(plan.status,'paused');
  await change('schedule-resume');
  assert.equal(plan.status,'active');
  await change('schedule-report');assert.equal(plan.report,true);
  await change('schedule-report');assert.equal(plan.report,false);
  await hit(q('section.iw-session > details').last().locator('summary'));
  await q('section.iw-session textarea').first().fill('Verified browser edit');
  const rule=q('section.iw-session textarea').last();
  const revised=(await rule.inputValue()).replace('INTERVAL=30','INTERVAL=40');
  assert(revised.includes('INTERVAL=40'));
  await rule.fill(revised);
  await change('schedule-update');assert.equal(plan.prompt,'Verified browser edit');
  assert(plan.rule.includes('INTERVAL=40'));
  await change('schedule-pause');assert.equal(plan.status,'paused');
  await change('schedule-resume');assert.equal(plan.status,'active');
  await change('schedule-delete');assert.equal(plan,undefined);
  // Wait for data already requested by the panel before closing the HTTP client.
  finished=true;
  await Promise.all([...inflight].map(async req=>(await req.response())?.finished()));
}

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH,
    args:['--disable-background-networking','--no-proxy-server']});
  try{
    const page=await browser.newPage({serviceWorkers:'block',reducedMotion:'reduce'});
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(8000);
    if(process.argv[2]){
      await native(page,...process.argv.slice(2));
      assert.deepEqual(errors,[]);
      return;
    }
    for(const language of ['zh-CN','en'])for(const theme of ['light','dark']){
      for(const width of [360,1080,320,330,331,480,481,780,781]){
        try{await matrix(page,width,language,theme)}
        catch(error){
          console.error('FAIL',language,theme,width,errors,await page.locator('#iw-status').textContent());throw error;
        }
      }
      console.log('PASS',language,theme,'9 widths, toolbar, unselected row, keyboard, all schedule actions, stale and denied');
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
