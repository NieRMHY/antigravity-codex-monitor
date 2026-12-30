/** Use the native /goal domain and round driver with the same CLI profile and
 * question, steer, permission and file-change bridges as ordinary dispatches. */
import { listenApprovals, approvalPolicy, withdrawApprovals } from './dsh-approval.mjs';
import { notifier } from './dsh-alerts.mjs';
import { access, transaction, storeNotice, isolateGoal, preserveQueue, boundOwner } from './dsh-automation.mjs';
import { createRequire } from 'node:module';
import { randomUUID } from 'node:crypto';
import { readFile, realpath, unlink } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

function emit(type, data) {
  process.stdout.write(JSON.stringify({ type, ...data }) + '\n');
}
function textOf(content) {
  return (content || [])
    .filter((b) => b.type === 'text')
    .map((b) => b.text)
    .join('\n');
}

async function run(ctx) {
  await ctx.get('loader')?.await();
  const goals = ctx.get('goals');
  const startup = ctx.headlessStartup;
  if (!goals?.create || !goals?.get || !ctx.get('permissionPresets') || !ctx.get('approval'))
    throw Error('DSH /goal is unavailable. Update DeepSeek Harness and check the headless profile.');
  const cfg = JSON.parse(process.env.AGCM_GOAL);
  delete process.env.AGCM_GOAL;
  const input = [];
  for await (const chunk of process.stdin) input.push(chunk);
  const objective = Buffer.concat(input)
    .toString('utf8')
    .trim()
    .replace(/^\/goal\s+/, '');
  const cwd = await realpath(process.cwd());
  const sessionId = startup.sessionId || 'session-' + randomUUID();
  const agentOptions = ctx.agentDefaultModel.currentSelection();
  if (ctx.agents.get(sessionId)) throw Error('DSH goal session is busy');
  if (startup.sessionId) {
    const obs = await ctx.get('sessionQuery').observeSession(sessionId);
    try {
      if (!obs.header.cwd || (await realpath(obs.header.cwd)) !== cwd || obs.header.origin === 'subagent')
        throw Error('Wrong DSH goal directory or session');
    } finally {
      obs[Symbol.dispose]?.();
    }
  }
  const { agent } = startup.sessionId
    ? await ctx.agents.resume({
        resumeSessionId: sessionId,
        agentOptions,
        setup: (_scope, a) => a.model.select(agentOptions),
      })
    : await ctx.agents.create({ sessionId, meta: { cwd }, agentOptions });
  const session = agent.session;
  if (session.id !== sessionId || (await realpath(session.header.cwd)) !== cwd)
    throw Error('Wrong DSH session');
  await agent.whenIdle();
  const readonly = startup.permissionMode === 'read-only';
  const prior = ctx.get('sandboxPolicy');
  const keep = startup.sessionId && (prior.overrideOf(session) ?? prior.defaultMode) !== 'read-only' &&
    ctx.get('approval').overrideOf(session) === 'never';
  ctx.get('permissionPresets').set(session, startup.permissionMode);
  if (readonly || keep || startup.approvalPolicy === 'never') {
    if (approvalPolicy(ctx,agent) !== 'never') session.append('approval/policy', { policy: 'never' });
  }
  emit('session', { sessionId, cwd, permission:startup.permissionMode, approvalPolicy:approvalPolicy(ctx,agent) });
  const stop = listenApprovals(ctx, agent, {dir:cfg.dir, attempt:cfg.attempt, cwd, readonly,
    current:() => ctx.agents.get(sessionId) === agent});
  try {
    return await driveGoal(ctx, agent, cfg, objective, emit);
  } finally {
    await stop();
  }
}

