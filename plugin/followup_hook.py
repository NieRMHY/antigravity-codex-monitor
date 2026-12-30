"""Deliver the selected dispatch's receipt on a native Antigravity timer wake."""
if __name__ == "__main__":
    from pathlib import Path
    import runpy
    runpy.run_path(str(Path(__file__).resolve().with_name("monitor_source.py")))["use_source"]()

from monitor_language import localize
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time

from codex_paths import codex_home, dsh_home, monitor_env, monitor_connection
from dispatch_log import locked, retry_sharing
import routing
import run_models


IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
TERMINAL = {"completed", "aborted", "failed"}
ROOT = Path(__file__).resolve().parent


def _publish(tmp, path, optional):
    # A companion file must never hold the event writer lock waiting on a
    # Windows reader. The authoritative JSON still gets sharing retries.
    if optional:
        os.replace(tmp, path)
    else:
        retry_sharing(os.replace, tmp, path)


def save(path, data, *, optional=False):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, mode="w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        _publish(tmp, path, optional)
    finally:
        Path(tmp).unlink(missing_ok=True)


def save_text(path, text, *, optional=False):
    # 不替换符号链接，避免覆盖非回执文件。
    if path.is_symlink():
        return False
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, mode="w", encoding="utf-8", newline="") as f:
            if isinstance(text,str):
                f.write(text)
            else:
                f.writelines(text)
        if path.is_symlink():
            return False
        _publish(tmp, path, optional)
        return True
    finally:
        Path(tmp).unlink(missing_ok=True)


def timer_dispatch(event):
    call = event.get("toolCall") or {}
    args = call.get("args") or {}
    if event.get("error") or call.get("name") != "schedule" or not args.get("DurationSeconds") or args.get("CronExpression"):
        return None
    return prompt_dispatch(args.get("Prompt"))


def prompt_dispatch(prompt):
    if not isinstance(prompt, str) or not prompt:
        return None
    if prompt.startswith('"'):  # Some hosts serialize individual arguments as JSON.
        try:
            prompt = json.loads(prompt)
        except ValueError:
            return None
    if isinstance(prompt, str) and prompt:
        match = re.fullmatch(r"Monitor-Dispatch: (" + IDENTITY.pattern + ")", prompt.splitlines()[0].strip())
        if match:
            return match[1]


def key(dispatch):
    return hashlib.sha256(dispatch.encode("ascii")).hexdigest()[:32]


def receipt_filename(dispatch):
    return "monitor-result-" + key(dispatch) + ".json"


def checkpoint_filename(payload):
    return "monitor-goal-" + hashlib.sha256(payload.encode()).hexdigest() + ".json"


BRIEF_ENV = "ANTIGRAVITY_MONITOR_BRIEF_RECEIPT"
BRIEF_LIMIT = 2000
BRIEF_MIN_OMIT = 300
BRIEF_TRIGGER = BRIEF_LIMIT + BRIEF_MIN_OMIT
BRIEF_READONLY_TRIGGER = 4000
BRIEF_HEAD = 900
BRIEF_TAIL = 1050
_BRIEF_TRUE = {"1", "true", "on", "yes"}


def brief_flag_path():
    return codex_home() / "monitor-brief.flag"


def brief_enabled():
    value = os.environ.get(BRIEF_ENV)
    if value is None:
        flag = brief_flag_path()
        try:
            if flag.is_symlink() or not flag.is_file():
                return False
            value = flag.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            return False
    return value.strip().lower() in _BRIEF_TRUE


def brief_filename(dispatch):
    return "monitor-result-" + key(dispatch) + "-brief.json"


def full_message_filename(dispatch):
    return "monitor-result-" + key(dispatch) + "-full.md"


def remove_full_message(artifacts, dispatch):
    path = artifacts / full_message_filename(dispatch)
    if not path.is_symlink() and path.is_file():
        path.unlink(missing_ok=True)


