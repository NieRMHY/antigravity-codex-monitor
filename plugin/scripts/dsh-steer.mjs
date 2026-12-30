import { watch } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { readdir, readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { watchChildren } from './dsh-children.mjs';
import { workerPeer } from './dsh-dispatch.mjs';

let buildUserMessage;
async function makeUserMessage(text) {
  if (!buildUserMessage) {
    try {
      const mod = await import('@deepseek-ai/dsh-llm');
      if (typeof mod?.createUserMessage === 'function') {
        buildUserMessage = msgText => mod.createUserMessage({
          content: [{ type: 'text', text: msgText }],
          source: { kind: 'user' },
        });
      }
    } catch {
      // Test environments without @deepseek-ai/dsh-llm fall back to plain user-message shape.
    }
    if (!buildUserMessage) {
      buildUserMessage = msgText => ({
        id: randomUUID(),
        role: 'user',
        content: [{ type: 'text', text: msgText }],
        source: { kind: 'user' },
      });
    }
  }
  return buildUserMessage(text);
}

async function publish(file, value) {
  const temp = file + '.' + randomUUID() + '.tmp';
  await writeFile(temp, JSON.stringify(value), { mode: 0o600, flag: 'wx' });
  await rename(temp, file);
}

export function apply(ctx) {
  const dir = process.env.AGCM_DSH_STEER_DIR;
  const attempt = process.env.AGCM_DSH_ATTEMPT;
  if (!dir || !attempt) return;
  delete process.env.AGCM_DSH_STEER_DIR;
  const expectedSession = process.env.AGCM_DSH_SESSION || '';
  let close;
  ctx.on('agent/created', ({ agent }) => {
    if (!agent || agent.session?.header?.origin === 'subagent' || close) return;
    if (expectedSession && agent.id!==expectedSession) return;
    close = watchSteer(ctx,dir,attempt,agent);
  });
  ctx.on('dispose',()=>close?.());
}

export function watchSteer(ctx,dir,attempt,rootAgent,rpcId,current=()=>true) {

  let timer = null;
  let watcher = null;
  let draining = false;
  let queued = false;
  const delivered = new Map();
  const children = watchChildren(ctx,dir,attempt,rootAgent);
  const closePeer = workerPeer(rootAgent,dir,attempt,()=>rootAgent &&
    ctx.get('agents')?.get(rootAgent.id)===rootAgent && current());
  const receipts = new Map();

  async function drain() {
    if (draining) { queued = true; return; }
    if (!rootAgent || ctx.get('agents')?.get(rootAgent.id) !== rootAgent) return;
    draining = true;
    try {
      const files = await readdir(dir);
      for (const name of files.filter(n=>/^child-in-[a-f0-9]{64}\.json$/.test(n))) {
        const input = join(dir,name);
        let rec;
        try { rec = JSON.parse(await readFile(input,'utf8')); }
        catch { continue; }
        if (!rootAgent || rec?.attempt !== attempt || rec.root !== rootAgent.id || typeof rec.id !== 'string' ||
            typeof rec.message !== 'string' || !rec.message.trim() ||
            name !== 'child-in-'+createHash('sha256').update(rec.id).digest('hex')+'.json') continue;
        if (!receipts.has(rec.id)) receipts.set(rec.id,children.deliver(rec).catch(()=>({state:'unknown'})));
        const {id,attempt:batch,root,sid,token,mode} = rec;
        await publish(join(dir,name.replace('child-in-','child-out-')),
          {id,attempt:batch,root,sid,token,mode,...await receipts.get(id)});
        await unlink(input).catch(()=>{});
      }
      const names = files.filter(n => n.startsWith('steer-') && n.endsWith('.json')).sort();
      const messages = [];
      for (const name of names) {
        const file = join(dir, name);
        let rec;
        try {
          rec = JSON.parse(await readFile(file, 'utf8'));
        } catch {
          continue;
        }
        if (!rec || rec.attempt_id !== attempt || rec.session_id !== rootAgent.id
            || typeof rec.steer_id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(rec.steer_id)
            || typeof rec.message !== 'string' || !rec.message.trim()) {
          continue;
        }
        const escaped = encodeURIComponent(rec.steer_id);
        const key = rec.steer_id !== rec.steer_id.toLowerCase() || escaped.length > 145
          ? '_' + createHash('sha256').update(rec.steer_id).digest('hex') : escaped;
        if (name !== 'steer-' + key + '.json' && name !== 'steer-' + escaped + '.json') continue;
        messages.push({file, rec, key:name.slice(6,-5)});
      }
      messages.sort((a,b) => (a.rec.sequence ?? 0) - (b.rec.sequence ?? 0));
      for (const {file, rec, key} of messages) {
        if (!rootAgent || !current()) return;
        const mode = rec.delivery_mode === 'followup' ? 'followup' : 'steer';
        if (!delivered.has(rec.steer_id)) {
          const msg = await makeUserMessage(rec.message);
          if(!current()) return;
          if(rpcId) msg.source={kind:'user',rpcId};
          if (rec.peer) {
            // Never interrupt a task to deliver a reminder. A thrown exception
            // may occur after enqueue, so cache that ambiguity across file retries.
            let state='unavailable';
            if (rootAgent && current() && typeof rootAgent.followup === 'function') {
              try { state = (await rootAgent.followup(msg)) === false ? 'unavailable' : 'accepted'; }
              catch { state='unknown'; }
            }
            delivered.set(rec.steer_id,state);
          } else if (mode === 'followup' && typeof rootAgent.followup === 'function') {
            rootAgent.followup(msg);
          } else if (typeof rootAgent.steer === 'function') {
            rootAgent.steer(msg);
          } else {
            continue;
          }
          if (!rec.peer) delivered.set(rec.steer_id,'accepted');
        }
        await publish(join(dir, 'sack-' + key + '.json'), {
          steer_id: rec.steer_id,
          attempt_id: attempt,
          session_id: rootAgent.id,
          delivery_mode: mode,
          ...(rec.peer ? {state:delivered.get(rec.steer_id)} : {}),
        });
        await unlink(file).catch(() => {});
      }
    } catch {
      // Directory may be torn down during shutdown.
    } finally {
      draining = false;
      if (queued) { queued = false; void drain(); }
    }
  }

  try {
    watcher = watch(dir, {persistent:false}, (_event, name) => {
      if (!name || ((name.startsWith('steer-') || name.startsWith('child-in-')) && name.endsWith('.json'))) void drain();
    });
    watcher.on('error', () => { watcher?.close(); watcher = null; });
  } catch { /* The interval also covers filesystems without native notifications. */ }
  void drain();
  timer = setInterval(() => { void drain(); }, watcher ? 1000 : 100);
  timer.unref?.();
  return () => {
    closePeer();
    children.close();
    watcher?.close();
    rootAgent = null;
    clearInterval(timer);
  };
}
