// Exercise the journal with real temporary files and injected provider failures.
import assert from 'node:assert/strict';
import { realpath, mkdir, readFile, writeFile, mkdtemp, stat, rename } from 'node:fs/promises';
import { join, dirname } from 'node:path';
import { randomUUID } from 'node:crypto';
import { tmpdir } from 'node:os';

const root = process.env.DSH_HOME = await realpath(await mkdtemp(join(process.env.DSH_HOME || tmpdir(), 'monitor-86-')));
const { transfer, recoverTransfers, settle } = await import('../plugin/scripts/dsh-transfer.mjs');
const { canMoveHistory } = await import('../plugin/scripts/dsh-management.mjs');
const { sharedInstructions, reconcileBinding, identity } = await import('../plugin/scripts/dsh-session.mjs');
const home = join(root, 'antigravity-monitor');
const old = join(root, 'repo'), dest = join(root, 'target'), sid = 'session-legacy';
for (const dir of [old, dest, 'bindings', 'origins', 'moving']) {
  await mkdir(dir.startsWith(root) ? dir : join(home, dir), { recursive: true });
}
const header = { id: sid, cwd: old, isSeeded: true };
const events = [{ seq: 0, type: 'user/message', data: { text: 'safe' } }];
const original = JSON.stringify({ header, events, inheritedEventCount: 1 });
const path = cwd => join(root, 'sessions', cwd === old ? 'a' : 'b', sid, 'session.v4.jsonl');
await mkdir(dirname(path(old)), { recursive: true });
await mkdir(dirname(path(dest)), { recursive: true });
await writeFile(path(old), original);
let fault, locks = 0, indexed = old;
const prior = {
  id: 'a', path: old, sessionIds: [sid],
  async attachSession() { this.sessionIds = [sid]; },
  async detachSession() { this.sessionIds = []; },
};
const target = {
  id: 'b', path: dest, sessionIds: [],
  async attachSession() {
    if (fault === 'attach') throw Error('attach');
    this.sessionIds = [sid];
  },
  async detachSession() { this.sessionIds = []; },
};
const registry = {
  list: () => [prior, target],
  get: id => id === 'a' ? prior : target,
  indexHeader(header, resolved) { assert.equal(header.cwd, resolved.path); indexed = resolved.path; },
};
async function current() {
  const file = await stat(path(old)).then(() => path(old), () => path(dest));
  return JSON.parse(await readFile(file));
}
const persistence = {
  locate: h => ({ path: path(h.cwd), kind: 'jsonl' }),
  async acquireWriteLease() { locks++; return { release() { locks--; } }; },
  async stat() { const { header } = await current(); return { header, location: this.locate(header) }; },
  async open() {
    const log = await current();
    return { ...log, read: () => log, close() {} };
  },
  async create(header, {inheritedEventCount}) {
    return {
      async append(events) {
        await writeFile(path(dest), JSON.stringify({ header, events, inheritedEventCount }));
        if (fault === 'append') throw Error('append');
      },
      async flush() {}, async close() {},
    };
  },
};
const sessions = { get: () => undefined };
const checkpoints = new Map([[sid, {}], ['other', {}]]);
const storageDomain = {get: name => name === 'session_projcache' && {table: key => key === 'sessions' && checkpoints}};
const ctx = { get: k => ({ storageDomain, sessions, sessionPersistence: persistence, workspaceRegistry: registry })[k] };
const req = { session: sid, cwd: old, origin: old, target: 'b', move: true, path: dest,
  previous: null, binding: null, conversation: 'room', dispatch: 'old',
  transaction: 'a'.repeat(64) + ':' + '1'.repeat(32) };
const journal = join(home, 'moving', sid + '.json');
for (fault of ['append', 'attach']) {
  await assert.rejects(transfer(ctx, req), new RegExp(fault));
  assert.equal(locks, 0);
  assert.equal(indexed, old);
  assert.deepEqual(prior.sessionIds, [sid]);
  assert.deepEqual(target.sessionIds, []);
  assert.equal(await readFile(path(old), 'utf8'), original);
  await assert.rejects(stat(journal), { code: 'ENOENT' });
  await assert.rejects(stat(path(dest)), { code: 'ENOENT' });
}
fault = '';
// A crash between parking the source and publishing the replacement.
const token = randomUUID(), backup = join(home, 'backups', 'moved', sid + '-' + token);
await mkdir(backup, { recursive: true });
const pending = { id: sid, from: header, to: dest, token, workspace: 'b', members: ['a'],
  before: { binding: null, origin: null }, files: ['session.v4.jsonl'] };