// Only a native goal/change event may consume this launch ticket.
function goalRecipient(proof,session,goal) {
  if(!proof)return;
  const { DatabaseSync }=createRequire(import.meta.url)('node:sqlite');
  const db=new DatabaseSync(proof.file,{allowExtension:false});
  const get=(sql,...values)=>db.prepare(sql).get(...values);
  const write=(sql,...values)=>db.prepare(sql).run(...values);
  const sid=session.id, token=proof.token;
  try{
    db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=3500; BEGIN IMMEDIATE');
    const route=JSON.parse(get('SELECT value FROM metadata WHERE key=?','route-ticket/'+token)?.value||'null');
    const t=get("SELECT * FROM tickets WHERE token=? AND host='goal' AND instance=? AND request=? AND (resume=? OR resume='')",
      token,proof.attempt,proof.request,sid);
    const before=get('SELECT * FROM sessions WHERE sid=?',sid);
    const previous=boundOwner(db,sid,before);
    const version=previous?Number(get('SELECT value FROM metadata WHERE key=?','owner-version/'+sid)?.value||1):0;
    if(!t || !route || (before && before.profile!==t.profile) || t.expires<Date.now() ||
       t.profile!==get("SELECT value FROM metadata WHERE key='instance'")?.value ||
       route.bound_owner!==previous || version!==route.bound_version || route.recipient!==t.owner ||
       get("SELECT 1 FROM metadata WHERE key IN ('rollback',?)",'retired/'+t.owner))
      throw Error('Expired goal ownership request. Refresh the session.');
    const owner=t.owner;
    let p=access(db,{sid,owner});
    if(t.mode==='session' && (p.denied || p.stamp!==t.version || (t.grant_scope==='inherit'&&!p.allowed)))
      throw Error('Goal notification policy changed.');
    if(goal){
      if(t.grant_scope==='turn' && !write('UPDATE notice_turns SET consumed=? WHERE token=? AND owner=? AND attempt=? AND request=? AND consumed IS NULL',
          Date.now(),token,owner,proof.attempt,t.request).changes)throw Error('Expired Goal grant.');
      if(t.mode==='session' && ['global','chat','session'].includes(t.grant_scope)){
        const key={global:'global',chat:'chat/'+owner,session:'session/'+sid}[t.grant_scope];
        write("INSERT INTO settings VALUES(?,'allow',1) ON CONFLICT(scope) DO UPDATE SET choice='allow',rev=rev+1 WHERE choice!='allow'",key);
        p=access(db,{sid,owner});
      }
      preserveQueue(db,sid,before,owner,p.stamp);
      write('INSERT OR REPLACE INTO goal_bindings VALUES(?,?,?,?,?)',sid,owner,t.request,proof.attempt,goal);
      if(before && t.owner!==before.owner){
        write('UPDATE sessions SET owner=?,updated=? WHERE sid=?',t.owner,Date.now(),sid);
      }
      write('INSERT OR REPLACE INTO metadata VALUES(?,?)','owner-version/'+sid,String(route.owner_revision));
      write('INSERT INTO metadata VALUES(?,?)','owner-event/'+sid+'/'+t.request,
        JSON.stringify({before:previous,owner:t.owner,version:route.owner_revision,seq:session.seq,goal:true}));
      write('DELETE FROM tickets WHERE token=?',token);
      write('DELETE FROM metadata WHERE key=?','route-ticket/'+token);
    }
    db.exec('COMMIT');
    return {owner,stamp:p.stamp,once:t.grant_scope==='turn'?'goal/'+t.request:''};
  }finally{db.close()}
}

// Mirror dsh_notices._still_allowed. Compare with the original execution,
// never with the previous round: a revoke followed by allow must stay revoked.
function goalAllowed(run, policy) {
  if (policy.denied || (!policy.allowed && !run.once)) return false;
  const old = run.stamp.split('.');
  const now = policy.stamp.split('.');
  let covered = !!run.once;
  for (const [i, choice] of policy.choices.entries()) {
    if (old[i] === now[i]) {
      if (choice === 'allow') covered = true;
    } else if (choice !== 'allow' || Number(now[i]) !== Number(old[i]) + 1) return false;
  }
  return covered;
}

