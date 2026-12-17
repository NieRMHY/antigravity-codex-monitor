import { mkdir, readdir, readFile, realpath, rename, unlink, writeFile } from 'node:fs/promises';
import { createHash, randomUUID } from 'node:crypto';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join } from 'node:path';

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

async function readOptional(path) {
  try { return await readFile(path, 'utf8'); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
}

async function saveOrigin(origin, record) {
  await mkdir(dirname(origin), {recursive:true});
  const tmp = join(dirname(origin), randomUUID()+'.tmp');
  try {
    await writeFile(tmp, JSON.stringify(record), {mode:0o600, flag:'wx'});
    await rename(tmp,origin);
  } finally { await unlink(tmp).catch(()=>{}); }
}

async function projectTarget(registry, source) {
  return (await registry.resolveByPath(source) ||
    await registry.create(source, basename(source))).id;
}

// Historical rows are presentation-only. Never attach, detach, rename, resume
// or emit session-added for an old session. Recheck after a possibly offline wait.
async function regroup(registry, pending, items, summaries) {
  const byId = new Map(summaries.map(s => [s.sessionId,s]));
  const native = new Map();
  for (const workspace of registry.list()) {
    for (const sid of workspace.sessionIds) native.set(sid, workspace);
  }
  const projects = new Map();
  async function groupSession(item) {
    const {session,source,cwd,conversation,dispatch} = item;
    const summary = byId.get(session);
    if (!/^session-[\w-]{1,128}$/.test(session) || !summary?.cwd || summary.blank ||
        summary.running || !isAbsolute(source) || !isAbsolute(cwd)) return 'unavailable';
    const name = session + '.json';
    const origin = join(dirname(pending), 'origins', name);
    const prior = await readOptional(origin);
    const saved = JSON.parse(prior ?? '{}');
    if (saved.target || saved.label || (saved.conversation && saved.conversation !== conversation)) return 'manual';
    if (await readOptional(join(pending,name)) || await readOptional(join(pending,'removed-'+name))) return 'pending';
    const actual = await realpath(summary.cwd).catch(()=>null);
    if (!actual || actual !== await realpath(cwd).catch(()=>null)) return 'directory';
    const workspace = native.get(session);
    if (workspace) {
      if ((await registry.resolveByPath(cwd))?.id !== workspace.id) return 'membership';
      const remembered = await readOptional(join(dirname(pending),'names',workspace.id+'.json'));
      if (remembered && JSON.parse(remembered).title !== workspace.title) return 'renamed';
    }
    if (!projects.has(source)) {
      const dir = await realpath(source).catch(()=>null);
      projects.set(source, dir ? await projectTarget(registry,dir) : null);
    }
    const target = projects.get(source);
    if (!target || !registry.get(target) || await readOptional(origin) !== prior) return 'changed';
    await saveOrigin(origin, {conversation,dispatch,...saved,target});
  }
  const result={state:'done',success:0,skipped:0,failed:0,reasons:{},failed_ids:[]};
  for (const item of items) {
    let why;
    try {
      why=await groupSession(item);
      if (why) result.skipped++;
      else result.success++;
    } catch(error) {
      result.failed++;
      result.failed_ids.push(item.session);
      why=error.code || 'write';
    }
    if(why) result.reasons[why]=(result.reasons[why]||0)+1;
  }
  return result;
}

// WorkspaceRegistry belongs to the desktop host. Its mutations also notify the live sidebar.
async function drain(ctx, pending, failures, changed) {
  const names = await readdir(pending).catch(error => {
    if (error.code === 'ENOENT') return [];
    throw error;
  });
  let summaries;
  const history = /^history-[a-f0-9]{64}\.json$/;
  // Apply ordinary registrations and removals before considering earlier history.
  names.sort((a,b) => Number(history.test(a)) - Number(history.test(b)));
  for (const name of names) {
    const renameRequest = /^name-([\da-f-]{36})-[\da-f]{16}\.json$/i.exec(name);
    const removed = /^removed-(session-[\w-]+)\.json$/.exec(name);
    if (!history.test(name) && !removed && !renameRequest && !/^session-[\w-]+\.json$/.test(name)) continue;
    const failed = failures.get(name);
    if (failed && Date.now() < failed.next) continue;
    const file = join(pending, name);
    try {
      const req = JSON.parse(await readFile(file, 'utf8'));
      if (history.test(name)) {
        summaries ??= (await ctx.sessionController.list({}, new AbortController().signal)).items;
        const stats=await regroup(ctx.workspaceRegistry, pending, req, summaries);
        if (stats.success) changed();
        await saveOrigin(join(dirname(pending),'results',name),stats);
        await unlink(file);
        failures.delete(name);
        continue;
      }
      const { session, cwd, title, workspace: id, previous } = req;
      const origin = join(dirname(pending),'origins',name);
      if (removed) {
        if (session !== removed[1]) throw new Error('Session ID mismatch');
        for (const workspace of ctx.workspaceRegistry.list()) {
          if (workspace.sessionIds.includes(session)) await workspace.detachSession(session);
        }
        if (ctx.workspaceRegistry.pinnedSessionIds.includes(session)) await ctx.workspaceRegistry.unpinSession(session);
        if (ctx.workspaceRegistry.archivedSessionIds.includes(session)) await ctx.workspaceRegistry.unarchiveSession(session);
        for (const folder of ['origins','live']) {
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
      const summary = summaries.find(item => item.sessionId === session);
      if (!summary || summary.blank) throw new Error('Waiting for the DSH session list');
      const registry = ctx.workspaceRegistry;
      let saved = {};
      try { saved = JSON.parse(await readFile(origin,'utf8')) } catch(e) { if(e.code!=='ENOENT')throw e }
      let target, label;
      if (req.resume && saved.target) {
        target = saved.target; label = saved.label;
      } else if (req.group === 'existing') {
        target = registry.get(req.target)?.id;
      } else if (req.group === 'named' && req.name?.trim()) {
        label = req.name.trim().slice(0,80);
        target = 'monitor-' + createHash('sha256').update(label).digest('hex').slice(0,24);
      } else if (req.group === 'project' && req.source) {
        try {
          target = await projectTarget(registry, req.source);
        } catch (e) { console.warn('Monitor project unavailable:', String(e)) }
      }
      if(target && !label && !registry.get(target)) target = undefined;
      // Keep membership separate from presentation. No registration of a worktree
      // as a new workspace when its session already has a display destination.
      if (target && req.native_origin && !label && req.group==='project') {
        const workspace=registry.get(target);
        if(workspace?.path && await realpath(workspace.path)===await realpath(req.native_origin)
           && !workspace.sessionIds.includes(session)) await workspace.attachSession(session);
      }
      if (!target) {
        const existing = await registry.resolveByPath(cwd);
        const workspace = existing || await registry.create(cwd, title);
        if (!existing && workspace.title === title) await rememberTitle(pending, workspace);
        await workspace.attachSession(session);
      }
      await saveOrigin(origin, {target,label,conversation:req.conversation,dispatch:req.dispatch,chat:req.chat});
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
