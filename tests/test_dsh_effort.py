"""Check the actual DSH wire request and archived effort without an API account."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import dispatch_worker
import dsh_groups
import routing
import run_models


class MessagesHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        reply = dict(id="test", type="message", role="assistant", model=request["model"], content=[],
                     stop_reason=None, stop_sequence=None, usage=dict(input_tokens=5, output_tokens=0))
        if self.path.endswith("/count_tokens"):
            body = b'{"input_tokens":5}'
            mime = "application/json"
        elif request.get("stream"):
            self.server.efforts.append((request["model"], request.get("output_config", {}).get("effort")))
            events = [
                ("message_start", dict(message=reply)),
                ("content_block_start", dict(index=0, content_block=dict(type="text", text=""))),
                ("content_block_delta", dict(index=0, delta=dict(type="text_delta", text="OK"))),
                ("content_block_stop", dict(index=0)),
                ("message_delta", dict(delta=dict(stop_reason="end_turn", stop_sequence=None), usage=dict(output_tokens=1))),
                ("message_stop", {}),
            ]
            body = "".join(f"event: {name}\ndata: {json.dumps(dict(type=name, **data))}\n\n"
                           for name, data in events).encode()
            mime = "text/event-stream"
        else:
            reply.update(content=[dict(type="text", text="OK")], stop_reason="end_turn")
            body = json.dumps(reply).encode()
            mime = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(shutil.which("node"), "requires Node")
class DesktopRegistration(unittest.TestCase):
    def test_cached_blank_only_refreshes_from_matching_persisted_turn(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, DSH_HOME=tmp):
            project = Path(tmp).resolve() / "project"
            project.mkdir()
            for kind in ("ready", "blank", "repair", "different", "subagent", "filtered"):
                dsh_groups.enqueue("session-" + kind, project, "Title")
            script = r"""
import assert from 'node:assert/strict';
import {readdir} from 'node:fs/promises';
import {join} from 'node:path';
import {apply} from './scripts/dsh-workspaces.mjs';
const home=process.env.DSH_HOME;
const folder=join(home,'antigravity-monitor','pending');
const items=(await readdir(folder)).map(file=>({sessionId:file.slice(0,-5),cwd:join(home,'project'),blank:true}));
let releases=0,cleanup;
const query={ async observeSession(id) {
  return {source:'prepared',header:{id:id==='session-different'?'other':id,
    origin:id==='session-subagent'?'subagent':'root'},inheritedEventCount:0,
    persistedEventCount:id==='session-repair'?0:1,events:[{type:id==='session-blank'?'session/start':'turn/start'}],
    [Symbol.dispose](){releases++}};
}};
const workspace={id:'workspace',sessionIds:[],async attachSession(id){
  if(id!=='session-filtered')this.sessionIds.push(id);
}};
const rows=[];
await apply({get:name=>name==='sessionQuery'?query:undefined,
  sessionController:{list:async()=>({items})},workspaceRegistry:{resolveByPath:async()=>workspace},
  effect(fn){cleanup=fn()},emit(name,row){rows.push(row)}});
cleanup();
assert.equal(releases,items.length);
assert.deepEqual(workspace.sessionIds,['session-ready']);
assert.deepEqual(rows.map(row=>[row.sessionId,row.blank]),[['session-ready',false]]);
assert.deepEqual((await readdir(folder)).sort(),
  items.filter(item=>item.sessionId!=='session-ready').map(item=>item.sessionId+'.json').sort());
