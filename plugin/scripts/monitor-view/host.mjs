import { installRemote } from './remote.mjs';
import { startBridge } from './bridge.mjs';
import { readFile, readdir, stat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { apply as groupSessions } from '../dsh-workspaces.mjs';

export const inject = ['workspaceRegistry', 'sessionController'];
export async function apply(ctx) {
  const dir = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'antigravity-monitor', 'origins');
  let cache;
  // The DSH web/desktop client already renders the project view and lets
  // users switch to raw membership. Its login peer is separate from the
  // in-process browserPeer used by the connection service.
  const sidebarPeers = new Set();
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
              const { conversation, dispatch, chat, target, label } = JSON.parse(
                await readFile(join(dir, name), 'utf8'),
              );
              data[name.slice(0, -5)] = { conversation, dispatch, chat, target, label };
            } catch {} // deletion or atomic replacement
          }),
        );
      }
    }
    cache = { stamp, data };
    return data;
  }
  ctx.inject(['webServer'], (scope) => {
    scope.on?.('webserver/index-inject', (_table, peer) => {
      if (peer?.principal?.kind !== 'owner' || !peer.id || sidebarPeers.has(peer.id)) return;
      sidebarPeers.add(peer.id);
      peer.signal?.addEventListener('abort', () => sidebarPeers.delete(peer.id), { once: true });
    });
    scope.effect(() =>
      scope.webServer.register({
        path: '/monitor/project-view-v1',
        kind: 'exact',
        auth: 'required',
        async resource(_request, peer) {
          const principal = peer?.principal;
          if (!principal) return new Response(null, { status: 403 });
          let sources = await snapshot();
          if (principal.kind !== 'owner') {
            const access = scope.get('remoteAccess');
            if (!access?.snapshotFor) return new Response(null, { status: 403 });
            const grants = access.snapshotFor(principal).grants || [];
            const allowed = (kind, id) =>
              grants.some(
                (g) =>
                  g.resource.kind === kind &&
                  g.resource.id === id &&
                  g.actions.some((name) => /(?:^|[.:/])(?:list|read|events|follow|projections)$/.test(name)),
              );
            sources = Object.fromEntries(
              Object.entries(sources)
                .filter(([id, v]) => allowed('session', id) && v.target && allowed('workspace', v.target))
                .map(([id, v]) => [id, { target: v.target }]),
            );
          }
          const assignments = Object.entries(sources)
            .filter(([, v]) => v.target)
            .map(([id, v]) => [id, v.target]);
          return Response.json({ sources, assignments }, { headers: { 'Cache-Control': 'no-store' } });
        },
      }),
    );
  });
  let remote;
  if (ctx.get)
    ctx.inject(['workspaceController', 'connection'], (scope) => {
      scope.effect(() => {
        const hook = installRemote(scope, snapshot, sidebarPeers);
        remote = hook;
        return () => {
          if (remote === hook) remote = undefined;
          hook?.dispose();
        };
      });
    });
  let last;
  await groupSessions(ctx, async (changed) => {
    if (changed) cache = undefined;
    if (!remote) return;
    const stamp = await revision();
    remote.refresh(changed || stamp !== last);
    last = stamp;
  });
  // Preset discovery must run after the Cordis loader settles.
  if (ctx.get?.('loader'))
    void ctx
      .get('loader')
      .await()
      .then(() => startBridge(ctx))
      .catch((e) => console.warn('Monitor bridge', String(e)));
}
