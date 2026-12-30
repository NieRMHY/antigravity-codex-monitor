"""Stop one live recurring DSH turn without cancelling its next occurrence.

Usage: python tests/native_schedule_stop.py path/to/dsh/lib/bin.js sdk|desktop [standard|ptc]
The two roles can run concurrently. Each process owns a temporary profile and a loopback provider.
"""
from contextlib import closing
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

import native_schedulers as fixture
from native_schedulers import auto, call, routing
import dashboard_server as dashboard
import dispatch_status
import dsh_context
import dsh_native
import event_followup
import followup_hook
import run_models


OWNER = 'chat-a'
DISPATCH = 'schedule-owner'
ORIGINAL = 'Two occurrences scheduled'
SECOND = 'Second occurrence completed'


class HeldReply:
    """Keep the provider request in progress until the test releases it."""
    def __init__(self, text):
        self.text = text
        self.started = threading.Event()
        self.release = threading.Event()

    def __str__(self):
        # MockDshMessagesHandler converts each non-tool reply to text only
        # once its corresponding streaming request has reached the server.
        self.started.set()
        if not self.release.wait(75):
            raise TimeoutError('Scheduled provider reply was never released')
        return self.text


class Provider(fixture.MockDshMessagesHandler):
    def do_POST(self):
        try:
            super().do_POST()
        except ConnectionError:
            # DSH closes the first stream when the native turn is cancelled.
            self.close_connection = True


def until(label, check, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.2)
    raise TimeoutError(label)


def listener(root, *, crash):
    # Exercise the real listener, claim and journal. Only the host is a fixture.
    journal = root/"events"
    journal.mkdir(exist_ok=True)
    shim = root/"host.py"
    shim.write_text("""import json,os,sys,uuid
from pathlib import Path
_,owner,prompt=sys.argv[1:]
file=Path(__file__).parent/'events'/uuid.uuid4().hex
file.write_text(json.dumps(dict(payload=dict(sendMessage=dict(recipientId=owner,content=prompt)))))
os.replace(file,file.with_suffix('.json'))
print(json.dumps(dict(response=dict(sendMessage=dict(recipientId=owner,content=prompt)))))
""",encoding="utf8")
    code = """import os,sys
from pathlib import Path
import event_followup as events
events._listener_generation=lambda build:None
if sys.argv[1]=='crash':
    events.acknowledge=lambda eid:os._exit(33)
events.serve([sys.executable,sys.argv[2]], Path(sys.argv[3]))
"""
    return subprocess.Popen([sys.executable,"-c",code,"crash" if crash else "normal",str(shim),str(journal)],
                            env=dict(os.environ,PYTHONPATH=str(Path(event_followup.__file__).parent)))


