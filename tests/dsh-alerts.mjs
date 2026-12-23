import assert from 'node:assert/strict';
import { notifier } from '../plugin/scripts/dsh-alerts.mjs';
import { canReview, orphanWatch, reportable, foreignTurnInput, enableTurn, nextTiming, scheduleCapable, watchNative } from '../plugin/scripts/dsh-alerts.mjs';
import { mkdtemp, rm, writeFile, realpath } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

const tools = new Map(), sent = [];
const registry = {
  register(t) { tools.set(t.name,t); return () => tools.delete(t.name); },
  get(name) { return tools.get(name); },
  getAll() { return [...tools.values()]; },
  guard() { return () => {}; },
  restrict() { return () => {}; },
};
const agent={ctx:{get:()=>registry},session:{header:{},id:'session-test'}};
const desktop = [{kind:'working-directory'},{kind:'user',rpcId:'current'},
  {kind:'agent-instructions'},{kind:'runtime-context'},{kind:'skill-catalog'},{kind:'time-context'}];
assert.equal(desktop.some(source=>foreignTurnInput(source,'current')),false);
for (const source of [undefined,{kind:'user'},{kind:'user',rpcId:'other'},{kind:'schedule'},{kind:'unknown'}])
  assert.equal(foreignTurnInput(source,'current'),true);
let current=true;
const remove=enableTurn(agent, v=>sent.push(v),()=>current);
const notify=tools.get('notify_commander');
const exec={agent,callId:'one'};
const data={message:'alert'};
assert.equal(await notify.execute(data,{...exec,agent:{}}),'rejected');
assert.equal(await notify.execute({...data,recipient:'other'},exec),'rejected');
assert.equal(await notify.execute({message:'password=test'},exec),'rejected');
assert.equal(await notify.execute(data,exec),'queued');
assert.equal(await notify.execute(data,exec),'merged');
current=false;
assert.equal(await notify.execute(data,{agent,callId:'two'}),'rejected');
assert.equal(sent.length,1);
assert.equal(sent[0].sessionId,'session-test');
remove();
assert.equal(tools.size,0);
let activeRun={};
const stopSession=notifier(agent,()=>true,undefined,()=>activeRun);
const persistent=tools.get('notify_commander');
assert.equal(await persistent.execute(data,exec),'queued');
assert.equal(await persistent.execute(data,exec),'merged');
activeRun={};
assert.equal(await persistent.execute(data,exec),'queued');
activeRun=null;
assert.equal(await persistent.execute(data,exec),'rejected');
stopSession();
// A program entry alone (or a same-name binding from another context) is insufficient.
const ptc = {...registry, get:name=>name==='run_code'?{name}:undefined};
const viewer = {...agent, ctx:{get:()=>ptc}};
for (const bindings of [undefined, [], [{name:'notify_commander'}]]) {
  ptc.selectBaseRoot=()=>bindings && {bindings:()=>bindings};
  assert.throws(()=>enableTurn(viewer,()=>{},()=>true),/does not expose/);
  assert.equal(tools.size,0);
}
ptc.selectBaseRoot=()=>({bindings:a=>a===viewer?[...tools.values()]:[]});
const releasePtc=enableTurn(viewer,()=>{},()=>true);
assert.equal(tools.size,1);
releasePtc();
assert.equal(tools.size,0);
assert.equal(scheduleCapable({get(){throw Error()}}),false);
assert.throws(()=>nextTiming(1,1000000,0));
assert.throws(()=>nextTiming(5,3,0));
assert.match(nextTiming(5,1000000,0).rrule,/COUNT=1$/);

const cwd=await realpath(await mkdtemp(join(tmpdir(),'monitor-test-')));
const watchId='a'.repeat(32);
const staleAgent={session:{header:{cwd:join(cwd,'monitor-watches',watchId)}}};
assert.equal(orphanWatch(staleAgent), true);
assert.equal(orphanWatch(agent), false);
assert.equal(reportable([{status:'completed'},{status:'running'}]),false);
for (const task of [{status:'failed'},{status:'aborted'},{status:'running',stale:true}])
  assert.equal(reportable([task]),true);
assert.equal(canReview({targets:[{status:'completed'}]}),false);
assert.equal(canReview({targets:[{progress:{}}]}),true);
assert.equal(canReview({targets:[{log:'test'}]}),true);
assert.equal(canReview({targets:[],review:'Check for drift'}),true);
const file=join(cwd,'lease.json');
const lease={watch:watchId,until:Date.now()+25000,revision:1,expires:Date.now()+600000,
             action:'create',minutes:5,targets:[{id:'one',status:'failed',updated:1}]};
const listeners=new Map();
let task;
const schedule={
  create(spec) {
    task={...spec,id:'schedule-test',status:'active',updatedAt:1,scheduledAt:new Date(Math.ceil((Date.now()+300000)/1000)*1000).toISOString(),
          rrule:spec.timing.rrule,kind:'rrule'};
    return {...task};
  },
  view() {return {...task};},
  list() {return {total:1,items:[task]};},
  edit({expectedUpdatedAt,patch}) {
    assert.equal(task.updatedAt,expectedUpdatedAt);
    task={...task,updatedAt:expectedUpdatedAt+1,status:patch.active?'active':'paused'};
    return task;
  },
};
const ctx={get:key=>key==='schedule'?schedule:{get:()=>cwd},
  on(k,f){listeners.set(k,f);return ()=>listeners.delete(k);}};
const request={cwd,watchId};
const controller=new AbortController();
let ready;
const ack=new Promise(r=>ready=r);
const run=()=>watchNative(ctx,agent,request,v=>{sent.push(v);if (v.type==='watch_ack') ready();},
                          controller.signal,()=> 'read-only');
try {
  await writeFile(file,JSON.stringify({...lease,until:1}));
  await assert.rejects(run());
  await writeFile(file,JSON.stringify(lease));
  // A desktop-local tool can survive inherited-tool restrictions.
  tools.set('desktop_extra',{name:'desktop_extra'});
  await assert.rejects(run(), /Cannot isolate/);
  const base = {...registry};
  registry.setHosts = host => {
    const remove = host.include(base);
    registry.getAll = () => host.getAll(agent);
    registry.get = name => host.get(name,agent);
    return () => { remove(); Object.assign(registry,base); };
  };
  const running=run();
  await Promise.race([ack,running]);
  assert.deepEqual(registry.getAll().map(t=>t.name).sort(),['monitor_status','notify_commander']);
  assert.equal(registry.get('desktop_extra'),undefined);
  const step=list=>listeners.get('agent/pre-step')({agent,turn:1,messages:list},async()=>({kind:'enter',messages:list}));
  const message={id:'scheduled',source:{kind:'schedule'}};
  assert.equal((await step([message,{id:'user'}])).kind,'reject');
  assert.equal(await tools.get('notify_commander').execute(data,exec).catch(()=> 'rejected'),'rejected');
  controller.abort();
  await running.catch(e=>assert.equal(e.name,'AbortError'));
  assert.equal(task.status,'paused');
  assert.equal(registry.get('desktop_extra').name,'desktop_extra');
  tools.delete('desktop_extra');
  assert.equal(tools.size,0);
} finally {
  await rm(cwd,{recursive:true,force:true});
}
