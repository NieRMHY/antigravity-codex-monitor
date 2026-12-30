import { listenApprovals, approvalPolicy } from './dsh-approval.mjs';
import { randomUUID } from 'node:crypto';
import { readFile, rename, stat, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

export async function publish(file, value) {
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
  const resume = !!session;
  const normal = process.env.AGCM_DSH_NORMAL === '1';
  const readonly = process.env.AGCM_DSH_READONLY === '1';
  delete process.env.AGCM_DSH_NORMAL;
  delete process.env.AGCM_DSH_READONLY;
  ctx.on('agent/created', ({ agent }) => {
    if (!session && agent.session.header.origin !== 'subagent') session = agent.id;
    if (normal && session === agent.id && agent.session.header.origin !== 'subagent') {
      const sandbox = ctx.get('sandboxPolicy');
      const priorNever = resume && (sandbox.overrideOf(agent.session) ?? sandbox.defaultMode) !== 'read-only' &&
        ctx.get('approval')?.overrideOf(agent.session) === 'never';
      // The CLI runner applies its preset *after* agent/created. Restore a
      // prior explicit never before the first model step or tool call.
      ctx.on('agent/pre-step', async (step,next)=>{
        if (step.agent === agent) {
          if ((priorNever || readonly) && approvalPolicy(ctx,agent)!=='never')
            agent.session.append('approval/policy', {policy:'never'});
          process.stdout.write(JSON.stringify({type:'monitor_policy',sessionId:agent.session.id,
            approvalPolicy:approvalPolicy(ctx,agent),permission:ctx.get('permissionPresets')?.current(agent.session)})+'\n');
        }
        return next();
      }, {prepend:true});
      listenApprovals(ctx, agent, {dir,attempt,readonly,cwd:process.cwd(),
        current: () => ctx.get('agents')?.get(agent.id) === agent});
    }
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

export async function bridgeQuestion(dir, attempt, { agent, questions, signal, manualTimeoutMs }, approval = false, id = randomUUID()) {
  signal?.throwIfAborted();
  const key = { attempt_id: attempt, question_id: id, session_id: agent.id };
  const req = join(dir, 'req-' + id + '.json');
  const wait = join(dir, 'waiting-' + id);
  const timeout = !approval && manualTimeoutMs;
  let deadline = timeout ? Date.now() + timeout : Infinity;
  await publish(req, { ...key, questions, ...(approval ? { approval: true, native: approval } : {}),
                       ...(timeout ? {timed:true} : {}) });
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
      // The worker refreshes this marker only while the grant is live. It
      // carries no answer or authority. A lost worker cannot hold a form open.
      if (Date.now() >= deadline) {
        const last = await stat(wait).catch(() => null);
        if (!last || last.mtimeMs + timeout <= Date.now())
          throw new DOMException('Question timed out', 'TimeoutError');
        deadline = last.mtimeMs + timeout;
      }
      await delay(80, undefined, { signal });
    }
  } finally {
    if (timeout) await unlink(wait).catch(() => {});
    await unlink(req).catch((err) => {
      if (err.code !== 'ENOENT') throw err;
    });
  }
}