def scenario(ready, queues, requests, cwd):
    role = sys.argv[2]
    preset = sys.argv[3] if len(sys.argv) > 3 else 'standard'
    brain = run_models.brain_roots()[0]
    assert brain.is_relative_to(cwd.parent) and auto.root().is_relative_to(cwd.parent)
    artifacts = brain / OWNER
    artifacts.mkdir(parents=True)
    with closing(sqlite3.connect(brain.parent/'conversation_summaries.db')) as chat, chat:
        chat.execute('CREATE TABLE conversation_summaries(conversation_id,status)')
        chat.execute("INSERT INTO conversation_summaries VALUES(?,'CASCADE_RUN_STATUS_IDLE')", (OWNER,))

    # dashboard_server resolves these paths at import time, before main()
    # installs its disposable profile. Do not inspect the developer's home.
    codex = cwd.parent / 'codex'
    first, second = HeldReply('This reply must not be accepted'), HeldReply(SECOND)
    with patch.multiple(dashboard, CODEX_HOME=codex, STATE_DB=codex/'state_missing.sqlite',
                        SESSIONS_DIR=codex/'sessions', DISPATCH_LOG=codex/'codex-worker-dispatches.json'):
        try:
            proc, host = ready(role)
            routing.save_global_defaults(default_executor='dsh')
            routing.choose(OWNER, 'dsh')
            when = int(time.time()) + 20
            start = time.strftime('DTSTART:%Y%m%dT%H%M%SZ', time.gmtime(when))
            interrupted = bool(os.environ.get("MONITOR_TEST_INTERRUPTED"))
            interval = 5 if interrupted else 1
            count = 3 if os.environ.get("MONITOR_TEST_THIRD") else 2
            plan = dict(title='Real occurrences', prompt='Check the local fixture', target='this_session',
                        rrule=start+f'\nRRULE:FREQ=MINUTELY;INTERVAL={interval};COUNT={count}')
            queues[role].extend([call('schedule_create', plan, preset), ORIGINAL, first, second])
            submitted = routing.prepare(OWNER, DISPATCH, 'Schedule two checks', str(cwd),
                                        mode='read-only', dsh_agent=preset)
            assert submitted['status'] == 'running', submitted

            def original():
                result = dispatch_status.summary(OWNER, DISPATCH, reconcile=False)
                assert result['status'] in ('running', 'completed'), result
                return result if result['status'] == 'completed' else None

            receipt = until('original dispatch', original, 30)
            sid = receipt['native_session_id']
            assert sid and receipt['final_message'] == ORIGINAL and time.time() < when, receipt
            with auto.ledger() as db:
                task, = db.execute('SELECT id,sid,host FROM plans')
                assert task['sid'] == sid and task['host'] == role, tuple(task)
            with routing.connection(True) as db:
                event_followup.install_schema(db)
                db.execute('INSERT OR IGNORE INTO event_watches(dispatch,owner) VALUES(?,?)', (DISPATCH, OWNER))
                event_followup.stage(db, OWNER, artifacts)
            path = artifacts / followup_hook.receipt_filename(DISPATCH)
            archived = path.read_bytes()
            assert json.loads(archived)['final_message'] == ORIGINAL

            def detail():
                session, = dashboard.session_detail(sid, DISPATCH, 'dsh', OWNER)['sessions']
                turn, = [t for t in session['turns'] if t.get('dispatch_id') == DISPATCH]
                return turn

            def scheduled():
                return [t for t in dsh_context.live(OWNER, sid).get('turns', []) if dsh_context.schedule_only(t)]

            def active_token():
                return detail().get('dsh_schedule_token')

            def wait_active(index, held):
                due = when + 60 * index
                if not held.started.wait(max(0, due - time.time()) + 30):
                    raise TimeoutError(f'Missing real occurrence {index+1}')
                token = until('live schedule token', active_token)
                assert isinstance(token, str)
                assert scheduled()[-1]['status'] == 'running'
                with auto.ledger() as db:
                    run, = db.execute("SELECT * FROM runs WHERE state='running'")
                    assert (run['sid'], run['plan'], run['slot'], run['instance']) == (
                        sid, task['id'], due * 1000, host['instance']), tuple(run)
                return token

            old = wait_active(0, first)
            first_key = dsh_context.live(OWNER, sid)['scheduleControl']['key']
            control = os.environ.get("MONITOR_TEST_CONTROL")
            if os.environ.get("MONITOR_TEST_COMBINED") == "1":
                control = "pause_and_stop"
            if control:
                import server
                # Check the same wire fields on MCP SDK 1.x and 2.x.
                def schedule_snapshot():
                    reply = server.get_dispatch_status(DISPATCH, OWNER, include_schedule_control=True)
                    return reply.model_dump(by_alias=True)["structuredContent"]["schedule_control"]

                def cancel(**params):
                    return server.cancel_monitor_dispatch(**params).model_dump(by_alias=True)

                if interrupted:
                    assert control=="pause_and_stop"
                    sender = listener(cwd.parent,crash=True)
                    try:
                        assert sender.wait(timeout=18)==33
                    finally:
                        if sender.poll() is None:
                            sender.kill()
                            sender.wait(timeout=5)
                    assert len(list((cwd.parent/"events").glob("*.json")))==1
                snapshot = schedule_snapshot()
                assert snapshot["run"]["plans"]==[task["id"]], snapshot
                arguments=dict(dispatch_id=DISPATCH, conversation_id=OWNER, scope=control,
                    expected_control_revision=snapshot["control_revision"],operation_id="stop-first",plan_ids=[] if control=="schedule_turn" else [task["id"]])
                result = cancel(**arguments)["structuredContent"]
                assert result["state"]=="applied" and result["turn"]==("unchanged" if control=="pause_schedules" else "stopped"),result
                assert cancel(**arguments)["structuredContent"] == result
                assert cancel(**dict(arguments,operation_id="stale"))["isError"]
                first.release.set()
                if control=="pause_schedules":
                    until('natural completion',lambda: scheduled()[0].get("status")=="completed")
                else:
                    until('native cancellation', lambda: scheduled()[0].get("status") in ("cancelled","aborted"))
                if control=="schedule_turn":
                    wait_active(1,second)
                    second.release.set()
                    until('next occurrence',lambda: scheduled()[-1].get("reply")==SECOND)
                    assert original()["status"]=="completed" and path.read_bytes()==archived
                    print("PASS",role,preset,"MCP stopped one turn, next occurrence completed")
                    return
                with auto.ledger() as db:
                    assert db.execute("SELECT status FROM plans").fetchone()[0]=="paused"
                assert original()["status"]=="completed" and path.read_bytes()==archived
                if interrupted:
                    sender = listener(cwd.parent,crash=False)
                    try:
                        def confirmed():
                            with routing.connection() as db:
                                return db.execute("SELECT count(*) FROM event_confirmations").fetchone()[0]==1
                        until("journal reconciliation",confirmed)
                        queues[role].clear()
                        queues[role].append("resumed")
                        did=secrets.token_hex(16)
                        req=dict(action="run",session=sid,monitorResume=True,agent=preset,owner=OWNER,
                                 request=secrets.token_hex(16),dispatch=did,attempt=secrets.token_hex(16),
                                 cwd=str(cwd),sandbox="read-only",permission="read-only",effort="low",
                                 prompt="Continue during five minute interval",noSubagents=True)
                        selected=auto.prepare(dict(conversation=OWNER,id=did),req,host if role=="desktop" else None)
                        assert selected["instance"]==host["instance"]
                        replies=list(dsh_native.desktop_rows(dict(req,host=selected),timeout=25))
                        assert replies[-1].get("ok") and sum(r["type"]=="accepted" for r in replies)==1,replies[-3:]
                        assert len(list((cwd.parent/"events").glob("*.json")))==1 and confirmed()
                        assert path.read_bytes()==archived and len(requests[role])==4
                        print("PASS",role,preset,"listener died after send, paused and stopped while offline, one receipt, one resume")
                    finally:
                        sender.kill()
                        sender.wait(timeout=8)
                    return
                assert not second.started.wait(max(0,when+60*(count-1)+8-time.time())), "A paused plan ran again"
                latest = schedule_snapshot()
                idle = cancel(**dict(arguments,operation_id="idle",scope="pause_and_stop",
                    expected_control_revision=latest["control_revision"]))["structuredContent"]
                assert idle["state"]=="applied" and idle["turn"]=="idle",idle
                assert len(scheduled())==1 and path.read_bytes()==archived
                print("PASS",role,preset,"MCP",control,"skipped",count-1,"occurrences, idle readback, receipt unchanged")
                return
            stopped = dashboard.stop_dispatch(DISPATCH, old, OWNER)
            assert stopped['requested'], stopped
            # Require a native turn/end with an explicit cancellation reason
            # before letting the fake provider respond. A failed DB row alone
            # or a dropped socket is insufficient evidence of interruption.
            def cancelled():
                turns = scheduled()
                return turns and turns[0].get('end') and turns[0]['status'] in ('cancelled', 'aborted')
            until('native first-turn cancellation', cancelled)
            assert not active_token()
            first.release.set()
            print('PASS', role, preset, 'first scheduled turn cancelled; waiting for recurrence', flush=True)

            current = wait_active(1, second)
            assert old != current
            try:
                dashboard.stop_dispatch(DISPATCH, old, OWNER)
            except ValueError:
                pass
            else:
                raise AssertionError('Previous occurrence token was accepted on the next turn')
            # A request can also become stale between Monitor's check and
            # delivery to the host. Exercise that second guard independently.
            stale = dict(action='stopScheduleTurn', host=host, owner=OWNER, sid=sid,
                         instance=host['instance'], key=first_key)
            rows = list(dsh_native.desktop_rows(stale, timeout=5))
            assert rows[-1] == {'type': 'closed', 'ok': False}
            assert any(r.get('type') == 'error' and 'Scheduled turn changed' in r['message'] for r in rows)
            print('PASS', role, preset, 'host independently rejected stale request', flush=True)
            assert scheduled()[-1]['status'] == 'running'
            second.release.set()

            def finished():
                turns = scheduled()
                return len(turns) == 2 and turns[-1]['status'] == 'completed' and turns[-1].get('end')
            until('second occurrence completion', finished)
            a, b = scheduled()
            assert a['status'] in ('cancelled', 'aborted') and a['end'] < b['seq'] and b['reply'] == SECOND, (a, b)
            assert not active_token() and proc.poll() is None
            with auto.ledger() as db:
                runs = db.execute('SELECT * FROM runs ORDER BY slot').fetchall()
                assert len(runs) == 2 and all(r['ended'] for r in runs), [tuple(r) for r in runs]
                assert [r['state'] for r in runs] == ['aborted', 'completed']
                assert db.execute('SELECT count(*) FROM plans').fetchone()[0] == 1
                assert db.execute('SELECT count(*) FROM sessions').fetchone()[0] == 1
                assert db.execute('SELECT count(*) FROM dispatch_requests').fetchone()[0] == 1
            with routing.connection() as db:
                job, = db.execute('SELECT * FROM jobs')
                assert job['id'] == DISPATCH and job['status'] == 'completed' and not job['cancel_requested']
                assert db.execute('SELECT count(*) FROM event_outbox').fetchone()[0] == 1
            latest = original()
            for key in ('dispatch_id', 'attempt_id', 'native_session_id', 'status', 'final_message'):
                assert latest[key] == receipt[key], key
            assert path.read_bytes() == archived
            assert len(requests[role]) == 4 and not queues[role], len(requests[role])
            print('PASS', role, preset, 'stale token rejected, second turn completed, original receipt unchanged')
        finally:
            first.release.set()
            second.release.set()


if __name__ == '__main__':
    if len(sys.argv) not in (3, 4) or sys.argv[2] not in ('sdk', 'desktop') or (
            len(sys.argv) == 4 and sys.argv[3] not in ('standard', 'ptc')):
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
