"""Exercise scoped alerts and a converted schedule in a disposable DSH profile."""
import json
import os
import subprocess
import tempfile
import sys
import threading
import time
import uuid
import zipfile
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_issue42_dsh_controls import MockDshMessagesHandler, PLUGIN, routing
import dsh_automation as auto
import dsh_native as native
import event_followup


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


def call(name, args, preset):
    if preset == 'ptc':
        args = dict(code='inspect(await tools.' + name + '(' + json.dumps(args) + '))', description='local test')
        name = 'run_code'
    return dict(tool_use=dict(id=uuid.uuid4().hex, name=name, input=args))


def legacy_watch(stack,root,cwd,wid,owner):
    """Run the shipped 2.8.10 SDK and its original sidecar heartbeat to a real stop."""
    import dsh_upgrade
    path=root/'legacy.zip'
    subprocess.run(['git','archive','--format=zip','-o',str(path),
                    '482e8501170dad8d6c92dc09f216daa776d4e8fe','plugin'],cwd=PLUGIN.parent,check=True)
    with zipfile.ZipFile(path) as z:
        z.extractall(root/'legacy')
    env={**os.environ,'DEEPSEEK_BASE_URL':'http://127.0.0.1:1','DEEPSEEK_API_KEY':uuid.uuid4().hex,
         'PYTHONPATH':'','HTTP_PROXY':'http://127.0.0.1:1','HTTPS_PROXY':'http://127.0.0.1:1'}
    program="""
import sys,time
import dsh_watch,dispatch_worker,dsh_alerts,routing
entry,wid,owner,cwd=sys.argv[1:]
dispatch_worker.dsh_command=lambda *args:['node',entry]
with routing.connection(True) as db:
    db.execute('''INSERT INTO jobs(id,conversation,parent_dispatch_id,prompt,cwd,mode,effort,executor,resume,
        attempt_id,status,created,updated) VALUES ('legacy',?,'','test',?,'read-only','low','dsh','','try','completed',1,1)''',
        (owner,cwd))
    db.execute('CREATE TABLE IF NOT EXISTS dsh_launch_settings(id TEXT,model TEXT,effort TEXT)')
    dsh_alerts.install(db)
    dsh_watch.install(db)
    db.execute('''INSERT INTO monitor_watch(id,owner,root,revision,state,host,targets,minutes,expires,command,current_job,touched)
        VALUES(?,?,'legacy',1,'pending','sdk','["target"]',5,?,'create','legacy',?)''',
        (wid,owner,routing.now_ms()+360000,routing.now_ms()))
for n in range(260):
    dsh_watch.tick()
    with routing.connection() as db:
        row=db.execute('SELECT state,failure FROM monitor_watch WHERE id=?',(wid,)).fetchone()
    if row[0]=='stopped' and not (dsh_watch.location(wid)/'lease.json').exists():
        sys.exit(0)
    if row[0]=='failed':
        raise AssertionError(row[1])
    time.sleep(.25)
raise TimeoutError('No native stop')
"""
    old=subprocess.Popen([sys.executable,'-c',program,str(Path(sys.argv[1]).resolve()),wid,owner,str(cwd)],
                         cwd=root/'legacy/plugin',env=env)
    stack.callback(stop,old)
    for _ in range(200):
        if old.poll() is not None:
            raise RuntimeError('Legacy DSH could not start')
        with routing.connection() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='monitor_watch'").fetchone():
                row=db.execute("SELECT * FROM monitor_watch WHERE id=?",(wid,)).fetchone()
                if row and row['state']=='active':
                    break
        time.sleep(.2)
    else:
        raise TimeoutError('Legacy schedule not active')
    assert row['session'] and row['task'] and row['next']
    for _ in range(2):
        dsh_upgrade.prepare(routing.database().parent)
    assert old.wait(timeout=10)==0
    with routing.connection() as db:
        current=db.execute("SELECT * FROM monitor_conversions").fetchall()
        assert len(current)==1 and current[0]['state']=='draft'
        source=json.loads(current[0]['source'])
        assert source['next']==row['next'] and source['expires']==row['expires']
        print('PASS legacy DSH stop and idempotent draft, original deadline and next occurrence')
        return current[0]['sid'],source['next']


