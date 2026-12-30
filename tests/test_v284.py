"""Local tests for #67–71. No external API or real account is used."""

import io
import json
import re
import secrets
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
from test_dsh_effort import MessagesHandler
import dispatch_status
import dispatch_worker
import dsh_options
import dsh_history
import event_followup
import followup_hook
import routing
import session_export

DSH = routing.executable("dsh")


class LocalProfile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cwd = self.home / "project"
        self.cwd.mkdir()
        env = patch.dict(
            os.environ,
            HOME=tmp.name,
            USERPROFILE=tmp.name,
            CODEX_HOME=str(self.home / "codex"),
            DSH_HOME=str(self.home / "dsh"),
            ANTIGRAVITY_SCRATCH_DIR=str(self.home / "scratch"),
            ANTIGRAVITY_MONITOR_DSH_PATH=str(DSH or "missing"),
            ANTIGRAVITY_MONITOR_DSH_STORED_AUTH="0",
            GIT_CONFIG_COUNT="0",
        )
        env.start()
        self.addCleanup(env.stop)

    def insert(self, dispatch, owner="room", start=10, parent=None):
        with routing.connection(True) as db:
            trace = dict(session_id="session-test", final_message=dispatch, event_store=True)
            db.execute(
                """INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,status,executor,
                created,started,updated,ended_ms,trace,parent_dispatch_id,native_session_id,attempt_id)
                VALUES(?,?,?,'','read-only','medium','','completed','dsh',?,?,?,?,?,?,'session-test','try')""",
                (dispatch, owner, dispatch, start, start, start + 8, start + 8, json.dumps(trace), parent),
            )
            db.execute(
                "INSERT INTO job_events VALUES(?,0,?)",
                (dispatch, json.dumps(dict(kind="command", output="long output " * 1500, cmd="test"))),
            )

    def test_export_distinguishes_host_from_a_dispatch_with_the_same_name(self):
        self.insert("Antigravity")
        result = session_export.export("room")
        self.assertFalse(result["host_included"])
        self.assertEqual(result["missing"], ["Antigravity"])
        for owner in ("room", "host-only"):
            host = self.home / ".gemini/antigravity/brain" / owner / ".system_generated/logs"
            host.mkdir(parents=True)
            (host / "transcript_full.jsonl").write_text(json.dumps(dict(type="USER_INPUT", content="HOST")), encoding="utf8")
        result = session_export.export("room", raw=True)
        self.assertTrue(result["host_included"])
        self.assertEqual(result["missing"], ["Antigravity"])
        result = session_export.export("host-only")
        self.assertTrue(result["host_included"])
        self.assertEqual(result["count"], 0)
        with ZipFile(result["path"]) as z:
            self.assertIn("Antigravity.md", z.namelist())

    def test_export_uses_unclipped_events_and_scoped_turns(self):
        self.insert("alpha")
        self.insert("beta", start=20, parent="alpha")
        self.insert("foreign", "other", 30)
        self.insert("gamma", start=40, parent="beta")
        self.insert("other-executor", start=50)
        self.insert("handoff", start=60, parent="gamma")
        with routing.connection() as db:
            db.execute("UPDATE jobs SET native_session_id=NULL WHERE id='alpha'")
            db.execute("UPDATE jobs SET executor='codex' WHERE id='other-executor'")
            db.execute("""UPDATE jobs SET native_session_id='new-session',resume='session-test',
                       trace='{"session_id":"new-session","handoff_from":"session-test"}' WHERE id='handoff'""")
        host = self.home / ".gemini/antigravity/brain/room/.system_generated/logs"
        host.mkdir(parents=True)
        (host / "transcript_full.jsonl").write_text(
            json.dumps(dict(type="USER_INPUT", content="HOST")), encoding="utf8"
        )
        native = self.home / "dsh/sessions/project/session-test"
        native.mkdir(parents=True)
        records = []
        for ts, value in [(11, "AAA"), (21, "BBB"), (31, "CCC"), (41, "DDD"), (61, "EEE")]:
            records.extend(
                [
                    dict(type="turn/start", time=ts),
                    dict(type="assistant/message", data=dict(text=value)),
                    dict(type="turn/end"),
                ]
            )
        (native / "session.v1.jsonl").write_text("\n".join(map(json.dumps, records)), encoding="utf8")
        with ZipFile(session_export.export("room", "beta", True)["path"]) as z:
            self.assertIsNone(z.testzip())
            files = b"\n".join(z.read(name) for name in z.namelist())
            for content in (b"CCC", b"HOST", b"foreign", b"other-executor", b"handoff", b"EEE"):
                self.assertNotIn(content, files)
            for content in (b"AAA", b"BBB", b"DDD"):
                self.assertEqual(files.count(content), 1)
            self.assertIn(b"long output " * 1500, files)
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["native_session_id"], "session-test")
            jobs = manifest["dispatches"]
            self.assertEqual([job["dispatch_id"] for job in jobs], ["alpha", "beta", "gamma"])
            self.assertEqual([job["parent_dispatch_id"] for job in jobs], [None, "alpha", "beta"])
        for anchor in ("alpha", "gamma"):
            info = session_export.export("room", anchor, expected_session_id="session-test")
            self.assertEqual(info["count"], 3)
        with self.assertRaises(ValueError):
            session_export.export("room", "beta", expected_session_id="changed")
        with self.assertRaises(ValueError):
            session_export.export("room", expected_session_id="session-test")
        with ZipFile(session_export.export("room")["path"]) as z:
            self.assertIn(b"HOST", z.read("Antigravity.md"))
            self.assertEqual(len(json.loads(z.read("manifest.json"))["dispatches"]), 5)
            self.assertFalse(any(k.startswith("native/") for k in z.namelist()))
        with self.assertRaises(ValueError):
            session_export.export("room", "foreign")
        with self.assertRaises(ValueError):
            session_export.export("../bad")

    def test_export_folder_references_are_scoped_to_selection_and_result(self):
        self.insert("alpha")
        self.insert("beta", start=20, parent="alpha")
        self.insert("foreign", owner="other")
        request = session_export.panel_request
        chosen = self.home / "导出 ZIP & notes"
        chosen.mkdir()
        default = self.home / "Downloads" / "Antigravity Monitor"
        scope = dict(owner="room", dispatch="beta", expected_session_id="session-test")
        with patch.object(session_export, "_choose_folder", side_effect=[chosen, None]) as picker:
            pick = request(**scope, action="pick_folder")
            token = pick["folder_token"]
            self.assertEqual(pick["path"], str(chosen))
            self.assertEqual(request(**scope, action="pick_folder", folder_token=token), {"cancelled": True})
            picker.assert_called_with(chosen)
        self.assertFalse(default.exists())
        with self.assertRaises(ValueError):
            request("room", folder_token=token)
        with self.assertRaises(ValueError):
            request("other", "beta", expected_session_id="session-test", folder_token=token)
        with self.assertRaises(ValueError):
            request(**scope, folder_token=str(chosen))
        with patch.object(session_export, "_open_folder") as opened:
            with self.assertRaises(ValueError):
                request(**scope, action="open_folder", folder_token=token)
            data = request(**scope, raw=True, folder_token=token)
            self.assertEqual(Path(data["path"]).parent, chosen)
            with ZipFile(data["path"]) as z:
                self.assertIsNone(z.testzip())
                manifest = json.loads(z.read("manifest.json"))
                self.assertEqual([j["dispatch_id"] for j in manifest["dispatches"]], ["alpha", "beta"])
                self.assertEqual(manifest["missing"], ["alpha", "beta"])
            result = data["folder_token"]
            with self.assertRaises(ValueError):
                request(**scope, folder_token=result)
            with self.assertRaises(ValueError):
                request("other", action="open_folder", folder_token=result)
            full = request("room")
            # On macOS the temporary HOME can use /var while self.home resolves to /private/var.
            self.assertTrue(Path(full["path"]).parent.samefile(default))
            opened.assert_not_called()
            request(**scope, action="open_folder", folder_token=result)
            opened.assert_called_once_with(chosen)
            request("room", action="open_folder", folder_token=full["folder_token"])
            opened.assert_called_with(default)
            chosen.rename(self.home / "renamed")
            with self.assertRaises(ValueError):
                request(**scope, folder_token=token)
            with self.assertRaises(ValueError):
                request(**scope, action="open_folder", folder_token=result)
            self.assertFalse(chosen.exists())

    def test_export_picker_failure_and_zip_retry(self):
        self.insert("only")
        request = session_export.panel_request
        with patch.object(session_export.subprocess, "run", side_effect=OSError):
            with self.assertRaises(ValueError):
                request("room", action="pick_folder")
        with patch.object(session_export, "_choose_folder", return_value=self.cwd):
            token = request("room", action="pick_folder")["folder_token"]
        with patch.object(session_export, "_host", side_effect=OSError):
            with self.assertRaises(OSError):
                request("room", folder_token=token)
        self.assertFalse(list(self.cwd.iterdir()))
        saved = request("room", folder_token=token)
        self.assertEqual(Path(saved["path"]).parent, self.cwd)
        with ZipFile(saved["path"]) as z:
            self.assertEqual(len(json.loads(z.read("manifest.json"))["dispatches"]), 1)
        with patch.object(session_export, "_open_folder") as opened:
            with patch.object(session_export.time, "monotonic", return_value=time.monotonic()+3700):
                with self.assertRaises(ValueError):
                    request("room", action="open_folder", folder_token=saved["folder_token"])
            opened.assert_not_called()

    def test_pending_dispatch_has_no_native_session(self):
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,status,created,updated)
                            VALUES('pending','room','wait','','read-only','medium','','pending',12,12)""")
        with self.assertRaises(ValueError):
            session_export.export("room", "pending")
        with ZipFile(session_export.export("room", raw=True)["path"]) as z:
            info = json.loads(z.read("manifest.json"))
            self.assertIn("pending", info["missing"])
            self.assertIsNone(info["dispatches"][0]["native_session_id"])

    def test_codex_native_turn_boundary(self):
        self.insert("codex-test")
        self.insert("codex-next", start=20, parent="codex-test")
        base = self.home / "codex/sessions"
        path = base / "2026/01/01/rollout-test-shared.jsonl"
        path.parent.mkdir(parents=True)
        records = [dict(type="session_meta", payload=dict(source="exec", id="shared"))]
        for tid in ["first", "mine", "last"]:
            records.extend(
                [
                    dict(
                        type="event_msg",
                        payload=dict(type="task_started", turn_attribution=dict(turn_id=tid)),
                    ),
                    dict(type="response_item", payload=dict(type="message", content=tid)),
                    dict(type="event_msg", payload=dict(type="task_complete", turn_id=tid)),
                ]
            )
        path.write_text("\n".join(map(json.dumps, records)), encoding="utf8")
        with routing.connection(True) as db:
            db.execute(
                """UPDATE jobs SET executor='codex',native_session_id='shared',native_turn_id='mine',
                native_rollout_path=? WHERE id='codex-test'""",
                (str(path),),
            )
            db.execute(
                """UPDATE jobs SET executor='codex',native_session_id=NULL,trace='{}',resume='shared',
                native_turn_id='last',native_rollout_path=? WHERE id='codex-next'""",
                (str(path),),
            )
        with (
            patch.object(session_export.dashboard, "SESSIONS_DIR", base),
            ZipFile(session_export.export("room", "codex-test", True)["path"]) as z,
        ):
            jobs = json.loads(z.read("manifest.json"))["dispatches"]
            self.assertEqual([j["dispatch_id"] for j in jobs], ["codex-test", "codex-next"])
            resumed = z.read(jobs[1]["native_log"])
            self.assertIn(b"last", resumed)
            self.assertNotIn(b"first", resumed)
            self.assertNotIn(b"mine", resumed)
            data = z.read(jobs[0]["native_log"])
            self.assertIn(b"mine", data)
            self.assertNotIn(b"first", data)
            self.assertNotIn(b"last", data)

    def test_dsh_usage_rolls_up_only_this_goal(self):
        native = self.home / "dsh/sessions/project/session-test"
        native.mkdir(parents=True)
        records = []
        for start in (9, 11, 13, 21):
            records.extend(
                [
                    dict(type="turn/start", time=start),
                    dict(
                        type="assistant/message",
                        data=dict(usage=dict(inputTokens=6, outputTokens=4, cacheReadTokens=1)),
                    ),
                ]
            )
        (native / "session.v1.jsonl").write_text("\n".join(map(json.dumps, records)), encoding="utf8")
        row = dict(started=10, ended_ms=20, updated=24, status="completed")
        trace = dict(session_id="session-test", goal={"rounds": 2})
        usage = routing.run_models.dsh(row, trace)[3]
        self.assertEqual(usage["total"], 22)
        self.assertEqual(usage["cached"], 2)

    def add_history(self, dispatch, owner, sid, directory, source=None, placement=None, status="completed"):
        self.insert(dispatch, owner)
        with routing.connection(True) as db:
            db.execute(
                """UPDATE jobs SET cwd=?,workspace_source=?,workspace_checkout=?,status=?,
                trace=?,native_session_id=? WHERE id=?""",
                (
                    str(directory),
                    str(source) if source else None,
                    str(directory),
                    status,
                    json.dumps(dict(session_id=sid, workdir=str(directory))),
                    sid,
                    dispatch,
                ),
            )
            if placement:
                db.execute(
                    "INSERT INTO dsh_tasks(id,request,config) VALUES(?,'{}',?)",
                    (dispatch, json.dumps(dict(group=placement))),
                )

    def test_history_dedup_and_scope(self):
        a, b = self.home / "wt1", self.home / "wt2"
        twin = self.home / "another" / self.cwd.name
        unknown = self.home / "scratch/conversations/chat-lost"
        for folder in (a, b, twin, unknown):
            folder.mkdir(parents=True)
        self.add_history("one", "room", "session-1", a, self.cwd)
        self.add_history("two", "peer", "session-2", b, self.cwd)
        self.add_history("resume", "peer", "session-2", b, self.cwd)
        self.add_history("different", "other", "session-3", twin)
        self.add_history("scratch", "unknown", "session-4", unknown)
        self.add_history("running", "room", "session-5", a, self.cwd, status="running")
        self.add_history("missing", "room", "session-6", a, self.home / "missing")
        self.add_history("bad", "room", "../bad", a, self.cwd)
        self.add_history("codex", "peer", "session-codex", b, self.cwd)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET executor='codex' WHERE id='codex'")
            db.execute("UPDATE jobs SET native_session_id=NULL,workspace_source=NULL WHERE id='different'")
            before = [tuple(row) for row in db.execute("SELECT * FROM jobs")]
        self.assertEqual(dsh_history.plan("unknown"), [])
        self.assertEqual({x["session"] for x in dsh_history.plan()}, {"session-1", "session-2", "session-3"})
        self.assertEqual(dsh_history.plan("fresh", str(self.cwd)), dsh_history.plan("room"))
        items = dsh_history.plan("room")
        self.assertEqual(items, dsh_history.plan("room"))
        self.assertFalse((self.home / "dsh/antigravity-monitor/pending").exists())
        self.assertEqual(
            {row["session"]: row["cwd"] for row in items}, {"session-1": str(a), "session-2": str(b)}
        )
        self.assertEqual({row["source"] for row in items}, {str(self.cwd)})
        with routing.connection() as db:
            self.assertEqual(before, [tuple(row) for row in db.execute("SELECT * FROM jobs")])

    def test_history_protects_manual_and_pending(self):
        root = self.home / "dsh/antigravity-monitor"
        for folder in ("origins", "pending"):
            (root / folder).mkdir(parents=True)
        for kind in ("named", "existing"):
            self.add_history(kind, "room", "session-" + kind, self.cwd, placement=kind)
            self.add_history("resume-" + kind, "room", "session-" + kind, self.cwd, placement="original")
        for key, folder, record in [
            ("manual", "origins", dict(target="chosen")),
            ("custom", "origins", dict(label="Work", target="monitor-name")),
            ("busy", "pending", dict(group="named", name="Work")),
            ("later", "pending", dict(group="existing", target="chosen")),
            ("mismatch", "origins", dict(conversation="wrong")),
        ]:
            self.add_history(key, "room", "session-" + key, self.cwd)
            (root / folder / ("session-" + key + ".json")).write_text(json.dumps(record), encoding="utf8")
        self.add_history("old", "room", "session-old", self.cwd)
        self.add_history("active", "room", "session-old", self.cwd, status="running")
        self.add_history("before-restart", "room", "session-starting", self.cwd)
        self.add_history("starting", "room", "session-starting", self.cwd, status="running")
        with routing.connection(True) as db:
            db.execute("""UPDATE jobs SET native_session_id=NULL,trace='{}',resume='session-starting'
                          WHERE id='starting'""")
        self.add_history("conflict", "room", "session-conflict", self.cwd)
        self.add_history("other", "other", "session-conflict", self.cwd)
        snapshot = {p: p.read_bytes() for p in root.rglob("*.json")}
        self.assertEqual(dsh_history.plan(include_manual=False), [])
        self.assertEqual(snapshot, {p: p.read_bytes() for p in root.rglob("*.json")})

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_desktop_ignores_old_projection_queue_and_keeps_native_membership(self):
        for name in ("safe", "manual", "named", "removed", "renamed", "mismatch"):
            folder = self.home / name
            folder.mkdir()
            self.add_history(name, "room", "session-" + name, folder, self.cwd)
        items = dsh_history.plan()
        self.assertEqual(len(items), 6)
        root = self.home / "dsh/antigravity-monitor"
        (root / "pending").mkdir(parents=True)
        queue = root / "pending" / ("history-" + "a"*64 + ".json")
        queue.write_text(json.dumps(items))
        (root / "origins").mkdir()
        for name, record in [
            ("manual", {"target": "chosen"}),
            ("named", {"target": "monitor-name", "label": "Work"}),
            ("safe", {"chat": "Original title", "conversation": "room"}),
        ]:
            (root / "origins" / ("session-" + name + ".json")).write_text(json.dumps(record), encoding="utf8")
        (root / "names").mkdir()
        (root / "names/renamed.json").write_text('{"title":"Old"}', encoding="utf8")
        script = r"""
