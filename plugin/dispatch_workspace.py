"""Resolve the physical working directory shared by a conversation's executors."""
from monitor_language import localize
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import uuid

import routing


def workspace_path(value):
    # Codex can persist Win32 namespace paths. cmd.exe interprets even \\?\C:\ as UNC.
    path = os.fspath(value)
    if os.name == "nt":
        # A single folder can appear under either its DOS short or long name in history.
        if "~" in path and os.path.isabs(path):
            path = os.path.realpath(path)
        if path[:8].upper() == "\\\\?\\UNC\\":
            path = "\\\\" + path[8:]
        elif re.match(r"^\\\\\?\\[A-Za-z]:\\", path):
            path = path[4:]
    return Path(path)


def physical_path(value):
    return workspace_path(workspace_path(value).resolve())


def canonical_key(path):
    return os.path.normcase(str(physical_path(path)))


def paths_overlap(first, second):
    # Path compares complete components, including drive/UNC roots and Windows case.
    if str(first) == str(second):
        return True
    a, b = physical_path(first), physical_path(second)
    return a.is_relative_to(b) or b.is_relative_to(a)


def scratch_root():
    return physical_path(os.environ.get("ANTIGRAVITY_SCRATCH_DIR") or Path.home() / ".gemini/antigravity/scratch")


def scratch_session(path, root):
    if not path:
        return False
    path = workspace_path(path)
    if path == root:
        return True
    # History checks every workspace. Resolve the external directory only for
    # conversation paths that might actually be managed there.
    if path.name.startswith("task-"):
        return path.parent in (root / "codex-tasks", root / "dsh-tasks")
    return path.name.startswith("chat-") and (
        path.parent == root / "conversations" or path.parent == external_root() / "conversations")


def load_codex_dispatches(path):
    try:
        from dispatch_log import read
        data = read(path)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict) and row.get("direction", "ag_to_codex") == "ag_to_codex"]


