// Fixture owned by test_notices_2811.py. Exercise native pre-step and tool
// registration directly so the delivery and the user message share a turn.
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {join} from 'node:path';
import {realpathSync} from 'node:fs';
import {identity,home} from '../plugin/scripts/dsh-session.mjs';
import {installAutomation} from '../plugin/scripts/dsh-automation.mjs';

assert.equal(realpathSync(process.env.DSH_HOME),realpathSync(process.argv[2]));
const db=new DatabaseSync(join(home,'automation.sqlite'));
const sid='session-native', dir=process.env.DSH_HOME;
const session={id:sid,header:{}}, agent={session,inbox:{nextTurn:[]}};
import {subscribe} from './dsh-hooks.mjs';
const handlers={}, disposers=[];
const slot='2026-12-20T00:00:00.000Z';
const reminder={id:'due',source:{kind:'schedule'},content:[{type:'text',
  text:'[SCHEDULE REMINDER BATCH]\nreminders_json: '+JSON.stringify([
    {schedule_id:'once',occurrence_at:slot,reminder_prompt:'fixture'}])}]};
const user=id=>({id,source:{kind:'user',rpcId:id}});
let tool, peer;
const permission=process.argv[4]||'read-only';
const services={
  schedule:{
    async catalog(){return [{target:{sessionId:sid},id:'once',status:'ended',updatedAt:slot}]},
    async history(){return {records:[{messageId:'due',targetSessionId:sid,scheduledAt:slot}]}}
  },
  agents:{get:()=>undefined}, workingDirectory:{get:()=>dir},
  sandboxPolicy:{overrideOf:()=> permission},agentPresets:{presetForSession:()=> 'standard'},
  tools:{get:name=>name.startsWith('schedule_') || (name==='notify_commander'?tool:name==='notify_dispatch'?peer:undefined),
    register(definition){
      if(definition.name==='notify_dispatch'){
        assert.equal(peer,undefined);peer=definition;return ()=>{peer=undefined}
      }
      assert.equal(definition.name,'notify_commander');
      assert.equal(tool,undefined);tool=definition;return ()=>{tool=undefined}
    }}
};
const ctx=agent.ctx={get:k=>services[k],on:subscribe(handlers),effect:f=>disposers.push(f())};
const expected=await identity(dir);
db.prepare("UPDATE sessions SET cwd=?,ceiling=?,preset='standard' WHERE sid=?").run(JSON.stringify(expected),permission,sid);
db.prepare("INSERT INTO plans(id,sid,host,status,modified) VALUES('once',?,'desktop','ended',?) ON CONFLICT(id) DO UPDATE SET status='ended', modified=excluded.modified").run(sid,slot);
const api=installAutomation(ctx,'desktop','fixture');
const start=(messages,step=1)=>handlers['agent/pre-step']({agent,messages,step},async()=>({kind:'enter',messages}));
const finish=()=>handlers['session/event'](session,{type:'turn/end',data:{reason:{kind:'completed'}}});
const call=(id,args)=>tool.execute(args,{agent,callId:id});
try{
  if(process.argv[3]==='scheduled'){
    const incoming=[reminder];
    assert.equal((await start(incoming)).kind,'enter');
    assert.ok(tool);
    const remind=()=>peer.execute({target_dispatch_id:'review',message:'timed reminder'},{agent,callId:'peer'});
    assert.equal(JSON.parse(await remind()).state,'queued');
    assert.equal(JSON.parse(await remind()).state,'queued');
    assert.equal(db.prepare('SELECT count(*) AS n FROM dispatch_peer_outbox').get().n,1);
    assert.equal(await call('first',{message:'timed alert'}),'queued');
    assert.equal(await call('first',{message:'timed alert'}),'queued');
    finish();
    assert.match(await call('late',{message:'late'}),/turn_ended/);
    assert.equal(JSON.parse(await remind()).state,'blocked');
    assert.equal((await start([user('normal')])).kind,'enter');
    assert.equal(tool,undefined);
    finish();
    assert.equal(db.prepare('SELECT count(*) AS n FROM notices').get().n,1);
    assert.equal(db.prepare('SELECT count(*) AS n FROM settings').get().n,0);
  }else if(process.argv[3]==='switch'){
    session.seq=1;
    const direct=await start([user('from-A')]);
    assert.equal(direct.kind,'enter');
    assert.equal(await call('A-note',{message:'A'.repeat(4110)}),'queued');
    finish();
    const ticket=db.prepare("SELECT * FROM tickets WHERE request='dispatch'").get();
    const req={request:ticket.request,session:sid,automationToken:ticket.token,attempt:'try'};
    session.seq=2;
    const release=await api.attach(agent,req,expected,'standard');
    assert.equal((await start([user(req.request)])).kind,'enter');
    assert.equal(db.prepare('select owner from sessions where sid=?').get(sid).owner,'case-b');
    if(tool)assert.equal(await call('B-note',{message:'Message B'}),'queued');
    finish(); release();
  }else if(process.argv[3]==='off-mixed'){
    const ticket=db.prepare("SELECT * FROM tickets WHERE request='dispatch'").get();
    const req={request:ticket.request,session:sid,automationToken:ticket.token,attempt:'try'};
    assert.equal(ticket.mode,'off');
    const release=await api.attach(agent,req,expected,'standard');
    assert.ok(tool,'native tool discovery precedes the mixed turn');
    const incoming=[reminder,user(req.request)];
    assert.deepEqual(await start(incoming),{kind:'enter',messages:incoming});
    assert.equal(await call('notice',{message:'timed alert'}),'queued');
    finish();
    assert.equal((await start(incoming)).kind,'enter');
    assert.equal(tool,undefined,'a duplicate delivery does not authorize this dispatch');
    finish();release();
    assert.equal(db.prepare("SELECT count(*) AS n FROM runs WHERE state='completed'").get().n,1);
  }else if(process.argv[3]==='mixed'){
    const ticket=db.prepare("SELECT * FROM tickets WHERE grant_scope='turn'").get();
    const req={request:ticket.request,session:sid,automationToken:ticket.token,attempt:'try'};
    await assert.rejects(api.attach(agent,{...req,attempt:'different'},expected,'standard'));
    assert.equal(tool,undefined);
    const release=await api.attach(agent,req,expected,'standard');
    const incoming=[reminder,user(req.request)];
    assert.deepEqual(await start(incoming),{kind:'enter',messages:incoming});
    assert.equal(await call('one',{message:'failed'}),'queued');
    assert.equal(await call('one',{message:'failed'}),'queued');
    await start([user('steer')],2);
    assert.equal(await call('one',{message:'failed'}),'queued');
    finish();
    assert.match(await call('two',{message:'late'}),/turn_ended/);
    release();
    assert.equal(tool,undefined);
    assert.equal((await start([reminder])).kind,'reject');
    assert.equal(db.prepare("SELECT count(*) AS n FROM runs WHERE state='completed'").get().n,1);
    assert.equal(db.prepare("SELECT count(*) AS n FROM notices").get().n,1);
    assert.equal(db.prepare("SELECT count(*) AS n FROM settings").get().n,0);
    assert.equal((await start([user('desktop')])).kind,'enter');
    assert.equal(tool,undefined);
    finish();
  }else{
    db.prepare("INSERT INTO settings VALUES('global','allow',1)").run();
    for(const header of [{origin:'subagent'},{origin:'side'},{isSeeded:true},{parentSession:'x'},{delegationDepth:1}]){
      handlers['agent/created']({agent:{ctx,session:{id:sid,header}}});
      assert.equal(tool,undefined);
      assert.equal(peer,undefined);
    }
    const original=db.prepare("SELECT * FROM sessions WHERE sid=?").get(sid);
    db.prepare("UPDATE sessions SET host='sdk',generation='unrelated' WHERE sid=?").run(sid);
    handlers['agent/created']({agent});
    await start([user('direct')]);
    assert.equal(await call('one',{message:'log',delivery:'record',dedupe_key:'failure'}),'recorded');
    assert.equal(await call('two',{message:'log',dedupe_key:'failure'}),'queued');
    assert.equal(await call('three',{message:'same failure',dedupe_key:'failure'}),'merged');
    assert.equal(await call('four',{message:'new failure',dedupe_key:'next'}),'queued');
    const body='🌧'.repeat(4000);
    assert.equal(await call('five',{message:body+'1'}),'queued');
    assert.equal(await call('six',{message:body+'2'}),'queued');
    assert.equal(await call('seven',{message:body+'2'}),'merged');
    assert.equal(db.prepare('SELECT host FROM sessions WHERE sid=?').get(sid).host,'sdk');
    db.prepare("UPDATE settings SET choice='deny',rev=2").run();
    assert.match(await call('eight',{message:'late'}),/permission_revoked/);
    finish();
    db.prepare("UPDATE sessions SET host='desktop',generation=? WHERE sid=?").run(original.generation,sid);
    db.prepare("UPDATE settings SET choice='allow',rev=3").run();
    db.prepare("INSERT INTO tickets VALUES('off','disabled',?,?,'desktop',?,'off','inherit','',?,'fixture')")
      .run(sid,original.owner,Date.now()+10000,original.profile);
    const release=await api.attach(agent,{request:'disabled',session:sid,automationToken:'off'},expected,'standard');
    await start([user('disabled')]);
    assert.equal(tool,undefined);
    finish();
    release();
    await start([user('direct-next')]);
    assert.equal(await call('authorized',{message:'current'}),'queued');
    finish();
  }
}finally{
  for(const dispose of disposers)dispose();
  db.close();
}
