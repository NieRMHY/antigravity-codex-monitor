"""Offline integration with two DSH schedulers in the same disposable profile."""
import json
import os
import subprocess
import tempfile
import sys
import threading
import time
import uuid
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


def main(scenario=None):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        cwd = root / 'space'
        cwd.mkdir()
        stack.enter_context(patch.dict(os.environ, DSH_HOME=str(root / 'data'), HOME=str(root),
                                       USERPROFILE=str(root), CODEX_HOME=str(root / 'codex')))
        stack.enter_context(patch.object(event_followup, 'host_state', return_value=('CASCADE_RUN_STATUS_IDLE', root)))
        with routing.connection(True):
            pass
        with auto.ledger(True) as db:
            for owner in ['chat-a', 'chat-b']:
                auto.change(db, owner, '', 'chat', 'allow', '0.0.0')
        config = PLUGIN / 'dsh-resident.yml'
        desktop = root / 'default.yml'
        desktop.write_text("""
- insert:
    - id: test-default-domain
      name: """ + json.dumps((PLUGIN / 'scripts/monitor-view/host.mjs').as_posix()) + """
      inject: [workspaceRegistry, sessionController]
""", encoding='utf8')
        bad = root / 'shared.yml'
        bad.write_text('- id: storage-domain\n  config:\n    backend: json\n    routes:\n      schedule: json\n')
        requests = {"desktop": [], "sdk": []}
        queues = {'sdk': [], 'desktop': []}
        calls = dict.fromkeys(queues, 0)

        logs = {}

        def launch(role, override=None, *, preload=None):
            def respond(server, request):
                if not request.get('tools'):
                    return 'ok'
                requests[role].append(request)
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
            entry = Path(sys.argv[1]).resolve()
            if os.name == 'nt' and entry.name.lower() == 'dsh.cmd':
                import dispatch_worker
                with patch.dict(os.environ, ANTIGRAVITY_MONITOR_DSH_PATH=str(entry)):
                    args = dispatch_worker.dsh_command(cwd, env)
            else:
                args = ['node', str(entry)]
            if preload:
                args.insert(1, '--import=' + preload.resolve().as_uri())
            if role == 'sdk':
                args += ['sdk-preset', '--patch', str(config)]
            else:
                args += ['web', '--patch', str(desktop), '--no-open', '--port', '0']
            if override:
                args.extend(['--patch', str(override)])
            log = root / (uuid.uuid4().hex + '.log')
            logs[role] = log
            with log.open('wb') as output:
                proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
            stack.callback(stop, proc)
            return proc, log

        def ready(role, previous=None, *, preload=None):
            proc, log = launch(role, preload=preload)
            for _ in range(600):
                if proc.poll() is not None:
                    break
                info = auto.sdk_descriptor() if role == 'sdk' else native.descriptor()
                if info and info['instance'] != previous:
                    native.connect(info)[0].close()
                    return proc, info
                time.sleep(.1)
            raise RuntimeError(log.read_text('utf8', errors='replace')[-1800:])

        def reject(override, reason):
            proc, log = launch('sdk', override)
            try:
                proc.wait(timeout=50)
            except subprocess.TimeoutExpired:
                stop(proc)
            logs = log.read_text('utf8', errors='replace')
            if override:
                # DSH's appExit(1) may terminate before its logger flushes.
                assert (auto.root() / 'sdk-schedules' / 'owner.sqlite').exists(), logs[-1800:]
                assert proc.returncode == 1 and not list((root / 'data').rglob('schedule.json')), logs[-1800:]
            else:
                assert reason in logs, logs[-1800:]

        if scenario:
            try:
                return scenario(ready, queues, requests, cwd)
            except Exception:
                for name, log in logs.items():
                    print(name, log.read_text("utf8", errors="replace")[-1400:])
                with auto.ledger() as db:
                    for table in ['sessions', 'plans', 'creations', 'runs', 'scheduler_hosts', 'handoffs']:
                        print(table, [tuple(x) for x in db.execute('SELECT * FROM ' + table)])
                raise

        reject(bad, 'Refusing to start a shared DSH schedule domain')
        assert not auto.sdk_descriptor()
        print('PASS shared schedule override refused')
        _, default_host = ready('desktop')
        proc, isolated = ready('sdk')
        reject(None, 'DSH SDK scheduler already running')
        assert auto.sdk_descriptor()['instance'] == isolated['instance']
        stop(proc)
        _, recovered = ready('sdk', isolated['instance'])
        print('PASS competing SDK blocked, new owner acquired lock after forced exit')
        hosts = dict(desktop=default_host, sdk=recovered)
        when = int(time.time()) + 34
        rule = time.strftime('DTSTART:%Y%m%dT%H%M%SZ', time.gmtime(when)) + '\nRRULE:FREQ=MINUTELY;INTERVAL=1;COUNT=1'

        def run(role, owner, preset):
            req = dict(action='run', request=uuid.uuid4().hex, session='', monitorResume=False, agent=preset,
                       effort='low', cwd=str(cwd), sandbox='read-only', permission='read-only', prompt='local fixture',
                       noSubagents=True)
            host = auto.prepare(dict(conversation=owner, id=uuid.uuid4().hex), req, hosts[role] if role == 'desktop' else None)
            assert host['instance'] == hosts[role]['instance']
            queues[role].append(call('schedule_create', dict(title='dual', prompt='same task description',
                                                             rrule=rule, target='this_session'), preset))
            turns = list(native.desktop_rows(dict(req, host=host), timeout=45))
            assert turns[-1].get('ok'), [x.get('message') for x in turns if x['type'] == 'error']
            state = auto.panel(owner)['sessions']
            assert len(state) == 1 and len(state[0]['plans']) == 1 and state[0]['host'] == role, state
            queues[role].append(call('notify_commander', dict(message=role), preset))
            return state[0]['sid'], state[0]['plans'][0]['id']

        a = run('desktop', 'chat-a', 'standard')
        b = run('sdk', 'chat-b', 'ptc')
        assert a[0] != b[0] and a[1] != b[1]
        before = calls.copy()
        assert time.time() < when
        time.sleep(max(0, when - time.time()))
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            with auto.ledger() as db:
                if db.execute("SELECT count(*) FROM runs WHERE state='completed'").fetchone()[0]==2:
                    break
            time.sleep(.2)
        with auto.ledger() as db:
            rows = list(db.execute('SELECT sid,plan,slot,state FROM runs'))
            assert len(rows) == 2 and {(r['sid'], r['plan']) for r in rows} == {a, b}, (a, b, [tuple(r) for r in rows], calls)
            assert all(r['state'] == 'completed' and r['slot'] == when * 1000 for r in rows)
            assert all(calls[k] == before[k] + 2 for k in before), (before, calls)
            assert sorted((r['owner'], r['body']) for r in db.execute('SELECT * FROM notices')) == [
                ('chat-a', 'desktop'), ('chat-b', 'sdk')]
        print('PASS same profile and timestamp, two plans, one run and one notification per original owner')


if __name__ == '__main__':
    main()
