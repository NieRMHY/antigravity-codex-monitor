"""Exercise read-to-write continuations in temporary Git and DSH profiles."""

import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch

import test_issue86 as fixture
import test_v284 as helpers
import test_v285 as native
import dispatch_status
import dispatch_workspace as ws
import dsh_groups
import dsh_native
import dsh_options
import routing


def initialize(repo):
    ws.git(repo, "init", "-q")
    ws.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
           "commit", "--allow-empty", "-qm", "base")


class CheckoutChecks(unittest.TestCase):
    setUp = helpers.LocalProfile.setUp
    insert = helpers.LocalProfile.insert

    def test_explicit_write_does_not_override_read_only_preset(self):
        self.insert("view")
        job = dict(parent_dispatch_id="view", conversation="room", mode="write", resume="session-test")
        with routing.connection() as db:
            request = {"explicit_write": True}
            resolve = dsh_options._resume_permission
            self.assertEqual(resolve(db, job, request, ""), "workspace-write")
            self.assertEqual(resolve(db, job, dict(request, permission="read-only"), ""), "read-only")
            self.assertEqual(resolve(db, dict(job, mode="read-only"), request, ""), "read-only")
            self.assertEqual(resolve(db, job, {}, ""), "")
            self.assertEqual(resolve(db, job, request, "read-only"), "read-only")
            self.assertEqual(resolve(db, dict(job, conversation="other"), request, ""), "")
            self.assertEqual(resolve(db, dict(job, resume="session-other"), request, ""), "")

    def test_stale_write_only_recovers_a_confirmed_temporary_limit(self):
        self.insert("stale", start=20)
        job = dict(conversation="room", mode="write", resume="session-test")
        request = dict(explicit_write=True)
        with routing.connection(True) as db:
            db.execute("""UPDATE jobs SET mode='write', trace=json_set(trace,'$.dsh_permission','read-only')
                          WHERE id='stale'""")
            self.assertEqual(dsh_options._resume_permission(db, job, request, ""), "")
        self.insert("temporary", start=10)
        with routing.connection(True) as db:
            self.assertEqual(dsh_options._resume_permission(db, job, {}, ""), "")
            self.assertEqual(dsh_options._resume_permission(db, job, request, ""), "workspace-write")
            db.execute("INSERT INTO dsh_tasks(id,request) VALUES (?,?)",
                       ("temporary", json.dumps(dict(permission="read-only"))))
            self.assertEqual(dsh_options._resume_permission(db, job, request, ""), "read-only")

    def test_retry_respects_new_read_only_limit(self):
        self.insert("retry")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET mode='write' WHERE id='retry'")
            job = db.execute("SELECT * FROM jobs WHERE id='retry'").fetchone()
            db.execute("INSERT INTO dsh_tasks(id,request,config) VALUES (?,?,?)",
                       ("retry", "{}", json.dumps(dict(agent="standard", permission="workspace-write"))))
            dsh_options.save(db, "room", dict(permission="read-only", agent="other"))
            expected = dict(agent="standard", permission="read-only")
            self.assertEqual(dsh_options.freeze(db, job, "dsh", True), expected)
            self.assertEqual(json.loads(db.execute("SELECT config FROM dsh_tasks WHERE id='retry'").fetchone()[0]),
                             expected)

    def test_headless_can_enforce_only_the_matching_sandbox(self):
        job = dict(conversation="room", mode="read-only", resume="session-test", cwd=str(self.cwd),
                   dsh_options=dict(permission="read-only"))
        with patch.object(dsh_native, "descriptor", return_value=None), patch.object(dsh_native, "available", return_value=False):
            self.assertIsNone(dsh_native.prepare(job, {}, self.home, {}))
            with self.assertRaisesRegex(ValueError, "SDK-Preset unavailable"):
                dsh_native.prepare(dict(job, mode="write"), {}, self.home, {})

    def test_verify_repo_scope_and_conversation(self):
        initialize(self.cwd)
        target = ws.checkout_path(ws.scratch_root(), "room", self.cwd)
        target.parent.mkdir(parents=True)
        ws.git(self.cwd, "worktree", "add", "--detach", target, "HEAD")
        job = dict(conversation="room", mode="write", resume="session-test",
                   workspace_source=str(self.cwd), workspace_checkout=str(target))
        trace = dict(workspace_kind="worktree", source_workdir=str(self.cwd))
        proof = dsh_native._checkout_switch(job, trace, target, {})
        self.assertEqual(proof["source"], str(self.cwd))
        self.assertIsNone(dsh_native._checkout_switch(dict(job, mode="read-only"), trace, target, {}))
        self.assertIsNone(dsh_native._checkout_switch(dict(job, resume=""), trace, target, {}))
        self.assertIsNone(dsh_native._checkout_switch(job, {"workspace_kind": "worktree"}, target, {}))
        for request, dest in [(dict(job, conversation="other"), target), (job, target / "subfolder")]:
            with self.assertRaisesRegex(ValueError, "Cannot verify"):
                dsh_native._checkout_switch(request, trace, dest, {})
        # An actual linked checkout at the expected path can still belong to
        # an unrelated repository. A path comparison alone cannot authorize it.
        other = self.home / "unrelated"
        other.mkdir()
        initialize(other)
        ws.git(self.cwd, "worktree", "move", target, self.home / "moved")
        ws.git(other, "worktree", "add", "--detach", target, "HEAD")
        with self.assertRaisesRegex(ValueError, "original repository"):
            dsh_native._checkout_switch(job, trace, target, {})


