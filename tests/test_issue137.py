"""Compatibility and first-call guardrails for the two eager Monitor tools."""
import asyncio
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import mcp_input


class DispatchDeclarations(unittest.TestCase):
    def test_only_known_generated_labels_are_omitted(self):
        raw = dict(title="Panel override", properties={
            "mode": dict(title="Access level", type="string"),
            "extra_key": dict(title="Extra Key", type="string"),
            "dispatch_id": dict(title="Dispatch Id", type="string"),
        })
        original = copy.deepcopy(raw)
        public = mcp_input.native_schema(raw, "open_codex_monitor")
        self.assertEqual(public["title"], raw["title"])
        self.assertNotIn("title", public["properties"]["dispatch_id"])
        for name in ("mode", "extra_key"):
            self.assertEqual(public["properties"][name], raw["properties"][name])
        self.assertEqual(raw, original)
        for name in set(mcp_input.MODEL_TOOLS) - {"open_codex_monitor", "continue_monitor_dispatch"}:
            self.assertEqual(mcp_input.native_schema(raw, name), mcp_input.native_schema(raw))

    def test_dispatch_fields_and_cache_budget(self):
        import server
        manager = server.mcp._tool_manager
        names = {"open_codex_monitor": 23, "continue_monitor_dispatch": 17}
        original = {n: copy.deepcopy(manager.get_tool(n).parameters) for n in names}

        def declarations():
            return {t.name: t.model_dump(by_alias=True, exclude_none=True)
                    for t in asyncio.run(server.mcp.list_tools())}

        tools = declarations()
        self.assertEqual(tools, declarations())
        for name, count in names.items():
            with self.subTest(name=name):
                self.assertEqual(original[name], manager.get_tool(name).parameters)
                tool = tools[name]
                schema = tool["inputSchema"]
                fields = schema["properties"]
                self.assertEqual(len(original[name]["properties"]), count)
                self.assertEqual(list(fields), [*original[name]["properties"], "toolSummary", "Arguments"])
                self.assertTrue(all(f["description"].strip() for f in fields.values()))
                self.assertNotIn("title", schema)
                self.assertTrue(all("title" not in f for f in fields.values()))
                cache = dict(name=name, description=tool["description"], parameters=schema)
                size = len(json.dumps(cache, separators=(",", ":"), ensure_ascii=False).encode())
                # Project target, not a universal host limit.
                self.assertLessEqual(size, 2800)
                self.assertIn("fresh", tool["description"].lower())
                self.assertIn("never nest", fields["Arguments"]["description"].lower())
                self.assertIn("consent", fields["notify_mode"]["description"])
                if name == "open_codex_monitor":
                    for word in ("omit prompt", "followup_mode", "set_monitor_executor", "stop on failure"):
                        self.assertIn(word, tool["description"].lower())
                    self.assertIn("read-only", fields["mode"]["description"])
                    self.assertIn("never resend", fields["dispatch_id"]["description"].lower())
                else:
                    for word in ("finished", "steer_monitor_dispatch", "reply_to_monitor_question",
                                 "never resend", "waiting"):
                        self.assertIn(word, tool["description"].lower())
                    self.assertIn("inherit", fields["mode"]["description"])
                    self.assertIn("authorization", fields["mode"]["description"])
                    self.assertEqual(schema["anyOf"], [{"required": ["parent_dispatch_id", "reply"]},
                                                       {"required": ["Arguments"]}])
