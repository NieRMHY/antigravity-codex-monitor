"""#127 preferences, Desktop diagnostics and the real #120 hook/SDK boundary."""
import argparse
import asyncio
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import install
from plugin import tool_loading as policy, tool_diagnostics as diagnostics

PLUGIN = Path(__file__).resolve().parents[1]/"plugin"
sys.path.insert(0, str(PLUGIN))
import mcp_input

SERVER = "antigravity-codex-monitor_monitor"


def old():
    return dict(args=[policy.SERVER_SCRIPT], tools={n: dict(eager=True) for n in policy.MODEL_TOOLS})


class Preferences(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()/install.PLUGIN_NAME
        self.root.mkdir()
        env = patch.dict(os.environ, CODEX_HOME=str(self.root.parent/"history"), DSH_HOME=str(self.root.parent/"dsh"))
        env.start()
        self.addCleanup(env.stop)
        self.file = self.root/policy.CONFIG
        (self.root/"plugin.json").write_text(json.dumps(dict(name=install.PLUGIN_NAME, version="2.8.15")))
        self.entry = old()
        policy.defaults(self.entry, "2.8.14")
        self.entry["env"] = {"EXAMPLE": "must-stay-private"}
        self.entry["tools"]["extra"] = {"background": "on"}
        self.file.write_text(json.dumps(dict(mcpServers=dict(monitor=self.entry, other={"url": "unchanged"}))))

    def command(self, **changes):
        args = dict(target_dir=self.root, mode=None, enable=None, disable=None, apply=False, undo=False)
        return install.tools(argparse.Namespace(**{**args, **changes}))

    def test_exact_migration_only(self):
        for version in ("2.8.13", "2.8.14"):
            entry = old()
            edits = policy.defaults(entry, version)
            self.assertEqual(len(edits), 15)
            self.assertEqual(policy.summary(entry)["eager"], list(policy.CORE))
            self.assertEqual(policy.defaults(entry, version), {})
            policy.merge(entry, edits, undo=True)
            self.assertEqual(entry, old())
            self.assertEqual(policy.defaults(entry, version, keep=True), {})
            self.assertEqual(entry, old())
        for version in ("", "2.8.12", "2.8.15"):
            entry = old()
            self.assertFalse(policy.defaults(entry, version))
            self.assertEqual(entry, old())
        legacy = old()
        del legacy["tools"]["open_codex_monitor_batch"]
        original = json.loads(json.dumps(legacy))
        migration = policy.defaults(legacy,"2.8.14")
        self.assertFalse(legacy["tools"]["open_codex_monitor_batch"]["eager"])
        policy.merge(legacy,migration,undo=True)
        self.assertEqual(legacy,original)
        partial = old()
        partial["tools"][policy.OPEN]["background"] = "off"
        self.assertFalse(policy.defaults(partial, "2.8.14"))
        del partial["tools"]["list_dsh_models"]
        partial["tools"][policy.OPEN]["eager"] = False
        policy.defaults(partial, "2.8.14")
        self.assertFalse(partial["tools"]["list_dsh_models"]["eager"])
        self.assertEqual(partial["tools"][policy.OPEN], dict(background="off", eager=False))

    def test_custom_connection_permissions_and_conflicts(self):
        name = "custom"
        self.entry["args"].append("--monitor-connection="+name)
        self.entry["disabledTools"] = ["list_dsh_models"]
        self.entry["tools"]["get_dispatch_status"]["background"] = "off"
        cfg = dict(mcpServers={name: self.entry, "other": {"url": "unchanged"}})
        self.file.write_text(json.dumps(cfg))
        before = self.file.read_bytes()
        preview = self.command(mode="lazy")
        self.assertEqual(preview["server"], self.root.name+"_"+name)
        self.assertEqual(preview["after"]["disabled"], ["list_dsh_models"])
        self.assertEqual(before, self.file.read_bytes())
        self.assertFalse((self.root/policy.RECORD).exists())
        applied = self.command(mode="lazy", apply=True)
        self.assertTrue(applied["applied"] and applied["reload_required"])
        self.assertNotIn("must-stay-private", (self.root/policy.RECORD).read_text()+json.dumps(applied))
        self.assertFalse(self.command(mode="lazy", apply=True)["applied"])
        new = json.loads(self.file.read_bytes())
        new["mcpServers"][name]["tools"][policy.OPEN]["eager"] = True
        self.file.write_text(json.dumps(new))
        undo = self.command(undo=True, apply=True)
        self.assertEqual(undo["conflicts"], [policy.OPEN])
        self.assertEqual(undo["changed"], [policy.CONTINUE])
        self.assertEqual(json.loads(self.file.read_bytes()), cfg)
        self.assertFalse(policy.local_status(self.root)["undo_available"])

    def test_busy_pending_and_interrupted_changes(self):
        before = self.file.read_bytes()
        with patch.object(install.updates, "running_dispatches", return_value=True):
            self.assertFalse(self.command(mode="open")["applied"])
            with self.assertRaises(install.updates.TasksRunning):
                self.command(mode="open", apply=True)
        with patch.object(install.install_recovery, "pending", return_value=True):
            self.assertTrue(self.command(mode="continue")["pending_update"])
            with self.assertRaises(ValueError):
                self.command(mode="continue", apply=True)
        write = install.install_recovery._write
        def interrupted(path, *args, **kwargs):
            if path == self.file:
                raise OSError("interrupted")
            write(path, *args, **kwargs)
        with patch.object(install.install_recovery, "_write", side_effect=interrupted), self.assertRaises(OSError):
            self.command(mode="lazy", apply=True)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertFalse((self.root/policy.RECORD).exists())
        after, rows, _ = policy.preview(self.entry, [], mode="open")
        prepared = policy.record(rows, pending="change")
        self.assertFalse(policy.history(prepared, self.entry))
        self.assertEqual(policy.history(prepared, after), rows)
        def edit(path, *args, **kwargs):
            if path == self.file:
                self.file.write_bytes(before+b"\n")
            write(path, *args, **kwargs)
        with patch.object(install.install_recovery, "_write", side_effect=edit), self.assertRaises(ValueError):
            self.command(mode="lazy", apply=True)
        self.assertEqual(self.file.read_bytes(), before+b"\n")

    def test_concurrent_previews_cannot_overwrite_each_other(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        ready = Barrier(2)
        preview = policy.preview
        def rendezvous(*args, **kwargs):
            result = preview(*args, **kwargs)
            ready.wait(timeout=10)
            return result
        with patch.object(policy, "preview", side_effect=rendezvous), ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.command, mode=mode, apply=True) for mode in ("open", "continue")]
            self.assertEqual(sum(isinstance(job.exception(), ValueError) for job in jobs), 1)
            self.assertTrue(next(j.result()["applied"] for j in jobs if not j.exception()))
        self.assertEqual(len(policy.local_status(self.root)["eager"]), 1)
        self.assertEqual(self.command(undo=True, apply=True)["after"]["mode"], "recommended")

    def test_user_edits_do_not_redirect_undo_to_an_older_change(self):
        self.command(mode="lazy", apply=True)
        before = self.file.read_bytes()
        self.command(enable="list_dsh_models", apply=True)
        self.file.write_bytes(before)
        preview = self.command(undo=True)
        self.assertEqual(preview["changed"], [])
        self.assertEqual(preview["conflicts"], ["list_dsh_models"])
        self.assertFalse(self.command(undo=True, apply=True)["reload_required"])
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(self.command(undo=True)["after"]["mode"], "recommended")

    def test_post_replace_interruption_recovers_change_and_undo(self):
        write = install.install_recovery._write
        def interrupted(path, *args, **kwargs):
            if path.name == policy.RECORD and b'"pending"' not in args[0]:
                raise OSError("stop after config replacement")
            write(path, *args, **kwargs)
        with patch.object(install.install_recovery, "_write", side_effect=interrupted):
            with self.assertRaises(OSError):
                self.command(mode="lazy", apply=True)
            self.assertTrue(policy.local_status(self.root)["undo_available"])
            with self.assertRaises(OSError):
                self.command(undo=True, apply=True)
        result = policy.local_status(self.root)
        self.assertFalse(result["undo_available"])
        self.assertEqual(result["mode"], "recommended")

    def test_no_contacts_outside_matching_desktop(self):
        home = self.root.parent
        folder = home/".gemini/antigravity/daemon"
        folder.mkdir(parents=True)
        target = home/".gemini/config/plugins"/install.PLUGIN_NAME
        local = policy.local_status(self.root)
        with patch.object(Path, "home", return_value=home), patch.object(diagnostics.http.client, "HTTPConnection") as conn:
            self.assertEqual(diagnostics.check_host(target, local)["status"], "host_unknown")
            self.assertEqual(diagnostics.check_host(target, local, home/"missing")["status"], "workspace_unknown")
            tokens = {port: secrets.token_hex(16) for port in (3201, 3202)}
            for port, token in tokens.items():
                (folder/f"hub_{port}.json").write_text(json.dumps(dict(httpPort=port, pid=os.getpid(),
                    csrfToken=token, subclientType="hub")))
            self.assertEqual(diagnostics.check_host(target, local)["status"], "host_unknown")
            conn.assert_not_called()
            (folder/"hub_3202.json").unlink()
            (folder/"hub_3203.json").write_bytes(b'{"truncated":')
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"states":[dict(spec=dict(serverName=SERVER, configPath="/other"))]}).encode()
            self.assertEqual(diagnostics.check_host(target, local), {"status": "registration_unknown"})
            self.assertEqual(conn.return_value.request.call_count, 1)
            headers = conn.return_value.request.call_args.args[3]
            self.assertEqual(headers["X-Antigravity-Csrf-Token"], tokens[3201])
            self.assertEqual(headers["X-Codeium-Csrf-Token"], tokens[3201])
            response.status = 404
            self.assertEqual(diagnostics.check_host(target, local), {"status": "host_unknown"})
            conn.side_effect = TimeoutError(tokens[3201])
            self.assertEqual(diagnostics.check_host(target, local), {"status": "host_unknown"})

    def test_doctor_reports_broken_config_and_expands_home(self):
        self.file.write_bytes(b'{"mcpServers":')
        home = self.root.parent
        args = argparse.Namespace(target_dir=Path("~") / self.root.name, python=None, host=True, workspace=Path("~"))
        result = {"codex": {"path": ""}, "dsh": {"path": ""}}
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)), \
                patch.object(install, "discover_python", return_value=None), \
                patch.object(install, "executor_report", return_value=result) as report, \
                patch.object(diagnostics, "check_host", return_value={}) as check:
            status = install.doctor(args)
        self.assertTrue(status["installed"])
        self.assertEqual(status["tool_loading"]["status"], "invalid")
        self.assertEqual(report.call_args.args[:2], (self.root, {}))
        self.assertEqual(check.call_args.args[2], home)

    def test_host_normalizes_home_but_rejects_redirected_registration(self):
        home = self.root.parent
        alias = home / "alias"
        alias.mkdir()
        profile = alias / ".."
        target = home / ".gemini/config/plugins" / install.PLUGIN_NAME
        daemon = home / ".gemini/antigravity/daemon"
        daemon.mkdir(parents=True)
        (daemon/"hub_3250.json").write_text(json.dumps(dict(httpPort=3250, pid=os.getpid(),
            csrfToken=secrets.token_hex(16), subclientType="hub")))
        local = policy.local_status(self.root)
        with patch.object(Path, "home", return_value=profile), patch.object(diagnostics.http.client, "HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            config = profile / target.relative_to(home) / "mcp_config.json"
            response.read.return_value = json.dumps({"states": [dict(spec=dict(
                serverName=SERVER, configPath=str(config)))]}).encode()
            self.assertEqual(diagnostics.check_host(target, local)["status"], "not_ready")
            response.read.return_value = json.dumps({"states": [dict(spec=dict(
                serverName=SERVER, configPath=str(target/"elsewhere/../mcp_config.json")))]}).encode()
            self.assertEqual(diagnostics.check_host(target, local)["status"], "registration_unknown")

    def test_malformed_or_foreign_config_untouched(self):
        for raw in (b'null', b'{"a":1,"a":1}', b'{"mcpServers":{"monitor":{"url":"test"}}}',
                    b'{"mcpServers":{"monitor":{"args":["bad"]}}}', b'{"mcpServers":{}}',
                    self.file.read_bytes().replace(b'true', b'"true"'), b'{"x":NaN}'):
            self.file.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.command(mode="open", apply=True)
            self.assertEqual(self.file.read_bytes(), raw)
            self.assertEqual(policy.local_status(self.root)["status"], "invalid")
        with self.assertRaises(ValueError):
            policy.preview(self.entry, [], enable="approve_dsh_action")
        with self.assertRaises(ValueError):
            policy.history(b'{"format":1,"undo":[{"kind":"change","edits":{"private":{}}}]}', self.entry)

    def test_only_the_named_server_counts(self):
        local = policy.local_status(self.root)
        state = dict(spec=dict(serverName=SERVER, toolConfig=self.entry["tools"]), status="MCP_SERVER_STATUS_READY",
                     tools=[dict(name=n) for n in policy.MODEL_TOOLS])
        def group(names, service=SERVER):
            return dict(groups=[dict(type="TOKEN_TYPE_MCP_TOOLS", children=[dict(name=service,
                        children=[dict(name=n, numTokens=1000) for n in names])])])
        budget = dict(customizationTokenBase=group(policy.MODEL_TOOLS), customizationBudget=20000,
                      remainingBudget=-1, truncatedCustomizationTokenBase=group(policy.CORE, "elsewhere"))
        def check():
            return diagnostics.analyze(local, {"states": [state]}, budget)
        self.assertEqual(check()["status"], "not_truncated")
        budget["truncatedCustomizationTokenBase"] = group(policy.CORE)
        self.assertEqual(check()["suggestion"], "lazy")
        budget["remainingBudget"] = -10000
        self.assertEqual(check()["suggestion"], "free_budget")
        del budget["truncatedCustomizationTokenBase"]
        self.assertEqual(check()["status"], "budget_unknown")
        state["spec"]["toolConfig"][policy.OPEN]["eager"] = False
        self.assertEqual(check()["status"], "reload_required")
        state["spec"]["disabledTools"] = [policy.OPEN]
        self.assertEqual(check()["status"], "disabled")
        state["toolErrors"] = ["sensitive"]
        self.assertEqual(check(), {"status": "not_ready", "tool_errors": 1})
        with patch.object(diagnostics.http.client, "HTTPConnection") as conn:
            self.assertEqual(diagnostics.check_host(self.root, local)["status"], "profile_unknown")
            conn.assert_not_called()


class OnDemand(unittest.TestCase):
    def setUp(self):
        self.bind = runpy.run_path(str(PLUGIN/"scripts/conversation.py"))["bind"]

    def event(self, tool, payload, **extra):
        args = dict(ServerName=SERVER, ToolName=tool, Arguments=payload)
        args.update(extra)
        return dict(conversationId="room", toolCall=dict(name="call_mcp_tool", args=args))

    def test_installed_hook_and_dispatch_without_cache_and_during_upgrade(self):
        import server
        import followup_hook
        from mcp.types import CallToolResult
        name = "open_codex_monitor"
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.dict(os.environ, CODEX_HOME=tmp, DSH_HOME=tmp), patch.object(sys, "path", list(sys.path)), \
                patch.dict(sys.path_importer_cache), redirect_stderr(io.StringIO()):
            root = Path(tmp) / ".gemini/config/plugins" / install.PLUGIN_NAME
            shutil.copytree(PLUGIN, root, ignore=shutil.ignore_patterns("__pycache__"))
            (root/"mcp_config.json").write_text(json.dumps({"mcpServers": {"monitor": old()}}))
            bind = runpy.run_path(str(root/"scripts/conversation.py"))["bind"]
            cache = Path(tmp) / ".gemini/antigravity/mcp" / SERVER / (name+".json")
            cache.parent.mkdir(parents=True)
            fields = dict(prompt="task", dispatch_id="job", followup_mode="timer")
            with patch.object(followup_hook, "ROOT", root), \
                    patch.object(server, "_route_result", return_value=CallToolResult(content=[])) as submit:
                for props in (None, {}, {"followup_mode": {}}):
                    if props is not None:
                        cache.write_text(json.dumps({"parameters": {"properties": props}}))
                    for lazy in (False, True):
                        event = self.event(name, fields) if lazy else dict(
                            conversationId="room", toolCall=dict(name=name, args=fields))
                        result = bind(event)
                        self.assertEqual(result["decision"], "allow")
                        args = event["toolCall"]["args"] | result["overwrite"]
                        payload = args["Arguments"] if lazy else args
                        self.assertEqual("monitor_upgrade_followup" in payload, props == {})
                        before = submit.call_count
                        asyncio.run(server.mcp.call_tool(name, payload))
                        self.assertEqual(submit.call_count, before+1)
                for bad in (dict(fields, extra={}), dict(fields, monitor_upgrade_followup="timer"),
                            {"Arguments": dict(fields, monitor_upgrade_followup={})}):
                    rejected = asyncio.run(server.mcp.call_tool(name, bad))
                    self.assertTrue(rejected.model_dump(by_alias=True)["isError"])
                self.assertEqual(submit.call_count, 6)

    def test_invalid_alerts_deny_before_grant(self):
        import event_followup
        import followup_hook
        with patch.object(followup_hook, "use_server_home"), \
                patch.object(event_followup, "host_state", return_value=("running", PLUGIN)), \
                patch("dsh_alerts.issue") as issue, redirect_stderr(io.StringIO()):
            for field in ("notify_mode", "receipt_policy"):
                for name in ("open_codex_monitor", "continue_monitor_dispatch"):
                    raw = json.dumps({field: "invalid"})
                    for event in (self.event(name, raw), dict(conversationId="room",
                            toolCall=dict(name=name, args={"Arguments": raw}))):
                        event["artifactDirectoryPath"] = str(PLUGIN)
                        self.assertEqual(self.bind(event)["decision"], "deny")
            issue.assert_not_called()

    def test_host_rejection_precedes_hook_and_does_not_replay_siblings(self):
        from jsonschema import Draft202012Validator, ValidationError
        from unittest.mock import Mock
        from mcp.types import CallToolResult, TextContent
        import server
        hook = Mock(wraps=self.bind)
        host = Draft202012Validator({"type": "object", "required": ["Arguments"],
                                    "properties": {"Arguments": {"type": "object"}}})
        async def lookup(**fields):
            seen.append(fields["conversation_id"])
            return CallToolResult(content=[TextContent(type="text", text="ok")])
        def submit(payload):
            event = self.event("list_dsh_models", payload)
            args = event["toolCall"]["args"]
            host.validate(args)
            bound = hook(event)
            self.assertEqual(bound["decision"], "allow")
            value = bound.get("overwrite", args)["Arguments"]
            return asyncio.run(server.mcp.call_tool("list_dsh_models", value))
        seen = []
        with patch.object(server.mcp._tool_manager.get_tool("list_dsh_models"), "fn", lookup):
            with self.assertRaises(ValidationError):
                submit("{}")
            hook.assert_not_called()
            self.assertEqual(seen, [])
            submit(dict(cwd="/sibling"))
            # Supply a single corrected invocation as the client. Monitor never
            # schedules this retry itself or resends the successful sibling.
            submit(json.loads("{}"))
            self.assertEqual(hook.call_count, 2)
            self.assertEqual(seen, ["room", "room"])

    def test_invalid_wrappers_do_not_attest(self):
        with patch("dsh_notices.attest") as notify, patch("dsh_approvals.attest") as vote, redirect_stderr(io.StringIO()):
            for n in policy.MODEL_TOOLS:
                for bad in (None, "", [], "null", "[]", '{"x":1,"x":2}', json.dumps('"{}"'),
                            {"Arguments": {}}, {"toolSummary": "text"}, {"origin": "panel"},
                            {"run_token": "T"}, {"all_history": True}, {"proof": "fake"}):
                    self.assertEqual(self.bind(self.event(n, bad))["decision"], "deny")
                self.assertEqual(self.bind(self.event(n, {}, cwd="mixed"))["decision"], "deny")
                self.assertEqual(self.bind(dict(self.event(n, {}), conversationId=""))["decision"], "deny")
            self.assertEqual(self.bind(self.event("get_dispatch_status", "{}", ServerName="other")), {"decision": "allow"})
            self.assertEqual(self.bind(self.event("approve_dsh_action", {}))["decision"], "deny")
            notify.assert_not_called()
            vote.assert_not_called()

    def test_sdk_invokes_each_handler_once_with_matching_fields(self):
        from mcp.types import CallToolResult, TextContent
        import server
        import dsh_approvals
        cases = {
            "open_codex_monitor_batch": (dict(batch_id="b", tasks=[dict(dispatch_id="d",prompt="hello")]), dict(followup_mode="auto")),
            "get_dispatch_status": (dict(dispatch_id="d"), dict(final_message_offset=0, final_message_limit=200, include_schedule_control=True)),
            "list_codex_models": ({}, dict(cwd="/test")),
            "list_dsh_models": ({}, dict(cwd="/test")),
            "list_dsh_workspaces": ({}, dict(cwd="/test")),
            "list_codex_sessions": (dict(cwd="/test"), dict(limit=3, offset=1)),
            "list_dsh_sessions": ({}, dict(cwd="/test", limit=3, offset=1, all_projects=True)),
            "read_session": (dict(session_ids=["session-a"]), dict(executor="dsh", limit=3)),
            "set_monitor_executor": (dict(executor="dsh"), dict(cwd="/test")),
            "steer_monitor_dispatch": (dict(dispatch_id="d", message='中文\n{"a":1}'), dict(steer_id="stable", delivery_mode="queue", fallback="fail")),
            "reply_to_monitor_question": (dict(dispatch_id="d", question_id="q", reply_id="r", answers={"a":[1,False,None,"中文"]}),
                                          dict(attempt_id="a", expected_question_revision=2, delegation_nonce="f"*32)),
            "cancel_monitor_dispatch": (dict(dispatch_id="d"), dict(scope="pause_and_stop", plan_ids=["plan"], operation_id="op",
                                                                     reason="{}", expected_control_revision="r")),
            "manage_dsh_workspace": (dict(operation="switch"), dict(target="p", cwd="/test", previous="原名", sync=False)),
            "notify_conversation": (dict(target="other", message="hello"), dict(related="a"*32, delivery="record", dedupe_key="k")),
            "respond_to_dsh_delegation": (dict(nonce="f"*32, decision="hand_back", reason='"quoted text"'), {}),
        }
        self.assertEqual(set(cases), set(policy.MODEL_TOOLS)-set(policy.CORE))
        async def exercise():
            published = await server.mcp.list_tools()
            self.assertEqual(len(published), 49)
            app_only = {t.name for t in published if (t.model_dump(by_alias=True).get("_meta") or {})
                        .get("ui", {}).get("visibility") == ["app"]}
            self.assertEqual(len(app_only), 32)
            self.assertEqual({t.name for t in published} - app_only, set(policy.MODEL_TOOLS))
            for name, (minimal, extra) in cases.items():
                tool = server.mcp._tool_manager.get_tool(name)
                seen = []
                def record(**kwargs):
                    seen.append(kwargs)
                    return CallToolResult(content=[TextContent(type="text", text="received")])
                async def async_record(**kwargs):
                    return record(**kwargs)
                with patch.object(tool, "fn", async_record if tool.is_async else record):
                    for fields in (minimal, dict(minimal, **extra)):
                        expected = fields.copy()
                        if name in mcp_input.SCOPED_TOOLS:
                            expected["conversation_id"] = "room"
                        if name in ("notify_conversation","read_session"):
                            expected["proof"] = "verified"
                        for shape in (fields, json.dumps(fields), json.dumps(json.dumps(fields))):
                            event = self.event(name, shape)
                            result = self.bind(event)
                            self.assertEqual(result["decision"], "allow", name)
                            value = result.get("overwrite", {}).get("Arguments", shape)
                            self.assertEqual(value, expected, name)
                            if name == "respond_to_dsh_delegation":
                                self.assertEqual(dsh_approvals.tool_arguments(event["toolCall"]), expected)
                            for args in (value, {"Arguments": value}):
                                seen.clear()
                                receipt = await server.mcp.call_tool(name, args)
                                self.assertEqual(len(seen), 1, (name, receipt))
                                self.assertEqual({k:seen[0][k] for k in expected}, expected, name)
                                self.assertIn("received", str(receipt))
                    seen.clear()
                    for bad in (dict(minimal, unexpected=1), dict(minimal, Arguments={}, cwd="/mixed"), {"Arguments": {"Arguments": {}}}):
                        self.assertIn("Invalid Monitor fields", str(await server.mcp.call_tool(name, bad)))
                    if tool.parameters.get("required"):
                        self.assertIn("Invalid Monitor fields", str(await server.mcp.call_tool(name, {})))
                    for forged in (dict(origin="panel"), dict(all_history=True), dict(run_token="forged")):
                        args = {"Arguments": dict(minimal, **forged)}
                        self.assertIn("Invalid Monitor fields", str(await server.mcp.call_tool(name, args)))
                    self.assertFalse(seen)
        with patch("session_cursor.attest", return_value="verified"), patch("dsh_notices.attest", return_value="verified"), patch("dsh_approvals.attest", return_value=True), \
                patch("dsh_answers.attest", return_value=True), patch("mcp_input.diagnostic"):
            asyncio.run(exercise())
