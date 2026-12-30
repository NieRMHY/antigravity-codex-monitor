"""Isolated SDK launch races, receipt staging and host acknowledgements."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]/'plugin'))
import dispatch_worker
import dsh_automation as auto
import event_followup as events
import followup_hook as hook
import routing
import test_event_followup as fixtures


def child():
    # The fake exercises the real authentication handshake across processes.
    home = auto.root()
    (home/f"launched-{os.getpid()}").touch()
    if os.getenv('EXIT_EARLY'):
        time.sleep(.35)
        sys.exit(17)
    time.sleep(float(os.getenv('START_DELAY', '.30')))
    key = secrets.token_bytes(32)
    with socket.socket() as server:
        server.bind(('127.0.0.1', 0))
        server.listen(30)
        server.settimeout(.1)
        host = dict(instance=secrets.token_hex(16), pid=os.getpid(), version=1, automation=2, role='sdk',
                    startId=os.environ['AGCM_SDK_START'], key=key.hex(), port=server.getsockname()[1])
        with auto.ledger(True) as db:
            db.execute("INSERT OR REPLACE INTO scheduler_hosts VALUES('sdk',?,?,?,?)",
                       (host['instance'], host['pid'], routing.now_ms(), str(home)))
        tmp = home/'sdk-bridge.json'
        auto.dsh_groups.atomic_write(tmp, json.dumps(host).encode())
        os.utime(tmp, (1, 1))
        end = time.monotonic() + 60
        while not (home/'stop').exists() and time.monotonic() < end:
            try:
                stream, _ = server.accept()
            except socket.timeout:
                continue
            with stream:
                nonce = stream.makefile('rb').readline().strip()
                stream.sendall(hmac.digest(key, b'host:' + nonce, hashlib.sha256).hex().encode() + b'\n')
    (home/'stopped').touch()


def command(_cwd, env):
    return [sys.executable, str(HERE), 'sdk']


def client():
    dispatch_worker.dsh_command = command
    home = auto.root()
    (home/f"ready-{os.getpid()}").touch()
    until = time.monotonic() + 30
    while not (home/'start').exists():
        if time.monotonic() > until:
            raise RuntimeError("barrier expired")
        time.sleep(.01)
    print(auto.resident()['instance'])


class ColdStartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = str(Path(tmp.name).resolve())
        env = patch.dict(os.environ, HOME=path, USERPROFILE=path, CODEX_HOME=path, DSH_HOME=path, PYTHONUTF8='1')
        env.start()
        self.addCleanup(env.stop)
        self.home = auto.root()
        with auto.ledger(True):
            pass
        self.addCleanup(self.stop)

    def stop(self):
        (self.home/'stop').touch()
        deadline = time.monotonic() + 5
        # The stop sentinel precedes interpreter teardown. On Windows the
        # child still owns its working directory until it has actually exited.
        while time.monotonic() < deadline and any(
                routing.worker_alive(int(path.name.split('-')[1])) for path in self.home.glob('launched-*')):
            time.sleep(.03)

    def test_launchers_share_successful_capability_check_but_recheck_replacement(self):
        import dsh_native
        cli = self.home / 'launcher.py'
        count = self.home / 'probes'
        cli.write_text("""from pathlib import Path
import sys
with Path(__file__).with_name('probes').open('a') as stream:
    print(sys.argv[1], file=stream)
