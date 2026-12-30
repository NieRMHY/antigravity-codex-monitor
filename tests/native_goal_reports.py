"""Two native Goal rounds on each DSH transport. Local model and event service."""
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from test_issue42_dsh_controls import MockDshMessagesHandler, PLUGIN, routing
import dispatch_worker
import dsh_groups
import dsh_native
import event_followup


import dsh_alerts as alerts
import dsh_automation as auto


def exercise(host):
    with ExitStack() as stack:
        # Keep the DSH session tree short enough for ordinary Windows path limits.
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        cwd = root/'workspace'
        cwd.mkdir()
        cli=shutil.which('dsh')
        if not cli:
            raise RuntimeError("Set PATH to the DSH installation first.")
        stack.enter_context(patch.dict(os.environ,ANTIGRAVITY_MONITOR_DSH_PATH=str(Path(cli).absolute()),DSH_HOME=str(root/'dsh'),HOME=str(root),USERPROFILE=str(root),
             CODEX_HOME=str(root/'codex'),ANTIGRAVITY_MONITOR_DSH_STORED_AUTH='0',
             ANTIGRAVITY_MONITOR_WRITE_SANDBOX='workspace-write',DSH_TELEMETRY='0', DO_NOT_TRACK='1'))
        peer = stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0),MockDshMessagesHandler))
        peer.requests=[]
        server_thread=threading.Thread(target=peer.serve_forever,daemon=True)
        server_thread.start()
        stack.callback(peer.shutdown)
        os.environ.update(DEEPSEEK_BASE_URL=f'http://127.0.0.1:{peer.server_port}',DEEPSEEK_API_KEY=uuid.uuid4().hex,
              NO_PROXY='127.0.0.1,localhost',HTTPS_PROXY='http://127.0.0.1:1',HTTP_PROXY='http://127.0.0.1:1')
        if host=='desktop':
            profile = dsh_groups.home()/'profiles/desktop'
            profile.mkdir(parents=True)
            dsh_groups.configure_desktop(PLUGIN)
            env = routing.codex_environment()
            executable = dispatch_worker.dsh_command(cwd,env)
            # Kill the actual web host, including on Windows where npm provides a .cmd wrapper.
            if os.name=='nt' and cli.lower().endswith('.cmd'):
                npm = Path(cli).parent.parent/'@deepseek-ai/dsh/lib/bin.js'
                if npm.is_file():
                    executable = ['node',str(npm)]
            args = executable+['web','--patch',str(profile/'cordis.patch.yml'),
                                                        '--no-open','--port','0']
            log = stack.enter_context((root/'desktop.log').open('w+b'))
            proc=subprocess.Popen(args,env=env,cwd=cwd,stdout=log,stderr=log)
            stack.callback(lambda: (proc.kill(),proc.wait(timeout=10)))
            for _ in range(150):
                if dsh_native.descriptor() or proc.poll() is not None:
                    break
                time.sleep(.1)
            assert dsh_native.descriptor(),"Desktop bridge did not activate."
        job = dict(id='approvaltest',attempt_id='attempt',conversation='room',cwd=str(cwd),mode='write',
                   effort='medium',resume='',status='running',executor='dsh',started=routing.now_ms(),
                   prompt='Test reports',dsh_options=dict(mode='goal',rounds=2,
                            agent="standard" if host!='headless' else '',permission='workspace-write'))
        trace = dict(events=[],workdir=str(cwd))
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,attempt_id,conversation,cwd,mode,effort,resume,status,executor,created,
                      started,updated,prompt) VALUES(:id,:attempt_id,:conversation,:cwd,:mode,:effort,:resume,
                      :status,:executor,:started,:started,:started,:prompt)""",job)
            event_followup.install_schema(db)
            db.execute("INSERT INTO event_watches(dispatch,owner) VALUES('approvaltest','room')")
            alerts.install(db)
            db.execute("INSERT INTO monitor_receipt_policy(dispatch,policy,notify,request) VALUES('approvaltest','normal','session','test')")
            db.execute("CREATE TABLE monitor_session_requests(dispatch,scope,stamp)")
            db.execute("INSERT INTO monitor_session_requests VALUES('approvaltest','turn','0.0.0')")
        import native_project
        target=native_project.permit_peer(root,'room')
        recipients=iter(['room',target])
        def respond(_,r):
            if not r.get('tools'):
                return 'ok'
            msgs=r['messages']
            if msgs[-1]['role']=='user' and 'tool_result' not in str(msgs[-1]):
                names=[t['name'] for t in r['tools']]
                args=dict(message='Goal update',target=next(recipients),dedupe_key='same')
                tool='notify_commander'
                if tool not in names and 'run_code' in names:
                    tool='run_code'
                    args=dict(code='inspect(await tools.notify_commander('+json.dumps(args)+'))',description='test')
                return dict(tool_use=dict(id=uuid.uuid4().hex,name=tool,input=args))
            return 'continue'
        peer.on_stream=respond
        diag=stack.enter_context(tempfile.TemporaryFile())
        with patch.object(event_followup,'available',return_value=True), patch.object(dsh_native,'available',return_value=host!='headless'):
            state=dispatch_worker.run_dsh(job,trace,diag)
        with auto.ledger(True) as ledger:
            rows=ledger.execute("SELECT * FROM notices WHERE state IN ('queued','addressed')").fetchall()
            assert not ledger.execute('SELECT * FROM settings').fetchone()
            if len(rows)!=2:
                diag.seek(0)
                print(state,trace,diag.read()[-2000:],flush=True)
                print([(len(r.get('tools',[])),str(r.get('messages',[''])[-1])[-160:]) for r in peer.requests])
            assert len(rows)==2,len(rows)
            assert sorted(row['state'] for row in rows)==['addressed','queued']
        native_project.receive(root,'room',target,'Goal update')
        assert trace['transport_kind']==dict(desktop='dsh_desktop',sdk='dsh_sdk_preset',headless='dsh_headless_bridge')[host]
        print('PASS',host,'2 native Goal reports, one execution, no durable grant',flush=True)


if __name__=='__main__':
    for transport in sys.argv[1:] or ['headless','sdk','desktop']:
        exercise(transport)
