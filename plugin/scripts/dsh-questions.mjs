import { randomUUID } from 'node:crypto';
import { readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

async function publish(file, value) {
  const temp = file + '.' + randomUUID() + '.tmp';
  await writeFile(temp, JSON.stringify(value), { mode: 0o600, flag: 'wx' });
  await rename(temp, file);
}

export function apply(ctx) {
  const dir = process.env.AGCM_DSH_QDIR;
  const attempt = process.env.AGCM_DSH_ATTEMPT;
  if (!dir || !attempt) return;
  // Keep the private channel out of the environment inherited by subsequently spawned tools.
  delete process.env.AGCM_DSH_QDIR;
  let session = process.env.AGCM_DSH_SESSION;
  ctx.on('agent/created', ({ agent }) => {
    if (!session && agent.session.header.origin !== 'subagent') session = agent.id;
  });
  ctx.on(
    'user-questions/request',
    async (request, next) => {
      const { agent, questions, signal } = request;
      if (
        !agent ||
        agent.id !== session ||
        ctx.get('agents')?.get(agent.id) !== agent ||
        agent.session.header.origin === 'subagent' ||
        questions.some((q) => q.intent)
      )
        return next();
      return bridgeQuestion(dir, attempt, request);
    },
    { prepend: true },
  );
}

export async function bridgeQuestion(dir, attempt, { agent, questions, signal }, approval = false) {
  signal?.throwIfAborted();
  const id = randomUUID();
  const key = { attempt_id: attempt, question_id: id, session_id: agent.id };
  const req = join(dir, 'req-' + id + '.json');
  await publish(req, { ...key, questions, ...(approval ? { approval: true } : {}) });
  try {
    for (;;) {
      signal?.throwIfAborted();
      let answer;
      try {
        answer = JSON.parse(await readFile(join(dir, 'ans-' + id + '.json'), 'utf8'));
      } catch (err) {
        if (err.code !== 'ENOENT' && !(err instanceof SyntaxError)) throw err;
      }
      if (
        answer &&
        answer.attempt_id === attempt &&
        answer.question_id === id &&
        answer.session_id === agent.id &&
        typeof answer.reply_id === 'string' &&
        /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(answer.reply_id) &&
        Array.isArray(answer.answers) &&
        answer.answers.length === questions.length &&
        questions.every((q, i) => {
          const a = answer.answers[i];
          return (
            a?.id === q.id &&
            Array.isArray(a.selected) &&
            a.selected.every((v) => q.options?.some((o) => o.label === v)) &&
            (a.custom === undefined || typeof a.custom === 'string') &&
            (q.multiSelect || a.selected.length + Number(a.custom !== undefined) <= 1)
          );
        })
      ) {
        signal?.throwIfAborted();
        await publish(join(dir, 'ack-' + encodeURIComponent(answer.reply_id) + '.json'), {
          ...key,
          reply_id: answer.reply_id,
        });
        return { answers: answer.answers };
      }
      await delay(80, undefined, { signal });
    }
  } finally {
    await unlink(req).catch((err) => {
      if (err.code !== 'ENOENT') throw err;
    });
  }
}
