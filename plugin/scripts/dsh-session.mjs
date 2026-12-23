import { foreignTurnInput, enableTurn, watchNative, orphanWatch } from './dsh-alerts.mjs';
import { attachAutomation } from './dsh-automation.mjs';
import { randomUUID } from 'node:crypto';
import { AsyncLocalStorage } from 'node:async_hooks';
import { mkdir, readFile, realpath, stat, writeFile, rename, unlink } from 'node:fs/promises';
import { homedir } from 'node:os';
import { basename, dirname, join, isAbsolute, relative, sep } from 'node:path';
import { watchSteer } from './dsh-steer.mjs';
import { watchChanges } from './dsh-file-changes.mjs';
import { resolveModelTarget } from './dsh-effort.mjs';
import { scopeCompaction, withdrawRejected } from './dsh-compaction.mjs';
import { driveGoal } from './dsh-goal.mjs';
import { bridgeQuestion } from './dsh-questions.mjs';

export const home = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'antigravity-monitor');
const valid = /^session-[a-zA-Z0-9_-]{1,128}$/;
const busy = new Set();
const switching = new AsyncLocalStorage();
const text = (m) =>
  (m?.content || [])
    .filter((b) => b.type === 'text')
    .map((b) => b.text)
    .join('\n');

export async function publish(file, data) {
  return publishBytes(file, JSON.stringify(data));
}

export async function publishBytes(file, data) {
  const tmp = file + '.' + randomUUID();
  await writeFile(tmp, data, { mode: 0o600, flag: 'wx' });
  try {
    await rename(tmp, file);
  } finally {
    await unlink(tmp).catch(() => {});
  }
}

export async function capabilities(ctx) {
  const agents = (await ctx.get('agentPresets').list()).filter((a) => !a.broken).map((a) => a.id);
  const permissions = [...ctx.get('permissionPresets').names];
  if (!permissions.includes('read-only') && supportsReadOnly(ctx)) permissions.unshift('read-only');
  return { agents, permissions, version: 1, projectProtocol: 7 };
}

function supportsReadOnly(ctx) {
  return typeof ctx.get('sandboxPolicy')?.overrideOf === 'function' &&
    typeof ctx.get('approval')?.overrideOf === 'function';
}

const ranks = new Map([['read-only', 0], ['workspace-write', 1], ['danger-full-access', 2]]);

// Desktop can expose the native read-only sandbox without a preset of that name.
// Use the same durable, session-scoped events as DSH's two policy setters.
function applyAccess(ctx, session, r) {
  const presets = ctx.get('permissionPresets');
  const sandbox = ctx.get('sandboxPolicy');
  const effective = () => sandbox.overrideOf(session) ?? sandbox.defaultMode;
  const ceiling = r.permission === 'read-only' ? 'read-only' : r.sandbox;
  const limit = ranks.get(ceiling);
  if (limit === undefined) throw Error('Unknown DSH sandbox');
  let desired = limit === 0 ? 'read-only' : r.permission || (!r.session ? ceiling : '');
  if (desired && desired !== 'read-only') {
    const requested = ranks.get(presets.resolve(desired).sandbox);
    if (requested === undefined) throw Error('Unknown DSH permission sandbox');
    if (requested > limit) desired = ceiling;
  }
  if (!desired && !(ranks.get(effective()) <= limit)) desired = ceiling;
  const fallback = desired === 'read-only' && !presets.names.includes('read-only');
  if (fallback) {
    if (!supportsReadOnly(ctx)) throw Error('DSH cannot verify read-only access');
    if (sandbox.overrideOf(session) !== 'read-only') session.append('sandbox/mode', { mode: 'read-only' });
    const approval = ctx.get('approval');
    if (approval.overrideOf(session) !== 'never') session.append('approval/policy', { policy: 'never' });
  } else if (desired) {
    if (!(ranks.get(presets.resolve(desired).sandbox) <= limit)) throw Error('DSH sandbox mismatch');
    presets.set(session, desired);
  }
  const check = () => {
    const actual = ranks.get(effective());
    if (!(actual <= limit)) throw Error('DSH sandbox mismatch');
    if (fallback && (sandbox.overrideOf(session) !== 'read-only' ||
        ctx.get('approval').overrideOf(session) !== 'never')) throw Error('DSH read-only policy mismatch');
    if (desired && !fallback && presets.current(session) !== desired) throw Error('Permission preset mismatch');
    return actual === 0 ? 'read-only' : presets.current(session);
  };
  check();
  return check;
}

