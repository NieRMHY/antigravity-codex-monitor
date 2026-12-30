from contextlib import closing
import json
import os
import shutil
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import event_followup as events
import followup_hook
import routing


class EventFollowupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = patch.dict(os.environ, HOME=temp.name, USERPROFILE=temp.name, CODEX_HOME=temp.name, DSH_HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ANTIGRAVITY_AGENTAPI_EXE", None)
        self.owner = "case-a"
        self.brain = self.root / ".gemini/antigravity/brain"
        (self.brain / self.owner).mkdir(parents=True)
        self.host = self.brain.parent / "conversation_summaries.db"
        with closing(sqlite3.connect(self.host)) as db, db:
            db.execute("CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY,status TEXT)")
            db.execute("INSERT INTO conversation_summaries VALUES (?,?)", (self.owner, "CASCADE_RUN_STATUS_IDLE"))
        self.add_job("first")
        self.journal = self.root / "events"
        self.journal.mkdir()
        script = self.root / "fake_host.py"
        script.write_text("""import json, os, sys, uuid
from pathlib import Path
command, owner, prompt = sys.argv[1:]
assert command == 'send-message'
payload = {'sendMessage': {'recipientId': owner, 'content': prompt}}
journal = Path(__file__).parent / 'events'
record = journal / uuid.uuid4().hex
record.write_text(json.dumps({'error':'', 'payload':payload}))
os.replace(record, record.with_suffix('.json'))
print(json.dumps({'response':payload}))
""")
        self.agentapi = self.root / ("agentapi.cmd" if os.name == "nt" else "agentapi")
        if os.name == "nt":
            self.agentapi.write_text(f'@echo off\n"{sys.executable}" "{script}" %*\n')
        else:
            import shlex
            self.agentapi.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(script)]) + ' "$@"\n')
            self.agentapi.chmod(0o755)
        self.plugin = Path(events.__file__).parent
        self.env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                        ANTIGRAVITY_EXECUTABLE_DATA_DIR=str(self.root / "data"), PYTHONPATH=str(self.plugin))
        with routing.connection(True) as db:
            events.install_schema(db)

    def add_job(self, did, owner=None, parent=""):
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,parent_dispatch_id,prompt,cwd,mode,effort,executor,resume,
                attempt_id,status,created,updated) VALUES (?,?,?,'test',?,'read-only','low','codex','','try','pending',1,1)""",
                       (did, owner or self.owner, parent, str(self.root)))

    def set_host(self, status):
        with closing(sqlite3.connect(self.host)) as db, db:
            db.execute("UPDATE conversation_summaries SET status=?", (status,))

    def eventually(self, check, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if value := check():
                return value
            time.sleep(.04)
        self.fail("Expected sidecar transition did not arrive")

    def launch(self, crash=False):
        args = [sys.executable, str(self.plugin / "event_followup.py")]
        if crash:
            # Keep the injected crash in this generation even when an
            # unrelated development build changes during the coalescing window.
            args = [sys.executable, "-c", "import os,event_followup as e; from pathlib import Path; "
                    "e._listener_generation=lambda build:None; e.acknowledge=lambda key:os._exit(33); "
                    "e.serve(e.shutil.which('agentapi'),Path(os.environ['ANTIGRAVITY_EXECUTABLE_DATA_DIR']).parent/'events')"]
        p = subprocess.Popen(args, env=self.env)
        def close():
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        self.addCleanup(close)
        def ready():
            if p.poll() is not None:
                self.fail(f"sidecar exited {p.returncode}")
            with routing.connection() as db:
                return db.execute("SELECT 1 FROM event_listeners WHERE pid=?", (p.pid,)).fetchone()
        self.eventually(ready)
        return p

    def journal_entries(self):
        return [json.loads(p.read_bytes())["payload"]["sendMessage"] for p in self.journal.glob("*.json")]

    def test_agentapi_host_override_and_explicit_commands(self):
        with patch.object(shutil, "which", return_value=None):
            self.assertIsNone(events.agentapi_command())
            with patch.dict(os.environ, ANTIGRAVITY_AGENTAPI_EXE=sys.executable):
                self.assertEqual(events.agentapi_command(), [sys.executable, "agentapi"])
                self.assertEqual(events.agentapi_command(str(self.agentapi)), [sys.executable, "agentapi"])
                self.assertEqual(events.agentapi_command(("custom", "arg")), ["custom", "arg"])
            with patch.dict(os.environ, ANTIGRAVITY_AGENTAPI_EXE=str(self.root/"missing.exe")):
                self.assertEqual(events.agentapi_command(str(self.agentapi)), [str(self.agentapi)])

    @unittest.skipUnless(os.name == "nt", "Windows batch forwarding")
    def test_utf8_agentapi_shim_and_custom_wrapper(self):
        exe = self.root / "中文 用户" / "language_server.exe"
        exe.parent.mkdir()
        exe.touch()
        for suffix, encoding in [(".BAT", "utf-8"), (".cmd", "utf-8-sig")]:
            shim = self.root / ("agentapi" + suffix)
            shim.write_text(f'@echo off\n"{exe}" agentapi %*\n', encoding=encoding)
            with patch.object(shutil, "which", return_value=str(shim)):
                self.assertEqual(events.agentapi_command(), [str(exe), "agentapi"])
            shim.write_text(f'@echo off\nset CUSTOM=1\n"{exe}" agentapi %*\n', encoding=encoding)
            self.assertEqual(events.agentapi_command(shim), [str(shim)])

    def test_agentapi_diagnostic_redacts_credentials(self):
        response = subprocess.CompletedProcess([], 1, b"", b"Authorization: Bearer sensitive")
        self.assertEqual(events.agentapi_diagnostic(response), "agentapi exited 1: [redacted]")

    def test_failed_agentapi_keeps_outbox_and_reports_bounded_stderr(self):
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',1,?)", (os.getpid(),))
            db.execute("UPDATE jobs SET status='completed' WHERE id='first'")
        events.register(self.owner, "first")
        with routing.connection(True) as db:
            events.stage(db, self.owner, self.brain / self.owner)
        failure = subprocess.CompletedProcess([], 1, b"", ("路径错误\n" + "x"*1000).encode())
        with patch.object(events.subprocess, "run", return_value=failure) as call:
            with self.assertRaisesRegex(RuntimeError, "agentapi exited 1: 路径错误") as error:
                events.deliver_one(self.owner, ["native", "agentapi"], self.journal)
            self.assertEqual(call.call_args.args[0][:4], ["native", "agentapi", "send-message", self.owner])
            self.assertLess(len(str(error.exception)), 510)
            self.assertNotIn("\n", str(error.exception))
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox").fetchone()[0], 1)

    def test_duplicate_sidecar_exits_cleanly_without_replacing_listener(self):
        owner = self.launch()
        other = subprocess.run([sys.executable, str(self.plugin / "event_followup.py")],
                               env=self.env, capture_output=True, timeout=10)
        self.assertEqual(other.returncode, 0, other.stderr)
        self.assertIsNone(owner.poll())
        with routing.connection() as db:
            rows = db.execute("SELECT pid FROM event_listeners WHERE owner='*'").fetchall()
            self.assertEqual([row[0] for row in rows], [owner.pid])

    def test_sidecar_loads_updated_dependency_in_place_once_and_preserves_queued_event(self):
        import updates
        import py_compile
        target = self.root / 'plugin'
        shutil.copytree(self.plugin, target, ignore=shutil.ignore_patterns('__pycache__'))
        self.plugin = target
        self.env['PYTHONPATH'] = str(target)
        self.set_host("CASCADE_RUN_STATUS_RUNNING")
        loader = target / 'monitor_source.py'
        source, old_time = loader.read_bytes(), loader.stat()
        loader.write_bytes(b"raise RuntimeError('stale bootstrap')".ljust(len(source)))
        os.utime(loader, ns=(old_time.st_atime_ns, old_time.st_mtime_ns))
        py_compile.compile(str(loader), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        loader.write_bytes(source)
        os.utime(loader, ns=(old_time.st_atime_ns, old_time.st_mtime_ns))
        entry = target / 'followup_hook.py'
        marker = self.root / 'module-reloaded'
        original = entry.read_bytes() + f"\nPath({str(marker)!r}).write_text('before')\n".encode()
        entry.write_bytes(original)
        py_compile.compile(str(entry), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        stamp = entry.stat()
        proc = self.launch()
        first = updates.runtime_build(target)
        self.eventually(lambda: events.listener_status().get("loaded_build") == first)
        self.assertTrue(events.register(self.owner, "first"))
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='aborted' WHERE id='first'")
        self.assertEqual(marker.read_text(), 'before')
        with updates.install_lock(target):
            entry.write_bytes(original.replace(b"'before'", b"'loaded'"))
            os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(entry.stat().st_size, stamp.st_size)
            second = updates.runtime_build(target)
            self.assertNotEqual(first, second)
            time.sleep(3.6)
            self.assertEqual(events.listener_status()["loaded_build"], first)
            self.assertEqual(marker.read_text(), 'before')
        self.eventually(lambda: events.listener_status().get("loaded_build") == second)
        self.assertEqual(marker.read_text(), 'loaded')
        self.assertEqual(events.listener_status()["pid"], proc.pid)
        self.assertFalse(self.journal_entries())
        self.set_host("CASCADE_RUN_STATUS_IDLE")
        self.eventually(self.journal_entries)
        entry.write_bytes(original)
        os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.eventually(lambda: events.listener_status().get("loaded_build") == first)
        self.assertEqual(marker.read_text(), 'before')
        self.assertIsNone(proc.poll())
        self.assertEqual(len(self.journal_entries()), 1)
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox").fetchone()[0], 0)

    def test_listener_status_does_not_trust_stale_or_unrelated_pid(self):
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',12345,?)", (os.getpid(),))
        for pid, port in ((os.getpid()+1, 12345), (os.getpid(), 23456)):
            followup_hook.save(self.root / '.monitor-listener.json', dict(pid=pid,port=port,build='f'*24))
            self.assertEqual(events.listener_status()["state"], "unconfirmed")

    def test_retained_server_arms_only_the_requested_conversation_and_dispatch(self):
        self.launch()
        self.assertTrue(events.arm_upgrade_call(self.owner, "from-old"))
        self.add_job("unrelated")
        self.add_job("from-old")
        with routing.connection() as db:
            self.assertTrue(events.watched(db, "from-old"))
            self.assertFalse(events.watched(db, "unrelated"))
        schedule = {"hookEventName":"PreToolUse", "conversationId":self.owner,
                    "artifactDirectoryPath":str(self.brain/self.owner),
                    "toolCall":{"name":"schedule","args":{"DurationSeconds":30,"Prompt":"Monitor-Dispatch: from-old"}}}
        self.assertEqual(followup_hook.deliver(schedule)["decision"], "deny")
        schedule["toolCall"]["args"]["Prompt"] = "Monitor-Dispatch: unrelated"
        self.assertEqual(followup_hook.deliver(schedule)["decision"], "allow")
        self.assertEqual(events.upgrade_notices("other"), [])
        self.assertEqual(len(events.upgrade_notices(self.owner)), 1)
        self.assertEqual(events.upgrade_notices(self.owner), [])
        with patch.object(routing, "executable", return_value="executor"):
            self.assertTrue(events.arm_upgrade_call(self.owner, "from-new"))
            routing.prepare(self.owner, "from-new", "test", str(self.root), followup_mode="timer")
        with routing.connection() as db:
            self.assertFalse(events.watched(db, "from-new"))

    def test_persistent_sidecar_routes_after_idle_and_inherits_child(self):
        self.set_host("CASCADE_RUN_STATUS_RUNNING")
        self.launch()
        self.assertTrue(events.register(self.owner, "first"))
        self.add_job("unrelated", "case-b")
        routing.cancel_pending("case-b", "unrelated")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='aborted' WHERE id='first'")
        time.sleep(1)
        self.assertFalse(self.journal_entries())
        self.set_host("CASCADE_RUN_STATUS_IDLE")
        self.eventually(self.journal_entries)
        self.add_job("child", parent="first")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id='child'")
        self.eventually(lambda: len(self.journal_entries()) == 2)
        for dispatch, state in (("first", "aborted"), ("child", "failed")):
            prompt, = [m["content"] for m in self.journal_entries()
                       if m["recipientId"] == self.owner and f"Dispatch {dispatch} is {state}." in m["content"]]
            filename = followup_hook.receipt_filename(dispatch)
            self.assertIn(filename, prompt)
            self.assertEqual(json.loads((self.brain/self.owner/filename).read_bytes())["status"], state)

    def test_reconcile_crash_between_host_acceptance_and_local_confirmation(self):
        p = self.launch(crash=True)
        events.register(self.owner, "first")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='aborted' WHERE id='first'")
        self.assertEqual(p.wait(timeout=16), 33)
        sent, = self.journal_entries()
        with routing.connection() as db:
            row, = db.execute("SELECT * FROM event_outbox")
            self.assertGreater(row["attempted_ms"], 0)
            self.assertIn(row["id"], sent["content"])
        self.assertFalse(events.accepted(self.journal, "other-chat", sent["content"]))
        p = self.launch()
        def confirmed():
            with routing.connection() as db:
                return db.execute("SELECT count(*) FROM event_confirmations").fetchone()[0]
        self.eventually(confirmed)
        p.kill()
        p.wait(timeout=5)
        self.launch()
        self.assertEqual(events.switch(self.owner, "first", "timer")["followup_mode"], "timer")
        self.assertTrue(events.register(self.owner, "first"))
        def consumed():
            with routing.connection() as db:
                return db.execute("SELECT dirty=0 FROM event_watches").fetchone()[0]
        self.eventually(consumed)
        self.assertEqual(self.journal_entries(), [sent])

    def test_question_reply_and_completion_after_more_than_twenty_changes(self):
        # Exercise the same durable staging and host command without 25 idle grace periods.
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',1,?)", (os.getpid(),))
            db.execute("UPDATE jobs SET status='running' WHERE id='first'")
        events.register(self.owner, "first")
        for i in range(25):
            qid = "q" + str(i)
            routing.record_question(self.owner, "first", qid, attempt_id="try", kind="user_input",
                                    source="codex_rpc", source_event_key=qid, reply_route="live_rpc",
                                    payload={"questions":[{"id":"k","question":"Continue?","allow_free_text":True}]})
            with routing.connection(True) as db:
                events.stage(db, self.owner, self.brain / self.owner)
            events.deliver_one(self.owner, str(self.agentapi), self.journal)
            routing.submit_question_reply(self.owner, "first", qid, "r"+qid, {"k":"yes"}, attempt_id="try")
            routing.claim_pending_reply("first", "try")
            routing.mark_reply_delivered("r"+qid)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed' WHERE id='first'")
            events.stage(db, self.owner, self.brain / self.owner)
        events.deliver_one(self.owner, str(self.agentapi), self.journal)
        messages = {m["content"] for m in self.journal_entries()}
        self.assertEqual(len(messages), 26)
        self.assertEqual(sum("awaiting_user" in m for m in messages), 25)
        self.assertEqual(sum("completed" in m for m in messages), 1)

    @patch.object(routing, "executable", return_value="test-executor")
    def test_auto_submission_chooses_once_and_reports_actual_method(self, _executable):
        import server
        def submit(dispatch, **options):
            result = server.open_codex_monitor(conversation_id=self.owner, prompt="check", dispatch_id=dispatch,
                                               cwd=str(self.root), **options)
            response = result.model_dump(by_alias=True)
            self.assertFalse(response["isError"], response["content"])
            return response["structuredContent"]

        os.environ.pop("ANTIGRAVITY_MONITOR_FOLLOWUP_MODE", None)
        routing.cancel_pending(self.owner, "first")
        initial = submit("fallback")
        self.assertEqual(initial["followup_mode"], "timer")
        self.assertEqual(initial["pending_choice"]["followup_mode"], "timer")
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',1,?)", (os.getpid(),))
        self.assertEqual(submit("fallback")["followup_mode"], "timer")
        self.assertEqual(submit("ready")["followup_mode"], "event")
        self.assertEqual(submit("forced", followup_mode="timer")["followup_mode"], "timer")
        with patch.dict(os.environ, ANTIGRAVITY_MONITOR_FOLLOWUP_MODE="timer"):
            self.assertEqual(submit("policy")["followup_mode"], "timer")
            self.assertEqual(submit("override", followup_mode="auto")["followup_mode"], "event")
        self.assertEqual(events.switch(self.owner, "fallback", "auto")["followup_mode"], "event")
        with routing.connection() as db:
            modes = dict(db.execute(f"SELECT id, {routing.followup_mode_column(db)} FROM jobs"))
        self.assertEqual(modes["ready"], "event")
        self.assertEqual(modes["forced"], "timer")
        with routing.connection(True) as db:
            db.execute("DELETE FROM event_listeners")
            db.execute("UPDATE jobs SET executor='codex', status='completed', started=1, trace=? WHERE id='ready'",
                       (json.dumps({"session_id":"native-ready","workdir":str(self.root)}),))
        result = server.open_codex_monitor(conversation_id=self.owner, dispatch_id="ready")
        panel = result.model_dump(by_alias=True)["structuredContent"]
        turn, = [t for session in panel["sessions"] for t in session["turns"] if t.get("dispatch_id") == "ready"]
        self.assertEqual(turn["followup_mode"], "event")
        with patch.object(routing, "start_job"):
            routing.continue_dispatch(self.owner, "ready", "child", "continue")
        with routing.connection() as db:
            self.assertFalse(events.watched(db, "child"))
            self.assertTrue(events.watched(db, "ready"))

    def test_first_dispatch_waits_for_delayed_sidecar_without_blocking_registration(self):
        folder = self.root / ".gemini/config/plugins" / "antigravity-codex-monitor"
        folder.mkdir(parents=True)
        (folder.parent.parent / "config.json").write_text(json.dumps({
            "sidecars": {folder.name + "/followup": {"enabled": True}}}))
        waiting = threading.Event()
        original = events.listener_ready
        def observe(db):
            value = original(db)
            if not value:
                waiting.set()
            return value
        def start_listener():
            if waiting.wait(5):
                with routing.connection(True) as db:
                    db.execute("INSERT INTO event_listeners VALUES ('*',1,?)", (os.getpid(),))
        worker = threading.Thread(target=start_listener)
        worker.start()
        try:
            with patch.object(events, "__file__", str(folder/"event_followup.py")), \
                    patch.object(events, "listener_ready", side_effect=observe), \
                    patch.object(routing, "executable", return_value="test-executor"):
                receipt = routing.prepare(self.owner, "cold-first", "go", str(self.root), followup_mode="auto")
            with routing.connection() as db:
                self.assertTrue(events.watched(db, receipt["dispatch_id"]))
        finally:
            worker.join(6)

    def test_mode_switch_and_unavailable_sidecar(self):
        import server
        def switch(mode):
            result = server.open_codex_monitor(conversation_id=self.owner, dispatch_id="first", followup_mode=mode)
            return result.model_dump(by_alias=True)["structuredContent"]
        self.assertEqual(switch("event")["followup_mode"], "timer")
        listener = self.launch()
        self.assertEqual(switch("event")["followup_mode"], "event")
        self.assertEqual(switch("timer")["followup_mode"], "timer")
        self.assertEqual(switch("event")["followup_mode"], "event")
        listener.kill()
        listener.wait(timeout=5)
        self.assertEqual(switch("event")["followup_mode"], "timer")
        self.assertEqual(events.host_state("case-b"), (None, None))
        with self.assertRaises(ValueError):
            events.switch("case-b", "first", "event")
        with patch.object(followup_hook, "use_server_home"):
            followup_hook.deliver(dict(conversationId=self.owner, artifactDirectoryPath=str(self.brain/self.owner),
                hookEventName="PostToolUse", toolCall={"name":"schedule","args":{
                    "DurationSeconds":30,"Prompt":"Monitor-Dispatch: first"}}))
        with routing.connection() as db:
            self.assertFalse(events.watched(db, "first"))
        marker = self.brain / self.owner / ".monitor-followup" / (followup_hook.key("first") + ".json")
        self.assertEqual(json.loads(marker.read_bytes())["id"], "first")