await writeFile(journal, JSON.stringify(pending));
await rename(path(old), join(backup, 'session.v4.jsonl'));
await recoverTransfers(ctx);
assert.equal(await readFile(path(old), 'utf8'), original);
assert.equal(locks, 0);
checkpoints.set(sid, { stale: true });
await assert.rejects(transfer(ctx, { ...req, transaction: undefined }), /protocol/);
await transfer(ctx, req);
await recoverTransfers(ctx);
assert.equal((await current()).header.cwd, dest);
assert.equal(JSON.parse(await readFile(journal)).ready, true);
await assert.rejects(settle(ctx, { ...req, transaction: req.transaction.replace(/1$/, '2'), commit: true }), /changed/);
await settle(ctx, { ...req, commit: false });
assert.equal(await readFile(path(old), 'utf8'), original);
assert.deepEqual(prior.sessionIds, [sid]);
assert.deepEqual(target.sessionIds, []);
for (const section of ['moving', 'bindings', 'origins'])
  await assert.rejects(stat(join(home, section, sid + '.json')), { code: 'ENOENT' });
assert.equal(locks, 0);
// 0.4 enforces exclusive ownership, even when both main directories are the same.
const modern = {
  a: { ...prior, defaultEnvironmentId: 'ea' },
  b: { ...target, defaultEnvironmentId: 'eb' },
  get(id) { return this[id]; },
  resolveBySession(id) { return [this.a, this.b].find(w => w.sessionIds.includes(id)); },
  indexHeaders([h]) { indexed = h.cwd; },
  environments: { ea: old, eb: dest, mainDirectory(id) { return this[id]; } },
};
for (const workspace of [modern.a, modern.b]) {
  delete workspace.path;
  const attach = workspace.attachSession;
  workspace.attachSession = async function(id) {
    assert.ok(!modern.resolveBySession(id), 'another workspace still owns this session');
    await attach.call(this, id);
  };
}
const modernCtx = { get: k => k === 'workspaceRegistry' ? modern : ctx.get(k) };
assert.ok(canMoveHistory(persistence, modern));
assert.ok(canMoveHistory(persistence, registry));
assert.ok(!canMoveHistory(persistence, { indexHeaders() {} }));
assert.ok(!canMoveHistory(persistence, { ...modern, indexHeaders: null }));
assert.ok(!canMoveHistory({ locate() {} }, modern));
for (const directory of [dest, old]) {
  modern.environments.eb = directory;
  const move = { ...req, path: directory };
  fault = 'attach';
  await assert.rejects(transfer(modernCtx, move), /attach/);
  assert.equal(modern.resolveBySession(sid), modern.a);
  assert.equal(await readFile(path(old), 'utf8'), original);
  assert.equal(indexed, old);
  await assert.rejects(stat(journal), { code: 'ENOENT' });
  fault = '';
  await transfer(modernCtx, move);
  assert.equal(modern.resolveBySession(sid), modern.b);
  assert.equal((await current()).header.cwd, directory);
  assert.equal(indexed, directory);
  await settle(modernCtx, { ...move, commit: false });
  assert.equal(modern.resolveBySession(sid), modern.a);
  assert.deepEqual(modern.b.sessionIds, []);
  assert.equal(await readFile(path(old), 'utf8'), original);
  assert.equal(locks, 0);
}
// Registration must not put a new or resumed session in the first workspace
// returned by a directory lookup when a more specific owner is available.
{
  const { apply } = await import('../plugin/scripts/dsh-workspaces.mjs');
  const pending = join(home, 'pending'), session = 'session-shared';
  await mkdir(pending, { recursive: true });
  modern.resolveByPath = () => modern.a;
  modern.b.attachSession = async id => modern.b.sessionIds.push(id);
  for (const [resume, target] of [[false, 'b'], [true, 'a'], [true, 'b']]) {
    if (resume && target === 'b') await modern.b.detachSession(session);
    await writeFile(join(pending, session + '.json'), JSON.stringify({
      session, cwd: old, title: 'Shared', group: 'existing', target, resume,
    }));
    let cleanup;
    await apply({
      workspaceRegistry: modern, emit() {}, effect(fn) { cleanup = fn(); },
      sessionController: { list: async () => ({ items: [{ sessionId: session, cwd: old, title: 'Shared' }] }) },
    });
    cleanup();
    assert.deepEqual(modern.b.sessionIds, [session]);
    assert.equal(JSON.parse(await readFile(join(home, 'origins', session + '.json'))).target, 'b');
    await assert.rejects(stat(join(pending, session + '.json')), { code: 'ENOENT' });
  }
}
req.transaction = req.transaction.replace(/1$/, '3');
await transfer(ctx, req);
await settle(ctx, { ...req, commit: true });
await settle(ctx, { ...req, commit: true });
await assert.rejects(stat(journal), { code: 'ENOENT' });
assert.deepEqual([...checkpoints.keys()], ['other']);
const moved = await current();
assert.equal(moved.inheritedEventCount, 1);
assert.deepEqual(moved.events[0], events[0]);
assert.equal(moved.events[1].data.cwd, old);
assert.equal(indexed, dest);
assert.deepEqual(prior.sessionIds, []);
assert.deepEqual(target.sessionIds, [sid]);
const agent = { id: sid, session: { header: moved.header } };
await writeFile(join(dest, 'AGENTS.md'), 'example');
await writeFile(join(dest, 'CLAUDE.md'), ' example ');
await writeFile(join(dest, 'CLAUDE.local.md'), 'private');
const saved = JSON.parse(await readFile(join(home, 'bindings', sid + '.json')));
const wd = { get: () => old };
const shared = '[AGENTS.md]\nexample\n\n[CLAUDE.local.md]\nprivate';
assert.equal(await sharedInstructions(agent, wd), shared);
assert.equal(await sharedInstructions(agent, wd, { ...saved, localFiles: false }), shared);
assert.equal(await sharedInstructions(agent, wd, { ...saved, skipLocal: true }), '[AGENTS.md]\nexample');
await writeFile(join(old, 'AGENTS.md'), 'example');
assert.equal(await sharedInstructions(agent, wd), '[CLAUDE.local.md]\nprivate');
await writeFile(join(old, 'CLAUDE.local.md'), 'private');
assert.equal(await sharedInstructions(agent, wd), undefined);
await assert.rejects(sharedInstructions(agent, { get: () => dest }), /worktree changed/);