def legacy_codex_directory(session, *, include_missing=False):
    if session:
        states = routing.database().parent.glob("state_*.sqlite")
        for state in sorted(states, key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
                    row = db.execute("SELECT cwd FROM threads WHERE id=?", (session,)).fetchone()
                if row and row[0] and (include_missing or workspace_path(row[0]).is_dir()):
                    return row[0]
            except sqlite3.Error:
                continue


def previous_directory(job, root, requested=None):
    resume = job["resume"]
    with routing.connection() as db:
        version = db.execute("PRAGMA user_version").fetchone()[0] if db else 0
        native_col = "native_session_id" if version >= 9 else "NULL"
        checkout = "workspace_source,workspace_checkout" if version >= 18 else "NULL AS workspace_source,NULL AS workspace_checkout"
        rows = db.execute(f"""SELECT id, executor, cwd, trace, {native_col} AS native_id,{checkout} FROM jobs
                             WHERE conversation=? AND id!=? AND started IS NOT NULL
                             ORDER BY started DESC, rowid DESC""", (job["conversation"], job["id"])).fetchall() if db else []
    legacy = None
    native = legacy_codex_directory(resume, include_missing=True) if resume and job["executor"] == "codex" else None
    recorded = workspace_path(native).resolve() if native else None
    isolated = None
    aliases = set()
    for row in rows:
        trace = json.loads(row["trace"])
        path = trace.get("workdir")
        session = row["native_id"] or trace.get("session_id") or trace.get("resume_session_id")
        if row["executor"] == "codex" and (not path or resume):
            if legacy is None:
                legacy = {d.get("dispatch_id"): d for d in load_codex_dispatches(routing.database().with_name("codex-worker-dispatches.json"))}
            launch = legacy.get(row["id"], {})
            session = session or launch.get("session_id")
            if not path and (not resume or resume == session):
                path = native or legacy_codex_directory(session) or launch.get("target_root")
        if resume and (session != resume or row["executor"] != job["executor"]):
            continue
        if resume and row["cwd"]:
            aliases.add(workspace_path(row["cwd"]).resolve())
        if resume and trace.get("source_workdir"):
            aliases.add(workspace_path(trace["source_workdir"]).resolve())
        if resume and trace.get("parallel_source"):
            aliases.add(physical_path(trace["parallel_source"]))
        path = path or row["cwd"]
        if path:
            path = workspace_path(workspace_path(path).resolve())
            if resume:
                recorded = recorded or path
                if trace.get("workspace_kind") == "worktree":
                    isolated = isolated or path
                aliases.add(path)
            elif "mode" in job.keys() and job["mode"] == "write" and row["workspace_source"] and row["workspace_checkout"]:
                # Resolve a fresh write back to its source scope before applying
                # today's mode and location. A continuation above never moves.
                checkout = Path(row["workspace_checkout"])
                if path.is_relative_to(checkout):
                    original = Path(row["workspace_source"]) / path.relative_to(checkout)
                    if original.is_dir() and physical_path(original) == original:
                        return original
                if path.is_dir():
                    return path
            elif trace.get("parallel_source") and "mode" in job.keys() and job["mode"] == "write":
                return physical_path(trace["parallel_source"])
            elif path.is_dir() and path != root:
                return path
    if resume and job["executor"] == "codex":
        # Pre-router dispatches can have a native thread and launcher record only.
        launches = (legacy.values() if legacy is not None else
                    load_codex_dispatches(routing.database().with_name("codex-worker-dispatches.json")))
        for launch in launches:
            if launch.get("session_id") == resume and launch.get("target_root"):
                original = workspace_path(launch["target_root"]).resolve()
                aliases.add(original)
                recorded = recorded or original
    recorded = isolated or recorded
    if recorded is not None:
        if not recorded.is_dir():
            raise ValueError(localize("续跑会话的工作目录已不存在：{0}", recorded))
        if requested and requested != recorded and requested not in aliases:
            raise ValueError(localize("所选项目与此续跑会话不符，请使用原项目或记录的目录：{0}", recorded))
    return recorded


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def checkout_path(root, conversation, repo, *, db=None):
    slot = root / "worktrees" / digest(conversation + "\0" + os.path.normcase(str(repo)))
    if db and root == external_root() and _has_copies(db):
        choice = db.execute("SELECT name FROM workspace_copies WHERE slot=?", (str(slot),)).fetchone()
        if choice:
            if not re.fullmatch("[0-9a-f]{24}", choice[0]):
                raise ValueError(localize("会话的 Git 工作树不可用：{0}", slot))
            return slot.with_name(choice[0])
    return slot


def _has_copies(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_copies'").fetchone()


def _copy_slots(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workspace_copies(
        slot TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, pending TEXT NOT NULL)""")


def skip_interrupted_checkout(db, job, plan, leases):
    """A cancelled first preparation may leave a directory before registration.
    Abandon that location, never infer its ownership or remove its contents."""
    root = plan.target
    if (not root or job['mode']!='write' or job['resume'] or plan.managed or plan.root_identity
            or root.parent!=external_root()/'worktrees' or not os.path.lexists(root)
            or _known_checkout(db,root) or any(paths_overlap(root,r['path']) for r in leases)):
        return plan
    if not db.execute("""SELECT 1 FROM workspace_runs r JOIN jobs j ON r.dispatch=j.id
        WHERE r.root=? AND j.workspace_checkout=r.root AND j.workspace_source=? AND j.conversation=?
        AND r.ready=0 AND r.generation IS NULL AND j.mode='write'
        AND json_extract(r.details,'$.snapshot') IN ('working-copy','commit')
        AND (j.status IN ('aborted','failed') OR (j.id=? AND r.attempt IS NOT ?))""",
        (str(root),str(plan.repo),job['conversation'],job['id'],job['attempt_id'])).fetchone():
        return plan
    if _has_copies(db) and db.execute("SELECT 1 FROM workspace_copies WHERE name=? AND pending<>''",
                                      (root.name,)).fetchone():
        return plan
    target = root.with_name(uuid.uuid4().hex[:24])
    if os.path.lexists(target) or _known_checkout(db,target):
        raise ValueError(localize("会话的 Git 工作树不可用：{0}", target))
    # A late retry must not redirect a slot already recovered by a newer job.
    if not plan.parallel_source and checkout_path(external_root(),job['conversation'],plan.repo,db=db)==root:
        slot = checkout_path(external_root(),job['conversation'],plan.repo)
        _copy_slots(db)
        db.execute("""INSERT INTO workspace_copies VALUES(?,?,'') ON CONFLICT(slot)
                      DO UPDATE SET name=excluded.name""",(str(slot),target.name))
    return replace(plan,target=target,directory=target/plan.relative)


def _known_checkout(db, root):
    return bool(db and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_registry'").fetchone()
                and db.execute("SELECT 1 FROM workspace_registry WHERE root=?", (str(root),)).fetchone())


def check_external(db, directory):
    """Never infer a published external checkout from a Git link or a predictable path."""
    parent = external_root() / "worktrees"
    if not directory.is_relative_to(parent) or directory == parent:
        return
    root = parent / directory.relative_to(parent).parts[0]
    pending = db and _has_copies(db) and db.execute(
        "SELECT 1 FROM workspace_copies WHERE name=? AND pending<>''", (root.name,)).fetchone()
    if pending or (os.path.lexists(root) and not _known_checkout(db, root)):
        raise ValueError(localize("外置工作树尚未登记，已停止派单。请在工作区设置中重新复制：{0}", root))


def external_root():
    # Outside the editor, assistant data and plugin trees. Never accept a path from a model.
    return Path.home().resolve() / ".monitor-workspaces" / digest(canonical_key(routing.database()))


def external_enabled(db, owner):
    if not db or not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_locations'").fetchone():
        return False
    return bool(db.execute("SELECT 1 FROM workspace_locations WHERE owner=?", (owner,)).fetchone())


def parallel_writes_enabled(db, owner):
    if not db or not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_parallel_writes'").fetchone():
        return False
    return bool(db.execute("SELECT 1 FROM workspace_parallel_writes WHERE owner=?", (owner,)).fetchone())


def configure_parallel_writes(owner, mode, enabled):
    routing.identity(owner)
    with routing.connection(True) as db:
        if type(enabled) is not bool or mode != routing.conversation_workspace_mode(db, owner):
            raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
        db.execute("CREATE TABLE IF NOT EXISTS workspace_parallel_writes(owner TEXT PRIMARY KEY)")
        if enabled:
            db.execute("INSERT OR IGNORE INTO workspace_parallel_writes VALUES (?)", (owner,))
        else:
            db.execute("DELETE FROM workspace_parallel_writes WHERE owner=?", (owner,))


def workspace_location(db, owner):
    info = dict(enabled=external_enabled(db, owner), parallel_writes=parallel_writes_enabled(db, owner),
                root=str(external_root()), candidates=[])
    if not db or not owner or db.execute("PRAGMA user_version").fetchone()[0] < 18:
        return info
    seen = set()
    parent = scratch_root() / "worktrees"
    for row in db.execute("""SELECT id, workspace_source, workspace_checkout FROM jobs
            WHERE conversation=? AND workspace_checkout<>workspace_source AND mode='write'
              AND status<>'running' AND json_extract(trace,'$.workdir') IS NOT NULL
            ORDER BY started DESC,rowid DESC LIMIT 100""", (owner,)):
        old = Path(row["workspace_checkout"])
        if old.parent != parent or old in seen:
            continue
        seen.add(old)
        new = checkout_path(external_root(), owner, Path(row["workspace_source"]), db=db)
        retry = os.path.lexists(new)
        if old.is_dir() and not _known_checkout(db, new):
            info["candidates"].append(dict(dispatch_id=row["id"], directory=str(old), target=str(new), retry=retry))
            if len(info["candidates"]) == 10:
                break
    return info


def _migration_state(path):
    # Reproduce only verifiable regular files. Leave the original and native bindings in place.
    if (sparse_checkout_patterns(path) is not None or module_entries(path)
            or git(path, "ls-files", "--unmerged").stdout):
        raise ValueError(localize("暂不支持迁移稀疏检出、子模块或未解决冲突的工作树。"))
    head = git(path, "rev-parse", "--verify", "HEAD").stdout.strip()
    files = git(path, "ls-files", "--others", "--exclude-standard", "-z").stdout.split(b"\0")
    files.extend(git(path, "diff", "HEAD", "--name-only", "--no-renames", "--diff-filter=ACMRT",
                     "--no-ext-diff", "--no-textconv", "-z").stdout.split(b"\0"))
    changes = snapshot_patch(path, head.decode("ascii"), Path("."))
    fingerprints = {}
    for raw in files:
        if not raw:
            continue
        source = path / os.fsdecode(raw)
        if not source.is_relative_to(path) or physical_path(source) != source or not stat.S_ISREG(source.lstat().st_mode):
            raise ValueError(localize("工作副本中的路径已重定向：{0}", source))
        value = hashlib.sha256()
        with source.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                value.update(block)
        fingerprints[raw] = value.digest()
    return _identity(path), head, changes, fingerprints


def _migration_job(db, owner, dispatch):
    row = db.execute("""SELECT * FROM jobs WHERE id=? AND conversation=? AND status<>'running'
            AND workspace_source<>workspace_checkout AND mode='write'""", (dispatch, owner)).fetchone()
    if not row:
        raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
    source, old = Path(row["workspace_source"]), Path(row["workspace_checkout"])
    target = checkout_path(external_root(), owner, source, db=db)
    fixed = checkout_path(scratch_root(), owner, source)
    registered = db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_registry'").fetchone()
    if registered:
        registered = _registered(db, old, owner, source)
    if (not registered and old not in (fixed, fixed.with_name(digest(fixed.name + "\0" + dispatch)))):
        raise ValueError(localize("会话的 Git 工作树不可用：{0}", old))
    if (old.parent != scratch_root() / "worktrees" or physical_path(old) != old
            or physical_path(target) != target or _known_checkout(db, target) or not _linked(source, old)
            or (os.path.lexists(target) and not _linked(source, target))
            or any(paths_overlap(item["path"], p) for item in routing.active_leases(db, "workspace", "")
                   for p in (old, target))):
        raise ValueError(localize("工作树仍在使用、已变化或目标已存在。请刷新面板后重试。"))
    return row, source, old, target


def configure_external(owner, mode, external, migrate):
    import dsh_receipts
    routing.identity(owner)
    if type(external) is not bool or migrate and not external:
        raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
    with routing.connection() as db:
        enabled = external_enabled(db, owner)
        if mode != routing.conversation_workspace_mode(db, owner):
            raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
        if migrate:
            row, source, old, prior = _migration_job(db, owner, routing.identity(migrate))
            identities = (_identity(source), _identity(old), _binding(old))
            # Preserve interrupted copies (even pre-journal copies) in place. No
            # attempt to discard, move, or adopt files the user may have edited.
            retry = os.path.lexists(prior)
            token = uuid.uuid4().hex
            target = prior.with_name(token[:24]) if retry else prior
            slot = checkout_path(external_root(), owner, source)
    message = localize("后续新任务使用外置工作区。续跑、定时计划和已有工作树保留原目录。") if external else localize(
        "后续新任务恢复默认工作区。已有文件保留原位。")
    if migrate:
        if retry:
            message += "\n" + localize("保留上次未登记的副本，重新复制到新目录：{0}", prior)
        message += "\n" + localize("复制当前文件和未忽略的改动。原工作树、暂存区及会话绑定保留。")
        message += f"\n{migrate}: {old} → {target}"
    dsh_receipts.confirm(f"{owner}\n{message}\n{external_root()}", workspace=True)
    with ExitStack() as stack:
        if migrate:
            if (_identity(source), _identity(old), _binding(old)) != identities or not _linked(source, old):
                raise ValueError(localize("任务目录的物理路径已更改：{0}", old))
            before = _migration_state(old)
            target.parent.mkdir(parents=True, exist_ok=True)
            if physical_path(target.parent) != target.parent:
                raise ValueError(localize("任务目录的物理路径已更改：{0}", target.parent))
            stage = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=target.parent))) / "checkout"
            create_checkout(old, stage)
            def cleanup():
                if stage.is_dir():
                    git(old, "worktree", "remove", "--force", stage)
            stack.callback(cleanup)
            if before != _migration_state(old) or before[1:] != _migration_state(stage)[1:]:
                raise ValueError(localize("工作树仍在使用、已变化或目标已存在。请刷新面板后重试。"))
            # The entire old checkout is already present. A first use must never
            # reapply newer uncommitted edits from the original repository to this copy.
            coverage = stack.enter_context(closing(sqlite3.connect(target.parent / "worktrees.sqlite", timeout=30)))
            coverage.execute("BEGIN IMMEDIATE")
            _coverage_tables(coverage)
            coverage.execute("DELETE FROM coverage WHERE target=?", (str(target),))
            coverage.execute("INSERT INTO coverage VALUES (?,'.',?)", (str(target), before[1].decode("ascii")))
            coverage.execute("INSERT OR IGNORE INTO submodule_scopes VALUES (?,'.')", (str(target),))
            layout = {"index": module_entries(stage), "manifest": module_manifest(stage)}
            coverage.execute("INSERT OR REPLACE INTO submodule_layouts VALUES (?,?)", (str(target), json.dumps(layout)))
            # Commit the reservation before publishing a directory. A process
            # exit can roll back SQLite, but cannot roll back git worktree move.
            with routing.connection(True) as db:
                current = _migration_job(db, owner, migrate)
                if (current[1:] != (source, old, prior) or current[0]["attempt_id"] != row["attempt_id"]
                        or enabled != external_enabled(db, owner) or mode != routing.conversation_workspace_mode(db, owner)
                        or os.path.lexists(target) or _known_checkout(db, target)
                        or any(paths_overlap(item["path"], target) for item in routing.active_leases(db,"workspace",""))):
                    raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
                _copy_slots(db)
                db.execute("""INSERT INTO workspace_copies VALUES(?,?,?) ON CONFLICT(slot)
                    DO UPDATE SET name=excluded.name,pending=excluded.pending""", (str(slot),target.name,token))
        with routing.connection(True) as db:
            if (enabled != external_enabled(db, owner)
                    or mode != routing.conversation_workspace_mode(db, owner)):
                raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
            if migrate:
                current = _migration_job(db, owner, migrate)
                if (current[1:] != (source, old, target) or current[0]["attempt_id"] != row["attempt_id"]
                        or os.path.lexists(target) or not db.execute("""UPDATE workspace_copies SET pending=''
                            WHERE slot=? AND name=? AND pending=?""", (str(slot),target.name,token)).rowcount
                        or (_identity(source), _identity(old), _binding(old)) != identities):
                    raise ValueError(localize("请刷新面板，重新确认这笔任务的工作目录。"))
                _tables(db)
                git(old, "worktree", "move", stage, target)
                _register(db, row, target, "worktree", source)
                coverage.commit()
            db.execute("CREATE TABLE IF NOT EXISTS workspace_locations(owner TEXT PRIMARY KEY)")
            if external:
                db.execute("INSERT OR IGNORE INTO workspace_locations VALUES (?)", (owner,))
            else:
                db.execute("DELETE FROM workspace_locations WHERE owner=?", (owner,))


def checkout_parent(path):
    return any(path != parent and path.is_relative_to(parent)
               for parent in (scratch_root() / "worktrees", external_root() / "worktrees"))


def select_mode(db, job, *, confirmed=None):
    default = routing.conversation_workspace_mode(db, job["conversation"])
    requested = job.get("requested_workspace_mode")
    if job["mode"] != "write" or job.get("resume") or job.get("parent_dispatch_id"):
        return default
    if default == "worktree" and requested in ("auto", "in-place"):
        # Explicit isolation is a floor. Only a panel-confirmed exception can weaken it.
        return confirmed or "worktree"
    if (default == "auto" and requested == "in-place" and db and job.get("cwd")
            and db.execute("PRAGMA user_version").fetchone()[0] >= 18):
        # Auto has always isolated a writer from another chat. The explicit
        # sharing exception is limited to independent sessions of the same chat.
        peers = db.execute("""SELECT resource_path, workspace_source FROM resource_leases l
            JOIN jobs j ON j.id=l.dispatch_id AND j.attempt_id IS l.attempt_id
            WHERE l.conversation<>? AND l.kind='workspace' AND j.status='running'""",
            (job["conversation"],)).fetchall()
        if peers:
            repo = _repo_for_job(job, Path(job["cwd"]), True)
            if repo and any(paths_overlap(repo, p) for pair in peers for p in pair if p):
                return "worktree"
    return requested or default


def existing_speed_directory(conversation, project, pending=None):
    """Locate the next worker's existing directory without creating a checkout during polling."""
    root = scratch_root()
    scratch = root / "conversations" / ("chat-" + digest(conversation))
    project = project or scratch
    if pending:
        job = dict(id=pending["dispatch_id"], conversation=conversation, executor="codex",
                   resume=pending.get("resume", ""), cwd=pending.get("cwd") or "", mode=pending["mode"])
        with routing.connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0] if db else 0
            busy = [row[0] for row in db.execute("""SELECT resource_path FROM resource_leases
                WHERE kind='workspace' AND (access_mode='exclusive' OR ?='write')""", (job["mode"],))] if version >= 7 else []
            job["requested_workspace_mode"] = pending.get("requested_workspace_mode")
            job["workspace_mode"] = select_mode(db, job)
            sources = active_sources(db) if version >= 18 and job["workspace_mode"] == "auto" else ()
            plan = plan_working_directory(job, busy_worktrees=busy, busy_sources=sources, parallel_write=True, db=db)
            check_external(db, plan.directory)
        return plan.directory if not plan.target or plan.directory.is_dir() else plan.repo / plan.relative
    if project == root:
        project = previous_directory({"id": "", "resume": "", "conversation": conversation, "executor": "codex"}, root) or scratch
    if checkout_parent(project):
        with routing.connection() as db:
            check_external(db, project)
        return project
    if scratch_session(project, root):
        return project
    for repo in (project, *project.parents):
        if (repo / ".git").exists():
            with routing.connection() as db:
                base = external_root() if external_enabled(db, conversation) else root
                directory = checkout_path(base, conversation, repo, db=db) / project.relative_to(repo)
                if not directory.is_dir():
                    return project
                check_external(db, directory)
                mode = routing.conversation_workspace_mode(db, conversation)
                if mode == "in-place" or (mode == "auto" and not any(
                        paths_overlap(repo, source) for source in active_sources(db))):
                    return project
            return directory
    return project


def active_sources(db):
    if not db or db.execute("PRAGMA user_version").fetchone()[0] < 18:
        return ()
    return [row[0] for row in db.execute("""SELECT workspace_source FROM jobs
        WHERE status='running' AND mode='write' AND workspace_source IS NOT NULL""")]


def require_plain_workspace(cwd):
    """A failed Git probe must not turn a repository write into an in-place write."""
    for directory in (cwd, *cwd.parents):
        try:
            (directory / ".git").lstat()  # Also covers worktree gitfiles and broken links.
        except FileNotFoundError:
            if not ((directory / "HEAD").is_file() and (directory / "objects").is_dir()
                    and (directory / "refs").is_dir()):
                continue
        raise ValueError(localize("已停止写任务：检测到 Git 仓库 {0}，但 Git 未能确认工作树。请确认 Antigravity 的 PATH 中有 git 且能读取该仓库，然后重试原派单。", directory))
    if os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE"):
        raise ValueError(localize("已停止写任务：Git 无法确认环境变量指定的工作树。请检查 Git 配置后重试原派单。"))


def git_root(cwd, *, writing=False):
    try:
        probe = git(cwd, "rev-parse", "--show-toplevel", check=False)
    except FileNotFoundError:
        pass
    else:
        if probe.returncode == 0 and probe.stdout.strip():
            return Path(os.fsdecode(probe.stdout.rstrip(b"\r\n"))).resolve()
    if writing:
        require_plain_workspace(cwd)
    return None


def git(repo, *args, check=True, input_data=None, env=None):
    # Detach stdin so MCP stdio servers on Windows never share their JSON-RPC pipe with git.
    io = {"input": input_data} if input_data is not None else {"stdin": subprocess.DEVNULL}
    result = subprocess.run(
        ["git", "-C", str(repo), *map(str, args)],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=env,
        **io,
    )
    if check and result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace").strip() or localize("Git 退出码 {0}", result.returncode))
    return result


def git_bool(repo, key):
    result = git(repo, "config", "--bool", "--get", key, check=False)
    if result.returncode:
        return None
    value = result.stdout.strip().lower()
    return True if value == b"true" else (False if value == b"false" else None)


def git_path(repo, name):
    raw = git(repo, "rev-parse", "--git-path", name).stdout.rstrip(b"\r\n")
    path = Path(os.fsdecode(raw))
    return path if path.is_absolute() else repo / path


def sparse_checkout_patterns(repo):
    if git_bool(repo, "core.sparseCheckout") is not True:
        return None
    patterns = git_path(repo, "info/sparse-checkout")
    return patterns if patterns.is_file() else None


def inherit_sparse_checkout(source, dest, *, linked_worktree=False):
    """Copy active sparse-checkout rules and settings from source to dest."""
    patterns = sparse_checkout_patterns(source)
    if patterns is None:
        return False
    dest_patterns = git_path(dest, "info/sparse-checkout")
    dest_patterns.parent.mkdir(parents=True, exist_ok=True)
    if dest_patterns.resolve() != patterns.resolve():
        shutil.copy2(patterns, dest_patterns)
    settings = (
        ("core.sparseCheckout", True),
        ("core.sparseCheckoutCone", git_bool(source, "core.sparseCheckoutCone")),
        ("index.sparse", git_bool(source, "index.sparse")),
    )
    config_scope = "--local" if not linked_worktree else (
        "--worktree" if git_bool(source, "extensions.worktreeConfig") is True else None
    )
    if config_scope:
        for key, value in settings:
            if value is not None:
                git(dest, "config", config_scope, key, "true" if value else "false")
    return True


def _verify_included_ntfs_paths(repo):
    if os.name != "nt":
        return
    sparse_args = ["--sparse"] if git_bool(repo, "index.sparse") is True else []
    listing = git(repo, "--literal-pathspecs", "ls-files", *sparse_args, "-t", "--stage", "-z").stdout
    included = [line[2:] + b"\0" for line in listing.split(b"\0") if line.startswith(b"H ")]
    if not included:
        return
    with tempfile.TemporaryDirectory() as staging:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(staging) / "index")}
        result = git(repo, "-c", "core.protectNTFS=true", "update-index", "-z", "--index-info",
                     check=False, input_data=b"".join(included), env=env)
        if result.returncode:
            raise ValueError(result.stderr.decode("utf-8", "replace").strip() or localize("Git 退出码 {0}", result.returncode))
        recorded = git(repo, "ls-files", "--stage", "-z", env=env).stdout
        if sum(1 for item in recorded.split(b"\0") if item) != len(included):
            raise ValueError(result.stderr.decode("utf-8", "replace").strip() or localize("工作区包含无效路径"))