export async function identity(path) {
  const dir = await realpath(path);
  const info = await stat(dir, { bigint: true });
  if (!info.isDirectory()) throw Error('Missing DSH worktree');
  const git = await readFile(join(dir, '.git'), 'utf8').catch((e) => {
    if (!['ENOENT', 'EISDIR', 'EPERM'].includes(e.code)) throw e;
    return '';
  });
  return { dir, dev: String(info.dev), ino: String(info.ino), git: git.trim() };
}

export async function binding(id) {
  if (!valid.test(id)) return;
  try {
    return JSON.parse(await readFile(join(home, 'bindings', id + '.json'), 'utf8'));
  } catch (e) {
    if (e.code !== 'ENOENT') throw e;
  }
}

export async function validate(expected, dir) {
  const actual = await identity(dir);
  if (Object.keys(actual).some(key => actual[key] !== expected[key]))
    throw Error('Monitor worktree changed. Reconnect the original checkout before continuing.');
}

// Only the authenticated worker can supply a checkoutSwitch. It has verified
// the conversation's checkout path, Git registration and common repository.
// Pin the exact new directory during wd.set without relaxing other accesses.
async function setChecked(wd, agent, expected) {
  const scope = { agent, expected };
  try {
    await switching.run(scope, async () => {
      await validate(expected, expected.dir);
      await wd.set(agent, expected.dir);
      await validate(expected, await wd.ensure(agent));
    });
  } finally {
    scope.agent = null;
  }
}

async function verifyCheckout(agent, wd, r, current, header, expected) {
  const { source, repo, target, git } = r.checkoutSwitch;
  const { id, session } = agent;
  const scope = relative(repo, source);
  if (r.session !== id || !r.attempt || r.action !== 'run' || !r.worktree ||
      !['workspace-write', 'danger-full-access'].includes(r.sandbox) || wd.host?.(session) ||
      current !== source || header !== await realpath(r.origin) ||
      !isAbsolute(repo) || !isAbsolute(target) || scope === '..' || scope.startsWith('..' + sep) ||
      isAbsolute(scope) || join(target, scope) !== expected.dir ||
      basename(dirname(target)) !== 'worktrees' || !/^[a-f0-9]{24}$/.test(basename(target)) ||
      !git?.startsWith('gitdir: ') || (await identity(target)).git !== git)
    throw Error('Unverified DSH checkout transition');
  await assertSettled(id);
}

async function switchCheckout(ctx, agent, wd, r, current, header, expected) {
  const { id, session } = agent;
  // Recheck after model lookup and permission persistence, before wd.set.
  if (await realpath(wd.get(session)) !== current) throw Error('DSH worktree changed');
  await verifyCheckout(agent, wd, r, current, header, expected);
  const file = join(home, 'bindings', id + '.json');
  const originFile = join(home, 'origins', id + '.json');
  const prior = await binding(id);
  const raw = await readFile(originFile, 'utf8').catch(e => {
    if (e.code !== 'ENOENT') throw e;
  });
  const marker = raw && JSON.parse(raw);
  const original = await identity(current);
  if (prior) await validate(prior, current);
  if (marker?.checkout) await validate(marker.checkout, current);
  if (!prior && !marker?.checkout && current !== header && !marker?.native)
    throw Error('Cannot verify the original DSH checkout');
  const memory = prior?.memoryOnly && prior.nativeOrigin === header ? prior.sourceIdentity :
    marker?.memory?.origin === header ? marker.memory.identity : undefined;
  const shared = memory?.dir || header;
  const sourceIdentity = memory || (prior?.sourceIdentity?.dir === shared ?
    prior.sourceIdentity : await identity(shared));
  await validate(sourceIdentity, shared);
  const next = {
    ...expected, nativeOrigin: header, workspaceId: prior?.workspaceId,
    shareWorkspace: true, memoryOnly: !!memory, shared, sourceIdentity,
    skipLocal: prior?.skipLocal ?? marker?.skipLocal ?? (r.localFiles === false),
  };
  await mkdir(dirname(file), { recursive: true, mode: 0o700 });
  let markerUpdated = false, bindingUpdated = false;
  const rollback = async () => {
    if (await realpath(wd.get(session)) === expected.dir) {
      await setChecked(wd, agent, original);
      await ctx.get('sessions').flush(session);
    }
    await validate(original, wd.get(session));
    if (bindingUpdated) {
      if (prior) await publish(file, prior);
      else await unlink(file);
    }
    if (markerUpdated) await publishBytes(originFile, raw);
  };
  try {
    await setChecked(wd, agent, expected);
    await ctx.get('sessions').flush(session);
    await assertSettled(id);
    if (marker) {
      await publish(originFile, { ...marker, checkout: expected });
      markerUpdated = true;
    }
    await publish(file, next);
    bindingUpdated = true;
    return rollback;
  } catch (error) {
    await rollback();
    throw error;
  }
}

