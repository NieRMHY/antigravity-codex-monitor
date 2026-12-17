"""Conversation defaults, frozen DSH launch options and goal controls."""

import json
import re
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from urllib.request import url2pathname

import dsh_groups
from monitor_language import localize

DEFAULT = dict(group="original", target="", name="", mode="normal", rounds=10, minutes=0, agent="", permission="")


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
            return {**DEFAULT, **json.loads(row[0])}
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
            for k, v in data["tables"]["workspaces"].items()
            if isinstance(v, dict) and isinstance(v.get("path"), str)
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
    if not isinstance(values, dict) or values.keys() - DEFAULT.keys():
        raise ValueError("Invalid DSH options")
    opts = {**preferences(db, owner), **values}
    validate(opts["mode"], opts["rounds"], opts["minutes"],opts["agent"],opts["permission"])
    if any(type(opts[k]) is not type(DEFAULT[k]) for k in DEFAULT):
        raise ValueError("Invalid DSH option type")
    choice = opts["group"]
    if choice not in ("original", "project", "existing", "named"):
        raise ValueError("Invalid DSH group")
    if choice == "existing" and not any(row["id"] == opts["target"] for row in groups()):
        raise ValueError(localize("找不到所选 DSH 工作区，请重新选择"))
    opts["target"] = opts["target"] if choice == "existing" else ""
    opts["name"] = opts["name"].strip() if choice == "named" else ""
    if choice == "named" and (not 1 <= len(opts["name"]) <= 80 or not opts["name"].isprintable()):
        raise ValueError(localize("请填写 1 到 80 个字符的分组名称"))
    db.execute("INSERT OR REPLACE INTO dsh_preferences VALUES (?,?)", (owner, json.dumps(opts)))


def freeze(db, job, executor, retry):
    row = db.execute("SELECT request,config FROM dsh_tasks WHERE id=?", (job["id"],)).fetchone()
    request = json.loads(row[0]) if row else {}
    if executor != "dsh":
        if request.get("agent") or request.get("permission"):
            raise ValueError(localize("Agent 模式和审查权限仅适用于 DSH。"))
        if request.get("mode") == "goal":
            raise ValueError(localize("长期目标仅适用于 DSH，请先切换执行器"))
        return
    if retry and row and row[1]:
        db.execute("UPDATE dsh_tasks SET control=NULL WHERE id=?", (job["id"],))
        return
    opts = {**preferences(db, job["conversation"]), **request}
    if job["parent_dispatch_id"] or job["resume"]:
        opts.update(agent="",permission="")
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


def source_project(owner, cwd, source):
    import dispatch_workspace as ws
    from dashboard_server import _resolve_repo_identity

    if source:
        return Path(_resolve_repo_identity(str(source))[1] or source)
    if not ws.scratch_session(ws.workspace_path(cwd), ws.scratch_root()):
        return Path(_resolve_repo_identity(str(cwd))[1] or cwd)
    # For scratch chats use only an unambiguous, local, existing workspace.
    base = Path.home() / ".gemini"
    for app in ("antigravity", "antigravity-cli"):
        path = base / app / "conversation_summaries.db"
        if not path.is_file():
            continue
        try:
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)
            try:
                row = db.execute(
                    "SELECT workspace_uris,project_id FROM conversation_summaries WHERE conversation_id=?",
                    (owner,),
                ).fetchone()
            finally:
                db.close()
            if not row:
                continue
            uris = json.loads(row[0] or "[]")
            if not uris and re.fullmatch(r"[a-fA-F\d-]{36}", row[1] or ""):
                cfg = json.loads((base / "config/projects" / (row[1] + ".json")).read_bytes())
                uris = [
                    r.get("folderUri") for r in cfg["projectResources"]["resources"] if r.get("folderUri")
                ]
            if isinstance(uris, list) and len(uris) == 1:
                u = urlsplit(uris[0])
                if u.scheme == "file" and not u.netloc:
                    folder = Path(url2pathname(u.path))
                    if (
                        folder.is_absolute()
                        and folder.is_dir()
                        and not ws.scratch_session(folder, ws.scratch_root())
                    ):
                        return Path(_resolve_repo_identity(str(folder.resolve()))[1] or folder.resolve())
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, AttributeError):
            continue
    return None
