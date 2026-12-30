"""Page membership must be independent of focus, payload trimming and chat cards."""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import test_issue121_panel as panel


class TaskPages(unittest.TestCase):
    setUp = panel.FocusedPanel.setUp
    seed = panel.FocusedPanel.seed

    def read(self, page=0, **overrides):
        args = dict(conversation_id="ag", history_page=page, include_conversation_tasks=True, preview_history=True)
        data = self.server.get_codex_state(**(args | overrides)).structuredContent
        self.assertNotIn("error", data)
        return data

    def test_visible_running_rows_keep_activity_without_loading_offscreen_history(self):
        self.seed(55)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag'")
            db.execute("UPDATE jobs SET status='running',trace=json_set(trace,'$.final_message','') WHERE started<=2")
        for sid in ("thread-0", "thread-1"):
            data = self.read(1, session_id=sid)
            active = [s for s in data["sessions"] if s["status"] == "running"]
            self.assertEqual(len(active), 2)
            for row in active:
                self.assertFalse(row.get("history_preview"))
                self.assertEqual(row["turns"][-1]["cmd_count"], 1)
                self.assertEqual([e["kind"] for e in row["turns"][-1]["events"]], ["command", "file_change"])
        with patch.object(self.routing, "job_trace", wraps=self.routing.job_trace) as trace:
            self.read(0, session_id="thread-0")
            self.assertEqual([c.args[1]["id"] for c in trace.call_args_list], ["job-0"])

    def test_fallback_focus_and_null_legacy_reply(self):
        self.seed(2)
        data = self.read(session_id="expired")
        focus = next(s for s in data["sessions"] if s["session_id"] == data["selected_key"][2])
        self.assertFalse(focus.get("history_preview"))
        self.assertEqual(len(focus["turns"][-1]["events"]), 2)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace=json_set(trace,'$.final_message',NULL),updated=100")
        self.assertEqual(self.read(query="task")["history_total"], 2)
        text = self.dashboard.text_snapshot("thread-1", "job-1", "ag")
        self.assertEqual(text["sessions"][0]["turns"][0]["final_message"], "")

    def test_codex_launch_before_thread_started_hydrates_matching_rollout(self):
        from datetime import datetime
        stamp = "2026-11-26T10:00:00Z"
        entry = dict(dispatch_id="first", status="running", started_at=stamp, target_root="/workspace/demo",
                     prompt_preview="Inspect cache", dispatcher_model="dispatcher")
        self.dashboard.DISPATCH_LOG.write_text(json.dumps([entry]), encoding="utf-8")
        message = dict(type="item_completed", turn_id="t1",
                       item=dict(type="UserMessage", content=[dict(text="Inspect cache")]))
        self.host.write_rollout("sid", (stamp, "turn_context", {"turn_id":"t1"}), (stamp, "event_msg", message))
        with patch.object(self.routing, "now_ms", return_value=int(datetime.fromisoformat(
                "2026-11-26T10:02:00+00:00").timestamp()*1000)):
            state = self.dashboard.task_page(stamp="", conversation="", deck="", query="", page=0, limit=15, sid="sid")
            row, = state["sessions"]
            self.assertEqual(row["dispatch_ids"], ["first"])
            self.assertFalse(row.get("history_preview"))
            text = self.dashboard.text_snapshot("sid", "first", "")
            self.assertEqual(text["sessions"][0]["turns"][0]["prompt"], "Inspect cache")
            self.assertFalse(self.dashboard.text_snapshot("sid", "other", "")["sessions"])
            self.assertFalse(self.dashboard.text_snapshot("sid", "first", "other")["sessions"])

    def test_boundaries(self):
        self.seed(123)
        for n in (123, 101, 100, 99, 51, 50, 49, 16, 15, 14, 2, 1, 0):
            with self.routing.connection(True) as db:
                db.execute("UPDATE jobs SET conversation='ag'")
                db.execute("DELETE FROM jobs WHERE started>?", (n,))
            global_view = 14 <= n <= 16
            size = 15 if global_view else 50
            keys = []
            for page in range(max(1, (n + size - 1)//size)):
                state = self.read(page, all_history=global_view)
                self.assertEqual((state["deck_total"], state["history_total"]), (n, n))
                self.assertEqual(state["history_more"], (page+1)*size < n)
                self.assertEqual(sum(state["deck_status_counts"].values()), n)
                if not global_view:
                    self.assertEqual(state["deck_keys"], state["history_keys"])
                keys.extend(state["history_session_ids"])
            self.assertEqual(keys, [f"thread-{i}" for i in reversed(range(n))])
            self.assertEqual(self.read(999999, all_history=global_view)["history_page"], max(0, (n-1)//size))

    def test_deep_page_and_live_revision(self):
        self.seed(123)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag'")
        args = dict(session_id="thread-122")
        state = self.read(1, **args)
        self.assertEqual(len(state["sessions"]), 51)
        self.assertEqual(state["selected_page"], 0)
        with patch.object(self.routing, "job_trace", wraps=self.routing.job_trace) as traces:
            third = self.read(2, **args)
            self.assertEqual([c.args[1]["id"] for c in traces.call_args_list], ["job-122"])
            self.assertEqual(len(third["deck_keys"]), 23)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='running',started=300,updated=301 WHERE id='job-0'")
        held = self.read(1, list_revision=state["list_revision"], **args)
        self.assertFalse(held.get("list_updated"))
        self.assertEqual(held["history_keys"], state["history_keys"])
        self.assertEqual(held["running_target"]["key"][-1], "thread-0")
        self.assertEqual(held["running_target"]["page"], 2)
        self.assertEqual(self.read()["history_session_ids"][0], "thread-122")
        with self.routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
                created,started,updated,trace) SELECT 'recent',conversation,'new',cwd,mode,effort,'',executor,
                'running',500,501,502,'{}' FROM jobs WHERE id='job-1'""")
        refreshed = self.read(1, list_revision=state["list_revision"])
        self.assertTrue(refreshed["list_updated"])
        self.assertEqual(refreshed["history_keys"], state["history_keys"])
        with self.routing.connection(True) as db:
            db.execute("DELETE FROM jobs WHERE id='job-122'")
        after = self.read(1, list_revision=state["list_revision"], **args)
        self.assertNotIn("thread-122", [s["session_id"] for s in after["sessions"]])
        self.assertEqual(after["deck_total"], 123)

    def test_search_and_deck(self):
        self.seed(70)
        state = self.read(0, all_history=True, browse_owner="other", query="response 12", deck_page=1)
        self.assertEqual(state["history_total"], 1)
        self.assertEqual(state["deck_total"], 68)
        self.assertEqual(len(state["deck_keys"]), 18)
        self.assertEqual(state["history_session_ids"], ["thread-12"])

    def test_normal_dsh_without_override_is_visible_only_for_a_started_attempt(self):
        import dsh_alerts
        self.seed(4)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag'")
            db.execute("UPDATE jobs SET attempt_id=NULL WHERE id='job-1'")
            db.execute("UPDATE jobs SET started=NULL,status='pending' WHERE id='job-2'")
            db.execute("UPDATE jobs SET executor='codex' WHERE id='job-3'")
        for installed in (False, True):
            if installed:
                with self.routing.connection(True) as db:
                    dsh_alerts.install(db)
                    db.execute("INSERT INTO monitor_receipt_policy VALUES ('job-1','unknown','off','test',NULL)")
            turns = {t["dispatch_id"]:t for s in self.read(session_id="thread-0")["sessions"]
                     for t in s["turns"] if t.get("dispatch_id")}
            self.assertEqual(turns["job-0"]["receipt_policy"], "normal")
            self.assertNotIn("job-2", turns)  # Waiting for approval, still outside history.
            for key in ("job-1", "job-3"):
                self.assertNotIn("receipt_policy", turns[key])

    def test_receipts_and_run_order(self):
        import dsh_alerts
        self.seed(4)
        with self.routing.connection(True) as db:
            dsh_alerts.install(db)
            db.execute("UPDATE jobs SET conversation='ag'")
            db.execute("UPDATE jobs SET native_session_id='thread-0' WHERE id IN ('job-1','job-3')")
            db.execute("UPDATE jobs SET status='running' WHERE id IN ('job-2','job-3')")
            db.execute("UPDATE jobs SET updated=9999 WHERE id='job-2'")
            db.executemany("INSERT INTO monitor_receipt_policy VALUES (?,?,'off','private',NULL)",
                           [('job-0','silent'),('job-1','normal'),('job-3','unknown')])
        result = self.read(session_id="thread-0")
        self.assertEqual(result["history_session_ids"], ["thread-2","thread-0"])
        self.assertEqual([t.get("receipt_policy") for t in next(s for s in result["sessions"] if s["session_id"]=="thread-0")["turns"]], ["silent","normal",None])
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(self.read(query="response 1")["history_total"], 1)

    def test_history_resolves_external_root_only_for_possible_external_chats(self):
        import dispatch_workspace as ws
        root = self.host.path / "scratch"
        outside = self.host.path / "external"
        with patch.object(ws, "external_root", return_value=outside) as resolve:
            self.assertFalse(ws.scratch_session(root / "project", root))
            self.assertTrue(ws.scratch_session(root / "codex-tasks" / "task-1", root))
            self.assertTrue(ws.scratch_session(root / "conversations" / "chat-1", root))
            resolve.assert_not_called()
            self.assertTrue(ws.scratch_session(outside / "conversations" / "chat-1", root))
            resolve.assert_called_once_with()
            self.assertFalse(ws.scratch_session(outside / "other" / "chat-1", root))

    def test_mixed_rows_handoff_and_unbound_launches(self):
        self.seed(6)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET native_session_id='shared', trace=json_set(trace,'$.session_id','shared')")
            db.execute("UPDATE jobs SET executor='codex' WHERE id IN ('job-2','job-3')")
            db.execute("UPDATE jobs SET started=NULL, status='pending' WHERE id='job-5'")
        state = self.read(all_history=True, session_id="shared", focus_owner="other", focus_executor="codex")
        self.assertEqual(state["history_total"], 3)
        self.assertEqual(state["deck_total"], 0)
        self.assertEqual(len(set(map(tuple,state["history_keys"]))), 3)
        focus, = [r for r in state["sessions"] if not r.get("history_preview")]
        self.assertEqual(focus["dispatch_ids"], ["job-2","job-3"])
        self.assertEqual(self.read()["history_total"], 0)
        self.assertNotIn("response 4", json.dumps(self.read(session_id="shared")))

    def test_large_page_never_drops_a_key(self):
        self.seed(51)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag', prompt=?", ("跨页🙂"*5000,))
            db.execute("UPDATE jobs SET trace=json_set(trace,'$.final_message',?)", ("长答复"*100000,))
        data = self.read(session_id="thread-0")
        self.assertLessEqual(self.server._payload_size(data),750000)
        self.assertEqual(len(data["sessions"]),51)
        self.assertEqual(data["history_session_ids"],[s["session_id"] for s in data["sessions"][:50]])
        self.assertIn("prompt_revision", data["sessions"][-1]["turns"][0])

    def test_poll_and_incremental_update(self):
        self.seed(22)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag'")
        data = self.read()
        with patch.object(self.dashboard, "_build_state", wraps=self.dashboard._build_state) as build:
            self.assertFalse(self.read(last_fingerprint=data["fingerprint"])["changed"])
            self.assertEqual(build.call_count,0)
            with self.routing.connection(True) as db:
                db.execute("UPDATE jobs SET updated=999 WHERE id='job-2'")
            updated = self.read()
            self.assertEqual(updated["history_keys"], data["history_keys"])
            self.assertEqual(next(s for s in updated["sessions"] if s["session_id"] == "thread-2")["updated_ms"], 999)
            self.assertTrue(all(call.kwargs.get("selection") for call in build.call_args_list))

    def test_global_poll_ignores_unowned_desktop_writes_but_tracks_its_quota(self):
        self.seed(1)
        d = self.dashboard
        path = self.host.write_rollout("outside")
        path.write_text(path.read_text("utf-8").replace('"exec"', '"vscode"'), encoding="utf-8")
        db = self.host.path / "state_5.sqlite"
        with closing(sqlite3.connect(db)) as con:
            con.execute("CREATE TABLE threads(id, rollout_path, cwd, created_at, updated_at, model, "
                        "reasoning_effort, tokens_used, source)")
            con.execute("INSERT INTO threads VALUES ('outside',?,'',1,1,'','',0,'vscode')", (str(path),))
            con.commit()
            first = self.read(all_history=True)
            con.execute("UPDATE threads SET updated_at=2, tokens_used=100")
            con.commit()
        with path.open("a", encoding="utf-8") as stream:
            stream.write('\n{"type":"turn_context","payload":{"turn_id":"private"}}\n')
        with patch.object(d, "_build_state", wraps=d._build_state) as build:
            result = self.read(all_history=True, last_fingerprint=first["fingerprint"])
            self.assertFalse(result["changed"])
            build.assert_not_called()
            quota = {"limit_id": "codex", "updated_ms": 1000}
            with patch.object(d, "latest_codex_quota", return_value=quota):
                updated = self.read(all_history=True, last_fingerprint=first["fingerprint"])
            self.assertTrue(updated["changed"])
            self.assertEqual(updated["codex_quota"], quota)
            self.assertEqual(first["history_keys"], updated["history_keys"])
            self.assertFalse(any(c.kwargs.get("catalog") for c in build.call_args_list))

    def test_changed_native_log_refreshes_only_its_session_and_reorders_history(self):
        self.seed(1)
        d = self.dashboard
        stamp = "2026-11-26T10:00:00Z"
        def write(sid, reply):
            return self.host.write_rollout(sid, (stamp, "turn_context", {"turn_id": sid}),
                (stamp, "event_msg", {"type": "task_complete", "turn_id": sid, "last_agent_message": reply}))
        for sid in ("a", "b", "c"):
            write(sid, "before")
        args = dict(all_history=True, session_id="thread-0", dispatch_id="job-0")
        first = self.read(**args)
        self.assertEqual(first["history_total"], 4)
        path = write("a", "different result")
        with patch.object(d, "parse_rollout", wraps=d.parse_rollout) as parse:
            second = self.read(last_fingerprint=first["fingerprint"], **args)
        self.assertEqual([Path(c.args[0]) for c in parse.call_args_list], [path])
        self.assertTrue(parse.call_args.kwargs["summary_only"])
        self.assertEqual(second["history_session_ids"][0], "a")
        self.assertEqual(second["sessions"][0]["turns"][-1]["final_message"], "different result")
        self.assertFalse(self.read(last_fingerprint=second["fingerprint"], **args)["changed"])
        path.unlink()
        after = self.read(last_fingerprint=second["fingerprint"], **args)
        self.assertEqual(after["history_total"], 3)
        self.assertNotIn("a", after["history_session_ids"])
        write("d", "newly discovered")
        self.assertIn("d", self.read(last_fingerprint=after["fingerprint"], **args)["history_session_ids"])

    def test_large_catalog_rebuild_keeps_compressed_summaries_and_legacy_launches(self):
        d = self.dashboard
        if not d.run_models.zstd:
            self.skipTest("requires Zstandard")
        stamp = "2026-11-26T10:00:00Z"
        for i in range(140):
            sid = f"log-{i}"
            path = self.host.write_rollout(sid, (stamp, "turn_context", {"turn_id": sid}),
                (stamp, "event_msg", {"type": "task_complete", "turn_id": sid}))
            with d.run_models.zstd.open(path.with_suffix(".jsonl.zst"), "wb") as stream:
                stream.write(path.read_bytes())
            path.unlink()
            for transcript in d.run_models.transcript_paths(sid)[:2]:
                transcript.parent.mkdir(parents=True, exist_ok=True)
                transcript.write_text("{}\n", encoding="utf-8")
        opts = dict(conversation="", deck="", query="", page=1, limit=15)
        first = d.task_page(stamp="start", **opts)
        before = d.legacy_dispatch._read.cache_info()
        with patch.object(d, "_parse_rollout", wraps=d._parse_rollout) as parse:
            second = d.task_page(stamp="recheck", **opts)
        self.assertEqual(second["history_total"], 140)
        self.assertEqual(second["history_keys"], first["history_keys"])
        self.assertEqual(d.legacy_dispatch._read.cache_info().misses, before.misses)
        parse.assert_not_called()

    def test_panel_prefetch_is_once_read_only_and_rechecks_replaced_files(self):
        d = self.dashboard
        stamp = "2026-11-26T10:00:00Z"
        def write(reply):
            self.host.write_rollout("check", (stamp, "turn_context", {"turn_id": "one"}),
                (stamp, "event_msg", {"type": "task_complete", "turn_id": "one", "last_agent_message": reply}))
        write("old")
        with patch.object(d, "recover_launchers", side_effect=AssertionError("write")), \
             patch.object(d, "remember_codex_quota", side_effect=AssertionError("quota")), \
             patch.object(d.threading, "Thread") as start:
            with patch.dict(d.os.environ, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY="1"):
                d.warm_panel_history()
                start.assert_not_called()
            with patch.dict(d.os.environ, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY="0"):
                self.server.codex_monitor_html()
                self.server.codex_monitor_html()
                start.assert_called_once()
                start.return_value.start.assert_called_once()
                start.call_args.kwargs["target"]()
        with patch.object(d, "_parse_rollout", wraps=d._parse_rollout) as parse:
            d._build_state(-1, "", "", "", "", catalog=True)
            parse.assert_not_called()
        write("new reply")
        self.assertEqual(self.read(all_history=True)["sessions"][0]["turns"][0]["final_message"], "new reply")

    def test_cold_discovery_wait_does_not_exhaust_the_decode_budget(self):
        d = self.dashboard
        stamp = "2026-11-26T10:00:00Z"
        path = self.host.write_rollout("early", (stamp, "turn_context", {"turn_id": "one"}),
            (stamp, "event_msg", {"type": "task_complete", "turn_id": "one", "last_agent_message": "ready"}))
        records = [{"rollout_path": str(path)}]
        with patch.object(d, "time", wraps=d.time) as clock, \
             patch.object(d, "collect_exec_threads", return_value=records), \
             patch.object(d.legacy_dispatch, "history") as legacy:
            # A launch burst stalls discovery for longer than the old wall budget.
            clock.monotonic.side_effect = [0., 4., 5.]
            clock.thread_time.return_value = 0.1
            d._warm_summaries()
            legacy.assert_called_once()
            with patch.object(d, "_parse_rollout", side_effect=AssertionError("foreground reparse")):
                self.assertEqual(d.parse_rollout(path, summary_only=True)[0]["final_message"], "ready")
            clock.thread_time.side_effect = [0., 3.5]
            with patch.object(d, "parse_rollout") as read:
                d._warm_summaries()
                read.assert_not_called()
                legacy.assert_called_once()

    def test_embedded_http_schedules_one_shared_read_only_after_successful_bind(self):
        d = self.dashboard
        self.seed(1)
        self.host.write_rollout("ready")
        with patch.object(d, "ThreadingHTTPServer") as http, patch.object(d.threading, "Timer") as timer, \
             patch.object(d.threading, "Thread") as thread, patch.dict(d.os.environ, ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY="1"):
            self.server._start_embedded_http_server()
            timer.assert_not_called()
            d.os.environ["ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY"] = "0"
            http.side_effect = OSError("already in use")
            self.server._start_embedded_http_server()
            timer.assert_not_called()
            http.side_effect = None
            self.server._start_embedded_http_server()
            timer.assert_called_once_with(1.0, d.warm_http_history)
            timer.return_value.start.assert_called_once()
            self.assertFalse(d._warm_started)
            thread.reset_mock()
            d.warm_http_history()
            self.server.codex_monitor_html()
            thread.assert_called_once()
            self.assertIs(thread.call_args.kwargs["target"], d._warm_summaries)

    def test_http_timer_defers_to_an_existing_read_and_ignores_empty_profiles(self):
        d = self.dashboard
        path = self.host.write_rollout("ready", ("2026-11-26T10:00:00Z", "turn_context", {"turn_id":"a"}))
        with patch.object(d, "warm_panel_history") as warm:
            d.warm_http_history()
            self.seed(1)
            d.parse_rollout(path, summary_only=True)
            d.warm_http_history()
            warm.assert_not_called()

    def test_direct_catalog_shares_archive_with_quota_but_rechecks_replacements(self):
        import os
        d = self.dashboard
        if not d.run_models.zstd:
            self.skipTest("requires Zstandard")
        self.seed(1)
        ts = "2026-11-26T10:00:00Z"
        def archive(used):
            path = self.host.write_rollout("large", (ts, "turn_context", {"turn_id": "t"}),
                (ts, "event_msg", dict(type="token_count", rate_limits={"primary": {"used_percent":used}})),
                (ts, "event_msg", dict(type="task_complete", last_agent_message=str(used))))
            target = path.with_suffix(".jsonl.zst")
            with d.run_models.zstd.open(target, "wb") as stream:
                stream.write(path.read_bytes() + b"\n" + os.urandom(96 * 1024).hex().encode() + b"\n")
            path.unlink()
            return target
        path = archive(20)
        with closing(sqlite3.connect(self.host.path / "state_5.sqlite")) as db:
            db.execute("CREATE TABLE threads(id,rollout_path,cwd,created_at,updated_at,model,reasoning_effort,tokens_used,source)")
            db.execute("INSERT INTO threads VALUES('large',?,'',1,2,'','',0,'exec')", (str(path),))
            db.commit()
        with patch.object(d, "open_rollout", wraps=d.open_rollout) as reads:
            data = self.read(all_history=True, session_id="thread-0", dispatch_id="job-0")
        self.assertEqual(data["codex_quota"]["primary"]["remaining_percent"], 80.)
        self.assertEqual(data["history_total"], 2)
        self.assertEqual(sum(call.args[0] == path for call in reads.call_args_list), 2)  # Header and summary.
        with patch.object(d, "_preload_archives", side_effect=AssertionError("poll prefetch")):
            self.read(all_history=True, last_fingerprint=data["fingerprint"])
        archive(5)
        changed = self.read(all_history=True, session_id="thread-0", dispatch_id="job-0")
        self.assertEqual(changed["codex_quota"]["primary"]["remaining_percent"], 95.)
        self.assertEqual(next(s for s in changed["sessions"] if s["session_id"] == "large")["turns"][0]["final_message"], "5")

    def test_cold_concurrent_header_has_one_reader_and_rechecks_new_generation(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        d = self.dashboard
        path = self.host.write_rollout("once")
        opened, requested, release = Event(), Event(), Event()
        original = d.open_rollout
        def slow(*args, **kwargs):
            opened.set()
            self.assertTrue(release.wait(5))
            return original(*args, **kwargs)
        def second():
            requested.set()
            return d.read_session_header(path)
        with ThreadPoolExecutor(2) as pool, patch.object(d, "open_rollout", side_effect=slow) as reader:
            one = pool.submit(d.read_session_header, path)
            self.assertTrue(opened.wait(5))
            two = pool.submit(second)
            self.assertTrue(requested.wait(5))
            release.set()
            self.assertEqual(one.result(timeout=5)["session_id"], "once")
            self.assertEqual(one.result(), two.result(timeout=5))
            reader.assert_called_once()
        path.write_text(json.dumps(dict(type="session_meta", payload=dict(source="exec", id="replaced-id"))) + "\n",
                        encoding="utf-8")
        self.assertEqual(d.read_session_header(path)["session_id"], "replaced-id")

    def test_direct_scan_bounds_parallel_reads_shares_misses_and_preserves_order(self):
        from collections import Counter
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, Lock
        d = self.dashboard
        records = [(i, self.host.path / f"{i}.jsonl", (7, 1)) for i in range(271)]
        calls = Counter()
        guard, first, other = Lock(), Event(), Event()
        active = peak = 0
        def read(path, stamp):
            nonlocal active, peak
            with guard:
                calls[path, stamp] += 1
                active += 1
                peak = max(active, peak)
            try:
                if path == records[0][1]:
                    first.set()
                    if not other.wait(5):
                        raise TimeoutError("header reads serialized")
                else:
                    if not first.wait(5):
                        raise TimeoutError("first header not started")
                    other.set()
                return (path.stem, stamp)
            finally:
                with guard:
                    active -= 1
        with patch.object(d, "_read_header", side_effect=read), ThreadPoolExecutor(2) as callers:
            a = callers.submit(list, d._with_headers(records))
            self.assertTrue(first.wait(5))
            b = callers.submit(list, d._with_headers(records[::-1]))
            values = a.result(timeout=10)
            self.assertEqual(values, b.result(timeout=10)[::-1])
            self.assertEqual([i for i, _, _, _ in values], list(range(271)))
            self.assertEqual([h[0] for _, _, _, h in values], [str(i) for i in range(271)])
            self.assertGreaterEqual(peak, 2)
            self.assertLessEqual(peak, 16)
            self.assertEqual(len(calls), 271)
            self.assertEqual(set(calls.values()), {1})
            with patch.object(d._header_pool, "submit", side_effect=AssertionError("hot read scheduled")):
                self.assertEqual(list(d._with_headers(records)), values)
            self.assertEqual(d._session_header(records[0][1], (8, 2)), ("0", (8, 2)))
            self.assertEqual(len(calls), 272)

    def test_direct_scan_missing_and_bad_headers_do_not_drop_valid_neighbors(self):
        d = self.dashboard
        left, right = self.host.write_rollout("left"), self.host.write_rollout("right")
        broken = left.with_name("rollout-broken.jsonl")
        broken.write_bytes(b'{"type":')
        paths = [left, broken, left.with_name("missing.jsonl"), right]
        with patch.object(d._header_pool, "submit", side_effect=RuntimeError("shutdown")):
            first = list(d._with_headers((i, p, d.run_models.signature(p)) for i, p in enumerate(paths)))
        self.assertEqual([h and h["session_id"] for _, _, _, h in first], ["left", None, None, "right"])
        broken.write_bytes(left.read_bytes())
        self.assertEqual(d.read_session_header(broken)["session_id"], "left")

    def test_multi_row_detail_batches_ids_session_aliases_and_scopes(self):
        import dsh_context
        self.seed(205)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag' WHERE id != 'job-204'")
            db.execute("UPDATE jobs SET native_session_id=NULL WHERE id='job-202'")
            db.execute("UPDATE jobs SET resume='thread-203',native_session_id=NULL,trace=json_remove(trace,'$.session_id') WHERE id='job-203'")
        ids = [f"job-{i}" for i in range(202)] + ["thread-202", "thread-203", "job-204"]
        with patch.object(dsh_context, "catalog_heads", wraps=dsh_context.catalog_heads) as heads:
            state = self.dashboard._build_state(-1, "", "", "ag", "", selection=([], ids, [], 0), detail=True)
        heads.assert_called_once()
        turns = [t for s in state["sessions"] for t in s["turns"]]
        self.assertEqual(len(turns), 204)
        self.assertEqual({t["dispatch_id"] for t in turns}, {f"job-{i}" for i in range(204)})
        self.assertTrue(all(t["conversation_id"] == "ag" for t in turns))

    def test_summary_fast_filter_preserves_replies_and_legacy_formats(self):
        d = self.dashboard
        def line(kind, payload):
            row = dict(timestamp="2026-11-26T10:00:00Z", ordinal=10, type=kind, payload=payload)
            return (json.dumps(row, separators=(",", ":")) + "\n").encode()
        noise = [line("response_item", dict(type="message", id="msg", role="developer", content="message")),
                 line("response_item", dict(type="function_call_output", output="task_complete")),
                 line("world_state", dict(type="message"))]
        keep = [line("response_item", dict(type="message", id="a", role=role, content="answer"))
                for role in ("user", "assistant")]
        keep += [line("event_msg", dict(type="item_completed", item=dict(type="UserMessage"))),
                 line("event_msg", dict(type="task_complete", last_agent_message="world_state")),
                 b'{"payload": {"type": "user_message"}, "type": "event_msg"}\n']
        self.assertEqual(list(d.rollout_lines(noise + keep, True)), [s.decode() for s in keep])
        self.assertEqual(list(d.rollout_lines(noise + keep, False)), [s.decode() for s in noise + keep])

    def test_batch_dsh_projection_still_filters_each_owner_and_removed_session(self):
        import dsh_context
        folder = self.host.path / "projection"
        folder.mkdir()
        with closing(sqlite3.connect(folder / "projections.sqlite")) as db:
            db.execute("CREATE TABLE heads(sid,rev,snapshot)")
            db.execute("CREATE TABLE removed(sid)")
            db.execute("CREATE TABLE sync_issues(sid, reason)")
            db.execute("INSERT INTO removed VALUES ('session-b')")
            db.execute("INSERT INTO sync_issues VALUES ('session-a','retry')")
            data = dict(conversation="ag", turns=[dict(time=1, seq=1, request="monitor-1", reply="own"),
                        dict(time=2, seq=2, owner="other", request="monitor-2", reply="hidden")])
            for sid in ("session-a", "session-b"):
                db.execute("INSERT INTO heads VALUES (?,1,?)", (sid, json.dumps(data)))
            db.commit()
        with patch.object(dsh_context, "_root", return_value=folder):
            heads = dsh_context.catalog_heads(["session-a", "session-b"])
            self.assertEqual(set(heads), {"session-a"})
            first = dsh_context.live("ag", "session-a", requests={"monitor-1"}, heads=heads)
            self.assertEqual(first, dsh_context.live("ag", "session-a", requests={"monitor-1"}))
            self.assertEqual(first["sync_issue"], "retry")
            self.assertNotIn("hidden", json.dumps(first))
            self.assertEqual(dsh_context.live("ag", "session-b", heads=heads), {})

    def test_native_schedule_start_and_missing_time(self):
        from history_page import order
        def row(sid, start, external=None):
            return dict(session_id=sid, conversation_id="ag", status="running", updated_ms=900, turns=[
                dict(status="running", dispatch_id=sid, dispatch_created_ms=start or 0, started_ms=start, dsh_external_running=bool(external),
                     dsh_external_started_ms=external)])
        rows = [row("a",None),row("b",100),row("d",1,101),row("c",100)]
        self.assertEqual([s["session_id"] for s in sorted(rows,key=order)],["b","c","d","a"])

    def test_continuation_and_wake_keep_original_page_while_new_dispatch_leads(self):
        self.seed(103)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag'")
        expected = [f"thread-{i}" for i in reversed(range(103))]
        before = self.read(2)
        with self.routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
                created,started,updated,trace,native_session_id,attempt_id,parent_dispatch_id)
                SELECT 'continued',conversation,'continue',cwd,mode,effort,native_session_id,executor,'running',
                600,601,602,trace,native_session_id,'new-attempt',id FROM jobs WHERE id='job-0'""")
            db.execute("UPDATE jobs SET status='running',started=700,updated=701 WHERE id='job-1'")
        def verify():
            result = []
            for i in range(3):
                page = self.read(i)
                self.assertEqual(page["history_keys"], page["deck_keys"])
                result.extend(page["history_session_ids"])
            self.assertEqual(result, expected)
        verify()
        self.assertEqual(self.read(2)["list_revision"], before["list_revision"])
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed',updated=800 WHERE status='running'")
            db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
                created,updated,trace,attempt_id) SELECT 'new',conversation,'new',cwd,mode,effort,'',executor,
                'running',801,802,'{"batch_launch":"queued"}','new-job' FROM jobs WHERE id='job-0'""")
        expected.insert(0, "new")
        verify()

    def test_web_and_mcp_share_order_and_scope(self):
        import threading
        from http.client import HTTPConnection
        self.seed(53)
        with self.routing.connection(True) as db:
            db.execute("UPDATE jobs SET conversation='ag' WHERE id!='job-5'")
        class Quiet(self.dashboard.DashboardHandler):
            def log_message(self, *_):
                pass
        with self.dashboard.ThreadingHTTPServer(("127.0.0.1",0), Quiet) as http:
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                for page in (0, 1, 999999):
                    mcp = self.read(page, session_id="thread-52")
                    conn = HTTPConnection(*http.server_address, timeout=10)
                    try:
                        conn.request("GET", "/api/state?scope=current&conversation_id=ag&preview=1"
                                     f"&session_id=thread-52&limit=50&page={page}")
                        web = json.load(conn.getresponse())
                    finally:
                        conn.close()
                    for key in ("history_total","deck_total","history_page","deck_page","deck_keys",
                                "history_keys","list_revision","selected_page","deck_status_counts"):
                        self.assertEqual(web[key], json.loads(json.dumps(mcp[key])))
                    self.assertNotIn("thread-5", web["history_session_ids"])
            finally:
                http.shutdown()
                thread.join()
