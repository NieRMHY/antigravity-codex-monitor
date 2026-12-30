// A read model only. No agent activation, schedule changes or notification calls.
import { createHash, randomUUID } from 'node:crypto';
import {
  closeSync, existsSync, lstatSync, openSync, readFileSync, realpathSync, renameSync,
  unlinkSync, writeFileSync,
} from 'node:fs';
import { mkdir, readdir } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { home } from '../dsh-session.mjs';
import { scheduleStopKey } from '../dsh-automation.mjs';

const valid = /^session-[\w-]{1,128}$/;
const installed = new WeakMap();
const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const visible = m => (Array.isArray(m?.content) ? m.content : [])
  .filter(b => b?.type === 'text' && typeof b.text === 'string').map(b => b.text).join('\n');
const root = h => h && !['subagent','side','rewind'].includes(h.origin) && !h.parentSession &&
  !h.isSeeded && !(h.delegationDepth > 0);
const source = e => e.data?.source?.kind;
const schedule = e => source(e) === 'schedule' && !/^\[SCHEDULE CHANGE\](?:\s|$)/.test(visible(e.data));

// Inputs in a mixed round belong to one answer. Keep the Monitor anchor even
// when a steer or a scheduled message arrives after its original RPC.
export function assemble(events, receipts = new Map()) {
  let active, anchor = '';
  const turns = [], waiting = new Map();
  function start(e) {
    active = { start:e, inputs:new Map(waiting), answers:new Map() };
    waiting.clear();
  }
  function end(e) {
    if (!active) return;
    const {start, inputs, answers} = active;
    active = undefined;
    const messages = [...inputs.values()];
    if (!messages.length) return;
    const user = messages.filter(m => source(m) === 'user');
    const requests = user.map(m => m.data.source.rpcId).filter(r => r !== undefined);
    const ids = [...new Set(requests.filter(r => typeof r === 'string' && r.startsWith('monitor-')))];
    if (ids.length > 1 || requests.some(r => typeof r !== 'string')) {
      anchor = null; // Quarantine malformed segments until another explicit anchor.
      return;
    }
    if (ids.length) anchor = ids[0];
    if (anchor === null) return;
    const reminder = messages.filter(schedule);
    const plans = new Set(reminder.flatMap(m => receipts.get(m.data.id) || []));
    const first = messages[0];
    const reason = e?.data?.reason?.kind;
    const parts = [...answers.values()].filter(p => p.text);
    const status = !e ? 'running' : !reason ? 'interrupted' : reason === 'completed' ? 'completed'
      : ['aborted','canceled','cancelled'].includes(reason) ? 'cancelled' : 'failed';
    const turn = {
      seq:first.seq, time:first.time, start:start.seq, anchor,
      request:ids[0] || requests[0] || '', source:user.length ? 'user' : 'schedule',
      prompt:user.map(m => visible(m.data)).filter(Boolean).join('\n'),
      reply:parts.at(-1)?.text || '', status,
      updated:e?.time || parts.at(-1)?.time || first.time,
    };
    if (reminder.length && user.length) turn.scheduled = true;
    if (plans.size && reminder.every(m => receipts.has(m.data.id))) {
      turn.plan_count = plans.size;
      const roles = new Set(reminder.map(m => receipts.get(m.data.id).host));
      if (roles.size === 1 && ['desktop','sdk'].includes([...roles][0])) turn.host = [...roles][0];
      if (!e && !user.length) {
        const batches = reminder.map(m => receipts.get(m.data.id));
        const {instance, role} = batches[0];
        if (instance && batches.every(b => b.instance === instance && b.role === role && b.slots.length === b.length)) {
          turn.scheduleControl = {role, instance, key:scheduleStopKey(instance,batches.flatMap(b => b.slots))};
        }
      }
    }
    if (e && reason) turn.end = e.seq;
    if (parts.length > 1) turn.earlier = parts.slice(0,-1).map(p => p.text).join('\n\n');
    turns.push(turn);
  }
  for (const e of events) {
    const {type, data, seq, time} = e;
    if (type === 'turn/start') {
      end({}); // An unclosed earlier round cannot consume this one's output.
      start(e);
    } else if (type === 'user/message' && e.surfaceOp?.op !== 'replace' &&
               (source(e) === 'user' || schedule(e))) {
      (active?.inputs || waiting).set(data.id || seq, e);
    } else if (type === 'assistant/message' && e.surfaceOp?.op !== 'replace') {
      if (!active && waiting.size) start(waiting.values().next().value);
      active?.answers.set(data.message?.id || data.id || seq, {time, text:visible(data.message)});
    } else if (type === 'turn/end') {
      if (!active && waiting.size) start(waiting.values().next().value);
      end(e);
    }
  }
  end();
  return turns;
}

