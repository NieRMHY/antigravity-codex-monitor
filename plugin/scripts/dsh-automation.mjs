// Native DSH session hooks. The local SQLite inbox survives the dispatch socket and process.
import {existsSync, realpathSync, lstatSync} from 'node:fs';
import {createRequire} from 'node:module';
import {join, resolve} from 'node:path';
import {createHash, randomBytes} from 'node:crypto';
import {setTimeout as delay} from 'node:timers/promises';
import {notifier} from './dsh-alerts.mjs';
import {home, validate, activate, releaseIdleSdk} from './dsh-session.mjs';

const services = new WeakMap();
const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const uid = () => randomBytes(16).toString('hex');
const ranks = ['read-only','workspace-write','danger-full-access'];
const names = ['schedule_create','schedule_list','schedule_view','schedule_edit'];
const decline = message => ({isError:true,error:{message},content:[{type:'text',text:message}]});
const answer = value => ({isError:false,value,content:[{type:'text',text:JSON.stringify(value)}]});
const keyOf = s => 'session/'+s.sid;
function access(db, s) {
  const scopes=['global','chat/'+s.owner,keyOf(s)];
  const rows=scopes.map(k=>db.prepare('SELECT * FROM settings WHERE scope=?').get(k));
  const chosen=rows.find(r=>r?.choice==='deny') || [...rows].reverse().find(r=>r?.choice==='allow');
  return {allowed:chosen?.choice==='allow',denied:chosen?.choice==='deny',
    response:chosen?.response||'diagnose',stamp:rows.map(r=>r?.rev||0).join('.')};
}
function transaction(db, fn) {
  db.exec('BEGIN IMMEDIATE');
  try { const value=fn(); db.exec('COMMIT'); return value; }
  catch(e) { db.exec('ROLLBACK'); throw e; }
}
export function attachAutomation(ctx, agent, req, expected, preset) {
  const handle=services.get(ctx);
  if (!handle && req.automationToken) throw Error('Reload the Monitor bridge before enabling session access.');
  return handle?.attach(agent,req,expected,preset);
}
export function installAutomation(ctx, role, instance=uid()) {
  if(services.has(ctx))return services.get(ctx);
  const file=join(home,'automation.sqlite'), schedule=ctx.get('schedule');
  let db, closed=false, database;
  const attached=new WeakMap(), live=new Map(), mounted=new Map();
  const idleSince=new WeakMap();
  const one=(sql,...values)=>db.prepare(sql).get(...values);
  const many=(sql,...values)=>db.prepare(sql).all(...values);
  const write=(sql,...values)=>db.prepare(sql).run(...values);
  const open=()=>{
    if(closed) return false;
    if(db) return true;
    if(!existsSync(file)) return false;
    if(lstatSync(file).isSymbolicLink() || realpathSync(file)!==resolve(file)) throw Error('Unsafe DSH automation path');
    const driver=createRequire(import.meta.url)('node:sqlite');
    const candidate=new driver.DatabaseSync(file,{allowExtension:false});
    candidate.exec('PRAGMA trusted_schema=OFF;PRAGMA busy_timeout=3500');
    try {
      const meta=Object.fromEntries(candidate.prepare('SELECT key,value FROM metadata').all().map(r=>[r.key,r.value]));
      if(!meta.instance || realpathSync(meta.home)!==realpathSync(resolve(home,'..'))) throw Error('DSH profile changed');
      database=meta.instance;
      db=candidate;
    } finally { if(!db)candidate.close(); }
    return true;
  };
  const session=sid=>open() && one('SELECT * FROM sessions WHERE sid=? AND profile=?',sid,database);
  const issue=(sid,msg)=>write('UPDATE sessions SET issue=? WHERE sid=?',msg,sid);
  const paused=()=>one("SELECT 1 FROM metadata WHERE key='rollback'");
  const retired=s=>!!one('SELECT 1 FROM metadata WHERE key=?','retired/'+s.owner);
  const owned=(sid,id)=>one("SELECT * FROM plans WHERE id=? AND host=? AND sid=? AND status!='deleted'",id,role,sid);
  const sandbox=a=>ctx.get('sandboxPolicy').overrideOf(a.session)??ctx.get('sandboxPolicy').defaultMode;
  const fresh=s=>s.host===role && s.generation===instance && !paused();
  function mount(agent){
    const sid=agent.session.id;
    const s=session(sid), current=attached.get(agent);
    const should=s && s.host===role && !paused() && !retired(s) && agent.session.header.origin!=='subagent' &&
      !['off','turn'].includes(current?.mode) && (access(db,s).allowed || current?.mode==='once');
    if(mounted.has(agent)&&!should){mounted.get(agent)();mounted.delete(agent)}
    if(should&&!mounted.has(agent)) {
      const remove=notifier(agent,(data,call)=>{
        const run=live.get(agent.session);
        if(!run || run.disabled)return false;
        return enqueue(agent,run,data,call);
      },undefined,()=>live.get(agent.session));
      mounted.set(agent,remove);
    }
  }
  ctx.on('agent/created',({agent})=>{mount(agent)});
  ctx.on('agent/disposed',({agent})=>{
    mounted.get(agent)?.();
    mounted.delete(agent);
  });
  function bind(agent,req,expected,preset) {
    const sid=agent.session.id;
    if(!req.automationToken) {
      if(session(sid) && !req.goal) throw Error('Missing Monitor session binding. Reconnect to the original host.');
      return;
    }
    if(!open() || paused())throw Error('DSH automation disabled');
    const grant=transaction(db,()=>{
      const t=one('SELECT * FROM tickets WHERE token=?',req.automationToken);
      const prev=session(sid);
      if(!t||t.request!==req.request||t.expires<Date.now()||t.resume!==(req.session||'')||t.host!==role||
          t.instance!==instance||t.profile!==database|| (t.resume && t.resume!==sid)||
          (prev && (prev.owner!==t.owner||prev.host!==role)))
        throw Error('DSH session ownership changed');
      const bound={sid,owner:t.owner};
      if(retired(bound))throw Error('Original Monitor conversation removed.');
      const p=access(db,bound);
      if(t.mode==='session' && (p.stamp!==t.version || p.denied || (t.grant_scope==='inherit'&&!p.allowed)))
        throw Error('Refresh DSH notification authorization.');
      const ceiling=sandbox(agent);
      if(!ranks.includes(ceiling))throw Error('Unverified DSH access');
      if(prev && one("SELECT 1 FROM plans WHERE sid=? AND status NOT IN ('ended','deleted')",sid) &&
          (ranks.indexOf(ceiling)>ranks.indexOf(prev.ceiling)||prev.cwd!==JSON.stringify(expected)||prev.preset!==preset))
        throw Error('Existing schedules require the original workspace, preset and permission ceiling.');
      write(`INSERT INTO sessions(sid,owner,host,preset,cwd,ceiling,generation,updated,profile)
        VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(sid) DO UPDATE SET preset=excluded.preset,cwd=excluded.cwd,
        ceiling=excluded.ceiling,generation=excluded.generation,updated=excluded.updated,issue=NULL`,
        sid,t.owner,role,preset,JSON.stringify(expected),ceiling,instance,Date.now(),database);
      if(t.mode==='session' && ['session','chat','global'].includes(t.grant_scope)){
        const key={session:keyOf(bound),chat:'chat/'+t.owner,global:'global'}[t.grant_scope];
        write(`INSERT INTO settings VALUES(?,'allow','diagnose',1) ON CONFLICT(scope) DO UPDATE SET
               choice='allow',response='diagnose',rev=rev+1`,key);
      }
      write('DELETE FROM tickets WHERE token=?',req.automationToken);
      return t;
    });
    const current={mode:grant.grant_scope==='turn'?'once':grant.mode,request:req.request};
    attached.set(agent,current);
    mount(agent);
    return ()=>{attached.delete(agent);mount(agent)};
  }
  function enqueue(a,run,data,call){
    if(live.get(a.session)!==run||!run.valid)return false;
    return transaction(db,()=>{
      const s=session(a.session.id), p=access(db,s);
      if(!fresh(s)||retired(s)||run.stamp!==p.stamp||p.denied||(!p.allowed&&!run.once))return false;
      const source=hash([s.sid,run.msg,call]), severity=data.severity??'warning';
      const wake=data.delivery==='wake'||(data.delivery!=='record'&&severity!=='info');
      const fault=hash([data.dedupe_key||data.message.trim(),severity]);
      if(one('SELECT 1 FROM notices WHERE source=?',source))return 'merged';
      const previous=one(`SELECT id FROM notices WHERE sid=? AND stamp=? AND fault=? AND created>?
          AND state IN ('queued','delivered','sending') AND resolved=0 ORDER BY created DESC LIMIT 1`,
          s.sid,p.stamp,fault,Date.now()-(data.dedupe_key?1800000:60000));
      const state=!wake?'recorded':previous?'merged':'queued';
      write(`INSERT INTO notices(id,sid,owner,stamp,source,severity,body,fault,state,created,response)
             VALUES(?,?,?,?,?,?,?,?,?,?,?)`,uid(),s.sid,s.owner,p.stamp,source,severity,data.message.trim(),fault,
             state,Date.now(),run.once?'once':p.response);
      if(state==='merged')write('UPDATE notices SET repeats=repeats+1 WHERE id=?',previous.id);
      if(!wake && data.dedupe_key && severity==='info'){
        for(const level of ['warning','error'])
          write('UPDATE notices SET resolved=1 WHERE sid=? AND fault=?',s.sid,hash([data.dedupe_key,level]));
      }
      return state;
    });
  }
  function save(sid,t) {
    if(t?.target?.kind!=='session'||t.target.sessionId!==sid||!t.updatedAt)throw Error('DSH target changed');
    write(`INSERT INTO plans VALUES(?,?,?,?,?,?,?,?,?,?,NULL)
      ON CONFLICT(id) DO UPDATE SET title=excluded.title,prompt=excluded.prompt,rule=excluded.rule,status=excluded.status,
      due=excluded.due,modified=excluded.modified,last=excluded.last,issue=NULL WHERE sid=excluded.sid AND host=excluded.host`,
      t.id,sid,role,t.title,t.prompt,t.rrule||'',t.status,t.scheduledAt||'',t.updatedAt,
      JSON.stringify(t.lastDelivery||null));
    if(!owned(sid,t.id))throw Error('Schedule belongs to another session');
  }
  async function sync() {
    if(!open()||!schedule?.catalog)return;
    const tasks=new Map((await schedule.catalog()).map(t=>[t.id,t]));
    for(const p of many("SELECT * FROM plans WHERE host=? AND status!='deleted'",role)){
      const t=tasks.get(p.id);
      if(!t)write("UPDATE plans SET status='deleted' WHERE id=?",p.id);
      else if(t.target?.sessionId!==p.sid)write("UPDATE plans SET status='unverified',issue='target changed' WHERE id=?",p.id);
      else if(t.updatedAt!==p.modified||t.status!==p.status)save(p.sid,t);
    }
  }
  const edit=async req=>{
    const s=session(req.sid);
    if(!s||s.host!==role||!owned(s.sid,req.task)||paused())throw Error('Unknown schedule');
    const task=await schedule.view({id:req.task});
    if(task.target?.sessionId!==s.sid||task.updatedAt!==req.modified)throw Error('Refresh schedule');
    const change={id:req.task,expectedUpdatedAt:req.modified,action:req.operation==='delete'?'delete':'update'};
    if(change.action!=='delete'){
      if(req.operation==='update')change.patch={...(req.prompt?{prompt:req.prompt}:{}),
        ...(req.rule?{timing:{kind:'rrule',rrule:req.rule}}:{})};
      else if(['pause','resume'].includes(req.operation))change.patch={active:req.operation==='resume'};
      else throw Error('Invalid edit');
    }
    await schedule.edit(change,s.sid);
    await sync();
  };
  const creating=new Set();
  // An interrupted create may have committed in DSH without returning
  // its result. Never reissue it. A local user can inspect and explicitly
  // confirm the exact native ID and revision, or close an empty attempt.
  const review=async req=>{
    const s=session(req.sid);
    if(!s||s.host!==role||s.owner!==req.owner||paused()||creating.has(s.sid))
      throw Error('Schedule review unavailable');
    const row=one('SELECT * FROM creations WHERE key=? AND sid=? AND host=? AND task IS NULL',req.key,s.sid,role);
    if(!row)throw Error('Refresh schedule review');
    const before=new Set(JSON.parse(row.before_ids));
    const rows=(await schedule.catalog()).filter(t=>t.target?.sessionId===s.sid && !before.has(t.id) &&
      !one('SELECT 1 FROM plans WHERE id=?',t.id));
    if(rows.length>1 || rows.some(t=>hash([t.title,t.prompt,t.rrule])!==row.fingerprint))
      throw Error('Ambiguous schedule creation');
    const t=rows[0];
    const result={task:t?.id||'',modified:t?.updatedAt||'',status:t?.status||'',title:t?.title||''};
    if(req.confirm){
      if(req.task!==result.task || req.modified!==result.modified || paused() || creating.has(s.sid))
        throw Error('Schedule changed during review');
      transaction(db,()=>{
        if(!write("UPDATE creations SET task=? WHERE key=? AND task IS NULL",result.task,req.key).changes)
          throw Error('Already reviewed');
        if(t)save(s.sid,t);
        issue(s.sid,null);
      });
    }
    return result;
  };
  const api={attach:bind,edit,sync,review,instance};
  services.set(ctx,api);
  const listed=async(sid,args,bound)=>{
    const rows=(await schedule.catalog()).filter(t=>t.target?.sessionId===sid && (!bound || owned(sid,t.id))
      && (args.active===undefined || (t.status==='active')===args.active));
    const offset=Math.max(0,Number(args.offset)||0),limit=Math.max(1,Math.min(100,Number(args.limit)||10));
    const items=rows.slice(offset,offset+limit).map(({id,title,kind,rrule,prompt,scheduledAt,target,status,updatedAt})=>
      ({id,title,kind,rrule,prompt,scheduledAt,target,status,updatedAt,scheduledAtLocal:scheduledAt}));
    return answer({items,total:rows.length,shown:items.length,offset,limit});
  };
  ctx.on('tools/execute',async(exec,next)=>{
    if(!exec.name?.startsWith('schedule_'))return next();
    const a=exec.agent,sid=a?.session?.id;
    if(!sid)return decline('Unknown schedule caller');
    const s=session(sid);
    if(!s){
      const h=a.session.header;
      if(role==='sdk'||h.origin==='subagent'||h.delegationDepth>0)
        return decline('Only bound main sessions can schedule');
      // Native forks inherit the transcript, including IDs, but ordinary
      // forks do not retain a parentSession. Do not inherit task access.
      if((h.isSeeded||h.parentSession||h.origin==='side'||h.origin==='rewind') && db &&
          one("SELECT 1 FROM sessions WHERE host='desktop' LIMIT 1")){
        const args=exec.arguments||{};
        try {
          if(exec.name==='schedule_list')return await listed(sid,args,false);
          if(exec.name==='schedule_create'){
            if(args.target!=='this_session')return decline('Specify target this_session.');
          }else{
            if(!['schedule_edit','schedule_view'].includes(exec.name)||!args.id ||
               (await schedule.view({id:args.id})).target?.sessionId!==sid ||
               (exec.name==='schedule_edit' && args.target!==undefined))
              return decline('Schedule not found in this session');
          }
        }catch{return decline('Schedule not found in this session')}
      }
      return next();
    }
    const run=live.get(a.session),args=exec.arguments;
    if(!fresh(s)||!run?.valid||!names.includes(exec.name))return decline('This session cannot use this scheduler.');
    try{
      if(exec.name==='schedule_list')return await listed(sid,args,true);
      if(exec.name==='schedule_create'){
        if(args.target!=='this_session'||!exec.callId)return decline('Specify target this_session.');
        const key=hash([sid,run.msg,exec.callId]), fingerprint=hash([args.title,args.prompt,args.rrule]);
        const prior=one('SELECT * FROM creations WHERE key=? OR (sid=? AND task IS NULL AND fingerprint=?)',key,sid,fingerprint);
        if(prior)return decline(prior.task?'Already created. Read '+prior.task:'Unconfirmed creation. Check existing schedules before retrying.');
        if(creating.has(sid) || one('SELECT 1 FROM creations WHERE sid=? AND task IS NULL',sid))
          return decline('Review the pending schedule before creating another.');
        creating.add(sid);
        try{
          const before=(await schedule.catalog()).filter(t=>t.target?.sessionId===sid).map(t=>t.id);
          write('INSERT INTO creations VALUES(?,?,?,?,NULL,?,?)',key,sid,role,JSON.stringify(before),Date.now(),fingerprint);
          const result=await next();
          if(result?.isError){
            const extra=(await schedule.catalog()).some(t=>t.target?.sessionId===sid && !before.includes(t.id));
            if(!extra)write('DELETE FROM creations WHERE key=?',key);
            return result;
          }
          const id=result?.value?.id;
          if(!id||before.includes(id))throw Error('Unconfirmed schedule creation');
          const created=await schedule.view({id});
          transaction(db,()=>{save(sid,created);write('UPDATE creations SET task=? WHERE key=?',id,key)});
          return result;
        }finally{creating.delete(sid)}
      }
      if(!args.id || !owned(sid,args.id))return decline('Schedule not found in this session');
      const task=await schedule.view({id:args.id});
      if(task.target?.sessionId!==sid|| (exec.name==='schedule_edit' &&
          (args.expectedUpdatedAt!==task.updatedAt||args.target!==undefined)))
        return decline('Schedule changed. Refresh the current session.');
      const result=await next();
      if(exec.name==='schedule_edit')await sync();
      return result;
    } catch(e){issue(sid,'schedule operation needs review');return decline('Schedule operation not confirmed. Review before retrying.')}
  },{prepend:true});
  // Native 0.3 envelopes only constrain the expected set. Never authorize
  // from content. Each admitted member must have a durable native receipt.
  function envelope(m){
    const text=m.content?.[0]?.text||'';
    const lines=text.split('\n');
    const field=k=>lines.find(l=>l.startsWith(k+': '))?.slice(k.length+2);
    if(lines[0]==='[SCHEDULE REMINDER BATCH]'){
      const entries=JSON.parse(field('reminders_json'));
      if(Array.isArray(entries)&&entries.length)
        return entries.map(x=>[x.schedule_id,Date.parse(x.occurrence_at),hash(x.reminder_prompt)]);
    }else if(lines[0]==='[SCHEDULE REMINDER]'){
      return [[JSON.parse(field('schedule_id_json')),Date.parse(field('occurrence_at')),
        hash(JSON.parse(field('reminder_prompt_json')))]];
    }
    throw Error('unmatched schedule delivery');
  }
  async function admit(s,messages,run,agent) {
    const expected=new Map(messages.map(m=>[m.id,envelope(m)]));
    // Native delivery is committed after enqueue. Retain every task for a coalesced message.
    for(let retry=0;retry<80;retry++){
      // Desktop can restore an orphan into the current step before the
      // scheduler appends its replacement to the next-turn inbox. Only
      // consider a matching native message in that same session.
      const original=messages[0].id, batch=expected.get(original);
      const pending=messages.length===1 ? agent.inbox.nextTurn.find(m=>
        m.source?.kind==='schedule' && !expected.has(m.id) &&
        !m.content?.[0]?.text?.startsWith('[SCHEDULE CHANGE]\n') &&
        envelope(m).every(item=>batch.some(x=>hash(x)===hash(item)))) : undefined;
      const candidates=new Map(expected);
      if(pending)candidates.set(pending.id,envelope(pending));
      const ids=[...candidates.keys()];
      const found=[];
      for(const t of await schedule.catalog()){
        if(t.target?.sessionId!==s.sid||!owned(s.sid,t.id))continue;
        const records=schedule.history ? (await schedule.history({id:t.id,limit:100})).records : [t.lastDelivery];
        for(const r of records||[]){
          if(r && ids.includes(r.messageId) && r.targetSessionId===s.sid && Number.isFinite(Date.parse(r.scheduledAt)))
            found.push([t.id,Date.parse(r.scheduledAt),s.sid,r.messageId]);
        }
      }
      if(role==='sdk' && retry>=2){
        for(const id of ids)for(const row of many('SELECT * FROM deliveries WHERE message=? AND sid=?',id,s.sid)){
          if(owned(s.sid,row.plan)&&!found.some(x=>x[0]===row.plan&&x[1]===row.slot))
            found.push([row.plan,row.slot,s.sid,id]);
        }
      }
      const complete=ids.filter(id=>{
        const entries=candidates.get(id);
        const receipts=found.filter(x=>x[3]===id);
        return receipts.length===entries.length && entries.every(([plan,slot])=>
          receipts.some(x=>x[0]===plan && x[1]===slot));
      });
      // A crash between inbox flush and schedule commit may leave a stale
      // copy alongside its replacement. Drop only an identical occurrence
      // set with no receipt, retaining the fully acknowledged replacement.
      const stale=ids.filter(id=>!found.some(x=>x[3]===id) &&
        complete.some(other=>hash(candidates.get(id))===hash(candidates.get(other))));
      // A native batch commits its members one by one. On recovery only
      // the missing subset gets a new message. Keep the full original if
      // both receipts jointly and uniquely cover the original batch, and
      // the replacement's corresponding instructions are unchanged.
      const split=pending && complete.includes(pending.id) &&
        candidates.get(pending.id).length<batch.length && found.length===batch.length &&
        batch.every(([plan,slot])=>found.some(x=>x[0]===plan && x[1]===slot));
      if(split || (complete.length && complete.length+stale.length===ids.length)){
        if(split)run.coalesced={original,pending:pending.id};
        if(pending && complete.includes(pending.id) && stale.includes(messages[0].id))
          run.replacement=pending;
        run.ignore=new Set(stale);
        run.msg=split?original:complete.join(',');
        return transaction(db,()=>{
          if(paused())throw Error('scheduled access changed');
          if(found.some(([id,slot])=>one('SELECT 1 FROM runs WHERE plan=? AND slot=?',id,slot)))
            throw Error('duplicate or uncertain occurrence');
          for(const args of found)write("INSERT INTO runs VALUES(?,?,?,?,'running',?,NULL,?)",...args,Date.now(),instance);
          return found;
        });
      }
      await delay(40);
    }
    throw Error('unmatched schedule delivery');
  }
  const finish=(session,reason)=>{
    const run=live.get(session);
    if(!run)return;
    run.valid=false;
    live.delete(session);
    for(const [id,slot] of run.slots)
      write("UPDATE runs SET state=?,ended=? WHERE plan=? AND slot=? AND instance=? AND state='running'",
        reason,Date.now(),id,slot,instance);
  };
  ctx.on('session/event',(s,e)=>{
    if(e.type==='turn/end')finish(s,e.data.reason?.kind==='completed'?'completed':'failed');
  });
  ctx.on('agent/pre-step',async(step,next)=>{
    const a=step.agent, sid=a.session.id;
    const s=session(sid);
    if(!s||a.session.header.origin==='subagent'){
      if(role==='sdk' && step.messages?.some(m=>m.source?.kind==='schedule'))return {kind:'reject'};
      return next();
    }
    const incoming=step.messages||[];
    // DSH injects non-waking change notices with the same source as
    // deliveries. They carry no execution rights and no delivery receipt.
    const reminders=incoming.filter(m=>m.source?.kind==='schedule' &&
      !m.content?.[0]?.text?.startsWith('[SCHEDULE CHANGE]\n'));
    const ids=reminders.map(m=>m.id);
    const current=attached.get(a);
    if(!ids.length && live.has(a.session) && step.step!==1)return next();
    if(!ids.length && !incoming.length)return next();
    if(s.host!==role||paused()){
      if(ids.length){issue(sid,'different host or paused');return {kind:'reject'}}
      return next();
    }
    const user=incoming.filter(m=>m.source?.kind==='user');
    const own=current && user.some(m=>m.source.rpcId===current.request);
    const run={slots:[],valid:true,msg:ids.join(',')||user[0]?.id||uid(),once:own&&current.mode==='once'};
    try{
      if(ids.length){
        await validate(JSON.parse(s.cwd),ctx.get('workingDirectory').get(a.session));
        const actual=ranks.indexOf(sandbox(a));
        if(actual<0||actual>ranks.indexOf(s.ceiling)||ctx.get('agentPresets').presetForSession(a.session)!==s.preset)
          throw Error('scheduled access changed');
        run.slots=await admit(s,reminders,run,a);
      }
      const p=access(db,s);
      run.stamp=p.stamp;
      const tools=a.ctx.get('tools');
      const list=tools.selectBaseRoot?.(a)?.bindings?.(a)||[];
      const visible=names.every(n=>tools.get(n,a)||list.some(t=>t.name===n));
      const form=visible?(tools.get('run_code',a)?'program':'native'):'unavailable';
      if(live.has(a.session))finish(a.session,'uncertain');
      live.set(a.session,run);
      run.disabled=(current && (!own || ['turn','off'].includes(current.mode))) || (ids.length&&user.length);
      write('UPDATE sessions SET generation=?,tools=?,issue=?,updated=? WHERE sid=?',
        instance,form,visible?null:'schedule tools unavailable',Date.now(),sid);
      const result=await next();
      if(result.kind==='reject')finish(a.session,'rejected');
      else if(run.coalesced){
        if(!result.messages.some(m=>m.id===run.coalesced.original)||!a.inbox.remove(run.coalesced.pending))
          throw Error('unmatched schedule delivery');
      }
      else if(run.ignore?.size){
        if(run.replacement){
          if(!result.messages.some(m=>run.ignore.has(m.id)) || !a.inbox.remove(run.replacement.id))
            throw Error('unmatched schedule delivery');
          return {...result,messages:result.messages.map(m=>run.ignore.has(m.id)?run.replacement:m)};
        }
        return {...result,messages:result.messages.filter(m=>!run.ignore.has(m.id))};
      }
      return result;
    } catch(e) {
      finish(a.session,'uncertain');
      const known=['duplicate or uncertain occurrence','scheduled access changed','unmatched schedule delivery'];
      issue(sid,known.includes(e.message)?e.message:'unverified turn');
      return {kind:'reject'};
    }
  },{prepend:true});
  if(role==='sdk'){
    ctx.on('schedule/resolve-agent',async sid=>{
      const s=session(sid);
      if(!s||s.host!==role||paused())throw Error('Unbound SDK target');
      // Retry only before native enqueue. Never use schedule.run (it leaves the
      // pending occurrence intact), take a foreign lease or replay a model call.
      for(let attempt=0;!closed;attempt++){
        try{
          const agent=await activate(ctx,{session:sid});
          idleSince.delete(agent);
          return agent;
        }
        catch(e){
          issue(sid,'session busy or unavailable');
          if(attempt>=10 || paused())throw e;
          await delay(Math.min(4000,500*(attempt+1)));
        }
      }
      throw Error('Stopping SDK scheduler');
    },{prepend:true});
  }
  let syncing=false,driveAfter=0;
  const refresh=async()=>{
    if(syncing||closed)return;
    syncing=true;
    try{
      await sync();
      if(db && role==='sdk' && !paused() && Date.now()>driveAfter){
        // A failed activation is skipped until another native time input.
        // Request an ordinary due scan, never a manual run or a copy.
        const due=many("SELECT id,due,sid FROM plans WHERE host='sdk' AND status='active'")
          .filter(p=>Date.parse(p.due)+2000<Date.now());
        if(due.length){
          driveAfter=Date.now()+30000;
          if(typeof schedule.runtime?.requestDrive==='function')schedule.runtime.requestDrive();
          else for(const p of due)issue(p.sid,'verify overdue task and restart original SDK');
        }
      }
      if(db)for(const s of many('SELECT sid FROM sessions WHERE host=?',role)){
        const a=ctx.get('agents').get(s.sid);
        if(!a)continue;
        mount(a);
        // Release only handles created by this SDK. The scheduler remains
        // alive and will reacquire the session through normal DSH admission.
        if(role!=='sdk')continue;
        if(live.has(a.session)||attached.has(a)||a.status!=='idle'){
          idleSince.delete(a);
          continue;
        }
        if(!idleSince.has(a))idleSince.set(a,Date.now());
        if(Date.now()-idleSince.get(a)>6000){
          const soon=many("SELECT due FROM plans WHERE sid=? AND status='active'",s.sid)
            .some(p=>Date.parse(p.due)<Date.now()+3000);
          if(!soon)await releaseIdleSdk(a);
        }
      }
    }catch{}finally{syncing=false}
  };
  ctx.on('schedule/changed',()=>{void refresh()});
  void refresh();
  const timer=setInterval(refresh,3000);
  timer.unref();
  ctx.effect(()=>()=>{
    clearInterval(timer);
    for(const s of live.keys())finish(s,'uncertain');
    for(const release of mounted.values())release();
    closed=true;
    services.delete(ctx);
    db?.close();
  });
  return api;
}
