// DSH 0.3 defaults to a fixed 64K reserve and summary output cap.
// A gateway can advertise much less. Use a per-call receiver so unrelated
// sessions and explicit DSH policies always retain their own configuration.
const DEFAULT_RESERVE = 65536;
const baseEngine = Symbol('native.engine');
const guard = Symbol('monitor.compaction');
const noop = () => {};

export function boundedConfig(config, info, requested) {
  const window = info?.context?.contextWindow;
  const output = info?.defaultMaxTokens;
  if (!Number.isSafeInteger(window) || !Number.isSafeInteger(output) || output < 1 || output >= window)
    return config;
  const available = window - (requested ?? output);
  if (!Number.isSafeInteger(available) || available < 2 || available > window) return config;
  const maxTokens =
    config.maxTokens === DEFAULT_RESERVE ? Math.min(output, DEFAULT_RESERVE) : config.maxTokens;
  // Preserve native headroom unless there is no room left for history.
  const retain = config.retainTokens ?? Math.floor(available * config.retainRatio);
  const headroomTokens =
    config.headroomTokens === DEFAULT_RESERVE && available - DEFAULT_RESERVE <= retain
      ? Math.min(DEFAULT_RESERVE, Math.ceil(available / 4))
      : config.headroomTokens;
  if (headroomTokens === config.headroomTokens && maxTokens === config.maxTokens) return config;
  return { ...config, headroomTokens, maxTokens };
}

async function receiver(engine, target, signal, llm) {
  const config = engine.config;
  if (!target?.provider || !target.model) return engine;
  const policy = config.modelPolicies.find((p) => p.provider === target.provider && p.model === target.model);
  if (policy || config.summarizationProvider || config.summarizationModel) return engine;
  let info;
  try {
    info = await llm.resolveModelInfo(target.provider, target.model, signal);
  } catch {
    signal?.throwIfAborted();
    return engine;
  }
  const bounded = boundedConfig(config, info, target.maxTokens);
  // A custom provider ID can hide Magpie's name. Only intervene for other
  // providers when the native reserve makes their window unusable.
  if (!/magpie/i.test(target.provider) && bounded.headroomTokens === config.headroomTokens) return engine;
  return bounded === config
    ? engine
    : Object.create(engine, { config: { value: bounded }, [baseEngine]: { value: engine } });
}

export function scopeCompaction(ctx, agent, target, info) {
  const id = agent.session.id;
  const llm = ctx.get('llm');
  const engine = ctx.get('agentPresets')?.serviceFor?.(agent, 'compaction') ?? ctx.get('compaction');
  if (
    !engine ||
    !Array.isArray(engine.config?.modelPolicies) ||
    !engine.answeredRoute ||
    !llm?.resolveModelInfo
  )
    return noop;
  if (
    target &&
    !/magpie/i.test(target.provider) &&
    !/magpie/i.test(agent.session.requestHeader()?.config?.provider) &&
    boundedConfig(engine.config, info).headroomTokens === engine.config.headroomTokens
  )
    return noop;
  const prop = (key) => Object.getOwnPropertyDescriptor(engine, key);
  let state = prop('summarize')?.value?.[guard];
  if (!state) {
    // Adapt only the known native API. Leave alternate compaction engines alone.
    const proto = Object.getPrototypeOf(engine);
    const pressure = proto?.compactPressure,
      summary = proto?.summarize;
    if (
      prop('compactPressure') ||
      prop('summarize') ||
      typeof pressure !== 'function' ||
      pressure.length !== 4 ||
      typeof summary !== 'function' ||
      summary.length !== 3 ||
      !Object.isExtensible(engine)
    )
      return noop;
    const sessions = new Set();
    async function compactPressure(agent, header, signal, required) {
      const self = sessions.has(agent.session.id) ? await receiver(this, header.config, signal, llm) : this;
      return pressure.call(self, agent, header, signal, required);
    }
    async function summarize(input, agent, signal) {
      if (!sessions.has(agent.session.id)) return summary.call(this, input, agent, signal);
      // A switch can compact via the previous model. Price that response
      // independently of the destination's pressure budget.
      const route =
        (await this.answeredRoute).stateOf(agent.session) ??
        agent.session.requestHeader()?.config ??
        agent.options;
      return summary.call(await receiver(this[baseEngine] ?? this, route, signal, llm), input, agent, signal);
    }
    state = { sessions, compactPressure, summarize };
    summarize[guard] = state;
    Object.defineProperties(engine, {
      compactPressure: { configurable: true, writable: true, value: compactPressure },
      summarize: { configurable: true, writable: true, value: summarize },
    });
  }
  state.sessions.add(id);
  return () => {
    state.sessions.delete(id);
    if (state.sessions.size) return;
    for (const key of ['compactPressure', 'summarize'])
      if (prop(key)?.value === state[key]) delete engine[key];
  };
}

// DSH can return an uncommitted prompt to the inbox if model-switch
// compaction fails. Retire only that exact occurrence, never a human reply.
export async function withdrawRejected(controller, agent, request, previous, target) {
  const matches = (m) => m.source?.kind === 'user' && m.source.rpcId === request;
  const item = agent.inbox.nextTurn.find(matches);
  if (
    !item?.id ||
    agent.status !== 'idle' ||
    agent.session.snapshotEvents(0).some((e) => e.type === 'user/message' && matches(e.data))
  )
    return false;
  if (controller?.updateQueue) {
    const result = await controller.updateQueue({
      sessionId: agent.session.id,
      itemId: item.id,
      action: { kind: 'remove' },
    });
    if (!result?.accepted) return false;
  } else if (!controller && agent.inbox.remove) {
    agent.inbox.remove(item.id);
  } else return false;
  if (agent.inbox.nextTurn.some(matches) || agent.inbox.nextStep.some(matches)) return false;
  const current = agent.model.current();
  if (
    agent.status === 'idle' &&
    !agent.inbox.nextTurn.length &&
    !agent.inbox.nextStep.length &&
    current?.provider === target.provider &&
    current?.model === target.model &&
    current?.reasoningEffort === target.reasoningEffort &&
    previous?.provider &&
    previous?.model
  )
    agent.model.select(previous);
  return true;
}
