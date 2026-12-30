// Desktop-only. The public persistence API supplies the full logical event
// stream, including the inherited cut. Only the JSONL adapter below needs
// provider-specific access, for the cross-process lease and file locations.
import { mkdir, readFile, realpath, readdir, rename, stat, unlink, writeFile } from 'node:fs/promises';
import { basename, dirname, join, isAbsolute } from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { home, identity, validate, publish, publishBytes } from './dsh-session.mjs';
import { canMoveHistory, workspaceDirectory } from './dsh-management.mjs';

const active = new Set();
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
// Content proof for a crash after flush but before recording the file hash.
// Canonicalize object keys because a provider may re-order fields on replay.
function logicalDigest({ header, inheritedEventCount, events }) {
  const hash = createHash('sha256');
  function ordered(_key, value) {
    if (!value || Array.isArray(value) || typeof value !== 'object') return value;
    return Object.fromEntries(Object.keys(value).sort().map(k => [k, value[k]]));
  }
  hash.update(JSON.stringify({ header, inheritedEventCount }, ordered));
  for (const event of events) hash.update(JSON.stringify(event, ordered));
  return hash.digest('hex');
}
const valid = /^session-[\w-]{1,128}$/;
const transaction = /^[0-9a-f]{64}:[0-9a-f]{32}$/;
const artifact = /^session(?:\.v[1-9]\d*)?\.jsonl(?:\.zstd)?$/;
const pathFor = (section, id) => join(home, section, id + '.json');
const optional = async path => readFile(path, 'utf8').catch(e => {
  if (e.code !== 'ENOENT') throw e;
  return null;
});
function check(ok, code) {
  if (!ok) throw Error(code);
}
async function restore(path, text) {
  if (text === null) await unlink(path).catch(e => { if (e.code !== 'ENOENT') throw e; });
  else await publishBytes(path, text);
}
async function readLog(p, id) {
  const handle = await p.open(id, 'read');
  try {
    const { events } = await handle.read();
    return { header: handle.header, events, inheritedEventCount: handle.inheritedEventCount };
  } finally {
    await handle.close();
  }
}
function workingDirectory(log) {
  const change = log.events.findLast(e => e.type === 'workspace-root/change');
  check(!change?.data.host, 'remote');
  return change ? change.data.cwd : log.header.cwd;
}
// Remove exactly this session's checkpoint via the live domain so its
// in-memory view and persisted record agree. Some hosts have no cache.
async function clearCheckpoint(ctx, id) {
  const storage = ctx.get('storageDomain');
  const table = storage?.get?.('session_projcache')?.table('sessions');
  if (!table) return;
  if (table.get(id) !== undefined) {
    await table.delete(id);
    check(table.get(id) === undefined, 'cache');
  }
}

// Only browse the folders the user selected. Do not activate an agent, claim
// ownership or return session contents to the panel during preview.
export async function candidates(ctx, req, signal) {
  const p = ctx.get('sessionPersistence'), query = ctx.get('sessionQuery');
  const roots = new Set(await Promise.all(req.roots.map(path => realpath(path))));
  const sessions = [];
  let busy = 0, unavailable = 0;
  for (const { header, live } of await query.listSessions(signal)) {
    const id = header.id;
    if (!valid.test(id) || !roots.has(header.cwd) || ['subagent','side'].includes(header.origin)) continue;
    signal?.throwIfAborted();
    try {
      const raw = await optional(pathFor('origins', id));
      const marker = JSON.parse(raw || 'null');
      if (marker && !marker.unmanaged) continue;
      if (live || ctx.get('sessions').get(id) || await optional(pathFor('pending', id)) ||
          await optional(pathFor('pending', 'removed-' + id)) || await optional(pathFor('moving', id))) {
        busy++;
        continue;
      }
      const snapshot = await p.stat(id);
      if (!snapshot?.header || snapshot.header.cwd !== header.cwd) throw Error('changed');
      const log = await readLog(p, id);
      if (!log.events.some(e => e.type === 'user/message' || e.type === 'assistant/message')) continue;
      const cwd = await realpath(workingDirectory(log));
      const binding = await optional(pathFor('bindings', id));
      if (binding && !marker?.unmanaged) continue;
      if (binding) await validate(JSON.parse(binding), cwd);
      sessions.push({ session:id, origin:header.cwd, cwd, revision:String(snapshot.revision),
        created:header.createdAt, binding:binding === null ? null : digest(binding),
        previous:raw === null ? null : digest(raw) });
    } catch { unavailable++; }
  }
  if (query.readTitleSnapshots) {
    for (let start = 0; start < sessions.length; start += 100) {
      const page = sessions.slice(start, start + 100);
      const titles = await query.readTitleSnapshots(page.map(row => row.session), signal).catch(() => []);
      for (const { sessionId, value } of titles) {
        const row = page.find(item => item.session === sessionId);
        if (row && typeof value?.title?.title === 'string') row.title = value.title.title.slice(0, 160);
      }
    }
  }
  return { sessions: sessions.sort((a, b) => a.session.localeCompare(b.session)), busy, unavailable };
}

