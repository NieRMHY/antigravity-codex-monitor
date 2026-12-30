import assert from 'node:assert/strict';
import {controlFor, requestRegistry, trackTree} from '../plugin/scripts/dsh-stop.mjs';
import {scheduleControls} from '../plugin/scripts/dsh-schedule-control.mjs';

const req={action:'run',owner:'chat',dispatch:'job',attempt:'try',request:'req',session:'main'};
const stop={...req,action:'stopDispatch',sid:req.session,instance:'host'};
{
  const registry=requestRegistry('host');
  assert.equal(registry.control(stop).state,'unknown');
  assert.equal(registry.control({...stop,allowWithdraw:true}).state,'withdrawn');
  await assert.rejects(registry.execute(null,req,null,new AbortController(),()=>assert.fail()),/withdrawn/);
  assert.throws(()=>registry.control({...stop,instance:'old'}),/Invalid/);
}
{
  const registry=requestRegistry('host');
  let interrupts=0;
  const controller=new AbortController();
  controller.signal.addEventListener('abort',()=>interrupts++);
  await registry.execute(null,req,null,controller,async()=>{
    const item=controlFor(req);
    for(const changed of [{owner:'other'},{dispatch:'old'},{sid:'other'},{attempt:'old'},{request:'old'}])
      assert.equal(registry.control({...stop,...changed}).state,'unknown');
    assert.equal(interrupts,0);
    for(let i=0;i<2;i++)assert.equal(registry.control(stop).state,'stopping');
    item.result='aborted';
  });
  assert.equal(interrupts,1);
  assert.equal(registry.control(stop).state,'aborted');
  const next={...req,attempt:'new',request:'continued'};
  await registry.execute(null,next,null,new AbortController(),async()=>{});
  assert.equal(registry.control({...stop,attempt:'new',request:'continued'}).state,'completed');
  assert.equal(registry.control(stop).state,'aborted');
}
{
  const handlers=new Map(), interrupted=[];
  const kept=[{id:'typed',source:{kind:'user'}},{id:'plan',source:{kind:'schedule'}},
              {id:'older',source:{kind:'subagent-settled',senderSessionId:'older'}}];
  const ours={id:'child-reply',source:{kind:'subagent-settled',senderSessionId:'child'}};
  const root={id:'main',session:{},status:'idle',cancel:()=>assert.fail('idle parent'),
    inbox:{nextStep:[],nextTurn:[...kept,ours],remove(id){this.nextTurn=this.nextTurn.filter(m=>m.id!==id)}}};
  const services={agents:new Map([[root.id,root]]),subagents:{interrupt(id,authority){
    assert.equal(authority.agent,root);
    interrupted.push(id);
  }}};
  const tree=trackTree({get:key=>services[key],on(name,fn){handlers.set(name,fn);return ()=>handlers.delete(name)}},root);
  const start=(id,parentSessionId)=>handlers.get('subagent/start')({id,parentSessionId,runId:id+'-run'});
  start('other','unrelated');
  start('child','main');
  start('grand','child');
  handlers.get('session/event')(root.session,{type:'turn/end'});
  tree.cancel();
  tree.cancel();
  start('late','child');
  assert.deepEqual(interrupted,['grand','child','late']);
  const step=handlers.get('agent/pre-step');
  assert.deepEqual(await step({agent:root,messages:[ours]},assert.fail),{kind:'reject'});
  const mixed=[...kept,ours];
  assert.deepEqual((await step({agent:root,messages:mixed},async()=>({messages:mixed}))).messages,kept);
  handlers.get('subagent/end')({id:'child',runId:'previous'});
  assert.equal(await tree.settle(),false);
  for(const id of interrupted)handlers.get('subagent/end')({id,runId:id+'-run',parentSessionId:'main'});
  assert.equal(await tree.settle(),true);
  assert.deepEqual(root.inbox.nextTurn,kept);
  tree.close();
  assert.equal(handlers.size,0);
}
{
  // A third-party executor may refuse interruption even though the
  // callback arrives. An idle root alone cannot certify the whole tree.
  const hooks=new Map(), external=[];
  const root={id:'main',session:{},status:'idle',cancel(){},inbox:{nextStep:[],nextTurn:[]}};
  const service={interrupt(id){external.push(id);throw Error('executor disconnected')}};
  const tree=trackTree({get:key=>key==='subagents'?service:new Map([[root.id,root]]),
    on(name,fn){hooks.set(name,fn);return ()=>hooks.delete(name)}},root);
  const child={id:'external',parentSessionId:'main',runId:'run'};
  hooks.get('subagent/start')(child);
  tree.cancel();
  hooks.get('subagent/start')({...child,id:'late',parentSessionId:'external'});
  assert.deepEqual(external,['external','late']);
  assert.equal(tree.pending(),2);
  hooks.get('subagent/end')(child);
  hooks.get('subagent/end')({...child,id:'late',parentSessionId:'external'});
  assert.equal(tree.pending(),0);
  assert.equal(await tree.settle(),false);
  tree.close();
}
{
  const plans=['one','two'].map(id=>({id,status:'active',modified:'v1'}));
  let run={key:'original',plans:['one','two']}, edits=0,stops=0,owner='chat';
  const data=new Map();
  const base={...stop,scope:'inspect',operation:'op',ids:['one']};
  const ctrl=scheduleControls({instance:'host',role:'sdk',session:sid=>({sid,owner}),
    primary:()=>true,retired:()=>false,active:()=>run,
    many:()=>structuredClone(plans),one:(_,key)=>data.has(key)?{value:data.get(key)}:undefined,
    write:(sql,k,v)=>sql.startsWith('UPDATE')?data.set(v,k):data.set(k,v),
    edit:async({task})=>{
      edits++;
      if(task==='two') throw Error('native edit failed');
      plans[0].status='paused';
      throw Error('lost reply');
    },
    stop:({key})=>{assert.equal(key,run.key);stops++;return {settled:Promise.resolve(true)}}
  });
  const request=async(scope,ids)=>({...base,scope,ids,revision:(await ctrl.apply(base)).control_revision});
  const mixed=await request('pause_and_stop',['one']);
  await assert.rejects(ctrl.apply(mixed),/other schedules/);
  run={blocked:true,plans:[]};
  await assert.rejects(ctrl.apply(await request('schedule_turn',[])),/autonomous/);
  await assert.rejects(ctrl.apply(mixed),/changed/);
  await assert.rejects(ctrl.apply(await request('pause_schedules',['independent'])),/Specify/);
  assert.equal(edits,0);
  run={key:'original',plans:['one','two']};
  const both=await request('pause_and_stop',['one','two']);
  const result=await ctrl.apply(both);
  assert.equal(result.state,'partial');
  assert.deepEqual(result.plans.map(p=>p.status),['paused','unconfirmed']);
  run={key:'new-turn',plans:['two']};
  assert.deepEqual(await ctrl.apply(both),result);
  assert.equal(edits,2);
  assert.equal(stops,0);
  await assert.rejects(ctrl.apply({...both,ids:['two']}),/reused/);
  const [key,saved]=[...data][0];
  data.set(key,JSON.stringify({...JSON.parse(saved),result:{state:'pending'}}));
  assert.equal((await ctrl.apply(both)).turn,'unconfirmed');
  assert.equal(stops,0);
  const current={...await request('schedule_turn',[]),operation:'current'};
  assert.equal((await ctrl.apply(current)).turn,'stopped');
  assert.equal(stops,1);
  owner='elsewhere';
  await assert.rejects(ctrl.apply(current),/owner changed/);
}
console.log('PASS scoped cancellation, nested and late branches, mixed inbox, stale and partial schedule operations');
