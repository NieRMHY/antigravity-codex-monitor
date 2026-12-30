"""Real DSH web / resident SDK with a local Messages fixture. No notification tools."""
import errno
import json
import os
from pathlib import Path
import subprocess
from shutil import which
import tempfile
from urllib.parse import unquote
import sys
import threading
import time
import uuid
from unittest.mock import patch
from contextlib import ExitStack
from http.server import ThreadingHTTPServer

from native_schedulers import auto, call, main, native, routing, stop, PLUGIN
from test_multitask_ui import chromium
import event_followup


def close_browser(proc):
    # On macOS SIGKILL leaves Chrome helpers writing the short profile after
    # the parent has exited. Allow the browser to shut them down first.
    if sys.platform == 'darwin' and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=8)
            return
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
    stop(proc)


def remove_browser_profile(folder):
    # A helper can flush its final writes during rmdir even after Chrome
    # exits. Retry that race only, never suppress a persistent failure.
    deadline = time.monotonic() + 4
    while True:
        try:
            folder.cleanup()
            return
        except OSError as error:
            if error.errno != errno.ENOTEMPTY or time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def browser(stack, dashboard, root, labels):
    # Hosted Ubuntu may expose a cold snap wrapper under chromium.
    executable = (which('google-chrome') if sys.platform.startswith('linux') else None) or chromium()
    if not executable:
        raise RuntimeError("This test requires Chromium to check the visible reply")
    seen = {}
    progress = dict(root=0,polls=0,last_status=None,page='not started')
    class Panel(dashboard.DashboardHandler):
        def log_message(self,*args):
            pass
        def send_response(self,code,message=None):
            if self.path.startswith('/api/state'):
                progress['last_status'] = code
            return super().send_response(code,message)
        def do_GET(self):
            if self.path.startswith('/api/state'):
                progress['polls'] += 1
                try:
                    return super().do_GET()
                except (ConnectionResetError, BrokenPipeError):
                    # The headless client may disconnect during its final poll.
                    return
            if self.path.startswith('/probe/'):
                key,_,value = self.path[7:].partition('/')
                if key in ('page','error'):
                    progress[key] = unquote(value)[:240]
            if self.path.startswith('/visible/'):
                i,response = map(int,self.path.split('/')[-2:])
                if 0 < i < len(labels):
                    seen.setdefault(i,(response,routing.now_ms()))
            if self.path != '/':
                return self.update_json({})
            progress['root'] += 1
            html = (PLUGIN/'ui/app.html').read_bytes()
            script = """
            <script>
              (()=>{
              const labels=LABELS;
              const seen=new Set();
              let previous='';
              const probe=(key,value)=>fetch('/probe/'+key+'/'+encodeURIComponent(String(value).slice(0,200)));
              addEventListener('error',e=>probe('error',e.message));
              addEventListener('unhandledrejection',e=>probe('error',e.reason));
              function inspect(){
                const text=[...document.querySelectorAll('.dsh-external')]
                  .filter(el=>el.getClientRects().length).map(el=>el.textContent);
                const status=[document.visibilityState,document.readyState,
                  document.body.innerText.includes(labels[0])?'dispatch':'waiting',text.length].join(' ');
                if(status!==previous){previous=status;probe('page',status);}
                labels.forEach((label,i)=>{
                  if (i&&!seen.has(i)&&text.filter(row=>row.includes(label)).length===1){
                    const api=performance.getEntriesByType('resource').filter(r=>r.name.includes('/api/state')).at(-1);
                    const response=api ? Math.round(performance.timeOrigin+api.responseEnd) : 0;
                    seen.add(i);fetch('/visible/'+i+'/'+response);
                  }
                });
              }
              new MutationObserver(inspect).observe(document.body,{childList:true,subtree:true,characterData:true});
              addEventListener('load',inspect);
              addEventListener('visibilitychange',inspect);
              inspect();
              })();
            </script>""".replace("LABELS",json.dumps(labels))
            body=html.replace(b'</body>',script.encode()+b'</body>')
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            self.send_error(405)
    service = stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0),Panel))
    threading.Thread(target=service.serve_forever,daemon=True).start()
    stack.callback(service.shutdown)
    args = [executable,'--headless=new','--disable-gpu','--window-size=1280,900','--no-first-run',
            '--no-default-browser-check','--disable-background-networking','--no-proxy-server',
            '--disable-background-timer-throttling','--disable-renderer-backgrounding',
            '--disable-backgrounding-occluded-windows']
    profile = root/'browser'
    env = os.environ.copy()
    if sys.platform == 'darwin':
        # A runner's /private/var/folders/... TMPDIR can exceed the macOS
        # sockaddr_un limit once Chrome adds its socket and profile suffixes.
        folder = tempfile.TemporaryDirectory(prefix='ms-',dir='/tmp')
        stack.callback(remove_browser_profile, folder)
        short = folder.name
        env['TMPDIR'] = short
        profile = Path(short)/'profile'
        args += ['--use-mock-keychain','--password-store=basic']
    elif sys.platform.startswith('linux'):
        args.append('--no-sandbox')
    args += ['--user-data-dir='+str(profile),f'http://127.0.0.1:{service.server_port}/']
    print('Chromium launch',args)
    log = root/'browser.log'
    with log.open('wb') as err:
        proc=subprocess.Popen(args,env=env,stdin=subprocess.DEVNULL,stdout=err,stderr=err)
    stack.callback(close_browser,proc)
    def diagnostics():
        if sys.exc_info()[0]:
            print('Chromium status',proc.poll(),dict(progress),'visible',dict(seen),
                  'stderr',log.read_text('utf8',errors='replace')[-1600:])
    stack.callback(diagnostics)
    # Distinguish startup/renderer failure from a missed idle poll.
    started = time.monotonic()
    deadline = started+32
    while 'dispatch' not in progress['page']:
        if proc.poll() is not None or time.monotonic()>=deadline:
            raise RuntimeError(('Chromium failed to render initial dispatch',dict(progress)))
        time.sleep(.05)
    print('Chromium ready',dict(progress),'startup seconds',round(time.monotonic()-started,2))
    return seen


