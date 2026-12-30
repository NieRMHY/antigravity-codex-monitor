"""Child isolation, rejection, recovery, host projection and panel regressions."""
import json
from http.client import HTTPConnection
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_audit_panel import PAGE, chromium, exercise_panel

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
sys.path.insert(0, str(PLUGIN))
import codex_children
import dispatch_children as children
import dashboard_server
import dsh_bridge
import dsh_receipts
import routing


class ChildRecords(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ,CODEX_HOME=str(self.root), DSH_HOME=str(self.root/"dsh"))
        env.start()
        self.addCleanup(env.stop)
        self.job = dict(id="first",attempt_id="one",conversation="chat")
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,executor,prompt,cwd,mode,effort,resume,status,
                created,started,updated,attempt_id,native_session_id) VALUES('first','chat','dsh','test',?,
                'read-only','low','','running',1,1,1,'one','root')""", (str(self.root),))
        self.branch = dict(sid="a",parent="root",created=5,name="same",state="running",activity=3,
            token="live-A",turn="2",mode="continuable",messages=[dict(mid="m",role="task",body="task-a",stamp=1)])
        self.args = dict(sid="a",attempt="one",token="live-A",request="r1",mode="steer",message="to A")

    def test_nested_spawn_waits_for_verified_parent_and_replays_snapshot(self):
        from types import SimpleNamespace
        from uuid import uuid4
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='codex'")
        requests = []
        def call(method, args):
            self.assertEqual(method, "thread/read")
            requests.append(args["threadId"])
            return len(requests)
        owner = SimpleNamespace(job=dict(self.job, cwd=str(self.root)), thread="root", turn="current",
                                end=None, call=call)
        tracker = codex_children.CodexChildren(owner)
        def spawn(parent, sid):
            return dict(id="spawn-"+sid, senderThreadId=parent, type="collabAgentToolCall",
                        tool="spawnAgent", status="completed", receiverThreadIds=[sid], prompt="task")
        def event(method, sid, **params):
            tracker.observe(dict(method=method, params=dict(threadId=sid, **params)))
        def snapshot(sid, parent, items):
            active = dict(id="t-"+sid, rootTurnId="current", status="inProgress", items=items)
            foreign = dict(active, id="old", rootTurnId="other", items=[spawn(sid,str(uuid4()))])
            thread = dict(id=sid, parentThreadId=parent, cwd=str(self.root), threadSource="subagent",
                          canAcceptDirectInput=True, turns=[active,foreign])
            tracker.observe(dict(id=len(requests), result=dict(thread=thread)))
        for source in ("live", "snapshot", "both", "wrong-parent"):
            with self.subTest(source=source):
                a, b = str(uuid4()), str(uuid4())
                start = len(requests)
                event("item/completed", "root", turnId="current", item=spawn("root",a))
                event("turn/started", a, turn=dict(id="t-"+a, rootTurnId="current", status="inProgress"))
                if source != "snapshot":
                    event("item/completed", a, turnId="t-"+a, item=spawn(a,b))
                self.assertEqual(requests[start:], [a])
                snapshot(a, "other" if source == "wrong-parent" else "root", [] if source == "live" else [spawn(a,b)])
                if source == "wrong-parent":
                    self.assertEqual(requests[start:], [a])
                    continue
                self.assertEqual(requests[start:], [a,b])
                snapshot(b, a, [])
                records = children.read("chat", "first", panel=True)["children"]
                child, = [r for r in records if r["sid"] == b]
                self.assertEqual(child["parent"], a)
                self.assertTrue(child["token"])

    def test_codex_child_starts_before_spawn_receipt(self):
        from types import SimpleNamespace
        from uuid import uuid4
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='codex'")
        requests = []
        def call(method, args):
            requests.append((method, args))
            return len(requests)
        turn = SimpleNamespace(job=dict(self.job, cwd=str(self.root)), thread="root", turn="current",
                               end=None, call=call)
        tracker = codex_children.CodexChildren(turn)
        def event(method, sid, **params):
            tracker.observe(dict(method=method, params=dict(threadId=sid, **params)))
        def spawn(sid):
            event("item/completed", "root", turnId="current", item=dict(
                id="create-"+sid, senderThreadId="root", type="collabAgentToolCall", tool="spawnAgent",
                status="completed", receiverThreadIds=[sid], prompt="child-task"))
            self.assertEqual(requests[-1], ("thread/read", dict(threadId=sid, includeTurns=True)))
        def snapshot(sid, parent="root", status="inProgress"):
            task = dict(id="task", type="userMessage", content=[dict(text="child-task")])
            other = dict(id="previous", rootTurnId="other", status="completed",
                         items=[dict(type="agentMessage", id="old", text="foreign")])
            active = dict(id="turn-"+sid, rootTurnId="current", status=status, startedAt=100, items=[task,
                dict(id="file", type="fileChange", status="completed", durationMs=10,
                     changes=[dict(path="notes.md", diff="private diff")])])
            thread = dict(id=sid, parentThreadId=parent, cwd=str(self.root), threadSource="subagent",
                          canAcceptDirectInput=True, turns=[other, active])
            tracker.observe(dict(id=len(requests), result=dict(thread=thread)))

        for early in (True, False):
            sid = str(uuid4())
            active = dict(id="turn-"+sid, rootTurnId="current", status="inProgress", startedAt=100)
            if early:
                event("turn/started", sid, turn=active)
            spawn(sid)
            self.assertNotIn(sid, [c["sid"] for c in children.read("chat", "first")["children"]])
            snapshot(sid)
            child = children.read("chat", "first", panel=True)["children"][-1]
            self.assertEqual((child["state"], child["task"]), ("running", "child-task"))
            self.assertTrue(child["token"])
            event("item/completed", sid, turnId=active["id"],
                  item=dict(id="task", type="userMessage", content=[dict(text="child-task")]))
            command = dict(type="commandExecution", id="cmd", command="npm test")
            event("item/started", sid, turnId=active["id"], item=command)
            running = children.read("chat", "first", sid=sid, attempt="one")["events"]
            self.assertEqual([m["state"] for m in running], ["running", "completed", "running"])
            event("item/completed", sid, turnId=active["id"],
                  item=dict(command, status="completed", durationMs=900, exitCode=1, aggregatedOutput="private output"))
            event("turn/completed", sid, turn=dict(active, status="completed", completedAt=102))
            event("turn/started", sid, turn=active)
            page = children.read("chat", "first", sid=sid, attempt="one", panel=True)
            self.assertEqual(page["children"][-1]["state"], "completed")
            self.assertNotIn("token", page["children"][-1])
            self.assertEqual([m["body"] for m in page["messages"]], ["child-task"])
            marker, file, tool = page["events"]
            self.assertEqual((marker["number"], marker["duration_ms"]), (1, 2000))
            self.assertLess(marker["seq"], page["messages"][0]["seq"])
            self.assertEqual((file["detail"], file["duration_ms"]), ("notes.md", 10))
            self.assertEqual((tool["seq"], tool["state"], tool["duration_ms"], tool["exit_code"]),
                             (running[-1]["seq"], "failed", 900, 1))
            self.assertNotIn("private", str(page))

        alien = str(uuid4())
        spawn(alien)
        snapshot(alien, parent="foreign")
        self.assertEqual(len(children.read("chat", "first")["children"]), 2)

    def test_exec_child_activity_from_verified_rollout(self):
        from uuid import uuid4
        sid = str(uuid4())
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='codex'")
        tracker = codex_children.ExecChildren(dict(self.job, cwd=str(self.root)))
        tracker.capture("root", dict(type="collab_tool_call", id="spawn", tool="spawn_agent",
                        sender_thread_id="root", status="completed", receiver_thread_ids=[sid]), "current")
        meta = dict(id=sid, parent_thread_id="root", cwd=str(self.root),
                    source=dict(subagent=dict(thread_spawn=dict(parent_thread_id="root"))))
        rows = [dict(type="session_meta", payload=meta)]
        def event(kind, turn="t", **values):
            rows.append(dict(type="event_msg", timestamp="2026-01-01T00:00:00Z",
                             payload=dict(type=kind, turn_id=turn, thread_id=sid, **values)))
        event("task_started", root_turn_id="current")
        cmd = dict(type="CommandExecution", id="a", command=["python","check.py"])
        event("item_started", item=cmd)
        event("item_completed", item=dict(cmd, exit_code=0, duration=dict(secs=1, nanos=20000000)))
        event("item_completed", item=dict(cmd,id="b",command=["pwsh.exe","-Command","npm test"], exit_code=1),
              started_at_ms=1000,completed_at_ms=1315)
        event("task_complete")
        rows[-1]["timestamp"]="2026-01-01T00:00:03Z"
        event("task_started", "next", root_turn_id="current", started_at_ms=5000)
        event("item_started", "next", item=dict(cmd, command=["run","--api-key","private"]))
        event("turn_aborted", "next", completed_at_ms=5400)
        event("task_started", "other", root_turn_id="foreign")
        event("item_completed", "other", item=dict(cmd, command=["foreign"]))
        path = self.root/"child.jsonl"
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
        with patch.object(codex_children.session_routes, "_files", return_value=[("", path)]):
            tracker.finish()
        page = children.read("chat", "first", sid=sid, attempt="one", panel=True)
        first, tool, retry, second, aborted = page["events"]
        self.assertEqual((first["duration_ms"],tool["duration_ms"],tool["detail"]), (3000,1020,"python check.py"))
        self.assertEqual((retry["duration_ms"],retry["detail"],retry["state"]), (315,"npm test","failed"))
        self.assertEqual((second["number"],second["state"],second["duration_ms"]), (2,"interrupted",400))
        self.assertEqual((aborted["state"],aborted["detail"]), ("interrupted","[redacted]"))
        self.assertNotIn("token",page["children"][0])
        self.assertNotIn("private",str(page))

    def test_long_turn_paging(self):
        marker = dict(role="turn", number=1, mid="turn/1", state="running", stamp=1)
        tools = [dict(role="tool", name="read", mid=f"tool/{i}", state="completed", stamp=i+2) for i in range(45)]
        children.record(self.job, "root", dict(self.branch, messages=[marker, *tools]))
        page = children.read("chat", "first", sid="a", attempt="one")
        first = page["events"][0]
        self.assertEqual(first["number"], 1)
        self.assertEqual(len(page["events"]), 41)
        older = children.read("chat", "first", sid="a", attempt="one", before=page["before"])
        self.assertEqual(older["events"][0], first)
        self.assertEqual(len(older["events"]), 6)
        children.record(self.job, "root", dict(self.branch, state="completed", token="",
                        messages=[dict(marker,state="completed",duration_ms=5000)]))
        head = children.read("chat", "first", sid="a", attempt="one")["events"][0]
        self.assertEqual((head["seq"], head["duration_ms"]), (first["seq"],5000))

    def test_watch_tool_result_older_than_newest_page(self):
        tool=dict(role="tool",name="bash",mid="old",state="running",stamp=1,detail='x'*511+'\ud83d')
        children.record(self.job,"root",dict(self.branch,messages=[tool]))
        read=lambda **opts:children.read("chat","first",sid="a",attempt="one",**opts)
        first=read()['events'][0]
        self.assertEqual(first['detail'][-1],'?')
        later=[dict(role='assistant',mid=str(i),body='text',stamp=i+2) for i in range(48)]
        children.record(self.job,"root",dict(self.branch,messages=later))
        latest=read()
        self.assertNotIn('events',latest)
        children.record(self.job,"root",dict(self.branch,messages=[dict(tool,state='completed',duration_ms=55)]))
        other=dict(self.branch,sid='b',messages=[dict(tool,mid='other')])
        children.record(self.job,"root",other)
        seq=children.read('chat','first',sid='b',attempt='one')['events'][0]['seq']
        page=read(watch=[first['seq'],seq])
        self.assertEqual(page['before'],latest['before'])
        self.assertEqual([(r['mid'],r['state']) for r in page['events']],[('old','completed')])
        with self.assertRaises(ValueError):
            read(watch=[True])

    def test_requested_receipt_outlives_latest_ten(self):
        children.record(self.job,'root',self.branch)
        with patch.object(dsh_receipts,'confirm'):
            for i in range(12):
                children.send('chat','first',**dict(self.args,request='r'+str(i)))
        children.ack(children.claim(self.job),'failed',reason='closed')
        page=children.read('chat','first',sid='a',attempt='one',receipt_id='r0')
        self.assertEqual([(r['id'],r['state']) for r in page['receipts'] if r['id']=='r0'],[('r0','failed')])

    def test_child_history_catches_up_after_tab_was_hidden(self):
        # Use real cursor pages, including repeated turn headers and non-contiguous row IDs.
        def page(before=None):
            return children.read("chat", "first", sid="a", attempt="one", before=before)
        marker = dict(role="turn", number=1, mid="turn/1", state="running", stamp=1)
        start = dict(role="tool", name="shell", mid="tool/0", state="running", stamp=2)
        children.record(self.job, "root", dict(self.branch, messages=[marker, start]))
        initial = page()
        children.record(self.job, "root", dict(self.branch, sid="b"))
        rows = [dict(start,state="completed",duration_ms=80)]
        for i in range(1, 96):
            rows.append(dict(role="assistant", mid=str(i), body="step", stamp=i+2) if i%10==0 else
                        dict(role="tool", name="read", mid=str(i), state="completed", stamp=i+2))
        children.record(self.job, "root", dict(self.branch, messages=[dict(marker,state="completed"),*rows],
                                              state="completed",token=""))
        latest = page()
        older = {}
        cursor = latest["before"]
        while cursor:
            older[cursor] = prior = page(cursor)
            cursor = prior.get("before")
        script = r"""
