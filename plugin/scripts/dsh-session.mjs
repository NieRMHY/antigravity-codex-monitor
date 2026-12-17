import { randomUUID } from 'node:crypto';
import { mkdir, readFile, realpath, stat, writeFile, rename, unlink } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join, isAbsolute } from 'node:path';
import { watchSteer } from './dsh-steer.mjs';
import { watchChanges } from './dsh-file-changes.mjs';
import { resolveModelTarget } from './dsh-effort.mjs';
import { scopeCompaction, withdrawRejected } from './dsh-compaction.mjs';
import { driveGoal } from './dsh-goal.mjs';
import { bridgeQuestion } from './dsh-questions.mjs';

export const home = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'antigravity-monitor');
const valid = /^session-[a-zA-Z0-9_-]{1,128}$/;
const busy = new Set();
const text = (m) =>
  (m?.content || [])
    .filter((b) => b.type === 'text')
    .map((b) => b.text)
    .join('\n');

export async function publish(file, data) {
  const tmp = file + '.' + randomUUID();
  await writeFile(tmp, JSON.stringify(data), { mode: 0o600, flag: 'wx' });
  try {
    await rename(tmp, file);
  } finally {
    await unlink(tmp).catch(() => {});
  }
}

export async function capabilities(ctx) {
  const agents = (await ctx.get('agentPresets').list()).filter((a) => !a.broken).map((a) => a.id);
  const permissions = [...ctx.get('permissionPresets').names];
  return { agents, permissions, version: 1 };
}

async function identity(path) {
  const dir = await realpath(path);
  const info = await stat(dir, { bigint: true });
  if (!info.isDirectory()) throw Error('Missing DSH worktree');
  const git = await readFile(join(dir, '.git'), 'utf8').catch((e) => {
    if (!['ENOENT', 'EISDIR', 'EPERM'].includes(e.code)) throw e;
    return '';
  });
  return { dir, dev: String(info.dev), ino: String(info.ino), git: git.trim() };
}

async function binding(id) {
  if (!valid.test(id)) return;
  try {
    return JSON.parse(await readFile(join(home, 'bindings', id + '.json'), 'utf8'));
  } catch (e) {
    if (e.code !== 'ENOENT') throw e;
  }
}

async function validate(expected, dir) {
  if (JSON.stringify(await identity(dir)) !== JSON.stringify(expected))
    throw Error('Monitor worktree changed. Reconnect the original checkout before continuing.');
}

export function installGuard(ctx) {
  ctx.on(
    'working-directory/access',
    async ({ agent, path }, next) => {
      const expected = await binding(agent.id);
      if (!expected) return next();
      const directory = path ?? ctx.get('workingDirectory').get(agent.session);
      await validate(expected, directory);
      const current = await next();
      await validate(expected, current);
      return current;
    },
    { prepend: true },
  );
}

async function activate(ctx, r) {
  const presets = ctx.get('agentPresets');
  const agents = ctx.get('agents');
  const desktop = ctx.get('sessionController');
  const origin = await realpath(r.origin || r.cwd);
  if (r.session && !valid.test(r.session)) throw Error('Invalid native session');
  if (desktop) {
    if (r.session) {
      const found = await desktop.agents.resolveAgent(r.session);
      if (found.error) throw found.error;
      return found.agent;
    }
    const created = await desktop.create({ cwd: origin, agentPreset: r.agent || undefined });
    return agents.get(created.sessionId);
  }
  const agentOptions = ctx.get('agentDefaultModel').currentSelection();
  if (r.session) {
    const obs = await ctx.get('sessionQuery').observeSession(r.session);
    try {
      if (obs.header.origin === 'subagent' || !obs.header.cwd) throw Error('Invalid DSH root');
    } finally {
      obs[Symbol.dispose]?.();
    }
    const handle = await agents.resume({
      resumeSessionId: r.session,
      agentOptions,
      setup: async (scope, agent) => {
        await presets.mount(scope, presets.presetForSession(agent.session) ?? undefined);
      },
    });
    return handle.agent;
  }
  const agentPreset = (await presets.resolve(r.agent || undefined)).id;
  const handle = await agents.create({
    sessionId: 'session-' + randomUUID(),
    meta: { cwd: origin, agentPreset },
    agentOptions,
    setup: async (scope) => {
      await presets.mount(scope, agentPreset);
    },
  });
  return handle.agent;
}

function usage(ctx, session, send) {
  const p = ctx.get('sessionProjections')?.getProjections(session, ['contextPressure'])
    ?.values?.contextPressure;
  if (p) send({ type: 'context', sessionId: session.id, ...p, seq: session.seq });
}

