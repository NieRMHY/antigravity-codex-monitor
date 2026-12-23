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

import dispatch_log
import dsh_alerts
import dsh_automation
from dispatch_log import locked
import followup_hook
import routing
import run_models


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
    db.execute("""CREATE TABLE IF NOT EXISTS event_confirmations (
        id TEXT PRIMARY KEY, dispatch TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE)""")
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


def listener_ready(db, *, check_record=True):
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='event_listeners'").fetchone():
        return False
    listener = db.execute("SELECT pid,port FROM event_listeners WHERE owner='*'").fetchone()
    if not listener or not routing.worker_alive(listener[0]):
        return False
    if not check_record:
        return True
    try:
        record = json.loads((routing.database().parent / ".monitor-listener.json").read_bytes())
    except FileNotFoundError:
        return True  # A pre-registration-file sidecar may still own this ledger.
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict) or record.get("pid") != listener[0] or record.get("port") != listener[1]:
        return False
    # Both files can be stale if Windows recycled the recorded process ID.
    lease = routing.database().parent / ".monitor-event-sidecar.lock"
    if not lease.is_file():
        return False
    try:
        with locked(lease, wait=False):
            return False
    except dispatch_log.LockBusy:
        return True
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


def stage(db, conversation, artifacts):
    import dispatch_status
    rows = db.execute("SELECT dispatch,delivered FROM event_watches WHERE owner=? AND dirty=1 ORDER BY rowid",
                      (conversation,)).fetchall()
    for dispatch, previous in rows:
        receipt = dispatch_status.summary(conversation, dispatch, db=db, reconcile=False)
        status = receipt["interaction_state"]
        questions = [q["question_id"] for q in receipt["pending_questions"]]
        progress = receipt.get("goal", {}).get("report_ms") if status == "running" else None
        goal = receipt.get("goal")
        # Do not overwrite the receipt that an unconfirmed event points to.
        if goal and db.execute("SELECT 1 FROM event_outbox WHERE dispatch=?", (dispatch,)).fetchone():
            continue
        actionable = bool(progress or questions) or status in followup_hook.TERMINAL
        if status in followup_hook.TERMINAL and db.execute(
                "SELECT 1 FROM jobs WHERE parent_dispatch_id=? AND conversation=? LIMIT 1",
                (dispatch, conversation)).fetchone() and previous and not goal:
            actionable = False
        question_versions = {q["question_id"]: q["revision"] for q in receipt["pending_questions"]}
        token = json.dumps([receipt["attempt_id"], status, progress or question_versions], sort_keys=True)
        changed = token != previous
        if questions and previous:
            old_attempt, old_status, old_questions = json.loads(previous)
            if old_attempt == receipt["attempt_id"] and old_status == status and isinstance(old_questions, dict):
                changed = any(old_questions.get(qid) != rev for qid, rev in question_versions.items())
        if actionable and changed:
            event_id = hashlib.sha256(json.dumps([conversation, dispatch, token]).encode()).hexdigest()
            filename = followup_hook.receipt_filename(dispatch)
            # Only fixed text and validated identifiers reach the host command wrapper.
            # Modify by MHY, 允许 Antigravity 按规则自主判断常规提问/选项，仅高危或需求分歧时询问用户
            prompt = (f"Monitor event {event_id}. Dispatch {dispatch} is {status}. "
                      f"Read {filename} in this conversation's artifacts. "
                      "Match the dispatch ID. Handle any open question per monitor-dispatch skill. "
                      "Otherwise verify and report the result once. Monitor handles the next event.")
            if progress:
                prompt = (f"Monitor event {event_id}. DSH goal progress for dispatch {dispatch}. "
                          f"Read {filename} as data. Report phase, rounds and file changes since the previous report. "
                          "The goal continues automatically. Do not resubmit it.")
            if not dsh_alerts.suppress(db, receipt, token):
                db.execute("""INSERT OR IGNORE INTO event_outbox(id,dispatch,prompt) SELECT ?,?,?
                              WHERE NOT EXISTS (SELECT 1 FROM event_confirmations WHERE id=?)""",
                           (event_id, dispatch, prompt, event_id))
            if goal and (progress or status in followup_hook.TERMINAL):
                stage_goal(db, receipt, event_id)
            followup_hook.save_receipt(artifacts, dispatch, receipt, db=db)
            followup_hook.register_directory(db, conversation, artifacts)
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
    try:
        files = list(events_dir.iterdir())
    except FileNotFoundError:
        return False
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


