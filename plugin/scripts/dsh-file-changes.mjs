// The public headless tool_result drops the typed value. Observe the committed result
// before headless emits its receipt, so the monitor can associate both with one call.
export function apply(ctx) {
  watchChanges(ctx,null,data=>process.stdout.write(JSON.stringify(data)+'\n'));
}

export function watchChanges(ctx,agent,send) {
  const clean=[];
  // A successful guarded write proves whether the destination had to exist. Observe
  // DSH's own decision without probing the path or changing the filesystem policy.
  const patchIntents = new Map();
  clean.push(ctx.on('fs/write-intent', async (target, exec, next) => {
    const intent = await next();
    if (agent && exec?.agent!==agent) return intent;
    if (exec?.name === 'apply_patch' && exec.token) {
      let paths = patchIntents.get(exec.token);
      if (!paths) {
        paths = new Map();
        patchIntents.set(exec.token, paths);
      }
      const intents = paths.get(target.displayPath) ?? [];
      intents.push(intent?.kind);
      paths.set(target.displayPath, intents);
    }
    return intent;
  }, { prepend: true }));
  clean.push(ctx.on('tools/result', (exec, result) => {
    if(agent && exec.agent!==agent)return;
    const intents = patchIntents.get(exec.token);
    patchIntents.delete(exec.token);
    if (!exec.agent || exec.agent.session.header.origin === 'subagent' || exec.parent || result.isError) return;
    const value = result.value;
    if (!value || typeof value !== 'object') return;
    const changes = [];
    let remaining = 64 * 1024;
    function add(path, kind, before, after) {
      if (typeof path !== 'string' || !path) return;
      const change = { path, kind };
      // A missing baseline on an overwrite can mean DSH exceeded its own snapshot budget.
      if (kind === 'add' && before === null) before = '';
      if (kind === 'delete' && after === null) after = '';
      if (typeof before === 'string' && typeof after === 'string') {
        const size = Buffer.byteLength(before) + Buffer.byteLength(after);
        if (size <= remaining) {
          Object.assign(change, { before, after });
          remaining -= size;
        }
      }
      changes.push(change);
    }
    if (exec.name === 'write' && ['create', 'update'].includes(value.operation)) {
      add(value.path, value.operation === 'create' ? 'add' : 'update', value.before, value.after);
    } else if (exec.name === 'edit') {
      add(value.path, 'update', value.before, value.after);
    } else if (exec.name === 'apply_patch' && Array.isArray(value.operations)) {
      for (const operation of value.operations) {
        // A failed move can still publish the destination. DSH records only its committed effects.
        if (!['completed', 'failed'].includes(operation.status)) continue;
        const destination = operation.kind === 'move' ? operation.destination : operation.path;
        const intent = ['add', 'move'].includes(operation.kind) ? intents?.get(destination)?.shift() : undefined;
        for (const file of operation.changes ?? []) {
          let kind = 'write';
          if (file.after === null) kind = 'delete';
          else if (typeof file.before === 'string' || operation.kind === 'update' || intent === 'replaceIfVersion') kind = 'update';
          else if (intent === 'createIfAbsent') kind = 'add';
          add(file.path, kind, file.before, file.after);
        }
      }
    } else {
      return;
    }
    send({ type: 'monitor_file_changes', sessionId: exec.agent.id, callId: exec.callId, changes });
  }));
  return ()=>clean.forEach(stop=>stop());
}
