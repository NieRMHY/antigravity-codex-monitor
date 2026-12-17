import { mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { home, publish } from '../dsh-session.mjs';

function text(m) {
  return (m?.content || [])
    .filter((b) => b.type === 'text')
    .map((b) => b.text)
    .join('\n')
    .slice(0, 65536);
}

// Replay only user-visible turns. Never expose model context, injected reminders or tool inputs.
export function project(session) {
  let active;
  const turns = [];
  let used = 0;
  for (const { type, data, seq, time } of session.snapshotEvents(0)) {
    if (type === 'turn/start') active = undefined;
    if (type === 'user/message' && data.source?.kind === 'user') {
      active = { seq, time, request: data.source.rpcId, prompt: text(data), reply: '', status: 'running' };
      turns.push(active);
    }
    if (!active) continue;
    if (type === 'assistant/message') active.reply = text(data.message) || active.reply;
    if (type === 'turn/end') {
      active.status = data.reason?.kind === 'completed' ? 'completed' : 'failed';
      active.end = seq;
      active = undefined;
    }
  }
  const recent = [];
  for (const turn of turns.reverse()) {
    used += turn.prompt.length + turn.reply.length;
    if (used > 240000 || recent.length >= 100) break;
    recent.push(turn);
  }
  return recent.reverse();
}

export async function watchSessions(ctx) {
  const folder = join(home, 'live');
  await mkdir(folder, { recursive: true, mode: 0o700 });
  const pending = new Map();
  const writing = new Map();
  const update = async (session) => {
    const name = session.id + '.json';
    const raw = await readFile(join(home, 'origins', name), 'utf8').catch((e) => {
      if (e.code === 'ENOENT') return readFile(join(home, 'pending', name), 'utf8');
      throw e;
    });
    const owner = JSON.parse(raw);
    if (!owner.conversation) return;
    const pressure = ctx.get('sessionProjections')?.getProjections(session, ['contextPressure'])
      ?.values?.contextPressure;
    const data = {
      conversation: owner.conversation,
      seq: session.seq,
      updated: Date.now(),
      pressure,
      turns: project(session),
    };
    await publish(join(folder, name), data);
  };
  ctx.on('session/event', (session, { type }) => {
    if (
      !/^session-[\w-]{1,128}$/.test(session.id) ||
      session.header.origin === 'subagent' ||
      !['user/message', 'assistant/message', 'turn/end', 'compaction/summary'].includes(type)
    )
      return;
    if (pending.has(session)) return;
    pending.set(
      session,
      setTimeout(() => {
        pending.delete(session);
        const task = (writing.get(session) || Promise.resolve())
          .then(() => update(session))
          .catch((e) => {
            if (e.code !== 'ENOENT') console.warn('Monitor session sync', String(e));
          })
          .finally(() => {
            if (writing.get(session) === task) writing.delete(session);
          });
        writing.set(session, task);
      }, 120),
    );
  });
  ctx.effect(() => () => {
    for (const t of pending.values()) clearTimeout(t);
  });
}
