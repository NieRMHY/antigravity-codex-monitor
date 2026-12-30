"""X04: private Chromium -> loopback dashboard -> native DSH with a local provider.

python tests/native_124_web.py path/to/dsh/lib/bin.js sdk|desktop standard|ptc
On Windows use a short TEMP path for DSH's nested legacy conversion session.
"""
from contextlib import closing
import json
import os
import sqlite3
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time
from unittest.mock import patch

from native_schedule_stop import (OWNER, DISPATCH, ORIGINAL, HeldReply, Provider, auto, call,
                                  dashboard, dispatch_status, fixture, routing, until)
import dsh_receipts
import run_models
import event_followup
from http.client import HTTPConnection
from uuid import uuid4


def legacy(port, host):
    # Use the live SDK to create the converted schedule in this same disposable profile.
    sid = 'session-'+str(uuid4())
    source = dict(targets=json.dumps([DISPATCH]),expires=routing.now_ms()+3600000,minutes=5,host='sdk')
    with routing.connection(True) as db:
        db.execute("""CREATE TABLE monitor_conversions(id TEXT PRIMARY KEY,owner TEXT,revision INTEGER,
                   state TEXT,source TEXT,sid TEXT UNIQUE,task TEXT,issue TEXT)""")
        db.execute("INSERT INTO monitor_conversions VALUES('old',?,1,'draft',?,?,NULL,NULL)",
                   (OWNER,json.dumps(source),sid))

    def post(data):
        with closing(HTTPConnection('127.0.0.1',port,timeout=35)) as conn:
            body = dict(conversation_id=OWNER,chat_token=routing.session_routes.web_token(OWNER),data=data)
            conn.request('POST','/api/dsh/schedules',json.dumps(body),
                         {'Origin':f'http://127.0.0.1:{port}', 'X-Monitor-Action':'schedules',
                          'Content-Type':'application/json'})
            response = conn.getresponse()
            result = json.loads(response.read())
            assert response.status == 200, result.get('error')
            return result

    item, = post(dict(operation='edit_draft',id='old',revision=1,minutes=10,review='fixture',keep=[0]))['migrations']
    assert item['revision'] == 2 and item['minutes'] == 10
    with patch.object(event_followup,'available',return_value=True), patch.object(auto,'resident',return_value=host):
        result = post(dict(operation='convert',id='old',revision=2))
    linked, = result['migrations']
    session, = [s for s in result['sessions'] if s['sid']==sid]
    plan, = session['plans']
    assert linked['state']=='linked' and linked['task']==plan['id']
    assert plan['converted'] and plan['status']=='active'
    assert 'INTERVAL=10' in plan['rule']
    print('PASS sdk legacy draft narrowed and converted to one native read-only schedule')


