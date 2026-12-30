"""Durable per-conversation choices and dispatches shared by MCP and the worker."""
from monitor_language import localize
import json
import os
import dsh_alerts
import pathlib
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
from executables import cached_codex_version, executable as discover_executable, ready_executable as executable
from codex_paths import codex_home, codex_environment
from dispatch_log import lease_path, worker_alive
from interaction_io import answer_items
import codex_context
import legacy_dispatch
import run_models
import session_routes
import dsh_options
import install_recovery

ROOT = pathlib.Path(__file__).resolve().parent
EXECUTORS = ("codex", "dsh")
DEFAULT_EXECUTORS = ("ask", "codex", "dsh")
WORKSPACE_MODES = ("auto", "in-place", "worktree")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
CODEX_SPEEDS = ("inherit", "fast", "standard")
CODEX_TRANSPORTS = ("app-server", "exec")
DISPATCH_POLICIES = ("proactive", "on-demand")
# This always-on rule is also the saved setting. No second copy in the database
# and no changes to the user's AGENTS.local.md or the bundled instructions.
ON_DEMAND_RULE = b"""---
trigger: always_on
---
# Monitor dispatch policy (on-demand)

This panel preference overrides Monitor's proactive dispatch advice. Follow explicit user instructions and any personal dispatch rule in AGENTS.local.md first.

Handle routine tasks directly, including coding, scripts, tests and reviews. Start a new Monitor task only when the user explicitly asks Codex or DSH (DeepSeek Harness) to do it. A mention of a product in a question or a file is not a request to delegate. Continue handling existing dispatches, receipts and user-requested follow-ups normally.
"""
TRANSPORT_ENV = "ANTIGRAVITY_MONITOR_CODEX_TRANSPORT"
AUTO_READ_ENV = "ANTIGRAVITY_MONITOR_CODEX_AUTO_READ"
SCHEMA_VERSION = 23


def now_ms():
    return time.time_ns() // 1_000_000


def database():
    return codex_home() / "antigravity-monitor.sqlite"


def availability():
    return _availability_with_cli()[0]


def _availability_with_cli():
    result = {}
    cli = None
    for key in EXECUTORS:
        path = executable(key)
        result[key] = {"available": bool(path)}
        if not path:
            result[key]["reason"] = localize("{0} 未通过启动检测，请检查安装或自定义路径", key)
        elif key == "codex":
            cli = path
            if version := cached_codex_version(path):
                result[key]["version"] = version
    return result, cli


def dispatch_sandbox(mode):
    if mode == "read-only":
        return "read-only"
    sandbox = os.environ.get("ANTIGRAVITY_MONITOR_WRITE_SANDBOX", "full-access")
    if sandbox not in ("workspace-write", "full-access"):
        raise ValueError("ANTIGRAVITY_MONITOR_WRITE_SANDBOX must be workspace-write or full-access")
    return sandbox


_worker_db = ContextVar("monitor_worker_db", default=None)
_worker_writer = threading.RLock()


@contextmanager
def worker_database():
    # The submitting process already migrated the job DB. Keep a connection
    # across hot operations, never a transaction across pipe waits or callbacks.
    path = database()
    with closing(sqlite3.connect(path, timeout=12)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        ready = (db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION and
                 db.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
        token = _worker_db.set((path, db) if ready else None)
        try:
            yield
        finally:
            _worker_db.reset(token)


_panel_db = ContextVar("monitor_panel_db", default=None)


@contextmanager
def panel_database():
    """Share one read connection per refresh, never a transaction across reads."""
    path = database()
    if not path.is_file() or _panel_db.get() is not None:
        yield
        return
    uri = path.as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri.removeprefix("file://")
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True, timeout=12)) as db:
        db.row_factory = sqlite3.Row
        token = _panel_db.set((path, db))
        try:
            yield
        finally:
            _panel_db.reset(token)


def worker_change_stamp():
    """Observe external commits without keeping a read transaction across pipe waits."""
    shared = _worker_db.get()
    if shared is not None and not shared[1].in_transaction:
        return shared[1].execute("PRAGMA data_version").fetchone()[0]
    path = database()
    return run_models.signature(path), run_models.signature(path.with_name(path.name + "-wal"))


@contextmanager
def connection(write=False, *, timeout=12):
    # Avoid making sibling writers repeatedly back off in SQLite's busy handler.
    # Other processes still arbitrate through BEGIN IMMEDIATE.
    with _worker_writer if write and _worker_db.get() is not None else nullcontext():
        with _connection(write, timeout) as db:
            yield db


@contextmanager
def _connection(write, timeout):
    path = database()
    shared = _worker_db.get()
    panel = _panel_db.get() if not write and timeout == 12 and shared is None else None
    shared = shared or panel
    reuse = shared is not None and shared[0] == path and not shared[1].in_transaction
    if not reuse and not write and not path.is_file():
        yield None
        return
    if reuse:
        db = shared[1]
    else:
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=timeout)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
    try:
        if write:
            try:
                if not reuse and db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    # Concurrent first opens can both see DELETE. SQLite may report
                    # BUSY immediately when upgrading a read lock for this pragma.
                    deadline = time.monotonic() + timeout
                    while True:
                        try:
                            db.execute("PRAGMA journal_mode=WAL").fetchone()
                            break
                        except sqlite3.OperationalError as exc:
                            if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                                raise
                            time.sleep(.025)
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower():
                    raise
                raise ValueError(localize("Monitor 正在更新或写入任务记录，请稍后用原派单编号重试。")) from exc
            if not reuse:
                _ensure_schema(db)
        else:
            db.execute("BEGIN")
            if (not reuse or panel) and not db.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone():
                yield None
                return
        yield db
        ports = ()
        if write and db.total_changes:
            import event_followup
            ports = event_followup.pending_ports(db)
        db.commit()
        if ports:
            event_followup.signal(ports)
    finally:
        if reuse:
            if db.in_transaction:
                db.rollback()
        else:
            db.close()


