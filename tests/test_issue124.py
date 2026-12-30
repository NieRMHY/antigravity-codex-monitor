"""Issue #124. Only temporary ledgers, private child processes and a local host journal."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

import test_event_followup as fixtures
import event_followup as events
import routing
import dsh_control


class Control(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_native_control_boundaries(self):
        subprocess.run(["node",str(Path(__file__).with_name("dsh-stop.mjs"))],check=True,timeout=12)

    def test_invalid_arguments_do_not_contact_a_scheduler(self):
        import dsh_context
        with patch("dsh_native.desktop_rows",side_effect=AssertionError("unexpected host")):
            for scope,ids in [("schedule_turn",["plan"]),("pause_schedules",[]),
                              ("pause_and_stop",["one","one"]),("pause_and_stop",[""])]:
                with self.assertRaises(ValueError):
                    dsh_context.schedule_control("chat","dispatch",scope,ids=ids,operation="op",revision="a"*64)


class Recovery(unittest.TestCase):
    def setUp(self):
        self.c = c = fixtures.EventFollowupTests()
        self.addCleanup(c.doCleanups)
        c.setUp()
        for owner in ("case-b", "case-c"):
            (c.brain / owner).mkdir()
            with closing(sqlite3.connect(c.host)) as db, db:
                db.execute("INSERT INTO conversation_summaries VALUES (?,?)", (owner, "CASCADE_RUN_STATUS_IDLE"))
            c.add_job(owner, owner)

    def supervisor(self, fault="", *, stall=9):
        c = self.c
        # Inject into the first owned worker only. Never target a PID from disk.
        command = [sys.executable, str(c.plugin / "event_followup.py"), "--supervise"]
        if fault:
            worker = f"""import os, threading, time, event_followup as e
from pathlib import Path
e._monitor_parent()
e._listener_generation=lambda build:None
{fault}
e.serve(e.shutil.which('agentapi'),Path(os.environ['ANTIGRAVITY_EXECUTABLE_DATA_DIR']).parent/'events')
"""
            command = [sys.executable, "-c", f"""import subprocess, sys, event_followup as e
launch = subprocess.Popen
def first(args, **kw):
    subprocess.Popen = launch
    return launch([sys.executable, '-c', {worker!r}], **kw)
