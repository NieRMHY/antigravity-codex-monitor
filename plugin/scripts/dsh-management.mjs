import { realpath, stat } from 'node:fs/promises';
import { isAbsolute } from 'node:path';

const root = (h) => h && /^session-[\w-]{1,128}$/.test(h.id) && h.origin !== 'subagent' &&
  h.origin !== 'side' && typeof h.cwd === 'string' && isAbsolute(h.cwd);

export function workspaceDirectory(registry, workspace) {
  if (!workspace) return;
  return 'defaultEnvironmentId' in workspace
    ? registry.environments?.mainDirectory(workspace.defaultEnvironmentId)
    : workspace.path;
}

export function canMoveHistory(provider, registry) {
  if (typeof provider?.locate !== 'function' || typeof provider.acquireWriteLease !== 'function') return false;
  // The plural method also exists in 0.3, where a cwd index is required.
  if (registry?.environments) return typeof registry.environments.mainDirectory === 'function' &&
    typeof registry.indexHeaders === 'function' && typeof registry.resolveBySession === 'function';
  return typeof registry?.indexHeader === 'function';
}

function info(h) {
  return { session_id: h.id, cwd: h.cwd, created_at: h.createdAt, agent: h.agentPreset };
}

async function workspace(ctx, req, signal) {
  if (req.operation === 'headers') {
    // A native move outside Monitor may have superseded both local hints.
    const ids = new Set(req.sessions);
    const rows = await ctx.get('sessionQuery').listSessions(signal);
    return { origins: Object.fromEntries(rows.filter(({ header }) => root(header) && ids.has(header.id))
      .map(({ header }) => [header.id, header.cwd])) };
  }
  if (req.operation === 'candidates') {
    const { candidates } = await import('./dsh-transfer.mjs');
    return candidates(ctx, req, signal);
  }
  if (req.operation === 'transfer' || req.operation === 'settle') {
    const { transfer, settle } = await import('./dsh-transfer.mjs');
    return req.operation === 'transfer' ? transfer(ctx, req) : settle(ctx, req);
  }
  const registry = ctx.get('workspaceRegistry');
  const title = req.title?.trim();
  if (!registry || !title || title.length > 80 || /[\x00-\x1f]/.test(title))
    throw Error('Invalid DSH workspace title or unavailable registry');
  let target;
  if (req.operation === 'create') {
    if (!isAbsolute(req.path)) throw Error('Absolute directory required');
    const path = await realpath(req.path);
    if (!(await stat(path)).isDirectory()) throw Error('Directory required');
    target = await registry.resolveByPath(path);
    if (target && target.title !== title) throw Error('Workspace already exists. Select it or rename it explicitly.');
    target ??= await registry.create(path, title);
  } else if (req.operation === 'rename') {
    target = registry.get(req.target);
    if (!target || target.title !== req.previous) throw Error('Workspace changed. Refresh and retry.');
    await target.setTitle(title);
  } else throw Error('Unknown workspace operation');
  return { id: target.id, title: target.title, path: workspaceDirectory(registry, target) };
}

// Observe the accumulated events only. No agent activation, writer lease or
// followup. A slow observation cannot monopolize the worker's tool callback.
async function sessionEvents(ctx, req, signal) {
  const query = ctx.get('sessionQuery');
  const streams = Object.create(null), headers = [], errors = [];
  let remaining = 16 * 1024 * 1024;
  const stop = AbortSignal.timeout(2600);
  const deadline = signal ? AbortSignal.any([signal, stop]) : stop;
  if (req.discover) {
    for (const {header, live} of await query.listSessions(deadline)) {
      if (root(header) && !header.parentSession && !header.isSeeded)
        headers.push({...info(header),live:!!live});
    }
  }
  const queue = [...new Set(req.sessions || [])].map(sid=>({sid}));
  if (req.discover) for (const h of headers) {
    if (h.live && !req.sessions.includes(h.session_id)) queue.push({sid:h.session_id});
  }
  const seen = new Set();
  const content = m => (m?.content || []).filter(b=>b?.type==='text' && typeof b.text==='string')
    .map(({text})=>({type:'text',text}));
  async function visit({sid,parent,created,cwd}) {
    if (!/^session-[\w-]{1,128}$/.test(sid) || seen.has(sid)) return;
    seen.add(sid);
    let obs;
    try {
      obs = await query.observeSession(sid,{signal:deadline});
      const h=obs.header;
      if (h.id!==sid || h.isSeeded || (parent ?
          h.origin!=='subagent' || h.parentSession!==parent || h.createdAt!==created || h.cwd!==cwd :
          !root(h) || h.parentSession || h.delegationDepth>0)) throw Error();
      const events=[];
      for (const event of obs.events.slice(obs.inheritedEventCount || 0)) {
        const {seq,time,type,data:d} = event;
        let data;
        switch(type) {
          case 'turn/start': case 'turn/end': data={turn:d.turn};break;
          case 'user/message':
            if (d.source?.kind!=='user') continue;
            data={source:{kind:'user',rpcId:d.source.rpcId},content:content(d)};break;
          case 'assistant/message': {
            const parts = content(d.message);
            const visible = b => b && [undefined,'public','user_visible'].includes(b.visibility)
              && (b.user_visible === undefined || b.user_visible === true)
              && (b.hidden === undefined || b.hidden === false)
              && [undefined,null,'public','final','commentary'].includes(b.channel);
            if (req.summaries === true && visible(event) && visible(d) && visible(d.message)) {
              for (const b of d.message.content || []) {
                if (visible(b) && ['thinking_summary','reasoning_summary'].includes(b.type)
                    && (b.user_visible === true || ['public','user_visible'].includes(b.visibility))
                    && typeof b.text === 'string') {
                  parts.push({type:b.type,visibility:'public',text:b.text});
                }
              }
            }
            data={message:{content:parts}};
            break;
          }
          case 'request/context': data={model:d.model};break;
          case 'tool/call': data={callId:d.callId,name:d.name,arguments:d.arguments};break;
          case 'tool/result': {
            const m=d.message || {};
            data={callId:d.callId,exitCode:d.exitCode,truncated:d.truncated,
              message:{toolCallId:m.toolCallId,toolName:m.toolName,content:content(m),
                exitCode:m.exitCode,isError:m.isError,truncated:m.truncated}};
            break;
          }
          case 'subagent/catalog':
            if (!req.children || d.mode==='external') continue;
            data={childId:d.childId,childCreatedAt:d.childCreatedAt};
            queue.push({sid:d.childId,parent:sid,created:d.childCreatedAt,cwd:h.cwd});
            break;
          default: continue;
        }
        const record={seq,time,type,data};
        remaining-=Buffer.byteLength(JSON.stringify(record));
        if (remaining<0) throw Error();
        events.push(record);
      }
      streams[sid]={header:{id:sid,origin:h.origin,parentSession:h.parentSession,createdAt:h.createdAt},events};
    } catch { errors.push(sid); }
    finally { obs?.[Symbol.dispose]?.(); }
  }
  while (queue.length && !deadline.aborted && remaining>0)
    await Promise.all(queue.splice(0,4).map(visit));
  return {streams,headers,errors};
}