def populate_sparse_index(repo, revision, *, checkout=False):
    # Apply sparse exclusions before enforcing Windows NTFS path checks so excluded
    # paths marked SKIP_WORKTREE do not fail valid sparse checkouts (e.g. no-cone mode).
    ntfs_args = ("-c", "core.protectNTFS=false") if os.name == "nt" else ()
    git(repo, *ntfs_args, "read-tree", "-m", revision)
    git(repo, *ntfs_args, "sparse-checkout", "reapply")
    _verify_included_ntfs_paths(repo)
    if checkout:
        git(repo, "checkout-index", "-a")


def copy_project_files(repo, destination, scope, *, untracked_only=False):
    # Git supplies literal paths, including non-ASCII names. Never traverse a
    # linked directory or copy another repository's metadata.
    sparse_args = ["--sparse"] if not untracked_only and git_bool(repo, "index.sparse") is True else []
    entries = git(repo, "--literal-pathspecs", "ls-files", *sparse_args, "-z",
                  *([] if untracked_only else ["--cached"]), "--others",
                  "--exclude-standard", "--", scope).stdout
    for entry in set(entries.split(b"\0")) - {b""}:
        if entry.endswith(b"/"):
            continue
        relative = Path(entry.decode("utf-8", "surrogateescape"))
        source = repo / relative
        if relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts:
            raise ValueError(localize("Git 返回了无效的项目路径：{0}", relative))
        if source.parent.resolve() != source.parent or not os.path.lexists(source):
            continue
        mode = source.lstat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
            continue
        dest = destination / relative.relative_to(scope)
        if dest.parent.resolve() != dest.parent or dest.is_symlink():
            raise ValueError(localize("工作副本中的路径已重定向：{0}", relative))
        dest.parent.mkdir(parents=True, exist_ok=True)
        if stat.S_ISLNK(mode):
            if os.path.isabs(os.readlink(source)):
                continue
            try:
                endpoint = source.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            copied_scope = repo / scope
            if endpoint.is_relative_to(copied_scope):
                within_scope = endpoint.relative_to(copied_scope)
                if ".git" not in (part.lower() for part in within_scope.parts):
                    # Rebase the validated endpoint into the new tree before publishing it.
                    dest.symlink_to(os.path.relpath(destination / within_scope, dest.parent),
                                    target_is_directory=endpoint.is_dir())
        else:
            shutil.copy2(source, dest)


