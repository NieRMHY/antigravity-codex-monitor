// Faults after wd.set must leave both the physical session and its bindings unchanged.
import assert from 'node:assert/strict';
import { mkdir, mkdtemp, writeFile, readFile, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const root = await realpath(await mkdtemp(join(process.env.DSH_HOME || tmpdir(), 'monitor-access-')));
process.env.DSH_HOME = root;
const { awaitResumeSlot, capabilities, home, identity, runNative, applyAccess } = await import('../plugin/scripts/dsh-session.mjs');
const source = join(root, 'repo');
const target = join(root, 'worktrees', 'a'.repeat(24));
const git = 'gitdir: ' + join(source, '.git', 'worktrees', 'fixture');
for (const dir of [source, target, join(home,'bindings'), join(home,'origins')])
  await mkdir(dir, { recursive: true });
await writeFile(join(target, '.git'), git);
const id = 'session-rollback';
const initial = await identity(source);
const file = join(home, 'bindings', id + '.json');
const marker = join(home, 'origins', id + '.json');
const prior = { ...initial, nativeOrigin: source, shared: source, skipLocal: true };
const origin = { checkout: initial, native: true, dispatch: 'earlier' };
await writeFile(file, JSON.stringify(prior));
await writeFile(marker, JSON.stringify(origin));

let cwd = source, mode = 'read-only', policy = 'never', fault = 'late', moves = [];
const session = {
  id, header: { cwd: source }, snapshotEvents: () => [],
  append(type, data) {
    if (fault === 'ignored') return;
    if (type === 'sandbox/mode') mode = data.mode;
    if (type === 'approval/policy') policy = data.policy;
  },
};
const agent = { id, session, status: 'idle',
  model: { current: () => ({ provider: 'fixture', model: 'fixture' }), select() {} } };
const services = {
  sessionController: { agents: { resolveAgent: async () => ({ agent }) } },
  agentPresets: { presetForSession: () => 'standard', list: () => [] },
  sessions: { flush() {} },
  workingDirectory: {
    get: () => cwd,
    async set(_, path) { moves.push(path); cwd = path; },
    async ensure() {
      if (fault === 'late' && cwd === target && JSON.parse(await readFile(file)).dir === target)
        throw Error('injected after binding');
      return cwd;
    },
  },
  llm: { resolveModelInfo: async () => ({}) },
  sandboxPolicy: { overrideOf: () => mode },
  approval: { overrideOf: () => policy },
  permissionPresets: {
    names: ['workspace-write'],
    resolve(name) { assert.equal(name, 'workspace-write'); return { sandbox: name }; },
    set(_, name) { mode = name; policy = 'ask'; },
    current: () => mode === 'read-only' ? 'custom' : mode,
  },
};
const ctx = { get: key => services[key] };
const request = { action: 'run', request: 'test', session: id, attempt: 'one', cwd: target, origin: source,
  sandbox: 'workspace-write', permission: 'workspace-write', worktree: true,
  checkoutSwitch: { source, repo: source, target, git } };
const sent = [];
function submit(req) {
  return runNative(ctx, req, row => sent.push(row), new AbortController().signal);
}
const waiter = new AbortController();
const active = {session: {id}, status: 'running', inbox: {nextTurn: [], nextStep: []}};
await assert.rejects(awaitResumeSlot(active, waiter.signal, 35), /Session busy.*No prompt/);
const interrupted = awaitResumeSlot(active, waiter.signal);
waiter.abort();
await assert.rejects(interrupted, {name: 'AbortError'});
assert.equal(active.status, 'running');
active.status = 'idle';
active.inbox.nextTurn.push('not ours');
await assert.rejects(awaitResumeSlot(active, new AbortController().signal, 20), /timed out/);
assert.equal(active.inbox.nextTurn.shift(), 'not ours');
active.inbox.nextStep.push({source:{kind:'working-directory'}});
await awaitResumeSlot(active, new AbortController().signal,100);
assert.equal(active.inbox.nextStep.length,1);
assert.deepEqual((await capabilities(ctx)).permissions, ['read-only', 'workspace-write']);
// An imported session waits for its scheduled turn, without gaining preset-switch access.
agent.status = 'running';
services.agents = new Map([[id, agent]]);
services.agentPresets.recompose = () => assert.fail('Imported session changed preset');
const imported = { ...request, cwd: source, checkoutSwitch: undefined, worktree: false,
  monitorResume: false, agent: 'ptc', automationToken: 'fixture' };
await assert.rejects(submit({ ...imported, goal: {} }), /Session busy/);
await assert.rejects(submit({ ...imported, action: 'compact' }), /Session busy/);
assert.deepEqual(sent, []);
await assert.rejects(runNative(ctx, imported, row => {
  sent.push(row);
  assert.equal(mode, 'read-only');
  assert.deepEqual(moves, []);
  agent.status = 'idle';
}, new AbortController().signal), /preset mismatch/);
assert.deepEqual(sent.splice(0), [{type:'status',status:'waiting_for_idle',sessionId:id,request:'test'}]);
await assert.rejects(submit(request), /injected after binding/);
assert.deepEqual(moves, [target, source]);
assert.equal(cwd, source);
assert.equal(mode, 'read-only');
assert.equal(policy, 'never');
assert.deepEqual(JSON.parse(await readFile(file)), prior);
assert.deepEqual(JSON.parse(await readFile(marker)), origin);
assert.deepEqual(sent, [{type: 'checkout_unchanged', request: 'test', cwd: source}]);

fault = 'ignored';
mode = 'workspace-write';
policy = 'ask';
moves = [];
await assert.rejects(submit({ ...request, permission: 'read-only' }), /sandbox mismatch|policy mismatch/);
assert.deepEqual(moves, []);
assert.equal(sent.some(r => r.type === 'session'), false);
// A resumed writable session with an explicit never override resolves to
// custom in native DSH. A read-only promotion instead uses the write preset.
fault = '';
services.permissionPresets.current = () => mode==='workspace-write'&&policy==='ask' ? mode : 'custom';
policy = 'never';
mode = 'workspace-write';
const unchanged = applyAccess(ctx,session,request);
assert.equal(unchanged(),'custom');
assert.equal(policy,'never');
policy = 'ask';
assert.throws(unchanged,/approval policy changed/);
mode = 'read-only';
policy = 'never';
assert.equal(applyAccess(ctx,session,request)(),'workspace-write');
assert.equal(policy,'ask');
delete services.approval;
assert.deepEqual((await capabilities(ctx)).permissions, ['workspace-write']);
await assert.rejects(submit({ ...request, permission: 'read-only' }), /cannot verify read-only/);
assert.deepEqual(moves, []);