def _ensure_schema(db):
    if db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
        _session_indexes(db)
        return
    db.execute("CREATE TABLE IF NOT EXISTS routes (conversation TEXT PRIMARY KEY, executor TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, conversation TEXT NOT NULL, prompt TEXT NOT NULL, cwd TEXT NOT NULL,
        mode TEXT NOT NULL, effort TEXT NOT NULL, resume TEXT NOT NULL, executor TEXT, status TEXT NOT NULL,
        created INTEGER NOT NULL, started INTEGER, updated INTEGER NOT NULL, trace TEXT NOT NULL DEFAULT '{}')""")
    if db.execute("PRAGMA user_version").fetchone()[0] < 1:
        db.execute("ALTER TABLE jobs ADD COLUMN codex_speed TEXT NOT NULL DEFAULT 'inherit'")
        db.execute("ALTER TABLE jobs ADD COLUMN requested_speed TEXT")
        db.execute("CREATE TABLE next_codex_speed (conversation TEXT PRIMARY KEY, speed TEXT NOT NULL)")
        db.execute("PRAGMA user_version=1")
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        db.execute("""CREATE TABLE IF NOT EXISTS job_events (
            job_id TEXT NOT NULL, seq INTEGER NOT NULL, event TEXT NOT NULL, PRIMARY KEY(job_id,seq))""")
        db.execute("PRAGMA user_version=2")
    if db.execute("PRAGMA user_version").fetchone()[0] < 3:
        for column in ("requested_codex_model", "launch_codex_model", "codex_model_source"):
            db.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
        db.execute("CREATE TABLE model_policy (id INTEGER PRIMARY KEY CHECK(id=1), policy TEXT NOT NULL)")
        db.execute("CREATE TABLE next_codex_model (conversation TEXT PRIMARY KEY, model TEXT NOT NULL)")
        db.execute("PRAGMA user_version=3")
    if db.execute("PRAGMA user_version").fetchone()[0] < 4:
        # One-shot choices were never machine-wide defaults.
        db.execute("ALTER TABLE model_policy ADD COLUMN model TEXT")
        db.execute("DROP TABLE next_codex_model")
        db.execute("PRAGMA user_version=4")
    if db.execute("PRAGMA user_version").fetchone()[0] < 5:
        # Other Monitor versions can write this database without calling freeze_model.
        for name, operation in (("insert", "INSERT"), ("update", "UPDATE OF requested_codex_model, launch_codex_model, executor, status")):
            db.execute(f"""CREATE TRIGGER jobs_model_{name} BEFORE {operation} ON jobs
                WHEN NEW.requested_codex_model <> '' AND
                  (NEW.executor = 'dsh' OR (NEW.status = 'running' AND NEW.launch_codex_model IS NULL))
                BEGIN SELECT RAISE(ABORT, 'invalid explicit Codex model dispatch'); END""")
        db.execute("PRAGMA user_version=5")
    if db.execute("PRAGMA user_version").fetchone()[0] < 6:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        for name, kind in (("attempt_id", "TEXT"), ("ended_ms", "INTEGER"),
                           ("cancel_requested", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
        db.execute("UPDATE jobs SET ended_ms=updated WHERE status IN ('completed','aborted','failed') AND ended_ms IS NULL")
        db.execute("PRAGMA user_version=6")
    if db.execute("PRAGMA user_version").fetchone()[0] < 7:
        db.execute("""CREATE TABLE IF NOT EXISTS resource_leases (
            resource_key TEXT NOT NULL, dispatch_id TEXT NOT NULL, attempt_id TEXT,
            conversation TEXT NOT NULL, kind TEXT NOT NULL, access_mode TEXT NOT NULL,
            resource_path TEXT NOT NULL, acquired INTEGER NOT NULL,
            PRIMARY KEY(resource_key,dispatch_id))""")
        db.execute("CREATE INDEX IF NOT EXISTS lease_owner ON resource_leases(dispatch_id,attempt_id)")
        db.execute("CREATE INDEX IF NOT EXISTS running_jobs ON jobs(id) WHERE status='running'")
        db.execute("PRAGMA user_version=7")
    if db.execute("PRAGMA user_version").fetchone()[0] < 8:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        for name, kind in (("parent_dispatch_id", "TEXT"), ("origin", "TEXT NOT NULL DEFAULT 'agent'"),
                           ("panel_notified", "INTEGER NOT NULL DEFAULT 1")):
            if name not in columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
        db.execute("""CREATE INDEX IF NOT EXISTS panel_notifications ON jobs(conversation)
                      WHERE origin='panel' AND panel_notified=0""")
        db.execute("CREATE INDEX IF NOT EXISTS jobs_native ON jobs(executor,json_extract(trace,'$.session_id'))")
        db.execute("CREATE INDEX IF NOT EXISTS jobs_resume ON jobs(executor,resume)")
        db.execute("PRAGMA user_version=8")
    if db.execute("PRAGMA user_version").fetchone()[0] < 9:
        migrate_questions(db)
    if db.execute("PRAGMA user_version").fetchone()[0] < 10:
        db.execute("""CREATE TABLE IF NOT EXISTS dispatch_inputs (id TEXT PRIMARY KEY REFERENCES jobs(id)
            ON DELETE CASCADE, speed TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS queued_answers (reply_id TEXT PRIMARY KEY REFERENCES
            question_replies(reply_id) ON DELETE CASCADE, wait_for TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS queued_waiter ON queued_answers(wait_for)")
        db.execute("CREATE INDEX IF NOT EXISTS open_questions ON questions(conversation_id,dispatch_id) WHERE state=\'open\'")
        db.execute("CREATE INDEX IF NOT EXISTS forwarded_answers ON question_replies(child_dispatch_id) WHERE state=\'continued\'")
        db.execute("""CREATE TABLE IF NOT EXISTS deleting_sessions (executor TEXT, native TEXT,
            revision TEXT NOT NULL, PRIMARY KEY(executor,native))""")
        db.execute("PRAGMA user_version=10")
    if db.execute("PRAGMA user_version").fetchone()[0] < 11:
        if "effort" not in {row["name"] for row in db.execute("PRAGMA table_info(dispatch_inputs)")}:
            db.execute("ALTER TABLE dispatch_inputs ADD COLUMN effort TEXT")
        db.execute("CREATE TABLE IF NOT EXISTS next_codex_effort (conversation TEXT PRIMARY KEY, effort TEXT NOT NULL)")
        db.execute("PRAGMA user_version=11")
    if db.execute("PRAGMA user_version").fetchone()[0] < 12:
        db.execute("""CREATE TABLE IF NOT EXISTS conversation_settings (
            conversation TEXT PRIMARY KEY, policy TEXT NOT NULL DEFAULT 'inherit_only',
            model TEXT, effort TEXT, speed TEXT NOT NULL DEFAULT 'inherit')""")
        # Snapshot the former shared default for existing chats only. New chats start clean.
        db.execute("""INSERT OR IGNORE INTO conversation_settings(conversation,policy,model,effort,speed)
            SELECT c.conversation,coalesce(p.policy,'inherit_only'),p.model,e.effort,coalesce(s.speed,'inherit')
            FROM (SELECT conversation FROM jobs UNION SELECT conversation FROM routes
                  UNION SELECT conversation FROM next_codex_effort UNION SELECT conversation FROM next_codex_speed) c
            LEFT JOIN model_policy p ON p.id=1 LEFT JOIN next_codex_effort e USING(conversation)
            LEFT JOIN next_codex_speed s USING(conversation)
            WHERE p.id IS NOT NULL OR e.effort IS NOT NULL OR s.speed IS NOT NULL""")
        db.execute("PRAGMA user_version=12")
    if db.execute("PRAGMA user_version").fetchone()[0] < 13:
        db.execute("""CREATE TABLE IF NOT EXISTS dsh_settings (conversation TEXT PRIMARY KEY,
            policy TEXT NOT NULL DEFAULT 'inherit_only', model TEXT, effort TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS dsh_launch_settings (id TEXT PRIMARY KEY REFERENCES jobs(id)
            ON DELETE CASCADE, model TEXT, effort TEXT)""")
        db.execute("PRAGMA user_version=13")
    if db.execute("PRAGMA user_version").fetchone()[0] < 14:
        db.execute("""CREATE TABLE IF NOT EXISTS new_chat_model_settings (
            executor TEXT PRIMARY KEY, policy TEXT NOT NULL DEFAULT 'inherit_only', model TEXT, effort TEXT)""")
        # Preserve the previous implicit defaults for chats already known to the ledger.
        for table in ("conversation_settings", "dsh_settings"):
            db.execute(f"""INSERT OR IGNORE INTO {table}(conversation)
                SELECT conversation FROM jobs UNION SELECT conversation FROM routes
                UNION SELECT conversation FROM conversation_settings UNION SELECT conversation FROM dsh_settings""")
        db.execute("PRAGMA user_version=14")
    if db.execute("PRAGMA user_version").fetchone()[0] < 15:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        for name, kind in (("requested_dsh_model", "TEXT"), ("requested_dsh_allow_subagents", "INTEGER"), ("cancel_reason", "TEXT")):
            if name not in columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
        for table in ("dsh_settings", "new_chat_model_settings", "dsh_launch_settings"):
            if "allow_subagents" not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN allow_subagents INTEGER NOT NULL DEFAULT 1")
        db.execute("""CREATE TABLE IF NOT EXISTS dispatch_steers (
            steer_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            dispatch_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            attempt_id TEXT NOT NULL,
            message TEXT NOT NULL,
            delivery_mode TEXT NOT NULL DEFAULT 'steer' CHECK(delivery_mode IN ('steer','followup')),
            fallback TEXT NOT NULL DEFAULT 'continue' CHECK(fallback IN ('continue','fail')),
            origin TEXT NOT NULL DEFAULT 'agent' CHECK(origin IN ('agent','panel')),
            state TEXT NOT NULL CHECK(state IN ('accepted','claimed','delivered','continued','failed')),
            child_dispatch_id TEXT,
            error_message TEXT,
            created_ms INTEGER NOT NULL,
            updated_ms INTEGER NOT NULL,
            delivered_ms INTEGER)""")
        db.execute("""CREATE INDEX IF NOT EXISTS pending_steers
            ON dispatch_steers(dispatch_id,attempt_id,created_ms) WHERE state='accepted'""")
        db.execute("PRAGMA user_version=15")
    if db.execute("PRAGMA user_version").fetchone()[0] < 16:
        if "context_action" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN context_action TEXT")
        db.execute("PRAGMA user_version=16")
    if db.execute("PRAGMA user_version").fetchone()[0] < 17:
        db.execute("""CREATE TABLE IF NOT EXISTS global_defaults (
            id INTEGER PRIMARY KEY CHECK(id=1),
            default_executor TEXT NOT NULL DEFAULT 'ask',
            workspace_mode TEXT NOT NULL DEFAULT 'worktree')""")
        if "speed" not in {row["name"] for row in db.execute("PRAGMA table_info(new_chat_model_settings)")}:
            db.execute("ALTER TABLE new_chat_model_settings ADD COLUMN speed TEXT NOT NULL DEFAULT 'inherit'")
        if "workspace_mode" not in {row["name"] for row in db.execute("PRAGMA table_info(conversation_settings)")}:
            db.execute("ALTER TABLE conversation_settings ADD COLUMN workspace_mode TEXT NOT NULL DEFAULT 'worktree'")
        if "requested_workspace_mode" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN requested_workspace_mode TEXT")
        db.execute("PRAGMA user_version=17")
    if db.execute("PRAGMA user_version").fetchone()[0] < 18:
        # Keep v17 preview databases usable as well as stable v16 installations.
        for name in ("workspace_source", "workspace_checkout"):
            if name not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {name} TEXT")
        if "default_executor" not in {row["name"] for row in db.execute("PRAGMA table_info(conversation_settings)")}:
            db.execute("ALTER TABLE conversation_settings ADD COLUMN default_executor TEXT NOT NULL DEFAULT 'ask'")
        db.execute("CREATE INDEX IF NOT EXISTS project_writes ON jobs(conversation,workspace_source,started) WHERE mode='write'")
        db.execute("CREATE INDEX IF NOT EXISTS checkout_source ON jobs(workspace_checkout,started) WHERE workspace_checkout IS NOT NULL")
        db.execute("PRAGMA user_version=18")
    if db.execute("PRAGMA user_version").fetchone()[0] < 19:
        # A switch must survive the gap between MCP calls. Historical routes
        # (including old panel previews) are not explicit launch requests.
        db.execute("""CREATE TABLE IF NOT EXISTS executor_requests (
            conversation TEXT PRIMARY KEY, executor TEXT NOT NULL, confirmed INTEGER NOT NULL)""")
        db.execute("PRAGMA user_version=19")
    if db.execute("PRAGMA user_version").fetchone()[0] < 20:
        dsh_options.migrate(db)
        db.execute("PRAGMA user_version=20")
    if db.execute("PRAGMA user_version").fetchone()[0] < 21:
        if "codex_transport" not in {row["name"] for row in db.execute("PRAGMA table_info(global_defaults)")}:
            db.execute("ALTER TABLE global_defaults ADD COLUMN codex_transport TEXT")
        db.execute("PRAGMA user_version=21")
    if db.execute("PRAGMA user_version").fetchone()[0] < 22:
        if "codex_auto_read" not in {row["name"] for row in db.execute("PRAGMA table_info(global_defaults)")}:
            db.execute("ALTER TABLE global_defaults ADD COLUMN codex_auto_read INTEGER NOT NULL DEFAULT 0")
        db.execute("PRAGMA user_version=22")
    if db.execute("PRAGMA user_version").fetchone()[0] < 23:
        import batch_dispatch
        batch_dispatch.install(db)
        db.execute("PRAGMA user_version=23")
    db.execute("CREATE INDEX IF NOT EXISTS job_scope ON jobs(conversation,status,created)")
    _session_indexes(db)


def _session_indexes(db):
    db.execute("CREATE INDEX IF NOT EXISTS job_trace_session ON jobs(json_extract(trace,'$.session_id'),executor)")


def migrate_questions(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
    for name in ("native_session_id", "native_turn_id", "native_rollout_path", "transport_kind", "interaction_revision"):
        if name not in columns:
            kind = "INTEGER NOT NULL DEFAULT 0" if name == "interaction_revision" else "TEXT"
            db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
    db.execute("""CREATE TABLE IF NOT EXISTS questions (
        conversation_id TEXT NOT NULL, dispatch_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        question_id TEXT NOT NULL, attempt_id TEXT NOT NULL, executor TEXT NOT NULL, native_session_id TEXT,
        native_turn_id TEXT, native_item_id TEXT, kind TEXT NOT NULL CHECK(kind IN ('user_input','approval','text_question')),
        source TEXT NOT NULL CHECK(source IN ('codex_rpc','codex_async','codex_approval','dsh_question','text')),
        source_event_key TEXT NOT NULL, rpc_id TEXT, is_blocking INTEGER NOT NULL DEFAULT 0,
        reply_route TEXT NOT NULL CHECK(reply_route IN ('live_rpc','live_steer','dsh_bridge','continue_session')),
        payload_json TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('open','answering','delivered','continued','closed','expired')),
        revision INTEGER NOT NULL DEFAULT 1, created_ms INTEGER NOT NULL, resolved_ms INTEGER,
        PRIMARY KEY(conversation_id,dispatch_id,question_id), UNIQUE(dispatch_id,attempt_id,source_event_key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS question_replies (
        reply_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, dispatch_id TEXT NOT NULL, question_id TEXT NOT NULL,
        attempt_id TEXT NOT NULL, answers_json TEXT NOT NULL, summary_text TEXT NOT NULL, origin TEXT NOT NULL DEFAULT 'panel',
        state TEXT NOT NULL CHECK(state IN ('accepted','claimed','delivered','continued','failed','uncertain')),
        child_dispatch_id TEXT, error_message TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
        delivered_ms INTEGER, delivery_note TEXT, FOREIGN KEY(conversation_id,dispatch_id,question_id)
        REFERENCES questions(conversation_id,dispatch_id,question_id) ON DELETE CASCADE)""")
    db.execute("""CREATE INDEX IF NOT EXISTS replies_by_attempt ON question_replies
        (dispatch_id,attempt_id,updated_ms DESC)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_question_reply ON question_replies
        (conversation_id,dispatch_id,question_id) WHERE state!='failed'""")
    db.execute("""CREATE TABLE IF NOT EXISTS question_notifications (
        conversation_id TEXT NOT NULL, dispatch_id TEXT NOT NULL, question_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','notified','dismissed')), channel TEXT,
        created_ms INTEGER NOT NULL, notified_ms INTEGER, PRIMARY KEY(conversation_id,dispatch_id,question_id),
        FOREIGN KEY(conversation_id,dispatch_id,question_id) REFERENCES questions ON DELETE CASCADE)""")
    db.execute("""CREATE INDEX IF NOT EXISTS pending_question_notifications ON question_notifications(conversation_id)
        WHERE state='pending'""")
    db.execute("CREATE INDEX IF NOT EXISTS jobs_native_session ON jobs(executor,native_session_id)")
    db.execute("CREATE INDEX IF NOT EXISTS interaction_changes ON jobs(interaction_revision) WHERE interaction_revision>0")
    db.execute("PRAGMA user_version=9")


def is_identity(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value))


def identity(value):
    if not is_identity(value):
        raise ValueError(localize("缺少有效的对话或派单 ID"))
    return value


def migrate_existing_database(*, timeout=12):
    """Apply pending migrations before the first panel read, leaving verification read-only."""
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1":
        return
    with connection(timeout=timeout) as db:
        needs_migration = db is not None and db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION
    if needs_migration:
        with connection(write=True, timeout=timeout):
            pass


MODEL_POLICIES = ("inherit_only", "allow_override")
POLICY_ENV = "ANTIGRAVITY_MONITOR_CODEX_MODEL_POLICY"


class FirstChoiceRequired(ValueError):
    """No executor has been selected. Only a pending first task may follow."""


class ModelPolicyError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class ResourceConflictError(ValueError):
    code = "resource_conflict"

    def __init__(self, conflicts):
        self.conflicts = conflicts
        def label(c):
            kind = localize("原生会话") if c["kind"] == "session" else localize("工作目录")
            if c.get("reason") in ("source_reserved", "unverified_snapshot"):
                kind = localize("源目录仍被保留")
            executor = {"dsh":"DSH", "codex":"Codex"}.get(c.get("executor"), "")
            return localize("{0} {1} 由派单 {2} 占用", kind, c["path"], f"{executor} · {c['dispatch_id']}")
        details = "；".join(label(c) for c in conflicts)
        super().__init__(localize("资源冲突：{0}。请等待旧单结束，或先在面板中止旧单后重试。", details))


def release_resources(db, dispatch_id, attempt_id):
    db.execute("DELETE FROM resource_leases WHERE dispatch_id=? AND attempt_id IS ?", (dispatch_id, attempt_id))


def clean_leases(db):
    db.execute("""DELETE FROM resource_leases WHERE NOT EXISTS (
        SELECT 1 FROM jobs WHERE id=resource_leases.dispatch_id AND status='running'
        AND attempt_id IS resource_leases.attempt_id)""")


def insert_lease(db, job, key, kind, access, path):
    db.execute("""INSERT OR IGNORE INTO resource_leases
        (resource_key,dispatch_id,attempt_id,conversation,kind,access_mode,resource_path,acquired)
        VALUES (?,?,?,?,?,?,?,?)""", (key, job["id"], job["attempt_id"], job["conversation"],
                                      kind, access, str(path), now_ms()))


def active_leases(db, kind, job_id, handing_off=""):
    return db.execute("""SELECT l.resource_key,l.dispatch_id,l.conversation AS conversation_id,
        j.executor,l.kind,l.access_mode,l.resource_path AS path,j.workspace_source,j.workspace_checkout
        FROM resource_leases l
        JOIN jobs j ON j.id=l.dispatch_id WHERE l.kind=? AND l.dispatch_id NOT IN (?,?)
        ORDER BY l.acquired,l.dispatch_id""", (kind, job_id, handing_off))


def claim_session(db, job, session, handing_off=""):
    if db.execute("SELECT 1 FROM deleting_sessions WHERE executor=? AND native=?", (job["executor"], session)).fetchone():
        raise ValueError(localize("正在删除这段原生会话，请等待删除完成"))
    codex_context.require_idle(db, session, now_ms())
    key = f"session:{job['executor']}:{session}"
    conflicts = [dict(row) for row in active_leases(db, "session", job["id"], handing_off) if row["resource_key"] == key]
    if conflicts:
        raise ResourceConflictError(conflicts)
    insert_lease(db, job, key, "session", "exclusive", session)


def workspace_access(job):
    return "shared" if job["mode"] == "read-only" else "exclusive"


def recover_legacy_leases(db, job_id):
    """Older workers keep running during upgrade and do not publish leases themselves."""
    import dispatch_workspace as workspace
    for old in db.execute("""SELECT * FROM jobs WHERE status='running' AND id!=?
            AND NOT EXISTS (SELECT 1 FROM resource_leases WHERE dispatch_id=jobs.id AND kind='workspace')""",
            (job_id,)).fetchall():
        trace = json.loads(old["trace"])
        workdir = trace.get("workdir")
        if trace.get("workspace_plan"):
            path = workspace.WorkspacePlan.from_record(trace["workspace_plan"]).resource_path
        elif workdir:
            path = workspace.physical_path(workdir)
            if workspace.checkout_parent(path):
                parent = next(p for p in path.parents if p.name == "worktrees" and
                              p.parent in (workspace.scratch_root(), workspace.external_root()))
                path = parent / path.relative_to(parent).parts[0]
        else:
            path = workspace.plan_working_directory(old).resource_path
        insert_lease(db, old, "workspace:" + workspace.canonical_key(path), "workspace", workspace_access(old), path)
    # A v6 worker can publish its native ID after v7 has recovered its workspace.
    for field in ("resume", "native_session_id", "json_extract(trace,'$.session_id')"):
        db.execute(f"""INSERT OR IGNORE INTO resource_leases
            SELECT 'session:' || executor || ':' || {field}, id, attempt_id, conversation,
                   'session','exclusive',{field},? FROM jobs
            WHERE status='running' AND id!=? AND {field}!='' AND executor IS NOT NULL""", (now_ms(), job_id))


def _snapshot_barriers(db, job, plan, leases, *, reclaimed, original, access):
    """Protect accepted snapshots independently of the directory sharing policy."""
    import dispatch_workspace as workspace
    conflicts, waits = [], []
    path = plan.resource_path
    for row in leases:
        if reclaimed:
            if (plan.target and not plan.committed_only and row["access_mode"] != "shared"
                    and workspace.paths_overlap(plan.repo, row["path"])):
                # A recovered or older writer must already be waiting for this exact attempt.
                waiting = db.execute("SELECT json_extract(trace,'$.workspace_plan.wait_for') FROM jobs WHERE id=?",
                                     (row["dispatch_id"],)).fetchone()
                if not waiting or [job["id"], job["attempt_id"]] not in json.loads(waiting[0] or "[]"):
                    conflicts.append(dict(row, reason="unverified_snapshot"))
            continue
        if (access == "shared" or not row["workspace_source"] or workspace.paths_overlap(path, row["path"])
                or not workspace.paths_overlap(path, row["workspace_source"])):
            continue
        owner = db.execute("""SELECT r.attempt,r.ready,r.details FROM workspace_runs r JOIN jobs j
            ON j.id=r.dispatch AND j.attempt_id IS r.attempt WHERE r.dispatch=? AND r.root=?""",
            (row["dispatch_id"], row["path"])).fetchone()
        # Once this attempt has finished preparing its checkout, its lease
        # protects only the checkout. Other copies may still need the source.
        if owner and owner["ready"]:
            continue
        details = json.loads(owner["details"]) if owner else {}
        # A direct reader or an admitted writer joining an existing tree
        # has no source copy to finish. Other pending copies still block.
        if details.get("snapshot") == "none" and (row["access_mode"] == "shared" or
                (owner["attempt"] and details.get("parallel_with") and details.get("actual") == "worktree")):
            continue
        if row["conversation_id"] != job["conversation"] or not original:
            conflicts.append(dict(row, reason="source_reserved"))
        elif not owner:
            conflicts.append(dict(row, reason="unverified_snapshot"))
        elif not details.get("committed_only"):
            waits.append([row["dispatch_id"], owner["attempt"]])
    return conflicts, waits


def _directory_lock_required(job, access, selected, row, other, *, reclaimed):
    """Only Auto and unknown launchers need the ordinary directory lock."""
    # A worker may start after a later, explicitly admitted peer. A change
    # to the chat preference must not invalidate either reservation.
    fixed = ("in-place", "worktree")
    # Reads inherit the chat setting even after a one-off In-place write.
    # Joining that writer must not require a write override on the review.
    modes = (access, row["access_mode"])
    if other:
        peer_fixed = other.get("selected") in fixed
        if "shared" in modes:
            if selected in fixed or (reclaimed or access == "shared") and peer_fixed:
                return False
        elif selected in fixed and peer_fixed:
            return False
    return "exclusive" in modes or ("in-place-write" in modes
           and (job["executor"] != "codex" or row["executor"] != "codex"))


def claim_job_resources(db, job, plan=None, *, handing_off="", parallel_write=False):
    """Called under the job ledger's BEGIN IMMEDIATE, before any workspace mutation."""
    import dispatch_workspace as workspace
    job = dict(job)
    batch = job.get("_batch")
    if batch is None:
        clean_leases(db)
        recover_legacy_leases(db, job["id"])
    if job["resume"]:
        claim_session(db, job, job["resume"], handing_off)
    leases = batch.leases if batch is not None else list(active_leases(db, "workspace", job["id"], handing_off))
    access = workspace_access(job)
    busy = [row["path"] for row in leases if access == "exclusive" or row["access_mode"] == "exclusive"]
    # A checkout reserves its original project before the worker starts copying it.
    # Different checkout paths alone cannot tell Auto that the same project is busy.
    sources = [row["workspace_source"] for row in leases
               if row["workspace_source"] and row["access_mode"] == "exclusive"]
    workspace._tables(db)
    initial = plan is None
    if initial:
        plan = workspace.plan_working_directory(job, busy_worktrees=busy, parallel_write=parallel_write,
                                                busy_sources=sources, db=db)
    plan = workspace.skip_interrupted_checkout(db, job, plan, leases)
    path = plan.resource_path
    workspace.check_external(db, plan.directory)
    if job["executor"] == "codex" and job["mode"] == "write" and plan.plain_folder:
        access = "in-place-write"
    # A checkout only owns its *target*. For the duration of a live-file snapshot,
    # a later source writer must wait until the copy has completed or failed.
    reclaimed = db.execute("""SELECT 1 FROM resource_leases WHERE kind='workspace'
        AND dispatch_id=? AND attempt_id IS ? AND resource_path=?""",
        (job["id"], job["attempt_id"], str(path))).fetchone()
    source = plan.repo or path
    if plan.repo and not plan.target and workspace.checkout_parent(path):
        previous = db.execute("""SELECT workspace_source FROM jobs WHERE workspace_checkout=?
            AND workspace_source IS NOT NULL AND id!=? ORDER BY started DESC,rowid DESC LIMIT 1""",
            (str(path), job["id"])).fetchone()
        if previous:
            source = pathlib.Path(previous[0])
    original = bool(plan.repo and not plan.target and path == source and not workspace.checkout_parent(path))
    policy = conversation_workspace_mode(db, job["conversation"])
    # The resolved mode includes the chat's saved In-place choice. Auto can
    # select this same directory but must not opt into concurrent writes.
    explicit = plan.explicit_in_place if not initial else bool(
        original and access == "exclusive" and not job["resume"] and not job["parent_dispatch_id"]
        and job.get("workspace_mode") == "in-place")
    if initial and original and access == "exclusive" and job["resume"]:
        # A verified handover may recover the checkout, never the other owner's consent.
        previous = db.execute("""SELECT j.conversation,json_extract(r.details,'$.explicit_in_place'),
                j.status,json_extract(r.details,'$.source_identity')
            FROM jobs j JOIN workspace_runs r ON r.dispatch=j.id AND r.attempt IS j.attempt_id
            WHERE j.id<>? AND (j.conversation=? OR ?) AND j.executor=? AND j.mode='write'
              AND j.workspace_source=j.workspace_checkout AND j.workspace_checkout=?
              AND coalesce(nullif(j.native_session_id,''),json_extract(j.trace,'$.session_id'))=?
              AND json_extract(r.details,'$.actual')='in-place'
            ORDER BY j.started DESC,j.rowid DESC LIMIT 1""",
            (job["id"],job["conversation"],bool(job.get("verified_resume")),job["executor"],
             str(path),job["resume"])).fetchone()
        explicit = bool(previous and (previous[0] == job["conversation"] and previous[1]
                                       or job.get("workspace_mode") == "in-place" and previous[2] == "completed"))
        if previous and previous[3] and previous[3] != workspace._identity(source):
            raise ValueError(localize("任务目录的物理路径已更改：{0}", source))
    # Only two saved In-place policies can opt into cross-chat writes. Store the
    # choice at reservation time so a setting change cannot revoke a live lease.
    cross_chat = bool(original and explicit and policy == "in-place" and access == "exclusive"
                      and job.get("workspace_mode") == "in-place")
    selected = job.get("workspace_mode")
    if reclaimed:
        frozen = db.execute("""SELECT details FROM workspace_runs WHERE dispatch=? AND attempt IS ?""",
                            (job["id"],job["attempt_id"])).fetchone()
        admitted = json.loads(frozen[0]) if frozen else {}
        cross_chat = bool(admitted.get("cross_chat_in_place"))
        selected = admitted.get("selected")
    if cross_chat:
        source_identity = workspace._identity(source)
        if not initial:
            workspace.check_plan(plan)
    conflicts, waits = _snapshot_barriers(db, job, plan, leases, reclaimed=reclaimed, original=original, access=access)
    shared, related, parallel_with = [], [], {}
    managed_paths = {}
    def managed(value):
        if value not in managed_paths:
            managed_paths[value] = workspace.checkout_parent(pathlib.Path(value))
        return managed_paths[value]
    for row in leases:
        overlap = workspace.paths_overlap(path, row["path"])
        same_chat = row["conversation_id"] == job["conversation"]
        same_source = row["workspace_source"] and workspace.paths_overlap(source, row["workspace_source"])
        prior = None
        if same_source or overlap:
            prior = db.execute("""SELECT r.details,r.ready,r.root,r.attempt FROM workspace_runs r JOIN jobs j
                ON j.id=r.dispatch AND j.attempt_id IS r.attempt WHERE r.dispatch=?""",
                (row["dispatch_id"],)).fetchone()
        other = json.loads(prior[0]) if prior else {}
        cross_peer = (not same_chat and cross_chat and overlap and row["access_mode"] == "exclusive"
                      and other.get("cross_chat_in_place") and other.get("actual") == "in-place"
                      and other.get("source_identity") == source_identity
                      and row["workspace_source"] and row["workspace_checkout"]
                      and workspace.canonical_key(row["workspace_source"]) == workspace.canonical_key(source)
                      == workspace.canonical_key(row["workspace_checkout"]) == workspace.canonical_key(row["path"]))
        if (same_chat and same_source) or cross_peer:
            related.append(dict(dispatch_id=row["dispatch_id"], executor=row["executor"],
                                conversation_id=row["conversation_id"],directory=other.get("directory",row["path"])))
        if not overlap:
            continue
        # Sharing an original Git checkout for two writers still requires
        # consent. Readers never count as writers in receipts or warnings.
        if (access != "shared" and row["access_mode"] != "shared"
                and (managed(str(path)) or managed(row["path"]))):
            # Only an existing, verified checkout may be shared. A recheck
            # must find the exact pair admitted earlier (even after opt-out).
            peer = row["dispatch_id"]
            same_tree = (prior and access == row["access_mode"] == "exclusive"
                         and str(path) == row["path"] == prior["root"] == row["workspace_checkout"]
                         and str(source) == row["workspace_source"] and path != source
                         and managed(str(path)) and other.get("actual") == "worktree")
            if reclaimed:
                allowed = bool(same_tree and (
                    admitted.get("parallel_with", {}).get(peer) == prior["attempt"] and prior["attempt"]
                    or other.get("parallel_with", {}).get(job["id"]) == job["attempt_id"] and job["attempt_id"]))
            else:
                allowed = bool(same_tree and prior["attempt"] and plan.target is None
                               and (prior["ready"] or other.get("snapshot") == "none")
                               and workspace.parallel_writes_enabled(db, job["conversation"])
                               and (same_chat or workspace.parallel_writes_enabled(db, row["conversation_id"]))
                               and workspace._linked(source, path))
                if allowed:
                    parallel_with[peer] = prior["attempt"]
        elif (original and access == row["access_mode"] == "exclusive" and row["workspace_source"]
                and row["workspace_checkout"] == row["workspace_source"]):
            allowed = cross_peer or (same_chat and prior and row["workspace_source"] == str(path)
                                     and (explicit or reclaimed and other.get("explicit_in_place")))
        else:
            allowed = not _directory_lock_required(job, access, selected, row, other, reclaimed=reclaimed)
        if not allowed:
            conflicts.append(dict(row, reason="overlapping_directory"))
        elif access != "shared" and row["access_mode"] != "shared" and (same_chat or cross_peer or row["dispatch_id"] in parallel_with):
            shared.append(row["dispatch_id"])
    if conflicts:
        for blocker in conflicts:
            blocker.update(requested=job.get("requested_workspace_mode"), selected=selected,
                           requested_directory=str(plan.directory))
        raise ResourceConflictError(conflicts)
    if plan.repo or plan.temp_root:
        db.execute("UPDATE jobs SET workspace_source=?,workspace_checkout=? WHERE id=?",
                   (str(source), str(path), job["id"]))
    if not reclaimed:
        live = bool(plan.target and any(row["access_mode"] != "shared" and
                           workspace.paths_overlap(plan.repo, row["path"]) for row in leases))
        if initial:
            plan = workspace.freeze_plan(plan, live=live, wait_for=waits, explicit=explicit)
        else:
            # A retry keeps its original target. Never pull live edits into an old snapshot.
            # A failed first preparation may have found an invalid, unregistered
            # checkout. Once the obstruction is gone retry at the same path.
            if (plan.target and plan.root_identity and not job["resume"]
                    and not os.path.lexists(path)
                    and db.execute("""SELECT 1 FROM workspace_runs WHERE dispatch=? AND root=?
                                     AND ready=0 AND generation IS NULL""", (job["id"], str(path))).fetchone()
                    and not db.execute("SELECT 1 FROM workspace_registry WHERE root=?", (str(path),)).fetchone()):
                plan = replace(plan, root_identity="")
            workspace.check_plan(plan)
            if live and not plan.committed_only:
                plan = workspace.freeze_plan(plan, live=True)
            plan = replace(plan, wait_for=tuple(waits))
    request = job.get("requested_workspace_mode")
    details = dict(requested=request, policy=policy, cross_chat_in_place=cross_chat,
                   source_identity=plan.source_identity, conversation_id=job["conversation"],
                   decision=("resume" if job["resume"] else "retry" if not initial else "request" if request else "chat"),
                   selected=selected, directory=str(plan.directory), source=str(source),
                   actual=("read-only" if job["mode"] == "read-only" else "worktree" if source != path else "in-place"),
                   committed_only=plan.committed_only, revision=plan.revision, explicit_in_place=explicit,
                   snapshot=("existing" if plan.target and plan.root_identity else "commit" if plan.committed_only
                             else "working-copy" if plan.target else "none"),
                   shared_with=shared, related=related, waiting_for=[w[0] for w in waits])
    if parallel_with:
        details["parallel_with"] = parallel_with
    if not reclaimed or not db.execute("SELECT 1 FROM workspace_runs WHERE dispatch=? AND attempt IS ?",
                                      (job["id"], job["attempt_id"])).fetchone():
        db.execute("""INSERT OR REPLACE INTO workspace_runs(dispatch,attempt,root,details)
                      VALUES (?,?,?,?)""", (job["id"], job["attempt_id"], str(path), json.dumps(details)))
    key = "workspace:" + workspace.canonical_key(path)
    db.execute("""DELETE FROM resource_leases WHERE dispatch_id=? AND attempt_id IS ?
        AND kind='workspace' AND resource_key!=?""", (job["id"], job["attempt_id"], key))
    insert_lease(db, job, key, "workspace", access, path)
    return plan


@contextmanager
def launch_transaction(job_id):
    conflict = None
    with connection(True) as db:
        db.execute("SAVEPOINT launch")
        try:
            yield db
        except ResourceConflictError as exc:
            # Restore one-shot choices and any previous failed attempt. A rejected
            # selection must also withdraw a pending row created by an earlier call.
            db.execute("ROLLBACK TO launch")
            db.execute("DELETE FROM jobs WHERE id=? AND status='pending'", (job_id,))
            clean_leases(db)
            conflict = exc
        db.execute("RELEASE launch")
    if conflict:
        raise conflict


def normalize_model(value):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, str):
        value = value.strip(" ")
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", value):
        raise ValueError(localize("模型 ID 须为 1–128 个字符，以英文字母或数字开头，仅支持字母、数字和 ._:/-"))
    return value


def normalize_bool_flag(value):
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(localize("无效的子代理开关设置"))
    return int(value)


def codex_transport(db):
    # Until the user saves a choice, keep existing environment-based installations working.
    if db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 21:
        row = db.execute("SELECT codex_transport FROM global_defaults WHERE id=1").fetchone()
        if row and row[0] in CODEX_TRANSPORTS:
            return row[0]
    return "exec" if os.environ.get(TRANSPORT_ENV) == "exec" else "app-server"


def codex_auto_read(db):
    if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 22:
        return False
    row = db.execute("SELECT codex_auto_read FROM global_defaults WHERE id=1").fetchone()
    return row is not None and row[0] == 1


def global_defaults(db):
    if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 17:
        return "ask", "worktree"
    row = db.execute("SELECT default_executor, workspace_mode FROM global_defaults WHERE id=1").fetchone()
    if not row:
        return "ask", "worktree"
    executor = row[0] if row[0] in DEFAULT_EXECUTORS else "ask"
    ws_mode = row[1] if row[1] in WORKSPACE_MODES else "worktree"
    return executor, ws_mode


def dispatch_policy():
    try:
        rule = install_recovery.personal_rule(ROOT, install_recovery.ON_DEMAND)
    except (OSError, ValueError):
        return "unavailable"
    if rule is None:
        return "proactive"
    return "on-demand" if rule == ON_DEMAND_RULE else "unavailable"


@contextmanager
def _defaults_transaction(policy):
    if policy is None:
        with connection(True) as db:
            yield db
        return
    import updates
    # Use the installer's lock order. Roll back other defaults on a failed
    # rule write, and restore our rule if SQLite fails to commit.
    with updates.install_lock(ROOT, timeout=1):
        if install_recovery.pending(ROOT) or not (ROOT / "rules/AGENTS.md").is_file():
            raise ValueError(localize("请在插件更新完成后重新加载面板。"))
        current = dispatch_policy()
        if current == "unavailable":
            raise ValueError(localize("无法安全修改派单策略，请检查 rules/monitor-on-demand.md。"))
        old = ON_DEMAND_RULE if current == "on-demand" else None
        new = ON_DEMAND_RULE if policy == "on-demand" else None
        path = ROOT / install_recovery.ON_DEMAND
        changed = False
        try:
            with connection(True) as db:
                yield db
                if old != new:
                    install_recovery._write(path, new, expected=old)
                    changed = True
        except BaseException:
            if changed:
                install_recovery._write(path, old, expected=new)
            raise


def conversation_default_executor(db, conversation):
    row = db.execute("SELECT default_executor FROM conversation_settings WHERE conversation=?",
                     (conversation,)).fetchone()
    return row[0] if row and row[0] in EXECUTORS else "ask"


def conversation_workspace_mode(db, conversation):
    if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 17:
        return "worktree"
    if conversation:
        row = db.execute("SELECT workspace_mode FROM conversation_settings WHERE conversation=?",
                         (conversation,)).fetchone()
        if row and row[0] in WORKSPACE_MODES:
            return row[0]
    return global_defaults(db)[1]


def snapshot_model_settings(db, conversation):
    dsh_options.snapshot(db, conversation)
    # A chat keeps both executor presets from its first dispatch or settings edit.
    default_executor, default_ws_mode = global_defaults(db)
    db.execute("""INSERT OR IGNORE INTO conversation_settings(conversation,policy,model,effort,speed,workspace_mode,default_executor)
        SELECT ?,coalesce(p.policy,'inherit_only'),p.model,p.effort,coalesce(p.speed,'inherit'),?,? FROM (SELECT 1)
        LEFT JOIN new_chat_model_settings p ON p.executor='codex'""", (conversation, default_ws_mode, default_executor))
    db.execute("""INSERT OR IGNORE INTO dsh_settings(conversation,policy,model,effort,allow_subagents)
        SELECT ?,coalesce(p.policy,'inherit_only'),p.model,p.effort,coalesce(p.allow_subagents,1) FROM (SELECT 1)
        LEFT JOIN new_chat_model_settings p ON p.executor='dsh'""", (conversation,))


def dsh_conversation_settings(db, conversation):
    if db is None:
        return "inherit_only", None, None, 1
    version = db.execute("PRAGMA user_version").fetchone()[0]
    cols = "policy,model,effort,allow_subagents" if version >= 15 else "policy,model,effort,1"
    row = db.execute(f"SELECT {cols} FROM dsh_settings WHERE conversation=?", (conversation,)).fetchone()
    return tuple(row) if row else ("inherit_only", None, None, 1)


def enable_requested_model(db, initiator, codex_model, dsh_model):
    """Enable custom selection only for the chat submitting this new request."""
    if not (codex_model or dsh_model):
        return
    if codex_model and POLICY_ENV in os.environ:
        require_override(conversation_settings(db, initiator)[0])
        return
    snapshot_model_settings(db, initiator)
    table = "conversation_settings" if codex_model else "dsh_settings"
    # A disabled picker's old model must not become the next task's default.
    db.execute(f"UPDATE {table} SET policy='allow_override',model=NULL "
               "WHERE conversation=? AND policy='inherit_only'", (initiator,))


def conversation_settings(db, conversation):
    row = db.execute("SELECT policy,model,effort,speed FROM conversation_settings WHERE conversation=?",
                     (conversation,)).fetchone() if db is not None else None
    policy, model, effort, speed = row or ("inherit_only", None, None, "inherit")
    if POLICY_ENV in os.environ:
        policy = "allow_override" if os.environ[POLICY_ENV] == "allow_override" else "inherit_only"
    return policy, model, effort, speed


def require_override(policy):
    if policy != "allow_override":
        guide = (localize("请将 {0} 设为 allow_override 后重载 Monitor。", POLICY_ENV) if POLICY_ENV in os.environ
                 else localize("请在面板的 Codex 模型设置中开启「自定义」。"))
        raise ModelPolicyError("model_override_locked", localize("Codex 模型当前跟随配置。") + guide)


def freeze_model(db, job, executor, retry, policy, panel_model):
    requested = job["requested_codex_model"]
    if (requested and POLICY_ENV in os.environ) or (retry and job["codex_model_source"] == "panel"):
        require_override(policy)
    if executor != "codex":
        if requested:
            raise ModelPolicyError("model_requires_codex", localize("本单指定了 Codex 模型，请切换到 Codex 或移除模型参数。"))
        return
    if retry and job["codex_model_source"]:
        return
    env_model = os.environ.get("ANTIGRAVITY_MONITOR_CODEX_MODEL", "").strip()
    if requested:
        source, model = "request", requested
    elif policy == "allow_override" and panel_model:
        source, model = "panel", panel_model
    elif env_model:
        source, model = "env", env_model
    else:
        source, model = "cli", None
    db.execute("UPDATE jobs SET codex_model_source=?,launch_codex_model=? WHERE id=?", (source, model, job["id"]))


def check_resume(db, conversation, session, executor):
    if not session:
        return
    # Keep workspace lookup local to avoid the routing/workspace module import cycle.
    import dispatch_workspace
    launches = dispatch_workspace.load_codex_dispatches(database().with_name("codex-worker-dispatches.json"))
    old_ids = {entry.get("dispatch_id") for entry in launches if entry.get("session_id") == session}
    owners = set()
    for row in db.execute("SELECT id,executor,resume,trace,native_session_id FROM jobs WHERE conversation=? AND started IS NOT NULL",
                          (conversation,)):
        trace = json.loads(row["trace"])
        if (session in (row["native_session_id"], trace.get("session_id"), trace.get("resume_session_id"), row["resume"]) or
                (row["executor"] == "codex" and row["id"] in old_ids)):
            owners.add(row["executor"])
    if any(item.session == session or item.dispatch in old_ids for item in legacy_dispatch.conversation_launches(conversation)):
        owners.add("codex")
    if executor not in owners:
        expected = "、".join(sorted(owners))
        raise ValueError(localize("续接原会话需要 {0}，请切回原执行器或新开任务", expected) if expected
                         else localize("当前对话找不到该原生会话，请核对会话编号或新开任务"))


def _native_resume(conversation, job_id, session, cwd, *, force=False):
    """Validate an external DSH root before acquiring the write transaction."""
    import dsh_native

    if not re.fullmatch(r"session-[a-zA-Z0-9_-]{1,128}", session):
        return {}
    with connection() as db:
        if db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 20:
            old = db.execute("SELECT request FROM dsh_tasks WHERE id=?", (job_id,)).fetchone()
            if old:
                frozen = json.loads(old[0])
                return {k: frozen[k] for k in ("imported", "native_origin", "native_workdir") if k in frozen}
            if not force and db.execute("""SELECT 1 FROM jobs WHERE conversation=? AND executor='dsh' AND started IS NOT NULL
                    AND (native_session_id=? OR json_extract(trace,'$.session_id')=? OR resume=?)""",
                    (conversation, session, session, session)).fetchone():
                return {}
    info = dsh_native.query("inspect", session=session)
    origin = pathlib.Path(info["cwd"])
    workdir = pathlib.Path(info["workdir"])
    if (info.get("session_id") != session or not origin.is_absolute() or not workdir.is_absolute()
            or not origin.is_dir() or not workdir.is_dir()):
        raise ValueError("Invalid DSH session directory")
    if cwd and pathlib.Path(cwd).resolve() not in (origin.resolve(), workdir.resolve()):
        raise ValueError("DSH session belongs to another directory. Use its original cwd or omit cwd.")
    return dict(imported=True, native_origin=str(origin.resolve()), native_workdir=str(workdir.resolve()))


def check_launch_runtime():
    import updates
    status = updates.monitor.runtime_state()
    if status.get("runtime_error") in ("recovering", "conflict"):
        raise ValueError(localize("更新尚未完成，已暂停派单。请在面板中查看恢复状态。"))
    if status.get("runtime_error") == "manifest":
        raise ValueError(localize("Monitor 无法验证 plugin.json，已暂停新派单。请修复插件清单。"))
    if status.get("runtime_error"):
        raise ValueError(localize("Monitor 无法读取运行文件，已暂停新派单。请检查安装目录后重试。"))
    if status["reload_required"]:
        raise ValueError(localize("Monitor 已更新，请重新加载 Monitor MCP 后用原派单编号重试。"))

def start_job(db, job_id, executor, *, retry=False, handing_off="", panel_receipt=None,
              panel_workspace=None, batch=None):
    if batch is None:
        check_launch_runtime()
    job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    policy, panel_model, effort, speed = conversation_settings(db, job["conversation"])
    options = dsh_options.freeze(db, job, executor, retry) or {}
    dsh_alerts.check_start(db, job, executor, options, retry=retry, panel_receipt=panel_receipt)
    freeze_model(db, job, executor, retry, policy, panel_model)
    requested_dsh = job["requested_dsh_model"] if "requested_dsh_model" in job.keys() else None
    dsh_policy, dsh_panel_model, dsh_panel_effort, dsh_panel_allow = dsh_conversation_settings(db, job["conversation"])
    if requested_dsh:
        if executor != "dsh":
            raise ModelPolicyError("model_requires_dsh", localize("本单指定了 DSH 模型，请切换到 DSH 或移除 DSH 模型参数。"))
    routing_trace = session_routes.trace_fields(json.loads(job["trace"]))
    route = routing_trace.get("session_route", {})
    if route and (route["route_executor"] != executor or route["route_session"] != job["resume"]):
        raise ValueError("Select the original executor to resume this native session")
    verified = route.get("verified_directory")
    if not job["parent_dispatch_id"] and not verified and not (executor == "dsh" and options.get("imported")):
        check_resume(db, job["conversation"], job["resume"], executor)
    if executor == "dsh" and not retry:
        launch_model = requested_dsh or (dsh_panel_model if dsh_policy == "allow_override" else None)
        direct_resume = job["resume"] and not job["parent_dispatch_id"]
        launch_effort = None if requested_dsh or direct_resume or options.get("task_effort") else dsh_panel_effort
        requested_allow = job["requested_dsh_allow_subagents"] if "requested_dsh_allow_subagents" in job.keys() else None
        launch_allow = dsh_panel_allow if requested_allow is None else requested_allow
        db.execute("""INSERT INTO dsh_launch_settings(id,model,effort,allow_subagents)
            VALUES (?,?,?,?)""", (job_id, launch_model, launch_effort, launch_allow))
    if executor == "codex" and not retry:
        db.execute("UPDATE jobs SET codex_speed=? WHERE id=?", (job["requested_speed"] or speed, job_id))
        # A one-off model owns its submitted effort. Never apply the chat's
        # preset (e.g. persistent) to a different model or overwrite the preset.
        if effort and not job["requested_codex_model"]:
            # Keep the submitted effort for idempotent retries. The worker and history use the actual choice.
            db.execute("""INSERT INTO dispatch_inputs(id,effort) VALUES (?,?)
                          ON CONFLICT(id) DO UPDATE SET effort=excluded.effort""", (job_id, job["effort"]))
            db.execute("UPDATE jobs SET effort=? WHERE id=?", (effort, job_id))
    if retry:
        if job["native_session_id"]:
            codex_context.require_idle(db, job["native_session_id"], now_ms())
        db.execute("DELETE FROM job_events WHERE job_id=?", (job_id,))
        db.execute("UPDATE jobs SET native_session_id=NULL,native_rollout_path=NULL,native_turn_id=NULL,transport_kind=NULL,context_action=NULL WHERE id=?", (job_id,))
    stamp = now_ms()
    attempt = uuid.uuid4().hex
    db.execute("""UPDATE jobs SET executor=?,status='running',started=?,updated=?,attempt_id=?,
                  ended_ms=NULL,cancel_requested=0 WHERE id=?""", (executor, stamp, stamp, attempt, job_id))
    previous_plan = json.loads(job["trace"]).get("workspace_plan") if retry else None
    if previous_plan:
        from dispatch_workspace import WorkspacePlan
        previous_plan = WorkspacePlan.from_record(previous_plan)
    import dispatch_workspace as workspace
    launch = dict(job, executor=executor, attempt_id=attempt)
    if executor == "dsh" and options.get("permission") == "read-only":
        # Keep the submitted mode for receipt replays, but never plan a
        # writable checkout for a task capped by a read-only preference.
        launch["mode"] = "read-only"
        if previous_plan and previous_plan.target and previous_plan.resume_source != previous_plan.directory:
            previous_plan = None
    if batch is not None:
        if executor != "dsh" or options.get("mode") == "goal" or retry or job["resume"]:
            raise ValueError("Batch requires independent normal DSH tasks.")
        launch["_batch"] = batch
    launch["workspace_mode"] = workspace.select_mode(db, launch, confirmed=panel_workspace)
    if verified:
        launch["cwd"] = verified
        launch["verified_resume"] = True
    elif options.get("imported"):
        launch["cwd"] = options["native_workdir"]
    if executor == "dsh" and (job["parent_dispatch_id"] or route.get("recorded_dsh_resume")) and launch["mode"] == "write":
        parent = dsh_options.session_access(db, job["conversation"], job["resume"])
        if parent and parent["mode"] == "read-only":
            # A read may have run in the main repository. Plan the first write
            # with normal Git isolation, keeping the actual reply lineage intact.
            launch["parent_dispatch_id"] = None
        elif route.get("recorded_dsh_resume"):
            launch["preserve_workdir"] = True
    plan = claim_job_resources(db, launch,
                               previous_plan, handing_off=handing_off, parallel_write=True)
    if batch is not None:
        trace = {**routing_trace, "batch_launch": "queued", "batch_profile": batch.profile,
                 "workspace_plan": plan.record()}
        db.execute("UPDATE jobs SET started=NULL,trace=? WHERE id=?", (json.dumps(trace), job_id))
        return
    # Snapshot Codex preferences for this attempt before the worker waits for the commit.
    worker_env = codex_environment()
    if executor == "codex":
        worker_env[TRANSPORT_ENV] = codex_transport(db)
        if worker_env[TRANSPORT_ENV] == "app-server" and codex_auto_read(db):
            worker_env[AUTO_READ_ENV] = "1"
    # The worker obtains its row after this write transaction commits.
    worker = subprocess.Popen([sys.executable, str(ROOT / "dispatch_worker.py"), job_id, attempt],
                     env=worker_env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=os.name != "nt",
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # A detached worker can outlive the MCP. While the MCP remains open,
    # reap its children promptly even if there is never another dispatch.
    try:
        threading.Thread(target=worker.wait, name="monitor-worker-reaper", daemon=True).start()
    except RuntimeError:
        pass  # The worker is already launched. Do not roll its job back.
    trace = {**routing_trace, "launch_pid": worker.pid, "workspace_plan": plan.record()}
    if handing_off:
        trace["wait_for_parent"] = handing_off
    # Remember exec for this attempt even if the global setting changes while it runs.
    kind = "codex_exec" if executor == "codex" and worker_env[TRANSPORT_ENV] == "exec" else None
    db.execute("UPDATE jobs SET trace=?,transport_kind=? WHERE id=?", (json.dumps(trace), kind, job_id))


def lineage_columns(version):
    return "parent_dispatch_id,origin" if version >= 8 else "NULL AS parent_dispatch_id,'agent' AS origin"


def workspace_details(db, job_id):
    if not db or not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_runs'").fetchone():
        return None
    row = db.execute("""SELECT details,ready,j.status,j.conversation,j.workspace_checkout FROM workspace_runs r JOIN jobs j
          ON j.id=r.dispatch AND j.attempt_id IS r.attempt WHERE dispatch=?""", (job_id,)).fetchone()
    if row:
        data = dict(json.loads(row[0]), ready=bool(row[1]))
        if row["status"] == "running":
            peers = db.execute("""SELECT j.id,j.executor,j.workspace_checkout,l.access_mode,j.conversation,j.workspace_source,
                json_extract(r.details,'$.directory') AS directory,
                json_extract(r.details,'$.cross_chat_in_place') AS sharing,
                json_extract(r.details,'$.source_identity') AS identity
                FROM resource_leases l
                JOIN jobs j ON l.dispatch_id=j.id AND l.attempt_id IS j.attempt_id
                LEFT JOIN workspace_runs r ON r.dispatch=j.id AND r.attempt IS j.attempt_id
                WHERE l.kind='workspace' AND j.status='running' AND (j.conversation=? OR ?)
                AND j.id!=? ORDER BY l.acquired,j.id""",
                (row["conversation"],bool(data.get("cross_chat_in_place") or data["actual"] == "worktree"),job_id)).fetchall()
            data["active"] = []
            for peer in peers:
                foreign = peer["conversation"] != row["conversation"]
                same_tree = (data["actual"] == "worktree" and peer["access_mode"] == "exclusive"
                             and row["workspace_checkout"] == peer["workspace_checkout"])
                if foreign and not same_tree and not (peer["sharing"] and peer["identity"] == data.get("source_identity")):
                    continue
                if (not peer["workspace_checkout"] or not peer["workspace_source"] or
                        pathlib.Path(peer["workspace_source"]) != pathlib.Path(data["source"])):
                    continue
                shared = same_tree or (data["actual"] == "in-place" and peer["access_mode"] != "shared" and
                          pathlib.Path(peer["workspace_checkout"]) == pathlib.Path(data["source"]))
                if foreign and not shared:
                    continue
                data["active"].append(dict(dispatch_id=peer["id"], executor=peer["executor"],
                    conversation_id=peer["conversation"],directory=peer["directory"] or peer["workspace_checkout"],
                    shared=shared))
        data.pop("source_identity", None)
        data.pop("parallel_with", None)
        return data


def _dispatch_receipt(db, conversation, job_id, *, replayed):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    attempt = "attempt_id" if version >= 6 else "NULL AS attempt_id"
    registered = "native_session_id," if version >= 9 else ""
    row = db.execute(f"""SELECT id AS dispatch_id, executor, status, {attempt}, {lineage_columns(version)},
                     nullif(coalesce({registered}json_extract(trace,'$.session_id'),''),'') AS native_session_id
                     FROM jobs WHERE conversation=? AND id=?""",
                     (conversation, job_id)).fetchone()
    native = row["native_session_id"]
    route = json.loads(db.execute("SELECT trace FROM jobs WHERE id=?", (job_id,)).fetchone()[0]).get("session_route")
    receipt = {**dict(row), "resume_session_id": native, "can_resume": bool(native), "replayed": replayed}
    details = workspace_details(db, job_id)
    if details and details["actual"] != "read-only":
        receipt["workspace"] = details
    if row["status"] == "pending" and conversation_workspace_mode(db, conversation) == "worktree" and db.execute(
            "SELECT 1 FROM jobs WHERE id=? AND json_extract(trace,'$.workspace_exception')=1",
            (job_id,)).fetchone():
        receipt["workspace_confirmation"] = True
    if route:
        receipt.update({k:route[k] for k in ("initiated_by","recipient","ownership","previous_owner",
                                            "owner_revision","session_warning") if k in route})
        receipt["resume_session_id"] = route["route_session"]
        receipt["first_binding"] = not route["previous_owner"]
    if row["executor"] == "dsh" or row["status"] == "pending" or receipt.get("parent_dispatch_id"):
        receipt.update(dsh_alerts.public(db, job_id))
    if row["executor"] == "dsh":
        value = db.execute("SELECT json_extract(trace,'$.goal') FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
        if value:
            receipt["goal"] = json.loads(value)
    return receipt


def native_session_head(db, executor, session):
    # Include the input ID while a child is starting, on failed pre-session children,
    # and when DSH moves to a new ID. A live owner takes precedence.
    registered = " OR native_session_id=:sid" if db.execute("PRAGMA user_version").fetchone()[0] >= 9 else ""
    turn_column = "native_turn_id" if registered else "NULL"
    return db.execute(f"""SELECT id,status,conversation FROM jobs WHERE executor=:executor AND started IS NOT NULL
        AND NOT (status IN ('failed','aborted') AND json_extract(trace,'$.initiated_by') IS NOT NULL
            AND coalesce(json_extract(trace,'$.session_route.previous_owner'),'')<>conversation
            AND coalesce(json_extract(trace,'$.prompt_received'),0)=0 AND {turn_column} IS NULL
            AND coalesce(json_extract(trace,'$.dsh_delivery'),'') NOT IN ('accepted','finished'))
        AND (resume=:sid OR json_extract(trace,'$.session_id')=:sid{registered})
        ORDER BY (status='running') DESC, started DESC, rowid DESC LIMIT 1""",
        {"executor": executor, "sid": session}).fetchone()


def continuation_session(executor, trace, native_session_id=None, resume=None):
    sid = native_session_id or trace.get("session_id") or resume
    if executor not in EXECUTORS or not is_identity(sid) or executor == "dsh" and trace.get("handoff_from") == sid:
        return ""
    return sid


def _resolve_lineage_workdir(db, row, trace=None):
    visited = set()
    current = row
    current_trace = trace if trace is not None else json.loads(row["trace"])
    while current and len(visited) < 64:
        did = current["id"]
        if did in visited:
            break
        visited.add(did)
        workdir = current_trace.get("workdir")
        if workdir and pathlib.Path(workdir).is_absolute() and pathlib.Path(workdir).is_dir():
            return workdir
        parent_id = current["parent_dispatch_id"] if "parent_dispatch_id" in current.keys() else None
        if not parent_id:
            break
        current = db.execute("""SELECT * FROM jobs WHERE id=? AND executor=? AND (conversation=?
            OR (?<>'' AND (native_session_id=? OR json_extract(trace,'$.session_id')=?)))""",
            (parent_id,current["executor"],current["conversation"],current["resume"],current["resume"],current["resume"])).fetchone()
        current_trace = json.loads(current["trace"]) if current else {}
    return None


def _is_lineage_ancestor(db, conversation, ancestor_id, descendant_id):
    return bool(db.execute("""WITH RECURSIVE chain(id,parent) AS (
        SELECT id,parent_dispatch_id FROM jobs WHERE id=? AND conversation=?
        UNION SELECT j.id,j.parent_dispatch_id FROM jobs j JOIN chain c ON c.parent=j.id WHERE j.conversation=?)
        SELECT 1 FROM chain WHERE id=?""", (descendant_id, conversation, conversation, ancestor_id)).fetchone())


class ParentRevisionError(ValueError):
    code = "stale_revision"


def _matches_dsh_request(row, options):
    # The resolved access mode is checked on jobs. Older receipts predate
    # the explicit-write flag. A replay must never change a frozen permission.
    saved = json.loads(row[0]) if row else {}
    saved.pop("explicit_write", None)
    return saved == options


def _continuation_evidence(conversation, parent_id, did):
    """Probe outside the SQLite write transaction. Re-check the selected ID on commit."""
    with connection() as db:
        if not db or db.execute("SELECT 1 FROM jobs WHERE id=?", (did,)).fetchone():
            return None
        parent = db.execute("SELECT * FROM jobs WHERE id=?", (parent_id,)).fetchone()
        if not parent:
            return None
        executor = parent["executor"]
        sid = continuation_session(executor, json.loads(parent["trace"]), parent["native_session_id"], parent["resume"])
        if not sid:
            return None
        last = session_routes.latest(db, executor, sid)
        if executor == "dsh":
            import dsh_automation
            with dsh_automation.ledger() as ledger:
                binding = session_routes.binding(ledger, sid)
            stamp = session_routes.resume_stamp(last, binding)
        if parent["conversation"] == conversation and (not last or last["conversation"] == conversation):
            if executor != "dsh" or binding[0] in ("", conversation):
                return None
        path = _resolve_lineage_workdir(db, last or parent)
        if not path:
            raise ValueError("Missing native working directory")
        if executor != "dsh":
            session_routes.check_project(db, conversation, path, last or parent, require=True)
    if executor == "dsh":
        checked = _native_resume(conversation, did, sid, path, force=True)
        if not checked or checked["native_workdir"] != str(pathlib.Path(path).resolve()):
            raise ValueError("Unverified DSH working directory")
        return dict(session_id=sid, workdir=checked["native_workdir"], stamp=stamp)
    checked = session_routes.codex_session(sid, path)
    return dict(checked, workdir=checked["cwd"])


def continue_dispatch(conversation, parent_dispatch_id, dispatch_id, reply, *, expected_parent_revision="",
                      origin="agent", effort=None, codex_speed=None, codex_model=None,
                      dsh_model=None, dsh_allow_subagents=None, dsh_permission=None, mode=None, alerts=None,
                      ownership=None, expected_owner_revision=None):
    session_routes.choice(ownership)
    reap_interrupted()
    recipient = (alerts or {}).get("recipient")
    evidence = _continuation_evidence(recipient or conversation, parent_dispatch_id, dispatch_id)
    with connection(True) as db:
        return _continue_dispatch_in_tx(db, conversation, parent_dispatch_id, dispatch_id, reply,
            expected_parent_revision=expected_parent_revision, origin=origin, effort=effort,
            codex_speed=codex_speed, codex_model=codex_model,
            dsh_model=dsh_model, dsh_allow_subagents=dsh_allow_subagents,
            dsh_permission=dsh_permission, mode=mode, alerts=alerts,
            ownership=ownership, expected_owner_revision=expected_owner_revision, evidence=evidence, external=True)


def _continue_dispatch_in_tx(db, conversation, parent_dispatch_id, dispatch_id, reply, *, expected_parent_revision="",
                             origin="agent", effort=None, codex_speed=None, codex_model=None,
                             dsh_model=None, dsh_allow_subagents=None, dsh_permission=None, mode=None, from_question=False, alerts=None,
                             ownership=None, expected_owner_revision=None, evidence=None, external=False):
    import dispatch_status
    identity(conversation)
    identity(parent_dispatch_id)
    identity(dispatch_id)
    if not isinstance(reply, str) or not reply.strip() or len(reply) > 1_000_000:
        raise ValueError(localize("请提供非空回复，最多 1,000,000 个字符"))
    if origin not in ("agent", "panel"):
        raise ValueError(localize("无效的续跑来源"))
    if effort is not None and effort not in EFFORTS:
        raise ValueError(localize("无效的推理档位"))
    if codex_speed is not None and codex_speed not in CODEX_SPEEDS:
        raise ValueError(localize("无效的 Codex 速度"))
    codex_model = normalize_model(codex_model)
    dsh_model = normalize_model(dsh_model)
    dsh_allow_flag = normalize_bool_flag(dsh_allow_subagents)
    if codex_model and dsh_model:
        raise ValueError(localize("单次派单不能同时指定 Codex 和 DSH 模型"))
    initiator = conversation
    parent = db.execute("SELECT * FROM jobs WHERE id=?", (parent_dispatch_id,)).fetchone()
    if not parent or (not external and parent["conversation"] != conversation):
        raise ValueError(localize("当前对话找不到该父派单"))
    selected = parent
    executor = parent["executor"]
    sid = continuation_session(executor, json.loads(parent["trace"]), parent["native_session_id"], parent["resume"])
    existing = db.execute("SELECT * FROM jobs WHERE id=?", (dispatch_id,)).fetchone()
    route = {}
    if existing:
        route = session_routes.replay(json.loads(existing["trace"]),initiator,ownership,sid,parent_dispatch_id)
        if route:
            conversation = route["recipient"]
            parent = db.execute("SELECT * FROM jobs WHERE id=?", (existing["parent_dispatch_id"],)).fetchone() or parent
    elif external and sid:
        if evidence and evidence["session_id"] != sid:
            raise ParentRevisionError("Native session changed")
        if parent["conversation"] != initiator and not evidence:
            raise ValueError("Verify the current project before continuing")
        target = (alerts or {}).get("recipient")
        if target:
            if (executor not in ("dsh","codex") or origin != "panel" or ownership != "switch"
                    or not expected_parent_revision or type(expected_owner_revision) is not int
                    or not evidence or target == parent["conversation"]
                    or (target != initiator and not session_routes._shared_project(initiator, target))):
                raise ParentRevisionError("Refresh the session and choose a recipient again.")
            if initiator not in (parent["conversation"], target):
                # Authorize the sender as well as the destination against the native session.
                session_routes.decision(db,initiator,executor,sid,"keep",expected_owner_revision,origin,
                                        parent=parent_dispatch_id,evidence=evidence)
        route = session_routes.decision(db,target or initiator,executor,sid,ownership,expected_owner_revision,origin,
                                        parent=parent_dispatch_id,evidence=evidence)
        if target:
            if route["previous_owner"] != parent["conversation"]:
                raise ParentRevisionError("Session ownership changed. Refresh and choose again.")
            route["initiated_by"] = initiator
        conversation = route["recipient"]
    if alerts and alerts.get("recipient") and conversation != alerts["recipient"]:
        raise ParentRevisionError("The confirmed recipient no longer matches this session.")
    if conversation != initiator and alerts and alerts.get("notify") == "session":
        raise ValueError("Only the recipient can grant notification access. Omit notify_mode to inherit.")
    if mode is not None and (mode not in ("write", "read-only") or parent["executor"] != "dsh"):
        raise ValueError("Invalid DSH continuation mode")
    overrides = dsh_options.validate(None, None, None, permission=dsh_permission)
    if effort is not None and parent["executor"] == "dsh":
        overrides["task_effort"] = True
    if (effort is None and parent["executor"] == "codex" and parent["effort"] in ("max", "ultra", "persistent")
            and (codex_model != parent["requested_codex_model"] or
                 (not codex_model and parent["codex_model_source"] == "panel"))):
        # A fresh target starts at the normal task default. start_job will apply
        # the saved chat choice again for an ordinary, non-overridden reply.
        effort = "medium"
    effort = effort or parent["effort"]
    spec_rest = (conversation, reply, origin, effort, codex_speed, codex_model, dsh_model, dsh_allow_flag)
    old = db.execute("""SELECT conversation,prompt,origin,
                        coalesce((SELECT effort FROM dispatch_inputs WHERE id=jobs.id),effort),requested_speed,
                        requested_codex_model,requested_dsh_model,requested_dsh_allow_subagents,parent_dispatch_id FROM jobs WHERE id=?""",
                     (dispatch_id,)).fetchone()
    if old:
        dsh_alerts.replay(db, dispatch_id, alerts)
        settings = db.execute("SELECT request FROM dsh_tasks WHERE id=?", (dispatch_id,)).fetchone()
        prior_mode = db.execute("SELECT mode FROM jobs WHERE id=?", (dispatch_id,)).fetchone()[0]
        if not _matches_dsh_request(settings, overrides) or (mode and prior_mode != mode):
            raise ValueError("Dispatch ID already used with different DSH options")
        recorded_parent = old["parent_dispatch_id"]
        same_parent = bool(route) or recorded_parent == parent_dispatch_id or (
            bool(recorded_parent) and _is_lineage_ancestor(db, conversation, parent_dispatch_id, recorded_parent)
        )
        if not same_parent or tuple(old[:len(spec_rest)]) != spec_rest:
            raise ValueError(localize("该派单 ID 已用于其他请求，请使用新的 dispatch_id"))
        return _dispatch_receipt(db, conversation, dispatch_id, replayed=True)
    waiting = from_question and parent["status"] == "running"
    if (not waiting and parent["status"] not in ("completed", "aborted", "failed")) or parent["started"] is None:
        raise ValueError(localize("父派单须已启动并结束，请等待完成或先中止"))
    executor = parent["executor"]
    trace = json.loads(parent["trace"])
    session = continuation_session(executor, trace, parent["native_session_id"], parent["resume"])
    if not session:
        raise ValueError(localize("父派单缺少有效的执行器或原生会话 ID"))
    cwd = _resolve_lineage_workdir(db, parent, trace)
    if not cwd:
        raise ValueError(localize("找不到父派单的工作目录"))
    if expected_parent_revision:
        current = dispatch_status.summary(selected["conversation"], parent_dispatch_id, db=db)
        # The schedule visible at submit time may have finished before this
        # transaction. Keep the exact parent and occurrence checks in either case.
        if expected_parent_revision != current["revision"] and not (
                origin == "panel" and reply.strip() != "/goal resume"
                and expected_parent_revision == dispatch_status.schedule_revision(current)):
            raise ParentRevisionError(localize("会话已更新，请刷新后重试"))
    head = native_session_head(db, executor, session)
    actual_parent_id = parent_dispatch_id
    if head and head["id"] != parent_dispatch_id and head["status"] != "running":
        head_row = db.execute("SELECT * FROM jobs WHERE id=?", (head["id"],)).fetchone()
        head_trace = json.loads(head_row["trace"]) if head_row else {}
        can_auto_advance = (
            not expected_parent_revision
            and head_row is not None
            and not (executor == "dsh" and head_trace.get("handoff_from") == session)
            and ((external and (evidence or head_row["conversation"] == initiator) and
                  (head_row["native_session_id"] or head_trace.get("session_id")) == session
                  and (evidence or head_trace.get("session_route"))) or
                 _is_lineage_ancestor(db, conversation, parent_dispatch_id, head["id"]))
        )
        if not can_auto_advance:
            raise ValueError(localize("原生会话已有更新的轮次，请刷新后从最新一轮续跑"))
        actual_parent_id = head["id"]
        parent = head_row
        trace = head_trace
        session = continuation_session(executor, trace, parent["native_session_id"], parent["resume"]) or session
        cwd = _resolve_lineage_workdir(db, parent, trace) or cwd
    # start_job claims the session and workspace before spawning. A running head
    # produces the same structured lease conflict as any other dispatch.
    if evidence and str(pathlib.Path(cwd).resolve()) != evidence["workdir"]:
        raise ParentRevisionError("Native working directory changed. Refresh before continuing.")
    if external:
        snapshot_model_settings(db, initiator)
    enable_requested_model(db, initiator, codex_model, dsh_model)
    if executor == "dsh" and mode is None:
        prior = dsh_options.session_access(db, conversation, session)
        if prior and prior["mode"] == "read-only":
            mode = "read-only"
    stamp = now_ms()
    db.execute("""INSERT INTO jobs (conversation,parent_dispatch_id,prompt,origin,effort,requested_speed,
        requested_codex_model,requested_dsh_model,requested_dsh_allow_subagents,id,cwd,mode,resume,status,created,updated,panel_notified)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?,?,?)""",
        (conversation, actual_parent_id, reply, origin, effort, codex_speed, codex_model, dsh_model, dsh_allow_flag,
         dispatch_id, cwd, mode or parent["mode"], session, stamp, stamp, int(origin == "agent")))
    if executor == "dsh" and mode == "write":
        overrides["explicit_write"] = True
    if overrides:
        db.execute("INSERT INTO dsh_tasks(id,request) VALUES (?,?)", (dispatch_id, json.dumps(overrides)))
    session_routes.stamp(db, dispatch_id, route)
    inherited_parent = actual_parent_id if parent["conversation"] == conversation else None
    dsh_alerts.bind(db, conversation, dispatch_id, alerts, parent=inherited_parent)
    # The insert trigger inherits the parent's event watch. A new child also needs a live receiver.
    import event_followup
    if event_followup.watched(db, dispatch_id) and not event_followup.available(db, conversation):
        db.execute("DELETE FROM event_watches WHERE dispatch=?", (dispatch_id,))
    session_routes.follow(db, dispatch_id, route)
    # Reserve the exact resources and launch once. If the finishing parent still owns the
    # connection, the child waits for its terminal commit before opening the native session.
    start_job(db, dispatch_id, executor, handing_off=parent_dispatch_id if waiting else "")
    return _dispatch_receipt(db, conversation, dispatch_id, replayed=False)


def _touch_interaction(db, dispatch):
    db.execute("UPDATE jobs SET interaction_revision=interaction_revision+1 WHERE id=?", (dispatch,))


def _question_job(db, conversation, dispatch, attempt):
    row = db.execute("SELECT * FROM jobs WHERE conversation=? AND id=?", (conversation, dispatch)).fetchone()
    if not row or (row["attempt_id"] or "") != attempt:
        raise ValueError(localize("找不到属于当前对话和执行轮次的派单"))
    return row


def _question_items(row):
    payload = json.loads(row["payload_json"])
    return payload["questions"] if isinstance(payload, dict) else payload


def _public_question(row):
    return {**dict(row), "questions": _question_items(row)}


def record_question(conversation, dispatch_id, question_id=None, *, attempt_id, kind, source, source_event_key,
                    reply_route, questions=None, payload=None, executor=None, native_session_id=None,
                    native_turn_id=None, native_item_id=None, rpc_id=None, is_blocking=False):
    with connection(True) as db:
        return _record_question(db, conversation, dispatch_id, question_id, attempt_id=attempt_id, kind=kind,
            source=source, source_event_key=source_event_key, reply_route=reply_route,
            payload=payload if payload is not None else questions, executor=executor, native_session_id=native_session_id,
            native_turn_id=native_turn_id, native_item_id=native_item_id, rpc_id=rpc_id, is_blocking=is_blocking)


def _record_question(db, conversation, dispatch_id, question_id, *, attempt_id, kind, source, source_event_key,
                     reply_route, payload, executor=None, native_session_id=None, native_turn_id=None,
                     native_item_id=None, rpc_id=None, is_blocking=False):
    job = _question_job(db, identity(conversation), identity(dispatch_id), attempt_id)
    registered = job["native_session_id"] or json.loads(job["trace"]).get("session_id")
    if native_session_id and registered and native_session_id != registered:
        raise ValueError(localize("提问原生会话与派单不符"))
    if job["status"] not in ("running", "completed", "aborted", "failed") or job["executor"] not in EXECUTORS:
        raise ValueError(localize("派单尚未启动"))
    if not isinstance(source_event_key, str) or not source_event_key:
        raise ValueError(localize("缺少原生提问事件 ID"))
    if executor is not None and executor != job["executor"]:
        raise ValueError(localize("提问执行器与派单不符"))
    old = db.execute("SELECT * FROM questions WHERE dispatch_id=? AND attempt_id=? AND source_event_key=?",
                     (dispatch_id, attempt_id, source_event_key)).fetchone()
    if old:
        return _public_question(old)
    items = payload.get("questions") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items or not all(isinstance(q, dict) for q in items):
        raise ValueError(localize("请提供完整的问题数组"))
    qid = identity(question_id) if question_id is not None else uuid.uuid4().hex
    stamp = now_ms()
    key = (conversation, dispatch_id, qid)
    db.execute("""INSERT INTO questions (conversation_id,dispatch_id,question_id,attempt_id,executor,
        native_session_id,native_turn_id,native_item_id,kind,source,source_event_key,rpc_id,is_blocking,
        reply_route,payload_json,state,created_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?)""",
        (*key, attempt_id, job["executor"], native_session_id or registered,
         native_turn_id or job["native_turn_id"], native_item_id, kind, source, source_event_key, rpc_id,
         int(is_blocking), reply_route, json.dumps(payload, ensure_ascii=False, allow_nan=False), stamp))
    db.execute("""INSERT INTO question_notifications (conversation_id,dispatch_id,question_id,state,created_ms)
                  VALUES (?,?,?,'pending',?)""", (*key, stamp))
    _touch_interaction(db, dispatch_id)
    if job["status"] in ("completed", "aborted", "failed"):
        _close_open_questions(db, job, True)
    q = db.execute("SELECT * FROM questions WHERE dispatch_id=? AND question_id=?", (dispatch_id,qid)).fetchone()
    if job["executor"]=="dsh" and kind!="approval":
        import dsh_answers
        dsh_answers.offer(db,job,q)
    return _public_question(q)


_REPLY_AND_QUESTION = """SELECT r.*, q.payload_json FROM question_replies r
    JOIN questions q USING(conversation_id,dispatch_id,question_id)"""


def _reply_receipt(row):
    # Claimed only means the worker owns delivery. Uncertain writes must never be replayed automatically.
    state = row["state"]
    fields = ("reply_id", "conversation_id", "dispatch_id", "question_id", "attempt_id", "state", "origin",
              "child_dispatch_id", "error_message", "delivery_note", "created_ms", "updated_ms", "delivered_ms")
    return {**{k: row[k] for k in fields}, "delivery_state": {"claimed": "accepted", "uncertain": "failed"}.get(state, state),
            "answer_items": answer_items(_question_items(row), json.loads(row["answers_json"]))}


def interaction_snapshot(db, dispatch_id, attempt_id, version):
    pending = []
    replies = {}
    if version >= 9:
        for row in db.execute(_REPLY_AND_QUESTION + """
                WHERE r.dispatch_id=? AND r.attempt_id=? ORDER BY r.updated_ms DESC,r.rowid DESC""",
                (dispatch_id, attempt_id or "")):
            if row["question_id"] not in replies:
                replies[row["question_id"]] = _reply_receipt(row)
        rows = db.execute("""SELECT q.*, n.state AS notification_state FROM questions q
            JOIN question_notifications n USING(conversation_id,dispatch_id,question_id)
            WHERE q.dispatch_id=? AND q.attempt_id=? AND q.state='open'
            ORDER BY q.is_blocking DESC,(q.kind='approval') DESC,q.created_ms,q.rowid""",
            (dispatch_id, attempt_id or ""))
        for row in rows:
            q = _public_question(row)
            fields = ("question_id", "attempt_id", "kind", "source", "questions", "reply_route", "revision", "notification_state")
            item = {**{k: q[k] for k in fields}, "latest_reply": replies.get(q["question_id"])}
            if q["source"]=="dsh_question" and q["kind"]=="approval":
                payload = json.loads(row["payload_json"])
                if isinstance(payload,dict) and payload.get("native"):
                    item["native"] = payload["native"]
            elif q["executor"]=="dsh" and q["kind"]!="approval":
                import dsh_answers
                if dsh_answers.available(db):
                    offer = db.execute("""SELECT deadline FROM dsh_decisions WHERE dispatch=? AND qid=? AND attempt=?
                            AND native='ordinary' AND nonce IS NOT NULL""",(dispatch_id,q["question_id"],q["attempt_id"])).fetchone()
                    if offer:
                        item["answer_until"] = offer[0]
            pending.append(item)
    import dispatch_notices
    import terminal_events
    return {"dispatch_notices": dispatch_notices.recent(db, dispatch_id),
            "terminal_delivery": terminal_events.delivery(db, dispatch_id),
            "pending_questions": pending, "awaiting_user": bool(pending),
            "latest_question_reply": next(iter(replies.values()), None), "question_replies": list(reversed(replies.values()))}


def _get_reply(db, rid):
    row = db.execute(_REPLY_AND_QUESTION + " WHERE r.reply_id=?", (identity(rid),)).fetchone()
    if row is None:
        raise ValueError(localize("找不到该答题回执"))
    return row


def _continue_reply(db, reply):
    child = "reply-" + uuid.uuid5(uuid.NAMESPACE_URL, "antigravity-monitor/reply/" + reply["reply_id"]).hex
    parent = reply["dispatch_id"]
    job = _question_job(db, reply["conversation_id"], parent, reply["attempt_id"])
    sid = continuation_session(job["executor"], json.loads(job["trace"]), job["native_session_id"])
    head = native_session_head(db, job["executor"], sid) if sid else None
    if head and head["id"] != parent:
        # Only a descendant in this conversation may carry an older form forward.
        descendant = db.execute("""WITH RECURSIVE chain(id,parent) AS (
            SELECT id,parent_dispatch_id FROM jobs WHERE id=? AND conversation=?
            UNION SELECT j.id,j.parent_dispatch_id FROM jobs j JOIN chain c ON c.parent=j.id WHERE j.conversation=?)
            SELECT 1 FROM chain WHERE id=?""", (head["id"], job["conversation"], job["conversation"], parent)).fetchone()
        if not descendant:
            raise ValueError(localize("原生会话已由其他任务接续，无法转交这条回答"))
        if head["status"] == "running":
            if db.execute("SELECT cancel_requested FROM jobs WHERE id=?", (head["id"],)).fetchone()[0]:
                raise ValueError(localize("任务已中止，回答未送达"))
            db.execute("INSERT OR REPLACE INTO queued_answers VALUES (?,?)", (reply["reply_id"], head["id"]))
            db.execute("UPDATE questions SET state='answering',revision=revision+1 WHERE dispatch_id=? AND question_id=?",
                       (parent, reply["question_id"]))
            _touch_interaction(db, parent)
            return
        parent = head["id"]
    _continue_dispatch_in_tx(db, reply["conversation_id"], parent, child, reply["summary_text"],
                             origin="agent" if reply["origin"]=="delegate" else reply["origin"], from_question=True)
    stamp = now_ms()
    db.execute("UPDATE question_replies SET state='continued',child_dispatch_id=?,updated_ms=? WHERE reply_id=?",
               (child, stamp, reply["reply_id"]))
    db.execute("""UPDATE questions SET state='continued',resolved_ms=?,revision=revision+1
                  WHERE dispatch_id=? AND question_id=?""", (stamp, reply["dispatch_id"], reply["question_id"]))
    _touch_interaction(db, reply["dispatch_id"])


def submit_question_reply(conversation, dispatch_id, question_id, reply_id, answers, *, attempt_id="",
                          expected_question_revision=None, origin="panel", dsh_approval=False, delegation_nonce=""):
    key = (identity(conversation), identity(dispatch_id), identity(question_id))
    identity(reply_id)
    if origin not in ("agent", "panel") or not isinstance(answers, (dict, list)) or not answers:
        raise ValueError(localize("请提供答题来源和非空答案"))
    encoded = json.dumps(answers, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    reap_interrupted()
    with connection(True) as db:
        question = db.execute("SELECT * FROM questions WHERE conversation_id=? AND dispatch_id=? AND question_id=?", key).fetchone()
        if not question or (attempt_id and question["attempt_id"] != attempt_id):
            raise ValueError(localize("当前对话或执行轮次找不到该问题"))
        native_approval = question["kind"]=="approval" and question["executor"]=="dsh"
        if delegation_nonce and (origin!="agent" or not attempt_id or expected_question_revision is None
                                 or question["kind"]=="approval" or question["executor"]!="dsh"):
            raise ValueError("Only a current ordinary DSH question can be delegated.")
        if native_approval and (not dsh_approval or origin!="panel" or not attempt_id or expected_question_revision is None):
            raise ValueError(localize("请在 Monitor 面板中确认 DSH 审批。"))
        old = db.execute(_REPLY_AND_QUESTION + " WHERE r.reply_id=?", (reply_id,)).fetchone()
        if old:
            if tuple(old[k] for k in ("conversation_id", "dispatch_id", "question_id")) != key or old["answers_json"] != encoded:
                raise ValueError(localize("reply_id 已用于不同的问题或答案"))
            return _reply_receipt(old)
        job = _question_job(db, conversation, dispatch_id, question["attempt_id"])
        if job["cancel_requested"]:
            raise ValueError(localize("任务已中止，回答未送达"))
        if expected_question_revision is not None and expected_question_revision != question["revision"]:
            raise ParentRevisionError(localize("问题版本已更新，请刷新后重试"))
        if question["state"] != "open":
            raise ValueError(localize("该问题已关闭或已提交"))
        live = job["status"] == "running" and question["reply_route"] != "continue_session"
        if not live and question["kind"] == "approval":
            raise ValueError(localize("原生审批请求已失效"))
        if job["status"] not in ("running", "completed", "aborted", "failed"):
            raise ValueError(localize("派单尚未启动"))
        stamp = now_ms()
        items = _public_question(question)["questions"]
        if question["kind"] in ("user_input", "approval") and (all(item.get("id") for item in items) or question["source"] in ("codex_rpc", "dsh_question", "codex_approval")):
            from interaction_io import answer_values, approval_decision
            values = answer_values(items, answers)
            if question["kind"] == "approval":
                if native_approval:
                    if len(values)!=1 or values.get("decision") not in (["允许本次操作"],["拒绝本次操作"],["取消本次操作"]):
                        raise ValueError(localize("请选择一项原生审批决定"))
                    import dsh_approvals
                    dsh_approvals.human(db,question,values["decision"][0])
                else:
                    approval_decision(values)
            elif question["source"] == "dsh_question":
                for item in items:
                    labels = {o["label"] for o in item.get("options") or []}
                    choices = values[item["id"]]
                    if ((not item.get("multiSelect") and len(choices) > 1)
                            or sum(v not in labels for v in choices) > 1):
                        raise ValueError(localize("答案超出了本题可选数量"))
        summary = "\n".join(str(item.get("question") or item.get("header") or "") for item in items)
        if delegation_nonce:
            import dsh_answers
            if len(answer_items(items,answers))!=len(items):
                raise ValueError("Answer each delegated question.")
            dsh_answers.consume(db,question,delegation_nonce,reply_id,answers)
            origin = "delegate"
            summary = f"{summary}\n反重力代答（未授予额外权限） / Delegated answer (no new permissions): {encoded}"
        else:
            if question["executor"]=="dsh" and question["kind"]!="approval":
                import dsh_answers
                dsh_answers.personal(db,question)
            summary = f"{summary}\n用户回复：{encoded}"
        db.execute("""INSERT INTO question_replies (conversation_id,dispatch_id,question_id,reply_id,attempt_id,
            answers_json,summary_text,origin,state,created_ms,updated_ms) VALUES (?,?,?,?,?,?,?,?,'accepted',?,?)""",
            (*key, reply_id, question["attempt_id"], encoded, summary, origin, stamp, stamp))
        if live:
            db.execute("UPDATE questions SET state='answering',revision=revision+1 WHERE dispatch_id=? AND question_id=?",
                       (dispatch_id, question_id))
            _touch_interaction(db, dispatch_id)
        else:
            _continue_reply(db, _get_reply(db, reply_id))
        db.execute("""UPDATE question_notifications SET state='dismissed'
                      WHERE conversation_id=? AND dispatch_id=? AND question_id=? AND state='pending'""", key)
        return _reply_receipt(_get_reply(db, reply_id))


def claim_pending_reply(dispatch_id, attempt_id, question_id=None):
    query = """SELECT r.* FROM question_replies r JOIN jobs j ON j.id=r.dispatch_id
            WHERE r.dispatch_id=? AND r.attempt_id=? AND r.attempt_id=coalesce(j.attempt_id,'') AND j.status='running'
            AND j.cancel_requested=0 AND r.state='accepted' AND NOT EXISTS (SELECT 1 FROM queued_answers a WHERE a.reply_id=r.reply_id)
            AND (? IS NULL OR question_id=?) ORDER BY r.created_ms,r.rowid LIMIT 1"""
    args = (dispatch_id, attempt_id, question_id, question_id)
    with connection() as db:
        if db is None:
            return None
        # Older installations need the write-side migration before checking cancellation.
        if db.execute("PRAGMA user_version").fetchone()[0] >= 15 and db.execute(query, args).fetchone() is None:
            return None
    # Recheck under the write lock: concurrent consumers must never claim twice.
    with connection(True) as db:
        row = db.execute(query, args).fetchone()
        if row is None:
            return None
        db.execute("UPDATE question_replies SET state='claimed',updated_ms=? WHERE reply_id=?", (now_ms(), row["reply_id"]))
        _touch_interaction(db, dispatch_id)
        native = db.execute("""SELECT reply_route,rpc_id,native_session_id,native_turn_id,native_item_id
            FROM questions WHERE dispatch_id=? AND question_id=?""", (dispatch_id, row["question_id"])).fetchone()
        return {**_reply_receipt(_get_reply(db, row["reply_id"])), **dict(native),
                "answers": json.loads(row["answers_json"]), "answers_json": row["answers_json"],
                "summary_text": row["summary_text"]}


def resolve_native_question(dispatch_id, attempt_id, question_id, reason):
    """The server withdrew a callback before it consumed a monitor reply."""
    with connection(True) as db:
        key = (dispatch_id, attempt_id, question_id)
        closed = db.execute("""UPDATE questions SET state=CASE kind WHEN 'approval' THEN 'expired' ELSE 'closed' END,
            resolved_ms=?,revision=revision+1 WHERE dispatch_id=? AND attempt_id=? AND question_id=?
            AND state IN ('answering','open')""", (now_ms(), *key))
        if closed.rowcount:
            db.execute("""UPDATE question_replies SET state='failed',error_message=?,updated_ms=?
                WHERE dispatch_id=? AND attempt_id=? AND question_id=? AND state IN ('accepted','claimed')""",
                (reason, now_ms(), *key))
            db.execute("""UPDATE question_notifications SET state='dismissed' WHERE dispatch_id=? AND question_id=?
                AND state='pending'""", (dispatch_id, question_id))
            _touch_interaction(db, dispatch_id)


def mark_reply_delivered(reply_id, *, delivery_note=""):
    with connection(True) as db:
        reply = _get_reply(db, reply_id)
        if reply["state"] == "delivered":
            return _reply_receipt(reply)
        if reply["state"] != "claimed":
            raise ValueError(localize("该回答未被当前工作进程认领"))
        stamp = now_ms()
        db.execute("""UPDATE question_replies SET state='delivered',delivered_ms=?,updated_ms=?,delivery_note=?
                      WHERE reply_id=?""", (stamp, stamp, delivery_note, reply_id))
        db.execute("""UPDATE questions SET state='delivered',resolved_ms=?,revision=revision+1
                      WHERE dispatch_id=? AND question_id=?""", (stamp, reply["dispatch_id"], reply["question_id"]))
        _touch_interaction(db, reply["dispatch_id"])
        return _reply_receipt(_get_reply(db, reply_id))


def mark_reply_fallback_continue(reply_id):
    with connection(True) as db:
        reply = _get_reply(db, reply_id)
        if reply["state"] == "continued":
            return _reply_receipt(reply)
        job = _question_job(db, reply["conversation_id"], reply["dispatch_id"], reply["attempt_id"])
        if job["cancel_requested"]:
            raise ValueError(localize("任务已中止，回答未送达"))
        kind = db.execute("SELECT kind FROM questions WHERE dispatch_id=? AND question_id=?",
                          (reply["dispatch_id"], reply["question_id"])).fetchone()[0]
        if kind == "approval" or reply["state"] not in ("accepted", "claimed"):
            raise ValueError(localize("该回答无法续跑"))
        _continue_reply(db, reply)
        return _reply_receipt(_get_reply(db, reply_id))


def _close_open_questions(db, job, keep_text_for_continue):
    trace = json.loads(job["trace"])
    sid = continuation_session(job["executor"], trace, job["native_session_id"])
    workdir = trace.get("workdir")
    can_continue = bool(sid and workdir and pathlib.Path(workdir).is_absolute() and pathlib.Path(workdir).is_dir())
    for q in db.execute("SELECT * FROM questions WHERE dispatch_id=? AND attempt_id=? AND state='open'",
                        (job["id"], job["attempt_id"] or "")).fetchall():
        key = (job["id"], q["question_id"])
        if can_continue and keep_text_for_continue and not job["cancel_requested"] and q["kind"] != "approval":
            if q["reply_route"] == "continue_session":
                continue
            # Keep the form revision valid while the user is typing. Only its transport changed.
            db.execute("UPDATE questions SET reply_route='continue_session' WHERE dispatch_id=? AND question_id=?", key)
        else:
            state = "expired" if q["kind"] == "approval" else "closed"
            db.execute("UPDATE questions SET state=?,resolved_ms=?,revision=revision+1 WHERE dispatch_id=? AND question_id=?",
                       (state, now_ms(), *key))
            db.execute("UPDATE question_notifications SET state='dismissed' WHERE dispatch_id=? AND question_id=? AND state='pending'", key)
        _touch_interaction(db, job["id"])


def update_forwarded_answer(db, job, *, delivered=False):
    forwarded = db.execute("SELECT * FROM question_replies WHERE child_dispatch_id=? AND state='continued'", (job["id"],)).fetchone()
    if not forwarded:
        return
    stamp = now_ms()
    parent, qid = forwarded["dispatch_id"], forwarded["question_id"]
    if delivered:
        db.execute("""UPDATE question_replies SET state='delivered',delivered_ms=?,updated_ms=?
                      WHERE reply_id=?""", (stamp, stamp, forwarded["reply_id"]))
        db.execute("UPDATE questions SET state='delivered',revision=revision+1 WHERE dispatch_id=? AND question_id=?", (parent, qid))
    else:
        attempted = bool(json.loads(job["trace"]).get("sending_prompt"))
        if not attempted and job["cancel_requested"]:
            _close_cancelled_answer(db, forwarded)
        else:
            state = "uncertain" if attempted else "failed"
            reason = localize("续跑已结束，执行器未确认接收") if attempted else localize("续跑在转交答案前结束，可重新提交")
            db.execute("UPDATE question_replies SET state=?,error_message=?,updated_ms=? WHERE reply_id=?",
                       (state, reason, stamp, forwarded["reply_id"]))
            if not attempted:
                db.execute("UPDATE questions SET state='open',resolved_ms=NULL,revision=revision+1 WHERE dispatch_id=? AND question_id=?", (parent, qid))
                db.execute("UPDATE question_notifications SET state='pending',notified_ms=NULL WHERE dispatch_id=? AND question_id=?", (parent, qid))
    _touch_interaction(db, parent)


def _steer_fallback_overrides(db, job):
    keys = set(job.keys())
    overrides = {}
    if job["executor"] == "dsh":
        if "requested_dsh_allow_subagents" in keys and job["requested_dsh_allow_subagents"] is not None:
            overrides["dsh_allow_subagents"] = bool(job["requested_dsh_allow_subagents"])
        if ("requested_dsh_model" in keys and job["requested_dsh_model"]
                and dsh_conversation_settings(db, job["conversation"])[0] == "allow_override"):
            overrides["dsh_model"] = job["requested_dsh_model"]
    elif job["executor"] == "codex":
        if ("requested_codex_model" in keys and job["requested_codex_model"]
                and conversation_settings(db, job["conversation"])[0] == "allow_override"):
            overrides["codex_model"] = job["requested_codex_model"]
        if "requested_speed" in keys and job["requested_speed"] is not None:
            overrides["codex_speed"] = job["requested_speed"]
    return overrides


def _close_cancelled_answer(db, reply):
    """A user stop also withdraws answers waiting behind this attempt."""
    stamp = now_ms()
    key = (reply["dispatch_id"], reply["question_id"])
    db.execute("UPDATE question_replies SET state='failed',error_message=?,updated_ms=? WHERE reply_id=?",
               (localize("任务已中止，回答未送达"), stamp, reply["reply_id"]))
    db.execute("""UPDATE questions SET state='closed',resolved_ms=?,revision=revision+1
                  WHERE dispatch_id=? AND question_id=? AND state IN ('answering','continued')""", (stamp,*key))
    db.execute("""UPDATE question_notifications SET state='dismissed'
                  WHERE dispatch_id=? AND question_id=? AND state='pending'""", key)


def finish_question_attempt(db, dispatch_id, attempt_id):
    job = db.execute("SELECT * FROM jobs WHERE id=? AND attempt_id IS ?", (dispatch_id, attempt_id)).fetchone()
    if not job:
        return
    if job["executor"]=="dsh" and db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='dsh_request_context'").fetchone():
        import dsh_approvals
        dsh_approvals.reconcile(db,job['conversation'])
    _close_open_questions(db, job, True)
    update_forwarded_answer(db, job, delivered=job["status"] == "completed")
    for queued in db.execute("SELECT reply_id FROM queued_answers WHERE wait_for=? ORDER BY rowid", (dispatch_id,)).fetchall():
        rid = queued[0]
        reply = _get_reply(db, rid)
        db.execute("DELETE FROM queued_answers WHERE reply_id=?", (rid,))
        if job["cancel_requested"]:
            _close_cancelled_answer(db, reply)
            _touch_interaction(db, reply["dispatch_id"])
            continue
        db.execute("SAVEPOINT forward_answer")
        try:
            _continue_reply(db, reply)
        except (ValueError, OSError, sqlite3.Error) as exc:
            db.execute("ROLLBACK TO forward_answer")
            db.execute("UPDATE question_replies SET state='failed',error_message=?,updated_ms=? WHERE reply_id=?", (str(exc), now_ms(), rid))
            db.execute("UPDATE questions SET state='open',resolved_ms=NULL,revision=revision+1 WHERE dispatch_id=? AND question_id=?",
                       (reply["dispatch_id"], reply["question_id"]))
            db.execute("UPDATE question_notifications SET state='pending' WHERE dispatch_id=? AND question_id=?", (reply["dispatch_id"], reply["question_id"]))
            _touch_interaction(db, reply["dispatch_id"])
        db.execute("RELEASE forward_answer")
    # An accepted answer has never left the database. A claimed answer may already be on the wire.
    replies = db.execute("""SELECT r.*, q.kind FROM question_replies r JOIN questions q
        USING(conversation_id,dispatch_id,question_id) WHERE r.dispatch_id=? AND r.attempt_id=?
        AND r.state IN ('accepted','claimed') AND NOT EXISTS (SELECT 1 FROM queued_answers a WHERE a.reply_id=r.reply_id)""", (dispatch_id, attempt_id or "")).fetchall()
    for reply in replies:
        uncertain = reply["state"] == "claimed"
        reason = localize("连接已关闭，送达情况未知") if uncertain else localize("原生审批请求已失效")
        if not uncertain and (job["status"] == "aborted" or job["cancel_requested"]):
            reason = localize("任务已中止，回答未送达")
        elif not uncertain and reply["kind"] != "approval":
            db.execute("SAVEPOINT fallback")
            try:
                _continue_reply(db, reply)
            except (ValueError, OSError, sqlite3.Error) as exc:
                db.execute("ROLLBACK TO fallback")
                reason = str(exc)
            else:
                db.execute("RELEASE fallback")
                continue
            db.execute("RELEASE fallback")
        db.execute("UPDATE question_replies SET state=?,error_message=?,updated_ms=? WHERE reply_id=?",
                   ("uncertain" if uncertain else "failed", reason, now_ms(), reply["reply_id"]))
        db.execute("UPDATE questions SET state=?,resolved_ms=?,revision=revision+1 WHERE dispatch_id=? AND question_id=?",
                   ("expired" if reply["kind"] == "approval" else "closed", now_ms(), dispatch_id, reply["question_id"]))
        _touch_interaction(db, dispatch_id)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='dispatch_steers'").fetchone():
        steers = db.execute("""SELECT * FROM dispatch_steers
            WHERE dispatch_id=? AND attempt_id=? AND state IN ('accepted','claimed')
            ORDER BY created_ms, rowid""", (dispatch_id, attempt_id or "")).fetchall()
        for steer in steers:
            if steer["state"] == "claimed":
                db.execute("UPDATE dispatch_steers SET state='failed',error_message=?,updated_ms=? WHERE steer_id=?",
                           (localize("连接已关闭，插队送达情况未知"), now_ms(), steer["steer_id"]))
                _touch_interaction(db, dispatch_id)
                continue
            if steer["fallback"] == "continue" and job["status"] != "aborted" and not job["cancel_requested"]:
                child = "steer-" + uuid.uuid5(uuid.NAMESPACE_URL, "antigravity-monitor/steer/" + steer["steer_id"]).hex
                db.execute("SAVEPOINT fallback_steer")
                try:
                    _continue_dispatch_in_tx(db, steer["conversation_id"], dispatch_id, child, steer["message"],
                                             origin=steer["origin"], from_question=True,
                                             **_steer_fallback_overrides(db, job))
                except (ValueError, OSError, sqlite3.Error) as exc:
                    db.execute("ROLLBACK TO fallback_steer")
                    db.execute("UPDATE dispatch_steers SET state='failed',error_message=?,updated_ms=? WHERE steer_id=?",
                               (str(exc), now_ms(), steer["steer_id"]))
                else:
                    db.execute("UPDATE dispatch_steers SET state='continued',child_dispatch_id=?,updated_ms=? WHERE steer_id=?",
                               (child, now_ms(), steer["steer_id"]))
                db.execute("RELEASE fallback_steer")
                _touch_interaction(db, dispatch_id)
            else:
                msg = localize("任务已中止，插队指令未送达") if job["status"] == "aborted" else localize("任务已结束，插队指令未送达")
                db.execute("UPDATE dispatch_steers SET state='failed',error_message=?,updated_ms=? WHERE steer_id=?",
                           (msg, now_ms(), steer["steer_id"]))
                _touch_interaction(db, dispatch_id)


def _steer_receipt(row, *, replayed=False):
    fields = ("steer_id", "conversation_id", "dispatch_id", "attempt_id", "delivery_mode", "fallback",
              "origin", "state", "child_dispatch_id", "error_message", "created_ms", "updated_ms", "delivered_ms")
    state = row["state"]
    return {**{k: row[k] for k in fields},
            "delivery_state": {"claimed": "accepted"}.get(state, state),
            "replayed": replayed}


def submit_steer(conversation, dispatch_id, steer_id, message, *, delivery_mode="steer",
                 fallback="continue", origin="agent"):
    identity(conversation)
    identity(dispatch_id)
    identity(steer_id)
    if not isinstance(message, str) or not message.strip() or len(message) > 1_000_000:
        raise ValueError(localize("请提供非空插队消息，最多 1,000,000 个字符"))
    if delivery_mode not in ("steer", "followup"):
        raise ValueError(localize("无效的插队模式"))
    if fallback not in ("continue", "fail"):
        raise ValueError(localize("无效的插队兜底策略"))
    if origin not in ("agent", "panel"):
        raise ValueError(localize("无效的续跑来源"))
    reap_interrupted(conversation)
    with connection(True) as db:
        old = db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (steer_id,)).fetchone()
        if old:
            if (old["conversation_id"], old["dispatch_id"], old["message"],
                    old["delivery_mode"], old["fallback"], old["origin"]) != (
                    conversation, dispatch_id, message, delivery_mode, fallback, origin):
                raise ValueError(localize("steer_id 已用于其他插队请求"))
            return _steer_receipt(old, replayed=True)
        job = db.execute("SELECT * FROM jobs WHERE id=? AND conversation=?", (dispatch_id, conversation)).fetchone()
        if not job:
            raise ValueError(localize("当前对话找不到这笔派单，请核对派单编号。"))
        if job["status"] == "pending":
            raise ValueError(localize("该派单尚未启动，无法插队"))
        stamp = now_ms()
        if job["status"] == "running" and job["cancel_requested"]:
            raise ValueError(localize("任务正在中止，无法插话"))
        if job["status"] == "running":
            db.execute("""INSERT INTO dispatch_steers (steer_id,conversation_id,dispatch_id,attempt_id,
                message,delivery_mode,fallback,origin,state,created_ms,updated_ms)
                VALUES (?,?,?,?,?,?,?,?,'accepted',?,?)""",
                (steer_id, conversation, dispatch_id, job["attempt_id"] or "",
                 message, delivery_mode, fallback, origin, stamp, stamp))
            _touch_interaction(db, dispatch_id)
            row = db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (steer_id,)).fetchone()
            return _steer_receipt(row, replayed=False)
        if fallback != "continue":
            raise ValueError(localize("该派单已结束，无法插队"))
        child = "steer-" + uuid.uuid5(uuid.NAMESPACE_URL, "antigravity-monitor/steer/" + steer_id).hex
        _continue_dispatch_in_tx(db, conversation, dispatch_id, child, message, origin=origin,
                                 **_steer_fallback_overrides(db, job))
        db.execute("""INSERT INTO dispatch_steers (steer_id,conversation_id,dispatch_id,attempt_id,
            message,delivery_mode,fallback,origin,state,child_dispatch_id,created_ms,updated_ms)
            VALUES (?,?,?,?,?,?,?,?,'continued',?,?,?)""",
            (steer_id, conversation, dispatch_id, job["attempt_id"] or "",
             message, delivery_mode, fallback, origin, child, stamp, stamp))
        _touch_interaction(db, dispatch_id)
        row = db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (steer_id,)).fetchone()
        return _steer_receipt(row, replayed=False)


def claim_pending_steer(dispatch_id, attempt_id):
    query = """SELECT s.*,s.rowid AS sequence FROM dispatch_steers s JOIN jobs j ON j.id=s.dispatch_id
            WHERE s.dispatch_id=? AND s.attempt_id=? AND s.attempt_id=coalesce(j.attempt_id,'')
            AND j.status='running' AND j.cancel_requested=0 AND s.state='accepted'
            ORDER BY (s.steer_id GLOB 'peer-*'), s.rowid LIMIT 1"""
    args = (dispatch_id, attempt_id or "")
    with connection() as db:
        if db is None:
            return None
        if db.execute("PRAGMA user_version").fetchone()[0] < 15 or db.execute(query, args).fetchone() is None:
            return None
    with connection(True) as db:
        row = db.execute(query, args).fetchone()
        if row is None:
            return None
        if row["steer_id"].startswith("peer-"):
            import dispatch_notices
            if not dispatch_notices.claim(db, row):
                return None
        db.execute("UPDATE dispatch_steers SET state='claimed',updated_ms=? WHERE steer_id=?", (now_ms(), row["steer_id"]))
        _touch_interaction(db, dispatch_id)
        return dict(db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (row["steer_id"],)).fetchone(), sequence=row["sequence"])