export async function driveGoal(ctx, agent, cfg, objective, emit) {
  const session = agent.session,
    sessionId = session.id,
    goals = ctx.get('goals');
  const stops = [];
  try {
    stops.push(isolateGoal(ctx,agent));
    goalRecipient(cfg.ownerTicket,session,false);
    let accepted=false, authority, run;
    if(cfg.ownerTicket?.enabled){
      if(session.header.parentSession || session.header.origin==='subagent' || session.header.delegationDepth>0)
        throw Error('Only a root Goal may notify.');
      const proof=cfg.ownerTicket;
      const {DatabaseSync}=createRequire(import.meta.url)('node:sqlite');
      const db=new DatabaseSync(proof.file,{allowExtension:false});
      stops.push(()=>db.close());
      db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=3500');
      const authorize=r=>{
        if(!accepted || !r?.valid || run!==r || finalPhase || goals.get(agent)?.id!==currentId ||
           goals.get(agent)?.phase!=='active')return 'turn_ended';
        const p=access(db,{sid:sessionId,owner:r.owner});
        if(!goalAllowed(r,p) ||
          !db.prepare("SELECT 1 FROM goal_bindings g WHERE g.sid=? AND g.owner=? AND g.goal=? AND g.request=? AND g.attempt=? "+
            "AND NOT EXISTS(SELECT 1 FROM metadata WHERE key IN ('rollback',?)) "+
            "AND NOT EXISTS(SELECT 1 FROM sessions s WHERE s.sid=g.sid AND s.owner<>g.owner)")
            .get(sessionId,r.owner,currentId,proof.request,proof.attempt,'retired/'+r.owner))return 'permission_revoked';
      };
      stops.unshift(notifier(agent,{current:()=>run, authorize, diagnose:()=>{},
        enqueue:(r,data,call)=>transaction(db,()=>authorize(r)||storeNotice(db,sessionId,r,data,call))}));
    }
    let lastText = '',
      lastReason = '',
      currentId = '',
      rounds = 0,
      limit = cfg.rounds,
      failure,
      finalPhase;
    const report = (view, phase = view?.phase) => {
      if (finalPhase || !phase || (view && currentId && view.id !== currentId)) return;
      currentId ||= view?.id || '';
      rounds = Math.max(rounds, view?.roundsStarted || 0);
      limit = view?.maxGoalRounds || limit;
      if (phase !== 'active') finalPhase = phase;
      emit('monitor_goal', {
        sessionId,
        id: currentId,
        phase,
        rounds,
        limit,
        reason: view?.blockedReason?.message || '',
      });
    };
    stops.push(
      ctx.on('agent/error', ({ agent: a, error }) => {
        if (a === agent) failure = String(error);
      }),
    );
    const inspections = new Set();
    stops.push(
      ctx.on('session/event', (owner, { type, data }) => {
        if (owner !== session) return;
        if (type === 'goal/change') {
          // An edit to increase an exhausted limit is still in the blocked phase.
          // Only the subsequent resume starts the new dispatch.
          if (cfg.resume_goal && !currentId && data.operation === 'edit') return;
          if(!accepted && data.operation!=='clear'){
            if(!data.goal?.id || (cfg.resume_goal && data.goal.id!==cfg.resume_goal))throw Error('Wrong native Goal');
            authority=goalRecipient(cfg.ownerTicket,session,data.goal.id);
            accepted=true;
          }
          if (data.operation === 'clear') report(undefined, 'cleared');
          else report({ ...data.goal, roundsStarted: data.roundsStarted });
        } else if (
          type === 'user/message' &&
          data.source?.kind === 'goal' &&
          data.source.goalId === currentId
        ) {
          if(authority && accepted && !finalPhase){
            if(run)run.valid=false;
            run={...authority,valid:true,msg:[cfg.ownerTicket.attempt,currentId,data.source.round,data.id]};
          }
          rounds = data.source.round;
          report(goals.get(agent));
        } else if (type === 'user/message' && ['user','goal','schedule','agent-message'].includes(data.source?.kind)) {
          if(run)run.valid=false;
        } else if (type === 'assistant/message') {
          const message = textOf(data.message.content);
          if (message) {
            lastText = message;
            emit('text', { text: message });
          }
        } else if (type === 'tool/call') {
          let input = data.arguments;
          if (typeof input === 'string')
            try {
              input = JSON.parse(input);
            } catch {
              input = {};
            }
          if(data.name==='read_session'||(data.name==='run_code' && /read_session/.test(input?.code||''))){
            inspections.add(data.callId);
            input={redacted:true};
          }
          if(data.name==='notify_dispatch'||(data.name==='run_code' && /notify_dispatch/.test(input?.code||'')))
            input={redacted:true};
          emit('tool_call', { callId: data.callId, tool: data.name, input:data.name==='notify_commander'?{}:input });
        } else if (type === 'tool/result') {
          const m = data.message;
          emit('tool_result', {
            callId: m.toolCallId,
            status: m.isError ? 'error' : 'completed',
            result: inspections.delete(m.toolCallId) ? '[session query]' : textOf(m.content).slice(0, 32768),
          });
        } else if (type === 'turn/end') {
          if(run)run.valid=false;
          lastReason = data.reason.kind;
          if (lastReason === 'completed') failure = undefined;
          emit('status', { phase: 'turn_end', reason: data.reason });
        }
      }),
    );
    if (cfg.resume_goal) {
      let view = goals.get(agent);
      if (!view || view.id !== cfg.resume_goal || !['active', 'paused', 'blocked'].includes(view.phase))
        throw Error('The paused goal has changed. Refresh before resuming.');
      if (view.roundsStarted >= view.maxGoalRounds) {
        view = goals.edit(agent, view, { maxGoalRounds: view.roundsStarted + cfg.rounds });
      }
      goals.resume(agent, view);
    } else {
      goals.create(agent, { objective, maxGoalRounds: cfg.rounds });
    }
    let lastActivity = Date.now(),
      lastSeq = session.seq;
    const control = join(cfg.dir, 'goal-control.json');
    while (!finalPhase) {
      const current = goals.get(agent);
      if (!current || current.id !== currentId) throw Error('Goal was replaced or lost');
      if (current.phase !== 'active') {
        report(current);
        break;
      }
      if (current.activation === 'disarmed')
        throw Error(failure || 'Goal stopped before reaching a terminal state');
      try {
        const msg = JSON.parse(await readFile(control, 'utf8'));
        await unlink(control);
        if (msg.id === currentId && (msg.action === 'pause' || msg.action === 'clear')) {
          withdrawApprovals(agent);
          goals[msg.action](agent, goals.get(agent));
        }
      } catch (e) {
        if (e.code !== 'ENOENT') throw e;
      }
      if (session.seq !== lastSeq || agent.status !== 'idle') {
        lastSeq = session.seq;
        lastActivity = Date.now();
      }
      if (!rounds && Date.now() - lastActivity > 15000) throw Error('DSH goal round driver is unavailable');
      await delay(180);
    }
    await agent.whenIdle();
    await ctx.get('subagents')?.waitForTreeWork(agent);
    await agent.whenIdle();
    const success = finalPhase === 'complete' && lastReason === 'completed' && !failure;
    const kind = success ? 'completed' : ['paused', 'cleared'].includes(finalPhase) ? 'aborted' : 'error';
    emit('final', { sessionId, text: lastText, reason: { kind } });
    if (kind === 'error')
      throw Error(failure || goals.get(agent)?.blockedReason?.message || 'Goal ended with an error');
  } finally {
    stops.forEach((stop) => stop());
    await ctx.get('sessions').flush(session);
  }
}

export function apply(ctx) {
  const exit = ctx.get('appExit');
  void run(ctx).then(
    () => exit(0),
    (e) => {
      emit('error', { message: String(e) });
      exit(1);
    },
  );
}
