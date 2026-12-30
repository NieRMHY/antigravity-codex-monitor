"""The receipt policy and the approved destination are independent choices."""
import sys
import unittest
from unittest.mock import patch
import test_audit_panel as audit
import test_session_routing as routes
import dsh_alerts
import dsh_native
import dsh_receipts
import event_followup
import routing
import server


class ReplyDestination(unittest.TestCase):
    setUp = routes.OwnershipTests.setUp
    parent = routes.OwnershipTests.parent
    job = routes.OwnershipTests.job
    turns = routes.OwnershipTests.turns
    app_project = routes.OwnershipTests.app_project

    def prepare(self, policy, executor="dsh"):
        db, _, project = self.app_project()
        sid = "session-a" if executor == "dsh" else routes.OwnershipTests.rollout(self)[0]
        self.parent("first", executor, sid)
        with routing.connection(True) as con:
            event_followup.install_schema(con)
        revision = self.turns("first")["first"]["continue_revision"]
        info = dict(session_id="session-a", cwd=str(self.cwd), workdir=str(self.cwd))
        for mock in (patch.object(event_followup, "host_state", return_value=("idle", self.root)),
                     patch.object(event_followup, "available", return_value=True),
                     patch.object(event_followup, "read_listener_record", return_value={"dsh_alerts":2}),
                     patch.object(dsh_native, "query", return_value=info),
                     patch.object(routing, "executable", return_value=sys.executable)):
            mock.start()
            self.addCleanup(mock.stop)
        self.fields = dict(parent_dispatch_id="first", dispatch_id="child", reply="continue",
                           expected_parent_revision=revision, receipt_policy=policy, ownership="switch",
                           expected_owner_revision=1)
        return db

    def grant(self, recipient="fresh"):
        return server.control_dsh_watch("chat", 0, "override", dict(self.fields, recipient=recipient)).model_dump(by_alias=True)

    def submit(self, **changes):
        return server.continue_monitor_dispatch(**dict(self.fields, **changes), conversation_id="chat", origin="panel").model_dump(by_alias=True)

    def test_confirmed_destination_and_silent_policy_survive_replay(self):
        self.prepare("silent")
        peers = server.control_dsh_watch("chat", 0, "recipients").model_dump(by_alias=True)["structuredContent"]["recipients"]
        self.assertEqual({r["id"] for r in peers}, {"fresh", "third"})
        with patch.object(dsh_receipts, "confirm") as confirm:
            self.assertFalse(self.grant()["isError"])
            self.assertIn("fresh", confirm.call_args.args[0])
            self.assertTrue(self.submit(reply="different")["isError"])
            result = self.submit()
            self.assertFalse(result["isError"], result["structuredContent"])
            receipt = result["structuredContent"]["dispatch_receipt"]
            self.assertEqual((receipt["initiated_by"], receipt["recipient"]), ("chat", "fresh"))
            self.assertTrue(self.submit()["isError"])  # consent was consumed
            self.assertFalse(self.grant()["isError"])
            self.assertTrue(self.submit()["structuredContent"]["dispatch_receipt"]["replayed"])
            self.assertFalse(self.grant("third")["isError"])
            self.assertTrue(self.submit()["isError"])
        self.assertEqual(self.launches, ["child"])
        self.assertEqual(self.job("child")["conversation"], "fresh")
        self.assertEqual(self.job("first")["conversation"], "chat")
        with routing.connection() as db:
            self.assertEqual(dsh_alerts.policy(db, "child")["policy"], "silent")
            self.assertEqual(db.execute("SELECT owner FROM event_watches WHERE dispatch='child'").fetchone()[0], "fresh")

    def test_reject_decline_stale_target_or_owner(self):
        db = self.prepare("normal")
        with patch.object(dsh_receipts, "confirm", side_effect=ValueError("declined")):
            self.assertTrue(self.grant()["isError"])
            self.assertTrue(self.submit()["isError"])
        with patch.object(dsh_receipts, "confirm"):
            self.assertTrue(self.grant("unknown")["isError"])
            self.fields["expected_owner_revision"] = 0
            self.assertFalse(self.grant()["isError"])
            self.assertTrue(self.submit()["isError"])
            self.fields["expected_owner_revision"] = 1
            self.assertFalse(self.grant()["isError"])
            db.execute("DELETE FROM conversation_summaries WHERE conversation_id='fresh'")
            db.commit()
            self.assertTrue(self.submit()["isError"])
        self.assertFalse(self.launches)
        self.assertIsNone(self.job("child"))

    def test_cross_chat_silent_keep(self):
        self.prepare("silent")
        self.fields["ownership"] = "keep"
        with patch.object(dsh_receipts, "confirm"):
            dsh_receipts.panel_action("fresh", 0, "override", self.fields)
            result = server.continue_monitor_dispatch(
                **self.fields, conversation_id="fresh", origin="panel"
            ).model_dump(by_alias=True)
        self.assertFalse(result["isError"], result["structuredContent"])
        receipt = result["structuredContent"]["dispatch_receipt"]
        self.assertEqual((receipt["initiated_by"], receipt["recipient"], receipt["receipt_policy"]),
                         ("fresh", "chat", "silent"))

    def test_codex_silent_transfer_to_sender(self):
        self.prepare("silent", "codex")
        with patch.object(dsh_receipts, "confirm"):
            dsh_receipts.panel_action("fresh", 0, "override", dict(self.fields, recipient="fresh"))
            result = server.continue_monitor_dispatch(
                **self.fields, conversation_id="fresh", origin="panel"
            ).model_dump(by_alias=True)
        self.assertFalse(result["isError"], result["structuredContent"])
        self.assertEqual(self.job("child")["conversation"], "fresh")
        self.assertEqual(result["structuredContent"]["dispatch_receipt"]["receipt_policy"], "silent")
        with routing.connection(True) as db:
            receipt = dict(dispatch_id="child", executor="codex", status="completed", interaction_state="completed")
            self.assertTrue(dsh_alerts.suppress(db, receipt, "abc"))
            self.assertFalse(dsh_alerts.suppress(db, dict(receipt, status="failed"), "abc"))

    def test_standalone_cross_chat_transfer(self):
        import json
        import threading
        from http.client import HTTPConnection
        import dashboard_server as web
        self.prepare("normal")
        tokens = routing.session_routes.web_chats(dict(sessions=[dict(conversation_id="chat")]))
        sender = dict(conversation_id="fresh", chat_token=tokens["fresh"])
        class Quiet(web.DashboardHandler):
            def log_message(self, *args):
                pass
        with web.ThreadingHTTPServer(("127.0.0.1", 0), Quiet) as http:
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            def post(action, fields):
                conn = HTTPConnection("127.0.0.1", http.server_port, timeout=10)
                try:
                    conn.request("POST", "/api/dispatch/" + action, json.dumps(fields),
                                 {"Origin": f"http://127.0.0.1:{http.server_port}",
                                  "Content-Type":"application/json", "X-Monitor-Action":action})
                    return json.load(conn.getresponse())
                finally:
                    conn.close()
            try:
                self.assertIn("error", post("recipients", dict(sender, chat_token="bad")))
                self.assertEqual({p["id"] for p in post("recipients", sender)["recipients"]}, {"chat","third"})
                fields = dict(self.fields, **sender, recipient="third", origin="panel")
                with patch.object(dsh_receipts, "confirm") as confirm:
                    self.assertIn("error", post("continue", dict(fields, chat_token="bad")))
                    self.assertIn("error", post("continue", dict(fields, recipient="unknown")))
                    confirm.assert_not_called()
                    result = post("continue", fields)
                    self.assertIn("dispatch_receipt", result)
                    confirm.assert_called_once()
                receipt = result["dispatch_receipt"]
                self.assertEqual((receipt["initiated_by"],receipt["recipient"],receipt["receipt_policy"]),
                                 ("fresh","third","normal"))
                self.assertEqual(self.job("first")["conversation"], "chat")
            finally:
                http.shutdown()
                thread.join()

    @unittest.skipUnless(audit.chromium(), "requires Chromium")
    def test_web_panel_cross_chat(self):
        import dashboard_server as web
        import subprocess
        import threading
        self.prepare("silent")
        page = (routes.base.PLUGIN / "ui/app.html").read_bytes()
        exercise = b"""<script>
        async function exercise() {
          const until = async (fn,label) => {
            for(let i=0;i<400;i++){const v=fn(); if(v)return v;await new Promise(r=>setTimeout(r,20));}
            throw Error(label+' '+document.querySelector('.reply-compose [role=alert]')?.textContent);
          };
          const field=name=>document.querySelector('form[data-parent=first] [data-'+name+']');
          const pick=(name,value)=>{
            const el=field(name);
            el.value=value;el.dispatchEvent(new Event('change',{bubbles:true}));
          };
          const form=await until(()=>document.querySelector('form[data-parent=first]'),'load');
          form.closest('details').querySelector('summary').click();
          if(field('initiator')||field('ownership')||field('recipient-mode').value!=='parent'||
             !field('reply-target').hidden||field('recipient-mode').disabled)throw Error('initial controls');
          pick('receipt','silent');pick('recipient-mode','other');
          await until(()=>field('reply-chat').options.length===3,'choices');
          if(field('reply-chat').querySelector('option[value=chat]'))throw Error('sender listed as peer');
          pick('reply-chat','fresh');
          pick('recipient-mode','parent');
          if(!field('reply-target').hidden||field('receipt').value!=='silent')throw Error('reset');
          pick('recipient-mode','other');
          await until(()=>field('reply-chat').options.length===3,'refresh');
          if(field('reply-chat').value)throw Error('old target');
          pick('reply-chat','third');
          const current=field('recipient-mode').closest('form');
          const input=current.querySelector('textarea');
          input.value='web cross chat';input.dispatchEvent(new Event('input',{bubbles:true}));
          current.querySelector('[type=submit]').click();
          const child=await until(()=>document.querySelector('form[data-parent]:not([data-parent=first])'),'send');
          document.body.dataset.result=child.dataset.parent;
        }
        exercise().catch(error=>document.body.dataset.result=error.message);
        </script>"""
        class Preview(web.DashboardHandler):
            def do_GET(self):
                if self.path == "/":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(page.replace(b"</body>", exercise + b"</body>"))
                elif self.path == "/api/update":
                    self.update_json({"installed_version":"2.3.0"})
                else:
                    super().do_GET()

            def log_message(self, *args):
                pass

        with patch.object(dsh_receipts, "confirm"), web.ThreadingHTTPServer(("127.0.0.1", 0), Preview) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                proc = subprocess.run([audit.chromium(), "--headless", "--disable-gpu", "--disable-background-networking",
                    "--no-first-run", "--no-sandbox", "--no-proxy-server", "--user-data-dir=" + str(self.root/"profile"),
                    "--virtual-time-budget=20000", "--dump-dom", f"http://127.0.0.1:{server.server_port}/"],
                    capture_output=True, encoding="utf-8", errors="replace", timeout=60, check=True)
            finally:
                server.shutdown()
                thread.join()
        parser = audit.ResultParser()
        parser.feed(proc.stdout)
        self.assertEqual(self.launches, [parser.result])
        import json
        job = self.job(parser.result)
        self.assertEqual(job["conversation"], "third")
        self.assertEqual(json.loads(job["trace"])["initiated_by"], "chat")
        with routing.connection() as db:
            self.assertEqual(dsh_alerts.policy(db, parser.result)["policy"], "silent")

    @unittest.skipUnless(audit.chromium(), "requires Chromium")
    def test_panel_choices_separate_and_restore(self):
        prefix = audit.PAGE.split('async function run(){',1)[0].replace('  const name=data.params?.name;', r"""
  const name=data.params?.name, a=data.params?.arguments;
  if(name==='control_dsh_watch' && a.action==='recipients')
    return reply(data.id,{recipients:[{id:'peer',title:'Another chat'}]});
  if(name==='control_dsh_watch'||name==='continue_monitor_dispatch'){
    calls.push([name,a]);
    return reply(data.id,name==='control_dsh_watch'?{confirmed:calls.length>1}:{dispatch_receipt:{dispatch_id:a.dispatch_id,recipient:'peer'}});
  }
""")
        page = prefix + r"""
const calls=[];
async function run(){
  state.chat_titles={chat:'Monitor A7 <safe> '+ 'x'.repeat(48)};
  first.executor=t.executor=state.route_executor='dsh';
  first.status=t.status='completed';
  Object.assign(t,{can_continue:true,continue_revision:'r',session_owner:'chat',owner_revision:1,
                   native_session_id:'session-a',receipt_policy:'silent'});
  frame.src='panel.html';
  const field=name=>q('.reply-compose [data-'+name+']');
  const pick=(name,val)=>{
    const button=field(name).closest('label').querySelector('.field-picker');
    const rect=button.getBoundingClientRect();
    check(rect.width>0&&rect.left>=0&&rect.right<=frame.clientWidth+1,name+' at '+frame.clientWidth);
    button.click();
    const option=button.nextElementSibling.querySelector('[data-value="'+val+'"]');
    check(option?.offsetWidth>0&&option.scrollWidth<=option.clientWidth+1,'option '+name);
    option.click();
  };
  await until(()=>field('recipient-mode'),'recipient');
  for(const lang of ['zh-CN','en'])for(const width of [320,360,780,781,1100]){
    frame.style.width=width+'px';state.language=lang;push();
    await until(()=>doc().documentElement.lang===lang,'language '+lang);
    await wait(95);
    const form=q('.reply-compose');form.closest('details').open=true;
    check(!field('initiator')&&!field('ownership')&&field('reply-target').hidden,'two menus only');
    check([...field('receipt').options].map(o=>o.value).join()==='normal,silent','policy only');
    check([...field('recipient-mode').options].map(o=>o.value).join()==='parent,other','routing only');
    check(field('receipt').value==='silent'&&field('recipient-mode').value==='parent','initial values');
    const hint=()=>q('.reply-actions small').textContent;
    const silent=lang==='en'?'No alert':'不提醒';
    check(hint().includes(state.chat_titles.chat)&&hint().includes(silent),'named parent');
    check(form.scrollWidth<=form.clientWidth+1,'long title fits '+width);
    pick('receipt','normal');
    check(!hint().includes(silent),'normal notice');
    pick('recipient-mode','other');
    await until(()=>field('reply-chat').options.length===2,'peer');
    check(hint()===(lang==='en'?'Choose a target chat.':'请选择目标对话。'),'prompt');
    check(form.querySelector('[type=submit]').disabled,'must choose target');
    pick('reply-chat','peer');check(field('receipt').value==='normal','independent policy');
    check(hint().includes('Another chat')&&!hint().includes('Monitor A7'),'named target');
    pick('recipient-mode','parent');
    check(hint().includes('Monitor A7')&&!hint().includes('Another chat'),'return to parent');
    pick('receipt','silent');
  }
  pick('receipt','normal');pick('recipient-mode','other');
  await until(()=>field('reply-chat').options.length===2,'second choice');pick('reply-chat','peer');
  const input=q('.reply-compose textarea');input.value='go';
  input.dispatchEvent(new frame.contentWindow.Event('input',{bubbles:true}));
  push();await wait(100);
  check(!calls.length&&field('reply-chat').value==='peer'&&field('receipt').value==='normal','draft');
  q('.reply-compose [type=submit]').click();
  await until(()=>!q('.reply-compose [role=alert]').hidden,'declined');
  check(calls.length===1&&field('reply-chat').value==='peer','decline preserves selection');
  q('.reply-compose [type=submit]').click();
  await until(()=>calls.length===3,'retry');
  const grant=calls[1][1].data,args=calls[2][1];
  check(grant.recipient==='peer'&&grant.receipt_policy==='normal'&&args.ownership==='switch'&&
        args.conversation_id==='chat'&&!('recipient' in args)&&grant.dispatch_id===args.dispatch_id,'confirmed destination');
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(audit.exercise_panel(routes.base.PLUGIN/'ui/app.html',page),'passed')