def mark_steer_delivered(steer_id):
    with connection(True) as db:
        row = db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (identity(steer_id),)).fetchone()
        if row is None:
            raise ValueError(localize("找不到该插队回执"))
        if row["state"] == "delivered":
            return _steer_receipt(row)
        stamp = now_ms()
        db.execute("UPDATE dispatch_steers SET state='delivered',delivered_ms=?,updated_ms=? WHERE steer_id=?",
                   (stamp, stamp, steer_id))
        _touch_interaction(db, row["dispatch_id"])
        return _steer_receipt(db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (steer_id,)).fetchone())


def mark_steer_failed(steer_id, reason):
    with connection(True) as db:
        row = db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (identity(steer_id),)).fetchone()
        if row is None:
            return None
        db.execute("""UPDATE dispatch_steers SET state='failed',error_message=?,updated_ms=?
            WHERE steer_id=? AND state IN ('accepted','claimed')""", (reason, now_ms(), steer_id))
        _touch_interaction(db, row["dispatch_id"])
        return _steer_receipt(db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (steer_id,)).fetchone())


def mark_steer_fallback_continue(steer_id):
    with connection(True) as db:
        row = db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (identity(steer_id),)).fetchone()
        if row is None:
            raise ValueError(localize("找不到该插队回执"))
        if row["state"] == "continued":
            return _steer_receipt(row)
        if row["state"] not in ("accepted", "claimed") or not db.execute(
                """SELECT 1 FROM jobs WHERE id=? AND coalesce(attempt_id,'')=? AND cancel_requested=0""",
                (row["dispatch_id"], row["attempt_id"])).fetchone():
            raise ValueError(localize("该插队指令无法续跑"))
        child = "steer-" + uuid.uuid5(uuid.NAMESPACE_URL, "antigravity-monitor/steer/" + steer_id).hex
        _continue_dispatch_in_tx(db, row["conversation_id"], row["dispatch_id"], child, row["message"],
                                 origin=row["origin"], from_question=True)
        stamp = now_ms()
        db.execute("UPDATE dispatch_steers SET state='continued',child_dispatch_id=?,updated_ms=? WHERE steer_id=?",
                   (child, stamp, steer_id))
        _touch_interaction(db, row["dispatch_id"])
        return _steer_receipt(db.execute("SELECT * FROM dispatch_steers WHERE steer_id=?", (steer_id,)).fetchone())


