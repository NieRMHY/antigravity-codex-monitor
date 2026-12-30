"""Real DSH regression for a stale desktop scheduler starting before its bridge.

Run with the DSH CLI path. Append --repeat for the three-occurrence minutely rule.
"""
import json
import sys
import time
import uuid

from native_2811 import wait
from native_schedulers import auto, call, main, native, stop


# Delay only the first scan of Monitor's published turns in the returning
# process. Leave DSH's storage, scheduler, agent execution and clock untouched.
SLOW_SCAN = """\
import fs from 'node:fs/promises';
import { syncBuiltinESMExports } from 'node:module';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const root = process.env.DSH_HOME;
const live = join(root, 'antigravity-monitor', 'live');
const read = fs.readdir;
let held = false;
fs.readdir = async function(path, ...args) {
  if (!held && typeof path === 'string' && resolve(path) === live) {
    held = true;
    await fs.writeFile(join(root, 'scan-started'), String(Date.now()));
    await delay(5000);
    await fs.writeFile(join(root, 'scan-resumed'), String(Date.now()));
  }
  return read.call(this, path, ...args);
};
syncBuiltinESMExports();
"""


def scenario(ready, queues, requests, cwd):
    count = 3 if '--repeat' in sys.argv[2:] else 1
    home = auto.root()
    desktop_file = home.parent / 'storages' / 'schedule.json'
    proc, desktop = ready('desktop')
    at = int(time.time()) + (15 if count == 3 else 24)
    rule = time.strftime('DTSTART:%Y%m%dT%H%M%SZ', time.gmtime(at))
    rule += f'\nRRULE:FREQ=MINUTELY;COUNT={count}'
    queues['desktop'].append(call('schedule_create', dict(
        title='desktop return', prompt='report once', target='this_session', rrule=rule,
    ), 'standard'))
    body = dict(action='run', request='monitor-' + uuid.uuid4().hex, session='', agent='standard',
                cwd=str(cwd), sandbox='read-only', permission='read-only', prompt='set timer',
                effort='low', noSubagents=True)
    host = auto.prepare(dict(conversation='chat-a', id=uuid.uuid4().hex), body, desktop)
    result = list(native.desktop_rows(dict(body, host=host), timeout=30))
    assert result[-1]['ok'], result[-3:]
    baseline = len(requests['desktop'])

    def session():
        return auto.panel('chat-a')['sessions'][0]

    sid = session()['sid']
    plan = session()['plans'][0]['id']

    def runs():
        with auto.ledger() as db:
            return [tuple(r) for r in db.execute(
                'SELECT slot,state,message FROM runs WHERE plan=? ORDER BY slot', (plan,))]

    def turns():
        return json.loads((home / 'live' / (sid + '.json')).read_bytes())['turns']

    def desktop_tasks():
        return json.loads(desktop_file.read_bytes())['tables']['tasks']

    def describe(label):
        item = desktop_tasks().get(plan, {})
        record = item.get('record', {})
        fields = {k: item.get(k) for k in ('status', 'updatedAt', 'revision', 'lastDelivery',
                                             'pendingDelivery', 'deliveryHistory')}
        fields.update(due=record.get('scheduledAt'), revisionInRecord=record.get('revision'))
        with auto.ledger() as db:
            copies = [tuple(r) for r in db.execute(
                'SELECT host,state,modified FROM replicas WHERE plan=? ORDER BY rowid', (plan,))]
            issues = [tuple(r) for r in db.execute(
                'SELECT s.issue,p.issue,t.revision FROM sessions s JOIN plans p ON s.sid=p.sid '
                'JOIN plan_targets t ON p.id=t.id WHERE p.id=?', (plan,))]
        print(label, 'desktop native', json.dumps(fields), 'copies', copies, 'issues/revision', issues, flush=True)

    if count == 3:
        wait(lambda: len(runs()) == 1 and runs()[0][1] == 'completed', 42)
    stop(proc)
    _, sdk = ready('sdk')
    wait(lambda: session()['host'] == 'sdk', 35)
    for expected in range(2 if count == 3 else 1, count + 1):
        wait(lambda: len(runs()) == expected and runs()[-1][1] == 'completed', 85)
    wait(lambda: session()['plans'][0]['status'] == 'ended')

    def detached():
        rows = list(native.desktop_rows(dict(host=sdk, action='sessionWriter', sid=sid), timeout=5))
        status = next(r['data'] for r in rows if r['type'] == 'result')
        assert status['instance'] == sdk['instance']
        return status['attached'] is False

    # A still-attached SDK writer would prevent the actual startup race.
    wait(detached, 28)
    prior = runs()
    assert [(slot, status) for slot, status, _ in prior] == [
        ((at + 60 * i) * 1000, 'completed') for i in range(count)]
    assert desktop_tasks()[plan]['status'] == 'active'
    assert len(turns()) == count + 1
    calls = {k: len(v) for k, v in requests.items()}
    assert calls == {'desktop': baseline + (1 if count == 3 else 0), 'sdk': min(2, count)}
    print('SDK ended, writer detached, desktop copy active', plan, prior, calls, flush=True)

    describe('before return')
    preload = cwd / 'slow-scan.mjs'
    preload.write_text(SLOW_SCAN, encoding='utf8')
    ready('desktop', desktop['instance'], preload=preload)
    wait(lambda: (home.parent / 'scan-resumed').exists(), 12)
    describe('bridge ready')
    time.sleep(5)
    describe('after refresh')
    after = {k: len(v) for k, v in requests.items()}
    projected = turns()
    print('desktop returned', after, 'turns', [(t['seq'], t['source'], t['status']) for t in projected],
          'runs', runs(), 'desktop copy present', plan in desktop_tasks(), flush=True)
    # Replayed turns can bypass the ledger. Check actual model traffic and
    # native projection even when all replies have identical text.
    assert after == calls, 'stale desktop replayed an already completed occurrence'
    assert runs() == prior
    assert len(projected) == count + 1
    assert sum(t['source'] == 'schedule' and t['status'] == 'completed' for t in projected) == count
    assert session()['plans'][0]['status'] == 'ended'
    try:
        wait(lambda: plan not in desktop_tasks(), 12)
    finally:
        describe('cleanup')
    print('PASS returning desktop discarded its obsolete copy without replay')


if __name__ == '__main__':
    main(scenario)
