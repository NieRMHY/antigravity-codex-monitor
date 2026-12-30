"""Delete the native conversation identified by a monitor launch and its dispatch history."""
from monitor_language import localize
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import queue
import sys
import time
import uuid
import run_models
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import NamedTuple

import dispatch_log
import dispatch_workspace
import codex_context
import dsh_control
from executables import codex_command
from interaction_io import stdout_queue
import dsh_groups
import followup_hook
import legacy_dispatch
import routing


class Dispatch(NamedTuple):
    executor: str | None
    native: str
    owner: str
    status: str | None
    stamp: int | str | None


def delete_codex(sid):
    if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", sid):
        raise ValueError(localize("Codex 会话编号无效"))
    cli = routing.executable("codex")
    if not cli:
        raise ValueError(localize("请安装支持删除会话的 Codex CLI 后再试"))
    command = [*codex_command(cli), "app-server"]
    if os.name == "nt":
        command = [sys._base_executable, "-I", str(Path(__file__).with_name("windows_job.py")), *command]
    with subprocess.Popen(command, env=routing.codex_environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        lines = stdout_queue(proc.stdout)
        deadline = time.monotonic() + 25
        def send(method, params, request_id=None):
            msg = {"method": method, "params": params}
            if request_id is not None:
                msg["id"] = request_id
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def response(request_id):
            while time.monotonic() < deadline:
                try:
                    line = lines.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if line is None:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("id") == request_id:
                    return message
            raise ValueError(localize("Codex 删除服务未返回结果，请刷新后重试"))
        try:
            send("initialize", {"clientInfo": {"name": "antigravity-monitor", "version": "1"},
                                "capabilities": {"experimentalApi": True}}, 1)
            init = response(1)
            if Path(init.get("result", {}).get("codexHome", "")).resolve() != routing.database().parent.resolve():
                raise ValueError(localize("Codex 会话目录与监控面板不一致"))
            send("initialized", {})
            send("thread/delete", {"threadId": sid}, 2)
            reply = response(2)
            if "result" not in reply:
                error = reply.get("error", {})
                if error.get("code") == -32601:
                    raise ValueError(localize("此版本 Codex CLI 尚不支持永久删除，请更新后再试"))
                # A retry can arrive after native deletion but before the monitor commit.
                detail = str(error.get("message", ""))
                if not (sid in detail and ("not found" in detail.lower() or "no rollout found" in detail.lower())
                        and not any(p.name.endswith((".jsonl", ".jsonl.zst")) for name in ("sessions", "archived_sessions")
                                    for p in (routing.database().parent / name).rglob(f"*{sid}.jsonl*"))):
                    raise ValueError(localize("Codex 删除失败：") + (detail or localize("请刷新后重试")))
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            if os.name == "nt":
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    dsh_control.kill_windows_tree(proc)
            else:
                dsh_control.kill_posix_group(proc)


@contextmanager
def dsh_lease(directory):
    path = directory / "session.lock"
    busy = localize("DSH 正在使用这段对话，请先结束会话再删除")
    if os.name != "nt":
        try:
            with dispatch_log.locked(path, wait=False):
                yield
        except BlockingIOError as exc:
            raise ValueError(busy) from exc
        return
    # DSH hashes the lexical absolute path. A short name or junction in DSH_HOME
    # can name the same session as its fully resolved path with a different semaphore.
    names = {os.path.abspath(path).lower(), str(directory.resolve() / path.name).lower()}
    # DSH can open the non-extended spelling even when Python needs \\?\.
    for name in list(names):
        if name.startswith("\\\\?\\unc\\"):
            names.add("\\\\" + name[8:])
        elif name.startswith("\\\\?\\"):
            names.add(name[4:])
    with ExitStack() as held:
        for name in sorted(names):
            held.enter_context(windows_dsh_lease(name, busy))
        yield


@contextmanager
def windows_dsh_lease(name, busy):
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateSemaphoreW.argtypes = [ctypes.c_void_p, wintypes.LONG, wintypes.LONG, wintypes.LPCWSTR]
    api.CreateSemaphoreW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.ReleaseSemaphore.argtypes = [wintypes.HANDLE, wintypes.LONG, ctypes.c_void_p]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    digest = hashlib.sha256(name.encode()).hexdigest()
    handle = api.CreateSemaphoreW(None, 1, 1, "Local\\dsh-session-lock-" + digest)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if api.WaitForSingleObject(handle, 0) != 0:
            raise ValueError(busy)
        try:
            yield
        finally:
            api.ReleaseSemaphore(handle, 1, None)
    finally:
        api.CloseHandle(handle)


def safe_child(root, path):
    if path.resolve() != root.resolve() / path.relative_to(root):
        raise ValueError(localize("会话目录包含重定向路径，已停止删除"))
    return path


def dsh_directory(sid):
    """Enumerate without glob's suppressed access errors. A moved log can leave an empty directory."""
    if not re.fullmatch(r"session-[A-Za-z0-9_-]{1,128}", sid):
        raise ValueError(localize("DSH 会话编号无效"))
    root = run_models.dsh_sessions()
    if root.is_symlink() or root.resolve() != root:
        raise ValueError(localize("会话目录包含重定向路径，已停止删除"))
    try:
        projects = list(root.iterdir())
    except FileNotFoundError:
        return None
    folders = []
    for project in projects:
        if not project.is_dir():
            continue
        directory = safe_child(root, project / sid)
        try:
            files = list(directory.iterdir())
        except FileNotFoundError:
            continue
        if any(p.name != "session.lock" for p in files):
            folders.append(directory)
    if len(folders) > 1:
        raise ValueError(localize("找到多个同编号的 DSH 会话目录，请核对后重试"))
    return folders[0] if folders else None


def dsh_revision(sid):
    if not re.fullmatch(r"session-[A-Za-z0-9_-]{1,128}", sid):
        return None  # Invalid IDs are rejected by delete_dsh before any I/O.
    directory = dsh_directory(sid)
    if not directory:
        return None
    digest = hashlib.sha256(str(directory).encode())
    for path in sorted(directory.rglob("*")):
        safe_child(directory, path)
        if path.name == "session.lock":
            continue
        info = path.stat()
        digest.update(repr((str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)).encode())
        if path.is_file():
            with path.open("rb") as stream:
                for part in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(part)
    return digest.hexdigest()


def delete_dsh(sid, expected=None):
    home = Path(os.path.abspath(dsh_groups.home()))
    folder = safe_child(home, home / "antigravity-monitor/moving")
    folder.mkdir(parents=True, exist_ok=True)
    with dispatch_log.locked(folder / "ledger.lock", wait=False):
        directory = dsh_directory(sid)
        if (folder / (sid + ".json")).exists():
            raise ValueError(localize("DSH 会话正在迁移，请先完成恢复再删除。"))
        pending = safe_child(home, home / "antigravity-monitor/pending")
        pending.mkdir(parents=True, exist_ok=True)
        cache = safe_child(home, home / "storages/session_projcache/sessions" / (sid + ".json"))
        metadata = [safe_child(home, home / "antigravity-monitor" / sub / (sid + ".json"))
                    for sub in ("origins", "bindings", "live", "pending")]
        with ExitStack() as held:
            if directory:
                safe_child(directory, directory / "session.lock")
                held.enter_context(dsh_lease(directory))
            if dsh_revision(sid) != expected or directory != dsh_directory(sid):
                raise ValueError(localize("这段对话已有变化，请重新打开删除菜单确认"))
            # Stage the removal notification before touching the native log.
            notice = pending / (".removal-" + uuid.uuid4().hex)
            try:
                dsh_groups.atomic_write(notice, json.dumps({"session": sid}).encode())
                if directory:
                    shutil.rmtree(directory)
                if dsh_directory(sid):
                    raise ValueError(localize("无法确认原生会话已删除，请刷新后重试。"))
                import dsh_context
                dsh_context.forget_session(sid)
                for path in [cache, *metadata]:
                    path.unlink(missing_ok=True)
                os.replace(notice, pending / ("removed-" + sid + ".json"))
            finally:
                notice.unlink(missing_ok=True)


def codex_family(sid):
    from dashboard_server import state_database
    path = state_database()
    if path.parent.resolve() != routing.database().parent.resolve() or not path.is_file():
        return {sid}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='thread_spawn_edges'").fetchone():
            return {sid}
        rows = db.execute("""WITH RECURSIVE family(id) AS (
            VALUES (?) UNION SELECT e.child_thread_id FROM thread_spawn_edges e JOIN family ON e.parent_thread_id=family.id)
            SELECT id FROM family""", (sid,))
        return {row[0] for row in rows}


def launcher_key(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def finish_launcher_cleanup(db, path):
    keys = {row[0] for row in db.execute("SELECT record FROM deleted_launchers")}
    if keys:
        launches = dispatch_log.read(path)
        remaining = [r for r in launches if launcher_key(r) not in keys]
        if len(remaining) != len(launches):
            dispatch_log.write(path, remaining)
        db.execute("DELETE FROM deleted_launchers")


def recover_launcher_cleanup(path):
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1":
        return
    with routing.connection() as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='deleted_launchers'").fetchone():
            return
        if not db.execute("SELECT 1 FROM deleted_launchers LIMIT 1").fetchone():
            return
    with routing.connection(True) as db, dispatch_log.locked(path.with_suffix(".json.os-lock")):
        finish_launcher_cleanup(db, path)


def deletion(dispatch_id, session_id, conversation_id="", all_history=False, confirmation=""):
    """Reserve the confirmed native family before releasing the ledger for slow native I/O."""
    routing.identity(dispatch_id)
    routing.identity(session_id)
    scope = "" if all_history else routing.identity(conversation_id)
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1":
        raise ValueError(localize("当前面板处于只读验证模式"))
    path = dispatch_log.log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    recover_launcher_cleanup(path)
    # A process lock serializes confirmations without blocking unrelated dispatches.
    if not confirmation:
        with routing.connection(True) as db, dispatch_log.locked(path.with_suffix(".json.os-lock")):
            _, group, executor, native, _, revision, _, trees = deletion_plan(db, path, dispatch_id, session_id, scope)
        owners = sorted({r.owner for r in group.values() if r.owner})
        shared = len(owners) > 1 or bool(scope and any(r.owner != scope for r in group.values()))
        return {"confirmation": revision, "count": len(group), "executor": executor, "native": bool(native),
                "blocked_shared": bool(scope and shared), "owners": owners if not scope and shared else [],
                "independent_worktrees": len(trees)}
    with dispatch_log.locked(path.with_suffix(".deletion.lock")), ExitStack() as held:
        with routing.connection(True) as db, dispatch_log.locked(path.with_suffix(".json.os-lock")):
            launches, group, executor, native, family, revision, snapshot, trees = deletion_plan(db, path, dispatch_id, session_id, scope)
            if scope and any(r.owner != scope for r in group.values()):
                raise ValueError(localize("该会话还关联其他对话。请在全部历史中核对删除范围。"))
            if confirmation != revision:
                raise ValueError(localize("这段对话已有变化，请重新打开删除菜单确认"))
            copies = list(recovery_copies(db, group))
            for sid in family:
                db.execute("INSERT OR IGNORE INTO deleting_sessions VALUES (?,?,?)", (executor, sid, revision))
                owner = db.execute("SELECT revision FROM deleting_sessions WHERE executor=? AND native=?", (executor, sid)).fetchone()[0]
                if owner != revision:
                    raise ValueError(localize("这段原生会话的删除正在进行，请刷新后重试"))
        try:
            # Hash large files outside the DB lock. Fail before native deletion
            # if a recovery copy is locked, replaced or no longer matches.
            removals = prepare_removals(held, copies)
            if native:
                if executor == "codex":
                    delete_codex(native)
                elif snapshot is None:
                    delete_dsh(native)
                else:
                    delete_dsh(native, snapshot)
            with routing.connection(True) as db:
                finish_deletion(db, group, launches, removals=removals)
                db.execute("DELETE FROM deleting_sessions WHERE revision=?", (revision,))
        except Exception:
            with routing.connection(True) as db:
                db.execute("DELETE FROM deleting_sessions WHERE revision=?", (revision,))
            raise
        recover_launcher_cleanup(path)
    removed = dispatch_workspace.retire_independent(trees, family if executor=='dsh' else set()) if trees else 0
    return {"deleted": True, "dispatch_ids": list(group), "removed_worktrees": removed}


def deletion_plan(db, path, dispatch_id, session_id, scope):
    launches = dispatch_log.read(path)
    launch_by_id = {r["dispatch_id"]: r for r in launches if isinstance(r, dict) and r.get("dispatch_id")
                    and r.get("direction", "ag_to_codex") == "ag_to_codex"}
    records = {}
    for row in db.execute("""SELECT id,conversation,executor,status,updated,resume,native_session_id,
            json_extract(trace,'$.session_id') AS native, json_extract(trace,'$.resume_session_id') AS resumed,
            json_extract(trace,'$.handoff_from') AS handoff FROM jobs"""):
        launch = launch_by_id.get(row["id"], {}) if row["executor"] == "codex" else {}
        registered = row["native_session_id"]
        conflict = registered and row["native"] and registered != row["native"]
        if conflict and (row["id"] == dispatch_id or session_id in (registered, row["native"])):
            raise ValueError(localize("会话绑定不一致，已停止删除。"))
        # Never downgrade an invalid native identifier to a ledger-only delete.
        sid = registered or row["native"] or launch.get("session_id") or row["resumed"] or row["resume"]
        if row["executor"] == "dsh" and row["handoff"] and row["handoff"] == sid:
            sid = ""
        records[row["id"]] = Dispatch(row["executor"], sid or "", row["conversation"], row["status"], row["updated"])
    for did, r in launch_by_id.items():
        records.setdefault(did, Dispatch("codex", r.get("session_id") or "", "", r.get("status"), r.get("started_at")))
    # Releases predating the job database may only have a native ID in the host's launch receipt.
    selected = records.get(dispatch_id)
    if selected and scope and selected.owner and selected.owner != scope:
        raise ValueError(localize("这条派发记录不属于当前对话"))
    if not selected or (not selected.owner and scope) or (not selected.native and session_id != dispatch_id):
        history = legacy_dispatch.conversation_launches(scope) if scope else legacy_dispatch.history()
        proof = next((item for item in history if item.dispatch == dispatch_id and
                      (not selected or not selected.native or not item.session or selected.native == item.session)), None)
        if proof:
            selected = records[dispatch_id] = Dispatch("codex", (selected and selected.native) or proof.session,
                proof.conversation, selected.status if selected else "completed", selected.stamp if selected else proof.started)
    if not selected or (scope and selected.owner != scope) or session_id not in (dispatch_id, selected.native):
        raise ValueError(localize("找不到所选对话的派发记录，请刷新面板"))
    executor, native = selected.executor, selected.native
    family = {native} if native else set()
    if native and executor == "codex":
        family = codex_family(native)
    if native:
        family.update(r[0] for r in db.execute("""SELECT native FROM deleting_sessions WHERE executor=? AND revision=(
            SELECT revision FROM deleting_sessions WHERE executor=? AND native=?)""", (executor, executor, native)))
    if executor in ("codex","dsh") and db.execute("PRAGMA user_version").fetchone()[0] >= 16:
        for sid in family:
            codex_context.require_idle(db, sid, routing.now_ms())
    group = {did: entry for did, entry in records.items() if did == dispatch_id
             or (entry.executor == executor and entry.native in family)}
    if any(entry.executor is None and entry.native in family and entry.status == "pending" for entry in records.values()):
        raise ValueError(localize("这段对话还有待派任务，请等任务结束再删除"))
    if any(entry.status not in ("completed", "failed", "aborted") for entry in group.values()) or any(
            launch_by_id.get(did, {}).get("status") == "running" for did in group):
        raise ValueError(localize("这段对话仍有未结束的派单，请等任务结束再删除"))
    if executor not in routing.EXECUTORS:
        raise ValueError(localize("无法确定这段对话使用的执行器"))
    snapshot = dsh_revision(native) if executor == "dsh" and native else None
    trees = dispatch_workspace.retired_candidates(db,group)
    proof = [scope, dispatch_id, session_id, sorted(family), sorted(group.items()), snapshot, trees]
    revision = hashlib.sha256(json.dumps(proof, ensure_ascii=True).encode()).hexdigest()
    return launches, group, executor, native, family, revision, snapshot, trees


def recovery_copies(db, group):
    """Only the confirmed dispatches' private copies, never the original files."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='dsh_decisions'").fetchone():
        return
    for dispatch, entry in group.items():
        if entry.executor != 'dsh':
            continue
        rows = db.execute("""SELECT action FROM dsh_decisions WHERE dispatch=? AND owner=?
                          AND action<>'' AND consumed=1""", (dispatch, entry.owner))
        for row in rows:
            action = json.loads(row[0])
            if action.get('operation') == 'delete' and action.get('recovery'):
                yield action


def prepare_removals(held, copies):
    import report_writer
    return [report_writer.prepare_backup_removal(held, action) for action in copies]


def finish_deletion(db, group, launches, *, removals=None):
    with ExitStack() as held:
        if removals is None:
            removals = prepare_removals(held, recovery_copies(db, group))
        remove_dispatch_history(db, group, launches)
        for remove in removals:
            if remove is not None:
                remove()


def remove_dispatch_history(db, group, launches):
    followup_hook.remove_receipts(db, group)
    retired = [(launcher_key(r),) for r in launches if isinstance(r, dict) and r.get("dispatch_id") in group]
    if retired:
        db.execute("CREATE TABLE IF NOT EXISTS deleted_launchers(record TEXT PRIMARY KEY)")
        db.executemany("INSERT OR IGNORE INTO deleted_launchers VALUES(?)", retired)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='dsh_grants'").fetchone():
        db.executemany("""UPDATE dsh_grants SET status='revoked',revision=revision+1
                          WHERE owner=? AND scope='session' AND sid=? AND status!='revoked'""",
                       [(entry.owner,entry.native) for entry in group.values() if entry.executor=='dsh'])
    ids = [(did,) for did in group]
    db.execute("CREATE TABLE IF NOT EXISTS retained_route_owners(conversation TEXT PRIMARY KEY)")
    db.executemany("""INSERT OR IGNORE INTO retained_route_owners
        SELECT conversation FROM jobs JOIN routes USING(conversation) WHERE id=? AND started IS NOT NULL""", ids)
    for table, key in (("job_events", "job_id"), ("jobs", "id")):
        db.executemany(f"DELETE FROM {table} WHERE {key}=?", ids)
    if followup_hook.has_directory_index(db):
        db.executemany("""DELETE FROM followup_directories WHERE conversation=? AND
            NOT EXISTS (SELECT 1 FROM jobs WHERE conversation=followup_directories.conversation)""",
                       [(owner,) for owner in {entry.owner for entry in group.values()}])


def result(**args):
    try:
        return deletion(**args)
    except (ValueError, OSError, sqlite3.Error) as exc:
        return {"error": str(exc)}