function memberships(registry, id) {
  if (registry.environments) {
    const owner = registry.resolveBySession(id);
    return owner ? [owner.id] : [];
  }
  return registry.list().filter(w => w.sessionIds.includes(id)).map(w => w.id);
}

async function setMembership(registry, header, targets, old) {
  const id = header.id;
  if (registry.environments) {
    // 0.4 enforces one owner per session. Both forward and rollback paths
    // use the journaled owners, including recovery between detach and attach.
    const owner = registry.resolveBySession(id);
    check(targets.length <= 1 && (!owner || old.includes(owner.id) || targets.includes(owner.id)), 'membership');
    const target = targets.length ? registry.get(targets[0]) : null;
    check(!targets.length || target, 'membership');
    await registry.indexHeaders([header]);
    if (owner && owner.id !== target?.id) await owner.detachSession(id);
    if (target && (owner?.id !== target.id || !target.sessionIds.includes(id))) await target.attachSession(id);
    check(registry.resolveBySession(id)?.id === target?.id && (!target || target.sessionIds.includes(id)), 'membership');
    return;
  }
  // DSH 0.3 filters candidate ids by the indexed cwd. Remember the
  // previous memberships BEFORE changing this index.
  await registry.indexHeader(header, { status: 'directory', path: await realpath(header.cwd) });
  for (const wid of targets) {
    const workspace = registry.get(wid);
    check(workspace, 'membership');
    await workspace.attachSession(id);
    check(workspace.sessionIds.includes(id), 'membership');
  }
  for (const wid of old) {
    if (!targets.includes(wid)) await registry.get(wid)?.detachSession(id);
  }
}
async function journalPaths(p, record) {
  const { id, from, to, token } = record;
  check(valid.test(id) && id === from.id && /^[\da-f-]{36}$/.test(token), 'journal');
  const source = p.locate(from), target = p.locate({ ...from, cwd: to });
  check(source?.kind === 'jsonl' && target?.kind === 'jsonl' &&
    [source, target].every(x => isAbsolute(x.path) && artifact.test(basename(x.path)) &&
      basename(dirname(x.path)) === id), 'unsupported');
  const dir = dirname(source.path);
  check(dir !== dirname(target.path) && await realpath(dir) === dir, 'directory');
  return { dir, target: target.path, backup: join(home, 'backups', 'moved', id + '-' + token) };
}