def acknowledge(event_id):
    with routing.connection(True) as db:
        db.execute("""INSERT OR IGNORE INTO event_confirmations SELECT id,dispatch FROM event_outbox
                      WHERE id=?""", (event_id,))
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
    return subprocess.run([*command, "send-message", owner, message], capture_output=True, timeout=timeout)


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


def deliver_one(owner, agentapi, events_dir):
    with routing.connection() as db:
        row = db.execute("""SELECT o.* FROM event_outbox o JOIN event_watches w USING(dispatch)
                            WHERE w.owner=? ORDER BY o.rowid LIMIT 1""", (owner,)).fetchone()
    if row is None:
        return
    event_id, prompt, attempted = row["id"], row["prompt"], row["attempted_ms"]
    if attempted:
        if accepted(events_dir, owner, prompt):
            acknowledge(event_id)
            return
        # An orphaned agentapi process may still finish after its parent exits.
        if routing.now_ms() - attempted < 90000:
            return
    if host_state(owner)[0] != "CASCADE_RUN_STATUS_IDLE":
        return
    with routing.connection(True) as db:
        if not db.execute("""UPDATE event_outbox SET attempted_ms=? WHERE id=? AND EXISTS
                          (SELECT 1 FROM event_watches WHERE dispatch=event_outbox.dispatch AND owner=?)""",
                          (routing.now_ms(), event_id, owner)).rowcount:
            return
    response = send_agentapi(agentapi, owner, prompt, timeout=60)
    if response.returncode:
        raise RuntimeError(f"{agentapi_diagnostic(response)} (event {event_id})")
    reply = json.loads(response.stdout)
    payload = reply.get("response") if isinstance(reply, dict) else None
    delivered = payload.get("sendMessage") if isinstance(payload, dict) else None
    if delivered != {"recipientId": owner, "content": prompt}:
        raise ValueError(f"Unconfirmed agentapi response for event {event_id}")
    acknowledge(event_id)


