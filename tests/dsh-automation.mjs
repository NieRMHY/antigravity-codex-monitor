// Run under the isolated Python fixture. Never open a user's profile.
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {join} from 'node:path';
import {realpathSync} from 'node:fs';
import {identity,home} from '../plugin/scripts/dsh-session.mjs';
import {installAutomation} from '../plugin/scripts/dsh-automation.mjs';

assert.equal(realpathSync(process.env.DSH_HOME),realpathSync(process.argv[2]));
const db=new DatabaseSync(join(home,'automation.sqlite'));
const sid='session-native';
const dir=process.env.DSH_HOME;
const handlers={}, disposers=[];
const slot='2026-12-20T00:00:00.000Z';
const batch=['one','two'].map(schedule_id=>({schedule_id,occurrence_at:slot,reminder_prompt:'fixture'}));
const message=(id,items)=>({id,source:{kind:'schedule'},content:[{type:'text',
  text:'[SCHEDULE REMINDER BATCH]\nreminders_json: '+JSON.stringify(items)}]});
const original=message('first',batch);
const pending=message('next',batch.slice(1));
const removed=[];
const agent={session:{id:sid,header:{}},inbox:{nextTurn:[pending],remove(id){
  removed.push(id);
  return this.nextTurn.pop().id===id;
}}};
const services={
  schedule:{
    async catalog(){return batch.map(x=>({target:{sessionId:sid},id:x.schedule_id,status:'ended',updatedAt:slot}))},
    async history({id}){
      return {records:[{messageId:id==='one'?'first':'next',targetSessionId:sid,scheduledAt:slot}]};
    }
  },
  agents:{get:()=>undefined},
  workingDirectory:{get:()=>dir}, sandboxPolicy:{overrideOf:()=> 'read-only'},
  agentPresets:{presetForSession:()=> 'standard'},tools:{get:name=>name.startsWith('schedule_')}
};
const ctx=agent.ctx={get:k=>services[k],on:(k,f)=>handlers[k]=f,effect:f=>disposers.push(f())};
db.prepare("UPDATE sessions SET cwd=?,ceiling='read-only',preset='standard' WHERE sid=?")
  .run(JSON.stringify(await identity(dir)),sid);
for(const task of batch)db.prepare("INSERT INTO plans(id,sid,host,status,modified) VALUES(?,?,'desktop','ended',?)")
  .run(task.schedule_id,sid,slot);
installAutomation(ctx,'desktop','fixture');
try{
  const tool=handlers['tools/execute'];
  for(const header of [{isSeeded:true},{origin:'side',parentSession:sid},{origin:'subagent',parentSession:'nested'},
    {delegationDepth:2},{origin:'rewind'}]){
    const copy={session:{id:'copy',header}};
    for(const name of ['schedule_list','schedule_view','schedule_edit']){
      const result=await tool({name,agent:copy,arguments:{id:'one'}},()=>assert.fail('foreign access'));
      assert.ok(result.isError || (name==='schedule_list' && result.value.total===0));
    }
  }
  assert.equal(await tool({name:'schedule_list',agent:{session:{id:'ordinary',header:{}}}},()=>42),42);
  const enter=async()=>handlers['agent/pre-step']({agent,messages:[original],step:1},
    async()=>({kind:'enter',messages:[original]}));
  assert.deepEqual(await enter(),{kind:'enter',messages:[original]});
  assert.deepEqual(removed,['next']);
  handlers['session/event'](agent.session,{type:'turn/end',data:{reason:{kind:'completed'}}});
  agent.inbox.nextTurn.push(pending);
  assert.equal((await enter()).kind,'reject');
  assert.deepEqual(removed,['next']);
  assert.equal(db.prepare("SELECT count(*) AS n FROM runs WHERE state='completed'").get().n,2);
  services.sandboxPolicy.overrideOf=()=> 'workspace-write';
  assert.equal((await enter()).kind,'reject');
  assert.equal(db.prepare('SELECT issue FROM sessions WHERE sid=?').get(sid).issue,'scheduled access changed');
}finally{
  for(const dispose of disposers)dispose();
  db.close();
}