"""
            subprocess.run([shutil.which("node"), "--input-type=module", "-"], input=script,
                capture_output=True, encoding="utf8", cwd=Path(__file__).resolve().parents[1] / "plugin",
                check=True, timeout=12)


class LongSessionTests(unittest.TestCase):
    def test_long_native_log_is_read_and_export_stays_in_turn(self):
        import session_export
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, DSH_HOME=tmp):
            root = run_models.dsh_sessions()
            sid = 'session-' + 'a' * 50
            folder = root / ('project-' + 'x' * 180) / sid
            try:
                folder.mkdir(parents=True)
                log = folder / "session.v4.jsonl"
                self.assertGreater(len(str(log)), 260)
                events = [
                    dict(type='turn/start', time=10),
                    dict(type='request/header', data={'header': {'config': {'model':'deepseek-flash','reasoningEffort':'low'}}}),
                    dict(type='turn/end', time=11),
                    dict(type='turn/start', time=15),
                    dict(type='turn/end', time=16),
                ]
                log.write_text('\n'.join(map(json.dumps,events)), encoding='utf8')
                job = dict(executor='dsh', started=9, until=13, updated=12, status='completed')
                self.assertEqual(run_models.dsh(job, {'session_id':sid})[:2], ('deepseek-flash','low'))
                self.assertEqual(list(session_export._native(job, sid)), events[:3])
                self.assertFalse(run_models.dsh_paths('session-../../other'))
            finally:
                if root.exists():
                    shutil.rmtree(root)


@unittest.skipUnless(routing.executable("dsh"), "requires DeepSeek Harness")
class DshEffortTests(unittest.TestCase):
    def test_task_tier_reaches_provider_and_resumed_session(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), MessagesHandler) as peer:
            project = Path(tmp) / "示例项目 🌱"
            project.mkdir()
            peer.efforts = []
            threading.Thread(target=peer.serve_forever, daemon=True).start()
            settings = dict(DSH_HOME=str(Path(tmp) / "dsh"), CODEX_HOME=str(Path(tmp) / "codex"),
                            DEEPSEEK_BASE_URL=f"http://127.0.0.1:{peer.server_port}", DEEPSEEK_API_KEY=secrets.token_hex(16),
                            ANTIGRAVITY_MONITOR_DSH_STORED_AUTH="0", NO_PROXY="127.0.0.1,localhost")
            try:
                with patch.dict(os.environ, settings), patch.object(dispatch_worker, "save"):
                    session = ""
                    for tier, expected in [("low", "low"), ("xhigh", "max"), ("max", "max"), ("ultra", "max"),
                                           ("persistent", "max"), ("medium", "high"), ("high", "high")]:
                        with self.subTest(tier=tier), tempfile.TemporaryFile() as diagnostics:
                            trace = {"events": []}
                            job = dict(conversation="test-chat", cwd=str(project), mode="read-only", resume=session, prompt="Reply OK.", effort=tier,
                                       started=routing.now_ms(), status="running")
                            peer.efforts.clear()
                            status = dispatch_worker.run_dsh(job, trace, diagnostics)
                            diagnostics.seek(0)
                            self.assertEqual(status, "completed", diagnostics.read().decode("utf8", "replace"))
                            self.assertIn(("deepseek-flash", expected), peer.efforts)
                            if run_models.zstd is not None:
                                self.assertEqual(run_models.dsh(job, trace)[1], expected)
                            if session:
                                self.assertEqual(trace["session_id"], session)
                            session = trace["session_id"]
                    for selected, level in [("deepseek-v4-pro", "max"), ("deepseek-flash", "off")]:
                        with self.subTest(model=selected, level=level), tempfile.TemporaryFile() as diagnostics:
                            trace = {"events": []}
                            peer.efforts.clear()
                            override = dict(job, resume=session, dsh_model=selected, dsh_effort=level)
                            self.assertEqual(dispatch_worker.run_dsh(override, trace, diagnostics), "completed")
                            self.assertEqual(trace["session_id"], session)
                            self.assertIn((selected, None if level == "off" else level), peer.efforts)
                    # The sidebar needs both the Workspace membership and a nonblank SessionSummary.
                    profile = dsh_groups.home() / "profiles/desktop"
                    profile.mkdir(parents=True)
                    overlay = profile / "cordis.patch.yml"
                    observer = profile / "observer.mjs"
                    observer.write_text("""import { appendFileSync, existsSync, writeFileSync } from 'node:fs';
