"""Project settings and closed-session migration. Only temporary DSH homes and local model fixtures."""

import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import unittest
from unittest.mock import patch

import test_v284 as fixture
import test_v285 as native
import dsh_groups
import dsh_native
import dsh_options
import dsh_project
import routing
import workspace_names


class ProjectSettings(unittest.TestCase):
    setUp = fixture.LocalProfile.setUp
    insert = fixture.LocalProfile.insert
    add_history = fixture.LocalProfile.add_history

    def workspace(self):
        other = self.home / "workspace"
        other.mkdir()
        desktop = dsh_groups.home() / "storages"
        desktop.mkdir(parents=True)
        (desktop / "workspace.json").write_text(json.dumps(dict(tables=dict(
            workspaces={"w": dict(path=str(other), title="Team")}))))
        return other

    def configure(self, draft, token="", exclude=()):
        return dsh_project.configure("room", str(self.cwd), draft, {},
                                     action="apply" if token else "preview", token=token, exclude=exclude)

    def test_workspace_environment_primary_directory_and_legacy_records(self):
        legacy = self.workspace()
        registry = dsh_groups.home() / "storages/workspace.json"
        tables = json.loads(registry.read_bytes())["tables"]
        primary = dict(kind="dir", path=str(self.cwd))
        extra = dict(kind="dir", path=str(legacy))
        tables["environments"] = dict(e=dict(resources=[primary, extra]),
                                      invalid=dict(resources=[None, primary]))
        tables["workspaces"].update(
            a=dict(title="Alpha", defaultEnvironmentId="e", path=str(legacy)),
            stale=dict(defaultEnvironmentId="gone", path=str(legacy)),
            bad=dict(defaultEnvironmentId="invalid"), missing=dict(defaultEnvironmentId=[]))
        registry.write_text(json.dumps(dict(tables=tables)))
        self.assertEqual(dsh_options.groups(), [dict(id="w", title="Team", path=str(legacy)),
                                                dict(id="a", title="Alpha", path=str(self.cwd))])
        self.assertEqual(workspace_names.WorkspaceNames([]).native[self.cwd], ("a", "Alpha"))

    def test_shared_directory_follows_session_and_never_guesses_a_title(self):
        self.workspace()
        registry = dsh_groups.home() / "storages/workspace.json"
        groups = {wid: dict(title=wid.upper(), defaultEnvironmentId="e", sessionIds=["session-"+wid])
                  for wid in ("a", "b")}
        env = dict(resources=[dict(kind="dir", path=str(self.cwd))])
        registry.write_text(json.dumps(dict(tables=dict(workspaces=groups, environments={"e": env}))))
        sessions = [dict(executor="dsh", session_id="session-"+wid, cwd=str(self.cwd))
                    for wid in ("a", "b", "unknown")]
        workspace_names.apply_titles(sessions)
        self.assertEqual([s.get("dsh_workspace") for s in sessions],
                         [dict(id="a", title="A"), dict(id="b", title="B"), None])
        with patch.object(dsh_groups, "request_title") as rename:
            workspace_names.WorkspaceNames([]).sync_title(self.cwd, "New title")
            rename.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Multiple DSH workspaces"):
            self.configure(dict(choice="project", title="New title"))
        plan = self.configure(dict(choice="existing", target="b", title="B"))
        self.assertEqual(plan["path"], str(self.cwd))

    def test_multi_root_scratch_never_infers_an_ambiguous_workspace_from_row_order(self):
        self.workspace()
        registry = dsh_groups.home() / "storages/workspace.json"
        second = self.home / "second"
        temp = self.home / "scratch/conversations/chat-room"
        second.mkdir()
        temp.mkdir(parents=True)
        env = dict(resources=[dict(kind="dir", path=str(self.cwd))])
        with patch.object(dsh_options, "bound_folders", return_value=[self.cwd, second]):
            with routing.connection(True) as db:
                for root, settings in [(self.cwd, dict(group="project", target="")),
                                       (second, dict(group="existing", target="b"))]:
                    db.execute("INSERT OR REPLACE INTO dsh_preferences VALUES (?,?)",
                               (dsh_options.project_key(root), json.dumps(settings)))
            for order in ("ab", "ba"):
                groups = {wid: dict(title=wid, defaultEnvironmentId="e") for wid in order}
                registry.write_text(json.dumps(dict(tables=dict(workspaces=groups, environments={"e": env}))))
                self.assertTrue(self.dispatch_request(temp)["scratch"])
            dsh_options.manage_workspace("switch", "room", str(self.cwd), "b", "", "", "", True)
            request = self.dispatch_request(temp)
            self.assertFalse(request["scratch"])
            self.assertEqual(Path(request["origin"]), self.cwd)

    def dispatch_request(self, directory):
        job = dict(conversation="room", cwd=str(directory), mode="read-only", effort="medium",
                   prompt="test", dsh_options={"group": "project"})
        with patch.object(dsh_native, "available", return_value=True), patch.object(dsh_native, "sdk_args", return_value=[]):
            return json.loads(dsh_native.prepare(job, {}, self.home, {})[1])

    def test_multi_root_scratch_history_follows_full_project_only(self):
        target = self.workspace()
        second, unrelated = self.home / "second", self.home / "unrelated"
        temp = self.home / "scratch/conversations/chat-room"
        for path in (second, unrelated, temp):
            path.mkdir(parents=True)
        for key, chat in (("first", "room"), ("again", "room"), ("peer", "peer"),
                          ("overlap", "overlap"), ("unknown", "temporary"), ("busy", "room")):
            sid = "session-first" if key == "again" else "session-" + key
            self.add_history(key, chat, sid, temp, placement="project",
                             status="running" if key == "busy" else "completed")
        folders = {"room": [self.cwd, second], "peer": [second, self.cwd], "overlap": [self.cwd, unrelated]}
        draft = dict(choice="existing", target="w", title="Team", history="move", native=False, manual=True)
        with patch.object(dsh_options, "bound_folders", side_effect=lambda chat: folders.get(chat, [])):
            dsh_options.manage_workspace("switch", "room", str(self.cwd), "w", "", "", "", True)
            request = self.dispatch_request(temp)
            self.assertEqual(Path(request["origin"]), target)
            self.assertTrue(request["shared"])
            preview = self.configure(dict(draft, sync=True))
            self.assertEqual({i["session"] for i in preview["items"]}, {"session-first", "session-peer"})
            self.assertEqual(preview["stats"]["busy"], 1)
            self.assertEqual(preview["stats"]["unavailable"], 0)
            partial = self.configure(draft)
            self.assertEqual(partial["items"], [])
            self.assertEqual(partial["stats"]["unavailable"], 1)
            self.assertEqual(partial["stats"]["busy"], 1)
            dsh_options.manage_workspace("unlink", "room", str(second), "", "", "", "", False)
            self.assertTrue(self.dispatch_request(temp)["scratch"])

    def test_plain_subfolders_keep_project_and_checkout_boundaries(self):
        target = self.workspace()
        nested = self.cwd / "nested"
        child, separate, repo = self.cwd / "docs/part", nested / "part", self.cwd / "repo"
        for path in (child, separate, repo / ".git"):
            path.mkdir(parents=True)
        for key, path in (("child", child), ("nested", separate), ("repo", repo)):
            self.add_history(key, "room", "session-" + key, path, placement="project")
        draft = dict(choice="existing", target="w", title="Team", history="move", native=False)
        # A first preview has no saved project key or host metadata yet.
        self.add_history("foreign", "other", "session-foreign", child, placement="project")
        self.assertEqual({i["session"] for i in self.configure(draft)["items"]}, {"session-child", "session-nested"})
        with patch.object(dsh_options, "bound_folders", return_value=[self.cwd, nested]):
            dsh_options.manage_workspace("switch", "room", str(self.cwd), "w", "", "", "", False)
            request = self.dispatch_request(child)
            self.assertEqual((Path(request["origin"]), Path(request["cwd"])), (target, child))
            self.assertTrue(request["shared"])
            self.assertEqual(dsh_options.workspace_info("room", str(child))["project_path"], str(self.cwd))
            self.assertEqual(Path(self.dispatch_request(separate)["origin"]), nested)
            self.assertEqual(Path(self.dispatch_request(repo)["origin"]), repo)
            self.assertEqual({i["session"] for i in self.configure(draft)["items"]}, {"session-child", "session-foreign"})
        # A saved project still works if the host has no conversation metadata.
        self.assertEqual(Path(self.dispatch_request(child)["origin"]), target)
        self.assertEqual(Path(self.dispatch_request(repo)["origin"]), repo)

    def test_partial_chat_folders_and_project_name(self):
        project_id = "e924bbc2-9525-440d-8977-a6a0123412c4"
        base = self.home / ".gemini"
        (base / "antigravity").mkdir(parents=True)
        (base / "config/projects").mkdir(parents=True)
        second = self.home / "another folder"
        second.mkdir()
        db = sqlite3.connect(base / "antigravity/conversation_summaries.db")
        try:
            db.execute("CREATE TABLE conversation_summaries(conversation_id, workspace_uris, project_id)")
            db.execute("INSERT INTO conversation_summaries VALUES (?,?,?)", ("room", json.dumps([self.cwd.as_uri()]), project_id))
            db.commit()
        finally:
            db.close()
        resources = [dict(folderUri=f.as_uri()) for f in (second, self.cwd)]
        cfg = base / "config/projects" / (project_id + ".json")
        cfg.write_text(json.dumps(dict(name="Team", projectResources=dict(resources=resources))))
        info = dsh_options.workspace_info("room", str(self.cwd))
        self.assertEqual(info["project_title"], "Team")
        self.assertEqual(info["folders"], [str(self.cwd), str(second)])
        cfg.unlink()
        self.assertEqual(dsh_options.bound_folders("room"), [self.cwd])

    def test_folder_picker_only_returns_selected_directory(self):
        with patch.object(dsh_project.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(str(self.cwd)).encode())
            self.assertEqual(dsh_project.pick_folder("room", str(self.cwd)), {"path": str(self.cwd)})
            run.return_value = subprocess.CompletedProcess([], 0, b'""')
            self.assertEqual(dsh_project.pick_folder("room", str(self.cwd)), {"cancelled": True})
            run.return_value = subprocess.CompletedProcess([], 1)
            self.assertEqual(dsh_project.pick_folder("room", str(self.cwd)), {"unavailable": True})

    def test_confirm_copy_multiple_roots_and_overlays(self):
        other = self.workspace()
        second = self.home / "second"
        second.mkdir()
        for name in dsh_project.BASE + dsh_project.LOCAL:
            (self.cwd / name).write_text(name)
        dest = other / "CLAUDE.md"
        dest.write_text("old")
        change = dict(choice="existing", target="w", title="Team", sync=True, copy=True, local=False)
        with patch.object(dsh_options, "bound_folders", return_value=[self.cwd, second]):
            plan = self.configure(change)
            self.assertEqual(plan["roots"], [str(self.cwd), str(second)])
            self.assertEqual([f["change"] for f in plan["files"]], ["create", "overwrite"])
            self.assertEqual(dest.read_text(), "old")
            dest.write_text("changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                self.configure(change, plan["token"])
            self.assertFalse((other / "AGENTS.md").exists())
            plan = self.configure(change)
            result = self.configure(change, plan["token"])
            self.assertEqual(result["copied"], list(dsh_project.BASE))
            self.assertFalse((other / "CLAUDE.local.md").exists())
            with routing.connection() as db:
                for root in (self.cwd, second):
                    choice = dsh_options.project_choice(db, root)
                    self.assertEqual(choice["target"], "w")
                    self.assertTrue(choice["skip_local"])
            del change["local"]
            plan = self.configure(change)
            result = self.configure(change, plan["token"])
            self.assertEqual(result["copied"], list(dsh_project.LOCAL))
        self.assertEqual((other / "AGENTS.local.md").read_text(), "AGENTS.local.md")

    def test_project_binding_not_misclassified_as_manual(self):
        self.workspace()
        self.add_history("auto", "room", "session-auto", self.cwd, placement="project")
        self.add_history("chosen", "room", "session-chosen", self.cwd, placement="existing")
        self.add_history("bound", "room", "session-bound", self.cwd, placement="existing")
        self.add_history("regroup", "room", "session-regroup", self.cwd, placement="project")
        folder = dsh_groups.home() / "antigravity-monitor/origins"
        folder.mkdir(parents=True)
        for did, marker in [("auto", {}), ("chosen", {}), ("bound", {"automatic": True}),
                            ("regroup", {"native": False})]:
            (folder / ("session-" + did + ".json")).write_text(json.dumps(
                dict(conversation="room", dispatch=did, target="w", group="existing", **marker)))
        draft = dict(choice="existing", target="w", title="Team", history="move", native=False)
        preview = self.configure(draft)
        self.assertEqual({x["session"] for x in preview["items"]}, {"session-auto", "session-bound"})
        self.assertEqual(preview["stats"]["manual"], 2)
        draft["manual"] = True
        self.assertEqual(len(self.configure(draft)["items"]), 4)

    def test_no_write_with_stale_desktop(self):
        self.workspace()
        with patch.object(dsh_native, "descriptor", return_value={"version": 1, "projectProtocol": 2}):
            with self.assertRaisesRegex(ValueError, "Restart DSH"):
                self.configure(dict(choice="existing", target="w", title="Team", history="move"))
        self.assertFalse(dsh_options.workspace_info("room", str(self.cwd))["project_choice"])

    def test_scope_and_selection(self):
        self.workspace()
        other = self.home / "unrelated"
        other.mkdir()
        self.add_history("shared", "other", "session-normal", self.cwd, placement="project")
        self.add_history("manual", "room", "session-manual", self.cwd, placement="named")
        self.add_history("import", "room", "session-native", self.cwd, placement="existing")
        self.add_history("foreign", "room", "session-foreign", other)
        self.add_history("running", "room", "session-live", self.cwd, status="running")
        with routing.connection(True) as db:
            db.execute("""UPDATE dsh_tasks SET config=json_set(config,'$.imported',1) WHERE id='import'""")
        draft = dict(choice="existing", target="w", title="Team", history="move", native=False)
        result = self.configure(draft)
        self.assertEqual([x["session"] for x in result["items"]], ["session-normal"])
        for key in ("busy", "manual", "imported"):
            self.assertEqual(result["stats"][key], 1)
        draft.update(imported=True, manual=True)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.configure(draft, result["token"])
        plan = self.configure(draft)
        self.assertEqual(len(plan["items"]), 3)
        def desktop(action, **req):
            if req["operation"] == "headers":
                return {"origins": {}}
            raise ValueError("Error: busy")

        with patch.object(dsh_native, "descriptor", return_value={"projectProtocol": dsh_native.PROJECT_PROTOCOL}), patch.object(
            dsh_native, "query", side_effect=desktop
        ) as query:
            result = self.configure(draft, plan["token"], ["session-normal", "session-manual"])
            # One busy at preview, two unchecked, one busy at apply.
            self.assertEqual(result["skipped"], 4)
            self.assertEqual(query.call_count, 2)
            self.assertTrue(query.call_args.kwargs["imported"])

    def test_temporary_chats_do_not_inherit_unrelated_workspace(self):
        temp = self.home / "scratch/conversations/chat-first"
        temp.mkdir(parents=True)
        job = dict(conversation="room", cwd=str(temp), mode="read-only", effort="medium", prompt="test",
                   dsh_options={"group": "existing", "target": "missing"})
        with patch.object(dsh_native, "available", return_value=True), patch.object(dsh_native, "sdk_args", return_value=[]):
            body = json.loads(dsh_native.prepare(job, {}, self.home, {})[1])
        self.assertFalse(body["shared"])
        self.assertEqual(Path(body["origin"]), self.home / "scratch/Scratch")

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_rollback_and_recovery(self):
        dsh_groups.home().mkdir(parents=True, exist_ok=True)
        subprocess.run(["node", "tests/dsh-transfer.mjs"], cwd=Path(__file__).resolve().parents[1],
                       check=True, timeout=20)


class Capture(native.MessagesHandler):
    def do_POST(self):
        buf = self.rfile.read(int(self.headers["Content-Length"]))
        body = json.loads(buf)
        if body.get("stream"):
            self.server.inputs.append(json.dumps(body["messages"]))
        original = self.rfile
        try:
            self.rfile = io.BytesIO(buf)
            super().do_POST()
        finally:
            self.rfile = original


@unittest.skipUnless(fixture.DSH, "requires DSH")
class NativeTransfer(unittest.TestCase):
    setUp = fixture.LocalProfile.setUp
    insert = fixture.LocalProfile.insert
    add_history = fixture.LocalProfile.add_history
    configure = ProjectSettings.configure
    start = native.DshNative.start
    run_cli = native.DshNative.run_cli

    def test_ledger_failure_rolls_back_and_restart_obeys_commit(self):
        os.environ["DSH_AGENTS_HOME"] = str(self.home / ".agents")
        self.start()
        project, target = self.cwd, self.home / "destination"
        target.mkdir()
        req = dict(cwd=str(project), origin=str(project), agent="standard",
                   sandbox="read-only", permission="read-only", prompt="Fixture", effort="low")
        sid, other = [self.run_cli(dict(req, request=k))[0]["sessionId"] for k in ("first", "second")]
        for job, session in (("one", sid), ("two", other)):
            self.add_history(job, "room", session, project, project, "project")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace=json_set(trace,'$.dsh_origin',?)", (str(project),))
        root = dsh_groups.home() / "antigravity-monitor"
        journal = root / "moving" / (sid + ".json")
        def snapshot():
            with routing.connection() as db:
                ledger = tuple(db.execute("""SELECT trace,config,request FROM jobs JOIN dsh_tasks USING(id)
                                             WHERE id='one'""").fetchone())
            paths = [root / folder / (sid + ".json") for folder in ("origins", "bindings")]
            return (ledger, [f.read_bytes() if f.is_file() else None for f in paths],
                    dsh_native.query("inspect", session=sid)["cwd"])

        profile = dsh_groups.home() / "profiles/desktop"
        profile.mkdir(parents=True)
        dsh_groups.configure_desktop(Path(native.dispatch_worker.__file__).parent)
        env = routing.codex_environment()
        cmd = native.dispatch_worker.dsh_command(project, env) + [
            "web", "--patch", str(profile / "cordis.patch.yml"), "--no-open", "--port", "0"]
        proc = subprocess.Popen(cmd, cwd=project, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=dsh_native.FLAGS)
        try:
            for _ in range(200):
                if dsh_native.descriptor() or proc.poll() is not None:
                    break
                time.sleep(.1)
            self.assertEqual(dsh_native.descriptor()["projectProtocol"], dsh_native.PROJECT_PROTOCOL)
            draft = dict(choice="new", folder=str(target), title="Shared", history="move", manual=True, native=False)
            def apply(exclude=()):
                return self.configure(draft, self.configure(draft)["token"], exclude)

            # Fail the second SQL update. The first update and the native
            # move must roll back, without rolling back the other session.
            before = snapshot()
            with routing.connection(True) as db:
                db.execute("""CREATE TRIGGER fail_task BEFORE UPDATE OF config ON dsh_tasks WHEN OLD.id='one'
                              BEGIN SELECT RAISE(ABORT, 'task failure'); END""")
            result = apply()
            self.assertEqual((result["failed"], result["success"]), (1, 1), result)
            self.assertEqual(result["results"], [dict(session=sid, reason="ledger_rollback")])
            self.assertEqual(snapshot(), before)
            self.assertFalse(journal.exists())
            self.assertEqual(dsh_native.query("inspect", session=other)["cwd"], str(target))
            w = next(w for w in dsh_options.groups() if w["path"] == str(target))
            draft.update(choice="existing", target=w["id"])

            # Simulate the desktop going away before the rollback acknowledgement.
            with patch.object(dsh_project, "_settle", side_effect=ValueError("recovery")):
                self.assertEqual(apply([other])["failed"], 1)
            self.assertTrue(journal.exists())
            dsh_project.recover_pending()
            self.assertFalse(journal.exists())
            self.assertEqual(snapshot(), before)
            with routing.connection(True) as db:
                db.execute("DROP TRIGGER fail_task")

            # Crash after COMMIT, before confirmation. A restart must finish,
            # never reverse, this particular transaction.
            with patch.object(dsh_project, "_settle", side_effect=ValueError("recovery")):
                self.assertEqual(apply([other])["failed"], 1)
            self.assertTrue(journal.exists())
            dsh_project.recover_pending(sid)
            self.assertFalse(journal.exists())
            moved = snapshot()
            self.assertEqual(moved[2], str(target))
            self.assertEqual(json.loads(moved[0][0])["dsh_origin"], str(target))
            self.assertEqual(json.loads(moved[0][1])["native_origin"], str(target))

            # Same destination changes only the bindings. A failed COMMIT
            # must also restore these files byte for byte.
            with routing.connection(True) as db:
                db.execute("CREATE TABLE fault(n REFERENCES jobs(id) DEFERRABLE INITIALLY DEFERRED)")
                db.execute("""CREATE TRIGGER fail_commit AFTER UPDATE OF trace ON jobs WHEN OLD.id='one'
                              BEGIN INSERT INTO fault VALUES ('missing-job'); END""")
            draft["local"] = False
            self.assertEqual(apply([other])["results"], [dict(session=sid, reason="ledger_rollback")])
            self.assertFalse(journal.exists())
            self.assertEqual(snapshot(), moved)
            with routing.connection(True) as db:
                db.execute("DROP TRIGGER fail_commit")
            self.assertEqual(apply([other])["success"], 1)
            self.assertTrue(json.loads(snapshot()[1][1])["skipLocal"])
        finally:
            proc.terminate()
            proc.wait(timeout=15)

    def test_native_history_and_desktop_resume(self):
        os.environ["DSH_AGENTS_HOME"] = str(self.home / ".agents")
        peer = self.start(Capture)
        peer.inputs = []
        project = self.cwd
        repo = lambda *args: subprocess.run(["git", *args], cwd=project, capture_output=True, check=True)
        repo("init", "-q")
        repo("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
             "commit", "--allow-empty", "-m", "initial", "-q")
        checkout = self.home / "checkout"
        repo("worktree", "add", "--detach", str(checkout), "HEAD")
        (checkout / "pending.txt").write_text("uncommitted")
        target = self.home / "shared"
        target.mkdir()
        for name in dsh_project.BASE + dsh_project.LOCAL:
            (target / name).write_text("PROOF-" + name)
        request = dict(cwd=str(checkout), origin=str(checkout), agent="standard", request="old",
                       sandbox="read-only", permission="read-only", prompt="First message", effort="low")
        raw = self.run_cli(dict(request, cwd=str(project), origin=str(project), request="standalone"))[0]["sessionId"]
        another = self.run_cli(dict(request, cwd=str(project), origin=str(project), request="another"))[0]["sessionId"]
        untouched = self.run_cli(dict(request, cwd=str(project), origin=str(project), request="unselected"))[0]["sessionId"]
        sid = self.run_cli(request)[0]["sessionId"]
        separate = self.run_cli(dict(request, request="split", origin=str(project), shared=True, worktree=True))[0]["sessionId"]
        self.add_history("legacy", "room", sid, checkout, project, "project")
        self.add_history("split", "room", separate, checkout, project, "project")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace=json_set(trace,'$.dsh_origin',?) WHERE id='split'", (str(project),))
            db.execute("""UPDATE dsh_tasks SET config=json_set(config,'$.imported',1) WHERE id='legacy'""")
        profile = dsh_groups.home() / "profiles/desktop"
        profile.mkdir(parents=True)
        dsh_groups.configure_desktop(Path(native.dispatch_worker.__file__).parent)
        env = routing.codex_environment()
        manual = self.home / "manual.mjs"
        manual.write_text("""
import {readFile,unlink} from 'node:fs/promises';
import {join} from 'node:path';
export function apply(ctx) {
  const file=join(process.env.DSH_HOME,'manual');
  const interval=setInterval(async()=>{
    const sessionId=await readFile(file,'utf8').catch(()=>null);
    if (!sessionId) return;
    await unlink(file);
    await ctx.sessionController.prompt({sessionId,requestId:'desktop-test',mode:'queue',
      content:[{type:'text',text:'Manual follow up'}]},new AbortController().signal);
  },200);
  ctx.effect(()=>()=>clearInterval(interval));
}
""", encoding="utf8")
        override = self.home / "manual.yml"
        override.write_text("- id: session-title-llm\n  disabled: true\n- insert:\n"
                            "    - id: test-human\n      name: ./manual.mjs\n      inject: [sessionController]\n")
        cmd = native.dispatch_worker.dsh_command(project, env) + [
            "web", "--patch", str(profile / "cordis.patch.yml"), "--patch", str(override), "--no-open", "--port", "0"]
        proc = subprocess.Popen(cmd, cwd=project, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=dsh_native.FLAGS)
        try:
            for _ in range(200):
                if dsh_native.descriptor() or proc.poll() is not None:
                    break
                time.sleep(.1)
            self.assertTrue(dsh_native.descriptor()["nativeMove"])
            draft = dict(choice="new", folder=str(target), title="Shared", history="memory", imported=True, native=False)
            plan = self.configure(draft)
            self.assertEqual(len(plan["items"]), 2, plan)
            result = self.configure(draft, plan["token"])
            self.assertEqual(result["success"], 2, result)
            self.assertEqual(dsh_native.query("inspect", session=sid)["cwd"], str(checkout))
            w = next(w for w in dsh_options.groups() if w["path"] == str(target))
            draft.update(choice="existing", target=w["id"], history="move", manual=True)
            plan = self.configure(draft)
            result = self.configure(draft, plan["token"])
            self.assertEqual(result["success"], 2, result)
            self.assertEqual(len(list(Path(result["backup"]).glob("*/original.json"))), 2)
            store = json.loads((dsh_groups.home() / "storages/workspace.json").read_bytes())
            members = store["tables"]["workspaces"]
            for session in (sid, separate):
                self.assertEqual([wid for wid, data in members.items() if session in data["sessionIds"]], [w["id"]])
                info = dsh_native.query("inspect", session=session)
                self.assertEqual(info["cwd"], str(target))
                self.assertEqual(info["workdir"], str(checkout))
                record = dsh_groups.home() / "antigravity-monitor/origins" / (session + ".json")
                self.assertEqual(json.loads(record.read_bytes())["imported"], session == sid)
            with routing.connection() as db:
                for row in db.execute("SELECT trace FROM jobs"):
                    self.assertEqual(json.loads(row[0])["dsh_origin"], str(target))
            # Round-trip between a real project and an existing external
            # workspace. No duplicate memberships or lost checkout event.
            back = dict(choice="project", title=project.name, history="move", manual=True, imported=True, native=False)
            for selection, expected in [(back, project), (draft, target)]:
                plan = self.configure(selection)
                result = self.configure(selection, plan["token"])
                self.assertEqual(result["success"], 2, result)
                for session in (sid, separate):
                    info = dsh_native.query("inspect", session=session)
                    self.assertEqual(info["cwd"], str(expected))
                    self.assertEqual(info["workdir"], str(checkout))
            # Bulk move includes native sessions by default. Only exclusions stay.
            pure = draft.copy()
            del pure["native"]
            plan = self.configure(pure)
            self.assertEqual({x["session"] for x in plan["items"] if x["standalone"]}, {raw, another, untouched}, plan)
            result = dsh_project.configure("room", str(project), pure, {}, action="apply", token=plan["token"],
                                           exclude=[sid, separate, untouched])
            self.assertEqual(result["success"], 2, result)
            self.assertEqual(dsh_native.query("inspect", session=another)["cwd"], str(target))
            self.assertEqual(dsh_native.query("inspect", session=untouched)["cwd"], str(project))
            info = dsh_native.query("inspect", session=raw)
            self.assertEqual((info["cwd"], info["workdir"]), (str(target), str(project)))
            origin = json.loads((dsh_groups.home() / "antigravity-monitor/origins" / (raw + ".json")).read_bytes())
            self.assertTrue(origin["imported"] and origin["unmanaged"])
            self.assertNotIn("conversation", origin)
            with routing.connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 2)
            # Desktop-side resume has no Monitor request to seed a missing binding.
            bindings = dsh_groups.home() / "antigravity-monitor/bindings"
            (bindings / (sid + ".json")).unlink()
            before = len(peer.inputs)
            (dsh_groups.home() / "manual").write_text(sid)
            for _ in range(150):
                if len(peer.inputs) > before:
                    break
                time.sleep(.1)
            self.assertGreater(len(peer.inputs), before)
            repaired = json.loads((bindings / (sid + ".json")).read_bytes())
            self.assertEqual((repaired["shared"], repaired["dir"]), (str(target), str(checkout)))
            self.assertIn("PROOF-CLAUDE.md", peer.inputs[-1])
            self.assertIn("PROOF-AGENTS.local.md", peer.inputs[-1])
            self.assertIn("PROOF-CLAUDE.local.md", peer.inputs[-1])
            draft.update(history="memory")
            plan = self.configure(draft)
            result = self.configure(draft, plan["token"])
            self.assertEqual(result["success"], 1, result)
            self.assertEqual(result["results"], [dict(session=sid, reason="busy")])
        finally:
            proc.terminate()
            proc.wait(timeout=15)
        (target / "AGENTS.md").write_text("UPDATED-INSTRUCTIONS")
        # A stale Monitor binding and an obsolete request hint must not win
        # over the current native header and actual working directory.
        record = bindings / (separate + ".json")
        stale = json.loads(record.read_bytes())
        stale.update(nativeOrigin=str(project), shared=str(project))
        record.write_text(json.dumps(stale))
        rows = self.run_cli(dict(request, session=separate, request="resume", origin=str(project), worktree=True))
        repaired = json.loads(record.read_bytes())
        self.assertEqual((repaired["nativeOrigin"], repaired["shared"]), (str(target), str(target)))
        self.assertEqual(rows[0]["origin"], str(target))
        self.assertEqual(rows[0]["sessionId"], separate)
        self.assertEqual(rows[0]["cwd"], str(checkout))
        self.assertIn("UPDATED-INSTRUCTIONS", peer.inputs[-1])
        self.assertIn("PROOF-AGENTS.local.md", peer.inputs[-1])
        self.assertIn("PROOF-CLAUDE.local.md", peer.inputs[-1])
        self.assertEqual((checkout / "pending.txt").read_text(), "uncommitted")
        self.assertEqual(repo("status", "--porcelain").stdout, b"")
