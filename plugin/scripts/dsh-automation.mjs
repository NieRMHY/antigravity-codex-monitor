// Native DSH session hooks. The local SQLite inbox survives the dispatch socket and process.
import {trackTree} from './dsh-stop.mjs';
import {scheduleControls} from './dsh-schedule-control.mjs';
import {existsSync, realpathSync, lstatSync} from 'node:fs';
import {createRequire} from 'node:module';
import {join, resolve} from 'node:path';
import {createHash, randomBytes} from 'node:crypto';
import {setTimeout as delay} from 'node:timers/promises';
import {notifier} from './dsh-alerts.mjs';
import {schedulePeer} from './dsh-dispatch.mjs';
import {schedules} from './dsh-schedules.mjs';
import {home, validate, activate, releaseIdleSdk, binding, identity} from './dsh-session.mjs';

const services = new WeakMap();
const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const uid = () => randomBytes(16).toString('hex');
// A native turn may combine reminders from several plans. Bind the control
// to every admitted occurrence, including its delivery ID and scheduler.
export function scheduleStopKey(instance,slots) {
  return hash([instance,slots.map(row=>hash(row)).sort()]);
}
const ranks = ['read-only','workspace-write','danger-full-access'];
const names = ['schedule_create','schedule_list','schedule_view','schedule_edit'];
const decline = message => ({isError:true,error:{message},content:[{type:'text',text:message}]});
const answer = value => ({isError:false,value,content:[{type:'text',text:JSON.stringify(value)}]});
const keyOf = s => 'session/'+s.sid;
export function access(db, s) {
  const scopes=['global','chat/'+s.owner,keyOf(s)];
  const rows=scopes.map(k=>db.prepare('SELECT * FROM settings WHERE scope=?').get(k));
  const chosen=rows.find(r=>r?.choice==='deny') || [...rows].reverse().find(r=>r?.choice==='allow');
  return {allowed:chosen?.choice==='allow',denied:chosen?.choice==='deny',
    choices:rows.map(r=>r?.choice||'inherit'),stamp:rows.map(r=>r?.rev||0).join('.')};
}
export function transaction(db, fn) {
  db.exec('BEGIN IMMEDIATE');
  try { const value=fn(); db.exec('COMMIT'); return value; }
  catch(e) { db.exec('ROLLBACK'); throw e; }
}
// While a Goal drives the agent only its bound native rounds can report.
export function isolateGoal(ctx,agent){
  return services.get(ctx)?.isolateGoal(agent) || (()=>{});
}
export async function reconcileInbox(ctx,agent) {
  return services.get(ctx)?.reconcileInbox(agent);
}
export function attachAutomation(ctx, agent, req, expected, preset) {
  const handle=services.get(ctx);
  if (!handle && req.automationToken) throw Error('Reload the Monitor bridge before enabling session access.');
  return handle?.attach(agent,req,expected,preset);
}
// Match session_routes.binding, including Goals without a scheduler row.
export function boundOwner(db,sid,before) {
  return before?.owner ?? (db.prepare("SELECT 1 FROM sqlite_master WHERE name='goal_bindings'").get()
    && db.prepare("SELECT owner FROM goal_bindings WHERE sid=?").get(sid)?.owner) ?? '';
}

// Freeze only messages already queued by this session's verified previous owner.
export function preserveQueue(db,sid,before,owner,stamp) {
  const previous=boundOwner(db,sid,before);
  if(!previous || previous===owner)return;
  db.prepare("INSERT OR IGNORE INTO metadata SELECT 'notice-route/'||id,owner FROM notices "+
    "WHERE sid=? AND owner=? AND state IN ('queued','sending','addressed','routing')").run(sid,previous);
  if(before)db.prepare('UPDATE converted_checks SET owner=?,stamp=? WHERE sid=? AND owner=?')
    .run(owner,stamp,sid,previous);
}

