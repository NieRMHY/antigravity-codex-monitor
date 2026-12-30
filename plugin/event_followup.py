"""Wake the owning Antigravity conversation on a committed Monitor transition."""
if __name__ in ("__main__", "<run_path>"):
    from pathlib import Path
    _loader = Path(__file__).resolve().with_name("monitor_source.py")
    if _loader.is_file():
        import runpy
        runpy.run_path(str(_loader))["use_source"]()

if __name__ == "__main__":
    from pathlib import Path
    _root = Path(__file__).resolve().parent
    _boot = _root / "_monitor_boot"
    if _boot.resolve() == _boot and (_boot / ".owned").is_file():
        try:
            from _monitor_boot import install_recovery
        except ImportError:  # Another host just finished the update.
            import install_recovery
    else:
        import install_recovery
    _recovery = install_recovery.enter(_root, __file__)
    if _recovery == "busy":
        # Do not import application modules from the middle of a live swap.
        import time
        while install_recovery.pending(_root) and _root in install_recovery._workers:
            time.sleep(.25)
        _recovery = "idle" if not install_recovery.pending(_root) else "deferred"
    if _recovery == "deferred":
        raise SystemExit("Monitor update incomplete. Repair the installation and reload the listener.")
    if _recovery in ("resumed", "restored", "idle") and not install_recovery.pending(_root):
        # This interpreter read its entry point before the commit or rollback.
        import runpy
        runpy.run_path(__file__, run_name="__main__")
        raise SystemExit(0)

from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor

import dispatch_log
import dispatch_notices
import dsh_alerts
import dsh_automation
from dispatch_log import locked
import followup_hook
import routing
import run_models
import terminal_events


def watched(db, dispatch):
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='event_watches'").fetchone():
        return False
    return db.execute("SELECT 1 FROM event_watches WHERE dispatch=?", (dispatch,)).fetchone() is not None


def requested_mode(override=""):
    return override or os.environ.get("ANTIGRAVITY_MONITOR_FOLLOWUP_MODE", "auto")


def host_state(conversation):
    """agentapi addresses App chats. CLI conversations use timer follow-up."""
    brain = run_models.brain_roots()[0]
    directory = brain / conversation
    source = brain.parent / "conversation_summaries.db"
    if (directory.name != conversation or directory.resolve() != brain.resolve() / conversation
            or not directory.is_dir() or not source.is_file()):
        return None, None
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=.5)) as db:
            row = db.execute("SELECT status FROM conversation_summaries WHERE conversation_id=?",
                             (conversation,)).fetchone()
    except sqlite3.Error:
        return None, None
    return (row[0], directory) if row else (None, None)