subprocess.Popen = first
e.supervise(stall_seconds={stall},poll_seconds=.2)
"""]
        p = subprocess.Popen(command, env=c.env)
        def close():
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        self.addCleanup(close)
        return p

    def ready(self, previous=0):
        def check():
            with routing.connection() as db:
                if events.listener_ready(db):
                    pid = db.execute("SELECT pid FROM event_listeners WHERE owner='*'").fetchone()[0]
                    return pid if pid != previous else 0
        return self.c.eventually(check, 20)

    def finish(self, *ids):
        with routing.connection(True) as db:
            for did in ids:
                db.execute("UPDATE jobs SET status='completed' WHERE id=?", (did,))

    def confirmations(self):
        with routing.connection() as db:
            return db.execute("SELECT count(*) FROM event_confirmations").fetchone()[0]

    @contextmanager
    def windows_listener(self):
        c = self.c
        pid = os.getpid()
        path = c.root / ".monitor-listener.json"
        record = dict(pid=pid, port=12345, heartbeat=routing.now_ms(), build='f'*24)
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',12345,?)", (pid,))
        with events.locked(c.root / ".monitor-event-sidecar.lock", wait=False) as holder, \
                patch.object(events, "os") as platform:
            platform.name = "nt"
            holder.truncate(1)
            holder.write(str(pid).encode("ascii"))
            holder.flush()
            events.followup_hook.save(path, record)
            yield path

    @contextmanager
    def listener_reads(self, responses):
        # Linux also reads /proc/<pid>/stat to check that the listener is alive.
        target = self.c.root / ".monitor-listener.json"
        read = Mock(side_effect=responses)
        original = Path.read_bytes

        def scoped(path):
            return read(path) if path == target else original(path)

        with patch.object(Path, "read_bytes", scoped):
            yield read

    def test_register_during_windows_heartbeat_replace(self):
        with self.windows_listener() as path:
            # Only the read races with os.replace. Register exactly once.
            reads = [PermissionError(13, "busy"), path.read_bytes()]
            with self.listener_reads(reads) as read:
                self.assertTrue(events.register(self.c.owner, "first"))
                self.assertEqual([call.args for call in read.call_args_list], [(path,), (path,)])
            with routing.connection() as db:
                self.assertTrue(events.watched(db, "first"))

    def test_heartbeat_retry_does_not_trust_stale_or_unreadable_records(self):
        stale = json.dumps(dict(pid=os.getpid(), port=12345, heartbeat=routing.now_ms()-30000)).encode()
        denied = PermissionError(13, "busy")
        with self.windows_listener(), patch.object(events.time, "sleep") as sleep:
            for response in (stale, b"{", b"[]", FileNotFoundError()):
                with self.subTest(response=response), self.listener_reads([denied, response]) as read:
                    self.assertFalse(events.register(self.c.owner, "first"))
                    self.assertEqual(read.call_count, 2)
            sleep.reset_mock()
            with self.listener_reads(denied) as read:
                self.assertFalse(events.register(self.c.owner, "first"))
                self.assertGreater(read.call_count, 1)
                self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), .04)
        with patch.object(events, "os") as platform:
            platform.name = "posix"
            with self.listener_reads(denied) as read:
                self.assertFalse(events.register(self.c.owner, "first"))
                read.assert_called_once()
        with routing.connection() as db:
            self.assertFalse(events.watched(db, "first"))

    def test_exit_after_claim_then_resume_all_chats_without_new_request(self):
        c = self.c
        self.supervisor("e.send_agentapi=lambda *a,**kw:os._exit(34)")
        first = self.ready()
        for owner, did in [(c.owner,"first"),("case-b","case-b"),("case-c","case-c")]:
            self.assertTrue(events.register(owner, did))
        self.finish("first")
        c.eventually(lambda: not routing.worker_alive(first), 18)
        self.assertEqual(c.journal_entries(), [])
        self.finish("case-b","case-c")
        self.ready(first)
        c.eventually(lambda: self.confirmations()==2, 18)
        self.assertEqual(sorted(m["recipientId"] for m in c.journal_entries()), ["case-b","case-c"])
        with routing.connection(True) as db:
            self.assertEqual(db.execute("UPDATE event_outbox SET attempted_ms=attempted_ms-91000 WHERE attempted_ms>0").rowcount,1)
        c.eventually(lambda: self.confirmations()==3)
        self.assertEqual(sorted(m["recipientId"] for m in c.journal_entries()), ["case-a","case-b","case-c"])

    def test_exit_after_host_acceptance_reconciles_batch_without_a_second_send(self):
        c = self.c
        c.add_job("second")
        self.supervisor("e.acknowledge=lambda key:os._exit(33)")
        first = self.ready()
        for did in ("first","second"):
            self.assertTrue(events.register(c.owner,did))
        self.finish("first","second")
        self.ready(first)
        c.eventually(lambda: self.confirmations()==2)
        self.assertEqual(len(c.journal_entries()),1)
        with routing.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM event_outbox").fetchone())

    def test_stalled_worker_replaced_and_parent_exit_releases_lease(self):
        p = self.supervisor("import dsh_answers\ndsh_answers.tick=lambda:time.sleep(120)")
        first = self.ready()
        second = self.ready(first)
        self.assertFalse(routing.worker_alive(first))
        p.kill()
        p.wait(timeout=5)
        self.c.eventually(lambda: not routing.worker_alive(second))

    def test_hung_chat_does_not_block_others_or_heartbeat(self):
        c = self.c
        script = c.root / "fake_host.py"
        script.write_text(script.read_text().replace("assert command", """if owner=='case-a':
    import time
    (Path(__file__).parent/'slow').touch()
    time.sleep(int(os.environ.get("MONITOR_TEST_SLOW_SECONDS",8)))
