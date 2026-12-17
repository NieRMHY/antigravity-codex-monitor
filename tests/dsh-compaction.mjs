import assert from 'node:assert/strict';
import { boundedConfig, scopeCompaction, withdrawRejected } from '../plugin/scripts/dsh-compaction.mjs';
const config = Object.freeze({
  maxTokens: 65536,
  headroomTokens: 65536,
  retainRatio: 0.16,
  modelPolicies: [],
});
const info = (contextWindow = 32768, defaultMaxTokens = 8192) => ({
  context: { contextWindow },
  defaultMaxTokens,
});
const route = { provider: 'dsh-magpie-connect', model: 'group/qa' };
function session(id, answered = route) {
  return { session: { id, answered, requestHeader: () => ({ config: answered }) } };
}
class Engine {
  config = config;
  answeredRoute = Promise.resolve({ stateOf: (s) => s.answered });
  async compactPressure(agent, header, signal, required) {
    return [this.config.headroomTokens, await this.summarize({}, agent, signal)];
  }
  async summarize(input, agent, signal) {
    return this.config.maxTokens;
  }
}
function fixture() {
  const engine = new Engine();
  const llm = {
    async resolveModelInfo(provider, model) {
      if (model === 'group/offline') throw Error('offline');
      return model === 'group/narrow' ? info(65537, 4096) : info();
    },
  };
  const ctx = { get: (key) => (key === 'llm' ? llm : { serviceFor: () => engine }) };
  return { ctx, engine };
}
const cases = {
  bounds() {
    assert.equal(boundedConfig(config, info()).maxTokens, 8192);
    assert.equal(boundedConfig(config, info()).headroomTokens, 6144);
    assert.equal(boundedConfig(config, info(131072)).headroomTokens, 65536);
    assert.equal(boundedConfig(config, info(80000)).headroomTokens, 17952);
    for (const data of [null, {}, info(0), info(32768, 0), info(2048, 8192)])
      assert.equal(boundedConfig(config, data), config);
    const custom = { ...config, headroomTokens: 1024, maxTokens: 2048 };
    assert.equal(boundedConfig(custom, info()), custom);
  },
  async isolation() {
    const { ctx, engine } = fixture();
    const first = session('a'),
      next = session('b', { ...route, model: 'group/narrow' }),
      human = session('manual');
    const reset = scopeCompaction(ctx, first),
      other = scopeCompaction(ctx, next);
    assert.deepEqual(
      await Promise.all([first, next, human].map((a) => engine.summarize({}, a))),
      [8192, 4096, 65536],
    );
    // A switch to the smaller output model summarizes with the previous model.
    assert.deepEqual(await engine.compactPressure(first, { config: next.session.answered }), [15361, 8192]);
    assert.equal(engine.config, config);
    reset();
    assert.equal(await engine.summarize({}, first), 65536);
    assert.equal(await engine.summarize({}, next), 4096);
    other();
    assert.equal(engine.summarize, Engine.prototype.summarize);
    assert.equal(engine.compactPressure, Engine.prototype.compactPressure);
  },
  async policies() {
    const { ctx, engine } = fixture();
    const a = session('a');
    engine.config = { ...config, modelPolicies: [{ ...route, maxTokens: 1111 }] };
    const stop = scopeCompaction(ctx, a);
    // The native implementation resolves any explicit per-model overrides.
    assert.equal(await engine.summarize({}, a), 65536);
    engine.config = { ...config, summarizationProvider: 'other', summarizationModel: 'other' };
    assert.equal(await engine.summarize({}, a), 65536);
    engine.config = config;
    a.session.answered = { ...route, model: 'group/offline' };
    assert.equal(await engine.summarize({}, a), 65536);
    a.session.answered = { ...route, provider: 'unrelated' };
    assert.equal(await engine.summarize({}, a), 8192);
    stop();
  },
  async rejected() {
    const human = { id: 'human', source: { kind: 'user', rpcId: 'manual' } };
    const task = { id: 'task', source: { kind: 'user', rpcId: 'own' } };
    const queue = [human, task];
    const a = session('one');
    a.status = 'idle';
    a.session.snapshotEvents = () => [];
    a.inbox = {
      nextTurn: queue,
      nextStep: [],
      remove: (id) =>
        queue.splice(
          queue.findIndex((item) => item.id === id),
          1,
        ),
    };
    a.model = { current: () => route, select: () => assert.fail('must preserve manual selection') };
    assert.equal(await withdrawRejected(null, a, 'unknown', route, route), false);
    a.session.snapshotEvents = () => [{ type: 'user/message', data: task }];
    assert.equal(await withdrawRejected(null, a, 'own', route, route), false);
    a.session.snapshotEvents = () => [];
    assert.equal(await withdrawRejected(null, a, 'own', route, route), true);
    assert.deepEqual(queue, [human]);
  },
};
await cases[process.argv[2]]();
