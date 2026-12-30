import assert from 'node:assert/strict';
import {notifier} from '../plugin/scripts/dsh-alerts.mjs';

for (const ptc of [false,true]) {
  let tool, run={valid:true}, blocked='', writes=0;
  const tools={
    register(def){tool=def;return ()=>{tool=undefined}},
    get(name){return ptc? name==='run_code' : name===tool.name && tool},
    selectBaseRoot:()=>({bindings:()=>[tool]}),
  };
  const agent={ctx:{get:()=>tools}};
  const errors=[];
  const release=notifier(agent,{
    current:()=>run,authorize:()=>blocked,
    diagnose:(_,code)=>errors.push(code),
    enqueue:(_,arg)=>{writes++;return arg.delivery==='record'?'recorded':'queued'},
  });
  const call=(data,callId='first')=>tool.execute(data,{agent,callId});
  assert.deepEqual(Object.keys(tool.parameters.properties).sort(),['dedupe_key','delivery','message','target']);
  for(const [data,why] of [
    [{content:'x'.repeat(908),message:'x'.repeat(908)},'unknown_parameter'],
    ['abc','invalid_object'],[null,'invalid_object'],[[],'invalid_object'],
    [{message:42},'invalid_message'],[{message:' \n '},'empty_message'],
    [{message:'a',delivery:'wake up'},'invalid_delivery'],[{message:'a',delivery:null},'invalid_delivery'],
    [{message:'a',dedupe_key:'不'},'invalid_dedupe_key'],[{message:'a',dedupe_key:'a'.repeat(97)},'invalid_dedupe_key'],
    [{message:'a',dedupe_key:42},'invalid_dedupe_key'],[{message:'a',severity:'info'},'unknown_parameter'],
    ...['\0','\u202e','sk-abcd1234','password=bad','Bearer token','https://test/?k=23','\ud800']
      .map(t=>[{message:'🌧'.repeat(3996)+t},'sensitive_content']),
  ]){
    const out=await call(data);
    assert.ok(out.startsWith('rejected ['+why+']'),out);
    assert.equal(errors.at(-1),why);
    assert.ok(!out.includes('abcd1234'));
  }
  assert.equal(writes,0);
  for(const code of ['turn_disabled','permission_revoked','unverified_source']){
    blocked=code;
    assert.ok((await call(null)).startsWith('rejected ['+code+']'));
  }
  blocked='';
  assert.equal(await call({message:'ok'}),'queued');
  assert.equal(await call({message:'ok'}),'queued');
  assert.equal(writes,1);
  for(let i=1;i<200;i++)assert.equal(await call({message:'x',delivery:'record'},String(i)),'recorded');
  assert.ok((await call({message:'x'},'last')).startsWith('rejected [call_limit]'));
  assert.equal(writes,200);
  run={valid:true};
  assert.equal(await call({message:'🌧'.repeat(16001)}),'queued');
  run.valid=false;
  assert.ok((await call({message:'x'})).startsWith('rejected [turn_ended]'));
  release();
  assert.equal(tool,undefined);
}