// Keep the original artifacts after a successful move. On recovery never
// overwrite a log with unknown provenance or edits made since the move.
async function rollback(ctx, record, heldWriter = false) {
  const { id, files, from, before, members, workspace } = record;
  const p = ctx.get('sessionPersistence');
  if (record.metadataOnly) {
    check(from.cwd === record.to && (await p.stat(id))?.header.cwd === from.cwd, 'changed');
    await restore(pathFor('bindings', id), before.binding);
    await restore(pathFor('origins', id), before.origin);
    const registry = ctx.get('workspaceRegistry'), dest = registry.get(workspace);
    if (members) await setMembership(registry, from, members, [workspace]);
    else if (record.attach && dest?.sessionIds.includes(id)) await dest.detachSession(id);
    await unlink(pathFor('moving', id));
    return;
  }
  const { dir, target, backup } = await journalPaths(p, record);
  const lease = heldWriter ? null : await p.acquireWriteLease({ ...from, cwd: record.to });
  try {
    if (await stat(target).then(() => true, e => { if (e.code !== 'ENOENT') throw e; return false; })) {
      check(record.started, 'conflict');
      if (!heldWriter) {
        const match = record.fingerprint
          ? record.fingerprint === digest(await readFile(target))
          : record.expected && record.expected === logicalDigest(await readLog(p, id));
        check(match, 'conflict');
      }
      await rename(target, join(backup, 'uncommitted-' + basename(target)));
    }
    for (const name of files) {
      check(artifact.test(name), 'journal');
      const parked = join(backup, name), original = join(dir, name);
      if (await stat(parked).catch(() => null)) {
        check(!await stat(original).catch(() => null), 'conflict');
        await rename(parked, original);
      }
      await stat(original);
    }
    check((await p.stat(id))?.header.cwd === from.cwd, 'restore');
    await restore(pathFor('bindings', id), before.binding);
    await restore(pathFor('origins', id), before.origin);
    await setMembership(ctx.get('workspaceRegistry'), from, members, [workspace]);
    await unlink(pathFor('moving', id));
  } finally {
    await lease?.release();
  }
}

// Monitor records the transaction id in the same SQLite commit as the new origin.
// An old acknowledgement must never finish a later move of the same session.
export async function settle(ctx, { session: id, transaction: tx, commit }) {
  check(valid.test(id) && transaction.test(tx) && typeof commit === 'boolean', 'changed');
  check(!active.has(id), 'busy');
  active.add(id);
  try {
    const file = pathFor('moving', id);
    const raw = await optional(file);
    if (raw === null) return { session: id, transaction: tx, settled: true };
    const record = JSON.parse(raw);
    check(record.id === id && record.from?.id === id && record.transaction === tx, 'changed');
    if (commit) {
      check(record.ready === true, 'recovery');
      await unlink(file);
    } else {
      check(!ctx.get('sessions').get(id), 'busy');
      const p = ctx.get('sessionPersistence');
      const lock = await p.acquireWriteLease(record.from);
      try { await rollback(ctx, record); } finally { await lock.release(); }
    }
    return { session: id, transaction: tx, settled: true };
  } finally { active.delete(id); }
}

export async function recoverTransfers(ctx) {
  const files = await readdir(join(home, 'moving')).catch(e => {
    if (e.code !== 'ENOENT') throw e;
    return [];
  });
  for (const name of files) {
    const id = name.slice(0, -5);
    if (!name.endsWith('.json') || !valid.test(id) || active.has(id)) continue;
    active.add(id);
    try {
      const record = JSON.parse(await readFile(pathFor('moving', id), 'utf8'));
      // Only Monitor can decide if a prepared move committed. Until then the
      // existing moving marker blocks dispatches and desktop prompts.
      if (record.transaction && record.ready) continue;
      check(record.id === id && !ctx.get('sessions').get(id), 'busy');
      check(valid.test(record.from?.id) && record.from.id === id && isAbsolute(record.from.cwd) &&
        isAbsolute(record.to) && Array.isArray(record.files) && record.files.every(name => artifact.test(name)), 'journal');
      const lock = await ctx.get('sessionPersistence').acquireWriteLease(record.from);
      try { await rollback(ctx, record); } finally { await lock.release(); }
    } catch (e) {
      console.warn('Monitor kept the original backup for an incomplete move', id, String(e));
    } finally { active.delete(id); }
  }
}