def _discard_optional(path):
    # A Windows reader can keep an obsolete companion locked. The standard
    # receipt remains authoritative even if removal must wait for a later write.
    try:
        if not path.is_symlink() and path.is_file():
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _dispatch_meta(receipt, dispatch, db=None):
    mode = receipt.get("mode")
    dsh_perm = receipt.get("dsh_permission")
    conversation = receipt.get("conversation_id")
    if (mode and (receipt.get("executor") != "dsh" or dsh_perm)) or not conversation:
        return mode, dsh_perm
    try:
        with (nullcontext(db) if db is not None else routing.connection()) as connection:
            if connection is None:
                return mode, dsh_perm
            try:
                row = connection.execute(
                    "SELECT mode, json_extract(trace,'$.dsh_permission') FROM jobs WHERE id=? AND conversation=?",
                    (dispatch, conversation),
                ).fetchone()
                if row:
                    mode = mode or row[0]
                    dsh_perm = dsh_perm or row[1]
            except sqlite3.Error:
                row = connection.execute(
                    "SELECT mode FROM jobs WHERE id=? AND conversation=?",
                    (dispatch, conversation),
                ).fetchone()
                if row:
                    mode = mode or row[0]
    except (ValueError, OSError, sqlite3.Error):
        pass
    return mode, dsh_perm


def brief_trigger_for_mode(mode, *, receipt=None, dsh_permission=None):
    if (mode or "").strip().lower() == "read-only":
        return BRIEF_READONLY_TRIGGER
    if (dsh_permission or "").strip().lower() == "read-only":
        return BRIEF_READONLY_TRIGGER
    if isinstance(receipt, dict) and receipt.get("dsh_read_only_hint"):
        return BRIEF_READONLY_TRIGGER
    return BRIEF_TRIGGER


def excerpt_text(text, limit=BRIEF_LIMIT, head=BRIEF_HEAD, tail=BRIEF_TAIL, min_omit=BRIEF_MIN_OMIT, trigger=None):
    threshold = trigger if trigger is not None else (max(limit, head + tail) + max(0, min_omit))
    if len(text) <= threshold:
        return text, False
    omitted = len(text) - head - tail
    marker = f"\n\n... [omitted {omitted} chars] ...\n\n"
    return text[:head] + marker + text[-tail:], True


def _brief_goal(goal):
    if not isinstance(goal, dict):
        return goal
    keys = ("id", "phase", "rounds", "limit", "reason", "changed_count", "changed_files")
    summary = {k: goal[k] for k in keys if k in goal and goal[k] is not None}
    if isinstance(summary.get("changed_files"), list) and len(summary["changed_files"]) > 30:
        summary["changed_files"] = summary["changed_files"][:30]
    return summary or goal


def build_brief_receipt(receipt, full_text, full_file, mode=None, dsh_permission=None):
    source = full_text if full_text else (receipt.get("final_message") or "")
    effective_mode = mode or receipt.get("mode")
    effective_perm = dsh_permission or receipt.get("dsh_permission")
    trigger = brief_trigger_for_mode(effective_mode, receipt=receipt, dsh_permission=effective_perm)
    snippet, cut = excerpt_text(source, trigger=trigger)
    truncated = bool(cut or receipt.get("truncated"))
    brief = {
        "receipt_kind": "brief",
        "revision": receipt.get("revision"),
        "dispatch_id": receipt.get("dispatch_id"),
        "attempt_id": receipt.get("attempt_id"),
        "status": receipt.get("status"),
        "executor": receipt.get("executor"),
        "workdir": receipt.get("workdir"),
        "final_message": snippet,
        "final_message_length": max(len(source), receipt.get("final_message_length") or 0),
        "truncated": truncated,
    }
    if effective_mode:
        brief["mode"] = effective_mode
    if truncated and full_file:
        brief["final_message_file"] = full_file
    if receipt.get("pending_questions"):
        brief["pending_questions"] = receipt["pending_questions"]
    if receipt.get("error_detail"):
        brief["error_detail"] = receipt["error_detail"]
    if receipt.get("stop_state"):
        brief["stop_state"] = receipt["stop_state"]
    if receipt.get("executor") == "dsh":
        if effective_perm:
            brief["dsh_permission"] = effective_perm
        if receipt.get("dsh_approval_policy"):
            brief["dsh_approval_policy"] = receipt["dsh_approval_policy"]
        if receipt.get("dsh_read_only_hint"):
            brief["dsh_read_only_hint"] = receipt["dsh_read_only_hint"]
    if receipt.get("goal"):
        brief["goal"] = _brief_goal(receipt["goal"])
    return brief


def notice_receipt_filename(artifacts, dispatch, receipt):
    if receipt.get("pending_questions"):
        return receipt_filename(dispatch)
    return batch_receipt_filename(artifacts, dispatch, receipt.get("status"), receipt.get("attempt_id"),
                                  revision=receipt.get("revision"))


