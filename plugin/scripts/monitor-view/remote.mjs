// Leave workspaceController.follow and native membership entirely to DSH.
// Guest badges require both grants against the current native workspace.
// Never send conversation names, former groups or paths to a guest.
export function visibleBadges(ctx, principal, sources) {
  if (principal.kind === 'owner') return sources;
  const access = ctx.get('remoteAccess');
  const registry = ctx.get('workspaceRegistry');
  if (!access?.snapshotFor || !registry?.list) return null;
  const grants = access.snapshotFor(principal)?.grants || [];
  const sessions = new Set(), workspaces = new Set();
  for (const grant of grants) {
    if (!grant.actions?.some(name => /(?:^|[.:/])(?:list|read|events|follow|projections)$/.test(name))) continue;
    if (grant.resource.kind === 'session') sessions.add(grant.resource.id);
    if (grant.resource.kind === 'workspace') workspaces.add(grant.resource.id);
  }
  const result = {};
  for (const workspace of registry.list()) {
    if (!workspaces.has(workspace.id)) continue;
    for (const id of workspace.sessionIds) {
      if (sessions.has(id) && sources[id]) result[id] = {};
    }
  }
  return result;
}