export function installAutomation(ctx, role, instance=uid(), startupHooks) {
  if(services.has(ctx))return services.get(ctx);
  const admitWith = (name, handler) => {
    if (startupHooks) startupHooks.set(name, handler);
    else ctx.on(name, handler, {prepend:true});
  };
  const file=join(home,'automation.sqlite'), schedule=ctx.get('schedule');
  let db, closed=false, database;
  const attached=new WeakMap(), live=new Map(), mounted=new Map();
  const peerTools=new Map();
  const idleSince=new WeakMap(), independentAgents=new Set();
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
      const meta=Object.fromEntries(candidate.prepare("SELECT key,value FROM metadata WHERE key IN ('instance','home')").all().map(r=>[r.key,r.value]));
      if(!meta.instance || realpathSync(meta.home)!==realpathSync(resolve(home,'..'))) throw Error('DSH profile changed');
      if(!candidate.prepare("SELECT 1 FROM sqlite_master WHERE name='scheduler_hosts'").get())return false;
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
  const manager=schedules({ctx,role,instance,one,many,write,session,issue,paused,open,owned,answer,decline,
    atomic:fn=>transaction(db,fn)});
  const {sync,review,edit,listed,peer}=manager;
  function environment(sid,operation,cwd,preset,ceiling){
    const prior=one('SELECT * FROM environments WHERE sid=? ORDER BY revision DESC LIMIT 1',sid);
    if(prior?.cwd===cwd && prior.preset===preset && prior.ceiling===ceiling)return;
    write('INSERT INTO environments VALUES(?,?,?,?,?,?,?)',sid,(prior?.revision||0)+1,operation,cwd,preset,ceiling,Date.now());
  }
  function diagnostic(s,run,code){
    if(!s||!run||retired(s)||run.owner!==s.owner)return;
    write(`INSERT INTO notice_failures(sid,owner,turn,code,updated) VALUES(?,?,?,?,?)
      ON CONFLICT(sid,turn,code) DO UPDATE SET count=count+1,updated=excluded.updated,recovered=NULL`,
      s.sid,s.owner,hash(run.msg),code,Date.now());
    write(`DELETE FROM notice_failures WHERE rowid IN (SELECT rowid FROM notice_failures
      WHERE sid=? ORDER BY updated DESC LIMIT -1 OFFSET 80)`,s.sid);
  }
  // DeepSeek's Standard adapter rejects non-object JSON before tool dispatch.
  // Give the next native retry a fixed, non-executable correction. Never replay
  // the original arguments, which the provider may include in its error text.
  ctx.on('agent/request-error',({agent,failure},next)=>{
    const run=live.get(agent.session);
    if(run?.valid && mounted.has(agent) && failure?.code==='INVALID_TOOL_ARGUMENTS' &&
        /^Tool call "notify_commander":/.test(failure.message)){
      try{
        diagnostic(session(agent.session.id),run,'invalid_object');
        if(!run.corrected){
          agent.session.append('user/message',{id:uid(),role:'user',source:{kind:'monitor-tool-error'},
            content:[{type:'text',text:'notify_commander rejected [invalid_object]. Pass a single JSON object with a message string. Nothing was queued.'}]},
            {surfaceOp:'append'});
          run.corrected=true;
        }
      }catch{}
    }
    return next();
  },{prepend:true});
  const goals=new WeakSet();
  function mount(agent){
    if(goals.has(agent))return;
    const sid=agent.session.id;
    const current=attached.get(agent);
    const s=current?.preview || session(sid);
    const h=agent.session.header;
    // Native tool selection precedes pre-step. Expose the tool for an
    // eligible conversion, but grant only a verified occurrence in pre-step.
    const run=live.get(agent.session);
    const check=run?.converted || run?.planReport || (s && !run && !paused() && (one(
      'SELECT 1 FROM converted_checks WHERE sid=? AND owner=? AND task IS NOT NULL AND expires>? AND stamp=?',
      sid,s.owner,Date.now(),access(db,s).stamp) ||
      (one("SELECT 1 FROM sqlite_master WHERE name='plan_reports'") &&
       one("SELECT 1 FROM plan_reports WHERE sid=? AND owner=? AND enabled=1 AND stamp=?",sid,s.owner,access(db,s).stamp))));
    // A dispatch opt-out only covers that input. Before pre-step a frozen
    // tool list must leave room for a coalesced occurrence. The ledger
    // receipt, not a reminder string or a plan row, authorizes its use.
    const scheduled=run ? run.slots.length>0 : current?.mode==='off' &&
      one("SELECT 1 FROM plans WHERE sid=? AND host=? AND status!='deleted'",sid,role);
    const permission=s && access(db,s);
    if(s && !paused() && !retired(s) && !peerTools.has(agent)){
      peerTools.set(agent,schedulePeer(agent,()=>live.get(agent.session),r=>{
        const current=session(sid);
        if(!current||current.owner!==r.owner||paused()||retired(current))return false;
        const [task,slot,sessionID,message]=r.slots[0];
        return !!one("SELECT 1 FROM runs WHERE plan=? AND slot=? AND sid=? AND message=? AND instance=? AND state='running'",
            task,slot,sessionID,message,instance);
      },db));
    }
    const should=s && !paused() && !retired(s) && !h.isSeeded && !h.parentSession &&
      !['subagent','side','rewind'].includes(h.origin) && !(h.delegationDepth>0) &&
      (current?.mode!=='off' || scheduled) && !permission.denied &&
      (permission.allowed || current?.mode==='once' || (current?.preview && current.mode==='session') || check);
    if(mounted.has(agent)&&!should){mounted.get(agent)();mounted.delete(agent)}
    if(should&&!mounted.has(agent)) {
      const remove=notifier(agent,{
        current:()=>live.get(agent.session),
        authorize:run=>blocked(agent,run),
        enqueue:(run,data,call)=>enqueue(agent,run,data,call),
        diagnose:(run,code)=>diagnostic(s,run,code),
      });
      mounted.set(agent,remove);
    }
  }
  ctx.on('agent/created',({agent})=>{mount(agent)});
  ctx.on('agent/disposed',({agent})=>{
    peerTools.get(agent)?.();
    peerTools.delete(agent);
    independentAgents.delete(agent);
    mounted.get(agent)?.();
    mounted.delete(agent);
  });
  async function bind(agent,req,expected,preset) {
    const sid=agent.session.id;
    if(!req.automationToken) {
      if(session(sid) && !req.goal) throw Error('Missing Monitor session binding. Reconnect to the original host.');
      return;
    }
    if(!open() || paused())throw Error('DSH automation disabled');
    const original=session(sid);
    if(!manager.register())throw Error('Another scheduler owns this domain.');
    if(original && original.host!==role)await manager.takeover(original,agent);
    const proof=one('SELECT value FROM metadata WHERE key=?','route-ticket/'+req.automationToken);
    const route=proof && JSON.parse(proof.value);
    const commit=seq=>transaction(db,()=>{
      const t=one('SELECT * FROM tickets WHERE token=?',req.automationToken);
      const prev=session(sid);
      const previous=boundOwner(db,sid,prev);
      if(!t||t.request!==req.request||t.expires<Date.now()||t.resume!==(req.session||'')||t.host!==role||
          t.instance!==instance||t.profile!==database|| (t.resume && t.resume!==sid)||
          (previous && previous!==t.owner && route?.ownership!=='switch'))
        throw Error('DSH session ownership changed');
      const version=previous?Number(one('SELECT value FROM metadata WHERE key=?','owner-version/'+sid)?.value||1):0;
      if(route && (route.recipient!==t.owner || route.route_session!==sid ||
          route.bound_owner!==previous || route.bound_version!==version ||
          (route.ownership==='switch' && route.initiated_by!==t.owner) ||
          one('SELECT value FROM metadata WHERE key=?','route-ticket/'+req.automationToken)?.value!==proof.value))
        throw Error('DSH session ownership changed');
      const bound={sid,owner:t.owner};
      if(retired(bound))throw Error('Original Monitor conversation removed.');
      const p=access(db,bound);
      if(t.mode==='session' && (p.stamp!==t.version || p.denied || (t.grant_scope==='inherit'&&!p.allowed)))
        throw Error('Refresh DSH notification authorization.');
      if(t.grant_scope==='turn' && (t.mode!=='session' || !req.attempt || !write(
        'UPDATE notice_turns SET consumed=? WHERE token=? AND owner=? AND attempt=? AND request=? AND consumed IS NULL',
        Date.now(),req.automationToken,t.owner,req.attempt,req.request).changes))
        throw Error('Expired notification request. Confirm this turn again.');
      const ceiling=sandbox(agent);
      if(!ranks.includes(ceiling))throw Error('Unverified DSH access');
      if(!write("INSERT OR IGNORE INTO dispatch_requests VALUES(?,?,?,'ready',?)",req.request,sid,instance,Date.now()).changes)
        throw Error('Dispatch already registered. Check native history.');
      environment(sid,req.request,JSON.stringify(expected),preset,ceiling);
      write(`INSERT INTO sessions(sid,owner,host,preset,cwd,ceiling,generation,updated,profile)
        VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(sid) DO UPDATE SET owner=excluded.owner,preset=excluded.preset,cwd=excluded.cwd,
        ceiling=excluded.ceiling,generation=CASE WHEN sessions.host=excluded.host THEN excluded.generation ELSE sessions.generation END,updated=excluded.updated,issue=NULL`,
        sid,t.owner,role,preset,JSON.stringify(expected),ceiling,instance,Date.now(),database);
      if(route){
        preserveQueue(db,sid,prev,t.owner,p.stamp);
        write('INSERT OR REPLACE INTO metadata VALUES(?,?)','owner-version/'+sid,String(route.owner_revision));
        write('INSERT INTO metadata VALUES(?,?)','owner-event/'+sid+'/'+req.request,
          JSON.stringify({before:route.previous_owner,owner:t.owner,version:route.owner_revision,seq}));
        write('DELETE FROM metadata WHERE key=?','route-ticket/'+req.automationToken);
      }
      if(t.mode==='session' && ['session','chat','global'].includes(t.grant_scope)){
        const key={session:keyOf(bound),chat:'chat/'+t.owner,global:'global'}[t.grant_scope];
        write(`INSERT INTO settings VALUES(?,'allow',1) ON CONFLICT(scope) DO UPDATE SET
                 choice='allow',rev=rev+1 WHERE choice!='allow'`,key);
      }
      write('DELETE FROM tickets WHERE token=?',req.automationToken);
      return t;
    });
    const current={request:req.request, mode:'off'};
    const accept=seq=>{
      if(current.committed)return;
      const grant=commit(seq);
      delete current.preview;
      Object.assign(current,{committed:true,mode:grant.grant_scope==='turn'?'once':grant.mode,
        permit:hash([req.automationToken,req.attempt,req.request,sid]),stamp:grant.version});
      mount(agent);
    };
    attached.set(agent,current);
    try{
      if(route){
        // DSH freezes the tool list before its first pre-step. Project the
        // ticket's recipient for discovery only. enqueue still requires the
        // committed ledger binding, mode and the actual admitted run.
        const t=one('SELECT * FROM tickets WHERE token=?',req.automationToken);
        if(!t || t.request!==req.request || t.resume!==sid || t.owner!==route.recipient ||
           t.instance!==instance || t.expires<Date.now())throw Error('Expired route ticket');
        current.preview={sid,owner:t.owner};
        current.mode=t.mode;
        current.accept=accept;
      }else accept(agent.session.seq);
    }catch(e){attached.delete(agent);throw e}
    mount(agent);
    return ()=>{
      attached.delete(agent);
      if(route && !current.committed)transaction(db,()=>{
        write('DELETE FROM tickets WHERE token=?',req.automationToken);
        write('DELETE FROM metadata WHERE key=?','route-ticket/'+req.automationToken);
      });
      mount(agent);
    };
  }
  function blocked(a,run){
    if(live.get(a.session)!==run||!run.valid)return 'turn_ended';
    if(run.disabled)return run.disabled;
    const s=session(a.session.id);
    if(!s||s.owner!==run.owner)return 'unverified_source';
    const p=access(db,s);
    if(run.occurrence){
      const {task,slot,message,instance:issuer}=run.occurrence;
      if(issuer!==instance || !one("SELECT 1 FROM runs r JOIN plans p ON p.id=r.plan LEFT JOIN plan_targets t ON t.id=p.id "+
          "WHERE r.plan=? AND r.slot=? AND r.message=? AND r.instance=? AND r.sid=? AND r.state='running' "+
          "AND p.status IN ('active','ended') AND coalesce(t.kind,'this_session')='this_session'",task,slot,message,issuer,s.sid))
        return 'permission_revoked';
      if(run.converted && !one('SELECT 1 FROM converted_checks WHERE task=? AND sid=? AND owner=? AND stamp=? AND expires=? AND expires>?',
        task,s.sid,s.owner,p.stamp,run.converted.expires,Date.now()))return 'permission_revoked';
      if(run.planReport && !one('SELECT 1 FROM plan_reports WHERE plan=? AND sid=? AND owner=? AND enabled=1 AND revision=? AND stamp=?',
        task,s.sid,s.owner,run.planReport.revision,p.stamp))return 'permission_revoked';
    }
    if(paused()||retired(s)||run.stamp!==p.stamp||p.denied||(!p.allowed&&!run.once))return 'permission_revoked';
  }
  function enqueue(a,run,data,call){
    let committing=false;
    try{
      return transaction(db,()=>{
        const reject=blocked(a,run);
        if(reject)return reject;
        const state=storeNotice(db,a.session.id,run,data,call);
        committing=true;
        return state;
      });
    }catch{
      return committing?'outcome_unknown':'storage_unavailable';
    }
  }
  function stopScheduleTurn(req){
    const s=session(req.sid);
    const agent=ctx.get('agents').get(req.sid);
    const run=agent && live.get(agent.session);
    if(!s || s.owner!==req.owner || req.instance!==instance || !manager.primary(s) || retired(s) ||
       !run?.valid || !run.autonomous || run.owner!==s.owner || !run.slots.length ||
       attached.has(agent) || goals.has(agent) || agent.status==='idle' ||
       scheduleStopKey(instance,run.slots)!==req.key ||
       !run.slots.every(([plan,slot,sid,msg])=>sid===s.sid && one(
         "SELECT 1 FROM runs WHERE plan=? AND slot=? AND sid=? AND message=? AND instance=? AND state='running'",
         plan,slot,sid,msg,instance)))throw Error('Scheduled turn changed');
    // Do not await between identifying the active turn and issuing cancel.
    // DSH keeps messages already queued for the next turn.
    if(!run.stopping){
      run.stopping=true;
      try {
        if (run.tree) {
          run.tree.cancel();
          run.settled = run.tree.settle().catch(()=>false).finally(()=>run.tree.close());
        } else agent.cancel({kind:'user'},{keepInbox:true});
      }
      catch(e){run.stopping=false;throw e}
    }
    return req.action==='scheduleControl' ? {requested:true,settled:run.settled} : {requested:true};
  }
  const controls=scheduleControls({instance,role,session,primary:manager.primary,retired,one,many,write,edit,
    stop:stopScheduleTurn,active(sid){
      const agent=ctx.get('agents').get(sid);
      const run=agent && live.get(agent.session);
      if(!run?.valid || !run.autonomous || attached.has(agent) || goals.has(agent) ||
         agent.status==='idle' || !run.slots.length)
        return agent && agent.status!=='idle' ? {blocked:true,plans:[]} : null;
      return {key:scheduleStopKey(instance,run.slots),plans:[...new Set(run.slots.map(row=>row[0]))].sort()};
    }});
  // A restored inbox may contain a schedule receipt parked by a previous
  // interruption. Never wake mixed input or synthesize a replacement prompt.
  async function reconcileInbox(agent) {
    const sid=agent.session.id, s=session(sid);
    if(!s || !manager.primary(s) || retired(s) || agent.status!=='idle' ||
        attached.has(agent) || goals.has(agent) || controls.changing.has(sid))return;
    const queue=agent.inbox.nextTurn.slice();
    if(!queue.length || queue.some(m=>!m.id || m.source?.kind!=='schedule'))return;
    const obsolete=[], valid=[];
    for(const message of queue){
      let entries;
      try { entries=envelope(message); } catch {return}
      const states=entries.map(([plan,slot])=>{
        const p=owned(sid,plan);
        if(!p || !Number.isFinite(slot) || slot>Date.now())return 'unknown';
        const receipt=one('SELECT state FROM runs WHERE plan=? AND slot=? AND sid=? AND message=?',
          plan,slot,sid,message.id);
        if(receipt && ['completed','aborted','failed'].includes(receipt.state))return 'old';
        if(receipt)return 'unknown';
        // Desktop does not use the SDK delivery journal. Its owned plan carries
        // the native lastDelivery. Only discard this exact paused occurrence.
        if(role==='desktop' && p.status==='paused'){
          let last;
          try { last=JSON.parse(p.last); } catch { return 'unknown'; }
          if(last?.messageId===message.id && last.targetSessionId===sid &&
             Date.parse(last.scheduledAt)===slot)return 'old';
        }
        const proof=one('SELECT 1 FROM deliveries WHERE plan=? AND slot=? AND sid=? AND message=?',
          plan,slot,sid,message.id);
        if(!proof)return 'unknown';
        if(p.status==='paused')return 'old';
        return ['active','ended'].includes(p.status)?'due':'unknown';
      });
      if(states.length && states.every(x=>x==='old'))obsolete.push(message.id);
      else if(states.length && states.every(x=>x==='due'))valid.push(message.id);
      else return;
    }
    if(agent.status!=='idle' || !manager.primary(s) || ctx.get('agents').get(sid)!==agent)return;
    for(const id of obsolete)agent.inbox.remove(id);
    if(valid.length && !agent.inbox.nextStep?.length && agent.inbox.nextTurn.length===valid.length &&
       agent.inbox.nextTurn.every(m=>valid.includes(m.id)))agent.wake?.();
  }
  // Keep exact stop evidence separate from the mutable session and the prompt
  // ledger. No command text or bridge key is retained.
  const outcomes={
    known(request){
      if (!open()) return false;
      return !!one('SELECT 1 FROM dispatch_requests WHERE request=?',request) ||
        !!(one("SELECT 1 FROM sqlite_master WHERE name='dispatch_outcomes'") &&
           one('SELECT 1 FROM dispatch_outcomes WHERE request=?',request));
    },
    release(req){
      if(!req.automationToken || !open()) return;
      transaction(db,()=>{
        if(write('DELETE FROM tickets WHERE token=? AND request=? AND owner=? AND host=? AND instance=?',
          req.automationToken,req.request,req.owner,role,instance).changes)
          write('DELETE FROM metadata WHERE key=?','route-ticket/'+req.automationToken);
      });
    },
    save(req,row){
      if (!open() || !['aborted','completed','withdrawn','failed'].includes(row.state) || row.pending) return;
      write(`CREATE TABLE IF NOT EXISTS dispatch_outcomes(request TEXT PRIMARY KEY, instance TEXT, owner TEXT,
        dispatch TEXT, attempt TEXT, sid TEXT, state TEXT, updated INTEGER)`);
      write('INSERT OR IGNORE INTO dispatch_outcomes VALUES(?,?,?,?,?,?,?,?)',
        req.request,instance,req.owner,req.dispatch,req.attempt,row.sid||'',row.state,Date.now());
    }
  };
  const api={outcomes,stopScheduleTurn,scheduleControl:controls.apply,reconcileInbox,isolateGoal(agent){
    if(goals.has(agent) || attached.has(agent) || live.has(agent.session))throw Error('Session busy');
    mounted.get(agent)?.();
    mounted.delete(agent);
    goals.add(agent);
    return ()=>{goals.delete(agent);if(!closed)mount(agent)};
  },attach:bind,edit,sync,review,instance,peer,execute:manager.execute};
  services.set(ctx,api);
  ctx.on('tools/execute',async(exec,next)=>{
    if(!exec.name?.startsWith('schedule_'))return next();
    const a=exec.agent,sid=a?.session?.id;
    if(!sid)return decline('Unknown schedule caller');
    const s=session(sid);
    if(!s){
      const h=a.session.header;
      if(role==='sdk'||h.origin==='subagent'||h.delegationDepth>0)
        return decline('Only bound main sessions can schedule');
      // Native list results may include tasks in which a reserved session
      // participated. Participant IDs do not convey Monitor ownership.
      if(db && exec.arguments?.id && one('SELECT 1 FROM plans WHERE id=?',exec.arguments.id))
        return decline('Schedule not found in this session');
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
      if(db && exec.name==='schedule_list' && one('SELECT 1 FROM plans LIMIT 1')){
        const result=await next();
        const rows=result?.value?.items;
        if(!Array.isArray(rows))return result;
        const items=rows.filter(t=>!one('SELECT 1 FROM plans WHERE id=?',t.id));
        return answer({...result.value,items,shown:items.length,total:items.length});
      }
      return next();
    }
    const run=live.get(a.session),args=exec.arguments;
    if(paused()||!run?.valid||!names.includes(exec.name))return decline('This session cannot use this scheduler.');
    try{
      if(!exec.callId && ['schedule_create','schedule_edit'].includes(exec.name))return decline('Missing native call ID.');
      return await manager.execute({sid,owner:s.owner,name:exec.name,args:args||{},key:hash([sid,run.msg,exec.callId])},next);
    }catch(e){
      const why=/^[a-z_]{2,40}$/.test(e?.code||'')?e.code:'outcome_unknown';
      return decline(why+': Schedule operation not confirmed. Check schedule_list and the original host before retrying.');
    }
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
    const expected=new Map();
    for(const m of messages){
      try{expected.set(m.id,envelope(m))}catch{expected.set(m.id,[])}
    }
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
        return entries.length>0 && receipts.length===entries.length && entries.every(([plan,slot])=>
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
      // Keep valid whole envelopes even when a different message has no
      // durable receipt. Never pass part of an unverified batch to the model.
      const isolated=retry===79 && !pending && complete.length;
      if(split || isolated || (complete.length && complete.length+stale.length===ids.length)){
        if(split)run.coalesced={original,pending:pending.id};
        if(pending && complete.includes(pending.id) && stale.includes(messages[0].id))
          run.replacement=pending;
        run.ignore=new Set(isolated?ids.filter(id=>!complete.includes(id)):stale);
        return transaction(db,()=>{
          if(!manager.primary(s))throw Error('scheduled access changed');
          const held=plan=>controls.changing.get(s.sid)?.ids.has(plan) ||
            one("SELECT 1 FROM plans WHERE id=? AND sid=? AND status='paused'",plan,s.sid);
          const seen=new Set();
          const accepted=[];
          for(const id of split?[original]:complete){
            const rows=split?found:found.filter(x=>x[3]===id);
            if(rows.some(([plan,slot])=>held(plan) || seen.has(hash([plan,slot])) ||
               one('SELECT 1 FROM runs WHERE plan=? AND slot=?',plan,slot))){
              run.ignore.add(id);
              continue;
            }
            for(const row of rows){
              seen.add(hash(row.slice(0,2)));
              write("INSERT INTO runs VALUES(?,?,?,?,'running',?,NULL,?)",...row,Date.now(),instance);
              accepted.push(row);
            }
          }
          if(!accepted.length)throw Error('duplicate or uncertain occurrence');
          // Preserve each delivery receipt in runs. In a split recovery the
          // model consumes the intact original, including the reissued subset.
          if(split)write('INSERT INTO run_inputs VALUES(?,?,?)',s.sid,pending.id,original);
          run.msg=split?original:complete.filter(id=>!run.ignore.has(id)).join(',');
          return accepted;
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
    if(!run.stopping)run.tree?.close();
    live.delete(session);
    for(const [id,slot] of run.slots)
      write("UPDATE runs SET state=?,ended=? WHERE plan=? AND slot=? AND instance=? AND state='running'",
        reason,Date.now(),id,slot,instance);
  };
  ctx.on('session/event',(s,e)=>{
    if(e.type==='user/message' && e.data.source?.kind==='user' && live.has(s))
      live.get(s).autonomous=false;
    if(e.type==='user/message' && e.data.source?.rpcId && open()){
      const pending=attached.get(ctx.get('agents')?.get?.(s.id));
      if(pending?.accept && pending.request===e.data.source.rpcId)pending.accept(e.seq);
      write("UPDATE dispatch_requests SET state='accepted',updated=? WHERE sid=? AND request=?",Date.now(),s.id,e.data.source.rpcId);
    }
    if(e.type==='turn/end'){
      const reason=e.data.reason?.kind;
      finish(s,reason==='completed'?'completed':['aborted','canceled','cancelled'].includes(reason)?'aborted':'failed');
    }
  });
  async function independent(sid){
    if(!open()||paused()||!schedule.getDomain)return false;
    const tasks=(await schedule.getDomain()).table('tasks');
    for(const p of many("SELECT t.* FROM plan_targets t JOIN plans p ON p.id=t.id WHERE p.host=? AND t.kind<>'this_session' AND p.status!='deleted'",role)){
      const t=tasks.get(p.id);
      if(t && (t.target?.sessionId===sid || t.pendingDelivery?.targetSessionId===sid ||
          t.lastDelivery?.targetSessionId===sid))return t;
    }
    return false;
  }
  async function verifyEnvironment(a,s){
    if(existsSync(join(home,'moving',s.sid+'.json')))throw Error('scheduled access changed');
    const dir=ctx.get('workingDirectory').get(a.session),saved=await binding(s.sid);
    const prior=JSON.parse(s.cwd);
    await validate(saved||prior,dir);
    const actual=sandbox(a);
    const preset=ctx.get('agentPresets').presetForSession(a.session);
    if(!ranks.includes(actual) || !preset ||
       (!saved && (ranks.indexOf(actual)>ranks.indexOf(s.ceiling)||preset!==s.preset)))
      throw Error('scheduled access changed');
    const cwd=JSON.stringify(await identity(dir));
    if(cwd!==s.cwd || actual!==s.ceiling || preset!==s.preset)transaction(db,()=>{
      environment(s.sid,'native/'+a.session.seq,cwd,preset,actual);
      write('UPDATE sessions SET cwd=?,preset=?,ceiling=?,updated=? WHERE sid=?',cwd,preset,actual,Date.now(),s.sid);
    });
  }
  admitWith('agent/pre-step',async(step,next)=>{
    const a=step.agent, sid=a.session.id;
    if(goals.has(a)){
      if(step.messages?.some(m=>m.source?.kind==='schedule' && m.id))return {kind:'reject'};
      return next();
    }
    const pending=attached.get(a);
    if(pending?.accept && !pending.committed){
      if(!step.messages?.some(m=>m.source?.kind==='user' && m.source.rpcId===pending.request))
        return {kind:'reject'};
      try{pending.accept(a.session.seq)}catch{return {kind:'reject'}}
    }
    const s=session(sid);
    if(!s||a.session.header.origin==='subagent'){
      if(role==='sdk' && step.messages?.some(m=>m.source?.kind==='schedule') && !await independent(sid))return {kind:'reject'};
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
    if(paused()){
      if(ids.length){issue(sid,'different host or paused');return {kind:'reject'}}
      return next();
    }
    const user=incoming.filter(m=>m.source?.kind==='user');
    const own=current && user.some(m=>m.source.rpcId===current.request);
    const run={slots:[],valid:true,msg:ids.join(',')||user[0]?.id||uid(),owner:s.owner,once:''};
    try{
      if(ids.length){
        await verifyEnvironment(a,s);
        try{
          if(!manager.primary(s))throw Error('different host or paused');
          run.slots=await admit(s,reminders,run,a);
        }catch(e){
          if(!user.length || (current&&!own))throw e;
          delete run.coalesced;
          delete run.replacement;
          run.ignore=new Set(ids);
          run.msg=user[0].id;
          issue(sid,'unmatched schedule delivery');
        }
      }
      const p=access(db,s);
      run.stamp=p.stamp;
      const tools=a.ctx.get('tools');
      const list=tools.selectBaseRoot?.(a)?.bindings?.(a)||[];
      const visible=names.every(n=>tools.get(n,a)||list.some(t=>t.name===n));
      const form=visible?(tools.get('run_code',a)?'program':'native'):'unavailable';
      if(live.has(a.session))finish(a.session,'uncertain');
      run.autonomous=run.slots.length>0 && !user.length;
      if(run.autonomous)run.tree=trackTree(ctx,a);
      live.set(a.session,run);
      run.disabled=own && current.mode==='off' && !run.slots.length ? 'turn_disabled' :
        (current && user.length && !own) || (!own && user.some(m=>m.source.rpcId &&
          one('SELECT 1 FROM dispatch_requests WHERE request=?',m.source.rpcId))) || (!user.length&&!run.slots.length) ? 'unverified_source' : '';
      if(own && current.mode==='once' && current.permit && current.stamp===p.stamp){
        run.once=current.permit;
        current.permit='';
      }
      if(!run.once && !run.disabled && run.slots.length===1 && !p.denied && !p.allowed){
        const check=one('SELECT * FROM converted_checks WHERE sid=? AND owner=? AND task=? AND stamp=? AND expires>?',
          sid,s.owner,run.slots[0][0],p.stamp,Date.now());
        const [task,slot,,message]=run.slots[0];
        const eligible=one(`SELECT 1 FROM plans p LEFT JOIN plan_targets t ON t.id=p.id
          WHERE p.id=? AND p.sid=? AND p.status IN ('active','ended') AND coalesce(t.kind,'this_session')='this_session'`,task,sid);
        const grant=eligible && !check && one("SELECT 1 FROM sqlite_master WHERE name='plan_reports'") &&
          one(`SELECT * FROM plan_reports WHERE plan=? AND sid=? AND owner=? AND enabled=1 AND stamp=?
            AND NOT EXISTS(SELECT 1 FROM converted_checks WHERE task=?)`,task,sid,s.owner,p.stamp,task);
        if(eligible && (check || grant)){
          run.once=check?'converted/'+task:'schedule/'+hash([task,slot,message,sid,s.owner,instance,grant.revision]);
          run.converted=check;
          run.planReport=grant;
          run.occurrence={task,slot,message,instance};
        }
      }
      mount(a);
      write('UPDATE sessions SET tools=?,issue=?,updated=? WHERE sid=?',
        form,visible?null:'schedule tools unavailable',Date.now(),sid);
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
  });
  if(role==='desktop'){
    admitWith('schedule/resolve-agent',async(sid,next)=>{
      const s=session(sid);
      if(!s)return next();
      if(!manager.primary(s))throw Error('Inactive desktop target');
      const agent=await next();
      await verifyEnvironment(agent,s);
      if(!manager.primary(s))throw Error('Scheduler changed');
      return agent;
    });
  }
  if(role==='sdk'){
    ctx.on('schedule/resolve-agent',async sid=>{
      const s=session(sid);
      if(!s){
        const task=await independent(sid);
        if(!task)throw Error('Unbound SDK target');
        if(!ctx.get('agents').get(sid) && !(await ctx.get('sessionPersistence').stat(sid))){
          if(!['new_once','new'].includes(task.target.kind))throw Error('Missing independent target');
          await ctx.get('sessionController').create({sessionId:sid,...task.target.create});
        }
        const agent=await activate(ctx,{session:sid});
        independentAgents.add(agent);
        return agent;
      }
      if(!manager.primary(s))throw Error('Inactive SDK target');
      // Retry only before native enqueue. Never use schedule.run (it leaves the
      // pending occurrence intact), take a foreign lease or replay a model call.
      for(let attempt=0;!closed;attempt++){
        try{
          const agent=await activate(ctx,{session:sid});
          await verifyEnvironment(agent,s);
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
      if(db && !paused() && Date.now()>driveAfter){
        // A failed activation is skipped until another native time input.
        // Request an ordinary due scan, never a manual run or a copy.
        const due=many("SELECT id,due,sid FROM plans WHERE host=? AND status='active'",role)
          .filter(p=>Date.parse(p.due)+2000<Date.now());
        if(due.length){
          driveAfter=Date.now()+30000;
          if(typeof schedule.runtime?.requestDrive==='function')schedule.runtime.requestDrive();
          else for(const p of due)issue(p.sid,'verify overdue task and restart original scheduler');
        }
      }
      for(const a of independentAgents){
        if(a.status!=='idle'){idleSince.delete(a);continue}
        if(!idleSince.has(a))idleSince.set(a,Date.now());
        if(Date.now()-idleSince.get(a)>6000)await releaseIdleSdk(a);
      }
      if(db)for(const s of many('SELECT sid FROM sessions')){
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
    for(const release of peerTools.values())release();
    manager.dispose();
    closed=true;
    services.delete(ctx);
    db?.close();
  });
  return api;
}

function projectRoute(one,sender,target){
  const path=one("SELECT value FROM metadata WHERE key='app-index'")?.value;
  if(!path||!existsSync(path))return;
  const {DatabaseSync}=createRequire(import.meta.url)('node:sqlite');
  const index=new DatabaseSync(path,{readOnly:true,allowExtension:false});
  try{
    index.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=300');
    const fields=index.prepare('PRAGMA table_info(conversation_summaries)').all().map(x=>x.name);
    const rows=index.prepare('SELECT lower(project_id) AS project FROM conversation_summaries WHERE conversation_id IN (?,?)'+
      (fields.includes('killed')?' AND coalesce(killed,0)=0':'')+
      (fields.includes('parent_conversation_id')?" AND coalesce(parent_conversation_id,'')=''":'')).all(sender,target);
    const project=rows[0]?.project;
    if(!project||rows.length!==2||rows[1].project!==project)return;
    const p=one('SELECT * FROM message_policy WHERE scope=?','project/'+project);
    const inbox=one('SELECT * FROM message_policy WHERE scope=?','inbox/'+target);
    const flags=['global','chat/'+target,'session/'].map(k=>one('SELECT * FROM settings WHERE scope=?',k));
    if(!p?.enabled || inbox?.enabled===0 || flags.some(f=>f?.choice==='deny') ||
        one("SELECT 1 FROM metadata WHERE key=?",'retired/'+target))return;
    return {target,project,version:[p.revision,inbox?.revision||0,...flags.map(f=>f?.rev||0)].join('.')};
  }finally{index.close()}
}

export function storeNotice(db,sid,run,data,call){
  const one=(sql,...values)=>db.prepare(sql).get(...values);
  const write=(sql,...values)=>db.prepare(sql).run(...values);
  const source=hash([sid,run.owner,run.msg,call]);
  const old=one('SELECT outcome FROM notices WHERE source=?',source);
  if(old)return old.outcome;
  let route;
  if(data.target && data.target!==run.owner){
    route=projectRoute(one,run.owner,data.target);
    if(!route)return 'invalid_target';
  }
  const delivery=data.delivery??'wake', permit=run.once||'';
  const revision=one('SELECT value FROM metadata WHERE key=?','owner-version/'+sid)?.value;
  const fault=hash([data.dedupe_key?'key':'text',data.dedupe_key||data.message,
    ...(Number(revision)>1?[revision]:[]),...(route?[route]:[])]);
  const previous=one(`SELECT id FROM notices WHERE sid=? AND owner=? AND stamp=? AND permit=?
      AND fault=? AND delivery=? AND created>? AND state IN ('queued','delivered','sending','recorded','addressed','routing')
      AND resolved=0 ORDER BY created DESC LIMIT 1`,sid,run.owner,run.stamp,permit,fault,delivery,
      Date.now()-(data.dedupe_key?1800000:60000));
  const state=previous?'merged':delivery==='record'?'recorded':'queued', id=uid();
  const stored=route && state==='queued'?'addressed':state;
  const chunks=data.message.match(/[\s\S]{1,4000}/gu);
  const length=4000*(chunks.length-1)+Array.from(chunks.at(-1)).length;
  write(`INSERT INTO notices(id,sid,owner,stamp,source,delivery,body,fault,state,created,permit,length,outcome,digest)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)`,id,sid,run.owner,run.stamp,source,delivery,chunks[0],fault,
         stored,Date.now(),permit,length,state,hash(data.message));
  if(route)write("INSERT INTO message_routes VALUES(?,'dsh',?,?,?,?,NULL)",id,run.owner,route.target,route.project,route.version);
  if(run.occurrence){
    const {task,slot,message,instance}=run.occurrence;
    // A converted schedule can fire before the first sidecar tick after upgrade.
    db.exec('CREATE TABLE IF NOT EXISTS notice_runs(id TEXT PRIMARY KEY, plan TEXT, slot INTEGER, message TEXT, '+
      'instance TEXT, revision INTEGER, expires INTEGER)');
    write('INSERT INTO notice_runs VALUES(?,?,?,?,?,?,?)',id,task,slot,message,instance,
         run.planReport?.revision||0,run.converted?.expires||0);
  }
  if(chunks.length>1)chunks.forEach((chunk,index)=>write('INSERT INTO notice_payloads VALUES(?,?,?)',id,index,chunk));
  if(previous){
    write('INSERT INTO notice_merges VALUES(?,?)',id,previous.id);
    write('UPDATE notices SET repeats=repeats+1 WHERE id=?',previous.id);
  }
  write('UPDATE notice_failures SET recovered=? WHERE sid=? AND turn=? AND recovered IS NULL',
    Date.now(),sid,hash(run.msg));
  return state;
}
