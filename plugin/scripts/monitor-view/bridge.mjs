import { catalog } from '../dsh-catalog.mjs';
import { watchSessions } from './sync.mjs';
import { createServer } from 'node:net';
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { mkdir, readFile, unlink, utimes } from 'node:fs/promises';
import { join } from 'node:path';
import { home, capabilities, installGuard, publish, runNative } from '../dsh-session.mjs';

export async function startBridge(ctx) {
  if (!ctx.on || !ctx.get?.('agents') || !ctx.get('agentPresets') || !ctx.get('workingDirectory')) return;
  installGuard(ctx);
  await watchSessions(ctx);
  await mkdir(home, { recursive: true, mode: 0o700 });
  const file = join(home, 'bridge.json'),
    key = randomBytes(32);
  const clients = new Set(),
    used = new Set();
  const sign = (data) => createHmac('sha256', key).update(data).digest('hex');
  const server = createServer((socket) => {
    clients.add(socket);
    const controller = new AbortController();
    socket.on('error', () => socket.destroy());
    socket.once('close', () => {
      clients.delete(socket);
      controller.abort();
    });
    socket.setTimeout(5000, () => socket.destroy());
    socket.setEncoding('utf8');
    let buf = '',
      nonce = '';
    const send = (r) => {
      if (!socket.destroyed) socket.write(JSON.stringify(r) + '\n');
    };
    socket.on('data', function receive(data) {
      buf += data;
      if (buf.length > 4 * 1024 * 1024) return socket.destroy();
      if (!buf.includes('\n')) return;
      const line = buf.slice(0, -1);
      buf = '';
      if (!nonce) {
        if (!/^[a-f0-9]{32}$/.test(line)) return socket.destroy();
        nonce = line;
        if (used.has(nonce)) return socket.destroy();
        socket.write(sign('host:' + nonce) + '\n');
        return;
      }
      socket.off('data', receive);
      const raw = line.slice(64);
      if (
        !/^[a-f0-9]{64}/.test(line) ||
        !timingSafeEqual(Buffer.from(line.slice(0, 64)), Buffer.from(sign(nonce + raw)))
      )
        return socket.destroy();
      if (used.has(nonce)) return socket.destroy();
      used.add(nonce);
      let req;
      try {
        req = JSON.parse(raw);
      } catch {
        return socket.destroy();
      }
      socket.setTimeout(0);
      const action =
        req.action === 'models'
          ? catalog({
              get: (key) => ctx.get(key),
              llm: ctx.get('llm'),
              agentDefaultModel: ctx.get('agentDefaultModel'),
            }).then((rows) => send({ type: 'models', rows }))
          : runNative(ctx, req, send, controller.signal);
      action
        .then(
          () => send({ type: 'closed', ok: true }),
          (e) => {
            send({ type: 'error', message: String(e) });
            send({ type: 'closed', ok: false });
          },
        )
        .finally(() => socket.end());
    });
  });
  const caps = await capabilities(ctx);
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve));
  const info = { ...caps, port: server.address().port, key: key.toString('hex') };
  const mine = async () => JSON.parse(await readFile(file, 'utf8')).key === info.key;
  let timer;
  ctx.effect(() => async () => {
    clearInterval(timer);
    for (const socket of clients) socket.destroy();
    server.close();
    if (await mine().catch(() => false)) await unlink(file).catch(() => {});
  });
  await publish(file, info);
  timer = setInterval(async () => {
    if (await mine().catch(() => false)) await utimes(file, new Date(), new Date()).catch(() => {});
  }, 4000);
  timer.unref();
}
