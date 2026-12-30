"""Real bridge faults against a disposable DSH home, never a developer session.

python tests/native_124_dispatch.py path/to/lib/bin.js sdk|desktop tools|drop|loststop|restart|replace|owner|permission|expired|host|cwd
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch
from uuid import uuid4

import native_schedulers as fixture
from native_schedulers import auto, call, native, routing, stop
from native_schedule_stop import HeldReply, Provider, until
import dsh_alerts
import dsh_context
import dsh_control


def linux_shell_pid(marker, inner_pid):
    # Bubblewrap gives each command a private PID namespace. Match the shell's
    # open marker and innermost PID so an inherited descriptor on sleep cannot
    # identify the wrong process. Only the host PID is meaningful to worker_alive.
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if not (proc / "fd/9").samefile(marker):
                continue
            for line in (proc / "status").read_bytes().splitlines():
                if line.startswith(b"NSpid:") and int(line.split()[-1]) == inner_pid:
                    return int(proc.name)
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return None


def scenario(ready, queues, requests, cwd):
    role, case = sys.argv[2:]
    proc, host = ready(role)
    if case=='cwd':
        cwd = cwd/'project'
        cwd.mkdir()
    owner = 'chat-a'
    replies = queues[role]
    hold = HeldReply('finish original')
    assert cwd.is_relative_to(auto.root().parent.parent)

    def prepare(prompt, sid='', grant=False):
        did, attempt = uuid4().hex, uuid4().hex
        # Only the fixed loopback shell fixture needs unsandboxed process
        # observation on Windows. Both paths must stay in its temporary home.
        level = 'read-only'
        if case=='tools':
            level = 'danger-full-access' if os.name=='nt' else 'workspace-write'
        job = dict(conversation=owner,id=did,attempt_id=attempt)
        req = dict(action='run',request=uuid4().hex,session=sid,monitorResume=bool(sid),
                   owner=owner,dispatch=did,attempt=attempt,agent='standard',effort='low',cwd=str(cwd),
                   sandbox=level,permission=level,noSubagents=True,prompt=prompt)
        if grant:
            with auto.ledger() as db:
                stamp = auto.policy(db,owner,sid)['stamp']
            with routing.connection(True) as db:
                db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,executor,resume,attempt_id,
                    status,created,updated) VALUES(?,?,'test',?,'read-only','low','dsh',?,?,'pending',1,1)""",
                    (did,owner,str(cwd),sid,attempt))
                with patch.object(fixture.event_followup,'register_in_transaction',return_value=True):
                    dsh_alerts.bind(db,owner,did,dict(receipt=None,notify='session',_grant=('turn',stamp)))
        chosen = auto.prepare(job,req,host if role=='desktop' else None)
        assert chosen['instance']==host['instance']
        return req

    def status(req, sid='', query=True):
        job = dict(conversation=owner,id=req['dispatch'],attempt_id=req['attempt'])
        trace = dict(dsh_host=dict(role=role,instance=host['instance'],stop=True),
                     dsh_request=req['request'],session_id=sid,prompt_received=True)
        return dsh_control.bridge_stop(job,trace,query=query) if query else dsh_control.verify_stop(job,trace,timeout=12)

    def stream(req):
        return native.desktop_rows(dict(req,host=host),timeout=55)

    def run(req):
        rows = list(stream(req))
        assert rows[-1].get('ok') and sum(r['type']=='accepted' for r in rows)==1,rows[-4:]
        return next(r['sessionId'] for r in rows if r['type']=='session')

    def ledger(sql,*args):
        with auto.ledger() as db:
            return [tuple(r) for r in db.execute(sql,args)]

    def session(req):
        return ledger("SELECT sid FROM dispatch_requests WHERE request=? AND state='accepted'",req['request'])[0][0]

    if case=='tools':
        # Wait inside two native shell tools. Observe the process, and the file
        # that only a surviving command can write at the end of the interval.
        assert cwd.parent==auto.root().parent.parent and "'" not in str(cwd)
        with ThreadPoolExecutor(2) as pool:
            def launch(tag, seconds):
                if os.name=='nt':
                    tool = 'pwsh'
                    cmd = (f"Set-Content -LiteralPath '{cwd}/{tag}.pid' -Value $PID; Start-Sleep -Seconds {seconds}; "
                           f"Set-Content -LiteralPath '{cwd}/{tag}.end' -Value done")
                elif sys.platform == 'linux':
                    tool = 'bash'
                    cmd = (f"exec 9>'{cwd}/{tag}.pid' && echo $BASHPID >&9 && "
                           f"sleep {seconds} && echo done > '{cwd}/{tag}.end'")
                else:
                    tool = 'bash'
                    cmd = f"echo $$ > '{cwd}/{tag}.pid' && sleep {seconds} && echo done > '{cwd}/{tag}.end'"
                req = prepare('native '+tag)
                replies.append(call(tool,dict(command=cmd,description='fixture '+tag),'standard'))
                future = pool.submit(list,stream(req))
                pid_file = cwd/(tag+'.pid')
                def started():
                    if future.done():
                        raise AssertionError([r.get('message') or str(r.get('result'))[:250]
                                              for r in future.result() if r['type'] in ('error','tool_result')])
                    # Set-Content can expose an empty file before the PID line is complete.
                    try:
                        line = pid_file.read_text(encoding='utf-8-sig')
                    except (FileNotFoundError, PermissionError):
                        return None
                    if not line.endswith('\n'):
                        return None
                    pid = int(line.strip())
                    return linux_shell_pid(pid_file, pid) if sys.platform == 'linux' else pid
                pid = until('native tool start',started,15)
                assert routing.worker_alive(pid)
                return req,future,pid
            a, left, pid = launch('cancel',10)
            b, right, other = launch('keep',5)
            assert pid != other, (pid, other)
            assert session(a) != session(b)
            assert status(a,session(a),False)=='aborted'
            assert not left.result(12)[-1]['ok']
            until('target tool exit',lambda:not routing.worker_alive(pid),6)
            assert right.result(18)[-1]['ok'] and (cwd/'keep.end').exists()
            until('peer tool exit',lambda:not routing.worker_alive(other),5)
            assert proc.poll() is None and status(b,session(b))=='completed'
            assert run(prepare('still writable',session(b)))==session(b)
            time.sleep(5)
            assert not (cwd/'cancel.end').exists()
            print('PASS',role,'two simultaneous native tools, target exited, peer wrote, bridge reused')
        return

    if case in ('drop','loststop','restart'):
        replies.append(hold)
        req = prepare('lost-response-marker')
        rows = stream(req)
        try:
            # Drop the response at the transport boundary, before delivery to
            # the worker. The request is already visible in native history.
            accepted = next(r for r in rows if r['type']=='accepted')
            assert hold.started.wait(10) and accepted['request']==req['request']
            sid = session(req)
            assert status(req,sid)=='running'
            if case=='loststop':
                # First drop the control before it leaves the worker. The root
                # remains running. Next discard the bridge reply after its effect.
                transport = native.desktop_rows
                def lost(req,**kwargs):
                    list(transport(req,**kwargs))
                    raise TimeoutError('lost control reply')
                with patch.object(native,'desktop_rows',side_effect=TimeoutError):
                    assert status(req,sid,False)=='unknown'
                assert status(req,sid)=='running'
                with patch.object(native,'desktop_rows',side_effect=lost):
                    assert status(req,sid,False)=='unknown'
                until('stop outcome',lambda:status(req,sid)=='aborted')
                assert status(req,sid,False)=='aborted'
                assert len(ledger('SELECT state FROM dispatch_outcomes WHERE request=?',req['request']))==1
                print('PASS',role,'lost control before and after effect, one confirmed abort')
            if case=='restart':
                stop(proc)
            rows.close()
            hold.release.set()
            if case in ('drop','loststop'):
                until('durable stop',lambda:status(req,sid) in ('aborted','completed'))
                original = status(req,sid)
                assert original in ('aborted','completed')
            else:
                _, fresh = ready(role,host['instance'])
                assert fresh['instance']!=host['instance']
                assert status(req,sid)=='offline'
                assert status(req,sid,False)=='offline'
                original = 'offline'
                # Exercise the same reconciliation path as a lost worker.
                trace = dict(worker=proc.pid,session_id=sid,dsh_request=req['request'],sending_prompt=True,
                             prompt_received=True,dsh_host=dict(role=role,instance=host['instance'],stop=True))
                with routing.connection(True) as db:
                    db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,executor,resume,attempt_id,
                       status,created,updated,trace,native_session_id) VALUES(?,?,'test',?,'read-only','low','dsh','',?,
                       'running',1,1,?,?)""",(req['dispatch'],owner,str(cwd),req['attempt'],json.dumps(trace),sid))
                    routing.claim_session(db,dict(id=req['dispatch'],conversation=owner,executor='dsh',
                                                   attempt_id=req['attempt']),sid)
                with patch.object(routing,'release_resources',wraps=routing.release_resources) as release:
                    routing.reap_interrupted()
                    routing.reap_interrupted()
                    release.assert_not_called()
                with routing.connection() as db:
                    assert tuple(db.execute("SELECT status,cancel_requested FROM jobs").fetchone())==('running',1)
                    assert db.execute("SELECT state FROM dsh_stop_pending").fetchone()[0]=='offline'
                    try:
                        routing.claim_session(db,dict(id='peer',executor='dsh'),sid)
                    except routing.ResourceConflictError:
                        pass
                    else:
                        raise AssertionError('peer took over an unresolved writer')
            target = fresh if case=='restart' else host
            replay = list(native.desktop_rows(dict(req,host=target),timeout=15))
            assert not replay[-1]['ok'] and not any(r['type']=='accepted' for r in replay),replay[-3:]
            assert status(req,sid)==original
            assert len(requests[role])==1
            assert ledger('SELECT sid,state FROM dispatch_requests')==[(sid,'accepted')]
            if case in ('drop','loststop'):
                def history():
                    return dsh_context.live(owner,sid,requests={req['request']}).get('turns',[])
                until('one projection',lambda:len(history())==1)
                assert len(history())==1
            print('PASS',role,case,'one input, lost response, replay rejected, outcome',original)
        finally:
            hold.release.set()
            rows.close()
        return

    # Let a real schedule occupy the native session, without a Monitor writer.
    start = time.strftime('DTSTART:%Y%m%dT%H%M%SZ',time.gmtime(time.time()+12))
    plan = dict(title='occupied',prompt='original',target='this_session',
                rrule=start+'\nRRULE:FREQ=MINUTELY;COUNT=1')
    replies.extend([call('schedule_create',plan,'standard'),'scheduled',hold])
    sid = run(prepare('create schedule'))
    assert hold.started.wait(26)
    req = prepare('stale-input-marker',sid,grant=True)
    token = req['automationToken']
    before = ledger('SELECT cwd,preset,ceiling FROM sessions WHERE sid=?',sid)
    assert ledger('SELECT grant_scope FROM tickets WHERE token=?',token)==[('turn',)]
    rows = stream(req)
    moved = cwd.with_name('original')
    if case=='replace':
        assert next(rows).get('status')=='waiting_for_idle'
        stop(proc)
        hold.release.set()
        try:
            rest=list(rows)
        except (ValueError,OSError):
            pass
        else:
            assert not any(r['type']=='accepted' for r in rest)
        finally:
            rows.close()
        _, fresh=ready(role,host['instance'])
        assert fresh['instance']!=host['instance']
        replay=list(native.desktop_rows(dict(req,host=fresh),timeout=20))
        assert not replay[-1]['ok'] and not any(r['type']=='accepted' for r in replay),replay[-3:]
        assert ledger('SELECT consumed FROM notice_turns WHERE token=?',token)==[(None,)]
        assert ledger('SELECT cwd,preset,ceiling FROM sessions WHERE sid=?',sid)==before
        assert not ledger('SELECT 1 FROM dispatch_requests WHERE request=?',req['request'])
        assert all('stale-input-marker' not in json.dumps(r['messages']) for r in requests[role])
        print('PASS',role,'restarted while waiting, old ticket rejected on replacement host')
        return
    try:
        assert next(rows).get('status')=='waiting_for_idle'
        with auto.ledger(True) as db:
            if case=='permission':
                auto.change(db,owner,'','chat','deny',auto.policy(db,owner)['stamp'])
            elif case=='owner':
                db.execute("UPDATE sessions SET owner='chat-b' WHERE sid=?",(sid,))
            elif case=='expired':
                db.execute("UPDATE tickets SET expires=1 WHERE token=?",(token,))
            elif case=='host':
                db.execute("UPDATE tickets SET instance='retired' WHERE token=?",(token,))
            elif case=='cwd':
                cwd.rename(moved)
                cwd.mkdir()
            else:
                raise ValueError(case)
        hold.release.set()
        result = list(rows)
        assert not result[-1]['ok'] and not any(r['type']=='accepted' for r in result),result[-4:]
        errors = [r['message'] for r in result if r['type']=='error']
        reason = {'cwd':'worktree changed','permission':'notification authorization'}.get(case,'ownership changed')
        assert errors and reason in errors[0], errors
        print(case,'rejected:',errors[0][:140],flush=True)
        assert ledger('SELECT cwd,preset,ceiling FROM sessions WHERE sid=?',sid)==before
        assert ledger('SELECT consumed FROM notice_turns WHERE token=?',token)==[(None,)]
        assert not ledger('SELECT 1 FROM dispatch_requests WHERE request=?',req['request'])
        # A fresh request cannot present the original one-turn capability.
        stale = dict(req,request=uuid4().hex,attempt=uuid4().hex,dispatch=uuid4().hex)
        retry = list(stream(stale))
        assert not retry[-1]['ok'] and not any(r['type']=='accepted' for r in retry)
        assert not ledger('SELECT 1 FROM notice_turns WHERE consumed IS NOT NULL')
        assert all('stale-input-marker' not in json.dumps(r['messages']) for r in requests[role])
        print('PASS',role,case,'original settings preserved, unused grant blocked for a different request')
    finally:
        hold.release.set()
        rows.close()
        if moved.exists():
            stop(proc)
            cwd.rmdir()
            moved.rename(cwd)


if __name__=='__main__':
    with patch.object(fixture,'MockDshMessagesHandler',Provider):
        fixture.main(scenario)
