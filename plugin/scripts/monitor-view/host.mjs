import { readFile, readdir, stat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';

export const inject = ['workspaceRegistry', 'sessionController'];
export async function apply(ctx) {
  if (ctx.on && ctx.get?.('loader')) {
    // Native delivery can start while the bridge's dependency graph is still
    // loading. Register both gates synchronously, even before importing it.
    const hooks = new Map();
    const module = import('../dsh-automation.mjs');
    async function ready() {
      const { installAutomation } = await module;
      if (ctx.get('schedule') && ctx.get('agents')) {
        installAutomation(ctx, 'desktop', undefined, hooks);
      }
    }
    for (const name of ['schedule/resolve-agent', 'agent/pre-step']) {
      ctx.on(name, async (value, next) => {
        if (!hooks.has(name)) await ready();
        const handle = hooks.get(name);
        return handle ? handle(value, next) : next();
      }, { prepend: true });
    }
    await ready();
    if (!hooks.size) ctx.inject(['schedule','agents'], ready);
    const { watchSessions } = await import('./sync.mjs');
    await watchSessions(ctx,'desktop');
  }
  const { visibleBadges } = await import('./remote.mjs');
  const { apply: groupSessions } = await import('../dsh-workspaces.mjs');
  const dir = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'antigravity-monitor', 'origins');
  let cache;
  const revision = async () => (await stat(dir, { bigint: true }).catch(() => null))?.mtimeNs || 0n;
  async function snapshot() {
    const stamp = await revision();
    if (cache?.stamp === stamp) return cache.data;
    const data = {};
    if (stamp) {
      const files = (await readdir(dir)).filter((f) => /^session-[\w-]+\.json$/.test(f));
      for (let i = 0; i < files.length; i += 32) {
        await Promise.all(
          files.slice(i, i + 32).map(async (name) => {
            try {
              const { conversation, dispatch, chat, imported, unmanaged } = JSON.parse(
                await readFile(join(dir, name), 'utf8'),
              );
              if (!imported && !unmanaged && conversation && dispatch)
                data[name.slice(0, -5)] = { conversation, dispatch, chat };
            } catch {} // deletion or atomic replacement
          }),
        );
      }
    }
    cache = { stamp, data };
    return data;
  }
  ctx.inject(['webServer'], (scope) => {
    scope.effect(() =>
      scope.webServer.register({
        path: '/monitor/origin-badges-v2',
        kind: 'exact',
        auth: 'required',
        async resource(_request, peer) {
          const principal = peer?.principal;
          if (!principal) return new Response(null, { status: 403 });
          const sources = visibleBadges(scope, principal, await snapshot());
          if (!sources) return new Response(null, { status: 403 });
          return Response.json({ sources }, { headers: { 'Cache-Control': 'no-store' } });
        },
      }),
    );
  });
  await groupSessions(ctx, async (changed) => {
    if (changed) cache = undefined;
  });
  // Preset discovery must run after the Cordis loader settles.
  if (ctx.get?.('loader'))
    void ctx
      .get('loader')
      .await()
      .then(async () => (await import('../dsh-transfer.mjs')).recoverTransfers(ctx))
      .then(async () => (await import('./bridge.mjs')).startBridge(ctx))
      .catch((e) => console.warn('Monitor bridge', String(e)));
}