assert command"""))
        p = self.supervisor()
        first = self.ready()
        other = self.supervisor()
        for owner, did in [(c.owner,"first"),("case-b","case-b"),("case-c","case-c")]:
            self.assertTrue(events.register(owner, did))
        self.finish("first","case-b","case-c")
        c.eventually(lambda:(c.root/"slow").exists(), 18)
        c.eventually(lambda: self.confirmations()==2, 3)
        self.assertEqual(sorted(m["recipientId"] for m in c.journal_entries()), ["case-b","case-c"])
        stamp = events.listener_status()["heartbeat"]
        c.eventually(lambda: events.listener_status().get("heartbeat",0)>stamp, 7)
        self.assertEqual(self.ready(),first)
        slow = int(c.env.get("MONITOR_TEST_SLOW_SECONDS",8))
        if slow >= 60:
            c.eventually(lambda: events.listener_status().get("last_failure")=="TimeoutExpired",70)
            self.assertEqual(self.confirmations(),2)
            c.eventually(lambda: self.confirmations()==3,12)
        else:
            c.eventually(lambda: self.confirmations()==3)
        self.assertEqual(len(c.journal_entries()),3)
        other.kill()
        other.wait(timeout=5)
        p.kill()
        p.wait(timeout=5)
        c.eventually(lambda: not routing.worker_alive(first))

    def check_exit(self, how, action):
        # Let registration finish, then terminate the loop in the worker itself.
        marker = self.c.root / "failed"
        proc = self.supervisor(f"""import dsh_answers, signal
def fail():
    time.sleep(1)
    Path({str(marker)!r}).write_text(str(time.monotonic()))
    {action}
dsh_answers.tick = fail""")
        pid = self.ready()
        self.c.eventually(marker.exists)
        replacement = self.ready(pid)
        elapsed = time.monotonic() - float(marker.read_text())
        self.assertLess(elapsed,30)
        self.assertFalse(routing.worker_alive(pid))
        self.assertIsNone(proc.poll())
        self.assertFalse(self.c.journal_entries())
        print(f"PASS {how} recovered in {elapsed:.3f}s, no dispatch",flush=True)
        proc.kill()
        proc.wait(timeout=5)
        self.c.eventually(lambda: not routing.worker_alive(replacement))

    def test_normal_worker_exit(self):
        self.check_exit('normal', 'raise SystemExit(0)')

    def test_unhandled_worker_error(self):
        self.check_exit('unhandled', 'raise AssertionError("intentional listener fault")')

    def test_force_kill_own_worker(self):
        self.check_exit('forced', 'os.kill(os.getpid(),getattr(signal,"SIGKILL",signal.SIGTERM))')

    def test_windows_reload_standby_takeover_and_reused_pid(self):
        c = self.c
        record = c.root / ".monitor-listener.json"
        lease = c.root / ".monitor-event-sidecar.lock"
        lease.touch()
        # Matching PID and port from an earlier generation, now a different live process.
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',12345,?)",(os.getpid(),))
            events.followup_hook.save(record,dict(pid=os.getpid(),port=12345,build='f'*24,heartbeat=routing.now_ms()))
            self.assertFalse(events.listener_ready(db))
        with events.locked(lease, wait=False) as holder:
            holder.truncate(1)
            holder.write(b"987654321")
            holder.flush()
            with routing.connection() as db:
                self.assertFalse(events.listener_ready(db))
            self.assertEqual(events.listener_status()["state"],"unconfirmed")
        parent = self.supervisor()
        old = self.ready()
        standby = self.supervisor()
        for _ in range(3):
            duplicate = subprocess.run([sys.executable,str(c.plugin/"event_followup.py")],
                                       env=c.env,timeout=8)
            self.assertEqual(duplicate.returncode,0)
            self.assertEqual(self.ready(),old)
        self.assertTrue(events.register(c.owner,'first'))
        self.finish('first')
        c.eventually(lambda: self.confirmations()==1,15)
        parent.kill()
        parent.wait(timeout=5)
        new = self.ready(old)
        self.assertFalse(routing.worker_alive(old))
        self.assertTrue(events.register('case-b','case-b'))
        self.finish('case-b')
        c.eventually(lambda: self.confirmations()==2,15)
        self.assertEqual(self.ready(),new)
        self.assertEqual([m['recipientId'] for m in c.journal_entries()].count(c.owner),1)
        self.assertEqual(len(c.journal_entries()),2)
        standby.kill()
        standby.wait(timeout=5)
        # A killed listener can be gone before the last file handle is released.
        def released():
            if routing.worker_alive(new):
                return False
            try:
                with events.locked(lease, wait=False):
                    return True
            except events.dispatch_log.LockBusy:
                return False
        c.eventually(released)
        with routing.connection() as db:
            self.assertFalse(events.listener_ready(db))

    def test_production_stall_deadlines_disconnect_reopen_no_new_work(self):
        c = self.c
        p = self.supervisor("import dsh_answers\ndsh_answers.tick=lambda:time.sleep(120)",stall=45)
        old = self.ready()
        self.assertTrue(events.register(c.owner,"first"))
        self.finish("first")
        started = time.monotonic()
        c.eventually(lambda:events.listener_status().get('state')=='stalled',27)
        self.assertTrue(routing.worker_alive(old))
        self.assertFalse(events.register("case-b","case-b"))
        print(f"stalled after {time.monotonic()-started:.2f}s",flush=True)
        c.set_host(None)
        c.eventually(lambda:not routing.worker_alive(old),36)
        new = self.ready(old)
        self.assertFalse(events.register("case-b","case-b"))
        self.assertFalse(c.journal_entries())
        c.set_host("CASCADE_RUN_STATUS_IDLE")
        c.eventually(lambda:self.confirmations()==1,16)
        self.assertEqual(len(c.journal_entries()),1)
        self.assertEqual(self.ready(),new)
        print(f"PASS resumed after {time.monotonic()-started:.2f}s including replacement and host recovery",flush=True)
        p.kill()
        p.wait(timeout=5)
        c.eventually(lambda:not routing.worker_alive(new))

    def test_reload_during_three_inflight_outcomes(self):
        import updates
        c = self.c
        runtime = c.root/"runtime"
        shutil.copytree(c.plugin,runtime,ignore=shutil.ignore_patterns("__pycache__"))
        c.plugin = runtime
        c.env["PYTHONPATH"] = str(runtime)
        script = c.root/"fake_host.py"
        script.write_text(script.read_text().replace("assert command", """import time