// Keep reads independent of agent activation, including for compressed and SQLite sessions.
export async function control(ctx, req, signal) {
  if (req.action === 'sessionEvents') return sessionEvents(ctx,req,signal);
  if (req.action === 'workspace') return workspace(ctx, req, signal);
  const query = ctx.get('sessionQuery');
  const offset = req.offset ?? 0, limit = req.limit ?? 30;
  if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(limit) || limit < 1 || limit > 100)
    throw Error('Invalid page');
  if (req.action === 'sessions') {
    const folder = req.cwd && await realpath(req.cwd);
    const rows = (await query.listSessions(signal)).filter(({ header }) =>
      root(header) && (!folder || header.cwd === folder));
    const sessions = rows.slice(offset, offset + limit).map(({ header, live }) => ({ ...info(header), live }));
    if (sessions.length && query.readTitleSnapshots) {
      const titles = await query.readTitleSnapshots(sessions.map(s => s.session_id), signal);
      for (const row of titles) {
        const title = row.value?.title?.title;
        const session = sessions.find(s => s.session_id === row.sessionId);
        if (session && typeof title === 'string') session.title = title.slice(0, 240);
      }
    }
    return { sessions, total: rows.length, next_offset: offset + limit < rows.length ? offset + limit : null };
  }
  if (!/^session-[\w-]{1,128}$/.test(req.session)) throw Error('Invalid DSH session ID');
  const obs = await query.observeSession(req.session, { signal });
  try {
    if (!root(obs.header) || obs.header.id !== req.session) throw Error('Invalid native DSH root');
    const result = info(obs.header);
    if (req.action === 'read' && req.childRequest) {
      const { readChildren } = await import('./dsh-children.mjs');
      const branches = await readChildren(ctx,obs,req.childRequest,req.until,signal);
      return { ...result, branches, childRequest:req.childRequest };
    }
    let cwd = result.cwd;
    const messages = [];
    let count = 0, remaining = 32000, next = null;
    for (const { type, data, seq, time } of obs.events) {
      if (type === 'workspace-root/change' && isAbsolute(data.cwd)) cwd = data.cwd;
      if (req.action !== 'read') continue;
      // Do not disclose internal model context, system reminders, reasoning or tool payloads.
      const user = type === 'user/message' && data.source?.kind === 'user';
      if (!user && type !== 'assistant/message') continue;
      const blocks = (user ? data : data.message)?.content || [];
      const text = blocks.filter((b) => b.type === 'text' && typeof b.text === 'string').map((b) => b.text).join('\n');
      if (!text) continue;
      // A page can end mid-message. The cursor counts chunks, never UTF-16 code units.
      for (let i = 0; i < text.length;) {
        let end = Math.min(i + 8000, text.length);
        if (end < text.length && /[\uD800-\uDBFF]/.test(text[end - 1])) end--;
        if (count++ >= offset) {
          if (messages.length >= limit || remaining < end - i) {
            next = offset + messages.length;
            break;
          }
          messages.push({ seq, time, role: user ? 'user' : 'assistant', text: text.slice(i, end),
            continued: i > 0, more: end < text.length });
          remaining -= end - i;
        }
        i = end;
      }
      if (next !== null) break;
    }
    if (req.action === 'inspect') return { ...result, workdir: await realpath(cwd) };
    return { ...result, messages, next_offset: next };
  } finally {
    obs[Symbol.dispose]?.();
  }
}
