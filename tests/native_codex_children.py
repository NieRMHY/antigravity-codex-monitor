"""Native app-server + exec child discovery with loopback Responses."""
import json
import os
import sys
from pathlib import Path
from http.server import ThreadingHTTPServer
import tempfile
import threading
import time
from unittest.mock import patch

from test_codex_resume_model import LocalResponses, executables
import routing
import codex_app_server
import dispatch_children
import dispatch_worker
import dsh_receipts


class ChildResponses(LocalResponses):
    def do_POST(self):
        self.server.n += 1
        n = self.server.n
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        body = json.dumps(req["input"])
        if n == 1:
            item = dict(type="function_call",id="fc_1",call_id="call_1",name="spawn_agent",namespace="multi_agent_v1",
                        arguments=json.dumps({"message":"child-task-A","fork_context":False}))
        else:
            child = "child-task-A" in body and "Root-test" not in body
            if child and "private-correction" in body:
                self.server.consumed.set()
            if not child:
                self.server.done.wait(15)
                time.sleep(.25)
            else:
                if self.server.steer:
                    self.server.submitted.wait(10)
                    time.sleep(.55)
                if not self.server.steer or self.server.consumed.is_set():
                    self.server.done.set()
            item = dict(type="message",id=f"m_{n}",role="assistant",status="completed",content=[
                dict(type="output_text",text="private-answer-A" if child else "done",annotations=[])])
        response = dict(id=f"resp_{n}", object="response", model=req["model"],
                        status="completed", output=[item], usage={"input_tokens":10,"output_tokens":5,"total_tokens":15})
        events = [dict(type="response.created", response={**response,"status":"in_progress","output":[]}),
                  dict(type="response.output_item.done", output_index=0, item=item),
                  dict(type="response.completed", response=response)]
        data = "".join("data: "+json.dumps(e)+"\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run(transport):
    cli = executables.executable("codex")
    assert cli
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, ThreadingHTTPServer(("127.0.0.1",0), ChildResponses) as peer:
        peer.n = 0
        peer.steer = transport == "app-server"
        peer.done, peer.consumed, peer.submitted = threading.Event(), threading.Event(), threading.Event()
        threading.Thread(target=peer.serve_forever,daemon=True).start()
        cwd = Path(folder).resolve()/"project"
        cwd.mkdir()
        home = cwd.parent/"home"
        home.mkdir()
        (home/"config.toml").write_text(
            'model = "gpt-5.4"\nmodel_provider = "fixture"\n'
            '[features]\nmulti_agent = true\n'
            '[model_providers.fixture]\nname = "Local fixture"\n'
            f'base_url = "http://127.0.0.1:{peer.server_port}/v1"\n'
            'wire_api = "responses"\nrequest_max_retries = 0\nstream_max_retries = 0\n',
            encoding="utf-8")
        try:
            with patch.dict(os.environ,CODEX_HOME=str(home),DSH_HOME=str(home/"dsh"),
                ANTIGRAVITY_MONITOR_CODEX_TRANSPORT=transport,NO_PROXY="127.0.0.1,localhost",
                HTTPS_PROXY="http://127.0.0.1:1",HTTP_PROXY="http://127.0.0.1:1"):
                job = dict(id="dispatch",attempt_id="attempt",conversation="room",cwd=str(cwd),mode="read-only",
                    effort="medium",resume="",status="running",executor="codex",started=routing.now_ms(),
                    prompt="Root-test",codex_speed="inherit")
                with routing.connection(True) as db:
                    db.execute("""INSERT INTO jobs(id,attempt_id,conversation,cwd,mode,effort,resume,status,executor,created,
                        started,updated,prompt) VALUES(:id,:attempt_id,:conversation,:cwd,:mode,:effort,:resume,
                        :status,:executor,:started,:started,:started,:prompt)""",job)
                trace = dict(events=[],workdir=str(cwd))
                original = codex_app_server.Turn.poll_steer
                def submit(self):
                    original(self)
                    if peer.submitted.is_set():
                        return
                    for child in dispatch_children.read("room","dispatch",panel=True)["children"]:
                        if child.get("token"):
                            assert child["delivery"] == ["steer"]
                            dispatch_children.send("room","dispatch",sid=child["sid"],attempt=child["attempt"],
                                token=child["token"],request="r1",message="private-correction",mode="steer")
                            peer.submitted.set()
                with patch.object(codex_app_server.Turn,"poll_steer",submit), \
                        patch.object(dsh_receipts,"confirm"), tempfile.TemporaryFile() as diag:
                    state = dispatch_worker.run_codex(job,trace,diag)
                    diag.seek(0)
                    assert state == "completed", (trace,diag.read()[-600:])
                result = dispatch_children.read("room","dispatch")
                assert len(result["children"]) == 1, (trace,result)
                child, = result["children"]
                assert child["mode"] == transport and child["state"] == "completed", result
                data = dispatch_children.read("room","dispatch",sid=child["sid"], attempt=child["attempt"])
                assert child["task"] == "child-task-A", data
                assert child["root"] == trace["session_id"] and child["parent"] == child["root"]
                assert any(m["body"] == "private-answer-A" for m in data["messages"]), data
                assert "private-answer-A" not in str(trace) and "private-correction" not in str(trace)
                if peer.steer:
                    assert peer.consumed.is_set(), data
                    assert [m["body"] for m in data["messages"] if m["role"]=="user"] == ["private-correction"], data
                    assert data["receipts"][0]["state"] == "accepted", data
                else:
                    assert not data["receipts"] and "token" not in child
                print(transport,child["root"],child["sid"],"messages",len(data["messages"]),data["receipts"])
        finally:
            peer.shutdown()


if __name__ == "__main__":
    for host in sys.argv[1:] or ("app-server","exec"):
        run(host)
