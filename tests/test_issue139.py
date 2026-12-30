"""Bound work per refresh without weakening update or dispatch checks."""
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import test_continue_dispatch as base
import test_issue121_panel as panel
import test_updates
import dispatch_worker
import dsh_native
import routing
import updates


class PeriodicChecks(unittest.TestCase):
    setUp = test_updates.UpdateTests.setUp

    def test_unchanged_tree_skips_file_reads_and_still_detects_replacement(self):
        entry = self.target / "server.py"
        entry.write_bytes(b"before")
        stamp = entry.stat()
        probe = updates.RuntimeProbe()
        self.addCleanup(probe.watch.close)
        before = probe.read(self.target, 0)
        self.assertEqual(before, updates.runtime_build(self.target))
        original = Path.read_bytes
        reads = []
        def read(path):
            if path == entry:
                reads.append(path)
            return original(path)
        with patch.object(Path, "read_bytes", read):
            self.assertEqual(probe.read(self.target, 3), before)
            self.assertFalse(reads)
            self.assertEqual(probe.read(self.target, 61), before)
            self.assertEqual(reads, [entry])
            entry.write_bytes(b"edited")
            os.utime(entry, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertNotEqual(probe.read(self.target, 65), before)
            entry.write_bytes(b"before")
            self.assertEqual(probe.read(self.target, 69), before)
            entry.unlink()
            self.assertNotEqual(probe.read(self.target, 72), before)

    def test_failed_watch_never_reuses_a_windows_snapshot(self):
        if os.name != "nt":
            self.skipTest("Windows directory notifications")
        probe = updates.RuntimeProbe()
        with patch.object(probe.watch, "quiet", return_value=False), \
                patch.object(updates, "runtime_build", side_effect=["ok", "", "restored"]):
            self.assertEqual([probe.read(self.target, n) for n in range(3)], ["ok", "", "restored"])


class HistoryActivity(unittest.TestCase):
    setUp = panel.FocusedPanel.setUp
    seed = panel.FocusedPanel.seed

    def test_empty_wal_recreation_does_not_reset_idle_history(self):
        self.seed(3)
        db = routing.database()
        wal = db.with_name(db.name + "-wal")
        def poll(previous=""):
            return self.server.get_codex_state(all_history=True, history_page=0, preview_history=True,
                include_conversation_tasks=True, last_fingerprint=previous).structuredContent
        with patch.object(self.dashboard.time, "time", return_value=1800000001):
            first = poll()
            # The last read/write connection can remove an empty WAL. A
            # subsequent read-only panel connection creates it again.
            with closing(sqlite3.connect(db)) as reader:
                reader.execute("SELECT count(*) FROM jobs").fetchone()
            wal.touch()
            self.assertEqual(wal.stat().st_size, 0)
            os.utime(wal, (1700000000, 1700000000))
            with patch.object(self.dashboard, "_build_state", wraps=self.dashboard._build_state) as build:
                self.assertFalse(poll(first["fingerprint"])["changed"])
                build.assert_not_called()
            with closing(sqlite3.connect(db)) as writer:
                writer.execute("UPDATE jobs SET updated=456 WHERE id='job-0'")
                writer.commit()
                self.assertGreater(wal.stat().st_size, 0)
                updated = poll(first["fingerprint"])
                self.assertTrue(updated["changed"])
                row = next(s for s in updated["sessions"] if s["session_id"] == "thread-0")
                self.assertEqual(row["updated_ms"], 456)
                writer.execute("UPDATE jobs SET updated=789 WHERE id='job-0'")
                writer.commit()
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            self.assertTrue(poll(updated["fingerprint"])["changed"])

    def test_id_lookup_keeps_unowned_desktop_threads_out_of_history(self):
        db = self.host.path / "state_5.sqlite"
        with closing(sqlite3.connect(db)) as con:
            con.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, rollout_path, cwd, created_at, "
                        "updated_at, model, reasoning_effort, tokens_used, source TEXT)")
            con.execute("CREATE INDEX idx_threads_source ON threads(source)")
            for sid, source in (("local", "exec"), ("owned", "vscode"), ("other", "vscode")):
                path = self.host.write_rollout(sid)
                path.write_text(path.read_text("utf-8").replace('"exec"', json.dumps(source)), encoding="utf-8")
                con.execute("INSERT INTO threads VALUES (?,?,'',1,1,'','',0,?)", (sid, str(path), source))
            con.commit()
        rows = self.dashboard.collect_exec_threads(0, {"local", "owned", "other"},
            scan_sessions=False, owned={"owned": None})
        self.assertEqual({s["session_id"] for s in rows}, {"local", "owned"})

    def test_progress_merges_only_the_changed_job_then_rebuilds_on_terminal(self):
        self.seed(31)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='running',updated=? WHERE id='job-0'", (routing.now_ms(),))
        def poll(previous=""):
            return self.server.get_codex_state(conversation_id="ag", history_page=0,
                include_conversation_tasks=True, preview_history=True, all_history=True,
                session_id="thread-0", last_fingerprint=previous).structuredContent
        first = poll()
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET updated=updated+1,trace=json_set(trace,'$.activity_revision',1) WHERE id='job-0'")
        with patch.object(self.dashboard, "_build_state", wraps=self.dashboard._build_state) as build:
            active = poll(first["fingerprint"])
            self.assertTrue(active["changed"])
            self.assertEqual(first["history_keys"], active["history_keys"])
            self.assertTrue(build.call_count)
            self.assertTrue(all(c.kwargs.get("selection") for c in build.call_args_list))
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed',updated=updated+1 WHERE id='job-0'")
        final = poll(active["fingerprint"])
        self.assertEqual(next(s for s in final["sessions"] if s["session_id"]=="thread-0")["status"], "completed")
        self.assertFalse(poll(final["fingerprint"])["changed"])

    def test_dsh_log_append_does_not_rebuild_unrelated_history(self):
        self.seed(40)
        with routing.connection(True) as db:
            db.execute("""UPDATE jobs SET status='running',updated=?,native_session_id='session-one',
                trace=json_set(trace,'$.session_id','session-one') WHERE id='job-0'""", (routing.now_ms(),))
        path = self.host.path / "project/session-one/session.v1.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("{}\n")
        with patch.object(self.dashboard.run_models, "dsh_paths",
                          side_effect=lambda sid: [path] if sid == "session-one" else []):
            for all_history in (True, False):
                args = dict(conversation_id="ag", history_page=0, include_conversation_tasks=True,
                            preview_history=True, all_history=all_history, session_id="thread-1")
                first = self.server.get_codex_state(**args).structuredContent
                self.assertNotIn("error", first)
                self.assertEqual(first["selected_key"][2], "thread-1")
                with path.open("a") as stream:
                    stream.write("{}\n")
                with patch.object(self.dashboard, "_build_state", wraps=self.dashboard._build_state) as build:
                    next_state = self.server.get_codex_state(**args, last_fingerprint=first["fingerprint"]).structuredContent
                    self.assertTrue(next_state["changed"])
                    self.assertTrue(build.call_count)
                    self.assertTrue(all(c.kwargs.get("selection") for c in build.call_args_list))

    def test_panel_reuses_connection_without_holding_a_read_snapshot(self):
        self.seed(2)
        with routing.panel_database():
            with routing.connection() as first:
                self.assertEqual(first.execute("SELECT count(*) FROM jobs").fetchone()[0], 2)
            self.assertFalse(first.in_transaction)
            with routing.connection(True) as db:
                self.assertIsNot(db, first)
                db.execute("UPDATE jobs SET prompt='new' WHERE id='job-0'")
            with routing.connection() as second:
                self.assertIs(first, second)
                self.assertEqual(second.execute("SELECT prompt FROM jobs WHERE id='job-0'").fetchone()[0],"new")