print('0.3.0' if '--version' in sys.argv else 'agent-preset-registry sdk-jsonrpc-server')
""",encoding='utf8')
        command = [sys.executable,str(cli)]
        def verify(_):
            return dsh_native.supports_sdk(str(cli),str(self.home),cli.stat().st_mtime_ns)
        dsh_native.supports_sdk.cache_clear()
        self.addCleanup(dsh_native.supports_sdk.cache_clear)
        with patch.object(dispatch_worker,'dsh_command',return_value=command):
            with ThreadPoolExecutor(max_workers=10) as pool:
                self.assertTrue(all(pool.map(verify,range(10))))
            self.assertEqual(count.read_text().splitlines(),['--version','sdk-preset'])
            dsh_native.supports_sdk.cache_clear()
            cli.write_text("print('unrecognized wrapper')",encoding='utf8')
            self.assertFalse(verify(None))

    def test_transient_scheduler_lock_cannot_authorize_an_extra_launch(self):
        with patch.object(auto,'_sdk_owner',side_effect=[sqlite3.OperationalError('database is locked'),
                          ('owner',123)]), patch.object(auto,'_start_sdk') as launch:
            self.assertEqual(auto._sdk_probe(time.monotonic()+1),(None,('owner',123)))
            launch.assert_not_called()
        with patch.object(auto,'_sdk_owner',side_effect=sqlite3.OperationalError('database is busy')):
            with self.assertRaisesRegex(ValueError,'scheduler registration'):
                auto._sdk_probe(time.monotonic())

    def test_ten_processes_share_one_authenticated_host_and_reuse_stale_heartbeat(self):
        processes = []
        try:
            for _ in range(10):
                processes.append(subprocess.Popen([sys.executable, str(HERE), 'client'],
                                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            end = time.monotonic() + 25
            while len(list(self.home.glob('ready-*'))) < 10 and time.monotonic() < end:
                time.sleep(.02)
            self.assertEqual(len(list(self.home.glob('ready-*'))), 10)
            (self.home/'start').touch()
            instances = set()
            for proc in processes:
                out, err = proc.communicate(timeout=70)
                self.assertEqual(proc.returncode, 0, err)
                instances.add(out.decode().strip())
            with patch.object(auto.subprocess, 'Popen', side_effect=AssertionError('duplicate launch')):
                self.assertEqual(instances, {auto.resident()['instance']})
                self.assertIn(auto.sdk_descriptor()['instance'], instances)
            self.assertEqual(len(list(self.home.glob('launched-*'))), 1)
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_crashed_launcher_is_reattached_without_a_second_spawn(self):
        (self.home/'start').touch()
        env = dict(os.environ, START_DELAY='1.5')
        with subprocess.Popen([sys.executable, str(HERE), 'client'], env=env, stdout=subprocess.DEVNULL) as proc:
            try:
                stop = time.monotonic()+10
                while not (self.home/'.sdk-resident-state.json').exists() and time.monotonic()<stop:
                    time.sleep(.015)
                self.assertTrue((self.home/'.sdk-resident-state.json').exists())
            finally:
                if proc.poll() is None:
                    proc.kill()
        with patch.object(auto.subprocess,'Popen',side_effect=AssertionError('duplicate launch')):
            host = auto.resident()
        self.assertIsInstance(host['pid'],int)
        self.assertEqual(len(list(self.home.glob('launched-*'))),1)

    def test_thread_waiters_share_early_exit_and_explicit_retry(self):
        barrier = threading.Barrier(8, timeout=4)
        def run(_):
            barrier.wait()
            with self.assertRaisesRegex(ValueError, 'exit code 17'):
                auto.resident()
        with patch.object(dispatch_worker, 'dsh_command', command):
            with patch.dict(os.environ, EXIT_EARLY='1'), ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(run, range(8)))
            self.assertEqual(len(list(self.home.glob('launched-*'))), 1)
            self.assertTrue(auto.resident()['instance'])
            self.assertEqual(len(list(self.home.glob('launched-*'))), 2)

    def test_new_request_after_failure_in_same_windows_clock_tick(self):
        # Older Windows Python builds can report the same monotonic value
        # throughout a short failure and a subsequent independent request.
        with patch.object(auto, 'time', wraps=time) as clock, \
                patch.object(auto, '_sdk_probe', return_value=(None, None)), \
                patch.object(auto, '_start_sdk', side_effect=[ValueError('first exit'), ValueError('new launch')]) as start:
            clock.monotonic.return_value = time.monotonic()
            with self.assertRaisesRegex(ValueError, 'first exit'):
                auto.resident()
            with self.assertRaisesRegex(ValueError, 'new launch'):
                auto.resident()
            self.assertEqual(start.call_count, 2)

    def test_timed_out_child_reaped_but_other_registered_scheduler_not_killed(self):
        with patch.object(dispatch_worker, 'dsh_command', command), patch.dict(os.environ, START_DELAY='15'), \
                patch.object(auto, '_SDK_START_TIMEOUT', 1.5):
            with self.assertRaisesRegex(ValueError, 'timeout during cold start'):
                auto.resident()
        proc, = list(self.home.glob('launched-*'))
        self.assertFalse(routing.worker_alive(int(proc.name.split('-')[1])))
        with auto.ledger(True) as db:
            db.execute("INSERT INTO scheduler_hosts VALUES('sdk','other',?,0,'storage')", (os.getpid(),))
        with patch.object(auto, '_SDK_START_TIMEOUT', .15), patch.object(auto.subprocess, 'Popen') as start:
            with self.assertRaisesRegex(ValueError, 'existing scheduler'):
                auto.resident()
            start.assert_not_called()

    def test_partial_descriptor_retried_and_identity_error_fails_closed(self):
        path = self.home/'sdk-bridge.json'
        path.write_bytes(b'{')
        path.chmod(0o600)
        complete = json.dumps(dict(automation=2, version=1, role='sdk', instance='real', port=3, key='a'*64)).encode()
        with patch.object(Path, 'read_bytes', side_effect=[b'{', complete]), \
                patch.object(auto.dsh_native, 'connect', side_effect=ValueError('identity mismatch')), \
                patch.object(auto.subprocess, 'Popen') as start:
            with self.assertRaisesRegex(ValueError, 'identity changed'):
                auto.resident()
            start.assert_not_called()


class TerminalEvents(unittest.TestCase):
    def setUp(self):
        c = self.case = fixtures.EventFollowupTests()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.owner = c.owner
        self.folder = c.brain / c.owner
        self.send = (c.owner, str(c.agentapi), c.journal)
        self.idle = {}

    def finish(self, did, status, *, owner=None, cancelled=False, reply=""):
        if did != "first":
            self.case.add_job(did, owner or self.owner)
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_watches(dispatch,owner) VALUES(?,?)", (did, owner or self.owner))
            db.execute("UPDATE jobs SET status=?, cancel_requested=?, trace=? WHERE id=?",
                       (status, cancelled, json.dumps(dict(final_message=reply)), did))

    def process(self, *, idle=False):
        if idle:
            self.case.set_host("CASCADE_RUN_STATUS_IDLE")
            self.idle[self.owner] = time.monotonic()-1
        events.process_owner(self.owner, self.idle, *self.send[1:])

    def stage(self):
        with routing.connection(True) as db:
            events.stage(db, self.owner, self.folder)

    def confirm(self, did, tool="get_dispatch_status", *, owner=None, attempt="try", wrapped=True,
                part=False, error=False, status="failed", missing=False, server=None, panel_error=False):
        owner = owner or self.owner
        args = dict(conversation_id=owner, dispatch_id=did)
        if part:
            args.update(final_message_offset=0, final_message_limit=2)
        server = server or hook.ROOT.name + "_monitor"
        call = (dict(name='call_mcp_tool', args=dict(ToolName=tool, ServerName=server, Arguments=json.dumps(args)))
                if wrapped else dict(name='mcp_'+server+'_'+tool, args=args))
        result = dict(conversation_id=owner, status=status, attempt_id=attempt, dispatch_id=did)
        if tool != 'get_dispatch_status':
            result = dict(conversation_id=owner, dispatch_receipt=result)
        if panel_error:
            result["dashboard_error"] = "readback"
        event = dict(hookEventName="PostToolUse", toolCall=call, conversationId=owner, error=error,
                     artifactDirectoryPath=str(self.case.brain/owner))
        if not missing:
            event["toolResult"] = dict(structuredContent=result)
        hook.deliver(event)

    def test_six_minutes_busy_archives_fifteen_only_one_wake_and_one_index(self):
        self.case.set_host("CASCADE_RUN_STATUS_RUNNING")
        for i in range(15):
            self.finish("j"+str(i), "failed" if i<5 else "aborted" if i<14 else "completed", cancelled=5<=i<14)
        self.process()
        self.assertEqual(self.case.journal_entries(), [])
        for i in range(15):
            did = "j"+str(i)
            self.assertEqual(json.loads((self.folder/hook.receipt_filename(did)).read_bytes())["dispatch_id"], did)
        with routing.connection(True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox").fetchone()[0], 6)
            db.execute("UPDATE event_terminals SET ready=ready-360000")
        self.process(idle=True)
        self.process(idle=True)
        message, = self.case.journal_entries()
        path, = self.folder.glob("monitor-batch-*.json")
        self.assertIn(path.name, message["content"])
        index=json.loads(path.read_bytes())
        self.assertEqual(index["counts"], dict(aborted=9, failed=5, completed=1))
        self.assertEqual({r['dispatch_id'] for r in index["results"]}, {"j"+str(i) for i in range(15)})
        self.assertEqual(sum(r['requested_abort'] for r in index["results"]), 9)
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_confirmations").fetchone()[0], 6)
            self.assertIsNone(db.execute("SELECT 1 FROM event_outbox").fetchone())

    def test_real_user_cancel_and_tool_reads_silent_before_and_after_stage(self):
        self.finish("first","pending")
        routing.cancel_pending(self.owner, "first")
        tools = ["get_dispatch_status", "open_codex_monitor", "continue_monitor_dispatch"]
        for name in tools:
            self.finish(name,"failed")
        self.confirm(tools[0])
        self.confirm(tools[1], tools[1], wrapped=False)
        self.stage()
        self.confirm(tools[2], tools[2])
        self.process(idle=True)
        self.assertFalse(self.case.journal_entries())
        for name in tools+["first"]:
            path = self.folder/hook.receipt_filename(name)
            body = json.loads(path.read_bytes())
            self.assertEqual(hook.terminal_notice(name,body,path),{})
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_tool_reads").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM event_archives").fetchone()[0],4)
            self.assertEqual(db.execute("SELECT outcome FROM monitor_stop_requests").fetchone()[0],"aborted")
            self.assertIsNone(db.execute("SELECT 1 FROM event_outbox").fetchone())

    def test_native_and_wrapped_host_json_result_quiet_only_the_read_failure(self):
        for did in ('first', 'native', 'packed', 'twice', 'unread'):
            self.finish(did, 'failed')
        self.stage()
        server = hook.ROOT.name + '_monitor'
        for did in ('first', 'native', 'packed', 'twice'):
            params = dict(conversation_id=self.owner, dispatch_id=did)
            call = (dict(name='call_mcp_tool', args=dict(ServerName=server, ToolName='get_dispatch_status',
                                                         Arguments=json.dumps(json.dumps(params)) if did == 'twice' else params))
                    if did != 'native' else
                    dict(name='mcp_'+server+'_get_dispatch_status', args=dict(params, toolSummary='Read progress')))
            if did == "packed":
                call = dict(name="mcp_"+server+"_get_dispatch_status",
                            args=dict(Arguments=json.dumps(params), toolSummary="Read progress"))
            reply = dict(params, status='failed', interaction_state='failed', attempt_id='try', pending_questions=[])
            hook.deliver(dict(hookEventName='PostToolUse', toolCall=call, conversationId=self.owner, error='',
                              artifactDirectoryPath=str(self.folder), result=json.dumps(reply)))
        with routing.connection() as db:
            self.assertEqual({r[0] for r in db.execute('SELECT dispatch FROM event_tool_reads')}, {'first', 'native', 'packed', 'twice'})
            self.assertEqual([r[0] for r in db.execute('SELECT dispatch FROM event_outbox')], ['unread'])

    def test_initial_timer_receipt_precedes_first_read_without_arming_or_acknowledging(self):
        server = hook.ROOT.name + "_monitor"
        event = dict(hookEventName="PostToolUse", conversationId=self.owner,
                     artifactDirectoryPath=str(self.folder), result="Dispatch started")
        path = self.folder / hook.receipt_filename("first")
        args = dict(dispatch_id="first", prompt="timer-prompt-must-not-appear", conversation_id=self.owner)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET prompt=? WHERE id='first'", (args["prompt"],))
        name = "mcp_" + server + "_open_codex_monitor"
        event["toolCall"] = dict(name=name, args=dict(Arguments=json.dumps(args), toolSummary="start"))
        hook.deliver(dict(event, error="not submitted"))
        hook.deliver(dict(event, toolCall=dict(name=name, args=dict(args, conversation_id="case-b"))))
        hook.deliver(dict(event, toolCall=dict(name="mcp_other_open_codex_monitor", args=args)))
        hook.deliver(dict(event, result=dict(followup_mode="event")))
        self.assertFalse(path.exists())
        hook.deliver(event)
        receipt = json.loads(path.read_bytes())
        self.assertEqual((receipt["dispatch_id"], receipt["status"]), ("first", "pending"))
        self.assertNotIn("prompt", receipt)
        self.assertNotIn(args["prompt"], path.read_text(encoding="utf8"))
        self.assertFalse((self.folder / ".monitor-followup").exists())
        path.write_bytes(b'{"dispatch_id":"first","status":"completed"}')
        hook.deliver(event)
        self.assertEqual(json.loads(path.read_bytes())["status"], "completed")
        self.case.add_job("next", parent="first")
        continuation = dict(ServerName=server, ToolName="continue_monitor_dispatch",
                            Arguments=dict(parent_dispatch_id="first", dispatch_id="next", reply="continue"))
        hook.deliver(dict(event, toolCall=dict(name="call_mcp_tool", args=continuation)))
        self.assertTrue((self.folder / hook.receipt_filename("next")).is_file())
        self.case.add_job("other", owner="case-b")
        hook.deliver(dict(event, toolCall=dict(name=name, args=dict(args, dispatch_id="other"))))
        self.assertFalse((self.folder / hook.receipt_filename("other")).exists())
        self.finish("watched", "running")
        hook.deliver(dict(event, toolCall=dict(name=name, args=dict(args, dispatch_id="watched"))))
        self.assertFalse((self.folder / hook.receipt_filename("watched")).exists())

    def test_missing_mismatched_and_partial_results_cannot_swallow_failed_dispatch(self):
        self.finish("first","failed", cancelled=True)
        (self.case.brain/"case-b").mkdir()
        for args in (dict(owner="case-b"), dict(error=True), dict(missing=True), dict(status="running"),
                     dict(attempt="old"), dict(part=True), dict(server="other_monitor"), dict(panel_error=True)):
            self.confirm("first", **args)
        import dispatch_status
        self.assertEqual(dispatch_status.summary(self.owner,"first")["status"],"failed")
        self.stage()
        with routing.connection() as db:
            self.assertIsNone(db.execute("SELECT * FROM event_tool_reads").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox").fetchone()[0],1)
        self.confirm("first")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET attempt_id='retry', status='running' WHERE id='first'")
            db.execute("UPDATE jobs SET status='failed' WHERE id='first'")
        self.stage()
        self.confirm("first")  # delayed confirmation from attempt 'try'
        events.deliver_one(*self.send)
        message, = self.case.journal_entries()
        self.assertIn("Dispatch first is failed.",message['content'])

    def test_wait_window_old_queue_new_dirty_and_per_chat_isolation(self):
        self.finish("first","failed")
        self.stage()
        with routing.connection(True) as db:
            db.execute("DELETE FROM event_terminals")  # legacy pending row
            db.execute("DELETE FROM event_archives")
            db.execute("UPDATE event_watches SET dirty=1")
        self.finish("other","completed",owner="case-b")
        self.finish("late","aborted")
        self.process(idle=True)
        msg,=self.case.journal_entries()
        self.assertIn("1 failed",msg["content"])
        index=json.loads(next(self.folder.glob("monitor-batch-*.json")).read_bytes())
        self.assertEqual({r["dispatch_id"] for r in index["results"]},{"first","late"})
        self.assertFalse((self.folder/hook.receipt_filename("other")).exists())

    def test_priority_question_bypasses_collection_window(self):
        self.finish("first","completed")
        self.stage()
        self.finish("decision","running")
        routing.record_question(self.owner, "decision", "ask", attempt_id="try", kind="user_input",
            source="codex_rpc", source_event_key="ask", reply_route="live_rpc",
            payload={"questions":[{"id":"k","question":"Continue?","allow_free_text":True}]})
        self.process(idle=True)
        msg,=self.case.journal_entries()
        self.assertIn("awaiting_user",msg["content"])
        self.assertNotIn("first",msg["content"])
        self.process(idle=True)
        self.assertEqual(len(self.case.journal_entries()),1)
        with routing.connection(True) as db:
            db.execute("UPDATE event_terminals SET ready=ready-11000")
        self.finish("recent","failed")
        self.process(idle=True)
        self.assertEqual(len(self.case.journal_entries()),2)

    def test_crash_and_late_confirmation_do_not_split_accepted_batch(self):
        import dispatch_status
        self.finish("first","failed")
        self.finish("second","completed")
        revision = dispatch_status.summary(self.owner,"first")["revision"]
        self.stage()
        self.assertEqual(dispatch_status.summary(self.owner,"first")["terminal_delivery"]["state"],"queued")
        with patch.object(hook,"save",side_effect=OSError("locked index")):
            with self.assertRaises(OSError):
                events.deliver_one(*self.send)
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT sum(attempted_ms) FROM event_outbox").fetchone()[0],0)
        with patch.object(events,"acknowledge",side_effect=RuntimeError("crash")):
            with self.assertRaisesRegex(RuntimeError,"crash"):
                events.deliver_one(*self.send)
        self.confirm("first")
        sending = dispatch_status.summary(self.owner,"first")["terminal_delivery"]
        self.assertEqual(sending["state"], "confirming")
        self.assertTrue(sending["batch"])
        self.finish("third","failed")
        self.stage()
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox WHERE attempted_ms<>0").fetchone()[0],2)
        events.deliver_one(*self.send)
        events.deliver_one(*self.send)
        self.assertEqual(len(self.case.journal_entries()),2)
        after = dispatch_status.summary(self.owner,"first")
        self.assertEqual(after["revision"],revision)
        self.assertEqual(after["terminal_delivery"],dict(sending,state="delivered"))
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_confirmations").fetchone()[0],3)
            self.assertIsNone(db.execute("SELECT * FROM event_outbox").fetchone())

    def test_failed_receipt_write_leaves_tool_confirmation_but_watch_retryable(self):
        self.finish("first","failed")
        with patch.object(hook,"save_receipt",side_effect=OSError("locked")):
            self.confirm("first")
            with self.assertRaises(OSError):
                self.stage()
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT delivered FROM event_watches").fetchone()[0],"")
        self.stage()
        self.assertTrue((self.folder/hook.receipt_filename("first")).is_file())
        self.assertFalse(events.deliver_one(*self.send))
        import dispatch_status
        self.assertEqual(dispatch_status.summary(self.owner,"first")["terminal_delivery"]["state"], "tool_read")

    def test_cancellation_cannot_hide_actual_completion_or_failure(self):
        for did,status in (("delivered","completed"),("failure","failed")):
            self.finish(did,"running",cancelled=True)
            with routing.connection(True) as db:
                routing.record_stop_request(db,did,'panel')
            dispatch_worker.save(dict(id=did,attempt_id='try',conversation=self.owner),dict(events=[]),status)
        self.stage()
        events.deliver_one(*self.send)
        msg,=self.case.journal_entries()
        self.assertIn("1 completed, 1 failed",msg["content"])
        with routing.connection() as db:
            self.assertEqual(dict(db.execute("SELECT dispatch,outcome FROM monitor_stop_requests")),
                             dict(delivered="completed",failure="failed"))

    def test_long_batch_with_full_text_and_individual_cleanup(self):
        self.finish("first","completed",reply="详细结论"*3000)
        with routing.connection(True) as db:
            for i in range(120):
                did = "large-" + str(i) + "-" + "x"*100
                db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,executor,resume,
                    attempt_id,status,created,updated) VALUES (?,?,'test',?,'read-only','low','codex','',
                    'try','failed',1,1)""",(did,self.owner,str(self.case.root)))
                db.execute("INSERT INTO event_watches(dispatch,owner) VALUES(?,?)", (did,self.owner))
        self.stage()
        events.deliver_one(*self.send)
        msg, = self.case.journal_entries()
        self.assertLess(len(msg['content']),600)
        path, = self.folder.glob("monitor-batch-*.json")
        self.assertEqual(len(json.loads(path.read_bytes())['results']),121)
        text = self.folder/hook.full_message_filename("first")
        self.assertEqual(text.read_text(encoding='utf-8'),"详细结论"*3000)
        with routing.connection(True) as db:
            hook.remove_receipts(db,{"first":SimpleNamespace(owner=self.owner)})
            db.execute("DELETE FROM jobs WHERE id='first'")
            self.assertEqual(db.execute("SELECT sum(attempts) FROM event_archives").fetchone()[0],120)
        self.assertFalse(text.exists())
        rest = json.loads(path.read_bytes())
        self.assertEqual(len(rest['results']),120)
        self.assertEqual(rest['counts']['completed'],0)

    def test_unknown_batch_waits_for_journal_but_new_results_can_be_sent(self):
        self.finish("first","failed")
        self.finish("second","completed")
        self.stage()
        with patch.object(events, "send_agentapi", side_effect=OSError("host disconnected")):
            with self.assertRaises(OSError):
                events.deliver_one(*self.send)
        self.finish("fresh","completed")
        self.stage()
        with routing.connection(True) as db:
            db.execute("UPDATE event_terminals SET ready=ready-11000")
        self.process(idle=True)
        msg, = self.case.journal_entries()
        self.assertIn("Dispatch fresh is completed", msg["content"])
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox WHERE attempted_ms<>0").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(DISTINCT batch) FROM event_terminals").fetchone()[0],1)


if __name__ == '__main__':
    if sys.argv[1:2] == ['sdk']:
        child()
    elif sys.argv[1:2] == ['client']:
        client()
    else:
        unittest.main()
