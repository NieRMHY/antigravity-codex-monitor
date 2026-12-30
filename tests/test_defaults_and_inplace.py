from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import dispatch_workspace as workspace
import dispatch_worker
import routing
# The Windows MCP SDK evaluates Popen[bytes] at import time. Load it before
# the worker fixture replaces subprocess.Popen with a launch function.
import server


class DefaultsAndInPlaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "Repo"
        self.repo.mkdir()
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Test"], check=True)
        (self.repo / "hello.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "hello.txt"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "init"], check=True)

        contexts = ExitStack()
        self.addCleanup(contexts.close)
        contexts.enter_context(patch.dict(os.environ, CODEX_HOME=str(self.root / "home"),
            ANTIGRAVITY_SCRATCH_DIR=str(self.root / "scratch"), GIT_CONFIG_COUNT="0"))
        # Both executors available!
        contexts.enter_context(patch.object(routing, "executable", side_effect=lambda name: name in ("codex", "dsh")))
        contexts.enter_context(patch.object(routing, "discover_executable", return_value=None))
        self.spawn = Mock()
        self.spawn.return_value.pid = os.getpid()
        popen = subprocess.Popen
        def launch(args, **kwargs):
            if len(args) > 1 and str(args[1]).endswith("dispatch_worker.py"):
                return self.spawn(args, **kwargs)
            return popen(args, **kwargs)
        contexts.enter_context(patch.object(subprocess, "Popen", launch))

    def job(self, did):
        with routing.connection() as db:
            return db.execute("SELECT * FROM jobs WHERE id=?", (did,)).fetchone()

    def plan(self, did):
        return workspace.WorkspacePlan.from_record(json.loads(self.job(did)["trace"])["workspace_plan"])

    def finish(self, did):
        plan = self.plan(did)
        dispatch_worker.save(self.job(did), {"workdir": str(plan.directory),
            "workspace_kind": "worktree" if plan.target else "in-place",
            "session_id": "native-" + did}, "completed")

    def test_ask_preference_cannot_waive_workspace_confirmation_for_another_executor(self):
        routing.save_global_defaults(default_executor="ask", workspace_mode="worktree")
        with self.assertRaises(routing.FirstChoiceRequired):
            routing.choose("both", "dsh")
        pending = routing.prepare("both", "staged", "edit", str(self.repo), mode="write",
                                  workspace_mode="in-place", dsh_permission="read-only")
        self.assertEqual(pending["status"], "pending")
        self.assertTrue(pending["workspace_confirmation"])
        self.spawn.assert_not_called()
        routing.cancel_pending("both", "staged")

    def test_new_dsh_write_can_override_git_mode_without_changing_defaults(self):
        routing.save_global_defaults(default_executor="dsh", workspace_mode="worktree")
        pending = routing.prepare("dsh", "fixed", "edit", str(self.repo), workspace_mode="in-place")
        self.assertTrue(pending["workspace_confirmation"])
        self.assertEqual(pending["status"], "pending")
        with patch("dsh_receipts.confirm") as confirm:
            routing.choose("dsh", "dsh", "fixed", panel_workspace="in-place")
            confirm.assert_called_once()
        self.assertIsNone(self.plan("fixed").target)
        self.finish("fixed")
        # Old previews stored a disabled switch even for untouched chats.
        with routing.connection(True) as db:
            db.execute("""UPDATE dsh_preferences SET settings=json_set(
                settings, '$.allow_workspace_override', json('false')) WHERE conversation='dsh'""")
        for job, requested, checkout in [("here", "in-place", True), ("next", None, True), ("auto", "auto", True)]:
            result = routing.prepare("dsh", job, "edit", str(self.repo), workspace_mode=requested)
            if result["status"] == "pending":
                routing.choose("dsh", "dsh", job, panel_workspace="worktree")
            self.assertEqual(self.plan(job).target is not None, checkout)
            self.finish(job)
        routing.save_global_defaults(conversation="dsh", chat_workspace_mode="in-place")
        routing.prepare("dsh", "separate", "edit", str(self.repo), workspace_mode="worktree")
        self.assertIsNotNone(self.plan("separate").target)
        self.finish("separate")
        routing.save_global_defaults(default_executor="codex", workspace_mode="worktree")
        routing.prepare("codex", "unchanged", "edit", str(self.repo), workspace_mode="in-place")
        routing.choose("codex", "codex", "unchanged", panel_workspace="worktree")
        self.assertIsNotNone(self.plan("unchanged").target)

    def test_one_off_choices_and_fixed_isolation_confirmation(self):
        routing.save_global_defaults(default_executor="codex")
        for mode, suggestion, isolated in [
                ("worktree", "in-place", True), ("worktree", "auto", True),
                ("in-place", "worktree", True), ("auto", "worktree", True),
                ("auto", "in-place", False)]:
            did = mode + "-" + suggestion
            routing.save_workspace_mode(did, mode)
            result = routing.prepare(did, did, "edit", str(self.repo), workspace_mode=suggestion)
            if result["status"] == "pending":
                routing.choose(did, "codex", did, panel_workspace="worktree")
            self.assertEqual(self.plan(did).directory != self.repo, isolated)
            self.finish(did)
        routing.prepare("old", "upgrade", "edit", str(self.repo), workspace_mode="in-place")
        routing.choose("old", "codex", "upgrade")
        self.assertIsNotNone(self.plan("upgrade").target)

    def test_active_checkout_reserves_source_and_native_resume_keeps_in_place(self):
        routing.save_global_defaults(default_executor="codex", workspace_mode="auto")
        routing.prepare("a", "wt", "first", str(self.repo), workspace_mode="worktree")
        routing.prepare("b", "also-wt", "second", str(self.repo), workspace_mode="in-place")
        self.assertIsNotNone(self.plan("also-wt").target)
        self.assertNotEqual(self.plan("also-wt").target, self.plan("wt").target)
        routing.save_workspace_mode("c", "in-place")
        with self.assertRaises(routing.ResourceConflictError):
            routing.prepare("c", "blocked", "blocked", str(self.repo))
        self.finish("wt")
        self.finish("also-wt")
        routing.prepare("c", "edit", "in-place", str(self.repo))
        self.finish("edit")
        routing.save_workspace_mode("c", "worktree")
        routing.prepare("c", "resume", "follow up", str(self.repo), resume="native-edit")
        self.assertEqual(self.plan("resume").directory, self.repo)
        self.finish("resume")
        routing.prepare("c", "fresh", "new work", str(self.repo))
        self.assertIsNotNone(self.plan("fresh").target)

    def test_busy_source_never_seeds_live_edits_and_next_read_follows_the_actual_write(self):
        routing.save_global_defaults(default_executor="codex", workspace_mode="auto")
        routing.prepare("a", "owner", "A", str(self.repo))
        (self.repo / "hello.txt").write_text("staged by A", encoding="utf-8")
        workspace.git(self.repo, "add", "hello.txt")
        (self.repo / "hello.txt").write_text("still editing", encoding="utf-8")
        (self.repo / "new.txt").write_text("in progress", encoding="utf-8")
        routing.prepare("b", "isolated", "B", str(self.repo), workspace_mode="in-place")
        plan = self.plan("isolated")
        self.assertTrue(plan.committed_only)
        with patch.object(workspace, "snapshot_patch", side_effect=AssertionError("live diff")), \
             patch.object(workspace, "copy_project_files", side_effect=AssertionError("live copy")), \
             patch.object(workspace, "prepare_submodules", side_effect=AssertionError("live submodule")):
            directory = workspace.working_directory(self.job("isolated"), plan=plan)
        self.assertEqual((directory / "hello.txt").read_text(), "hi\n")
        self.assertFalse((directory / "new.txt").exists())
        (directory / "hello.txt").write_text("B finished", encoding="utf-8")
        # The original worker may start after the second reservation.
        with routing.connection(True) as db:
            owner = db.execute("SELECT * FROM jobs WHERE id='owner'").fetchone()
            original = workspace.WorkspacePlan.from_record(json.loads(owner["trace"])["workspace_plan"])
            self.assertEqual(routing.claim_job_resources(db, owner, original).directory, self.repo)
        self.finish("owner")
        self.finish("isolated")
        routing.prepare("b", "review", "check B", str(self.repo), mode="read-only")
        review = workspace.working_directory(self.job("review"), plan=self.plan("review"))
        self.assertEqual(review, directory)
        self.assertEqual((review / "hello.txt").read_text(), "B finished")
        self.finish("review")
        routing.save_workspace_mode("b", "in-place")
        self.assertEqual(workspace.existing_speed_directory("b", self.repo), self.repo)
        routing.prepare("b", "later", "edit original", str(self.repo))
        self.finish("later")
        routing.prepare("b", "read-latest", "check original", str(self.repo), mode="read-only")
        self.assertEqual(self.plan("read-latest").directory, self.repo)

    def test_checkout_speed_preview_respects_pending_auto_hint_and_fixed_mode(self):
        checkout = workspace.checkout_path(workspace.scratch_root(), "manual", self.repo)
        checkout.mkdir(parents=True)
        routing.save_workspace_mode("manual", "auto")
        routing.prepare("manual", "wait", "task", str(self.repo), workspace_mode="worktree")
        pending = routing.context_state("manual")["pending_choice"]
        self.assertEqual(workspace.existing_speed_directory("manual", self.repo, pending), checkout)
        routing.save_workspace_mode("manual", "in-place")
        self.assertEqual(workspace.existing_speed_directory("manual", self.repo, pending), checkout)
        routing.choose("manual", "codex", "wait")
        self.assertEqual(self.plan("wait").directory, checkout)

    def test_panel_policy_is_independent_of_executor_and_respects_custom_files(self):
        plugin = self.root / 'installed'
        (plugin / 'rules').mkdir(parents=True)
        (plugin / 'rules/AGENTS.md').write_text('default')
        policy = plugin / routing.install_recovery.ON_DEMAND
        personal = plugin / routing.install_recovery.PERSONAL
        with (patch.object(routing, 'ROOT', plugin), patch.object(server.model_catalog, 'configured_fast', return_value=False),
              patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root), DSH_HOME=str(self.root/'dsh'))):
            saved = server.save_global_defaults(default_executor='codex', dispatch_policy='on-demand').model_dump(by_alias=True)
            self.assertFalse(saved['isError'], saved['content'])
            config = saved['structuredContent']['global_defaults']
            self.assertEqual((config['dispatch_policy'], config['default_executor']), ('on-demand','codex'))
            self.assertFalse(config['has_personal_rule'] or personal.exists())
            personal.write_bytes(b'handwritten private text')
            result = server.save_global_defaults(conversation_id='room', dispatch_policy='proactive').model_dump(by_alias=True)
            self.assertFalse(result['isError'], result['content'])
            config = result['structuredContent']['global_defaults']
            self.assertTrue(config['has_personal_rule'])
            self.assertEqual(config['dispatch_policy'], 'proactive')
            self.assertNotIn('handwritten private text', str(result['structuredContent']))
            self.assertFalse(policy.exists())
            self.assertEqual(personal.read_bytes(), b'handwritten private text')
            with patch.object(routing.install_recovery, '_write', side_effect=PermissionError('locked')):
                with self.assertRaises(PermissionError):
                    routing.save_global_defaults(default_executor='dsh',dispatch_policy='on-demand')
            self.assertEqual(routing.context_state('')['global_defaults']['default_executor'],'codex')
            self.assertFalse(policy.exists())
            with self.assertRaises(ValueError):
                routing.save_global_defaults(dispatch_policy='invalid')
            policy.write_bytes(b'user modified this file')
            self.assertEqual(routing.dispatch_policy(),'unavailable')
            for choice in routing.DISPATCH_POLICIES:
                with self.assertRaises(ValueError):
                    routing.save_global_defaults(dispatch_policy=choice)
            self.assertEqual(policy.read_bytes(),b'user modified this file')
            self.assertEqual(personal.read_bytes(),b'handwritten private text')

    def test_transport_upgrades_and_freezes_for_each_launch(self):
        os.environ.pop(routing.TRANSPORT_ENV, None)
        def current():
            return routing.context_state("chat")["global_defaults"]["codex_transport"]
        self.assertEqual(current(), "app-server")
        routing.save_global_defaults(default_executor="codex", codex_speed="fast")
        with routing.connection(True) as db:
            db.execute("ALTER TABLE global_defaults RENAME TO newer_defaults")
            db.execute("CREATE TABLE global_defaults(id INTEGER PRIMARY KEY, default_executor TEXT, workspace_mode TEXT)")
            db.execute("INSERT INTO global_defaults SELECT id,default_executor,workspace_mode FROM newer_defaults")
            db.execute("DROP TABLE newer_defaults")
            db.execute("PRAGMA user_version=20")
        os.environ[routing.TRANSPORT_ENV] = "exec"
        self.assertEqual(current(), "exec")
        routing.save_global_defaults(codex_transport="exec")
        os.environ.pop(routing.TRANSPORT_ENV)
        routing.save_global_defaults(workspace_mode="in-place")
        self.assertEqual(current(), "exec")
        self.assertEqual(routing.context_state("chat")["global_defaults"]["codex"]["speed"], "fast")
        with self.assertRaises(ValueError):
            routing.save_global_defaults(codex_transport="invalid", default_executor="dsh")
        routing.prepare("chat", "one", "first", str(self.repo), "read-only")
        first = self.spawn.call_args.kwargs["env"]
        self.assertEqual(first[routing.TRANSPORT_ENV], "exec")
        routing.save_global_defaults(codex_transport="app-server")
        os.environ[routing.TRANSPORT_ENV] = "exec"
        self.assertEqual(current(), "app-server")
        self.assertEqual(first[routing.TRANSPORT_ENV], "exec")
        self.finish("one")
        routing.prepare("chat", "two", "second", str(self.repo), "read-only")
        self.assertEqual(self.spawn.call_args.kwargs["env"][routing.TRANSPORT_ENV], "app-server")

    def test_auto_read_is_opt_in_per_app_server_launch(self):
        def enabled():
            return routing.context_state("chat")["global_defaults"]["codex_auto_read"]

        os.environ[routing.AUTO_READ_ENV] = "1"  # The host cannot opt the user in.
        self.assertIs(enabled(), False)
        routing.save_global_defaults(default_executor="codex", codex_transport="app-server")
        routing.prepare("chat", "off", "first", str(self.repo), "read-only")
        self.assertNotIn(routing.AUTO_READ_ENV, self.spawn.call_args.kwargs["env"])
        self.finish("off")
        with patch.object(server.model_catalog, "configured_fast", return_value=False):
            saved = server.save_global_defaults(codex_auto_read=True).model_dump(by_alias=True)
        self.assertIs(saved["structuredContent"]["global_defaults"]["codex_auto_read"], True)
        with self.assertRaises(ValueError):
            routing.save_global_defaults(codex_auto_read="false", codex_transport="exec")
        routing.save_global_defaults(codex_speed="standard")
        routing.prepare("chat", "on", "second", str(self.repo), "read-only")
        first = self.spawn.call_args.kwargs["env"]
        self.finish("on")
        routing.save_global_defaults(codex_transport="exec")
        self.assertIs(enabled(), True)
        routing.prepare("chat", "exec", "third", str(self.repo), "read-only")
        self.assertNotIn(routing.AUTO_READ_ENV, self.spawn.call_args.kwargs["env"])
        routing.save_global_defaults(codex_auto_read=False)
        self.assertIs(enabled(), False)
        self.assertEqual(first[routing.AUTO_READ_ENV], "1")

    def test_default_snapshot_is_stable_and_combined_save_is_atomic(self):
        routing.save_global_defaults(default_executor="codex", codex_speed="fast")
        routing.save_global_defaults(conversation="configured", default_executor="dsh",
                                     workspace_mode="auto", chat_workspace_mode="worktree", codex_speed="standard")
        with self.assertRaises(ValueError):
            routing.save_global_defaults(default_executor="ask", chat_workspace_mode="in-place")
        with self.assertRaises(ValueError):
            routing.save_global_defaults(default_executor="ask", conversation="configured", chat_workspace_mode="bad")
        state = routing.context_state("configured")
        self.assertEqual((state["workspace_mode"], state["next_codex_speed"]), ("worktree", "fast"))
        self.assertEqual((state["default_executor"], state["default_workspace_mode"]), ("dsh", "auto"))
        old = routing.prepare("configured", "old", "existing", str(self.repo))
        new = routing.prepare("fresh", "new", "new", str(self.repo))
        self.assertEqual((old["executor"], new["executor"]), ("codex", "dsh"))

    def test_uncommitted_only_path_rejected_when_source_is_busy(self):
        routing.save_global_defaults(default_executor="codex", workspace_mode="auto")
        routing.prepare("a", "owner", "edit", str(self.repo))
        new = self.repo / "not-committed"
        new.mkdir()
        (new / "file").write_text("in progress")
        routing.prepare("b", "busy", "check", str(new))
        p = self.plan("busy")
        with self.assertRaises(ValueError):
            workspace.working_directory(self.job("busy"), plan=p)
        self.assertFalse(p.target.exists())
        self.assertEqual((new / "file").read_text(), "in progress")

    def test_default_executor_and_full_preset_inheritance(self):
        # Default 'ask': new chat stays pending when both executors are available
        r0 = routing.prepare("chat-ask", "d0", "hello", str(self.repo))
        self.assertEqual(r0["status"], "pending")

        # Configure global defaults: codex + in-place + custom model/effort/speed
        routing.save_global_defaults(default_executor="codex", workspace_mode="in-place", codex_speed="fast")
        routing.save_new_chat_models("codex", policy="allow_override", model="gpt-5.4", effort="high")
        routing.save_new_chat_models("dsh", policy="allow_override", model="deepseek/r1", effort="high", allow_subagents=False)

        # New chat first dispatch immediately starts with codex, in-place, model, effort, speed
        r1 = routing.prepare("chat-auto", "d1", "implement feature", str(self.repo))
        self.assertEqual(r1["status"], "running")
        self.assertEqual(r1["executor"], "codex")
        with routing.connection() as db:
            job = db.execute("SELECT * FROM jobs WHERE id='d1'").fetchone()
            self.assertEqual(job["launch_codex_model"], "gpt-5.4")
            self.assertEqual(job["effort"], "high")
            self.assertEqual(job["codex_speed"], "fast")
            plan = workspace.WorkspacePlan.from_record(json.loads(job["trace"])["workspace_plan"])
            self.assertIsNone(plan.target)
            self.assertEqual(plan.directory, self.repo)
            self.assertFalse((self.root / "scratch" / "worktrees").exists())

        # Per-conversation override does not mutate global defaults
        routing.save_workspace_mode("chat-auto", "worktree")
        ctx = routing.context_state("chat-auto")
        self.assertEqual(ctx["workspace_mode"], "worktree")
        self.assertEqual(ctx["default_workspace_mode"], "in-place")
        self.assertEqual(ctx["default_executor"], "codex")
        self.assertEqual(ctx["global_defaults"]["codex"]["speed"], "fast")
        self.assertEqual(ctx["global_defaults"]["dsh"]["allow_subagents"], False)

    def test_saved_inplace_default_allows_independent_writers(self):
        routing.save_global_defaults(default_executor="codex", workspace_mode="in-place")
        r1 = routing.prepare("chat-1", "w1", "task 1", str(self.repo))
        self.assertEqual(r1["status"], "running")

        r2 = routing.prepare("chat-2", "w2", "task 2", str(self.repo))
        self.assertEqual(r2["workspace"]["shared_with"], ["w1"])
        self.assertEqual(r2["workspace"]["active"][0]["conversation_id"],"chat-1")

        # Only the user can release the fixed in-place choice for another chat.
        routing.save_workspace_mode("chat-3", "auto")
        r3 = routing.prepare("chat-3", "w3", "task 3", str(self.repo), workspace_mode="worktree")
        self.assertEqual(r3["status"], "running")
        with routing.connection() as db:
            job = db.execute("SELECT * FROM jobs WHERE id='w3'").fetchone()
            plan = workspace.WorkspacePlan.from_record(json.loads(job["trace"])["workspace_plan"])
            self.assertIsNotNone(plan.target)
            self.assertTrue(plan.directory.is_relative_to(self.root / "scratch" / "worktrees"))

    def test_auto_workspace_mode_inplace_when_idle_worktree_when_busy(self):
        routing.save_global_defaults(default_executor="codex", workspace_mode="auto")
        # First writer on idle repo -> runs in-place without creating worktree
        r1 = routing.prepare("chat-a1", "a1", "task 1", str(self.repo))
        self.assertEqual(r1["status"], "running")
        with routing.connection() as db:
            j1 = db.execute("SELECT * FROM jobs WHERE id='a1'").fetchone()
            p1 = workspace.WorkspacePlan.from_record(json.loads(j1["trace"])["workspace_plan"])
            self.assertIsNone(p1.target)
            self.assertEqual(p1.directory, self.repo)

        # Second concurrent writer on busy repo in 'auto' mode -> automatically isolates into a worktree
        r2 = routing.prepare("chat-a2", "a2", "task 2", str(self.repo))
        self.assertEqual(r2["status"], "running")
        with routing.connection() as db:
            j2 = db.execute("SELECT * FROM jobs WHERE id='a2'").fetchone()
            p2 = workspace.WorkspacePlan.from_record(json.loads(j2["trace"])["workspace_plan"])
            self.assertIsNotNone(p2.target)
            self.assertTrue(p2.directory.is_relative_to(self.root / "scratch" / "worktrees"))

    def test_unavailable_default_executor_falls_back_cleanly(self):
        routing.save_global_defaults(default_executor="dsh", workspace_mode="in-place")
        # If DSH is unavailable and only Codex is available, fall back to Codex automatically
        with patch.object(routing, "executable", side_effect=lambda name: name == "codex"):
            r1 = routing.prepare("chat-fb", "fb1", "task", str(self.repo))
            self.assertEqual(r1["status"], "running")
            self.assertEqual(r1["executor"], "codex")


if __name__ == "__main__":
    unittest.main()
