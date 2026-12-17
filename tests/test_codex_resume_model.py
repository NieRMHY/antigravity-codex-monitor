"""Exercise the model boundary against the installed CLI and a loopback provider."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import executables
from dispatch_worker import exec_model


class LocalResponses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = request["model"]
        self.server.models.append(model)
        if model == "fixture-unavailable":
            body = b'{"error":{"message":"Unknown fixture model","code":"model_not_found"}}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
        else:
            response = dict(id=f"resp_{len(self.server.models)}", object="response", model=model,
                            status="completed", output=[], usage={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2})
            events = [dict(type="response.created", response={**response, "status": "in_progress"}),
                      dict(type="response.completed", response=response)]
            body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(executables.executable("codex"), "requires Codex CLI")
class CodexResumeModelTests(unittest.TestCase):
    def test_explicit_then_resumed_then_configured_model(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), LocalResponses) as peer:
            peer.models = []
            thread = threading.Thread(target=peer.serve_forever, daemon=True)
            thread.start()
            home = Path(tmp) / "home"
            home.mkdir()
            (home / "config.toml").write_text(
                'model = "fixture-default"\nmodel_provider = "fixture"\n'
                '[model_providers.fixture]\nname = "Local fixture"\n'
                f'base_url = "http://127.0.0.1:{peer.server_port}/v1"\n'
                'wire_api = "responses"\nrequest_max_retries = 0\nstream_max_retries = 0\n',
                encoding="utf-8")
            env = dict(os.environ, CODEX_HOME=str(home), NO_PROXY="127.0.0.1,localhost")
            session = None
            try:
                for model in ("fixture-A", "fixture-B", None, "fixture-unavailable"):
                    args = [executables.executable("codex"), "exec", "--skip-git-repo-check", "-s", "read-only"]
                    selected = exec_model(args[0], tmp, model, session, env)
                    if selected:
                        args.extend(["-m", selected])
                    if session:
                        args.extend(["resume", session])
                    result = subprocess.run([*args, "--json", "-"], input="Reply OK.", env=env, cwd=tmp,
                                            text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=35)
                    self.assertEqual(peer.models[-1:], [model or "fixture-default"], result.stderr)
                    if model == "fixture-unavailable":
                        self.assertNotEqual(result.returncode, 0)
                        break
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
                    sid = next(e["thread_id"] for e in events if e.get("type") == "thread.started")
                    if session:
                        self.assertEqual(session, sid)
                    session = sid
                self.assertEqual(peer.models, ["fixture-A", "fixture-B", "fixture-default", "fixture-unavailable"])
            finally:
                peer.shutdown()
                thread.join()
