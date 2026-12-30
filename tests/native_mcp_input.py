"""Issue 120. Run seven real MCP processes against one disposable Monitor database.

python tests/native_mcp_input.py [path/to/extracted/plugin]
Uses local CLI catalogs. No dispatch or model inference is requested.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib.metadata import version
import json
import os
from pathlib import Path
import site
import subprocess
import sys
import tempfile
import threading


COUNTS = [96, 80, 40, 34, 34, 4, 2]
SEED = """
import json, routing
with routing.connection(True) as db:
    for i in range(7):
        db.execute('''INSERT INTO jobs(id,conversation,prompt,cwd,mode,effort,resume,executor,status,
            created,started,updated,ended_ms,trace,attempt_id)
            VALUES(?,?,'test',?,'read-only','high','','dsh','completed',1,2,3,4,?,'attempt')''',
            (f'job-{i}',f'owner-{i}',str(routing.database().parent),
             json.dumps(dict(final_message=f'result-{i}'))))
"""


@contextmanager
def client(root, env):
    with tempfile.TemporaryFile() as log, subprocess.Popen(
        [sys.executable, "-B", "server.py"], cwd=root, env=env, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=log, encoding="utf-8",
    ) as proc:
        timer = threading.Timer(120, proc.kill)
        timer.start()
        seq = 0

        def request(method, params, notify=False):
            nonlocal seq
            seq += 1
            msg = dict(jsonrpc="2.0", method=method, params=params)
            if not notify:
                msg["id"] = seq
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if notify:
                return
            while True:
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"MCP ended before response {seq}")
                response = json.loads(line)
                if "id" in response:
                    assert response["id"] == seq, (seq, response["id"])
                    return response
        try:
            init = request("initialize", dict(protocolVersion="2025-03-26", capabilities={},
                                              clientInfo=dict(name="local", version="1")))
            assert "result" in init
            request("notifications/initialized", {}, True)
            assert "result" in request("tools/list", {})
            resources = request("resources/list", {})["result"]["resources"]
            assert any(r["uri"] == "ui://antigravity-codex-monitor/app.html" for r in resources)
            yield lambda params: request("tools/call", params)
            assert "result" in request("resources/list", {})
            proc.stdin.close()
            assert proc.wait(timeout=12) == 0
            log.seek(0)
            assert b"not-for-logs" not in log.read()
        finally:
            if proc.poll() is None:
                proc.kill()
            timer.cancel()


def run(root, home):
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(
        ("CODEX_", "DSH_", "ANTIGRAVITY_", "GEMINI_", "OPENAI_", "DEEPSEEK_", "XDG_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home/"codex"),
               DSH_HOME=str(home/"dsh"), LOCALAPPDATA=str(home/"local"), APPDATA=str(home/"app"),
               PYTHONUSERBASE=str(home/"python"), PYTHONUTF8="1", DSH_TELEMETRY="0", DO_NOT_TRACK="1",
               HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
               NO_PROXY="localhost,127.0.0.1", ANTIGRAVITY_MONITOR_DSH_STORED_AUTH="0")
    if site.ENABLE_USER_SITE:
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (env.get("PYTHONPATH"), site.getusersitepackages())))
    if "ANTIGRAVITY_MONITOR_DSH_PATH" in os.environ:
        env["ANTIGRAVITY_MONITOR_DSH_PATH"] = os.environ["ANTIGRAVITY_MONITOR_DSH_PATH"]
    for key in ("CODEX_HOME", "DSH_HOME", "LOCALAPPDATA", "APPDATA"):
        Path(env[key]).mkdir()
    subprocess.run([sys.executable, "-B", "-c", SEED], cwd=root, env=env, check=True, timeout=20)
    print("MCP", version("mcp"), flush=True)
    barrier = threading.Barrier(len(COUNTS), timeout=60)

    def case(i):
        owner = f"owner-{i}"
        obj = dict(conversation_id=owner, dispatch_id=f"job-{i}")
        with client(root, env) as call:
            barrier.wait()
            wrong = call(dict(name="get_dispatch_status", arguments=json.dumps(dict(obj, conversation_id="other"))))
            assert wrong["result"]["isError"] and f"result-{i}" not in str(wrong)
            bad = call(dict(name="get_dispatch_status", arguments='["not-for-logs"]'))
            assert bad["error"]["code"] == -32602
            for j in range(COUNTS[i]):
                value = (obj, json.dumps(obj), json.dumps(json.dumps(obj)))[(i+j) % 3]
                params = dict(name="get_dispatch_status", arguments=value)
                if j % 2:
                    params["_meta"] = json.dumps({"progressToken": j})
                reply = call(params)
                data = reply["result"]["structuredContent"]
                assert data["conversation_id"] == owner and data["dispatch_id"] == obj["dispatch_id"]
                assert data["final_message"] == f"result-{i}" and data["status"] == "completed"
        return COUNTS[i]

    with ThreadPoolExecutor(len(COUNTS)) as pool:
        assert list(pool.map(case, range(len(COUNTS)))) == COUNTS
    print("PASS 7 concurrent processes, 290 queries, 7 wrong owners blocked, 7 malformed calls isolated", flush=True)
    with client(root, env) as call:
        for name in ("list_codex_models", "list_dsh_models"):
            for args in ({}, "{}", '"{}"'):
                result = call(dict(name=name, arguments=args))
                assert "result" in result and not result["result"].get("isError"), (name, type(args))
                assert "models" in result["result"]["structuredContent"]
            print("PASS", name, "object, single and double encoding after restart", flush=True)
        data = call(dict(name="get_dispatch_status", arguments='{"conversation_id":"owner-0","dispatch_id":"job-0"}'))
        assert data["result"]["structuredContent"]["final_message"] == "result-0"
    audit = (home/"codex"/"monitor-mcp-input.jsonl").read_text("ascii")
    assert not any(s in audit for s in ("not-for-logs", "job-", "owner-", "result-"))
    rows = [json.loads(s) for s in audit.splitlines()]
    assert sum(row["outcome"] == "refused" for row in rows) == len(COUNTS)
    # One encoded wrong-owner probe per process, the encoded arguments and
    # metadata in the workload, then five encoded requests after the restart.
    decoded = len(COUNTS) + 5 + sum(int((i+j) % 3 != 0) + j % 2
                                    for i, n in enumerate(COUNTS) for j in range(n))
    assert len(rows) == decoded + len(COUNTS), (len(rows), decoded + len(COUNTS))
    print("PASS", len(rows), "intact concurrent diagnostic records")
    print("PASS restored query after restart, redacted diagnostics and no cross-chat results")


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]/"plugin"
    with tempfile.TemporaryDirectory() as folder:
        run(root, Path(folder))