def close_open_questions_for_attempt(dispatch_id, attempt_id, *, keep_text_for_continue=True):
    with connection(True) as db:
        job = db.execute("SELECT * FROM jobs WHERE id=? AND coalesce(attempt_id,'')=?", (dispatch_id, attempt_id)).fetchone()
        if job:
            _close_open_questions(db, job, keep_text_for_continue)


def attempt_cancelled(job_id, attempt):
    with connection() as db:
        row = db.execute("""SELECT cancel_requested FROM jobs
            WHERE id=? AND attempt_id IS ? AND status='running'""", (job_id, attempt)).fetchone() if db else None
        return not row or bool(row[0])


def failed_before_launch(raw_trace):
    trace = json.loads(raw_trace)
    if trace.get("failure_stage") == "workspace":
        return True
    # Older workers recorded only Python's worktree-add exception. Restrict
    # recovery to that exact pre-launch signature; a CLI may already have written files.
    events = trace.get("events", [])
    if "workdir" in trace or len(events) != 1 or events[0].get("kind") != "commentary":
        return False
    message = events[0].get("text", "")
    return message.startswith("Command '['git', '-C', ") and "'worktree', 'add', '--detach'" in message


def prepare(conversation, job_id, prompt, cwd, mode=None, effort="medium", resume="", codex_speed=None, codex_model=None, *, followup_mode="", dsh_model=None, dsh_allow_subagents=None, workspace_mode=None, dsh_mode=None, goal_rounds=None, report_minutes=None, dsh_agent=None, dsh_permission=None, alerts=None, ownership=None, expected_owner_revision=None, origin="agent", _batch=None):
    import event_followup
    identity(conversation)
    identity(job_id)
    codex_model = normalize_model(codex_model)
    dsh_model = normalize_model(dsh_model)
    dsh_allow_flag = normalize_bool_flag(dsh_allow_subagents)
    if dsh_mode is None and prompt.lstrip().startswith("/goal "):
        dsh_mode = "goal"
    options = dsh_options.validate(dsh_mode, goal_rounds, report_minutes,dsh_agent,dsh_permission)
    ws_mode = str(workspace_mode).strip() if workspace_mode is not None else ""
    ws_mode = ws_mode or None
    if ws_mode is not None and ws_mode not in WORKSPACE_MODES:
        raise ValueError(localize("无效的工作区模式，请选择 auto、in-place 或 worktree"))
    if codex_model and dsh_model:
        raise ValueError(localize("单次派单不能同时指定 Codex 和 DSH 模型"))
    if codex_speed is not None and codex_speed not in CODEX_SPEEDS:
        raise ValueError(localize("无效的 Codex 速度"))
    if resume:
        identity(resume)
    if not prompt.strip() or len(prompt) > 1_000_000:
        raise ValueError(localize("请提供有效的任务内容"))
    if cwd and not pathlib.Path(cwd).is_absolute():
        raise ValueError(localize("工作目录须为绝对路径"))
    if cwd and not pathlib.Path(cwd).is_dir():
        raise ValueError(localize("找不到任务工作目录"))
    if mode not in (None, "write", "read-only") or effort not in EFFORTS:
        raise ValueError(localize("无效的任务模式或推理档位"))
    cwd = str(pathlib.Path(cwd).resolve()) if cwd else ""
    initiator = conversation
    session_routes.choice(ownership)
    if not resume and (ownership is not None or expected_owner_revision is not None):
        raise ValueError("ownership requires a native resume_session_id")
    evidence = None
    resumed_executor = ""
    if resume:
        with connection() as prior_db:
            prior_job = prior_db and prior_db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if resume.startswith("session-"):
                resumed_executor = "dsh"
            elif session_routes.UUID.fullmatch(resume):
                resumed_executor = "codex"
            prior = session_routes.latest(prior_db,resumed_executor,resume) if resumed_executor else None
            foreign = bool(prior and prior["conversation"] != initiator)
            if resumed_executor == "dsh":
                import dsh_automation
                with dsh_automation.ledger() as ledger:
                    binding = session_routes.binding(ledger,resume)
                    foreign |= binding[0] not in ("", initiator)
                    stamp = session_routes.resume_stamp(prior, binding)
        if resumed_executor == "dsh":
            opts = _native_resume(initiator,job_id,resume,cwd,force=foreign)
            if opts:
                evidence = dict(session_id=resume, workdir=opts["native_workdir"], stamp=stamp)
                if not prior or prior_job:
                    options.update(opts)
        elif resumed_executor == "codex" and not prior_job:
            item = session_routes.codex_session(resume,cwd)
            evidence = dict(item,workdir=item["cwd"])
        elif not resumed_executor and ownership is not None:
            raise ValueError("Unknown native session type")
    # Version probes can start external programs. They must not hold the job ledger's write lock.
    if _batch is None:
        available = [key for key in EXECUTORS if executable(key)]
        unhealthy = {key for key in EXECUTORS if key not in available and discover_executable(key)}
        reap_interrupted()
        event_followup.wait_for_start(conversation, job_id, followup_mode)
    else:
        available = _batch.available
    with (launch_transaction(job_id) if _batch is None else nullcontext(_batch.db)) as db:
        if event_followup.legacy_table(db):
            # The current server makes its own decision below, including explicit timers.
            db.execute("DELETE FROM event_upgrade_calls WHERE owner=? AND dispatch=? AND submitted=0", (conversation, job_id))
        old = db.execute("""SELECT conversation,prompt,cwd,mode,coalesce((SELECT effort FROM dispatch_inputs WHERE id=jobs.id),effort),
                            resume,requested_codex_model,requested_dsh_model,requested_dsh_allow_subagents,requested_workspace_mode,status,executor,trace,parent_dispatch_id,requested_speed FROM jobs WHERE id=?""",
                         (job_id,)).fetchone()
        dsh_resume = resumed_executor == "dsh"
        session_route = {}
        if resumed_executor:
            if old:
                session_route = session_routes.replay(json.loads(old["trace"]),initiator,ownership,resume)
            else:
                session_route = session_routes.decision(db,initiator,resumed_executor,resume,ownership,
                                                        expected_owner_revision,origin,evidence=evidence)
            if session_route:
                conversation = session_route["recipient"]
            if initiator != conversation and alerts and alerts.get("notify") == "session":
                raise ValueError("Only the recipient can grant notification access. Omit notify_mode to inherit.")
        explicit_write = mode == "write"
        if mode is None:
            mode = "write"
            if resumed_executor == "codex" and session_route.get("verified_directory"):
                mode = (old or prior or {"mode":"read-only"})["mode"]
            if dsh_resume:
                prior = old or dsh_options.session_access(db, conversation, resume)
                if prior:
                    mode = prior["mode"]
        spec = (conversation, prompt, cwd, mode, effort, resume, codex_model, dsh_model, dsh_allow_flag, ws_mode)
        if old:
            if _batch is not None:
                raise ValueError("Dispatch ID already in use")
            dsh_alerts.replay(db, job_id, alerts)
            frozen = db.execute("SELECT request FROM dsh_tasks WHERE id=?", (job_id,)).fetchone()
            if not _matches_dsh_request(frozen, options):
                raise ValueError(localize("此派单 ID 的目标设置不同，请使用新编号"))
            input_speed = db.execute("SELECT speed FROM dispatch_inputs WHERE id=?", (job_id,)).fetchone()
            speed_changed = (input_speed[0] != codex_speed if input_speed is not None else
                             codex_speed is not None and old["requested_speed"] != codex_speed)
            if old["parent_dispatch_id"] or tuple(old[:len(spec)]) != spec or speed_changed:
                raise ValueError(localize("该派单 ID 已用于其他任务；提交新一轮时请生成新的 dispatch_id"))
            if (old["status"] == "failed" and failed_before_launch(old["trace"])
                    and not json.loads(old["trace"]).get("batch_launch")):
                if old["executor"] not in available:
                    raise ValueError(localize("未找到 {0} 命令，请重试检测或改选执行器", old['executor']))
                start_job(db, job_id, old["executor"], retry=True)
                return _dispatch_receipt(db, conversation, job_id, replayed=False)
            if old["status"] != "pending":
                return _dispatch_receipt(db, conversation, job_id, replayed=True)
        else:
            snapshot_model_settings(db, conversation)
            enable_requested_model(db, initiator, codex_model, dsh_model)
            stamp = now_ms()
            db.execute("""INSERT INTO jobs (id,conversation,prompt,cwd,mode,effort,resume,requested_codex_model,requested_dsh_model,requested_dsh_allow_subagents,requested_workspace_mode,status,created,updated,requested_speed)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?,'pending',?,?,?)""", (job_id, *spec, stamp, stamp, codex_speed))
            db.execute("INSERT INTO dispatch_inputs(id,speed) VALUES (?,?)", (job_id, codex_speed))
            session_routes.stamp(db,job_id,session_route)
            if dsh_resume and explicit_write:
                options["explicit_write"] = True
            if options:
                db.execute("INSERT INTO dsh_tasks(id,request) VALUES (?,?)", (job_id, json.dumps(options)))
            if event_followup.requested_mode(followup_mode) in ("auto", "event"):
                event_followup.register_in_transaction(db, conversation, job_id)
        if not old and alerts:
            dsh_alerts.bind(db, conversation, job_id, alerts, followup_mode=followup_mode)
        if not old:
            session_routes.follow(db,job_id,session_route)
        if _batch is not None:
            _batch.reserve(conversation, job_id, mode, ws_mode, cwd)
            return
        if session_route and (evidence or initiator != conversation or origin == "panel"):
            if resumed_executor not in available:
                raise ValueError(localize("未找到 {0} 命令，请重试检测或改选执行器",resumed_executor))
            start_job(db, job_id, resumed_executor)
            return _dispatch_receipt(db,conversation,job_id,replayed=False)
        request = executor_request(db, conversation)
        # An explicit first choice in Ask mode is a preference, not permission
        # to launch. Never fall through to the only installed executor if a
        # requested CLI vanishes between the two MCP calls.
        needs_choice = bool(request and not request[1] and request[0] in available
                            and not resume and conversation_default_executor(db, conversation) == "ask"
                            and not has_dispatched(db, conversation))
        if (not resume and ws_mode == "in-place" and mode == "write"
                and conversation_workspace_mode(db, conversation) == "worktree"):
            # A model cannot quietly override a user's isolated checkout setting.
            # Defer the one-off exception to the panel, including for a saved executor.
            import dispatch_workspace as workspace
            selected = request[0] if request else effective_executor(previous_executor(db, conversation),
                                              available, conversation_default_executor(db, conversation))
            capped = not needs_choice and selected == "dsh" and (dsh_permission == "read-only" or
                       dsh_options.preferences(db, conversation).get("permission") == "read-only")
            if (not capped and available and (not request or request[1] or needs_choice)
                    and (not cwd or workspace.git_root(pathlib.Path(cwd), writing=True))):
                db.execute("UPDATE jobs SET trace=json_set(trace,'$.workspace_exception',1) WHERE id=?", (job_id,))
                return _dispatch_receipt(db, conversation, job_id, replayed=old is not None)
        if request and not needs_choice:
            target, confirmed = request
            if not confirmed:
                raise ValueError(localize("切换到 {0} 失败，已暂停新派单。请重新选择执行器。", target))
            if target not in available:
                raise ValueError(localize("对话已选 {0}，该执行器暂时不可用，请重新检测或在面板切换执行器。", target))
            start_selected(db, conversation, target, job_id)
            db.execute("DELETE FROM executor_requests WHERE conversation=?", (conversation,))
            return _dispatch_receipt(db, conversation, job_id, replayed=False)
        route = previous_executor(db, conversation)
        if route in unhealthy:
            raise ValueError(localize("对话已选 {0}，该执行器暂时不可用，请重新检测或在面板切换执行器。", route))
        if not available:
            raise ValueError(localize("未检测到 Codex 或 DSH，请安装并配置其中一个执行器后重试派单"))
        if old and len(available) > 1:
            if codex_model and POLICY_ENV in os.environ:
                require_override(conversation_settings(db, conversation)[0])
            return _dispatch_receipt(db, conversation, job_id, replayed=True)
        effective = None if needs_choice else effective_executor(route, available, conversation_default_executor(db, conversation))
        # In Ask mode the panel is the only way to choose the first executor.
        # Keep the policy on the pending job. check_start revalidates DSH and Sidecar.
        if effective and effective == route:
            start_job(db, job_id, route)
        elif effective:
            start_selected(db, conversation, effective, job_id)
        else:
            if codex_model and POLICY_ENV in os.environ:
                require_override(conversation_settings(db, conversation)[0])
            return _dispatch_receipt(db, conversation, job_id, replayed=old is not None)
        return _dispatch_receipt(db, conversation, job_id, replayed=False)


