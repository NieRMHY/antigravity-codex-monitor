// Only the isolated profile created by test_notices_2811.py may be used here.
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {join} from 'node:path';
import {realpathSync} from 'node:fs';
import {home} from '../plugin/scripts/dsh-session.mjs';
import {prepareConvertedRetry} from '../plugin/scripts/dsh-upgrade.mjs';

assert.equal(realpathSync(process.env.DSH_HOME),realpathSync(process.argv[2]));
const db=new DatabaseSync(join(home,'automation.sqlite'));
const one=sql=>db.prepare(sql).get();
const {sid,owner}=one("SELECT sid,owner FROM sessions WHERE sid='session-native'");
const req={sid,owner,instance:'current',key:'conversion'};
const empty={catalog:async()=>[]};
const retry=(schedule=empty,input=req)=>prepareConvertedRetry(db,schedule,input);
try{
  db.prepare('INSERT INTO converted_checks(sid,owner,expires) VALUES(?,?,?)').run(sid,owner,Date.now()+600000);
  db.exec("UPDATE sessions SET host='sdk',ceiling='read-only';"+
    "INSERT INTO scheduler_hosts VALUES('sdk','current',1,1,'disk');"+
    "INSERT INTO creations VALUES('conversion','session-native','sdk','[]',NULL,1,'fp');"+
    "INSERT INTO creation_evidence VALUES('conversion','old','disk','this_session','writing',NULL,NULL,1,NULL)");
  await assert.rejects(retry(),/original conversion/);
  db.exec("UPDATE creation_evidence SET phase='unknown',native='pending'");
  await assert.rejects(retry(),/original conversion/);
  db.exec("UPDATE creations SET task='';UPDATE creation_evidence SET phase='closed',native=''");
  for(const tasks of [[{target:{sessionId:sid}}],[{involvedSessionIds:[sid]},{involvedSessionIds:[sid]}]]){
    await assert.rejects(retry({catalog:async()=>tasks}),/original conversion/);
  }
  for(const changes of [{owner:'other'},{instance:'other'}]){
    await assert.rejects(retry(empty,{...req,...changes}),/original conversion/);
  }
  db.exec("UPDATE scheduler_hosts SET storage='missing'");
  await assert.rejects(retry(),/original conversion/);
  db.exec("UPDATE scheduler_hosts SET storage='disk'");
  await assert.rejects(retry({catalog:async()=>{
    db.exec("UPDATE creation_evidence SET checked=2");
    return [];
  }}),/original conversion/);
  assert.equal(one("SELECT count(*) n FROM metadata WHERE key LIKE 'conversion-closed/%'").n,0);
  assert.equal(one('SELECT task FROM creations').task,'');
  await retry();
  await retry();
  assert.equal(one('SELECT count(*) n FROM creations').n,0);
  assert.equal(one('SELECT count(*) n FROM creation_evidence').n,0);
  const history=db.prepare("SELECT value FROM metadata WHERE key LIKE 'conversion-closed/%'").all();
  assert.equal(history.length,1);
  assert.equal(JSON.parse(history[0].value).key,req.key);
  assert.equal(JSON.parse(history[0].value).phase,'closed');
  db.exec("INSERT INTO creations VALUES('conversion','session-native','sdk','[]','schedule-linked',2,'fp')");
  await retry();
  assert.equal(one('SELECT task FROM creations').task,'schedule-linked');
}finally{db.close()}
