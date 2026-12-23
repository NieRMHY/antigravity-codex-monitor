"""Optional native DSH integration. Uses a private DSH_HOME and loopback fake model."""
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch

from test_issue42_dsh_controls import MockDshMessagesHandler, ThreadingHTTPServer
import dispatch_worker
import followup_hook
import routing


def run(minutes=0, turn=False, accelerate=False, preset=''):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory, \
            ThreadingHTTPServer(("127.0.0.1",0),MockDshMessagesHandler) as peer:
        root = Path(directory).resolve()
        peer.requests = []
        def answer(server,request):
            names = [t.get("name") for t in request.get("tools",[])]
            print("MODEL", names,flush=True)
            if not turn:
                assert sorted(names) == ['monitor_status', 'notify_commander']
            n = len(server.requests)+(1 if turn else 0)
            if n==1:
                return dict(tool_use=dict(id='check',name='monitor_status',input={}))
            if n==2:
                if turn and preset == 'ptc':
                    assert 'run_code' in names and 'notify_commander' not in names
                    return dict(tool_use=dict(id='notify',name='run_code',input={
                        'code':'inspect(await tools.notify_commander({message:"offline fixture failed"}))',
                        'description':'Verify scoped notification binding'}))
                return dict(tool_use=dict(id='notify',name='notify_commander',input={'message':'offline fixture failed'}))
            return 'OK'
        peer.on_stream=answer
        threading.Thread(target=peer.serve_forever,daemon=True).start()
        try:
            with patch.dict(os.environ,HOME=str(root),USERPROFILE=str(root),DSH_HOME=str(root/'sdk'),
                    CODEX_HOME=str(root/'codex'), MONITOR_WATCH_PARENT=str(os.getpid()),
                    DEEPSEEK_BASE_URL=f'http://127.0.0.1:{peer.server_port}',DEEPSEEK_API_KEY=secrets.token_hex(16),
                    ANTIGRAVITY_MONITOR_DSH_STORED_AUTH='0',NO_PROXY='127.0.0.1,localhost'):
                env=dict(os.environ)
                cmd=[*dispatch_worker.dsh_command(root,env),'sdk-preset','--patch',
                     str(routing.ROOT/('dsh-native.yml' if turn else 'dsh-watch.yml'))]
                if accelerate:
                    # Exercise the installed schedule API quickly, in a disposable plugin copy only.
                    shutil.copytree(routing.ROOT/'scripts',root/'scripts')
                    shutil.copyfile(cmd[-1],root/'dsh-watch.yml')
                    cmd[-1]=str(root/'dsh-watch.yml')
                    f=root/'scripts/dsh-alerts.mjs'
                    js=f.read_text(encoding='utf-8').replace('now + minutes * 60000','now + 4000')
                    js=js.replace('const result = await next();',"""const result = await next();
        console.error('step',step.messages.map(m=>m.source?.kind),result.kind,result.messages?.map(m=>m.source?.kind));""")
                    js=js.replace('} catch {\n        if (run)',""" } catch (e) {
        console.error('failure',e);
        if (run)""").replace('const ok = !run.invalid',"""console.error('end',event.data.reason?.kind);
      const ok = !run.invalid""")
                    f.write_text(js,encoding='utf-8')
                req=dict(action='monitor_watch',agent=preset,watchId='a'*32,cwd=str(root),request='monitor-test',
                         sandbox='read-only',permission='read-only',model=None,effort='low',noSubagents=True)
                if turn:
                    req.update(action='run',notifyTurn=True,prompt='Report the observed problem.',attempt='a')
                expires=int(time.time()*1000)+1200000
                def lease(action='create',version=1):
                    followup_hook.save(root/'lease.json',dict(watch=req['watchId'],revision=version,action=action,
                        expires=expires,until=int(time.time()*1000)+30000,minutes=5,
                        targets=[dict(id='target',status='failed',updated=1)]))
                lease()
                with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env,cwd=root,
                                      creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)) as proc:
                    rows=queue.Queue()
                    def read():
                        for line in proc.stdout:
                            rows.put(json.loads(line))
                        rows.put(None)
                    threading.Thread(target=read,daemon=True).start()
                    proc.stdin.write(json.dumps(req).encode())
                    proc.stdin.close()
                    deadline=time.monotonic()+minutes*60+40
                    seen=[]
                    actions=[('pause','paused'),('resume','active'),('update','active'),('stop','stopped')]
                    action,version='create',1
                    try:
                        while time.monotonic()<deadline:
                            try:
                                row=rows.get(timeout=5)
                            except queue.Empty:
                                lease(action,version)
                                continue
                            if row is None:
                                break
                            kind=row['type']
                            seen.append(kind)
                            if kind=='tool_result': print(row.get('result','')[:320],flush=True)
                            print(kind,row.get('state',''),row.get('message','') if kind=='error' else '',flush=True)
                            if kind=='error':
                                raise RuntimeError(str(row.get('message',''))[:500])
                            if turn:
                                continue
                            if kind=='watch_ack':
                                assert row['state']==('active' if version==1 else actions[version-2][1])
                                if version==5:
                                    break
                                if minutes and version==1:
                                    continue
                            elif kind=='watch_end':
                                assert row['ok'] and 'watch_alert' in seen
                            else:
                                lease(action,version)
                                continue
                            action=actions[version-1][0]
                            version+=1
                            lease(action,version)
                        if turn:
                            assert seen.count('monitor_alert') == 1 and 'final' in seen
                        else:
                            assert seen.count('watch_ack')==5 and (not minutes or 'watch_end' in seen)
                            if minutes:
                                assert seen.count('watch_alert') == 1
                        assert proc.wait(timeout=8)==0
                    finally:
                        if proc.poll() is None:
                            proc.kill()
        finally:
            peer.shutdown()


if __name__=='__main__':
    import sys
    run(minutes=5 if 'live' in sys.argv else 1 if 'quick' in sys.argv else 0,turn='turn' in sys.argv,
        accelerate='quick' in sys.argv,preset=next((p for p in ['standard','ptc'] if p in sys.argv), ''))
