"""Two real DSH subagents. Loopback model and simulated local confirmation only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from test_issue42_dsh_controls import MockDshMessagesHandler, PLUGIN, routing
import dispatch_children as children
import dispatch_worker
import event_followup
import dsh_automation
import dsh_bridge
import dsh_groups
import dsh_control
import dsh_native
import dsh_receipts


class Loopback(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request,client_address)


def run(host, *, cancel=False, control=False, disconnect=False, nested=False, slow=False, gate=""):
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        cwd = home / "project"
        cwd.mkdir()
        peer = stack.enter_context(Loopback(("127.0.0.1",0), MockDshMessagesHandler))
        peer.requests = []
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        stack.callback(peer.shutdown)
        cli = shutil.which("dsh")
        assert cli
        stack.enter_context(patch.dict(os.environ, ANTIGRAVITY_MONITOR_DSH_PATH=cli, DSH_HOME=str(home/"dsh"),
            HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home/"codex"), ANTIGRAVITY_MONITOR_DSH_STORED_AUTH="0",
            DSH_TELEMETRY="0", DO_NOT_TRACK="1", DEEPSEEK_BASE_URL=f"http://127.0.0.1:{peer.server_port}",
            DEEPSEEK_API_KEY="fixture", NO_PROXY="127.0.0.1,localhost", HTTPS_PROXY="http://127.0.0.1:1",
            HTTP_PROXY="http://127.0.0.1:1"))
        if nested:
            # The native default permits one level. Raise it only in this test profile.
            depth = home / "nested.yml"
            depth.write_text("- id: subagent\n  config:\n    maxDepth: 2\n", encoding="utf8")
            launch = subprocess.Popen
            def with_depth(args,*rest,**kwargs):
                if isinstance(args,list) and "--patch" in args and ("web" in args or "sdk-preset" in args or "headless" in args):
                    pos = args.index("--patch")
                    args = [*args[:pos],"--patch",str(depth),*args[pos:]]
                return launch(args,*rest,**kwargs)
            stack.enter_context(patch.object(subprocess,"Popen",with_depth))
        if host == "desktop":
            profile = dsh_groups.home() / "profiles/desktop"
            profile.mkdir(parents=True)
            dsh_groups.configure_desktop(PLUGIN)
            env = routing.codex_environment()
            command = dispatch_worker.dsh_command(cwd,env)
            npm_entry = Path(cli).parent.parent/"@deepseek-ai/dsh/lib/bin.js"
            if os.name == "nt" and cli.lower().endswith(".cmd") and npm_entry.is_file():
                command = ["node",str(npm_entry)]
            log = stack.enter_context((home/"desktop.log").open("w+b"))
            proc = subprocess.Popen([*command, "web", "--patch", str(profile/"cordis.patch.yml"), "--no-open", "--port", "0"],
                                    cwd=cwd, env=env, stdout=log, stderr=log)
            stack.callback(lambda: (proc.kill(), proc.wait(timeout=10)))
            for _ in range(180):
                if dsh_native.descriptor() or proc.poll() is not None:
                    break
                time.sleep(.1)
            if not dsh_native.descriptor():
                log.seek(0)
                raise AssertionError("Desktop bridge did not activate: " + log.read().decode("utf8","replace")[-1400:])
        elif host == "resident":
            def shutdown():
                with dsh_automation.ledger(True) as db:
                    db.execute("INSERT OR REPLACE INTO metadata VALUES('rollback','1')")
                for _ in range(60):
                    if not dsh_automation.sdk_descriptor():
                        break
                    time.sleep(.1)
            stack.callback(shutdown)
            stack.enter_context(patch.object(event_followup, 'host_state', return_value=('active',home)))
        elif host == "sdk":
            stack.enter_context(patch.object(dsh_automation, "prepare", return_value=None))
        elif host == "headless":
            stack.enter_context(patch.object(dsh_native, "prepare", return_value=None))
        else:
            raise ValueError(host)
        # Only Desktop has this route. Use a distinct child model to prove the
        # requested selection reached the adapter, including through the SDK bridge.
        route = dict(provider="deepseek-official", model="deepseek-v4-pro")
        if host != "desktop":
            profile = dsh_groups.home() / "profiles/desktop"
            profile.mkdir(parents=True, exist_ok=True)
            (profile/"cordis.patch.yml").write_text(json.dumps([dict(id="subagent-model-selection-settings",
                config=dict(enabled=True, allowedModels=[route]))]), encoding="utf8")
        received_models = set()
        job = dict(id="dispatch", attempt_id="attempt", conversation="room", cwd=str(cwd), mode="read-only",
                   effort="medium",resume="",status="running",executor="dsh",started=routing.now_ms(),
                   prompt="Start the two fixture agents",dsh_options=dict(mode="normal",agent="standard",permission="read-only"))
        if cancel or control:
            job.update(mode="write")
            job["dsh_options"]["permission"]="workspace-write"
        proof = cwd/"child-proof.txt"
        with routing.connection(True) as db:
            db.execute("""INSERT INTO jobs(id,attempt_id,conversation,cwd,mode,effort,resume,status,executor,created,
                started,updated,prompt) VALUES(:id,:attempt_id,:conversation,:cwd,:mode,:effort,:resume,
                :status,:executor,:started,:started,:started,:prompt)""",job)
        ready = threading.Event()
        names = ["alpha","beta"]
        created, seen, sent, consumed = [], set(), set(), set()
        deadline = time.monotonic() + 35

        parent_done = threading.Event()
        late, resumed = [], []
        grandchild = threading.Event()
        nested_sent = threading.Event()
        inputs = []
        def respond(_, request):
            if not request.get("tools"):
                return "OK"
            body = json.dumps(request.get("messages"))
            if gate:
                return "other request completed"
            if slow:
                if not inputs:
                    for i,mode in enumerate(("steer","steer","followup","followup")):
                        marker = f"marker-{i}-{mode}"
                        ack = routing.submit_steer("room","dispatch",f"order-{i}",marker,delivery_mode=mode)
                        assert ack["delivery_state"]=="accepted",ack
                        inputs.append(marker)
                        time.sleep(.05)
                    time.sleep(33)
                    return dict(tool_use=dict(id="lookup",name="read",input=dict(file_path="fixture.txt")))
                return "slow response"
            if cancel and "Resume this fixture once" in body:
                resumed.append(True)
                return "resumed"
            if nested and "nested-fixture" in body and "private-task-alpha" not in body:
                grandchild.set()
                ready.wait(max(0,deadline-time.monotonic()))
                return "nested-answer"
            for name in names:
                if "private-task-" + name in body and "Start the two fixture agents" not in body:
                    received_models.add(request["model"])
                    seen.add(name)
                    if nested and name=="alpha" and not nested_sent.is_set():
                        nested_sent.set()
                        assert any(t["name"]=="subagent" for t in request["tools"]), "nested tools unavailable"
                        return dict(tool_use=dict(id="nested",name="subagent",input=dict(
                            name="nested",description="nested task",prompt="nested-fixture")))
                    for mode in ("steer","followup"):
                        if "private-input-"+name+"-"+mode in body:
                            consumed.add((name,mode))
                    ready.wait(max(0,deadline-time.monotonic()))
                    if (cancel or control) and name=="alpha" and "child-proof.txt" not in body:
                        assert any(tool.get("name")=="write" for tool in request["tools"])
                        return dict(tool_use=dict(id="write-proof",name="write",
                            input=dict(file_path=proof.name,content="native child wrote this")))
                    return "private-answer-" + name
            if cancel and parent_done.is_set():
                late.append("unexpected parent callback")
            if len(created) < 2:
                name = names[len(created)]
                created.append(name)
                return dict(tool_use=dict(id=name,name="subagent",input=dict(
                    name=name,description="Independent test",prompt="private-task-"+name,
                    **(route if host != "desktop" else {}))))
            if cancel or control:
                parent_done.set()
            else:
                ready.wait(max(0,deadline-time.monotonic()))
            return "parent-answer"

        peer.on_stream = respond
        original = dsh_bridge.SteerBridge.poll
        receipts = {}
        def poll(bridge, session, trace, **kwargs):
            result = original(bridge,session,trace,**kwargs)
            if slow or gate:
                return result
            snapshot = children.read("room","dispatch",panel=True)
            if control:
                if parent_done.is_set() and len(seen)==2:
                    ready.set()
                return result
            if cancel:
                if parent_done.is_set() and len(seen)==2 and (not nested or grandchild.is_set()) and not sent:
                    time.sleep(.5)  # Parent idle, both native child calls remain held.
                    sent.add("stop")
                    import dashboard_server
                    assert dashboard_server.stop_dispatch("dispatch",scope="room")["requested"]
                return result
            if len(seen) == 2:
                for target in snapshot["children"]:
                    name = target["name"]
                    if not target.get("token"):
                        continue
                    for mode in ("steer","followup"):
                        rid = name+"-"+mode
                        if rid not in sent:
                            args = dict(sid=target["sid"], attempt=target["attempt"], token=target["token"],
                                mode=mode, request=rid, message="private-input-"+rid)
                            first = children.send("room","dispatch",**args)
                            assert children.send("room","dispatch",**args) == first
                            sent.add(rid)
                    data = children.read("room","dispatch",sid=target["sid"],attempt=target["attempt"])
                    receipts.update({r["id"]: r for r in data["receipts"] if r["state"] in ("accepted","failed","unknown")})
                if len(receipts) == 4:
                    ready.set()
            return result
        stack.enter_context(patch.object(dsh_bridge.SteerBridge, "poll", poll))
        stack.enter_context(patch.object(dsh_receipts, "confirm"))
        diag = stack.enter_context(tempfile.TemporaryFile())
        trace = dict(events=[],workdir=str(cwd))
        if slow:
            (cwd/"fixture.txt").write_text("test")
            started = time.monotonic()
            state = dispatch_worker.run_dsh(job, trace, diag)
            dispatch_worker.save(job,trace,state)
            assert state=="completed" and time.monotonic()-started>30,(state,trace.get("error"))
            with routing.connection() as db:
                acks = [tuple(r) for r in db.execute(
                    "SELECT message,state,child_dispatch_id FROM dispatch_steers ORDER BY created_ms")]
                assert db.execute("SELECT count(*) FROM jobs").fetchone()[0]==1
            assert len(inputs)==len(acks)==4 and all(r[1]=="delivered" and not r[2] for r in acks),acks
            history = [json.dumps(r["messages"]) for r in peer.requests if r.get("tools")]
            assert all(marker in history[-1] for marker in inputs),[[(k,k in s) for k in inputs] for s in history]
            assert sorted(inputs,key=history[-1].index)==inputs
            try:
                routing.submit_steer("room","dispatch","late","late",fallback="fail")
            except ValueError:
                pass
            else:
                raise AssertionError("late steer unexpectedly created a child")
            with routing.connection() as db:
                assert db.execute("SELECT count(*) FROM jobs").fetchone()[0]==1
            print("PASS",host,"33s live wait, 4 ordered inputs delivered, one job, late fail closed")
            return
        if gate:
            import dashboard_server
            assert host=="resident"
            if gate=="cold":
                original_start = dsh_automation._start_sdk
                def launch_and_cancel(*args):
                    child = original_start(*args)
                    assert child.poll() is None
                    assert dashboard_server.stop_dispatch("dispatch",scope="room")["requested"]
                    return child
                stack.enter_context(patch.object(dsh_automation,"_start_sdk",launch_and_cancel))
            else:
                assert gate in ("prepared","final")
                save = dispatch_worker.save
                def cancel_at_save(job,trace,*args,**kwargs):
                    save(job,trace,*args,**kwargs)
                    if trace.get("dsh_delivery")=="prepared" and bool(trace.get("sending_prompt"))==(gate=="final"):
                        assert dashboard_server.stop_dispatch("dispatch",scope="room")["requested"]
                stack.enter_context(patch.object(dispatch_worker,"save",cancel_at_save))
            state = dispatch_worker.run_dsh(job,trace,diag)
            assert state=="aborted" and not trace.get("sending_prompt"),state
            assert not peer.requests
            with dsh_automation.ledger() as db:
                assert not db.execute("SELECT 1 FROM tickets WHERE request=?",(trace["dsh_request"],)).fetchone()
            req = dict(action="run",request=uuid.uuid4().hex,session="",owner="room",dispatch="peer",
                       attempt="peer",agent="standard",effort="medium",cwd=str(cwd),sandbox="read-only",
                       permission="read-only",prompt="peer",noSubagents=True)
            bridge = dsh_automation.prepare(dict(conversation="room",id="peer"),req,None)
            assert bridge["instance"]==trace["dsh_host"]["instance"]
            result = list(dsh_native.desktop_rows(dict(req,host=bridge),timeout=25))
            assert result[-1]["ok"] and len([r for r in peer.requests if r.get("tools")])==1
            print("PASS",gate,"zero cancelled inputs, no unused ticket, shared SDK still usable")
            return
        if disconnect:
            # Stop this test's own Python worker, leaving the original bridge alive.
            worker_code = """import json, os, sys, tempfile
