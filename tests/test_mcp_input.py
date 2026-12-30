"""Regression coverage for issue 120 at both sides of the host wrapper."""
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import runpy
import site
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
sys.path.insert(0, str(PLUGIN))
import mcp_input as inputs


class InputTests(unittest.TestCase):
    def test_legacy_session_tools_keep_their_schema_and_server(self):
        bind = runpy.run_path(str(PLUGIN / "scripts/conversation.py"))["bind"]
        for name in ("list_codex_sessions","list_dsh_sessions"):
            obj = {"cwd": "/work", "limit": 1}
            for value in (obj, json.dumps(obj), json.dumps(json.dumps(obj))):
                args = dict(ServerName="custom_monitor", ToolName=name, Arguments=value)
                event = dict(conversationId="mine", toolCall=dict(name="call_mcp_tool", args=args))
                self.assertEqual(bind(event), {"decision": "allow"})
                result = bind(event, "custom_monitor")
                self.assertEqual(result["decision"], "allow")
                self.assertEqual(result.get("overwrite", args)["Arguments"], obj)

    def test_only_known_model_calls_are_decoded_and_never_nested_fields(self):
        obj = dict(prompt='{"body":1}', answers={"a": [False, 3, None, '中文\n{}']})
        with patch.object(inputs, "diagnostic"):
            for name in inputs.MODEL_TOOLS:
                params = dict(name=name, arguments=obj)
                self.assertIsNone(inputs.normalize(params))
                self.assertIs(params["arguments"], obj)
                for encode in (json.dumps, lambda x: json.dumps(json.dumps(x))):
                    params = dict(name=json.dumps(name), arguments=encode(obj), _meta=encode({"progressToken": 0}))
                    self.assertIsNone(inputs.normalize(params))
                    self.assertEqual(params, dict(name=name, arguments=obj, _meta={"progressToken": 0}))
            for name in ("delete_monitor_chat", "approve_dsh_action", "not_a_tool", '"delete_monitor_chat"'):
                params = dict(name=name, arguments="{}")
                self.assertEqual(inputs.normalize(params), "arguments")
                self.assertEqual(params, dict(name=name, arguments="{}"))

    def test_bad_encodings_do_not_turn_into_empty_or_partial_calls(self):
        for raw in (None, 1, [], "null", "[]", "", "{", '"not json"', json.dumps('"{}"'),
                    '{"a":1,"a":2}', '{"a":{"b":3,"b":4}}', '{"a":1e999}', '{"a":"\\ud800"}'):
            with self.subTest(value=raw), self.assertRaises(ValueError):
                inputs.decode_object(raw)

    def test_redaction_and_log_limit(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, CODEX_HOME=folder):
            log = Path(folder) / "monitor-mcp-input.jsonl"
            with redirect_stderr(io.StringIO()) as stderr:
                params = {"name": "sensitive-tool", "arguments": '["sensitive-text"]'}
                self.assertEqual(inputs.normalize(params), "arguments")
                before = log.read_text("ascii")
                self.assertNotIn("sensitive", before + stderr.getvalue())
                self.assertEqual(json.loads(before)["tool"], "other")
                log.write_bytes(b"x" * (256 * 1024))
                self.assertEqual(inputs.normalize(params), "arguments")
                self.assertEqual(log.stat().st_size, 256 * 1024)
                with patch("dispatch_log.locked", side_effect=PermissionError):
                    log.unlink()
                    self.assertIsNone(inputs.normalize(dict(name="list_dsh_models", arguments="{}")))

    def test_real_sdk_round_trip_mixed_calls_and_errors(self):
        # Use the real registration, transport, validation and dispatcher.
        # Only the providers of the model catalog are stubbed, offline.
        code = """
import server
async def catalog(conversation, cwd):
    return dict(models=[conversation])
server.model_catalog.available_models = catalog
server.model_catalog.dsh_models = lambda conversation, cwd: [conversation]
server.mcp.run()
"""
        messages = []
        def send(method, params, notify=False):
            message = dict(jsonrpc="2.0", method=method, params=params)
            if not notify:
                message["id"] = len(messages) + 1
            messages.append(message)
            return message.get("id")

        init = send("initialize", dict(protocolVersion="2025-03-26", capabilities={},
                                       clientInfo=dict(name="local", version="1")))
        send("notifications/initialized", {}, True)
        listing = send("tools/list", {})
        expected, denied, refused = {}, {}, []
        for i, name in enumerate(("list_dsh_models", "list_codex_models")):
            for owner in ("", "room-%d" % i):
                obj = dict(conversation_id=owner) if owner else {}
                for value in (obj, json.dumps(obj), json.dumps(json.dumps(obj))):
                    n = send("tools/call", dict(name=name, arguments=value, _meta='{"progressToken":1}'))
                    expected[n] = owner
                    expected[send("tools/call", dict(name=name, arguments={"Arguments": value}))] = owner
                    expected[send("tools/call", dict(name=name, arguments={
                        "Arguments": value, "toolSummary": "Host label"}))] = owner
                expected[send("tools/call", dict(name=name, arguments=dict(obj, toolSummary="Display")))] = owner
            for args in ({"Arguments": '{"unknown":"never-log-this"}'}, {"Arguments": "{}", "cwd": "bad"},
                         {"toolSummary": {"conversation_id": "other"}}, {"Arguments": {"toolSummary": "bad"}},
                         {"Arguments": "{}", "toolSummary": "Display", "conversation_id": "other"},
                         {"Arguments": {"conversation_id": 1}}, {"Arguments": '["never-log-this"]'}):
                refused.append(send("tools/call", dict(name=name, arguments=args)))
            for payload, field in [
                (dict(arguments=None), "arguments"),
                (dict(arguments='["never-log-this"]'), "arguments"),
                (dict(arguments='{"ambiguous":1,"ambiguous":2}'), "arguments"),
                (dict(arguments={}, _meta="never-log-this"), "_meta"),
                (dict(arguments={}, _meta={"progressToken": {"never-log-this": 0}}), "_meta"),
                (dict(arguments={}, task="never-log-this"), "task"),
            ]:
                denied[send("tools/call", dict(name=name, **payload))] = field
            expected[send("tools/call", dict(name=name))] = ""
        with tempfile.TemporaryDirectory() as folder:
            env = dict(os.environ, CODEX_HOME=folder, DSH_HOME=folder, HOME=folder, USERPROFILE=folder,
                       PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
            paths = [str(PLUGIN), env.get("PYTHONPATH", "")]
            if site.ENABLE_USER_SITE:
                paths.append(site.getusersitepackages())
            env["PYTHONPATH"] = os.pathsep.join(p for p in paths if p)
            # Keep stdin open until every outstanding request has a response.
            # Closing it earlier tells both SDKs to cancel unfinished work.
            with tempfile.TemporaryFile() as errors, subprocess.Popen(
                    [sys.executable, "-B", "-c", code], env=env, cwd=folder,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                    text=True, encoding="utf8") as proc:
                deadline = threading.Timer(40, proc.kill)
                deadline.start()
                replies = []
                try:
                    for batch in (messages[:1], messages[1:3], messages[3:]):
                        proc.stdin.writelines(json.dumps(m) + "\n" for m in batch)
                        proc.stdin.flush()
                        for _ in range(sum("id" in m for m in batch)):
                            line = proc.stdout.readline()
                            if not line:
                                break
                            replies.append(json.loads(line))
                    proc.stdin.close()
                    proc.wait(timeout=10)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    deadline.cancel()
                errors.seek(0)
                diagnostic = errors.read().decode("utf8", "replace")
                self.assertEqual(proc.returncode, 0, diagnostic[-900:])
                self.assertNotIn("never-log-this", json.dumps(replies) + diagnostic)
            result = {m["id"]: m for m in replies if "id" in m}
            self.assertEqual(len(replies), len(messages) - 1)
            self.assertIn("result", result[init])
            tools = result[listing]["result"]["tools"]
            model = {t["name"] for t in tools if "model" in t.get("_meta", {}).get("ui", {}).get("visibility", ["model"])}
            self.assertEqual(model, set(inputs.MODEL_TOOLS))
            for n, owner in expected.items():
                self.assertEqual(result[n]["result"]["structuredContent"], {"models": [owner]})
            for n in refused:
                self.assertTrue(result[n]["result"]["isError"])
            for n, field in denied.items():
                self.assertEqual(result[n]["error"]["code"], -32602)
                self.assertEqual(result[n]["error"]["data"], {"field": field})


class HostFirstCallTests(unittest.TestCase):
    server = "antigravity-codex-monitor_monitor"

    def setUp(self):
        self.bind = runpy.run_path(str(PLUGIN / "scripts/conversation.py"))["bind"]

    def native(self, tool, args, owner="room", server=None):
        name = "mcp_" + (server or self.server) + "_" + tool
        return dict(conversationId=owner, toolCall=dict(name=name, args=args))

    def test_eager_dispatch_enums_are_optional_strings_only_on_the_wire(self):
        import asyncio
        from copy import deepcopy
        from jsonschema import Draft202012Validator
        import server

        fields = {"mode", "receipt_policy", "notify_mode", "ownership"}
        cases = {
            "open_codex_monitor": (fields | {"dsh_mode"}, {}),
            "continue_monitor_dispatch": (fields, dict(parent_dispatch_id="p", reply="next")),
        }
        manager = server.mcp._tool_manager
        originals = {name: deepcopy(manager.get_tool(name).parameters) for name in cases}
        tools = asyncio.run(server.mcp.list_tools())
        schemas = {t.name: t.model_dump(by_alias=True)["inputSchema"] for t in tools}
        for name, (keys, base) in cases.items():
            original = originals[name]
            self.assertEqual(manager.get_tool(name).parameters, original)
            host = Draft202012Validator(schemas[name])
            host.validate(base)
            for key, spec in original["properties"].items():
                wire = schemas[name]["properties"][key]
                if key not in keys:
                    self.assertEqual(wire, {k: v for k, v in spec.items() if k != "title"})
                    continue
                with self.subTest(name=name, field=key):
                    enum = next(item["enum"] for item in spec["anyOf"] if "enum" in item)
                    self.assertEqual(wire, dict(type="string", enum=enum,
                                               description=spec["description"]))
                    for value in enum:
                        host.validate({**base, key: value})
                    legacy = {**base, key: None}
                    self.assertEqual(inputs.validate_named(legacy, original), legacy)
                    self.assertEqual(inputs.validated_fields({"Arguments": legacy}, original), legacy)
                    for value in ("bad-value", 1, False):
                        bad = {**base, key: value}
                        self.assertFalse(host.is_valid(bad))
                        with self.assertRaises(ValueError):
                            inputs.validate_named(bad, original)
                        with self.assertRaises(ValueError):
                            inputs.validated_fields({"Arguments": bad}, original)

    def test_host_accepts_all_native_payloads_before_hook_and_sdk_sees_original_fields(self):
        import asyncio
        from jsonschema import Draft202012Validator
        from mcp.types import CallToolRequestParams
        import server
        examples = {
            "open_codex_monitor_batch": dict(batch_id="many", tasks=[dict(dispatch_id="a",prompt="检查")]),
            "open_codex_monitor": dict(dispatch_id="d", prompt='中文\n{"id":1}', dsh_allow_subagents=False),
            "continue_monitor_dispatch": dict(parent_dispatch_id="p", reply="继续", dispatch_id="d"),
            "steer_monitor_dispatch": dict(dispatch_id="d", message="进度"),
            "reply_to_monitor_question": dict(dispatch_id="d", question_id="q", reply_id="r",
                                               answers={"a": [False, 1, None, "🌧"]}),
            "cancel_monitor_dispatch": dict(dispatch_id="d"),
            "set_monitor_executor": dict(executor="dsh"),
            "get_dispatch_status": dict(dispatch_id="d", final_message_limit=200),
            "list_dsh_models": {}, "list_codex_models": {}, "list_dsh_workspaces": {},
            "manage_dsh_workspace": dict(operation="switch", target="project", sync=False),
            "list_codex_sessions": dict(cwd="/tmp", limit=2),
            "list_dsh_sessions": dict(all_projects=False),
            "read_session": dict(session_ids=["session-1"], active_only=False),
            "notify_conversation": dict(target="other", message="hello", related="a"*32),
            "respond_to_dsh_delegation": dict(nonce="f"*32, decision="hand_back", reason="ask"),
        }
        self.assertEqual(set(examples), set(inputs.MODEL_TOOLS))
        matcher = json.loads((PLUGIN/"hooks.json").read_bytes())["monitor-conversation"]["PreToolUse"][0]["matcher"]
        def schemas():
            return {t.name: t.model_dump(by_alias=True)["inputSchema"] for t in asyncio.run(server.mcp.list_tools())}
        published = schemas()
        self.assertEqual(published, schemas())
        with patch("session_cursor.attest", return_value="verified"), patch("dsh_notices.attest", return_value="verified"), patch("dsh_approvals.attest", return_value=True), \
                redirect_stderr(io.StringIO()):
            for name, schema in published.items():
                original = server.mcp._tool_manager.get_tool(name).parameters
                self.assertNotIn("Arguments", original["properties"])
                if name not in examples:
                    self.assertEqual(schema, original)
                    continue
                self.assertRegex(self.native(name, {})["toolCall"]["name"], matcher)
                # Desktop treats undeclared fields as invalid before the hook,
                # including toolSummary attached to an otherwise valid call.
                host = Draft202012Validator(dict(schema, additionalProperties=False))
                self.assertNotIn("toolSummary", original["properties"])
                host.validate(dict(examples[name], toolSummary="Dispatch read-only blueberry order audit to DSH"))
                self.assertFalse(host.is_valid(dict(examples[name], toolSummary={"prompt": "bad"})))
                self.assertFalse(host.is_valid(dict(examples[name], randomExtra=True)))
                self.assertTrue(host.is_valid(examples[name]), name)
                if original.get("required"):
                    self.assertFalse(host.is_valid({}), name)
                for owner in (None, "room", "wrong") if name in inputs.SCOPED_TOOLS else (None,):
                    fields = examples[name].copy()
                    if owner:
                        fields["conversation_id"] = owner
                    expected = fields.copy()
                    if name in inputs.SCOPED_TOOLS:
                        expected["conversation_id"] = "room"
                    if name in ("notify_conversation","read_session"):
                        expected["proof"] = "verified"
                    for raw in (fields, json.dumps(fields), json.dumps(json.dumps(fields))):
                        with self.subTest(name=name, owner=owner, shape=type(raw)):
                            args = {"Arguments": raw}
                            # A host that checks types BEFORE PreToolUse must pass this step.
                            host.validate(args)
                            event = self.native(name, dict(args, toolSummary="Host only"))
                            host.validate(event["toolCall"]["args"])
                            result = self.bind(event)
                            self.assertEqual(result["decision"], "allow")
                            merged = {**args, **result.get("overwrite", {})}
                            self.assertIsInstance(merged["Arguments"], dict)
                            host.validate(merged)
                            request = CallToolRequestParams(name=name, arguments=merged)
                            self.assertEqual(inputs.validated_fields(request.arguments, original), expected)

    def test_native_payload_never_requires_a_desktop_schema_cache(self):
        from unittest.mock import Mock
        upgrade = Mock()
        with patch.dict(self.bind.__globals__, upgrade_input=upgrade), redirect_stderr(io.StringIO()):
            fields = dict(prompt="run", dispatch_id="d", followup_mode="timer")
            event = self.native("open_codex_monitor", {"Arguments": json.dumps(fields)})
            result = self.bind(event)
            self.assertEqual(result["overwrite"]["Arguments"], dict(fields, conversation_id="room"))
            upgrade.assert_not_called()
            self.bind(self.native("open_codex_monitor", fields))
            upgrade.assert_called_once()
            event["toolCall"] = dict(name="call_mcp_tool", args=dict(
                ServerName=self.server, ToolName="open_codex_monitor", Arguments=json.dumps(fields)))
            self.bind(event)
            self.assertEqual(upgrade.call_count, 2)

    def test_malformed_mixed_unknown_and_panel_calls_have_no_effect(self):
        with patch("dsh_notices.attest") as proof, patch("dsh_approvals.attest") as vote, \
                patch("dsh_alerts.attest") as grant, redirect_stderr(io.StringIO()):
            for name in inputs.MODEL_TOOLS:
                for value in (None, "[]", 2, "", '{"a":1,"a":2}', {"Arguments": "{}"},
                              {"ToolName": "approve_dsh_action"}, {"ServerName": "other"}):
                    self.assertEqual(self.bind(self.native(name, dict(Arguments=value)))["decision"], "deny")
                self.assertEqual(self.bind(self.native(name, dict(Arguments="{}", prompt="bad")))["decision"], "deny")
                self.assertEqual(self.bind(self.native(name, dict(Arguments="{}"), owner=""))["decision"], "deny")
            for name in ("control_dsh_approvals", "approve_dsh_action"):
                self.assertEqual(self.bind(self.native(name, dict(Arguments="{}")))["decision"], "deny")
            for server in ("foreign_monitor", "antigravity-codex-monitor_monitor_copy"):
                event = self.native("open_codex_monitor", dict(Arguments="{}"), server=server)
                self.assertEqual(self.bind(event), {"decision": "allow"})
            proof.assert_not_called()
            vote.assert_not_called()
            grant.assert_not_called()

    def test_native_dispatcher_and_delegation_keep_structured_identity(self):
        import run_models, dsh_approvals
        vote = dict(nonce="1"*32, reason='"quoted text"', decision="deny")
        for encode in (dict, json.dumps, lambda obj: json.dumps(json.dumps(obj))):
            args = dict(Arguments=encode(dict(prompt="run", dispatch_id="d")), toolSummary="Open")
            call = self.native("open_codex_monitor", args)["toolCall"]
            self.assertEqual(run_models._dispatch_id(call), "d")
            args = dict(Arguments=encode(vote), toolSummary="Decide")
            call = self.native("respond_to_dsh_delegation", args)["toolCall"]
            self.assertEqual(dsh_approvals.tool_arguments(call), vote)
            args.update(reason="other")
            self.assertIsNone(dsh_approvals.tool_arguments(call))

    def test_preinvocation_never_turns_a_transcript_error_into_a_retry(self):
        import followup_hook
        import event_followup
        initial = {"systemMessage": {"systemMessage": "existing notice"}}
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, CODEX_HOME=folder, DSH_HOME=folder), \
                patch.object(followup_hook, "use_server_home", return_value=self.server), \
                patch.object(event_followup, "upgrade_notices", return_value=[initial]), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("must not launch a worker")):
            artifacts = Path(folder)/"room"
            path = artifacts/".system_generated/logs/transcript_full.jsonl"
            path.parent.mkdir(parents=True)
            call = dict(name="call_mcp_tool", args=dict(ServerName=self.server, ToolName="open_codex_monitor",
                                                        Arguments='{"dispatch_id":"d","prompt":"private"}'))
            rows = [dict(type="USER_INPUT", source="USER_EXPLICIT", status="DONE"),
                    dict(type="PLANNER_RESPONSE", source="MODEL", status="DONE", tool_calls=[call]),
                    dict(type="GENERIC", source="MODEL", status="INVALID",
                         error="invalid arguments:\n- at '/Arguments': got string, want object")]
            path.write_bytes(b"".join(json.dumps(dict(step_index=i, **row)).encode()+b"\n"
                                      for i, row in enumerate(rows)))
            event = dict(hookEventName="PreInvocation", conversationId="room", artifactDirectoryPath=str(artifacts),
                         transcriptPath=str(path), initialNumSteps=len(rows), invocationNum=1)
            self.assertEqual(followup_hook.deliver(event)["injectSteps"], [initial])
