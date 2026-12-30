"""Independent DSH submissions with per-item transactions and post-commit launch."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import dispatch_workspace as workspace
import event_followup
import routing

NAME = "open_codex_monitor_batch"
FIELDS = {"dispatch_id", "prompt", "cwd", "mode", "effort", "workspace_mode", "dsh_model",
          "dsh_agent", "dsh_permission", "dsh_allow_subagents"}
LIMIT = 50
MAX_BYTES = 1 << 20


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf8")


def _digest(value):
    return hashlib.sha256(_encoded(value)).hexdigest()


def profile():
    import dsh_groups
    return _digest([os.path.normcase(str(p.resolve())) for p in (routing.database(),dsh_groups.home())])


def installed(db):
    return db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='dispatch_batches'").fetchone() is not None


def install(db):
    workspace._tables(db)
    # Never executescript inside the dispatch transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS dispatch_batches(
        owner TEXT, batch TEXT, request TEXT NOT NULL, received INTEGER NOT NULL,
        PRIMARY KEY(owner,batch))""")
    db.execute("""CREATE TABLE IF NOT EXISTS dispatch_batch_items(
        owner TEXT, batch TEXT, position INTEGER, did TEXT NOT NULL, spec TEXT NOT NULL,
        attempt TEXT, outcome TEXT NOT NULL, code TEXT, phase TEXT, ticket TEXT, changed INTEGER,
        PRIMARY KEY(owner,batch,position), UNIQUE(owner,batch,did),
        FOREIGN KEY(owner,batch) REFERENCES dispatch_batches ON DELETE CASCADE)""")
    db.execute("CREATE INDEX IF NOT EXISTS batch_queue ON dispatch_batch_items(phase,changed)")
    db.execute("CREATE INDEX IF NOT EXISTS batch_lookup ON dispatch_batch_items(did,attempt)")
    # Retain the request fingerprint, never a deleted task's content. Old calls must not recreate it.
    db.execute("""CREATE TRIGGER IF NOT EXISTS batch_complete AFTER UPDATE OF status ON jobs
        WHEN NEW.status IN ('completed','failed','aborted') BEGIN
        UPDATE dispatch_batch_items SET phase='closed',ticket=NULL,changed=NEW.updated
        WHERE did=NEW.id AND attempt=NEW.attempt_id AND phase IS NOT NULL;
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS batch_remove AFTER DELETE ON jobs BEGIN
        UPDATE dispatch_batch_items SET phase=NULL,ticket=NULL,attempt=NULL,outcome='rejected',code='removed'
        WHERE did=OLD.id AND attempt IS OLD.attempt_id;
        END""")


class Confirmation(ValueError):
    pass


class Reservation:
    def __init__(self, db, available, probes):
        self.db, self.available, self.probes = db, available, probes
        self.profile = profile()
        routing.clean_leases(db)
        routing.recover_legacy_leases(db, "")
        self.leases = list(routing.active_leases(db, "workspace", ""))

    def repository(self, cwd, writing):
        result = self.probes.get(cwd)
        if result is None:
            raise ValueError("Workspace changed during reservation")
        repo, identity, root_identity = result
        if workspace._identity(cwd) != identity or (repo and workspace._identity(repo) != root_identity):
            raise ValueError("Workspace changed during reservation")
        if repo is None and writing:
            workspace.require_plain_workspace(cwd)
        return repo

    def reserve(self, owner, did, mode, ws_mode, cwd):
        db = self.db
        if (ws_mode == "in-place" and mode == "write" and
                routing.conversation_workspace_mode(db, owner) == "worktree"):
            opts = routing.dsh_options.preferences(db, owner)
            row = db.execute("SELECT request FROM dsh_tasks WHERE id=?", (did,)).fetchone()
            permission = json.loads(row[0]).get("permission") if row else None
            if (permission != "read-only" and opts["permission"] != "read-only"
                    and (not cwd or self.repository(Path(cwd), True))):
                raise Confirmation("Use the single dispatch panel to confirm this workspace exception.")
        routing.start_job(db, did, "dsh", batch=self)
        db.execute("INSERT OR REPLACE INTO routes VALUES (?, 'dsh')", (owner,))
        db.execute("DELETE FROM executor_requests WHERE conversation=?", (owner,))
        lease = db.execute("""SELECT l.resource_key,l.dispatch_id,l.conversation AS conversation_id,
            j.executor,l.kind,l.access_mode,l.resource_path AS path,j.workspace_source,j.workspace_checkout
            FROM resource_leases l JOIN jobs j ON j.id=l.dispatch_id
            WHERE l.dispatch_id=? AND l.kind='workspace'""", (did,)).fetchone()
        if not lease:
            raise ValueError("Missing workspace reservation")
        self.leases.append(lease)