async function rewrite(ctx, log, dest, to, before, save, tx) {
  const { header: from, inheritedEventCount } = log;
  const id = from.id;
  const p = ctx.get('sessionPersistence'), registry = ctx.get('workspaceRegistry');
  check(canMoveHistory(p, registry), 'unsupported');
  const members = memberships(registry, id);
  const record = { id, from, to, token: randomUUID(), workspace: dest.id, members, before, transaction: tx };
  const { dir, backup, target } = await journalPaths(p, record);
  const snap = await p.stat(id);
  check(snap?.location?.kind === 'jsonl' && dirname(snap.location.path) === dir, 'unsupported');
  const files = (await readdir(dir)).filter(name => artifact.test(name));
  check(files.includes(basename(snap.location.path)), 'unsupported');
  for (const name of files) check(await realpath(join(dir, name)) === join(dir, name), 'directory');
  const existing = await readdir(dirname(target)).catch(e => {
    if (e.code !== 'ENOENT') throw e;
    return [];
  });
  check(!existing.some(name => artifact.test(name)), 'conflict');
  record.files = files;
  const journal = pathFor('moving', id);
  const events = [...log.events];
  // Old dispatches originating inside a checkout may have no directory
  // event at all. Persist their execution root *before* the new header can
  // ever be used by a desktop or SDK client.
  if (!events.some(e => e.type === 'workspace-root/change')) {
    events.push({ type: 'workspace-root/change', seq: events.length, time: Date.now(), data: { cwd: from.cwd } });
  }
  const header = { ...from, cwd: to };
  record.expected = logicalDigest({ header, inheritedEventCount, events });
  await mkdir(backup, { recursive: true, mode: 0o700 });
  await writeFile(join(backup, 'original.json'), JSON.stringify(record), { flag: 'wx', mode: 0o600 });
  await publish(journal, record);
  let writer;
  try {
    for (const name of files) await rename(join(dir, name), join(backup, name));
    writer = await p.create(header, { inheritedEventCount });
    record.started = true;
    await publish(journal, record);
    await writer.append(events);
    await writer.flush();
    const checkLog = await readLog(p, id);
    check(isDeepStrictEqual(checkLog.header, header) && checkLog.inheritedEventCount === inheritedEventCount &&
      isDeepStrictEqual(checkLog.events, events) && workingDirectory(checkLog) === workingDirectory(log) &&
      (await p.stat(id))?.location?.path === target, 'verify');
    record.fingerprint = digest(await readFile(target));
    await publish(journal, record);
    await clearCheckpoint(ctx, id);
    await setMembership(registry, header, [dest.id], members);
    await save();
    if (tx) await publish(journal, { ...record, ready: true });
    else await unlink(journal);
  } catch (e) {
    try { await rollback(ctx, record, !!writer); }
    catch (failure) {
      console.warn('DSH migration requires recovery', backup, String(failure));
      throw Error('recovery');
    }
    throw e;
  } finally {
    await writer?.close();
  }
  return backup;
}

