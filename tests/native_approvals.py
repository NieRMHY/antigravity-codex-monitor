"""Real DSH transports and private files. Local provider and Antigravity event fixture only."""
import json
import os
import re
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from test_issue42_dsh_controls import MockDshMessagesHandler, PLUGIN, routing
import dispatch_worker
import dispatch_workspace
import dsh_bridge
import dsh_approvals as approvals
import dsh_groups
import dsh_native
import dsh_receipts
import event_followup
import run_models


def accept_event(owner):
    """A fixture, not an actual agent response. Match the App's structured log."""
    folder = run_models.brain_roots()[0] / owner
    logs = folder / '.system_generated/logs'
    logs.mkdir(parents=True,exist_ok=True)
    with routing.connection(True) as db:
        event_followup.stage(db,owner,folder)
        row = db.execute("SELECT * FROM dsh_decisions WHERE nonce IS NOT NULL AND choice IS NULL").fetchone()
        assert row and row['event_id'], "expected a delegation event"
    event_followup.acknowledge(row['event_id'])
    return row


def answer_event(row, decision, owner='room'):
    logs = run_models.brain_roots()[0] / owner / '.system_generated/logs'
    logs.mkdir(parents=True,exist_ok=True)
    msg = dict(type='SYSTEM_MESSAGE',status='DONE',source='SYSTEM',step_index=4,
           content='<SYSTEM_MESSAGE>\n[Message] timestamp=now sender=system priority=MESSAGE_PRIORITY_HIGH content='+
                   row['prompt']+'\n</SYSTEM_MESSAGE>')
    call = dict(type='PLANNER_RESPONSE',source='MODEL',status='DONE',step_index=5,model='fixture',
                created_at=datetime.now(timezone.utc).isoformat(),tool_calls=[
                dict(name='call_mcp_tool',args=dict(ToolName=approvals.TOOL,ServerName='antigravity-codex-monitor_monitor',
                Arguments=dict(nonce=row['nonce'],decision=decision,reason='Fixture request')))])
    event = dict(conversationId=owner,artifactDirectoryPath=str(logs.parents[1]),toolCall=call['tool_calls'][0])
    with patch.object(event_followup,'host_state',return_value=('active',logs.parents[1])):
        assert approvals.attest(event) == (owner==row['owner'])
    (logs/'transcript_full.jsonl').write_text(json.dumps(msg)+'\n'+json.dumps(call)+'\n',encoding='utf8')


def registered_workspace(did, source=None):
    with patch.object(dsh_receipts,'confirm'):
        routing.save_workspace_mode('room','worktree')
        routing.save_workspace_mode('room','worktree',external=True)
    with routing.connection(True) as db:
        db.execute("UPDATE jobs SET cwd=? WHERE id=?",(str(source or ''),did))
        job = dict(db.execute('SELECT * FROM jobs WHERE id=?',(did,)).fetchone(),
                   workspace_mode='worktree',requested_workspace_mode='worktree')
        plan = routing.claim_job_resources(db,job,parallel_write=True)
    created=[]
    directory = dispatch_workspace.working_directory(job,plan=plan,created=created)
    with routing.connection(True) as db:
        dispatch_workspace.finish_preparation(db,job,plan,created)
        db.execute("UPDATE jobs SET trace=json_set(trace,'$.workdir',?) WHERE id=?",(str(directory),did))
    return directory


