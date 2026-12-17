// A DSH workspace owns its original directory. Only project the list already
// filtered by the caller's workspace/follow invocation, never the registry.
export function projectWorkspaces(value, sources, unassigned = []) {
  if (
    !Array.isArray(value?.items) ||
    !value.items.every((w) => typeof w?.workspaceId === 'string' && Array.isArray(w.sessionIds))
  )
    return value;
  const destinations = new Map(value.items.map((w) => [w.workspaceId, w]));
  const members = new Set(value.items.flatMap((w) => w.sessionIds));
  const additions = new Map();
  const moved = new Set();
  function assign(id, source) {
    const info = sources[id];
    if (!info || info.label || !destinations.has(info.target)) return;
    const target = destinations.get(info.target);
    if (target === source || moved.has(id)) return;
    if (source) moved.add(id);
    if (!additions.has(target)) additions.set(target, new Set());
    additions.get(target).add(id);
  }
  for (const w of value.items) for (const id of w.sessionIds) assign(id, w);
  for (const id of unassigned) if (!members.has(id)) assign(id);
  if (!additions.size) return value;
  const items = [];
  for (const w of value.items) {
    const remaining = w.sessionIds.filter((id) => !moved.has(id));
    const incoming = additions.get(w);
    if (!incoming && remaining.length === w.sessionIds.length) {
      items.push(w);
      continue;
    }
    // Drop only rows emptied by this projection. Mixed and unrelated
    // workspaces, original ordering, pin and archive state stay intact.
    if (remaining.length || incoming) {
      items.push({ ...w, sessionIds: [...new Set([...remaining, ...(incoming || [])])] });
    }
  }
  return { ...value, items };
}

// 2.8.4 could record a project destination without attaching the session to
// any workspace. Only the owner may supplement from the host session list.
async function unassignedSessions(ctx, sources, value, signal) {
  const known = new Set(value.items.flatMap((w) => w.sessionIds));
  const visible = new Set(value.items.map((w) => w.workspaceId));
  const ids = new Set(
    Object.keys(sources).filter(
      (id) => !known.has(id) && !sources[id].label && visible.has(sources[id].target),
    ),
  );
  if (!ids.size || !ctx.sessionController?.list) return [];
  const { items } = await ctx.sessionController.list({}, signal);
  return items
    .filter((s) => ids.has(s.sessionId) && !s.blank && s.origin !== 'subagent' && s.origin !== 'side')
    .map((s) => s.sessionId);
}

const installed = Symbol.for('antigravity-monitor.workspace-follow.v1');

// Wrap the service instance, not its prototype. Each subscription keeps its
// own DSH invocation (including peer and permission policy) on every refresh.
export function installRemote(ctx, snapshot, sidebarPeers = new Set()) {
  const controller = ctx.get('workspaceController');
  const browser = ctx.get('connection')?.browserPeer;
  if (
    !controller ||
    !browser ||
    typeof controller.follow !== 'function' ||
    controller.follow[installed] ||
    typeof AbortSignal.any !== 'function'
  )
    return;
  // Cordis wraps a method on each property read. Capture the unbound
  // implementation so that DSH applies the calling peer's grants, not the
  // plugin installation context. Only adapt the known one-signal protocol.
  const own = () => Object.getOwnPropertyDescriptor(controller, 'follow');
  const descriptor = own();
  const original = (
    descriptor ?? Object.getOwnPropertyDescriptor(Object.getPrototypeOf(controller) ?? {}, 'follow')
  )?.value;
  if (
    typeof original !== 'function' ||
    original[installed] ||
    original.length !== 1 ||
    original.constructor.name !== 'AsyncGeneratorFunction'
  )
    return;
  const subscriptions = new Set();
  let active = true;
  async function* follow(signal, ...rest) {
    const peer = this.ctx?.invocation?.peer;
    if (
      !active ||
      !peer?.principal ||
      peer === browser ||
      sidebarPeers.has(peer.id) ||
      (browser.id && browser.id === peer.id) ||
      !signal?.addEventListener ||
      rest.length
    ) {
      yield* original.call(this, signal, ...rest);
      return;
    }
    const owner = peer.principal.kind === 'owner';
    const sub = { owner };
    subscriptions.add(sub);
    let initial = true;
    let previous;
    try {
      // A replace frame is supported by DSH for permission changes. Do not
      // emit synthetic removes: clients treat those IDs as deleted forever.
      while (!signal.aborted) {
        const reset = new AbortController();
        sub.reset = reset;
        const current = AbortSignal.any([signal, reset.signal]);
        let restart = false;
        try {
          let sources = {};
          if (active) {
            try {
              sources = await snapshot();
            } catch {
              // Read failures must not prevent access to native workspaces.
            }
          }
          if (current.aborted) continue;
          let grouped = false;
          let first = true;
          for await (const frame of original.call(this, current)) {
            if (current.aborted) break;
            if (first && (frame?.type !== 'baseline' || !Array.isArray(frame.value?.items))) {
              // Unknown protocol: pass through the original generation.
              subscriptions.delete(sub);
              yield frame;
              first = false;
              initial = false;
              continue;
            }
            if (!first) {
              if (grouped) {
                // An upsert, removal or reorder can affect several groups.
                // Resubscribe to obtain a fresh, permission-checked snapshot.
                restart = true;
                break;
              }
              previous = undefined;
              yield frame;
              continue;
            }
            first = false;
            let value = frame.value;
            try {
              const extras = owner
                ? await unassignedSessions(ctx, sources, value, current).catch(() => [])
                : [];
              value = projectWorkspaces(value, sources, extras);
            } catch {
              // A newer DSH frame shape must not make the workspace list inaccessible.
            }
            if (current.aborted) break;
            grouped = value !== frame.value || Object.values(sources).some((s) => s?.target && !s.label);
            const signature = JSON.stringify(value);
            if (initial || signature !== previous) {
              yield { ...frame, type: initial ? 'baseline' : 'replace', value };
              initial = false;
              previous = signature;
            }
          }
        } catch (error) {
          if (!current.aborted) throw error;
        }
        if (!reset.signal.aborted && !restart) return;
      }
    } finally {
      subscriptions.delete(sub);
    }
  }
  follow[installed] = true;
  try {
    controller.follow = follow;
    if (own()?.value !== follow) return;
  } catch {
    return;
  }
  function refresh(changed) {
    // Guest access can change without a workspace mutation.
    for (const sub of subscriptions) if (changed || !sub.owner) sub.reset?.abort();
  }
  function dispose() {
    active = false;
    if (own()?.value === follow) {
      if (descriptor) Object.defineProperty(controller, 'follow', descriptor);
      else delete controller.follow;
    }
    refresh(true);
    subscriptions.clear();
  }
  return { refresh, dispose };
}
