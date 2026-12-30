"""Regressions found in the v2.3.3 dispatch, question, installer and panel audits."""
from argparse import Namespace
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv
import unittest
from unittest.mock import Mock, patch

import test_continue_dispatch as continuation
import test_questions as questions
import codex_app_server
import dashboard_server
import dispatch_log
import dispatch_status
import dispatch_worker
import followup_hook
import install
import model_catalog
import routing
from scripts import supervise_codex
from question_detect import detect_text_question


class AuditedDispatches(unittest.TestCase):
    setUp = continuation.ContinueTests.setUp
    parent = continuation.ContinueTests.parent
    job = continuation.ContinueTests.job
    active = questions.QuestionTests.active
    ask = questions.QuestionTests.ask
    submit = questions.QuestionTests.submit
    form = questions.QuestionTests.form
    answers = questions.QuestionTests.answers

    def finish(self, did, status, **trace):
        job = self.job(did)
        dispatch_worker.save(job, {**json.loads(job["trace"]), **trace}, status)

    def test_reply_poll_migrates_an_old_database_before_using_queued_answers(self):
        with routing.connection(True) as db:
            db.execute("DROP TABLE queued_answers")
            db.execute("PRAGMA user_version=9")
        self.assertIsNone(routing.claim_pending_reply("unknown", "attempt"))
        with routing.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], routing.SCHEMA_VERSION)

    def test_two_forms_queue_one_continuation_at_a_time(self):
        self.active()
        self.ask(qid="one")
        self.ask(qid="two")
        self.finish("first", "completed")
        one = self.submit(qid="one", rid="r1")
        two = self.submit(qid="two", rid="r2")
        self.assertEqual((two["delivery_state"], two["child_dispatch_id"]), ("accepted", None))
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(two, self.submit(qid="two", rid="r2"))
        self.finish(one["child_dispatch_id"], "completed", session_id="native-first", workdir=str(self.cwd))
        self.assertEqual(len(self.launches), 2)
        receipt = self.submit(qid="two", rid="r2")
        self.assertEqual(self.job(receipt["child_dispatch_id"])["parent_dispatch_id"], one["child_dispatch_id"])
        self.finish(receipt["child_dispatch_id"], "completed", session_id="native-first", workdir=str(self.cwd))
        self.assertIsNotNone(self.submit(qid="two", rid="r2")["delivered_ms"])

    def test_user_stop_does_not_forward_queued_answers_to_another_child(self):
        self.active()
        self.ask(qid="one")
        self.ask(qid="two")
        self.finish("first", "completed")
        one = self.submit(qid="one", rid="r1")
        self.assertEqual(self.submit(qid="two", rid="r2")["delivery_state"], "accepted")
        did = one["child_dispatch_id"]
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?",(did,))
        self.finish(did,"aborted",session_id="native-first",workdir=str(self.cwd))
        self.assertEqual(len(self.launches),1)
        with routing.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM queued_answers").fetchone())
            self.assertEqual(db.execute("SELECT state FROM question_replies WHERE reply_id='r2'").fetchone()[0],"failed")
            self.assertFalse(db.execute("SELECT 1 FROM questions WHERE state='open'").fetchone())

    def test_early_abort_reopens_form_and_releases_native_head(self):
        self.active()
        self.ask()
        self.finish("first", "completed")
        receipt = self.submit()
        self.finish(receipt["child_dispatch_id"], "aborted")
        parent = dispatch_status.summary("chat", "first")
        self.assertEqual(parent["pending_question"]["question_id"], "form")
        self.assertEqual(parent["latest_question_reply"]["delivery_state"], "failed")
        self.assertIsNone(parent["latest_question_reply"]["delivered_ms"])
        self.assertNotEqual(self.submit(rid="retry")["child_dispatch_id"], receipt["child_dispatch_id"])

    def test_wrong_form_is_rejected_before_and_after_the_original_turn(self):
        self.active()
        self.ask()
        for status in ("running", "completed"):
            self.finish("first", status)
            with self.assertRaisesRegex(ValueError, "题目 ID"):
                self.submit(answers={"other": ["A"]})
        self.assertEqual(self.launches, [])
        self.assertEqual(dispatch_status.summary("chat", "first")["pending_question"]["question_id"], "form")

    def test_reopen_finds_old_question_without_expanding_history(self):
        self.active()
        self.ask()
        self.finish("first", "completed")
        for i in range(51):
            self.parent("new" + str(i), "dsh", "native-" + str(i))
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET updated=1 WHERE id='first'")
        state = dashboard_server.build_state(limit=50, conversation="chat")
        self.assertEqual([n["dispatch_id"] for n in state["pending_questions"]], ["first"])
        self.assertFalse(any("first" in s["dispatch_ids"] for s in state["sessions"]))
        self.assertFalse(dashboard_server.build_state(limit=1, conversation="other")["pending_questions"])

    def test_hook_killed_before_output_keeps_notification(self):
        self.active()
        self.ask()
        folder = self.root / "brain/chat"
        folder.mkdir(parents=True)
        event = dict(conversationId="chat", artifactDirectoryPath=str(folder), hookEventName="PreInvocation")
        with self.assertRaises(BrokenPipeError):
            followup_hook.deliver(event, lambda _: (_ for _ in ()).throw(BrokenPipeError()))
        self.assertEqual(len(followup_hook.deliver(event)["injectSteps"]), 1)
        self.assertEqual(followup_hook.deliver(event), {})

    def test_replay_matches_original_speed_even_after_picker_changed_it(self):
        args = ("chat", "job", "task", str(self.cwd))
        with patch.object(routing, "executable", side_effect=lambda name: name):
            routing.prepare(*args)
            routing.choose("chat", "codex", "job", codex_speed="standard")
            self.assertTrue(routing.prepare(*args)["replayed"])
            with self.assertRaisesRegex(ValueError, "dispatch_id"):
                routing.prepare(*args, codex_speed="fast")

    def test_transient_probe_failure_preserves_route(self):
        self.parent("prior", "dsh", "dsh-native")
        with routing.connection(True) as db:
            db.execute("INSERT INTO routes VALUES ('chat','dsh')")
        with patch.object(routing, "executable", side_effect=lambda name: name if name == "codex" else None), \
                patch.object(routing, "discover_executable", return_value="installed-dsh"):
            with self.assertRaisesRegex(ValueError, "暂时不可用"):
                routing.prepare("chat", "new", "task", str(self.cwd))
            self.assertEqual(routing.context_state("chat")["route_executor"], "dsh")
        self.assertFalse(self.launches)

    def test_example_then_real_question_and_bold_options(self):
        choices = "\n- **方案 A：**保留\n- **方案 B：**取消"
        for prompt in ("例如：上次使用了甲。\n\n请选择哪项？", "比如：上次使用了甲。\n请选择哪项？",
                       "你之前说过：上次使用了甲。现在请选择哪项？"):
            with self.subTest(prompt=prompt):
                result = detect_text_question(prompt + choices)
                self.assertEqual(result["options"], [dict(label="方案 A", description="保留"), dict(label="方案 B", description="取消")])
        for lead in ("例如：", "你之前说过："):
            self.assertIsNone(detect_text_question(lead + "\n\n请选择哪项？" + choices))


