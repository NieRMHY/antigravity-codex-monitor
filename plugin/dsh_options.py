"""Conversation defaults, frozen DSH launch options and goal controls."""

import hashlib
import os
import json
import re
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from urllib.request import url2pathname

import dsh_groups
from monitor_language import localize

DEFAULT = dict(group="project", target="", name="", mode="normal", rounds=10, minutes=0, agent="", permission="")


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dsh_preferences (
        conversation TEXT PRIMARY KEY, settings TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS dsh_tasks (
        id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
        request TEXT NOT NULL, config TEXT, control TEXT)""")
    db.execute(
        """INSERT OR IGNORE INTO dsh_preferences SELECT conversation,?
        FROM conversation_settings""",
        (json.dumps(DEFAULT),),
    )


def preferences(db, owner):
    if db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 20:
        row = db.execute(
            """SELECT settings FROM dsh_preferences WHERE conversation IN (?, '')
            ORDER BY conversation<>'' DESC LIMIT 1""",
            (owner,),
        ).fetchone()
        if row:
            saved = json.loads(row[0])
            saved.pop("allow_workspace_override", None)  # Retired preview preference.
            if saved.get("group") in ("original", "named"):
                # Old sidebar-only choices are read as a real project workspace.
                saved.update(group="project", target="", name="")
            return {**DEFAULT, **saved}
    return DEFAULT.copy()


def snapshot(db, owner):
    db.execute(
        """INSERT OR IGNORE INTO dsh_preferences VALUES (?, coalesce(
        (SELECT settings FROM dsh_preferences WHERE conversation=''), ?))""",
        (owner, json.dumps(DEFAULT)),
    )


def groups():
    try:
        data = json.loads((dsh_groups.home() / "storages/workspace.json").read_bytes())
        return [
            dict(id=k, title=str(v.get("title") or Path(v["path"]).name), path=v["path"])
            for k, v in dsh_groups.workspace_records(data)
        ]
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return []


def validate(mode, rounds, minutes, agent=None, permission=None):
    for key, value in (("agent", agent), ("permission", permission)):
        if value is not None and (not isinstance(value,str) or (value and not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,96}",value))):
            raise ValueError("Invalid DSH " + key)
    if mode is not None and mode not in ("normal", "goal"):
        raise ValueError(localize("请选择普通任务或长期目标"))
    if rounds is not None and (type(rounds) is not int or not 1 <= rounds <= 1000):
        raise ValueError(localize("目标轮数应在 1 到 1000 之间"))
    if minutes is not None and (type(minutes) is not int or not 0 <= minutes <= 1440):
        raise ValueError(localize("回报间隔应为 0 到 1440 分钟"))
    return {
        key: val for key, val in dict(mode=mode, rounds=rounds, minutes=minutes, agent=agent, permission=permission).items() if val is not None
    }


def save(db, owner, values):
    if isinstance(values, dict) and "allow_workspace_override" in values:
        values = values.copy()
        values.pop("allow_workspace_override")
    if not isinstance(values, dict) or values.keys() - DEFAULT.keys():
        raise ValueError("Invalid DSH options")
    opts = {**preferences(db, owner), **values}
    validate(opts["mode"], opts["rounds"], opts["minutes"],opts["agent"],opts["permission"])
    if any(type(opts[k]) is not type(DEFAULT[k]) for k in DEFAULT):
        raise ValueError("Invalid DSH option type")
    choice = opts["group"]
    if choice not in ("project", "existing"):
        raise ValueError("Invalid DSH group")
    if choice == "existing" and not any(row["id"] == opts["target"] for row in groups()):
        raise ValueError(localize("找不到所选 DSH 工作区，请重新选择"))
    opts["target"] = opts["target"] if choice == "existing" else ""
    opts["name"] = ""
    db.execute("INSERT OR REPLACE INTO dsh_preferences VALUES (?,?)", (owner, json.dumps(opts)))


def project_key(path):
    # The slash is not valid in a conversation ID.
    return "project/" + hashlib.sha256(os.path.normcase(str(path.resolve())).encode()).hexdigest()


def project_choice(db, project):
    if not project or db is None or db.execute("PRAGMA user_version").fetchone()[0] < 20:
        return {}
    row = db.execute("SELECT settings FROM dsh_preferences WHERE conversation=?", (project_key(project),)).fetchone()
    return json.loads(row[0]) if row else {}


def project_folders(owner, cwd, *, sync=False):
    import dispatch_workspace as ws
    import routing

    routing.identity(owner)
    if not cwd:
        with routing.connection() as db:
            if db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 18:
                row = db.execute("""SELECT coalesce(nullif(workspace_source,''),nullif(cwd,'')) FROM jobs
                    WHERE conversation=? AND started IS NOT NULL ORDER BY started DESC LIMIT 1""", (owner,)).fetchone()
                cwd = (row and row[0]) or ""
    if cwd and (not Path(cwd).is_absolute() or not Path(cwd).is_dir()):
        raise ValueError("Select an existing project directory")
    folders = bound_folders(owner)
    roots = list(source_projects(owner, cwd or ws.scratch_root(), None, folders=folders))
    if sync:
        for folder in _folder_projects(folders):
            if folder not in roots:
                roots.append(folder)
    return roots if sync else roots[:1]


def workspace_info(owner, cwd):
    import routing
    import dispatch_workspace as ws

    roots = project_folders(owner, cwd) if owner else []
    with routing.connection() as db:
        choice = project_choice(db, roots[0]) if roots else {}
    return dict(project_path=str(roots[0]) if roots else "", project_choice=choice,
                folders=list(map(str, project_folders(owner, cwd, sync=True))) if roots else [],
                scratch_path=str(ws.scratch_root() / "Scratch"),
                project_title=project_title(owner) if owner else "")


def manage_workspace(operation, owner, cwd, target, path, title, previous, sync):
    import routing
    import dsh_native

    if operation in ("create", "rename"):
        if not 1 <= len(title.strip()) <= 80 or not title.strip().isprintable():
            raise ValueError("A workspace title is required")
        if operation == "create" and (not Path(path).is_absolute() or not Path(path).is_dir()):
            raise ValueError("Select an existing absolute directory")
        return dsh_native.query("workspace", operation=operation, target=target, path=path,
                                title=title.strip(), previous=previous)
    if operation not in ("switch", "unlink"):
        raise ValueError("Unknown workspace operation")
    roots = project_folders(owner, cwd, sync=sync)
    if not roots:
        raise ValueError("Select a project folder first")
    if operation == "switch" and not any(w["id"] == target for w in groups()):
        raise ValueError(localize("找不到所选 DSH 工作区，请重新选择"))
    with routing.connection(True) as db:
        for folder in roots:
            if operation == "unlink":
                db.execute("DELETE FROM dsh_preferences WHERE conversation=?", (project_key(folder),))
            else:
                db.execute("INSERT OR REPLACE INTO dsh_preferences VALUES (?,?)",
                           (project_key(folder), json.dumps(dict(group="existing", target=target, name=""))))
    return dict(projects=list(map(str, roots)), target=target if operation == "switch" else "")


def copy_memory(owner, cwd, target, previous, *, bundle=True, local_files=True):
    """Use the same preview and checked, reversible copy as the project panel."""
    import dsh_project

    roots = project_folders(owner, cwd)
    selected = next((w for w in groups() if w["id"] == target), None)
    if not roots or not selected:
        raise ValueError("Select a project and a DSH workspace")
    source = roots[0].resolve(strict=True)
    dest = Path(selected["path"]).resolve(strict=True)
    names = dsh_project.instruction_names(local_files) if bundle else ("AGENTS.md",)
    files = dsh_project.files_to_copy(source, dest, names)
    token = hashlib.sha256(json.dumps([owner, str(source), target, str(dest), files]).encode()).hexdigest()
    result = dict(path=str(dest), files=files)
    if token != previous:
        return dict(result, confirm=token)
    copied = dsh_project.copy_files(source, dest, files)
    return dict(result, copied=bool(copied), unchanged=not copied)


def session_access(db, owner, session, *, skip_stale=False):
    """A failed resume can narrow access even before DSH returns a session ID.

    Only a confirmed native turn can establish a wider permission.
    """
    return db.execute("""
        SELECT j.conversation,CASE WHEN json_extract(t.config,'$.permission')='read-only'
                      OR json_extract(t.request,'$.permission')='read-only'
                    THEN 'read-only' ELSE j.mode END AS mode
        FROM jobs j LEFT JOIN dsh_tasks t USING(id)
        WHERE j.executor='dsh' AND j.started IS NOT NULL
          AND (j.native_session_id=? OR json_extract(j.trace,'$.session_id')=?
               OR (j.resume=? AND (j.mode='read-only' OR json_extract(t.request,'$.permission')='read-only'
                                   OR json_extract(t.config,'$.permission')='read-only')))
          AND (NOT ? OR j.mode='read-only' OR coalesce(json_extract(t.config,'$.permission'),'')<>''
               OR coalesce(json_extract(j.trace,'$.dsh_permission'),'')<>'read-only')
        ORDER BY j.started DESC,j.rowid DESC LIMIT 1""", (session, session, session, skip_stale)).fetchone()


def _resume_permission(db, job, request, saved):
    # The task mode limits a turn. A permission preset is a user choice.
    # Only an explicit write can lift an earlier temporary read-only limit.
    requested = request.get("permission") or ""
    if saved == "read-only" or job["mode"] == "read-only":
        return "read-only"
    if requested:
        return requested
    owner, session = job["conversation"], job["resume"]
    selected = db.execute("""
        SELECT json_extract(t.request,'$.permission')
        FROM jobs j JOIN dsh_tasks t USING(id)
        WHERE j.executor='dsh' AND j.started IS NOT NULL
          AND (j.native_session_id=? OR json_extract(j.trace,'$.session_id')=?
               OR (j.resume=? AND json_extract(t.request,'$.permission')='read-only'))
          AND nullif(json_extract(t.request,'$.permission'),'') IS NOT NULL
          AND (json_extract(t.request,'$.permission')='read-only' OR
               (j.mode='write' AND coalesce(json_extract(t.config,'$.permission'),'')<>'read-only'))
        ORDER BY j.started DESC,j.rowid DESC LIMIT 1""", (session, session, session)).fetchone()
    if selected and selected[0] == "read-only":
        return "read-only"
    if not request.get("explicit_write"):
        return ""
    # Old builds could record "write" while inheriting read-only. Look
    # through those turns, but never infer temporary access from an
    # unexplained read-only preset on an imported session.
    prior = session_access(db, owner, session, skip_stale=True)
    if prior and prior["mode"] == "read-only" and (prior["conversation"] == owner or
            ("trace" in job.keys() and json.loads(job["trace"]).get("session_route", {}).get("verified_directory"))):
        return "workspace-write"
    return ""


def freeze(db, job, executor, retry):
    row = db.execute("SELECT request,config FROM dsh_tasks WHERE id=?", (job["id"],)).fetchone()
    request = json.loads(row[0]) if row else {}
    if executor != "dsh":
        if request.get("imported"):
            raise ValueError("Select DSH to resume this session")
        if request.get("agent") or request.get("permission"):
            raise ValueError(localize("Agent 模式和审查权限仅适用于 DSH。"))
        if request.get("mode") == "goal":
            raise ValueError(localize("长期目标仅适用于 DSH，请先切换执行器"))
        return
    defaults = preferences(db, job["conversation"])
    if retry and row and row[1]:
        opts = json.loads(row[1])
        # Preserve frozen launch settings, subject to any tighter limit
        # saved since the original launch failed.
        if (defaults["permission"] == "read-only" or job["mode"] == "read-only" or
                (job["resume"] and _resume_permission(db, job, request, defaults["permission"]) == "read-only")):
            opts["permission"] = "read-only"
        db.execute("UPDATE dsh_tasks SET config=?,control=NULL WHERE id=?", (json.dumps(opts), job["id"]))
        return opts
    opts = {**defaults, **request}
    if job["parent_dispatch_id"] or job["resume"]:
        opts.update(agent=request.get("agent") or "", permission=_resume_permission(db, job, request, defaults["permission"]))
        if not opts.get("imported") and job["resume"]:
            first = db.execute("""SELECT coalesce(json_extract(t.request,'$.imported'),
                json_extract(t.config,'$.imported'),0) FROM jobs j LEFT JOIN dsh_tasks t ON t.id=j.id
                WHERE j.executor='dsh' AND j.native_session_id=? ORDER BY j.started,j.rowid LIMIT 1""",
                (job["resume"],)).fetchone()
            if first and first[0]:
                opts["native_imported"] = True
        if not opts.get("native_origin"):
            previous = db.execute("""SELECT json_extract(trace,'$.dsh_origin') FROM jobs
                WHERE executor='dsh' AND native_session_id=?
                AND json_extract(trace,'$.dsh_origin') IS NOT NULL ORDER BY started DESC LIMIT 1""",
                (job["resume"],)).fetchone()
            if previous:
                opts["native_origin"] = previous[0]
    elif defaults["permission"] == "read-only":
        opts["permission"] = "read-only"
    if job["parent_dispatch_id"]:
        parent = db.execute("SELECT trace FROM jobs WHERE id=?", (job["parent_dispatch_id"],)).fetchone()
        prior = json.loads(parent[0]) if parent else {}
        if prior.get("dsh_origin") and prior.get("session_id") == job["resume"]:
            opts["native_origin"] = prior["dsh_origin"]
        goal = prior.get("goal")
        # Ordinary replies never silently start a second autonomous goal.
        opts["mode"] = "normal"
        if job["prompt"].strip() == "/goal resume":
            if not goal or goal.get("phase") not in ("paused", "blocked", "interrupted"):
                raise ValueError(localize("原目标不可恢复，请刷新后重试"))
            opts.update(mode="goal", resume_goal=goal["id"])
    if opts["mode"] == "goal":
        if job["prompt"].strip() == "/goal":
            raise ValueError(localize("请填写目标内容"))
    db.execute(
        """INSERT INTO dsh_tasks(id,request,config) VALUES (?,?,?)
       ON CONFLICT(id) DO UPDATE SET config=excluded.config,control=NULL""",
        (job["id"], json.dumps(request), json.dumps(opts)),
    )
    return opts


def command(owner, dispatch, attempt, goal, action):
    import routing

    if action not in ("pause", "clear"):
        raise ValueError("Invalid goal command")
    with routing.connection(True) as db:
        updated = db.execute(
            """UPDATE dsh_tasks SET control=? WHERE id=? AND control IS NULL
            AND EXISTS (SELECT 1 FROM jobs WHERE id=? AND conversation=? AND attempt_id=?
              AND executor='dsh' AND status='running' AND json_extract(trace,'$.goal.id')=?
              AND json_extract(trace,'$.goal.phase')='active')""",
            (action, dispatch, dispatch, owner, attempt, goal),
        )
        if not updated.rowcount:
            raise ValueError(localize("目标状态已改变，请刷新后重试"))


def _folder_projects(folders):
    from dashboard_server import _resolve_repo_identity

    return tuple(dict.fromkeys(Path(_resolve_repo_identity(str(p))[1] or p) for p in folders))


def project_keys(db):
    if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 20:
        return set()
    return {row[0] for row in db.execute("SELECT conversation FROM dsh_preferences WHERE conversation GLOB 'project/*'")}


def source_projects(owner, cwd, source, *, folders=None, keys=None):
    """Resolve project ownership without changing the physical execution directory."""
    import dispatch_workspace as ws
    from dashboard_server import _resolve_repo_identity

    path = ws.physical_path(source or cwd)
    scratch = ws.scratch_root()
    if ws.scratch_session(path, scratch):
        # No explicit cwd. Keep the whole set for both dispatch and history.
        return _folder_projects(bound_folders(owner) if folders is None else folders)
    _, root, _, git = _resolve_repo_identity(str(path))
    if git:
        return (Path(root),)
    if ws.checkout_parent(path) or not path.is_dir():
        return (path,)

    # A nested host folder owns its children independently of any outer one.
    folders = bound_folders(owner) if folders is None else folders
    if folders:
        containing = (p for p in folders if path.is_relative_to(p))
        return (max(containing, key=lambda p: len(p.parts), default=path),)

    # CLI and older conversations may lack host metadata. Only inherit an
    # explicitly saved project, never a sibling or an unrelated chat default.
    if keys is None:
        import routing
        with routing.connection() as db:
            keys = project_keys(db)
    if keys:
        for parent in (path, *path.parents):
            if parent == scratch or parent == parent.parent:
                break
            if project_key(parent) in keys:
                return (parent,)
    return (path,)


def source_project(owner, cwd, source):
    projects = source_projects(owner, cwd, source)
    return projects[0] if len(projects) == 1 else None


def project_title(owner):
    return bound_folders(owner, title_only=True)


def conversation_bindings(*owners):
    """Read chat identities from a single host snapshot, never from task input."""
    base = Path.home() / ".gemini"
    for app in ("antigravity", "antigravity-cli"):
        path = base / app / "conversation_summaries.db"
        if not path.is_file():
            continue
        try:
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)
            try:
                query = "SELECT conversation_id,workspace_uris,project_id FROM conversation_summaries"
                if owners:
                    marks = ','.join('?' for _ in owners)
                    query += f" WHERE conversation_id IN ({marks})"
                else:
                    # Standalone panel discovery only needs top-level, live project chats.
                    columns = {r[1] for r in db.execute("PRAGMA table_info(conversation_summaries)")}
                    query += " WHERE project_id IS NOT NULL"
                    if "parent_conversation_id" in columns:
                        query += " AND coalesce(parent_conversation_id,'')=''"
                    if "killed" in columns:
                        query += " AND coalesce(killed,0)=0"
                rows = db.execute(query, owners).fetchall()
            finally:
                db.close()
            if rows:
                yield {r[0]: r[1:] for r in rows}
        except (OSError, sqlite3.Error):
            continue


def bound_folders(owner, *, title_only=False):
    import dispatch_workspace as ws

    base = Path.home() / ".gemini"
    for bindings in conversation_bindings(owner):
        row = bindings.get(owner)
        if not row:
            continue
        try:
            uris = json.loads(row[0] or "[]")
            if not isinstance(uris, list):
                uris = []
            if re.fullmatch(r"[a-fA-F\d-]{36}", row[1] or ""):
                # A chat can list just the active folder, while the project
                # descriptor contains other repos. Keep chat order, dedupe
                # canonical directories below and tolerate a missing descriptor.
                try:
                    cfg = json.loads((base / "config/projects" / (row[1] + ".json")).read_bytes())
                    if title_only:
                        return str(cfg.get("name") or cfg.get("title") or cfg.get("displayName") or "")[:80]
                    uris.extend(r["folderUri"] for r in cfg["projectResources"]["resources"]
                                if isinstance(r, dict) and isinstance(r.get("folderUri"), str))
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    pass
            if title_only:
                continue
            folders = []
            for uri in uris:
                if not isinstance(uri, str):
                    continue
                u = urlsplit(uri)
                if u.scheme == "file" and not u.netloc:
                    folder = Path(url2pathname(u.path))
                    if (folder.is_absolute() and folder.is_dir() and not ws.scratch_session(folder, ws.scratch_root())
                            and folder.resolve() not in folders):
                        folders.append(folder.resolve())
            if folders:
                return folders
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, AttributeError):
            continue
    return "" if title_only else []