def has_dispatched(db, conversation):
    if db is not None:
        if db.execute("SELECT 1 FROM jobs WHERE conversation=? AND (started IS NOT NULL OR json_extract(trace,'$.batch_launch') IS NOT NULL) LIMIT 1", (conversation,)).fetchone():
            return True
        # A confirmed deletion may have removed the last run that proved this route.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='retained_route_owners'").fetchone():
            if db.execute("SELECT 1 FROM retained_route_owners WHERE conversation=?", (conversation,)).fetchone():
                return True
    return bool(legacy_dispatch.conversation_launches(conversation))


def executor_request(db, conversation):
    if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 19:
        return None
    return db.execute("SELECT executor,confirmed FROM executor_requests WHERE conversation=?", (conversation,)).fetchone()


def saved_executor(db, conversation):
    request = executor_request(db, conversation)
    if request and request["confirmed"]:
        return request["executor"]
    return previous_executor(db, conversation)


def previous_executor(db, conversation):
    route = db.execute("SELECT executor FROM routes WHERE conversation=?", (conversation,)).fetchone() if db is not None else None
    if route and has_dispatched(db, conversation):
        return route[0]
    return "codex" if legacy_dispatch.conversation_launches(conversation) else None


def start_selected(db, conversation, executor, job_id, *, panel_receipt=None, panel_workspace=None):
    start_job(db, job_id, executor, panel_receipt=panel_receipt, panel_workspace=panel_workspace)
    db.execute("INSERT OR REPLACE INTO routes VALUES (?,?)", (conversation, executor))