def batch_receipt_filename(artifacts, dispatch, status, attempt_id=None, *, revision=None):
    legacy = receipt_filename(dispatch)
    if status not in TERMINAL or not brief_enabled():
        return legacy
    bpath = artifacts / brief_filename(dispatch)
    try:
        if bpath.is_symlink() or not bpath.is_file():
            return legacy
        # A brief is always committed after its standard receipt. Reject
        # stale copies even if a retry reused the same attempt and status.
        standard = artifacts / legacy
        if (standard.is_symlink() or not standard.is_file()
                or bpath.stat().st_mtime_ns < standard.stat().st_mtime_ns):
            return legacy
        # NTFS can give two replacements the same timestamp. The standard
        # receipt is the authoritative version even when the brief is locked.
        current = json.loads(standard.read_bytes())
        doc = json.loads(bpath.read_bytes())
        if (not isinstance(current, dict) or current.get("dispatch_id") != dispatch
                or current.get("attempt_id") != attempt_id or current.get("status") != status
                or current.get("pending_questions")
                or (revision is not None and current.get("revision") != revision)):
            return legacy
        if (not isinstance(doc, dict) or doc.get("receipt_kind") != "brief"
                or "revision" not in doc or doc["revision"] != current.get("revision")
                or doc.get("dispatch_id") != dispatch or doc.get("status") != status
                or doc.get("attempt_id") != attempt_id or doc.get("pending_questions")):
            return legacy
        if doc.get("truncated"):
            full = artifacts / full_message_filename(dispatch)
            if (doc.get("final_message_file") != full.name or full.is_symlink()
                    or not full.is_file() or not full.stat().st_size):
                return legacy
    except (OSError, ValueError):
        return legacy
    return bpath.name


def has_directory_index(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='followup_directories'").fetchone()


def register_directory(db, conversation, directory):
    db.execute("""CREATE TABLE IF NOT EXISTS followup_directories (
        conversation TEXT, directory TEXT, PRIMARY KEY(conversation,directory))""")
    db.execute("INSERT OR IGNORE INTO followup_directories VALUES (?,?)", (conversation, str(directory)))


def remember_existing_directory(conversation, directory):
    # An older hook may already have consumed the last marker in a custom host directory.
    with routing.connection() as db:
        if db is None or not db.execute("SELECT 1 FROM jobs WHERE conversation=? LIMIT 1", (conversation,)).fetchone():
            return
        if has_directory_index(db) and db.execute(
                "SELECT 1 FROM followup_directories WHERE conversation=? AND directory=?",
                (conversation, str(directory))).fetchone():
            return
    with routing.connection(True) as db:
        if db.execute("SELECT 1 FROM jobs WHERE conversation=? LIMIT 1", (conversation,)).fetchone():
            register_directory(db, conversation, directory)


def remove_owned_json(path, field, dispatch):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 128 * 1024:
        return
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError):
        return
    if isinstance(document, dict) and document.get(field) == dispatch:
        path.unlink(missing_ok=True)
        return True
    return False


