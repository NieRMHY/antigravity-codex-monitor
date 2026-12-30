"""Small public log fixtures. The fixture profile is never the user's home."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import routing
import run_models
import session_query as query
import session_cursor as cursor

C = "aaaaaaaa-1234-1234-1234-123456789abc"
D = "session-d"
BASE = 1700000000000


def write(path, *rows, mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")


def codex(kind, **fields):
    return dict(type="response_item", timestamp="2023-11-14T22:13:20Z", payload=dict(type=kind, **fields))


def message(text):
    return codex("message", role="assistant", content=[dict(type="output_text", text=text)])


def dsh(kind, seq, **data):
    return dict(type=kind, seq=seq, time=BASE - 1000, data=data)


class Sample(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = p = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(
            patch.dict(
                os.environ,
                HOME=str(p),
                USERPROFILE=str(p),
                CODEX_HOME=str(p / "codex"),
                DSH_HOME=str(p / "dsh"),
            )
        )
        self.c = p / "codex/sessions/2026/12" / f"rollout-abc-{C}.jsonl"
        self.d = p / "dsh/sessions/p" / D / "session.v4.jsonl"
        self.a = run_models.transcript_paths("a")[0]
        self.job("c", C)
        self.job("d", D, "dsh")
        write(
            self.a,
            dict(type="USER_INPUT", content="question"),
            dict(type="SYSTEM_MESSAGE", content="hidden"),
            dict(
                type="PLANNER_RESPONSE",
                content="answer",
                tool_calls=[
                    dict(
                        id="t",
                        name="call_mcp_tool",
                        args=dict(ToolName="inspect", Arguments='{"cmd":"git status"}'),
                    )
                ],
            ),
            dict(type="MCP_TOOL", tool_result=dict(call_id="t", output="ok")),
        )
        write(
            self.c,
            dict(type="session_meta", payload=dict(id=C, cwd=str(p))),
            dict(type="turn_context", payload=dict(turn_id="turn-c")),
        )
        write(
            self.d,
            dict(type="session", id=D, cwd=str(p)),
            dsh("turn/start", 1),
            dsh("tool/call", 2, callId="test", name="shell", arguments=dict(command="echo ok")),
        )
        stack.enter_context(patch("session_events.live", return_value={}))
        self.maxDiff = 500

    def job(self, did, sid, executor="codex", owner="a", parent=None, status="running", **trace):
        with routing.connection(True) as db:
            db.execute(
                """INSERT INTO jobs (id,conversation,prompt,cwd,mode,effort,resume,executor,status,
                created,started,updated,trace,native_session_id,native_turn_id,attempt_id,parent_dispatch_id)
                VALUES (?,?, 'test',?,'read-only','','',?,?,?,?,?,?,?,?,?,?)""",
                (
                    did,
                    owner,
                    str(self.root),
                    executor,
                    status,
                    BASE - 2000,
                    BASE - 2000,
                    BASE,
                    json.dumps(trace),
                    sid,
                    "turn-" + did if executor == "codex" else None,
                    "attempt-" + did,
                    parent,
                ),
            )

    def ask(self, **args):
        return query.read(args, owner="a")

    def grant(self, target="host", scope="chat", **extra):
        return cursor.settings(dict(target=target, scope=scope, full=True, children=True, **extra))

    def events(self, page):
        return [e for s in page["sessions"] for e in s["events"]]


class Queries(Sample):
    def test_three_sources_and_redaction(self):
        write(
            self.c,
            message("visible"),
            codex("reasoning", encrypted_content="hidden", summary=["hidden"]),
            codex("function_call", call_id="id", name="shell", arguments='{"cmd":"echo token=hidden"}'),
            codex(
                "function_call_output",
                call_id="id",
                output="Process exited with code 1\nOutput:\npassword=hidden",
            ),
            mode="a",
        )
        page = self.ask()
        self.assertEqual({s["executor"] for s in page["sessions"]}, {"antigravity", "codex", "dsh"})
        self.assertNotIn("hidden", str(page))
        self.assertIn("visible", str(page))
        self.assertIn("git status", str(page))
        self.assertEqual(
            [e["status"] for e in self.events(page) if e.get("call_id") == "id"], ["running", "failed"]
        )
        self.assertEqual(len(self.events(self.ask(detail="messages"))), 3)
        self.assertEqual(self.ask(detail="full")["error"], "permission_denied")
        self.assertIn("thinking_unsupported", self.ask(include_thinking=True)["warnings"])

    def test_only_public_summaries_are_opt_in_and_incremental(self):
        write(self.c, codex("reasoning", encrypted_content="hidden", content=[{"text": "hidden"}],
              summary=[dict(type="summary_text", text="Reviewing results"),
                       dict(type="summary_text", visibility="private", text="hidden"),
                       dict(type="reasoning_text", text="hidden")]),
              codex("reasoning", channel="analysis", summary=[dict(type="summary_text", text="hidden")]), mode="a")
        write(self.a, dict(type="PLANNER_RESPONSE", content=[
              dict(type="thinking_summary", user_visible=True, text="Checking files"),
              dict(type="thinking_summary", text="hidden"),
              dict(type="thinking_summary", visibility="public", text="<system>hidden"),
              dict(type="thinking", visibility="public", text="hidden")]), mode="a")
        write(self.d, dsh("assistant/message",3,message={"content":[
              dict(type="reasoning_summary", visibility="public", text="Testing token=hidden"),
              dict(type="thinking_summary", visibility="private", user_visible=True, text="hidden"),
              dict(type="thinking", text="hidden")]}), mode="a")
        self.assertNotIn("Reviewing results", str(self.ask()))
        self.assertNotIn("Checking files", str(self.ask()))
        first = self.ask(include_thinking=True, detail="messages")
        self.assertNotIn("hidden", str(first))
        self.assertNotIn("thinking_unsupported", first["warnings"])
        summaries = {s["executor"]: [e["content"] for e in s["events"] if e["type"]=="thinking_summary"]
                     for s in first["sessions"]}
        self.assertEqual(summaries, {"codex":["Reviewing results"],"antigravity":["Checking files"],
                                     "dsh":["Testing [redacted]"]})
        self.assertTrue(all(s["thinking_summary"] == "available" for s in first["sessions"]))
        self.assertFalse(self.events(self.ask(include_thinking=True,detail="messages",cursor=first["next_cursor"])))
        later = self.ask(include_thinking=True, executor="codex", since="2025-01-01T00:00:00Z")
        self.assertIn("thinking_unsupported", later["warnings"])
        self.assertEqual(later["sessions"][0]["thinking_summary"], "unsupported")

    def test_summary_cross_chat_grant_and_exclusion(self):
        self.job("cross", C, owner="b")
        write(self.c, dict(type="turn_context", payload=dict(turn_id="turn-cross")),
              codex("reasoning", summary=[dict(type="summary_text", text="Other chat")]), mode="a")
        args = dict(include_thinking=True, executor="codex",conversation_id="b")
        self.assertFalse(self.ask(**args)["sessions"])
        self.grant(scope="all")
        page = self.ask(**args)
        self.assertEqual([e["content"] for e in self.events(page)], ["Other chat"])
        self.assertNotIn("Other chat", str(self.ask(include_thinking=True,exclude_conversation_ids=["b"])))
        self.assertFalse(self.ask(**args,exclude_session_ids=[C])["sessions"])
        self.grant(scope="off")
        self.assertEqual(self.ask(**args,cursor=page["next_cursor"])["error"], "permission_denied")

    def test_filters(self):
        self.job("other", "session-other", "dsh", "b")
        self.assertFalse(self.ask(conversation_id="b")["sessions"])
        self.assertFalse(self.ask(session_ids=[C], executor="dsh")["sessions"])
        self.assertFalse(self.ask(session_ids=["c"], exclude_session_ids=[C])["sessions"])
        self.assertFalse(self.ask(exclude_conversation_ids=["a"])["sessions"])
        self.assertEqual(len(self.ask(project=str(self.root), exclude_self=True)["sessions"]), 2)
        self.assertEqual(self.ask(since="2026-01-01")["error"], "invalid_arguments")
        self.assertFalse(self.events(self.ask(since="2026-01-01T00:00:00Z")))
        self.assertEqual(self.ask(seq=1)["error"], "ambiguous_seq")
        self.assertEqual(len(self.events(self.ask(seq=1, session_ids=[D]))), 1)

    def test_history_scope_and_revoke(self):
        self.job("old", "session-old", "dsh", "b", status="completed")
        self.grant(scope="all")
        page = self.ask(conversation_id="b", active_only=False)
        self.assertEqual(page["sessions"][0]["dispatch_id"], "old")
        self.grant(scope="off")
        self.assertEqual(
            self.ask(cursor=page["next_cursor"], conversation_id="b", active_only=False)["error"],
            "permission_denied",
        )
