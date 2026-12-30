// Packaged standalone panel, no app privileges. A private Chromium context
// serves every request in memory, including the state and stop endpoints.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {chromium} = require('playwright-core');
const html = readFileSync(join(__dirname,'../plugin/ui/app.html'),'utf8');

async function check(page, width, language, theme) {
  const en = language==='en';
  const token = crypto.randomUUID();
  const writes = [];
  const turn = {turn_id:'scheduled',dispatch_id:'scheduled',conversation_id:'chat',executor:'dsh',
    prompt:'Long title 标题 '.repeat(50),status:'completed',dsh_external_running:true,
    dsh_schedule_token:token,cancel_token:crypto.randomUUID(),events:[],files:[],
    final_message:'Finished',started_ms:Date.now()-10000};
  const session = {session_id:'native',dispatch_ids:['scheduled'],conversation_id:'chat',executor:'dsh',
    status:'running',turns:[turn],cwd:'/repo',project:'Project'};
  const snapshot = {language,conversation_id:'chat',history_version:3,sessions:[session]};
  await page.setViewportSize({width,height:680});
  const q = sel=>page.locator(sel);
  async function focus(locator) {
    await locator.scrollIntoViewIfNeeded();
    await locator.focus();
    assert(await locator.evaluate(el=>el===document.activeElement));
    assert(await locator.evaluate(el=>{
      const r=el.getBoundingClientRect();
      return r.left>=-1 && r.right<=innerWidth+1 && r.height>=20 &&
        el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
    }), 'obscured '+locator);
  }
  await page.unrouteAll({behavior:'wait'});
  await page.route('**/*',async route=>{
    const req=route.request(), path=new URL(req.url()).pathname;
    if(path==='/panel'){
      const init='<script>localStorage.setItem("ag_cx_theme",'+JSON.stringify(theme)+');'+
        'window.__INITIAL_STATE__='+JSON.stringify(snapshot)+'</script>';
      return route.fulfill({contentType:'text/html',body:html.replace('<head>','<head>'+init)});
    }
    if(req.method()==='POST')writes.push([path,req.postDataJSON(),req.headers()['x-monitor-action']]);
    return route.fulfill({json:path==='/api/state'?snapshot:path==='/api/dispatch/stop'?{requested:true}:{}});
  });
  const load=async()=>{
    await page.goto('http://127.0.0.1/panel');
    await page.waitForFunction(([lang,mode])=>document.documentElement.lang===lang &&
      document.documentElement.dataset.theme===mode,[language,theme]);
    assert.equal(await page.evaluate(()=>innerWidth),width);
  };
  await load();
  const summary=q('details:has(> [data-schedule-stop]) > summary');
  await focus(summary);
  await page.keyboard.press('Enter');
  const stop=q('[data-schedule-stop]');
  assert.equal(await stop.textContent(),en?'Confirm stop for this run':'确认中止当前轮次');
  await focus(stop);
  await summary.press('Enter');
  if(width<=780)await q('#mt-heading:visible,#single-heading:visible').click();
  const more=q((width<=780?'#task-options':'#side-list')+' [data-more-session="native"]');
  await focus(more);
  await page.keyboard.press('Enter');
  const menu=q('[data-menu-stop]');
  await menu.waitFor({state:'visible'});
  assert.equal(await menu.textContent(),en?'Stop current run':'中止当前轮次');
  assert.equal(await q('#schedule-stop-hint').textContent(),en?'Future runs stay scheduled.':'后续计划仍会执行。');
  assert(!await q('#inspection-entry').isVisible() && !await q('#menu-watch-task').isVisible());
  await focus(menu);
  await page.keyboard.press('Escape');
  await menu.waitFor({state:'hidden'});
  await more.press('Enter');
  await menu.press('Enter');
  assert.equal(writes.length,0);
  await menu.press('Enter');
  await menu.waitFor({state:'hidden'});
  assert.deepEqual(writes,[['/api/dispatch/stop',
    {dispatch_id:'scheduled',conversation_id:'chat',run_token:token,all_history:true},'stop']]);
  delete turn.dsh_external_running;
  delete turn.dsh_schedule_token;
  Object.assign(turn,{status:'running',native_session_id:'native',session_owner:'chat',stop_state:'unknown'});
  await load();
  const warning=q('.receipt-delivery');
  await warning.waitFor({state:'visible'});
  assert((await warning.textContent()).includes(en?'Stop unconfirmed':'中止未确认'));
  assert(await warning.evaluate(el=>el.getBoundingClientRect().right<=innerWidth+1));
  assert.equal(writes.length,1);
}

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH,
    args:['--disable-background-networking','--no-proxy-server']});
  try {
    const page=await browser.newPage({serviceWorkers:'block'});
    page.setDefaultTimeout(4500);
    page.on('pageerror',e=>console.error(e.message));
    for(const language of ['zh-CN','en'])for(const theme of ['light','dark']){
      for(const width of [360,1080,320,330,331,480,481,780,781]){
        try { await check(page,width,language,theme); }
        catch(error){ console.error('FAIL',language,theme,width);throw error; }
      }
      console.log('PASS',language,theme,'9 widths, detail, keyboard menu, scope, single stop, unconfirmed');
    }
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