function recent(turns) {
  const rows = [];
  let left = 240000;
  for (let i=turns.length-1; i>=0 && left>0 && rows.length<100; --i) {
    const {earlier, ...row} = turns[i];
    if (earlier) row.has_earlier = true;
    for (const field of ['reply', 'prompt']) {
      const chars = Array.from(row[field]);
      const count = Math.min(left, 4000, chars.length);
      if (count < chars.length) {
        row[field] = chars.slice(0,count).join('');
        row.truncated = true;
      }
      left -= count;
    }
    rows.push(row);
  }
  return rows.reverse();
}

export function project(session) {
  return recent(assemble(session.snapshotEvents(0)));
}

function safe(path) {
  if (lstatSync(path).isSymbolicLink() || realpathSync(path) !== resolve(path))
    throw Error('Invalid Monitor projection path');
  return path;
}
function marker(sid) {
  for (const folder of ['pending','origins']) {
    const file = join(home,folder,sid+'.json');
    if (!existsSync(file)) continue;
    const row = JSON.parse(readFileSync(safe(file),'utf8'));
    if ((!row.session || row.session === sid) && !row.unmanaged && typeof row.conversation === 'string')
      return row.conversation;
  }
}
function database(path, readOnly = false) {
  const { DatabaseSync } = createRequire(import.meta.url)('node:sqlite');
  if (!readOnly && !existsSync(path)) {
    try { closeSync(openSync(path, 'wx', 0o600)); } catch (e) { if (e.code !== 'EEXIST') throw e; }
  }
  const db = new DatabaseSync(safe(path), { readOnly, allowExtension:false });
  db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=500');
  return db;
}
function automation(fn) {
  const file = join(home,'automation.sqlite');
  if (!existsSync(file)) return fn();
  const ledger = database(file,true);
  try {
    const profile = ledger.prepare("SELECT value FROM metadata WHERE key='home'").get()?.value;
    if (!profile || realpathSync(profile) !== realpathSync(resolve(home,'..'))) throw Error('Profile changed');
    return fn(ledger);
  } finally { ledger.close(); }
}
function ownerOf(sid, ledger) {
  if (existsSync(join(home,'pending','removed-'+sid+'.json'))) return;
  const bound = ledger?.prepare("SELECT owner FROM sessions WHERE sid=? AND profile=(SELECT value FROM metadata WHERE key='instance')").get(sid)?.owner;
  const registered = marker(sid);
  if (bound && registered && registered !== bound &&
      !ledger.prepare('SELECT 1 FROM metadata WHERE key=?').get('owner-version/'+sid)) return;
  const owner = bound || registered;
  if (!owner || ledger?.prepare("SELECT 1 FROM metadata WHERE key=?").get('retired/'+owner)) return;
  return owner;
}
function segments(ledger,sid,owner,turns) {
  if(!ledger) return turns;
  const prefix='owner-event/'+sid+'/';
  const claims=new Map(ledger.prepare('SELECT key,value FROM metadata WHERE key GLOB ?').all(prefix+'*')
    .map(r=>[r.key.slice(prefix.length),JSON.parse(r.value)]));
  if(!claims.size)return turns;
  const ordered=[...claims.entries()].sort((a,b)=>a[1].seq-b[1].seq);
  let chat=ordered[0][1].before,version=Math.max(1,ordered[0][1].version-1);
  let index=0;
  for(const turn of turns){
    while(index<ordered.length && (ordered[index][1].seq<=turn.seq || ordered[index][0]===turn.anchor)){
      const event=ordered[index++][1];
      chat=event.owner;
      version=event.version;
    }
    if(claims.has(turn.anchor) && claims.get(turn.anchor).version>=version){
      const event=claims.get(turn.anchor);
      chat=event.owner;
      version=event.version;
    }
    turn.owner=chat;
    turn.owner_revision=version;
  }
  return turns;
}
function evidence(sid, ledger) {
  const receipts = new Map();
  if (ledger) {
    const map = ledger.prepare("SELECT 1 FROM sqlite_master WHERE name='replicas'").get();
    const sql = map ? 'SELECT r.plan,r.slot,r.message,p.host,s.host AS role,s.generation AS instance '+
      'FROM runs r LEFT JOIN replicas p ON p.plan=r.plan AND p.generation=r.instance '+
      "LEFT JOIN sessions s ON r.state='running' AND s.sid=r.sid AND s.generation=r.instance WHERE r.sid=?"
      : 'SELECT plan,message FROM runs WHERE sid=?';
    const consumed = new Map();
    if (ledger.prepare("SELECT 1 FROM sqlite_master WHERE name='run_inputs'").get()) {
      for (const row of ledger.prepare('SELECT message,consumed FROM run_inputs WHERE sid=?').all(sid))
        consumed.set(row.message,row.consumed);
    }
    for (const row of ledger.prepare(sql).all(sid)) {
      const message = consumed.get(row.message) || row.message;
      if (!receipts.has(message)) receipts.set(message,Object.assign([],
        {host:row.host,instance:row.instance,role:row.role,slots:[]}));
      const plans = receipts.get(message);
      if (row.instance && row.instance === plans.instance) plans.slots.push([row.plan,row.slot,sid,row.message]);
      if (plans.host !== row.host) plans.host = undefined;
      plans.push(row.plan);
    }
  }
  return receipts;
}
function preview(path, data) {
  const tmp = path+'.'+randomUUID();
  try {
    writeFileSync(tmp,JSON.stringify(data),{flag:'wx', mode:0o600});
    renameSync(tmp,path);
  } finally {
    try { unlinkSync(tmp); } catch (e) { if (e.code !== 'ENOENT') throw e; }
  }
}