export async function transfer(ctx, req) {
  const { session: id, cwd, origin, target, move, previous, conversation, dispatch } = req;
  const tx = req.transaction;
  check(move && !req.standalone ? transaction.test(tx) : tx == null, 'protocol');
  check(valid.test(id) && isAbsolute(cwd) && isAbsolute(origin), 'directory');
  check(!active.has(id) && !ctx.get('sessions')?.get(id), 'busy');
  active.add(id);
  let lock;
  try {
    const registry = ctx.get('workspaceRegistry'), p = ctx.get('sessionPersistence');
    const dest = registry.get(target);
    const directory = workspaceDirectory(registry, dest);
    check(directory && await realpath(directory) === req.path, 'changed');
    const snapshot = await p.stat(id);
    const header = snapshot?.header;
    check(header?.id === id && !['subagent', 'side'].includes(header.origin) &&
      header.cwd && await realpath(header.cwd) === await realpath(origin), 'directory');
    if (req.standalone) check(String(snapshot.revision) === req.revision, 'changed');
    const needsMove = move && await realpath(header.cwd) !== directory;
    if (needsMove) check(snapshot.location?.kind === 'jsonl' && p.acquireWriteLease, 'unsupported');
    if (tx) check(p.acquireWriteLease, 'unsupported');
    lock = await (p.acquireWriteLease ? p.acquireWriteLease(header) :
      p.open(id, 'write').then(handle => ({ release: () => handle.close() })))
      .catch(() => { throw Error('busy'); });
    const log = await readLog(p, id);
    check(log.header.cwd === header.cwd && log.events.length > 0 &&
      await realpath(workingDirectory(log)) === await realpath(cwd), 'directory');
    const file = pathFor('bindings', id), meta = pathFor('origins', id);
    const before = { binding: await optional(file), origin: await optional(meta) };
    check((before.binding === null ? null : digest(before.binding)) === req.binding, 'changed');
    const prior = JSON.parse(before.binding || '{}'), saved = JSON.parse(before.origin || '{}');
    check((before.origin === null ? null : digest(before.origin)) === previous &&
      (!saved.conversation || saved.conversation === conversation), 'changed');
    if (req.standalone) {
      check(!before.origin || (saved.unmanaged && !saved.conversation && !saved.dispatch), 'changed');
      check(String((await p.stat(id))?.revision) === req.revision, 'changed');
    }
    check(!await optional(pathFor('moving', id)), 'recovery');
    check(!await optional(pathFor('pending', id)) && !await optional(pathFor('pending', 'removed-' + id)) &&
      !ctx.get('sessions').get(id), 'busy');
    if (before.binding || saved.checkout) {
      try { await validate(before.binding ? prior : saved.checkout, cwd); } catch { throw Error('directory'); }
    }
    const current = await identity(cwd);
    const binding = { ...current, nativeOrigin: move ? directory : header.cwd,
      workspaceId: move ? dest.id : prior.workspaceId, skipLocal: req.localFiles === false,
      memoryOnly: !move && directory !== header.cwd, shareWorkspace: true,
      shared: directory === current.dir ? undefined : directory, sourceIdentity: await identity(directory) };
    const info = req.standalone ? { ...saved, unmanaged: true, imported: true } :
      { ...saved, conversation, dispatch, imported: !!req.imported, unmanaged: false };
    info.checkout = current;
    info.skipLocal = binding.skipLocal;
    info.memory = binding.memoryOnly ?
      { origin: binding.nativeOrigin, source: directory, identity: binding.sourceIdentity } : undefined;
    if (move) Object.assign(info, { target: dest.id, group: 'existing', native: true, automatic: true, label: undefined });
    for (const sub of ['bindings', 'origins', 'moving']) await mkdir(join(home, sub), { recursive: true, mode: 0o700 });
    const save = async () => {
      check(workspaceDirectory(registry, registry.get(target)) === directory, 'changed');
      await publish(file, binding);
      try { await publish(meta, info); }
      catch (e) { await restore(file, before.binding); throw e; }
    };
    let backup;
    if (needsMove) backup = await rewrite(ctx, log, dest, directory, before, save, tx);
    else {
      const attach = move && !dest.sessionIds.includes(id);
      // Two 0.4 workspaces can share a main directory. Changing owner
      // still needs a recoverable detach/attach even without a log rewrite.
      const members = attach && registry.environments ? memberships(registry, id) : undefined;
      const journal = pathFor('moving', id);
      const record = { id, from: header, to: header.cwd, workspace: dest.id, metadataOnly: true,
        files: [], attach, members, before, transaction: tx };
      if (tx || members) await publish(journal, record);
      try {
        if (members) await setMembership(registry, header, [dest.id], members);
        else if (attach) await dest.attachSession(id);
        await save();
        if (tx) await publish(journal, { ...record, ready: true });
        else if (members) await unlink(journal);
      }
      catch (error) {
        if (tx || members) await rollback(ctx, record);
        else if (attach && dest.sessionIds.includes(id)) await dest.detachSession(id);
        throw error;
      }
    }
    return { session: id, origin: binding.nativeOrigin, workdir: current.dir, backup, transaction: tx };
  } finally {
    active.delete(id);
    await lock?.release();
  }
}
