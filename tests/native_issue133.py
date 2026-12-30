"""Native Codex (app-server or exec), DSH and MCP using isolated loopback models."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from native_issue121 import main
from native_mcp_dispatch import client, PATHS
import dsh_automation
import routing
import run_models
import dispatch_notices

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
OWNER = "sample-owner"
ARGS = dict(active_only=False, session_ids=[OWNER, "codex-sample", "dsh-sample"], detail="messages")


class Case:
    def __init__(self):
        self.sent = set()
        self.captured = {}

    def respond(self, executor, req):
        if not req.get("tools"):
            return
        inputs = req["messages" if executor == "dsh" else "input"]
        text = json.dumps(inputs)
        if "inspect-fixture" not in text:
            return
        if executor in self.sent:
            self.captured[executor] = text
            return
        self.sent.add(executor)
        names = [tool.get("name", "") for tool in req["tools"]]
        for tool in req["tools"]:
            if tool.get("type") == "namespace" and any(t["name"] == "read_session" for t in tool["tools"]):
                return dict(name="read_session", namespace=tool["name"], input=ARGS)
        name = next((n for n in names if "read_session" in n), None)
        if name:
            return dict(name=name, input=ARGS)
        if executor == "dsh" and "run_code" in names:
            return dict(
                name="run_code",
                input=dict(
                    description="Inspect authorized sessions",
                    code="inspect(await tools.read_session(" + json.dumps(ARGS) + "))",
                ),
            )
        print("missing", executor, names, flush=True)


def exercise(cwd, provider):
    brain = run_models.brain_roots()[0]
    assert all(p.is_relative_to(cwd.parent) for p in (brain, routing.database(), dsh_automation.root()))
    logs = brain / OWNER / ".system_generated/logs"
    logs.mkdir(parents=True)
    (logs / "transcript_full.jsonl").write_text(
        json.dumps(dict(type="USER_INPUT", content="host-fixture")) + "\n"
    )
    con = sqlite3.connect(brain.parent / "conversation_summaries.db")
    with con:
        con.execute("CREATE TABLE conversation_summaries(conversation_id,status,project_id,workspace_uris)")
        con.execute(
            "INSERT INTO conversation_summaries VALUES(?,?,?,?)",
            (OWNER, "CASCADE_RUN_STATUS_IDLE", "project", json.dumps([cwd.as_uri()])),
        )
    con.close()
    routing.save_global_defaults(
        default_executor="codex", codex_transport="exec" if "--exec" in sys.argv else "app-server"
    )

    def submit(executor, task):
        routing.choose(OWNER, executor)
        opts = dict(dsh_agent="standard") if executor == "dsh" else {}
        did = executor + "-" + task
        res = routing.prepare(OWNER, did, task + "-" + executor, str(cwd), mode="read-only", **opts)
        assert res["status"] == "running", res
        end = time.monotonic() + 60
        while time.monotonic() < end:
            with routing.connection() as db:
                r = db.execute("SELECT * FROM jobs WHERE id=?", (did,)).fetchone()
                if r["status"] != "running":
                    print(did, r["status"], flush=True)
                    assert r["status"] == "completed", str(routing.job_trace(db, r))[-480:]
                    return
            time.sleep(0.12)
        raise TimeoutError(did)

    try:
        for source in ("codex", "dsh"):
            submit(source, "sample")
        service = PLUGIN.name + "_monitor"
        env = dict(os.environ, PYTHONPATH=PATHS, PYTHONUTF8="1")
        with client(PLUGIN, env) as call:

            def invoke(fields):
                e = dict(
                    conversationId=OWNER,
                    artifactDirectoryPath=str(brain / OWNER),
                    toolCall=dict(
                        name="call_mcp_tool",
                        args=dict(ToolName="read_session", ServerName=service, Arguments=fields),
                    ),
                )
                hook = subprocess.run(
                    [sys.executable, "-B", "scripts/conversation.py", service],
                    env=env,
                    cwd=PLUGIN,
                    capture_output=True,
                    input=json.dumps(e).encode(),
                    timeout=5,
                    check=True,
                )
                bound = json.loads(hook.stdout)["overwrite"]["Arguments"]
                result = call(dict(name="read_session", arguments=bound))["result"]
                page = result["structuredContent"]
                assert page == json.loads(result["content"][0]["text"])
                assert not result.get("isError"), page
                return page

            first = invoke(ARGS)
            print(
                "host", [(s["executor"], s["error"], len(s["events"])) for s in first["sessions"]], flush=True
            )
            assert all(k in str(first) for k in ("host-fixture", "sample-codex", "sample-dsh")), str(first)[
                :1700
            ]
            assert not any(s["events"] for s in invoke(dict(ARGS, cursor=first["next_cursor"]))["sessions"])
        for source in ("codex", "dsh"):
            submit(source, "inspect-fixture")
            captured = provider.case.captured.get(source, "")
            print("peer", source, len(captured), flush=True)
            assert all(k in captured for k in ("host-fixture", "sample-codex", "sample-dsh")), captured[-750:]
        with routing.connection() as db:
            assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 4
            assert not db.execute("SELECT count(*) FROM resource_leases").fetchone()[0]
            assert not dispatch_notices.recent(db, "codex-inspect-fixture")
        print("PASS three real readers x three sources, incremental, no extra tasks, reminders or leases.")
    finally:
        host = dsh_automation.sdk_descriptor()
        with dsh_automation.ledger(True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES('rollback','1')")
        if host and host.get("pid"):
            end = time.monotonic() + 10
            while time.monotonic() < end and routing.worker_alive(host["pid"]):
                time.sleep(0.1)
            assert not routing.worker_alive(host["pid"])


if __name__ == "__main__":
    main(exercise, case=Case())