def process_owner(owner, idle_since, agentapi, events_dir):
    with routing.connection() as db:
        pending = db.execute("""SELECT 1 FROM event_outbox JOIN event_watches USING(dispatch)
                                WHERE owner=? LIMIT 1""", (owner,)).fetchone()
    status, artifacts = host_state(owner)
    if status != "CASCADE_RUN_STATUS_IDLE":
        idle_since.pop(owner, None)
        return
    now = time.monotonic()
    if now - idle_since.setdefault(owner, now) < .75:
        return
    with routing.connection(True) as db:
        if pending:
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
            pending = db.execute("""SELECT 1 FROM event_outbox JOIN event_watches USING(dispatch)
                                    WHERE owner=? LIMIT 1""", (owner,)).fetchone()
        if not pending:
            stage(db, owner, artifacts)
        alert = owner in dsh_alerts.owners(db) and not db.execute(
            "SELECT 1 FROM event_outbox JOIN event_watches USING(dispatch) WHERE owner=?", (owner,)).fetchone()
    if alert:
        dsh_alerts.deliver(owner, artifacts, agentapi, events_dir)
    elif not pending and owner in dsh_automation.owners():
        with routing.connection() as db:
            if db.execute("SELECT 1 FROM event_outbox JOIN event_watches USING(dispatch) WHERE owner=?",(owner,)).fetchone():
                return
        dsh_automation.deliver(owner,artifacts,agentapi,events_dir)
    else:
        deliver_one(owner, agentapi, events_dir)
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
            record = json.loads((routing.database().parent / ".monitor-listener.json").read_bytes())
            if (isinstance(record, dict) and record.get("pid") == pid and record.get("port") == port
                    and isinstance(record.get("build"), str) and len(record["build"]) == 24):
                status.update(state="registered", loaded_build=record["build"])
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
    # The journal and SQLite outbox survive generation changes. Never reload
    # between sending a notification and recording its acknowledgement.
    try:
        followup_hook.save(routing.database().parent / ".monitor-listener.json",
                           dict(pid=os.getpid(), port=sock.getsockname()[1], build=build, dsh_alerts=1))
    except OSError as exc:
        print(f"Monitor listener status unavailable: {exc}", file=sys.stderr)
    idle_since = {}
    recover_at = 0
    import dsh_watch
    check_watches = False
    watch_tick = 0
    check_at = time.monotonic() + 3
    while True:
        if time.monotonic() >= check_at:
            try:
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
        if check_watches and time.monotonic() >= watch_tick:
            watch_tick = time.monotonic() + 3
            try:
                dsh_watch.tick()
            except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
                print(f"Monitor watch paused: {exc}", file=sys.stderr, flush=True)
        if time.monotonic() >= recover_at:
            routing.reap_interrupted()
            recover_at = time.monotonic() + 60
        with routing.connection() as db:
            owners = [r[0] for r in db.execute("""SELECT owner FROM event_watches WHERE dirty=1
                UNION SELECT owner FROM event_outbox JOIN event_watches USING(dispatch)""")]
            check_watches = dsh_watch.exists(db)
            owners.extend(x for x in dsh_alerts.owners(db) if x not in owners)
            # Older writers did not signal the socket after a commit.
            active_legacy = legacy_table(db) and db.execute("""SELECT 1 FROM event_upgrade_calls u
                LEFT JOIN jobs j ON j.id=u.dispatch AND j.conversation=u.owner
                WHERE (u.submitted=0 AND u.created>=?) OR j.status IN ('pending','running') LIMIT 1""",
                (routing.now_ms()-120000,)).fetchone()
        try:
            dsh_automation.tick()
            owners.extend(x for x in dsh_automation.owners() if x not in owners)
        except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
            print(f"Monitor schedule check deferred: {exc}",file=sys.stderr,flush=True)
        for owner in owners:
            try:
                process_owner(owner, idle_since, agentapi, events_dir)
            except (ValueError, OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
                print(f"Monitor delivery pending for {owner}: {exc}", file=sys.stderr, flush=True)
        sock.settimeout(.35 if owners or active_legacy else 3)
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
            stack.enter_context(locked(directory / ".monitor-event-sidecar.lock", timeout=.5))
        except OSError as exc:
            # The previous dispatch_log can still be loaded mid-upgrade.
            if not isinstance(exc, getattr(dispatch_log, "LockBusy", ())):
                raise
            return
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
                               dict(pid=os.getpid(), port=sock.getsockname()[1], build=build, dsh_alerts=1))
            db.execute("INSERT OR REPLACE INTO event_listeners VALUES ('*',?,?)",
                       (sock.getsockname()[1], os.getpid()))
        handler = _listen
        try:
            while True:
                handler, build = handler(sock, agentapi, events_dir, build)
        finally:
            with routing.connection(True) as db:
                db.execute("DELETE FROM event_listeners WHERE owner='*' AND pid=?", (os.getpid(),))


if __name__ == "__main__":
    followup_hook.use_server_home()
    data_dir = Path(os.environ["ANTIGRAVITY_EXECUTABLE_DATA_DIR"])
    agentapi = agentapi_command()
    if not data_dir.is_absolute() or not agentapi:
        sys.exit("Monitor event follow-up must run as an Antigravity App sidecar.")
    serve(agentapi, data_dir.parent / "events")
