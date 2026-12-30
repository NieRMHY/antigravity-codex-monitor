from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import runpy
import secrets
import subprocess
import shutil
import sqlite3
import time
import unittest

from test_issue133 import Sample, query, write, codex, message, dsh, routing, C, D
import session_events
import session_peers
import tool_loading

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"


class Access(Sample):
    def test_workspace_setting_is_panel_only(self):
        bind = runpy.run_path(str(PLUGIN / "scripts/conversation.py"))["bind"]
        args = dict(conversation_id="a", workspace_mode="worktree", parallel_writes=True)
        for call in (dict(name="save_workspace_mode", args=args),
                     dict(name="call_mcp_tool", args=dict(ServerName="monitor", ToolName="save_workspace_mode",
                                                         Arguments=args))):
            self.assertEqual(bind(dict(toolCall=call, conversationId="a"), "monitor")["decision"], "deny")

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_live_sdk_projects_only_explicit_public_summaries(self):
        script = r"""
          import { control } from './dsh-management.mjs';
          import assert from 'node:assert/strict';
          const message = {content:[
            {type:'text',text:'reply'},
            {type:'thinking',text:'private'},
            {type:'thinking_summary',text:'private'},
            {type:'thinking_summary',text:'private',hidden:true,user_visible:true},
            {type:'reasoning_summary',visibility:'public',text:'published'}]};
          const event = {type:'assistant/message',seq:1,data:{message}};
          const header = {id:'session-d',origin:'root',cwd:process.cwd()};
          const ctx = {get:()=>({observeSession:async()=>({header,events:[event,{...event,seq:2,hidden:true}]})})};
          for(const summaries of [false,true]){
            const out=await control(ctx,{action:'sessionEvents',sessions:[header.id],summaries});
            assert.deepEqual(out.errors,[]);
            const rows=out.streams[header.id].events;
            assert.equal(JSON.stringify(rows).includes('private'),false);
            assert.equal(rows[0].data.message.content.length,summaries?2:1);
            assert.equal(rows[1].data.message.content.length,1);
            if(summaries) assert.equal(rows[0].data.message.content[1].text,'published');
          }
        """
        subprocess.run(["node", "--input-type=module", "-e", script], cwd=PLUGIN/"scripts", check=True, timeout=15)

    def test_proof_is_one_use_and_bound_to_target(self):
        bind = runpy.run_path(str(PLUGIN / "scripts/conversation.py"))["bind"]
        name = PLUGIN.name + "_monitor"
        folder = self.a.parents[2]
        con = sqlite3.connect(folder.parent.parent / "conversation_summaries.db")
        con.execute("CREATE TABLE conversation_summaries(conversation_id,status)")
        con.execute("INSERT INTO conversation_summaries VALUES('a','running')")
        con.commit()
        con.close()
        fields = {"conversation_id": "b", "executor": "dsh"}
        event = dict(
            conversationId="a",
            artifactDirectoryPath=str(folder),
            toolCall=dict(name="read_session", args=fields),
        )
        result = bind(event, name)
        self.assertEqual(result["decision"], "allow")
        self.assertEqual(set(result["overwrite"]), {"proof"})
        proof = result["overwrite"]["proof"]
        self.assertEqual(query.read({"executor": "dsh"}, proof=proof)["error"], "host_binding_required")
        self.assertEqual(query.read(fields, proof=proof)["error"], "host_binding_required")
        args = dict(fields, **bind(event, name)["overwrite"])
        self.assertEqual(query.read(fields, proof=args["proof"])["sessions"], [])
        event["toolCall"] = dict(name="control_session_access", args={"scope": "all"})
        self.assertEqual(bind(event, name)["decision"], "deny")
        event["toolCall"] = dict(name="read_session", args=args)
        self.assertEqual(bind(event, name)["decision"], "deny")
        self.assertEqual(query.read({})["error"], "host_binding_required")

    def test_settings_and_legacy_migration(self):
        for disabled in (False, True):
            config = dict(
                tools={"read_dsh_session": {"eager": True, "background": "off"}},
                enabledTools=["open_codex_monitor", "read_dsh_session"],
                disabledTools=["read_dsh_session"] if disabled else [],
            )
            tool_loading.defaults(config)
            self.assertNotIn("read_dsh_session", str(config))
            self.assertIn("read_session", tool_loading.summary(config)["disabled" if disabled else "eager"])
            self.assertEqual(config["tools"]["read_session"]["background"], "off")
        row = dict(kind="change", edits={"read_dsh_session": dict(was=False, now=True, created=False)})
        rows = tool_loading.history(tool_loading.record([row]), config)
        self.assertIn("read_session", rows[0]["edits"])
        self.grant(target="worker", scope="off")
        self.assertEqual(query.read({}, dispatch="c", attempt="attempt-c")["error"], "permission_denied")
        self.assertTrue(self.ask()["sessions"])

    def test_failed_source_and_concurrency(self):
        write(self.c, message("safe"), mode="a")
        with self.d.open("ab") as out:
            out.write(b"{corrupt}\n")

        def counts():
            with routing.connection() as db:
                return {
                    n: db.execute(f"SELECT count(*) FROM {n}").fetchone()[0]
                    for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }

        before = counts()
        with ThreadPoolExecutor(max_workers=8) as pool:
            pages = list(pool.map(lambda _: self.ask(), range(8)))
        self.assertEqual(len({p["next_cursor"] for p in pages}), 8)
        for p in pages:
            self.assertTrue(p["partial"])
            self.assertIn("safe", str(p))
            self.assertIn("source_unavailable", str(p))
        self.assertEqual(counts(), before)
        self.assertEqual(query.read({}, owner="a", cancelled=lambda: True)["error"], "cancelled")

    def test_worker_envelope_and_attempt(self):
        self.assertEqual(query.read({}, dispatch="d", attempt="stale")["error"], "inactive_source")
        path = self.root / ("read-in-" + "a" * 32 + ".json")
        now = int(time.time() * 1000)
        for attempt, expiry in (("wrong", now + 5000), ("attempt-d", now - 1), ("attempt-d", now + 5000)):
            entry = dict(attempt=attempt, expires=expiry, sid=D, call="call", args=dict(exclude_self=True))
            path.write_text(json.dumps(entry))
            session_peers._reply(path, "d", "attempt-d", D)
            out = path.with_name(path.name.replace("in-", "out-"))
            if attempt != "attempt-d" or expiry < now:
                self.assertFalse(out.exists())
        reply = json.loads(out.read_bytes())
        self.assertEqual(reply["call"], "call")
        self.assertNotIn(D, str(reply["page"]))
        self.assertIn(C, str(reply["page"]))
        self.assertFalse(path.exists())

    def test_scope_by_turn_and_branch(self):
        self.job("foreign", C, owner="other")
        write(
            self.c,
            message("mine"),
            dict(type="turn_context", payload=dict(turn_id="turn-foreign")),
            message("hidden-other"),
            mode="a",
        )
        self.assertIn("mine", str(self.ask()))
        self.assertNotIn("hidden-other", str(self.ask()))
        self.assertEqual(self.ask(include_subagents=True)["error"], "permission_denied")
        self.grant(scope="all")
        self.assertNotIn("hidden-other", str(self.ask(session_ids=["c"])))
        self.assertIn("hidden-other", str(self.ask()))
        child = "session-child"
        write(self.d, dsh("subagent/catalog", 3, childId=child, childCreatedAt=123), mode="a")
        target = self.d.parent.parent / child / "session.v4.jsonl"
        h = dict(
            type="session", id=child, parentSession=D, createdAt=123, origin="subagent", cwd=str(self.root)
        )
        body = dsh("assistant/message", 4, message=dict(content=[dict(type="text", text="child-answer")]))
        write(target, h, body)
        self.assertNotIn("child-answer", str(self.ask(active_only=False)))
        self.assertIn("child-answer", str(self.ask(include_subagents=True)))
        write(target, dict(h, parentSession="foreign"), body)
        self.assertNotIn("child-answer", str(self.ask(include_subagents=True)))

    def test_archives_compression_secrets_and_new_sources(self):
        zstd = session_events.run_models.zstd
        if not zstd:
            self.skipTest("zstd unavailable")
        self.grant(scope="all")
        other = "bbbbbbbb-1234-1234-1234-123456789abc"
        path = self.root / "codex/archived_sessions" / f"rollout-history-{other}.jsonl.zst"
        path.parent.mkdir(parents=True)
        api_value, bearer = secrets.token_hex(16), secrets.token_hex(16)
        samples = {label: secrets.token_hex(16) for label in ("PRIVATE KEY", "RSA PRIVATE KEY")}
        pem = "\n".join(f"-----BEGIN {label}-----\n{body}\n-----END {label}-----"
                        for label, body in samples.items())
        with zstd.open(path, "wb") as f:
            for e in [
                dict(type="session_meta", payload=dict(id=other, cwd=str(self.root))),
                message("archived"),
                codex(
                    "function_call",
                    name="run",
                    call_id="v",
                    arguments=json.dumps(
                        dict(api_key=api_value, description=f"Authorization: Bearer {bearer}")
                    ),
                ),
                codex(
                    "function_call_output",
                    call_id="v",
                    output=pem,
                ),
            ]:
                f.write(json.dumps(e).encode() + b"\n")
        p = self.ask(active_only=False, detail="full", session_ids=[other])
        self.assertIn("archived", str(p))
        for value in (api_value, bearer, *samples.values()):
            self.assertNotIn(value, str(p))
        page = self.ask(executor="codex")
        with zstd.open(Path(str(self.c) + ".zst"), "wb") as f:
            f.write(self.c.read_bytes())
        self.c.unlink()
        self.assertFalse(self.events(self.ask(executor="codex", cursor=page["next_cursor"])))
        self.assertEqual(self.ask(executor="codex", seq=1)["error"], "ambiguous_seq")