def _lookup(db, owner, batch, request):
    if not installed(db):
        return False
    row = db.execute("SELECT request FROM dispatch_batches WHERE owner=? AND batch=?", (owner,batch)).fetchone()
    if row and row[0] != request:
        raise ValueError("batch_id already belongs to a different submission")
    return bool(row)


_HINTS = {
    "invalid_cwd": "Choose an existing absolute working directory.",
    "invalid_task": "Check the prompt, normal DSH options and saved permissions.",
    "goal_requires_single": "Use a single DSH dispatch for Goal.",
    "workspace_confirmation": "Submit this item separately and confirm the workspace in the panel.",
    "resource_conflict": "Check the workspace and wait for incompatible writers to finish.",
    "dispatch_id_conflict": "This ID is already in use. Check the original submission.",
    "removed": "The original job was removed.",
    "attempt_unavailable": "The original attempt is no longer available. Check the job before retrying.",
}


def _result(db, owner, batch, replay):
    from followup_hook import receipt_filename
    results, counts = [], {}
    # Each reservation records earlier writers. Count later peers too without
    # expanding workspace details or disclosing other chats' task IDs.
    later = dict(db.execute("""SELECT p.value,count(*) FROM dispatch_batch_items b
        JOIN workspace_runs w ON w.dispatch=b.did AND w.attempt=b.attempt
        JOIN json_each(w.details,'$.shared_with') p
        WHERE b.owner=? AND b.batch=? AND b.phase IS NOT NULL GROUP BY p.value""",(owner,batch)))
    for item in db.execute("""SELECT b.*,j.status,j.executor,j.native_session_id,
            json_extract(j.trace,'$.batch_launch') AS stage,json_extract(j.trace,'$.dsh_delivery') AS delivery,
            json_extract(w.details,'$.directory') AS directory,json_extract(w.details,'$.actual') AS actual,
            json_array_length(w.details,'$.shared_with') AS sharing,json_extract(w.details,'$.snapshot') AS snapshot
        FROM dispatch_batch_items b LEFT JOIN jobs j ON j.id=b.did AND j.conversation=b.owner
            AND j.attempt_id=b.attempt
        LEFT JOIN workspace_runs w ON w.dispatch=j.id AND w.attempt=j.attempt_id
        WHERE b.owner=? AND b.batch=? ORDER BY b.position""", (owner,batch)):
        did, outcome = item["did"], item["outcome"]
        result = dict(index=item["position"], dispatch_id=did)
        if item["code"]:
            result["code"] = item["code"]
        elif not item["status"]:
            outcome = "rejected"
            result["code"] = "attempt_unavailable"
        else:
            watched = event_followup.watched(db, did)
            status = item["status"]
            if replay:
                outcome = "replayed"
            if status == "failed":
                outcome = "uncertain" if item["delivery"] in ("prepared", "opened", "unknown") else "failed"
            result.update(status=status, executor=item["executor"], attempt_id=item["attempt"],
                          replayed=bool(replay or item["outcome"] == "replayed"),
                          launch_state=item["stage"] if status == "running" else status,
                          followup_mode="event" if watched else "timer", followup_artifact=receipt_filename(did),
                          workspace=dict(directory=item["directory"],actual=item["actual"],
                                         shared_count=(item["sharing"] or 0)+later.get(did,0), snapshot=item["snapshot"]))
            if item["native_session_id"]:
                result["native_session_id"] = item["native_session_id"]
            result.update(routing.dsh_alerts.public(db, did))
        if result.get("code"):
            result["message"] = _HINTS.get(result["code"],"Check the current model and permission settings.")
        if outcome in ("failed","uncertain"):
            result["message"] = "Check the original dispatch ID. Do not resubmit."
        result["outcome"] = outcome
        results.append(result)
        counts[outcome] = counts.get(outcome, 0) + 1
    return dict(result_kind="dispatch_batch",conversation_id=owner,batch_id=batch,
                items=results,counts=counts,replayed=replay)