import {apply} from './scripts/dsh-workspaces.mjs';
import {join,basename,dirname} from 'node:path';
const home=dirname(process.env.DSH_HOME);
const folders=['safe','manual','named','renamed','mismatch'];
const groups=folders.map(id=>({id,path:join(home,id),sessionIds:['session-'+id],title:id}));
const workspaceRegistry={
    list:()=>groups, get:id=>groups.find(g=>g.id===id),
    resolveByPath:p=>groups.find(g=>g.path===p),
    create:async path=>{ const w={id:basename(path),path,sessionIds:[]};groups.push(w);return w; }
};
const items=folders.map(id=>({sessionId:'session-'+id,cwd:join(home,id==='mismatch'?'safe':id)}));
let cleanup;
await apply({workspaceRegistry,sessionController:{list:async()=>({items})},effect:fn=>{cleanup=fn()}});
cleanup();
console.log(JSON.stringify(groups.map(g=>g.sessionIds)));
"""
        proc = subprocess.run(
            [shutil.which("node"), "--input-type=module", "-"],
            input=script,
            capture_output=True,
            text=True,
            cwd=Path(__file__).resolve().parents[1] / "plugin",
            check=True,
            timeout=12,
        )
        self.assertEqual(json.loads(queue.read_bytes()), items)
        self.assertEqual(
            json.loads(proc.stdout),
            [["session-" + s] for s in ["safe", "manual", "named", "renamed", "mismatch"]],
        )
        read = lambda name: json.loads((root / "origins" / ("session-" + name + ".json")).read_bytes())
        self.assertNotIn("target", read("safe"))
        self.assertEqual(read("safe")["chat"], "Original title")
        self.assertEqual(read("manual"), {"target": "chosen"})
        self.assertEqual(read("named"), {"target": "monitor-name", "label": "Work"})
        for name in ("renamed", "mismatch", "removed"):
            self.assertFalse((root / "origins" / ("session-" + name + ".json")).exists())

    def test_options_and_group_fallback(self):
        routing.save_global_defaults(dsh_defaults=dict(mode="goal", rounds=5, group="project"))
        with routing.connection(True) as db:
            db.execute("INSERT OR REPLACE INTO dsh_preferences VALUES (?,?)",
                       ("a", json.dumps(dict(group="named", name="Analysis", rounds=5))))
        routing.save_global_defaults(dsh_defaults=dict(mode="normal", rounds=2))
        with routing.connection() as db:
            self.assertEqual(dsh_options.preferences(db, "a")["rounds"], 5)
            self.assertEqual(dsh_options.preferences(db, "a")["group"], "project")
            self.assertEqual(dsh_options.preferences(db, "a")["name"], "")
            self.assertEqual(dsh_options.preferences(db, "b")["mode"], "normal")
        for opts in [
            dict(mode="other"),
            dict(group="existing", target="gone"),
            dict(group="named", name="Analysis"),
            dict(group="original"),
            dict(rounds=0),
            dict(minutes=-1),
            dict(minutes=True),
        ]:
            with self.assertRaises(ValueError):
                routing.save_global_defaults(dsh_defaults=opts)
        scratch = self.home / "scratch/conversations/chat-abc"
        scratch.mkdir(parents=True)
        self.assertIsNone(dsh_options.source_project("one", scratch, None))
        self.assertEqual(dsh_options.source_project("one", scratch, str(self.cwd)), self.cwd)
        path = self.home / ".gemini/antigravity"
        path.mkdir(parents=True)
        db = sqlite3.connect(path / "conversation_summaries.db")
        db.execute("CREATE TABLE conversation_summaries(conversation_id,workspace_uris,project_id)")
        db.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?)", ("one", json.dumps([self.cwd.as_uri()]), "")
        )
        db.commit()
        db.close()
        self.assertEqual(dsh_options.source_project("one", scratch, None), self.cwd)

    def progress_fixture(self, job_id, *, event):
        self.insert(job_id)
        directory = self.home / "room"
        directory.mkdir()
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='running',ended_ms=NULL WHERE id=?", (job_id,))
            db.execute("DELETE FROM job_events WHERE job_id=?", (job_id,))
            if event:
                event_followup.install_schema(db)
                db.execute("INSERT INTO event_watches(dispatch,owner) VALUES(?,'room')", (job_id,))
        trace = dict(events=dispatch_worker.EventJournal(), goal=dict(id="g", phase="active", rounds=0))
        job = dict(id=job_id, conversation="room", attempt_id="try")

        def tick(*files, end=False):
            if files:
                changes = [dict(path=name, kind="write") for name in files]
                trace["events"].append(dict(kind="file_change", changes=changes))
            goal = trace["goal"]
            goal["rounds"] += 1
            if end:
                goal["phase"] = "complete"
            else:
                goal["report_ms"] = goal["rounds"]
                trace["_report_due"] = True
            dispatch_worker.save(job, trace, "completed" if end else "running")

        return directory, tick

    def test_busy_goal_retry_snapshot_and_terminal_tail(self):
        directory, tick = self.progress_fixture("busy", event=True)
        result = directory / followup_hook.receipt_filename("busy")

        def stage():
            with routing.connection(True) as db:
                event_followup.stage(db, "room", directory)
                return db.execute("SELECT id FROM event_outbox").fetchall()

        def files():
            goal = json.loads(result.read_bytes())["goal"]
            self.assertEqual(goal["changed_count"], len(goal["changed_files"]))
            return goal["changed_files"]

        tick("A.py")
        tick("B.py", "A.py")
        tick("C.py")
        with patch.object(event_followup, "host_state", return_value=("busy", directory)):
            event_followup.process_owner("room", {}, "unused", directory)
        self.assertFalse(result.exists())
        self.assertEqual(stage(), [])
        entries = event_followup.checkpoint_page("room", "busy")["items"]
        self.assertEqual([e["goal"]["changed_files"] for e in entries], [["C.py"],["B.py","A.py"],["A.py"]])
        self.assertEqual(event_followup.checkpoint_page("other", "busy")["items"], [])
        self.assertEqual(len(list(directory.glob("monitor-goal-*.json"))),3)
        tick("D.py","A.py")
        self.assertEqual(stage(), [])
        tick("F.py",end=True)
        final, = stage()
        self.assertEqual(files(), ["A.py","B.py","C.py","D.py","F.py"])
        self.assertEqual(json.loads(result.read_bytes())["status"], "completed")
        event_followup.acknowledge(final[0])
        self.assertEqual(stage(), [])

    def test_checkpoint_retry_preserves_intervals_across_archive_and_history_pages(self):
        folder, tick = self.progress_fixture("cold", event=True)
        for number in range(34):
            tick(f"{number}.py")

        def poll():
            with patch.object(event_followup, "host_state", return_value=("busy", folder)):
                event_followup.process_owner("room", {}, "unused", self.home)

        with patch.object(followup_hook, "save", side_effect=OSError("disk unavailable")):
            poll()
        self.assertFalse(list(folder.glob("monitor-goal-*.json")))
        for _ in range(3):
            poll()
        items = list(folder.glob("monitor-goal-*.json"))
        self.assertEqual(sorted(json.loads(p.read_bytes())["seq"] for p in items), list(range(1, 35)))
        first = event_followup.checkpoint_page("room", "cold")
        second = event_followup.checkpoint_page("room", "cold", first["before"])
        self.assertEqual((len(first["items"]), len(second["items"])), (20, 14))
        self.assertEqual(
            [v["goal"]["changed_files"] for v in first["items"] + second["items"]],
            [[f"{i}.py"] for i in reversed(range(34))],
        )

    def check_legacy_progress(self, attempted, matched, expected):
        folder, _ = self.progress_fixture("legacy", event=True)
        journal = self.home / "events"
        journal.mkdir()
        prompt = "Monitor event old. DSH goal progress for dispatch legacy"
        if matched:
            message = dict(recipientId="room", content=prompt)
            (journal / "delivered.json").write_text(json.dumps(dict(payload=dict(sendMessage=message))))
        receipt = folder / followup_hook.receipt_filename("legacy")
        receipt.write_text(json.dumps(dict(legacy=True)))
        with routing.connection(True) as db:
            db.execute("INSERT INTO event_outbox VALUES(?,?,?,?)", ("old", "legacy", prompt, int(attempted)))
        with (
            patch.object(event_followup, "host_state", return_value=("CASCADE_RUN_STATUS_IDLE", folder)),
            patch.object(event_followup, "send_agentapi") as sender,
            patch.object(event_followup, "accepted", wraps=event_followup.accepted) as lookup,
        ):
            for _ in range(2):
                event_followup.process_owner("room", {"room": time.monotonic()-3}, None, journal)
            sender.assert_not_called()
            self.assertEqual(lookup.call_count, int(attempted))
        with routing.connection() as db:
            self.assertFalse(list(db.execute("SELECT * FROM event_outbox")))
            self.assertEqual([r[0] for r in db.execute("SELECT outcome FROM archived_progress")], [expected])
        self.assertEqual(len(list(folder.glob("monitor-goal-*.json"))), 1)

    def test_legacy_progress_unsent(self):
        self.check_legacy_progress(False, False, "archived")

    def test_legacy_progress_confirmed(self):
        self.check_legacy_progress(True, True, "confirmed")

    def test_legacy_progress_uncertain(self):
        self.check_legacy_progress(True, False, "uncertain")

    def test_slow_timer_acknowledges_only_after_successful_output(self):
        directory, tick = self.progress_fixture("slow", event=False)
        watches = directory / ".monitor-followup"
        watches.mkdir()
        marker = watches / (followup_hook.key("slow") + ".json")
        followup_hook.save(marker, dict(id="slow", goal_attempt="old", goal_cursor=90))
        result = directory / followup_hook.receipt_filename("slow")
        wake = dict(conversationId="room", artifactDirectoryPath=str(directory),
                    hookEventName="PreInvocation", lastUserInput="Monitor-Dispatch: slow")
        emitted = []

        def fail(_):
            raise OSError("test host closed")

        with patch.object(followup_hook, "use_server_home"), patch.object(routing, "reap_interrupted"):
            tick("A.py")
            tick("B.py")
            self.assertEqual(followup_hook.deliver(dict(wake, lastUserInput="other")), {})
            tick("C.py", "A.py")
            self.assertEqual(followup_hook.deliver(wake), {})
            self.assertEqual(len(list(directory.glob("monitor-goal-*.json"))), 3)
            self.assertEqual(json.loads(marker.read_bytes())["goal_attempt"], "old")
            tick("A.py")
            tick("D.py", end=True)
            self.assertEqual(followup_hook.deliver(dict(wake, lastUserInput="other")), {})
            with self.assertRaises(OSError):
                followup_hook.deliver(wake, fail)
            self.assertTrue(marker.is_file())
            self.assertIsNone(followup_hook.deliver(wake, emitted.append))
            self.assertEqual(json.loads(result.read_bytes())["goal"]["changed_files"], ["A.py", "B.py", "C.py", "D.py"])
            self.assertFalse(marker.exists())
            self.assertEqual(len(emitted), 1)
            self.assertEqual(followup_hook.deliver(wake), {})

    def test_timer_progress_without_event_service(self):
        self.insert("timer")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='running'")
        dispatch_worker.save(
            dict(id="timer", attempt_id="try", conversation="room"),
            dict(_report_due=True, goal=dict(phase="active", report_ms=47)),
        )
        self.assertEqual(dispatch_status.summary("room", "timer")["goal"]["report_ms"], 47)

    def test_progress_dedup_terminal_and_stale_actions(self):
        self.insert("first")
        goal = dict(phase="active", rounds=2, id="gid", report_ms=50, changed_files=["a"], changed_count=1)
        directory = self.home / "results"
        directory.mkdir()
        with routing.connection(True) as db:
            event_followup.install_schema(db)
            db.execute("UPDATE jobs SET status='running',trace=?", (json.dumps(dict(goal=goal)),))
            db.execute("INSERT INTO event_watches(dispatch,owner) VALUES ('first','room')")
            db.execute("INSERT INTO dsh_tasks(id,request) VALUES ('first','{}')")
            event_followup.stage(db, "room", directory)
            db.execute("UPDATE event_watches SET dirty=1")
            event_followup.stage(db, "room", directory)
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            dsh_options.command("other", "first", "try", "gid", "pause")
        with self.assertRaises(ValueError):
            dsh_options.command("room", "first", "try", "stale", "clear")
        dsh_options.command("room", "first", "try", "gid", "pause")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed',trace=json_set(trace,'$.goal.phase','complete')")
            event_followup.stage(db, "room", directory)
            event_id, = db.execute("SELECT id FROM event_outbox").fetchall()
        with routing.connection(True) as db:
            event_followup.stage(db, "room", directory)
            self.assertEqual(db.execute("SELECT count(*) FROM event_outbox").fetchone()[0], 1)
            self.assertIn("completed", db.execute("SELECT prompt FROM event_outbox").fetchone()[0])
        self.assertEqual(dispatch_status.summary("room", "first")["goal"]["rounds"], 2)


class SlowHandler(MessagesHandler):
    def do_POST(self):
        time.sleep(0.4)
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        request = json.loads(raw)
        try:
            if request.get("stream") and "Round: 3/" in str(request.get("messages")) and self.server.goal:
                # Run the actual DSH get_goal and update_goal tools using
                # deterministic local provider replies in the third round.
                history = str(request["messages"])
                if "finish-3" not in history:
                    if "inspect-3" not in history:
                        return self.tool(request, "inspect-3", "get_goal", {})
                    rev = re.search(r'"revision"\s*:\s*(\d+)', history)
                    if rev:
                        return self.tool(
                            request,
                            "finish-3",
                            "update_goal",
                            dict(goal_id=self.server.goal, revision=int(rev[1]), action="complete"),
                        )
            original = self.rfile
            try:
                self.rfile = io.BytesIO(raw)
                super().do_POST()
            finally:
                self.rfile = original
        except ConnectionError:
            pass  # DSH may close a background title request on exit.

    def tool(self, request, call, name, args):
        reply = dict(
            id="test-" + call,
            type="message",
            role="assistant",
            model=request["model"],
            content=[],
            stop_reason=None,
            stop_sequence=None,
            usage=dict(input_tokens=5, output_tokens=0),
        )
        events = [
            ("message_start", dict(message=reply)),
            (
                "content_block_start",
                dict(index=0, content_block=dict(type="tool_use", id=call, name=name, input={})),
            ),
            (
                "content_block_delta",
                dict(index=0, delta=dict(type="input_json_delta", partial_json=json.dumps(args))),
            ),
            ("content_block_stop", dict(index=0)),
            (
                "message_delta",
                dict(delta=dict(stop_reason="tool_use", stop_sequence=None), usage=dict(output_tokens=1)),
            ),
            ("message_stop", {}),
        ]
        body = "".join(
            f"event: {name}\ndata: {json.dumps(dict(type=name, **data))}\n\n" for name, data in events
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(DSH, "DeepSeek Harness not installed")
class NativeGoals(unittest.TestCase):
    setUp = LocalProfile.setUp

    def wait_for(self, dispatch, active=False):
        end = time.monotonic() + 32
        while time.monotonic() < end:
            status = dispatch_status.summary("owner", dispatch)
            if status["status"] != "running" or active and status.get("goal", {}).get("rounds"):
                return status
            time.sleep(0.08)
        self.fail("No goal transition: " + str(status))

    def test_dsh_native_limit_pause_resume_clear(self):
        peer = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        self.addCleanup(peer.server_close)
        with patch.dict(
            os.environ,
            DEEPSEEK_API_KEY=secrets.token_hex(16),
            DEEPSEEK_BASE_URL=f"http://127.0.0.1:{peer.server_port}",
            NO_PROXY="127.0.0.1,localhost",
        ):
            peer.efforts = []
            peer.goal = None
            threading.Thread(target=peer.serve_forever, daemon=True).start()
            self.addCleanup(peer.shutdown)
            routing.save_global_defaults(default_executor="dsh", dsh_defaults=dict(group="project"))
            routing.prepare(
                "owner", "one", "/goal Run two rounds", str(self.cwd), goal_rounds=2, followup_mode="timer"
            )
            result = self.wait_for("one")
            self.assertEqual(result.get("goal", {}).get("phase"), "blocked", result)
            self.assertEqual(result["goal"]["rounds"], 2)
            self.assertNotEqual(result["status"], "completed")
            with self.assertRaises(ValueError):
                routing.prepare(
                    "owner",
                    "one",
                    "/goal Run two rounds",
                    str(self.cwd),
                    goal_rounds=3,
                    followup_mode="timer",
                )
            peer.goal = result["goal"]["id"]
            routing.continue_dispatch("owner", "one", "finish", "/goal resume", origin="panel")
            done = self.wait_for("finish")
            self.assertEqual(done["status"], "completed", done)
            self.assertEqual(done["goal"]["phase"], "complete", done)
            self.assertEqual(done["goal"]["rounds"], 3)
            self.assertEqual(done["native_session_id"], result["native_session_id"])
            peer.goal = None
            routing.prepare(
                "owner",
                "two",
                "Pause exercise",
                str(self.cwd),
                dsh_mode="goal",
                goal_rounds=8,
                followup_mode="timer",
            )
            active = self.wait_for("two", True)
            self.assertEqual(active.get("status"), "running", active)
            dsh_options.command("owner", "two", active["attempt_id"], active["goal"]["id"], "pause")
            paused = self.wait_for("two")
            self.assertEqual(paused["goal"]["phase"], "paused", paused)
            routing.continue_dispatch("owner", "two", "third", "/goal resume", origin="panel")
            continued = self.wait_for("third", True)
            self.assertEqual(continued["status"], "running", continued)
            self.assertEqual(continued["native_session_id"], paused["native_session_id"])
            dsh_options.command("owner", "third", continued["attempt_id"], continued["goal"]["id"], "clear")
            stopped = self.wait_for("third")
            self.assertEqual(stopped["goal"]["phase"], "cleared", stopped)
            self.assertGreater(stopped["goal"]["rounds"], paused["goal"]["rounds"])
            with ZipFile(session_export.export("owner", "one", True)["path"]) as z:
                manifest = json.loads(z.read("manifest.json"))
                jobs = manifest["dispatches"]
                self.assertEqual([j["dispatch_id"] for j in jobs], ["one", "finish"])
                self.assertEqual([j["goal"]["rounds"] for j in jobs], [2, 3])
                if routing.run_models.zstd:
                    self.assertFalse(manifest["missing"])
                    native = z.read(manifest["dispatches"][0]["native_log"])
                    self.assertNotIn(b"finish-3", native)
                    self.assertIn(b"finish-3", z.read(jobs[1]["native_log"]))
                    self.assertEqual(native.count(b'"type": "turn/start"'), 2)