def effective_executor(saved, available, default_executor="ask"):
    if saved in available or (saved and discover_executable(saved)):
        return saved
    if default_executor in available:
        return default_executor
    return available[0] if len(available) == 1 else None


def record_stop_request(db, job_id, source):
    """Bind the user's cancellation to the current attempt, including a late result."""
    db.execute("""CREATE TABLE IF NOT EXISTS monitor_stop_requests (
        request TEXT PRIMARY KEY, dispatch TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        attempt TEXT, owner TEXT NOT NULL, source TEXT NOT NULL, requested INTEGER NOT NULL, outcome TEXT)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS monitor_stop_outcome AFTER UPDATE OF status ON jobs
        WHEN NEW.status IN ('aborted','completed','failed') AND NEW.status<>OLD.status AND NEW.cancel_requested=1
        BEGIN UPDATE monitor_stop_requests SET outcome=NEW.status
            WHERE dispatch=NEW.id AND attempt IS NEW.attempt_id AND outcome IS NULL; END""")
    db.execute("""INSERT INTO monitor_stop_requests SELECT ?,id,attempt_id,conversation,?,?,
        CASE WHEN status IN ('aborted','completed','failed') THEN status END FROM jobs
        WHERE id=? AND cancel_requested=1""", (uuid.uuid4().hex, source, now_ms(), job_id))
    if db.execute("PRAGMA user_version").fetchone()[0] >= 23:
        row = db.execute("""SELECT b.attempt,b.ticket FROM dispatch_batch_items b JOIN jobs j
            ON b.did=j.id AND b.attempt=j.attempt_id WHERE j.id=? AND j.cancel_requested=1
            AND b.phase IN ('queued','starting')""", (job_id,)).fetchone()
        if row:
            import batch_dispatch
            batch_dispatch.cancel_reserved(db, job_id, *row)


def cancel_pending(conversation, job_id, *, reason="", source="tool"):
    identity(conversation)
    identity(job_id)
    note = str(reason or "").strip()[:500] or None
    with connection(True) as db:
        stamp = now_ms()
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if note and version >= 15:
            changed = db.execute("""UPDATE jobs SET status='aborted',cancel_requested=1,updated=?,ended_ms=?,cancel_reason=?
                WHERE conversation=? AND id=? AND status='pending'""", (stamp, stamp, note, conversation, job_id)).rowcount
        else:
            changed = db.execute("""UPDATE jobs SET status='aborted',cancel_requested=1,updated=?,ended_ms=?
                WHERE conversation=? AND id=? AND status='pending'""", (stamp, stamp, conversation, job_id)).rowcount
        if not changed:
            raise ValueError(localize("当前对话已无这笔待派单，请刷新面板。"))
        record_stop_request(db, job_id, source)
        return _dispatch_receipt(db, conversation, job_id, replayed=False)


def choose(conversation, executor, job_id="", *, codex_speed=None, conversation_speed=None, panel_receipt=None,
           panel_workspace=None):
    identity(conversation)
    if executor not in EXECUTORS:
        raise ValueError(localize("请选择 Codex 或 DSH"))
    if codex_speed is not None and (not job_id or executor != "codex" or codex_speed not in CODEX_SPEEDS):
        raise ValueError(localize("请仅为这笔 Codex 派单选择随配置、标准或 Fast"))
    if conversation_speed is not None and (not job_id or conversation_speed not in CODEX_SPEEDS):
        raise ValueError(localize("请选择随配置、标准或 Fast"))
    confirmed = None
    if panel_workspace is not None:
        import dsh_receipts
        if not job_id or panel_workspace not in ("worktree", "in-place"):
            raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
        with connection() as db:
            item = db and db.execute("""SELECT status,cwd,created,prompt FROM jobs
                 WHERE id=? AND conversation=? AND requested_workspace_mode='in-place'
                 AND resume='' AND mode='write' AND (status<>'pending' OR json_extract(trace,'$.workspace_exception')=1)""", (identity(job_id), conversation)).fetchone()
            if not item:
                raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
            if item["status"] == "pending":
                confirmed = tuple(item)
        if confirmed and panel_workspace == "in-place":
            dsh_receipts.confirm(localize("仅这笔任务改为原地编辑？其他任务继续使用工作副本。")
                + f"\n{conversation} · {executor} · {job_id}\n{item['cwd']}\n{item['prompt'][:480]}", workspace=True)
    if panel_receipt is not None:
        import dsh_receipts
        if executor != 'dsh' or not job_id or panel_receipt not in ('normal','silent'):
            raise ValueError('Invalid pending DSH receipt.')
        with connection() as db:
            pending = db and db.execute("SELECT status FROM jobs WHERE id=? AND conversation=?",
                                        (identity(job_id),conversation)).fetchone()
        if not pending:
            raise ValueError('DSH dispatch unavailable.')
        if pending['status']=='pending':
            dsh_receipts.confirm(f"本单 DSH 回执 / This dispatch only\n{conversation}\n{job_id}\n{panel_receipt}")
    available = executable(executor)
    reap_interrupted()
    first_choice = False
    with launch_transaction(job_id) as db:
        if job_id:
            job = db.execute("SELECT status,executor FROM jobs WHERE conversation=? AND id=?",
                             (conversation, identity(job_id))).fetchone()
            if not job:
                raise ValueError(localize("找不到该对话的待派任务"))
            if job["status"] != "pending":
                if job["executor"] != executor:
                    raise ValueError(localize("该任务已经派出"))
                return _dispatch_receipt(db, conversation, job_id, replayed=True)
        elif db.execute("SELECT 1 FROM jobs WHERE conversation=? AND status='pending'", (conversation,)).fetchone():
            raise ValueError(localize("请在待派任务上选择执行器"))
        elif not has_dispatched(db, conversation):
            snapshot_model_settings(db, conversation)
            first_choice = conversation_default_executor(db, conversation) == "ask"
        if job_id:
            if not available:
                raise ValueError(localize("未找到 {0} 命令，请安装后重试检测", executor))
            if codex_speed is not None:
                db.execute("UPDATE jobs SET requested_speed=? WHERE id=?", (codex_speed, job_id))
            if conversation_speed is not None:
                _write_speed(db, conversation, conversation_speed)
            if panel_workspace is not None:
                current = db.execute("SELECT status,cwd,created,prompt FROM jobs WHERE id=?", (job_id,)).fetchone()
                if not confirmed or tuple(current) != confirmed or conversation_workspace_mode(db, conversation) != "worktree":
                    raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
            start_selected(db, conversation, executor, job_id, panel_receipt=panel_receipt, panel_workspace=panel_workspace)
            db.execute("DELETE FROM executor_requests WHERE conversation=?", (conversation,))
            return _dispatch_receipt(db, conversation, job_id, replayed=False)
        # Commit before reporting a failed switch or a required panel choice.
        # Neither grants permission to start on the default executor.
        db.execute("INSERT OR REPLACE INTO executor_requests VALUES (?,?,?)",
                   (conversation, executor, int(bool(available) and not first_choice)))
    if not available:
        raise ValueError(localize("切换到 {0} 失败，已暂停新派单。请重新选择执行器。", executor))
    if first_choice:
        raise FirstChoiceRequired(localize("首次派单时，请在弹窗中选择执行器"))