def checkout_base(repo):
    # A worker can have committed its own changes since the checkout was created.
    history = git(repo, "reflog", "show", "--format=%H", "HEAD", check=False).stdout.splitlines()
    if history:
        return history[-1].decode("ascii")
    head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False).stdout.strip()
    return head.decode("ascii")


def _parse_module_records(repo, records, *, from_tree, prefix=b""):
    entries, sparse_trees = {}, []
    for record in records.split(b"\0"):
        if not record:
            continue
        if not (record.startswith(b"160000 ") or record.endswith(b"\t.gitmodules")
                or (not from_tree and record.startswith(b"040000 "))):
            continue
        header, path = record.split(b"\t", 1)
        mode, second, third = header.split()
        if not from_tree and mode == b"040000":
            sparse_trees.append((prefix + path, second))
            continue
        if mode != b"160000" and (prefix or path != b".gitmodules"):
            continue
        if not from_tree and third != b"0":
            raise ValueError(localize("请先解决子模块的合并冲突：{0}", repo / os.fsdecode(path)))
        oid = third if from_tree else second
        entries[os.fsdecode(prefix + path)] = (mode + b" " + oid).decode("ascii")
    return entries, sparse_trees


def module_entries(repo, revision=None):
    """Read only gitlinks and their manifest, from an index or its original commit."""
    if revision == "":
        return {}
    sparse_args = ["--sparse"] if revision is None and git_bool(repo, "index.sparse") is True else []
    listing = (git(repo, "ls-tree", "-r", "-z", revision) if revision is not None
               else git(repo, "ls-files", *sparse_args, "--stage", "-z"))
    entries, sparse_trees = _parse_module_records(repo, listing.stdout, from_tree=revision is not None)
    for prefix, tree_oid in sparse_trees:
        subtree = git(repo, "ls-tree", "-r", "-z", tree_oid.decode("ascii"))
        nested, _ = _parse_module_records(repo, subtree.stdout, from_tree=True, prefix=prefix)
        entries.update(nested)
    return entries


def module_manifest(repo):
    path = repo / ".gitmodules"
    if path.is_symlink():
        raise ValueError(localize("子模块清单不是普通文件：{0}", path))
    if not path.exists():
        return None
    return git(repo, "hash-object", "--", ".gitmodules").stdout.decode("ascii").strip()


def prepare_submodules(repo, target, base, scope, covered, previous=None, *, migrate=False, module_clone=False,
                       newly_visible=()):
    # Git's registration is repository-wide, even when only a subdirectory is selected.
    desired = module_entries(repo)
    current = module_entries(target)
    original = previous["index"] if previous is not None else module_entries(target, base)
    before = (previous["manifest"] if previous is not None else
              (original[".gitmodules"].split()[1] if ".gitmodules" in original else None))
    manifest = module_manifest(repo)
    local = module_manifest(target)
    update_manifest = manifest != before and local != manifest
    if update_manifest and local != before:
        raise ValueError(localize("原项目与工作副本都修改了子模块清单，已保留工作副本：{0}", target / '.gitmodules'))

    removals, additions, new_links = [], [], set()
    for name in sorted(original.keys() | desired.keys()):
        old, new = original.get(name), desired.get(name)
        if new == old or new == current.get(name):
            continue
        if current.get(name) != old:
            raise ValueError(localize("原项目与工作副本都修改了子模块登记，已保留工作副本：{0}", target / name))
        path = os.fsencode(name)
        if old:
            removals.append(b"0 " + b"0" * len(old.split()[1]) + b"\t" + path + b"\0")
        if new:
            if new.startswith("160000 ") and name not in current:
                new_links.add(Path(name))
            if name == ".gitmodules":
                oid = new.split()[1]
                if git(target, "cat-file", "-e", oid, check=False).returncode:
                    blob = git(repo, "cat-file", "blob", oid).stdout
                    git(target, "hash-object", "-w", "--stdin", input_data=blob)
            additions.append(new.encode("ascii") + b"\t" + path + b"\0")
    if new_links:
        # update-index can replace a whole directory with one gitlink. Keep staged worker files.
        staged = git(target, "diff", "--cached", "--name-only", "--no-renames", "--diff-filter=ACMTU",
                     "-z", *([base] if base else []), "--").stdout
        for raw in staged.split(b"\0"):
            if raw:
                path = Path(os.fsdecode(raw))
                if path in new_links or any(parent in new_links for parent in path.parents):
                    raise ValueError(localize("子模块与工作副本里已暂存的文件冲突，已保留文件：{0}", target / path))
    # Only seed registrations we own. A module removed or staged differently by a worker stays that way.
    to_seed = {name: entry for name, entry in desired.items()
               if current.get(name) == entry or original.get(name) != entry}
    seed_submodules(repo, target, scope, covered, to_seed, migrate=migrate, newly_visible=newly_visible)
    if removals or additions:
        git(target, "update-index", "-z", "--index-info", input_data=b"".join(removals + additions))
    if update_manifest:
        dest = target / ".gitmodules"
        if manifest is None:
            dest.unlink(missing_ok=True)
        else:
            with tempfile.TemporaryDirectory(dir=target) as staging:
                staged = Path(staging) / "manifest"
                shutil.copy2(repo / ".gitmodules", staged)
                staged.replace(dest)
    # Nested copies have private Git configs. Without an active pathspec Git reports
    # their populated children as uninitialized. Never change the parent's shared config.
    if module_clone and (target / ".git").is_dir() and any(v.startswith("160000 ") for v in to_seed.values()):
        if git(target, "config", "--local", "--get-all", "submodule.active", check=False).returncode == 1:
            git(target, "config", "--local", "submodule.active", ".")
    return {"index": desired, "manifest": manifest}


def seed_submodules(repo, target, scope, covered, entries, *, migrate, newly_visible):
    for name, registration in entries.items():
        relative = Path(name)
        if not registration.startswith("160000 "):
            continue
        visited = relative not in newly_visible and any(relative.is_relative_to(old) for old in covered)
        if (visited and not migrate) or (not visited and not relative.is_relative_to(scope)):
            continue
        source = repo / relative
        dest = target / relative
        if (relative.is_absolute() or ".." in relative.parts or
                source.resolve() != source or dest.resolve() != dest):
            raise ValueError(localize("无效的子模块目录：{0}", relative))
        if visited and not ((dest / ".git").exists() and (source / ".git").exists()):
            continue  # Its content was seeded before the upgrade; retain later deletions.
        if not source.exists():  # A locally removed module has no working files to copy.
            continue
        if not (source / ".git").exists() or git_root(source) != source:
            raise ValueError(localize("子模块尚未就绪：{0}。请先在原项目初始化该子模块，再重试原派单。", source))
        if dest.is_dir() and any(dest.iterdir()):
            if git_root(dest) == dest:
                # Upgrade nested registrations in copies created by an older Monitor.
                prepare_submodules(source, dest, checkout_base(dest), Path("."),
                                   {Path(".")} if visited else set(), migrate=visited, module_clone=True)
                continue
            raise ValueError(localize("工作副本的子模块目录已有文件，已保留：{0}", dest))
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".module-") as staging:
            clone = Path(staging) / "checkout"
            try:
                # Use only the local repository, with independent objects, index and working files.
                git(repo, "clone", "--local", "--no-hardlinks", "--dissociate", "--no-checkout", "--origin", "origin",
                    "--no-recurse-submodules", "--", source, clone)
                revision = git(source, "rev-parse", "--verify", "HEAD^{commit}").stdout.decode("ascii").strip()
                git(clone, "update-ref", "--no-deref", "HEAD", revision)
                git(clone, "remote", "remove", "origin")
                if inherit_sparse_checkout(source, clone):
                    populate_sparse_index(clone, revision)
                else:
                    git(clone, "read-tree", revision)
                copy_project_files(source, clone, Path("."))
                prepare_submodules(source, clone, revision, Path("."), set(), module_clone=True)
                if dest.is_dir():
                    dest.rmdir()  # Git creates an empty placeholder for a gitlink.
                clone.rename(dest)
            except (ValueError, OSError) as exc:
                raise ValueError(localize("未能建立子模块的本地工作副本 {0}：{1}", source, exc)) from exc


def snapshot_patch(repo, revision, scope, *, cached=False):
    # git apply strips a single component. Never inherit a user's diff path prefixes or submodule display format.
    return git(repo, "--literal-pathspecs", "diff", *(["--cached"] if cached else []), "--no-color", "--unified=3",
               "--src-prefix=a/", "--dst-prefix=b/", "--submodule=short", "--ignore-submodules=dirty",
               "--binary", "--no-ext-diff", "--no-textconv", "--no-renames", revision, "--", scope).stdout