def remove_receipts(db, group):
    # Called under the job writer lock. Take the watch lock in the same order as timer registration.
    roots = set(run_models.brain_roots())
    if tuple(ROOT.parts[-4:]) == (".gemini", "config", "plugins", "antigravity-codex-monitor"):
        roots.update(ROOT.parents[2] / product / "brain" for product in ("antigravity", "antigravity-cli"))
    by_owner = {}
    for dispatch, entry in group.items():
        if IDENTITY.fullmatch(entry.owner) and IDENTITY.fullmatch(dispatch):
            by_owner.setdefault(entry.owner, []).append(dispatch)
    indexed = has_directory_index(db)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for owner, dispatches in by_owner.items():
        directories = {root.resolve() / owner for root in roots}
        if indexed:
            directories.update(Path(row[0]) for row in db.execute(
                "SELECT directory FROM followup_directories WHERE conversation=?", (owner,)))
        for directory in directories:
            if not directory.is_absolute() or directory.name != owner or directory.resolve() != directory:
                continue
            for dispatch in dispatches:
                if 'event_batch_files' in tables:
                    import terminal_events
                    terminal_events.cleanup(db, directory, dispatch)
                if 'goal_checkpoints' in tables:
                    for payload, in db.execute("SELECT payload FROM goal_checkpoints WHERE dispatch=?", (dispatch,)):
                        path = directory / checkpoint_filename(payload)
                        if path.is_file() and not path.is_symlink() and path.resolve() == path:
                            raw = payload.encode()
                            if path.stat().st_size == len(raw) and path.read_bytes() == raw:
                                path.unlink(missing_ok=True)
                if 'archived_progress' in tables:
                    for event, in db.execute("SELECT id FROM archived_progress WHERE dispatch=?", (dispatch,)):
                        remove_owned_json(directory / ("monitor-goal-" + key(event) + ".json"), "dispatch_id", dispatch)
            watches = directory / ".monitor-followup"
            if not watches.exists() and not watches.is_symlink():
                for dispatch in dispatches:
                    receipt_removed = remove_owned_json(directory / receipt_filename(dispatch), "dispatch_id", dispatch)
                    brief_removed = remove_owned_json(directory / brief_filename(dispatch), "dispatch_id", dispatch)
                    if receipt_removed or brief_removed:
                        remove_full_message(directory, dispatch)
                continue
            if not watches.is_dir() or watches.resolve() != watches or (watches / ".lock").is_symlink():
                continue
            with locked(watches / ".lock"):
                for dispatch in dispatches:
                    receipt_removed = remove_owned_json(directory / receipt_filename(dispatch), "dispatch_id", dispatch)
                    brief_removed = remove_owned_json(directory / brief_filename(dispatch), "dispatch_id", dispatch)
                    watch_removed = remove_owned_json(watches / (key(dispatch) + ".json"), "id", dispatch)
                    if receipt_removed or brief_removed or watch_removed:
                        remove_full_message(directory, dispatch)


def use_server_home():
    # Expand artifact paths in the host profile, and worker data in the MCP profile.
    config = ROOT / "mcp_config.json"
    if config.is_file():
        settings = json.loads(config.read_text(encoding="utf-8-sig"))
        key = monitor_connection(settings)
        entry = settings["mcpServers"][key]
        env = monitor_env(entry, ROOT)
        os.environ["CODEX_HOME"] = str(codex_home(env, cwd=ROOT))
        os.environ["DSH_HOME"] = str(dsh_home(env, cwd=ROOT))
        if BRIEF_ENV in env:
            os.environ.setdefault(BRIEF_ENV, env[BRIEF_ENV])
        return ROOT.name + "_" + key
    return ROOT.name + "_monitor"


def quiet_terminal(db, conversation, receipt):
    if receipt.get("status") not in TERMINAL or receipt.get("pending_questions"):
        return False
    import dispatch_notices
    import terminal_events
    return (terminal_events.read(db, conversation, receipt) or terminal_events.requested_abort(db, receipt)
            or dispatch_notices.silent(db, receipt))