def scenario(ready, queues, requests, cwd):
    with ExitStack() as stack:
        check(ready,queues,requests,cwd,stack)


def check(ready,queues,requests,cwd,stack):
    role,preset=sys.argv[2:4]
    proc, host = ready(role)
    assert host['sessionSync'] == 2
    transfer = 'transfer' in sys.argv[5:]
    owner = 'local-chat'
    mode = next((x for x in sys.argv[5:] if x in ('record','wake','granted')),None)
    notify = mode in ('record','wake')
    if mode:
        with auto.ledger(True) as db:
            auto.change(db,owner,'','chat','allow','0.0.0')
    rid = 'monitor-' + uuid.uuid4().hex
    req = dict(action='run', request=rid, session='', monitorResume=False, agent=preset,
               effort='low', cwd=str(cwd), sandbox='read-only', permission='read-only',
               prompt='local fixture', noSubagents=True)
    info = auto.prepare(dict(conversation=owner, id=uuid.uuid4().hex), req, host if role=='desktop' else None)
    assert info['instance'] == host['instance']
    # Complete cold browser startup and reach idle polling before the first
    # occurrence. Rendering is still measured from native turn/end (6 s).
    when = int(time.time()) + 46
    count = int(sys.argv[4]) if len(sys.argv)>4 else 2
    rule = time.strftime('DTSTART:%Y%m%dT%H%M%SZ', time.gmtime(when)) + '\nRRULE:FREQ=MINUTELY;INTERVAL=1;COUNT=' + str(count)
    labels = [f'{role} marker {i} 🔔 end' for i in range(count+1)]
    queues[role] += [call('schedule_create', dict(title='silent', prompt='secret scheduler envelope',
                                                rrule=rule, target='this_session'),preset),labels[0]]
    for label in labels[1:]:
        if notify:
            queues[role].append(call('notify_commander',dict(message='notice '+label,delivery=mode),preset))
        queues[role].append(label)
    turns = list(native.desktop_rows(dict(req, host=info),timeout=30))
    assert turns[-1].get('ok'), [x.get('message') for x in turns if x['type']=='error']
    sessions = auto.panel(owner)['sessions']
    assert len(sessions) == 1 and len(sessions[0]['plans']) == 1, sessions
    sid = sessions[0]['sid']
    did = 'monitor-sync'
    trace = dict(session_id=sid,workdir=str(cwd),dsh_request=rid,dsh_delivery='finished',
                 final_message=labels[0],model='fixture')
    with routing.connection(True) as db:
        db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
            created,started,updated,trace,native_session_id) VALUES(?,?,'fixture',?,'read-only','low','','dsh',
            'completed',1,2,3,?,?)""",(did,owner,str(cwd),json.dumps(trace),sid))
    from test_monitor import MonitorTests
    from importlib import reload
    import dashboard_server
    # The shared DSH fixture imports this module before entering its temporary home.
    reload(dashboard_server)
    assert dashboard_server.CODEX_HOME == cwd.parent / 'codex'
    server = MonitorTests()
    server.dashboard = dashboard_server
    mcp = server.load_server()
    seen = browser(stack, dashboard_server, cwd.parent,labels)
    fingerprint = ''
    path = auto.root() / 'live' / (sid+'.json')
    def wait(condition,seconds):
        deadline=time.monotonic()+seconds
        last=None
        while time.monotonic()<deadline:
            try:
                last=json.loads(path.read_text('utf8'))
                if condition(last):
                    return last
            except (OSError,ValueError):
                pass
            time.sleep(.05)
        raise RuntimeError((last, len(requests[role])))
    assert time.time()<when, 'browser startup must precede the first occurrence'
    print('host',role,preset,'protocol',host['sessionSync'],'first due',when)
    current = role
    other = target = None
    for i in range(count+1):
        if transfer and i == 2:
            current = 'sdk' if role=='desktop' else 'desktop'
            queues[current].extend(queues[role])
            queues[role].clear()
            other,target=ready(current)
            stop(proc)
            wait(lambda _: auto.panel(owner)['sessions'][0]['host']==current,30)
            proc,host=ready(role,host['instance'])
            print('Handover',role,'to',current,'and restarted',role)
        snap=wait(lambda s: len(s['turns'])>=i+1 and s['turns'][i]['status']=='completed', 81 if i else 8)
        turn=snap['turns'][i]
        print(i,turn,'rev',snap['revision'][:10],'published',snap['updated'],'read',int(time.time()*1000))
        assert turn['reply']==labels[i] and turn['host']==current
        assert turn['request']==('' if i else rid) and turn['source']==('schedule' if i else 'user')
        assert 'secret scheduler envelope' not in json.dumps(snap)
        state=mcp.get_codex_state(conversation_id=owner,last_fingerprint=fingerprint).structuredContent
        assert state.get('changed'), state.keys()
        fingerprint=state['fingerprint']
        status=mcp.get_dispatch_status(did,owner).structuredContent
        assert status['final_message']==labels[0] and status['status']=='completed'
        if i:
            external=state['sessions'][0]['turns'][0]['dsh_external']
            assert [x['reply'] for x in external]==labels[1:i+1]
            assert status['dsh_latest_turn']['reply']==labels[i]
            print('MCP read',routing.now_ms())
            if seen is not None:
                wait(lambda _: i in seen,10)
                response,dom = seen[i]
                print('HTTP response',response,'Chromium rendered',dom, 'latency',dom-turn['updated'],'ms')
                assert turn['updated']<=response<=dom+5 and 0<=dom-turn['updated']<=6000
    with auto.ledger() as db:
        notices = db.execute("SELECT state FROM notices").fetchall()
        assert len(notices) == (count if notify else 0)
        assert all(row[0] == ('recorded' if mode=='record' else 'queued') for row in notices)
        assert db.execute("SELECT count(*) FROM runs WHERE state='completed'").fetchone()[0]==count
    def send(_,user,message,timeout):
        assert user==owner
        return subprocess.CompletedProcess([],0,json.dumps(dict(response=dict(sendMessage=dict(recipientId=user,content=message)))))
    with patch.object(event_followup,'send_agentapi',side_effect=send) as out:
        for _ in range(2):
            auto.deliver(owner,cwd.parent,None,cwd.parent)
        assert out.call_count==int(mode=='wake'),out.call_count
    print('notifications',mode or 'no grant',len(notices),'mock receives',out.call_count)
    requests_expected = count + 2 + int(notify)*count
    assert sum(map(len,requests.values()))==requests_expected
    stop(proc)
    if other:
        stop(other)
    path.unlink()
    # Simulate an upgrade with neither the old preview nor the new filtered
    # history index. Only the original native session and binding remain.
    (auto.root()/'projections.sqlite').unlink()
    previous=target if current=='desktop' and target else host
    _, restored=ready('desktop',previous['instance'])
    rebuilt=wait(lambda s: len(s['turns'])==count+1,12)
    assert [t['reply'] for t in rebuilt['turns']]==labels and sum(map(len,requests.values()))==requests_expected
    with auto.ledger() as db:
        assert db.execute('SELECT count(*) FROM notices').fetchone()[0]==len(notices)
    print('PASS', role, preset, mode or 'no alerts', 'no extra model calls on cold replay', restored['sessionSync'])


if __name__ == '__main__':
    main(scenario)