def _validate_item(task):
    if task.keys() - FIELDS or not isinstance(task.get("prompt"), str):
        raise ValueError("Invalid batch fields")
    for key, value in task.items():
        if key == "dsh_allow_subagents":
            if type(value) is not bool:
                raise ValueError("Invalid DSH subagent option")
        elif not isinstance(value, str):
            raise ValueError("Expected a string")


def _preflight(tasks):
    probes, errors = {}, {}
    for task in tasks:
        try:
            if isinstance(task.get("prompt"),str) and task["prompt"].lstrip().split(None,1)[:1] == ["/goal"]:
                errors[task["dispatch_id"]] = "goal_requires_single"
                continue
            _validate_item(task)
            if task.get("cwd"):
                cwd = Path(task["cwd"])
                if not cwd.is_absolute() or not cwd.is_dir():
                    errors[task["dispatch_id"]] = "invalid_cwd"
                    continue
                cwd = cwd.resolve()
                if cwd not in probes:
                    repo = workspace.git_root(cwd)
                    probes[cwd] = (repo,workspace._identity(cwd),workspace._identity(repo) if repo else None)
        except (ValueError, OSError, subprocess.SubprocessError):
            errors[task["dispatch_id"]] = "invalid_task"
    return probes, errors


def _insert(db, owner, batch, request, tasks, followup, received, available, probes, errors):
    routing.snapshot_model_settings(db, owner)
    selected = routing.executor_request(db, owner)
    route = selected[0] if selected else routing.previous_executor(db, owner)
    if not route:
        route = routing.effective_executor(None, available, routing.conversation_default_executor(db, owner))
    if route != "dsh" or (selected and not selected[1]) or "dsh" not in available:
        raise ValueError("Select an available DSH executor in the Monitor panel before batching.")
    if db.execute("SELECT 1 FROM jobs WHERE conversation=? AND status='pending' LIMIT 1",(owner,)).fetchone():
        raise ValueError("Resolve the pending dispatch choice in the Monitor panel before batching.")
    if routing.dsh_options.preferences(db, owner).get("mode") == "goal":
        raise ValueError("Use normal DSH mode for a batch.")
    db.execute("INSERT INTO dispatch_batches VALUES(?,?,?,?)", (owner, batch, request, received))
    reservation = Reservation(db, available, probes)
    for index, task in enumerate(tasks):
        did = task["dispatch_id"]
        spec = _digest([task,followup])
        code = errors.get(did)
        outcome, attempt, phase = "rejected", None, None
        old = db.execute("""SELECT j.conversation,j.attempt_id,b.spec FROM jobs j
            LEFT JOIN dispatch_batch_items b ON j.id=b.did AND b.attempt=j.attempt_id AND b.owner=j.conversation
            WHERE j.id=? LIMIT 1""", (did,)).fetchone()
        if old:
            if old[0] == owner and old[2] == spec:
                outcome,attempt,code = "replayed",old[1],None
            else:
                code = "dispatch_id_conflict"
        elif not code:
            db.execute("SAVEPOINT batch_item")
            try:
                kwargs = {k:v for k,v in task.items() if k not in ("dispatch_id","prompt","cwd")}
                routing.prepare(owner, did, task["prompt"], task.get("cwd",""),
                                followup_mode=followup, _batch=reservation, **kwargs)
                attempt = db.execute("SELECT attempt_id FROM jobs WHERE id=?", (did,)).fetchone()[0]
                outcome,phase = "accepted","queued"
            except (ValueError,OSError,subprocess.SubprocessError) as exc:
                db.execute("ROLLBACK TO batch_item")
                if isinstance(exc, Confirmation):
                    outcome,code = "requires_confirmation","workspace_confirmation"
                else:
                    code = getattr(exc, "code", "invalid_task")
            db.execute("RELEASE batch_item")
        db.execute("""INSERT INTO dispatch_batch_items
            (owner,batch,position,did,spec,attempt,outcome,code,phase,changed)
            VALUES (?,?,?,?,?,?,?,?,?,?)""", (owner,batch,index,did,spec,attempt,outcome,code,phase,received))