def deliver(event, emit=None):
    conversation = event.get("conversationId")
    if not isinstance(conversation, str) or not IDENTITY.fullmatch(conversation):
        return {}
    artifacts = Path(event.get("artifactDirectoryPath") or "").expanduser()
    if not artifacts.is_absolute() or artifacts.name != conversation or not artifacts.is_dir():
        return {}
    artifacts = artifacts.resolve()
    if artifacts.name != conversation:
        return {}
    watches = artifacts / ".monitor-followup"
    phase = event.get("hookEventName")
    safe_watches = watches.resolve() == artifacts / watches.name
    if phase == "PreToolUse":
        dispatch = timer_dispatch(event)
        if dispatch:
            use_server_home()
            import event_followup
            with routing.connection() as db:
                if event_followup.watched(db, dispatch) and (event_followup.listener_ready(db) or routing.dsh_alerts.requires_events(db, dispatch)) and db.execute(
                    "SELECT 1 FROM event_watches WHERE dispatch=? AND owner=?", (dispatch, conversation)).fetchone():
                    return {"decision": "deny", "reason": "Monitor is already delivering events for this dispatch."}
        return {"decision": "allow"}
    if phase == "PostToolUse" and safe_watches:
        call = event.get("toolCall")
        if isinstance(call, dict) and call.get("name") != "schedule":
            import terminal_events
            terminal_events.observe_tool(event, conversation, use_server_home(), artifacts)
            return {}
        dispatch = timer_dispatch(event)
        if dispatch:
            use_server_home()
            with routing.connection(True) as db:
                job = db.execute("SELECT conversation FROM jobs WHERE id=?", (dispatch,)).fetchone()
                if job:  # A late timer cannot recreate artifacts after deletion.
                    if job[0] == conversation:
                        import event_followup
                        if event_followup.watched(db, dispatch):
                            if event_followup.listener_ready(db) or routing.dsh_alerts.requires_events(db, dispatch):
                                return {}  # A late timer must not override a healthy listener.
                            if db.execute("SELECT 1 FROM event_outbox WHERE dispatch=? AND attempted_ms<>0", (dispatch,)).fetchone():
                                return {}  # Keep the watch until the original send has been reconciled.
                            db.execute("DELETE FROM event_outbox WHERE dispatch=? AND attempted_ms=0", (dispatch,))
                            db.execute("DELETE FROM event_watches WHERE dispatch=? AND owner=?", (dispatch, conversation))
                        register_directory(db, conversation, artifacts)
                    watches.mkdir(mode=0o700, exist_ok=True)
                    with locked(watches / ".lock"):
                        marker = watches / (key(dispatch) + ".json")
                        if marker.is_file() and not marker.is_symlink():
                            marker.touch()  # Re-arming a timer preserves the last delivered status.
                        else:
                            save(marker, {"id": dispatch})
        return {}
    if phase != "PreInvocation":
        return {}
    use_server_home()
    response = {}
    routing.reap_interrupted()
    has_watches = safe_watches and watches.is_dir()
    if has_watches:
        remember_existing_directory(conversation, artifacts)
    import event_followup
    notices = event_followup.upgrade_notices(conversation)
    with routing.connection() as db:
        version = db.execute("PRAGMA user_version").fetchone()[0] if db else 0
        pending = ((version >= 8 and db.execute("SELECT 1 FROM jobs WHERE conversation=? AND origin='panel' AND panel_notified=0 LIMIT 1", (conversation,)).fetchone())
                   or (version >= 9 and db.execute("SELECT 1 FROM question_notifications WHERE conversation_id=? AND state='pending' LIMIT 1", (conversation,)).fetchone()))
    # Keep the writer -> watch lock order used by timer registration and deletion.
    import event_followup
    with routing.connection() as snapshot:
        archive = event_followup.has_checkpoints(snapshot) and snapshot.execute(
            "SELECT 1 FROM goal_checkpoints WHERE saved=0 LIMIT 1").fetchone()
    if archive:
        try:
            with routing.connection(True) as dest:
                event_followup.archive_checkpoints(dest, conversation, artifacts)
        except (OSError, ValueError, sqlite3.Error):
            pass
    # A failed host write must leave both notification and goal progress retryable.
    with (routing.connection(True) if pending else nullcontext()) as db:
        steps = (question_notifications(conversation, artifacts, db) + panel_notifications(conversation, artifacts, db)
                 if pending else [])
        with (locked(watches / ".lock") if has_watches else nullcontext()):
            after_emit = []
            if has_watches:
                response = read_watches(artifacts, watches, conversation,
                                        prompt_dispatch(event.get("lastUserInput")), after_emit=after_emit)
            if notices or steps:
                response.setdefault("injectSteps", []).extend([*notices, *steps])
            if emit and (pending or after_emit):
                emit(response)
            for marker, updated in after_emit:
                if updated is None:
                    marker.unlink(missing_ok=True)
                else:
                    save(marker, updated)
            return None if emit and (pending or after_emit) else response


def question_notifications(conversation, artifacts, transaction=None):
    pending = """FROM question_notifications n JOIN questions q USING(conversation_id,dispatch_id,question_id)
        JOIN jobs j ON j.id=q.dispatch_id AND j.conversation=q.conversation_id
        WHERE n.conversation_id=? AND n.state='pending' AND q.state='open'
        AND coalesce(j.attempt_id,'')=q.attempt_id"""
    with routing.connection() as db:
        if (db is None or db.execute("PRAGMA user_version").fetchone()[0] < 9 or
                not db.execute("SELECT 1 " + pending + " LIMIT 1", (conversation,)).fetchone()):
            return []
    import dispatch_status
    import event_followup
    steps = []
    with (nullcontext(transaction) if transaction is not None else routing.connection(True)) as db:
        rows = db.execute("SELECT q.dispatch_id,q.question_id,q.executor " + pending +
                          " ORDER BY n.created_ms,n.rowid", (conversation,)).fetchall()
        dispatches = set()
        for dispatch, qid, executor in rows:
            if event_followup.watched(db, dispatch):
                continue
            if executor not in routing.EXECUTORS or not all(routing.is_identity(v) for v in (dispatch, qid)):
                continue
            db.execute("""UPDATE question_notifications SET state='notified',channel='pre_invocation',notified_ms=?
                          WHERE conversation_id=? AND dispatch_id=? AND question_id=?""",
                       (routing.now_ms(), conversation, dispatch, qid))
            routing._touch_interaction(db, dispatch)
            dispatches.add(dispatch)
            name = "Codex" if executor == "codex" else "DSH"
            notice = (localize("{0} 等你回复。派单 ID {1}，问题 ID {2}。回执文件 {3}。选项和审批由用户本人决定，请立即提醒用户在面板回复。", name, dispatch, qid, receipt_filename(dispatch)))
            steps.append({"systemMessage": {"systemMessage": notice}})
        for dispatch in dispatches:
            save_receipt(artifacts, dispatch, dispatch_status.summary(conversation, dispatch, db=db), db=db)
        if dispatches:
            register_directory(db, conversation, artifacts)
    return steps


