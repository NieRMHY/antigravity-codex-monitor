// Inspect all registered providers that a headless task can use, without starting a session.
export async function catalog(ctx) {
  await ctx.get('loader')?.await();
  const { provider: defaultProvider, model: defaultModel } = ctx.agentDefaultModel.currentSelection();
  const listedProviders = typeof ctx.llm.listProviders === 'function'
    ? ctx.llm.listProviders().map(item => item.id).filter(Boolean)
    : [];
  const providers = [...new Set([defaultProvider, ...listedProviders].filter(Boolean))];
  const entries = [];
  const seen = new Set();
  const addEntry = (pid, id, displayName) => {
    const key = `${pid}\0${id}`;
    if (!id || seen.has(key) || entries.length >= 256) return;
    seen.add(key);
    entries.push({ pid, id, displayName });
  };
  if (defaultProvider && defaultModel) {
    addEntry(defaultProvider, defaultModel, undefined);
  }
  for (const pid of providers) {
    if (entries.length >= 256) break;
    let listed = [];
    try {
      listed = await ctx.llm.listModels(pid);
    } catch {
      continue;
    }
    for (const item of Array.isArray(listed) ? listed : []) {
      addEntry(pid, item?.id, item?.name || item?.displayName);
      if (entries.length >= 256) break;
    }
  }
  const rows = await Promise.all(entries.map(async ({ pid, id, displayName }) => {
    let info;
    try {
      info = await ctx.llm.resolveModelInfo(pid, id);
    } catch {
      info = undefined;
    }
    const selectable = pid === defaultProvider ? id : `${pid}/${id}`;
    const name = info?.name || info?.displayName || displayName || selectable;
    return {
      provider: pid,
      model: selectable,
      model_id: id,
      displayName: String(name).slice(0, 160),
      configured: pid === defaultProvider && id === defaultModel,
      efforts: info?.reasoning?.efforts?.map(e => e.id) || [],
    };
  }));
  return rows;
}

export function apply(ctx) {
  const exit = ctx.get('appExit');
  void catalog(ctx).then(rows=>{process.stdout.write(JSON.stringify(rows)+'\n');exit(0);}, () => exit(1));
}