def create_checkout(repo, target, scope=Path("."), *, committed_only=False, revision=None):
    head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False)
    if revision or head.returncode == 0:
        revision = revision or head.stdout.decode("ascii").strip()
        # Apply the working-tree version (index + unstaged edits) to this exact revision.
        # Stage and publish under the checkout lock so a failed snapshot can be retried.
        sparse = sparse_checkout_patterns(repo) is not None
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".dispatch-") as staging:
            stage = Path(staging) / "checkout"
            git(repo, "worktree", "add", *(["--no-checkout"] if sparse else []), "--detach", stage, revision)
            try:
                if sparse:
                    inherit_sparse_checkout(repo, stage, linked_worktree=True)
                    populate_sparse_index(stage, revision, checkout=True)
                selected = stage / scope
                if committed_only:
                    # A running in-place worker owns the index, tracked edits and
                    # untracked files. Use this single immutable commit or stop.
                    if not selected.is_dir() or any(value.startswith("160000 ") and Path(name).is_relative_to(scope)
                                                    for name, value in module_entries(repo, revision).items()):
                        raise ValueError(localize("原仓库正在写入，无法仅用已提交的内容准备该目录。请等原地任务结束后重试。"))
                else:
                    changes = snapshot_patch(repo, revision, scope)
                    if changes:
                        applied = subprocess.run(["git", "-C", str(stage), "apply", "--whitespace=nowarn", "-"],
                                                 input=changes, capture_output=True)
                        if applied.returncode:
                            raise ValueError(applied.stderr.decode("utf-8", "replace").strip())
                if selected.resolve() != selected:
                    raise ValueError(localize("无效的工作副本目录：{0}", scope))
                selected.mkdir(parents=True, exist_ok=True)
                if not committed_only:
                    copy_project_files(repo, selected, scope, untracked_only=True)
                git(repo, "worktree", "move", "--force", stage, target)
            finally:
                if stage.exists():
                    git(repo, "worktree", "remove", "--force", stage)
        return
    if committed_only:
        raise ValueError(localize("原仓库正在写入，无法仅用已提交的内容准备该目录。请等原地任务结束后重试。"))
    ref = git(repo, "symbolic-ref", "--quiet", "HEAD").stdout.decode("utf-8").strip()
    if git(repo, "show-ref", "--verify", "--quiet", ref, check=False).returncode != 1:
        raise ValueError(localize("Git HEAD 无法解析，请检查仓库引用。"))
    # Publish only a fully seeded tree. A failed copy leaves the real project,
    # its branch, its index and any previously used worktrees untouched.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".dispatch-") as staging:
        stage = Path(staging) / "checkout"
        branch = "codex/dispatch-" + Path(staging).name.removeprefix(".dispatch-")
        git(repo, "worktree", "add", "--orphan", "-b", branch, stage)
        try:
            inherit_sparse_checkout(repo, stage, linked_worktree=True)
            copy_project_files(repo, stage, Path("."))
            git(repo, "worktree", "move", stage, target)
        finally:
            if stage.exists():
                git(repo, "worktree", "remove", "--force", stage)


def prior_scopes(target, conversation):
    # Older versions did not store coverage. Recover the directories already handed to workers.
    with routing.connection() as db:
        if db is None:
            return set()
        rows = db.execute("SELECT json_extract(trace,'$.workdir') FROM jobs WHERE conversation=?", (conversation,))
        paths = (workspace_path(row[0]) for row in rows if row[0])
        return {path.relative_to(target) for path in paths if path.is_relative_to(target)}


def expand_sparse_scope(repo, target, scope):
    """Widen an existing worktree without resetting its index or narrowing worker selections."""
    current = sparse_checkout_patterns(target)
    if not current:
        return set()
    source = sparse_checkout_patterns(repo)
    source_rules = source.read_bytes() if source else None
    if source_rules == current.read_bytes():
        return set()

    # Include local additions as well as tracked files. Keep collapsed, excluded
    # trees out of the path list, particularly on Windows with illegal names.
    listing = git(repo, "--literal-pathspecs", "ls-files", "--sparse", "-t", "-z", "--cached",
                  "--others", "--exclude-standard", "--", scope).stdout
    paths = {row[2:] for row in listing.split(b"\0") if row.startswith((b"H ", b"? "))}
    # Staged removals are no longer in ls-files. Materialize their base so
    # the subsequent source patch can apply the deletion normally.
    removed = git(repo, "--literal-pathspecs", "diff", "--cached", "--no-renames",
                  "--diff-filter=D", "--name-only", "-z", "--", scope).stdout
    paths.update(p for p in removed.split(b"\0") if p)
    if not paths:
        return set()
    prior = git(target, "sparse-checkout", "check-rules", "-z", check=False,
                input_data=b"\0".join(paths) + b"\0")
    if prior.returncode == 0:
        new = paths.difference(prior.stdout.split(b"\0"))
    elif prior.returncode == 129:
        # Older Git releases predate check-rules. Trust only explicit skip-worktree entries.
        index = git(target, "--literal-pathspecs", "ls-files", "-t", "-z", "--", scope).stdout
        new = paths.intersection(row[2:] for row in index.split(b"\0") if row.startswith(b"S "))
    else:
        raise ValueError(prior.stderr.decode("utf-8", "replace").strip())
    if not new:
        return set()

    cone = git_bool(target, "core.sparseCheckoutCone")
    if not source and scope == Path(".") and git_bool(target, "extensions.worktreeConfig"):
        # In cone mode adding "." only selects top-level files. Follow a
        # full source checkout only for root dispatches with private settings.
        git(target, "sparse-checkout", "disable")
    elif cone and (not source or git_bool(repo, "core.sparseCheckoutCone")):
        # Feed Git its own quoted directory list. 'add' respects previously
        # selected paths and the worker's staged, modified and deleted files.
        dirs = git(repo, "-c", "core.quotePath=false", "sparse-checkout", "list").stdout if source else b".\n"
        if scope != Path("."):
            # Leave unrelated newly included siblings for their own first dispatch.
            prefix = os.fsencode(scope.as_posix())
            selected = []
            for raw in dirs.splitlines():
                if raw.startswith(b'"') or raw == prefix or raw.startswith(prefix + b"/"):
                    selected.append(raw)
                elif raw == b"." or prefix.startswith(raw + b"/"):
                    selected.append(prefix)
            dirs = b"".join(d + b"\n" for d in selected)
        if not dirs:
            return set()
        git(target, "sparse-checkout", "add", "--stdin", input_data=dirs)
    else:
        # A non-cone pattern can also exclude paths. Add literal inclusions
        # only, so a change in the source cannot evict files from the worker.
        if any(b"\n" in path or b"\r" in path for path in new):
            raise ValueError(localize("工作区包含无效路径"))
        rules = b"".join(b"/" + re.sub(rb"([\\*?\[\] ])", rb"\\\1", path) + b"\n" for path in sorted(new))
        if not cone and source_rules:
            # Keep ordinary whole-directory inclusions usable for new worker files too.
            prefix = b"/" + os.fsencode(scope.as_posix()) + b"/"
            patterns = source_rules.splitlines()
            if prefix in patterns and not re.search(rb"[*?\\\[]", prefix) and not any(p.startswith(b"!") for p in patterns):
                rules = prefix + b"\n"
        if cone:
            git(target, "sparse-checkout", "set", "--no-cone", "--stdin",
                input_data=current.read_bytes() + b"\n" + rules)
        else:
            git(target, "sparse-checkout", "add", "--stdin", input_data=rules)
    return {Path(os.fsdecode(path)) for path in new}


def extend_checkout(repo, target, scope, covered, base, newly_visible):
    # Build the newly selected scope off to the side. Git applies the combined tracked/untracked
    # delta in one operation, leaving the live checkout untouched if the patch does not apply.
    def names(tree, *args):
        result = git(tree, "--literal-pathspecs", *args, "--", scope).stdout
        return {Path(os.fsdecode(name)) for name in result.split(b"\0") if name}

    diff_names = ("--name-only", "--no-renames", "-z")
    dirty = names(target, "diff", *diff_names, base)
    dirty.update(names(target, "diff", "--cached", *diff_names, base))
    dirty.update(names(target, "ls-files", "--others", "--exclude-standard", "-z"))
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".seed-") as staging:
        snapshot = Path(staging) / "snapshot"
        create_checkout(repo, snapshot, scope)
        try:
            # create_checkout already filtered ignored files using the source project's rules.
            git(snapshot, "--literal-pathspecs", "add", "-f", "-A", "--", scope)
            candidates = names(snapshot, "diff", "--cached", *diff_names, base)
            keep = [p for p in candidates if p in dirty or (
                p not in newly_visible and any(p.is_relative_to(old) for old in covered))]
            if keep:
                # Reset protected paths only in the disposable index. NUL input handles arbitrary names.
                subprocess.run(["git", "-C", str(snapshot), "--literal-pathspecs", "restore", "--staged",
                                "--source", base, "--pathspec-from-file=-", "--pathspec-file-nul"],
                               input=b"".join(os.fsencode(p.as_posix()) + b"\0" for p in keep), check=True, capture_output=True)
            patch = snapshot_patch(snapshot, base, scope, cached=True)
            if patch:
                result = subprocess.run(["git", "-C", str(target), "apply", "--whitespace=nowarn", "-"],
                                        input=patch, capture_output=True)
                if result.returncode:
                    raise ValueError(result.stderr.decode("utf-8", "replace").strip())
        finally:
            git(repo, "worktree", "remove", "--force", snapshot)