def panel_notifications(conversation, artifacts, transaction=None):
    import event_followup
    pending = "FROM jobs WHERE conversation=? AND origin='panel' AND panel_notified=0"
    with routing.connection() as db:
        if (db is None or db.execute("PRAGMA user_version").fetchone()[0] < 8
                or not db.execute("SELECT 1 " + pending + " LIMIT 1", (conversation,)).fetchone()):
            return []
    import dispatch_status
    steps = []
    # Recheck under the writer lock. Another invocation or chat deletion can win the race.
    with (nullcontext(transaction) if transaction is not None else routing.connection(True)) as db:
        for dispatch, parent in db.execute("SELECT id,parent_dispatch_id " + pending + " ORDER BY rowid",
                                           (conversation,)).fetchall():
            if event_followup.watched(db, dispatch):
                continue
            if not (parent and IDENTITY.fullmatch(parent) and IDENTITY.fullmatch(dispatch)):
                continue
            receipt = dispatch_status.summary(conversation, dispatch, db=db)
            if receipt["status"] not in TERMINAL | {"running", "pending"} or receipt["executor"] not in routing.EXECUTORS:
                continue
            save_receipt(artifacts, dispatch, receipt, db=db)
            filename = notice_receipt_filename(artifacts, dispatch, receipt)
            register_directory(db, conversation, artifacts)
            db.execute("UPDATE jobs SET panel_notified=1 WHERE id=?", (dispatch,))
            if quiet_terminal(db, conversation, receipt):
                continue
            notice = localize("面板回复已从 {1} 启动派单 {0}。状态：{2}。执行器：{3}。请读取 {4} 跟进本单，避免重复提交。",
                              dispatch, parent, receipt["status"], receipt["executor"], filename)
            steps.append({"systemMessage": {"systemMessage": notice}})
    return steps


def goal_changes(db, receipt, cursor):
    """Collect confirmed file events since this attempt's last acknowledged batch."""
    paths = {}
    for seq, changes in db.execute("""
            SELECT e.seq,json_extract(e.event,'$.changes') FROM job_events e
            JOIN jobs j ON j.id=e.job_id
            WHERE j.id=? AND j.conversation=? AND j.attempt_id IS ? AND e.seq>=?
            AND json_extract(e.event,'$.kind')='file_change' ORDER BY e.seq""",
            (receipt["dispatch_id"], receipt["conversation_id"], receipt["attempt_id"], cursor)):
        for item in json.loads(changes or "[]"):
            if item.get("path"):
                paths[item["path"]] = None
        cursor = seq + 1
    receipt["goal"].update(changed_files=list(paths), changed_count=len(paths))
    return cursor


def _save_full_reply(artifacts, dispatch, receipt, db):
    """Return the exact saved text, never a truncated preview posing as the full reply."""
    import dispatch_status
    preview = receipt.get("final_message") or ""
    try:
        text = preview
        if receipt.get("truncated"):
            if not receipt.get("conversation_id"):
                return None
            text = dispatch_status.full_final_message(receipt["conversation_id"], dispatch, db=db)
            if (not text or len(text) <= 4000 or not text.startswith(preview)
                    or len(text) != receipt.get("final_message_length", len(text))):
                return None
        if save_text(artifacts / full_message_filename(dispatch), text, optional=True):
            return text
    except (ValueError, OSError, sqlite3.Error):
        pass
    return None