export function apply(ctx) {
  ctx.on('api-session/added', row => appendFileSync('rows.jsonl', JSON.stringify(row) + '\\n'));
  writeFileSync('ready', '');
  setInterval(() => { if (existsSync('stop')) process.exit(0); }, 100).unref();
}
""", encoding="utf8")
                    overlay.write_text("- insert:\n    - id: observer\n      name: ./observer.mjs\n", encoding="utf8")
                    dsh_groups.configure_desktop(routing.ROOT)
                    env = dict(os.environ)
                    args = dispatch_worker.dsh_command(project, env) + ["web", "--patch", str(overlay), "--no-open", "--port", "0"]
                    with subprocess.Popen(args, cwd=project, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as host:
                        try:
                            deadline = time.monotonic() + 25
                            while not (project / "ready").exists() and host.poll() is None and time.monotonic() < deadline:
                                time.sleep(0.1)
                            self.assertTrue((project / "ready").exists(), "DSH test host failed to start")
                            new_trace = {"events": []}
                            cwd = str(project)
                            if os.name == "nt":
                                cwd = "\\\\?\\" + cwd
                            with tempfile.TemporaryFile() as diagnostics:
                                status = dispatch_worker.run_dsh(dict(job, resume="", cwd=cwd), new_trace, diagnostics)
                                diagnostics.seek(0)
                                self.assertEqual(status, "completed", diagnostics.read().decode("utf8", "replace"))
                            second = new_trace["session_id"]
                            self.assertNotEqual(second, session)
                            pending = dsh_groups.home() / "antigravity-monitor/pending"
                            state_file = dsh_groups.home() / "storages/workspace.json"
                            deadline = time.monotonic() + 20
                            wid = None
                            while time.monotonic() < deadline and host.poll() is None:
                                if state_file.is_file() and not (pending / (second + ".json")).exists():
                                    groups = json.loads(state_file.read_text("utf8"))["tables"]["workspaces"]
                                    wid = next((key for key, group in groups.items() if second in group["sessionIds"]), None)
                                    if wid is not None:
                                        break
                                time.sleep(.2)
                            if wid is None:
                                (project / "stop").touch()
                                _, reason = host.communicate(timeout=5)
                                self.fail("Missing desktop membership. Pending: "
                                    + str([item.name for item in pending.glob("*.json")])
                                    + " / " + reason.decode("utf8", "replace")[-1200:])
                            self.assertEqual(groups[wid]["title"], project.name)
                            dsh_groups.request_title(wid, project.name, "派单校验 🌲")
                            deadline = time.monotonic() + 12
                            while list(pending.glob("name-*.json")) and time.monotonic() < deadline:
                                time.sleep(0.2)
                        finally:
                            (project / "stop").touch()
                            try:
                                _, stderr = host.communicate(timeout=5)
                            except subprocess.TimeoutExpired:
                                host.terminate()
                                _, stderr = host.communicate(timeout=5)
                    self.assertEqual(host.returncode, 0, stderr.decode("utf8", "replace"))
                    rows = [json.loads(line) for line in (project / "rows.jsonl").read_text("utf8").splitlines()]
                    # macOS can report /private/var for a project opened through /var.
                    current = [(row["blank"], row["cwd"]) for row in rows if row["sessionId"] == second]
                    self.assertTrue(any(not blank and cwd and project.samefile(cwd) for blank, cwd in current),
                                    (current, str(project), stderr.decode("utf8", "replace")))
                    registry = json.loads((dsh_groups.home() / "storages/workspace.json").read_text("utf8"))
                    groups = [group for group in registry["tables"]["workspaces"].values() if session in group["sessionIds"]]
                    self.assertEqual([g["title"] for g in groups], ["派单校验 🌲"])
                    group = groups[0]
                    if "defaultEnvironmentId" in group:
                        env = registry["tables"]["environments"][group["defaultEnvironmentId"]]
                        primary = env["resources"][0]
                        self.assertEqual(primary["kind"], "dir")
                        directory = primary["path"]
                    else:
                        directory = group["path"]
                    self.assertTrue(project.samefile(directory))
                    import dsh_options
                    listed = next(g for g in dsh_options.groups() if g["id"] == wid)
                    self.assertEqual(listed["title"], group["title"])
                    self.assertTrue(project.samefile(listed["path"]))
                    self.assertIn(second, groups[0]["sessionIds"], stderr.decode("utf8", "replace"))
                    self.assertEqual(list(pending.glob("*.json")), [])
            finally:
                peer.shutdown()