@dataclass(frozen=True)
class WorkspacePlan:
    directory: Path
    repo: Path | None = None
    target: Path | None = None
    relative: Path | None = None
    managed: bool = False
    create: bool = False
    resume_source: Path | None = None
    parallel_source: Path | None = None
    plain_folder: bool = False
    committed_only: bool = False
    revision: str = ""
    source_identity: str = ""
    root_identity: str = ""
    wait_for: tuple = ()
    explicit_in_place: bool = False
    temp_root: Path | None = None

    @property
    def resource_path(self):
        # Even a scoped checkout can update the worktree's index and submodules.
        return self.target or self.repo or self.directory

    def record(self):
        return {key: str(value) if isinstance(value, Path) else value for key, value in vars(self).items()}

    @classmethod
    def from_record(cls, record):
        paths = {"directory", "repo", "target", "relative", "resume_source", "parallel_source", "temp_root"}
        return cls(**{key: (Path(value) if key in paths and value else tuple(value) if key == "wait_for" else value)
                      for key, value in record.items()})


def _repo_for_job(job, cwd, writing):
    if "_batch" in job and cwd == Path(job["cwd"]):
        return job["_batch"].repository(cwd, writing)
    return git_root(cwd, writing=writing)


def plan_working_directory(job, resume_directory=None, *, busy_worktrees=(), parallel_write=False,
                           busy_sources=(), db=None):
    root = scratch_root()
    conversation = job["conversation"]
    base = external_root() if external_enabled(db, conversation) else root
    cwd = physical_path(job["cwd"]) if job["cwd"] else None
    native = None
    if (("parent_dispatch_id" in job.keys() and job["parent_dispatch_id"]) or
            ("preserve_workdir" in job.keys() and job["preserve_workdir"]) or
            ("verified_resume" in job.keys() and job["verified_resume"] and job["executor"] == "codex")):
        # Parent continuations inherit the mode and the already selected physical workspace.
        # Running the checkout selector again could move DSH to a different native session.
        if checkout_parent(cwd):
            checkouts = next(p for p in cwd.parents if p.name == "worktrees" and p.parent in (root, external_root()))
            resource = checkouts / cwd.relative_to(checkouts).parts[0]
        else:
            resource = git_root(cwd, writing=True) if job["mode"] == "write" else None
        return WorkspacePlan(cwd, repo=resource, resume_source=cwd,
                             plain_folder=job["mode"] == "write" and resource is None)
    if job["resume"]:
        if "verified_resume" not in job or not job["verified_resume"]:
            cwd = resume_directory or previous_directory(job, root, cwd) or cwd
        if cwd is None:
            raise ValueError(localize("找不到续跑会话的工作目录，请传入该轮记录的 cwd"))
        cwd = native = physical_path(cwd)
    elif cwd is None or cwd == root:
        cwd = previous_directory(job, root)
        if (cwd and base != root and job["mode"] == "write" and cwd.parent == root / "conversations"
                and cwd.name == "chat-" + digest(conversation)):
            cwd = None
        if cwd is None:
            cwd = base / "conversations" / ("chat-" + digest(conversation))
            if physical_path(cwd) != cwd:
                raise ValueError(localize("任务目录的物理路径已更改：{0}", cwd))
            plain = False
            if job["mode"] == "write":
                # A new conversation inherits the Git context of its closest existing directory.
                probe = next((path for path in (cwd, *cwd.parents) if path.is_dir()), cwd)
                plain = git_root(probe, writing=True) is None
            return WorkspacePlan(cwd, create=True, plain_folder=plain, temp_root=cwd)
    reuse = scratch_session(cwd, root)
    writing = job["mode"] == "write"
    parent = base / "worktrees"
    if not writing and (reuse or (job["resume"] and not checkout_parent(cwd))):
        return WorkspacePlan(cwd, resume_source=native)
    repo = _repo_for_job(job, cwd, writing)
    if repo is None or reuse:
        return WorkspacePlan(cwd, resume_source=native, plain_folder=writing and repo is None)
    managed = repo.parent in (root / "worktrees", external_root() / "worktrees")
    if managed:
        # An explicit review reads the checkout exactly as the writer left it.
        # Mapping it back to the source would re-seed files and the Git index.
        # Explicit opt-in uses an existing checkout as-is, even for the first
        # writer. Two back-to-back requests must never re-seed a shared tree.
        # Requests from the source still use the parallel checkout selector.
        joining = (writing and job["cwd"] and checkout_parent(physical_path(job["cwd"]))
                   and parallel_writes_enabled(db, conversation))
        if joining or not writing or repo.parent != parent or job["resume"] and db is not None:
            return WorkspacePlan(cwd, repo=repo, resume_source=native)
        # A resumed worker may point directly at a checkout created before submodules were seeded.
        for field in git(repo, "worktree", "list", "--porcelain", "-z").stdout.split(b"\0"):
            if field.startswith(b"worktree "):
                source = workspace_path(os.fsdecode(field[9:])).resolve()
                if repo == checkout_path(base, conversation, source, db=db) and source.is_dir():
                    cwd, repo = source / cwd.relative_to(repo), source
                    break
        else:
            return WorkspacePlan(cwd, repo=repo, resume_source=native)
    elif job["resume"] and not writing:
        return WorkspacePlan(cwd, resume_source=native)
    workspace_mode = job["workspace_mode"] if "workspace_mode" in job.keys() else None
    if writing and not managed:
        # Preserve the directory of a real in-place write on native resume.
        # A prior read-only inspection still needs normal write isolation.
        if (job["resume"] and db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 18
                and db.execute("""SELECT 1 FROM jobs
                WHERE conversation=? AND executor=? AND mode='write' AND workspace_checkout=?
                AND workspace_source=workspace_checkout AND id!=?
                AND (native_session_id=? OR json_extract(trace,'$.session_id')=? OR resume=?) LIMIT 1""",
                (conversation, job["executor"], str(repo), job["id"], job["resume"], job["resume"], job["resume"])).fetchone()):
            return WorkspacePlan(cwd, repo=repo, resume_source=native)
        if workspace_mode == "in-place" or (workspace_mode == "auto" and
                not any(paths_overlap(repo, path) for path in (*busy_worktrees, *busy_sources))):
            return WorkspacePlan(cwd, repo=repo, resume_source=native)
    # A user may explicitly select a Codex Desktop worktree as their project. Only reuse a
    # legacy CLI checkout when the launch record shows that it was isolated from its target.
    if job["resume"] and job["executor"] == "codex" and repo.is_relative_to(routing.database().parent / "worktrees"):
        launches = load_codex_dispatches(routing.database().with_name("codex-worker-dispatches.json"))
        if any(row.get("session_id") == job["resume"] and row.get("target_root")
               and not workspace_path(row["target_root"]).resolve().is_relative_to(repo) for row in launches):
            return WorkspacePlan(cwd, repo=repo, resume_source=native)
    target = checkout_path(base, conversation, repo, db=db)
    if not writing and not managed and db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 18:
        # A fresh read of this project should inspect the last actual edit,
        # even if Auto isolated it or the user has since changed the mode.
        # An in-place writer (including Auto) has its directory at reservation.
        # Don't send a concurrent review to an older checkout during startup.
        previous = db.execute("""SELECT workspace_checkout FROM jobs WHERE conversation=? AND mode='write'
            AND workspace_source=? AND workspace_checkout IS NOT NULL AND id!=?
            AND (json_extract(trace,'$.workdir') IS NOT NULL
                 OR (status='running' AND workspace_checkout=workspace_source))
            ORDER BY started DESC,rowid DESC LIMIT 1""",
            (conversation, str(repo), job["id"])).fetchone()
        if previous:
            last = workspace_path(previous[0])
            if last == repo:
                return WorkspacePlan(cwd)
            if last.parent in (root / "worktrees", external_root() / "worktrees"):
                target = last
    parallel_source = None
    if (parallel_write and writing and not job["resume"]
            and (not managed or not job["cwd"] or physical_path(job["cwd"]) == root)
            and any(paths_overlap(target, path) for path in busy_worktrees)):
        # Fresh concurrent workers snapshot the source project, never another worker's live edits.
        parallel_source = cwd
        target = target.with_name(digest(target.name + "\0" + job["id"]))
        managed = False
    if not writing and not managed and (not target.exists() or
            any(paths_overlap(target, path) for path in busy_worktrees)):
        return WorkspacePlan(cwd, resume_source=native)
    relative = cwd.relative_to(repo)
    directory = physical_path(target / relative)
    if physical_path(target) != target or not directory.is_relative_to(target):
        raise ValueError(localize("任务路径超出会话工作树：{0}", target / relative))
    if not writing:
        # A source-based review can be admitted before a writer resumes here.
        # Verify the existing link, but never plan a checkout expansion for a reader.
        if not _linked(repo, target):
            raise ValueError(localize("会话的 Git 工作树不可用：{0}", target))
        if not directory.is_dir():
            return WorkspacePlan(cwd, resume_source=native)
        return WorkspacePlan(directory, repo=target, resume_source=native)
    return WorkspacePlan(directory, repo, target, relative, managed, resume_source=native,
                         parallel_source=parallel_source)


def _identity(directory):
    directory = Path(directory)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or not info.st_ino or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or physical_path(directory) != directory):
        raise ValueError(localize("任务目录的物理路径已更改：{0}", directory))
    return f"{info.st_dev}:{info.st_ino}"