from pathlib import Path
import dispatch_worker, event_followup
event_followup.host_state=lambda owner: ("active", Path.home())
job=json.load(sys.stdin)
trace=dict(events=[],workdir=job["cwd"],worker=os.getpid())
with tempfile.TemporaryFile() as diag:
    dispatch_worker.run_dsh(job,trace,diag)
"""
            env = dict(os.environ,PYTHONPATH=str(PLUGIN))
            with subprocess.Popen([sys.executable,"-B","-c",worker_code],stdin=subprocess.PIPE,env=env) as proc_worker:
                try:
                    proc_worker.stdin.write(json.dumps(job).encode())
                    proc_worker.stdin.close()
                    assert parent_done.wait(22), (proc_worker.poll(),seen)
                    for _ in range(60):
                        if len(seen)==2:
                            break
                        time.sleep(.1)
                    assert len(seen)==2, seen
                    time.sleep(.6)
                    assert proc_worker.poll() is None
                finally:
                    proc_worker.kill()
                    proc_worker.wait(timeout=8)
            for _ in range(40):
                with routing.connection(True) as db:
                    db.execute("UPDATE jobs SET updated=1 WHERE id='dispatch'")
                routing.reap_interrupted()
                with routing.connection() as db:
                    state, raw = db.execute("SELECT status,trace FROM jobs WHERE id='dispatch'").fetchone()
                trace=json.loads(raw)
                if state!="running":
                    break
                time.sleep(.25)
        else:
            state = dispatch_worker.run_dsh(job, trace, diag)
            dispatch_worker.save(job, trace, state)
        diag.seek(0)
        snapshot = children.read("room","dispatch")
        if control:
            assert state=="completed" and proof.read_text().strip()=="native child wrote this", (state,trace)
            print(host,"PASS delayed native write in positive control",flush=True)
            return
        if cancel:
            ready.set()
            time.sleep(1)
            if host in ("sdk","headless"):
                assert not trace.get("dsh_host") and state=="aborted", (state,trace.get("error"),seen,sent,grandchild.is_set(),parent_done.is_set())
                assert len(seen)==2 and not proof.exists() and not late
                assert not nested or grandchild.is_set()
                print(host,"PASS unbridged process tree stopped, no delayed child write or callback")
                return
            assert state == "aborted" and trace.get("dsh_stop") == "aborted", (state, trace,diag.read()[:1000])
            assert len(seen)==2 and not late and not proof.exists(), (seen, late)
            assert not nested or grandchild.is_set()
            with patch.object(dsh_native,"descriptor",return_value=None), patch.object(dsh_automation,"sdk_descriptor",return_value=None):
                assert dsh_control.bridge_stop(job,trace,query=True)=="aborted"
                assert dsh_control.bridge_stop(dict(job,attempt_id="other"),trace,query=True)=="offline"
            req = dict(action="run",request=uuid.uuid4().hex,session=trace["session_id"],monitorResume=True,
                       owner="room",dispatch="next",attempt="second",agent="standard",effort="medium",cwd=str(cwd),
                       sandbox="workspace-write",permission="workspace-write",prompt="Resume this fixture once",noSubagents=True)
            bridge = dsh_automation.prepare(dict(conversation="room",id="next"),req,dsh_native.descriptor())
            replies = list(dsh_native.desktop_rows(dict(req,host=bridge),timeout=25))
            assert not proof.exists() and replies[-1].get("ok") and len(resumed)==1 and not late, (replies[-4:],resumed,late)
            print(host, "worker death" if disconnect else "nested" if nested else "panel",
                  "PASS stop after parent idle, no late write, durable outcome and one resume",flush=True)
            return
        assert state == "completed" and len(receipts) == 4, (state, snapshot, receipts, seen, str(trace)[-1400:],diag.read()[:1200])
        assert all(r["state"] == "accepted" for r in receipts.values()), receipts
        assert len(consumed) == 4, (consumed, receipts)
        if host != "desktop":
            assert received_models == {route["model"]}, received_models
        assert "private-input-" not in str(trace) and "private-answer-" not in str(trace), trace
        for target in snapshot["children"]:
            data = children.read("room","dispatch",sid=target["sid"], attempt=target["attempt"])
            name = target["name"]
            assert target["task"] == "private-task-"+name, data
            by_id = {m["mid"]:m["body"] for m in data["messages"]}
            assert "private-answer-"+name in by_id.values(), by_id
            for mode in ("steer","followup"):
                receipt = receipts[name+"-"+mode]
                assert by_id.get(receipt["native"]) == "private-input-"+name+"-"+mode, (by_id,receipt,consumed)
                assert receipt["sid"] == target["sid"], receipt
        print(host,trace["transport_kind"],"2 child tasks, 4 inbox receipts matched native child messages",
              [(r["sid"],r["mode"],r["native"]) for r in receipts.values()])
        if host != "headless":
            if host == "desktop":
                # Verify recovery via a different host after the original process exits.
                proc.kill()
                proc.wait(timeout=10)
            with patch.object(dsh_native, "descriptor", return_value=None):
                recovered = children.native_history("room","dispatch")
            assert len(recovered["children"]) == 2, recovered
            for node in recovered["children"]:
                data = children.read("room","dispatch",sid=node["sid"],attempt="attempt")
                assert [(m["mid"],m["body"]) for m in data["messages"]] == [
                    (m["mid"],m["body"]) for m in node["messages"]], (data,node)
            print(host,"cold SDK recovery matched local message IDs, order and content")


if __name__ == "__main__":
    for name in sys.argv[1:] or ("desktop", "sdk", "headless"):
        host, _, mode = name.partition("-")
        run(host, cancel=mode in ("stop","nested","disconnect"), control=mode=="write",
            disconnect=mode=="disconnect",nested=mode=="nested",slow=mode=="slow",
            gate=mode if mode in ("cold","prepared","final") else "")
