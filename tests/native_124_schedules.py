"""Issue 124. Real DSH clock and two schedulers, disposable profile and loopback model.

python tests/native_124_schedules.py path/to/lib/bin.js pause|queue|migrate sdk|desktop standard|ptc
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import subprocess
import sys
import time
from unittest.mock import patch
from uuid import uuid4

import native_schedulers as fixture
from native_schedulers import auto, call, native, stop
from native_schedule_stop import HeldReply, Provider, until


def scenario(ready, queues, requests, cwd):
    mode, role, preset = sys.argv[2:]
    proc, host = ready(role)
    other = 'desktop' if role == 'sdk' else 'sdk'
    owner = 'chat-a'
    first = HeldReply('natural end')
    goal = HeldReply('unaffected goal')
    when = int(time.time()) + (40 if mode == 'migrate' else 25)

    def plan(title, offset=0, count=1, target='this_session'):
        start = time.strftime('DTSTART:%Y%m%dT%H%M%SZ', time.gmtime(when+offset))
        args = dict(title=title, prompt='fixture '+title, target=target,
                    rrule=start+f'\nRRULE:FREQ=MINUTELY;COUNT={count}')
        return call('schedule_create', args, preset)

    def submit(bridge, sid='', is_goal=False):
        req = dict(action='run', request=uuid4().hex, session=sid, monitorResume=bool(sid),
                   agent=preset, effort='low', cwd=str(cwd), sandbox='read-only', permission='read-only',
                   prompt='isolated schedule fixture', noSubagents=True, owner=owner,
                   dispatch=uuid4().hex, attempt=uuid4().hex)
        if is_goal:
            req['goal'] = dict(dir=str(cwd), rounds=1)
        else:
            chosen = auto.prepare(dict(conversation=owner, id=req['dispatch']), req,
                                  bridge if bridge['role']=='desktop' else None)
            assert chosen['instance'] == bridge['instance']
        rows = list(native.desktop_rows(dict(req, host=bridge), timeout=80))
        if is_goal:
            # No update_goal action. Only the configured one-round budget should end it.
            assert [r['text'] for r in rows if r['type']=='final']==['unaffected goal']
            assert [r['message'] for r in rows if r['type']=='error']==[
                'Error: Goal reached its configured limit of 1 rounds.']
        else:
            assert rows[-1].get('ok'), rows[-3:]
            assert sum(r['type']=='accepted' for r in rows)==1
        return next(r['sessionId'] for r in rows if r['type']=='session')

    def new_client(bridge):
        # A fresh Monitor process has only the private profile and its own
        # dispatch. Require it to rediscover the same scheduler from storage.
        command = """import json, sys