def scenario(ready, queues, requests, cwd):
    role, preset = sys.argv[2:]
    codex = cwd.parent/'codex'
    assert auto.root().is_relative_to(cwd.parent)
    # Worker subprocesses verify the original chat using the disposable host database.
    brain = run_models.brain_roots()[0]
    assert brain.is_relative_to(cwd.parent)
    (brain/OWNER).mkdir(parents=True)
    with closing(sqlite3.connect(brain.parent/'conversation_summaries.db')) as chat, chat:
        chat.execute('CREATE TABLE conversation_summaries(conversation_id,status)')
        chat.execute("INSERT INTO conversation_summaries VALUES(?,'CASCADE_RUN_STATUS_IDLE')", (OWNER,))
    env = dict(os.environ)
    for name, folder in [('LOCALAPPDATA', 'Local'), ('APPDATA', 'Roaming')]:
        directory = cwd.parent/'AppData'/folder
        directory.mkdir(parents=True)
        env[name] = str(directory)
    held = HeldReply('Cancelled occurrence')
    confirmations = []

    def confirm(text):
        confirmations.append(text)
        if len(confirmations) == 2:
            raise ValueError('DSH notification authorization declined.')

    with (patch.multiple(dashboard, CODEX_HOME=codex, STATE_DB=codex/'absent.sqlite',
                         SESSIONS_DIR=codex/'sessions', DISPATCH_LOG=codex/'codex-worker-dispatches.json'),
          patch.object(dashboard.updates.monitor, 'runtime_state', return_value={'reload_required': False, 'runtime_error': ''}),
          patch.object(dsh_receipts, 'confirm', side_effect=confirm),
          patch.object(auto, 'resident', side_effect=AssertionError('unexpected host start')),
          fixture.ThreadingHTTPServer(('127.0.0.1', 0), dashboard.DashboardHandler) as httpd):
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            proc, host = ready(role)
            routing.save_global_defaults(default_executor='dsh')
            routing.choose(OWNER, 'dsh')
            start = time.strftime('DTSTART:%Y%m%dT%H%M%SZ', time.gmtime(time.time()+17))
            plan = dict(title='Browser acceptance', prompt='Check the offline fixture', target='this_session',
                        rrule=start+'\nRRULE:FREQ=MINUTELY;INTERVAL=30;COUNT=4')
            queues[role].extend([call('schedule_create', plan, preset), ORIGINAL, held])
            result = routing.prepare(OWNER, DISPATCH, 'Schedule offline checks', str(cwd),
                                     mode='read-only', dsh_agent=preset)
            assert result['status'] == 'running', result

            def original():
                receipt = dispatch_status.summary(OWNER, DISPATCH, reconcile=False)
                assert receipt['status'] in ('running', 'completed'), receipt
                return receipt if receipt['status'] == 'completed' else None

            first = until('original dispatch', original, 30)
            sid = first['native_session_id']
            assert held.started.wait(40)
            until('live schedule', lambda: auto.panel(OWNER)['sessions'][0]['plans'][0].get('turn_key'))
            subprocess.run(['node', str(Path(__file__).with_name('standalone_schedules.cjs')),
                            f'http://127.0.0.1:{httpd.server_port}', sid, role], check=True, timeout=60, env=env)
            assert len(confirmations) == 9, len(confirmations)
            with auto.ledger() as db:
                task, = db.execute('SELECT * FROM plans')
                run, = db.execute('SELECT * FROM runs')
                assert task['status'] == 'deleted' and task['prompt'] == 'Verified browser edit', dict(task)
                assert run['state'] == 'aborted' and run['plan'] == task['id'], dict(run)
                assert not db.execute("SELECT * FROM plan_reports WHERE enabled=1").fetchall()
                assert all(OWNER in msg and sid in msg and task['id'] in msg for msg in confirmations)
            if role == 'sdk':
                legacy(httpd.server_port, host)
            assert proc.poll() is None and original()['final_message'] == ORIGINAL
            assert len(requests[role]) == 3 and not queues[role]
            print('PASS', role, preset, 'one aborted occurrence, native plan edited and deleted, original unchanged')
        finally:
            held.release.set()
            httpd.shutdown()


if __name__ == '__main__':
    if len(sys.argv) != 4 or sys.argv[2] not in ('desktop', 'sdk') or sys.argv[3] not in ('ptc', 'standard'):
        raise SystemExit(__doc__)
    cli = os.environ.get('ANTIGRAVITY_MONITOR_DSH_PATH') or shutil.which('dsh')
    if not cli:
        raise SystemExit('Set ANTIGRAVITY_MONITOR_DSH_PATH to the isolated dsh CLI')
    with patch.object(fixture, 'MockDshMessagesHandler', Provider), patch.dict(
            os.environ, ANTIGRAVITY_MONITOR_DSH_PATH=cli, ANTIGRAVITY_MONITOR_DSH_STORED_AUTH='0',
            DSH_TELEMETRY='0', DO_NOT_TRACK='1', NO_PROXY='localhost,127.0.0.1',
            HTTP_PROXY='http://127.0.0.1:1', HTTPS_PROXY='http://127.0.0.1:1',
            DEEPSEEK_API_KEY=secrets.token_hex(16), DEEPSEEK_BASE_URL='http://127.0.0.1:1'):
        fixture.main(scenario)
