// Control messages use the authenticated bridge, independently of the prompt socket.
// Keep references only to the activations admitted during this execution.
const controls = new WeakMap();
export const controlFor = request => controls.get(request);

export function requestRegistry(instance, journal) {
  const rows = new Map();
  const key = r => JSON.stringify([r.owner, r.dispatch, r.attempt, r.request]);
  function sweep() {
    const now = Date.now();
    for (const [id, row] of rows) if (row.expires < now) rows.delete(id);
  }
  function control(r) {
    sweep();
    if (r.instance !== instance || !r.request || !r.attempt || !r.owner || !r.dispatch)
      throw Error('Invalid dispatch control');
    const id = key(r);
    let row = rows.get(id);
    if (!row && r.action === 'stopDispatch' && r.allowWithdraw === true && !journal?.known(r.request)) {
      // A withdrawal can race the first socket read. Do not admit a late prompt.
      row = {state:'withdrawn', sid:r.sid, expires:Date.now()+600000};
      rows.set(id, row);
      journal?.save(r, row);
    }
    if (!row || (r.sid && row.sid && row.sid !== r.sid)) return {state:'unknown'};
    if (r.action === 'stopDispatch' && row.abort) row.abort();
    return {state:row.state, pending:row.tree?.pending() ?? row.pending ?? 0};
  }
  async function execute(ctx, req, send, controller, run) {
    if (!req.attempt || !req.owner || !req.dispatch || req.action !== 'run')
      return run(ctx, req, send, controller.signal);
    sweep();
    const id = key(req);
    if (rows.has(id) || journal?.known(req.request)) throw Error('Dispatch already handled or withdrawn. No prompt submitted.');
    const row = {state:'waiting', sid:req.session, abort:()=>controller.abort()};
    rows.set(id,row);
    controls.set(req,row);
    const stopping = () => { row.state=row.result || 'stopping'; };
    controller.signal.addEventListener('abort', stopping, {once:true});
    try {
      await run(ctx, req, send, controller.signal);
      row.result ??= 'completed';
    } finally {
      controller.signal.removeEventListener('abort',stopping);
      row.pending = row.tree?.pending() ?? 0;
      row.state = row.result ?? (controller.signal.aborted ? (row.submitted ? 'unknown' : 'withdrawn') : 'failed');
      delete row.abort;
      delete row.tree;
      row.expires = Date.now()+3600000;
      controls.delete(req);
      // Preserve a verified terminal result if the reply or host disappears.
      // A storage failure cannot turn a successful native prompt into a retry.
      try { journal?.save(req,row); } catch {}
      try { journal?.release?.(req); } catch {}  // Unused tickets also expire independently.
    }
  }
  return {execute,control};
}

// A root may be resumed with unrelated work already parked. A root-wide drain
// would also permanently close child admission on a reusable native agent.
export function trackTree(ctx, root) {
  const svc = ctx.get('subagents');
  const live = new Map(), owned = new Set(), off = [];
  const registry = ctx.get('agents');
  let stopping = false, failed = false, detached = false, parentRunning = true;
  const related = id => id === root.id || owned.has(id);
  const settlement = m => m?.source?.kind === 'subagent-settled' && owned.has(m.source.senderSessionId);
  function prune(agent) {
    for (const m of [...(agent?.inbox?.nextStep||[]), ...(agent?.inbox?.nextTurn||[])])
      if (settlement(m) && m.id) agent.inbox.remove?.(m.id);
  }
  function interrupt(id) {
    try {
      if (!svc?.interrupt) { failed=true; return; }
      svc.interrupt(id,{kind:'ancestor',agent:root});
    } catch { failed=true; }
  }
  function listen(name, fn, opts) { off.push(ctx.on(name,fn,opts)); }
  listen('subagent/start', info => {
    if (detached || !info.id || !related(info.parentSessionId) ||
        (info.parentSessionId === root.id && !parentRunning)) return;
    live.set(info.id,info.runId);
    owned.add(info.id);
    if (stopping) interrupt(info.id);
  });
  listen('subagent/end', info => {
    if (live.has(info.id) && live.get(info.id) === info.runId) {
      live.delete(info.id);
      if (stopping) prune(registry?.get?.(info.parentSessionId));
    }
  });
  listen('session/event', (session,e) => {
    if (session !== root.session) return;
    if (e.type === 'turn/end') parentRunning=false;
    if (e.type === 'user/message' && !parentRunning) {
      if (settlement(e.data)) parentRunning=true;
      else if (['user','schedule'].includes(e.data?.source?.kind)) detached=true;
    }
  });
  listen('agent/pre-step', async (step,next) => {
    if (!stopping || !related(step.agent?.id)) return next();
    const skip = new Set((step.messages||[]).filter(settlement).map(m=>m.id));
    if (!skip.size) return next();
    prune(step.agent);
    if (step.messages.every(m=>skip.has(m.id))) return {kind:'reject'};
    const result = await next();
    return result.messages ? {...result,messages:result.messages.filter(m=>!skip.has(m.id))} : result;
  }, {prepend:true});
  return {
    get stopping(){return stopping},
    get detached(){return detached},
    pending:()=>live.size,
    cancel() {
      if (stopping) return;
      stopping=true;
      if (!detached && parentRunning && (!registry?.get || registry.get(root.id)===root)) {
        try { root.cancel({kind:'user'},{keepInbox:true}); } catch { failed=true; }
      }
      for (const id of [...live.keys()].reverse()) interrupt(id);
      prune(root);
    },
    async settle() {
      if (!stopping) return false;
      if (svc?.waitForTreeWork) await svc.waitForTreeWork(root);
      if (!detached) await root.whenIdle?.();
      prune(root);
      return !failed && !live.size && (detached || root.status === 'idle');
    },
    close(){ for (const stop of off) stop?.(); }
  };
}
