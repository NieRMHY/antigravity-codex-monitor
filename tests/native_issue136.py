"""Run a real MCP submission, DSH workers and local-only model streams."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import threading
from collections import Counter

from native_mcp_dispatch import client, main, PATHS
import dsh_automation
import routing
import run_models

PLUGIN = Path(__file__).resolve().parents[1]/"plugin"


def scenario(cwd, provider, *, desktop=False, warm=False):
    brain = run_models.brain_roots()[0]
    assert all(p.is_relative_to(cwd.parent) for p in (brain, routing.database(), dsh_automation.root()))
    owner = "local-check"
    artifacts = brain / owner
    artifacts.mkdir(parents=True,exist_ok=True)
    con = sqlite3.connect(brain.parent / "conversation_summaries.db")
    with con:
        con.execute("CREATE TABLE conversation_summaries(conversation_id,status,project_id,workspace_uris)")
        con.execute("INSERT INTO conversation_summaries VALUES(?,?,?,?)",
                    (owner, "CASCADE_RUN_STATUS_IDLE", "local-project", json.dumps([cwd.as_uri()])))
    con.close()
    routing.save_global_defaults(default_executor="dsh")
    env = dict(os.environ, PYTHONPATH=PATHS, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    service = PLUGIN.name + "_monitor"
    prompts = []
    cancel = '--cancel' in sys.argv
    release = threading.Event()
    entered = threading.Event()

    def answer(peer, request):
        if request.get("tools"):
            prompts.append(time.monotonic())
            if cancel and "Task 0. Reply only" in json.dumps(request.get("messages")):
                entered.set()
                release.wait(30)
        return "2"

    provider.on_stream = answer
    if warm:
        with dsh_automation.ledger(True) as db:
            db.execute("INSERT OR IGNORE INTO metadata VALUES('sdk','1')")
        before=time.monotonic()
        assert dsh_automation.resident()
        print("SDK warm-up",round(time.monotonic()-before,3))
    count = int(sys.argv[1]) if sys.argv[1:] else 38
    single = "--single" in sys.argv
    standalone = "--standalone" in sys.argv
    if standalone:
        # CLI chats have no App conversation record and use standalone SDKs.
        (brain.parent / "conversation_summaries.db").unlink()
    name = "open_codex_monitor" if single else "open_codex_monitor_batch"
    payload = dict(batch_id="local-batch", followup_mode="timer", tasks=[
        dict(dispatch_id=f"batch-{i}", cwd=str(cwd), prompt=f"Task {i}. Reply only with 1 + 1.",
             mode="read-only", dsh_agent="standard") for i in range(count)])
    event = dict(conversationId=owner, artifactDirectoryPath=str(artifacts), hookEventName="PreToolUse",
                 toolCall=dict(name="call_mcp_tool", args=dict(ServerName=service, ToolName=name, Arguments=payload)))

    def hook(*args):
        return subprocess.run([sys.executable, "-B", *args], input=json.dumps(event).encode(),
                              capture_output=True, cwd=PLUGIN, env=env, check=True, timeout=5).stdout

    try:
        with client(PLUGIN, env) as call:
            chosen = call(dict(name="set_monitor_executor", arguments=dict(executor="dsh", conversation_id=owner)))
            assert not chosen["result"].get("isError"),str(chosen)[:400]
            start = time.monotonic()
            began = routing.now_ms()
            for task in payload["tasks"] if single else [payload]:
                params = dict(task,followup_mode="timer")
                event.update(hookEventName="PreToolUse")
                event.pop("toolResult",None)
                event["toolCall"]["args"]["Arguments"]=params
                args = json.loads(hook("scripts/conversation.py", service))["overwrite"]["Arguments"]
                assert args == dict(params, conversation_id=owner)
                call_start = time.monotonic()
                response = call(dict(name=name,arguments=args))["result"]
                elapsed = time.monotonic()-call_start
                assert not response.get("isError"), str(response)[:320]
                data = response["structuredContent"]
                if single:
                    assert data["dispatch_receipt"]["dispatch_id"] == params["dispatch_id"]
                else:
                    assert data["counts"] == {"accepted":count},str(data)[:350]
                print("submit",params.get("dispatch_id",count),round(elapsed,3),data.get("counts"),flush=True)
                event.update(hookEventName="PostToolUse",toolResult=response)
                hook("followup_hook.py")
            files = list(artifacts.glob("monitor-result-*.json"))
            print("initial receipts",len(files),"including hooks s",round(time.monotonic()-start,3),flush=True)
            if not single:
                replay = call(dict(name=name,arguments=args))["result"]["structuredContent"]
                assert replay["replayed"] and all(item["replayed"] for item in replay["items"])
            if cancel:
                def stop(did):
                    status = call(dict(name="cancel_monitor_dispatch",
                                  arguments=dict(dispatch_id=did,conversation_id=owner)))["result"]
                    assert not status.get("isError"), str(status)[:350]
                stop(f"batch-{count-1}")
                assert entered.wait(22), "First task not received"
                stop("batch-0")
            last_poll = 0
            polls = 0
            fingerprint = ""
            previous = None
            while True:
                with routing.connection() as db:
                    rows = db.execute("SELECT * FROM jobs").fetchall()
                counts = Counter((r["status"],json.loads(r["trace"]).get("batch_launch")) for r in rows)
                if previous != counts:
                    print(round(time.monotonic()-start,2),counts,flush=True)
                    previous = counts
                if all(r["status"] != "running" for r in rows) or time.monotonic()-start > 75:
                    break
                if "--panel" in sys.argv and time.monotonic()-last_poll>=.8:
                    last_poll=time.monotonic()
                    poll=call(dict(name="get_codex_state",arguments=dict(conversation_id=owner,
                        last_fingerprint=fingerprint,history_page=0,include_conversation_tasks=True,
                        preview_history=True)))["result"]
                    assert not poll.get("isError"),str(poll)[:240]
                    state=poll["structuredContent"]
                    if state.get("changed"):
                        assert len(state["sessions"])==count
                    fingerprint=state["fingerprint"]
                    polls+=1
                time.sleep(.15)
            if cancel:
                expected={f"batch-{count-1}","batch-0"}
                assert {r["id"] for r in rows if r["status"]=="aborted"}==expected, counts
                assert all(r["status"] in ("aborted","completed") for r in rows)
                assert len(prompts)==count-1
                with routing.connection() as db:
                    assert not db.execute("SELECT count(*) FROM resource_leases").fetchone()[0]
                print("PASS verified native abort and pre-launch cancellation, other items completed, no leases")
                return
            for row in rows:
                if row["status"] != "completed":
                    print("error",str(json.loads(row["trace"]))[-1000:])
                    break
            assert len(rows)==count and all(r["status"]=="completed" for r in rows)
            sids = {r["native_session_id"] for r in rows}
            if desktop:
                prompts = provider.primary
                print("total streamed requests including auxiliary calls",len(provider.inputs))
            roles=Counter((json.loads(r["trace"]).get("dsh_host") or {}).get("role") for r in rows)
            print("roles",roles,"provider calls",len(prompts))
            assert roles == {"desktop" if desktop else None if standalone else "sdk":count}
            assert None not in sids and len(sids)==count==len(prompts), (len(sids),len(prompts))
            times = []
            for sid in sids:
                path = run_models.dsh_paths(sid)[0]
                turns = run_models._dsh_turns(path,run_models.signature(path))
                assert len(turns)==1
                times.append(turns[0][0])
            print("first/last turn from before first hook ms",min(times)-began,max(times)-began,"panel reads",polls)
            print("native turn/start span ms",max(times)-min(times),"provider span s",round(max(prompts)-min(prompts),3))
            assert len(files)==count
            print("PASS",count,"receipts, unique native turns and primary provider calls.",
                  "Single submissions." if single else "Replay did not issue more work.")
    finally:
        release.set()
        host = dsh_automation.sdk_descriptor()
        with dsh_automation.ledger(True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES('rollback','1')")
        if host and host.get("pid"):
            end = time.monotonic()+8
            while time.monotonic()<end and routing.worker_alive(host["pid"]):
                time.sleep(.1)
            assert not routing.worker_alive(host["pid"]), "Test SDK did not exit"


if __name__ == "__main__":
    main(lambda cwd,provider: scenario(cwd,provider,warm="--warm" in sys.argv))
