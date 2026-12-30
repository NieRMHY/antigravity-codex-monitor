"""Isolated worker-to-worker handoffs. No native model, account, or user profile."""
import concurrent.futures
from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

import test_continue_dispatch as continuation
import dispatch_notices as peer
import dsh_automation
from dsh_bridge import SteerBridge
import routing


class PeerTests(unittest.TestCase):
    setUp = continuation.ContinueTests.setUp
    parent = continuation.ContinueTests.parent
    job = continuation.ContinueTests.job

    def add(self, did, executor="codex", status="running", owner="chat"):
        sid = "session-" + did
        self.parent(did, executor, sid, status)
        with routing.connection(True) as db:
            db.execute("""UPDATE jobs SET attempt_id='one', conversation=?,
                        transport_kind='codex_app_server' WHERE id=?""", (owner, did))
        return sid

    def sql(self, statement, *args):
        with routing.connection(True) as db:
            return db.execute(statement, args).fetchall()

    @staticmethod
    def send(src="src", dst="dst", call="a", message="check", **options):
        return peer.send(src, "one", call, dict(target_dispatch_id=dst, message=message, **options))

    def recent(self, did="src"):
        with routing.connection() as db:
            return peer.recent(db, did)

    def test_all_four_live_paths_keep_the_original_receipt(self):
        for pair in ("codex-dsh", "codex-codex", "dsh-codex", "dsh-dsh"):
            source, target = pair.split("-")
            src, dst = pair + "-source", pair + "-target"
            self.add(src, source)
            self.add(dst, target, owner="other")
            res = self.send(src, dst)
            self.assertEqual(res["state"], "queued")
            self.assertEqual(self.recent(dst), self.recent(src))
            self.assertNotIn("check", json.dumps(self.recent(src)))
            peer.tick()
            steer = routing.claim_pending_steer(dst, "one")
            self.assertEqual(steer["steer_id"], res["id"])
            self.assertEqual(steer["delivery_mode"], "steer" if target == "codex" else "followup")
            self.assertIn(src, steer["message"])
            self.assertTrue(steer["message"].endswith("\ncheck"))
            self.assertEqual(steer["conversation_id"], "other")
            self.assertFalse(routing.claim_pending_steer(dst, "one"))
            routing.mark_steer_delivered(res["id"])
            peer.tick()
            self.assertEqual(self.recent(dst)[0]["state"], "received")
            self.assertEqual(self.send(dst, src, message="different")["reason"], "one_hop_only")
            self.sql("UPDATE jobs SET status='completed' WHERE id=?", dst)
            with routing.connection() as db:
                self.assertFalse(peer.silent(db, dict(status="completed", dispatch_id=dst, attempt_id="one")))
        self.assertEqual(self.launches, [])

    def test_all_four_idle_paths_resume_once_in_owner_with_silent_success(self):
        for pair in ("codex-dsh", "codex-codex", "dsh-codex", "dsh-dsh"):
            source, target = pair.split("-")
            src, dst = pair + "-source", pair + "-target"
            self.add(src, source)
            sid = self.add(dst, target, "completed", owner="other")
            msg = self.send(src, dst)
            self.assertEqual(msg["state"], "queued")
            peer.tick()
            peer.tick()
            key = self.recent(dst)[0]["child_dispatch_id"]
            self.assertEqual(key, "notice-" + msg["id"][5:])
            child = self.job(key)
            self.assertEqual((child["executor"], child["mode"], child["resume"], child["conversation"]),
                             (target, "read-only", sid, "other"))
            self.assertEqual(Path(child["cwd"]), self.cwd)
            self.assertTrue(child["prompt"].endswith("\ncheck"))
            with routing.connection() as db:
                self.assertFalse(peer.has_task_child(db, dst, "other"))
            forward = dict(target_dispatch_id=src, message="reply", dedupe_key="fresh")
            self.assertEqual(peer.send(key, child["attempt_id"], "new", forward)["reason"], "one_hop_only")
            receipt = dict(status="completed", dispatch_id=key, attempt_id=child["attempt_id"])
            self.sql("UPDATE jobs SET status='completed' WHERE id=?", key)
            peer.tick()
            self.assertEqual(self.recent(dst)[0]["state"], "received")
            with routing.connection() as db:
                self.assertTrue(peer.silent(db, receipt))
                self.assertFalse(peer.silent(db, dict(receipt, status="failed")))
                self.assertFalse(peer.silent(db, dict(receipt, pending_questions=[{}])))
                self.assertFalse(peer.silent(db, dict(receipt, attempt_id="other")))
            self.assertEqual(self.launches.count(key), 1)
        self.assertEqual(len(self.launches), 4)

    def test_exec_waits_and_human_intervention_restores_delivery(self):
        self.add("src")
        self.add("dst")
        self.sql("UPDATE jobs SET transport_kind='codex_exec' WHERE id='dst'")
        self.send()
        peer.tick()
        self.assertEqual(self.recent()[0]["state"], "queued")
        self.assertFalse(routing.claim_pending_steer("dst", "one"))
        self.sql("UPDATE jobs SET status='completed' WHERE id='dst'")
        peer.tick()
        child = self.job(self.launches[0])
        self.sql("""INSERT INTO dispatch_steers(steer_id,conversation_id,dispatch_id,attempt_id,
            message,delivery_mode,fallback,origin,state,created_ms,updated_ms)
            VALUES('manual','chat',?,?,'user input','steer','fail','panel','delivered',1,1)""",
            child["id"], child["attempt_id"])
        self.sql("UPDATE jobs SET status='completed' WHERE id=?", child["id"])
        receipt = dict(status="completed", dispatch_id=child["id"], attempt_id=child["attempt_id"])
        with routing.connection() as db:
            self.assertFalse(peer.silent(db, receipt))

    def test_invalid_messages_explicit_session_attribution_and_replay(self):
        self.add("src")
        self.add("dst", "dsh")
        for bad in (dict(sender="spoof"), dict(cwd="none"), dict(mode="write"),
                    dict(message="token: protected"), dict(message="body\u2068"),
                    dict(message="a"*4001), dict(target_session_id="session-dst"), dict(dedupe_key="!")):
            self.assertEqual(self.send(**bad)["state"], "blocked")
        self.assertEqual(self.send(dst="src")["reason"], "same_session")
        self.assertEqual(self.send(dst="absent")["state"], "blocked")
        args = dict(target_executor="dsh", target_session_id="session-dst", message="check", dedupe_key="key")
        self.assertEqual(peer.send("src", "stale", "a", args)["reason"], "inactive_source")
        good = peer.send("src", "one", "a", args)
        self.assertEqual(peer.send("src", "one", "a", args)["id"], good["id"])
        self.assertEqual(peer.send("src", "one", "b", args)["id"], good["id"])
        different = dict(args, message="other")
        self.assertEqual(peer.send("src", "one", "a", different)["reason"], "call_conflict")
        self.assertEqual(peer.send("src", "one", "b", different)["reason"], "dedupe_conflict")
        self.assertEqual(len(self.recent()), 1)

    def test_rate_limits_replay_concurrency_and_window_reset(self):
        self.add("dst")
        for src in ("src", "b", "c", "d"):
            self.add(src)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            retry = list(pool.map(lambda _: self.send(), range(6)))
            self.assertEqual(len({m["id"] for m in retry}), 1)
            unique = list(pool.map(lambda n: self.send(call=str(n)), range(6)))
        self.assertEqual(sum(r["state"] == "queued" for r in unique), 2)
        for src in ("b", "c"):
            for n in range(3):
                self.assertEqual(self.send(src, call=str(n))["state"], "queued")
        self.assertEqual(self.send("d")["state"], "queued")
        limited = self.send("d", call="extra")
        self.assertEqual(limited["reason"], "rate_limited")
        self.assertGreater(limited["retry_after_ms"], 0)
        self.assertEqual(len(self.recent("dst")), 10)
        with patch.object(routing, "now_ms", return_value=routing.now_ms()+60001):
            self.assertEqual(self.send(call="later")["state"], "queued")

    def test_order_and_lost_ack_are_never_replayed(self):
        self.add("src")
        self.add("dst")
        first, second = self.send(), self.send(call="b")
        peer.tick()
        peer.tick()
        self.assertEqual(routing.claim_pending_steer("dst", "one")["steer_id"], first["id"])
        self.assertFalse(routing.claim_pending_steer("dst", "one"))
        routing.mark_steer_failed(first["id"], "connection lost")
        peer.tick()
        peer.tick()
        self.assertEqual(self.recent()[-1]["state"], "uncertain")
        self.assertEqual(routing.claim_pending_steer("dst", "one")["steer_id"], second["id"])
        self.assertFalse(self.launches)

    def test_unclaimed_on_turn_end_can_resume_but_cancel_cannot(self):
        self.add("src")
        for dst, executor in (("live", "codex"), ("cancel", "dsh"), ("done", "dsh")):
            self.add(dst, executor)
            self.send(dst=dst, call=dst)
            peer.tick()
            with routing.connection(True) as db:
                db.execute("UPDATE jobs SET status=? WHERE id=?", ("aborted" if dst=="cancel" else "completed", dst))
                routing.finish_question_attempt(db, dst, "one")
            peer.tick()
            peer.tick()
            self.assertEqual(self.recent(dst)[0]["state"], "cancelled" if dst=="cancel" else "submitted")
        self.assertEqual(len(self.launches), 2)

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_dsh_live_followup_distinguishes_rejected_and_lost_ack(self):
        self.add("src")
        script = """
          import assert from 'node:assert/strict';
          import {access} from 'node:fs/promises';
          import {join} from 'node:path';
          import {setTimeout as delay} from 'node:timers/promises';
          import {watchSteer} from './dsh-steer.mjs';
          const [dir,id,kind]=process.argv.slice(1);
          let seen=0;
          const agent={id,session:{id,header:{}},steer:()=>assert.fail('must never interrupt'),
            async followup(){
              seen++;
              if(kind==='lost')throw Error('connection lost');
              return false;
            }};
          const stop=watchSteer({get:name=>name==='agents'?new Map([[id,agent]]):null},dir,'one',agent);
          try {
            for(let i=0;i<120;i++){
              try { await access(join(dir,'sack-'+process.argv[4]+'.json'));break }catch{}
              await delay(20);
            }
            assert.equal(seen,1);
          }finally{stop()}
        """
        for kind in ("lost", "ended"):
            sid = self.add(kind, "dsh")
            item = self.send(dst=kind, call=kind)
            peer.tick()
            bridge = SteerBridge(self.root, self.job(kind))
            trace = {"events":[]}
            bridge.poll(sid, trace)
            child = subprocess.run(["node", "--input-type=module", "-e", script,
                                    str(self.root), sid, kind, item["id"]], cwd=continuation.PLUGIN/"scripts",
                                   capture_output=True, text=True, timeout=8)
            self.assertEqual(child.returncode, 0, child.stderr)
            bridge.poll(sid, trace, exiting=True)
            self.assertFalse(bridge.pending)
            self.assertFalse(trace["events"])
            self.sql("UPDATE jobs SET status='completed' WHERE id=?", kind)
            peer.tick()
            peer.tick()
            self.assertEqual(self.recent(kind)[0]["state"], "uncertain" if kind=="lost" else "submitted")
        self.assertEqual(len(self.launches), 1)

    def test_revalidate_after_queue_and_before_claim(self):
        self.add("src")
        self.add("dst")
        self.send()
        self.sql("""INSERT INTO questions(conversation_id,dispatch_id,question_id,attempt_id,executor,
             kind,source,source_event_key,reply_route,payload_json,state,created_ms)
             VALUES('chat','dst','q','one','codex','approval','codex_approval','e','live_rpc','{}','open',1)""")
        peer.tick()
        self.assertEqual(self.recent()[0]["state"], "queued")
        self.sql("UPDATE questions SET state='delivered'")
        peer.tick()
        self.sql("UPDATE jobs SET conversation='new' WHERE id='dst'")
        self.assertFalse(routing.claim_pending_steer("dst", "one"))
        self.assertEqual(self.recent()[0]["state"], "cancelled")
        self.send(call="b")
        self.sql("UPDATE jobs SET attempt_id='two' WHERE id='dst'")
        peer.tick()
        self.assertEqual(self.recent()[0]["reason"], "target_changed")
        self.send(call="c")
        with patch.object(routing, "now_ms", return_value=routing.now_ms()+peer.TTL_MS):
            peer.tick()
        self.assertEqual(self.recent()[0]["state"], "expired")
        self.assertFalse(self.launches)

    def test_deletion_cancels_unclaimed_injection(self):
        self.add("src")
        self.add("dst")
        self.send()
        peer.tick()
        self.sql("DELETE FROM jobs WHERE id='src'")
        self.assertFalse(routing.claim_pending_steer("dst", "one"))
        self.assertFalse(self.recent("dst"))

    def test_local_peer_starts_without_reverse_dns(self):
        self.add("src")
        with patch("socket.getfqdn", side_effect=OSError("resolver unavailable")) as lookup:
            with peer.codex_peer(self.job("src")) as env:
                self.assertGreater(int(env["AGCM_PEER_PORT"]), 0)
                lookup.assert_not_called()

    def test_codex_worker_mcp_only_accepts_its_own_token(self):
        self.add("src")
        self.add("dst")
        with peer.codex_peer(self.job("src")) as env:
            def post(method, token=env["AGCM_PEER_TOKEN"], **params):
                client = HTTPConnection("127.0.0.1", int(env["AGCM_PEER_PORT"]), timeout=5)
                try:
                    req = dict(jsonrpc="2.0", method=method, id=7, params=params)
                    client.request("POST", "/mcp", json.dumps(req), {"Authorization":"Bearer " + token})
                    reply = client.getresponse()
                    return json.loads(reply.read())["result"] if reply.status==200 else reply.status
                finally:
                    client.close()
            self.assertEqual(post("initialize", "wrong"), 403)
            self.assertIn("tools", post("initialize")["capabilities"])
            self.assertEqual(post("tools/list")["tools"][0]["name"], "notify_dispatch")
            args = dict(target_dispatch_id="dst", message="check")
            reply = post("tools/call", name="notify_dispatch", arguments=args)
            self.assertFalse(reply["isError"])
            self.assertEqual(json.loads(reply["content"][0]["text"])["state"], "queued")
            self.assertEqual(self.recent()[0]["sender"], "src")

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_dsh_worker_registration_scoped_to_root_and_private_reply(self):
        self.add("src", "dsh")
        self.add("dst")
        script = """
          import assert from 'node:assert/strict';
          import {workerPeer} from './dsh-dispatch.mjs';
          let tool;
          const tools={register(t){tool=t;return ()=>{tool=null}}};
          const agent={ctx:{get:()=>tools},session:{header:{},id:'session-src'}};
          workerPeer({...agent,session:{header:{origin:'subagent'}}},process.argv[1],'one');
          assert.equal(tool,undefined);
          const release=workerPeer(agent,process.argv[1],'one');
          assert.equal(tool.name,'notify_dispatch');
          const data={target_dispatch_id:'dst',message:'hello'};
          const exec={agent,callId:'call'};
          assert.match(await tool.execute(data,{...exec,agent:{}}),/^blocked/);
          assert.match(await tool.execute({...data,owner:'bad'},exec),/^blocked/);
          assert.match(await tool.execute({...data,message:'token: secret'},exec),/^blocked/);
          const result=await tool.execute(data,exec);
          assert.equal(JSON.parse(result).state,'queued');
          release();
          assert.equal(tool,null);
        """
        with subprocess.Popen(["node", "--input-type=module", "-e", script, str(self.root)],
                              cwd=continuation.PLUGIN/"scripts", stderr=subprocess.PIPE) as proc:
            job, end = self.job("src"), time.monotonic()+12
            while proc.poll() is None and time.monotonic() < end:
                peer.poll_dsh(self.root, job, "session-src")
                time.sleep(.02)
            _, err = proc.communicate(timeout=2)
            self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(len(self.recent()), 1)
        self.assertFalse(list(self.root.glob("peer-*.json")))

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_dsh_scheduled_occurrence_survives_retry_and_rejects_wrong_owner(self):
        if subprocess.run(["node", "-e", "require('node:sqlite')"], capture_output=True).returncode:
            self.skipTest("Node sqlite unavailable")
        self.add("src", "dsh", "completed")
        self.add("dst")
        with dsh_automation.ledger(write=True) as db:
            db.execute("""INSERT INTO sessions(sid,owner,host,profile)
                VALUES('session-src','chat','sdk',?)""", (dsh_automation.profile(),))
            db.execute("""INSERT INTO runs VALUES('watch',7,'session-src','m','running',0,NULL,'host')""")
        script = """
          import assert from 'node:assert/strict';
          import {DatabaseSync} from 'node:sqlite';
          import {schedulePeer} from './dsh-dispatch.mjs';
          const db=new DatabaseSync(process.argv[1]);
          let tool;
          const tools={register(t){tool=t;return ()=>{tool=null}}};
          const agent={ctx:{get:()=>tools},session:{id:'session-src',header:{}}};
          const run={valid:true,slots:[['watch',7,'session-src','m']],owner:'chat'};
          const release=schedulePeer(agent,()=>run,()=>true,db);
          const send=callId=>tool.execute({target_dispatch_id:'dst',message:'check'},{agent,callId});
          const first=await send('first');
          assert.equal(JSON.parse(first).state,'queued');
          assert.equal(await send('first'),first);
          run.owner='wrong';
          await send('other');
          run.valid=false;
          assert.equal(JSON.parse(await send('ended')).state,'blocked');
          console.log(JSON.parse(first).id);
          release();
          db.close();
        """
        child = subprocess.run(["node", "--input-type=module", "-e", script,
                               str(dsh_automation.root()/"automation.sqlite")],
                               cwd=continuation.PLUGIN/"scripts", capture_output=True, text=True)
        self.assertEqual(child.returncode, 0, child.stderr)
        with dsh_automation.ledger() as db:
            payload = db.execute("SELECT payload FROM dispatch_peer_outbox WHERE owner='chat'").fetchone()[0]
        peer._scheduled()
        self.assertEqual([r["id"] for r in self.recent()], [child.stdout.strip()])
        with dsh_automation.ledger(reserve=True) as db:
            states = dict(db.execute("SELECT owner,state FROM dispatch_peer_outbox WHERE payload=''"))
            self.assertEqual(states, {"chat":"transferred", "wrong":"cancelled"})
            db.execute("UPDATE dispatch_peer_outbox SET payload=?,state='queued' WHERE owner='chat'", (payload,))
        peer._scheduled()
        self.assertEqual(len(self.recent()), 1)