const assert=require('node:assert/strict'), fs=require('node:fs');
const {initial,latest,older}=JSON.parse(fs.readFileSync(0,'utf8'));
const contents=fs.readFileSync('children.ts','utf8')+'\nexport {mergeHistory,catchUpHistory};';
const outfile=process.argv[1];
require('esbuild').buildSync({stdin:{contents,loader:'ts',resolveDir:process.cwd()},
  bundle:true,format:'cjs',outfile});
const {mergeHistory,catchUpHistory}=require(outfile);
(async()=>{
  const cached=mergeHistory([],initial,false);
  const reads=[];
  const page=await catchUpHistory(cached,latest,async cursor=>{reads.push(cursor);return older[cursor]});
  const rows=mergeHistory(cached,page,false);
  assert.equal(reads.length,2);
  assert.deepEqual(rows.map(r=>r.mid),['turn/1','tool/0',...Array.from({length:95},(_,i)=>String(i+1))]);
  assert.equal(rows[0].state,'completed');
  assert.equal(rows[1].duration_ms,80);
  assert.equal(await catchUpHistory(rows,latest,()=>assert.fail('already up to date')),latest);
  assert.equal(await catchUpHistory(cached,latest,async()=>undefined),undefined);
  await assert.rejects(catchUpHistory(cached,latest,async()=>latest));
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        subprocess.run(["node","-e",script,str(self.root/"history.cjs")], cwd=PLUGIN.parent/"ui-src", timeout=15, check=True,
                       input=json.dumps(dict(initial=initial, latest=latest, older=older)), encoding="utf8")

    def test_history_retention_and_cleanup(self):
        add = lambda **kw:children.record(self.job,"root",dict(self.branch,**kw))
        self.assertFalse(add(parent="ghost"))
        self.assertTrue(add())
        self.assertTrue(add())
        self.assertFalse(add(created=8))
        self.assertTrue(add(sid="b",parent="a",messages=[dict(mid=str(i),role="assistant",body=str(i),stamp=i)
            for i in range(90)]+[dict(mid="redact",role="assistant",body="password=private",stamp=100)]))
        with self.assertRaises(ValueError):
            children.read("different","first")
        with self.assertRaises(ValueError):
            children.read("chat","first",sid="b",attempt="other")
        data = children.read("chat","first",sid="a",attempt="one")
        self.assertEqual(len(data["messages"]),1)
        self.assertNotIn("token",json.dumps(data))
        self.assertEqual(data["children"][1]["parent"],"a")
        cursor = None
        body = []
        while True:
            page = children.read("chat","first",sid="b",attempt="one",before=cursor)
            body = [i["body"] for i in page["messages"]] + body
            if not (cursor:=page.get("before")):
                break
        self.assertEqual(body,[str(i) for i in range(90)]+["[redacted]"])
        local = subprocess.check_output([sys.executable,str(PLUGIN/"dispatch_children.py"),"chat","first",
                                         "--attempt","one","--sid","a"],encoding="utf8")
        self.assertEqual(json.loads(local),data)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET attempt_id='two' WHERE id='first'")
        self.assertFalse(add())
        self.assertNotIn("token", children.read("chat","first",panel=True)["children"][0])
        with routing.connection(True) as db:
            db.execute("DELETE FROM jobs WHERE id='first'")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM child_messages").fetchone()[0],0)

    def test_target_scope_and_failed_receipt(self):
        children.record(self.job,"root",self.branch)
        submit = lambda **kw:children.send("chat","first",**{**self.args,**kw})
        with patch.object(dsh_receipts,"confirm",side_effect=ValueError("denied")):
            for kw in (dict(token="invalid"),dict(attempt="two"),dict(message="token=hidden"),{}):
                with self.assertRaises(ValueError):
                    submit(**kw)
        self.assertIsNone(children.claim(self.job))
        with patch.object(dsh_receipts,"confirm") as confirm:
            self.assertEqual(submit(),submit())
            self.assertEqual(confirm.call_count,1)
            with self.assertRaises(ValueError):
                submit(sid="b")
            with self.assertRaises(ValueError):
                submit(message="different")
        bridge = dsh_bridge.SteerBridge(self.root,self.job)
        (self.root/"branch-1.json").write_text(json.dumps(dict(self.branch,attempt="one",root="root")))
        trace = {"events":[]}
        bridge.poll("root",trace)
        key, = bridge.child_pending
        record = json.loads((self.root/f"child-in-{key}.json").read_text())
        path = self.root/f"child-out-{key}.json"
        path.write_text(json.dumps(dict(record,sid="b",state="accepted",native="ignored")))
        bridge.poll("root",trace)
        self.assertTrue(bridge.child_pending)
        path.write_text(json.dumps(dict(record,state="failed",reason="subagent/delivery-unavailable")))
        bridge.poll("root",trace)
        self.assertFalse(bridge.child_pending)
        self.assertFalse(trace["events"])
        self.assertEqual(submit()["state"],"failed")
        self.assertFalse(list(self.root.glob("steer-*.json")))

    def test_lost_ack_no_replay_and_no_continuation(self):
        children.record(self.job,"root",self.branch)
        with patch.object(dsh_receipts,"confirm"):
            children.send("chat","first",**self.args)
            children.send("chat","first",**dict(self.args,request="r2",mode="followup"))
        prompt=children.claim(self.job)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed' WHERE id='first'")
        children.ack(prompt,"accepted",native="late")
        data = children.read("chat","first",sid="a",attempt="one")
        self.assertEqual([r["state"] for r in data["receipts"]],["failed","unknown"])
        self.assertIsNone(children.claim(self.job))
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0],1)
            self.assertFalse(db.execute("SELECT * FROM dispatch_steers").fetchone())

    def test_dsh_sources_and_filters(self):
        script = r"""
import assert from 'node:assert/strict';
const {childMessages} = await import(process.argv[1]);
const msg = (id,kind,senderSessionId) => ({type:'user/message',time:1,data:{id,
  source:{kind,senderSessionId},content:[{type:'text',text:id},{type:'image',url:'ignore'}]}});
const rows = [msg('wrong','agent-message','sibling'),msg('ignore','subagent-settled','root'),
  msg('task','agent-message','root'),msg('task','agent-message','root'),msg('relay','agent-message','root'),
  msg('human','user'),msg('private','schedule'),
  {type:'assistant/message',time:3,data:{message:{id:'a',content:[{type:'thinking',text:'ignore'},{type:'text',text:'reply'}]}}}];
assert.deepEqual(childMessages(rows,'root').map(x=>[x.role,x.body]),
  [['task','task'],['agent','relay'],['user','human'],['assistant','reply']]);
assert.equal(childMessages([msg('old','user')],'root')[0].role,'task');
const start={type:'turn/start',time:100,seq:1};
const call=(callId,command)=>({type:'tool/call',time:120,data:{callId,name:'bash',arguments:JSON.stringify({command})}});
const result=(toolCallId,code)=>({type:'tool/result',time:175,data:{message:{toolCallId,
  content:[{type:'text',text:'private output\n[exit code: '+code+']'}]}}});
const first=[start,call('a','npm test')];
const unicode=call('emoji','x'.repeat(511)+'🚲tail');
unicode.data.name='y'.repeat(95)+'🚲tail';
const tool=childMessages([start,unicode],'root')[1];
assert.equal(tool.detail,'x'.repeat(511)+'🚲…');
assert.equal(tool.name,'y'.repeat(95)+'🚲');
const active=childMessages(first,'root');
assert.deepEqual(active.map(x=>x.state),['running','running']);
const events=childMessages([...first,result('a',1),call('b','npm test'),result('b',0),
  {type:'turn/end',time:300,data:{reason:{kind:'completed'}}},{...start,seq:8,time:310},
  call('a','run --password private'),{type:'turn/end',time:330,data:{reason:{kind:'aborted'}}}],'root');
assert.deepEqual(events.map(x=>x.state),['completed','failed','completed','interrupted','interrupted']);
assert.equal(events[0].duration_ms,200);
assert.equal(events[1].mid,active[1].mid);
assert.deepEqual([events[1].detail,events[1].exit_code,events[1].duration_ms],['npm test',1,55]);
assert.equal(events[3].number,2);
assert.equal(events[4].detail,'[redacted]');
assert.ok(!JSON.stringify(events).includes('private'));
"""
        subprocess.run(["node","--input-type=module","-e",script,(PLUGIN/"scripts/dsh-children.mjs").as_uri()],
                       timeout=15,check=True)

    def test_web_binding_and_stale_target(self):
        children.record(self.job,"root",self.branch)
        class Quiet(dashboard_server.DashboardHandler):
            def log_message(self,*args):
                pass
        with dashboard_server.ThreadingHTTPServer(("127.0.0.1",0),Quiet) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                def post(owner,action,token,data):
                    conn=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                    conn.request("POST","/api/dispatch/subagents",json.dumps(dict(conversation_id=owner,
                        dispatch_id="first",chat_token=token,action=action,data=data)),
                        {"Origin":f"http://127.0.0.1:{server.server_port}","Content-Type":"application/json",
                         "X-Monitor-Action":"subagents"})
                    response=conn.getresponse()
                    result=json.load(response)
                    conn.close()
                    return response.status,result
                token=routing.session_routes.web_token("chat")
                self.assertEqual(post("chat","read","bad",{})[0],400)
                self.assertEqual(post("other","read",token,{})[0],400)
                status,data=post("chat","read",token,{})
                self.assertEqual(status,200)
                self.assertEqual(data["children"][0]["token"],"live-A")
                def cancelled(_):
                    with routing.connection(True) as db:
                        db.execute("UPDATE jobs SET cancel_requested=1 WHERE id='first'")
                with patch.object(dsh_receipts,"confirm",side_effect=cancelled):
                    self.assertEqual(post("chat","send",token,self.args)[0],400)
                self.assertIsNone(children.claim(self.job))
            finally:
                server.shutdown()

    def test_cold_nested_old_task_and_foreign_or_inherited_events(self):
        script = r"""
import assert from 'node:assert/strict';
const {readChildren} = await import(process.argv[1]);
const anchor='monitor-'+'1'.repeat(32);
const catalog=id=>({type:'subagent/catalog',time:2,
  data:{childId:id,childCreatedAt:2,name:'same',mode:'continuable'}});
const user=(id,rpcId)=>({type:'user/message',time:3,data:{id,source:{kind:'user',rpcId},
    content:[{type:'text',text:id}]}});
const root={header:{id:'root',cwd:'/project'},events:[catalog('past'),user('first',anchor),catalog('a'),
  catalog('broken'),catalog('sibling'),catalog('other-project'),{type:'turn/end'},user('second','later'),catalog('later')]};
const ctx={get:()=>({observeSession:async id=>{
  if(id==='broken')throw Error('damaged');
  return {header:{id,parentSession:id==='nested'?'a':'root',origin:'subagent',createdAt:2,
      cwd:id==='other-project'?'/unsafe':'/project'},inheritedEventCount:2,
      events:[user('inherited'),catalog('inherited-child'),user('own-'+id),...(id==='a'?[catalog('nested')]:[]),
        {...user('future'),time:7}]};
}})};
const branches=await readChildren(ctx,root,anchor,5);
assert.deepEqual(branches.map(b=>b.sid),['a','nested','broken','sibling','other-project']);
assert.equal(branches[1].parent,'a');
assert.deepEqual(branches.map(b=>b.messages.map(m=>m.body)),[['own-a'],['own-nested'],[],['own-sibling'],[]]);
await assert.rejects(readChildren(ctx,root,'monitor-'+'2'.repeat(32),5));
"""
        subprocess.run(["node","--input-type=module","-e",script,(PLUGIN/"scripts/dsh-children.mjs").as_uri()],
                       timeout=15,check=True)


