import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import dispatch_status
import event_followup
import followup_hook
import routing
import terminal_events


class BriefReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.codex = self.root / "codex"
        self.codex.mkdir()
        self.artifacts = self.root / "brain" / "conv-1"
        self.artifacts.mkdir(parents=True)
        self.old_codex_home = os.environ.get("CODEX_HOME")
        self.old_brief_env = os.environ.get(followup_hook.BRIEF_ENV)
        os.environ["CODEX_HOME"] = str(self.codex)
        os.environ.pop(followup_hook.BRIEF_ENV, None)

    def tearDown(self):
        if self.old_codex_home is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = self.old_codex_home
        if self.old_brief_env is None:
            os.environ.pop(followup_hook.BRIEF_ENV, None)
        else:
            os.environ[followup_hook.BRIEF_ENV] = self.old_brief_env
        self.tmp.cleanup()

    def _enable_brief(self, content="1"):
        (self.codex / "monitor-brief.flag").write_text(content, encoding="utf-8")

    def _base_receipt(self, dispatch="job-1", status="completed", text="ok", truncated=False, executor="codex"):
        r = {
            "dispatch_id": dispatch,
            "conversation_id": "conv-1",
            "status": status,
            "executor": executor,
            "workdir": "/tmp/work",
            "attempt_id": "att-1",
            "revision": "rev-123",
            "pending_questions": [],
            "final_message": text[:4000],
        }
        if truncated:
            r["truncated"] = True
            r["final_message_length"] = len(text)
        return r

    def test_hook_inherits_brief_setting_without_overriding_process(self):
        key = followup_hook.BRIEF_ENV
        config = {"mcpServers": {"monitor": {"env": {key: "yes", "UNRELATED": "private"}}}}
        (self.root / "mcp_config.json").write_text(json.dumps(config), encoding="utf-8")
        with mock.patch.object(followup_hook, "ROOT", self.root), mock.patch.dict(os.environ):
            os.environ.pop("UNRELATED", None)
            followup_hook.use_server_home()
            self.assertTrue(followup_hook.brief_enabled())
            self.assertNotIn("UNRELATED", os.environ)
            os.environ[key] = "off"
            followup_hook.use_server_home()
            self.assertFalse(followup_hook.brief_enabled())

    def test_default_off_and_env_flag_precedence(self):
        self.assertFalse(followup_hook.brief_enabled())

        os.environ[followup_hook.BRIEF_ENV] = "1"
        self.assertTrue(followup_hook.brief_enabled())

        os.environ[followup_hook.BRIEF_ENV] = "0"
        self._enable_brief("1")
        self.assertFalse(followup_hook.brief_enabled())

        os.environ.pop(followup_hook.BRIEF_ENV, None)
        self.assertTrue(followup_hook.brief_enabled())

        self._enable_brief("off")
        self.assertFalse(followup_hook.brief_enabled())

    def test_opt_in_requires_an_explicit_true_value(self):
        flag = followup_hook.brief_flag_path()
        for raw in ("1", " YES ", "On", "true", "0", "off", "false", "no", "ture", "2", "", " "):
            expected = raw in ("1", " YES ", "On", "true")
            with self.subTest(source="flag", raw=raw):
                flag.write_text(raw, encoding="utf-8-sig")
                self.assertEqual(followup_hook.brief_enabled(), expected)
            with self.subTest(source="env", raw=raw):
                self._enable_brief("0" if expected else "1")
                with mock.patch.dict(os.environ, {followup_hook.BRIEF_ENV: raw}):
                    self.assertEqual(followup_hook.brief_enabled(), expected)
        flag.write_bytes(b"\xff\xfe")
        self.assertFalse(followup_hook.brief_enabled())

    def test_flag_off_keeps_legacy_behavior_and_cleans_stale_brief(self):
        self._enable_brief("1")
        text = "A" * 2600
        receipt = self._base_receipt(text=text, truncated=False)
        receipt["mode"] = "write"
        with mock.patch("dispatch_status.full_final_message", return_value=text):
            followup_hook.write_receipt(self.artifacts, "job-1", receipt)
        self.assertTrue((self.artifacts / followup_hook.brief_filename("job-1")).is_file())
        self.assertTrue((self.artifacts / followup_hook.full_message_filename("job-1")).is_file())

        self._enable_brief("0")
        receipt2 = self._base_receipt(text=text, truncated=False)
        with mock.patch("dispatch_status.full_final_message", return_value=text):
            followup_hook.write_receipt(self.artifacts, "job-1", receipt2)
        self.assertTrue((self.artifacts / followup_hook.receipt_filename("job-1")).is_file())
        self.assertFalse((self.artifacts / followup_hook.brief_filename("job-1")).exists())
        self.assertFalse((self.artifacts / followup_hook.full_message_filename("job-1")).exists())
        self.assertEqual(
            followup_hook.notice_receipt_filename(self.artifacts, "job-1", receipt2),
            followup_hook.receipt_filename("job-1"),
        )

    def test_write_and_readonly_tiered_truncation_and_fields(self):
        self._enable_brief("1")
        cases = (
            ("write", 1506, False),
            ("write", 2300, False),
            ("write", 2301, True),
            ("write", 3600, True),
            ("write", 4500, True),
            ("read-only", 2301, False),
            ("read-only", 3400, False),
            ("read-only", 4000, False),
            ("read-only", 4001, True),
        )
        for mode, length, expect_trunc in cases:
            dispatch = f"job-{mode}-{length}"
            mid_marker = "SECRET_MID_RISK_UNRUN_TEST"
            if length >= 3600:
                text = ("H" * 1300) + mid_marker + ("T" * (length - 1300 - len(mid_marker)))
            else:
                text = "中" * length
            receipt = self._base_receipt(dispatch=dispatch, text=text, truncated=(length > 4000))
            receipt["mode"] = mode
            with mock.patch("dispatch_status.full_final_message", return_value=text):
                followup_hook.write_receipt(self.artifacts, dispatch, receipt)
            legacy = json.loads((self.artifacts / followup_hook.receipt_filename(dispatch)).read_text(encoding="utf-8"))
            brief = json.loads((self.artifacts / followup_hook.brief_filename(dispatch)).read_text(encoding="utf-8"))
            self.assertEqual(legacy["revision"], "rev-123")
            self.assertEqual(brief["receipt_kind"], "brief")
            self.assertEqual(brief["dispatch_id"], dispatch)
            self.assertEqual(brief["attempt_id"], "att-1")
            self.assertEqual(brief["mode"], mode)
            self.assertEqual(brief["final_message_length"], length)
            self.assertEqual(brief["truncated"], expect_trunc)
            full_path = self.artifacts / followup_hook.full_message_filename(dispatch)
            if expect_trunc:
                self.assertEqual(brief["final_message_file"], full_path.name)
                self.assertTrue(full_path.is_file())
                self.assertEqual(full_path.read_text(encoding="utf-8"), text)
                self.assertLessEqual(len(brief["final_message"]), 2000)
                if length >= 3600:
                    self.assertNotIn(mid_marker, brief["final_message"])
                    self.assertIn(mid_marker, full_path.read_text(encoding="utf-8"))
                    self.assertTrue(brief["final_message"].endswith("T" * followup_hook.BRIEF_TAIL))
            else:
                self.assertNotIn("final_message_file", brief)
                self.assertFalse(full_path.exists())
                self.assertEqual(brief["final_message"], text)
            if length <= 4000:
                self.assertNotIn("final_message_file", legacy)
            else:
                self.assertEqual(legacy["final_message_file"], full_path.name)
            self.assertEqual(
                followup_hook.notice_receipt_filename(self.artifacts, dispatch, receipt),
                followup_hook.brief_filename(dispatch),
            )

    def test_dsh_mode_and_permission_and_goal_summary(self):
        self._enable_brief("1")
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE jobs (id TEXT, conversation TEXT, mode TEXT, trace TEXT)")
        db.execute(
            "INSERT INTO jobs VALUES (?, ?, ?, ?)",
            ("job-dsh", "conv-1", "write", json.dumps({"dsh_permission": "read-only"})),
        )
        text = "D" * 3200
        receipt = self._base_receipt(dispatch="job-dsh", text=text, executor="dsh")
        receipt["dsh_approval_policy"] = "ask"
        receipt["goal"] = {
            "id": "g1",
            "phase": "complete",
            "rounds": 3,
            "limit": 5,
            "reason": "done",
            "changed_count": 2,
            "changed_files": ["a.py", "b.py"],
            "extra_noise": "omit-me",
        }
        with mock.patch("dispatch_status.full_final_message", return_value=text):
            followup_hook.write_receipt(self.artifacts, "job-dsh", receipt, db=db)
        brief = json.loads((self.artifacts / followup_hook.brief_filename("job-dsh")).read_text(encoding="utf-8"))
        self.assertEqual(brief["mode"], "write")
        self.assertEqual(brief["dsh_permission"], "read-only")
        self.assertEqual(brief["dsh_approval_policy"], "ask")
        self.assertFalse(brief["truncated"])
        self.assertEqual(brief["goal"]["phase"], "complete")
        self.assertEqual(brief["goal"]["rounds"], 3)
        self.assertEqual(brief["goal"]["changed_files"], ["a.py", "b.py"])
        self.assertNotIn("extra_noise", brief["goal"])
        db.close()

    def test_pending_questions_uses_legacy_receipt_in_notice(self):
        self._enable_brief("1")
        receipt = self._base_receipt(status="completed", text="need choice")
        followup_hook.write_receipt(self.artifacts, "job-1", receipt)
        receipt["pending_questions"] = [{"question_id": "q1", "text": "approve?"}]
        followup_hook.write_receipt(self.artifacts, "job-1", receipt)
        self.assert_legacy_only(receipt)
        self.assertEqual(
            followup_hook.notice_receipt_filename(self.artifacts, "job-1", receipt),
            followup_hook.receipt_filename("job-1"),
        )

    def test_symlink_fallback_to_legacy(self):
        self._enable_brief("1")
        victim = self.root / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        bpath = self.artifacts / followup_hook.brief_filename("job-sym")
        try:
            bpath.symlink_to(victim)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege unavailable")
            raise
        receipt = self._base_receipt(dispatch="job-sym", text="hello")
        with mock.patch("dispatch_status.full_final_message", return_value="hello"):
            followup_hook.write_receipt(self.artifacts, "job-sym", receipt)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")
        self.assertEqual(
            followup_hook.notice_receipt_filename(self.artifacts, "job-sym", receipt),
            followup_hook.receipt_filename("job-sym"),
        )

    def test_write_failure_fallback_to_legacy(self):
        self._enable_brief()
        orig_save = followup_hook.save

        def flaky_save(path, data, **kwargs):
            if str(path).endswith("-brief.json"):
                raise OSError("disk full")
            return orig_save(path, data, **kwargs)

        receipt2 = self._base_receipt(dispatch="job-err", text="hello")
        with mock.patch("dispatch_status.full_final_message", return_value="hello"):
            with mock.patch.object(followup_hook, "save", side_effect=flaky_save):
                followup_hook.write_receipt(self.artifacts, "job-err", receipt2)
        self.assertTrue((self.artifacts / followup_hook.receipt_filename("job-err")).is_file())
        self.assertFalse((self.artifacts / followup_hook.brief_filename("job-err")).exists())
        self.assertEqual(
            followup_hook.notice_receipt_filename(self.artifacts, "job-err", receipt2),
            followup_hook.receipt_filename("job-err"),
        )

    def assert_legacy_only(self, receipt):
        dispatch = receipt["dispatch_id"]
        legacy = followup_hook.receipt_filename(dispatch)
        saved = json.loads((self.artifacts / legacy).read_bytes())
        self.assertEqual(saved["final_message"], receipt["final_message"])
        self.assertEqual(saved["revision"], receipt["revision"])
        self.assertNotIn("final_message_file", saved)
        self.assertFalse((self.artifacts / followup_hook.brief_filename(dispatch)).exists())
        self.assertEqual(followup_hook.notice_receipt_filename(self.artifacts, dispatch, receipt), legacy)
        self.assertEqual(followup_hook.batch_receipt_filename(
            self.artifacts, dispatch, receipt["status"], receipt["attempt_id"]), legacy)

    def test_full_file_failure_discards_stale_brief_and_keeps_standard_receipt(self):
        self._enable_brief()
        for length in (2301, 4000, 4001):
            for failure in ("refused", "io"):
                with self.subTest(length=length, failure=failure):
                    text = "文" * length
                    receipt = self._base_receipt(text=text, truncated=length > 4000)
                    receipt["mode"] = "write"
                    with mock.patch("dispatch_status.full_final_message", return_value=text):
                        followup_hook.write_receipt(self.artifacts, "job-1", receipt)
                        self.assertTrue((self.artifacts / followup_hook.brief_filename("job-1")).exists())
                        with mock.patch.object(followup_hook, "save_text", return_value=False,
                                               side_effect=OSError("disk full") if failure == "io" else None):
                            followup_hook.write_receipt(self.artifacts, "job-1", receipt)
                    self.assert_legacy_only(receipt)
                    self.assertFalse((self.artifacts / followup_hook.full_message_filename("job-1")).exists())

    def test_partial_or_missing_source_never_becomes_a_full_file(self):
        self._enable_brief()
        text = "首" * 4000 + "不可省略的结论"
        for source in (None, "", text[:4000], text[:-1], "错" * len(text)):
            with self.subTest(source_length=len(source or "")):
                receipt = self._base_receipt(text=text, truncated=True)
                receipt["mode"] = "write"
                with mock.patch("dispatch_status.full_final_message", return_value=source,
                                side_effect=OSError() if source is None else None):
                    followup_hook.write_receipt(self.artifacts, "job-1", receipt)
                self.assert_legacy_only(receipt)
                self.assertFalse((self.artifacts / followup_hook.full_message_filename("job-1")).exists())

    def test_missing_full_file_or_wrong_attempt_falls_back_on_both_routes(self):
        self._enable_brief()
        receipt = self._base_receipt(text="A" * 2400)
        receipt["mode"] = "write"
        followup_hook.write_receipt(self.artifacts, "job-1", receipt)
        legacy = followup_hook.receipt_filename("job-1")
        self.assertEqual(followup_hook.notice_receipt_filename(
            self.artifacts, "job-1", dict(receipt, attempt_id="other")), legacy)
        (self.artifacts / followup_hook.full_message_filename("job-1")).unlink()
        self.assertEqual(followup_hook.notice_receipt_filename(self.artifacts, "job-1", receipt), legacy)
        self.assertEqual(followup_hook.batch_receipt_filename(
            self.artifacts, "job-1", "completed", "att-1"), legacy)

    def test_stale_brief_cannot_override_a_newer_standard_receipt(self):
        self._enable_brief()
        receipt = dict(self._base_receipt(), mode="write")
        followup_hook.write_receipt(self.artifacts, "job-1", receipt)
        brief = self.artifacts / followup_hook.brief_filename("job-1")
        os.utime(brief, (1000000000, 1000000000))
        legacy = followup_hook.receipt_filename("job-1")
        self.assertEqual(followup_hook.notice_receipt_filename(self.artifacts, "job-1", receipt), legacy)
        self.assertEqual(followup_hook.batch_receipt_filename(
            self.artifacts, "job-1", "completed", "att-1"), legacy)

    def test_equal_timestamps_do_not_promote_a_stale_revision(self):
        self._enable_brief()
        original = self._base_receipt(text="old")
        followup_hook.write_receipt(self.artifacts, "job-1", original)
        brief = self.artifacts / followup_hook.brief_filename("job-1")
        standard = self.artifacts / followup_hook.receipt_filename("job-1")
        self.assertEqual(json.loads(brief.read_bytes())["revision"], original["revision"])
        current = dict(original, final_message="new", revision="rev-456")
        followup_hook.save(standard, current)
        ns = standard.stat().st_mtime_ns
        os.utime(brief, ns=(ns, ns))
        self.assertEqual(followup_hook.notice_receipt_filename(self.artifacts, "job-1", current), standard.name)
        self.assertEqual(followup_hook.batch_receipt_filename(
            self.artifacts, "job-1", "completed", "att-1"), standard.name)

    def test_short_reply_never_points_to_an_old_full_file(self):
        self._enable_brief()
        current = self._base_receipt(text="short")
        followup_hook.write_receipt(self.artifacts, "job-1", current)
        full = self.artifacts / followup_hook.full_message_filename("job-1")
        full.write_text("old text", encoding="utf-8")
        selected = self.artifacts / followup_hook.notice_receipt_filename(self.artifacts, "job-1", current)
        notice = followup_hook.terminal_notice("job-1", current, selected)
        self.assertIn(selected.name, str(notice))
        self.assertNotIn(full.name, str(notice))

    def test_unavailable_locked_receipt_does_not_starve_other_watches(self):
        watches = self.artifacts / ".monitor-followup"
        watches.mkdir()
        standard = self.artifacts / followup_hook.receipt_filename("lost")
        followup_hook.save(standard, dict(dispatch_id="lost", timer_pending=True))
        followup_hook.save(watches / (followup_hook.key("next") + ".json"), {"id": "next"})
        original = Path.unlink
        def locked(path, **kwargs):
            if path == standard:
                raise PermissionError("reader")
            return original(path, **kwargs)
        with mock.patch.object(Path, "unlink", locked), \
                mock.patch.object(dispatch_status, "summary", side_effect=[ValueError(), self._base_receipt("next")]), \
                mock.patch.object(followup_hook, "write_receipt", wraps=followup_hook.write_receipt) as write:
            followup_hook.read_watches(self.artifacts, watches, "conv-1", "lost")
        self.assertEqual([c.args[1] for c in write.call_args_list], ["lost", "next"])
        self.assertTrue(json.loads((self.artifacts/followup_hook.receipt_filename("next")).read_bytes())["timer_pending"])

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_open_windows_reader_does_not_block_delivery_or_recovery(self):
        self._enable_brief()
        brief = self.artifacts / followup_hook.brief_filename("job-1")
        full = self.artifacts / followup_hook.full_message_filename("job-1")
        legacy = self.artifacts / followup_hook.receipt_filename("job-1")
        for path in (full, brief):
            with self.subTest(locked=path.suffix):
                receipt = dict(self._base_receipt(text="A" * 2600), mode="write")
                followup_hook.write_receipt(self.artifacts, "job-1", receipt)
                receipt.update(attempt_id="att-2", final_message="B" * 2600)
                with path.open("rb"), mock.patch("dispatch_log.time.sleep", side_effect=AssertionError("retry under lock")):
                    followup_hook.write_receipt(self.artifacts, "job-1", receipt)
                    self.assertEqual(json.loads(legacy.read_bytes()), receipt)
                    self.assertEqual(followup_hook.notice_receipt_filename(
                        self.artifacts, "job-1", receipt), legacy.name)
                    self.assertEqual(followup_hook.batch_receipt_filename(
                        self.artifacts, "job-1", "completed", "att-2"), legacy.name)
                followup_hook.write_receipt(self.artifacts, "job-1", receipt)
                self.assertEqual(followup_hook.notice_receipt_filename(
                    self.artifacts, "job-1", receipt), brief.name)
                self.assertEqual(full.read_text(encoding="utf-8"), receipt["final_message"])

    def test_unavailable_and_remove_cleanup(self):
        self._enable_brief("1")
        text = "X" * 2600
        receipt = self._base_receipt(dispatch="job-clean", text=text)
        receipt["mode"] = "write"
        with mock.patch("dispatch_status.full_final_message", return_value=text):
            followup_hook.write_receipt(self.artifacts, "job-clean", receipt)
        bpath = self.artifacts / followup_hook.brief_filename("job-clean")
        rpath = self.artifacts / followup_hook.receipt_filename("job-clean")
        fpath = self.artifacts / followup_hook.full_message_filename("job-clean")
        self.assertTrue(bpath.is_file() and rpath.is_file() and fpath.is_file())

        followup_hook.write_receipt(self.artifacts, "job-clean", {"dispatch_id": "job-clean", "status": "unavailable"})
        self.assertFalse(bpath.exists() or rpath.exists() or fpath.exists())

        with mock.patch("dispatch_status.full_final_message", return_value=text):
            followup_hook.write_receipt(self.artifacts, "job-clean", receipt)
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        followup_hook.register_directory(db, "conv-1", self.artifacts.resolve())
        with mock.patch("run_models.brain_roots", return_value=[]):
            followup_hook.remove_receipts(db, {"job-clean": SimpleNamespace(owner="conv-1")})
        self.assertFalse(bpath.exists() or rpath.exists() or fpath.exists())

    def test_timer_panel_and_full_recovery_from_dsh_status(self):
        self._enable_brief()
        text = "结果🙂" * 1750
        dispatch = "dsh-review"
        trace = json.dumps(dict(final_message=text, dsh_permission="read-only"))
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
                created,started,updated,trace,attempt_id,origin,parent_dispatch_id,panel_notified)
                VALUES(?, 'conv-1', 'review', '.', 'write', 'medium', '', 'dsh', 'completed',
                       1, 1, 2, ?, 'att-1', 'panel', 'parent', 0)""", (dispatch, trace))
        standard = self.artifacts / followup_hook.receipt_filename(dispatch)
        brief = self.artifacts / followup_hook.brief_filename(dispatch)
        self.assertIn(brief.name, str(followup_hook.panel_notifications("conv-1", self.artifacts)))
        self.assertEqual(json.loads(brief.read_bytes())["dsh_permission"], "read-only")
        original = json.loads(standard.read_bytes())
        watches = self.artifacts / ".monitor-followup"
        watches.mkdir(exist_ok=True)
        for failed in (False, True):
            followup_hook.save(standard, dict(original, timer_pending=True))
            with mock.patch.object(followup_hook, "save_text", wraps=followup_hook.save_text,
                                   side_effect=OSError("locked") if failed else None):
                wake = followup_hook.read_watches(self.artifacts, watches, "conv-1", dispatch)
            self.assertIn(standard.name if failed else brief.name, str(wake))
            self.assertEqual(brief.exists(), not failed)
        saved = json.loads(standard.read_bytes())
        self.assertTrue(saved["truncated"])
        self.assertNotIn("final_message_file", saved)
        tail = dispatch_status.summary("conv-1", dispatch, final_message_offset=4000)
        self.assertEqual(tail["revision"], original["revision"])
        self.assertEqual(saved["final_message"] + tail["final_message"], text)

    def test_terminal_notice_mentions_brief_and_full_file(self):
        self._enable_brief("1")
        text = "M" * 2600
        receipt = self._base_receipt(dispatch="job-notice", text=text, truncated=False)
        receipt["mode"] = "write"
        with mock.patch("dispatch_status.full_final_message", return_value=text):
            followup_hook.write_receipt(self.artifacts, "job-notice", receipt)
        chosen = self.artifacts / followup_hook.notice_receipt_filename(self.artifacts, "job-notice", receipt)
        resp = followup_hook.terminal_notice("job-notice", receipt, chosen)
        msg = resp["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn(followup_hook.brief_filename("job-notice"), msg)
        self.assertIn(followup_hook.full_message_filename("job-notice"), msg)

    def test_batch_receipt_filename_checks_attempt_and_falls_back(self):
        self._enable_brief("1")
        receipt = self._base_receipt(dispatch="job-b1", text="done")
        with mock.patch("dispatch_status.full_final_message", return_value="done"):
            followup_hook.write_receipt(self.artifacts, "job-b1", receipt)
        self.assertEqual(
            followup_hook.batch_receipt_filename(self.artifacts, "job-b1", "completed", "att-1"),
            followup_hook.brief_filename("job-b1"),
        )
        self.assertEqual(
            followup_hook.batch_receipt_filename(self.artifacts, "job-b1", "completed", "att-other"),
            followup_hook.receipt_filename("job-b1"),
        )
        self._enable_brief("0")
        self.assertEqual(
            followup_hook.batch_receipt_filename(self.artifacts, "job-b1", "completed", "att-1"),
            followup_hook.receipt_filename("job-b1"),
        )

    def test_event_stage_and_batch_claim_use_brief_when_enabled(self):
        self._enable_brief("1")
        db_path = self.codex / "antigravity-monitor.sqlite"
        with mock.patch.object(routing, "database", return_value=db_path):
            with routing.connection(True) as db:
                event_followup.install_schema(db)
                now = routing.now_ms()
                for idx, did in enumerate(("job-e1", "job-e2"), 1):
                    trace = json.dumps({"final_message": "W" * 2600, "workdir": "/tmp/w"})
                    db.execute(
                        """INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
                           created,started,updated,trace,attempt_id,origin)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (did, "conv-1", "do work", "/tmp/w", "write", "medium", "", "codex",
                         "completed", now, now, now, trace, f"att-{idx}", "agent"),
                    )
                    db.execute(
                        "INSERT INTO event_watches(dispatch,owner,dirty,delivered) VALUES(?,?,1,'')",
                        (did, "conv-1"),
                    )
                event_followup.stage(db, "conv-1", self.artifacts)
                prompts = dict(db.execute("SELECT dispatch, prompt FROM event_outbox").fetchall())
                self.assertIn(followup_hook.brief_filename("job-e1"), prompts["job-e1"])
                self.assertIn(followup_hook.brief_filename("job-e2"), prompts["job-e2"])

                db.execute("UPDATE event_terminals SET ready=ready-60000")
                row = terminal_events.select(db, "conv-1", allow_wait=False)
                self.assertIsNotNone(row)
                batch_prompt = terminal_events.claim(db, "conv-1", row, self.artifacts)
                self.assertIn("Monitor event batch", batch_prompt)

                batch_files = list(self.artifacts.glob("monitor-batch-*.json"))
                self.assertEqual(len(batch_files), 1)
                batch_doc = json.loads(batch_files[0].read_text(encoding="utf-8"))
                by_did = {item["dispatch_id"]: item for item in batch_doc["results"]}
                self.assertEqual(by_did["job-e1"]["receipt"], followup_hook.brief_filename("job-e1"))
                self.assertEqual(by_did["job-e2"]["receipt"], followup_hook.brief_filename("job-e2"))
                self.assertEqual(by_did["job-e1"]["attempt_id"], "att-1")

                b1 = json.loads((self.artifacts / followup_hook.brief_filename("job-e1")).read_text(encoding="utf-8"))
                self.assertEqual(b1["attempt_id"], "att-1")
                self.assertEqual(b1["mode"], "write")
                self.assertTrue(b1["truncated"])
                self.assertEqual(b1["final_message_file"], followup_hook.full_message_filename("job-e1"))


if __name__ == "__main__":
    unittest.main()
