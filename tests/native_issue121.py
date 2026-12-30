"""Run real Monitor workers with loopback-only model streams and temporary homes."""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from test_codex_resume_model import LocalResponses
from test_issue42_dsh_controls import MockDshMessagesHandler
import routing
import dispatch_notices


class Scenario:
    def __init__(self, label):
        self.label = label
        self.sender, self.target = 'source-'+label, 'dest-'+label
        self.marker = 'reminder-'+secrets.token_hex(8)
        self.started, self.release = threading.Event(), threading.Event()
        self.sent = False
        self.arrived = []
        self.result = ''

    def respond(self, executor, request):
        inputs = request['messages' if executor == 'dsh' else 'input']
        text = json.dumps(inputs, ensure_ascii=False)
        if not request.get('tools'):
            return
        if self.target in text:
            if self.marker in text and 'Monitor dispatch reminder' in text:
                self.arrived.append(executor)
            elif not self.started.is_set():
                self.started.set()
                assert self.release.wait(100)
            return
        if self.sender not in text:
            return
        if self.sent:
            self.result = json.dumps(inputs[-1], ensure_ascii=False)[-450:]
            return
        self.sent = True
        args = dict(target_dispatch_id=self.target, message=self.marker, dedupe_key=self.label)
        names = [tool.get('name','') for tool in request['tools']]
        for tool in request['tools']:
            if tool.get('type')=='namespace' and any(t['name']=='notify_dispatch' for t in tool['tools']):
                return dict(name='notify_dispatch',namespace=tool['name'],input=args)
        name = next((key for key in names if 'notify_dispatch' in key), None)
        if name:
            return dict(name=name, input=args)
        if executor == 'dsh' and 'run_code' in names:
            return dict(name='run_code', input=dict(description='Notify monitored task',
                code='inspect(await tools.notify_dispatch('+json.dumps(args)+'))'))
        self.result = 'Missing tool: '+str(names)


