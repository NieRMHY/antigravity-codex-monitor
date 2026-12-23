import { control } from './dsh-management.mjs';
import { runNative, installGuard, capabilities } from './dsh-session.mjs';

export function apply(ctx) {
  const exit = ctx.get('appExit');
  const send = (row) => process.stdout.write(JSON.stringify(row) + '\n');
  installGuard(ctx);
  async function start() {
    await ctx.get('loader')?.await();
    const input = [];
    for await (const chunk of process.stdin) input.push(chunk);
    const req = JSON.parse(Buffer.concat(input).toString('utf8'));
    if (req.action === 'capabilities') return send(await capabilities(ctx));
    if (['sessions', 'read', 'inspect'].includes(req.action))
      return send({ type: 'result', data: await control(ctx, req) });
    const controller = new AbortController();
    if (req.action !== 'monitor_watch') return runNative(ctx, req, send, controller.signal);
    const parent = Number(process.env.MONITOR_WATCH_PARENT);
    if (!Number.isInteger(parent) || parent < 1) throw Error('Missing watch owner');
    const lease = setInterval(() => {
      try { process.kill(parent, 0); } catch { controller.abort(); }
    }, 1500);
    try {
      await runNative(ctx, { ...req, sdk:true }, send, controller.signal);
    } finally {
      clearInterval(lease);
    }
  }
  const hold = setInterval(() => {}, 1000);
  void start()
    .finally(() => clearInterval(hold))
    .then(
      () => exit(0),
      (error) => {
        send({ type: 'error', message: String(error) });
        exit(1);
      },
    );
}
