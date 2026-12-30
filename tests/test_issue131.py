"""Directory sharing is separate from native session and snapshot ownership."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_issue108 as fixtures
import dispatch_worker
import dispatch_workspace as ws
import routing


class WorkspaceSharing(unittest.TestCase):
    setUp = fixtures.ParallelWrites.setUp
    job = fixtures.ParallelWrites.job
    plan = fixtures.ParallelWrites.plan
    stop = fixtures.ParallelWrites.stop
    activate = fixtures.ParallelWrites.activate

    def submit(self, did, executor, mode, *, chat="room", cwd=None, request=None):
        routing.choose(chat, executor)
        result = routing.prepare(chat, did, "task", str(cwd or self.repo), mode, workspace_mode=request)
        self.assertEqual((result["status"], result["executor"]), ("running", executor))
        with routing.connection() as db:
            return routing.workspace_details(db, did)

    def recheck(self, *ids):
        with routing.connection(True) as db:
            for did in ids:
                job = db.execute("SELECT * FROM jobs WHERE id=?", (did,)).fetchone()
                plan = ws.WorkspacePlan.from_record(json.loads(job["trace"])["workspace_plan"])
                self.assertEqual(routing.claim_job_resources(db, job, plan), plan)
                lease = db.execute("SELECT access_mode FROM resource_leases WHERE dispatch_id=? AND kind='workspace'",
                                   (did,)).fetchone()
                self.assertEqual(lease[0] == "shared", job["mode"] == "read-only")

    def test_git_read_write_in_both_orders_and_chats(self):
        sub = self.repo / "src"
        sub.mkdir()
        for i, (first, second, chat) in enumerate([
            ("codex", "dsh", "room"), ("dsh", "codex", "other"),
            ("codex", "codex", "other"), ("dsh", "dsh", "room"),
        ]):
            for read_first in (True, False):
                with self.subTest(chat=chat, executors=(first, second), read_first=read_first):
                    for owner in {"room", chat}:
                        routing.save_workspace_mode(owner, "in-place")
                    reader, writer = [f"{key}-{i}-{int(read_first)}" for key in ("reader", "writer")]
                    order = [(reader, first, "read-only", "room", sub), (writer, second, "write", chat, self.repo)]
                    for did, executor, mode, owner, cwd in order if read_first else reversed(order):
                        info = self.submit(did, executor, mode, chat=owner, cwd=cwd)
                        self.assertEqual(Path(info["directory"]), cwd)
                        self.assertEqual(info["shared_with"], [])
                    # Starting the earlier worker last must use the admitted policy.
                    for owner in {"room", chat}:
                        routing.save_workspace_mode(owner, "auto")
                    self.recheck(reader, writer)
                    self.stop(reader)
                    self.stop(writer)

    def test_managed_checkout_foreign_reader_sees_the_running_writer(self):
        routing.save_workspace_mode("room", "worktree")
        routing.save_workspace_mode("other", "worktree")
        self.submit("writer", "dsh", "write")
        checkout = self.activate("writer")
        (checkout / "hello.txt").write_text("in progress")
        self.submit("reader", "codex", "read-only", chat="other", cwd=checkout)
        self.recheck("writer", "reader")
        def inspect(job, *_):
            self.assertEqual(job["mode"], "read-only")
            self.assertEqual(Path(job["cwd"]), checkout)
            self.assertEqual((checkout / "hello.txt").read_text(), "in progress")
            return "completed"
        with patch.object(dispatch_worker, "run_codex", side_effect=inspect) as cli:
            dispatch_worker.main("reader")
            cli.assert_called_once()
        self.assertEqual(self.job("reader")["status"], "completed")
        self.assertEqual(self.job("writer")["status"], "running")

    def test_managed_checkout_never_admits_a_second_writer(self):
        for chat in ("room", "other"):
            routing.save_workspace_mode(chat, "worktree")
        self.submit("first", "codex", "write")
        plan, created = self.plan("first"), []
        tree = ws.working_directory(self.job("first"), plan=plan, created=created)
        for ready in (False, True):
            if ready:
                with routing.connection(True) as db:
                    ws.finish_preparation(db, self.job("first"), plan, created)
            for chat in ("room", "other"):
                with self.subTest(chat=chat, ready=ready), self.assertRaises(routing.ResourceConflictError) as err:
                    self.submit("second", "dsh", "write", chat=chat, cwd=tree)
                self.assertEqual(err.exception.conflicts[0]["reason"], "overlapping_directory")
                self.assertIsNone(self.job("second"))
        self.recheck("first")
        self.stop("first")
        self.submit("second", "dsh", "write", chat="other", cwd=tree)

    def test_parallel_writers_opt_in_and_revocation(self):
        for chat in ("room", "other"):
            routing.save_workspace_mode(chat, "worktree")
        with routing.connection() as db:
            self.assertFalse(ws.workspace_location(db, "room")["parallel_writes"])
        with self.assertRaises(ValueError):
            routing.save_workspace_mode("room", "worktree", parallel_writes="false")
        self.submit("first", "codex", "write")
        tree = self.activate("first")
        routing.save_workspace_mode("room", "worktree", parallel_writes=True)
        with self.assertRaises(routing.ResourceConflictError):
            self.submit("not-authorized", "dsh", "write", chat="other", cwd=tree)
        (tree / "hello.txt").write_text("live")
        before = ws.git(tree, "ls-files", "--stage").stdout
        info = self.submit("second", "dsh", "write", cwd=tree)
        self.assertEqual(info["shared_with"], ["first"])
        self.assertEqual(info["snapshot"], "none")
        self.assertEqual(self.activate("second"), tree)
        self.assertEqual((tree / "hello.txt").read_text(), "live")
        self.assertEqual(ws.git(tree, "ls-files", "--stage").stdout, before)
        with routing.connection() as db:
            self.assertTrue(ws.workspace_location(db, "room")["parallel_writes"])
            self.assertTrue(routing.workspace_details(db, "first")["active"][0]["shared"])
        self.submit("separate", "codex", "write")
        self.assertNotEqual(self.plan("separate").resource_path, tree)
        routing.save_workspace_mode("other", "worktree", parallel_writes=True)
        self.submit("third", "codex", "write", chat="other", cwd=tree)
        routing.save_workspace_mode("room", "worktree", parallel_writes=False)
        self.recheck("first", "second", "third")
        with self.assertRaises(routing.ResourceConflictError):
            self.submit("after-off", "dsh", "write", cwd=tree)

    def test_opt_in_does_not_admit_writers_during_copy_or_without_attestation(self):
        routing.save_workspace_mode("room", "worktree")
        routing.save_workspace_mode("room", "worktree", parallel_writes=True)
        self.submit("copy", "codex", "write")
        plan, created = self.plan("copy"), []
        tree = ws.working_directory(self.job("copy"), plan=plan, created=created)
        with self.assertRaises(routing.ResourceConflictError):
            self.submit("during", "dsh", "write", cwd=tree)
        with routing.connection(True) as db:
            ws.finish_preparation(db, self.job("copy"), plan, created)
            db.execute("UPDATE workspace_runs SET attempt='obsolete' WHERE dispatch='copy'")
        with self.assertRaises(routing.ResourceConflictError):
            self.submit("stale", "dsh", "write", cwd=tree)

    def test_join_does_not_hold_source_while_its_worker_starts(self):
        routing.save_workspace_mode("room", "worktree")
        routing.save_workspace_mode("other", "in-place")
        self.submit("first", "dsh", "write")
        tree = self.activate("first")
        routing.save_workspace_mode("room", "worktree", parallel_writes=True)
        self.submit("join", "codex", "write", cwd=tree)
        routing.save_workspace_mode("room", "worktree", parallel_writes=False)
        self.assertEqual(self.submit("source", "codex", "write", chat="other")["waiting_for"], [])
        self.recheck("join")
        self.assertEqual(self.activate("join"), tree)

    def test_back_to_back_explicit_writers_share_existing_checkout_without_preparation(self):
        routing.save_workspace_mode("room", "worktree")
        self.submit("base", "codex", "write")
        tree = self.activate("base")
        self.stop("base")
        routing.save_workspace_mode("room", "worktree", parallel_writes=True)
        for name in ("first", "second"):
            self.submit(name, "codex", "write", cwd=tree)
            self.assertIsNone(self.plan(name).target)
        self.recheck("second", "first")
        for name in ("second", "first"):
            self.assertEqual(self.activate(name), tree)

    def test_opt_in_allows_distinct_resumes_but_never_the_same_session(self):
        routing.save_workspace_mode("room", "worktree")
        routing.save_workspace_mode("room", "worktree", parallel_writes=True)
        for did in ("one", "two"):
            self.submit(did, "codex", "write")
            tree = self.activate(did)
            dispatch_worker.save(self.job(did), {"workdir": str(tree), "session_id": "native-" + did}, "completed")
        for did in ("one", "two"):
            routing.continue_dispatch("room", did, "resume-" + did, "continue")
            self.assertEqual(self.plan("resume-" + did).resource_path, tree)
        self.recheck("resume-one", "resume-two")
        with self.assertRaises(routing.ResourceConflictError) as duplicate:
            routing.continue_dispatch("room", "one", "duplicate", "continue")
        self.assertEqual(duplicate.exception.conflicts[0]["kind"], "session")

    def test_distinct_resumes_cannot_write_one_slot(self):
        routing.save_workspace_mode("room", "worktree")
        trees = []
        for did in ("one", "two"):
            self.submit(did, "codex", "write")
            tree = self.activate(did)
            trees.append(tree)
            dispatch_worker.save(self.job(did), {"workdir": str(tree), "session_id": "native-" + did}, "completed")
        self.assertEqual(trees[0], trees[1])
        routing.continue_dispatch("room", "one", "first", "continue")
        with self.assertRaises(routing.ResourceConflictError) as err:
            routing.continue_dispatch("room", "two", "second", "continue")
        self.assertEqual(err.exception.conflicts[0]["reason"], "overlapping_directory")
        self.stop("first")
        self.assertEqual(routing.continue_dispatch("room", "two", "second", "continue")["status"], "running")

    def test_review_does_not_copy_into_a_live_checkout_in_either_order(self):
        routing.save_workspace_mode("room", "worktree")
        routing.save_workspace_mode("other", "in-place")
        sub = self.repo / "sub"
        sub.mkdir()
        (sub / "base.txt").write_text("base")
        self.submit("first", "codex", "write", cwd=sub)
        workdir = self.activate("first")
        tree = workdir.parent
        (self.repo / ".gitmodules").write_text('[submodule "new"]\n\tpath = new\n\turl = ./new\n')
        ws.git(self.repo, "add", ".gitmodules")
        (self.repo / "later.txt").write_text("private source edit")
        before = ws.git(tree, "ls-files", "--stage").stdout
        with patch.object(ws, "prepare_submodules", side_effect=AssertionError("review seeded modules")), \
                patch.object(ws, "extend_checkout", side_effect=AssertionError("review expanded scope")):
            info = self.submit("direct", "dsh", "read-only", cwd=tree)
            self.assertEqual(info["snapshot"], "none")
            self.submit("source", "codex", "write", chat="other")
            self.recheck("direct", "source")
            self.assertEqual(self.activate("direct"), tree)
            self.stop("source")
            self.stop("direct")
            dispatch_worker.save(self.job("first"), {"workdir": str(workdir), "session_id": "native"}, "completed")
            info = self.submit("inferred", "dsh", "read-only")
            self.assertEqual(info["snapshot"], "none")
            routing.continue_dispatch("room", "first", "child", "continue")
            self.recheck("inferred", "child")
            self.assertEqual(self.activate("child"), workdir)
            self.assertEqual(self.activate("inferred"), tree)
        self.assertEqual(ws.git(tree, "ls-files", "--stage").stdout, before)
        self.assertFalse((tree / ".gitmodules").exists())
        self.assertFalse((tree / "later.txt").exists())

    def test_auto_writer_keeps_plain_directory_lock_in_both_orders(self):
        plain = self.root / "plain"
        nested = plain / "sub"
        nested.mkdir(parents=True)
        for fixed in ("in-place", "worktree"):
            routing.save_workspace_mode("other", fixed)
            for first, second in (("room", "other"), ("other", "room")):
                did = fixed + "-" + first
                self.submit(did, "dsh", "write", chat=first, cwd=nested)
                with self.assertRaises(routing.ResourceConflictError):
                    self.submit("blocked", "dsh", "write", chat=second, cwd=plain)
                self.stop(did)

    def test_auto_startup_review_never_selects_an_old_tree(self):
        self.submit("old", "codex", "write", request="worktree")
        tree = self.activate("old")
        dispatch_worker.save(self.job("old"), {"workdir": str(tree)}, "completed")
        self.submit("auto", "codex", "write")
        self.assertEqual(self.plan("auto").directory, self.repo)
        with self.assertRaises(routing.ResourceConflictError):
            self.submit("locked", "dsh", "read-only")
        routing.save_workspace_mode("room", "worktree")
        self.submit("fixed", "dsh", "read-only")
        self.assertEqual(self.plan("fixed").directory, self.repo)

    def test_foreign_checkout_reader_does_not_reserve_source_after_copy(self):
        routing.save_workspace_mode("room", "in-place")
        routing.save_workspace_mode("other", "worktree")
        self.submit("copy", "dsh", "write", request="worktree")
        checkout = self.activate("copy")
        self.submit("review", "codex", "read-only", chat="other", cwd=checkout)
        self.assertEqual(self.activate("review"), checkout)
        self.stop("copy")
        info = self.submit("edit", "dsh", "write")
        self.assertEqual(info["waiting_for"], [])
        self.assertEqual(self.plan("edit").directory, self.repo)
        self.recheck("edit")

    def check_source_write_after_copy(self, tree_executor, source_executor):
        routing.save_workspace_mode("room", "worktree")
        routing.save_workspace_mode("other", "in-place")
        (self.repo / "hello.txt").write_text("before")
        self.submit("tree", tree_executor, "write")
        job, plan, created = self.job("tree"), self.plan("tree"), []
        checkout = ws.working_directory(job, plan=plan, created=created)
        # Files on disk alone do not confirm that the worker finished copying.
        with self.assertRaises(routing.ResourceConflictError) as blocked:
            self.submit("edit", source_executor, "write", chat="other")
        self.assertEqual(blocked.exception.conflicts[0]["reason"], "source_reserved")
        self.assertIsNone(self.job("edit"))
        with routing.connection(True) as db:
            ws.finish_preparation(db, job, plan, created)
        info = self.submit("edit", source_executor, "write", chat="other")
        self.assertEqual((info["waiting_for"], info["shared_with"]), ([], []))
        self.recheck("edit")
        self.assertEqual(self.activate("edit"), self.repo)
        (self.repo / "hello.txt").write_text("after")
        self.assertEqual((checkout / "hello.txt").read_text(), "before")
        self.assertEqual(self.job("tree")["status"], "running")

    def test_cross_chat_codex_source_write_after_dsh_copy(self):
        self.check_source_write_after_copy("dsh", "codex")

    def test_cross_chat_dsh_source_write_after_codex_copy(self):
        self.check_source_write_after_copy("codex", "dsh")

    def test_ready_checkout_does_not_release_another_pending_copy(self):
        routing.save_workspace_mode("other", "in-place")
        for did in ("first", "pending"):
            self.submit(did, "dsh", "write", request="worktree")
        self.activate("first")
        with self.assertRaises(routing.ResourceConflictError) as blocked:
            self.submit("edit", "codex", "write", chat="other")
        self.assertEqual([(row["dispatch_id"], row["reason"]) for row in blocked.exception.conflicts],
                         [("pending", "source_reserved")])
        self.activate("pending")
        self.assertEqual(self.submit("edit", "codex", "write", chat="other")["waiting_for"], [])
        self.recheck("edit")

    def test_stale_ready_record_cannot_release_source(self):
        routing.save_workspace_mode("other", "in-place")
        self.submit("copy", "dsh", "write", request="worktree")
        attempt = self.job("copy")["attempt_id"]
        root = str(self.plan("copy").resource_path)
        for token, path in (("old-attempt", root), (attempt, root + "-old")):
            with self.subTest(token=token, path=path):
                with routing.connection(True) as db:
                    db.execute("UPDATE workspace_runs SET ready=1,attempt=?,root=? WHERE dispatch='copy'",
                               (token, path))
                with self.assertRaises(routing.ResourceConflictError) as blocked:
                    self.submit("edit", "codex", "write", chat="other")
                self.assertEqual(blocked.exception.conflicts[0]["reason"], "source_reserved")
                self.assertIsNone(self.job("edit"))

    def test_plain_folders_and_nested_git_write(self):
        plain = self.root / "plain"
        plain.mkdir()
        for policy in ("in-place", "worktree"):
            for chat in ("room", "other"):
                routing.save_workspace_mode(chat, policy)
            ids = []
            for n, (executor, mode, chat) in enumerate([
                ("codex", "write", "room"), ("dsh", "read-only", "room"),
                ("dsh", "write", "other"), ("dsh", "write", "room"), ("codex", "write", "other"),
            ]):
                did = f"{policy}-{n}"
                info = self.submit(did, executor, mode, chat=chat, cwd=plain)
                self.assertEqual(Path(info["directory"]), plain)
                self.assertNotIn(f"{policy}-1", info["shared_with"])
                ids.append(did)
            self.recheck(*reversed(ids))
            for did in ids:
                self.stop(did)
        routing.save_workspace_mode("room", "in-place")
        self.submit("parent", "codex", "write", cwd=self.root)
        self.submit("nested", "codex", "write")
        self.recheck("parent", "nested")

    def test_one_off_and_auto_use_resolved_mode(self):
        self.submit("read", "dsh", "read-only")
        self.submit("direct", "codex", "write", request="in-place")
        self.assertEqual(self.plan("direct").directory, self.repo)
        self.recheck("read", "direct")
        self.stop("read")
        self.submit("review", "dsh", "read-only")
        self.recheck("direct", "review")
        self.stop("review")
        self.stop("direct")
        routing.save_workspace_mode("room", "in-place")
        self.submit("first", "codex", "write", request="auto")
        self.submit("second", "dsh", "write", request="auto")
        self.submit("third", "codex", "write", request="auto")
        self.assertEqual(self.plan("first").directory, self.repo)
        trees = [self.plan(did) for did in ("second", "third")]
        self.assertTrue(all(plan.target and plan.committed_only for plan in trees))
        self.assertNotEqual(trees[0].target, trees[1].target)
        self.recheck("third", "second", "first")

    def test_immediate_review_follows_reserved_in_place_writer_over_older_worktree(self):
        self.submit("old", "codex", "write", request="worktree")
        checkout = self.activate("old")
        dispatch_worker.save(self.job("old"), {"workdir": str(checkout)}, "completed")
        self.submit("direct", "codex", "write", request="in-place")
        self.assertNotIn("workdir", json.loads(self.job("direct")["trace"]))
        self.submit("review", "dsh", "read-only")
        self.assertEqual(self.plan("review").directory, self.repo)
        self.recheck("review", "direct")
        self.stop("review")
        self.stop("direct")
        self.submit("later", "dsh", "read-only")
        self.assertEqual(self.plan("later").directory, checkout)

    def test_fixed_mode_does_not_bypass_snapshot_or_native_lease(self):
        routing.save_workspace_mode("room", "in-place")
        routing.save_workspace_mode("other", "in-place")
        for owner in ("room", "other"):
            routing.save_workspace_mode(owner, "in-place", parallel_writes=True)
        self.submit("copy", "dsh", "write", request="worktree")
        with self.assertRaises(routing.ResourceConflictError) as blocked:
            self.submit("foreign", "codex", "write", chat="other")
        self.assertEqual(blocked.exception.conflicts[0]["reason"], "source_reserved")
        self.assertIsNone(self.job("foreign"))
        self.assertEqual(self.submit("local", "codex", "write")["waiting_for"], ["copy"])
        self.recheck("copy", "local")
        dispatch_worker.save(self.job("local"), {"session_id": "native", "workdir": str(self.repo)}, "completed")
        self.stop("copy")
        routing.continue_dispatch("room", "local", "child", "continue")
        with self.assertRaises(routing.ResourceConflictError) as duplicate:
            routing.continue_dispatch("room", "local", "duplicate", "continue")
        self.assertEqual(duplicate.exception.conflicts[0]["kind"], "session")
        self.assertIsNone(self.job("duplicate"))
