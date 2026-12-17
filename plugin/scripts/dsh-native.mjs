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
    await runNative(ctx, req, send, new AbortController().signal);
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