@unittest.skipUnless(chromium(),"requires Chromium")
class ChildUi(unittest.TestCase):
    def test_latest_tool_result_below_sticky_turn(self):
        prefix = PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;",r"""
  const name=data.params?.name;
  if(name==='monitor_subagents')return reply(data.id,{
    dispatch:'first',selected:data.params.arguments.data.sid,
    children:[{sid:'a',name:'Review',attempt:'one',mode:'continuable',state:'running',activity:baseline,
      task:'Verify changes',token:'token-a',delivery:['steer','followup']}],
    messages:[{mid:'task',role:'task',stamp:baseline,seq:2,body:'Verify changes'}],
    events:[{mid:'turn',role:'turn',number:1,seq:1,state:'completed',stamp:baseline,duration_ms:63700},
      {mid:'cmd',role:'tool',name:'shell',seq:3,state:'completed',stamp:baseline+38000,
       detail:'python -m pytest tests/test_project_messages.py -q',exit_code:0,duration_ms:25700}]});
""")
        page = prefix+r"""
async function run(){
  t.child_count=1;
  for(const lang of ['zh-CN','en'])for(const [width,height] of [[320,540],[360,540],[480,600],[481,601],[1080,540]]){
    state.language=lang;frame.style.width=width+'px';frame.style.height=height+'px';
    await new Promise(resolve=>{frame.onload=resolve;frame.src='panel.html?'+lang+width+'x'+height});
    await until(()=>q('[data-children]')&&doc().documentElement.lang===lang,'children tab');
    q('.branch-tabs button:last-child').click();
    await until(()=>q('.branch-tool code'),'tool detail');
    const history=q('.branch-history'),tool=q('.branch-tool'),head=q('.branch-turn').getBoundingClientRect();
    const box=tool.getBoundingClientRect(),bounds=history.getBoundingClientRect();
    check(tool.textContent.includes(lang==='en'?'Exit code 0':'退出码 0'),'exit code');
    check(box.top>=head.bottom-1&&box.bottom<=bounds.bottom+1,
      'tool clipped '+lang+width+'x'+height+' '+[head.bottom,box.top,box.bottom,bounds.bottom].join('/'));
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(PLUGIN/"ui/app.html",page),"passed")

    def test_child_tabs_target_and_drafts(self):
        prefix = PAGE.split("async function run(){",1)[0].replace("  const name=data.params?.name;",r"""
  const name=data.params?.name,a=data.params?.arguments;
  if(name==='monitor_subagents'){
    const b=a.data;
    if(a.action==='send'){
      if(delayed){
        writes.push(b);
        finish=ok=>{
          if(!ok)return reply(data.id,{error:'declined'});
          const receipt={id:b.request,sid:b.sid,attempt:b.attempt,mode:b.mode,state:'accepted'};
          receipts=[receipt];reply(data.id,{receipt});
        };
        return;
      }
      writes.push(b); receipts=[{id:b.request,sid:b.sid,attempt:b.attempt,mode:b.mode,state:queued?'pending':'accepted'}];
      return reply(data.id,{receipt:receipts[0]});
    }
    return reply(data.id,{dispatch:'first',selected:b.sid,children:branches,
      messages:b.sid?[{mid:b.before?'early':'latest',body:(b.before?'early ':'latest ')+b.sid+'\n'+('history\n').repeat(40),role:'task',stamp:1}]:[],
      before:b.before?null:5,receipts:receipts.filter(r=>r.sid===b.sid)});
  }
""")
        page = prefix+r"""
const writes=[];
let receipts=[],delayed=false,finish,queued=false;
const branches=['a','b'].map(sid=>({sid,name:'<img> same '+sid,attempt:'one',root:'root',parent:'root',
    mode:'continuable',token:'token-'+sid,state:'running',activity:1,delivery:['steer','followup'],task:'long '.repeat(60)}));
async function run(){
  t.child_count=2;
  frame.src='panel.html';await until(()=>q('[data-children]'),'panel');
  for(const lang of ['zh-CN','en'])for(const width of [320,360,480,481,780,781,1080]){
    state.language=lang;frame.style.width=width+'px';push();
    const btn='.branch-tabs button:last-child';
    await until(()=>q(btn)?.textContent===(lang==='en'?'Subagents':'子代理'),'translated tab');
    q(btn).click();
    await until(()=>q('.branch-compose textarea'),'child editor');
    q('[data-child="0"]').click();
    await until(()=>q('.branch-target')?.textContent.includes('same a'),'first target');
    const fill=(value)=>{const el=q('.branch-compose textarea');el.value=value;el.dispatchEvent(new Event('input'))};
    fill('draft-A');
    const split=q('.branch-split'), h=q('.branch-list').offsetHeight;
    split.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown'}));
    check(q('.branch-list').offsetHeight>=h,'resize');
    const history=q('.branch-history');
    history.scrollTop=90;
    history.dispatchEvent(new Event('scroll'));
    q('[data-child="0"]').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown'}));
    // Clearing the stream can dispatch a scroll before the new target replies.
    history.dispatchEvent(new Event('scroll'));
    await until(()=>q('.branch-history')?.textContent.includes('latest b'),'keyboard child');
    check(!q('.branch-list img')&&!q('.branch-compose textarea').value,'no markup or crossed draft');
    q('[data-older]').click();
    await until(()=>q('.branch-history')?.textContent.includes('early b'),'history page');
    fill('send-B');
    const select=q('.branch-compose select'), picker=q('.branch-compose .field-picker');
    check(select.hidden&&picker&&!picker.disabled,'rounded delivery picker');
    picker.scrollIntoView({block:'center',behavior:'instant'});
    picker.click();
    const follow=q('.branch-compose [role=option][data-value=followup]');
    check(follow?.offsetWidth&&follow.getBoundingClientRect().right<=width,'delivery choices '+width);
    follow.click();
    check(select.value==='followup'&&picker.getAttribute('aria-expanded')==='false','delivery mode');
    const send=q('.branch-compose .branch-send'), count=writes.length;
    send.scrollIntoView({block:'center',behavior:'instant'});
    const box=send.getBoundingClientRect();
    check(box.width>0&&box.left>=0&&box.right<=width+.5&&send.contains(doc().elementFromPoint(
        box.left+box.width/2,box.top+box.height/2)),'blocked at '+width);
    send.click();send.click();
    await until(()=>writes.length>count&&!q('.branch-compose textarea').value,'single send');
    check(writes.length===count+1&&writes[count].sid==='b'&&writes[count].token==='token-b'&&
      writes[count].mode==='followup'&&writes[count].message==='send-B','target mismatch');
    q('[data-child="0"]').click();
    await until(()=>q('.branch-compose textarea')?.value==='draft-A','draft restored');
    check(q('.branch-history').scrollTop===90,'restored independent scroll offset');
    delayed=true;
    const editor=()=>q('.branch-compose textarea');
    const choose=async (i,name)=>{
      q('[data-child="'+i+'"]').click();
      await until(()=>q('.branch-target').textContent.includes('same '+name)&&editor(),'switch '+name);
    };
    for(const accepted of [false,true]){
      finish=null;
      const sent=writes.length;
      q('.branch-compose .branch-send').click();
      await until(()=>finish&&editor().readOnly,'awaiting reply');
      await choose(1,'b');fill('separate draft');
      await choose(0,'a');
      check(editor().readOnly&&editor().value==='draft-A','pending editor');
      finish(accepted);
      await until(()=>!editor().readOnly,'receipt returned');
      check(editor().value===(accepted?'':'draft-A'),'stale editor after delayed response '+lang+' '+width);
      check(q('.branch-compose .branch-send').disabled===accepted&&writes.length===sent+1,'send availability');
      await choose(1,'b');
      check(editor().value==='separate draft','other draft overwritten');
      fill('');
      await choose(0,'a');
    }
    delayed=false;
    if(width===320){
      queued=true;fill('preserve me');
      q('.branch-compose .branch-send').click();
      await until(()=>receipts[0]?.state==='pending','enqueued');
      const original=receipts[0].id;
      await choose(1,'b');await choose(0,'a');
      check(editor().readOnly&&editor().value==='preserve me','lost pending draft');
      receipts[0].state='claimed';
      await choose(1,'b');await choose(0,'a');
      check(editor().readOnly&&editor().value==='preserve me','lost claimed draft');
      receipts[0].state='failed';
      await choose(1,'b');await choose(0,'a');
      check(!editor().readOnly&&editor().value==='preserve me','lost failed draft');
      q('.branch-compose .branch-send').click();
      await until(()=>receipts[0].state==='pending'&&receipts[0].id!==original,'new retry identity');
      receipts[0].state='accepted';
      await choose(1,'b');await choose(0,'a');
      check(editor().value==='','stale accepted draft');
      fill('check first');
      q('.branch-compose .branch-send').click();
      await until(()=>receipts[0].state==='pending','unknown enqueued');
      receipts[0].state='unknown';
      await choose(1,'b');await choose(0,'a');
      check(editor().value==='check first'&&q('.branch-compose .branch-send').disabled,'accidental resend');
      const token=branches[0].token;
      delete branches[0].token;
      await choose(1,'b');await choose(0,'a');
      check(editor().readOnly&&editor().value==='check first'&&!q('.branch-compose .branch-send'),'offline draft');
      branches[0].token=token;
      await choose(1,'b');await choose(0,'a');
      fill('');
      queued=false;
    }
    q('.branch-tabs button').click();
    check(q('.branch-pane').hidden,'parent restored');
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(PLUGIN/"ui/app.html",page),"passed")