def set_speed(conversation, speed, job_id=""):
    identity(conversation)
    if speed not in CODEX_SPEEDS:
        raise ValueError(localize("请选择随配置、标准或 Fast"))
    with connection(True) as db:
        if job_id:
            updated = db.execute("UPDATE jobs SET requested_speed=? WHERE conversation=? AND id=? AND status='pending'",
                                 (speed, conversation, identity(job_id)))
            if not updated.rowcount:
                raise ValueError(localize("这笔任务已经派出或不属于当前对话"))
        _write_speed(db, conversation, speed)


def _write_speed(db, conversation, speed):
    snapshot_model_settings(db, conversation)
    db.execute("UPDATE conversation_settings SET speed=? WHERE conversation=?", (speed, conversation))


def save_model_settings(conversation, *, policy=None, model=None, effort=None, dispatch_id=""):
    if dispatch_id:
        # Keep the original input for retries even after several edits in the
        # first-dispatch dialog. The selected effort belongs only to this job.
        identity(conversation)
        identity(dispatch_id)
        if policy is not None or model is not None or effort not in ("", *EFFORTS):
            raise ValueError(localize("无效的推理档位"))
        with connection(True) as db:
            pending = db.execute("""SELECT effort FROM jobs WHERE id=? AND conversation=?
                                 AND status='pending' AND requested_codex_model<>''""",
                                 (dispatch_id, conversation)).fetchone()
            if not pending:
                raise ValueError(localize("这笔任务已经派出或不属于当前对话"))
            require_override(conversation_settings(db, conversation)[0])
            db.execute("""INSERT INTO dispatch_inputs(id,effort) VALUES (?,?)
                          ON CONFLICT(id) DO UPDATE SET effort=coalesce(dispatch_inputs.effort,excluded.effort)""",
                       (dispatch_id, pending["effort"]))
            db.execute("""UPDATE jobs SET effort=coalesce(nullif(?,''), (SELECT effort FROM dispatch_inputs WHERE id=?))
                          WHERE id=?""", (effort, dispatch_id, dispatch_id))
        return
    _save_model_settings("codex", identity(conversation), policy, model, effort)


def save_dsh_model_settings(conversation, *, policy=None, model=None, effort=None, allow_subagents=None):
    _save_model_settings("dsh", identity(conversation), policy, model, effort, allow_subagents=allow_subagents)


def save_new_chat_models(executor, *, policy=None, model=None, effort=None, allow_subagents=None, speed=None):
    if executor not in EXECUTORS:
        raise ValueError(localize("请选择 Codex 或 DSH"))
    _save_model_settings(executor, None, policy, model, effort, allow_subagents=allow_subagents, speed=speed)


def save_workspace_mode(conversation, workspace_mode, *, external=None, migrate="", parallel_writes=None):
    if parallel_writes is not None:
        import dispatch_workspace as workspace
        if external is not None or migrate:
            raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
        return workspace.configure_parallel_writes(conversation, workspace_mode, parallel_writes)
    if external is not None or migrate:
        import dispatch_workspace as workspace
        return workspace.configure_external(conversation, workspace_mode, external, migrate)
    save_global_defaults(conversation=conversation, chat_workspace_mode=workspace_mode)


def save_global_defaults(*, default_executor=None, workspace_mode=None, codex_speed=None,
                         conversation="", chat_workspace_mode=None, dsh_defaults=None, chat_dsh=None,
                         dsh_receipt=None, receipt_revision=None, codex_transport=None, codex_auto_read=None,
                         dispatch_policy=None):
    if conversation or chat_workspace_mode is not None or chat_dsh is not None:
        identity(conversation)
    if default_executor is not None and default_executor not in DEFAULT_EXECUTORS:
        raise ValueError(localize("默认执行器须为 ask、codex 或 dsh"))
    if dispatch_policy is not None and dispatch_policy not in DISPATCH_POLICIES:
        raise ValueError(localize("请选择主动派单或仅点名派单。"))
    if any(mode is not None and mode not in WORKSPACE_MODES for mode in (workspace_mode, chat_workspace_mode)):
        raise ValueError(localize("无效的工作区模式，请选择 auto、in-place 或 worktree"))
    if codex_speed is not None and codex_speed not in CODEX_SPEEDS:
        raise ValueError(localize("请选择随配置、标准或 Fast"))
    if codex_transport is not None and codex_transport not in CODEX_TRANSPORTS:
        raise ValueError(localize("Codex 传输模式须为 app-server 或 exec"))
    if codex_auto_read is not None and not isinstance(codex_auto_read, bool):
        raise ValueError(localize("无效的 Codex 自动已读设置"))
    if dsh_receipt is not None:
        import dsh_receipts
        if dsh_receipt not in ('normal','silent') or type(receipt_revision) is not int:
            raise ValueError('Invalid global DSH receipt.')
        with connection() as db:
            if dsh_receipts.preferences(db,'')['global_revision'] != receipt_revision:
                raise ValueError('Refresh receipt settings.')
        dsh_receipts.confirm(f"全局 DSH 默认回执 / Global DSH receipts\n{dsh_receipt}\n"
                          "所有继承全局设置的对话，限新派单 / New dispatches in all inheriting chats.")
    with _defaults_transaction(dispatch_policy) as db:
        if dsh_receipt is not None:
            dsh_receipts.set_global_receipt(db, dsh_receipt, receipt_revision)
        # Capture the bound chat's old defaults before updating the machine-wide
        # values. Both parts of one Save click commit or roll back together.
        if chat_workspace_mode is not None or chat_dsh is not None:
            snapshot_model_settings(db, conversation)
        if chat_dsh is not None:
            dsh_options.save(db, conversation, chat_dsh)
        if dsh_defaults is not None:
            dsh_options.save(db, "", dsh_defaults)
        if chat_workspace_mode is not None:
            db.execute("UPDATE conversation_settings SET workspace_mode=? WHERE conversation=?",
                       (chat_workspace_mode, conversation))
        db.execute("INSERT OR IGNORE INTO global_defaults(id) VALUES (1)")
        if codex_transport is not None:
            db.execute("UPDATE global_defaults SET codex_transport=? WHERE id=1", (codex_transport,))
        if codex_auto_read is not None:
            db.execute("UPDATE global_defaults SET codex_auto_read=? WHERE id=1", (int(codex_auto_read),))
        if default_executor is not None:
            db.execute("UPDATE global_defaults SET default_executor=? WHERE id=1", (default_executor,))
        if workspace_mode is not None:
            db.execute("UPDATE global_defaults SET workspace_mode=? WHERE id=1", (workspace_mode,))
        if codex_speed is not None:
            db.execute("INSERT OR IGNORE INTO new_chat_model_settings(executor) VALUES ('codex')")
            db.execute("UPDATE new_chat_model_settings SET speed=? WHERE executor='codex'", (codex_speed,))


def _save_model_settings(executor, conversation, policy, model, effort, *, allow_subagents=None, speed=None):
    codex = executor == "codex"
    with connection(True) as db:
        if conversation is None:
            table, key, value = "new_chat_model_settings", "executor", executor
            db.execute("INSERT OR IGNORE INTO new_chat_model_settings(executor) VALUES (?)", (executor,))
        else:
            snapshot_model_settings(db, conversation)
            table = "conversation_settings" if codex else "dsh_settings"
            key, value = "conversation", conversation
        if policy is not None:
            if policy not in MODEL_POLICIES:
                raise ValueError(localize("无效的 Codex 模型策略" if codex else "无效的 DSH 模型策略"))
            if codex and POLICY_ENV in os.environ:
                raise ValueError(localize("模型策略由环境配置管理"))
            db.execute(f"UPDATE {table} SET policy=? WHERE {key}=?", (policy, value))
        if model is not None:
            if codex:
                saved = db.execute(f"SELECT policy FROM {table} WHERE {key}=?", (value,)).fetchone()[0]
                require_override(os.environ.get(POLICY_ENV, saved))
            db.execute(f"UPDATE {table} SET model=? WHERE {key}=?", (normalize_model(model), value))
        if effort is not None:
            valid = effort in EFFORTS if codex else re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", effort)
            if effort and not valid:
                raise ValueError(localize("无效的推理档位"))
            db.execute(f"UPDATE {table} SET effort=? WHERE {key}=?", (effort or None, value))
        if allow_subagents is not None:
            if codex:
                raise ValueError(localize("仅 DSH 支持子代理开关"))
            flag = normalize_bool_flag(allow_subagents)
            db.execute(f"UPDATE {table} SET allow_subagents=? WHERE {key}=?", (flag, value))
        if speed is not None:
            if not codex:
                raise ValueError(localize("仅 Codex 支持速度设置"))
            if speed not in CODEX_SPEEDS:
                raise ValueError(localize("请选择随配置、标准或 Fast"))
            db.execute(f"UPDATE {table} SET speed=? WHERE {key}=?", (speed, value))


def overview_conversation(preferred=""):
    """Offer the next pending dispatch before restoring a history selection."""
    if preferred:
        identity(preferred)
    with connection() as db:
        row = db.execute("""SELECT conversation,status FROM jobs
            ORDER BY (status='pending') DESC, CASE WHEN status='pending' THEN created END ASC,
                     started DESC, rowid DESC LIMIT 1""").fetchone() if db is not None else None
        if preferred and (not row or row[1] != 'pending'):
            return preferred
        if row:
            return row[0]
    latest = max(legacy_dispatch.history(), key=lambda item: item.started, default=None)
    return latest.conversation if latest else ""


# Add by MHY, 未绑定侧栏在 all_history=False 时也恢复 pending 待选执行器首单
def pending_conversation():
    with connection() as db:
        row = db.execute(
            "SELECT conversation FROM jobs WHERE status='pending' ORDER BY created ASC, rowid ASC LIMIT 1"
        ).fetchone() if db is not None else None
        return row[0] if row else ""


def context_state(conversation):
    return context_with_cli(conversation)[0]


def context_with_cli(conversation):
    """Return the selected binary separately so it never enters the panel payload."""
    if conversation:
        identity(conversation)
    route = pending = None
    with connection() as db:
        import dsh_receipts
        receipt_defaults = dsh_receipts.preferences(db, '')
        opts = dsh_options.preferences(db, conversation)
        defaults = dsh_options.preferences(db, "")
        route = saved_executor(db, conversation) if conversation else None
        version = db.execute("PRAGMA user_version").fetchone()[0] if db is not None else 0
        policy, default_model, next_effort, next_speed = conversation_settings(db if version >= 12 else None, conversation)
        dsh_cols = "policy,model,effort,allow_subagents" if version >= 15 else "policy,model,effort,1"
        dsh = db.execute(f"SELECT {dsh_cols} FROM dsh_settings WHERE conversation=?",
                         (conversation,)).fetchone() if version >= 13 else None
        dsh_policy, dsh_model, dsh_effort, dsh_allow_subagents = dsh or ("inherit_only", None, None, 1)
        default_exec, default_ws_mode = global_defaults(db)
        transport = codex_transport(db)
        auto_read = codex_auto_read(db)
        ws_mode = conversation_workspace_mode(db, conversation) if conversation else default_ws_mode
        import dispatch_workspace as workspace
        location = workspace.workspace_location(db, conversation) if conversation else None
        global_codex = {"policy": "inherit_only", "model": None, "effort": None, "speed": "inherit"}
        global_dsh = {"policy": "inherit_only", "model": None, "effort": None, "allow_subagents": True}
        if version >= 14:
            # No settings row yet: preview exactly what the first dispatch will snapshot.
            allow_col = ",allow_subagents" if version >= 15 else ",1"
            speed_col = ",speed" if version >= 17 else ",'inherit'"
            presets = db.execute(f"""SELECT executor,policy,model,effort{allow_col}{speed_col}
                FROM new_chat_model_settings""")
            for executor, preset_policy, model, effort, allow_sub, preset_speed in presets:
                if executor == "codex":
                    global_codex = {
                        "policy": ("allow_override" if os.environ[POLICY_ENV] == "allow_override" else "inherit_only")
                        if POLICY_ENV in os.environ else preset_policy,
                        "model": model, "effort": effort, "speed": preset_speed or "inherit",
                    }
                elif executor == "dsh":
                    global_dsh = {"policy": preset_policy, "model": model, "effort": effort, "allow_subagents": bool(allow_sub)}
            if POLICY_ENV in os.environ:
                global_codex["policy"] = policy
            if not db.execute("SELECT 1 FROM conversation_settings WHERE conversation=?", (conversation,)).fetchone():
                policy, default_model = global_codex["policy"], global_codex["model"]
                next_effort, next_speed = global_codex["effort"], global_codex["speed"]
            if not dsh:
                dsh_policy, dsh_model = global_dsh["policy"], global_dsh["model"]
                dsh_effort, dsh_allow_subagents = global_dsh["effort"], global_dsh["allow_subagents"]
        if conversation and db is not None:
            # A read-only open must also work before the first write migrates an older database.
            if version == 11:
                choice = db.execute("SELECT effort FROM next_codex_effort WHERE conversation=?", (conversation,)).fetchone()
                next_effort = choice[0] if choice else None
            speed_field = "NULL"
            if version >= 1:
                if version < 12:
                    queued = db.execute("SELECT speed FROM next_codex_speed WHERE conversation=?", (conversation,)).fetchone()
                    next_speed = queued[0] if queued else "inherit"
                speed_field = "requested_speed"
            model_field = "NULL"
            if version >= 3:
                model_field = "requested_codex_model"
                if version < 12 and (next_effort or next_speed != "inherit" or db.execute(
                        "SELECT 1 FROM jobs WHERE conversation=? UNION ALL SELECT 1 FROM routes WHERE conversation=? LIMIT 1",
                        (conversation, conversation)).fetchone()):
                    model_column = "model" if version >= 4 else "NULL"
                    previous = db.execute(f"SELECT policy,{model_column} FROM model_policy WHERE id=1").fetchone()
                    if previous:
                        default_model = previous[1]
                        if POLICY_ENV not in os.environ:
                            policy = previous[0]
            dsh_model_field = "requested_dsh_model" if version >= 15 else "NULL"
            dsh_sub_field = "requested_dsh_allow_subagents" if version >= 15 else "NULL"
            workspace_field = "requested_workspace_mode" if version >= 17 else "NULL"
            pending = db.execute(f"""SELECT {model_field} AS requested_codex_model, {dsh_model_field} AS requested_dsh_model,
                 {dsh_sub_field} AS requested_dsh_allow_subagents, {workspace_field} AS requested_workspace_mode,
                 id AS dispatch_id, cwd, resume, substr(prompt,1,480) AS prompt, mode, effort, {speed_field} AS codex_speed, {followup_mode_column(db)} FROM jobs
                 WHERE conversation=? AND status='pending' ORDER BY created,rowid LIMIT 1""", (conversation,)).fetchone()
        if pending:
            pending = dict(pending)
            if (ws_mode == "worktree" and pending["requested_workspace_mode"] == "in-place"
                    and db.execute("SELECT 1 FROM jobs WHERE id=? AND json_extract(trace,'$.workspace_exception')=1",
                                   (pending["dispatch_id"],)).fetchone()):
                pending["workspace_confirmation"] = True
            explicit = dsh_alerts.explicit_receipt(dsh_alerts.policy(db, pending['dispatch_id']))
            if explicit:
                pending['receipt_policy'] = explicit
    executors, cli = _availability_with_cli()
    available = [key for key, info in executors.items() if info["available"]]
    scope = {"conversation_id": conversation} if conversation else {"new_chat_defaults": True}
    return {**scope, "next_codex_speed": next_speed, "next_codex_effort": next_effort,
            "dsh_model_policy": dsh_policy, "default_dsh_model": dsh_model, "next_dsh_effort": dsh_effort,
            "dsh_allow_subagents": bool(dsh_allow_subagents),
            "codex_model_policy": policy, "model_policy_managed": POLICY_ENV in os.environ,
            "default_codex_model": default_model, "route_executor": effective_executor(route, available),
            "default_executor": default_exec, "workspace_mode": ws_mode, "default_workspace_mode": default_ws_mode,
            "workspace_location": location,
            "dsh_options": opts, "dsh_defaults": defaults,
            "global_defaults": {"default_executor": default_exec, "workspace_mode": default_ws_mode,
                                "dispatch_policy": dispatch_policy(),
                                "has_personal_rule": (ROOT / install_recovery.PERSONAL).is_file(),
                                "codex_transport": transport,
                                "codex_auto_read": auto_read,
                                "dsh_receipt":receipt_defaults['global_policy'],
                                "receipt_revision":receipt_defaults['global_revision'],
                                "codex": global_codex, "dsh": global_dsh},
            "pending_choice": dict(pending) if pending else None, "executors": executors}, cli


def reap_interrupted(conversation=""):
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1":
        return
    # A closed panel does not affect its worker. Recover terminal state after a host crash.
    with connection() as db:
        if db is None:
            return
        attempt = "attempt_id" if db.execute("PRAGMA user_version").fetchone()[0] >= 6 else "NULL"
        where = "status='running' AND updated<?"
        args = [now_ms()-15000]
        if conversation:
            where += " AND conversation=?"
            args.append(conversation)
        active = db.execute(f"SELECT id,trace,conversation,{attempt} AS attempt_id FROM jobs WHERE {where}", args).fetchall()
    for row in active:
        trace = json.loads(row["trace"])
        pid = trace.get("worker") or trace.get("launch_pid")
        if trace.get("batch_launch") in ("queued", "starting"):
            continue  # Until claimed the coordinator owns launch and cancellation.
        if pid and (trace.get("worker_exited") or not worker_alive(pid)):
            outcome = "aborted"
            if trace.get("dsh_host") and trace.get("sending_prompt") and row["attempt_id"]:
                import dsh_control
                state = dsh_control.verify_stop(row, trace, timeout=0)
                if state not in ("completed","failed","withdrawn","aborted"):
                    with connection(True) as db:
                        stamp = now_ms()
                        if db.execute("""UPDATE jobs SET updated=?,cancel_requested=1,trace=?
                                WHERE id=? AND attempt_id=? AND status='running' AND trace=?""",
                                (stamp,json.dumps(trace,ensure_ascii=False),row["id"],row["attempt_id"],row["trace"])).rowcount:
                            dsh_control.record_pending(db,row["id"],row["attempt_id"],state,stamp)
                    continue
                if state in ("completed","failed"):
                    outcome = state
            if trace.get("goal", {}).get("phase") == "active":
                trace["goal"]["phase"] = "interrupted"
            for event in trace.get("events", []):
                if event.get("phase") == "waiting":
                    event["phase"] = "interrupted"
            with connection(True) as db:
                stamp = now_ms()
                updated = db.execute("""UPDATE jobs SET status=?,updated=?,ended_ms=?,trace=?
                    WHERE id=? AND attempt_id IS ? AND status='running' AND trace=?""",
                    (outcome, stamp, stamp, json.dumps(trace, ensure_ascii=False), row["id"], row["attempt_id"], row["trace"]))
                if updated.rowcount:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='dsh_stop_pending'").fetchone():
                        db.execute("DELETE FROM dsh_stop_pending WHERE dispatch=? AND attempt=?", (row["id"],row["attempt_id"]))
                    release_resources(db, row["id"], row["attempt_id"])
                    finish_question_attempt(db, row["id"], row["attempt_id"])
                if updated.rowcount and trace.get("event_store"):
                    db.execute("""UPDATE job_events SET event=json_set(event,'$.phase','interrupted')
                                  WHERE job_id=? AND json_extract(event,'$.phase')='waiting'""", (row["id"],))


def panel_wal_signature(path):
    # A read-only poll can create a zero-byte WAL, then the last writable
    # connection removes it. Neither changes any pages. Keep the main file
    # stamp for checkpoints and the full WAL signature for live commits.
    stamp = run_models.signature(path.with_name(path.name + "-wal"))
    return stamp if stamp and stamp[0] else None


def fingerprint(*, session_files=None):
    reap_interrupted()
    try:
        path = database()
        st = path.stat()
        # Host transcripts and DSH request headers can arrive between worker events.
        with connection() as db:
            paths = set()
            interactions = 0
            if db is not None:
                if db.execute("PRAGMA user_version").fetchone()[0] >= 9:
                    interactions = db.execute("SELECT total(interaction_revision) FROM jobs WHERE interaction_revision>0").fetchone()[0]
                rows = db.execute("""SELECT conversation,executor,json_extract(trace,'$.session_id') AS sid
                                  FROM jobs WHERE status='running' OR updated>? ORDER BY updated DESC LIMIT 200""",
                                  (now_ms() - 30_000,)).fetchall()
                for owner in {r["conversation"] for r in rows}:
                    paths.update(run_models.transcript_paths(owner))
                for sid in sorted({r["sid"] for r in rows if r["executor"] == "dsh" and isinstance(r["sid"],str)}):
                    logs = run_models.dsh_paths(sid)
                    if session_files is None:
                        paths.update(logs)
                    else:
                        session_files[sid] = [(str(p), run_models.signature(p)) for p in logs]
        return (st.st_mtime_ns, st.st_size, panel_wal_signature(path), interactions,
                tuple(run_models.signature(p) for p in sorted(paths)))
    except FileNotFoundError:
        return (0, 0)


def job_trace(db, row):
    trace = json.loads(row["trace"])
    if trace.get("event_store"):
        events = [json.loads(r[0]) for r in db.execute(
            "SELECT event FROM job_events WHERE job_id=? ORDER BY seq", (row["id"],))]
        trace["events"] = events
        trace["files"] = [{k: change[k] for k in ("path", "kind", "move_path") if k in change} for event in events
                          if event["kind"] == "file_change" for change in event["changes"]]
    return trace


def native_launches(conversation, requested, limit, *, session_id=""):
    with connection() as db:
        if db is None:
            return []
        params = []
        where = "executor='codex' AND started IS NOT NULL"
        if conversation:
            where += " AND conversation=?"
            params.append(conversation)
        if requested:
            where += " AND id=?"
            params.append(requested)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        native_fields = "native_session_id,native_rollout_path,native_turn_id" if version >= 9 else (
            "NULL AS native_session_id,NULL AS native_rollout_path,NULL AS native_turn_id")
        if session_id:
            registered = "native_session_id=? OR " if version >= 9 else ""
            where += f" AND ({registered}json_extract(trace,'$.session_id')=? OR resume=?)"
            params.extend([session_id] * (3 if version >= 9 else 2))
        rows = db.execute(f"""SELECT id,resume,substr(prompt,1,4000) AS prompt,cwd,started,updated,status,
                              json_remove(trace,'$.events','$.files','$.pending_files','$.final_message') AS trace,{native_fields} FROM jobs WHERE {where}
                              ORDER BY (status='running') DESC,
                                       CASE WHEN status='running' THEN started ELSE updated END DESC, rowid DESC LIMIT ?""", (*params, limit))
        result = []
        for row in rows:
            trace = json.loads(row["trace"])
            registered = row["native_session_id"] or trace.get("session_id")
            path = row["native_rollout_path"]
            if path and not registered and not row["resume"]:
                # A path-only registration has a second identity in the canonical rollout filename.
                import dashboard_server
                header = dashboard_server.read_session_header(dashboard_server.existing_rollout(pathlib.Path(path)))
                if header and is_identity(header["session_id"]) and pathlib.Path(path).name.removesuffix(".zst").endswith(
                        "-" + header["session_id"] + ".jsonl"):
                    registered = header["session_id"]
            sid = registered or trace.get("resume_session_id") or row["resume"]
            if sid:
                result.append(dict(from_job=True, dispatch_id=row["id"], session_id=sid, started_at=row["started"]/1000,
                                   registered_sid=registered or (sid if path else None), native_rollout_path=path,
                                   native_turn_id=row["native_turn_id"],
                                   ended_at=row["updated"]/1000 if row["status"] != "running" else None,
                                   status=row["status"], target_root=trace.get("workdir") or row["cwd"],
                                   prompt_preview=row["prompt"][:4000]))
        return result