@unittest.skipUnless(helpers.DSH, "requires DeepSeek Harness")
class ReadToWrite(unittest.TestCase):
    setUp = fixture.NativeTransfer.setUp
    start = fixture.NativeTransfer.start
    run_cli = fixture.NativeTransfer.run_cli
    insert = fixture.NativeTransfer.insert
    add_history = fixture.NativeTransfer.add_history
    configure = fixture.NativeTransfer.configure

    def wait(self, did):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            state = dispatch_status.summary("room", did)
            if state["status"] not in ("running", "pending"):
                self.assertEqual(state["status"], "completed", state.get("error_detail", state))
                with routing.connection() as db:
                    return json.loads(db.execute("SELECT trace FROM jobs WHERE id=?", (did,)).fetchone()[0])
            time.sleep(.1)
        self.fail("Timed out waiting for " + did)

    def test_migrated_read_into_worktree_and_second_write(self):
        os.environ["DSH_AGENTS_HOME"] = str(self.home / ".agents")
        peer = self.start(fixture.Capture)
        peer.inputs = []
        initialize(self.cwd)
        source = self.cwd / "nested folder"
        source.mkdir()
        (source / "pending.txt").write_text("original")
        target = self.home / "shared"
        target.mkdir()
        (target / "AGENTS.md").write_text("PROOF-SHARED-INITIAL")
        (target / "CLAUDE.local.md").write_text("PROOF-PRIVATE-EXCLUDED")
        request = dict(cwd=str(source), origin=str(self.cwd), worktree=True, shared=True, agent="standard",
                       sandbox="read-only", permission="read-only", request="first", prompt="Read", effort="low")
        sid = self.run_cli(request)[0]["sessionId"]
        self.add_history("read", "room", sid, source, self.cwd, "project")
        routing.save_workspace_mode("room", "worktree")
        profile = dsh_groups.home() / "profiles/desktop"
        profile.mkdir(parents=True)
        dsh_groups.configure_desktop(Path(dsh_native.__file__).parent)
        env = routing.codex_environment()
        cmd = native.dispatch_worker.dsh_command(self.cwd, env) + [
            "web", "--patch", str(profile / "cordis.patch.yml"), "--no-open", "--port", "0"]
        proc = subprocess.Popen(cmd, cwd=self.cwd, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=dsh_native.FLAGS)
        try:
            for _ in range(200):
                if dsh_native.descriptor() or proc.poll() is not None:
                    break
                time.sleep(.1)
            self.assertTrue(dsh_native.descriptor())
            draft = dict(choice="new", folder=str(target), title="Shared", history="move",
                         manual=True, native=False, local=False)
            result = self.configure(draft, self.configure(draft)["token"])
            self.assertEqual(result["success"], 1, result)
            routing.continue_dispatch("room", "read", "edit", "Write", mode="write",
                                      dsh_permission="workspace-write")
            trace = self.wait("edit")
            checkout = ws.checkout_path(ws.scratch_root(), "room", self.cwd) / source.name
            self.assertEqual((trace["session_id"], trace["workdir"], trace["dsh_origin"]),
                             (sid, str(checkout), str(target)))
            self.assertEqual(trace["dsh_permission"], "workspace-write")
            self.assertIn("PROOF-SHARED-INITIAL", peer.inputs[-1])
            self.assertNotIn("PROOF-PRIVATE-EXCLUDED", peer.inputs[-1])
            root = dsh_groups.home() / "antigravity-monitor"
            binding, marker = [json.loads((root / part / (sid + ".json")).read_bytes())
                               for part in ("bindings", "origins")]
            self.assertEqual(binding["dir"], str(checkout))
            self.assertEqual(binding["shared"], str(target))
            self.assertTrue(binding["skipLocal"])
            self.assertEqual(marker["checkout"]["dir"], str(checkout))
            self.assertEqual((checkout / "pending.txt").read_text(), "original")
            (checkout / "pending.txt").write_text("isolated")
            (target / "AGENTS.md").write_text("PROOF-SHARED-UPDATED")
            routing.continue_dispatch("room", "edit", "again", "Follow up")
            trace = self.wait("again")
            self.assertEqual((trace["session_id"], trace["workdir"]), (sid, str(checkout)))
            self.assertIn("PROOF-SHARED-UPDATED", peer.inputs[-1])
            self.assertEqual((source / "pending.txt").read_text(), "original")
            self.assertEqual((checkout / "pending.txt").read_text(), "isolated")
            self.assertEqual(dsh_native.query("inspect", session=sid)["workdir"], str(checkout))
        finally:
            proc.terminate()
            proc.wait(timeout=15)

    def test_in_place_native_write_and_read_only_denial(self):
        os.environ["DSH_AGENTS_HOME"] = str(self.home / ".agents")
        peer = self.start()
        routing.save_global_defaults(default_executor="dsh", workspace_mode="in-place")
        for case, preset in (("allowed", None), ("restricted", "read-only")):
            with self.subTest(case=case):
                folder = self.cwd / case
                folder.mkdir()
                peer.RequestHandlerClass = native.MessagesHandler
                first = "read-" + case
                routing.prepare("room", first, "Read project", str(folder), mode="read-only", dsh_permission=preset)
                sid = self.wait(first)["session_id"]
                peer.RequestHandlerClass = native.WriteHandler
                routing.continue_dispatch("room", first, case, "Write native-proof.txt", mode="write")
                trace = self.wait(case)
                self.assertEqual((trace["session_id"], Path(trace["workdir"])), (sid, folder))
                proof = folder / "native-proof.txt"
                if preset:
                    self.assertEqual(trace["dsh_permission"], "read-only")
                    with routing.connection() as db:
                        events = [json.loads(r[0]) for r in db.execute(
                            "SELECT event FROM job_events WHERE job_id=?", (case,))]
                    self.assertTrue(any(e.get("phase") == "error" and "read-only" in e.get("output", "")
                                        for e in events))
                    self.assertFalse(proof.exists())
                else:
                    self.assertEqual(trace["dsh_permission"], "workspace-write")
                    self.assertEqual(proof.read_text(), "checkout only")

    def test_sdk_external_binding_writes_only_in_checkout(self):
        os.environ["DSH_AGENTS_HOME"] = str(self.home / ".agents")
        peer = self.start()
        initialize(self.cwd)
        shared = self.home / "workspace"
        shared.mkdir()
        (shared / "AGENTS.md").write_text("project-memory-proof")
        req = dict(cwd=str(self.cwd), origin=str(shared), shared=True, worktree=True,
                   agent="standard", sandbox="read-only", permission="read-only",
                   request="first", prompt="Read", effort="low")
        sid = self.run_cli(req)[0]["sessionId"]
        self.add_history("read", "room", sid, self.cwd, self.cwd, "existing")
        routing.save_workspace_mode("room", "worktree")
        peer.RequestHandlerClass = native.WriteHandler
        routing.continue_dispatch("room", "read", "edit", "Write native-proof.txt", mode="write")
        trace = self.wait("edit")
        checkout = ws.checkout_path(ws.scratch_root(), "room", self.cwd)
        self.assertEqual(trace["session_id"], sid)
        self.assertEqual(trace["dsh_origin"], str(shared))
        self.assertEqual(trace["dsh_permission"], "workspace-write")
        self.assertEqual(trace["transport_kind"], "dsh_sdk_preset")
        self.assertTrue(peer.shared)
        self.assertEqual((checkout / "native-proof.txt").read_text(), "checkout only")
        for path in (self.cwd, shared):
            self.assertFalse((path / "native-proof.txt").exists())
        # A subsequent directory replacement must still be rejected before
        # the model sees a new prompt.
        before = len(peer.efforts)
        checkout.rename(self.home / "moved")
        checkout.mkdir()
        self.run_cli(dict(req, request="replaced", session=sid, cwd=str(checkout)), ok=False)
        self.assertEqual(len(peer.efforts), before)