class Responses(LocalResponses):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        call = self.server.case.respond('codex', request)
        uid = secrets.token_hex(8)
        item = (dict(type="function_call", id="fc_"+uid, call_id="call_"+uid, name=call['name'],
                     arguments=json.dumps(call['input'])) if call else
                dict(type="message", id="m_"+uid, role="assistant", status="completed",
                     content=[dict(type="output_text",text="complete",annotations=[])]))
        if call and 'namespace' in call:
            item['namespace']=call['namespace']
        response = dict(id="resp_"+uid, object="response", model=request["model"],
                        status="completed", output=[item], usage=dict(input_tokens=5,output_tokens=2,total_tokens=7))
        events = [dict(type="response.created", response={**response,"status":"in_progress","output":[]}),
                  dict(type="response.output_item.done", output_index=0, item=item),
                  dict(type="response.completed", response=response)]
        body = "".join("data: "+json.dumps(e)+"\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def stream(peer, request):
    call = peer.case.respond('dsh', request)
    return dict(tool_use=dict(id='call_'+secrets.token_hex(8), **call)) if call else 'complete'


def exercise(c, cwd, source, target, busy, transport):
    routing.save_global_defaults(default_executor='codex',codex_transport=transport)
    def submit(chat, executor, did):
        routing.choose(chat, executor)
        opts = dict(dsh_agent='standard') if executor=='dsh' else {}
        result = routing.prepare(chat, did, "Monitor fixture "+did, str(cwd), mode='read-only', **opts)
        assert result['status']=='running', result

    def wait(phase):
        end = time.monotonic()+80
        while time.monotonic()<end:
            if phase=='delivery':
                dispatch_notices.tick()
            with routing.connection() as db:
                notices = dispatch_notices.recent(db, c.sender)
                rows = {r['id']:r for r in db.execute("SELECT * FROM jobs")}
                for r in rows.values():
                    assert r['status'] in ('running','completed'), (r['id'],str(routing.job_trace(db,r).get('events'))[-500:])
                if phase=='target' and (c.started.is_set() if busy else rows[c.target]['status']=='completed'):
                    return
                if phase=='sender' and rows[c.sender]['status']=='completed':
                    assert len(notices)==1, (c.label,c.sent,c.result)
                    return
                if phase=='delivery':
                    n, = notices
                    assert n['state'] in ('queued','submitted','received'), n
                    if n['state']=='received' and all(r['status']=='completed' for r in rows.values()):
                        assert c.arrived==[target], (c.label,c.arrived,n)
                        if n['child_dispatch_id']:
                            child=rows[n['child_dispatch_id']]
                            assert child['conversation']==rows[c.target]['conversation']
                            assert dispatch_notices.silent(db,dict(dispatch_id=child['id'],attempt_id=child['attempt_id'],
                                                                  status='completed'))
                        print(c.label,'received once', 'child' if n['child_dispatch_id'] else 'steer', flush=True)
                        return
                    if time.monotonic()>end-76:
                        c.release.set()
            time.sleep(.1)
        raise TimeoutError((phase,c.label,c.arrived,notices))
    if not busy:
        c.release.set()
    try:
        submit('receiver',target,c.target)
        wait('target')
        submit('observer',source,c.sender)
        wait('sender')
        wait('delivery')
    finally:
        c.release.set()


def main(scenario=None, *, case=None):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        cwd, home = root/'repo', root/'codex'
        cwd.mkdir()
        home.mkdir()
        def serve(handler):
            peer = stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0), handler))
            peer.requests = []
            threading.Thread(target=peer.serve_forever,daemon=True).start()
            stack.callback(peer.shutdown)
            return peer
        dsh, codex = serve(MockDshMessagesHandler), serve(Responses)
        dsh.on_stream = stream
        if case is not None:
            dsh.case = codex.case = case
        (home/'config.toml').write_text(
            'model = "gpt-5.4"\nmodel_provider = "fixture"\n'
            '[model_providers.fixture]\nname = "Loopback"\n'
            f'base_url = "http://127.0.0.1:{codex.server_port}/v1"\n'
            'wire_api = "responses"\nrequest_max_retries = 0\nstream_max_retries = 0\n',encoding='utf8')
        env={k:v for k,v in os.environ.items() if k.upper() in {
            'PATH','PATHEXT','COMSPEC','SYSTEMROOT','WINDIR','TEMP','TMP','TEMPDIR','LANG','SYSTEMDRIVE'}}
        env.update(HOME=str(root),USERPROFILE=str(root),CODEX_HOME=str(home),DSH_HOME=str(root/'dsh'),
            ANTIGRAVITY_MONITOR_DSH_PATH=shutil.which('dsh'),ANTIGRAVITY_MONITOR_CODEX_PATH=shutil.which('codex'),
            ANTIGRAVITY_MONITOR_DSH_STORED_AUTH='0',ANTIGRAVITY_SCRATCH_DIR=str(root/'scratch'),
            DSH_TELEMETRY='0',DO_NOT_TRACK='1',DEEPSEEK_API_KEY=secrets.token_hex(16),
            DEEPSEEK_BASE_URL=f'http://127.0.0.1:{dsh.server_port}',NO_PROXY='127.0.0.1,localhost',
            HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1')
        stack.enter_context(patch.dict(os.environ,env,clear=True))
        if scenario:
            return scenario(cwd, dsh)
        for transport in ('app-server','exec'):
            for busy in (False,True):
                for source in ('codex','dsh'):
                    for target in ('codex','dsh'):
                        if transport=='exec' and 'codex' not in (source,target):
                            continue
                        label='-'.join([source,target,'busy' if busy else 'idle',transport])
                        if sys.argv[1:] and label not in sys.argv[1:]:
                            continue
                        dsh.case = codex.case = Scenario(label)
                        exercise(dsh.case,cwd,source,target,busy,transport)


if __name__ == '__main__':
    main()