def _linked(source, target):
    marker = target / ".git"
    if not marker.is_file() or marker.is_symlink() or physical_path(marker) != marker or git_root(target) != target:
        return False
    def common(path):
        return (path / os.fsdecode(git(path, "rev-parse", "--git-common-dir").stdout.rstrip(b"\r\n"))).resolve(strict=True)
    return (source != target and common(source) == common(target) and
            any(physical_path(os.fsdecode(item[9:])) == target
                for item in git(source, "worktree", "list", "--porcelain", "-z").stdout.split(b"\0")
                if item.startswith(b"worktree ")))


def freeze_plan(plan, *, live, wait_for=(), explicit=False):
    revision = ""
    committed = bool(plan.target and live)
    if committed and not plan.target.exists():
        head = git(plan.repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False)
        if head.returncode or sparse_checkout_patterns(plan.repo) is not None:
            raise ValueError(localize("原仓库正在写入，无法仅用已提交的内容准备该目录。请等原地任务结束后重试。"))
        revision = head.stdout.decode("ascii").strip()
    return replace(plan, committed_only=committed, revision=revision, wait_for=tuple(wait_for),
                   explicit_in_place=explicit, source_identity=_identity(plan.repo) if plan.repo else "",
                   root_identity=_identity(plan.resource_path) if plan.resource_path.exists() else "")


def check_plan(plan):
    if (physical_path(plan.directory) != plan.directory or
            plan.source_identity and _identity(plan.repo) != plan.source_identity or
            plan.root_identity and _identity(plan.resource_path) != plan.root_identity):
        raise ValueError(localize("任务目录的物理路径已更改：{0}", plan.directory))


def _tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workspace_registry(
        root TEXT PRIMARY KEY, identity TEXT NOT NULL, kind TEXT NOT NULL, owner TEXT NOT NULL,
        source TEXT NOT NULL, source_identity TEXT NOT NULL, created_by TEXT NOT NULL,
        created_attempt TEXT NOT NULL, generation TEXT NOT NULL, binding TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS workspace_runs(
        dispatch TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE, attempt TEXT,
        root TEXT NOT NULL, generation TEXT, details TEXT NOT NULL, ready INTEGER NOT NULL DEFAULT 0)""")


def _binding(root):
    marker = root / ".git"
    if not marker.is_file():
        return ""
    info = marker.lstat()
    return digest(f"{info.st_dev}:{info.st_ino}:" + marker.read_text("utf-8"))


def _register(db, job, root, kind, source):
    identity = _identity(root)
    source_id = _identity(source)
    if kind != "temporary" and not _linked(source, root):
        raise ValueError(localize("会话的 Git 工作树不可用：{0}", root))
    db.execute("""INSERT OR REPLACE INTO workspace_registry
        VALUES(?,?,?,?,?,?,?,?,?,?)""", (str(root), identity, kind, job["conversation"], str(source),
        source_id, job["id"], job["attempt_id"], uuid.uuid4().hex, _binding(root)))


def _registered(db, root, owner, source):
    row = db.execute("SELECT * FROM workspace_registry WHERE root=? AND owner=? AND source=?",
                     (str(root), owner, str(source))).fetchone()
    if not row:
        return None
    if (row["identity"] != _identity(root) or row["source_identity"] != _identity(source)
            or row["binding"] != _binding(root) or row["kind"] != "temporary" and not _linked(source, root)):
        raise ValueError(localize("任务目录的物理路径已更改：{0}", root))
    return row


def finish_preparation(db, job, plan, created):
    # Creation is attested by the worker inside the checkout lock, never inferred from a prefix.
    record = db.execute("""SELECT j.*,r.root AS claimed FROM jobs j JOIN workspace_runs r
        ON r.dispatch=j.id AND r.attempt IS j.attempt_id JOIN resource_leases l
        ON l.dispatch_id=j.id AND l.attempt_id IS j.attempt_id AND l.kind='workspace'
        WHERE j.id=? AND j.attempt_id IS ? AND j.status='running' AND j.cancel_requested=0
        AND r.root=l.resource_path AND r.ready=0""", (job["id"], job["attempt_id"])).fetchone()
    if not record or record["claimed"] != str(plan.resource_path):
        raise ValueError(localize("这笔任务已结束，请刷新面板"))
    check_plan(plan)
    root = plan.resource_path
    source = Path(record["workspace_source"] or root)
    if created:
        if _identity(root) != created[0]:
            raise ValueError(localize("任务目录的物理路径已更改：{0}", root))
        kind = "temporary" if plan.temp_root else "independent" if plan.parallel_source else "worktree"
        _register(db, job, root, kind, source)
    check_external(db, plan.directory)
    registered = _registered(db, root, record["conversation"], source)
    db.execute("UPDATE workspace_runs SET ready=1,generation=? WHERE dispatch=? AND attempt IS ?",
               (registered["generation"] if registered else None, job["id"], job["attempt_id"]))


def retired_candidates(db, group):
    """Only independent worktrees belonging to the history being confirmed."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_registry'").fetchone():
        return []
    return sorted({tuple(row) for did in group for row in db.execute("""
        SELECT w.root,w.generation FROM workspace_runs r JOIN workspace_registry w
        ON w.root=r.root AND w.generation=r.generation
        WHERE r.dispatch=? AND r.ready=1 AND w.kind='independent'""", (did,))})


def _workspace_referenced(db, root):
    if any(paths_overlap(root, row['path']) for row in routing.active_leases(db, 'workspace', '')):
        return True
    # Includes pending launches, reads and resumable sessions in subdirectories.
    return any(workspace_path(path).is_relative_to(root) for row in db.execute("""
        SELECT j.cwd,j.workspace_source,j.workspace_checkout,r.root,json_extract(j.trace,'$.workdir')
        FROM jobs j LEFT JOIN workspace_runs r ON r.dispatch=j.id""") for path in row if path)


def _codex_states(home):
    # Unlike glob(), iterdir() propagates a failed directory read to the caller.
    states = {}
    history = False
    for path in home.iterdir():
        if path.name in ('sessions', 'archived_sessions'):
            history = True
        if path.match("state_*.sqlite"):
            if not path.is_file() or physical_path(path) != path:
                raise ValueError("Cannot verify the Codex session index.")
            info = path.stat()
            states[path] = (info.st_dev, info.st_ino)
    # A DSH-only profile can have no Codex storage. Native history without
    # an index, however, cannot establish that a worktree is unused.
    if history and not states:
        raise ValueError("Missing Codex session index.")
    return states


def _codex_removal_guard(root, stack):
    """Return a final recheck only when no native Codex thread uses this tree."""
    home = routing.database().parent
    states = _codex_states(home)
    versions = []
    for path in states:
        db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.2)))
        versions.append((db, db.execute("PRAGMA data_version").fetchone()[0]))
        # Archived threads can be resumed. Check both literal paths and aliases.
        for (cwd,) in db.execute("SELECT DISTINCT cwd FROM threads"):
            if not isinstance(cwd, str):
                return None
            directory = workspace_path(cwd)
            if (not directory.is_absolute() or directory.is_relative_to(root)
                    or physical_path(directory).is_relative_to(root)):
                return None

    def unchanged():
        # Compare on the same read-only connections after Git inspection. Do
        # not block Codex writers, or trust a newly created/replaced index.
        return states == _codex_states(home) and all(
            db.execute("PRAGMA data_version").fetchone()[0] == version for db, version in versions)
    return unchanged


def _checkout_matches_base(root, base):
    # A clean status alone does not protect detached commits.
    if (not base or git(root,'symbolic-ref','-q','HEAD',check=False).returncode != 1
            or git(root,'rev-parse','--verify','HEAD').stdout.strip() != base
            or any(oid != base for oid in git(root,'reflog','show','--format=%H','HEAD').stdout.splitlines())):
        return False
    # Also preserve submodules, sparse entries and assume-unchanged files.
    entries = git(root,'ls-files','-v','--stage','-z').stdout.split(b'\0')
    return all(not entry or entry.startswith(b'H 100') for entry in entries)


def _checkout_has_files_to_keep(root):
    # git worktree remove alone would silently discard ignored files.
    return bool(git(root, '--no-optional-locks', '-c', 'core.fsmonitor=false', 'status', '--porcelain=v1',
                    '--untracked-files=all', '--ignored=matching', '--ignore-submodules=none', '-z').stdout)


def retire_independent(candidates, retiring):
    """Best effort after the history commit. Never force, prune, or delete by prefix."""
    import dsh_automation
    import dsh_history
    removed = 0
    for name, generation in candidates:
        try:
            root = Path(name)
            if (root.parent not in (scratch_root()/'worktrees',external_root()/'worktrees')
                    or not re.fullmatch('[0-9a-f]{24}',root.name)):
                continue
            with routing.connection() as db:
                row = db.execute("""SELECT * FROM workspace_registry WHERE root=? AND generation=?
                    AND kind='independent'""",(name,generation)).fetchone()
                if not row or _workspace_referenced(db,root):
                    continue
                source = Path(row['source'])
                if _registered(db,root,row['owner'],source) != row:
                    continue
            path = root.parent/'worktrees.sqlite'
            if not path.is_file() or physical_path(path)!=path:
                continue
            with ExitStack() as stack:
                codex_unchanged = _codex_removal_guard(root, stack)
                if codex_unchanged is None:
                    continue
                dsh_unchanged = dsh_history.native_removal_guard(root)
                if dsh_unchanged is None:
                    continue
                lock = stack.enter_context(closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=.25)))
                lock.execute('BEGIN IMMEDIATE')
                bases = lock.execute("SELECT DISTINCT base FROM coverage WHERE target=?",(name,)).fetchall()
                if len(bases) != 1 or not bases[0][0] or not _checkout_matches_base(root, bases[0][0].encode('ascii')):
                    continue
                # Use the same lock order as workspace migration. Verify the
                # registration and remaining users again after the slow scans.
                with routing.connection(True,timeout=.25) as db, dsh_automation.ledger(reserve=True) as plans:
                    if (_workspace_referenced(db, root) or dsh_automation.workspace_in_use(plans, root, retiring)
                            or _registered(db, root, row['owner'], source) != row
                            or _checkout_has_files_to_keep(root) or not dsh_unchanged() or not codex_unchanged()):
                        continue
                    git(source,'worktree','remove',root)
                    db.execute("DELETE FROM workspace_registry WHERE root=? AND generation=?",(name,generation))
                    for table in ('coverage','submodule_scopes','submodule_layouts'):
                        lock.execute(f"DELETE FROM {table} WHERE target=?",(name,))
                    lock.commit()
                    removed += 1
        except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
            # A locked checkout, uncertain identity or missing proof is retained.
            continue
    return removed