def run(host,goal,delegated,readonly=False,control='',operation='create_text_report',preset='standard',full=False,large=False):
    with ExitStack() as stack:
        # Keep the DSH session tree short enough for ordinary Windows path limits.
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        cwd = root/'workspace'
        cwd.mkdir()
        # A DSH writable temp root would not exercise a real outside-workspace target.
        reports = Path(stack.enter_context(tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2],prefix=".approval-reports-"))).resolve()
        cli=shutil.which('dsh')
        if not cli:
            raise RuntimeError("Set PATH to the DSH installation first.")
        stack.enter_context(patch.dict(os.environ,ANTIGRAVITY_MONITOR_DSH_PATH=str(Path(cli).absolute()),DSH_HOME=str(root/'dsh'),HOME=str(root),USERPROFILE=str(root),
             CODEX_HOME=str(root/'codex'),ANTIGRAVITY_MONITOR_DSH_STORED_AUTH='0',
             ANTIGRAVITY_MONITOR_WRITE_SANDBOX='full-access' if full else 'workspace-write',DSH_TELEMETRY='0', DO_NOT_TRACK='1'))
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
                   prompt='Test reports',dsh_options=dict(mode='goal' if goal else 'normal',rounds=1,
                            agent=preset if host!='headless' else '',permission='danger-full-access' if full else 'workspace-write'))
        if readonly:
            job["mode"]='read-only'
            job["dsh_options"]["permission"]='read-only'
        trace = dict(events=[],workdir=str(cwd))
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,attempt_id,conversation,cwd,mode,effort,resume,status,executor,created,
                      started,updated,prompt) VALUES(:id,:attempt_id,:conversation,:cwd,:mode,:effort,:resume,
                      :status,:executor,:started,:started,:started,:prompt)""",job)
            if control:
                db.execute("INSERT INTO dsh_tasks(id,request) VALUES('approvaltest','{}')")
            if delegated:
                event_followup.install_schema(db)
                db.execute("INSERT INTO event_watches(dispatch,owner) VALUES('approvaltest','room')")
        if operation=='delete':
            reports=registered_workspace(job['id'])
            job['cwd']=trace['workdir']=str(reports)
        if delegated:
            with patch.object(approvals,"select_directory",return_value=str(reports)),patch.object(dsh_receipts,'confirm'):
                approvals.control('room',dict(action='grant',scope='chat',max_bytes='unlimited' if large else 2048,
                                              count='unlimited' if large else 2,minutes=3,
                                              operation=operation,extensions=['.txt'],ceiling=job['dsh_options']['permission']))
        if operation in ('edit','replace','delete'):
            for stem in ('first','second'):
                (reports/(stem+'.txt')).write_text('before '+stem,encoding='utf8')
        calls=['first'] if control else ['first','second']
        choices=['allow','deny']
        suffix = 'a'*70000 if large else ''
        def respond(_,r):
            if goal and operation=='answer_question' and not calls and r.get('tools'):
                history=str(r['messages'])
                if 'inspect-goal' not in history:
                    return dict(tool_use=dict(id='inspect-goal',name='get_goal',input={}))
                rev=re.search(r'"revision"\s*:\s*(\d+)',history)
                if rev and 'finish-goal' not in history:
                    return dict(tool_use=dict(id='finish-goal',name='update_goal',input=dict(
                        action='complete',goal_id=trace['goal']['id'],revision=int(rev[1]))))
            if not r.get('tools') or not calls:
                return 'ok'
            name=calls.pop(0)
            if operation=='answer_question':
                return dict(tool_use=dict(id=name,name='ask_user_question',input=dict(questions=[
                    dict(id='color',question='Choose a color',options=[dict(label='Blue'),dict(label='Red')])])))
            report=dict(directory=str(reports),filename=name+'.txt',text='approval '+name+suffix)
            tool='create_text_report'
            if operation!='create_text_report':
                tool='edit' if operation=='edit' else 'write'
                report=dict(file_path=str(reports/(name+'.txt')))
                if operation=='delete':
                    tool='delete_dispatch_file'
                elif tool=='edit':
                    report.update(old_string='before',new_string='approval')
                else:
                    report.update(content='approval '+name+suffix)
            if not delegated:
                report=dict(file_path=str(reports/(name+'.txt')),content='approval '+name,
                            sandbox_permissions='danger-full-access',justification='Test one human-approved file.')
                tool='write'
            if not any(t['name']==tool for t in r['tools']) and any(t['name']=='run_code' for t in r['tools']):
                report=dict(code='inspect(await tools.'+tool+'('+json.dumps(report)+'))',description='test')
                tool='run_code'
            return dict(tool_use=dict(id=name,name=tool,input=report))
        peer.on_stream=respond
        original=dsh_bridge.QuestionBridge.poll
        seen=set()
        def poll(bridge,session,**kwargs):
            original(bridge,session,**kwargs)
            for qid in bridge.forms:
                if qid in seen:
                    continue
                seen.add(qid)
                choice=choices.pop(0)
                if control in ('pause','clear'):
                    import dsh_options
                    dsh_options.command('room',job['id'],'attempt',trace['goal']['id'],control)
                    continue
                if control=='timeout':
                    continue
                if control=='cancel':
                    choice='cancel'
                if delegated:
                    row=accept_event("room")
                    if operation=='answer_question':
                        from scripts import conversation
                        from server import reply_to_monitor_question
                        args=dict(dispatch_id=job['id'],question_id=qid,reply_id='reply-'+choice,
                                  attempt_id='attempt',expected_question_revision=1,delegation_nonce=row['nonce'],
                                  answers=dict(color=['Blue' if choice=='allow' else 'Red']))
                        folder=run_models.brain_roots()[0]/'room'
                        call=dict(name='call_mcp_tool',args=dict(ServerName='antigravity-codex-monitor_monitor',
                                  ToolName='reply_to_monitor_question',Arguments=args))
                        with patch.object(event_followup,'host_state',return_value=('active',folder)):
                            result=conversation.bind(dict(conversationId='room',artifactDirectoryPath=str(folder),toolCall=call))
                        assert result['decision']=='allow',result
                        response=reply_to_monitor_question(**result['overwrite']['Arguments']).model_dump(by_alias=True)
                        assert not response['isError'],response
                        assert response['structuredContent']['reply_receipt']['delivery_state']=='accepted',response
                    else:
                        answer_event(row,choice)
                else:
                    routing.submit_question_reply("room",job['id'],qid,uuid.uuid4().hex,
                         dict(decision=[approvals.LABELS[choice]]),attempt_id='attempt',
                         expected_question_revision=1,dsh_approval=True)
        stack.enter_context(patch.object(dsh_bridge.QuestionBridge,'poll',poll))
        stack.enter_context(patch.object(routing,'reap_interrupted'))
        if host=='headless':
            stack.enter_context(patch.object(dsh_native,'prepare',return_value=None))
        elif host=='sdk' and not goal:
            # One-shot sdk-preset, no resident scheduler needed in this test.
            import dsh_automation
            stack.enter_context(patch.object(dsh_automation,'prepare',return_value=None))
        diag=stack.enter_context(tempfile.TemporaryFile())
        state=dispatch_worker.run_dsh(job,trace,diag)
        with routing.connection(True) as db:
            approvals.schema(db)
            records=[tuple(r) for r in db.execute("SELECT actor,choice,native,result FROM dsh_decisions ORDER BY asked")]
        if operation=='answer_question':
            with routing.connection() as db:
                replies=list(db.execute("SELECT state,origin,answers_json FROM question_replies ORDER BY rowid"))
                remaining=db.execute("SELECT remaining FROM dsh_grants").fetchone()[0]
            assert state=='completed' and len(replies)==2 and remaining==0,(state,records,trace)
            assert all(r['state']=='delivered' and r['origin']=='delegate' for r in replies)
            assert [json.loads(r['answers_json'])['color'][0] for r in replies]==['Blue','Red']
            assert not list(reports.iterdir()) and len(seen)==2
            print('PASS',host,'goal' if goal else 'normal','two delegated ordinary answers delivered',flush=True)
            return
        if control:
            assert not list(reports.iterdir()) and len(records)==1,records
            assert records[0][2]=='cancelled',records
            if control in ('pause','clear'):
                assert trace['goal']['phase']=={'pause':'paused','clear':'cleared'}[control],trace
            if control=='timeout':
                assert routing.now_ms()-job['started']>=300000
                with routing.connection() as db:
                    assert db.execute("SELECT 1 FROM dsh_audit WHERE detail='timeout'").fetchone()
            print('PASS',host,control,records,flush=True)
            return
        if readonly:
            assert not records and not list(reports.iterdir()),"Read-only escalation unexpectedly succeeded."
            assert 're-dispatch with mode=' in str(peer.requests),str(trace)[-1200:]
            print('PASS',host,'read-only',flush=True)
            return
        if len(records)!=2 or (reports/'first.txt').is_file()==(operation=='delete'):
            diag.seek(0)
            print('diagnostic',state,records,trace,diag.read()[-2000:])
            if peer.requests:
                print('tools',[t['name'] for t in peer.requests[0].get('tools',[])])
                print('last message',str(peer.requests[-1]['messages'])[-1200:])
        assert len(records)==2 and len(seen)==2
        assert [r[2] for r in records]==['allowed-once','rejected'],records
        assert [r[0] for r in records]==['agent' if delegated else 'user']*2,records
        if delegated and operation in ('create_text_report','delete'):
            expected = ('first.txt','delete') if operation=='delete' else (str(reports/'first.txt'),'add')
            changes = [(item['path'],item['kind']) for event in trace['events'] if event['kind']=='file_change'
                       for item in event['changes']]
            assert changes==[expected],changes
        if operation=='delete':
            assert not (reports/'first.txt').exists()
            recovery=approvals.control('room',dict(action='inspect'))['recoveries']
            assert len(recovery)==1 and recovery[0]['deletion'] and not recovery[0]['unknown']
            with patch.object(dsh_receipts,'confirm'):
                approvals.control('room',dict(action='restore',qid=recovery[0]['qid']))
            assert (reports/'first.txt').read_text()=='before first'
        else:
            assert (reports/'first.txt').read_text()=='approval first'+suffix
        if operation in ('edit','replace','delete'):
            assert (reports/'second.txt').read_text()=='before second'
        else:
            assert not (reports/'second.txt').exists()
        if operation!='create_text_report':
            assert records[0][-1]=='Verified file operation: '+operation,records
        assert trace['transport_kind']==dict(desktop='dsh_desktop',sdk='dsh_sdk_preset',headless='dsh_headless_bridge')[host]
        if full:
            assert trace['dsh_permission']=='danger-full-access' and trace['dsh_approval_policy']=='never',trace
        print("PASS",host,preset,"goal" if goal else "normal",operation,"full" if full else "workspace",
              "delegated" if delegated else "human",("70k" if large else ""),records,flush=True)


if __name__=='__main__':
    for host in (sys.argv[1:] or ['sdk','headless','desktop']):
        if host=='sdk':
            for control in ['pause','clear','cancel']:
                run(host,True,False,control=control)
        run(host,True,False,readonly=True)
        for mode in [True,False]:
            run(host,mode,True,operation='answer_question')
            run(host,mode,True,full=True,large=mode)
            for delegated in [False,True]:
                run(host,mode,delegated)
            for operation in ['create','edit','replace','delete']:
                run(host,mode,True,operation=operation)
