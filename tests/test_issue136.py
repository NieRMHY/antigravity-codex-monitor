"""#136: scoped batch reservation, worker handoff and visible live activity."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_monitor
import test_issue121_panel as panel
import batch_dispatch as batch
import dispatch_worker
import event_followup
import routing
import run_models


class Batch(unittest.TestCase):
    def setUp(self):
        panel.FocusedPanel.setUp(self)
        self.assertIs(self.routing, routing)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, GIT_CONFIG_COUNT="0"))
        self.launch = stack.enter_context(patch.object(batch,"launch"))
        stack.enter_context(patch.object(routing,"executable",return_value=sys.executable))
        routing.save_global_defaults(default_executor="dsh")

    def tasks(self, count):
        return [dict(dispatch_id=f"part-{i}", prompt=f"check {i}", cwd=str(self.host.path), mode="read-only")
                for i in range(count)]

    def send(self, tasks, bid="batch", owner="chat"):
        return batch.submit(owner,bid,tasks,"timer")

    def sql(self, stmt):
        with routing.connection() as db:
            return [tuple(row) for row in db.execute(stmt)]

    def test_replay_conflict_and_delete(self):
        tasks = self.tasks(38)
        with patch.object(self.server,"_compact_state",side_effect=AssertionError("unrelated dashboard")):
            reply = self.server.open_codex_monitor_batch("batch",tasks,"chat","timer")
        data = reply.structuredContent
        self.assertEqual(data.get("counts"),{"accepted":38},str(data)[:300])
        self.assertEqual(len(json.loads(reply.content[0].text)["items"]),38)
        self.assertEqual(len({i["attempt_id"] for i in data["items"]}),38)
        self.assertEqual(self.sql("SELECT DISTINCT started FROM jobs"),[(None,)])
        self.assertTrue(all(i["launch_state"]=="queued" for i in data["items"]))
        with patch.object(routing,"executable",side_effect=AssertionError("no probes on replay")):
            again=self.send([dict(reversed(list(t.items()))) for t in tasks])
        self.assertEqual(again["counts"],{"replayed":38})
        self.assertEqual(self.send(tasks[:1],"another")["counts"],{"replayed":1})
        self.assertEqual(self.send(tasks[:1],"another","other")["items"][0]["code"],"dispatch_id_conflict")
        with self.assertRaises(ValueError):
            self.send(tasks[::-1])
        with routing.connection(True) as db:
            db.execute("DELETE FROM jobs WHERE id='part-0'")
        self.assertEqual(self.send(tasks)["items"][0]["code"],"removed")
        self.assertEqual(self.sql("SELECT count(*) FROM jobs"),[(37,)])
        self.launch.assert_called_once()

    def test_invalid_envelopes_and_scope(self):
        item=self.tasks(1)[0]
        for tasks in ([],[item,item],self.tasks(51),[{}],[dict(item,prompt="测"*400000)],
                      [dict(item,conversation_id="other")],[dict(item,origin="panel")],[dict(item,proof="x")]):
            with self.assertRaises(ValueError):
                self.send(tasks)
        routing.save_global_defaults(default_executor="ask")
        with self.assertRaises(ValueError):
            self.send([item])
        self.launch.assert_not_called()
        self.assertFalse(self.sql("SELECT id FROM jobs"))

    def test_partial_and_rollback(self):
        tasks=self.tasks(5)
        tasks[1]["cwd"]=str(self.host.path/"missing")
        tasks[2]["resume_session_id"]="existing"
        tasks[3]["prompt"]=" "
        with patch.object(batch,"_result",side_effect=sqlite3.OperationalError("interrupted")):
            with self.assertRaises(sqlite3.OperationalError):
                self.send(tasks)
        self.launch.assert_not_called()
        self.assertFalse(self.sql("SELECT id FROM jobs"))
        data=self.send(tasks)
        self.assertEqual(data["counts"],{"accepted":2,"rejected":3})
        self.assertEqual(self.sql("SELECT id FROM jobs ORDER BY id"),[("part-0",),("part-4",)])
        self.assertEqual([x["index"] for x in data["items"]],list(range(5)))

    def test_overlap_and_concurrent_replay(self):
        tasks=self.tasks(10)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(self.send,[tasks,tasks]))
        self.assertEqual(sum(r["replayed"] for r in results),1)
        self.launch.assert_called_once()
        self.assertEqual(self.send(self.tasks(12),"more")["counts"],{"replayed":10,"accepted":2})

    def test_cancellation_claim_race_and_start_failure(self):
        self.send(self.tasks(5))
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET cancel_requested=1 WHERE id='part-0'")
        _,entries=batch._take(3)
        self.assertEqual(len(entries),3)
        self.assertEqual(self.sql("SELECT status FROM jobs WHERE id='part-0'"),[("aborted",)])
        with patch.object(batch,"_popen",side_effect=OSError("failure")):
            batch._spawn(entries[0])
        self.assertFalse(batch.ready(*entries[0]))
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET cancel_requested=1 WHERE id='part-2'")
            self.assertFalse(batch.claim(db,*entries[1]))
            db.execute("UPDATE dispatch_batch_items SET changed=0 WHERE did='part-3'")
        _,last=batch._take(1)
        self.assertEqual(len(last),1)
        with routing.connection(True) as db:
            self.assertFalse(batch.claim(db,*entries[2]))
            self.assertFalse(batch.claim(db,last[0][0],last[0][1],"stale"))
            self.assertTrue(batch.claim(db,*last[0]))
            self.assertFalse(batch.claim(db,*last[0]))
        self.assertEqual(self.sql("SELECT status FROM jobs ORDER BY id"),
                         [(s,) for s in ("aborted","failed","aborted","failed","running")])
        self.assertEqual(self.sql("SELECT DISTINCT dispatch_id FROM resource_leases"),[("part-4",)])

    def test_coordinator_recovery_and_profile_guard(self):
        self.launch.side_effect=OSError("launch interrupted")
        self.assertTrue(self.send(self.tasks(1))["recovery_pending"])
        self.launch.side_effect=None
        with patch.dict(os.environ,{"ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY":"1"}):
            batch.recover()
        self.launch.assert_called_once()
        batch.recover()
        self.assertEqual(self.launch.call_count,2)
        with patch.object(batch,"profile",return_value="different"):
            self.assertFalse(batch._take(8)[1])
        self.assertEqual(self.sql("SELECT status FROM jobs"),[("failed",)])

    def test_worker_groups_respect_owner_batch_and_standalone_limits(self):
        self.send(self.tasks(9))
        self.send(self.tasks(11)[9:], "next")
        self.send(self.tasks(12)[11:], owner="other")
        _,groups = batch._take(38, grouped=True)
        self.assertEqual([len(g) for g in groups], [8, 1, 2, 1])
        with patch.object(batch, "_popen", side_effect=OSError("unavailable")):
            batch._spawn(*groups[0])
        self.assertEqual(self.sql("SELECT count(*) FROM resource_leases"), [(4,)])
        self.send(self.tasks(16)[12:], "cli")
        self.assertFalse(batch._take(38, {"chat"}, grouped=True)[1])
        with patch.object(batch, "_popen", side_effect=OSError("unavailable")):
            for group in groups[1:]:
                batch._spawn(*group)
        self.assertEqual([len(g) for g in batch._take(3, grouped=True)[1]], [1,1,1])

    def test_shared_pid_thread_failure_reaps_only_its_own_ticket(self):
        self.send(self.tasks(2))
        _,groups = batch._take(8, grouped=True)
        first, second = groups[0]
        with patch.object(batch, "_popen") as spawn:
            spawn.return_value.pid = os.getpid()
            batch._spawn(first, second)
        def claim(did, attempt, ticket):
            self.assertTrue(batch.ready(did,attempt,ticket))
            with routing.connection(True) as db:
                self.assertTrue(batch.claim(db,did,attempt,ticket))
                db.execute("UPDATE jobs SET trace=?,updated=0 WHERE id=?",
                           (json.dumps(dict(worker=os.getpid(),batch_launch="worker")),did))
        def fail(*args):
            claim(*args)
            raise RuntimeError("worker stopped")
        claim(*second)
        with patch.object(dispatch_worker,"main",side_effect=fail), self.assertRaises(RuntimeError):
            dispatch_worker._batch_worker(first)
        routing.reap_interrupted()
        self.assertEqual(self.sql("SELECT id,status FROM jobs ORDER BY id"),
                         [("part-0","aborted"),("part-1","running")])
        self.assertEqual(self.sql("SELECT dispatch_id FROM resource_leases"), [("part-1",)])
        self.assertFalse(batch.ready(*first))
        self.assertFalse(batch.ready(*second))

    def test_worktree_confirmation_and_read_only_ceiling(self):
        subprocess.run(["git","init","-q"],cwd=self.host.path,check=True)
        tasks=[dict(t,workspace_mode="in-place",mode="write") for t in self.tasks(2)]
        tasks[1]["dsh_permission"]="read-only"
        result=self.send(tasks)
        self.assertEqual(result["counts"],{"requires_confirmation":1,"accepted":1})
        self.assertEqual(result["items"][1]["workspace"]["actual"],"read-only")
        self.assertEqual(self.sql("SELECT id FROM jobs"),[("part-1",)])

    def test_pending_stop_visible_and_blocks_update(self):
        import updates
        items=self.send(self.tasks(2))["items"]
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET updated=1")
        routing.reap_interrupted()
        with routing.connection() as db:
            self.assertTrue(updates.running_dispatches(db,self.host.path/"log"))
        state=self.server.get_codex_state(conversation_id="chat",history_page=0,
            include_conversation_tasks=True,preview_history=True).structuredContent
        self.assertEqual(len(state["sessions"]),2,str(state.get("error")))
        for row in state["sessions"]:
            self.assertEqual(row["turns"][-1]["launch_state"],"queued")
        self.dashboard.stop_dispatch("part-0",items[0]["attempt_id"],"chat")
        self.assertEqual(self.sql("SELECT status FROM jobs WHERE id='part-0'"),[("aborted",)])
        self.assertEqual([row[0] for row in batch._take(8)[1]],["part-1"])

    def test_next_receipt_survives_rejection_and_is_consumed_once(self):
        with routing.connection(True) as db:
            event_followup.install_schema(db)
            db.execute("CREATE TABLE monitor_next_receipt(owner TEXT PRIMARY KEY, policy TEXT)")
            db.execute("INSERT INTO monitor_next_receipt VALUES('chat','silent')")
        (routing.database().parent / ".monitor-listener.json").write_text(json.dumps(dict(dsh_alerts=2)))
        tasks=self.tasks(3)
        tasks[0]["mode"]="invalid"
        with patch.object(event_followup,"available",return_value=True),patch.object(event_followup,"wait_for_start"):
            result=batch.submit("chat","batch",tasks,"event")
        self.assertEqual(result["counts"],{"accepted":2,"rejected":1})
        self.assertEqual(self.sql("SELECT dispatch,policy FROM monitor_receipt_policy ORDER BY dispatch"),
                         [("part-1","silent")])
        self.assertEqual(result["items"][2].get("receipt_policy","normal"),"normal")
        self.assertFalse(self.sql("SELECT * FROM monitor_next_receipt"))
        self.assertEqual(self.sql("SELECT dispatch FROM event_watches ORDER BY dispatch"),[("part-1",),("part-2",)])

    def test_locked_artifact_and_untrusted_results(self):
        import terminal_events
        import followup_hook
        tasks=self.tasks(3)
        self.send(tasks)
        args=dict(batch_id="batch",tasks=tasks,conversation_id="chat",followup_mode="timer")
        folder=self.host.path/"chat"
        folder.mkdir()
        def observe(items, result):
            event=dict(hookEventName="PostToolUse",toolCall=dict(name="call_mcp_tool",
                args=dict(ServerName="service",ToolName=batch.NAME,Arguments=dict(args,tasks=items))),
                toolResult=result)
            terminal_events.observe_tool(event,"chat","service",folder)
        text=dict(content=[dict(type="text",text="untrusted")])
        observe(tasks,dict(isError=True))
        observe(tasks[:-1],text)
        self.assertEqual(list(folder.iterdir()),[])
        orig=followup_hook.save_receipt
        def locked(directory,did,*args,**kw):
            if did=="part-1":
                raise PermissionError("in use")
            return orig(directory,did,*args,**kw)
        with patch.object(followup_hook,"save_receipt",side_effect=locked):
            observe(tasks,dict(truncated=True))
        self.assertEqual({json.loads(p.read_bytes())["dispatch_id"] for p in folder.glob("*.json")},
                         {"part-0","part-2"})
        observe(tasks,text)
        self.assertEqual(len(list(folder.glob("*.json"))),3)

    def test_batch_in_place_and_cross_chat_policy(self):
        subprocess.run(["git","init","-q"],cwd=self.host.path,check=True)
        routing.save_global_defaults(workspace_mode="in-place")
        tasks=[dict(item,mode="write") for item in self.tasks(10)]
        result=self.send(tasks)
        self.assertEqual(result["counts"],{"accepted":10})
        self.assertEqual({i["workspace"]["shared_count"] for i in result["items"]},{9})
        routing.save_global_defaults(workspace_mode="auto")
        other=dict(tasks[0],dispatch_id="foreign",workspace_mode="in-place")
        response=self.send([other],"more","another")["items"][0]
        self.assertTrue(response.get("code") or response["workspace"]["actual"]=="worktree")

    def test_queued_paging_across_batches(self):
        items=self.tasks(123)
        pages=[]
        for index,(start,end) in enumerate(((0,50),(50,51),(51,101),(101,123))):
            result=self.send(items[start:end],f"b-{index}")
            self.assertEqual(result["counts"],{"accepted":end-start})
            if end in (51,101,123):
                keys=set()
                for page in range((end+49)//50):
                    data=self.server.get_codex_state(conversation_id="chat",history_page=page,deck_page=page,
                        session_id="part-0",include_conversation_tasks=True,preview_history=True).structuredContent
                    self.assertEqual(data["deck_total"],end)
                    self.assertEqual(data["selected_key"][2],"part-0")
                    keys.update(k[2] for k in data["deck_keys"])
                    self.assertLessEqual(self.server._payload_size(data),750000)
                self.assertEqual(keys,{item["dispatch_id"] for item in items[:end]})
                pages.append(end)
        self.assertEqual(pages,[51,101,123])

    def test_worker_stream_disconnect_and_early_cancellation(self):
        import dsh_native
        def disconnected(body,connected):
            connected(None)
            yield {"type":"accepted"}
            raise OSError("connection reset")
        with patch.object(dsh_native,"desktop_rows",side_effect=disconnected) as connect:
            with dsh_native.HostStream(b'{}',lambda:False) as stream:
                self.assertEqual(json.loads(stream.lines.get(timeout=1))["type"],"accepted")
                self.assertEqual(json.loads(stream.lines.get(timeout=1))["type"],"error")
                self.assertIsNone(stream.lines.get(timeout=1))
                self.assertEqual(stream.wait(),1)
            connect.assert_called_once()
            with dsh_native.HostStream(b'{}',lambda:True) as stream:
                self.assertEqual(json.loads(stream.lines.get(timeout=1))["type"],"error")
                self.assertIsNone(stream.lines.get(timeout=1))

    def test_disable_blocks_new_submissions_only(self):
        tasks=self.tasks(2)
        tasks[1]["prompt"]="/goal do things"
        self.assertEqual(self.send(tasks)["items"][1]["code"],"goal_requires_single")
        with patch.dict(os.environ,{"ANTIGRAVITY_MONITOR_DISABLE_BATCH":"1"}):
            self.assertTrue(self.send(tasks)["replayed"])
            with self.assertRaises(ValueError):
                self.send(self.tasks(3),"new")
            self.assertEqual(len(batch._take(8)[1]),1)

    def test_existing_version_22_profile_upgrades_in_place(self):
        with routing.connection(True) as db:
            for trigger in ("batch_complete","batch_remove"):
                db.execute("DROP TRIGGER "+trigger)
            db.execute("DROP TABLE dispatch_batch_items")
            db.execute("DROP TABLE dispatch_batches")
            db.execute("PRAGMA user_version=22")
        self.assertEqual(self.send(self.tasks(2))["counts"],{"accepted":2})
        self.assertEqual(self.sql("PRAGMA user_version"),[(routing.SCHEMA_VERSION,)])
        self.assertFalse(self.sql("PRAGMA foreign_key_check"))

    def test_batch_transcript(self):
        args=dict(ServerName="antigravity-codex-monitor_monitor",ToolName=batch.NAME,
                  Arguments=json.dumps(dict(tasks=self.tasks(2))))
        self.assertEqual(run_models._dispatch_ids(dict(name="call_mcp_tool",args=args)),("part-0","part-1"))
        args["ServerName"]="unrelated"
        self.assertEqual(run_models._dispatch_ids(dict(name="call_mcp_tool",args=args)),())


class Activity(unittest.TestCase):
    setUp = panel.FocusedPanel.setUp
    seed = panel.FocusedPanel.seed

    def test_pinned_card_delta_and_oversized_events(self):
        self.seed(38)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag',status='running',trace=json_set(trace,'$.final_message','')")
        def get(fp=""):
            return self.server.get_codex_state(conversation_id="ag",history_page=0,session_id="thread-0",
                dispatch_id="job-0",last_fingerprint=fp,include_conversation_tasks=True,preview_history=True).structuredContent
        initial=get()
        self.assertEqual(len(initial["sessions"]),38)
        def update(indices,label,size):
            with routing.connection(True) as db:
                for i in indices:
                    event=dict(kind="commentary",text=label+str(i)+"🙂"*size)
                    db.execute("INSERT OR REPLACE INTO job_events VALUES(?,?,?)",(f"job-{i}",2,json.dumps(event)))
                    db.execute("UPDATE jobs SET trace=json_set(trace,'$.activity_revision',?) WHERE id=?",(label,f"job-{i}"))
        update([17],"single",4)
        with patch.object(routing,"job_trace",wraps=routing.job_trace) as calls:
            fresh=get(initial["fingerprint"])
        self.assertEqual(fresh["selected_key"][2],"thread-0")
        self.assertLessEqual(calls.call_count,2)
        update(range(1,38),"latest",26000)
        data=get(fresh["fingerprint"])
        self.assertLessEqual(self.server._payload_size(data),750000)
        self.assertEqual(len(data["sessions"]),38)
        for row in data["sessions"]:
            i=row["session_id"].split("-")[-1]
            if i!="0":
                turn=row["turns"][-1]
                self.assertTrue(turn["activity_preview"]["text"].startswith("latest"+i+"🙂"))
        self.assertEqual(data["selected_key"][2],"thread-0")
        with patch.dict(os.environ,{"ANTIGRAVITY_MONITOR_FULL_LIVE_ROWS":"1"}):
            fallback=get()
        self.assertEqual({s["session_id"]:s["turns"][-1].get("activity_preview") for s in data["sessions"]},
                         {s["session_id"]:s["turns"][-1].get("activity_preview") for s in fallback["sessions"]})