// Original Monitor registrations may predate shared instructions. The verified
// header and checkout are sufficient to repair them without changing cwd.
const file = join(home, 'bindings', sid + '.json');
await writeFile(file, JSON.stringify({ ...saved, shared: undefined, nativeOrigin: undefined }));
assert.equal((await reconcileBinding(agent, wd)).shared, dest);
await writeFile(file, JSON.stringify({ ...saved, nativeOrigin: old, shared: old, workspaceId: 'stale' }));
const fixed = await reconcileBinding(agent, wd);
assert.equal(fixed.shared, dest);
assert.equal(fixed.nativeOrigin, dest);
assert.equal(fixed.workspaceId, undefined);
assert.equal(fixed.dir, old);
await assert.rejects(reconcileBinding(agent, { get: () => dest }), /worktree changed/);
const detached = { ...saved, memoryOnly: true, shared: old, skipLocal: true };
await writeFile(file, JSON.stringify(detached));
assert.deepEqual(await reconcileBinding(agent, wd), detached);
const alt = join(root, 'alternate');
await mkdir(alt);
const override = { ...saved, memoryOnly: true, shared: undefined, sourceIdentity: await identity(alt) };
await writeFile(file, JSON.stringify(override));
assert.equal((await reconcileBinding(agent, wd)).shared, alt);
const foreign = { ...agent, id: 'session-not-monitored' };
assert.equal(await reconcileBinding(foreign, wd), undefined);
await assert.rejects(stat(join(home, 'bindings', foreign.id + '.json')), { code: 'ENOENT' });

// A failed persistent directory change must restore the original guard
// and registration, even when the in-memory directory has already changed.
{
  const { runNative, installGuard } = await import('../plugin/scripts/dsh-session.mjs');
  const checkout = join(root, 'worktrees', 'a'.repeat(24));
  const git = 'gitdir: ' + join(old, '.git', 'worktrees', 'example');
  await mkdir(checkout, { recursive: true });
  await writeFile(join(checkout, '.git'), git);
  const marker = join(home, 'origins', sid + '.json');
  const before = await readFile(marker, 'utf8');
  await writeFile(file, JSON.stringify(saved));
  let dir = old, access, flushes = 0;
  const task = { ...agent, session: { ...agent.session, id: sid, snapshotEvents: () => [] }, status: 'idle',
    model: { current: () => ({ provider: 'fixture', model: 'fixture' }), select() {} } };
  const services = {
    sessionController: { agents: { resolveAgent: async () => ({ agent: task }) } },
    agentPresets: { presetForSession: () => 'standard' },
    llm: { resolveModelInfo: async () => ({}) },
    sandboxPolicy: { overrideOf: () => 'workspace-write' },
    permissionPresets: { current: () => 'workspace-write' },
    workingDirectory: {
      get: () => dir,
      set: async (a, path) => { dir = await access({ agent: a, path }, async () => path); },
      ensure: async a => access({ agent: a, path: dir }, async () => dir),
    },
    sessions: { flush: async () => {
      // Fail the first directory flush, after the separate access check has completed.
      if (!flushes && dir === old) return;
      if (++flushes === 1) throw Error('flush failed');
    } },
  };
  const host = {
    get: key => services[key],
    on: (key, callback) => { if (key === 'working-directory/access') access = callback; },
  };
  installGuard(host);
  const run = overrides => runNative(host, {
    session: sid, origin: dest, cwd: checkout, worktree: true, action: 'run', request: 'write',
    attempt: 'test', sandbox: 'workspace-write',
    checkoutSwitch: { source: old, repo: old, target: checkout, git }, ...overrides,
  }, () => {}, new AbortController().signal);
  await assert.rejects(run({ checkoutSwitch: undefined }), /worktree changed/);
  await assert.rejects(run({ sandbox: 'read-only' }), /Unverified/);
  await assert.rejects(run({ origin: alt }), /Unverified/);
  await assert.rejects(run({}), /flush failed/);
  assert.equal(flushes, 2);
  assert.equal(dir, old);
  assert.equal(await readFile(marker, 'utf8'), before);
  assert.deepEqual(JSON.parse(await readFile(file)), saved);
  await assert.rejects(services.workingDirectory.set(task, checkout), /worktree changed/);
}