def deletion_workspace(db, job, path):
    """Return only a live, singly-owned, Monitor-created checkout for the given attempt."""
    if not db or not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_runs'").fetchone():
        return None
    row = db.execute("""SELECT j.*,r.root,r.generation,r.details FROM workspace_runs r JOIN jobs j
        ON j.id=r.dispatch AND j.attempt_id IS r.attempt JOIN resource_leases l
        ON l.dispatch_id=j.id AND l.attempt_id IS j.attempt_id AND l.kind='workspace'
        WHERE j.id=? AND j.attempt_id=? AND j.status='running' AND j.cancel_requested=0
        AND j.mode='write' AND r.ready=1 AND r.root=l.resource_path AND l.access_mode!='shared'
        AND r.generation IS NOT NULL AND j.conversation=l.conversation""", (job["id"],job["attempt_id"])).fetchone()
    if not row:
        return None
    root, path = Path(row["root"]), Path(path)
    try:
        allowed = Path(json.loads(row["details"])["directory"])
        if (not path.is_absolute() or path == root or not allowed.is_relative_to(root)
                or not path.is_relative_to(allowed) or path == allowed or
                any(p.lower() in (".git", "..") for p in path.relative_to(root).parts) or
                path != physical_path(path) or any(root.is_relative_to(d) for d in (
                    Path.home() / ".gemini", Path.home() / ".dsh", routing.database().parent, routing.ROOT))):
            return None
        for other in routing.active_leases(db, "workspace", row["id"]):
            if other["access_mode"] != "shared" and paths_overlap(root, other["path"]):
                return None
        entry = _registered(db, root, row["conversation"], Path(row["workspace_source"] or root))
        if not entry or entry["generation"] != row["generation"]:
            return None
        if entry["kind"] == "temporary":
            require_plain_workspace(root)
        if entry["kind"] == "independent" and (row["id"], row["attempt_id"]) != (
                entry["created_by"], entry["created_attempt"]):
            # An unrelated task naming an idle sibling checkout is not its owner.
            prior = db.execute("""SELECT 1 FROM workspace_runs r JOIN jobs j ON r.dispatch=j.id
                      AND r.attempt IS j.attempt_id WHERE r.generation=? AND j.id<>?
                      AND j.executor=? AND j.conversation=? AND (j.id=? OR
                      (?<>'' AND (j.native_session_id=? OR json_extract(j.trace,'$.session_id')=?)))
                      LIMIT 1""", (row["generation"], row["id"], row["executor"], row["conversation"],
                      row["parent_dispatch_id"], row["resume"], row["resume"], row["resume"])).fetchone()
            if not prior:
                return None
        return dict(root=str(root), kind=entry["kind"], identity=entry["generation"] + ":" + entry["identity"])
    except (OSError, RuntimeError, ValueError):
        return None


def _coverage_tables(lock):
    lock.execute("CREATE TABLE IF NOT EXISTS coverage (target TEXT, scope TEXT, base TEXT, PRIMARY KEY(target,scope))")
    lock.execute("CREATE TABLE IF NOT EXISTS submodule_scopes (target TEXT, scope TEXT, PRIMARY KEY(target,scope))")
    lock.execute("CREATE TABLE IF NOT EXISTS submodule_layouts (target TEXT PRIMARY KEY, layout TEXT NOT NULL)")


def working_directory(job, resume_directory=None, *, plan=None, created=None):
    plan = plan or plan_working_directory(job, resume_directory)
    check_plan(plan)
    if plan.target and job["mode"] == "read-only":
        # Plans persisted by older workers may still request preparation.
        if not plan.directory.is_dir() or not _linked(plan.repo, plan.target):
            raise ValueError(localize("会话的 Git 工作树不可用：{0}", plan.target))
        return plan.directory
    if plan.plain_folder:
        require_plain_workspace(plan.directory)
    if plan.create:
        try:
            plan.directory.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            if not plan.directory.is_dir():
                raise
        else:
            if created is not None:
                created.append(_identity(plan.directory))
    if plan.target is None:
        return plan.directory
    repo, target, relative = plan.repo, plan.target, plan.relative
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    # Serialize checkout creation across worker processes, without locking the dispatch database.
    with closing(sqlite3.connect(parent / "worktrees.sqlite", timeout=120)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        if physical_path(target) != target or physical_path(target / relative) != plan.directory:
            raise ValueError(localize("任务路径超出会话工作树：{0}", target / relative))
        _coverage_tables(lock)
        check_plan(plan)
        if parent == external_root() / "worktrees":
            with routing.connection() as db:
                check_external(db, target)
        fresh = not target.exists()
        if fresh:
            if plan.committed_only:
                create_checkout(repo, target, relative, committed_only=True, revision=plan.revision)
            else:
                create_checkout(repo, target, relative)
            if created is not None:
                created.append(_identity(target))
            lock.execute("DELETE FROM coverage WHERE target=?", (str(target),))
            lock.execute("DELETE FROM submodule_scopes WHERE target=?", (str(target),))
            lock.execute("DELETE FROM submodule_layouts WHERE target=?", (str(target),))
        elif not _linked(repo, target):
            raise ValueError(localize("会话的 Git 工作树不可用：{0}", target))
        workdir = target / relative
        if physical_path(workdir) != plan.directory:
            raise ValueError(localize("任务路径超出会话工作树：{0}", relative))
        rows = lock.execute("SELECT scope,base FROM coverage WHERE target=?", (str(target),)).fetchall()
        covered = {Path(row[0]) for row in rows}
        if rows:
            base = rows[0][1]
        else:
            base = checkout_base(target)
            if not fresh:
                covered = prior_scopes(target, job["conversation"])
        if not base:
            covered.add(Path("."))  # An unborn checkout is seeded from the full working tree.
        if plan.committed_only:
            # Never extend a partial checkout or seed submodules from live files.
            if not fresh:
                ready = lock.execute("SELECT scope FROM submodule_scopes WHERE target=?", (str(target),))
                if not workdir.is_dir() or not any(relative.is_relative_to(Path(row[0])) for row in ready):
                    raise ValueError(localize("原仓库正在写入，无法仅用已提交的内容准备该目录。请等原地任务结束后重试。"))
            else:
                lock.execute("INSERT INTO coverage VALUES (?,?,?)", (str(target), str(relative), base))
                lock.execute("INSERT INTO submodule_scopes VALUES (?,?)", (str(target), str(relative)))
                layout = {"index": module_entries(target, base), "manifest": module_manifest(target)}
                lock.execute("INSERT INTO submodule_layouts VALUES (?,?)", (str(target), json.dumps(layout)))
            lock.commit()
            return workdir
        newly_visible = set()
        if not fresh and not plan.managed and base:
            newly_visible = expand_sparse_scope(repo, target, relative)
            if newly_visible or not any(relative.is_relative_to(old) for old in covered):
                extend_checkout(repo, target, relative, covered, base, newly_visible)
        if not workdir.exists():
            workdir.parent.mkdir(parents=True, exist_ok=True)
            if relative in covered or (base and git(target, "--literal-pathspecs", "ls-tree", base, "--", relative).stdout):
                # The worker may have removed this directory. Restore only a usable cwd.
                workdir.mkdir()
            else:
                with tempfile.TemporaryDirectory(dir=workdir.parent) as staging:
                    seed = Path(staging) / "files"
                    seed.mkdir()
                    copy_project_files(repo, seed, relative)
                    seed.rename(workdir)
        covered.add(relative)
        lock.executemany("INSERT OR IGNORE INTO coverage VALUES (?,?,?)",
                         ((str(target), str(scope), base) for scope in covered))
        module_scopes = {Path(row[0]) for row in lock.execute(
            "SELECT scope FROM submodule_scopes WHERE target=?", (str(target),))}
        saved = lock.execute("SELECT layout FROM submodule_layouts WHERE target=?", (str(target),)).fetchone()
        if newly_visible or saved is None or not any(relative.is_relative_to(old) for old in module_scopes):
            try:
                layout = prepare_submodules(repo, target, base, relative, module_scopes,
                                            json.loads(saved[0]) if saved else None, migrate=saved is None,
                                            newly_visible=newly_visible)
            except (OSError, ValueError):
                # The parent snapshot is already published. Only retry the unfinished module copies.
                lock.commit()
                raise
            lock.execute("INSERT OR IGNORE INTO submodule_scopes VALUES (?,?)", (str(target), str(relative)))
            lock.execute("INSERT OR REPLACE INTO submodule_layouts VALUES (?,?)", (str(target), json.dumps(layout)))
        lock.commit()
    return workdir