// The SQLite writer serializes the two hosts, deletion, and publication of
// the bounded JSON. A crash before commit leaves the old committed snapshot
// authoritative. An identical replay repairs JSON without advancing revision.
function openIndex() {
  const db = database(join(home,'projections.sqlite'));
  db.exec('CREATE TABLE IF NOT EXISTS heads(sid TEXT PRIMARY KEY, rev TEXT, snapshot TEXT, writer INTEGER);'+
    'CREATE TABLE IF NOT EXISTS turns(sid TEXT, seq INTEGER, anchor TEXT, body TEXT, PRIMARY KEY(sid,seq));'+
    'CREATE INDEX IF NOT EXISTS by_request ON turns(sid,anchor,seq);'+
    'CREATE TABLE IF NOT EXISTS sync_issues(sid TEXT PRIMARY KEY, reason TEXT);'+
    'CREATE TABLE IF NOT EXISTS removed(sid TEXT PRIMARY KEY)');
  return db;
}
function syncIssue(db,sid,reason,{owner,expected}) {
  if (!owner) return;
  db.exec('BEGIN IMMEDIATE');
  let committed = false;
  try {
    const previous = current(db,sid);
    if (previous?.rev !== expected || db.prepare('SELECT 1 FROM removed WHERE sid=?').get(sid) ||
        automation(ledger => ownerOf(sid,ledger)) !== owner) return;
    if (previous) {
      if (JSON.parse(previous.snapshot).conversation !== owner) return;
    } else {
      // Bind a first-read diagnostic to its verified owner. No native turn,
      // synchronization time or JSON preview exists until a read succeeds.
      const empty = {conversation:owner, pending_history:true, turns:[]};
      db.prepare('INSERT INTO heads VALUES(?,?,?,NULL)').run(sid,digest(empty),JSON.stringify(empty));
    }
    db.prepare('INSERT OR REPLACE INTO sync_issues VALUES(?,?)').run(sid,reason);
    db.exec('COMMIT');
    committed = true;
  } finally { if (!committed) db.exec('ROLLBACK'); }
}
function alive(pid) {
  if (!pid) return false;
  try { process.kill(pid,0); return true; } catch (e) { return e.code !== 'ESRCH'; }
}
function current(db, sid) {
  return db.prepare('SELECT * FROM heads WHERE sid=?').get(sid);
}
function write(db, path, cut) {
  const {sid,owner,events,seq,pressure,host,starts,expected,interrupted,rollback,writer} = cut;
  db.exec('BEGIN IMMEDIATE');
  let committed = false;
  try {
    const last = current(db,sid);
    if (last?.rev !== expected || db.prepare('SELECT 1 FROM removed WHERE sid=?').get(sid)) return;
    const prev = last && JSON.parse(last.snapshot);
    if (prev?.seq > seq && !rollback) return;
    if (writer && writer.base !== undefined && writer.base !== (prev?.generation || '')) return;
    if (host && prev && typeof prev.startTime === 'number' && prev.startTime !== events[0]?.time) return;
    if (!host && last?.writer && alive(last.writer) && (interrupted || rollback)) return;
    const turns = automation(ledger => ownerOf(sid,ledger) === owner ?
      segments(ledger,sid,owner,assemble(events,evidence(sid,ledger))) : undefined);
    if (!turns) return;
    const old = new Map((prev?.turns || []).map(t => [t.seq,t]));
    if (prev && turns.length > old.size) {
      for (const prior of db.prepare("SELECT seq,json_extract(body,'$.time') AS time,json_extract(body,'$.host') AS host FROM turns WHERE sid=?").iterate(sid))
        if (prior.host) old.set(prior.seq,prior);
    }
    for (const turn of turns) {
      const prior = old.get(turn.seq);
      if (host && starts.has(turn.start)) turn.host = host;
      else if (prior?.time === turn.time && prior?.host) turn.host = prior.host;
    }
    const tail = turns.at(-1);
    if (interrupted && tail?.status === 'running') tail.status = 'interrupted';
    const scheduleControl = tail?.status === 'running' ? tail.scheduleControl : undefined;
    if (tail) delete tail.scheduleControl;
    if (!rollback && seq === prev?.seq && tail?.status === 'running' &&
        prev.turns.at(-1)?.status !== 'running') return;
    // A new writer may advance an existing sequence only after receiving a
    // native turn/start. A retired Session object cannot overwrite a newer generation.
    const generation = rollback ? randomUUID() : (writer?.token ?? prev?.generation ?? '');
    const content = {version:2, conversation:owner, seq, generation, scheduleControl, startTime:events[0]?.time,
      pressure:(!host && !rollback && prev?.seq === seq ? prev.pressure : pressure) ?? (!rollback ? prev?.pressure : undefined),
      history:digest(turns), turns:recent(turns), total:turns.length};
    const rev = digest(content);
    const data = {...content, revision:rev, updated:prev?.revision === rev ? prev.updated : Date.now()};
    db.prepare('DELETE FROM sync_issues WHERE sid=?').run(sid);
    if (prev?.revision === rev) {
      if (existsSync(path) && readFileSync(safe(path),'utf8') === last.snapshot) {
        db.exec('COMMIT');
        committed = true;
        return;
      }
    } else {
      // This table contains only visible text, never a raw session log.
      const put = db.prepare('INSERT INTO turns(sid,seq,anchor,body) VALUES(?,?,?,?)');
      db.prepare('DELETE FROM turns WHERE sid=?').run(sid);
      for (const t of turns) put.run(sid,t.seq,t.anchor,JSON.stringify(t));
      db.prepare('INSERT OR REPLACE INTO heads VALUES(?,?,?,?)').run(sid,rev,JSON.stringify(data),
        tail?.status === 'running' ? (host ? process.pid : last?.writer ?? null) : null);
    }
    preview(path,data);
    db.exec('COMMIT');
    committed = true;
    if (writer) writer.base = generation;
  } finally { if (!committed) db.exec('ROLLBACK'); }
}