class StorageTests(unittest.TestCase):
    def test_exec_resume_applies_directory_and_explicit_tiers_to_the_native_thread(self):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock
        sid = "00000000-0000-4000-8000-000000000001"
        entry = dict(session_id=sid, target_root=str(Path.cwd()))
        rpc = AsyncMock()

        @asynccontextmanager
        async def connection(command, cwd):
            self.assertEqual(cwd, Path(entry["target_root"]))
            yield rpc

        with patch.object(model_catalog, "native_requests", connection):
            for speed, tier in (("inherit", "fast"), ("standard", "default"), ("fast", "fast")):
                result = {"thread": {"id": sid}}
                rpc.side_effect = [{"config": {"service_tier": "priority"}}, result] if speed == "inherit" else [result]
                supervise_codex.configure_exec_resume(["test-cli"], {**entry, "codex_speed": speed})
                rpc.assert_awaited_with(3, "thread/resume", {"threadId": sid, "serviceTier": tier})
                self.assertEqual(rpc.await_count, 2 if speed == "inherit" else 1)
                rpc.reset_mock()

    def test_stream_delta_writes_are_coalesced_with_a_final_flush(self):
        worker = Mock()
        turn = codex_app_server.Turn(Mock(stdout=io.StringIO()), {}, {"events": []}, {}, None, None, worker)
        turn.thread, turn.turn = "session", "turn"
        item = dict(type="agentMessage", id="answer", text="")
        with patch.object(codex_app_server.time, "monotonic", return_value=10) as clock:
            turn.item_event("item/started", item)
            for i in range(400):
                clock.return_value = 10 + i * .002  # 800 ms spans one intermediate flush.
                turn.handle(dict(method="item/agentMessage/delta", params=dict(
                    threadId="session", turnId="turn", itemId="answer", delta="x")))
            writes_before_completion = worker.save.call_count
            turn.item_event("item/completed", dict(item, text="x" * 400))
        self.assertEqual(writes_before_completion, 2)
        self.assertEqual(worker.save.call_count, 3)
        self.assertEqual(turn.trace["final_message"], "x" * 400)

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_reader_and_marker_tolerate_sharing_conflicts(self):
        log = Mock()
        log.read_text.side_effect = [PermissionError(), '[{"status":"completed"}]']
        marker = Mock()
        marker.unlink.side_effect = [PermissionError(), None]
        with patch.object(dispatch_log.time, "sleep"):
            self.assertEqual(dispatch_log.read(log), [{"status": "completed"}])
            dispatch_log.cleanup_marker(marker)
            marker.unlink.side_effect = PermissionError()
            dispatch_log.cleanup_marker(marker)
        self.assertEqual(log.read_text.call_count, 2)
        self.assertEqual(marker.unlink.call_count, 32)


