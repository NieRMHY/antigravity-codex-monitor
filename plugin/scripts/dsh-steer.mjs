import { watch } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import { readdir, readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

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

export function watchSteer(ctx,dir,attempt,rootAgent,rpcId) {

  let timer = null;
  let watcher = null;
  let draining = false;
  let queued = false;
  const delivered = new Set();

  async function drain() {
    if (draining) { queued = true; return; }
    if (!rootAgent || ctx.get('agents')?.get(rootAgent.id) !== rootAgent) return;
    draining = true;
    try {
      const names = (await readdir(dir)).filter(n => n.startsWith('steer-') && n.endsWith('.json')).sort();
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
        if (!rootAgent) return;
        const mode = rec.delivery_mode === 'followup' ? 'followup' : 'steer';
        if (!delivered.has(rec.steer_id)) {
          const msg = await makeUserMessage(rec.message);
          if(rpcId) msg.source={kind:'user',rpcId};
          if (mode === 'followup' && typeof rootAgent.followup === 'function') {
            rootAgent.followup(msg);
          } else if (typeof rootAgent.steer === 'function') {
            rootAgent.steer(msg);
          } else {
            continue;
          }
          delivered.add(rec.steer_id);
        }
        await publish(join(dir, 'sack-' + key + '.json'), {
          steer_id: rec.steer_id,
          attempt_id: attempt,
          session_id: rootAgent.id,
          delivery_mode: mode,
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
      if (!name || (name.startsWith('steer-') && name.endsWith('.json'))) void drain();
    });
    watcher.on('error', () => { watcher?.close(); watcher = null; });
  } catch { /* The interval also covers filesystems without native notifications. */ }
  void drain();
  timer = setInterval(() => { void drain(); }, watcher ? 1000 : 100);
  timer.unref?.();
  return () => {
    watcher?.close();
    rootAgent = null;
    clearInterval(timer);
  };
}