from native_schedulers import auto, native
req = json.load(sys.stdin)
host = auto.prepare(dict(conversation=req['owner'],id=req['dispatch']),req,native.descriptor())
rows = list(native.desktop_rows(dict(req,host=host),timeout=25))
assert rows[-1].get('ok') and sum(r['type']=='accepted' for r in rows)==1, rows[-3:]
assert next(r['sessionId'] for r in rows if r['type']=='session')==req['session']
print(host['instance'])
"""
        from pathlib import Path
        req = dict(action='run',request=uuid4().hex,session=sid,monitorResume=True,agent=preset,
                   effort='low',cwd=str(cwd),sandbox='read-only',permission='read-only',noSubagents=True,
                   prompt='reconnect after restart',owner=owner,dispatch=uuid4().hex,attempt=uuid4().hex)
        env = dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent)+os.pathsep+os.getenv('PYTHONPATH',''))
        result = subprocess.run([sys.executable,'-B','-c',command],env=env,input=json.dumps(req),
                                text=True,capture_output=True,timeout=40)
        assert result.returncode==0 and result.stdout.strip()==bridge['instance'],result.stderr[-500:]

    def control(bridge, scope='inspect', ids=(), snapshot=None, reject='', **extra):
        req = dict(action='scheduleControl', owner=owner, dispatch='test', sid=sid, host=bridge,
                   instance=bridge['instance'], scope=scope, ids=list(ids), operation=uuid4().hex,
                   revision=(snapshot or {}).get('control_revision',''))
        rows = list(native.desktop_rows(dict(req, **extra), timeout=18))
        if reject:
            assert not rows[-1]['ok'] and any(reject in r.get('message','') for r in rows), rows
            return
        assert rows[-1].get('ok'), rows[-3:]
        return next(r['data'] for r in rows if r['type']=='result')

    def query(sql, *args):
        with auto.ledger() as db:
            return [tuple(r) for r in db.execute(sql, args)]

    def runs():
        return query('SELECT plan,slot,state FROM runs WHERE sid=? ORDER BY slot', sid)

    def states():
        return dict(query('SELECT id,status FROM plans ORDER BY id'))

    def at(offset):
        time.sleep(max(0, when+offset-time.time()))

    with ThreadPoolExecutor(1) as pool:
        try:
            if mode == 'pause':
                queues[role].extend([plan('other',600), 'other session'])
                sibling = submit(host)
                queues[role].extend([plan('once',600,target='new_once'), plan('new',600,target='new'),
                                     plan('neighbor',14), plan('selected',count=4)])
            elif mode == 'migrate':
                queues[role].extend([plan('neighbor',count=2), plan('selected',count=2)])
            else:
                assert mode=='queue'
                # DSH holds a per-plan slot until idle. A second plan for the
                # same session can enqueue a real delivery while the first runs.
                queues[role].extend([plan('selected',count=4),plan('queued',7,count=4)])
            queues[role].append('scheduled')
            sid = submit(host)
            tasks = dict(query('SELECT title,id FROM plans'))
            selected = tasks['selected']
            initial = control(host)
            visible = {p['id'] for p in initial['plans']}
            assert visible=={tasks[k] for k in ('selected','neighbor','queued') if k in tasks}
            assert time.time() < when
            if mode == 'migrate':
                neighbor = tasks['neighbor']
                applied = control(host,'pause_and_stop',[selected],initial)
                assert applied['turn']=='idle' and applied['state']=='applied'
                expected = {selected:'paused', neighbor:'active'}
                assert states()==expected
                peer, dst = ready(other)
                stop(proc)

                def bound(bridge):
                    return query('SELECT host,generation FROM sessions WHERE sid=?',sid)==[
                        (bridge['role'],bridge['instance'])]

                until('takeover',lambda: bound(dst),30)
                control(dst,'pause_schedules',[neighbor],initial,reject='Refresh')
                assert states()==expected
                new_client(dst)
                back, fresh = ready(role,host['instance'])
                assert bound(dst) and fresh['instance']!=host['instance']
                until('first fired',lambda: runs()==[(neighbor,when*1000,'completed')],60)
                assert states()[selected]=='paused'
                stop(peer)
                until('return',lambda: bound(fresh),30)
                new_client(fresh)
                ready(other,dst['instance'])
                assert bound(fresh)
                at(68)
                assert runs()==[(neighbor,(when+x)*1000,'completed') for x in (0,60)], runs()
                assert set(states())==set(expected) and states()[selected]=='paused'
                assert sum(map(len,requests.values()))==7
                print('PASS idle combo, both hosts restarted, two handoffs, unchanged IDs, one writer per slot',role)
                return
            queues[role].append(first)
            assert first.started.wait(45)
            live = until('active',lambda: control(host)['run'])
            assert live['plans']==[selected], live
            if mode=='queue':
                def committed():
                    if role == 'sdk':
                        return query('SELECT message FROM deliveries WHERE plan=? AND slot=? AND sid=?',
                                     tasks['queued'], (when+7)*1000, sid)
                    # Only the SDK's dsh-storage backend journals to deliveries.
                    # Desktop persists the same identity in its native schedule store.
                    store = auto.root().parent/'storages'/'schedule.json'
                    try:
                        records = json.loads(store.read_bytes())['tables']['tasks']
                    except (FileNotFoundError, json.JSONDecodeError):
                        return False
                    receipt = records[tasks['queued']].get('lastDelivery') or {}
                    if not receipt.get('messageId') or receipt.get('targetSessionId') != sid:
                        return False
                    slot = datetime.fromisoformat(receipt['scheduledAt'].replace('Z', '+00:00'))
                    return slot.timestamp() == when+7
                until('committed second delivery', committed, 25)
                # The SDK journals delivery before committing its native schedule.
                # Wait for both next slots to reach the control snapshot. Using
                # a pre-sync revision here can correctly trigger a stale rejection.
                def advanced():
                    snap = control(host)
                    due = {p['id']: datetime.fromisoformat(p['due'].replace('Z', '+00:00')).timestamp()
                           for p in snap['plans']}
                    if due == {selected: when+60, tasks['queued']: when+67}:
                        return snap
                snap = until('both next slots visible to schedule control', advanced, 15)
                assert snap['run'] == live, snap
                assert runs()==[(selected,when*1000,'running')], runs()
                result = control(host,'pause_and_stop',[selected,tasks['queued']],snap)
                assert result['turn']=='stopped' and result['state']=='applied',result
                first.release.set()
                print('PASS second delivery committed during first, combo stopped',role,flush=True)
                at(136)
                assert runs()==[(selected,when*1000,'aborted')], runs()
                assert states()=={selected:'paused',tasks['queued']:'paused'} and len(requests[role])==4
                assert submit(host,sid)==sid and len(requests[role])==5
                print('PASS queue silent through two subsequent slots, same session reusable',role)
                return

            assert sibling!=sid and len(tasks)==5
            before = states()
            grants = auto.panel(owner)['sessions']
            queues[role].append(goal)
            future = pool.submit(submit,host,sibling,True)
            assert goal.started.wait(6),future.result(2)
            snap = control(host)
            for name in ('once','new','other'):
                control(host,'pause_schedules',[tasks[name]],snap,reject='Specify')
            control(host,'pause_schedules',[selected],initial,reject='Refresh')
            control(host,'pause_schedules',[selected],snap,reject='Refresh',owner='chat-b')
            control(host,'pause_schedules',[selected],snap,reject='Refresh',instance='retired')
            assert states()==before
            result = control(host,'pause_schedules',[selected],snap)
            assert result['turn']=='unchanged' and result['state']=='applied',result
            assert states()==dict(before,**{selected:'paused'})
            assert not future.done() and runs()==[(selected,when*1000,'running')]
            goal.release.set()
            first.release.set()
            assert future.result(10)==sibling
            assert {s['sid']:s['policy'] for s in grants}=={
                s['sid']:s['policy'] for s in auto.panel(owner)['sessions']}
            expected = [(selected,when*1000,'completed'),(tasks['neighbor'],(when+14)*1000,'completed')]
            until('untouched neighbor',lambda: runs()==expected,35)
            print('PASS natural end, neighbor completed, independent targets and Goal unaffected',role,flush=True)
            at(68)
            assert runs()==expected and states()[selected]=='paused'
            target = next(p for p in control(host)['plans'] if p['id']==selected)
            edit = dict(host=host,action='automationEdit',owner=owner,sid=sid,task=selected,
                        operation='resume',modified=target['modified'])
            assert list(native.desktop_rows(edit,timeout=12))[-1]['ok']
            assert states()[selected]=='active'
            at(128)
            assert runs()==expected+[(selected,(when+120)*1000,'completed')], runs()
            print('PASS skipped while paused, resumed on original cadence',role,preset)
        finally:
            first.release.set()
            goal.release.set()


if __name__=='__main__':
    with patch.object(fixture,'MockDshMessagesHandler',Provider):
        fixture.main(scenario)
