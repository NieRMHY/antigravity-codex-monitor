import assert from 'node:assert/strict';
import { installRemote, projectWorkspaces } from '../plugin/scripts/monitor-view/remote.mjs';

const workspace = (workspaceId, ...sessionIds) => ({
  workspaceId,
  title: 'same name',
  path: '/' + workspaceId,
  sessionIds,
});
const main = workspace('main', 'native');
const one = workspace('worktree-1', 's1');
const two = workspace('worktree-2', 's2');
const raw = { items: [one, two, main], archivedSessionIds: ['s1'], pinnedSessionIds: ['s2'] };
const assignments = { s1: { target: 'main' }, s2: { target: 'main' } };
const grouped = { ...raw, items: [workspace('main', 'native', 's1', 's2')] };
const guest = { principal: { kind: 'guest' }, id: 'visitor' };
const owner = { principal: { kind: 'owner' }, id: 'host' };
const browserPeer = { principal: { kind: 'owner' }, id: 'local' };
const signal = () => AbortSignal.timeout(3500);

function fixture() {
  let map = assignments;
  let lists = 0,
    active = 0;
  class Controller {
    async *follow(stop) {
      ++active;
      const target = this.ctx.invocation.peer;
      try {
        yield { type: 'baseline', value: target.value ?? raw };
        while (!stop.aborted) {
          const event = await new Promise((resolve) => {
            const clear = () => resolve();
            if (stop.aborted) return clear();
            target.notify = (frame) => {
              stop.removeEventListener('abort', clear);
              resolve(frame);
            };
            stop.addEventListener('abort', clear, { once: true });
          });
          if (event) yield event;
        }
      } finally {
        --active;
      }
    }
  }
  const ctl = new Controller();
  const ctx = {
    get: (name) => (name === 'connection' ? { browserPeer } : ctl),
    sessionController: {
      list: async () => {
        lists++;
        return {
          items: [
            { sessionId: 'orphan' },
            { sessionId: 'child', origin: 'subagent' },
            { sessionId: 'blank', blank: true },
          ],
        };
      },
    },
  };
  const read = async () => map;
  const original = ctl.follow;
  const hook = installRemote(ctx, read, new Set(['page']));
  assert.ok(hook);
  assert.equal(installRemote(ctx, read), undefined);
  return {
    hook,
    ctl,
    original,
    set: (v) => {
      map = v;
    },
    get lists() {
      return lists;
    },
    get active() {
      return active;
    },
    open(peer, stop = signal()) {
      const instance = Object.create(ctl);
      instance.ctx = { invocation: { peer } };
      return instance.follow(stop);
    },
  };
}
const cases = {
  membership() {
    const copy = structuredClone(raw);
    assert.deepEqual(projectWorkspaces(raw, assignments), grouped);
    assert.deepEqual(raw, copy);
    const mixed = workspace('worktree-1', 's1', 'other');
    const empty = workspace('empty');
    const custom = workspace('custom', 'manual');
    const value = { ...raw, items: [mixed, two, main, empty, custom] };
    assert.deepEqual(
      projectWorkspaces(value, { ...assignments, manual: { label: 'Custom', target: 'main' } }).items,
      [workspace('worktree-1', 'other'), ...grouped.items, empty, custom],
    );
    assert.equal(projectWorkspaces(raw, { s1: { target: 'gone' } }), raw);
    assert.equal(projectWorkspaces(raw, { native: { target: 'main' } }), raw);
    assert.deepEqual(projectWorkspaces({ ...raw, items: [one] }, assignments).items, [one]);
  },
  async refresh() {
    const f = fixture();
    f.set({});
    const peer = { ...owner };
    const feed = f.open(peer);
    assert.deepEqual((await feed.next()).value, { type: 'baseline', value: raw });
    let next = feed.next();
    f.set(assignments);
    f.hook.refresh(true);
    assert.deepEqual((await next).value, { type: 'replace', value: grouped });
    next = feed.next();
    peer.value = { ...raw, items: [one, two, main, workspace('other')] };
    peer.notify({ type: 'upsert', workspace: workspace('other') });
    assert.deepEqual((await next).value.value.items, [...grouped.items, workspace('other')]);
    next = feed.next();
    peer.value = { ...raw, items: [one, two] };
    peer.notify({ type: 'remove', workspaceId: 'main' });
    assert.deepEqual((await next).value.value.items, [one, two]);
    await feed.return();
    assert.equal(f.active, 0);
    const reconnect = f.open(owner);
    assert.deepEqual((await reconnect.next()).value, { type: 'baseline', value: grouped });
    await reconnect.return();
    f.hook.dispose();
    assert.equal(f.ctl.follow, f.original);
  },
  async grants() {
    const f = fixture();
    const peer = { ...guest, value: { items: [one, main] } };
    const feed = f.open(peer);
    assert.deepEqual((await feed.next()).value.value.items, [workspace('main', 'native', 's1')]);
    const other = f.open(owner);
    assert.deepEqual((await other.next()).value.value, grouped);
    for (const items of [[one], [], [main]]) {
      const next = feed.next();
      peer.value = { items };
      f.hook.refresh(false);
      assert.deepEqual((await next).value, { type: 'replace', value: { items } });
    }
    assert.equal(f.lists, 0);
    await feed.return();
    await other.return();
    assert.equal(f.active, 0);
    f.hook.dispose();
  },
  async unassigned() {
    const f = fixture();
    f.set({
      ...assignments,
      orphan: { target: 'main' },
      blank: { target: 'main' },
      ghost: { target: 'main' },
      child: { target: 'main' },
    });
    const feed = f.open(owner);
    assert.deepEqual((await feed.next()).value.value.items, [
      workspace('main', 'native', 's1', 's2', 'orphan'),
    ]);
    await feed.return();
    const visitor = f.open(guest);
    assert.deepEqual((await visitor.next()).value.value, grouped);
    await visitor.return();
    assert.equal(f.lists, 1);
    f.hook.dispose();
  },
  async lifecycle() {
    const f = fixture();
    for (const peer of [browserPeer, { ...owner, id: 'page' }]) {
      const local = f.open(peer);
      assert.deepEqual((await local.next()).value.value, raw);
      await local.return();
    }
    const abort = new AbortController();
    const feed = f.open(owner, abort.signal);
    await feed.next();
    const pending = feed.next();
    abort.abort();
    assert.ok((await pending).done);
    assert.equal(f.active, 0);
    const existing = f.open(owner);
    await existing.next();
    const next = existing.next();
    f.hook.dispose();
    assert.deepEqual((await next).value, { type: 'replace', value: raw });
    await existing.return();
    const unsupported = {
      follow: async function* (a, b) {
        yield [a, b];
      },
    };
    const original = unsupported.follow;
    assert.equal(
      installRemote({ get: (n) => (n === 'connection' ? { browserPeer } : unsupported) }, async () => ({})),
      undefined,
    );
    assert.equal(unsupported.follow, original);
    const second = fixture();
    const replacement = async function* () {};
    second.ctl.follow = replacement;
    second.hook.dispose();
    assert.equal(second.ctl.follow, replacement);
  },
};
await cases[process.argv[2]]();