def install_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS event_watches (
        dispatch TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, owner TEXT NOT NULL,
        dirty INTEGER NOT NULL DEFAULT 1, delivered TEXT NOT NULL DEFAULT '')""")
    db.execute("CREATE INDEX IF NOT EXISTS event_owner ON event_watches(owner,dirty)")
    db.execute("""CREATE TABLE IF NOT EXISTS event_listeners (
        owner TEXT PRIMARY KEY, port INTEGER NOT NULL, pid INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS event_outbox (
        id TEXT PRIMARY KEY, dispatch TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        prompt TEXT NOT NULL, attempted_ms INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS event_pending_dispatch ON event_outbox(dispatch)")
    db.execute("""CREATE TABLE IF NOT EXISTS event_confirmations (
        id TEXT PRIMARY KEY, dispatch TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE)""")
    terminal_events.install(db)
    db.execute("""CREATE TRIGGER IF NOT EXISTS event_job_change AFTER UPDATE OF status,interaction_revision ON jobs
        WHEN NEW.status!=OLD.status OR NEW.interaction_revision!=OLD.interaction_revision
        BEGIN UPDATE event_watches SET dirty=1 WHERE dispatch=NEW.id; END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS event_child AFTER INSERT ON jobs WHEN NEW.parent_dispatch_id!=''
        BEGIN INSERT OR IGNORE INTO event_watches(dispatch,owner)
        SELECT NEW.id,owner FROM event_watches WHERE dispatch=NEW.parent_dispatch_id AND owner=NEW.conversation; END""")


def legacy_table(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='event_upgrade_calls'").fetchone() is not None


def arm_upgrade_call(conversation, dispatch):
    """The v2.4.6 MCP process can still insert its first job after the files are upgraded."""
    routing.identity(conversation)
    routing.identity(dispatch)
    if not host_state(conversation)[0]:
        return False
    with routing.connection(True) as db:
        if not listener_ready(db):
            return False
        if db.execute("SELECT 1 FROM jobs WHERE id=?", (dispatch,)).fetchone():
            return watched(db, dispatch) and db.execute(
                "SELECT owner FROM event_watches WHERE dispatch=?", (dispatch,)).fetchone()[0] == conversation
        db.execute("""CREATE TABLE IF NOT EXISTS event_upgrade_calls (
            owner TEXT, dispatch TEXT, created INTEGER NOT NULL, submitted INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(owner,dispatch))""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS event_upgrade_submit AFTER INSERT ON jobs
            WHEN EXISTS (SELECT 1 FROM event_upgrade_calls WHERE owner=NEW.conversation AND dispatch=NEW.id
                AND submitted=0 AND created >= NEW.created-120000)
            BEGIN
                INSERT OR IGNORE INTO event_watches(dispatch,owner) VALUES (NEW.id,NEW.conversation);
                UPDATE event_upgrade_calls SET submitted=1 WHERE owner=NEW.conversation AND dispatch=NEW.id;
            END""")
        now = routing.now_ms()
        db.execute("""DELETE FROM event_upgrade_calls WHERE created<? AND
            (submitted=0 OR NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.id=event_upgrade_calls.dispatch
            AND jobs.conversation=event_upgrade_calls.owner AND status IN ('pending','running')))""", (now-120000,))
        db.execute("INSERT OR REPLACE INTO event_upgrade_calls(owner,dispatch,created) VALUES (?,?,?)",
                   (conversation, dispatch, now))
        port = db.execute("SELECT port FROM event_listeners WHERE owner='*'").fetchone()[0]
    signal((port,))
    return True


def upgrade_notices(conversation):
    with routing.connection() as db:
        if not legacy_table(db) or not db.execute(
            "SELECT 1 FROM event_upgrade_calls WHERE owner=? AND submitted=1", (conversation,)).fetchone():
            return []
    with routing.connection(True) as db:
        ids = [row[0] for row in db.execute("""SELECT u.dispatch FROM event_upgrade_calls u
            JOIN event_watches w ON w.owner=u.owner AND w.dispatch=u.dispatch
            WHERE u.owner=? AND u.submitted=1""", (conversation,))]
        db.execute("UPDATE event_upgrade_calls SET submitted=2 WHERE owner=? AND submitted=1", (conversation,))
    return [{"systemMessage": {"systemMessage": f"Monitor dispatch {dispatch} is registered for event delivery. "
             "Wait for Monitor's receipt in this chat. Do not schedule a timer for this dispatch."}} for dispatch in ids]


def register(conversation, dispatch):
    with routing.connection(True) as db:
        return register_in_transaction(db, conversation, dispatch)


def read_listener_record():
    path = routing.database().parent / ".monitor-listener.json"
    try:
        raw = path.read_bytes()
    except PermissionError as denied:
        if os.name != "nt":
            raise
        # Windows can deny an open during the heartbeat's atomic replace.
        # A dispatch may hold the SQLite writer lock, so keep waits to 31 ms.
        for delay in (.001, .002, .004, .008, .016):
            time.sleep(delay)
            try:
                raw = path.read_bytes()
                break
            except PermissionError:
                continue
            except FileNotFoundError:
                raise denied from None  # A disappearing file is not a legacy listener.
        else:
            raise
    record = json.loads(raw)
    if not isinstance(record, dict):
        raise ValueError("Invalid Monitor listener record")
    return record


def listener_ready(db, *, check_record=True):
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='event_listeners'").fetchone():
        return False
    listener = db.execute("SELECT pid,port FROM event_listeners WHERE owner='*'").fetchone()
    if not listener or not routing.worker_alive(listener[0]):
        return False
    if not check_record:
        return True
    try:
        record = read_listener_record()
    except FileNotFoundError:
        return True  # A pre-registration-file sidecar may still own this ledger.
    except (OSError, ValueError):
        return False
    if record.get("pid") != listener[0] or record.get("port") != listener[1]:
        return False
    if isinstance(record.get("heartbeat"), int) and not -5000 <= routing.now_ms()-record["heartbeat"] <= 20000:
        return False
    return _owns_listener_lease(listener[0], record)


def _owns_listener_lease(pid, record):
    # A live recycled PID and the previous registration can coexist briefly
    # with a new listener holding the lock before its SQLite commit.
    lease = routing.database().parent / ".monitor-event-sidecar.lock"
    if not lease.is_file():
        return False
    try:
        with locked(lease, wait=False):
            return False
    except dispatch_log.LockBusy:
        if "heartbeat" not in record:  # Pre-heartbeat sidecar.
            return True
        try:
            with lease.open("rb", buffering=0) as handle:
                handle.seek(1)  # Byte zero is locked on Windows.
                return handle.read(32) == str(pid).encode("ascii")
        except OSError:
            return False
    except OSError:
        return False


def available(db, conversation):
    return listener_ready(db) and bool(host_state(conversation)[0])


def wait_for_start(conversation, dispatch, mode, timeout=30):
    if requested_mode(mode) not in ("auto", "event"):
        return
    root = Path(__file__).resolve().parent
    config_dir = Path.home() / ".gemini/config"
    if root.parent != (config_dir / "plugins").resolve() or not host_state(conversation)[0]:
        return
    try:
        config = json.loads((config_dir / "config.json").read_text(encoding="utf-8-sig"))
        enabled = config["sidecars"][root.name + "/followup"]["enabled"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    if enabled is not True:
        return
    # The sidecar registers under the same SQLite writer lock used to submit a dispatch.
    # Wait outside that lock and release each read before checking again.
    deadline = time.monotonic() + timeout
    while True:
        with routing.connection() as db:
            if listener_ready(db):
                return
            if (db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone()
                    and db.execute("SELECT 1 FROM jobs WHERE id=?", (dispatch,)).fetchone()):
                return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(.15, remaining))


def register_in_transaction(db, conversation, dispatch):
    if not available(db, conversation):
        return False
    # Include a fast panel continuation created between dispatch submission and registration.
    db.execute("""WITH RECURSIVE chain(id) AS (
        SELECT id FROM jobs WHERE conversation=? AND id=?
        UNION SELECT j.id FROM jobs j JOIN chain c ON j.parent_dispatch_id=c.id WHERE j.conversation=?)
        INSERT OR IGNORE INTO event_watches(dispatch,owner) SELECT id,? FROM chain""",
               (conversation, dispatch, conversation, conversation))

    return db.execute("SELECT 1 FROM event_watches WHERE dispatch=? AND owner=?", (dispatch, conversation)).fetchone() is not None


def switch(conversation, dispatch, mode):
    routing.identity(conversation)
    routing.identity(dispatch)
    result = dict(dispatch_id=dispatch, followup_mode="timer", followup_artifact=followup_hook.receipt_filename(dispatch))
    with routing.connection(True) as db:
        if not db.execute("SELECT 1 FROM jobs WHERE id=? AND conversation=?", (dispatch, conversation)).fetchone():
            raise ValueError("Dispatch not found in this conversation.")
        if mode in ("auto", "event"):
            if register_in_transaction(db, conversation, dispatch):
                result["followup_mode"] = "event"
                return result
            result["followup_fallback"] = "Monitor event sidecar or App conversation status unavailable."
        if dsh_alerts.requires_events(db, dispatch):
            raise ValueError("Cannot switch an event-only DSH task to a timer.")
        # Both an explicit timer selection and a fallback must let the timer hook take ownership.
        if watched(db, dispatch):
            install_schema(db)
            if db.execute("SELECT 1 FROM event_outbox WHERE dispatch=? AND attempted_ms<>0", (dispatch,)).fetchone():
                raise ValueError("Monitor is still confirming delivery for this dispatch.")
            db.execute("DELETE FROM event_outbox WHERE dispatch=? AND attempted_ms=0", (dispatch,))
            db.execute("DELETE FROM event_watches WHERE dispatch=? AND owner=?", (dispatch, conversation))
    return result


def pending_ports(db):
    """Collect endpoints under the writer lock, then signal only after a successful commit."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='event_listeners'").fetchone():
        return ()
    row = db.execute("""SELECT port FROM event_listeners WHERE owner='*'
        AND EXISTS (SELECT 1 FROM event_watches WHERE dirty=1)""").fetchone()
    return (row[0],) if row else ()


def signal(ports):
    if ports:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                for port in ports:
                    sock.sendto(b'1', ("127.0.0.1", port))
        except OSError:
            # Rows are durable. A missed datagram is recovered by the local receiver.
            pass


def checkpoint(db, job, goal):
    """Called after persisting events in the same worker transaction."""
    db.execute("""CREATE TABLE IF NOT EXISTS goal_checkpoints (
        dispatch TEXT REFERENCES jobs(id) ON DELETE CASCADE, attempt TEXT, goal TEXT,
        seq INTEGER, report_ms INTEGER, payload TEXT, through_seq INTEGER, saved INTEGER DEFAULT 0,
        PRIMARY KEY(dispatch,attempt,goal,seq), UNIQUE(dispatch,attempt,goal,report_ms))""")
    db.execute("CREATE INDEX IF NOT EXISTS goal_unsaved ON goal_checkpoints(saved) WHERE saved=0")
    keys = (job['id'], job['attempt_id'] or '', goal.get('id') or '')
    last = db.execute("""SELECT seq,through_seq FROM goal_checkpoints
        WHERE dispatch=? AND attempt=? AND goal=? ORDER BY seq DESC LIMIT 1""", keys).fetchone()
    number, start = (last[0]+1, last[1]) if last else (1, 0)
    snapshot = dict(dispatch_id=job['id'], attempt_id=job['attempt_id'], conversation_id=job['conversation'],
                    goal=dict(goal), seq=number, start_seq=start)
    end = followup_hook.goal_changes(db, snapshot, start)
    snapshot["through_seq"] = end
    db.execute("""INSERT INTO goal_checkpoints(dispatch,attempt,goal,seq,report_ms,payload,through_seq)
        VALUES (?,?,?,?,?,?,?) ON CONFLICT(dispatch,attempt,goal,report_ms) DO NOTHING""",
        (*keys, number, goal['report_ms'], json.dumps(snapshot, ensure_ascii=False), end))


def has_checkpoints(db):
    return db and db.execute("SELECT 1 FROM sqlite_master WHERE name='goal_checkpoints'").fetchone()


def checkpoint_page(owner, dispatch, before=0):
    if type(before) is not int or before < 0 or before >= 2**63:
        raise ValueError('Invalid goal history cursor')
    with routing.connection() as db:
        if not has_checkpoints(db):
            return dict(items=[], before=0)
        rows = db.execute("""SELECT c.rowid,payload FROM goal_checkpoints c JOIN jobs j ON j.id=c.dispatch
            WHERE j.conversation=? AND dispatch=? AND (?=0 OR c.rowid<?) ORDER BY c.rowid DESC LIMIT 21""",
            (owner, dispatch, before, before)).fetchall()
    items = []
    for _, payload in rows[:20]:
        entry = json.loads(payload)
        goal = entry['goal']
        goal['changed_files'] = [p[:256] for p in goal.get('changed_files', [])[:20]]
        items.append(entry)
    return dict(items=items, before=rows[19][0] if len(rows)>20 else 0)


def archive_checkpoints(db, owner, folder):
    if not has_checkpoints(db):
        return
    rows = db.execute("""SELECT c.rowid, payload, saved FROM goal_checkpoints c JOIN jobs j ON j.id=c.dispatch
        WHERE j.conversation=? AND saved=0 ORDER BY c.rowid LIMIT 30""",(owner,)).fetchall()
    for row, payload, _ in rows:
        item = json.loads(payload)
        name = followup_hook.checkpoint_filename(payload)
        followup_hook.save(folder / name, item)
        db.execute('UPDATE goal_checkpoints SET saved=1 WHERE rowid=?',(row,))
    if rows:
        followup_hook.register_directory(db, owner, folder)


def stage_goal(db, receipt, event_id):
    # Keep the delivered cursor separate from the in-flight snapshot. A slow
    # or failed send must not consume file changes from a subsequent interval.
    db.execute("""CREATE TABLE IF NOT EXISTS event_goal_files (
        dispatch TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
        attempt TEXT, confirmed INTEGER NOT NULL, pending INTEGER NOT NULL, event_id TEXT)""")
    dispatch, attempt = receipt["dispatch_id"], receipt["attempt_id"]
    row = db.execute("SELECT confirmed FROM event_goal_files WHERE dispatch=? AND attempt IS ?",
                     (dispatch, attempt)).fetchone()
    confirmed = row[0] if row else 0
    through = followup_hook.goal_changes(db, receipt, confirmed)
    db.execute("""INSERT OR REPLACE INTO event_goal_files(dispatch,attempt,confirmed,pending,event_id)
                  VALUES(?,?,?,?,?)""", (dispatch, attempt, confirmed, through, event_id))


def stage(db, conversation, artifacts, *, terminals_only=False, only=None):
    import dispatch_status
    rows = db.execute("""SELECT w.dispatch,w.delivered FROM event_watches w JOIN jobs j ON j.id=w.dispatch
        WHERE w.owner=? AND w.dirty=1 AND (NOT ? OR j.status IN ('completed','failed','aborted'))
        AND (? IS NULL OR w.dispatch=?)
        AND NOT EXISTS (SELECT 1 FROM event_outbox o WHERE o.dispatch=w.dispatch)
        ORDER BY w.rowid""", (conversation, terminals_only, only, only)).fetchall()
    for dispatch, previous in rows:
        receipt = dispatch_status.summary(conversation, dispatch, db=db, reconcile=False)
        status = receipt["interaction_state"]
        questions = [q["question_id"] for q in receipt["pending_questions"]]
        goal = receipt.get("goal")
        if terminals_only and questions:
            continue
        stop_warning = status == "running" and receipt.get("stop_state") in ("offline","unknown","unsupported","stopping") and (
            db.execute("SELECT 1 FROM sqlite_master WHERE name='dsh_stop_pending'").fetchone() and
            db.execute("SELECT 1 FROM dsh_stop_pending WHERE dispatch=? AND attempt=?",
                       (dispatch,receipt["attempt_id"])).fetchone())
        if stop_warning:
            status = "stop_unconfirmed"
        actionable = bool(questions or stop_warning) or status in followup_hook.TERMINAL
        superseded = (status in followup_hook.TERMINAL and previous and not goal
                      and dispatch_notices.has_task_child(db, dispatch, conversation))
        question_versions = {q["question_id"]: q["revision"] for q in receipt["pending_questions"]}
        token = json.dumps([receipt["attempt_id"], status, question_versions], sort_keys=True)
        changed = token != previous
        if questions and previous:
            old_attempt, old_status, old_questions = json.loads(previous)
            if old_attempt == receipt["attempt_id"] and old_status == status and isinstance(old_questions, dict):
                changed = any(old_questions.get(qid) != rev for qid, rev in question_versions.items())
                # A single event offers one decision. If its question was
                # answered, deliver the next pending delegation in this batch.
                if not changed and old_questions.keys()-question_versions.keys() and any(
                        q.get('answer_grant_expires') or q.get('answer_until') or q.get('native',{}).get('delegated_until')
                        for q in receipt['pending_questions']):
                    changed = bool(db.execute("""SELECT 1 FROM dsh_decisions d JOIN questions q
                        ON q.dispatch_id=d.dispatch AND q.question_id=d.qid AND q.attempt_id=d.attempt
                        WHERE d.dispatch=? AND d.owner=? AND d.event_id IS NULL AND d.nonce IS NOT NULL
                        AND q.state='open' LIMIT 1""",(dispatch,conversation)).fetchone())
        if actionable and changed:
            event_id = terminal_events.identity(conversation, dispatch, token)
            if goal and status in followup_hook.TERMINAL:
                stage_goal(db, receipt, event_id)
            followup_hook.save_receipt(artifacts, dispatch, receipt, db=db)
            filename = (
                followup_hook.receipt_filename(dispatch)
                if (questions or stop_warning)
                else followup_hook.notice_receipt_filename(artifacts, dispatch, receipt)
            )
            # Only fixed text and validated identifiers reach the host command wrapper.
            # Modify by MHY, 允许 Antigravity 按规则自主判断常规提问/选项，仅高危或需求分歧时询问用户
            prompt = (f"Monitor event {event_id}. Dispatch {dispatch} is {status}. "
                      f"Read {filename} in this conversation's artifacts. "
                      "Match the dispatch ID. Handle any open question per monitor-dispatch skill. "
                      "Otherwise verify and report the result once. Monitor handles the next event.")
            if stop_warning:
                prompt = (f"Monitor stop {event_id}. Dispatch {dispatch} may still be writing. "
                          "Check get_dispatch_status and the original DSH host before resuming.")
            if questions:
                import dsh_approvals
                prompt = dsh_approvals.event_prompt(db,receipt,event_id,filename,prompt)
            quiet = ""
            if not questions and not stop_warning:
                if terminal_events.requested_abort(db, receipt):
                    quiet = "requested_abort"
                elif terminal_events.read(db, conversation, receipt):
                    quiet = "tool_read"
                elif dispatch_notices.silent(db, receipt):
                    quiet = "reminder_only"
                elif superseded:
                    quiet = "continued"
                elif dsh_alerts.suppress(db, receipt, token):
                    quiet = "silent"
            if not quiet:
                db.execute("""INSERT OR IGNORE INTO event_outbox(id,dispatch,prompt) SELECT ?,?,?
                              WHERE NOT EXISTS (SELECT 1 FROM event_confirmations WHERE id=?)""",
                           (event_id, dispatch, prompt, event_id))
            followup_hook.register_directory(db, conversation, artifacts)
            if not questions and not stop_warning:
                terminal_events.add(db, event_id, receipt, quiet)
            db.execute("UPDATE jobs SET panel_notified=1 WHERE id=? AND origin='panel' AND panel_notified=0", (dispatch,))
            for qid in questions:
                db.execute("""UPDATE question_notifications SET state='notified',channel='event',notified_ms=?
                    WHERE conversation_id=? AND dispatch_id=? AND question_id=? AND state='pending'""",
                           (routing.now_ms(), conversation, dispatch, qid))
        db.execute("UPDATE event_watches SET dirty=0,delivered=? WHERE dispatch=?",
                   (token if actionable else previous, dispatch))


def accepted(events_dir, owner, prompt):
    """Reconcile a possibly interrupted send against this sidecar's host-owned journal."""
    expected = {"recipientId": owner, "content": prompt}
    # A missing or inaccessible host journal is not proof that a previous
    # send failed. Leave the claim in place until it can be reconciled.
    files = list(events_dir.iterdir())
    unreadable = None
    for path in files:
        if path.suffix == ".json":
            try:
                entry = json.loads(path.read_bytes())
                payload = entry.get("payload") if isinstance(entry, dict) else None
                if isinstance(payload, dict) and not entry.get("error") and payload.get("sendMessage") == expected:
                    return True
            except (OSError, ValueError) as exc:
                unreadable = exc
    if unreadable:
        raise unreadable
    return False


def _refresh_answer_receipt(db, offer):
    """Refresh both question views and the revision, without issuing another wake."""
    import dispatch_status
    owner, dispatch = offer['owner'], offer['dispatch']
    brain = run_models.brain_roots()[0].resolve()
    folder = brain / owner
    path = folder / followup_hook.receipt_filename(dispatch)
    if folder.parent != brain or not path.is_file() or path.resolve() != path:
        return
    previous = json.loads(path.read_bytes())
    if (not isinstance(previous, dict) or previous.get('dispatch_id') != dispatch
            or previous.get('conversation_id') != owner or previous.get('attempt_id') != offer['attempt']):
        return
    receipt = dispatch_status.summary(owner, dispatch, db=db, reconcile=False)
    if receipt['attempt_id'] == offer['attempt'] and any(
            q['question_id'] == offer['qid'] and q.get('answer_until') == offer['deadline']
            for q in receipt['pending_questions']):
        followup_hook.save_receipt(folder, dispatch, receipt, db=db)


def acknowledge(event_id):
    with routing.connection(True) as db:
        for member in terminal_events.members(db, event_id):
            _acknowledge(db, member)


def _acknowledge(db, event_id):
    confirmed = db.execute("""INSERT OR IGNORE INTO event_confirmations SELECT id,dispatch FROM event_outbox
                              WHERE id=?""", (event_id,))
    if confirmed.rowcount:
        import dsh_answers
        offer = dsh_answers.delivered(db, event_id)
        if offer:
            try:
                _refresh_answer_receipt(db, offer)
            except (OSError, ValueError, sqlite3.Error):
                # A locked receipt must not roll back a confirmed host send.
                # The staged copy contains only the grant expiry.
                pass
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_goal_files'").fetchone():
        db.execute("""UPDATE event_goal_files SET confirmed=pending,event_id=NULL
                      WHERE event_id=? AND dispatch IN (SELECT dispatch FROM event_outbox WHERE id=?)""",
                   (event_id, event_id))
    db.execute("DELETE FROM event_outbox WHERE id=?", (event_id,))


def agentapi_command(agentapi=None):
    """Use the host's native executable without passing UTF-8 paths through cmd.exe."""
    if isinstance(agentapi, (list, tuple)):
        return list(agentapi) or None
    injected = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE")
    if injected and Path(injected).is_file():
        return [injected, "agentapi"]
    found = agentapi or shutil.which("agentapi")
    if not found:
        return None
    path = Path(found)
    if os.name == "nt" and path.suffix.lower() in (".bat", ".cmd"):
        # Only unwrap a simple forwarding shim. Preserve custom wrappers with other commands.
        try:
            text = path.read_text(encoding="utf-8-sig")
            match = re.fullmatch(r'\s*(?:@?echo[ \t]+off\s+)?@?"([^"\r\n]+\.exe)"[ \t]+agentapi[ \t]+%\*\s*',
                                 text, re.IGNORECASE)
            if match and Path(match[1]).is_absolute() and Path(match[1]).is_file():
                return [match[1], "agentapi"]
        except (OSError, UnicodeError):
            pass
    return [str(found)]


def send_agentapi(agentapi, owner, message, *, timeout):
    command = agentapi_command(agentapi)
    if not command:
        raise FileNotFoundError("agentapi not found")
    return subprocess.run([*command, "send-message", owner, message], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=timeout)


def agentapi_diagnostic(response):
    raw = response.stderr or b""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            raw = raw.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")
    detail = " ".join(raw.split())[:400]
    if detail:
        try:
            detail = dsh_alerts.clean(detail)
        except ValueError:
            detail = "[redacted]"
    return f"agentapi exited {response.returncode}" + (f": {detail}" if detail else "")


def _delivery_log(stage, **fields):
    # The caller supplies only correlation IDs, counts and timing. Never log
    # the host command line, diagnostic payload or chat contents.
    try:
        print("Monitor delivery " + json.dumps(dict(ts=routing.now_ms(),pid=os.getpid(),stage=stage,**fields)),
              file=sys.stderr,flush=True)
    except OSError:
        pass


class DeliveryPool:
    """Only the listener thread touches SQLite, idle state and the module generation."""
    def __init__(self, workers=4):
        self.instance = os.urandom(8).hex()
        self.pool = ThreadPoolExecutor(workers, thread_name_prefix="monitor-send")
        self.limit = workers
        self.active = {}
        self.last_owner = None
        self.last_failure = None

    def available(self, owner):
        return owner not in self.active and len(self.active) < self.limit

    def submit(self, owner, agentapi, message, timeout, confirm):
        if not self.available(owner):
            raise RuntimeError("Delivery slot not reserved")
        key = hashlib.sha256(message.encode()).hexdigest()[:16]
        started = time.monotonic()
        self.active[owner] = (self.pool.submit(send_agentapi, agentapi, owner, message, timeout=timeout),
                              confirm, key, started)
        _delivery_log("send", instance=self.instance, event=key, inflight=len(self.active), timeout=timeout)
        self.last_owner = owner

    def collect(self):
        for owner, (future, confirm, key, started) in list(self.active.items()):
            if future.done():
                del self.active[owner]
                fields = dict(instance=self.instance,event=key,elapsed_ms=round((time.monotonic()-started)*1000))
                try:
                    response = future.result()
                    fields["code"] = response.returncode
                    confirmed = confirm(response)
                    _delivery_log("confirmed" if confirmed else "unconfirmed", **fields)
                except Exception as exc:
                    self.last_failure = type(exc).__name__
                    _delivery_log("pending", error=self.last_failure, **fields)

    def close(self):
        self.pool.shutdown(wait=True)
        self.collect()


def deliver_one(owner, agentapi, events_dir, *, allow_wait=False, pool=None):
    with routing.connection() as db:
        row = terminal_events.select(db, owner, allow_wait=allow_wait)
    if row is None:
        return
    event_id, prompt, attempted = row["id"], row["prompt"], row["attempted_ms"]
    delegated = prompt.startswith("Monitor delegation ")
    if attempted and accepted(events_dir, owner, prompt):
        acknowledge(event_id)
        return
    # A previously attempted send can still finish. Never repeat a live offer
    # inside the reconciliation window, but let stale offers return to the panel.
    waiting = attempted and routing.now_ms() - attempted < terminal_events.RETRY_MS
    if waiting and not delegated:
        return
    status, artifacts = host_state(owner)
    if status != "CASCADE_RUN_STATUS_IDLE" or not artifacts:
        return
    with routing.connection(True) as db:
        if row != terminal_events.select(db, owner, allow_wait=allow_wait):
            return
        if prompt.startswith("Monitor stop ") and not db.execute(
                "SELECT 1 FROM jobs WHERE id=? AND status='running' AND cancel_requested=1",(row["dispatch"],)).fetchone():
            db.execute("DELETE FROM event_outbox WHERE id=?", (event_id,))
            return
        if delegated:
            import dsh_approvals
            if not dsh_approvals.delivery_current(db, owner, row):
                db.execute("DELETE FROM event_outbox WHERE id=?", (event_id,))
                db.execute("UPDATE event_watches SET dirty=1, delivered='' WHERE dispatch=?", (row["dispatch"],))
                return
            if waiting:
                return
        prompt = terminal_events.claim(db, owner, row, artifacts)
    if pool:
        pool.submit(owner, agentapi, prompt, 60, lambda response: _confirm_send(event_id, owner, prompt, response))
        return True
    return _confirm_send(event_id, owner, prompt, send_agentapi(agentapi, owner, prompt, timeout=60))


def _confirm_send(event_id, owner, prompt, response):
    if response.returncode:
        raise RuntimeError(f"{agentapi_diagnostic(response)} (event {event_id})")
    reply = json.loads(response.stdout)
    payload = reply.get("response") if isinstance(reply, dict) else None
    delivered = payload.get("sendMessage") if isinstance(payload, dict) else None
    if delivered != {"recipientId": owner, "content": prompt}:
        raise ValueError(f"Unconfirmed agentapi response for event {event_id}")
    acknowledge(event_id)
    return True


def process_owner(owner, idle_since, agentapi, events_dir, *, pool=None):
    with routing.connection() as db:
        pending = db.execute("""SELECT 1 FROM event_outbox JOIN event_watches USING(dispatch)
                                WHERE owner=? LIMIT 1""", (owner,)).fetchone()
    status, artifacts = host_state(owner)
    if artifacts:
        with routing.connection() as db:
            pending_archives = has_checkpoints(db) and db.execute(
                "SELECT 1 FROM goal_checkpoints WHERE saved=0 LIMIT 1").fetchone()
        if pending_archives:
            try:
                with routing.connection(True) as db:
                    archive_checkpoints(db, owner, artifacts)
            except (OSError, ValueError, sqlite3.Error):
                pass  # Retry separately, without delaying an approval.
    if status != "CASCADE_RUN_STATUS_IDLE":
        idle_since.pop(owner, None)
        dsh_automation.reconcile_delivery(owner, events_dir)
        if artifacts:
            with routing.connection() as db:
                terminals = db.execute("""SELECT 1 FROM event_watches w JOIN jobs j ON j.id=w.dispatch
                    WHERE w.owner=? AND w.dirty=1 AND j.status IN ('completed','failed','aborted')
                    AND NOT EXISTS (SELECT 1 FROM event_outbox o WHERE o.dispatch=w.dispatch)
                    LIMIT 1""", (owner,)).fetchone()
            if terminals:
                with routing.connection(True) as db:
                    stage(db, owner, artifacts, terminals_only=True)
        return
    now = time.monotonic()
    if now - idle_since.setdefault(owner, now) < .75:
        return
    if pending:
        # Read the host journal without monopolizing the job writer. A batch
        # shares its prompt, so only one reconciliation per attempt is needed.
        with routing.connection() as db:
            attempts = db.execute("""SELECT min(o.id),o.prompt FROM event_outbox o
                JOIN event_watches w USING(dispatch) JOIN event_terminals t ON t.id=o.id
                WHERE w.owner=? AND o.attempted_ms<>0 GROUP BY o.prompt""", (owner,)).fetchall()
        for event_id, prompt in attempts:
            if accepted(events_dir, owner, prompt):
                acknowledge(event_id)
    with routing.connection(True) as db:
        if pending:
            # Retire pre-upgrade progress events. Check attempted deliveries first.
            legacy = db.execute("""SELECT o.* FROM event_outbox o JOIN event_watches w USING(dispatch)
                WHERE w.owner=? AND o.prompt LIKE 'Monitor event %. DSH goal progress for dispatch %'""",(owner,)).fetchall()
            for event in legacy:
                outcome = ('confirmed' if accepted(events_dir, owner, event['prompt']) else 'uncertain') if event['attempted_ms'] else 'archived'
                db.execute("""CREATE TABLE IF NOT EXISTS archived_progress(id TEXT PRIMARY KEY,
                    dispatch TEXT REFERENCES jobs(id) ON DELETE CASCADE, outcome TEXT)""")
                db.execute("INSERT OR IGNORE INTO archived_progress VALUES(?,?,?)",(event['id'],event['dispatch'],outcome))
                prior = artifacts / followup_hook.receipt_filename(event['dispatch'])
                if prior.is_file():
                    followup_hook.save(artifacts / ('monitor-goal-' + followup_hook.key(event['id']) + '.json'),
                                       json.loads(prior.read_bytes()))
                db.execute("DELETE FROM event_outbox WHERE id=?", (event['id'],))
                db.execute("UPDATE event_watches SET dirty=1,delivered='' WHERE dispatch=?", (event['dispatch'],))
            # Supersede only unsent question reminders. Anything previously
            # attempted must be reconciled against the host journal first.
            for dispatch, event, previous in db.execute("""SELECT w.dispatch,o.id,w.delivered
                    FROM event_watches w JOIN event_outbox o USING(dispatch)
                    WHERE w.owner=? AND w.dirty AND o.attempted_ms=0""", (owner,)).fetchall():
                if not previous or json.loads(previous)[1] != "awaiting_user":
                    continue
                import dispatch_status
                latest = dispatch_status.summary(owner, dispatch, db=db, reconcile=False)
                signature = [latest["attempt_id"], latest["interaction_state"],
                             {q["question_id"]: q["revision"] for q in latest["pending_questions"]}]
                if signature != json.loads(previous):
                    db.execute("DELETE FROM event_outbox WHERE id=? AND attempted_ms=0", (event,))
                    db.execute("UPDATE event_watches SET delivered='' WHERE dispatch=?", (dispatch,))
            terminal_events.recover(db, owner)
        stage(db, owner, artifacts)
        pending = db.execute("""SELECT 1 FROM event_outbox JOIN event_watches USING(dispatch)
                                WHERE owner=? LIMIT 1""", (owner,)).fetchone()
    if pool and not pool.available(owner):
        return
    if pending:
        if deliver_one(owner, agentapi, events_dir, allow_wait=True, pool=pool):
            idle_since.pop(owner, None)
    elif owner in dsh_automation.owners():
        dsh_automation.deliver(owner,artifacts,agentapi,events_dir, **({"pool":pool} if pool else {}))
        idle_since.pop(owner, None)
    else:
        idle_since.pop(owner, None)


def listener_status():
    """Read the generation published by the lock holder, never infer it from disk."""
    try:
        with routing.connection(timeout=.15) as db:
            if not listener_ready(db, check_record=False):
                return {"state": "inactive"}
            pid, port = db.execute("SELECT pid,port FROM event_listeners WHERE owner='*'").fetchone()
        status = dict(state="unconfirmed", pid=pid)
        try:
            record = read_listener_record()
            if (record.get("pid") == pid and record.get("port") == port
                    and isinstance(record.get("build"), str) and len(record["build"]) == 24
                    and _owns_listener_lease(pid, record)):
                status.update(state="registered", loaded_build=record["build"])
                if isinstance(record.get("heartbeat"), int):
                    status.update({k:record.get(k) for k in ("heartbeat","instance","last_scan","pending_chats","inflight","last_failure")})
                    if routing.now_ms()-record["heartbeat"] > 20000:
                        status["state"] = "stalled"
        except (ValueError, OSError):
            pass  # Legacy listener, or a startup in progress.
        return status
    except (OSError, sqlite3.Error, TypeError):
        return {"state": "unavailable"}


def _listener_generation(previous):
    """Reload between deliveries, under the installation lock and the existing listener lease."""
    import importlib
    import updates

    root = Path(__file__).resolve().parent
    if not (root / "plugin.json").is_file() or updates._updating(root):
        return None
    build = updates.runtime_build(root)
    if not build or build == previous:
        return None
    with updates.install_lock(root, timeout=.05):
        if updates._updating(root) or not updates.installed_version(root):
            return None
        build = updates.runtime_build(root)
        if not build or build == previous:
            return None
        # Only this single-threaded App sidecar replaces its own Python modules.
        # The outer loop keeps the same process, UDP socket and exclusive lock.
        def local(name, module):
            path = getattr(module, "__file__", None)
            return name != "__main__" and path and Path(path).is_relative_to(root)

        old = {k: v for k, v in sys.modules.copy().items() if local(k, v)}
        try:
            for name in old:
                sys.modules.pop(name, None)
            importlib.invalidate_caches()
            loaded = runpy.run_path(str(root / "event_followup.py"))
            handler = loaded.get("_listen")
            if not callable(handler):
                raise ValueError("Restart the Monitor sidecar to load this older version")
            if updates._updating(root) or updates.runtime_build(root) != build:
                raise BlockingIOError("Monitor changed while the listener was loading")
            return handler, build
        except BaseException:
            for name, module in sys.modules.copy().items():
                if local(name, module):
                    sys.modules.pop(name, None)
            sys.modules.update(old)
            raise


def _listen(sock, agentapi, events_dir, build):
    pool = DeliveryPool()
    try:
        return _delivery_loop(sock, agentapi, events_dir, build, pool)
    finally:
        pool.close()


def _delivery_loop(sock, agentapi, events_dir, build, pool):
    # The journal and SQLite outbox survive generation changes. Never reload
    # between sending a notification and recording its acknowledgement.
    with routing.connection(True) as db:
        install_schema(db)
    try:
        followup_hook.save(routing.database().parent / ".monitor-listener.json",
                           dict(pid=os.getpid(), port=sock.getsockname()[1], build=build, dsh_alerts=2, heartbeat=routing.now_ms()))
    except OSError as exc:
        print(f"Monitor listener status unavailable: {exc}", file=sys.stderr)
    idle_since = {}
    last_scan = None
    _delivery_log("registered", instance=pool.instance)
    recover_at = heartbeat_at = 0
    import updates
    probe = updates.RuntimeProbe()
    reloading = False
    check_at = time.monotonic() + 3
    while True:
        pool.collect()
        if time.monotonic() >= check_at:
            try:
                root = Path(__file__).resolve().parent
                changed = not build or updates._updating(root) or probe.read(root, time.monotonic()) != build
                reloading = bool(pool.active and build and changed)
                if changed and not pool.active:
                    replacement = _listener_generation(build)
                    if replacement:
                        return replacement
            except BlockingIOError:
                pass  # An installer is still committing. Keep the old loop alive.
            except Exception as exc:
                print(f"Monitor listener reload deferred: {exc}", file=sys.stderr, flush=True)
                check_at = time.monotonic() + 60
                continue
            check_at = time.monotonic() + 3
        if time.monotonic() >= recover_at:
            routing.reap_interrupted()
            recover_at = time.monotonic() + 60
        with routing.connection() as db:
            owners = [r[0] for r in db.execute("""SELECT owner FROM event_watches WHERE dirty=1
                UNION SELECT owner FROM event_outbox JOIN event_watches USING(dispatch)""")]
            if has_checkpoints(db):
                owners.extend(r[0] for r in db.execute("""SELECT DISTINCT j.conversation
                    FROM goal_checkpoints c JOIN jobs j ON j.id=c.dispatch WHERE c.saved=0""") if r[0] not in owners)
            # Older writers did not signal the socket after a commit.
            active_legacy = legacy_table(db) and db.execute("""SELECT 1 FROM event_upgrade_calls u
                LEFT JOIN jobs j ON j.id=u.dispatch AND j.conversation=u.owner
                WHERE (u.submitted=0 AND u.created>=?) OR j.status IN ('pending','running') LIMIT 1""",
                (routing.now_ms()-120000,)).fetchone()
        try:
            import dsh_answers
            dsh_answers.tick()
            dsh_automation.tick()
            dispatch_notices.tick()
            owners.extend(x for x in dsh_automation.owners() if x not in owners)
            last_scan = routing.now_ms()
        except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
            print(f"Monitor schedule check deferred: {exc}",file=sys.stderr,flush=True)
        if time.monotonic() >= heartbeat_at:
            record = dict(pid=os.getpid(), port=sock.getsockname()[1], build=build, dsh_alerts=2,
                          heartbeat=routing.now_ms(), instance=pool.instance, last_scan=last_scan,
                          pending_chats=len(owners), inflight=len(pool.active),
                          last_failure=pool.last_failure)
            try:
                followup_hook.save(routing.database().parent / ".monitor-listener.json", record)
            except OSError:
                print("Monitor heartbeat write failed", file=sys.stderr, flush=True)
            heartbeat_at = time.monotonic() + 5
        if pool.last_owner in owners:
            split = owners.index(pool.last_owner)+1
            owners = owners[split:] + owners[:split]
        for owner in owners:
            if reloading or owner in pool.active:
                continue
            try:
                process_owner(owner, idle_since, agentapi, events_dir, pool=pool)
            except (ValueError, OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
                pool.last_failure = type(exc).__name__
                print(f"Monitor delivery pending ({pool.last_failure})", file=sys.stderr, flush=True)
        sock.settimeout(.35 if owners or active_legacy or pool.active else 3)
        try:
            sock.recv(1024)
        except socket.timeout:
            pass


def serve(agentapi, events_dir):
    directory = routing.database().parent
    directory.mkdir(parents=True, exist_ok=True)
    # Two host windows may launch the same listener on reload. The lock
    # owner alone delivers the outbox. A second launch is a successful no-op.
    with ExitStack() as stack:
        try:
            lease = stack.enter_context(locked(directory / ".monitor-event-sidecar.lock", timeout=.5))
        except OSError as exc:
            # The previous dispatch_log can still be loaded mid-upgrade.
            if not isinstance(exc, getattr(dispatch_log, "LockBusy", ())):
                raise
            return
        # Persist the current holder before reading the old registration.
        lease.truncate(1)
        lease.write(str(os.getpid()).encode("ascii"))
        lease.flush()
        _serve_locked(agentapi, events_dir)


def _serve_locked(agentapi, events_dir):
    import updates
    build = updates.monitor.loaded_build
    if globals().get("_recovery") in ("busy", "deferred"):
        build = ""  # The helper can finish an interrupted install after startup.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        with routing.connection(True) as db:
            install_schema(db)
            # Publish the lease data before another process can observe this PID.
            followup_hook.save(routing.database().parent / ".monitor-listener.json",
                               dict(pid=os.getpid(), port=sock.getsockname()[1], build=build, dsh_alerts=2, heartbeat=routing.now_ms()))
            db.execute("INSERT OR REPLACE INTO event_listeners VALUES ('*',?,?)",
                       (sock.getsockname()[1], os.getpid()))
        handler = _listen
        try:
            while True:
                handler, build = handler(sock, agentapi, events_dir, build)
        finally:
            with routing.connection(True) as db:
                db.execute("DELETE FROM event_listeners WHERE owner='*' AND pid=?", (os.getpid(),))


def supervise(*, stall_seconds=45, poll_seconds=2):
    """The App owns this process. Only replace an owned, exited or stalled listener."""
    directory = routing.database().parent
    directory.mkdir(parents=True, exist_ok=True)
    pause = 1
    while True:
        try:
            with locked(directory / ".monitor-supervisor.lock", wait=False):
                while True:
                    start = time.monotonic()
                    child = subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),"--managed"],
                                             stdin=subprocess.PIPE)
                    _delivery_log("started", child=child.pid)
                    last_progress, seen = start, None
                    try:
                        while child.poll() is None:
                            time.sleep(poll_seconds)
                            try:
                                row = read_listener_record()
                            except (OSError, ValueError):
                                row = {}
                            beat = row.get("heartbeat") if row.get("pid") == child.pid else None
                            if isinstance(beat, int) and beat != seen:
                                last_progress, seen = time.monotonic(), beat
                            elif time.monotonic() - last_progress > stall_seconds:
                                print("Monitor listener stalled, restarting", file=sys.stderr, flush=True)
                                break
                    finally:
                        child.stdin.close()
                        try:
                            child.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait()
                    _delivery_log("exited", child=child.pid, code=child.returncode, elapsed_ms=round((time.monotonic()-start)*1000))
                    pause = 1 if time.monotonic()-start > 30 else min(15,pause*2)
                    time.sleep(pause)
        except dispatch_log.LockBusy:
            time.sleep(5)


def _watch_parent(pipe):
    # A private pipe is inherited only by this worker. App shutdown closes it,
    # including on Windows, where SIGTERM handlers may never run.
    try:
        os.read(pipe,1)
    finally:
        os._exit(0)


def _monitor_parent():
    # Windows cannot duplicate an inherited stdin pipe while another thread is
    # blocked in ReadFile. Isolate the private channel before launching senders.
    pipe = os.dup(0)
    with open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), 0)
    threading.Thread(target=_watch_parent, args=(pipe,), daemon=True).start()


if __name__ == "__main__":
    followup_hook.use_server_home()
    data_dir = Path(os.environ["ANTIGRAVITY_EXECUTABLE_DATA_DIR"])
    agentapi = agentapi_command()
    if not data_dir.is_absolute() or not agentapi:
        sys.exit("Monitor event follow-up must run as an Antigravity App sidecar.")
    if "--supervise" in sys.argv:
        supervise()
    if "--managed" in sys.argv:
        if os.name == "nt":
            # No sender spawned by a crashed managed listener should outlive it.
            from windows_job import protect_windows_children
            try:
                protect_windows_children()
            except OSError:
                print("Monitor sender containment unavailable",file=sys.stderr,flush=True)
        _monitor_parent()
    serve(agentapi, data_dir.parent / "events")
