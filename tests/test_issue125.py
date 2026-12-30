"""Drive the app-server turn loop with in-memory JSON-RPC streams."""
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import codex_app_server as app
import routing


def changed(turn="current", revision="r1", thread="root"):
    first = {"type": "turn", "turnId": turn} if isinstance(turn, str) else turn
    return {"method": "thread/readState/changed", "params": {
        "threadId": thread, "readState": {"firstUnread": first, "revision": revision}}}


class AutoRead(unittest.TestCase):
    def exercise(self, events, *, enabled=True, resume=True, status="completed",
                 cancelled=False, legacy=False, reply=None):
        job = dict(id="job", attempt_id="attempt", cwd=".", resume="root" if resume else "",
                   mode="read-only", codex_speed="standard", effort="high", prompt="test")
        messages = []
        if legacy:
            messages.append(dict(id=1, error=dict(code=-32600, message="unknown capability")))
        n = len(messages)
        messages.extend([
            dict(id=n+1, result={}),
            dict(id=n+2, result=dict(thread=dict(id="root", projectId="project"))),
            dict(id=n+3, result=dict(turn=dict(id="current"))),
            *events,
            dict(method="turn/completed", params=dict(threadId="root", turn=dict(
                id="current", status=status, items=[dict(type="agentMessage", id="answer", text="Done.")]))),
        ])
        if reply is not None:
            messages.append(dict(id=n+4, **reply))
        child = Mock(stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(m)+"\n" for m in messages)))
        worker = Mock()
        worker.launch_model.return_value = "fixture"
        with (patch.dict(os.environ, {routing.AUTO_READ_ENV: "1" if enabled else ""}),
              patch.object(app.codex_sidebar, "project_for_start", return_value=None),
              patch.object(routing, "close_open_questions_for_attempt")):
            turn = app.Turn(child, job, {"events": []}, {}, Path("test"), None, worker)
            turn.cancelled = lambda: cancelled and bool(turn.end)
            turn.persist = turn.poll_reply = turn.poll_steer = turn.children.poll = Mock()
            self.assertEqual(turn.execute(), "aborted" if status == "interrupted" else status)
            if status == "completed":
                self.assertEqual(turn.trace["final_message"], "Done.")
        calls = [json.loads(line) for line in child.stdin.getvalue().splitlines()]
        self.assertEqual([c["params"]["capabilities"]["experimentalApi"] for c in calls
                          if c["method"] == "initialize"], [True, False] if legacy else [enabled or not resume])
        self.assertEqual([c["method"] for c in calls if c["method"].startswith("thread/") and
                          c["method"] != "thread/readState/update"], ["thread/resume" if resume else "thread/start"])
        return [c["params"] for c in calls if c["method"] == "thread/readState/update"]

    def test_only_the_owned_result_uses_its_original_revision(self):
        for resume in (False, True):
            events = [changed(thread="child", revision="foreign"), changed()]
            self.assertEqual(self.exercise(events, resume=resume, reply={"result": {}}), [
                {"threadId": "root", "expectedRevision": "r1", "operation": {"type": "read"}}])
            self.assertEqual(self.exercise(events, resume=resume, enabled=False), [])

    def test_skip_prior_manual_foreign_missing_or_invalid_receipts(self):
        for event in (changed("earlier"), changed({"type": "threadStart"}), changed(None),
                      changed(thread="other"), changed(revision=None), changed(revision=""),
                      {"method": "thread/readState/changed", "params": {"threadId": "root"}}):
            with self.subTest(event=event):
                self.assertEqual(self.exercise([event]), [])
        self.assertEqual(self.exercise([]), [])
        self.assertEqual(self.exercise([changed()], legacy=True), [])

    def test_failure_interrupt_or_cancellation_preserves_unread(self):
        for status in ("failed", "interrupted"):
            self.assertEqual(self.exercise([changed()], status=status), [])
        self.assertEqual(self.exercise([changed()], cancelled=True), [])

    def test_conflict_unsupported_and_closed_pipe_never_retry_or_change_result(self):
        conflict = dict(code=-32600, data=dict(reason="readStateConflict", readState=dict(revision="new")))
        for error in (conflict, dict(code=-32601, message="unknown method"), None):
            with self.subTest(error=error):
                writes = self.exercise([changed(), changed(revision="new")], reply={"error": error} if error else None)
                self.assertEqual([w["expectedRevision"] for w in writes], ["r1"])
