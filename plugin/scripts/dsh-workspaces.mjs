import { mkdir, readdir, readFile, realpath, rename, unlink, writeFile } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { homedir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { workspaceDirectory } from './dsh-management.mjs';

async function rememberTitle(pending, workspace) {
  const names = join(dirname(pending), 'names');
  await mkdir(names, { recursive: true });
  const temp = join(names, randomUUID() + '.tmp');
  try {
    await writeFile(temp, JSON.stringify({ title: workspace.title }), 'utf8');
    await rename(temp, join(names, workspace.id + '.json'));
  } finally {
    await unlink(temp).catch(error => { if (error.code !== 'ENOENT') throw error; });
  }
}

async function saveOrigin(origin, record) {
  await mkdir(dirname(origin), {recursive:true});
  const tmp = join(dirname(origin), randomUUID()+'.tmp');
  try {
    await writeFile(tmp, JSON.stringify(record), {mode:0o600, flag:'wx'});
    await rename(tmp,origin);
  } finally { await unlink(tmp).catch(()=>{}); }
}

// Headless work happens in a different process. The desktop can retain
// a cached blank list projection from before the first persisted turn.
async function currentSummary(ctx, summary) {
  if (!summary?.blank || summary.running || summary.agentAvailable) return summary;
  const query = ctx.get?.('sessionQuery');
  if (!query?.observeSession) return summary;
  const obs = await query.observeSession(summary.sessionId);
  try {
    if (obs.source !== 'prepared' || obs.header.id !== summary.sessionId ||
        obs.inheritedEventCount || ['subagent','side'].includes(obs.header.origin)) return summary;
    // Same blankness boundary as DSH SessionQuery. Synthesized repair
    // events from the observation must never turn a blank session live.
    const started = obs.events.some((e,i) => i < obs.persistedEventCount && e.type === 'turn/start');
    return started ? { ...summary, blank:false, cwd:obs.header.cwd || summary.cwd } : summary;
  } finally {
    obs[Symbol.dispose]?.();
  }
}

async function drain(ctx, pending, failures, changed) {
  const names = await readdir(pending).catch(error => {
    if (error.code === 'ENOENT') return [];
    throw error;
  });
  let summaries;
  for (const name of names) {
    const renameRequest = /^name-([\da-f-]{36})-[\da-f]{16}\.json$/i.exec(name);
    const removed = /^removed-(session-[\w-]+)\.json$/.exec(name);
    if (!removed && !renameRequest && !/^session-[\w-]+\.json$/.test(name)) continue;
    const failed = failures.get(name);
    if (failed && Date.now() < failed.next) continue;
    const file = join(pending, name);
    try {
      const req = JSON.parse(await readFile(file, 'utf8'));
      const { session, cwd, title, workspace: id, previous } = req;
      const origin = join(dirname(pending),'origins',name);
      if (removed) {
        if (session !== removed[1]) throw new Error('Session ID mismatch');
        for (const workspace of ctx.workspaceRegistry.list()) {
          if (workspace.sessionIds.includes(session)) await workspace.detachSession(session);
        }
        if (ctx.workspaceRegistry.pinnedSessionIds.includes(session)) await ctx.workspaceRegistry.unpinSession(session);
        if (ctx.workspaceRegistry.archivedSessionIds.includes(session)) await ctx.workspaceRegistry.unarchiveSession(session);
        for (const folder of ['origins','live','bindings']) {
          await unlink(join(dirname(pending),folder,session+'.json')).catch(e=>{if(e.code!=='ENOENT')throw e});
        }
        changed();
        ctx.emit('api-session/removed', session);
        await unlink(file);
        failures.delete(name);
        continue;
      }
      if (renameRequest) {
        if (renameRequest[1] !== id) throw new Error('Workspace ID mismatch');
        const workspace = ctx.workspaceRegistry.get(id);
        if (workspace && workspace.title === previous) {
          await workspace.setTitle(title);
          await rememberTitle(pending, workspace);
        }
        await unlink(file);
        failures.delete(name);
        continue;
      }
      if (name !== session + '.json') throw new Error('Session ID mismatch');
      // The desktop tree joins workspace members with its own in-memory session list.
      // Headless dispatches run in another process and do not emit the desktop's session-added event.
      summaries ??= (await ctx.sessionController.list({}, new AbortController().signal)).items;
      const summary = await currentSummary(ctx, summaries.find(item => item.sessionId === session));
      if (!summary || summary.blank) throw new Error('Waiting for the DSH session list');
      const registry = ctx.workspaceRegistry;
      let saved = {};
      try { saved = JSON.parse(await readFile(origin,'utf8')) } catch(e) { if(e.code!=='ENOENT')throw e }
      const imported = saved.imported ?? !!req.imported;
      // DSH is the sole authority for membership, even on old queued
      // registrations whose desired group differs from the real header.
      const path = await realpath(req.native_origin || summary.cwd || cwd);
      // On 0.4 the directory is not a unique workspace key. Respect an
      // existing membership first, then the explicitly selected workspace.
      let current = registry.environments && registry.resolveBySession(session);
      if (!current && registry.environments && req.target) {
        const selected = registry.get(req.target);
        if (workspaceDirectory(registry, selected) === path) current = selected;
        else if (!req.resume) throw Error('Selected DSH workspace changed');
      }
      current ||= await registry.resolveByPath(path);
      const workspace = current || await registry.create(path, req.group === 'project' ? basename(path) : title);
      if (!current && workspace.title === title) await rememberTitle(pending, workspace);
      if (!workspace.sessionIds.includes(session)) await workspace.attachSession(session);
      if (!workspace.sessionIds.includes(session)) throw new Error('DSH workspace membership not confirmed');
      const target = workspace.id;
      const automatic = req.resume && saved.target ? saved.automatic : req.automatic;
      await saveOrigin(origin, {target,imported,native:true,automatic,group:req.group === 'existing' ? 'existing' : 'project',
        skipLocal:saved.skipLocal ?? req.skipLocal, scratch:req.scratch ?? saved.scratch,
        checkout:saved.checkout, memory:saved.memory?.origin === path ? saved.memory : undefined,
        conversation:req.conversation,dispatch:req.dispatch,chat:req.chat});
      changed();
      if (!summary.title) {
        const info=await ctx.sessionController.projections?.({sessionId:session},new AbortController().signal).catch(()=>null);
        const title=info?.values?.title || info?.values?.sessionTitle || req.summary;
        if(typeof title==='string' && title.trim()) ctx.emit('api-session/added',{...summary,title});
        else ctx.emit('api-session/added',summary);
      } else ctx.emit('api-session/added', summary);
      await unlink(file);
      failures.delete(name);
    } catch (error) {
      if (!failed) console.warn('Antigravity workspace grouping:', String(error));
      const delay = Math.min((failed?.delay || 1000) * 2, 60000);
      failures.set(name, { next: Date.now() + delay, delay });
    }
  }
}

export async function apply(ctx, refresh) {
  const pending = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'antigravity-monitor', 'pending');
  const failures = new Map();
  let timer;
  let stopped = false;
  async function poll() {
    try {
      let changed = false;
      await drain(ctx, pending, failures, () => { changed = true; });
      if (!stopped) await refresh?.(changed);
    } catch (error) {
      console.warn('Antigravity workspace grouping:', String(error));
    } finally {
      if (!stopped) timer = setTimeout(poll, 3000);
    }
  }
  ctx.effect(() => () => { stopped = true; clearTimeout(timer); });
  await poll();
}
