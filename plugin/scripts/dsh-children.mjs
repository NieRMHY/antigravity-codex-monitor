// An attempt owns only catalog events created after the dispatch starts.
// Never turn an arbitrary Session ID or a previously resumed sibling into a target.
import { randomUUID } from 'node:crypto';
import { renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const valid = /^[\w][\w.:-]{0,127}$/;
const scrub = s => /sk-[\w-]{8,}|(?:password|api[_-]?key|token|密码|密钥|authorization)\s*[:=：]\s*\S+|bearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----/i.test(s) ? '[redacted]' : s;
const parts = m => (Array.isArray(m?.content) ? m.content : [])
  .filter(b => b.type === 'text' && typeof b.text === 'string').map(b => b.text);

function preview(value, limit=512) {
  if (typeof value !== 'string') return '';
  if (/(?:password|passwd|secret|token|api[_-]?key|authorization|cookie|密钥|密码|-----BEGIN |\b(?:gh[pousr]_|github_pat_|AIza)[\w-]{8}|https?:\/\/[^\s]*[?@])/i.test(value)) return '[redacted]';
  const text = scrub(value).trim().replace(/\s+/g,' ');
  const chars = Array.from(text.slice(0,limit*2+2).toWellFormed());
  return chars.slice(0,limit).join('')+(chars.length>limit && limit===512?'…':'');
}

function toolDetail(data) {
  let args = data.arguments;
  if (typeof args === 'string') {
    try { args = JSON.parse(args); } catch { return ''; }
  }
  if (data.name === 'notify_commander' || data.name === 'notify_dispatch') return '';
  return preview(args?.command ?? args?.cmd ?? args?.file_path);
}

export function childMessages(events, parent) {
  const rows = new Map(), pending = new Map();
  let first = true, turn, number = 0;
  function finish(row,state,time) {
    row.state = state;
    if (Number.isSafeInteger(time) && row.stamp && time >= row.stamp) row.duration_ms = time-row.stamp;
  }
  function interrupt() {
    for (const tool of pending.values()) tool.state = 'interrupted';
    pending.clear();
    if (turn) turn.state = 'interrupted';
  }
  for (const {type,data,time,surfaceOp,seq} of events) {
    if (surfaceOp?.op === 'replace') continue;
    if (type === 'turn/start') {
      interrupt();
      number++;
      turn = {mid:'turn/'+(seq??number),role:'turn',number,state:'running',stamp:time||0};
      rows.set(turn.mid,turn);
    } else if (type === 'turn/end' && turn) {
      interrupt();
      const reason = data?.reason?.kind;
      finish(turn,reason==='completed'?'completed':reason==='aborted'?'interrupted':'failed',time);
      turn = undefined;
    } else if (type === 'tool/call' && turn && data?.callId) {
      const mid = 'tool/'+turn.mid+'/'+data.callId;
      if (rows.has(mid)) continue;
      const tool = {mid,role:'tool',name:preview(data.name,96)||'tool',
        detail:toolDetail(data),state:'running',stamp:time||0};
      rows.set(mid,tool);
      pending.set(data.callId,tool);
    } else if (type === 'tool/result') {
      const result = data?.message, id = result?.toolCallId ?? data?.callId;
      const tool = pending.get(id);
      if (!tool) continue;
      const marker = parts(result).at(-1)?.match(/(?:^|\n)\[exit code: (-?\d+)\]\s*$/);
      const code = result?.exitCode ?? data.exitCode ?? (marker ? Number(marker[1]) : undefined);
      if (Number.isSafeInteger(code)) tool.exit_code = code;
      finish(tool,result?.isError || tool.exit_code ? 'failed' : 'completed',time);
      pending.delete(id);
    }
    const m = type === 'assistant/message' ? data?.message : type === 'user/message' ? data : null;
    if (!m?.id || rows.has(m.id)) continue;
    const source = m.source || {};
    const text = parts(m);
    let role;
    if (type === 'assistant/message') role = 'assistant';
    else {
      const fromParent = source.kind === 'agent-message' && source.senderSessionId === parent;
      if (!fromParent && source.kind !== 'user') continue;
      role = first ? 'task' : fromParent ? 'agent' : 'user';
      first = false;
      if (fromParent && /^Agent .+ sent a message: $/.test(text[0])) text.shift();
      if (text.at(-1)?.startsWith('Your final answer is delivered automatically if your parent is still online.')) text.pop();
    }
    const body = text.join('\n').trim();
    if (body) rows.set(m.id,{mid:m.id,role,body:scrub(body),stamp:time});
  }
  return [...rows.values()];
}

// A cold read never resumes an agent. Match the parent's precise user RPC,
// then verify each durable catalog edge and corresponding child header.
export async function readChildren(ctx, root, anchor, until, signal) {
  if (!/^monitor-[a-f0-9]{32}$/.test(anchor) || !Number.isSafeInteger(until) || root.inheritedEventCount)
    throw Error('Missing Monitor child history anchor');
  const owned = [];
  let found = false;
  for (const e of root.events) {
    if (e.type === 'user/message' && e.data?.source?.kind === 'user') {
      if (e.data.source.rpcId === anchor) found = true;
      else if (found) break;
    }
    if (found && e.type === 'turn/end') break;
    if (found && e.type === 'subagent/catalog' && e.time <= until) owned.push(e);
  }
  if (!found) throw Error('Dispatch RPC is not in this DSH session');
  const result = [], seen = new Set([root.header.id]);
  const query = ctx.get('sessionQuery');
  async function visit(parent, facts) {
    for (const {data,time} of facts) {
      signal?.throwIfAborted();
      const sid = data?.childId;
      if (!valid.test(sid) || seen.has(sid) || !Number.isSafeInteger(data.childCreatedAt)) continue;
      seen.add(sid);
      const entry = {sid, parent, created:data.childCreatedAt, activity:time, name:scrub(data.name||data.label||sid),
        mode:data.mode||'unknown', state:data.mode === 'external' ? 'external' : 'unavailable', messages:[]};
      result.push(entry);
      if (entry.mode === 'external') continue;
      let obs, nested;
      try {
        obs = await query.observeSession(sid,{signal});
        const h = obs.header;
        if (h.id !== sid || h.origin !== 'subagent' || h.parentSession !== parent ||
            h.createdAt !== entry.created || h.cwd !== root.header.cwd) continue;
        const events = obs.events.slice(obs.inheritedEventCount || 0,
          obs.source === 'prepared' ? obs.persistedEventCount : undefined).filter(e=>e.time<=until);
        const rows = childMessages(events,parent).map((row,seq)=>({...row,seq}));
        entry.messages = rows.filter(row=>row.body);
        entry.events = rows.filter(row=>!row.body);
        for (const row of entry.events) if (row.state === 'running') row.state = 'interrupted';
        entry.activity = events.at(-1)?.time || time;
        const last = events.findLast(e=>e.type==='turn/end'||e.type==='turn/start');
        const reason = last?.data?.reason?.kind;
        entry.state = !last ? 'idle' : reason === 'completed' ? 'completed'
          : !reason || reason === 'aborted' ? 'interrupted' : 'failed';
        nested = events.filter(e=>e.type==='subagent/catalog');
      } catch { /* One missing child does not invalidate sibling evidence. */ }
      finally { obs?.[Symbol.dispose]?.(); }
      if (nested?.length) await visit(sid,nested);
    }
  }
  await visit(root.header.id,owned);
  return result;
}

export function watchChildren(ctx,dir,attempt,root) {
  const start = root.session?.seq, nodes = new Map(), abort = new AbortController();
  const subs = ctx.get('subagents');
  let stopped = false;
  function active(node) {
    const agent = ctx.get('agents')?.get(node.sid);
    return !stopped && node.mode === 'continuable' && agent && agent.session === node.session &&
      node.state === 'running' && subs?.rootOf?.(agent) === root && typeof subs.prompt === 'function';
  }
  function publish(node) {
    const {session, path, ...data} = node;
    try {
      if (session) data.messages = childMessages(session.snapshotEvents(session.inheritedEventCount || 0),node.parent);
      const tmp = path+'.tmp';
      writeFileSync(tmp, JSON.stringify({attempt, root:root.id, ...data}), {mode:0o600});
      renameSync(tmp,path);
    } catch { /* The parent must remain available if one projection cannot be written. */ }
  }
  function bind(node, session) {
    const h = session?.header;
    if (!h || h.id !== node.sid || h.origin !== 'subagent' || h.parentSession !== node.parent ||
        h.cwd !== root.session.header.cwd || h.createdAt !== node.created ||
        node.mode === 'external' || (node.session && node.session !== session)) return false;
    node.session = session;
    return true;
  }
  function event(session, e) {
    if (stopped) return;
    try {
      if (session === root.session) {
        if (e.seq < start || e.type !== 'subagent/catalog') return;
      } else {
        const node = nodes.get(session.id);
        if (!node || !bind(node,session) || e.seq < session.inheritedEventCount) return;
        if (e.type === 'turn/start') {
          node.state = 'running';
          node.turn = String(e.seq);
          node.token = active(node) ? randomUUID() : '';
        } else if (e.type === 'turn/end') {
          const reason = e.data?.reason?.kind;
          node.state = reason === 'completed' ? 'completed' : reason === 'aborted' ? 'interrupted' : 'failed';
          node.token = '';
        } else if (!['assistant/message','user/message','tool/call','tool/result','subagent/catalog'].includes(e.type)) return;
        node.activity = e.time;
        publish(node);
      }
      if (e.type !== 'subagent/catalog') return;
      const {childId:sid,childCreatedAt:created,name,label,mode} = e.data;
      if (!valid.test(sid) || !Number.isSafeInteger(created) || sid === root.id || nodes.has(sid)) return;
      const node = {sid,parent:session.id,created,name:scrub(name || label || sid),mode:mode || 'unknown',
        state:mode === 'external' ? 'external' : 'unavailable',activity:e.time,token:'',turn:'',
        path:join(dir,'branch-'+randomUUID()+'.json')};
      nodes.set(sid,node);
      const child = ctx.get('agents')?.get(sid)?.session;
      if (bind(node,child)) {
        node.state = 'idle';
        for (const item of child.snapshotEvents(child.inheritedEventCount || 0)) event(child,item);
      }
      publish(node);
    } catch { /* Invalid branches neither join the root nor block valid siblings. */ }
  }
  const off = ctx.on?.('session/event', event);
  async function deliver(rec) {
    const node = nodes.get(rec.sid);
    if (!node || !rec.token || !Number.isSafeInteger(rec.expires) || Date.now() >= rec.expires ||
        node.token !== rec.token || node.turn !== rec.turn || !active(node) ||
        !['steer','followup'].includes(rec.mode)) return {state:'failed', reason:'expired'};
    try {
      // Trusted local host call after the separate user confirmation bound to
      // this child + attempt + live turn. A parent steer never enters here.
      const result = await subs.prompt({childSessionId:rec.sid, requestId:rec.id,
        delivery:rec.mode === 'followup' ? 'queue' : 'steer',
        content:[{type:'text',text:rec.message}]}, abort.signal);
      return result?.messageId ? {state:'accepted',native:result.messageId} : {state:'unknown'};
    } catch (err) {
      const code = String(err?.code || '');
      if (/^(subagent\/(unauthorized|not-resumable|delivery-unavailable)|gateway\/bad-request)$/.test(code))
        return {state:'failed',reason:code};
      return {state:'unknown'};
    }
  }
  return {deliver,close() {
    stopped = true;
    abort.abort();
    off?.();
    for (const node of nodes.values()) {
      node.token = '';
      if (node.state === 'running') node.state = 'interrupted';
      publish(node);
    }
  }};
}
