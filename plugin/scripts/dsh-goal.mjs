/** Use the native /goal domain and round driver with the same CLI profile and
 * question, steer, permission and file-change bridges as ordinary dispatches. */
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
  ctx.get('permissionPresets').set(session, startup.permissionMode);
  if (startup.approvalPolicy !== 'never') throw Error('Invalid approval policy');
  if (ctx.get('approval').overrideOf(session) !== 'never')
    session.append('approval/policy', { policy: 'never' });
  emit('session', { sessionId, cwd });
  return driveGoal(ctx, agent, cfg, objective, emit);
}

export async function driveGoal(ctx, agent, cfg, objective, emit) {
  const session = agent.session,
    sessionId = session.id,
    goals = ctx.get('goals');
  const stops = [];
  try {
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
    stops.push(
      ctx.on('session/event', (owner, { type, data }) => {
        if (owner !== session) return;
        if (type === 'goal/change') {
          // An edit to increase an exhausted limit is still in the blocked phase.
          // Only the subsequent resume starts the new dispatch.
          if (cfg.resume_goal && !currentId && data.operation === 'edit') return;
          if (data.operation === 'clear') report(undefined, 'cleared');
          else report({ ...data.goal, roundsStarted: data.roundsStarted });
        } else if (
          type === 'user/message' &&
          data.source?.kind === 'goal' &&
          data.source.goalId === currentId
        ) {
          rounds = data.source.round;
          report(goals.get(agent));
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
          emit('tool_call', { callId: data.callId, tool: data.name, input });
        } else if (type === 'tool/result') {
          const m = data.message;
          emit('tool_result', {
            callId: m.toolCallId,
            status: m.isError ? 'error' : 'completed',
            result: textOf(m.content).slice(0, 32768),
          });
        } else if (type === 'turn/end') {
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