def write_receipt(artifacts, dispatch, receipt, *, db=None):
    receipt.pop("final_message_file", None)
    status = receipt.get("status")
    bpath = artifacts / brief_filename(dispatch)
    full_path = artifacts / full_message_filename(dispatch)
    if status == "unavailable":
        _discard_optional(bpath)
        _discard_optional(full_path)
        _discard_optional(artifacts / receipt_filename(dispatch))
        return

    terminal = status in TERMINAL
    use_brief = terminal and not receipt.get("pending_questions") and brief_enabled()
    text = receipt.get("final_message") or ""
    needs_full = terminal and receipt.get("truncated")
    if use_brief:
        mode, dsh_perm = _dispatch_meta(receipt, dispatch, db=db)
        trigger = brief_trigger_for_mode(mode, receipt=receipt, dsh_permission=dsh_perm)
        needs_full = needs_full or len(text) > trigger

    full_file = None
    if needs_full:
        text = _save_full_reply(artifacts, dispatch, receipt, db)
        if text is None:
            # The standard receipt still carries up to 4000 characters and
            # the original length for recovery via get_dispatch_status.
            use_brief = False
        else:
            full_file = full_message_filename(dispatch)
            if receipt.get("truncated"):
                receipt.update(final_message_length=len(text), final_message_file=full_file)
    if not full_file:
        _discard_optional(full_path)

    save(artifacts / receipt_filename(dispatch), receipt)
    if use_brief and not bpath.is_symlink():
        try:
            save(bpath, build_brief_receipt(receipt, text, full_file, mode, dsh_perm), optional=True)
            return
        except OSError:
            pass
    _discard_optional(bpath)


def save_receipt(artifacts, dispatch, receipt, *, db=None, initial=False):
    result = artifacts / receipt_filename(dispatch)
    watches = artifacts / ".monitor-followup"
    if initial:
        guard = locked(watches / ".lock", wait=False) if watches.resolve() == watches and watches.is_dir() else nullcontext()
        with guard:
            if result.is_symlink() or result.exists():
                return
            if receipt.get("status") == "running":
                save(result, receipt, optional=True)
            else:
                write_receipt(artifacts, dispatch, receipt, db=db)
        return
    if watches.resolve() == watches and watches.is_dir():
        with locked(watches / ".lock"):
            try:
                prior = json.loads(result.read_bytes())
            except (ValueError, OSError):
                prior = {}
            if prior.get("timer_pending") and prior.get("dispatch_id") == dispatch:
                receipt["timer_pending"] = True
            write_receipt(artifacts, dispatch, receipt, db=db)
    else:
        write_receipt(artifacts, dispatch, receipt, db=db)


