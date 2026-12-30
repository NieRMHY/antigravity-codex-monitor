"""Real DSH 0.3.0-rc.4 with isolated homes, native schedules and a loopback model."""
import json
import sys
import time
import uuid
from native_schedulers import auto, native, call, main, stop


def wait(check, seconds=25):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if check():
            return
        time.sleep(.2)
    raise AssertionError(f"Timed out at {check.__code__.co_firstlineno}")


def scenario(ready, queues, requests, cwd):
    mode, first, preset = sys.argv[2:5]
    second = 'desktop' if first == 'sdk' else 'sdk'
    import subprocess
    if mode=='checkout':
        from test_dsh_checkout import initialize
        initialize(cwd)
        tree=cwd.parent/'worktrees'/uuid.uuid4().hex[:24]
        tree.parent.mkdir()
        subprocess.run(['git','-C',str(cwd),'worktree','add','--detach',str(tree),'HEAD'],check=True)
    if mode in ('inflight','busy','withdraw'):
        import native_schedulers as n, threading
        handle=n.MockDshMessagesHandler.do_POST
        released=threading.Event()
        class Slow(n.MockDshMessagesHandler):
            def do_POST(self):
                if self.path.endswith('messages') and len(requests[first])==2 and not released.is_set():
                    released.set()
                    if mode in ('busy','withdraw'):
                        import os
                        time.sleep(int(os.environ.get('MONITOR_TEST_BUSY_SECONDS',4)))
                    else:
                        time.sleep(7)
                        return
                return handle(self)
        n.MockDshMessagesHandler=Slow
    proc, host = ready(first)
    owner = 'chat-a'
    state = lambda: auto.panel(owner)['sessions'][0]

    def run(descriptor, sid='', sandbox='read-only', **extra):
        req = dict(action='run', request=uuid.uuid4().hex, session=sid, monitorResume=bool(sid),
                   agent=preset, effort='low', cwd=str(cwd), sandbox=sandbox, permission=sandbox,
                   prompt='local fixture', noSubagents=True)
        req.update(extra)
        chosen = auto.prepare(dict(conversation=owner, id=uuid.uuid4().hex), req,
                              descriptor if descriptor['role'] == 'desktop' else None)
        if mode=='peer' and sid and descriptor['role']=='desktop' and chosen['role']=='sdk' and len(state()['plans'])==1:
            # Direct desktop input exercises this same attached tool context.
            # Keep the native scheduler on SDK, including during this worker.
            with auto.ledger(True) as db:
                db.execute("UPDATE tickets SET host='desktop',instance=? WHERE token=?",
                    (descriptor['instance'],req['automationToken']))
            chosen=descriptor
        assert chosen['instance'] == descriptor['instance']
        turns = list(native.desktop_rows(dict(req, host=chosen), timeout=155 if mode=="busy" else 45))
        if mode=='busy' and sid:
            assert sum(row.get('status')=='waiting_for_idle' for row in turns)==1, turns[-4:]
            assert sum(row['type']=='accepted' and row.get('request')==req['request'] for row in turns)==1, turns[-4:]
        assert turns[-1].get('ok'), turns[-4:]
        return [x['result'] for x in turns if x['type'] == 'tool_result']

    def schedule(target, at, count=1):
        rule = time.strftime('DTSTART:%Y%m%dT%H%M%SZ', time.gmtime(at))
        return dict(title='fixture '+target, prompt='scheduled '+target,
                    rrule=rule+f'\nRRULE:FREQ=MINUTELY;COUNT={count}', target=target)

    when = int(time.time()) + (16 if mode == 'targets' else 39 if mode == 'transfer' else 180)
    args = schedule('this_session', when)
    now=time.time()
    plans=lambda:state()['plans']
    if mode=='noplan':
        run(host)
        sid=state()['sid']
        stop(proc)
        _,other=ready(second)
        run(other,sid)
        assert state()['sid']==sid and state()['host']==second
        assert not plans() and all(len(r)==1 for r in requests.values())
        assert len(requests[second][0]['messages'])>len(requests[first][0]['messages'])
        print('PASS',first,'to',second,'one job each, no plan, same session with context')
    elif mode=='scope':
        kinds=['this_session','new_once','new']
        for k in kinds:
            queues[first].append(call('schedule_create',dict(schedule(k,when),title='scope-'+k),preset))
        run(host)
        sid=state()['sid']
        items={p['kind']:p for p in plans()}
        assert set(items)==set(kinds)
        for k,p in items.items():
            queues[first].append(call('schedule_view',{'id':p['id']},preset))
        visible=run(host,sid)
        assert len(visible)==3 and all(p['title'] in r for r,p in zip(visible,items.values())),visible
        # Neither a different chat nor a sibling session in the original
        # chat may use an ID to enumerate or edit the creator's plans.
        for who in ['chat-b','chat-a']:
            owner=who
            queues[first].append(call('schedule_list',{},preset))
            for p in items.values():
                queues[first].append(call('schedule_view',{'id':p['id']},preset))
                for operation in (dict(action='update',active=False),dict(action='update',title='wrong'),dict(action='delete')):
                    queues[first].append(call('schedule_edit',dict(id=p['id'],expectedUpdatedAt=p['modified'],**operation),preset))
            replies=run(host)
            print(who,'new session',len(replies),'results',replies[0][:85],replies[1][:100])
            assert len(replies)==13
            assert not any(p['title'] in str(replies) or p['id'] in str(replies[0]) for p in items.values())
            assert all('not found' in x.lower() for x in replies[1:]),replies
            origin=next(s for s in auto.panel('chat-a')['sessions'] if s['sid']==sid)
            assert {p['kind']:p['modified'] for p in origin['plans']}=={k:p['modified'] for k,p in items.items()}
        for p in items.values():
            def edit(operation,**kw):
                origin=next(s for s in auto.panel('chat-a')['sessions'] if s['sid']==sid)
                t=next(x for x in origin['plans'] if x['id']==p['id'])
                req=dict(host=host,action='automationEdit',owner=owner,sid=sid,task=p['id'],operation=operation,modified=t['modified'],**kw)
                end=list(native.desktop_rows(req,timeout=15))[-1]
                assert end['ok'],end
            edit('pause')
            edit('resume')
            edit('update',prompt='owner')
            edit('delete')
        assert all(not s['plans'] for s in auto.panel('chat-a')['sessions'])
        print('PASS',first,preset,'three targets visible to creator only; 24 denied requests; pause,resume,update,delete by owner')
    elif mode=='checkout':
        args=schedule('this_session',int(now)+21)
        queues[first].append(call('schedule_create',args,preset))
        run(host)
        sid=state()['sid']; old=plans()[0]
        switch=dict(repo=str(cwd),source=str(cwd),target=str(tree),git=(tree/'.git').read_text().strip())
        run(host,sid,sandbox='workspace-write',worktree=True,cwd=str(tree),origin=str(cwd),attempt=uuid.uuid4().hex,
            checkoutSwitch=switch,agent='ptc')
        assert state()['environment'][-2]['preset']=='ptc'
        queues[first].append(call('write',dict(file_path='native-proof.txt',content='scheduled checkout'),'ptc'))
        wait(lambda: plans()[0]['execution']=='completed',44)
        assert (tree/'native-proof.txt').read_text()=='scheduled checkout' and not (cwd/'native-proof.txt').exists()
        queues[first].append(call('write',dict(file_path='denied.txt',content='denied'),preset))
        run(host,sid,worktree=True,cwd=str(tree),origin=str(cwd),attempt=uuid.uuid4().hex,agent=preset)
        assert not (tree/'denied.txt').exists() and not (cwd/'denied.txt').exists()
        assert plans()[0]['id']==old['id']
        print('PASS scheduled write only in worktree; deny after downgrade and same original id')
    elif mode=='conflict':
        queues[first].extend([call('schedule_create',dict(args,title=title),preset) for title in ('keep','drop','wait')])
        run(host)
        sid=state()['sid']; original={p['title']:p for p in plans()}
        def op(id, action, **kw):
            p=next(p for p in plans() if p['id']==id)
            req=dict(host=host,action='automationEdit',owner=owner,sid=sid,task=id,operation=action,modified=p['modified'],**kw)
            out=list(native.desktop_rows(req,timeout=12))
            assert out[-1]['ok'],out
        for target in ('new_once','new','this_session'):
            op(original['keep']['id'],'update',target=target,prompt='updated by owner',rule=args['rrule'])
            assert next(p for p in plans() if p['title']=='keep')['kind']==target
        op(original['drop']['id'],'delete')
        op(original['wait']['id'],'pause')
        print('PASS target changes and pause/delete')
        stop(proc)
        proc2, dst=ready(second)
        wait(lambda: state()['host']==second)
        _,restored=ready(first,host['instance'])
        time.sleep(5)
        assert len(plans())==2 and sorted(p['status'] for p in plans())==['active','paused']
        assert next(p for p in plans() if p['title']=='keep')['prompt']=='updated by owner'
        print('PASS stale host return, edited paused and deleted state preserved')
    elif mode=='lease':
        queues[first].append(call('schedule_create',args,preset))
        run(host)
        sid=state()['sid']
        other,dst=ready(second)
        time.sleep(13)
        import ctypes
        if sys.platform!='win32':
            raise RuntimeError("The suspended-process test uses the Windows process handle for this fixture.")
        nt=ctypes.WinDLL("ntdll"); handle=ctypes.c_void_p(int(proc._handle))
        assert nt.NtSuspendProcess(handle)==0
        try:
            time.sleep(27)
            print('after lease expiry',state()['host'])
            if first=='desktop':
                assert state()['host']=='desktop'
            else:
                assert state()['host']=='desktop',state()['issue']
        finally:nt.NtResumeProcess(handle)
        time.sleep(6)
        assert len(plans())==1 and state()['host']=='desktop'
        print('PASS suspended holder with/without active writer and resume')
    elif mode=='late':
        at=int(time.time())+12
        args=schedule('this_session',at)
        year=time.gmtime().tm_year+1
        dst_rule=f'DTSTART;TZID=America/New_York:{year}0307T090000\nRRULE:FREQ=DAILY;COUNT=10'
        queues[first].extend([call('schedule_create',args,preset),call('schedule_create',dict(args,rrule=dst_rule,title='dst'),preset)])
        results=run(host)
        assert len(plans())==2,results
        sid=state()['sid']; old=plans()
        zone=lambda:next(p for p in plans() if p['title']=='dst')
        original=zone()
        stop(proc)
        time.sleep(max(0,at-time.time()+5))
        new, dst=ready(second)
        wait(lambda: state()['host']==second)
        assert original['id']==zone()['id'] and original['rule']==zone()['rule'] and original['due']==zone()['due']
        print('PASS DST zone calendar and next UTC time preserved',zone()['due'])
        wait(lambda:any(p['execution']=='completed' for p in plans()),35)
        _, restored=ready(first,host['instance'])
        time.sleep(4)
        with auto.ledger() as db:
            rows=[tuple(r) for r in db.execute('select slot,state from runs')]
        assert rows==[(at*1000,'completed')], rows
        print('PASS expired one-shot delivered on original UTC slot once after both were offline')
    elif mode=='missing':
        at=int(time.time())+12
        queues[first].append(call('schedule_create',schedule('this_session',at),preset))
        run(host)
        sid=state()['sid']
        before=len(requests[first])
        folder=auto.root()/'moving'
        folder.mkdir(exist_ok=True)
        marker=folder/(sid+'.json')
        marker.write_text('{}')
        time.sleep(max(0,at-time.time()+6))
        assert len(requests[first])==before and not plans()[0]['execution']
        marker.unlink()
        print('PASS pending move held the occurrence')
        wait(lambda: plans()[0]['execution']=='completed',65)
        assert len(requests[first])==before+1
        print('PASS settled environment retried exactly once')
    elif mode=='move':
        from test_issue86 import NativeTransfer
        import routing,dsh_project,dsh_groups
        from unittest.mock import patch
        owner='room'
        target=cwd.parent/'destination'
        target.mkdir()
        args=schedule('this_session',int(time.time())+25)
        queues[first].extend([call('schedule_create',dict(args,title=title),preset) for title in ('active','paused')])
        run(host)
        sid=state()['sid']
        keep=next(p for p in plans() if p['title']=='paused')
        req=dict(host=host,action='automationEdit',owner=owner,sid=sid,task=keep['id'],operation='pause',modified=keep['modified'])
        assert list(native.desktop_rows(req,timeout=15))[-1]['ok']
        initial={p['id'] for p in plans()}
        f=NativeTransfer();f.cwd=cwd;f.home=cwd.parent
        f.add_history('one',owner,sid,cwd,cwd,'project')
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace=json_set(trace,'$.dsh_origin',?)",(str(cwd),))
        stop(proc)
        proc,host=ready(first,host['instance'])
        draft=dict(choice='new',folder=str(target),title='Shared',history='move',manual=True,native=False)
        preview=f.configure(draft)
        assert len(preview['items'])==1,preview
        with patch.object(dsh_project,'_settle',side_effect=ValueError('interrupt after commit')):
            result=f.configure(draft,preview['token'])
        marker=auto.root()/'moving'/(sid+'.json')
        print('interrupted',result['results'])
        assert marker.exists(),result
        before=len(requests[first])
        time.sleep(max(0,int(now)+29-time.time()))
        assert len(requests[first])==before
        dsh_project.recover_pending()
        assert not marker.exists()
        assert native.query('inspect',session=sid)['cwd']==str(target)
        wait(lambda:any(p['execution']=='completed' for p in plans()),60)
        assert initial=={p['id'] for p in plans()} and len(requests[first])==before+1
        assert next(p for p in plans() if p['id']==keep['id'])['status']=='paused'
        print('PASS native project move with one active and one paused, interrupted after COMMIT, original slot once')
    elif mode in ('busy','withdraw'):
        # A write-mode schedule, no standing permission. Ask the host to resume
        # mid-occurrence and verify exactly one admission after the scheduled turn.
        from unittest.mock import patch
        from pathlib import Path
        import dsh_receipts
        import native_project
        target=native_project.permit_peer(Path(cwd).parent,owner)
        level='workspace-write'
        with auto.ledger(True) as db:
            auto.change(db,owner,'','chat','inherit',auto.policy(db,owner)['stamp'])
        queues[first].append(call('schedule_create',schedule('this_session',int(time.time())+14),preset))
        run(host,sandbox=level)
        sid=state()['sid']
        plan=plans()[0]
        with patch.object(dsh_receipts,'confirm'):
            auto.control(owner,dict(operation='report',id=plan['id'],sid=sid,enabled=True,
                modified=plan['modified'],revision=0,stamp=state()['policy']['stamp']))
        marker=Path(cwd)/'scheduled.txt'
        queues[first].extend([call('write',dict(file_path='scheduled.txt',content='scheduled result'),preset),
            call('notify_commander',dict(message='file exported',target=target),preset),'schedule complete','resume complete'])
        assert released.wait(28)
        assert plans()[0]['execution']=='running'
        if mode=='withdraw':
            import dsh_control
            did,attempt=uuid.uuid4().hex,uuid.uuid4().hex
            job=dict(conversation=owner,id=did,attempt_id=attempt)
            req=dict(action='run',request=uuid.uuid4().hex,session=sid,monitorResume=True,
                     attempt=attempt,dispatch=did,owner=owner,agent=preset,effort='low',cwd=str(cwd),
                     sandbox=level,permission=level,prompt='withdrawn-marker',noSubagents=True)
            chosen=auto.prepare(job,req,host if first=='desktop' else None)
            trace=dict(dsh_host=dict(role=first,instance=chosen['instance'],stop=True),
                       session_id=sid,dsh_request=req['request'])
            rows=native.desktop_rows(dict(req,host=chosen),timeout=25)
            first_row=next(rows)
            assert first_row.get('status')=='waiting_for_idle' and first_row['waitMs']==120000,first_row
            assert dsh_control.verify_stop(job,trace)=='withdrawn',trace
            assert not any(row['type']=='accepted' for row in rows)
            with auto.ledger() as db:
                assert not db.execute("SELECT 1 FROM tickets WHERE token=?",(req['automationToken'],)).fetchone()
                assert not db.execute("SELECT 1 FROM dispatch_requests WHERE request=?",(req['request'],)).fetchone()
            wait(lambda: plans()[0]['execution']=='completed',35)
            assert marker.read_text().strip()=='scheduled result'
            assert all('withdrawn-marker' not in json.dumps(x['messages']) for x in requests[first])
            print('PASS',first,preset,'withdrawn waiter, no ticket or prompt, scheduled write finished')
            return
        run(host,sid,sandbox=level,prompt='busy-resume-marker')
        assert marker.read_text().strip()=='scheduled result'
        assert len(requests[first])==6, len(requests[first])
        assert all('busy-resume-marker' not in json.dumps(x['messages']) for x in requests[first][:-1])
        assert 'busy-resume-marker' in json.dumps(requests[first][-1]['messages'])
        with auto.ledger() as db:
            assert [r[0] for r in db.execute('SELECT state FROM runs')]==['completed']
            notice,=db.execute('SELECT * FROM notices')
            assert notice['state']=='addressed' and notice['permit'].startswith('schedule/')
            assert not auto.policy(db,owner,sid)['allowed']
        native_project.receive(Path(cwd).parent,owner,target,'file exported')
        print('PASS',first,preset,'one scheduled write and plan-only report, then one confirmed continuation after idle')
    elif mode=='inflight':
        args=schedule('this_session',int(time.time())+12)
        queues[first].append(call('schedule_create',args,preset))
        run(host)
        sid=state()['sid']
        assert released.wait(25)
        assert plans()[0]['execution']=='running'
        print('model received schedule, terminating host')
        stop(proc)
        _,restored=ready(first,host['instance'])
        path=auto.root()/'live'/(sid+'.json')
        wait(lambda: plans()[0]['execution']=='aborted' and path.exists()
             and json.loads(path.read_bytes())['turns'][-1]['status']=='interrupted')
        live=json.loads(path.read_bytes())
        print('recovered',plans()[0]['status'],plans()[0]['execution'],[(t['source'],t['status']) for t in live['turns']],len(requests[first]))
        assert len(requests[first])==2
        run(restored,sid)
        print('PASS interrupted occurrence not replayed; resume accepted; state',plans()[0]['execution'])
        assert plans()[0]['execution']=='aborted',plans()[0]['execution']
    elif mode == 'targets':
        for target in ['new', 'new_once']:
            queues[first].append(call('schedule_create', schedule(target, when, 2), preset))
        queues[first].append(call('schedule_list',{},preset))
        results=run(host)
        assert 'new_once' in results[-1] and 'fixture new' in results[-1], results[-1]
        print('creation and list', results[-1][:130])
        assert len(state()['plans']) == 2
        path = (auto.root() / 'sdk-schedules' if first == 'sdk' else auto.root().parent / 'storages') / 'schedule.json'

        def history():
            return {x['record']['title']: [r['targetSessionId'] for r in x['deliveryHistory']['records']]
                    for x in json.loads(path.read_bytes())['tables']['tasks'].values()}

        wait(lambda: all(history().values()), 30)
        print('first occurrence', history())
        wait(lambda: all(len(x) == 2 for x in history().values()), 85)
        h = history()
        print('second occurrence', h)
        assert len(set(h['fixture new'])) == 2 and len(set(h['fixture new_once'])) == 1
        wait(lambda: len(requests[first]) >= 8)
        assert len(auto.panel(owner)['sessions']) == 1 and not auto.panel(owner)['notices']
        wait(lambda: all(p['status']=='ended' for p in state()['plans']),10)
        rows={p['kind']:p for p in state()['plans']}
        assert set(rows)=={'new','new_once'} and rows['new_once']['reserved']==h['fixture new_once'][0], rows
        queues[first].append(call('schedule_list',{},preset))
        listing=run(host,state()['sid'])[0]
        assert all(p['id'] in listing for p in rows.values()),listing
        print('PASS both independent plans remain visible to the creator with their final states')
        return
    if mode not in ('ordinary','transfer','peer'):
        return
    for bad in [dict(rrule='FREQ=DAILY'), dict(extra='no'), dict(rrule='DTSTART:2026-12-23T00:06:58Z\nRRULE:FREQ=DAILY')]:
        queues[first].append(call('schedule_create', dict(args, **bad), preset))
    queues[first].append(call('schedule_create', args, preset))
    results = run(host)
    print('tool results', [s[:180] for s in results])
    assert len(results) == 4 and all('invalid_rule' in r or 'extra' in r for r in results[:3])
    assert 'scheduledAt' in results[-1] and len(state()['plans']) == 1 and not state()['pending']
    for i, term in enumerate(['DTSTART', 'extra', 'DTSTART', 'scheduledAt']):
        assert term in str(requests[first][i+1]['messages'][-1])
    print('PASS corrected without leaving a lock')
    sid, plan = state()['sid'], state()['plans'][0]
    if mode == 'peer':
        _, dst = ready(second)
        # The idle release threshold is checked on a periodic scan. Wait for
        # this SDK instance to release its agent, not an assumed poll count.
        def released_writer():
            rows = list(native.desktop_rows(dict(host=host, action='sessionWriter', sid=sid), timeout=5))
            descriptor = next(r['data'] for r in rows if r['type'] == 'result')
            assert descriptor['instance'] == host['instance']
            return descriptor['attached'] is False
        wait(released_writer, 25)
        print('PASS original SDK released idle writer before direct desktop input')
        queues[second].extend([call('schedule_list', {}, preset),
            call('schedule_create', schedule('this_session',when+600), preset),
            call('schedule_edit', dict(id=plan['id'],action='update',active=False,expectedUpdatedAt=plan['modified']),preset),
            call('schedule_edit', dict(id=plan['id'],action='update',active=True,expectedUpdatedAt=plan['modified']),preset)])
        reply=run(dst,sid)
        print('cross-host replies', [r[:240] for r in reply])
        assert len(reply)==4 and plan['id'] in reply[0] and 'scheduledAt' in reply[1]
        assert 'schedule_conflict' in reply[3]
        assert state()['host']=='sdk' and len(state()['plans'])==2
        assert any(p['id']==plan['id'] and p['status']=='paused' for p in state()['plans'])
        queues[second].append(call('schedule_list', {},preset))
        listing=run(dst,sid)[0]
        assert all(p['id'] in listing for p in state()['plans'])
        print('PASS peer routing and stale edit refused')
        at=int(time.time())+22
        soon=next(p for p in state()['plans'] if p['status']=='active')
        req=dict(host=host,action='automationEdit',owner=owner,sid=sid,task=soon['id'],operation='update',
                 rule=schedule('this_session',at)['rrule'],modified=soon['modified'])
        assert list(native.desktop_rows(req,timeout=12))[-1]['ok']
        wait(lambda: state()['host']=='desktop',20)
        wait(lambda: any(p['execution']=='completed' for p in state()['plans']),25)
        with auto.ledger() as db:
            assert [tuple(x) for x in db.execute('SELECT plan,slot FROM runs')]==[(soon['id'],at*1000)]
        print('PASS attached native writer received one due occurrence')
    elif mode == 'transfer':
        other, dst = ready(second)
        stop(proc)
        wait(lambda: state()['host'] == second)
        assert state()['plans'][0]['due'] == plan['due']
        print('PASS transfer', first, second, 'same occurrence', plan['due'])
        queues[second].append(call('schedule_view', {'id':plan['id']}, preset))
        assert plan['id'] in run(dst, sid, sandbox='workspace-write')[0]
        assert state()['sid'] == sid
        _, restarted = ready(first, host['instance'])
        assert restarted['instance'] != host['instance']
        before = sum(map(len, requests.values()))
        wait(lambda: state()['plans'][0]['execution'] == 'completed', 42)
        time.sleep(2)
        with auto.ledger() as db:
            rows = [tuple(x) for x in db.execute('SELECT plan,slot,state FROM runs')]
        assert rows == [(plan['id'], when*1000, 'completed')], rows
        assert sum(map(len, requests.values())) == before + 1
        assert state()['host'] == second
        print('PASS original host restart, one native execution', rows)
    else:
        other_preset = 'standard' if preset == 'ptc' else 'ptc'
        run(host, sid, sandbox='workspace-write', agent=other_preset)
        assert state()['plans'][0]['id'] == plan['id']
        run(host, sid, sandbox='read-only', agent=preset)
        with auto.ledger() as db:
            steps=[tuple(r) for r in db.execute('SELECT preset,ceiling FROM environments WHERE sid=? ORDER BY revision', (sid,))]
        assert steps == [(preset,'read-only'),(other_preset,'workspace-write'),(preset,'read-only')], steps
        print('PASS environment transitions', steps)
        for op in ['pause', 'resume', 'delete']:
            req = dict(host=host,action='automationEdit',owner=owner,sid=sid,task=plan['id'],
                       operation=op,modified=state()['plans'][0]['modified'])
            assert list(native.desktop_rows(req,timeout=12))[-1]['ok']
        assert state()['plans'] == []
        print('PASS pause, resume, delete')


if __name__ == '__main__':
    main(scenario)