class SingleDispatch(unittest.TestCase):
    setUp = base.ContinueTests.setUp

    def test_resident_single_uses_one_stream_without_supervisor_or_cli(self):
        job = dict(id="j", conversation="chat", cwd=str(self.cwd), mode="read-only", effort="low",
                   resume="", prompt="hi", attempt_id="a", dsh_options={})
        def prepare(job, trace, private, env):
            trace["dsh_host"] = {"instance":"loopback"}
            return ["unused"], b"{}"
        def rows(body, connected):
            connected(None)
            yield dict(type="final", text="ok", reason=dict(kind="completed"))
            yield dict(type="closed", ok=True)
        trace = {"events":[]}
        with patch.object(routing, "executable", return_value="dsh"), \
             patch.object(routing, "attempt_cancelled", return_value=False), \
             patch.object(dispatch_worker, "save"), patch.object(routing, "close_open_questions_for_attempt"), \
             patch.object(dsh_native, "prepare", prepare), patch.object(dsh_native, "desktop_rows", side_effect=rows) as stream, \
             patch.object(dispatch_worker.dsh_control, "command", side_effect=AssertionError("extra CLI")), \
             tempfile.TemporaryFile() as diag:
            self.assertEqual(dispatch_worker.run_dsh(job, trace, diag), "completed")
        stream.assert_called_once()
        self.assertEqual(trace["final_message"], "ok")