export async function runNative(ctx, r, send, signal) {
  if (!isAbsolute(r.cwd) || !r.request) throw Error('Invalid dispatch');
  const expected = await identity(r.cwd);
  if (r.session) {
    const saved = await binding(r.session);
    if (saved) await validate(saved, r.cwd);
    if (busy.has(r.session)) throw Error('Session busy');
  }
  signal.throwIfAborted();
  const agent = await activate(ctx, r);
  const session = agent.session,
    id = session.id;
  if (!valid.test(id) || (r.session && r.session !== id) || session.header.origin === 'subagent')
    throw Error('DSH session identity mismatch');
  if (busy.has(id) || agent.status !== 'idle' || agent.inbox?.nextTurn?.length) throw Error('Session busy');
  busy.add(id);
  const stops = [];
  let own = false,
    ended = false;
  const cancel = () => {
    if (own && !ended) agent.cancel({ kind: 'user' }, { keepInbox: true });
  };
  signal.addEventListener('abort', cancel, { once: true });
  try {
    const wd = ctx.get('workingDirectory');
    const current = await realpath(wd.get(session));
    const header = await realpath(session.header.cwd);
    if (current !== expected.dir && (current !== header || header !== (await realpath(r.origin || r.cwd))))
      throw Error('Unexpected original DSH project. Refusing to switch directories.');
    if (header !== expected.dir) {
      if (!r.worktree) throw Error('Unverified worktree');
      await mkdir(join(home, 'bindings'), { recursive: true, mode: 0o700 });
      await publish(join(home, 'bindings', id + '.json'), expected);
    }
    if (current !== expected.dir) await wd.set(agent, expected.dir);
    await validate(expected, await wd.ensure(agent));
    const presets = ctx.get('agentPresets');
    const permission = ctx.get('permissionPresets');
    const agentName = presets.presetForSession(session) ?? presets.defaultId;
    if (r.agent && r.agent !== agentName) throw Error('DSH preset mismatch');
    if (
      r.action !== 'compact' &&
      session.snapshotEvents(0).some((e) => e.type === 'user/message' && e.data.source?.rpcId === r.request)
    )
      throw Error('Dispatch already accepted. Refresh the session.');
    if (r.action === 'compact') {
      stops.push(scopeCompaction(ctx, agent));
      if (
        !Number.isSafeInteger(r.afterSeq) ||
        r.afterSeq > session.seq ||
        session
          .snapshotEvents(r.afterSeq)
          .some((e) => e.type === 'user/message' || e.type === 'compaction/summary')
      )
        throw Error('DSH conversation changed. Refresh before compacting.');
      signal.throwIfAborted();
      const commands = ctx.get('commands');
      const compact = commands
        ?.list(agent)
        .find((x) => x.definitionId === '@deepseek-ai/dsh-command-compact');
      if (!compact) throw Error('This Agent does not support native compaction');
      const execution = await commands.execute(agent, '/' + compact.name, [], signal);
      if (execution?.result.kind !== 'success')
        throw Error(execution?.result.text || 'DSH compaction failed');
      const result = execution.result.sourceEventSeq !== undefined;
      await ctx.get('sessions').flush(session);
      usage(ctx, session, send);
      send({ type: 'compacted', changed: !!result, seq: session.seq });
      return;
    }
    const sandbox = ctx.get('sandboxPolicy');
    let desired = r.permission || (!r.session ? r.sandbox : '');
    const rank = { 'read-only': 0, 'workspace-write': 1, 'danger-full-access': 2 };
    const limit = rank[r.sandbox];
    const requested = desired && permission.resolve(desired);
    // An individual read-only dispatch always takes priority over wider defaults.
    if (requested && rank[requested.sandbox] > limit) desired = r.sandbox;
    if (desired) permission.set(session, desired);
    const effective = () => sandbox.overrideOf(session) ?? sandbox.defaultMode;
    if (!(rank[effective()] <= limit)) permission.set(session, r.sandbox);
    if (!(rank[effective()] <= limit)) throw Error('DSH sandbox mismatch');
    if (desired && permission.current(session) !== desired) throw Error('Permission preset mismatch');
    if (r.noSubagents)
      stops.push(
        agent.ctx
          .get('tools')
          .restrict({ deny: ['subagent', 'subagent_fork', 'subagent_control', 'agent_team', 'workflow'] }),
      );
    const selection = agent.model.current() || ctx.get('agentDefaultModel').currentSelection();
    const target = resolveModelTarget({ llm: ctx.get('llm') }, r.model, selection.provider, selection.model);
    if (r.model && r.model.includes('/') && target.model === r.model) {
      const known = await ctx.get('llm').listModels?.(target.provider);
      if (!Array.isArray(known) || !known.some((m) => m.id === r.model))
        throw Error('Selected DSH provider is missing in this profile: ' + r.model.split('/')[0]);
    }
    const info = await ctx.get('llm').resolveModelInfo(target.provider, target.model, signal);
    const efforts = (info?.reasoning?.efforts || []).map((x) => x.id);
    if (r.effortOverride && !efforts.includes(r.effortOverride)) throw Error('Unsupported reasoning effort');
    const effort =
      r.effortOverride ||
      [
        r.effort,
        ...(r.effort === 'low'
          ? ['minimal', 'medium', 'high']
          : r.effort === 'medium'
            ? ['high', 'low']
            : ['max', 'high', 'medium']),
      ].find((x) => efforts.includes(x));
    stops.push(scopeCompaction(ctx, agent, target, info));
    agent.model.select({ ...target, ...(effort ? { reasoningEffort: effort } : {}) });
    const selected = agent.model.current() || target;
    send({
      type: 'session',
      sessionId: id,
      cwd: expected.dir,
      agent: agentName,
      permission: permission.current(session),
      origin: header,
      request: r.request,
      seq: session.seq,
    });
    stops.push(watchChanges(ctx, agent, send));
    if (r.private && r.attempt) stops.push(watchSteer(ctx, r.private, r.attempt, agent, r.request));
    const ask = async (req, questions, approval = false) => {
      const stop = AbortSignal.any([
        signal,
        ...(req.signal ? [req.signal] : []),
        AbortSignal.timeout(300000),
      ]);
      return bridgeQuestion(r.private, r.attempt, { agent, questions, signal: stop }, approval);
    };
    stops.push(
      ctx.on(
        'approval/request',
        async (req, next) => {
          if (req.agent !== agent || !own || ended) return next();
          if (!r.attempt || limit === 0) return 'rejected';
          const label = '允许本次操作';
          const answer = await ask(
            req,
            [
              {
                id: 'decision',
                header: 'DSH 原生审批',
                question: [req.toolName, req.reason, req.callId, expected.dir].filter(Boolean).join('\n'),
                options: [label, '拒绝本次操作', '取消本次操作'].map((label) => ({ label })),
                multiSelect: false,
              },
            ],
            true,
          ).catch(() => null);
          const choice = answer?.answers?.[0]?.selected?.[0];
          return choice === label ? 'allowed-once' : choice?.startsWith('拒绝') ? 'rejected' : 'cancelled';
        },
        { prepend: true },
      ),
    );
    stops.push(
      ctx.on(
        'user-questions/request',
        (req, next) =>
          req.agent === agent && own && !ended && r.attempt && !req.questions.some((q) => q.intent)
            ? ask(req, req.questions)
            : next(),
        { prepend: true },
      ),
    );
    await validate(expected, wd.get(session));
    signal.throwIfAborted();
    if (agent.status !== 'idle' || agent.inbox?.nextTurn?.length) throw Error('Session busy');
    if (r.goal) {
      own = true;
      await driveGoal(ctx, agent, r.goal, r.prompt.replace(/^\/goal\s+/, ''), (type, data) =>
        send({ type, ...data, seq: session.seq }),
      );
      usage(ctx, session, send);
      return;
    }
    let reply = '',
      reason,
      endSeq,
      accepted = false,
      switchRejected = false,
      failure;
    stops.push(
      ctx.on('agent/error', ({ agent: a, error }) => {
        if (a === agent && own && !ended) {
          failure = String(error);
          switchRejected = error?.code === 'MODEL_SWITCH_COMPACTION_FAILED';
        }
      }),
    );
    stops.push(
      ctx.on('session/event', (s, { type, data, seq }) => {
        if (s !== session || ended) return;
        if (type === 'user/message' && data.source?.kind === 'user') {
          if (data.source.rpcId === r.request) {
            accepted = true;
            send({ type: 'accepted', request: r.request, seq });
          } else if (accepted) {
            ended = true;
            failure = 'Another user message interrupted this dispatch';
          }
        }
        if (!accepted || ended) return;
        if (type === 'assistant/message') {
          const value = text(data.message);
          if (value) {
            reply = value;
            send({ type: 'text', text: value });
          }
        }
        if (type === 'tool/call') {
          let input = data.arguments;
          if (typeof input === 'string')
            try {
              input = JSON.parse(input);
            } catch {
              input = {};
            }
          send({ type: 'tool_call', callId: data.callId, tool: data.name, input });
        }
        if (type === 'tool/result')
          send({
            type: 'tool_result',
            callId: data.message.toolCallId,
            status: data.message.isError ? 'error' : 'completed',
            result: text(data.message).slice(0, 32768),
          });
        if (type === 'turn/end') {
          endSeq = seq + 1;
          reason = data.reason;
          ended = true;
        }
        if (['request/context', 'assistant/message', 'turn/end'].includes(type)) usage(ctx, session, send);
      }),
    );
    const content = [{ type: 'text', text: r.prompt }];
    own = true;
    const controller = ctx.get('sessionController');
    if (controller)
      await controller.prompt({ sessionId: id, requestId: r.request, content, mode: 'queue' }, signal);
    else
      agent.followup({ id: randomUUID(), role: 'user', content, source: { kind: 'user', rpcId: r.request } });
    await agent.whenIdle();
    const rejected =
      !accepted &&
      switchRejected &&
      !signal.aborted &&
      (await withdrawRejected(controller, agent, r.request, selection, selected));
    await ctx.get('sessions').flush(session);
    if (rejected) send({ type: 'rejected', request: r.request, sessionId: id });
    usage(ctx, session, send);
    if (!accepted || !reason)
      throw Error(failure || 'Dispatch not confirmed. Check native history before retrying.');
    send({ type: 'final', sessionId: id, text: reply, reason, seq: endSeq });
    if (reason.kind !== 'completed') throw Error(failure || reason.error?.message || reason.kind);
  } finally {
    signal.removeEventListener('abort', cancel);
    for (const stop of stops) stop();
    busy.delete(id);
  }
}