def submit(owner, batch, tasks, followup="auto"):
    received = routing.now_ms()
    routing.identity(owner)
    routing.identity(batch)
    if followup not in ("auto","event","timer") or not isinstance(tasks,list):
        raise ValueError("Expected an array of DSH tasks and auto, event or timer follow-up.")
    if not 1 <= len(tasks) <= LIMIT:
        raise ValueError(f"Received {len(tasks)} tasks. Submit 1–{LIMIT} DSH tasks per batch.")
    if any(not isinstance(t,dict) or not routing.is_identity(t.get("dispatch_id")) for t in tasks):
        raise ValueError("Each task needs a valid dispatch_id")
    if any(t.keys() & {"conversation_id","origin","run_token","proof","owner","ownership","attempt_id",
                       "executor","followup_mode","alerts","receipt_policy"} for t in tasks):
        raise ValueError("Batch items cannot set routing, authorization or notification fields.")
    if len({t["dispatch_id"] for t in tasks}) != len(tasks):
        raise ValueError("Duplicate dispatch_id within batch")
    size = len(_encoded(dict(conversation_id=owner,batch_id=batch,followup_mode=followup,tasks=tasks)))
    if size > MAX_BYTES:
        raise ValueError(f"Received {size} bytes. Limit the request to {MAX_BYTES} bytes (1 MiB).")
    request = _digest([tasks,followup])
    with routing.connection() as db:
        if _lookup(db,owner,batch,request):
            return _result(db,owner,batch,True)
    if os.environ.get("ANTIGRAVITY_MONITOR_DISABLE_BATCH") == "1":
        raise ValueError("New batch submissions are disabled. Use individual submissions.")
    routing.check_launch_runtime()
    probes, errors = _preflight(tasks)
    available = [key for key in routing.EXECUTORS if routing.executable(key)]
    routing.reap_interrupted()
    event_followup.wait_for_start(owner,tasks[0]["dispatch_id"],followup)
    with routing.connection(True) as db:
        if _lookup(db,owner,batch,request):
            return _result(db,owner,batch,True)
        routing.check_launch_runtime()
        _insert(db,owner,batch,request,tasks,followup,received,available,probes,errors)
        result = _result(db,owner,batch,False)
    if result["counts"].get("accepted"):
        try:
            launch()
        except (OSError,RuntimeError):
            result["recovery_pending"] = True
    return result


