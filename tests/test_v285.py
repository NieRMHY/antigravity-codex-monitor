"""DSH 0.3 native transports. Network use is limited to a loopback Messages fixture."""

import io
import json
import os
from pathlib import Path
import subprocess
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import dispatch_worker
import dsh_groups
import dsh_context
import dsh_native
import dsh_history
import dsh_project
import dsh_options
import routing
import test_v284 as helpers
from test_dsh_effort import MessagesHandler, ThreadingHTTPServer


class WriteHandler(helpers.SlowHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        request = json.loads(raw)
        if request.get("stream") and "fixture-write" not in str(request["messages"]):
            self.server.tools = [t["name"] for t in request.get("tools", [])]
            self.server.shared = "project-memory-proof" in str(request["messages"])
            args = dict(file_path="native-proof.txt", content="checkout only")
            # DSH Desktop can default to PTC, which exposes write through
            # run_code. Exercise the same operation and permission checks.
            if "write" not in self.server.tools and "run_code" in self.server.tools:
                args = dict(code="inspect(await tools.write(" + json.dumps(args) + "))",
                            description="Test native write in the isolated checkout")
                return self.tool(request, "fixture-write", "run_code", args)
            return self.tool(request, "fixture-write", "write", args)
        original = self.rfile
        try:
            self.rfile = io.BytesIO(raw)
            MessagesHandler.do_POST(self)
        finally:
            self.rfile = original


class DshHistory(unittest.TestCase):
    setUp = helpers.LocalProfile.setUp
    insert = helpers.LocalProfile.insert
    add_history = helpers.LocalProfile.add_history

    def test_project_binding_memory_and_history(self):
        destination = self.home / "workspace"
        destination.mkdir()
        desktop = dsh_groups.home()
        (desktop / "storages").mkdir(parents=True)
        records = dict(tables=dict(workspaces=dict(w=dict(path=str(destination), title="Workspace"))))
        (desktop / "storages/workspace.json").write_text(json.dumps(records))
        (self.cwd / "AGENTS.md").write_bytes(b"project")
        (destination / "AGENTS.md").write_bytes(b"local")
        args = ("room", str(self.cwd), "w")
        for name in ("CLAUDE.md", "AGENTS.local.md", "CLAUDE.local.md"):
            (self.cwd / name).write_text(name)
        preview = dsh_options.copy_memory(*args, "")
        self.assertEqual([f["name"] for f in preview["files"]], list(dsh_project.BASE + dsh_project.LOCAL))
        self.assertEqual(len(dsh_options.copy_memory(*args, "", local_files=False)["files"]), 2)
        self.assertEqual(len(dsh_options.copy_memory(*args, "", bundle=False)["files"]), 1)
        self.assertEqual(len(list(destination.iterdir())), 1)
        confirm = preview["confirm"]
        self.assertEqual((destination / "AGENTS.md").read_bytes(), b"local")
        (self.cwd / "CLAUDE.local.md").write_text("changed")
        again = dsh_options.copy_memory(*args, confirm)
        self.assertNotEqual(again["confirm"], confirm)
        self.assertEqual((destination / "AGENTS.md").read_bytes(), b"local")
        dsh_options.copy_memory(*args, again["confirm"])
        self.assertEqual((destination / "CLAUDE.local.md").read_text(), "changed")
        self.assertEqual(len(list(destination.iterdir())), 4)
        self.assertEqual((destination / "AGENTS.md").read_bytes(), b"project")
        dsh_options.manage_workspace("switch", *args, "", "", "", False)
        self.assertEqual(dsh_options.workspace_info("another", str(self.cwd))["project_choice"]["target"], "w")
        self.add_history("automatic", "room", "session-auto", self.cwd, placement="project")
        self.add_history("chosen", "room", "session-chosen", self.cwd, placement="existing")
        folder = desktop / "antigravity-monitor/origins"
        folder.mkdir(parents=True)
        for sid, did in [("auto","automatic"), ("chosen","chosen")]:
            (folder / ("session-" + sid + ".json")).write_text(json.dumps(dict(conversation="room", target="w", dispatch=did)))
        self.assertEqual([r["session"] for r in dsh_history.plan("room", include_manual=False)], ["session-auto"])
        self.assertEqual(len(dsh_history.plan("room")), 2)
        draft = dict(choice="existing", target="w", title="Workspace", history="move", manual=True, native=False)
        preview = dsh_project.configure("room", str(self.cwd), draft, {})
        self.assertEqual(len(preview["items"]), 2)
        with self.assertRaisesRegex(ValueError, "changed"):
            dsh_project.configure("room", str(self.cwd), dict(draft, manual=False), {},
                                  action="apply", token=preview["token"])
        dsh_options.manage_workspace("unlink", *args, "", "", "", False)
        self.assertFalse(dsh_options.workspace_info("room", str(self.cwd))["project_choice"])

    def test_ledger_backup_while_update_guard_is_held(self):
        import install

        ledger = routing.database()
        self.insert("history")
        with install.updates.idle_dispatches(ledger.parent):
            install.backup_ledger(ledger.parent, "2.8.5")
        (backup,) = (ledger.parent / "antigravity-monitor-backups").glob("*.sqlite")
        db = sqlite3.connect(backup)
        try:
            self.assertEqual(db.execute("SELECT id FROM jobs").fetchone()[0], "history")
        finally:
            db.close()

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_remote_view_needs_both_grants_and_hides_owner_metadata(self):
        root = dsh_groups.home() / "antigravity-monitor/origins"
        root.mkdir(parents=True)
        for sid in ("session-ok", "session-other"):
            (root / (sid + ".json")).write_text(
                json.dumps(dict(target="project", conversation="private", chat="local", dispatch="first"))
            )
        js = """
import {apply} from './plugin/scripts/monitor-view/host.mjs';
import assert from 'node:assert/strict';
let resource, stop;
const grants=[];
const web={get:k=>k==='workspaceRegistry'?{list:()=>[{id:'project',sessionIds:['session-ok','session-other']}]}:
  {snapshotFor:()=>({grants})},effect:fn=>fn(),webServer:{register:spec=>{resource=spec.resource}}};
await apply({inject:(_,fn)=>fn(web),effect:fn=>{stop=fn()}});
stop();
assert.equal((await resource(null,{})).status,403);
async function remote(){return (await resource(null,{principal:{kind:'guest'}})).json()}
grants.push({resource:{kind:'session',id:'session-ok'},actions:['session.events']});
assert.deepEqual((await remote()).sources,{});
grants.push({resource:{kind:'workspace',id:'project'},actions:['workspace.list']});
assert.deepEqual(await remote(),{sources:{'session-ok':{}}});
grants.length=0;
assert.deepEqual((await remote()).sources,{});
"""
        subprocess.run(
            [shutil.which("node"), "--input-type=module", "-"],
            input=js,
            text=True,
            check=True,
            cwd=Path(__file__).resolve().parents[1],
            timeout=10,
        )

    def test_provider_context_is_session_local(self):
        trace = dict(session_id="session-magpie")
        sample = dict(
            type="context",
            sessionId="session-magpie",
            projectedTokens=159,
            pressureTokens=150,
            contextWindow=1048576,
        )
        self.assertTrue(dsh_native.project(trace, sample, 1))
        self.assertEqual(trace["dsh_context"]["used"], 159)
        self.assertTrue(dsh_native.project(trace, dict(sample, contextWindow=32000), 2))
        self.assertEqual(trace["dsh_context"]["window"], 32000)
        self.assertFalse(dsh_native.project(trace, dict(sample, sessionId="session-other"), 3))
        dsh_native.project(trace, dict(type="context", pressureTokens=120), 4)
        self.assertNotIn("window", trace["dsh_context"])
        self.assertEqual(trace["dsh_context"]["used"], 120)

    def test_batch_preview_staleness_and_owner(self):
        self.add_history("a", "room", "session-a", self.cwd)
        self.add_history("b", "other", "session-b", self.cwd, placement="named")
        draft = dict(choice="project", title=self.cwd.name, history="move", native=False, manual=True)
        preview = dsh_project.configure("room", str(self.cwd), draft, {})
        self.assertEqual(len(preview["items"]), 2)
        for owner in ("other", "room"):
            if owner == "room":
                self.add_history("c", "other", "session-c", self.cwd)
            with self.assertRaisesRegex(ValueError, "changed"):
                dsh_project.configure(owner, str(self.cwd), draft, {}, action="apply", token=preview["token"])

    def test_external_messages_never_update_monitor_result(self):
        f = dsh_groups.home() / "antigravity-monitor/live/session-x.json"
        f.parent.mkdir(parents=True)
        f.write_text(
            json.dumps(
                dict(
                    conversation="owner",
                    turns=[
                        dict(request="monitor-x", seq=2, time=2, prompt="sent"),
                        dict(
                            request="desktop",
                            seq=3,
                            time=3,
                            prompt="manual",
                            reply="external",
                            status="completed",
                        ),
                    ],
                )
            )
        )
        turns = [("task", dict(conversation="owner", started=1, updated=4), dict(final_message="monitor"))]
        dsh_context.merge(turns, "session-x", {"task": dict(dsh_request="monitor-x")})
        self.assertEqual(turns[0][2]["final_message"], "monitor")
        self.assertEqual([t["prompt"] for t in turns[0][2]["dsh_external"]], ["manual"])
        self.assertFalse(dsh_context.live("other", "session-x"))

    def test_compaction_follows_desktop_turn_not_metadata(self):
        self.add_history("a", "room", "session-a", self.cwd)
        previous = dict(state="completed", updated_ms=1)
        with routing.connection(True) as db:
            db.execute(
                "UPDATE jobs SET trace=json_set(trace,'$.dsh_request','monitor-a'),context_action=? WHERE id='a'",
                (json.dumps(previous),),
            )
            row = db.execute("SELECT * FROM jobs WHERE id='a'").fetchone()
        entry = dict(seq=12, end=17, status="completed", time=row["started"] + 5, request="manual")
        snap = dict(seq=24, turns=[entry])
        trace = json.loads(row["trace"])
        turn = {}
        dsh_context.fields(turn, row, trace)
        with patch.object(dsh_context, "live", return_value=snap), patch.object(dsh_context, "run") as run:
            dsh_context.merge([("a", row, turn)], "session-a", {"a": trace})
            self.assertEqual(turn["compact_action"]["state"], "idle")
            self.assertEqual(turn["compact_action"]["turn_id"], "monitor-a-18")
            with self.assertRaises(ValueError):
                dsh_context.request("room", "a", "session-a", "monitor-a", "start")
            snap["seq"] += 1
            dsh_context.request("room", "a", "session-a", "monitor-a-18", "start")
            run.assert_called_once()
            with routing.connection(True) as db:
                dsh_context.reserve(db, "a", dict(previous, afterSeq=18))
            result = dsh_context.request("room", "a", "session-a", "monitor-a-18", "start")
            self.assertEqual(result["state"], "completed")
            run.assert_called_once()

    def test_limit_desktop_replay_without_modifying_native_history(self):
        import state_payload

        history = [dict(seq=i, prompt="消息" * 31000, reply="回复" * 30000) for i in range(3)]
        turn = dict(dsh_external=history, final_message="ok")
        state = dict(sessions=[dict(turns=[turn])])
        state_payload._fit_state(state, 750000)
        self.assertLessEqual(state_payload._payload_size(state), 750000)
        self.assertEqual(turn["dsh_external"][-1]["seq"], 2)
        self.assertGreater(turn["omitted_dsh_external"], 0)
        self.assertEqual(len(history), 3)
        self.assertEqual(turn["final_message"], "ok")

    def test_dsh_approval_must_use_panel_and_match_attempt(self):
        self.add_history("a", "room", "session-a", self.cwd, status="running")
        q = routing.record_question(
            "room",
            "a",
            "ask",
            attempt_id="try",
            kind="approval",
            source="dsh_question",
            source_event_key="dsh:ask",
            reply_route="dsh_bridge",
            native_session_id="session-a",
            payload=dict(
                questions=[dict(id="decision", question="Write?", options=[dict(label="允许本次操作")])]
            ),
        )
        args = ("room", "a", "ask", "reply", {"decision": ["允许本次操作"]})
        with self.assertRaises(ValueError):
            routing.submit_question_reply(*args, origin="panel")
        with self.assertRaises(ValueError):
            routing.submit_question_reply(
                *args, attempt_id="old", expected_question_revision=q["revision"], dsh_approval=True
            )
        with patch.object(routing, "reap_interrupted"):
            routing.submit_question_reply(
                *args, attempt_id="try", expected_question_revision=q["revision"], dsh_approval=True
            )

    def test_invalid_preset_and_queue(self):
        with self.assertRaises(ValueError):
            dsh_options.validate(None, None, None, "bad\nid")
        self.add_history("a", "room", "session-a", self.cwd, status="running")
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET trace=json_set(trace,'$.dsh_request','monitor-a') WHERE id='a'")
        args = ("room", "a", "session-a", "monitor-a")
        self.assertEqual(dsh_context.request(*args, "queue")["state"], "queued")
        self.assertEqual(dsh_context.request(*args, "cancel")["state"], "idle")
        with self.assertRaises(ValueError):
            dsh_context.request("other", *args[1:], "start")


@unittest.skipUnless(helpers.DSH, "requires DSH")
class DshNative(unittest.TestCase):
    setUp = helpers.LocalProfile.setUp

    def start(self, handler=MessagesHandler):
        peer = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(peer.server_close)
        self.addCleanup(peer.shutdown)
        peer.efforts = []
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        os.environ.update(
            DEEPSEEK_BASE_URL=f"http://127.0.0.1:{peer.server_port}",
            DEEPSEEK_API_KEY="local",
            NO_PROXY="127.0.0.1,localhost",
        )
        if not dsh_native.available():
            self.skipTest("SDK-Preset profile unavailable")
        return peer

    def run_cli(self, req, ok=True):
        env = routing.codex_environment()
        cmd = dsh_native.sdk_args(env, self.cwd)
        result = subprocess.run(
            cmd, input=json.dumps(req).encode(), cwd=self.cwd, env=env, capture_output=True, timeout=35
        )
        records = [json.loads(line) for line in result.stdout.splitlines() if line.startswith(b"{")]
        if ok:
            self.assertEqual(result.returncode, 0, (records, result.stderr[-800:]))
        else:
            self.assertNotEqual(result.returncode, 0)
        return records

    def test_external_session_admission_and_worker(self):
        import dispatch_status

        self.start()
        rows = self.run_cli(dict(cwd=str(self.cwd), agent="standard", request="external",
                                 sandbox="read-only", prompt="first", effort="low"))
        sid = rows[0]["sessionId"]
        routing.save_global_defaults(default_executor="dsh")
        receipt = routing.prepare("another", "import", "接续测试", "", mode="read-only", effort="high",
                                  resume=sid, dsh_permission="read-only")
        self.assertEqual(receipt["executor"], "dsh")
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            status = dispatch_status.summary("another", "import")
            if status["status"] != "running":
                break
            time.sleep(.2)
        self.assertEqual(status["status"], "completed", status)
        self.assertEqual(status["native_session_id"], sid)
        self.assertEqual(Path(status["workdir"]), self.cwd)
        page = dsh_native.query("read", session=sid)
        self.assertEqual([m["text"] for m in page["messages"] if m["role"] == "user"], ["first", "接续测试"])

    def test_native_write_and_no_subagents(self):
        peer = self.start(WriteHandler)
        (self.cwd / "AGENTS.md").write_text("project-memory-proof", encoding="utf-8")
        child = self.home / "checkout"
        child.mkdir()
        records = self.run_cli(
            dict(
                cwd=str(child),
                origin=str(self.cwd),
                worktree=True,
                shared=True,
                agent="standard",
                request="monitor-write",
                sandbox="workspace-write",
                permission="workspace-write",
                noSubagents=True,
                prompt="Write native-proof.txt",
                effort="medium",
            )
        )
        self.assertTrue(peer.shared)
        self.assertNotIn("subagent", peer.tools)
        self.assertTrue((child / "native-proof.txt").exists(), records)
        self.assertFalse((self.cwd / "native-proof.txt").exists())
        self.assertTrue(any(r.get("type") == "monitor_file_changes" for r in records), records)

    def test_sdk_worktree_compact_resume(self):
        peer = self.start()
        git = lambda *args: subprocess.run(["git", *args], cwd=self.cwd, check=True, capture_output=True)
        git("init", "-q")
        git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "initial",
            "-q",
        )
        checkout = self.home / "checkout"
        git("worktree", "add", "--detach", str(checkout), "HEAD")
        req = dict(
            cwd=str(checkout),
            origin=str(self.cwd),
            worktree=True,
            agent="ptc",
            request="monitor-one",
            sandbox="workspace-write",
            permission="workspace-write",
            prompt="Reply OK.",
            effort="medium",
        )
        for index in range(2):
            req["request"] = "monitor-" + str(index)
            rows = self.run_cli(req)
            first = rows[0]
            self.assertEqual(first["agent"], "ptc")
            self.assertEqual(first["permission"], "workspace-write")
            self.assertTrue(self.cwd.samefile(first["origin"]))
            self.assertTrue(checkout.samefile(first["cwd"]))
            self.assertEqual(rows[-1]["text"], "OK")
            self.assertTrue(any(r.get("projectedTokens") and r.get("contextWindow") for r in rows))
            if index == 0:
                req["session"] = first["sessionId"]
            self.assertEqual(req["session"], first["sessionId"])
        compact = dict(req, action="compact", afterSeq=rows[-1]["seq"])
        self.assertTrue(self.run_cli(compact)[-1]["changed"])
        self.assertEqual(self.run_cli(dict(req, request="monitor-after"))[-1]["text"], "OK")
        self.run_cli(compact, ok=False)
        checkout.rename(self.home / "removed")
        checkout.mkdir()
        before = len(peer.efforts)
        self.run_cli(dict(req, request="monitor-lost"), ok=False)
        self.assertEqual(before, len(peer.efforts))
        self.assertEqual(git("status", "--porcelain").stdout, b"")

    def test_web_then_sdk(self):
        peer = self.start()
        plugin = Path(dispatch_worker.__file__).parent
        profile = dsh_groups.home() / "profiles/desktop"
        profile.mkdir(parents=True)
        dsh_groups.configure_desktop(plugin)
        env = routing.codex_environment()
        cmd = dispatch_worker.dsh_command(self.cwd, env) + [
            "web",
            "--patch",
            str(profile / "cordis.patch.yml"),
            "--no-open",
            "--port",
            "0",
        ]
        # Keep title generation local and deterministic: it normally schedules a separate model request.
        overrides = self.home / "test.yml"
        manual = self.home / "manual.mjs"
        manual.write_text(
            """
import {readFile,unlink} from 'node:fs/promises';
import {join} from 'node:path';
export function apply(ctx) {
  const file=join(process.env.DSH_HOME,'simulate');
  const timer=setInterval(async()=>{
    try{
      const sessionId=await readFile(file,'utf8');
      await unlink(file);
      await ctx.sessionController.prompt({sessionId,requestId:'manual-client',mode:'queue',
        content:[{type:'text',text:'Reply to this manual message.'}]},new AbortController().signal);
    }catch(e){if(e.code!=='ENOENT')throw e}
  },100);
  ctx.effect(()=>()=>clearInterval(timer));
}
""",
            encoding="utf8",
        )
        overrides.write_text(
            "- id: session-title-llm\n  disabled: true\n- insert:\n    - id: local-human\n      name: ./manual.mjs\n      inject: [sessionController]\n",
            encoding="utf8",
        )
        cmd[-3:-3] = ["--patch", str(overrides)]
        proc = subprocess.Popen(
            cmd, cwd=self.cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            for _ in range(200):
                if dsh_native.descriptor() or proc.poll() is not None:
                    break
                time.sleep(0.1)
            self.assertTrue(dsh_native.descriptor())
            self.assertIn("standard", dsh_native.catalog()["agents"])
            self.assertTrue(any(m["model"] == "deepseek-flash" for m in dsh_native.models()))
            sid = ""
            for i in range(2):
                trace = {"events": []}
                job = dict(
                    id="task",
                    attempt_id="test",
                    conversation="room",
                    cwd=str(self.cwd),
                    mode="read-only",
                    resume=sid,
                    prompt="你好，请继续检查这个项目 🔍",
                    effort="medium",
                    started=routing.now_ms(),
                    status="running",
                    dsh_options=dict(agent="standard", permission="workspace-write" if not i else ""),
                )
                with (
                    tempfile.TemporaryFile() as diag,
                    patch.object(dispatch_worker, "save"),
                    patch.object(routing, "attempt_cancelled", return_value=False),
                    patch.object(routing, "close_open_questions_for_attempt"),
                    patch.object(dispatch_worker.SteerBridge, "poll", return_value=False),
                ):
                    self.assertEqual(dispatch_worker.run_dsh(job, trace, diag), "completed", trace)
                sid = sid or trace["session_id"]
                self.assertEqual(trace["session_id"], sid)
                self.assertEqual(trace["transport_kind"], "dsh_desktop")
                self.assertEqual(trace["dsh_delivery"], "finished")
                self.assertEqual(trace["dsh_permission"], "read-only")
                if not i:
                    path = dsh_groups.home() / "antigravity-monitor/origins" / (sid + ".json")
                    for _ in range(110):
                        if path.exists():
                            break
                        time.sleep(0.1)
                    self.assertTrue(path.exists())
                    (dsh_groups.home() / "simulate").write_text(sid)
                    for _ in range(100):
                        turns = dsh_context.live("room", sid).get("turns", [])
                        if (
                            turns
                            and turns[-1]["request"] == "manual-client"
                            and turns[-1]["status"] == "completed"
                        ):
                            break
                        time.sleep(0.1)
                    self.assertEqual([t["request"] for t in turns], [trace["dsh_request"], "manual-client"])
                    self.assertEqual(turns[-1]["reply"], "OK")
                    self.assertEqual(turns[0]["prompt"], job["prompt"])
                    self.assertEqual(dsh_native.query("inspect", session=sid)["workdir"], str(self.cwd))
                    self.assertIn(sid, [r["session_id"] for r in dsh_native.query("sessions")["sessions"]])
                    history = dsh_native.query("read", session=sid)
                    self.assertEqual(history["messages"][0]["text"], job["prompt"])
                    self.assertEqual(history["messages"][-1]["text"], "OK")
                    other = self.home / "external"
                    other.mkdir()
                    workspace = dsh_native.query("workspace", operation="create", path=str(other), title="独立项目")
                    updated = dsh_native.query("workspace", operation="rename", target=workspace["id"],
                                               previous="独立项目", title="新名称")
                    self.assertEqual(updated["title"], "新名称")
        finally:
            proc.terminate()
            proc.wait(timeout=8)
        self.assertEqual(len(peer.efforts), 3)
        self.assertEqual(dsh_native.query("read", session=sid, limit=1)["next_offset"], 1)
        rows = self.run_cli(
            dict(
                cwd=str(self.cwd),
                session=sid,
                request="monitor-next",
                sandbox="read-only",
                prompt="Reply OK.",
                effort="medium",
            )
        )
        self.assertEqual(rows[0]["sessionId"], sid)
        self.assertEqual(rows[0]["agent"], "standard")
        self.assertEqual(rows[-1]["text"], "OK")
