// DSH 0.3 schedule adapter. A native ID remains stable across a domain transfer.
// Only the owning runtime mutates its own native domain, always using its FIFO.
import { createHash, createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { readFileSync, statSync, realpathSync, existsSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { createConnection } from 'node:net';
import { createInterface } from 'node:readline';
import { home, activate } from './dsh-session.mjs';

const hash = data => createHash('sha256').update(JSON.stringify(data)).digest('hex');
const targets = ['this_session','new_once','new'];
const inputCodes = new Set(['invalid_rule','invalid_prompt','invalid_time_zone','not_future',
  'frequency_too_high','invalid_selector','subagent_session','invalid_arguments','invalid_parameters']);
// A stale native writer may acknowledge a delivered slot before Monitor
// finishes starting. Preserve the actual pre-transfer definition separately
// from the delivery timestamp. Never use the ID alone to remove a copy.
const replicaKey=(host,id)=>'retired-definition/'+host+'/'+id;
const definition=t=>hash([t.record,t.target,t.createdAt,t.involvedSessionIds]);
export function completedReplica(raw,proof,completed) {
  const d=raw?.lastDelivery;
  return !!(proof && d && raw.status==='ended' && !raw.pendingDelivery &&
    raw.target?.kind==='session' && d.targetSessionId===raw.target.sessionId &&
    raw.updatedAt===d.deliveredAt && definition(raw)===proof &&
    Number.isFinite(Date.parse(d.scheduledAt)) && completed(Date.parse(d.scheduledAt)));
}
// The first 2.8.11 candidate did not retain the pre-transfer digest.
// Recover it only from the authoritative *ended* copy of a proven transfer.
// Both native domains must match the committed generations, storage and slot.
export function transferredDefinition(primary,plan) {
  const d=primary?.lastDelivery, r=primary?.record;
  if(!r || !d || primary.status!=='ended' || primary.pendingDelivery ||
     r.id!==plan.id || r.title!==plan.title || r.prompt!==plan.prompt ||
     (r.rrule||'')!==plan.rule || primary.updatedAt!==plan.modified ||
     primary.updatedAt!==d.deliveredAt || primary.target?.kind!=='session' ||
     primary.target.sessionId!==plan.sid || !primary.involvedSessionIds?.includes(plan.sid) ||
     d.targetSessionId!==plan.sid || d.messageId!==plan.message ||
     Date.parse(d.scheduledAt)!==plan.slot)return;
  return definition(primary);
}
const fingerprint = t => hash([t.title,t.prompt,t.rrule]);
const belongs = (t,sid) => t.involvedSessionIds?.includes(sid) ?? (t.target?.sessionId===sid);
const targetFor = (kind,s) => kind==='this_session' ? {kind:'session',sessionId:s.sid} :
  {kind,create:{cwd:JSON.parse(s.cwd).dir,agentPreset:s.preset}};
const clean = value => String(value ?? '').split(/[\r\n]/,1)[0].slice(0,320)
  .replace(/(?:[A-Za-z]:[\\/]|\/(?:home|Users)\/|file:|https?:)\S+/gi,'[path]')
  .replace(/(?:sk-|bearer\s+|token[\s:=]+|password[\s:=]+|api[_-]?key[\s:=]+)\S+/gi,'[redacted]');
function reason(e) {
  let raw=e?.value?.code ? e.value : e?.error || e?.value || e;
  if(!raw?.code && typeof e?.content?.[0]?.text==='string'){
    try{const data=JSON.parse(e.content[0].text);if(data?.code)raw=data}catch{}
  }
  const code=/^[a-z_]{2,40}$/.test(raw?.code||'') ? raw.code : 'outcome_unknown';
  const detail=clean(raw?.message || (typeof raw==='string'?raw:'') || e?.content?.[0]?.text);
  return {code,message:detail || 'No verifiable native result.'};
}
function model(t) {
  const {createdAt,involvedSessionIds,executionActive,deliveryFloorEndsAt,lastDelivery,...fields}=t;
  return {...fields,scheduledAtLocal:t.scheduledAtLocal||t.scheduledAt,
    ...(lastDelivery?{lastDelivery:{scheduledAt:lastDelivery.scheduledAt,deliveredAt:lastDelivery.deliveredAt,
      targetSessionId:lastDelivery.targetSessionId}}:{})};
}
function safeRead(path) {
  if(realpathSync(path)!==resolve(path))throw Error('Invalid scheduler path');
  return JSON.parse(readFileSync(path,'utf8'));
}
const folder = host => host==='desktop'?resolve(home,'../storages'):join(home,'sdk-schedules');
function storage(host) {
  const path=folder(host);
  if(!existsSync(path))return '';
  if(realpathSync(path)!==path)throw Error('Scheduler storage redirected');
  const s=statSync(path,{bigint:true});
  return hash([path,String(s.dev),String(s.ino)]);
}
function offline(host) {
  const file=join(folder(host),'schedule.json');
  const data=safeRead(file);
  if(data.unit?.name!=='schedule'||![1,2].includes(data.unit?.version) || !data.tables?.tasks)throw Error('Unverified native task domain');
  return data.tables.tasks;
}
function alive(pid) {
  if(!Number.isSafeInteger(pid)||pid<1)return false;
  try{process.kill(pid,0);return true}catch(e){return e.code!=='ESRCH'}
}

// The peer proves possession of its private descriptor key before receiving
// the request. Never fall back to a second write on disconnect.
async function forward(host,request) {
  const file=join(home,host==='desktop'?'bridge.json':'sdk-bridge.json');
  const info=safeRead(file);
  if(info.role!==host || info.automation!==2 || info.instance!==request.destination ||
     !/^[a-f0-9]{64}$/.test(info.key) || !Number.isInteger(info.port) ||
     (process.platform!=='win32' && (statSync(file).mode&0o077)))throw Error('Reconnect the owning scheduler.');
  const sign = data=>createHmac('sha256',Buffer.from(info.key,'hex')).update(data).digest('hex');
  const nonce=randomBytes(16).toString('hex');
  const socket=createConnection({port:info.port,host:'127.0.0.1'});
  socket.setTimeout(12000,()=>socket.destroy(Error('Scheduler timeout')));
  const lines=createInterface({input:socket,crlfDelay:Infinity});
  try{
    socket.write(nonce+'\n');
    let verified=false;
    for await(const line of lines){
      if(!verified){
        if(line.length!==64||!timingSafeEqual(Buffer.from(line),Buffer.from(sign('host:'+nonce))))
          throw Error('Scheduler identity mismatch');
        const body=JSON.stringify({...request,action:'schedulePeer'});
        socket.write(sign(nonce+body)+body+'\n');
        verified=true;
        continue;
      }
      const result=JSON.parse(line);
      if(result.type==='result')return result.data;
      if(result.type==='error')throw Error(clean(result.message));
    }
    throw Error('Schedule outcome unknown. Check schedule_list before retrying.');
  }finally{lines.close();socket.destroy()}
}

export function schedules({ctx,role,instance,one,many,write,atomic,session,issue,paused,open,owned,answer,decline}) {
  const schedule=ctx.get('schedule');
  const creating=new Set(), moving=new Set();
  // Expiry admits a contender, never a second native session writer.
  // activate() must still obtain DSH's session lock before copying anything.
  const unavailable=h=>!h || !alive(h.pid) || (Date.now()-h.heartbeat>20000);
  const host=h=>one('SELECT * FROM scheduler_hosts WHERE host=?',h);
  const target=id=>one('SELECT * FROM plan_targets WHERE id=?',id);
  const changing=sid=>one("SELECT 1 FROM handoffs WHERE sid=? AND phase='copying'",sid);
  const mine=s=>s && !paused() && host(role)?.instance===instance && !changing(s.sid);
  const primary=s=>mine(s) && s.host===role && session(s.sid)?.generation===instance;
  const canEdit=(s,t)=>mine(s) && t.host===role && (target(t.id)?.kind!=='this_session' || primary(s));
  const current=(sid,id)=>one("SELECT * FROM plans WHERE sid=? AND id=? AND status!='deleted'",sid,id);
  const checkKind=(sid,t,kind,reserved)=>{
    if(!t?.id || !t.updatedAt || !belongs(t,sid))return false;
    if(kind==='this_session')return t.target?.kind==='session' && t.target.sessionId===sid;
    return t.target?.kind===kind || (kind==='new_once' && !!reserved &&
      t.target?.kind==='session' && t.target.sessionId===reserved);
  };
  function save(sid,t,kind,transfer=false) {
    const known=target(t.id);
    kind??=known?.kind||'this_session';
    if(!checkKind(sid,t,kind,known?.reserved))throw Error('DSH target changed');
    const p=one('SELECT * FROM plans WHERE id=?',t.id);
    if(p && (p.sid!==sid || (!transfer && p.host!==role)))throw Error('Schedule ownership changed');
    write("INSERT INTO plans VALUES(?,?,?,?,?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET "+
      "host=excluded.host,title=excluded.title,prompt=excluded.prompt,rule=excluded.rule,status=excluded.status,"+
      "due=excluded.due,modified=excluded.modified,last=excluded.last,issue=NULL",
      t.id,sid,role,t.title,t.prompt,t.rrule||'',t.status,t.scheduledAt||'',t.updatedAt,JSON.stringify(t.lastDelivery||null));
    // Preserve the native destination shape for remote list calls. A
    // converted new_once is a native session but stays independently owned.
    write('INSERT OR REPLACE INTO metadata VALUES(?,?)','schedule-target/'+t.id,JSON.stringify(t.target));
    write("INSERT INTO plan_targets VALUES(?,?,?,?,1) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,"+
      "reserved=excluded.reserved,revision=revision+1",t.id,kind,t.target.sessionId||'',role);
    write("UPDATE replicas SET state=CASE WHEN host=? THEN 'removed' ELSE 'retired' END "+
      "WHERE plan=? AND generation<>? AND state='current'",role,t.id,instance);
    write("UPDATE replicas SET state='removed' WHERE plan=? AND host=? AND state='retired'",t.id,role);
    write("INSERT OR REPLACE INTO replicas VALUES(?,?,?,?,'current',?)",t.id,role,t.id,instance,t.updatedAt);
  }
  function unresolved(row) {
    return one('SELECT * FROM creations WHERE key=? AND sid=? AND host=? AND task IS NULL',row.key,row.sid,role);
  }
  function finish(row,t,kind,code='',detail='') {
    atomic(()=>{
      if(!primary(session(row.sid)) || !unresolved(row))throw Error('Schedule creation changed');
      if(t)save(row.sid,t,kind);
      write('UPDATE creations SET task=? WHERE key=? AND sid=? AND host=? AND task IS NULL',t?.id||'',row.key,row.sid,role);
      write('UPDATE creation_evidence SET phase=?,native=?,checked=?,code=?,detail=? WHERE key=?',
        t?'linked':'closed',t?.id||'',Date.now(),code,detail,row.key);
      issue(row.sid,null);
    });
  }
  async function candidates(row,evidence) {
    if(!Array.isArray(JSON.parse(row.before_ids)))throw Error('Missing creation snapshot');
    const before=new Set(JSON.parse(row.before_ids));
    const all=await schedule.catalog();
    const seen=new Set(all.map(t=>t.id));
    if([...before].some(id=>!seen.has(id)))throw Error('Schedule history incomplete');
    if(evidence?.storage && evidence.storage!==storage(role))throw Error('Original schedule storage unavailable');
    return all.filter(t=>belongs(t,row.sid) && !before.has(t.id) && !one('SELECT 1 FROM plans WHERE id=?',t.id));
  }
  async function recover(row,manual) {
    const sid=row.sid;
    if(creating.has(sid)||row.host!==role||!primary(session(sid)))return;
    const ev=one('SELECT * FROM creation_evidence WHERE key=?',row.key);
    if(ev?.instance===instance && ev.phase==='writing')return;
    const kind=ev?.target||'this_session';
    const matches=await candidates(row,ev);
    const t=matches[0];
    if(matches.length>1 || (t && (!checkKind(sid,t,kind) || fingerprint(t)!==row.fingerprint ||
        (ev?.native && ev.native!==t.id) || (t.createdAt && Date.parse(t.createdAt)<row.created-1000))))
      throw Error('Ambiguous schedule creation. Check the original host.');
    if(!ev && storage(role) && statSync(folder(role)).birthtimeMs>row.created)
      throw Error('Original schedule storage unavailable');
    if(!t && (ev?.native || !storage(role) || !row.fingerprint))throw Error('Native schedule not available');
    const result={task:t?.id||'',modified:t?.updatedAt||'',status:t?.status||'',title:t?.title||''};
    if(manual){
      if(!manual.confirm)return result;
      if(manual.task!==result.task||manual.modified!==result.modified)throw Error('Schedule changed during review');
    }else{
      // An exception from an operation that may still be completing never
      // clears a live writer. A previous process must actually have exited.
      if(ev && !ev.native && ev.instance===instance && !inputCodes.has(ev.code))return;
      if(!t){
        if(!storage(role) || !row.fingerprint || (await candidates(row,ev)).length)return;

      }else if(!ev?.native && (!t.createdAt || !t.involvedSessionIds?.includes(sid) ||
        Math.abs(Date.parse(t.createdAt)-row.created)>30000))return;
    }
    if(t){
      const check=await schedule.view({id:t.id});
      if(check.updatedAt!==t.updatedAt||fingerprint(check)!==row.fingerprint)throw Error('Schedule changed during recovery');
    }
    if(creating.has(sid))return;
    finish(row,t,kind,ev?.code,ev?.detail);
    return result;
  }
  async function reconcile(sid) {
    for(const row of many('SELECT * FROM creations WHERE host=? AND sid=? AND task IS NULL',role,sid)){
      try{await recover(row)}catch{issue(sid,'schedule creation needs review')}
    }
  }
  async function review(req) {
    const s=session(req.sid);
    const row=s && s.owner===req.owner && unresolved(req);
    if(!row)throw Error('Refresh schedule review');
    const result=await recover(row,req);
    if(!result)throw Error('Schedule review unavailable');
    return result;
  }
  async function create(s,args,key,invoke) {
    const sid=s.sid;
    const prior=one('SELECT c.*,e.code,e.detail FROM creations c LEFT JOIN creation_evidence e USING(key) WHERE key=? AND sid=?',key,sid);
    if(prior){
      if(prior.task===null)return decline('Creation pending. Check schedule_list and review this attempt.');
      if(!prior.task)return decline((prior.code||'closed')+': '+(prior.detail||'No task created.')+' Correct the input in a new call.');
      const plan=current(sid,prior.task);
      if(plan && plan.host===role){
        const linked=await schedule.view({id:prior.task});
        if(linked?.target && active(sid,linked) && belongs(linked,sid))return answer(model(linked));
      }
      return decline('already_created: '+prior.task+' was already registered. Use schedule_list.');
    }
    if(!primary(s)||creating.has(sid))return decline('Another schedule creation or transfer is in progress.');
    creating.add(sid);
    const row={key,sid,host:role,fingerprint:fingerprint(args),created:Date.now()};
    try{
      row.before_ids=JSON.stringify((await schedule.catalog()).filter(t=>belongs(t,sid)).map(t=>t.id));
      const ok=atomic(()=>{
        if(!primary(s)||one('SELECT 1 FROM creations WHERE sid=? AND task IS NULL',sid))return false;
        write('INSERT INTO creations VALUES(?,?,?,?,NULL,?,?)',key,sid,role,row.before_ids,row.created,row.fingerprint);
        write("INSERT INTO creation_evidence VALUES(?,?,?,?,'writing',NULL,NULL,?,NULL)",key,instance,storage(role),args.target,Date.now());
        return true;
      });
      if(!ok)return decline('Review the pending creation before creating another schedule.');
      let result,problem;
      try{
        result=await invoke();
        if(result?.isError || !result?.value?.id)throw result;
        const t=result.value;
        if(JSON.parse(row.before_ids).includes(t.id) || one('SELECT 1 FROM plans WHERE id=?',t.id))
          throw Error('Returned a previous schedule ID');
        write("UPDATE creation_evidence SET native=?,phase='reading' WHERE key=? AND instance=?",t.id,key,instance);
        const read=await schedule.view({id:t.id});
        if(read.id!==t.id || (t.updatedAt && t.updatedAt!==read.updatedAt) || !checkKind(sid,read,args.target))
          throw Error('Schedule read-back changed');
        finish(row,read,args.target);
        return result;
      }catch(error){problem=reason(error)}
      const {code,message}=problem;
      write("UPDATE creation_evidence SET phase='unknown',code=?,detail=?,checked=? WHERE key=? AND instance=?",
        code,message,Date.now(),key,instance);
      if(inputCodes.has(code)){
        try{
          if(!(await candidates(row)).length){
            finish(row,null,args.target,code,message);
            return answer({code,message:message+' Correct the invalid fields and retry with a new call.'});
          }
        }catch{} // A second failure must not replace the native reason.
      }
      issue(sid,'schedule creation needs review');
      return decline(code+': '+message+' Creation unconfirmed. Check schedule_list and review the original host before retrying.');
    }finally{creating.delete(sid)}
  }

  function active(sid,t){
    const known=target(t.id);
    if(t.target.kind==='session' && t.target.sessionId===sid)return 'this_session';
    if(t.target.kind==='session' && known?.reserved===t.target.sessionId && known.kind==='new_once')return 'new_once';
    if(['new_once','new'].includes(t.target.kind))return t.target.kind;
  }
  function observe(sid,t){
    const kind=active(sid,t);
    if(!kind || !checkKind(sid,t,kind,target(t.id)?.reserved)){
      write("UPDATE plans SET status='unverified',issue='target changed' WHERE id=? AND host=?",t.id,role);
      return;
    }
    save(sid,t,kind);
  }
  async function listed(sid,args,bound){
    const rows=bound?many("SELECT p.*,t.kind AS target,t.reserved FROM plans p LEFT JOIN plan_targets t ON p.id=t.id "+
      "WHERE p.sid=? AND p.status NOT IN ('deleted','unverified') ORDER BY p.status='active' DESC,p.due",sid)
      .map(p=>({id:p.id,title:p.title,kind:'rrule',rrule:p.rule,prompt:p.prompt,status:p.status,updatedAt:p.modified,
        scheduledAt:p.due,scheduledAtLocal:p.due,target:JSON.parse(one(
          'SELECT value FROM metadata WHERE key=?','schedule-target/'+p.id)?.value||'null') ||
          (p.target==='new'?{kind:'new',create:{}}:p.target==='new_once'?
           {kind:'new_once',sessionId:p.reserved,create:{}}:{kind:'session',sessionId:sid})})):
      (await schedule.catalog()).filter(t=>t.target?.sessionId===sid && !one('SELECT 1 FROM plans WHERE id=?',t.id)).map(model);
    const matches=rows.filter(t=>args.active===undefined||(t.status==='active')===args.active);
    const offset=args.offset??0,limit=args.limit??10;
    if(!Number.isInteger(offset)||offset<0||!Number.isInteger(limit)||limit<1||limit>100)
      return answer({code:'invalid_rule',message:'Use a nonnegative offset and a limit between 1 and 100.'});
    const items=matches.slice(offset,offset+limit);
    return answer({items,total:matches.length,shown:items.length,offset,limit});
  }
  async function editTask(s,p,args,key,invoke){
    const task=await schedule.view({id:p.id});
    if(!canEdit(s,p)||!task?.target||!active(s.sid,task)||!belongs(task,s.sid)||task.updatedAt!==args.expectedUpdatedAt)
      return answer({id:p.id,code:'schedule_conflict'});
    if(args.target!==undefined && (!targets.includes(args.target)||!primary(s)||task.executionActive))
      return decline('Select a valid target on the current scheduler after execution completes.');
    const patch={};
    for(const field of ['title','prompt','active'])if(args[field]!==undefined)patch[field]=args[field];
    if(args.rrule!==undefined)patch.timing={kind:'rrule',rrule:args.rrule};
    if(args.target!==undefined)patch.target=targetFor(args.target,s);
    if(!['delete','update'].includes(args.action)||(args.action==='delete')===!!Object.keys(patch).length)
      return decline('invalid_selector: update requires changes. Delete accepts no changes.');
    if(!write("INSERT OR IGNORE INTO plan_edits VALUES(?,?,?,?,'editing',?)",key,s.sid,p.id,task.updatedAt,Date.now()).changes)
      return decline('This edit was already submitted. Refresh schedule_view.');
    let result,confirmed=false;
    try{
      if(invoke)result=await invoke();
      else{
        const edited=await schedule.edit({action:args.action,id:p.id,expectedUpdatedAt:task.updatedAt,
          ...(args.action==='delete'?{}:{patch})},s.sid);
        result=answer(edited.kind?model(edited):edited);
      }
      confirmed=!result?.isError && !result?.value?.code;
      return result;
    }finally{
      const read=await schedule.view({id:p.id});
      if(canEdit(s,p)){
        atomic(()=>{
          if(read?.updatedAt)observe(s.sid,read);
          else if(read?.code==='schedule_not_found' || (confirmed && args.action==='delete'))
            write("UPDATE plans SET status='deleted' WHERE id=? AND host=?",p.id,role);
          write("UPDATE plan_edits SET state=?,updated=? WHERE key=?",confirmed?'confirmed':
            read?.updatedAt===task.updatedAt?'unchanged':'review',Date.now(),key);
        });
      }
    }
  }
  async function edit(req){
    const s=session(req.sid), p=current(req.sid,req.task);
    if(!s||!p||(req.owner && req.owner!==s.owner)||!canEdit(s,p))throw Error('Unknown schedule');
    const args={id:p.id,expectedUpdatedAt:req.modified,action:req.operation==='delete'?'delete':'update'};
    if(req.operation==='update'){
      if(req.prompt)args.prompt=req.prompt;
      if(req.rule)args.rrule=req.rule;
      if(req.target)args.target=req.target;
    }else if(['pause','resume'].includes(req.operation))args.active=req.operation==='resume';
    else if(req.operation!=='delete')throw Error('Invalid edit');
    const result=await editTask(s,p,args,hash([req.sid,args]));
    if(result.isError||result.value?.code)throw Error(result.value?.code||result.error.message);
  }
  async function execute(req,invoke) {
    const {sid,owner,name,args,key}=req;
    const s=session(sid);
    if(!s || s.owner!==owner || !mine(s))return decline('Scheduler unavailable or changing. Check schedule_list.');
    if(name==='schedule_list'||name==='schedule_create')await reconcile(sid);
    if(name==='schedule_list')return listed(sid,args,true);
    const p=args.id && current(sid,args.id);
    if(name!=='schedule_create'&&!p)return decline('Schedule not found in this session');
    const dest=p?.host||s.host;
    if(dest!==role){
      if(!invoke)return decline('Scheduler changed. Check schedule_list before retrying.');
      return forward(dest,{sid,owner,name,args,key,source:instance,destination:host(dest)?.instance});
    }
    if(name==='schedule_create'){
      const unknown=Object.keys(args).find(k=>!['title','prompt','target','rrule'].includes(k));
      if(unknown)return answer({code:'invalid_rule',message:'Unknown parameter '+(/^[a-zA-Z_]{1,40}$/.test(unknown)?unknown:'[field]')+
        '. Only title, prompt, target and rrule are supported.'});
      if(!targets.includes(args.target)||!key)return decline('Specify target this_session, new_once or new.');
      return create(s,args,key,invoke||async function(){
        const task=await schedule.create({title:args.title,prompt:args.prompt,timing:{kind:'rrule',rrule:args.rrule},
          target:targetFor(args.target,s)},sid);
        return answer(model(task));
      });
    }
    if(name==='schedule_view'){
      const result=await schedule.view({id:p.id});
      if(!result?.target || !active(sid,result)||!belongs(result,sid))return decline('Schedule changed. Check schedule_list.');
      return answer(model(result));
    }
    if(name==='schedule_edit')return editTask(s,p,args,key,invoke);
    return decline('Unknown schedule action');
  }
  async function peer(req){
    if(!open() || req.destination!==instance || host(role==='sdk'?'desktop':'sdk')?.instance!==req.source)
      throw Error('Scheduler instance changed');
    if(req.name==='offerTransfer'){
      const s=session(req.sid);
      if(!s || role!=='sdk' || s.owner!==req.owner || !primary(s) || ctx.get('agents').get(s.sid))
        return {ready:false};
      return schedule.serialize(async()=>atomic(()=>{
        if(!primary(s) || ctx.get('agents').get(s.sid) ||
          one("SELECT 1 FROM creations WHERE sid=? AND task IS NULL",s.sid))return {ready:false};
        const plans=many("SELECT p.id FROM plans p LEFT JOIN plan_targets t ON p.id=t.id "+
          "WHERE p.sid=? AND p.host=? AND p.status IN ('active','paused') AND coalesce(t.kind,'this_session')='this_session'",s.sid,role);
        write("INSERT OR REPLACE INTO handoffs VALUES(?,?,?,?,?,'copying',?,NULL,?)",
          s.sid,role,'desktop',instance,req.source,Date.now(),JSON.stringify(plans.map(p=>p.id)));
        return {ready:true};
      }));
    }
    return execute(req);
  }

  // Reuse the exact DSH record. The recurrence cursor, delivery floor, history,
  // pending message IDs, DST rules and pause state survive even a late takeover.
  async function takeover(s,agent){
    if(s.host===role||moving.has(s.sid)||paused()||host(role)?.instance!==instance)return;
    const sid=s.sid,old=host(s.host);
    const offered=()=>one("SELECT 1 FROM handoffs WHERE sid=? AND source=? AND previous=? "+
      "AND instance=? AND phase='copying'",sid,s.host,s.generation,instance);
    if(!unavailable(old) && !offered())return;
    if(one('SELECT 1 FROM creations WHERE sid=? AND task IS NULL',sid))return;
    const items=many("SELECT p.* FROM plans p LEFT JOIN plan_targets t ON t.id=p.id "+
      "WHERE p.sid=? AND p.host=? AND coalesce(t.kind,'this_session')='this_session' "+
      "AND p.status NOT IN ('deleted','ended')",sid,s.host);
    const plans=items.map(p=>p.id);
    moving.add(sid);
    try{
      if(!agent)agent=await activate(ctx,{session:sid});
      if(agent.session.id!==sid || agent.session.header.origin==='subagent' || agent.status!=='idle')return;
      if(existsSync(join(home,'moving',sid+'.json')))return;
      const file=items.length?offline(s.host):{};
      if(items.length && old?.storage && old.storage!==storage(s.host))throw Error('Original schedule storage changed');
      const tasks=items.map(p=>{
        const raw=file[p.id];
        if(!raw)return {id:p.id,deleted:true};
        if(raw.record.id!==p.id || raw.target?.sessionId!==sid || raw.target.kind!=='session' ||
           !raw.involvedSessionIds?.includes(sid) || !raw.updatedAt || raw.updatedAt<p.modified)
          throw Error('Schedule changed outside Monitor');
        return {id:p.id,raw};
      });
      const same=()=>session(sid)?.host===s.host && session(sid)?.generation===s.generation &&
        host(role)?.instance===instance && (unavailable(host(s.host)) || offered()) && !paused();
      if(!atomic(()=>{
        if(!same()||one("SELECT 1 FROM handoffs WHERE sid=? AND phase='copying' AND destination<>?",sid,role))return false;
        write("INSERT OR REPLACE INTO handoffs VALUES(?,?,?,?,?,'copying',?,NULL,?)",
          sid,s.host,role,s.generation,instance,Date.now(),JSON.stringify(plans));
        return true;
      }))return;
      await schedule.serialize(async()=>{
        const table=(await schedule.getDomain()).table('tasks');
        for(const {id,raw,deleted} of tasks){
          if(!same())throw Error('Scheduler ownership changed');
          const existing=table.get(id);
          if(existing && (deleted||hash(existing)!==hash(raw))){
            const retired=one("SELECT * FROM replicas WHERE host=? AND plan=? AND state='retired' ORDER BY rowid DESC LIMIT 1",role,id);
            if(!retired||retired.modified!==existing.updatedAt)throw Error('Conflicting native schedule');
          }
          if(deleted){if(existing)await table.delete(id)}
          else if(!existing||hash(existing)!==hash(raw))await table.put(id,raw);
        }
        atomic(()=>{
          if(!same() || !one("SELECT 1 FROM handoffs WHERE sid=? AND instance=? AND phase='copying'",sid,instance))
            throw Error('Scheduler ownership changed');
          const original=items.length?offline(s.host):{};
          if(tasks.some(({id,raw})=>hash(raw||null)!==hash(original[id]||null)))throw Error('Schedule changed during transfer');
          for(const {id,raw,deleted} of tasks){
            if(deleted)write("UPDATE plans SET status='deleted' WHERE id=? AND sid=?",id,sid);
            else {
              write('INSERT OR REPLACE INTO metadata VALUES(?,?)',replicaKey(s.host,id),definition(raw));
              save(sid,schedule.entry(raw),'this_session',true);
            }
          }
          write('UPDATE sessions SET host=?,generation=?,updated=?,issue=NULL WHERE sid=?',role,instance,Date.now(),sid);
          write("UPDATE handoffs SET phase='complete',finished=? WHERE sid=? AND instance=?",Date.now(),sid,instance);
        });
        schedule.emitChanged();
        schedule.runtime.requestDrive();
      });
    }catch(e){
      atomic(()=>{
        if(session(sid)?.host===s.host){
          write("UPDATE handoffs SET phase='aborted',finished=? WHERE sid=? AND instance=? AND phase='copying'",Date.now(),sid,instance);
          issue(sid,'transfer pending: '+clean(e.message));
        }
      });
    }
    finally{moving.delete(sid)}
  }
  function register(){
    const prev=host(role);
    if(prev && prev.instance!==instance && prev.pid!==process.pid && alive(prev.pid))return false;
    const device=storage(role);
    if(prev?.storage && prev.storage!==device &&
       (one("SELECT 1 FROM plans WHERE host=? AND status IN ('active','paused')",role) ||
        one('SELECT 1 FROM creations WHERE host=? AND task IS NULL',role))){
      write("UPDATE sessions SET issue='original scheduler storage unavailable' WHERE host=?",role);
      return false;
    }
    write('INSERT OR REPLACE INTO scheduler_hosts VALUES(?,?,?,?,?)',role,instance,process.pid,Date.now(),device);
    const peer=host(role==='desktop'?'sdk':'desktop');
    if(peer?.pid && !alive(peer.pid))
      write('UPDATE scheduler_hosts SET pid=NULL,heartbeat=0 WHERE host=? AND instance=? AND pid=?',
        peer.host,peer.instance,peer.pid);
    // Source returned before commit. Fence an abandoned transfer and quarantine
    // only replicas whose exact pre-copy revision is documented.
    for(const row of many("SELECT * FROM handoffs WHERE source=? AND phase='copying'",role)){
      const dest=host(row.destination);
      if(dest?.instance===row.instance && !unavailable(dest))continue;
      for(const id of JSON.parse(row.detail)){
        const p=current(row.sid,id);
        if(p?.host===role)write("INSERT OR IGNORE INTO replicas VALUES(?,?,?,?,'retired',?)",
          id,row.destination,id,row.instance,p.modified);
      }
      write("UPDATE handoffs SET phase='aborted',finished=? WHERE sid=?",Date.now(),row.sid);
    }
    write("UPDATE sessions SET generation=? WHERE host=? AND generation IS NOT ? "+
      "AND NOT EXISTS(SELECT 1 FROM handoffs h WHERE h.sid=sessions.sid AND phase='copying')",instance,role,instance);
    return true;
  }
  // An admission survives a hard exit even when the turn/end listener
  // could not run. Read the durable occurrence, never enqueue it again.
  async function reconcileRuns(){
    const query=ctx.get('sessionQuery');
    if(!query?.observeSession)return;
    const pending=many("SELECT r.*,coalesce(i.consumed,r.message) AS input FROM runs r "+
      "LEFT JOIN run_inputs i ON i.sid=r.sid AND i.message=r.message "+
      "WHERE r.state='running' AND r.instance<>? AND NOT EXISTS "+
      "(SELECT 1 FROM scheduler_hosts h WHERE h.instance=r.instance AND h.pid IS NOT NULL)",instance);
    for(const sid of new Set(pending.map(r=>r.sid))){
      const s=session(sid);
      if(!s || changing(sid))continue;
      let obs;
      try{
        obs=await query.observeSession(sid);
        if(obs.header?.id!==sid || obs.inheritedEventCount || obs.header.origin==='subagent')continue;
        const cold=obs.source==='prepared';
        const events=obs.events.slice(0,cold?obs.persistedEventCount:undefined);
        for(const r of pending.filter(row=>row.sid===sid)){
          const index=events.findIndex(e=>e.type==='user/message' &&
            e.data?.source?.kind==='schedule' && e.data.id===r.input && e.surfaceOp?.op!=='replace');
          let state='uncertain', end;
          if(index>=0){
            const boundary=events.slice(index+1).find(e=>e.type==='turn/end'||e.type==='turn/start');
            if(boundary?.type==='turn/end'){
              end=boundary.time;
              const reason=boundary.data?.reason?.kind;
              state=reason==='completed'?'completed':
                ['aborted','cancelled','canceled'].includes(reason)?'aborted':reason?'failed':'uncertain';
            }else if(boundary || (cold && obs.persistedEventCount<obs.events.length)){
              state='aborted';
            }
          }
          write("UPDATE runs SET state=?,ended=? WHERE plan=? AND slot=? AND instance=? AND state='running' "+
            "AND NOT EXISTS (SELECT 1 FROM scheduler_hosts WHERE instance=? AND pid IS NOT NULL)",
            state,end||Date.now(),r.plan,r.slot,r.instance,r.instance);
        }
      }catch{issue(sid,'verify interrupted schedule in native history')}
      finally{obs?.[Symbol.dispose]?.()}
    }
  }
  function previousDefinition(replica,raw){
    if(raw.status!=='ended'||!raw.lastDelivery || replica.plan!==replica.native)return;
    const slot=Date.parse(raw.lastDelivery.scheduledAt);
    if(!Number.isFinite(slot))return;
    const p=one("SELECT p.*,r.message,r.slot,h.detail FROM plans p "+
      "JOIN handoffs h ON h.sid=p.sid AND h.phase='complete' AND h.destination=p.host "+
      "JOIN replicas c ON c.plan=p.id AND c.host=p.host AND c.state='current' AND c.native=p.id "+
      "AND c.generation=h.instance AND c.modified=p.modified "+
      "JOIN runs r ON r.plan=p.id AND r.sid=p.sid AND r.state='completed' AND r.slot=? "+
      "WHERE p.id=? AND p.status='ended' AND h.source=? AND h.previous=? "+
      "AND json_extract(p.last,'$.messageId')=r.message",slot,replica.plan,role,replica.generation);
    if(!p || !['sdk','desktop'].includes(p.host))return;
    try{
      const copied=JSON.parse(p.detail);
      if(!Array.isArray(copied) || !copied.includes(p.id) ||
         !host(p.host)?.storage || host(p.host).storage!==storage(p.host) ||
         host(role)?.storage!==storage(role))return;
      return transferredDefinition(offline(p.host)[p.id],p);
    }catch{return} // Missing or changing peer data is never permission to delete.
  }
  async function sync(){
    if(!open() || !schedule?.catalog || paused())return;
    if(!atomic(register))return;
    await reconcileRuns();
    const tasks=new Map((await schedule.catalog()).map(t=>[t.id,t]));
    if(host(role)?.instance!==instance)return;
    for(const p of many("SELECT * FROM plans WHERE host=? AND status!='deleted'",role)){
      if(changing(p.sid))continue;
      const t=tasks.get(p.id);
      if(!t){
        if(existsSync(join(folder(role),'schedule.json')) && !offline(role)[p.id])
          write("UPDATE plans SET status='deleted' WHERE id=? AND host=? AND modified=?",p.id,role,p.modified);
      }else if(t.target?.kind && (!target(p.id)||t.updatedAt!==p.modified||t.status!==p.status||
          !one("SELECT 1 FROM replicas WHERE plan=? AND generation=?",p.id,instance)))
        atomic(()=>observe(p.sid,t));
    }
    for(const row of many('SELECT DISTINCT sid FROM creations WHERE host=? AND task IS NULL LIMIT 32',role))
      await reconcile(row.sid);
    for(const p of many("SELECT r.* FROM replicas r JOIN plans p ON p.id=r.plan WHERE r.host=? "+
        "AND r.state='retired' AND p.host<>? ORDER BY r.rowid DESC",role,role)){
      const t=tasks.get(p.native);
      if(!t){
        if(existsSync(join(folder(role),'schedule.json')) && !offline(role)[p.native])
          write("UPDATE replicas SET state='removed' WHERE plan=? AND host=? AND state='retired'",p.plan,role);
        continue;
      }
      if(t.executionActive)continue;
      await schedule.serialize(async()=>{
        if(!one("SELECT 1 FROM plans WHERE id=? AND host<>?",p.plan,role))return;
        const table=(await schedule.getDomain()).table('tasks');
        const raw=table.get(p.native);
        if(!raw || raw.pendingDelivery || host(role)?.instance!==instance ||
           !one("SELECT 1 FROM replicas WHERE plan=? AND host=? AND generation=? AND state='retired'",
                p.plan,role,p.generation))return;
        const proof=one('SELECT value FROM metadata WHERE key=?',replicaKey(role,p.plan))?.value ??
          previousDefinition(p,raw);
        if(raw.updatedAt===p.modified || completedReplica(raw,proof,slot=>one(
          "SELECT 1 FROM runs WHERE plan=? AND sid=? AND slot=? AND state='completed'",
          p.plan,raw.target.sessionId,slot))){
          await table.delete(p.native);
          write("UPDATE replicas SET state='removed' WHERE plan=? AND host=? AND state='retired'",p.plan,role);
          schedule.emitChanged();
        }
      });
    }
    for(const s of many("SELECT * FROM sessions WHERE host<>? AND EXISTS(SELECT 1 FROM plans p "+
      "LEFT JOIN plan_targets t ON p.id=t.id WHERE p.sid=sessions.sid AND p.host=sessions.host "+
      "AND p.status IN ('active','paused') AND coalesce(t.kind,'this_session')='this_session')",role)){
      const source=host(s.host);
      if(unavailable(source))await takeover(s);
      else if(role==='desktop' && s.host==='sdk'){
        const writer=ctx.get('agents').get(s.sid);
        if(!writer || writer.status!=='idle' || existsSync(join(home,'moving',s.sid+'.json')))continue;
        // Only arbitrate near an actual due time. A direct desktop notification
        // on its own never transfers the scheduler or releases a native writer.
        const due=many("SELECT p.due FROM plans p LEFT JOIN plan_targets t ON p.id=t.id "+
          "WHERE p.sid=? AND p.host=? AND p.status='active' AND coalesce(t.kind,'this_session')='this_session'",s.sid,s.host)
          .some(p=>Date.parse(p.due)<=Date.now()+15000);
        if(!due)continue;
        try{
          if(changing(s.sid) || (await forward('sdk',{name:'offerTransfer',sid:s.sid,owner:s.owner,
               source:instance,destination:source.instance})).ready)await takeover(s,writer);
        }catch{issue(s.sid,'waiting for active scheduler')}
      }
    }
  }
  function dispose(){
    if(open())write('UPDATE scheduler_hosts SET pid=NULL,heartbeat=0 WHERE host=? AND instance=?',role,instance);
  }
  return {sync,primary,review,listed,edit,execute,peer,takeover,dispose,register};
}
