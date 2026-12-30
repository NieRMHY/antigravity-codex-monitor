from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "plugin"))

import dashboard_server as dashboard
import server as mcp_server
from state_payload import MAX_PAYLOAD_BYTES, _fit_state
from test_audit_panel import exercise_panel
from test_multitask_ui import chromium


class CodexQuotaTests(unittest.TestCase):
    earlier = "2026-12-09T03:00:00Z"
    later = "2026-12-09T04:00:00Z"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.sessions = self.home / "sessions"
        stack.enter_context(patch.dict(os.environ, {"CODEX_HOME": str(self.home)}))
        stack.enter_context(patch.multiple(
            dashboard, CODEX_HOME=self.home, SESSIONS_DIR=self.sessions,
            STATE_DB=self.home / "state_missing.sqlite", DISPATCH_LOG=self.home / "unused.json"))
        stack.enter_context(patch.object(dashboard, "_QUOTA_FILE_CACHE", OrderedDict()))
        stack.enter_context(patch.object(dashboard, "_QUOTA_STATE", {
            "root": None, "scanned_at": None, "scan": None,
            "quota": None, "source_path": None, "source_stamp": None}))
        stack.enter_context(patch.object(dashboard.workspace_names, "apply_titles"))

    def index_rollouts(self, *paths):
        db_path = self.home / "state_5#%.sqlite"
        with closing(sqlite3.connect(db_path)) as con:
            con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, updated_at INTEGER)")
            con.executemany("INSERT INTO threads VALUES (?, ?, ?)",
                            [(path.stem, str(path), i) for i, path in enumerate(paths)])
            con.commit()
        return db_path

    def write_rollout(self, sid, ts, *, used=8.0, weekly=65.0, reset=1796826787, limit_id="codex", info=None, turn=True, day=("2026", "12", "09")):
        events = [("session_meta", {"id": sid, "source": "exec", "cwd": str(self.home)})]
        if turn:
            events.append(("turn_context", {"turn_id": f"turn-{sid}"}))
        events.append(("event_msg", {
            "type": "token_count",
            "info": info,
            "rate_limits": {
                "limit_id": limit_id,
                "plan_type": "plus",
                "primary": {"used_percent": used, "window_minutes": 300, "resets_at": reset},
                "secondary": {"used_percent": weekly, "window_minutes": 10080, "resets_at": 1796897968},
                "credits": {"has_credits": False, "unlimited": False, "balance": "0"},
            },
        }))
        folder = self.sessions / day[0] / day[1] / day[2]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"rollout-{sid}.jsonl"
        previous = dashboard.run_models.signature(path)
        path.write_text("".join(json.dumps(dict(timestamp=ts, type=kind, payload=payload)) + "\n"
                                for kind, payload in events), encoding="utf-8")
        if previous is not None and dashboard.run_models.signature(path) == previous:
            # An equally sized fixture rewrite can land in the same filesystem clock tick.
            os.utime(path, ns=(path.stat().st_atime_ns, previous[1] + 1_000_000_000))
        return path

    def test_parses_top_level_rate_limits_alongside_usage(self):
        path = self.write_rollout("sample", self.earlier, info={
            "last_token_usage": {"input_tokens": 100, "output_tokens": 20},
            "rate_limits": {"limit_id": "ignored"},
        })
        turns = dashboard.parse_rollout(path)
        self.assertEqual(turns[0]["tokens"]["total"], 120)
        self.assertEqual(turns.quota, {
            "limit_id": "codex",
            "plan_type": "plus",
            "primary": dict(used_percent=8.0, remaining_percent=92.0, window_minutes=300, resets_at_ms=1796826787000),
            "secondary": dict(used_percent=65.0, remaining_percent=35.0, window_minutes=10080, resets_at_ms=1796897968000),
            "updated_ms": dashboard.to_epoch_ms(self.earlier),
        })

    def test_null_info_and_out_of_range_percentages_survive_summary_and_cache(self):
        path = self.write_rollout("sample", self.earlier, used=-3.0, weekly=120.0, reset=0)
        for _ in range(2):
            turns = dashboard.parse_rollout(path, summary_only=True)
            self.assertIsNone(turns[0]["tokens"])
            self.assertEqual(turns.quota["primary"]["remaining_percent"], 100.0)
            self.assertEqual(turns.quota["primary"]["resets_at_ms"], 0)
            self.assertEqual(turns.quota["secondary"]["remaining_percent"], 0.0)

    def test_normalizes_malformed_metadata_without_losing_a_valid_single_window(self):
        primary = dict(used_percent=float("nan"), window_minutes=300)
        secondary = dict(used_percent=18, resets_at=float("inf"), window_minutes=2**53)
        quota = dashboard.parse_rate_limits(dict(primary=primary, secondary=secondary,
                                                 plan_type=["plus"], limit_id={"value": "codex"}), self.later)
        self.assertEqual(quota, dict(primary=None, secondary=dict(
            used_percent=18, remaining_percent=82.0, window_minutes=None, resets_at_ms=None),
            limit_id=None, plan_type=None, updated_ms=dashboard.to_epoch_ms(self.later)))
        with patch.object(dashboard, "to_epoch_ms", side_effect=OverflowError):
            self.assertIsNone(dashboard.parse_rate_limits(dict(secondary=secondary), self.later))

    def test_picks_latest_codex_snapshot_across_sessions_by_event_timestamp(self):
        newer = self.write_rollout("new", self.later, used=25.0)
        older = self.write_rollout("old", self.earlier, used=15.0)
        self.write_rollout("other", "2026-12-09T05:00:00Z", used=70.0, limit_id="other")
        os.utime(newer, ns=(1_000_000_000, 1_000_000_000))
        os.utime(older, ns=(2_000_000_000, 2_000_000_000))
        state = dashboard.build_state()
        self.assertEqual(len(state["sessions"]), 3)
        self.assertEqual(state["codex_quota"]["updated_ms"], dashboard.to_epoch_ms(self.later))
        self.assertEqual(state["codex_quota"]["primary"]["remaining_percent"], 75.0)

    def test_empty_conversation_populates_quota_upstream_and_fit_state_stays_pure(self):
        self.write_rollout("quota-only", self.earlier, turn=False)
        self.write_rollout("unrelated", self.later).write_text('{"incomplete":', encoding="utf-8")
        state = dashboard.build_state(conversation="new-conversation")
        self.assertEqual(state["sessions"], [])
        self.assertEqual(state["codex_quota"]["secondary"]["remaining_percent"], 35.0)

        with patch.object(mcp_server, "dashboard_server_loader", dashboard), \
             patch.object(mcp_server.routing, "dispatch_sandbox", return_value="workspace-write"):
            compact = mcp_server._compact_state(empty=True, context={})
        self.assertEqual(compact["codex_quota"], state["codex_quota"])

        empty_without_quota = dict(history_version=3, sessions=[], server_time_ms=0)
        self.assertNotIn("codex_quota", _fit_state(empty_without_quota, MAX_PAYLOAD_BYTES))

    def test_empty_scoped_payload_finds_newest_quota_and_reuses_fingerprint_scan(self):
        indexed = self.write_rollout("indexed", self.earlier, used=30, turn=False)
        self.write_rollout("unindexed", self.later, used=50, turn=False)
        db_path = self.index_rollouts(indexed)
        with patch.object(mcp_server, "dashboard_server_loader", dashboard), \
             patch.object(mcp_server.routing, "dispatch_sandbox", return_value="workspace-write"), \
             patch.object(dashboard, "STATE_DB", db_path), \
             patch.object(dashboard, "_recent_quota_candidates", wraps=dashboard._recent_quota_candidates) as scan:
            state = mcp_server._compact_state(empty=True, context={}, conversation="new-conversation")
        self.assertEqual(state["codex_quota"]["primary"]["remaining_percent"], 50.0)
        scan.assert_called_once_with()

    def test_scoped_fingerprint_finds_unindexed_quota_with_empty_sqlite_index(self):
        self.write_rollout("unindexed", self.later, used=50, turn=False)
        db_path = self.index_rollouts()
        with patch.object(dashboard, "STATE_DB", db_path):
            result = dashboard.conversation_fingerprint("new-conversation")[-1]
        self.assertEqual(result["primary"]["remaining_percent"], 50.0)

    def test_scoped_discovery_recovers_when_sqlite_index_is_unreadable(self):
        self.write_rollout("unindexed", self.later)
        broken_db = self.home / "broken.sqlite"
        broken_db.write_bytes(b"invalid sqlite database")
        with patch.object(dashboard, "STATE_DB", broken_db):
            self.assertIsNotNone(dashboard.conversation_fingerprint("new-conversation")[-1])

    def test_equal_event_timestamps_prefer_newer_file_in_either_poll_order(self):
        first = self.write_rollout("first", self.later, used=12)
        second = self.write_rollout("second", self.later, used=30)
        os.utime(first, ns=(1_000_000_000, 1_000_000_000))
        os.utime(second, ns=(2_000_000_000, 2_000_000_000))
        for paths in ([first, second], [second, first], [first]):
            quota = dashboard.latest_codex_quota(paths)
            self.assertEqual(quota["primary"]["remaining_percent"], 70.0)
            self.assertEqual(dashboard._QUOTA_STATE["source_path"], second)

    def test_overlay_uses_current_global_quota_after_source_deleted(self):
        path = self.write_rollout("winner", self.later)
        state = dashboard.build_state()
        self.assertIsNotNone(state["codex_quota"])
        path.unlink()
        dashboard.add_conversation_tasks(state, "new-conversation", 25)
        self.assertIsNone(state["codex_quota"])

    def test_rollout_turns_without_source_do_not_publish_quota(self):
        path = self.write_rollout("sample", self.earlier)
        turns = dashboard.RolloutTurns(quota=dashboard.parse_rollout(path).quota)
        self.assertIsNone(turns.quota_source)
        with patch.object(dashboard, "parse_rollout", return_value=turns), \
             patch.object(dashboard, "remember_codex_quota") as remember:
            dashboard.build_state()
        remember.assert_not_called()

    def test_scoped_fingerprint_tracks_updates_and_percentages_from_local_logs(self):
        self.write_rollout("quota-only", self.earlier, turn=False)
        first = dashboard.conversation_fingerprint("new-conversation")[-1]
        self.write_rollout("quota-only", self.later, used=8.0, turn=False)
        second = dashboard.conversation_fingerprint("new-conversation")[-1]
        self.assertGreater(second["updated_ms"], first["updated_ms"])
        self.write_rollout("quota-only", self.later, used=12.0, turn=False)
        third = dashboard.conversation_fingerprint("new-conversation")[-1]
        self.assertEqual(third["updated_ms"], second["updated_ms"])
        self.assertNotEqual(third["primary"]["remaining_percent"], second["primary"]["remaining_percent"])

    def test_quota_file_cache_overwrites_by_path_and_evicts_oldest(self):
        p1 = self.write_rollout("s1", self.earlier, used=10.0)
        dashboard.latest_codex_quota([p1], force_scan=True)
        self.assertEqual(len(dashboard._QUOTA_FILE_CACHE), 1)
        self.write_rollout("s1", self.later, used=22.0)
        q = dashboard.latest_codex_quota([p1])
        self.assertEqual(len(dashboard._QUOTA_FILE_CACHE), 1)
        self.assertEqual(q["primary"]["remaining_percent"], 78.0)
        p2 = self.write_rollout("s2", self.earlier)
        p3 = self.write_rollout("s3", self.earlier)
        with patch.object(dashboard, "_QUOTA_FILE_CACHE_MAX", 2):
            dashboard.latest_codex_quota([p2, p3])
            self.assertEqual(list(dashboard._QUOTA_FILE_CACHE),
                             [dashboard.path_key(p2), dashboard.path_key(p3)])
            with patch.object(dashboard, "open_rollout", wraps=dashboard.open_rollout) as read:
                dashboard.latest_codex_quota([p2])
                read.assert_not_called()
                dashboard.latest_codex_quota([p1])
                read.assert_called_once_with(p1, binary=True)
            self.assertEqual(list(dashboard._QUOTA_FILE_CACHE),
                             [dashboard.path_key(p2), dashboard.path_key(p1)])

    def test_scoped_discovery_ignores_ordinary_external_log_until_quota_changes(self):
        source = self.write_rollout("source", self.earlier)
        external = self.write_rollout("external", self.later, day=("2024", "01", "01"))
        external.write_text('{"type":"event_msg","payload":{"type":"task_complete"}}\n', encoding="utf-8")
        db_path = self.index_rollouts(source, external)
        with dashboard.routing.connection(True) as db:
            db.execute("""INSERT INTO jobs
                (id,conversation,prompt,cwd,mode,effort,resume,executor,status,created,started,updated,
                 native_session_id,native_rollout_path,native_turn_id)
                VALUES ('job','A','','','read-only','','','codex','completed',0,0,0,'source',?,'turn-source')""",
                       (str(source),))

        def touch_thread(updated_at):
            with closing(sqlite3.connect(db_path)) as con:
                con.execute("UPDATE threads SET updated_at=? WHERE id=?", (updated_at, external.stem))
                con.commit()

        with patch.object(dashboard, "STATE_DB", db_path), \
                patch.object(dashboard, "rollout_files", side_effect=AssertionError("global scan")), \
                patch.object(dashboard.time, "time", return_value=1000.0), \
                patch.object(dashboard.time, "monotonic", return_value=0.0) as clock:
            first = dashboard.conversation_fingerprint("A")
            external.write_text('{"type":"event_msg","payload":{"type":"task_complete","extra":1}}\n',
                                encoding="utf-8")
            touch_thread(100)
            clock.return_value = 21.0
            self.assertEqual(dashboard.conversation_fingerprint("A"), first)
            self.write_rollout("external", self.later, used=47.0, day=("2024", "01", "01"))
            touch_thread(101)
            clock.return_value = 22.0
            self.assertEqual(dashboard.conversation_fingerprint("A"), first)
            clock.return_value = 42.0
            latest = dashboard.conversation_fingerprint("A")
            self.assertEqual(latest[:-1], first[:-1])
            self.assertEqual(latest[-1]["primary"]["remaining_percent"], 53.0)
            self.assertEqual(dashboard.build_state(conversation="A")["codex_quota"], latest[-1])

    def test_fingerprints_cap_hot_paths_and_prioritize_running_jobs(self):
        paths = [self.write_rollout(f"job-{i}", self.earlier) for i in range(24)]
        with dashboard.routing.connection(True) as db:
            db.executemany("""INSERT INTO jobs
                (id,conversation,prompt,cwd,mode,effort,resume,executor,status,created,started,updated,
                 native_session_id,native_rollout_path)
                VALUES (?,'A','','','read-only','','','codex',?,0,0,?,?,?)""",
                [(str(i), "running" if i == 0 else "completed", i, f"job-{i}", str(path))
                 for i, path in enumerate(paths)])
        hot = []
        with patch.object(dashboard.routing, "reap_interrupted"), \
                patch.object(dashboard, "recover_launchers"), \
                patch.object(dashboard, "latest_codex_quota", side_effect=lambda paths, **_: hot.append(list(paths))):
            dashboard.conversation_fingerprint("A")
            dashboard.compute_fingerprint()
        expected = [paths[0], *reversed(paths[-(dashboard._QUOTA_HOT_PATH_LIMIT - 1):])]
        self.assertEqual(hot, [expected, expected])

    def test_source_reselects_on_loss_of_quota_and_clears_when_deleted(self):
        old = self.write_rollout("old", self.earlier, used=15.0)
        winner = self.write_rollout("winner", self.later, used=25.0)
        self.assertEqual(dashboard.latest_codex_quota()["primary"]["remaining_percent"], 75.0)
        winner.write_text('{"type":"event_msg","payload":{"type":"task_complete"}}\n', encoding="utf-8")
        self.assertEqual(dashboard.latest_codex_quota()["primary"]["remaining_percent"], 85.0)
        self.assertEqual(dashboard._QUOTA_STATE["source_path"], old)
        old.unlink()
        self.assertIsNone(dashboard.latest_codex_quota())
        self.assertIsNone(dashboard._QUOTA_STATE["source_path"])
        self.assertIsNone(dashboard._QUOTA_STATE["source_stamp"])
        self.assertNotIn(dashboard.path_key(old), dashboard._QUOTA_FILE_CACHE)

    def test_large_native_quotas_keep_noncanonical_records_and_append_boundary(self):
        path = self.write_rollout("hot", self.earlier, used=25.)
        record = json.loads(path.read_bytes().splitlines()[-1])
        record["payload"]["info"] = {"notice": "x"*4096}
        def compact(row):
            return json.dumps(row, separators=(",", ":")).encode()
        noise = compact(dict(timestamp=self.later, ordinal=1, type="event_msg",
                             payload=dict(type="item_completed", item=record["payload"])))
        self.assertTrue(dashboard._QUOTA_NOOP.match(noise))
        self.assertFalse(dashboard._QUOTA_NOOP.match(compact(record)))
        path.write_bytes(noise + b"\n" + compact(record) + b"\n")
        self.assertEqual(dashboard.latest_codex_quota([path])["primary"]["remaining_percent"], 75.)
        record["payload"]["rate_limits"]["primary"]["used_percent"] = 6.
        reversed_row = compact(dict(payload=record["payload"], type="event_msg", timestamp=self.later))
        with path.open("ab") as f:
            f.write(noise + b"\n" + reversed_row[:-1])
        self.assertEqual(dashboard.latest_codex_quota([path])["primary"]["remaining_percent"], 75.)
        with path.open("ab") as f:
            f.write(reversed_row[-1:] + b"\n")
        self.assertEqual(dashboard.latest_codex_quota([path])["primary"]["remaining_percent"], 94.)

    def test_appended_quota_reads_only_new_lines_and_retries_partial_records(self):
        path = self.write_rollout("hot", self.earlier, used=25.0)
        other = self.write_rollout("other", self.later, used=40.0)
        latest_line = other.read_bytes().splitlines(keepends=True)[-1]
        other.unlink()
        ordinary = b'{"type":"response_item"}\n'
        with path.open("ab") as stream:
            stream.write(ordinary * 4096)
        first = dashboard.latest_codex_quota([path])
        self.assertEqual(first["primary"]["remaining_percent"], 75.0)
        open_rollout = dashboard.open_rollout
        read = []

        @contextmanager
        def track_lines(candidate, *, binary=False):
            with open_rollout(candidate, binary=binary) as stream:
                tracked = MagicMock(wraps=stream)

                def lines():
                    for line in stream:
                        read.append(line)
                        yield line

                tracked.__iter__.side_effect = lines
                yield tracked

        with patch.object(dashboard, "open_rollout", side_effect=track_lines):
            with path.open("ab") as stream:
                stream.write(ordinary + latest_line[:-4])
            self.assertEqual(dashboard.latest_codex_quota([path]), first)
            self.assertEqual(read, [ordinary, latest_line[:-4]])
            read.clear()
            with path.open("ab") as stream:
                stream.write(latest_line[-4:])
            latest = dashboard.latest_codex_quota([path])
            self.assertEqual(latest["primary"]["remaining_percent"], 60.0)
            self.assertEqual(read, [latest_line])

        # A longer in-place replacement may still have the same file identity.
        path.write_bytes(b'{"type":"event_msg"}\n' * 8192)
        self.assertIsNone(dashboard.latest_codex_quota([path]))

    @unittest.skipIf(dashboard.run_models.zstd is None, "requires Zstandard")
    def test_source_follows_in_place_compression_and_later_deletion(self):
        path = self.write_rollout("winner", self.later)
        initial = dashboard.latest_codex_quota()
        compressed = path.with_suffix(".jsonl.zst")
        with dashboard.run_models.zstd.open(compressed, "wb") as stream:
            stream.write(path.read_bytes())
        path.unlink()
        self.assertEqual(dashboard.latest_codex_quota(), initial)
        self.assertEqual(dashboard._QUOTA_STATE["source_path"], compressed)
        self.assertEqual(dashboard._QUOTA_STATE["source_stamp"], dashboard.run_models.signature(compressed))
        self.assertNotIn(dashboard.path_key(path), dashboard._QUOTA_FILE_CACHE)
        compressed.unlink()
        self.assertIsNone(dashboard.latest_codex_quota())
        self.assertNotIn(dashboard.path_key(compressed), dashboard._QUOTA_FILE_CACHE)

    @unittest.skipIf(dashboard.run_models.zstd is None, "requires Zstandard")
    def test_cold_global_quota_reuses_only_the_matching_compressed_summary(self):
        def write(ts, used):
            path = self.write_rollout("batch", ts, used=used)
            target = path.with_suffix(".jsonl.zst")
            with dashboard.run_models.zstd.open(target, "wb") as stream:
                stream.write(path.read_bytes() + b"\n" * int(used))
            path.unlink()
            return target
        path = write(self.earlier, 5.)
        summary = dashboard.parse_rollout(path, summary_only=True)
        self.assertIsNone(dashboard._QUOTA_STATE["quota"])
        with patch.object(dashboard, "open_rollout", side_effect=AssertionError("duplicate decompression")):
            self.assertEqual(dashboard.latest_codex_quota([path]), summary.quota)
        before = dashboard.run_models.signature(path)
        write(self.later, 25.)
        if dashboard.run_models.signature(path) == before:
            os.utime(path, ns=(before[1], before[1] + 1_000_000_000))
        self.assertEqual(dashboard.latest_codex_quota([path])["primary"]["remaining_percent"], 75.)
        path.unlink()
        self.assertIsNone(dashboard.latest_codex_quota())

    def test_concurrent_polls_share_one_discovery_window(self):
        path = self.write_rollout("hot", self.later)
        start = Barrier(2, timeout=5)
        found = Event()

        def discover(**_):
            self.assertTrue(found.wait(5))
            return [path]

        def poll():
            start.wait()
            for _ in range(50):
                self.assertEqual(dashboard.latest_codex_quota([path])["primary"]["remaining_percent"], 92.0)
                found.set()

        with patch.object(dashboard.time, "monotonic", return_value=0.0), \
                patch.object(dashboard, "_recent_quota_candidates", side_effect=discover) as scan, \
                ThreadPoolExecutor(max_workers=2) as pool:
            workers = [pool.submit(poll) for _ in range(2)]
            for worker in workers:
                worker.result(timeout=10)
            scan.assert_called_once()
        self.assertEqual(dashboard._QUOTA_STATE["source_path"], path)
        self.assertEqual(dashboard._QUOTA_STATE["source_stamp"], dashboard.run_models.signature(path))

    def test_slow_read_cannot_overwrite_new_file_signature(self):
        path = self.write_rollout("race", self.later, used=8.0)
        stale_copy = self.home / "old-sample.jsonl"
        stale_copy.write_bytes(path.read_bytes())
        reading, release = Event(), Event()
        open_rollout = dashboard.open_rollout

        def read(candidate, *, binary=False):
            if not reading.is_set():
                reading.set()
                self.assertTrue(release.wait(5))
                return open_rollout(stale_copy, binary=binary)
            return open_rollout(candidate, binary=binary)

        with patch.object(dashboard, "open_rollout", side_effect=read), ThreadPoolExecutor(max_workers=2) as pool:
            old = pool.submit(dashboard.latest_codex_quota, [path])
            try:
                self.assertTrue(reading.wait(5))
                self.write_rollout("race", self.later, used=44.0)
                new = pool.submit(dashboard.latest_codex_quota, [path]).result(timeout=5)
            finally:
                release.set()
            self.assertEqual(new["primary"]["remaining_percent"], 56.0)
            self.assertEqual(old.result(timeout=5), new)
            cached = dashboard._QUOTA_FILE_CACHE[dashboard.path_key(path)]
            self.assertEqual((cached.stamp, cached.quota), (dashboard.run_models.signature(path), new))

    def test_scan_is_throttled_while_remembered_snapshot_updates_fingerprint(self):
        self.write_rollout("s1", self.earlier, used=10.0, turn=False)
        with patch.object(dashboard.time, "monotonic", return_value=100.0):
            first = dashboard.latest_codex_quota()
        self.assertEqual(first["primary"]["remaining_percent"], 90.0)

        self.write_rollout("s2", self.later, used=45.0, turn=False)
        with patch.object(dashboard.time, "monotonic", return_value=105.0):
            throttled = dashboard.latest_codex_quota()
            self.assertEqual(throttled["primary"]["remaining_percent"], 90.0)

        fresh = dashboard.parse_rollout(self.sessions / "2026" / "12" / "09" / "rollout-s2.jsonl")
        with patch.object(dashboard.time, "monotonic", return_value=106.0):
            dashboard.remember_codex_quota(fresh.quota, *fresh.quota_source)
            fp_quota = dashboard.conversation_fingerprint("new-conversation")[-1]
        self.assertEqual(fp_quota["primary"]["remaining_percent"], 55.0)

        self.write_rollout("s3", "2026-12-09T06:00:00Z", used=60.0, turn=False)
        with patch.object(dashboard.time, "monotonic", return_value=125.0):
            rescanned = dashboard.latest_codex_quota()
        self.assertEqual(rescanned["primary"]["remaining_percent"], 40.0)

    def test_candidate_discovery_prefers_sqlite_recent_and_reverse_dates(self):
        old_p = self.write_rollout("old", self.earlier, used=50.0, day=("2026", "01", "01"))
        mid_p = self.write_rollout("mid", self.earlier, used=30.0, day=("2026", "06", "01"))
        new_p = self.write_rollout("new", self.later, used=20.0, day=("2026", "12", "09"))
        db_path = self.home / "state_5.sqlite"
        with closing(sqlite3.connect(db_path)) as con:
            con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, updated_at INTEGER)")
            con.executemany(
                "INSERT INTO threads VALUES (?, ?, ?)",
                [("old", str(old_p), 100), ("mid", str(mid_p), 200), ("new", str(new_p), 300)],
            )
            con.commit()
        with patch.object(dashboard, "STATE_DB", db_path):
            candidates = dashboard._recent_quota_candidates(limit=2)
        self.assertEqual(candidates[0], new_p)
        self.assertIn(mid_p, candidates)
        self.assertNotIn(old_p, candidates)

    def test_recent_candidates_deduplicate_and_rank_across_day_directories(self):
        older_name = self.write_rollout("a", self.earlier, day=("2026", "12", "08"))
        newer_date = self.write_rollout("z", self.later)
        older_name.with_suffix(".jsonl.zst").touch()
        os.utime(older_name, ns=(3_000_000_000, 3_000_000_000))
        os.utime(newer_date, ns=(2_000_000_000, 2_000_000_000))
        self.assertEqual(dashboard._recent_quota_candidates(limit=1), [older_name])
        self.assertEqual(dashboard._recent_quota_candidates(limit=2), [older_name, newer_date])

    def test_sqlite_readonly_uri_encodes_path_and_unc_authority(self):
        from pathlib import PureWindowsPath
        remote = PureWindowsPath("//server/share/a#b?c%d.sqlite")
        self.assertEqual(dashboard._sqlite_ro_uri(remote), "file:////server/share/a%23b%3Fc%25d.sqlite?mode=ro")
        local = self.index_rollouts()
        with closing(sqlite3.connect(dashboard._sqlite_ro_uri(local), uri=True)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM threads").fetchone(), (0,))
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("DROP TABLE threads")


@unittest.skipUnless(chromium(), "requires Chromium")
class CodexQuotaBrowserTests(unittest.TestCase):
    def test_single_window_empty_and_expired_quota_in_packaged_panel(self):
        self.assertEqual(exercise_panel(ROOT / "plugin/ui/app.html", QUOTA_PAGE), "passed")


QUOTA_PAGE = r'''<!doctype html><meta charset="utf-8"><body data-result="loading">
<iframe style="width:360px;height:640px;border:0"></iframe><script>
const frame = document.querySelector('iframe');
const doc = () => frame.contentDocument, q = selector => doc().querySelector(selector);
const post = message => frame.contentWindow.postMessage({jsonrpc:'2.0', ...message}, location.origin);
const now = Date.now(), updated = now - 60000;
const short = {window_minutes:300, remaining_percent:82, resets_at_ms:now+3600000};
const long = {window_minutes:10080, remaining_percent:27, resets_at_ms:now+86400000};
let ready, state;
const connected = new Promise(resolve => ready = resolve);
window.addEventListener('message', ({source, data}) => {
  if (source !== frame.contentWindow || data.id == null) return;
  if (data.method === 'ui/initialize') {
    post({id:data.id, result:{protocolVersion:data.params.protocolVersion,
      hostInfo:{name:'quota-test',version:'1'},hostCapabilities:{serverTools:{}},hostContext:{theme:'light'}}});
    return;
  }
  post({id:data.id, result:{content:[],structuredContent:state}});
  if (data.params?.name === 'get_codex_state') ready();
});
function update(language, primary, secondary, absent = false) {
  state = {history_version:3, sessions:[], language, server_time_ms:Date.now()};
  if (!absent) state.codex_quota = {plan_type:'plus', updated_ms:updated, primary, secondary};
  post({method:'ui/notifications/tool-result', params:{content:[], structuredContent:state}});
}
function assert(ok, label) { if (!ok) throw new Error(label); }
async function until(fn, label) {
  for (let i = 0; i < 150; i++) {
    if (fn()) return;
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  throw new Error(label);
}
async function run() {
  await connected;
  const button = q('#codex-quota-btn'), card = q('#codex-quota-card');
  const rows = [...card.querySelectorAll('.quota-window')];
  const close = card.querySelector('.quota-close'), empty = card.querySelector('.quota-empty');
  for (const width of [360, 780, 781, 1100]) {
    frame.style.width = width + 'px';
    for (const lang of ['zh-CN', 'en']) {
      const en = lang === 'en';
      doc().documentElement.dataset.theme = en ? 'dark' : 'light';
      for (const [primary, secondary, absent, label, titles] of [
        [short, null, false, '5h 82%', [en ? '5-hour window' : '5小时窗口']],
        [null, long, false, en ? '7d 27%' : '周 27%', [en ? '7-day window' : '7日窗口']],
        [short, long, false, en ? '5h 82%, 7d 27%' : '5h 82%，周 27%', en ? ['5-hour window','7-day window'] : ['5小时窗口','7日窗口']],
        [null, null, false, en ? 'Quota unavailable' : '额度暂无', []],
        [null, null, true, en ? 'Quota unavailable' : '额度暂无', []],
        [{...short, resets_at_ms:updated, window_minutes:30}, null, false, en ? '30m Stale' : '30分钟 待刷新',
          [en ? '30-minute window' : '30分钟窗口']],
      ]) {
        const context = [width, lang, label].join(' / ');
        update(lang, primary, secondary, absent);
        await until(() => doc().documentElement.lang === lang && button.lastElementChild.textContent === label, context);
        const summary = button.lastElementChild;
        const b = button.getBoundingClientRect();
        assert(b.left >= 0 && b.right <= width && b.height === 28, 'button outside viewport ' + context);
        assert(summary.scrollWidth <= summary.clientWidth + 1, 'truncated summary ' + context);
        assert(doc().elementFromPoint(b.left + b.width / 2, b.top + b.height / 2)?.closest('button') === button,
          'button covered ' + context);
        button.focus();
        button.click();
        await until(() => button.getAttribute('aria-expanded') === 'true', 'popover did not open ' + context);
        const bounds = card.getBoundingClientRect();
        assert(bounds.left >= 7 && bounds.right <= width - 7 && bounds.top >= 7 && bounds.bottom <= 633,
          'popover outside viewport ' + context);
        assert(empty.hidden === !!titles.length, 'empty visibility ' + context);
        assert(rows[0].hidden === !primary && rows[1].hidden === !secondary, 'row visibility ' + context);
        assert(JSON.stringify(rows.filter(row => !row.hidden).map(row => row.querySelector('strong').textContent))
          === JSON.stringify(titles), 'window titles ' + context);
        if (primary?.resets_at_ms === updated) {
          assert(rows[0].querySelector('.quota-value').textContent === (en ? 'Last recorded: 82%' : '上次记录 82%'),
            'stale data label ' + context);
        }
        close.click();
        await until(() => !card.matches(':popover-open') && button.getAttribute('aria-expanded') === 'false',
          'popover did not close ' + context);
        assert(doc().activeElement === button, 'focus after closing ' + context);
      }
    }
  }
}
state = {history_version:3, sessions:[], language:'zh-CN'};
frame.src = 'panel.html';
Promise.race([run(), new Promise((_, reject) => setTimeout(() => reject(new Error('quota test timed out')), 25000))])
  .then(() => document.body.dataset.result = 'passed', error => document.body.dataset.result = error.message);
</script>'''