root=Path(__file__).parent
flag=root/owner
if not flag.exists():
    flag.touch()
    for i in range(500):
        if (root/'release').exists(): break
        time.sleep(.05)
    else: raise TimeoutError()
    if owner=='case-b': sys.exit(12)
    if owner=='case-c':
        print('{}')
        sys.exit(0)
    time.sleep(1)
assert command"""))
        proc = c.launch()
        self.addCleanup((c.root/'release').touch)
        first = updates.runtime_build(runtime)
        self.assertEqual(events.listener_status()['loaded_build'],first)
        for owner,did in [(c.owner,'first'),('case-b','case-b'),('case-c','case-c')]:
            self.assertTrue(events.register(owner,did))
        self.finish("first","case-b","case-c")
        c.eventually(lambda: all((c.root/('case-'+i)).exists() for i in 'abc'),18)
        with updates.install_lock(runtime):
            with (runtime/"followup_hook.py").open('a',encoding='utf8') as out:
                out.write("\n# new fixture generation\n")
        second = updates.runtime_build(runtime)
        self.assertNotEqual(first,second)
        time.sleep(4)
        self.assertEqual(events.listener_status()['loaded_build'],first)
        self.assertEqual(self.confirmations(),0)
        (c.root/'release').touch()
        c.eventually(lambda: events.listener_status().get('loaded_build')==second,15)
        self.assertEqual(events.listener_status()['pid'],proc.pid)
        self.assertEqual([m['recipientId'] for m in c.journal_entries()],[c.owner])
        with routing.connection(True) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT dispatch FROM event_confirmations")],["first"])
            self.assertEqual(sorted(r[0] for r in db.execute(
                "SELECT dispatch FROM event_outbox WHERE attempted_ms>0")),['case-b','case-c'])
            db.execute("UPDATE event_outbox SET attempted_ms=attempted_ms-91000")
        c.eventually(lambda: self.confirmations()==3,16)
        self.assertEqual(sorted(m['recipientId'] for m in c.journal_entries()),['case-a','case-b','case-c'])

    def test_offline_switch_after_claim_and_event_only_dispatch(self):
        import dsh_alerts
        import followup_hook
        import server
        c = self.c
        c.set_host("CASCADE_RUN_STATUS_RUNNING")
        proc = c.launch()
        with routing.connection(True) as db:
            dsh_alerts.bind(db,c.owner,"first",dict(receipt="silent"))
            self.assertTrue(events.register_in_transaction(db,"case-b","case-b"))
            self.assertTrue(events.register_in_transaction(db,"case-c","case-c"))
            db.execute("INSERT INTO event_outbox VALUES ('sent','case-b','pending',?)",(routing.now_ms(),))
        proc.kill()
        proc.wait(timeout=5)
        c.set_host("CASCADE_RUN_STATUS_IDLE")
        for mode in ("event","auto","timer"):
            with self.assertRaisesRegex(ValueError,"event-only"):
                events.switch(c.owner,"first",mode)
            with self.assertRaisesRegex(ValueError,"confirming"):
                events.switch("case-b","case-b",mode)
        with patch.object(routing,'executable',return_value='test-executor'), patch.object(routing,'start_job') as launch:
            with self.assertRaisesRegex(ValueError,"live App sidecar"):
                routing.prepare(c.owner,'new-silent','offline check',str(c.root),dsh_agent='standard',
                                alerts=dict(receipt='silent'))
            launch.assert_not_called()
            with routing.connection() as db:
                self.assertFalse(db.execute("SELECT 1 FROM jobs WHERE id='new-silent'").fetchone())
            reply=server.open_codex_monitor(conversation_id=c.owner,prompt='check',dispatch_id="ordinary",cwd=str(c.root))
        result = reply.model_dump(by_alias=True)
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent']['followup_mode'],'timer')
        self.assertEqual(events.switch("case-c","case-c","auto")['followup_mode'],'timer')
        with patch.object(followup_hook,'use_server_home'):
            followup_hook.deliver(dict(conversationId="case-c",artifactDirectoryPath=str(c.brain/"case-c"),
                hookEventName="PostToolUse",toolCall={"name":"schedule","args":{
                    "DurationSeconds":30,"Prompt":"Monitor-Dispatch: case-c"}}))
        timer=c.brain/"case-c"/".monitor-followup"/(followup_hook.key("case-c")+".json")
        self.assertEqual(json.loads(timer.read_bytes())['id'],"case-c")
        with routing.connection() as db:
            self.assertTrue(events.watched(db,"first"))
            self.assertTrue(events.watched(db,"case-b"))
            self.assertFalse(events.watched(db,"case-c"))
            self.assertFalse(db.execute("SELECT 1 FROM event_confirmations").fetchone())
            self.assertGreater(db.execute("SELECT attempted_ms FROM event_outbox WHERE id='sent'").fetchone()[0],0)

    def test_missing_journal_retains_previous_attempt(self):
        with self.assertRaises(FileNotFoundError):
            events.accepted(self.c.root/"missing",self.c.owner,"sent")
        (self.c.journal/"partial.json").write_text("{")
        with self.assertRaises(ValueError):
            events.accepted(self.c.journal,self.c.owner,"sent")

    def test_worker_death_holds_resources_until_verified(self):
        trace = dict(worker=12345,dsh_host={"role":"sdk","instance":"stale","stop":True},
                     dsh_request="request",sending_prompt=True,prompt_received=True)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='dsh',status='running',trace=? WHERE id='first'",(json.dumps(trace),))
        with patch.object(routing,"worker_alive",return_value=False), patch.object(routing,"release_resources") as release, \
             patch.object(dsh_control,"bridge_stop",side_effect=["offline","aborted"]):
            routing.reap_interrupted()
            release.assert_not_called()
            with routing.connection(True) as db:
                self.assertEqual(tuple(db.execute("SELECT status,cancel_requested FROM jobs WHERE id='first'").fetchone()),("running",1))
                self.assertEqual(db.execute("SELECT state FROM dsh_stop_pending").fetchone()[0],"offline")
                db.execute("UPDATE jobs SET updated=1 WHERE id='first'")
                import updates
                self.assertTrue(updates.running_dispatches(db, self.c.root/"log"))
            routing.reap_interrupted()
            routing.reap_interrupted()
            release.assert_called_once()
            with routing.connection() as db:
                self.assertEqual(db.execute("SELECT status FROM jobs WHERE id='first'").fetchone()[0],"aborted")
                self.assertFalse(db.execute("SELECT * FROM dsh_stop_pending").fetchall())
