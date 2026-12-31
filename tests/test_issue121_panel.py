"""Focused state reads, host boundaries and the shipped history/child controls."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import threading
import unittest
from unittest.mock import patch

from test_audit_panel import PAGE, chromium, exercise_panel

PANEL = Path(__file__).resolve().parents[1] / "plugin/ui/app.html"


class FocusedPanel(unittest.TestCase):
    def setUp(self):
        from test_monitor import MonitorTests
        self.host = MonitorTests()
        self.host.setUp()
        self.addCleanup(self.host.doCleanups)
        self.addCleanup(self.host.tearDown)
        self.server = self.host.load_server()
        self.dashboard = self.host.dashboard
        self.routing = self.server.routing

    def seed(self, n, *, same_session=False):
        with self.routing.connection(True) as db:
            for i in range(n):
                sid = "thread-0" if same_session else f"thread-{i}"
                did = f"job-{i}"
                trace = json.dumps(dict(session_id=sid, workdir=str(self.host.path), event_store=True,
                                        owner_revision=i+1, final_message=f"response {i}"))
                db.execute("""INSERT INTO jobs
                    (id,conversation,prompt,cwd,mode,effort,resume,executor,status,created,started,updated,trace,
                     attempt_id,native_session_id,native_turn_id)
                    VALUES (?,?,?,?,'read-only','low','','dsh','completed',?,?,?,?,?,?,?)""",
                    (did, "ag" if i < 2 else "other", f"task {i}", str(self.host.path), i+1, i+1, i+2,
                     trace, "try-"+did, sid, "turn-"+did))
                events = [dict(kind="command", cmd="test", output="x"*(4096 if i else 4), exit_code=0),
                          dict(kind="file_change", changes=[dict(path=f"{i}.py", kind="edit", diff="x")])]
                db.executemany("INSERT INTO job_events VALUES (?,?,?)",
                               [(did, seq, json.dumps(event)) for seq, event in enumerate(events)])

    def test_click_reads_only_selected_trace_and_preserves_live_action_tokens(self):
        self.seed(100)
        state = self.server._compact_state(limit=100, session_id="thread-0", preview_history=True)
        self.assertEqual(len(state["sessions"]), 100)
        self.assertEqual(sum(bool(s.get("history_preview")) for s in state["sessions"]), 99)
        focus = next(s for s in state["sessions"] if s["session_id"] == "thread-0")
        self.assertTrue(focus["turns"][0]["continue_revision"])
        with patch.object(self.routing, "job_trace", wraps=self.routing.job_trace) as trace, \
             patch.object(self.dashboard, "parse_rollout", side_effect=AssertionError("unrelated rollout")), \
             patch.object(self.dashboard, "latest_codex_quota", side_effect=AssertionError("unrelated quota")):
            detail = self.server.get_codex_state(conversation_id="ag", all_history=True, session_id="thread-0",
                dispatch_id="job-0", detail_executor="dsh").structuredContent
        self.assertTrue(detail["detail_only"])
        self.assertEqual([call.args[1]["id"] for call in trace.call_args_list], ["job-0"])
        self.assertEqual(detail["sessions"], [focus])
        self.assertEqual(self.dashboard.session_detail("thread-0", "job-0", "dsh", "other")["sessions"], [])
        self.assertEqual(self.dashboard.session_detail("thread-0", "job-1", "dsh")["sessions"], [])
        self.assertEqual(self.dashboard.session_detail("thread-0", "job-0", "codex")["sessions"], [])

    def test_codex_reads_only_selected_native_log(self):
        stamp = "2026-11-26T10:00:00Z"
        for sid in ("one","two","three"):
            self.host.write_rollout(sid, (stamp, "turn_context", {"turn_id":sid}),
                (stamp, "event_msg", {"type":"task_complete","turn_id":sid,"last_agent_message":sid}))
        with patch.object(self.dashboard, "parse_rollout", wraps=self.dashboard.parse_rollout) as parse:
            data = self.dashboard.session_detail("two", "", "codex")
        self.assertEqual([s["session_id"] for s in data["sessions"]], ["two"])
        self.assertEqual([Path(call.args[0]).name for call in parse.call_args_list], ["rollout-two.jsonl"])
        self.assertEqual(data["sessions"][0]["turns"][0]["final_message"], "two")

    def test_route_and_search_are_independent_of_browse_owner(self):
        self.seed(22)
        data = self.server.get_codex_state(conversation_id="ag", all_history=True, include_conversation_tasks=True,
            browse_owner="other", limit=3, query="response 1").structuredContent
        self.assertEqual(data["conversation_id"], "ag")
        self.assertEqual(len(data["history_keys"]), 3)
        self.assertTrue(any(s.get("conversation_id") == "other" and s["session_id"] == "thread-2"
                            for s in data["sessions"]))
        current = self.server.get_codex_state(conversation_id="ag", browse_owner="other",
            include_conversation_tasks=True).structuredContent
        self.assertEqual({s["conversation_id"] for s in current["sessions"]}, {"ag"})

    def test_history_pages_do_not_lose_pinned_selection_or_deck(self):
        self.seed(40)
        seen = []
        fingerprint = ""
        for page in range(3):
            result = self.server.get_codex_state(conversation_id="ag", all_history=True,
                browse_owner="other", include_conversation_tasks=True, limit=15, history_page=page,
                session_id="thread-0", preview_history=True, last_fingerprint=fingerprint).structuredContent
            self.assertTrue(result["changed"])
            fingerprint = result["fingerprint"]
            self.assertEqual(result["history_page"], page)
            self.assertEqual(result["history_more"], page < 2)
            self.assertIn("thread-0", [s["session_id"] for s in result["sessions"]])
            self.assertIn("thread-20", [s["session_id"] for s in result["sessions"]])
            seen.extend(result["history_session_ids"])
        self.assertEqual(seen, [f"thread-{i}" for i in reversed(range(40))])
        match = self.server.get_codex_state(conversation_id="ag", all_history=True, limit=4,
            history_page=1, session_id="thread-0", preview_history=True, query="response 1").structuredContent
        self.assertEqual(match["history_session_ids"], ["thread-15","thread-14","thread-13","thread-12"])

    def test_multiple_rounds_do_not_hide_the_next_page(self):
        self.seed(6)
        with self.routing.connection(True) as db:
            db.execute("""UPDATE jobs SET native_session_id='thread-5',
                trace=json_set(trace,'$.session_id','thread-5')
                WHERE id IN ('job-3','job-4')""")
        pages = [self.server.get_codex_state(conversation_id="ag", all_history=True, limit=2, history_page=page,
                 session_id="thread-5", preview_history=True).structuredContent for page in (0,1)]
        self.assertTrue(pages[0]["history_more"])
        self.assertEqual(pages[0]["history_session_ids"], ["thread-5","thread-2"])
        self.assertEqual(pages[1]["history_session_ids"], ["thread-1","thread-0"])
        self.assertEqual(pages[0]["sessions"][0]["dispatch_ids"], ["job-3", "job-4", "job-5"])

    def test_delivery_fingerprint_changes_without_job_update(self):
        import event_followup
        self.seed(1)
        def status():
            row, = self.dashboard.session_detail("thread-0","job-0","dsh","ag")["sessions"]
            return row["turns"][0]["terminal_delivery"]["state"]
        with self.routing.connection(True) as db:
            event_followup.install_schema(db)
            db.execute("""INSERT INTO event_archives(id,dispatch,owner,attempt,status,archived,quiet)
                VALUES ('ack','job-0','ag','try-job-0','completed',1,'')""")
        stamps = [self.dashboard.conversation_fingerprint("ag")]
        self.assertEqual(status(), "archived")
        with self.routing.connection(True) as db:
            db.execute("INSERT INTO event_outbox VALUES ('ack','job-0','body',0)")
            db.execute("INSERT INTO event_terminals VALUES ('ack','try-job-0','completed',2,NULL)")
        stamps.append(self.dashboard.conversation_fingerprint("ag"))
        self.assertEqual(status(), "queued")
        with self.routing.connection(True) as db:
            db.execute("UPDATE event_terminals SET batch='batch' WHERE id='ack'")
            db.execute("UPDATE event_outbox SET attempted_ms=3 WHERE id='ack'")
        stamps.append(self.dashboard.conversation_fingerprint("ag"))
        self.assertEqual(status(), "confirming")
        with self.routing.connection(True) as db:
            db.execute("INSERT INTO event_confirmations VALUES ('ack','job-0')")
        stamps.append(self.dashboard.conversation_fingerprint("ag"))
        self.assertEqual(status(), "delivered")
        self.assertEqual(len(set(map(repr,stamps))), 4)
        self.assertNotIn("body",repr(stamps))

    def test_handover_refreshes_the_owner_but_keeps_original_turns(self):
        self.seed(3, same_session=True)
        before = self.dashboard.conversation_fingerprint("ag")
        audit, = self.dashboard.session_detail("thread-0","job-0","dsh","ag")["sessions"]
        self.assertEqual(audit["display_owner"], "other")
        self.assertEqual(audit["dispatch_ids"], ["job-0","job-1"])
        self.assertEqual({t["conversation_id"] for t in audit["turns"]}, {"ag"})
        with self.routing.connection(True) as db:
            db.execute("DELETE FROM jobs WHERE id='job-2'")
        self.assertNotEqual(before, self.dashboard.conversation_fingerprint("ag"))
        latest, = self.dashboard.session_detail("thread-0","job-1","dsh")["sessions"]
        self.assertEqual(latest["display_owner"], "ag")
        self.assertEqual(latest["turns"][-1]["owner_revision"], 2)

    def test_projects_use_the_host_index_and_refresh_names(self):
        self.seed(3)
        root = self.host.path/".gemini"
        pid = "12345678-1234-1234-1234-123456780123"
        config = root/"config/projects"/(pid+".json")
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"name":"Trees","id":pid}))
        dbdir = root/"antigravity"
        dbdir.mkdir(parents=True,exist_ok=True)
        db = sqlite3.connect(dbdir/"conversation_summaries.db")
        try:
            db.execute("CREATE TABLE conversation_summaries(conversation_id,workspace_uris,project_id,title)")
            db.executemany("INSERT INTO conversation_summaries VALUES (?,'[]',?,'Same title')",
                           [("ag",pid),("other",pid)])
            db.commit()
        finally:
            db.close()
        state = self.server._compact_state()
        self.assertEqual(state["history_projects"], {x:{"name":"Trees","id":pid} for x in ("ag","other")})
        stamp = self.routing.session_routes.title_stamp()
        config.write_text(json.dumps({"name":"Forest project","id":pid}))
        self.assertNotEqual(stamp, self.routing.session_routes.title_stamp())
        self.assertEqual(self.server._compact_state()["history_projects"]["ag"]["name"], "Forest project")

    def test_web_detail_round_trip(self):
        self.seed(3)
        class Quiet(self.dashboard.DashboardHandler):
            def log_message(self, *args):
                pass
        with self.dashboard.ThreadingHTTPServer(("127.0.0.1",0), Quiet) as server:
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                conn.request("GET", "/api/state?detail=dsh&dispatch_id=job-2&session_id=thread-2")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                data = json.load(response)
                conn.close()
                self.assertTrue(data["detail_only"])
                self.assertEqual([s["session_id"] for s in data["sessions"]], ["thread-2"])
                for owner, count in (("ag",0),("other",1),("",None)):
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                    conn.request("GET", "/api/state?detail=dsh&dispatch_id=job-2&session_id=thread-2"
                                 "&scope=current&conversation_id="+owner)
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200 if owner else 400)
                    if owner:
                        self.assertEqual(len(json.load(response)["sessions"]), count)
                    conn.close()
            finally:
                server.shutdown()
                thread.join()


@unittest.skipUnless(chromium(), "requires Chromium")
class HistoryUI(unittest.TestCase):
    def test_grouping_host_isolation_and_out_of_order_details(self):
        prefix = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", r"""
  const name=data.params?.name;
  if(name==='get_codex_state'){
    const args=data.params.arguments;
    sent.push(args);
    if(args.detail_executor){
      const row=state.sessions.find(s=>s.session_id===args.session_id);
      const turn={...row.turns[0],final_message:'detail '+row.session_id};
      const result={detail_only:true,changed:true,sessions:[{...row,turns:[turn],history_preview:false}]};
      if(row.session_id==='slow'){late=()=>reply(data.id,result);return;}
      return reply(data.id,result);
    }
    return reply(data.id,{...state,sessions:args.all_history?state.sessions:state.sessions.filter(s=>s.conversation_id==='chat')});
  }
