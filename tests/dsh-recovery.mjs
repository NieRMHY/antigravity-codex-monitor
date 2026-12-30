// Inject crashes between the SQLite placeholder, native create, readback and linkage.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdirSync,realpathSync} from 'node:fs';
import {join} from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {home} from '../plugin/scripts/dsh-session.mjs';
import {schedules} from '../plugin/scripts/dsh-schedules.mjs';
assert.equal(realpathSync(process.argv[2]),realpathSync(process.env.DSH_HOME));
mkdirSync(join(home,'..','storages'),{recursive:true});
const db=new DatabaseSync(join(home,'automation.sqlite'));
const one=(sql,...a)=>db.prepare(sql).get(...a);
const many=(sql,...a)=>db.prepare(sql).all(...a);
const write=(sql,...a)=>db.prepare(sql).run(...a);
const atomic=fn=>{
  db.exec('BEGIN IMMEDIATE');
  try{const val=fn();db.exec('COMMIT');return val}
  catch(e){db.exec('ROLLBACK');throw e}
};
const args={title:'test',prompt:'test',rrule:'test',target:'this_session'};
const tasks=new Map();
const session=sid=>one('SELECT * FROM sessions WHERE sid=?',sid);
const native={catalog:async()=>Array.from(tasks.values()),view:async({id})=>tasks.get(id)};
const api=schedules({ctx:{get:()=>native},role:'desktop',instance:'new',one,many,write,atomic,session,
  answer:value=>({value}),decline:error=>({error}),paused:()=>false,issue:()=>{},open:()=>true});
