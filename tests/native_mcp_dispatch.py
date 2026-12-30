"""Replay #120's direct and wrapped calls with a real MCP process and local DSH.

python tests/native_mcp_dispatch.py [path/to/extracted/plugin]
"""
import json
import os
from pathlib import Path
import site
import sqlite3
import subprocess
import sys
import time

from native_mcp_input import client
from native_issue121 import main
import dsh_automation
import routing
import run_models

PLUGIN = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]/"plugin"
SITE = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
PATHS = os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), SITE)))


def scenario(cwd, provider):
    brain = run_models.brain_roots()[0]
    assert brain.is_relative_to(cwd.parent) and routing.database().is_relative_to(cwd.parent)
    assert dsh_automation.root().is_relative_to(cwd.parent)
    owner = "local-check"
    (brain / owner).mkdir(parents=True)
    con = sqlite3.connect(brain.parent / "conversation_summaries.db")
    with con:
        con.execute("CREATE TABLE conversation_summaries(conversation_id,status,project_id,workspace_uris)")
        con.execute("INSERT INTO conversation_summaries VALUES(?,?,?,?)",
                    (owner, "CASCADE_RUN_STATUS_IDLE", "local-project", json.dumps([cwd.as_uri()])))
    con.close()
    # Match a configured profile. Fresh profiles in "ask" mode require
    # a human choice in the first-dispatch dialog before any tool can route.
    routing.save_global_defaults(default_executor="dsh")
    env = dict(os.environ, PYTHONPATH=PATHS, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    service = "antigravity-codex-monitor_monitor"
    prompts = []

    def answer(peer, request):
        if request.get("tools"):
            prompts.append(request)
        return "2"

    provider.on_stream = answer
    modes = ("direct", "same-id", "missing-id", "legacy-string", "native-text", "native-object",
             "lazy-object", "lost-receipt")
    native = set()
    try:
        with client(PLUGIN, env) as call:
            def invoke(name, values):
                scoped = dict(values, conversation_id=owner)
                args = scoped
                if mode in ("same-id", "missing-id", "native-text", "native-object", "lazy-object", "lost-receipt"):
                    wrapper = dict(Arguments=json.dumps(scoped if mode == "same-id" else values))
                    if mode.startswith("native"):
                        target = "mcp_" + service + "_" + name
                        if mode == "native-object":
                            wrapper["Arguments"] = dict(values, conversation_id="stale")
                    else:
                        target = "call_mcp_tool"
                        wrapper.update(ServerName=service, ToolName=name)
                        if mode in ("lazy-object", "lost-receipt"):
                            wrapper["Arguments"] = dict(values)
                    event = dict(conversationId=owner, hookEventName="PreToolUse",
                                 toolCall=dict(name=target, args=wrapper))
                    result = subprocess.run([sys.executable, "-B", "scripts/conversation.py", service],
                        input=json.dumps(event).encode(), capture_output=True, cwd=PLUGIN,
                        env=env, check=True, timeout=6)
                    decision = json.loads(result.stdout)
                    args = decision["overwrite"]["Arguments"]
                    assert decision["decision"] == "allow" and args == scoped and isinstance(args, dict)
                    if mode.startswith("native"):
                        args = dict(Arguments=args)
                elif mode == "legacy-string":
                    # A legacy client may forward a string even after hook output.
                    args = json.dumps(scoped)
                reply = call(dict(name=name, arguments=args))
                if "result" not in reply or reply["result"].get("isError"):
                    detail = reply.get("error") or reply.get("result", {}).get("content")
                    raise AssertionError((mode, name, str(detail)[:240]))
                if mode == "lost-receipt" and name == "open_codex_monitor":
                    # Discard a completed call's answer at the client boundary. A lookup
                    # by original ID is safe even when a submit receipt never arrived.
                    return None
                return reply["result"]["structuredContent"]

            denied = call(dict(name="set_monitor_executor", arguments=dict(executor="invalid", conversation_id=owner)))
            assert denied["result"]["isError"] and not prompts
            for mode in modes:
                did = "test-" + mode
                invoke("set_monitor_executor", {"executor": "dsh"})
                data = invoke("open_codex_monitor", dict(dispatch_id=did, cwd=str(cwd),
                    prompt="Reply with the result of 1 + 1.", mode="read-only", dsh_agent="standard",
                    followup_mode="timer"))
                if mode != "lost-receipt":
                    assert data["dispatch_receipt"]["dispatch_id"] == did
                deadline = time.monotonic() + 40
                while True:
                    status = invoke("get_dispatch_status", {"dispatch_id": did})
                    if status["status"] != "running":
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError(mode)
                    time.sleep(.25)
                assert status["status"] == "completed" and status["final_message"] == "2", (mode, status["status"])
                assert status["dispatch_id"] == did and status["conversation_id"] == owner and status["executor"] == "dsh"
                native.add(status["native_session_id"])
                print("PASS", mode, "set_monitor_executor -> open_codex_monitor -> get_dispatch_status: completed, 2",
                      flush=True)
        with routing.connection() as db:
            assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == len(modes)
        with dsh_automation.ledger() as db:
            assert db.execute("SELECT count(*) FROM dispatch_requests").fetchone()[0] == len(modes)
        assert None not in native and len(native) == len(prompts) == len(modes), (len(native), len(prompts))
        print(f"PASS {len(modes)} jobs, {len(native)} native sessions, {len(prompts)} provider calls, no replay")
        print("PASS resources/list before and after tools/call")
    finally:
        with dsh_automation.ledger(True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES('rollback','1')")


if __name__ == "__main__":
    main(scenario)
