"""Six real worker processes write in separate worktrees. Responses use loopback fixtures only."""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from unittest.mock import patch

from test_codex_resume_model import LocalResponses
from test_issue42_dsh_controls import MockDshMessagesHandler
import dispatch_workspace as ws
import routing


def task(request):
    matches = re.findall(r"marker-(?:codex|dsh)-[1-9]|review-(?:codex|dsh)", json.dumps(request))
    return matches[-1] if matches else None


class Responses(LocalResponses):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        name = task(request["input"])
        first = name and name not in self.server.started
        if first:
            self.server.started.add(name)
            self.server.barrier.wait(75)
        if first and name.startswith("marker-"):
            assert any(t.get("name") == "exec_command" for t in request["tools"])
            # Only use the fixture's fixed marker pattern. Never interpolate arbitrary prompts.
            cmd = f"python -c \"from pathlib import Path; Path('{name}.txt').write_text('{name}')\""
            item = dict(type="function_call",id="fc_"+name,call_id=name,name="exec_command",
                        arguments=json.dumps({"cmd":cmd,"login":False}))
        else:
            item = dict(type="message",id="m_final",role="assistant",status="completed",content=[
                        dict(type="output_text",text="complete",annotations=[])])
        response = dict(id="resp_"+str(name),object="response",model=request["model"],
                        status="completed",output=[item],usage={"input_tokens":5,"output_tokens":2,"total_tokens":7})
        events = [dict(type="response.created",response={**response,"status":"in_progress","output":[]}),
                  dict(type="response.output_item.done",output_index=0,item=item),
                  dict(type="response.completed",response=response)]
        body = "".join("data: "+json.dumps(e)+"\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def stream_dsh(peer, request):
    name = task(request["messages"])
    if not name or name in peer.started or not request.get("tools"):
        return "complete"
    peer.started.add(name)
    if name[-1] not in "45":
        peer.barrier.wait(75)
    if name.startswith("review-"):
        return "complete"
    args = dict(file_path=name+".txt",content=name)
    if any(tool["name"] == "write" for tool in request["tools"]):
        return dict(tool_use=dict(name="write",id=name,input=args))
    return dict(tool_use=dict(name="run_code",id=name,input=dict(
        code="inspect(await tools.write("+json.dumps(args)+"))",description="Test checkout")))


def run():
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))).resolve()
        repo, home = root/"repo", root/"codex"
        repo.mkdir()
        home.mkdir()
        cwd = repo/"scope"
        cwd.mkdir()
        (cwd/"base").write_text("base")
        ws.git(repo,"init","-q")
        ws.git(repo,"add",".")
        ws.git(repo,"-c","user.name=Fixture","-c","user.email=test@example.invalid","commit","-qm","base")
        barrier = threading.Barrier(6)
        def serve(handler):
            peer = stack.enter_context(ThreadingHTTPServer(("127.0.0.1",0),handler))
            peer.requests, peer.started, peer.barrier = [], set(), barrier
            threading.Thread(target=peer.serve_forever,daemon=True).start()
            stack.callback(peer.shutdown)
            return peer
        dsh, codex = serve(MockDshMessagesHandler), serve(Responses)
        dsh.on_stream = stream_dsh
        (home/"config.toml").write_text(
            'model = "gpt-5.4"\nmodel_provider = "fixture"\n'
            '[model_providers.fixture]\nname = "Loopback"\n'
            f'base_url = "http://127.0.0.1:{codex.server_port}/v1"\n'
            'wire_api = "responses"\nrequest_max_retries = 0\nstream_max_retries = 0\n',encoding="utf8")
        dsh_cli = shutil.which("dsh")
        codex_cli = shutil.which("codex")
        assert dsh_cli and codex_cli
        stack.enter_context(patch.dict(os.environ,HOME=str(root),USERPROFILE=str(root),CODEX_HOME=str(home),
            DSH_HOME=str(root/"dsh"),ANTIGRAVITY_MONITOR_DSH_PATH=dsh_cli,
            ANTIGRAVITY_MONITOR_CODEX_PATH=codex_cli,ANTIGRAVITY_MONITOR_DSH_STORED_AUTH="0",
            ANTIGRAVITY_SCRATCH_DIR=str(root/"scratch"),ANTIGRAVITY_MONITOR_WRITE_SANDBOX="full-access",
            DSH_TELEMETRY="0",DO_NOT_TRACK="1",DEEPSEEK_API_KEY=secrets.token_hex(16),
            DEEPSEEK_BASE_URL=f"http://127.0.0.1:{dsh.server_port}",NO_PROXY="127.0.0.1,localhost",
            HTTP_PROXY="http://127.0.0.1:1",HTTPS_PROXY="http://127.0.0.1:1"))
        routing.save_global_defaults(default_executor="codex",workspace_mode="worktree")
        jobs = {}
        for index in range(1,4):
            for executor in ("dsh","codex"):
                name = f"marker-{executor}-{index}"
                routing.choose("room",executor)
                result = routing.prepare("room",name,"Write the marker "+name,str(cwd),workspace_mode="worktree",
                                         dsh_agent="standard" if executor == "dsh" else None)
                assert result["executor"] == executor and result["status"] == "running",result
                jobs[name] = Path(result["workspace"]["directory"])
        until = time.monotonic()+110
        while time.monotonic() < until:
            with routing.connection() as db:
                rows = db.execute("SELECT * FROM jobs").fetchall()
                failures = [r for r in rows if r["status"] not in ("running","completed")]
                if failures:
                    barrier.abort()
                    for r in failures:
                        print(r["id"],str(routing.job_trace(db,r).get("events"))[-600:])
                    raise RuntimeError("worker failure")
                if all(row["status"] == "completed" for row in rows):
                    assert db.execute("SELECT count(*) FROM resource_leases").fetchone()[0] == 0
                    break
            time.sleep(.25)
        else:
            raise TimeoutError((dsh.started,codex.started))
        assert len(set(jobs.values())) == 6 and dsh.started | codex.started == set(jobs)
        assert not list(cwd.glob("marker-*"))
        for row in rows:
            name = row["id"]
            target = jobs[name]
            assert Path(row["workspace_source"]) == repo
            assert target == Path(row["workspace_checkout"])/"scope"
            assert Path(json.loads(row["trace"])["workdir"]) == target
            assert (target/"base").read_text() == "base"
            if list(target.glob("marker-*")) != [target/(name+".txt")]:
                if "dsh" in name:
                    print("DSH final response",str(dsh.requests[-1]["messages"])[-500:])
                raise AssertionError((name,target,list(target.iterdir())))
            assert (target/(name+".txt")).read_text().strip() == name
            print("PASS",name,target.relative_to(root),row["transport_kind"],"exclusive file verified")

        # Exercise a real DSH session on both sides of the location change. The
        # only simulated user decision here is the one local confirmation.
        old = jobs["marker-dsh-1"]
        old_session = next(r["native_session_id"] for r in rows if r["id"] == "marker-dsh-1")
        assert old_session
        # A real Git move survives a ledger failure. Keep the stranded tree,
        # including later edits, while both native jobs use the correct copies.
        with routing.connection(True) as db:
            db.execute("""CREATE TRIGGER fail_copy BEFORE INSERT ON workspace_registry
                BEGIN SELECT RAISE(ABORT,'test failed registration'); END""")
        with patch("dsh_receipts.confirm"):
            try:
                routing.save_workspace_mode("room","worktree",external=True,migrate="marker-dsh-1")
            except sqlite3.IntegrityError as exc:
                assert "test failed registration" in str(exc)
            else:
                raise AssertionError("registration failure not exercised")
        with routing.connection(True) as db:
            db.execute("DROP TRIGGER fail_copy")
            assert not ws.external_enabled(db,"room")
            stranded = ws.checkout_path(ws.external_root(), "room", repo, db=db)/"scope"
            assert stranded.is_dir()
        (stranded/"preserve.txt").write_text("untouched")
        (old/"after-failure.txt").write_text("latest")
        with patch("dsh_receipts.confirm") as confirm:
            routing.save_workspace_mode("room","worktree",external=True,migrate="marker-dsh-1")
            confirm.assert_called_once()
        routing.choose("room","dsh")
        new_job = routing.prepare("room","marker-dsh-4","Write marker-dsh-4",str(cwd),
                                  workspace_mode="worktree",dsh_agent="standard")
        new = Path(new_job["workspace"]["directory"])
        assert new.is_relative_to(ws.external_root()) and new != old
        resumed = routing.continue_dispatch("room","marker-dsh-1","marker-dsh-5","Write marker-dsh-5")
        assert Path(resumed["workspace"]["directory"]) == old
        until = time.monotonic()+65
        while time.monotonic() < until:
            with routing.connection() as db:
                latest = db.execute("SELECT * FROM jobs WHERE id IN ('marker-dsh-4','marker-dsh-5')").fetchall()
                for row in latest:
                    assert row["status"] in ("running","completed"), str(routing.job_trace(db,row))[-700:]
                if len(latest) == 2 and all(row["status"] == "completed" for row in latest):
                    assert next(r["native_session_id"] for r in latest if r["id"]=="marker-dsh-5") == old_session
                    break
            time.sleep(.25)
        else:
            raise TimeoutError("external worktree")
        for path, final in ((old,"5"),(new,"4")):
            assert {item.name for item in path.glob("marker-*")} == {"marker-dsh-1.txt",f"marker-dsh-{final}.txt"}
        print("PASS verified dirty checkout copied, existing DSH session and new dispatch wrote to distinct trees")
        assert new != stranded and (new/"after-failure.txt").read_text()=="latest"
        assert not (new/"preserve.txt").exists() and (stranded/"preserve.txt").read_text()=="untouched"
        assert not (stranded/"after-failure.txt").exists()
        assert {x.name for x in stranded.glob("marker-*")} == {"marker-dsh-1.txt"}
        print("PASS failed registration, retry used latest files, stranded checkout preserved and never dispatched")

        routing.save_workspace_mode("room","auto")
        # All five must reach the providers before any writer can finish.
        dsh.barrier = codex.barrier = threading.Barrier(5)
        shared = []
        for n, executor in enumerate(("codex","dsh","dsh"),6):
            name = f"marker-{executor}-{n}"
            routing.choose("room",executor)
            result = routing.prepare("room",name,"Write "+name,str(cwd),workspace_mode="in-place",
                                     dsh_agent="standard" if executor=="dsh" else None)
            info = result["workspace"]
            assert Path(info["directory"]) == cwd and set(info["shared_with"]) == set(shared), info
            shared.append(name)
        # Keep the original chat on Auto after the one-off In-place requests.
        routing.save_workspace_mode("other", "in-place")
        for chat, executor in (("room", "codex"), ("other", "dsh")):
            routing.choose(chat, executor)
            name = "review-" + executor
            result = routing.prepare(chat, name, "Review only " + name, str(cwd), mode="read-only",
                                     dsh_agent="standard" if executor == "dsh" else None)
            assert result["status"] == "running" and result["executor"] == executor, result
        until = time.monotonic()+100
        while time.monotonic() < until:
            with routing.connection() as db:
                latest = db.execute("SELECT * FROM jobs WHERE id IN (?,?,?,'review-codex','review-dsh')",shared).fetchall()
                for row in latest:
                    assert row["status"] in ("running","completed"), str(routing.job_trace(db,row))[-700:]
                if len(latest) == 5 and all(row["status"] == "completed" for row in latest):
                    assert db.execute("SELECT count(*) FROM resource_leases").fetchone()[0] == 0
                    break
            time.sleep(.25)
        else:
            raise TimeoutError("shared worktree")
        for name in shared:
            assert (cwd/(name+".txt")).read_text().strip() == name
        assert "review-codex" in codex.started and "review-dsh" in dsh.started
        for row in latest:
            if row["id"].startswith("review-"):
                actual = Path(json.loads(row["trace"])["workdir"])
                assert row["mode"] == "read-only" and actual == cwd, (row["id"], row["mode"], actual, cwd)
        print("PASS three in-place writers and two concurrent read-only reviews across chats, lease release")

        # A different chat with a saved In-place policy may edit the source
        # as soon as the worktree worker reaches its provider.
        dsh.barrier = codex.barrier = threading.Barrier(3)
        stack.callback(dsh.barrier.abort)
        routing.save_workspace_mode("isolated", "worktree")
        routing.choose("isolated", "dsh")
        tree = routing.prepare("isolated", "marker-dsh-9", "Write marker-dsh-9", str(cwd),
                               mode="write", dsh_agent="standard")
        checkout = Path(tree["workspace"]["directory"])
        assert checkout != cwd
        until = time.monotonic() + 60
        while "marker-dsh-9" not in dsh.started:
            if time.monotonic() >= until:
                raise TimeoutError("worktree worker did not reach the provider")
            time.sleep(.1)
        # The provider barrier keeps both writers running while we revoke
        # consent. Existing reservations must survive a worker-side recheck.
        routing.choose("isolated", "codex")
        routing.save_workspace_mode("isolated", "worktree", parallel_writes=True)
        joined = routing.prepare("isolated", "marker-codex-8", "Write marker-codex-8", str(checkout), mode="write")
        assert Path(joined["workspace"]["directory"]) == checkout
        assert joined["workspace"]["shared_with"] == ["marker-dsh-9"]
        routing.save_workspace_mode("isolated", "worktree", parallel_writes=False)
        routing.choose("other", "codex")
        direct = routing.prepare("other", "marker-codex-9", "Write marker-codex-9", str(cwd), mode="write")
        assert Path(direct["workspace"]["directory"]) == cwd and not direct["workspace"]["waiting_for"]
        until = time.monotonic() + 100
        while time.monotonic() < until:
            with routing.connection() as db:
                rows = db.execute("SELECT status FROM jobs WHERE id IN ('marker-dsh-9','marker-codex-8','marker-codex-9')").fetchall()
                assert len(rows) == 3 and all(row["status"] in ("running", "completed") for row in rows)
                if all(row["status"] == "completed" for row in rows):
                    assert db.execute("SELECT count(*) FROM resource_leases").fetchone()[0] == 0
                    break
            time.sleep(.25)
        else:
            raise TimeoutError("cross-chat source write")
        for folder, other, name in ((checkout, cwd, "marker-dsh-9"), (checkout, cwd, "marker-codex-8"),
                                    (cwd, checkout, "marker-codex-9")):
            assert (folder / (name + ".txt")).read_text().strip() == name
            assert not (other / (name + ".txt")).exists()
        print("PASS two writers on one opted-in worktree, isolated cross-chat source write and lease release")


if __name__ == "__main__":
    run()