def _popen(script, *args):
    return subprocess.Popen([sys.executable, str(routing.ROOT / script), *args],
        env=routing.codex_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def launch():
    child = _popen("batch_launcher.py")
    threading.Thread(target=child.wait, name="monitor-batch-reaper", daemon=True).start()


def recover():
    """Only a writable MCP host may restart a coordinator. Reads never create tasks."""
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1":
        return
    import dispatch_log
    try:
        with routing.connection() as db:
            if not installed(db) or not db.execute(
                    "SELECT 1 FROM dispatch_batch_items WHERE phase IN ('queued','starting') LIMIT 1").fetchone():
                return
        with dispatch_log.locked(_lock(), wait=False):
            pass
        routing.check_launch_runtime()
        launch()
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        pass  # A running coordinator owns the queue, or recovery must wait for the next check.


def supervise():
    while True:
        recover()
        time.sleep(5)


def _lock():
    path = routing.database().with_suffix(".batch-launch.lock")
    if path.is_symlink() or path.resolve().parent != routing.database().parent.resolve():
        raise ValueError("Unsafe launch lock")
    return path


def _end(db, did, attempt, ticket, message):
    # A worker must atomically claim its ticket before performing any side effect.
    # Once it did, only normal worker completion/stop/reaping may release the lease.
    stamp = routing.now_ms()
    if not db.execute("""UPDATE dispatch_batch_items SET phase='closed',ticket=NULL,changed=?
            WHERE did=? AND attempt=? AND ticket IS ? AND phase IN ('starting','queued')""",
            (stamp,did,attempt,ticket)).rowcount:
        return
    if db.execute("""UPDATE jobs SET status=CASE WHEN cancel_requested THEN 'aborted' ELSE 'failed' END,
            updated=?,ended_ms=?,trace=json_set(trace,'$.batch_launch','closed','$.final_message',?)
            WHERE id=? AND attempt_id=? AND status='running'""", (stamp,stamp,message,did,attempt)).rowcount:
        routing.release_resources(db,did,attempt)
        routing.finish_question_attempt(db,did,attempt)


def cancel_reserved(db, did, attempt, ticket):
    _end(db,did,attempt,ticket,"Stopped before launch.")


def _spawn(entry, *siblings):
    entries = (entry, *siblings)
    try:
        worker = _popen("dispatch_worker.py", *(v for item in entries for v in item))
    except (OSError,ValueError):
        with routing.connection(True) as db:
            for did, attempt, ticket in entries:
                _end(db,did,attempt,ticket,"Unable to create the DSH worker. No prompt submitted.")
        return
    stamp = routing.now_ms()
    with routing.connection(True) as db:
        for did, attempt, ticket in entries:
            if not db.execute("""UPDATE jobs SET trace=json_set(trace,'$.launch_pid',?),started=?,updated=?
                WHERE id=? AND attempt_id=? AND status='running' AND cancel_requested=0
                AND EXISTS(SELECT 1 FROM dispatch_batch_items WHERE did=? AND attempt=? AND ticket=? AND phase='starting')""",
                (worker.pid,stamp,stamp,did,attempt,did,attempt,ticket)).rowcount:
                _end(db,did,attempt,ticket,"Stopped before launch.")
    return worker


def ready(did, attempt, ticket):
    """Wait outside the writer transaction for the parent to publish the OS PID."""
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        with routing.connection() as db:
            row = db.execute("""SELECT json_extract(j.trace,'$.launch_pid') FROM jobs j
                JOIN dispatch_batch_items b ON b.did=j.id AND b.attempt=j.attempt_id
                WHERE j.id=? AND j.attempt_id=? AND b.ticket=? AND b.phase='starting'
                AND j.status='running' AND j.cancel_requested=0""", (did,attempt,ticket)).fetchone()
        if not row:
            return False
        if row[0]:
            return True
        time.sleep(.03)
    return False


def claim(db, did, attempt, ticket):
    return db.execute("""UPDATE dispatch_batch_items SET phase='worker',ticket=NULL,changed=?
        WHERE did=? AND attempt=? AND ticket=? AND phase='starting'
        AND EXISTS(SELECT 1 FROM jobs WHERE id=? AND attempt_id=? AND cancel_requested=0 AND status='running')""",
        (routing.now_ms(),did,attempt,ticket,did,attempt)).rowcount == 1


_ACTIVE = """SELECT b.did,b.attempt,b.ticket,b.phase,b.changed,b.owner,b.batch,j.cancel_requested,
        json_extract(j.trace,'$.batch_profile') AS profile,json_extract(j.trace,'$.launch_pid') AS pid,json_extract(j.trace,'$.dsh_host') AS host,
        json_extract(j.trace,'$.prompt_received') AS accepted
        FROM dispatch_batch_items b JOIN jobs j ON j.id=b.did AND j.attempt_id=b.attempt
        WHERE b.phase IN ('queued','starting','worker') AND j.status='running'
        ORDER BY b.rowid"""


def _take(limit, shared_owners=None, *, grouped=False):
    """Acquire startup slots across batches. No probes, sleeps or process creation under the lock."""
    with routing.connection() as db:
        rows = db.execute(_ACTIVE).fetchall()
    now = routing.now_ms()
    current = profile()
    # A CLI-only submission can arrive after another chat warmed a resident.
    if shared_owners is not None and any(row["owner"] not in shared_owners for row in rows):
        limit = min(limit, 3)
    slots = limit
    todo, close = [], []
    waiting = False
    for row in rows:
        if row["phase"] == "worker":
            if not row["accepted"] or not row["host"]:
                slots -= 1
            continue
        waiting = True
        if row["cancel_requested"]:
            close.append((row,"Stopped before launch."))
        elif row["profile"] != current:
            close.append((row,"DSH profile changed. No prompt submitted."))
        elif row["phase"] == "starting":
            if now-row["changed"] > 45000 or (row["pid"] and not routing.worker_alive(row["pid"])):
                close.append((row,"DSH worker did not claim its launch. No prompt submitted."))
            else:
                slots -= 1
        else:
            todo.append(row)
    picked = []
    group_key = None
    if close or (slots > 0 and todo):
        with routing.connection(True) as db:
            for row,message in close:
                _end(db,row["did"],row["attempt"],row["ticket"],message)
            for row in todo[:max(0,slots)]:
                did,attempt,ticket = row["did"],row["attempt"],uuid.uuid4().hex
                if db.execute("""UPDATE dispatch_batch_items SET phase='starting',ticket=?,changed=?
                        WHERE did=? AND attempt=? AND phase='queued' AND EXISTS(
                        SELECT 1 FROM jobs WHERE id=? AND attempt_id=? AND status='running' AND cancel_requested=0)""",
                        (ticket,now,did,attempt,did,attempt)).rowcount:
                    db.execute("""UPDATE jobs SET trace=json_set(trace,'$.batch_launch','starting'),updated=?
                                  WHERE id=? AND attempt_id=?""",(now,did,attempt))
                    entry = (did, attempt, ticket)
                    if grouped:
                        key = (row["owner"], row["batch"])
                        if key != group_key or len(picked[-1]) >= 8 or limit <= 3:
                            picked.append([])
                            group_key = key
                        picked[-1].append(entry)
                    else:
                        picked.append(entry)
    return waiting,picked


def _resident_limit():
    """Budget parallel session activation independently of long-running turns."""
    if os.name == "nt":
        import ctypes
        # MEMORYSTATUSEX is two DWORDs followed by seven 64-bit counters.
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                        ("rest", ctypes.c_uint64 * 5)]

        status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            # Leave 2 GiB for the desktop. Budget 160 MiB per starting DSH session.
            return min(40, max(3, ((status.available >> 20) - 2048) // 160))
    return 8


def _capacity():
    import dsh_native
    import dsh_automation
    try:
        desktop = dsh_native.descriptor()
        if desktop:
            dsh_native.connect(desktop)[0].close()
            return _resident_limit(), None
    except (OSError, ValueError, sqlite3.Error):
        return 3, None
    with routing.connection() as db:
        owners = {row["owner"] for row in db.execute(_ACTIVE) if row["phase"] == "queued"}
    try:
        if owners and all(event_followup.host_state(owner)[0] for owner in owners):
            if dsh_native.available():
                with dsh_automation.ledger(True) as db:
                    if db.execute("SELECT 1 FROM metadata WHERE key='rollback'").fetchone():
                        return 3, None
                    db.execute("INSERT OR IGNORE INTO metadata VALUES('sdk','1')")
                if dsh_automation.resident():
                    return _resident_limit(), owners
    except (ValueError,RuntimeError,OSError,sqlite3.Error):
        pass  # Individual workers revalidate the profile and report the actual error.
    return 3, None


def run():
    import dispatch_log
    try:
        # Cover the race with an exiting coordinator's final empty read.
        with dispatch_log.locked(_lock(),timeout=2):
            with routing.connection() as db:
                if not installed(db):
                    return
            if not _take(0)[0]:
                return
            capacity, shared_owners = _capacity()
            workers = []
            last_reap = 0
            with routing.worker_database():
                while True:
                    workers = [p for p in workers if p.poll() is None]
                    waiting,items = _take(capacity, shared_owners, grouped=True)
                    if not waiting:
                        return
                    if items:
                        for group in items:
                            worker = _spawn(*group)
                            if worker:
                                workers.append(worker)
                    else:
                        if time.monotonic()-last_reap > 5:
                            routing.reap_interrupted()
                            last_reap = time.monotonic()
                        time.sleep(.08)
    except dispatch_log.LockBusy:
        return