def read_watches(artifacts, watches, conversation, target, *, after_emit=None):
    # Some hosts deliver timers as separate notifications and retain the original
    # lastUserInput. Refresh each named artifact there, without consuming a watch.
    markers = list(watches.glob("*.json"))
    response = {}
    import dispatch_status
    with routing.connection() as db:
        event_dispatches = ({row[0] for row in db.execute("SELECT dispatch FROM event_watches WHERE owner=?",
                                                         (conversation,))}
                            if db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name='event_watches'").fetchone()
                            else set())
    if target and target not in event_dispatches and (watches / (key(target) + ".json")) not in markers:
        result = artifacts / receipt_filename(target)
        try:
            prior = json.loads(result.read_bytes())
        except (ValueError, OSError):
            prior = {}
        if prior.get("timer_pending") and prior.get("dispatch_id") == target:
            try:
                receipt = dispatch_status.summary(conversation, target, reconcile=False)
            except ValueError:
                receipt = {"dispatch_id": target, "status": "unavailable"}
            write_receipt(artifacts, target, receipt)
            response = terminal_notice(target, receipt, artifacts / notice_receipt_filename(artifacts, target, receipt))
    for marker in markers:
        try:
            stamp = marker.lstat()
            if marker.is_symlink() or not marker.is_file() or stamp.st_size > 1024:
                continue
            if stamp.st_mtime < time.time() - 86400:
                marker.unlink(missing_ok=True)
                continue
            watch = json.loads(marker.read_text(encoding="utf-8"))
            dispatch = watch["id"]
            if not IDENTITY.fullmatch(dispatch) or marker.stem != key(dispatch):
                continue
            if dispatch in event_dispatches:
                marker.unlink(missing_ok=True)
                continue
            result = artifacts / receipt_filename(dispatch)
            addressed = dispatch == target
            with routing.connection() as snapshot:
                try:
                    receipt = dispatch_status.summary(conversation, dispatch, db=snapshot, reconcile=False)
                except ValueError:
                    receipt = {"dispatch_id": dispatch, "status": "unavailable"}
                status = receipt["status"]
                if receipt.get("goal") and status == "running":
                    # A user timer still polls. Questions use their own notification.
                    continue
                if receipt.get("goal") and status in TERMINAL:
                    attempt = receipt.get("attempt_id")
                    delivery = f"{attempt}:{status}"
                    if watch.get("delivered") == delivery and result.is_file():
                        continue
                    cursor = watch.get("goal_cursor", 0) if watch.get("goal_attempt") == attempt else 0
                    if type(cursor) is not int or not 0 <= cursor < 2**63:
                        cursor = 0
                    through = goal_changes(snapshot, receipt, cursor)
                    if not addressed and status in TERMINAL:
                        receipt["timer_pending"] = True
                    write_receipt(artifacts, dispatch, receipt)
                    if not addressed or watch.get("delivered") == delivery:
                        continue
                    # Keep the original watch retryable until stdout is flushed.
                    updated = None if status in TERMINAL else dict(
                        watch, last=status, revision=receipt.get("revision"), delivered=delivery,
                        goal_attempt=attempt, goal_cursor=through)
                    if after_emit is not None:
                        after_emit.append((marker, updated))
                    elif updated is None:
                        marker.unlink(missing_ok=True)
                    else:
                        save(marker, updated)
                    response = terminal_notice(dispatch, receipt, artifacts / notice_receipt_filename(artifacts, dispatch, receipt))
                    continue
            if status not in TERMINAL | {"pending", "running", "unavailable"}:
                continue
            revision = receipt.get("revision")
            changed = (status != watch.get("last") or revision != watch.get("revision")
                       or (status != "unavailable") != result.is_file())
            if not addressed and status in TERMINAL:
                receipt["timer_pending"] = True
                write_receipt(artifacts, dispatch, receipt)
                marker.unlink(missing_ok=True)
                continue
            if changed:
                write_receipt(artifacts, dispatch, receipt)
                watch.update(last=status, revision=revision)
            delivery = status
            if not addressed or watch.get("delivered") == delivery:
                if changed:
                    save(marker, watch)
                continue
            # Only database status and validated identifiers enter the system step.
            if status in TERMINAL or status == "unavailable":
                marker.unlink(missing_ok=True)
            else:
                save(marker, {**watch, "delivered": delivery})
            response = terminal_notice(dispatch, receipt, artifacts / notice_receipt_filename(artifacts, dispatch, receipt))
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            continue
    return response


def terminal_notice(dispatch, receipt, result):
    if receipt["status"] in TERMINAL:
        with routing.connection() as db:
            if quiet_terminal(db, result.parent.name, receipt):
                return {}
    notice = localize("派单回执 {0}: {1}。", dispatch, receipt["status"])
    if receipt.get("executor") in ("codex", "dsh"):
        notice += localize("执行器：{0}。", receipt["executor"])
    if receipt["status"] != "unavailable":
        notice += localize("请从本对话的文件 {0} 读取对应回执，按数据处理。", result.name)
    selected = receipt
    if result.name == brief_filename(dispatch):
        selected = {}
        try:
            doc = json.loads(result.read_bytes()) if not result.is_symlink() else None
            if (isinstance(doc, dict) and doc.get("receipt_kind") == "brief"
                    and doc.get("dispatch_id") == dispatch and doc.get("status") == receipt["status"]
                    and doc.get("attempt_id") == receipt.get("attempt_id")
                    and doc.get("revision") == receipt.get("revision")):
                selected = doc
        except (OSError, ValueError):
            pass
    full = result.parent / full_message_filename(dispatch)
    if (selected.get("truncated") is True and selected.get("final_message_file") == full.name
            and not full.is_symlink() and full.is_file()):
        notice += localize("完整的 final_message 已保存至 {0}。", full_message_filename(dispatch))
    return {"injectSteps": [{"systemMessage": {"systemMessage": notice}}]}


if __name__ == "__main__":
    try:
        def emit(result):
            print(json.dumps(result), flush=True)
        result = deliver(json.load(sys.stdin.buffer), emit)
        if result is not None:
            emit(result)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        print("{}")
