import assert from 'node:assert/strict';
import {mkdtemp,mkdir,writeFile,readFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {setTimeout as wait} from 'node:timers/promises';
const fixture = process.argv[2] === '--fixture';
const root = fixture ? process.env.DSH_HOME : await mkdtemp(join(tmpdir(),'monitor-sync-'));
assert(root && (!fixture || process.env.TEST_DSH_SYNC === root));
process.env.DSH_HOME = root;
const mode = process.argv[3];
if (fixture && ['temp','rename','commit'].includes(mode)) {
  // Inject process exits only in the disposable publisher, never in the plugin.
  const phase = process.argv[3];
  const {default:fs} = await import('node:fs');
  const {syncBuiltinESMExports} = await import('node:module');
  const {DatabaseSync} = await import('node:sqlite');
  const rename = fs.renameSync, exec = DatabaseSync.prototype.exec;
  let renamed = false;
  fs.renameSync = (...args) => {
    if (phase==='temp') process.exit(97);
    rename(...args);
    renamed = true;
    if (phase==='rename') process.exit(97);
  };
  DatabaseSync.prototype.exec = function(sql) {
    const result = exec.call(this,sql);
    if (renamed && phase==='commit' && sql==='COMMIT') process.exit(97);
    return result;
  };
  syncBuiltinESMExports();
}
const {assemble,project,watchSessions} = await import('../plugin/scripts/monitor-view/sync.mjs');
const events = [];
const append = (type,data={},extra={}) => {
  const seq=events.length;
  events.push({type,data,seq,time:seq+100,...extra});
};
const start = () => append('turn/start',{turn:events.length});
const end = (kind='completed') => append('turn/end',{reason:{kind}});
const user = (kind,text,rpcId,id=String(events.length),extra) => append('user/message',{
  id,source:{kind,rpcId},content:[{type:'text',text},{type:'file',text:'hidden'}]},extra);
const answer = (text,id=String(events.length)) => append('assistant/message',{
  message:{id,content:[{type:'reasoning',text:'hidden'},{type:'text',text},{type:'tool',text:'hidden'}]}});
const session = {id:'session-sync',header:{id:'session-sync'},snapshotEvents:() => [...events],
  get seq(){return events.length;}};
const wake = id => user('schedule','[SCHEDULE REMINDER]\nhidden',undefined,id);
const dispatch = () => user('user','monitor','monitor-1');
const change = () => user('schedule','[SCHEDULE CHANGE]\nhidden');
const recv = new Map([['a',['one','two']],['b',['two']]]);
if (!fixture) {
  const {scheduleStopKey} = await import('../plugin/scripts/dsh-automation.mjs');
  const first = ['plan-A',100,'session-sync','a'], second = ['plan-B',200,'session-sync','b'];
  const receipt = row => Object.assign([row[0]], {instance:'host',role:'sdk',slots:[row]});
  const running = new Map([['a',receipt(first)],['b',receipt(second)]]);
  start();wake('a');wake('b');
  const control = () => assemble(events,running).at(-1).scheduleControl;
  assert.equal(control().key,scheduleStopKey('host',[second,first]));
  assert.notEqual(control().key,scheduleStopKey('host',[first]));
  running.get('b').instance='other';
  assert.equal(control(),undefined);
  running.delete('b');
  assert.equal(control(),undefined);
  running.set('b',receipt(second));
  user('user','mixed');
  assert.equal(control(),undefined);
  events.length=0;
  start();change();user('system','hidden');user('monitor-project','hidden');
  user('user','hidden',undefined,'x',{surfaceOp:{op:'replace'}});
  answer('hidden');end();assert.deepEqual(assemble(events),[]);
  start();dispatch();answer('first');end();
  wake('a');start();wake('b');answer('earlier');change();answer('draft','same');
  answer('last','same');end();
  start();wake('c');dispatch();answer('mixed');end();
  start();dispatch();wake('c');answer('mixed');end();
  start();user('user','[SCHEDULE CHANGE]','manual');wake('d');user('user','steer');answer('manual');end();
  start();wake('e');end('aborted');
  start();wake('f');answer('old');
  start();wake('g');end('error');
  start();wake('h');answer('latest');
  const rows=assemble(events,recv);
  assert.equal(rows.length,9);
  assert.equal(rows[1].source,'schedule');
  assert.equal(rows[1].plan_count,2);
  assert.equal(rows[1].prompt,'');
  assert.equal(rows[1].request,'');
  assert.equal(rows[1].reply,'last');
  assert.equal(rows[1].earlier,'earlier');
  assert.equal(rows[2].scheduled && rows[3].scheduled,true);
  assert.equal(rows[2].request,rows[3].request);
  assert.equal(rows[4].prompt,'[SCHEDULE CHANGE]\nsteer');
  assert.equal(rows[4].scheduled,true);
  assert.deepEqual(rows.slice(-4).map(t=>t.status),['cancelled','interrupted','failed','running']);
  assert.equal(rows[7].reply,'');
  assert.equal(rows[8].reply,'latest');
  assert(!JSON.stringify(rows).includes('hidden'));
  end();
  start();user('user','wrong',42);answer('hidden');end();
  start();wake('unowned');answer('hidden');end();
  start();dispatch();answer('restored');end();
  assert(!JSON.stringify(assemble(events)).includes('hidden'));
  assert.equal(assemble(events).at(-1).reply,'restored');
  for(let i=0;i<140;i++) { start();wake();answer('same text');end(); }
  assert.equal(project(session).length,100);
  assert(project(session).every(e=>e.anchor==='monitor-1' && e.status==='completed'));
  console.log('PASS mixed, replacement, hidden inputs, partial/cancelled, request anchors');
  events.length=0;
}
const listeners = new Map();
const dispose = [];
const ctx = {
  on(name,fn){assert(!listeners.has(name));listeners.set(name,fn);return ()=>listeners.delete(name);},
  get(){},effect(f){dispose.push(f());},
};
const folder=join(root,'antigravity-monitor');
const file=join(folder,'live',session.id+'.json');
await mkdir(join(folder,'origins'),{recursive:true});
await writeFile(join(folder,'origins',session.id+'.json'),JSON.stringify({conversation:'room'}));
if (fixture && ['absent','retry','conflict','recover','deleted'].includes(mode)) {
  // Let the real cold scanner observe one session with no previous v2 cache.
  const {DatabaseSync} = await import('node:sqlite');
  let attempted = false;
  const service = {async observeSession(){
    if (mode==='conflict') {
      await writeFile(join(folder,'origins',session.id+'.json'),JSON.stringify({conversation:'other'}));
    }
    attempted = true;
    if (mode!=='recover') throw Object.assign(Error('unavailable'),{
      code:mode==='retry'?'SESSION_QUERY_CORRUPT_SESSION':'SESSION_QUERY_SESSION_NOT_FOUND'});
    start();dispatch();answer('original');end();
    start();wake('once');answer('restored');end();
    return {source:'prepared',header:session.header,events,persistedEventCount:events.length};
  }};
  ctx.get = key=>key==='sessionQuery'?service:undefined;
  await watchSessions(ctx,'sdk');
  for(let i=0;i<100 && !attempted && mode!=='deleted';i++) await wait(10);
  await wait(80);
  await dispose.at(-1)();
  assert.equal(attempted, mode!=='deleted');
  const db = new DatabaseSync(join(folder,'projections.sqlite'),{readOnly:true});
  const reason = db.prepare('SELECT reason FROM sync_issues WHERE sid=?').get(session.id)?.reason;
  assert.equal(reason,mode==='absent'?'missing':mode==='retry'?'retry':undefined);
  if (mode==='conflict' || mode==='deleted') {
    assert.equal(db.prepare('SELECT 1 FROM heads WHERE sid=?').get(session.id),undefined);
  }
  db.close();
  process.exit(0);
}
await watchSessions(ctx,'sdk');
await watchSessions(ctx,'sdk');
assert.equal(listeners.size,1);
const emit = () => listeners.get('session/event')(session,events.at(-1));
start();dispatch();answer('local dispatch');end();
start();wake();answer('very first wake');end();
for(let i=0;i<102;i++) { start();wake();answer('wake '+i);end(); }
start();emit();wake('long');answer('🌲目\n<b>x</b>'.repeat(10000)+'end🔔');end();emit();
const snap = async()=>JSON.parse(await readFile(file,'utf8'));
async function check(fn) {
  for(let i=0;i<100;i++) {
    let data;
    try { data = await snap(); } catch {}
    if(data && fn(data)) return data;
    await wait(20);
  }
  assert.fail('snapshot timeout');
}
const saved=await check(s=>s.seq===events.length);
assert.equal(saved.turns.length,100);
assert(saved.turns.at(-1).truncated);
assert.equal(saved.turns.at(-1).host,'sdk');
assert.equal([...saved.turns.at(-1).reply].length,4000);
if (!fixture) {
  const old=events.splice(-4);
  emit();
  await wait(120);
  assert.equal((await snap()).revision,saved.revision);
  events.push(...old);
  start();emit();wake('another');answer('normal');end();emit();
  await check(s=>s.turns.at(-1).reply==='normal');
}
for(const close of dispose)await close();
assert.equal(listeners.size,0);
if (!fixture) {
  // Exercise the immutable cold cut with no schedule catalog or attached agent.
  await writeFile(file,'broken');
  let released=0;
  const service={observeSession:async()=>({
    source:'prepared',header:session.header,events,persistedEventCount:events.length,
    [Symbol.dispose](){released++;},
  })};
  const cold={...ctx,on(){},get(name){if(name==='sessionQuery')return service;}};
  await watchSessions(cold,'desktop');
  const after=await check(s=>s.seq===events.length);
  assert.equal(after.turns.at(-1).host,'sdk');
  assert(released);
  await dispose.at(-1)();
  const rolled = events.slice(0,8);
  const replay = {
    stat:async()=>({revision:'rolled'}),
    observeSession:async()=>({source:'prepared',header:session.header,revision:'rolled',
      events:rolled,persistedEventCount:rolled.length}),
  };
  const rollback={...cold,get(){return replay;}};
  await watchSessions(rollback);
  const clean = await check(s=>s.seq===rolled.length);
  assert.notEqual(clean.generation,after.generation);
  assert.equal(clean.turns.at(-1).reply,'very first wake');
  await dispose.at(-1)();
  await rm(root,{recursive:true,force:true});
  console.log('PASS publisher, monotone progress, disposal and read-only cold recovery');
}
