import json
from test_issue133 import Sample, write, dsh, codex, message, routing, query, D


class Pagination(Sample):
    def test_metadata_pages_finish_and_only_revisit_changed_streams(self):
        from session_cursor import digest, paginate
        for count, turns, unavailable in ((30, 95, False), (600, 1, True)):
            with self.subTest(count=count):
                args = dict(range="incremental", limit=10, max_chars=2000)
                state = dict(streams={}, order=[])

                def read(*, recovered=False):
                    streams = {}
                    for i in range(count):
                        history = [dict(dispatch_id=str(t), status="completed", turn_id="turn-identifier")
                                   for t in range(turns)]
                        streams[digest(i)] = dict(session_id=str(i), turns=history,
                                                  error="source_unavailable" if unavailable else None)
                    if recovered:
                        streams[digest(0)].update(error=None, _events=[dict(id="late", content="late")])
                    return paginate(streams, state, args, set(), lambda: None)

                first = read()
                self.assertTrue(first["has_more"])
                second = read()
                self.assertFalse(second["has_more"])
                self.assertEqual(second["partial"], unavailable)
                ids = [s["session_id"] for p in (first, second) for s in p["sessions"]]
                self.assertCountEqual(ids, map(str, range(count)))
                self.assertFalse(read()["sessions"])
                updated = read(recovered=True)
                self.assertEqual([s["session_id"] for s in updated["sessions"]], ["0"])
                self.assertEqual(updated["sessions"][0]["events"][0]["content"], "late")
                self.assertFalse(read(recovered=True)["sessions"])

    def test_late_result_resume_and_handoff(self):
        self.job("me", "session-self", "dsh")
        args = dict(exclude_parent=True, exclude_self=True, limit=100)

        def ask(did, **fields):
            return query.read({**args, **fields}, dispatch=did, attempt="attempt-" + did)

        write(self.d, dict(type="session", id=D, cwd=str(self.root)), dsh("turn/start", 1))
        write(self.c, *(message(str(i)) for i in range(100)), mode="a")
        first = ask("me")
        self.assertEqual(len(self.events(first)), 100)
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET status='completed' WHERE id IN ('me','d')")
        self.job("next", "session-new", "dsh", parent="me", handoff_from="session-self")
        write(
            self.d,
            dsh("tool/result", 2, callId="late", message=dict(content=[dict(type="text", text="late")])),
            mode="a",
        )
        second = ask("next", cursor=first["next_cursor"])
        self.assertEqual([e["call_id"] for e in self.events(second)], ["late"])
        self.assertNotIn("session-self", str(second))
        self.assertNotIn("session-new", str(second))
        self.assertEqual(self.events(ask("next", cursor=first["next_cursor"])), self.events(second))
        self.assertFalse(self.events(ask("next", cursor=second["next_cursor"])))

    def test_full_snapshot_and_per_stream(self):
        write(self.c, message("one"), message("two"), mode="a")
        args = dict(range="full", limit=1, exclude_self=True)
        p = self.ask(**args)
        self.assertTrue(p["has_more"])
        write(self.c, message("new"), mode="a")
        page = self.ask(**args, cursor=p["next_cursor"])
        self.assertNotEqual(self.events(p)[0]["id"], self.events(page)[0]["id"])
        self.assertTrue(page["has_more"])
        self.assertNotIn("new", [e["content"] for e in self.events(page)])
        rest = self.ask(**args, cursor=page["next_cursor"])
        self.assertFalse(rest["has_more"])
        self.assertIsNone(rest["next_cursor"])
        self.assertEqual(len(self.events(rest)), 1)
        other = next(s for s in p["sessions"] if s["truncated"])
        single = self.ask(**args, cursor=other["next_cursor"])
        self.assertEqual([s["session_id"] for s in single["sessions"]], [other["session_id"]])

    def test_long_redacted_response(self):
        self.grant()
        body = "测🎈" * 11000 + " token=secret-value " + "a" * 13000
        write(self.c, codex("function_call_output", call_id="big", output=body), mode="a")
        args = dict(executor="codex", max_chars=777, detail="full")
        parts = []
        for _ in range(60):
            page = self.ask(**args)
            self.assertLess(len(json.dumps(page, ensure_ascii=False).encode()), 256 * 1024)
            parts += self.events(page)
            if not page["has_more"]:
                break
            args.update(cursor=page["next_cursor"])
        self.assertEqual(len({e["id"] for e in parts}), 1)
        text = "".join(e["content"] for e in parts)
        self.assertNotIn("secret-value", text)
        self.assertTrue(text.startswith("测🎈" * 11000) and text.endswith("a" * 13000))

    def test_seq_then_cursor_and_in_place_completion(self):
        write(
            self.d,
            dsh("tool/result", 3, callId="test", message=dict(content=[dict(type="text", text="ok")])),
            mode="a",
        )
        p = self.ask(session_ids=[D], seq=1, limit=1)
        self.assertEqual(self.events(p)[0]["seq"], 2)
        p = self.ask(session_ids=[D], cursor=p["next_cursor"])
        self.assertEqual(self.events(p)[0]["seq"], 3)
        self.assertEqual(
            self.ask(session_ids=[D], seq=1, cursor=p["next_cursor"])["error"], "invalid_arguments"
        )
        records = [json.loads(raw) for raw in self.d.read_bytes().splitlines()]
        records[-1]["data"]["message"].update(isError=True, exitCode=1)
        write(self.d, *records)
        q = self.ask(session_ids=[D], cursor=p["next_cursor"])
        self.assertEqual(self.events(p)[0]["id"], self.events(q)[0]["id"])
        self.assertEqual(self.events(q)[0]["status"], "failed")

    def test_queued_to_native_and_single_cursor(self):
        self.job("queued", None, "dsh", batch_launch="queued")
        args = dict(session_ids=["queued"])
        first = self.ask(**args)["sessions"][0]
        self.assertIsNone(first["session_id"])
        with routing.connection(True) as db:
            db.execute("UPDATE jobs SET native_session_id='session-later',trace='{}' WHERE id='queued'")
        path = self.d.parent.parent / "session-later" / self.d.name
        write(
            path,
            dict(type="session", id="session-later", cwd=str(self.root)),
            dsh("turn/start", 1),
            dsh("assistant/message", 2, text="appeared"),
        )
        second = self.ask(**args, cursor=first["next_cursor"])
        self.assertEqual([e["content"] for e in self.events(second)], ["appeared"])
        self.assertFalse(self.events(self.ask(**args, cursor=second["next_cursor"])))

    def test_rewrite_half_line_and_missing_cache(self):
        write(self.c, message("old"), mode="a")
        args = dict(executor="codex")
        first = self.ask(**args)
        with self.c.open("ab") as f:
            f.write(b'{"type":')
        self.assertFalse(self.events(self.ask(**args, cursor=first["next_cursor"])))
        self.c.write_bytes(self.c.read_bytes().splitlines(keepends=True)[0])
        page = self.ask(**args, cursor=first["next_cursor"])
        self.assertIn("resync_required", str(page))
        self.assertEqual(self.ask(cursor="v1." + "1" * 48)["error"], "cursor_expired")
        self.assertEqual(self.ask(cursor=first["next_cursor"], detail="messages")["error"], "cursor_mismatch")
