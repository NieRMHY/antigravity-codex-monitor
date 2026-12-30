"""Exercise CLI-created Codex sessions through both Monitor workers, locally."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from test_codex_resume_model import LocalResponses, executables
import routing


def wait(did, sid, chat, project):
    until=time.monotonic()+55
    while time.monotonic()<until:
        with routing.connection() as db:
            row=db.execute("SELECT * FROM jobs WHERE id=?",(did,)).fetchone()
            if row['status'] not in ('pending','running'):
                trace=json.loads(row['trace'])
                assert row['status']=='completed', (row['status'],str(trace)[-1400:])
                assert (row['native_session_id'] or trace.get('session_id'))==sid,trace
                assert row['conversation']==chat and Path(trace['workdir']).resolve()==project,trace
                assert routing.session_routes.current(db,'codex',sid)[0]==chat
                return
        time.sleep(.15)
    raise TimeoutError(did)


def run():
    cli=executables.executable('codex')
    assert cli
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1',0),LocalResponses) as peer:
        peer.models=[]
        thread=threading.Thread(target=peer.serve_forever,daemon=True)
        thread.start()
        project=Path(tmp).resolve()/'project'
        project.mkdir()
        home=project.parent/'home'
        home.mkdir()
        (home/'config.toml').write_text(
            'model = "fixture-default"\nmodel_provider = "fixture"\n'
            '[model_providers.fixture]\nname = "Local fixture"\n'
            f'base_url = "http://127.0.0.1:{peer.server_port}/v1"\n'
            'wire_api = "responses"\nrequest_max_retries = 0\nstream_max_retries = 0\n',
            encoding='utf8')
        try:
            with patch.dict(os.environ,CODEX_HOME=str(home),DSH_HOME=str(home/'dsh'),
                            NO_PROXY='127.0.0.1,localhost'), \
                    patch.object(routing.dsh_options,'bound_folders',return_value=[project]):
                cmd=executables.codex_command(cli)+['exec','--skip-git-repo-check','-s','read-only','--json','-']
                result=subprocess.run(cmd,cwd=project,input='Original prompt',text=True,capture_output=True,
                                      encoding='utf8',errors='replace',check=True,timeout=45)
                sid=next(json.loads(line)['thread_id'] for line in result.stdout.splitlines()
                         if line.startswith('{') and json.loads(line).get('type')=='thread.started')
                item,=routing.session_routes.discover('codex',str(project),0,30)['sessions']
                assert item['session_id']==sid and item['prompt']=='Original prompt',item
                for n,transport in enumerate(('exec','app-server')):
                    os.environ[routing.TRANSPORT_ENV]=transport
                    who='sender-'+str(n)
                    model='fixture-'+str(n)
                    ack=routing.prepare(who,'import-'+str(n),'Continue in this session.',
                        str(project) if n else '',resume=sid,codex_model=model,mode='read-only')
                    wait(ack['dispatch_id'],sid,who,project)
                    assert peer.models[-1]==model,peer.models
                    reply=routing.continue_dispatch('proxy',ack['dispatch_id'],'keep-'+str(n),
                        'Continue with default settings.',ownership='keep')
                    wait(reply['dispatch_id'],sid,who,project)
                    assert peer.models[-1]=='fixture-default',peer.models
                    print('PASS',transport,'CLI import, original ID + cwd, explicit model, keep + default',flush=True)
        finally:
            peer.shutdown()
            thread.join()


if __name__=='__main__':
    run()
