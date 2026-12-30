"""Exercise native handoff without sending messages to any real chat or model."""
import json
import sys
import uuid
from unittest.mock import patch

from native_schedulers import main, auto, native, call, routing
from native_2811 import wait
import dsh_notices
import dsh_context
import dsh_alerts
import event_followup


def scenario(ready, queues, requests, cwd):
    role, preset = sys.argv[2:4]
    _, host = ready(role)
    sid = ''
    anchors = []
    recipient = 'chat-a'
    # B has no chat grant. At switch, B grants session access while A's
    # earlier chat-authorized message is still waiting for an idle receiver.
    with auto.ledger(True) as db:
        auto.change(db,'chat-b','','chat','inherit',auto.policy(db,'chat-b')['stamp'])
    for n, (chat, how, answer) in enumerate([
        ('chat-a', 'switch', 'chat-a'), ('chat-b', 'keep', 'chat-a'),
        ('chat-b', 'switch', 'chat-b'), ('chat-a', 'switch', 'chat-a')
    ]):
        request = 'monitor-' + uuid.uuid4().hex
        job = dict(conversation=answer,id=uuid.uuid4().hex,attempt_id=uuid.uuid4().hex)
        if sid:
            with routing.connection() as db, patch.object(routing.dsh_options,'bound_folders',return_value=[cwd]):
                route = routing.session_routes.decision(db,chat,'dsh',sid,how,None,'agent',
                    evidence=dict(workdir=str(cwd)))
            assert route['recipient']==answer and route['previous_owner']==recipient
            job['trace']=json.dumps(dict(session_route=route))
        body = dict(action='run', request=request, session=sid, agent=preset, attempt=job['attempt_id'],
                    cwd=str(cwd), sandbox='read-only', permission='read-only', prompt='turn '+str(n),
                    effort='low', noSubagents=True,monitorResume=bool(sid))
        if n==2:
            with auto.ledger() as db:
                p=auto.policy(db,chat,sid)
                assert not p['allowed']
            with routing.connection(True) as db, patch.object(event_followup,'register_in_transaction',return_value=True):
                db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,executor,resume,attempt_id,
                               status,created,updated) VALUES(?,?,'transfer',?,'read-only','low','dsh',?,?,
                               'pending',1,1)""",(job['id'],chat,str(cwd),sid,job['attempt_id']))
                dsh_alerts.bind(db,chat,job['id'],dict(receipt=None,notify='session',_grant=('session',p['stamp'])))
        target=auto.prepare(job,body,host if role=='desktop' else None)
        if sid:
            assert auto.panel(recipient)['sessions'][0]['sid']==sid
        if n!=1:
            queues[role].append(call('notify_commander',dict(message='notice '+str(n),dedupe_key='x'),preset))
        queues[role].append('answer '+str(n))
        result=list(native.desktop_rows(dict(body,host=target),timeout=50))
        print(n,[(r.get('type'),str(r.get('result') or r.get('message') or r.get('text') or '')[:170]) for r in result if r.get('type') not in ('context','session')])
        assert result[-1].get('ok'),result[-4:]
        returned=next(r['sessionId'] for r in result if r['type']=='session')
        assert not sid or sid==returned
        recipient,sid=answer,returned
        anchors.append(request)
        assert auto.panel(recipient)['sessions'][0]['sid']==sid
    with auto.ledger() as db:
        rows=list(db.execute('SELECT * FROM notices ORDER BY created'))
        print([(r['owner'],r['state']) for r in rows])
        assert [(r['owner'],r['state']) for r in rows]==[('chat-a','queued'),('chat-b','queued'),('chat-a','queued')]
        assert all(dsh_notices.valid(db,r) for r in rows)
        assert rows[0]['stamp']!=auto.policy(db,'chat-a',sid)['stamp']
        assert routing.session_routes.binding(db,sid)==('chat-a',3)
    for who, indices in [('chat-b',[2]),('chat-a',[0,1,3])]:
        def visible():
            return dsh_context.live(who,sid,requests={anchors[n] for n in indices}).get('turns',[])
        wait(lambda:len(visible())==len(indices),12)
        assert [r['reply'] for r in visible()]==['answer '+str(n) for n in indices]
    with routing.connection() as db, patch.object(routing.dsh_options,'bound_folders',return_value=[cwd]):
        route = routing.session_routes.decision(db,'chat-b','dsh',sid,'switch',3,'agent',
            evidence=dict(workdir=str(cwd)))
    job = dict(conversation='chat-b',id=uuid.uuid4().hex,attempt_id=uuid.uuid4().hex)
    proof=auto.goal_route(job,dict(session_route=route))
    assert auto.panel('chat-a')['sessions'][0]['sid']==sid
    queues[role].append('goal response')
    body = dict(action='run', request=proof['request'], session=sid, agent=preset, attempt=job['attempt_id'],
                cwd=str(cwd), sandbox='read-only', permission='read-only', prompt='one goal',
                effort='low', noSubagents=True, monitorResume=True, host=host,
                goal=dict(dir=str(cwd),rounds=1,ownerTicket=proof))
    result=list(native.desktop_rows(body,timeout=50))
    print('goal', [(r.get('type'),str(r.get('message') or '')[:160]) for r in result[-6:]])
    assert any(r.get('type')=='final' and r.get('text')=='goal response' for r in result),result[-5:]
    with auto.ledger() as db:
        assert routing.session_routes.binding(db,sid)==('chat-b',4),result[-3:]
        assert not db.execute('SELECT 1 FROM tickets WHERE token=?',(proof['token'],)).fetchone()
        assert all(dsh_notices.valid(db,r) for r in db.execute('SELECT * FROM notices'))
    print('PASS',role,preset,'goal switch after acceptance')
    print('PASS',role,preset,'A / keep A / switch B / switch A, 4 turns, 3 valid queued notices')


if __name__=='__main__':
    main(scenario)
