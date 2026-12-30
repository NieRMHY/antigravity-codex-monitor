"""Ten real DSH workers, an isolated SDK profile, synthetic chat roots and a loopback model."""
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid

from native_issue121 import main, routing
from scripts import conversation
import dispatch_workspace as ws
import dsh_automation as auto
import run_models


def scenario(repo, dsh):
    cwd = repo/'module'
    cwd.mkdir()
    (cwd/'base').write_text('fixture')
    ws.git(repo,'init','-q')
    ws.git(repo,'add','.')
    ws.git(repo,'-c','user.name=Fixture','-c','user.email=test@example.invalid','commit','-qm','base')
    owners = ('alpha','bravo','charlie')
    brain = run_models.brain_roots()[0]
    brain.mkdir(parents=True)
    assert brain.is_relative_to(repo.parent)
    with sqlite3.connect(brain.parent/'conversation_summaries.db') as chat:
        chat.execute('CREATE TABLE conversation_summaries(conversation_id,status,project_id,workspace_uris)')
        for owner in owners:
            (brain/owner).mkdir()
            root = repo.parent/owner
            root.mkdir()
            chat.execute('INSERT INTO conversation_summaries VALUES(?,?,?,?)',
                         (owner,'CASCADE_RUN_STATUS_IDLE',str(uuid.uuid4()),json.dumps([root.as_uri()])))
    chat.close()
    routing.save_global_defaults(default_executor='dsh')
    for owner in owners:
        routing.choose(owner,'dsh')
        routing.save_workspace_mode(owner,'auto' if owner=='charlie' else 'in-place')
    started = set()
    release = threading.Event()
    lock = threading.Lock()
    def respond(peer, request):
        matches = re.findall(r'probe-[0-9]+',json.dumps(request['messages']))
        if not matches or not request.get('tools'):
            return 'done'
        token = matches[-1]
        with lock:
            if token in started:
                return 'done'
            started.add(token)
        if int(token[6:]) <= 10:
            assert release.wait(120)
            return dict(tool_use=dict(id='call_'+token,name='write',
                        input=dict(file_path=token+'.txt',content=token)))
        return 'done'
    dsh.on_stream = respond
    def submit(i,mode='write'):
        owner = owners[min(i//5,2)]
        did = 'job-'+str(i)
        args = dict(dispatch_id=did,prompt='Check probe-'+str(i),cwd=str(cwd),mode=mode)
        event = dict(conversationId=owner,toolCall=dict(name='call_mcp_tool',
             args=dict(ServerName='antigravity-codex-monitor_monitor',ToolName='open_codex_monitor',
                       Arguments=json.dumps(args))))
        bound = conversation.bind(event)['overwrite']['Arguments']
        assert isinstance(bound,dict) and bound['conversation_id']==owner
        receipt = routing.prepare(owner,did,bound['prompt'],bound['cwd'],mode=bound['mode'],dsh_agent='standard')
        assert receipt['status']=='running', receipt.get('status')
        if mode=='read-only':
            with routing.connection() as db:
                assert not db.execute("""SELECT 1 FROM resource_leases WHERE dispatch_id=?
                         AND kind='workspace' AND access_mode<>'shared'""",(did,)).fetchone()
            return
        return receipt['workspace']
    def wait(check, seconds=100):
        end = time.monotonic()+seconds
        while time.monotonic()<end:
            with routing.connection() as db:
                rows={r['id']:r for r in db.execute('SELECT * FROM jobs')}
                for row in rows.values():
                    assert row['status'] in ('running','completed'),(row['id'],str(routing.job_trace(db,row).get('events'))[-600:])
                if check(rows):
                    return rows
            time.sleep(.15)
        raise TimeoutError((started,[(k,v['status']) for k,v in rows.items()]))
    try:
        for i in range(10):
            details = submit(i)
            assert details['actual']=='in-place' and len(details['shared_with'])==i
        tree = submit(10)
        assert tree['actual']=='worktree' and tree['committed_only']
        wait(lambda rows:len(started)==11)
        with routing.connection() as db:
            for i in range(10):
                active = routing.workspace_details(db,'job-'+str(i))['active']
                assert len([r for r in active if r['shared']])==9
        release.set()
        rows=wait(lambda rows:all(r['status']=='completed' for r in rows.values()))
        for i in range(11):
            folder = cwd if i<10 else Path(tree['directory'])
            token='probe-'+str(i)
            assert (folder/(token+'.txt')).read_text().strip()==token, token
        with auto.ledger() as db:
            assert db.execute('SELECT count(DISTINCT generation) FROM sessions').fetchone()[0]==1
            assert db.execute('SELECT count(*) FROM sessions').fetchone()[0]==11
            assert db.execute('SELECT count(*) FROM dispatch_requests').fetchone()[0]==11
        print('PASS 10 writes in two chats, 1 Auto snapshot, 11 requests on one SDK',flush=True)
        submit(11,'read-only')
        wait(lambda rows:rows['job-11']['status']=='completed')
        sid = rows['job-0']['native_session_id']
        assert sid
        for how, owner in [('keep','alpha'),('switch','bravo')]:
            if how=='keep':
                receipt=routing.continue_dispatch('bravo','job-0',how,'Continue the task',ownership=how)
            else:
                receipt=routing.prepare('bravo',how,'Resume the task','',resume=sid,ownership=how)
            assert receipt['recipient']==owner, receipt['recipient']
            row = wait(lambda jobs:jobs[how]['status']=='completed')[how]
            assert row['native_session_id']==sid and row['conversation']==owner
            assert Path(json.loads(row['trace'])['workdir'])==cwd
            with auto.ledger() as db:
                assert routing.session_routes.binding(db,sid)[0]==owner
        print('PASS read-only and cross-project keep/switch use the original DSH session and subfolder')
    finally:
        release.set()
        with auto.ledger(True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES('rollback','1')")


if __name__=='__main__':
    main(scenario)