def main():
    role, preset = sys.argv[2:4]
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        cwd = root / 'space'
        cwd.mkdir()
        stack.enter_context(patch.dict(os.environ, DSH_HOME=str(root / 'data'), HOME=str(root),
                                       USERPROFILE=str(root), CODEX_HOME=str(root / 'codex')))
        stack.enter_context(patch.object(event_followup, 'host_state', return_value=('CASCADE_RUN_STATUS_IDLE', root)))
        with routing.connection(True):
            pass
        with auto.ledger(True):
            pass
        config = PLUGIN / 'dsh-resident.yml'
        desktop = root / 'default.yml'
        desktop.write_text("""
- insert:
    - id: test-default-domain
      name: """ + json.dumps((PLUGIN / 'scripts/monitor-view/host.mjs').as_posix()) + """
      inject: [workspaceRegistry, sessionController]
""", encoding='utf8')
        queues = {'sdk': [], 'desktop': []}
        calls = dict.fromkeys(queues, 0)

        results=[]
        toolsets=[]
        def launch(role, override=None):
            def respond(server, request):
                if not request.get('tools'):
                    return 'ok'
                toolsets.append([t.get('name') for t in request['tools']])
                if calls[role]:
                    results.append(str(request['messages'][-2:])[-800:])
                calls[role] += 1
                return queues[role].pop(0) if queues[role] else 'OK'

            server = stack.enter_context(ThreadingHTTPServer(('127.0.0.1', 0), MockDshMessagesHandler))
            server.requests = []
            server.on_stream = respond
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            env = {k: v for k, v in os.environ.items() if k in (
                'HOME', 'USERPROFILE', 'DSH_HOME', 'PATH', 'PATHEXT', 'COMSPEC', 'SYSTEMROOT', 'WINDIR',
                'TEMP', 'TMP', 'TMPDIR', 'LANG', 'SYSTEMDRIVE', 'LOCALAPPDATA', 'APPDATA')}
            env.update(DEEPSEEK_BASE_URL=f'http://127.0.0.1:{server.server_port}', DEEPSEEK_API_KEY=uuid.uuid4().hex,
                       NO_PROXY='localhost,127.0.0.1', HTTP_PROXY='http://127.0.0.1:1', HTTPS_PROXY='http://127.0.0.1:1',
                       DO_NOT_TRACK='1', DSH_TELEMETRY='0')
            args = ['node', str(Path(sys.argv[1]).resolve())]
            if role == 'sdk':
                args += ['sdk-preset', '--patch', str(config)]
            else:
                args += ['web', '--patch', str(desktop), '--no-open', '--port', '0']
            if override:
                args.extend(['--patch', str(override)])
            log = root / (uuid.uuid4().hex + '.log')
            with log.open('wb') as output:
                proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
            def report():
                if sys.exc_info()[0]:
                    print(log.read_text('utf8',errors='replace')[-1800:])
            stack.callback(report)
            stack.callback(stop, proc)
            return proc, log

        def ready(role, previous=None):
            proc, log = launch(role)
            for _ in range(300):
                if proc.poll() is not None:
                    break
                info = auto.sdk_descriptor() if role == 'sdk' else native.descriptor()
                if info and info['instance'] != previous:
                    native.connect(info)[0].close()
                    return proc, info
                time.sleep(.1)
            raise RuntimeError(log.read_text('utf8', errors='replace')[-1800:])

        proc, host = ready(role)
        assert host['sessionSync'] == 2
        owner = 'local-chat'
        rid = 'monitor-' + uuid.uuid4().hex
        req = dict(action='run', request=rid, session='', monitorResume=False, agent=preset,
                   effort='low', cwd=str(cwd), sandbox='read-only', permission='read-only',
                   prompt='local fixture', noSubagents=True)
        info = auto.prepare(dict(conversation=owner, id=uuid.uuid4().hex), req, host if role=='desktop' else None)
        assert info['instance'] == host['instance']
        with auto.ledger(True) as db:
            auto.change(db, owner, '', 'chat', 'allow', '0.0.0')
        text='🌧中\n'*5333 + '尾!'
        args=[dict(message='a'*908,content='b'*908),'bad',dict(message=' ',delivery='not-valid'),
              dict(message='abc',severity='info'),dict(message=text),dict(message='note',delivery='record')]
        queues[role]+=[call('notify_commander',a,preset) for a in args]+['OK']
        turns=list(native.desktop_rows(dict(req,host=info),timeout=40))
        for result,expected in zip(results,['unknown_parameter','invalid_object','empty_message','unknown_parameter','queued','recorded'],strict=True):
            assert expected in result,result
        assert turns[-1].get('ok'),turns[-1]
        data=auto.panel(owner)
        assert sorted((x['state'],x['length']) for x in data['notices'])==[('queued',16001),('recorded',4)]
        assert all(e['recovered'] for e in data['failures'])
        item=next(x for x in data['notices'] if x['state']=='queued')
        pages=[auto.control(owner,dict(operation='notice_page',id=item['id'],page=n)) for n in range(5)]
        assert ''.join(x['message'] for x in pages)==text
        def send(_,user,message,timeout):
            assert user==owner and '尾!' not in message
            return subprocess.CompletedProcess([],0,json.dumps(dict(response=dict(sendMessage=dict(recipientId=user,content=message)))))
        with patch.object(event_followup,'send_agentapi',side_effect=send) as out:
            auto.deliver(owner,root,None,root)
            auto.deliver(owner,root,None,root)
            assert out.call_count==1
        batch=json.loads((root/('monitor-alert-'+item['id']+'.json')).read_bytes())
        assert len(batch['notices'])==1 and batch['notices'][0]['message']==text[:4000]
        assert (root/batch['notices'][0]['message_file']).read_bytes().decode()==text
        print('PASS',role,preset,'N01-N03 16001 characters, one delivery, separate recorded item')
        if role=='sdk' and preset=='standard':
            import dsh_upgrade as upgrade
            import dsh_receipts as receipts
            stamp=routing.now_ms()
            sid='session-'+str(uuid.uuid4())
            wid=uuid.uuid4().hex
            source=dict(targets=json.dumps(['target']),minutes=5,host='desktop',next=stamp+16000,expires=stamp+360000)
            with routing.connection(True) as db:
                db.execute("""INSERT INTO jobs(id,conversation,parent_dispatch_id,prompt,cwd,mode,effort,executor,resume,
                    attempt_id,status,created,updated) VALUES ('target',?,'','test',?,'read-only','low','dsh','','try','failed',1,1)""",
                    (owner,str(cwd)))
            if '--legacy' in sys.argv:
                sid,source['next']=legacy_watch(stack,root,cwd,wid,owner)
            else:
                with routing.connection(True) as db:
                    db.execute("""CREATE TABLE monitor_conversions(id TEXT PRIMARY KEY,owner TEXT,revision INTEGER,state TEXT,
                    source TEXT,sid TEXT UNIQUE,task TEXT,issue TEXT)""")
                    db.execute("INSERT INTO monitor_conversions VALUES(?,?,1,'draft',?,?,NULL,NULL)",(wid,owner,json.dumps(source),sid))
            with auto.ledger(True) as db:
                auto.change(db,owner,'','chat','inherit','0.1.0')
            with patch.object(receipts,'confirm'),patch.object(event_followup,'available',return_value=True):
                upgrade.convert(owner,dict(id=wid,revision=1))
            converted=upgrade.panel(owner)[0]
            assert converted['state']=='linked' and converted['task']
            file=upgrade._folder(sid)/'status.json'
            assert json.loads(file.read_bytes())['targets'][0]['status']=='failed'
            queues[role]+=[call('read',dict(file_path='status.json'),preset),
                           call('notify_commander',dict(message='converted schedule'),preset),'OK']
            deadline=time.monotonic()+max(33,(source['next']-routing.now_ms())/1000+20)
            print('Waiting for native due time',source['next'],flush=True)
            while time.monotonic()<deadline:
                if any(n['sid']==sid and n['state']=='queued' for n in auto.panel(owner)['notices']):
                    break
                time.sleep(.2)
            else:
                with auto.ledger() as db:
                    print([dict(x) for x in db.execute("SELECT task,stamp,expires FROM converted_checks")])
                raise AssertionError((toolsets[-1],results[-2:],auto.panel(owner)['failures']))
            assert any('failed' in m and 'target' in m for m in results[-3:]),results[-3:]
            print('PASS converted schedule running and authorized only for the converted session')
            with patch.object(event_followup,'send_agentapi',side_effect=send) as out:
                auto.deliver(owner,root,None,root)
                auto.deliver(owner,root,None,root)
                assert out.call_count==1
if __name__=='__main__':main()