def turn_worker_fields(row, trace):
    fields = {}
    if row["status"] == "running":
        fields["worker_running"] = True
        if trace.get("batch_launch"):
            fields["launch_state"] = trace["batch_launch"]
        if "attempt_id" in row.keys() and row["attempt_id"]:
            fields["cancel_token"] = row["attempt_id"]
    if row["executor"] == "dsh":
        if row["status"] == "running" and (trace.get("dsh_stop") or ("cancel_requested" in row.keys() and row["cancel_requested"])):
            fields["stop_state"] = trace.get("dsh_stop") or "stopping"
        elif row["status"] == "running" and trace.get("dsh_wait"):
            fields["waiting_for_idle"] = trace["dsh_wait"]
        run = trace.get("dsh_control") or {}
        if row["status"] == "running" and lease_path(database(), run):
            fields.setdefault("cancel_token", run["run_token"])
    elif "codex_model_source" in row.keys() and row["codex_model_source"]:
        fields.update({key: row[key] for key in ("requested_codex_model", "launch_codex_model", "codex_model_source") if row[key]})
    elif trace.get("model"):
        fields["launch_codex_model"] = trace["model"]
    return fields


def finish_turn(turn, ended_ms, format_time, *, ended_at=None):
    for event in turn.get("events", []):
        if event.get("phase") == "waiting":
            event["phase"] = "interrupted"
    if ended_ms is not None and not turn.get("ended_at"):
        turn["ended_at"] = ended_at or ended_ms
    if turn.get("ended_at") is not None and turn.get("ended_fmt") in (None, "", "-"):
        turn["ended_fmt"] = format_time(turn["ended_at"])
    if ended_ms is not None and turn.get("started_ms") is not None and turn.get("duration_s") is None:
        turn["duration_s"] = max(0, ended_ms - turn["started_ms"]) / 1000
    elif turn.get("duration_s") is not None:
        turn["duration_s"] = max(0, turn["duration_s"])


def followup_mode_column(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='event_watches'").fetchone():
        return "CASE WHEN EXISTS (SELECT 1 FROM event_watches WHERE dispatch=jobs.id) THEN 'event' ELSE 'timer' END AS followup_mode"
    return "'timer' AS followup_mode"


def _turn_workspace_kind(row, trace):
    kind = trace.get("workspace_kind")
    if kind:
        return kind
    if "workspace_checkout" in row.keys() and row["workspace_checkout"] and row["workspace_source"]:
        if row["workspace_checkout"] != row["workspace_source"]:
            return "worktree"
        if row["mode"] == "write":
            return "in-place"
    plan = trace.get("workspace_plan") or {}
    if plan.get("target"):
        return "worktree"
    if plan.get("repo") and row["mode"] == "write":
        return "in-place"
    return None


def merge_sessions(sessions, limit, requested, repo_identity, format_time, conversation="", *, summary_only=False,
                   resolve_continuations=True, preview_focus="", catalog=False, search=False):
    import dispatch_status
    import dsh_context
    with connection() as db:
        if db is None:
            return
        ids = {did for s in sessions for did in s.get("dispatch_ids", [])}
        lookup = ids | {value for value in requested if value}
        # Withdrawn pending jobs retain their idempotency receipt but never had a run.
        where = "status!='pending' AND (started IS NOT NULL OR json_extract(trace,'$.batch_launch') IS NOT NULL)" + (" AND conversation=?" if conversation else "")
        params = (conversation,) if conversation else ()
        version = db.execute("PRAGMA user_version").fetchone()[0]
        columns = "*"
        if summary_only or preview_focus:
            prompt = "prompt"
            trace = "trace"
            if catalog and not search:
                # Titles and activity need only short text. Search uses the original messages.
                prompt = "substr(prompt,1,240) AS prompt"
                trace = ("json_set(trace,'$.final_message',"
                         "substr(coalesce(json_extract(trace,'$.final_message'),''),1,240))")
            columns = (f"id,conversation,{prompt},cwd,mode,effort,resume,executor,status,created,started,updated,"
                       f"json_remove({trace},'$.events','$.files','$.pending_files') AS trace")
            if version >= 1:
                columns += ",codex_speed"
            if version >= 3:
                columns += ",requested_codex_model,launch_codex_model,codex_model_source"
            if version >= 6:
                columns += ",attempt_id,ended_ms"
            if version >= 9:
                columns += ",native_session_id,native_turn_id,transport_kind"
            if version >= 16:
                columns += ",context_action"
            if version >= 18:
                columns += ",workspace_source,workspace_checkout"
            columns += "," + lineage_columns(version)
        # Opening history is read-only. Before the first post-upgrade write,
        # registered turns are already actionable but have no compaction state.
        if 9 <= version < 16:
            columns += ",NULL AS context_action"
        columns += "," + followup_mode_column(db)
        ordered = f"""SELECT {columns} FROM jobs WHERE {where}
                ORDER BY (status='running') DESC, CASE WHEN status='running' THEN started ELSE updated END DESC, rowid DESC"""
        rows = {r["id"]: r for r in db.execute(ordered+" LIMIT ?", (*params, limit))}
        if limit > 0 and len(rows) == limit:
            # Multiple rounds of a native session must not consume the entire
            # page and suppress its next-page link.
            def group_key(row):
                native = row["native_session_id"] if version >= 9 else None
                if row["executor"] == "dsh":
                    native = continuation_session("dsh", json.loads(row["trace"]), native, row["resume"])
                return (row["executor"], row["conversation"], native or row["id"])
            groups = {group_key(row) for row in rows.values()}
            if len(groups) < limit:
                for row in db.execute(ordered+" LIMIT -1 OFFSET ?", (*params, limit)):
                    rows[row["id"]] = row
                    groups.add(group_key(row))
                    if len(groups) >= limit:
                        break
        dsh_match = "(native_session_id=? OR resume=? OR json_extract(trace,'$.session_id')=?)" if version >= 9 else "(resume=? OR json_extract(trace,'$.session_id')=?)"
        dsh_match_arg_count = 3 if version >= 9 else 2
        # Silent wakes can move a long-finished dispatch above the query limit.
        if version >= 9 and limit > 0 and len(rows) >= limit:
            present = {r["native_session_id"] for r in rows.values() if r["executor"] == "dsh"}
            lookup.update(dsh_context.recent_sessions(conversation,limit) - present)
        # A first all-history page may need a whole deck of active jobs.
        # Resolve the page in one scan rather than scanning the JSON session
        # bindings separately for each dispatch. Stay below 999 SQL parameters.
        missing_ids = list(lookup - rows.keys()) if limit >= 0 else []
        for start in range(0, len(missing_ids), 200):
            batch = missing_ids[start:start+200]
            slots = ",".join("?" for _ in batch)
            match = dsh_match.replace("=?", " IN (" + slots + ")")
            matches = db.execute(
                f"SELECT {columns} FROM jobs WHERE {where} AND (id IN ({slots}) OR (executor='dsh' AND {match}))",
                (*params, *(batch * (1 + dsh_match_arg_count))),
            ).fetchall()
            for row in matches:
                rows.setdefault(row["id"], row)
        traces = {did: (json.loads(row["trace"]) if summary_only or preview_focus else job_trace(db, row))
                  for did, row in rows.items()}
        dsh_sids = set()
        for did, row in rows.items():
            if limit < 0 or did in ids or row["executor"] != "dsh":
                continue
            sid = continuation_session("dsh", traces[did], row["native_session_id"] if version >= 9 else None, row["resume"])
            if sid:
                dsh_sids.add((row["conversation"], sid))
        # Fetch a page's sibling turns in batches. Scanning the entire chat once
        # for every session makes opening an unrelated short dispatch expensive.
        native_ids = sorted({sid for _, sid in dsh_sids})
        for start in range(0, len(native_ids), 250):
            batch = native_ids[start:start+250]
            slots = ",".join("?" for _ in batch)
            match = dsh_match.replace("=?", " IN (" + slots + ")")
            siblings = db.execute(
                f"SELECT {columns} FROM jobs WHERE {where} AND executor='dsh' AND {match}",
                (*params, *(batch * dsh_match_arg_count)))
            for row in siblings:
                sdid = row["id"]
                if sdid in rows:
                    continue
                strace = json.loads(row["trace"]) if summary_only or preview_focus else job_trace(db, row)
                sid = continuation_session("dsh", strace, row["native_session_id"] if version >= 9 else None, row["resume"])
                if (row["conversation"], sid) in dsh_sids:
                    rows[sdid] = row
                    traces[sdid] = strace
        previews = set(rows) if catalog else set()
        if preview_focus:
            # Preserve the full selected native session and any currently active
            # turns. Never construct a continuation revision from a preview.
            selected = {did for s in sessions if s["session_id"] == preview_focus for did in s.get("dispatch_ids", [])}
            for did, row in rows.items():
                sid = continuation_session(row["executor"], traces[did], row["native_session_id"] if version >= 9 else None, row["resume"])
                if row["status"] != "running" and preview_focus not in (did, sid) and did not in selected:
                    previews.add(did)
            full = sorted(rows.keys() - previews)
            extra = ",NULL AS context_action" if 9 <= version < 16 else ""
            for start in range(0, len(full), 300):
                batch = full[start:start+300]
                slots = ",".join("?" for _ in batch)
                for row in db.execute(f"SELECT *{extra},{followup_mode_column(db)} FROM jobs WHERE {where} AND id IN ({slots})", (*params, *batch)):
                    rows[row["id"]] = row
                    traces[row["id"]] = job_trace(db, row)
        continuation = {}
        heads = {}
        recipients = {}
        import dsh_automation
        with dsh_automation.ledger() as ledger:
            for sid, owner, revision in session_routes.bindings(ledger):
                recipients[("dsh", sid)] = (owner, revision)
        if version >= 21 and len(rows) > 1:
            keys = {(r["executor"], continuation_session(r["executor"],traces[did],r["native_session_id"],r["resume"]))
                    for did, r in rows.items()}
            recipients.update(session_routes.history_owners(db, keys - recipients.keys()))
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        policies = {}
        if "monitor_receipt_policy" in tables:
            policy_ids = list(rows)
            for start in range(0, len(policy_ids), 300):
                batch = policy_ids[start:start+300]
                slots = ",".join("?" for _ in batch)
                policies.update(db.execute(f"""SELECT dispatch,policy FROM monitor_receipt_policy
                    WHERE dispatch IN ({slots})""", batch))
        children, workspaces, panel_steers = {}, set(), {}
        dispatches = [] if catalog else list(rows)
        for start in range(0, len(dispatches), 300):
            batch = dispatches[start:start+300]
            slots = ",".join("?" for _ in batch)
            if "dispatch_steers" in tables:
                # Return only the most recent panel receipt per attempt, never message text or raw errors.
                for did, attempt, key, status in db.execute(f"""SELECT dispatch_id,attempt_id,steer_id,state
                    FROM dispatch_steers WHERE rowid IN (
                        SELECT max(rowid) FROM dispatch_steers WHERE origin='panel' AND dispatch_id IN ({slots})
                        GROUP BY dispatch_id,attempt_id)""", batch):
                    panel_steers[did, attempt] = dict(steer_id=key, delivery_state="accepted" if status == "claimed" else status)
            if "dispatch_children" in tables:
                children.update(db.execute(f"""SELECT dispatch,count(*) FROM dispatch_children
                    WHERE dispatch IN ({slots}) GROUP BY dispatch""", batch))
            if "workspace_runs" in tables:
                workspaces.update(r[0] for r in db.execute(
                    f"SELECT dispatch FROM workspace_runs WHERE dispatch IN ({slots})", batch))
        for did, row in rows.items():
            native = row["native_session_id"] if version >= 9 else None
            sid = continuation_session(row["executor"], traces[did], native, row["resume"])
            fields = dict(dispatch_created_ms=row["created"], followup_mode=row["followup_mode"], parent_dispatch_id=row["parent_dispatch_id"] if "parent_dispatch_id" in row.keys() else None,
                          origin=row["origin"] if "origin" in row.keys() else "agent", can_continue=False,
                          native_session_id=sid)
            # A normal DSH launch without overrides deliberately writes no policy row.
            # Do not infer delivery for unstarted jobs, legacy imports or unknown policies.
            if policies.get(did) in ("normal", "silent"):
                fields["receipt_policy"] = policies[did]
            elif (did not in policies and row["executor"] == "dsh" and row["started"] is not None
                  and version >= 6 and row["attempt_id"]):
                fields["receipt_policy"] = "normal"
            if traces[did].get("initiated_by"):
                fields["initiated_by"] = traces[did]["initiated_by"]
            if did in children:
                fields["child_count"] = children[did]
                fields["child_attempt"] = row["attempt_id"]
            if sid and version >= 21:
                key = (row["executor"],sid)
                if key not in recipients:
                    recipients[key] = session_routes.current(db,*key)
                fields["session_owner"],fields["owner_revision"] = recipients[key]
            if not catalog and did in workspaces and (details := workspace_details(db, did)):
                fields["workspace"] = details
            if traces[did].get("goal"):
                fields.update(goal=traces[did]["goal"], goal_attempt=row["attempt_id"])
            if did in previews:
                continuation[did] = dict(fields, history_preview=True)
                continue
            attempt = row["attempt_id"] if version >= 6 else ""
            fields.update(interaction_snapshot(db, did, attempt, version))
            if (did, attempt or "") in panel_steers:
                fields["panel_steer"] = panel_steers[did, attempt or ""]
            if row["executor"] == "codex" and "transport_kind" in row.keys() and row["transport_kind"]:
                fields["transport_kind"] = row["transport_kind"]
            continuation[did] = fields
            if row["executor"] == "codex" and native and sid and row["native_turn_id"]:
                codex_context.action_fields(fields, row, traces[did], now_ms())
            if row["executor"]=="dsh" and native and version>=16:
                dsh_context.fields(fields,row,traces[did])
            workdir = _resolve_lineage_workdir(db, row, traces[did])
            if (not resolve_continuations or not sid or row["status"] not in ("completed", "aborted", "failed")
                    or not workdir):
                continue
            key = (row["executor"], sid)
            if key not in heads:
                heads[key] = native_session_head(db, *key)
            if heads[key] and heads[key]["id"] == did:
                fields["can_continue"] = fields.get("compact_action", {}).get("state") != "running"
                fields["continue_revision"] = dispatch_status.panel_revision(row["conversation"], did, db)
            elif (version >= 21 and heads[key] and heads[key]["conversation"] != row["conversation"]
                  and heads[key]["status"] in ("completed", "aborted", "failed")):
                # Old chats can select their own last visible turn. Pin the
                # request to the real head so a concurrent reply invalidates it.
                head = db.execute("SELECT * FROM jobs WHERE id=?", (heads[key]["id"],)).fetchone()
                trace = json.loads(head["trace"])
                if (trace.get("session_route") and (head["native_session_id"] or trace.get("session_id")) == sid
                        and trace.get("handoff_from") != sid and _resolve_lineage_workdir(db, head, trace)):
                    if head["id"] not in rows and head["id"] not in policies and "monitor_receipt_policy" in tables:
                        head_policy = dsh_alerts.policy(db, head["id"])
                        policies[head["id"]] = head_policy["policy"] if head_policy else "normal"
                    # The old turn keeps its own badge. Only the composer follows the new head.
                    fields["continue_receipt_policy"] = "silent" if policies.get(head["id"]) == "silent" else "normal"
                    fields.update(can_continue=True, latest_parent=head["id"], continue_revision=
                                  dispatch_status.panel_revision(head["conversation"], head["id"], db))
    for s in sessions:
        for t in s["turns"]:
            row = rows.get(t.get("dispatch_id"))
            if row:
                t.update(continuation[row["id"]])
                t.update(executor=row["executor"], conversation_id=row["conversation"])
                trace = traces[row["id"]]
                if row["executor"] == "codex" and not t.get("final_message") and trace.get("final_message"):
                    t["final_message"] = trace["final_message"]
                t.update(turn_worker_fields(row, trace))
                t.update(run_models.labels(row, trace))
                ws_kind = _turn_workspace_kind(row, trace)
                if ws_kind:
                    t["workspace_kind"] = ws_kind
                if row["executor"] == "codex" and "codex_speed" in row.keys():
                    t.setdefault("codex_speed", row["codex_speed"])
                    if trace.get("tokens"):
                        t["tokens"] = trace["tokens"]
                    codex_context.merge_snapshot(t, trace)
                    # CLI item IDs cover the full command lifecycle. Rollouts also
                    # report the same completed commands, often with different IDs.
                    commands = [e for e in trace.get("events", []) if e["kind"] == "command"]
                    if commands:
                        others = [e for e in t["events"] if e["kind"] != "command"]
                        t["events"] = sorted(others + commands, key=lambda e: e.get("started_ms") or 0)
                        t["cmd_count"] = len(commands)
                    if trace.get("transport_kind") == "codex_app_server" and trace.get("events"):
                        changes = [e for e in trace["events"] if e["kind"] == "file_change"]
                        notes = [e for e in trace["events"] if e["kind"] == "commentary"]
                        texts = {e["text"] for e in notes}
                        others = [e for e in t["events"] if not (changes and e["kind"] == "file_change")
                                  and not (e["kind"] == "commentary" and e.get("text") in texts)]
                        t["events"] = sorted(others + changes + notes, key=lambda e: e.get("started_ms") or 0)
                        if changes:
                            t["files"] = trace.get("files", [])
                if row["status"] in ("failed", "aborted") or (
                        row["status"] == "completed" and t.get("status") in ("running", "unverified")):
                    if t.get("status") != "aborted":
                        t["status"] = row["status"]
                if t.get("status") in ("completed", "aborted", "failed", "unverified"):
                    end = None
                    if row["status"] != "running":
                        end = row["ended_ms"] if "ended_ms" in row.keys() else None
                        end = end or row["updated"]
                    finish_turn(t, end, format_time)
        if s["turns"] and s["turns"][-1].get("conversation_id"):
            s["conversation_id"] = s["turns"][-1]["conversation_id"]
            if "status" in s["turns"][-1]:
                s["status"] = s["turns"][-1]["status"]
    dsh_groups = {}
    for did, row in rows.items():
        if did in ids:
            continue
        trace = traces[row["id"]]
        cwd = trace.get("workdir") or (trace.get("workspace_plan") or {}).get("directory") or row["cwd"]
        project_key, project_root, project, _ = repo_identity(cwd)
        started, updated, status = row["started"] or row["created"], row["updated"], row["status"]
        events = trace.get("events", [])
        turn = dict(turn_id=did, dispatch_id=did, conversation_id=row["conversation"], executor=row["executor"],
                    native_session_id=trace.get("session_id") or "", model="", effort=row["effort"] if row["executor"] == "codex" else "",
                    cwd=cwd, workspace_kind=_turn_workspace_kind(row, trace), prompt=row["prompt"], final_message=trace.get("final_message") or "", status=status,
                    started_ms=started, started_fmt=format_time(started), ended_fmt="",
                    last_event_ms=trace.get("last_event_ms"), duration_s=None,
                    events=events, files=trace.get("files", []), cmd_count=sum(e["kind"] == "command" and e.get("is_shell", True) for e in events), tokens=trace.get("tokens"))
        if status != "running":
            end = row["ended_ms"] if "ended_ms" in row.keys() else None
            finish_turn(turn, end or updated, format_time)
        if row["executor"] == "codex" and "codex_speed" in row.keys():
            turn["codex_speed"] = row["codex_speed"]
            codex_context.merge_snapshot(turn, trace)
        turn.update(turn_worker_fields(row, trace))
        turn.update(continuation[did])
        if catalog and not search:
            # Never scan every transcript for the dispatcher badge of an unopened turn.
            turn.update({k: trace[k] for k in ("model", "model_display", "effort", "model_inherited") if trace.get(k)})
        else:
            turn.update(run_models.labels(row, trace))
        dsh_sid = continuation[did]["native_session_id"] if row["executor"] == "dsh" else ""
        if dsh_sid:
            dsh_groups.setdefault((row["conversation"], dsh_sid), []).append((did, row, turn))
            continue
        sessions.append(dict(session_id=did, dispatch_ids=[did], direction="ag_to_" + row["executor"], conversation_id=row["conversation"], executor=row["executor"],
                             cwd=cwd, project=project, project_root=project_root, project_key=project_key,
                             model=turn["model"], effort=turn["effort"], updated_ms=started if status == "running" else updated,
                             updated_fmt=format_time(updated), status=status, turns=[turn], tokens_used=0))
    # Multi-row detail hydration needs the same committed projections as
    # the catalog. Request ownership and pending/removed fallback stay in live().
    heads = dsh_context.catalog_heads(sid for _, sid in dsh_groups) if len(dsh_groups) > 1 else None
    for (_, sid), group in dsh_groups.items():
        group.sort(key=lambda item: (item[1]["started"] or 0, item[1]["created"] or 0, item[0]))
        dsh_context.merge(group, sid, traces, heads=heads)
        last_did, last_row, last_turn = group[-1]
        status = "running" if any(turn["status"] == "running" or turn.get("dsh_external_running")
                                  for _, _, turn in group) else last_turn["status"]
        max_updated = max(row["updated"] for _, row, _ in group)
        for _, _, native_turn in group:
            if native_turn.get("dsh_external"):
                latest = native_turn["dsh_external"][-1]
                max_updated = max(max_updated,latest.get("updated",latest["time"]))
        updated_ms = last_row["started"] if last_row["status"] == "running" else max_updated
        cwd = last_turn["cwd"]
        project_key, project_root, project, _ = repo_identity(cwd)
        model = last_turn["model"] or next((turn["model"] for _, _, turn in reversed(group) if turn.get("model")), "")
        effort = last_turn["effort"] or next((turn["effort"] for _, _, turn in reversed(group) if turn.get("effort")), "")
        sessions.append(dict(session_id=sid, dispatch_ids=[did for did, _, _ in group], direction="ag_to_dsh",
                             conversation_id=last_row["conversation"], executor="dsh", cwd=cwd, project=project,
                             project_root=project_root, project_key=project_key, model=model, effort=effort,
                             updated_ms=updated_ms, updated_fmt=format_time(max_updated), status=status,
                             turns=[turn for _, _, turn in group], tokens_used=0))
