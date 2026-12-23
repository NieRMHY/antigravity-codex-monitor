import { scheduleCapable } from '../dsh-alerts.mjs';
import { installAutomation } from '../dsh-automation.mjs';
import { control } from '../dsh-management.mjs';
import { catalog } from '../dsh-catalog.mjs';
import { watchSessions } from './sync.mjs';
import { createServer } from 'node:net';
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { link, mkdir, readFile, stat, unlink, utimes, writeFile } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { home, capabilities, installGuard, publish, runNative } from '../dsh-session.mjs';

export async function startBridge(ctx, role='desktop') {
  if (!ctx.on || !ctx.get?.('agents') || !ctx.get('agentPresets') || !ctx.get('workingDirectory')) return;
  installGuard(ctx);
  if(role==='desktop')await watchSessions(ctx);
  await mkdir(home, { recursive: true, mode: 0o700 });
  const automation=installAutomation(ctx,role);
  const instance=automation.instance;
  const file = join(home,role==='desktop'?'bridge.json':'sdk-bridge.json'),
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
        req.action === 'automationReview' ? automation.review(req).then(data=>send({type:'result',data})) :
        req.action === 'automationEdit' ? automation.edit(req) : req.action === 'models'
          ? catalog({
              get: (key) => ctx.get(key),
              llm: ctx.get('llm'),
              agentDefaultModel: ctx.get('agentDefaultModel'),
            }).then((rows) => send({ type: 'models', rows }))
          : ['sessions', 'read', 'inspect', 'workspace'].includes(req.action)
            ? control(ctx, req, controller.signal).then((data) => send({ type: 'result', data }))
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
  const provider = ctx.get('sessionPersistence');
  const nativeMove = typeof provider?.locate === 'function' &&
    typeof provider?.acquireWriteLease === 'function' &&
    typeof ctx.get('workspaceRegistry')?.indexHeader === 'function';
  const info = { ...caps, role, instance, automation:1, monitorAlerts:1, monitorSchedule:scheduleCapable(ctx)?1:0, nativeMove, port: server.address().port, key: key.toString('hex') };
  // Report the generation that actually started, even if a later installer
  // has already replaced the files on disk.
  const revision = basename(dirname(dirname(fileURLToPath(import.meta.url))));
  if (/^[a-f0-9]{20}$/.test(revision)) info.bridgeRevision = revision;
  let broken;
  const mine = async () => {
    const raw = await readFile(file, 'utf8');
    let parsed;
    try { parsed = JSON.parse(raw); } catch {}
    if (typeof parsed?.key === 'string' && parsed.key && parsed.key !== info.key) return false;
    if (parsed?.key === info.key && parsed.port === info.port && parsed.version === info.version) {
      broken = undefined;
      return true;
    }
    // A different host may be publishing. Require two identical observations
    // and the same file we registered, then create exclusively as for ENOENT.
    const current = await stat(file, {bigint:true});
    const previous = broken;
    broken = raw;
    if (raw === previous && current.ino === registered?.ino && current.dev === registered.dev &&
        !stopped && await readFile(file, 'utf8') === raw) {
      await unlink(file);
      throw Object.assign(Error('Damaged descriptor'), {code:'ENOENT'});
    }
    throw Error('Waiting for a complete descriptor');
  };
  let timer, stopped = false, refreshing = false, replaced = false;
  const refresh = async () => {
    if (stopped || refreshing || replaced) return;
    refreshing = true;
    try {
      if (!(await mine())) {
        // A different generation has taken over. Never reclaim its file.
        replaced = true;
        clearInterval(timer);
      } else if (!stopped) {
        await utimes(file, new Date(), new Date());
      }
    } catch (error) {
      if (error.code !== 'ENOENT' || stopped) return;
      // Republish a lost descriptor only if the destination is still absent.
      // Link a finished private file so a concurrent reload always wins.
      const tmp = file + '.' + randomBytes(12).toString('hex');
      try {
        await writeFile(tmp, JSON.stringify(info), { mode: 0o600, flag: 'wx' });
        if (!stopped) {
          await link(tmp, file);
          registered = await stat(tmp, {bigint:true});
          broken = undefined;
        }
      } finally {
        await unlink(tmp).catch(() => {});
      }
    } finally {
      refreshing = false;
    }
  };
  let inflight, registered;
  ctx.effect(() => async () => {
    stopped = true;
    clearInterval(timer);
    for (const socket of clients) socket.destroy();
    server.close();
    await inflight;
    if (await mine().catch(() => false)) await unlink(file).catch(() => {});
  });
  inflight = publish(file, info).catch((error) => console.warn('Monitor bridge registration', error.code));
  await inflight;
  registered = await stat(file, {bigint:true}).catch(() => undefined);
  if (stopped) return;
  timer = setInterval(() => {
    if (!refreshing) inflight = refresh().catch(() => {});
  }, 4000);
  timer.unref();
}
