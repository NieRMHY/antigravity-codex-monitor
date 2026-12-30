import { requestRegistry } from '../dsh-stop.mjs';
import { convertSchedule } from '../dsh-upgrade.mjs';
import { scheduleCapable } from '../dsh-alerts.mjs';
import { installAutomation } from '../dsh-automation.mjs';
import { canMoveHistory, control } from '../dsh-management.mjs';
import { catalog } from '../dsh-catalog.mjs';
import { watchSessions } from './sync.mjs';
import { createServer } from 'node:net';
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { link, mkdir, readFile, stat, unlink, utimes, writeFile } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { home, capabilities, installGuard, publish, runNative } from '../dsh-session.mjs';

export async function startBridge(ctx, role='desktop', run=runNative) {
  if (!ctx.on || !ctx.get?.('agents') || !ctx.get('agentPresets') || !ctx.get('workingDirectory')) return;
  installGuard(ctx);
  await watchSessions(ctx,role);
  await mkdir(home, { recursive: true, mode: 0o700 });
  const automation=installAutomation(ctx,role);
  const instance=automation.instance;
  const registry=requestRegistry(instance,automation.outcomes);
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
        ['stopDispatch','dispatchStopStatus'].includes(req.action) ?
          Promise.resolve().then(()=>send({type:'result',data:registry.control(req)})) :
        req.action === 'convertSchedule' ? convertSchedule(ctx,role,automation,req).then(data=>send({type:'result',data})) :
        req.action === 'sessionWriter' ? Promise.resolve().then(()=>send({type:'result',data:{
          attached:!!ctx.get('agents').get(req.sid),instance}})) :
        req.action === 'scheduleControl' ? automation.scheduleControl(req).then(data=>send({type:'result',data})) :
        req.action === 'stopScheduleTurn' ? Promise.resolve().then(()=>send({type:'result',data:automation.stopScheduleTurn(req)})) :
        req.action === 'schedulePeer' ? automation.peer(req).then(data=>send({type:'result',data})) :
        req.action === 'automationReview' ? automation.review(req).then(data=>send({type:'result',data})) :
        req.action === 'automationEdit' ? automation.edit(req) : req.action === 'models'
          ? catalog({
              get: (key) => ctx.get(key),
              llm: ctx.get('llm'),
              agentDefaultModel: ctx.get('agentDefaultModel'),
            }).then((rows) => send({ type: 'models', rows }))
          : ['sessions', 'read', 'inspect', 'workspace', 'sessionEvents'].includes(req.action)
            ? control(ctx, req, controller.signal).then((data) => send({ type: 'result', data }))
            : registry.execute(ctx, req, send, controller, run);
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
  const nativeMove = canMoveHistory(provider, ctx.get('workspaceRegistry'));
  const info = { ...caps, sessionSync:2, sessionOwnership:1, goalReports:1, role, instance, automation:2, monitorAlerts:2, monitorSchedule:scheduleCapable(ctx)?1:0, nativeMove, port: server.address().port, key: key.toString('hex') };
  info.sessionEvents = 1;
  info.scheduleStop = 1;
  info.scheduleControl = 1;
  info.dispatchStop = 1;
  info.resumeWait = 120;
  // The process registered by the SDK may be a child of a CLI shim. The
  // startup id only correlates launches; callers must still authenticate.
  if (role === 'sdk') {
    info.pid = process.pid;
    if (/^[0-9a-f]{32}$/.test(process.env.AGCM_SDK_START || '')) info.startId = process.env.AGCM_SDK_START;
  }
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