export async function watchSessions(ctx, role='desktop') {
  if (installed.has(ctx)) return installed.get(ctx);
  const folder = join(home,'live');
  const pending = new Map(), writing = new Map(), stamps = new Map(), active = new WeakMap();
  let stopped = false, scanning = false, timer, db;
  const ready = mkdir(folder,{recursive:true,mode:0o700}).then(async () => {
    safe(folder);
    db = openIndex();
    // Only our private, UUID-named drafts can be left by a terminated writer.
    // Take the same publication lock before removing them.
    const drafts = (await readdir(folder)).filter(name =>
      /^session-[\w-]{1,128}\.json\.[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(name));
    if (!drafts.length) return;
    db.exec('BEGIN IMMEDIATE');
    try {
      for (const name of drafts) {
        try { unlinkSync(safe(join(folder,name))); }
        catch (e) { if (e.code !== 'ENOENT') console.warn('Monitor draft cleanup',e.code || e.name); }
      }
    } finally { db.exec('COMMIT'); }
  });
  installed.set(ctx,ready);
  const update = async (sid, session, claim) => {
    await ready;
    if (db.prepare('SELECT 1 FROM removed WHERE sid=?').get(sid)) return;
    const owner = automation(ledger => ownerOf(sid,ledger));
    if (!owner) return;
    const path = join(folder,sid+'.json');
    const expected = current(db,sid)?.rev;
    Object.assign(claim,{owner,expected});
    if (session) {
      if (!root(session.header)) return;
      const events = session.snapshotEvents(0);
      const pressure = ctx.get('sessionProjections')?.getProjections(session,['contextPressure'])?.values?.contextPressure;
      const writer = active.get(session);
      write(db,path,{sid,owner,expected,events,seq:session.seq,pressure,host:role,writer,starts:writer.starts});
      return;
    }
    const query = ctx.get('sessionQuery'), persistence = ctx.get('sessionPersistence');
    if (!query?.observeSession) return;
    const state = await persistence?.stat?.(sid);
    const stat = existsSync(path) && lstatSync(path,{bigint:true});
    const stamp = state && stat && [state.revision,owner,expected,stat.ino,stat.mtimeNs,stat.size].join('/');
    if (stamp && stamps.get(sid) === stamp && !db.prepare('SELECT 1 FROM sync_issues WHERE sid=?').get(sid)) return;
    const obs = await query.observeSession(sid);
    try {
      if (stopped || !root(obs.header) || obs.header.id !== sid || obs.inheritedEventCount) return;
      const prepared = obs.source === 'prepared';
      const cut = prepared ? obs.persistedEventCount : undefined;
      const events = obs.events.slice(0,cut);
      const seq = events.length;
      const interrupted = prepared && cut < obs.events.length;
      const before = current(db,sid);
      let rollback = false;
      if (before && JSON.parse(before.snapshot).seq > seq) {
        // Only a fresh, stable cold observation can replace a longer history.
        if (!prepared || !state || !obs.revision || obs.revision !== state.revision ||
            (await persistence.stat(sid))?.revision !== state.revision) return;
        rollback = true;
      }
      if (stopped) return;
      write(db,path,{sid,owner,events,expected,seq,interrupted,rollback,pressure:obs.projections?.values?.contextPressure});
      if (stamp && !interrupted && current(db,sid)?.rev === expected) stamps.set(sid,stamp);
    } finally { obs[Symbol.dispose]?.(); }
  };
  function queue(sid, session) {
    const claim = {};
    const task = (writing.get(sid) || Promise.resolve()).then(async () => {
      for (let attempt=0; ; attempt++) {
        try { return await update(sid,session,claim); }
        catch (e) {
          // File viewers can briefly deny rename on Windows. Never wait under a write transaction.
          if (attempt >= 4 || !['EPERM','EBUSY','EACCES'].includes(e.code)) throw e;
          await new Promise(resolve => setTimeout(resolve,40 * (attempt+1)));
        }
      }
    })
      .catch(e => {
        stamps.delete(sid);
        const missing = ['ENOENT','SESSION_QUERY_SESSION_NOT_FOUND'].includes(e.code);
        try { syncIssue(db,sid,missing ? 'missing' : 'retry',claim); } catch {}
        if (!missing) console.warn('Monitor session sync',e.code || e.name);
      })
      .finally(() => { if (writing.get(sid) === task) writing.delete(sid); });
    writing.set(sid,task);
    return task;
  }
  const off = ctx.on('session/event',(session,{type,seq}) => {
    const sid = session.id;
    if (stopped || !valid.test(sid) || !root(session.header) ||
        !['turn/start','user/message','assistant/message','turn/end','compaction/summary'].includes(type)) return;
    if (!active.has(session)) {
      let base;
      try {
        if (db) base = JSON.parse(current(db,sid)?.snapshot || '{}').generation || '';
      } catch {} // Retried by the read-only scan if the index is busy.
      active.set(session,{token:randomUUID(),base,starts:new Set()});
    }
    if (type === 'turn/start') active.get(session).starts.add(seq);
    if (pending.has(sid)) {
      if (type !== 'turn/end') return;
      clearTimeout(pending.get(sid).timer);
    }
    pending.set(sid,{session,timer:setTimeout(() => {
      pending.delete(sid);
      queue(sid,session);
    },type === 'turn/end' ? 0 : 100)});
  });
  async function scan() {
    if (scanning || stopped || !ctx.get('sessionQuery')) return;
    scanning = true;
    try {
      const ids = new Set();
      for (const dir of ['origins','pending']) {
        for (const file of await readdir(join(home,dir)).catch(() => [])) {
          if (file.endsWith('.json') && valid.test(file.slice(0,-5))) ids.add(file.slice(0,-5));
        }
      }
      automation(ledger => ledger?.prepare('SELECT sid FROM sessions').all().forEach(({sid}) => {
        if (valid.test(sid)) ids.add(sid);
      }));
      for (const sid of ids) {
        if (stopped) break;
        if (!pending.has(sid) && !writing.has(sid)) await queue(sid);
      }
    } catch (e) { console.warn('Monitor history scan',e.code || e.name); }
    finally { scanning = false; }
  }
  ctx.effect(() => async () => {
    stopped = true;
    if (typeof off === 'function') off();
    clearInterval(timer);
    for (const [sid,item] of pending) {
      clearTimeout(item.timer);
      queue(sid,item.session);
    }
    await Promise.allSettled(writing.values());
    db?.close();
    installed.delete(ctx);
  });
  await ready;
  if (!stopped) {
    timer = setInterval(scan,4500);
    timer.unref();
    void scan();
  }
}