function start(sid){
  write("INSERT INTO sessions(sid,owner,host,generation) VALUES(?,'room','desktop','new')",sid);
  return {sid,key:sid,name:'schedule_create',owner:'room',args};
}
function task(sid,id=sid){
  return {...args,id,target:{kind:'session',sessionId:sid},involvedSessionIds:[sid],
    status:'paused',updatedAt:'v1',createdAt:new Date().toISOString()};
}
assert.ok(api.register());
const created=key=>one('SELECT task FROM creations WHERE key=?',key)?.task;
for(const [i,invoke] of [
  async()=>({value:{code:'invalid_rule', message:'missing DTSTART'}}),
  async()=>({isError:true,content:[{text:'{"code":"invalid_rule","message":"missing DTSTART"}'}]}),
  async()=>{throw Object.assign(Error('missing DTSTART'),{code:'invalid_rule'})}
].entries()){
  const req=start('correctable'+i);
  assert.match((await api.execute(req,invoke)).value.message,/DTSTART/);
  assert.equal(created(req.key),'');
  assert.match((await api.execute(req,()=>assert.fail('replay'))).error,/invalid_rule/);
  const t=task(req.sid);
  const fixed={...req,key:req.key+'good'};
  const add=async()=>{tasks.set(t.id,t);return {value:t}};
  const [a,b]=await Promise.all([api.execute(fixed,add),api.execute(fixed,add)]);
  assert.equal([a,b].filter(x=>x.value).length,1);
  assert.equal((await api.execute(fixed,()=>assert.fail('replay'))).value.id,t.id);
}
for(const [name,fn] of [
  ['empty',async()=>null],['throw',async()=>{throw Error('token=unsafe')}],
  ['old',async()=>({value:tasks.get('correctable0')})]]){
  const req=start(name);
  const result=await api.execute(req,fn);
  assert.ok(result.error && !result.error.includes('unsafe'));
  assert.equal(created(name),null);
  assert.ok((await api.execute({...req,key:name+'retry'},()=>assert.fail('retry'))).error);
}
const fingerprint=createHash('sha256').update(JSON.stringify(['test','test','test'])).digest('hex');
for(const kind of ['none','linked','two','changed','foreign','registered','missing','storage','reading','review']){
  const sid='legacy-'+kind;
  const req=start(sid);
  const id='plan-'+sid;
  write("INSERT INTO creations VALUES(?,?,'desktop',?,NULL,?,?)",sid,sid,
    kind==='missing'?'["lost"]':'[]',Date.now(),fingerprint);
  if(!['none','missing','storage'].includes(kind)){
    const t=task(kind==='foreign'?'different-room':sid,id);
    if(kind==='changed')t.prompt='private-changed';
    tasks.set(id,t);
    if(kind==='two')tasks.set(id+'2',task(sid,id+'2'));
    if(kind==='registered')write("INSERT INTO plans(id,sid,host,status,modified) VALUES(?,?,'desktop','paused','v1')",id,sid);
  }
  if(['storage','reading','review'].includes(kind))
    write("INSERT INTO creation_evidence VALUES(?,?,?,'this_session',?,?,NULL,?,NULL)",sid,
      kind==='review'?'new':'prior',kind==='storage'?'other':'',kind==='reading'?'reading':'unknown',
      kind==='reading'?id:null,Date.now());
  if(kind==='review'){
    const old=await api.review(req);
    tasks.get(id).updatedAt='v2';
    await assert.rejects(api.review({...req,...old,confirm:true}),/changed during review/);
  }
  const listed=await api.execute({...req,name:'schedule_list',args:{}});
  assert.ok(!JSON.stringify(listed).includes('private-changed'));
  if(['two','changed','missing','storage','review'].includes(kind))assert.equal(created(sid),null,kind);
  else if(['linked','reading'].includes(kind)){
    assert.equal(created(sid),id,kind);
    assert.equal(listed.value.items[0].status,'paused');
  }else{
    assert.equal(created(sid),'',kind);
    if(kind==='foreign')assert.equal(listed.value.total,0);
  }
}
// An unavailable native catalog is different from a verified empty one.
{
  const req=start('offline');
  const t=task(req.sid,'orphan');
  write("INSERT INTO creations VALUES(?,?,'desktop','[]',NULL,?,?)",req.key,req.sid,Date.now(),fingerprint);
  tasks.set(t.id,t);
  const list=()=>api.execute({...req,name:'schedule_list',args:{}});
  const catalog=native.catalog;
  native.catalog=async()=>{throw Error('storage offline')};
  assert.equal((await list()).value.total,0);
  assert.equal(created(req.key),null);
  native.catalog=catalog;
  assert.equal((await list()).value.total,1);
  assert.equal(created(req.key),t.id);
  assert.equal((await list()).value.total,1);
}
// Hold a native write open. A distinct request for the same session must
// stop; an unrelated session may proceed without waiting for its result.
{
  const a=start('slow-a'),b=start('fast-b');
  let release,entered;
  const blocked=new Promise(r=>{release=r});
  const writing=new Promise(r=>{entered=r});
  const add=req=>{const t=task(req.sid); tasks.set(t.id,t);return {value:t}};
  const slow=api.execute(a,async()=>{entered();await blocked;return add(a)});
  await writing;
  assert.ok((await api.execute({...a,key:'second-a'},()=>assert.fail('second write'))).error);
  assert.equal((await api.execute(b,async()=>add(b))).value.id,b.sid);
  release();
  assert.equal((await slow).value.id,a.sid);
  assert.equal(created('second-a'),undefined);
  console.log('PASS offline catalog recovery and concurrent independent session creation');
}
// A receipt may be split across deliveries. Only the consumed input can
// identify the final turn. An absent receipt must never trigger a replay.
const sid='correctable0';
write("INSERT INTO scheduler_hosts VALUES('sdk','dead',100000000,0,'')");
for(const [slot,input,writer] of [[1,'a','dead'],[2,'lost','dead'],[3,'live','new']])
  write("INSERT INTO runs VALUES(?,?,?,?,'running',0,NULL,?)",sid,slot,sid,input,writer);
write("INSERT INTO run_inputs VALUES(?,'a','original')",sid);
native.observeSession=async id=>({header:{id},source:'prepared',persistedEventCount:2,events:[
  {type:'user/message',data:{id:'original',source:{kind:'schedule'}}},
  {type:'turn/end',time:123,data:{reason:{kind:'completed'}}}
]});
await api.sync();
assert.deepEqual(many('SELECT state FROM runs ORDER BY slot').map(x=>x.state),
  ['completed','uncertain','running']);
assert.equal(one('SELECT ended FROM runs WHERE slot=1').ended,123);
db.close();
console.log('PASS native errors, interruption windows, storage replacement, concurrent replay, review and scoping');
