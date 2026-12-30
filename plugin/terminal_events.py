"""Coalescing and read acknowledgements for ordinary terminal events only."""
import hashlib
import json
import re
import sqlite3

import followup_hook
from mcp_input import decode_object, unpack_native
import routing

QUIET_MS = 5000
MAX_DELAY_MS = 10000
RETRY_MS = 90000


def install(db):
    # Retain the four-column v2.8.12 outbox and its per-event identities.
    db.execute("""CREATE TABLE IF NOT EXISTS event_terminals(
        id TEXT PRIMARY KEY REFERENCES event_outbox(id) ON DELETE CASCADE,
        attempt TEXT, status TEXT NOT NULL, ready INTEGER NOT NULL, batch TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS terminal_batch ON event_terminals(batch) WHERE batch IS NOT NULL")
    db.execute("""CREATE TABLE IF NOT EXISTS event_archives(
        id TEXT PRIMARY KEY, dispatch TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, owner TEXT NOT NULL,
        attempt TEXT, status TEXT NOT NULL, archived INTEGER NOT NULL, quiet TEXT NOT NULL, batch TEXT,
        last_attempt INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS terminal_quiet ON event_archives(owner,quiet,archived) WHERE batch IS NULL")
    db.execute("CREATE INDEX IF NOT EXISTS terminal_dispatch ON event_archives(dispatch)")
    db.execute("CREATE INDEX IF NOT EXISTS terminal_history ON event_archives(dispatch)")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='event_outbox'").fetchone():
        db.execute("""CREATE TRIGGER IF NOT EXISTS event_attempt AFTER UPDATE OF attempted_ms ON event_outbox
            WHEN NEW.attempted_ms<>0 BEGIN
                UPDATE event_archives SET last_attempt=NEW.attempted_ms, attempts=attempts+1 WHERE id=NEW.id;
            END""")
    db.execute("""CREATE TABLE IF NOT EXISTS event_tool_reads(
        id TEXT PRIMARY KEY, dispatch TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        tool TEXT NOT NULL, confirmed INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS event_batch_files(
        dispatch TEXT REFERENCES jobs(id) ON DELETE CASCADE, batch TEXT, PRIMARY KEY(dispatch,batch))""")


def identity(owner, dispatch, token):
    return hashlib.sha256(json.dumps([owner, dispatch, token]).encode()).hexdigest()


def delivery(db, dispatch):
    """Report only the current attempt. A batch ID alone is not proof of delivery."""
    tables = {r[0] for r in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
        AND name IN ('event_archives','event_outbox','event_confirmations')""")}
    if 'event_archives' not in tables:
        return None
    # A timer-only profile may have archived tool results but no event sidecar.
    pending = "(SELECT attempted_ms FROM event_outbox WHERE id=a.id)" if 'event_outbox' in tables else "NULL"
    sent = "EXISTS(SELECT 1 FROM event_confirmations WHERE id=a.id)" if 'event_confirmations' in tables else "0"
    row = db.execute(f"""SELECT a.quiet,a.batch,{pending},{sent} FROM event_archives a
        JOIN jobs j ON j.id=a.dispatch AND j.conversation=a.owner AND j.attempt_id IS a.attempt AND j.status=a.status
        WHERE a.dispatch=? ORDER BY a.rowid DESC LIMIT 1""", (dispatch,)).fetchone()
    if row is None:
        if ("event_outbox" in tables and db.execute("SELECT 1 FROM sqlite_master WHERE name='event_watches'").fetchone()
                and db.execute("""SELECT 1 FROM event_watches w JOIN jobs j ON j.id=w.dispatch
                    WHERE w.dispatch=? AND w.dirty AND j.status IN ('aborted','failed','completed')""",(dispatch,)).fetchone()):
            return dict(state='staging',batch='',reason='')
        return None
    quiet, batch, attempted, confirmed = row
    state = ('delivered' if confirmed else 'confirming' if attempted else 'queued' if attempted == 0
             else 'tool_read' if quiet == 'tool_read' else 'archived')
    return dict(state=state, batch=batch or '', reason=quiet)


def read(db, owner, receipt):
    if receipt.get('status') != 'failed' or receipt.get('pending_questions') or not db:
        return False
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='event_tool_reads'").fetchone():
        return False
    token = json.dumps([receipt.get('attempt_id'), 'failed', {}])
    key = identity(owner, receipt['dispatch_id'], token)
    return bool(db.execute("SELECT 1 FROM event_tool_reads WHERE id=?", (key,)).fetchone())


def requested_abort(db, receipt):
    return (receipt.get('status') == 'aborted' and not receipt.get('pending_questions') and db
            and db.execute("PRAGMA user_version").fetchone()[0] >= 6
            and db.execute("""SELECT 1 FROM jobs WHERE id=? AND attempt_id IS ?
                AND status='aborted' AND cancel_requested=1""",
                (receipt['dispatch_id'], receipt.get('attempt_id'))).fetchone())


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _initial_timer_receipt(owner, artifacts, did, attempt=None):
    """Make the advertised file readable before the first scheduled wake."""
    import dispatch_status
    import event_followup

    if not routing.is_identity(did) or not routing.database().is_file():
        return
    path = artifacts / followup_hook.receipt_filename(did)
    with routing.connection(True, timeout=1) as db:
        # A late hook must not replace an existing receipt, re-arm a timer,
        # claim delivery or publish another conversation's result.
        if (path.is_symlink() or path.exists() or event_followup.watched(db, did)
                or not db.execute("""SELECT 1 FROM jobs WHERE id=? AND conversation=?
                    AND (? IS NULL OR attempt_id=?)""", (did, owner, attempt, attempt)).fetchone()):
            return
        snapshot = dispatch_status.summary(owner, did, db=db, reconcile=False)
        followup_hook.register_directory(db, owner, artifacts)
        followup_hook.save_receipt(artifacts, did, snapshot, db=db)


def _batch_receipts(owner, artifacts, args):
    import batch_dispatch

    batch = args.get('batch_id')
    if not routing.is_identity(batch) or not routing.database().is_file():
        return
    try:
        request = batch_dispatch._digest([args.get('tasks'), args.get('followup_mode','auto')])
    except (ValueError, TypeError, RecursionError):
        return
    import dispatch_status
    import event_followup
    # One ownership check and one directory registration for the whole hook.
    # Serialize with deletes and terminal writers. Never wait for a timer file.
    with routing.connection(True, timeout=1) as db:
        if not batch_dispatch.installed(db):
            return
        rows = db.execute("""SELECT b.did,b.attempt,j.executor,j.updated,j.status,j.interaction_revision,
                json_extract(j.trace,'$.batch_launch') AS stage
            FROM dispatch_batch_items b JOIN dispatch_batches a ON b.owner=a.owner AND b.batch=a.batch
            JOIN jobs j ON j.id=b.did AND j.attempt_id=b.attempt AND j.conversation=b.owner
            WHERE b.owner=? AND b.batch=? AND a.request=? ORDER BY b.position""", (owner,batch,request)).fetchall()
        registered = False
        for row in rows:
            did = row["did"]
            path = artifacts / followup_hook.receipt_filename(did)
            if path.is_symlink() or path.exists() or event_followup.watched(db,did):
                continue
            try:
                if not registered:
                    followup_hook.register_directory(db,owner,artifacts)
                    registered = True
                if row["status"] == "running" and row["stage"] in ("queued","starting") and not row["interaction_revision"]:
                    snapshot = dict(dispatch_id=did,attempt_id=row["attempt"],conversation_id=owner,
                        executor=row["executor"],status="running",launch_state=row["stage"],
                        updated_ms=row["updated"],interaction_state="running",pending_questions=[],
                        native_session_id=None,can_resume=False)
                else:
                    snapshot = dispatch_status.summary(owner,did,db=db,reconcile=False)
                followup_hook.save_receipt(artifacts,did,snapshot,db=db,initial=True)
            except (OSError,ValueError,sqlite3.Error):
                # A later scheduled read can regenerate this item by ID.
                continue


def observe_tool(event, owner, server, artifacts):
    """Only the host's successful PostToolUse response can acknowledge a failure.

    Never treat the tool input, a panel read, or a server constructing the
    response as proof that an answer reached this particular chat.
    """
    if event.get('hookEventName') != 'PostToolUse' or event.get('error') or event.get('isError'):
        return
    call = _object(event.get('toolCall'))
    args = _object(call.get('args'))
    name = call.get('name')
    if name == 'call_mcp_tool':
        if args.get('ServerName') not in (server, json.dumps(server)):
            return
        tool = str(args.get('ToolName')).strip('"')
        try:
            args = decode_object(args.get('Arguments'))
        except (ValueError, RecursionError):
            return
    elif isinstance(name, str):
        if "Arguments" in args:
            try:
                args = unpack_native({k: v for k, v in args.items() if k != "toolSummary"})
            except (ValueError, RecursionError):
                return
        for prefix in ('mcp_'+server+'_', server+'_', server+'.'):
            if name.startswith(prefix):
                tool = name[len(prefix):]
                break
        else:
            return
    else:
        return
    if tool not in ('open_codex_monitor', 'open_codex_monitor_batch', 'continue_monitor_dispatch', 'get_dispatch_status'):
        return
    if (args.get('conversation_id', owner) != owner or args.get('origin', 'agent') == 'panel'
            or args.get('final_message_offset') is not None
            or args.get('final_message_limit') is not None):
        return
    result = _object(event.get('toolResult') or event.get('toolResponse') or event.get('result'))
    if result.get('isError') or result.get('error') or (result.get('truncated') and tool != 'open_codex_monitor_batch'):
        return
    body = _object(result.get('structuredContent', result))
    if tool == 'open_codex_monitor_batch':
        if body.get('conversation_id', owner) == owner and not body.get('error') and not body.get('dashboard_error'):
            _batch_receipts(owner, artifacts, args)
        return
    # Some desktop versions return only display text. The host-bound chat
    # and its own database, never that text, determine file ownership/content.
    if (tool in ('open_codex_monitor', 'continue_monitor_dispatch')
            and args.get('prompt' if tool == 'open_codex_monitor' else 'reply')
            and body.get('conversation_id', owner) == owner and not body.get('error')
            and not body.get('dashboard_error') and body.get('followup_mode', 'timer') == 'timer'):
        reported = _object(body.get('dispatch_receipt'))
        if reported.get('recipient', owner) == owner:
            did = args.get('dispatch_id')
            if not did and tool == 'continue_monitor_dispatch' and args.get('parent_dispatch_id') == reported.get('parent_dispatch_id'):
                did = reported.get('dispatch_id')
            if did == reported.get('dispatch_id', did):
                _initial_timer_receipt(owner, artifacts, did)
    if not result:
        return
    if tool == 'get_dispatch_status' and 'structuredContent' not in result and result.get('content'):
        content = result['content']
        if not isinstance(content, list) or len(content) != 1 or _object(content[0]).get('type') != 'text':
            return
        body = _object(_object(content[0]).get('text'))
    if body.get('dashboard_error') or body.get('error') or body.get('conversation_id') != owner:
        return
    receipt = body if tool == 'get_dispatch_status' else _object(body.get('dispatch_receipt'))
    did, attempt = receipt.get('dispatch_id'), receipt.get('attempt_id')
    if (receipt.get('status') != 'failed' or receipt.get('recipient', owner) != owner
            or receipt.get('interaction_state', 'failed') != 'failed' or receipt.get('pending_questions')
            or receipt.get('truncated') or receipt.get('has_more') or receipt.get('goal')
            or receipt.get('final_message_offset') is not None
            or not routing.is_identity(did) or not routing.is_identity(attempt)
            or (args.get('dispatch_id') != did and not (tool == 'continue_monitor_dispatch'
                and not args.get('dispatch_id') and args.get('parent_dispatch_id')
                and args['parent_dispatch_id'] == receipt.get('parent_dispatch_id')))):
        return
    # A stale result for an earlier attempt and a keep-route sender never
    # consume the new recipient's event.
    with routing.connection(True, timeout=1) as db:
        if not db.execute("""SELECT 1 FROM jobs WHERE id=? AND attempt_id=? AND conversation=?
                AND status='failed' AND json_extract(trace,'$.goal') IS NULL""", (did, attempt, owner)).fetchone():
            return
        install(db)
        key = identity(owner, did, json.dumps([attempt, 'failed', {}]))
        db.execute("INSERT OR IGNORE INTO event_tool_reads VALUES(?,?,?,?)", (key, did, tool, routing.now_ms()))
        # A staged receipt stays archived. Marking the watch delivered here
        # would skip the archive when the tool wins the race with staging.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='event_outbox'").fetchone():
            if db.execute("DELETE FROM event_outbox WHERE id=? AND dispatch=? AND attempted_ms=0", (key, did)).rowcount:
                db.execute("UPDATE event_archives SET quiet='tool_read' WHERE id=? AND batch IS NULL", (key,))
        # A retained 2.8.12 listener can read the legacy watch cursor
        # but cannot interpret event_tool_reads. Stage first, never advance
        # that cursor if the write fails or an earlier send is unresolved.
        import event_followup
        db.execute("SAVEPOINT tool_receipt")
        try:
            if event_followup.watched(db, did):
                event_followup.stage(db, owner, artifacts, terminals_only=True, only=did)
            else:
                import dispatch_status
                snapshot = dispatch_status.summary(owner, did, db=db, reconcile=False)
                if read(db, owner, snapshot):
                    followup_hook.save_receipt(artifacts, did, snapshot, db=db)
                    followup_hook.register_directory(db, owner, artifacts)
                    add(db, key, snapshot, 'tool_read')
        except (OSError, ValueError, sqlite3.Error):
            db.execute("ROLLBACK TO tool_receipt")
        db.execute("RELEASE tool_receipt")


def add(db, event_id, receipt, quiet):
    now = routing.now_ms()
    db.execute("""INSERT OR IGNORE INTO event_archives(id,dispatch,owner,attempt,status,archived,quiet)
        VALUES(?,?,?,?,?,?,?)""",
        (event_id, receipt['dispatch_id'], receipt['conversation_id'], receipt['attempt_id'],
         receipt['status'], now, quiet))
    if quiet:
        return
    db.execute("""INSERT OR IGNORE INTO event_terminals(id,attempt,status,ready)
        SELECT id,?,?,? FROM event_outbox WHERE id=?""",
        (receipt['attempt_id'], receipt['status'], now, event_id))


def recover(db, owner):
    """Adopt only untouched v2.8.12 terminals whose stored token matches."""
    rows = db.execute("""SELECT o.id,o.dispatch,o.prompt,w.delivered,j.cancel_requested,j.attempt_id,j.updated
        FROM event_outbox o JOIN event_watches w USING(dispatch) JOIN jobs j ON j.id=o.dispatch
        LEFT JOIN event_terminals t ON t.id=o.id WHERE w.owner=? AND t.id IS NULL
        AND o.attempted_ms=0 AND o.prompt LIKE 'Monitor event %'""", (owner,)).fetchall()
    for row in rows:
        key, did, prompt, token, cancelled, current, updated = row
        if not token or identity(owner, did, token) != key:
            continue
        try:
            attempt, status, questions = json.loads(token)
        except (ValueError, TypeError):
            continue
        if (questions or status not in followup_hook.TERMINAL
                or not prompt.startswith(f"Monitor event {key}. Dispatch {did} is {status}. ")):
            continue
        quiet = ""
        if cancelled and current == attempt and status == 'aborted':
            quiet = 'requested_abort'
        elif db.execute("SELECT 1 FROM event_tool_reads WHERE id=?", (key,)).fetchone():
            quiet = 'tool_read'
        ready = min(updated, routing.now_ms())
        db.execute("""INSERT OR IGNORE INTO event_archives(id,dispatch,owner,attempt,status,archived,quiet)
                   VALUES(?,?,?,?,?,?,?)""",
                   (key, did, owner, attempt, status, ready, quiet))
        if quiet:
            db.execute('DELETE FROM event_outbox WHERE id=?', (key,))
        else:
            db.execute("INSERT OR IGNORE INTO event_terminals VALUES(?,?,?,?,NULL)",
                       (key, attempt, status, ready))


def select(db, owner, *, allow_wait):
    # Pending decisions and unexpired offers must not queue behind the
    # coalescing window. Keep in-flight batch membership frozen on retry.
    row = db.execute("""SELECT o.*,t.id AS terminal,t.batch FROM event_outbox o
        JOIN event_watches w USING(dispatch) LEFT JOIN event_terminals t ON t.id=o.id
        WHERE w.owner=? AND (NOT ? OR t.id IS NULL OR o.attempted_ms=0 OR o.attempted_ms<=?)
        ORDER BY CASE WHEN o.prompt LIKE 'Monitor delegation %' THEN 0
        WHEN t.id IS NULL AND o.attempted_ms=0 THEN 1 WHEN o.attempted_ms<>0 THEN 2
        ELSE 3 END,o.rowid LIMIT 1""", (owner,allow_wait,routing.now_ms()-RETRY_MS)).fetchone()
    if row and row['terminal'] and not row['attempted_ms'] and allow_wait:
        first, last = db.execute("""SELECT min(t.ready),max(t.ready) FROM event_terminals t
            JOIN event_outbox o ON o.id=t.id JOIN event_watches w USING(dispatch)
            WHERE w.owner=? AND o.attempted_ms=0""", (owner,)).fetchone()
        if first is not None and routing.now_ms() < min(first + MAX_DELAY_MS, last + QUIET_MS):
            return None
    return row


def filename(batch):
    return 'monitor-batch-' + batch + '.json'


def claim(db, owner, row, artifacts):
    """Claim one urgent event or an immutable group of ordinary terminals."""
    stamp = routing.now_ms()
    if row['batch']:
        db.execute("""UPDATE event_outbox SET attempted_ms=? WHERE id IN
            (SELECT id FROM event_terminals WHERE batch=?)""", (stamp, row['batch']))
        return row['prompt']
    if row['terminal'] and not row['attempted_ms']:
        rows = db.execute("""SELECT o.id,o.dispatch,t.attempt,t.status,t.ready FROM event_outbox o
            JOIN event_terminals t ON o.id=t.id JOIN event_watches w USING(dispatch)
            WHERE w.owner=? AND o.attempted_ms=0 ORDER BY o.rowid""", (owner,)).fetchall()
        # A requested stop never starts the delivery clock. Include nearby
        # cancellations as context only when other results already need a wake.
        stopped = db.execute("""SELECT id,dispatch,attempt,status,archived FROM event_archives a
            WHERE owner=? AND quiet='requested_abort' AND batch IS NULL AND archived>=?
            AND NOT EXISTS (SELECT 1 FROM event_archives b WHERE b.dispatch=a.dispatch AND b.rowid>a.rowid)
            ORDER BY rowid""", (owner, min(r[4] for r in rows)-MAX_DELAY_MS)).fetchall()
        if len(rows) + len(stopped) > 1:
            batch = hashlib.sha256(json.dumps([owner, [r[0] for r in rows+stopped]]).encode()).hexdigest()
            entries = [dict(event_id=eid, dispatch_id=did, attempt_id=attempt, status=status,
                            receipt=followup_hook.batch_receipt_filename(artifacts, did, status, attempt),
                            requested_abort=ix>=len(rows))
                       for ix,(eid,did,attempt,status,_) in enumerate(rows+stopped)]
            counts = {s: sum(r['status'] == s for r in entries) for s in sorted(followup_hook.TERMINAL)}
            index = filename(batch)
            followup_hook.save(artifacts/index, dict(batch_id=batch, conversation_id=owner, created_ms=stamp,
                                                    counts=counts, results=entries))
            prompt = (f"Monitor event batch {batch}. {counts['completed']} completed, {counts['failed']} failed, "
                      f"{counts['aborted']} aborted ({len(stopped)} by request). Read {index} in this conversation's artifacts. "
                      "Check the batch ID, then match each listed receipt by dispatch and attempt ID. "
                      "Verify all results and report once. Monitor handles subsequent events.")
            db.executemany("INSERT OR IGNORE INTO event_batch_files VALUES(?,?)",
                           ((r['dispatch_id'],batch) for r in entries))
            db.executemany("UPDATE event_archives SET batch=? WHERE id=?", ((batch,r[0]) for r in rows+stopped))
            db.executemany("UPDATE event_terminals SET batch=? WHERE id=?", ((batch,r[0]) for r in rows))
            db.executemany("UPDATE event_outbox SET attempted_ms=?,prompt=? WHERE id=?",
                           ((stamp,prompt,r[0]) for r in rows))
            return prompt
    db.execute("UPDATE event_outbox SET attempted_ms=? WHERE id=?", (stamp, row['id']))
    return row['prompt']


def members(db, event_id):
    rows = db.execute("""SELECT id FROM event_terminals WHERE batch=(
        SELECT batch FROM event_terminals WHERE id=?)""", (event_id,)).fetchall()
    return [r[0] for r in rows] or [event_id]


def cleanup(db, directory, dispatch):
    """Remove the deleted dispatch from batch indexes without losing siblings."""
    for batch, in db.execute("SELECT batch FROM event_batch_files WHERE dispatch=?", (dispatch,)):
        if not re.fullmatch('[0-9a-f]{64}', batch):
            continue
        path = directory/filename(batch)
        if path.is_symlink() or not path.is_file() or path.resolve() != path:
            continue
        try:
            old = json.loads(path.read_bytes())
        except (ValueError, FileNotFoundError):
            continue
        if (not isinstance(old, dict) or old.get('batch_id') != batch or old.get('conversation_id') != directory.name
                or not isinstance(old.get('results'), list)):
            continue
        kept = [r for r in old['results'] if isinstance(r, dict) and r.get('dispatch_id') != dispatch]
        if kept:
            old['results'] = kept
            old['counts'] = {s:sum(r.get('status') == s for r in kept) for s in sorted(followup_hook.TERMINAL)}
            followup_hook.save(path, old)
        else:
            path.unlink(missing_ok=True)