""")
        page = prefix + r"""
const sent=[];
let late;
function task(id,owner,source){
  const s=job(id,baseline);
  const t=s.turns[0];
  s.conversation_id=t.conversation_id=s.display_owner=t.session_owner=owner;
  s.cwd=source;
  s.status=t.status='completed';t.final_message='reply '+id;t.native_session_id=id;t.owner_revision=1;
  t.workspace={directory:source,source:'/same',actual:'worktree',shared_with:[],related:[]};
  return s;
}
const home=task('home','chat','/same'), b=task('browse','B','/another'),slow=task('slow','B','/tree1'),
fast=task('fast','B','/tree2'), third=task('third','C','/same');
state.supports_session_detail=state.supports_history_previews=true;
state.chat_titles={chat:'Home',B:'Identical',C:'Identical'};
state.history_projects={chat:{id:'proj-one',name:'Forest'},B:{id:'proj-one',name:'Forest'},C:{id:'proj-two',name:'Forest'}};
const qa=s=>Array.from(doc().querySelectorAll(s));
function scope(mode){
  const control=q('#compact-scope');
  control.value=mode;
  control.dispatchEvent(new Event('change'));
}
async function run(){
  for(const lang of ['zh-CN','en'])for(const width of [360,780,781,1080]){
    let key=lang+width;
    frame.style.width=width+'px';frame.style.height='680px';
    state.language=lang;state.sessions=[home];slow.history_preview=fast.history_preview=true;
    sent.length=0;late=undefined;
    await new Promise(done=>{frame.onload=done;frame.src='panel.html?history='+key});
    await until(()=>q('#chat-feed .round-pair')&&doc().documentElement.lang===lang,'load '+key);
    push();await wait(50);await until(()=>q('#compact-scope').value==='current','bind '+key);
    const toggle=()=>q(q('#multi-task-deck').hidden?'#single-heading':'#mt-heading');
    check(toggle().getBoundingClientRect().height>=24,'single opener '+key);
    toggle().click();await until(()=>q('#task-picker').open&&q('.task-options').offsetHeight>0,'popup '+key);
    check(doc().activeElement===q('#picker-search'),'keyboard focus '+key);
    state.sessions=[home,b,slow,fast,third];
    scope('all');
    await until(()=>qa('.task-option').length===5,'all rows '+key);
    check(qa('#task-options .task-group').length===2&&qa('#task-options .history-chat').length===3,'host hierarchy '+key);
    check(q('#task-options').textContent.includes('proj-one')&&q('#task-options').textContent.includes('proj-two'),'same names '+key);
    check(q('#task-options').textContent.includes('Identical · B')&&q('#task-options').textContent.includes('Identical · C'),'chat ids '+key);
    const row=q('#task-options [data-more-session="browse"]');
    row.click();
    await until(()=>!q('#conversation-menu').hidden,'menu '+key);
    q('#menu-task-info').click();
    check(!q('#task-info').hidden&&['/another','/same','browse','proj-one'].every(v=>q('#task-info').textContent.includes(v)),'row details '+key);
    q('#menu-task-info').dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
    q('.task-option[data-sid="browse"]').click();
    await until(()=>sent.some(a=>a.browse_owner==='B')&&q('#chat-feed').textContent.includes('reply browse'),'browse '+key);
    check(sent.at(-1).conversation_id==='chat'&&sent.at(-1).all_history,'host identity '+key);
    check(qa('.mt-card').length===3&&!q('.mt-card[data-sid="home"]'),'foreign deck '+key);
    check(q('#mt-heading').textContent.includes(lang==='en'?'Other':'其他')&&q('#session-owner').textContent.includes('Identical'),'foreign title '+key);
    q('#mt-expand-btn').click();
    q('.mt-card[data-sid="slow"]').click();
    await until(()=>late,'slow request '+key);
    q('.mt-card[data-sid="fast"]').click();
    await until(()=>q('#chat-feed').textContent.includes('detail fast'),'fast request '+key);
    late();await wait(30);
    check(q('#chat-feed').textContent.includes('detail fast')&&!q('#chat-feed').textContent.includes('detail slow'),'late detail '+key);
    check(sent.filter(a=>a.detail_executor).every(a=>a.conversation_id==='chat'&&a.dispatch_id===a.session_id),'safe detail scope '+key);
    toggle().click();scope('current');
    await until(()=>q('#chat-feed').textContent.includes('reply home')&&q('#multi-task-deck').hidden,'return home '+key);
    check(!q('#single-owner').hidden&&q('#single-heading').textContent.includes(lang==='en'?'Chat tasks':'本对话'),'home title '+key);
    q('#picker-search').dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
    check(!q('#task-picker').open&&doc().activeElement===q('#single-heading'),'focus restore '+key);
    state.sessions=[];push();
    await until(()=>q('#chat-feed .empty-chat'),'empty '+key);
    q('#single-heading').click();
    check(q('.task-options').offsetHeight>0&&q('#picker-search').getClientRects().length,'empty picker '+key);
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(PANEL, page), "passed")

    def test_keep_rejection_and_switch_follow_the_committed_owner(self):
        prefix = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", r"""
  const name=data.params?.name;
  if(name==='get_codex_state'){
    const args=data.params.arguments;
    reads.push(args);
    return reply(data.id,{...state,sessions:args.all_history?state.sessions:state.sessions.filter(s=>s.conversation_id==='chat')});
  }
  if(name==='control_dsh_watch')return reply(data.id,{recipients:[],confirmed:true});
  if(name==='continue_monitor_dispatch'){
    const args=data.params.arguments;
    writes.push(args);
    if(reject){
      reject=false;
      return post({id:data.id,result:{isError:true,content:[],structuredContent:{error:'owner changed'}}});
    }
    const to=args.ownership==='keep'?'B':'chat';
    const row=state.sessions.find(s=>s.session_id==='foreign');
    row.turns.at(-1).can_continue=false;
    const child={...row.turns.at(-1),conversation_id:to,session_owner:to,initiated_by:'chat',
      started_ms:Date.now(),dispatch_id:args.dispatch_id,turn_id:args.dispatch_id,owner_revision:to==='B'?1:2,
      prompt:args.reply,final_message:'reply '+args.ownership,can_continue:true,continue_revision:'next'};
    row.turns.push(child);
    row.dispatch_ids.push(args.dispatch_id);
    row.display_owner=row.conversation_id=to;
    return reply(data.id,{...state,sessions:state.sessions.filter(s=>s.conversation_id==='chat'),
      dispatch_receipt:{recipient:to,dispatch_id:args.dispatch_id,ownership:args.ownership}});
  }
""")
        page=prefix+r"""
const reads=[],writes=[];
let reject=true;
async function run(){
  const change=(el,value,event='change')=>{
    el.value=value;el.dispatchEvent(new frame.contentWindow.Event(event,{bubbles:true}));
  };
  async function send(choice){
    const form=[...doc().querySelectorAll('.reply-compose')].at(-1);
    form.closest('details').open=true;
    change(form.querySelector('textarea'),'hello '+choice,'input');
    change(form.querySelector('[data-recipient-mode]'),choice==='switch'?'other':'parent');
    if(choice==='switch'){
      await until(()=>form.querySelector('[data-reply-chat] option[value=chat]'),'sender available');
      change(form.querySelector('[data-reply-chat]'),'chat');
    }
    check(!form.querySelector('[type=submit]').disabled,'action disabled '+choice);
    form.querySelector('[type=submit]').click();
  }
  for(const width of [360,1080])for(const lang of ['zh-CN','en']){
    reject=true;writes.length=0;reads.length=0;
    const key=lang+width;
    frame.style.width=width+'px';state.language=lang;
    const other=job('foreign',baseline);
    other.conversation_id=other.display_owner='B';
    other.status='completed';
    Object.assign(other.turns[0],{conversation_id:'B',status:'completed',session_owner:'B',native_session_id:'foreign',
      final_message:'original',continue_revision:'rev',can_continue:true,owner_revision:1});
    state.supports_session_detail=true;state.history_projects={};state.sessions=[first];state.chat_titles={chat:'Home',B:'Other'};
    await new Promise(done=>{frame.onload=done;frame.src='panel.html?route='+key});
    await until(()=>q('#chat-feed .round-pair')&&doc().documentElement.lang===lang,'load '+key);
    push();await wait(80);
    state.sessions.push(other);
    q('#single-heading').click();
    change(q('#compact-scope'),'all');
    await until(()=>q('.task-option[data-sid="foreign"]'),'foreign '+key);
    q('.task-option[data-sid="foreign"]').click();
    await until(()=>reads.at(-1)?.browse_owner==='B'&&q('.reply-compose [data-recipient-mode]'),'browse '+key);
    await wait(70);
    check(q('.reply-actions small').textContent.includes('Other')&&!q('.reply-actions small').textContent.includes('Home'),'foreign parent '+key);
    await send('switch');
    await until(()=>writes.length===1&&q('#chat-feed').textContent.includes('owner changed'),'reject '+key);
    check(q('#single-heading').textContent.includes(lang==='en'?'Other':'其他'),'premature change '+key);
    await send('keep');
    await until(()=>q('#chat-feed').textContent.includes('reply keep'),'kept '+key);
    check(reads.at(-1).browse_owner==='B'&&writes.at(-1).conversation_id==='chat','keep origin '+key);
    await wait(70);
    await send('switch');
    await until(()=>q('#chat-feed').textContent.includes('reply switch'),'switched '+key);
    check(q('#mt-heading').textContent.includes(lang==='en'?'Chat tasks':'本对话')&&q('#compact-scope').value==='current','home '+key);
    check(writes.at(-1).parent_dispatch_id===writes[1].dispatch_id&&writes.at(-1).conversation_id==='chat','parent '+key);
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(PANEL,page),"passed")

    def test_child_dock_remains_visible_and_refreshes_read_only_states(self):
        prefix = PAGE.split("async function run(){", 1)[0].replace("  const name=data.params?.name;", r"""
  const name=data.params?.name;
  if(name==='monitor_subagents'){
    const args=data.params.arguments;
    requests.push(args);
    return reply(data.id,{dispatch:args.dispatch_id,selected:args.data.sid,
      children:[{sid:'same',name:'Long name '.repeat(15),attempt:'attempt-'+args.dispatch_id,mode:'exec',
        state:childState,activity:baseline,task:'Long task '.repeat(50)}],
      messages:[{mid:'message',seq:1,role:'task',body:'Child of '+args.dispatch_id}]});
  }
""")
        page = prefix + r"""
let childState='running';
const requests=[];
async function run(){
  const old={...t,turn_id:'old',dispatch_id:'old',child_count:2,child_attempt:'older',status:'completed'};
  t.events=Array.from({length:80},(_,i)=>({kind:'commentary',text:'Long output '+i}));
  first.turns=[old,t];first.dispatch_ids=['old','first'];
  for(const lang of ['zh-CN','en'])for(const width of [360,480,481,780,781,1080]){
    const key=lang+width;
    state.language=lang;childState='running';t.child_count=0;
    t.executor=first.executor=width<780?'dsh':'codex';
    frame.style.width=width+'px';
    await new Promise(done=>{frame.onload=done;frame.src='panel.html?dock='+key});
    await until(()=>q('#chat-feed .round-pair')&&doc().documentElement.lang===lang,'load '+key);
    const child=()=>q('#branch-dock .branch-tabs button:last-child');
    check(child()?.disabled&&doc().querySelectorAll('.branch-tabs').length===1,'disabled '+key);
    t.child_count=1;t.child_attempt='current';push();
    await until(()=>child()&&!child().disabled,'enabled '+key);
    const scroll=q('#chat-scroll'), nav=q('.branch-tabs');
    const top=nav.getBoundingClientRect().top;
    for(const position of [0,scroll.scrollHeight]){
      scroll.scrollTop=position;await wait(10);
      const rect=nav.getBoundingClientRect();
      // Endfield UI pins #branch-dock as a slim top sub-tab strip directly above #chat-scroll
      check(Math.abs(rect.top-top)<1&&rect.bottom<=scroll.getBoundingClientRect().top+1&&rect.top>=0,'dock overlap '+key);
    }
    child().click();
    await until(()=>q('.branch-history').textContent.includes('Child of first'),'right parent '+key);
    check(q('.branch-tabs').getBoundingClientRect().bottom<=frame.contentWindow.innerHeight,'long names '+key);
    if(width===360){
      for(const [name,expected] of [['completed',lang==='en'?'Completed · Read-only history':'已完成 · 记录只读'],
          ['failed',lang==='en'?'Failed':'失败'],['interrupted',lang==='en'?'Interrupted':'已中断'],['unavailable',lang==='en'?'Unavailable':'不可用']]){
        childState=name;child().click();
        await until(()=>q('.branch-compose').textContent.includes(expected),'read-only '+name+key);
        check(!q('.branch-compose button'),'no stale action '+key);
      }
    }
    child().dispatchEvent(new frame.contentWindow.KeyboardEvent('keydown',{key:'ArrowLeft',bubbles:true}));
    check(q('.branch-pane').hidden&&scroll.getBoundingClientRect().height>0,'main restored '+key);
    q('.branch-open').click();
    await until(()=>q('.branch-history')?.textContent.includes('Child of old'),'older parent '+key);
    check(requests.at(-1).dispatch_id==='old'&&requests.at(-1).conversation_id==='chat','parent scope '+key);
    q('.branch-tabs button').click();
  }
}
run().then(()=>document.body.dataset.result='passed',e=>document.body.dataset.result=String(e.stack));
</script>"""
        self.assertEqual(exercise_panel(PANEL, page), "passed")
