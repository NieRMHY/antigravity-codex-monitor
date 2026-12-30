"""Scheduled and worker-originated DSH notices through an isolated native bridge."""
import os
import secrets
import shutil
import sqlite3
import sys
import time
from unittest.mock import patch

from native_schedulers import main, auto, call, routing
import dispatch_notices
import run_models


def scenario(ready, queues, requests, cwd):
    role, preset = sys.argv[2:4]
    brain = run_models.brain_roots()[0]
    assert brain.is_relative_to(cwd.parent)
    brain.mkdir(parents=True)
    with sqlite3.connect(brain.parent/'conversation_summaries.db') as chat:
        chat.execute('CREATE TABLE conversation_summaries(conversation_id,status)')
        for owner in ('chat-a','chat-b'):
            (brain/owner).mkdir()
            chat.execute('INSERT INTO conversation_summaries VALUES(?,?)',(owner,'CASCADE_RUN_STATUS_IDLE'))
    chat.close()
    _, host=ready(role)
    routing.save_global_defaults(default_executor='dsh')
    def wait_until(check, timeout=60):
        until=time.monotonic()+timeout
        while time.monotonic()<until:
            dispatch_notices.tick()
            with routing.connection() as db:
                rows=db.execute('SELECT * FROM jobs').fetchall()
                for job in rows:
                    assert job['status'] in ('running','completed'), (job['id'],str(routing.job_trace(db,job).get('events'))[-420:])
                if all(r['status']=='completed' for r in rows) and check(db):
                    return
            time.sleep(.2)
        raise TimeoutError((len(requests[role]), len(queues[role]), [(r['id'],r['status']) for r in rows]))
    def submit(owner,did):
        routing.choose(owner,'dsh')
        result=routing.prepare(owner,did,'Fixture '+did,str(cwd),mode='read-only',dsh_agent=preset)
        assert result['status']=='running'
        wait_until(lambda db:True)
    def delivered(db):
        return [r for r in dispatch_notices.recent(db,'target') if r['state']=='received']
    def notify(tag):
        return call('notify_dispatch',dict(target_dispatch_id='target',message=tag,dedupe_key=tag),preset)
    submit('chat-b','target')
    direct,scheduled=('ping-'+secrets.token_hex(8) for _ in range(2))
    queues[role].extend([notify(direct),'sent','received'])
    submit('chat-a','source')
    wait_until(lambda db:len(delivered(db))==1)
    when=time.strftime('DTSTART:%Y%m%dT%H%M%SZ',time.gmtime(time.time()+16))
    plan=dict(title='local test',prompt='perform scheduled check',target='this_session',
              rrule=when+'\nRRULE:FREQ=MINUTELY;COUNT=1')
    queues[role].extend([call('schedule_create',plan,preset),'scheduled',notify(scheduled),'sent','received'])
    submit('chat-a','scheduler')
    with auto.ledger() as ledger:
        assert ledger.execute('SELECT count(*) FROM plans').fetchone()[0]==1
        assert {r[0] for r in ledger.execute('SELECT generation FROM sessions')}=={host['instance']}
    wait_until(lambda db:len(delivered(db))==2)
    with routing.connection() as db:
        assert {r['sender'] for r in delivered(db)}=={'source','scheduler'}
        for row in delivered(db):
            assert db.execute('SELECT conversation FROM jobs WHERE id=?',(row['child_dispatch_id'],)).fetchone()[0]=='chat-b'
    for token in (direct,scheduled):
        assert any(token in str(req['messages']) and 'Monitor dispatch reminder' in str(req['messages'])
                   for req in requests[role])
    print('PASS',role,preset,'worker + scheduled notifications received by original target')


if __name__=='__main__':
    with patch.dict(os.environ,ANTIGRAVITY_MONITOR_DSH_PATH=shutil.which('dsh'),
                    ANTIGRAVITY_MONITOR_DSH_STORED_AUTH='0',DSH_TELEMETRY='0',DO_NOT_TRACK='1',
                    NO_PROXY='localhost,127.0.0.1',HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1',
                    DEEPSEEK_API_KEY=secrets.token_hex(16),DEEPSEEK_BASE_URL='http://127.0.0.1:1'):
        main(scenario)