const baseFiles = ['AGENTS.md', 'CLAUDE.md'];
const localFiles = ['AGENTS.local.md', 'CLAUDE.local.md'];

async function instructions(root, names) {
  const result = new Map();
  for (const name of names) {
    const file = join(root, name);
    try {
      if (await realpath(file) !== file) continue;
      const info = await stat(file);
      if (!info.isFile() || info.size > 1048576) continue;
      const data = (await readFile(file, 'utf8')).trim();
      if (data && !result.has(data)) result.set(data, name);
    } catch (e) {
      if (e.code !== 'ENOENT') throw e;
    }
  }
  return result;
}

// Recover a missing checkout binding when a monitored session resumes. A
// native move changes the header, never the physical checkout. An explicit
// instructions-only choice is independent of that header until the next move.
export async function reconcileBinding(agent, wd, request) {
  const { id, session } = agent;
  if (!valid.test(id) || ['subagent', 'side'].includes(session.header.origin) || wd.host?.(session)) return;
  const prior = await binding(id);
  let marker;
  // Only registered Monitor sessions or an active dispatch can acquire a binding.
  if ((!prior || (prior.memoryOnly && !prior.shared)) && (!request || request.session)) {
    try {
      marker = JSON.parse(await readFile(join(home, 'origins', id + '.json'), 'utf8'));
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
    if (!prior && !request && !(marker?.conversation && marker.dispatch) &&
        !marker?.native && !marker?.memory && !marker?.unmanaged) return;
  }
  const root = await realpath(session.header.cwd);
  const dir = await realpath(wd.get(session));
  const checkout = prior || marker?.checkout;
  if (checkout) await validate(checkout, dir);
  // Persist the first dispatch's sharing decision even before a checkout switch.
  if (!prior && dir === root && !marker?.memory && typeof request?.localFiles !== 'boolean') return;
  const moved = !!prior?.nativeOrigin && prior.nativeOrigin !== root;
  const explicit = prior && !moved && (prior.memoryOnly ??
    (prior.nativeOrigin === root && prior.shared && prior.shared !== root &&
      prior.sourceIdentity?.dir === prior.shared));
  if (explicit && (prior.shared || prior.sourceIdentity?.dir === dir)) return prior;
  const memory = marker?.memory?.origin === root ? marker.memory :
    explicit && prior.sourceIdentity ? { source: prior.sourceIdentity.dir, identity: prior.sourceIdentity } : undefined;
  const scratch = request?.scratch || marker?.scratch;
  const share = !scratch && (prior?.shareWorkspace ?? !!(prior || marker || request?.shared || request?.monitorResume));
  const source = memory ? memory.source : root;
  const shared = share && dir !== source ? source : undefined;
  if (prior && !moved && prior.nativeOrigin === root && prior.shared === shared &&
      (!shared || prior.sourceIdentity?.dir === shared)) return prior;
  const record = {
    ...(checkout || await identity(dir)), nativeOrigin: root, shared, shareWorkspace: share, memoryOnly: !!memory,
    workspaceId: moved ? undefined : prior?.workspaceId,
    skipLocal: prior?.skipLocal ?? marker?.skipLocal ?? (request?.localFiles === false),
    sourceIdentity: shared ? (memory?.identity || (prior?.sourceIdentity?.dir === shared
      ? prior.sourceIdentity : await identity(shared))) : undefined,
  };
  await assertSettled(id);
  await mkdir(join(home, 'bindings'), { recursive: true, mode: 0o700 });
  await publish(join(home, 'bindings', id + '.json'), record);
  return record;
}

export async function sharedInstructions(agent, wd, record) {
  if (!valid.test(agent.id)) return;
  const saved = record ?? await binding(agent.id);
  if (!saved?.shared || !isAbsolute(saved.shared)) return;
  const origin = await realpath(agent.session.header.cwd);
  if (origin !== (saved.nativeOrigin || saved.shared)) return;
  if (wd?.host?.(agent.session)) return;
  await validate(saved, wd.get(agent.session));
  if (saved.sourceIdentity) await validate(saved.sourceIdentity, saved.shared);
  const names = saved.skipLocal ? baseFiles : [...baseFiles, ...localFiles];
  const source = await instructions(saved.shared, names);
  const local = await instructions(saved.dir, names);
  const entries = [...source].filter(([data]) => !local.has(data));
  if (!entries.length) return;
  let remaining = 65536;
  const sections = [];
  // Give the most specific files priority under the native instruction budget.
  for (const [data, name] of entries.reverse()) {
    const bytes = Buffer.from(data);
    const truncated = bytes.length > remaining;
    const body = truncated ? bytes.subarray(0, remaining).toString('utf8').replace(/\uFFFD$/, '') : data;
    sections.unshift('[' + name + ']\n' + body + (truncated ? '\n[truncated]' : ''));
    remaining -= Math.min(remaining, bytes.length);
  }
  return sections.join('\n\n');
}

async function assertSettled(id) {
  if (valid.test(id) && await stat(join(home, 'moving', id + '.json')).catch(e => {
    if (e.code !== 'ENOENT') throw e;
  })) throw Error('DSH migration pending. Reopen DSH before continuing.');
}

export function installGuard(ctx) {
  ctx.on('agent/pre-step', async ({ agent, step }, next) => {
    if (orphanWatch(agent)) return {kind:'reject'};
    const decision = await next();
    if (step !== 1 || decision.kind === 'reject' || !decision.messages?.length) return decision;
    await assertSettled(agent.id);
    const saved = await reconcileBinding(agent, ctx.get('workingDirectory'));
    if (!saved?.nativeOrigin && !saved?.shared) return decision;
    const source = await sharedInstructions(agent, ctx.get('workingDirectory'), saved);
    const withdrawn = 'No extra shared instructions apply. Disregard previous Monitor project instructions.';
    // DSH stores injected context as user/message events. Avoid replaying
    // an unchanged file forever, and explicitly retract a removed file.
    const last = agent.session.snapshotEvents(0).findLast(e =>
      e.type === 'compaction/summary' || (e.type === 'user/message' && e.data.source?.kind === 'monitor-project'));
    const previous = last?.type === 'user/message' ? text(last.data) : '';
    const content = source ? 'Current shared project instructions (replace prior shared instructions, work only in the assigned checkout)\\n' + source : withdrawn;
    if ((!source && !previous) || previous === content) return decision;
    const instructions = {
      id: randomUUID(), role: 'user', source: { kind: 'monitor-project' },
      content: [{ type: 'text', text: content }],
    };
    return { ...decision, messages: [...decision.messages, instructions] };
  });
  ctx.on(
    'working-directory/access',
    async ({ agent, path }, next) => {
      await assertSettled(agent.id);
      const change = switching.getStore();
      const expected = change?.agent === agent ? change.expected : await binding(agent.id);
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

const sdkHandles=new WeakMap();
const releasing=new WeakSet();
export async function releaseIdleSdk(agent) {
  const handle=sdkHandles.get(agent);
  if(!handle || releasing.has(agent) || busy.has(agent.session.id) || agent.status!=='idle' ||
      agent.inbox.nextTurn.length || agent.inbox.nextStep.length)return;
  releasing.add(agent);
  await handle.dispose();
  sdkHandles.delete(agent);
}

export async function activate(ctx, r) {
  const presets = ctx.get('agentPresets');
  const agents = ctx.get('agents');
  const desktop = ctx.get('sessionController');
  const origin = r.session ? undefined : await realpath(r.origin || r.cwd);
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
    const existing=agents.get?.(r.session);
    if(existing && releasing.has(existing))throw Error('DSH session is being released');
    if(existing)return existing;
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
    sdkHandles.set(handle.agent,handle);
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
  sdkHandles.set(handle.agent,handle);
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
    await assertSettled(r.session);
    const saved = await binding(r.session);
    if (saved) await validate(saved, r.checkoutSwitch && saved.dir !== expected.dir ?
      r.checkoutSwitch.source : r.cwd);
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
  const wd = ctx.get('workingDirectory');
  let undoCheckout, restoreReadOnly = false;
  let own = false,
    ended = false;
  const cancel = () => {
    if (own && !ended) agent.cancel({ kind: 'user' }, { keepInbox: true });
  };
  signal.addEventListener('abort', cancel, { once: true });
  try {
    const current = await realpath(wd.get(session));
    const header = await realpath(session.header.cwd);
    const changeCheckout = r.checkoutSwitch && current !== expected.dir;
    if (changeCheckout) {
      await verifyCheckout(agent, wd, r, current, header, expected);
    } else {
      if (current !== expected.dir && (current !== header || header !== (await realpath(r.origin || r.cwd))))
        throw Error('Unexpected original DSH project. Refusing to switch directories.');
      if (header !== expected.dir && !r.worktree && !(r.session && current === expected.dir))
        throw Error('Unverified worktree');
    }
    const prepareDirectory = async () => {
      if (changeCheckout) undoCheckout = await switchCheckout(ctx, agent, wd, r, current, header, expected);
      else if (current !== expected.dir) await wd.set(agent, expected.dir);
      await validate(expected, await wd.ensure(agent));
      await reconcileBinding(agent, wd, r);
    };
    const presets = ctx.get('agentPresets');
    const agentName = presets.presetForSession(session) ?? presets.defaultId;
    if (r.agent && r.agent !== agentName) throw Error('DSH preset mismatch');
    if (
      r.action !== 'compact' &&
      session.snapshotEvents(0).some((e) => e.type === 'user/message' && e.data.source?.rpcId === r.request)
    )
      throw Error('Dispatch already accepted. Refresh the session.');
    if (r.action === 'compact') {
      await prepareDirectory();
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
    signal.throwIfAborted();
    const sandbox = ctx.get('sandboxPolicy');
    restoreReadOnly = (sandbox.overrideOf(session) ?? sandbox.defaultMode) === 'read-only';
    const checkAccess = applyAccess(ctx, session, r);
    await ctx.get('sessions').flush(session);
    const permission = checkAccess();
    if (changeCheckout && permission === 'read-only') throw Error('Read-only DSH cannot switch checkout');
    if (r.action === 'monitor_watch') {
      if (current !== expected.dir || r.session || r.goal) throw Error('Invalid dedicated watch');
      return await watchNative(ctx,agent,r,send,signal,checkAccess);
    }
    await prepareDirectory();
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
          if (!r.attempt || permission === 'read-only') return 'rejected';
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
    if (checkAccess() !== permission) throw Error('DSH permission changed before dispatch');
    signal.throwIfAborted();
    if (agent.status !== 'idle' || agent.inbox?.nextTurn?.length) throw Error('Session busy');
    send({
      type: 'session',
      sessionId: id,
      cwd: expected.dir,
      agent: agentName,
      permission,
      origin: header,
      request: r.request,
      seq: session.seq,
    });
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
    const releaseAutomation=attachAutomation(ctx,agent,r,expected,agentName);
    if(releaseAutomation)stops.push(releaseAutomation);
    if (r.notifyTurn) {
      let mixed = false;
      stops.push(ctx.on('session/event', (s,event) => {
        if (s === session && event.type === 'user/message' &&
            foreignTurnInput(event.data.source, r.request)) mixed = true;
      }));
      stops.push(enableTurn(agent, send, () => own && accepted && !ended && !mixed && !signal.aborted));
    }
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
  } catch (error) {
    // Revoke a provisional grant and revert the checkout before handoff.
    // Never move a session that may already be executing a prompt.
    if (!own && agent.status === 'idle' && !agent.inbox?.nextTurn?.length) {
      try {
        if (restoreReadOnly) {
          applyAccess(ctx, session, { sandbox: 'read-only' });
          await ctx.get('sessions').flush(session);
        }
      } finally {
        await undoCheckout?.();
      }
      if (r.checkoutSwitch && await realpath(wd.get(session)) === r.checkoutSwitch.source)
        send({ type: 'checkout_unchanged', request: r.request, cwd: r.checkoutSwitch.source });
    }
    throw error;
  } finally {
    signal.removeEventListener('abort', cancel);
    for (const stop of stops) stop();
    busy.delete(id);
  }
}