class LocalInstallTests(unittest.TestCase):
    def test_stale_files_rollback_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target, staged = root/"target", root/"stage"
            target.mkdir()
            staged.mkdir()
            (target/install.PACKAGE_FILES).write_text('["retired.py"]')
            (target/"retired.py").write_text("old")
            (target/"__pycache__").mkdir()
            bytecode = target/"__pycache__/retired.cpython-314.pyc"
            bytecode.write_bytes(b"old bytecode")
            (staged/"current.py").write_text("new")
            with self.assertRaisesRegex(RuntimeError, "verify"):
                install.replace_locked_install(staged, target, lambda: (_ for _ in ()).throw(RuntimeError("verify")))
            self.assertTrue(bytecode.exists())
            self.assertEqual((target/"retired.py").read_text(), "old")
            self.assertFalse((target/"current.py").exists())
            (staged/"current.py").write_text("new")
            install.replace_locked_install(staged, target)
            self.assertFalse((target/"retired.py").exists() or bytecode.exists())

    @unittest.skipUnless(os.name == "nt", "Windows command parser and directory handles")
    def test_locked_uninstall_and_two_quoted_hook_paths(self):
        with tempfile.TemporaryDirectory(prefix="monitor audit ") as tmp:
            root = Path(tmp).resolve()
            target = root/"locked plugin"
            target.mkdir()
            manifest = target/"plugin.json"
            manifest.write_text(json.dumps(dict(name=install.PLUGIN_NAME, version="2.3.3")))
            (target/"data.txt").write_text("keep")
            with patch.dict(os.environ, CODEX_HOME=str(root/"history")), \
                    subprocess.Popen([sys.executable, "-c", "import sys; print('ready',flush=True);sys.stdin.readline()"],
                                     cwd=target, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as owner:
                try:
                    self.assertEqual(owner.stdout.readline().strip(), b"ready")
                    with self.assertRaisesRegex(ValueError, "占用"):
                        install.uninstall(Namespace(target_dir=target))
                    self.assertTrue(manifest.is_file())
                    self.assertEqual((target/"data.txt").read_text(), "keep")
                finally:
                    owner.stdin.close()
            venv.EnvBuilder(with_pip=False).create(root/"python with spaces")
            python = root/"python with spaces/Scripts/python.exe"
            script = target/"hook test.py"
            script.write_text("print('two spaces OK')")
            result = subprocess.run(install.hook_command([str(python), str(script)]), shell=True, cwd=root,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "two spaces OK"), result.stderr)
