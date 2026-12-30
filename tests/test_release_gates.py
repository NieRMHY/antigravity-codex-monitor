"""Release gates for interrupted installations, shared native sessions and retries."""
from contextlib import closing
import argparse
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import install
import test_continue_dispatch as continuations
import test_event_followup as notifications
import test_issue86 as projects
import test_update_recovery as upgrades
import test_v284 as profiles
import conversation_delete as deletion
import dashboard_server as dashboard
import dispatch_status
import dispatch_worker
import dsh_bridge
import dsh_context
import dsh_groups
import dsh_options
import dsh_project
import event_followup
import question_detect
import routing
import server
import state_payload
from plugin import install_recovery, updates

ROOT = Path(__file__).resolve().parents[1]


class ReleaseGates(unittest.TestCase):
    def fixture(self, cls=profiles.LocalProfile):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_english_recovery_image_is_self_contained(self):
        c = self.fixture(upgrades.RecoveryTests)
        c.interrupt("server.py")
        boot = c.target / install_recovery.BOOT_DIR
        self.assertEqual((boot / "messages.en.json").read_bytes(), (ROOT / "plugin/messages.en.json").read_bytes())
        with ZipFile(boot / "reader.zip") as z:
            for rel in updates.RUNTIME_FILES:
                self.assertTrue(z.read(rel))
        (c.home / ".codex/antigravity-monitor-language").write_text("en")
        with closing(sqlite3.connect(c.home / ".codex/antigravity-monitor.sqlite")) as db:
            db.execute("BEGIN IMMEDIATE")
            probe = "from _monitor_boot import install_recovery as r; from pathlib import Path; print(r.startup(Path.cwd()), bool(r._workers))"
            self.assertEqual(subprocess.check_output([sys.executable, "-B", "-c", probe], cwd=c.target).strip(), b"busy True")

    def test_missing_translation_does_not_change_busy_exception(self):
        with patch.object(updates, "localize", side_effect=FileNotFoundError):
            self.assertIsInstance(updates._busy("busy"), updates.TasksRunning)

    def test_repair_preserves_conflicting_bytes_outside_installation(self):
        c = self.fixture(upgrades.RecoveryTests)
        c.interrupt("server.py")
        ui = c.target / "ui/app.html"
        ui.parent.mkdir(exist_ok=True)
        ui.write_bytes(b"edited during update")
        with self.assertRaisesRegex(ValueError, "ui/app.html"):
            install_recovery.resume_locked(c.target)
        self.assertEqual(ui.read_bytes(), b"edited during update")
        c.reinstall()
        self.assertFalse(install_recovery.pending(c.target))
        backups = list((c.target.parent.parent / "plugin-backups").glob("*/conflict-*/ui/app.html"))
        self.assertEqual([p.read_bytes() for p in backups], [b"edited during update"])
        self.assertEqual(ui.read_bytes(), (ROOT / "plugin/ui/app.html").read_bytes())

    def test_runtime_inventory_and_verify_fail_closed(self):
        c = self.fixture(upgrades.RecoveryTests)
        c.reinstall()
        for name in ("dispatch_worker.py", "monitor_source.py", "ui/app.html", "scripts/dsh-steer.mjs",
                     "dispatch_notices.py", "scripts/dsh-dispatch.mjs", "terminal_events.py", "mcp_input.py",
                     *updates._RUNTIME_2814, *updates._RUNTIME_2815):
            with self.subTest(name=name):
                p = c.target / name
                before = p.read_bytes()
                p.unlink()
                manager = updates.MonitorUpdates(c.target)
                self.assertEqual(manager.runtime_state()["runtime_error"], "files")
                with self.assertRaisesRegex(ValueError, re.escape(name)):
                    install.verify(argparse.Namespace(target_dir=c.target))
                p.write_bytes(before)
                self.assertTrue(manager.runtime_state()["reload_required"])
        self.assertFalse(updates.MonitorUpdates(c.target).runtime_state()["reload_required"])

    def test_rollback_only_requires_reload_in_retained_candidate(self):
        c = self.fixture(upgrades.RecoveryTests)
        c.reinstall()
        loaded = updates.MonitorUpdates(c.target)
        manifest = c.target / "plugin.json"
        info = json.loads(manifest.read_bytes())
        for version, removed in (("2.8.14", updates._RUNTIME_2815), ("2.8.13", updates._RUNTIME_2814),
                                 ("2.8.12", updates._RUNTIME_2813)):
            with self.subTest(version=version):
                info["version"] = version
                manifest.write_text(json.dumps(info), encoding="utf8")
                for rel in removed:
                    (c.target/rel).unlink()
                after = loaded.runtime_state()
                self.assertTrue(after["reload_required"])
                self.assertNotIn("runtime_error", after)

    @unittest.skipUnless(os.name == "nt", "Windows filename semantics")
    def test_uppercase_disk_extensions_are_hashed(self):
        c = self.fixture(upgrades.RecoveryTests)
        c.reinstall()
        for rel in ("ui/app.html", "followup_hook.py"):
            p = c.target / rel
            p = p.rename(p.with_suffix(p.suffix.upper()))
            manager = updates.MonitorUpdates(c.target)
            self.assertTrue(manager.loaded_build)
            p.write_bytes(p.read_bytes() + b"\n")
            self.assertTrue(manager.runtime_state()["reload_required"])

    def test_only_installer_owned_dsh_entries_rotate(self):
        c = self.fixture(upgrades.RecoveryTests)
        for raw in (c.before.replace(b"sessionController]", b"sessionController, other]"),
                    c.before.replace(b"/desktop-bridge/", b"/alternate/")):
            c.overlay.write_bytes(raw)
            self.assertFalse(c.reinstall()["dsh_desktop_groups"])
            self.assertEqual(c.overlay.read_bytes(), raw)

    def test_preparation_does_not_overwrite_concurrent_policy(self):
        c = self.fixture(upgrades.RecoveryTests)
        real = install_recovery.install
        def changed(*args):
            c.policy.write_text('{"summary_length":55}')
            return real(*args)
        with patch.object(install_recovery, "install", changed):
            c.reinstall()
        self.assertEqual(json.loads(c.policy.read_bytes())["summary_length"], 55)

    def test_failed_manifest_reverts_only_new_sidecar_setting(self):
        c = self.fixture(upgrades.RecoveryTests)
        c.host_config.write_text('{"other":true}')
        c.config.write_bytes(c.config.read_bytes().replace(b"timer", b"auto"))
        original = install_recovery._write
        def fail(path, data, *args, **kwargs):
            if path == c.manifest and (ROOT / "plugin/plugin.json").read_bytes() == data:
                config = json.loads(c.host_config.read_bytes())
                self.assertTrue(config["sidecars"][c.target.name + "/followup"]["enabled"])
                config["another_window"] = 42
                c.host_config.write_text(json.dumps(config))
                raise PermissionError("fault")
            original(path, data, *args, **kwargs)
        with patch.object(install_recovery, "_write", fail), self.assertRaises(PermissionError):
            c.reinstall()
        self.assertEqual(json.loads(c.host_config.read_bytes()), dict(other=True, another_window=42))
        self.assertEqual(updates.installed_version(c.target), "2.8.6")

    def test_corrupt_manual_source_is_rejected_before_publication(self):
        c = self.fixture(upgrades.RecoveryTests)
        src = c.home / "invalid"
        (src / "plugin").mkdir(parents=True)
        (src / "plugin/plugin.json").write_bytes(b"{")
        with patch.object(install, "ROOT", src), self.assertRaises(ValueError):
            c.reinstall()
        self.assertEqual(updates.installed_version(c.target), "2.8.6")

    def test_moved_home_retires_only_the_old_managed_entry(self):
        c = self.fixture(upgrades.RecoveryTests)
        c.reinstall()
        alternate = c.home / "second"
        profile = alternate / "profiles/desktop"
        profile.mkdir(parents=True)
        cfg = json.loads(c.config.read_bytes())
        cfg["mcpServers"]["monitor"]["env"]["DSH_HOME"] = str(alternate)
        c.config.write_text(json.dumps(cfg))
        self.assertTrue(c.reinstall()["dsh_desktop_groups"])
        self.assertEqual(c.original, c.overlay.read_bytes())
        self.assertTrue(dsh_groups.has_registration((profile / "cordis.patch.yml").read_bytes()))

    def test_listener_contradiction_falls_back_and_bad_payload_is_skipped(self):
        c = self.fixture(notifications.EventFollowupTests)
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',1234,?)", (os.getpid(),))
        (c.root / ".monitor-listener.json").write_text(json.dumps({"pid":os.getpid(), "port":5678}))
        self.assertEqual(event_followup.switch(c.owner, "first", "auto")["followup_mode"], "timer")
        for i, value in enumerate([None, 4, [], {"payload": None}, {"payload": 0}]):
            (c.journal / f"{i}.json").write_text(json.dumps(value))
        self.assertFalse(event_followup.accepted(c.journal, c.owner, "probe"))
        (c.journal / "good.json").write_text(json.dumps({"payload":{"sendMessage":{"recipientId":c.owner, "content":"probe"}}}))
        self.assertTrue(event_followup.accepted(c.journal, c.owner, "probe"))

    def test_newer_read_only_preference_invalidates_the_preview(self):
        c = self.fixture(projects.ProjectSettings)
        c.workspace()
        args = ("room", str(c.cwd), dict(choice="existing", target="w", title="Team", history="none"), dict(permission=""))
        old = dsh_project.configure(*args)["token"]
        routing.save_global_defaults(conversation="room", chat_dsh={"permission":"read-only"})
        self.assertNotEqual(old, dsh_project.configure(*args)["token"])
        with self.assertRaisesRegex(ValueError, "preview"):
            dsh_project.configure(*args, action="apply", token=old)
        with routing.connection() as db:
            self.assertEqual(dsh_options.preferences(db, "room")["permission"], "read-only")

    def test_instruction_copy_partial_write_never_becomes_visible(self):
        c = self.fixture(projects.ProjectSettings)
        dest = c.workspace()
        for name in ("AGENTS.md", "CLAUDE.md"):
            (c.cwd / name).write_bytes(b"new content")
        plan = dsh_project.files_to_copy(c.cwd, dest, ["AGENTS.md","CLAUDE.md"])
        original = Path.open
        def short(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if "xb" in args and path.name == "CLAUDE.md":
                write = stream.write
                stream.write = lambda data: write(data[:2])
            return stream
        with patch.object(Path, "open", short), self.assertRaises(OSError):
            dsh_project.copy_files(c.cwd, dest, plan)
        self.assertEqual(list(dest.iterdir()), [])

    def test_title_uses_utf16_units(self):
        c = self.fixture(projects.ProjectSettings)
        draft = dict(choice="new", folder=str(c.home), title="🌟"*40, history="none")
        self.assertEqual(c.configure(draft)["title"], draft["title"])
        with self.assertRaises(ValueError):
            c.configure(dict(draft, title="星"+draft["title"]))

    def test_decision_punctuation_and_quoted_examples(self):
        for prompt in ("请问，是否继续还是停止？", "**是否继续还是停止？**", "是否保存还是放弃？", "是否合并还是取消？"):
            self.assertEqual(len(question_detect.detect_text_question(prompt)["options"]), 2)
        for prompt in ("> 是否合并还是取消？", "示例：是否合并还是取消？", "是否继续还是停止还是稍后决定？"):
            self.assertIsNone(question_detect.detect_text_question(prompt))

    def test_shared_session_view_and_local_delete_are_scoped(self):
        c = self.fixture()
        # dashboard was imported before the fixture switched CODEX_HOME.
        # Keep the global deck independent of real sessions on the test host.
        home = routing.codex_home()
        paths = patch.multiple(dashboard, CODEX_HOME=home, STATE_DB=home/"state.sqlite",
                               SESSIONS_DIR=home/"sessions", DISPATCH_LOG=home/"codex-worker-dispatches.json")
        paths.start()
        self.addCleanup(paths.stop)
        sid = "session-shared"
        for owner in "AB":
            c.add_history("job"+owner, owner, sid, c.cwd)
        live = dsh_groups.home() / "antigravity-monitor/live" / (sid+".json")
        live.parent.mkdir(parents=True)
        live.write_text(json.dumps(dict(conversation="A", turns=[
            dict(request="monitor-b", time=20, seq=1, prompt="other chat", status="completed")])))
        state = dashboard.build_state(limit=1, conversation="A")
        self.assertNotIn("other chat", json.dumps(state))
        # Global and scoped decks must not deduplicate by native ID.
        state = dashboard.build_state(limit=1)
        first = state["sessions"][0]["conversation_id"]
        dashboard.add_conversation_tasks(state, "A" if first == "B" else "B", 1)
        self.assertEqual({s["conversation_id"] for s in state["sessions"]}, {"A","B"})
        args = dict(dispatch_id="jobA", session_id=sid, conversation_id="A")
        plan = deletion.deletion(**args)
        self.assertTrue(plan["blocked_shared"])
        with self.assertRaises(ValueError):
            deletion.deletion(**args, confirmation=plan["confirmation"])
        with routing.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 2)
        args.update(all_history=True)
        newer = deletion.deletion(**args)
        self.assertEqual(newer["owners"], ["A","B"])
        self.assertNotEqual(plan["confirmation"], newer["confirmation"])
        with self.assertRaises(ValueError):
            deletion.deletion(**args, confirmation=plan["confirmation"])

    def native(self):
        c = self.fixture()
        sid = "session-demo"
        c.add_history("test","room",sid,c.cwd)
        root = dsh_groups.home()
        log = root / "sessions/new" / sid / "session.v4.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"original")
        return root, log, dict(dispatch_id="test", session_id=sid, conversation_id="room")

    def test_same_length_native_edit_invalidates_confirmation(self):
        _, log, args = self.native()
        stamp = log.stat().st_mtime_ns
        old = deletion.deletion(**args)
        log.write_bytes(b"modified")
        os.utime(log, ns=(stamp, stamp))
        with self.assertRaises(ValueError):
            deletion.deletion(**args, confirmation=old["confirmation"])
        self.assertEqual(log.read_bytes(), b"modified")

    def test_migration_empty_folder_and_registered_id_cleanup(self):
        root, log, args = self.native()
        (root / "sessions/old/session-demo").mkdir(parents=True)
        binding = root / "antigravity-monitor/bindings/session-demo.json"
        binding.parent.mkdir(parents=True)
        binding.write_text("{}")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace='{}'")
        plan = deletion.deletion(**args)
        result = deletion.deletion(**args, confirmation=plan["confirmation"])
        self.assertTrue(result["deleted"])
        self.assertFalse(log.exists() or binding.exists())

    def test_unsettled_migration_and_duplicate_logs_protect_native_files(self):
        root, log, args = self.native()
        journal = root / "antigravity-monitor/moving/session-demo.json"
        journal.parent.mkdir(parents=True)
        journal.write_text('{"ready":true}')
        plan = deletion.deletion(**args)
        with self.assertRaises(ValueError):
            deletion.deletion(**args, confirmation=plan["confirmation"])
        self.assertTrue(log.exists() and journal.exists())
        journal.unlink()
        other = root / "sessions/old/session-demo/session.v4.jsonl"
        other.parent.mkdir(parents=True)
        other.write_bytes(b"second")
        with self.assertRaises(ValueError):
            deletion.deletion(**args)
        self.assertTrue(log.exists() and other.exists())

    @unittest.skipUnless(os.name == "nt", "Windows extended paths")
    def test_deletion_verifies_long_paths(self):
        import run_models
        c = self.fixture()
        sid = "session-long"
        c.add_history("test","room",sid,c.cwd)
        sessions = run_models.dsh_sessions()
        path = sessions / ("x"*210) / sid / "session.v4.jsonl"
        path.parent.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, sessions)
        path.write_bytes(b"owned")
        self.assertGreater(len(str(path.parent)), 260)
        plan = deletion.deletion("test",sid,"room")
        self.assertTrue(deletion.deletion("test",sid,"room",confirmation=plan["confirmation"])["deleted"])
        self.assertFalse(path.exists())

    def test_cancel_prevents_queued_compaction(self):
        c = self.fixture()
        c.add_history("test","room","session-demo",c.cwd,status="running")
        with routing.connection(True) as db:
            db.execute("""UPDATE jobs SET updated=?,trace=json_set(trace,'$.dsh_request','monitor-test','$.dsh_end_seq',20)""",(routing.now_ms(),))
        dsh_context.request("room","test","session-demo","monitor-test","queue")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET cancel_requested=1")
            row = dict(db.execute("SELECT * FROM jobs").fetchone())
        with patch.object(dsh_context,"run") as run:
            dispatch_worker.save(row, json.loads(row["trace"]), "completed")
        run.assert_not_called()
        with routing.connection() as db:
            # An actual completion wins a late stop, but must not run queued work.
            self.assertEqual(tuple(db.execute("SELECT status,context_action FROM jobs").fetchone()), ("completed",None))

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_steers_delivered_in_order_with_case_distinct_ids(self):
        c = self.fixture()
        sid = "session-queue"
        c.add_history("test","room",sid,c.cwd,status="running")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET updated=?", (routing.now_ms(),))
            job = dict(db.execute("SELECT * FROM jobs").fetchone())
        for i,key in enumerate(("zz","a","A","b")):
            routing.submit_steer("room","test",key,str(i))
        bridge = dsh_bridge.SteerBridge(c.cwd, job)
        trace = {"events":[]}
        bridge.poll(sid, trace)
        self.assertEqual(len(list(c.cwd.glob("steer-*.json"))), 4)
        js = """import {watchSteer} from './plugin/scripts/dsh-steer.mjs';
import {readdir} from 'node:fs/promises';
const seen=[], agent={id:'session-queue',steer:m=>seen.push(m.content[0].text)};
const stop=watchSteer({get:()=>({get:()=>agent})},process.argv[1],'try',agent);
for(let i=0;i<150;i++){
  if((await readdir(process.argv[1])).filter(x=>x.startsWith('sack-')).length===4)break;
  await new Promise(r=>setTimeout(r,20));
}
stop();console.log(JSON.stringify(seen));"""
        output = subprocess.check_output(["node","--input-type=module","-e",js,str(c.cwd)],cwd=ROOT,timeout=10)
        self.assertEqual(json.loads(output), list("0123"))
        bridge.poll(sid,trace,exiting=True)
        self.assertFalse(bridge.pending)

    def test_hook_binds_direct_and_wrapped_control_tools(self):
        bind = runpy.run_path(str(ROOT / "plugin/scripts/conversation.py"))["bind"]
        pattern = json.loads((ROOT / "plugin/hooks.json").read_bytes())["monitor-conversation"]["PreToolUse"][0]["matcher"]
        owner = "antigravity-codex-monitor_monitor"
        for tool in ("steer_monitor_dispatch","cancel_monitor_dispatch"):
            self.assertRegex("mcp_"+owner+"_"+tool,pattern)
            args = dict(ServerName=owner,ToolName=tool,Arguments='{"conversation_id":"stale"}')
            result = bind(dict(conversationId="room", toolCall=dict(name="call_mcp_tool",args=args)))
            self.assertEqual(result["overwrite"]["Arguments"]["conversation_id"], "room")

    def test_paging_is_not_a_mutation(self):
        c = self.fixture(continuations.ContinueTests)
        c.parent("one", "dsh", "session-paged")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace=json_set(trace,'$.final_message',?)",("x"*6500,))
        first = dispatch_status.summary("chat","one")
        second = dispatch_status.summary("chat","one",final_message_offset=4000)
        self.assertEqual(len(second["final_message"]),2500)
        self.assertEqual(first["revision"],second["revision"])

    def test_large_approval_form_is_recoverable_and_revision_bound(self):
        items = [dict(id="i",question="问"*260000, options=[{"label":"Approve"}])]
        def snapshot():
            turn = dict(turn_id="t",dispatch_id="job",pending_questions=[dict(question_id="q",questions=items)])
            return dict(sessions=[dict(session_id="s",turns=[turn])],pending_questions=[dict(question=items[0]["question"])])
        state = state_payload._fit_state(snapshot(),750000)
        form = state["sessions"][0]["turns"][0]["pending_questions"][0]
        self.assertLess(state_payload._payload_size(state), 5000)
        self.assertNotIn("options",form["questions"][0])
        def page(start):
            return state_payload.turn_text_page(snapshot(),"s","t","job","question:q",form["detail_revision"],start,750000)
        chunks, start = [], 0
        while start is not None:
            part = page(start)
            chunks.append(part["text"])
            start = part["next"]
        self.assertEqual(json.loads("".join(chunks)), items)
        items[0]["question"] = "changed"
        with self.assertRaises(ValueError):
            page(0)

    def test_committed_continuation_survives_display_failure_and_retry(self):
        c = self.fixture(continuations.ContinueTests)
        c.parent("one","dsh","session-parent")
        with patch.object(server,"_panel_context",side_effect=ValueError("readback")) as readback, \
                patch.object(routing, "executable", return_value="fixture"):
            a = server.continue_monitor_dispatch("one","once",conversation_id="chat")
            b = server.continue_monitor_dispatch("one","once",conversation_id="chat")
        # MCP 1.x and 2.x expose different Python attributes for the same wire fields.
        initial_response, retry_response = (result.model_dump(by_alias=True) for result in (a, b))
        for response in (initial_response, retry_response):
            self.assertIs(response["isError"], False, response["content"])
            self.assertEqual(response["structuredContent"]["result_kind"], "dispatch_receipt")
            self.assertNotIn("sessions", response["structuredContent"])
        readback.assert_not_called()
        first = initial_response["structuredContent"]["dispatch_receipt"]
        retry = retry_response["structuredContent"]["dispatch_receipt"]
        self.assertEqual(first["dispatch_id"], retry["dispatch_id"])
        self.assertIs(first["replayed"], False)
        self.assertIs(retry["replayed"], True)
        self.assertEqual(c.launches, [first["dispatch_id"]])

    def test_answered_question_is_replaced_before_the_first_delivery(self):
        c = self.fixture(notifications.EventFollowupTests)
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_listeners VALUES ('*',1,?)", (os.getpid(),))
            db.execute("UPDATE jobs SET status='running' WHERE id='first'")
        self.assertTrue(event_followup.register(c.owner, "first"))
        routing.record_question(c.owner,"first","q",attempt_id="try",kind="user_input",
            source="codex_rpc",source_event_key="one",reply_route="live_rpc",
            payload={"questions":[{"id":"k","question":"Continue?","allow_free_text":True}]})
        with routing.connection(True) as db:
            event_followup.stage(db,c.owner,c.brain/c.owner)
        routing.submit_question_reply(c.owner,"first","q","r",{"k":"yes"},attempt_id="try")
        routing.claim_pending_reply("first","try")
        routing.mark_reply_delivered("r")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed' WHERE id='first'")
        event_followup.process_owner(c.owner, {c.owner:0}, str(c.agentapi), c.journal)
        self.assertFalse(c.journal_entries())  # Superseded question retired, completion window open.
        with routing.connection(True) as db:
            db.execute("UPDATE event_terminals SET ready=ready-11000")
        event_followup.process_owner(c.owner, {c.owner:0}, str(c.agentapi), c.journal)
        rows = c.journal_entries()
        self.assertEqual(len(rows),1)
        self.assertIn("is completed",rows[0]["content"])

    def test_retry_after_partial_workspace_creation_requires_a_fresh_preview(self):
        c = self.fixture(projects.ProjectSettings)
        other = c.home / "new"
        other.mkdir()
        draft = dict(choice="new",folder=str(other),title="Team",history="none")
        target = dict(path=str(other),title="Team",id="unique")
        registry = []
        def create(*args,**kwargs):
            registry.append(target)
            return target
        with patch.object(dsh_options,"groups",side_effect=lambda:list(registry)), \
                patch.object(dsh_project.dsh_native,"query",side_effect=create):
            plan = c.configure(draft)
            with patch.object(dsh_options,"save",side_effect=sqlite3.IntegrityError), self.assertRaises(ValueError):
                c.configure(draft,plan["token"])
            with self.assertRaises(ValueError):
                c.configure(draft,plan["token"])
            fresh = c.configure(draft)
            self.assertTrue(fresh["reuse"])
            self.assertTrue(c.configure(draft,fresh["token"])["saved"])
            self.assertEqual(registry,[target])

    def test_old_offline_registration_keeps_shared_file_opt_out(self):
        import dsh_native
        c = self.fixture()
        path = dsh_groups.home() / "antigravity-monitor/pending/session-test.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"skipLocal":true}')
        job = dict(conversation="room",resume="session-test",cwd=str(c.cwd),mode="read-only",
                   prompt="local fixture",effort="medium",dsh_options={"group":"project"})
        with patch.object(dsh_native,"available",return_value=True), patch.object(dsh_native,"sdk_args",return_value=[]):
            _, data = dsh_native.prepare(job,{},c.home,{})
        self.assertIs(json.loads(data)["localFiles"], False)
        self.assertTrue(job["dsh_options"]["skip_local"])

    def test_scoped_event_history_cannot_use_the_first_matching_native_turn(self):
        state = dict(sessions=[dict(session_id="same",turns=[dict(turn_id="t", dispatch_id=id,
            events=[dict(kind="commentary",text=id)])]) for id in ["A","B"]])
        result = state_payload.event_page(state,"same","t",1,750000,"B")
        self.assertEqual(result["events"][0]["text"],"B")
