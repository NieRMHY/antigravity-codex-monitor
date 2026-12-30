"""Read-only DSH history checks for migration and independent worktree cleanup."""

from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import stat
import time

import dispatch_workspace as ws
import dsh_groups
import dsh_options
import run_models


def _plain(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Redirected DSH history.")
    return info


def _entries(directory, *, optional=False):
    try:
        info = _plain(directory)
    except FileNotFoundError:
        if optional:
            return ()
        raise
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Unknown DSH history storage.")
    return directory.iterdir()


def _native_logs(deadline):
    """Inventory actual logs, including sessions that were never Monitor jobs."""
    base = run_models.dsh_sessions()
    logs = {}
    known = set()
    # Do not infer absence from a missing JSONL tree if another store is present.
    for directory, expected in ((base.parent, 'sessions'), (base.parent / 'storages', 'session_projcache')):
        for path in _entries(directory, optional=True):
            if path.name.startswith('session') and path.name != expected:
                raise ValueError("Unknown DSH session store.")
    for project in _entries(base, optional=True):
        for folder in _entries(project):
            if time.monotonic() > deadline:
                raise TimeoutError("DSH history check timed out.")
            if folder.name in known or not re.fullmatch(r'session-[\w-]{1,128}', folder.name):
                raise ValueError("Unknown DSH session folder.")
            for path in _entries(folder):
                info = _plain(path)
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("Unexpected item in DSH session.")
                if path.name == 'session.lock':
                    continue
                if not re.fullmatch(r'session(?:\.v[1-9]\d*)?\.jsonl(?:\.zstd)?', path.name):
                    raise ValueError("Unknown DSH session format.")
                logs[path] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                known.add(folder.name)
            if folder.name not in known:
                raise ValueError("Incomplete DSH session.")
    # A cached session with no corresponding log may use a different provider.
    cache = base.parent / 'storages' / 'session_projcache'
    for table in _entries(cache, optional=True):
        if table.name == 'sessions':
            for record in _entries(table):
                if record.suffix != '.json' or record.stem not in known:
                    raise ValueError("Unverified DSH session cache.")
    if time.monotonic() > deadline:
        raise TimeoutError("DSH history check timed out.")
    return logs


def _session_uses_checkout(path, root, deadline):
    compressed = path.suffix == '.zstd'
    if compressed and run_models.zstd is None:
        return True
    opener = run_models.zstd.open if compressed else open
    # Both the original cwd and later workspace-root changes matter on resume.
    # Process one record at a time and never persist message contents.
    with opener(path, 'rb') as stream:
        first = True
        while True:
            if time.monotonic() > deadline:
                return True
            line = stream.readline(8 * 1024 * 1024)
            if not line:
                return first
            if not line.endswith(b'\n'):
                return True
            record = json.loads(line)
            if not isinstance(record, dict) or not isinstance(record.get('type'), str):
                return True
            if first:
                if record['type'] != 'session' or record.get('id') != path.parent.name:
                    return True
                first = False
                cwd = record.get('cwd')
            elif record['type'] == 'workspace-root/change':
                data = record.get('data')
                if not isinstance(data, dict) or data.get('host'):
                    return True
                cwd = data.get('cwd')
            else:
                continue
            if not isinstance(cwd, str):
                return True
            directory = ws.workspace_path(cwd)
            if (not directory.is_absolute() or directory.is_relative_to(root)
                    or ws.physical_path(directory).is_relative_to(root)):
                return True


def native_removal_guard(root):
    """Keep the tree on any uncertainty. Only scan log bodies outside writer locks."""
    try:
        deadline = time.monotonic() + 2
        logs = _native_logs(deadline)
        if any(_session_uses_checkout(path, root, deadline) for path in logs):
            return None
    except (OSError, ValueError, EOFError, RuntimeError, getattr(run_models.zstd, 'ZstdError', OSError)):
        return None

    def unchanged():
        try:
            return logs == _native_logs(time.monotonic() + .5)
        except (OSError, ValueError, RuntimeError):
            return False
    return unchanged


def _assignment(root, item, include_manual):
    sid = item["session"]
    name = sid + ".json"
    if (root / "pending" / name).exists() or (root / "pending" / ("removed-" + name)).exists():
        return False
    try:
        raw = (root / "origins" / name).read_bytes()
        data = json.loads(raw)
    except FileNotFoundError:
        item["previous"] = None
        return include_manual or not item["manual"]
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("conversation") not in (None, "", item["conversation"]):
        return False
    # v2.8.5 also wrote target for automatic project grouping. Require a matching
    # ledger owner and dispatch for those old records, never infer from a title.
    proven = data.get("conversation") == item["conversation"] and data.get("dispatch") in item["dispatches"]
    # 2.8.6 froze the conversation choice before applying a project
    # binding at launch. Thus "existing" in origins alone cannot distinguish
    # a user placement from an automatic project override. A confirmed
    # named group or explicit legacy regroup always wins over inference.
    marker = data.get("automatic")
    inferred = item["automatic"] and not item["manual"] and data.get("native") is not False
    automatic = marker is True or (marker is None and inferred)
    manual = bool(data.get("label") or data.get("group") == "named" or (
        data.get("target") and data.get("group") not in ("project", "original") and not automatic))
    if (data.get("target") or data.get("label")) and not proven:
        return False
    item["manual"] = manual or (item["manual"] and marker is not True)
    if item["manual"] and not include_manual:
        return False
    item["imported"] |= bool(data.get("imported"))
    item["previous"] = hashlib.sha256(raw).hexdigest()
    return True


def plan(owner="", cwd="", stats=None, *, include_manual=True, roots=None):
    """Read a snapshot, then do filesystem work outside the ledger transaction."""
    import routing

    root = dsh_groups.home() / "antigravity-monitor"
    with routing.connection() as db:
        if db is None:
            return []
        keys = dsh_options.project_keys(db)
        rows = db.execute(
            """
            SELECT j.id, j.conversation, j.status, j.executor, j.workspace_source,
                coalesce(nullif(j.native_session_id,''), json_extract(j.trace,'$.session_id'),
                    CASE WHEN j.status IN ('pending','running') THEN nullif(j.resume,'') END) AS sid,
                coalesce(nullif(json_extract(j.trace,'$.workdir'),''),j.workspace_checkout,j.cwd) AS workdir,
                json_extract(t.config,'$.group') AS placement, json_extract(j.trace,'$.dsh_origin') AS origin,
                json_extract(j.trace,'$.session_route.recipient') AS recipient,
                coalesce(json_extract(t.config,'$.imported'),json_extract(t.request,'$.imported'),0) AS imported
            FROM jobs j LEFT JOIN dsh_tasks t ON j.id=t.id
            WHERE j.executor='dsh' OR (j.conversation=? AND j.executor='codex')
            ORDER BY j.started,j.rowid""",
            (owner,),
        ).fetchall()

    scratch = ws.scratch_root()
    folders = lru_cache(maxsize=None)(dsh_options.bound_folders)
    scope = {ws.physical_path(path) for path in roots or []}
    # On a first binding the selected folder is not in preferences yet.
    # Only use this hint for the requesting chat, never for a foreign one.
    owner_keys = keys | {dsh_options.project_key(p) for p in scope}

    @lru_cache(maxsize=None)
    def projects(chat, directory, source):
        try:
            if not directory or not Path(directory).is_absolute():
                return frozenset()
            if source and not Path(source).is_absolute():
                return frozenset()
            paths = dsh_options.source_projects(chat, directory, source, folders=folders(chat),
                                                keys=owner_keys if chat == owner else keys)
            resolved = frozenset(ws.physical_path(p) for p in paths)
            if any(not p.is_dir() or ws.scratch_session(p, scratch) or
                   ws.checkout_parent(p) for p in resolved):
                return frozenset()
            return resolved
        except (OSError, RuntimeError, ValueError):
            return frozenset()

    # The chat setting covers its source projects across chats. A new chat may
    # have only a host workspace hint and no previous dispatches of its own.
    if owner and roots is None:
        scope.update(projects(owner, cwd or str(scratch), None))
        for row in rows:
            if row["conversation"] == owner:
                scope.update(projects(owner, row["workdir"], row["workspace_source"]))
        if not scope:
            return []

    candidates = {}
    protected = set()
    scoped = set()
    for row in rows:
        sid, chat = row["sid"], row["conversation"]
        if (
            row["executor"] != "dsh"
            or not isinstance(sid, str)
            or not re.fullmatch(r"session-[a-zA-Z0-9_-]{1,128}", sid)
        ):
            continue
        workdir = row["workdir"]
        sources = projects(chat, workdir, row["workspace_source"])
        # A scratch dispatch in a multi-folder chat belongs to the whole
        # project. Never move it on the strength of a single overlapping repo.
        included = bool(sources) and (not owner or sources <= scope)
        if included or (chat == owner and (roots is None or sources & scope)):
            scoped.add(sid)
        if row["status"] not in ("completed", "failed", "aborted"):
            protected.add(sid)
            continue
        if not included:
            protected.add(sid)
            continue
        paths = sorted(map(str, sources))
        # Multiple continuations of one session must agree on ownership and project.
        if sid in candidates:
            first = candidates[sid]
            if (first["conversation"] != chat and row["recipient"] != chat) or first["sources"] != paths:
                protected.add(sid)
        previous = candidates.get(sid, {})
        candidates[sid] = dict(
            session=sid, conversation=chat, dispatch=row["id"], cwd=workdir, sources=paths,
            source=paths[0] if len(paths) == 1 else None,
            origin=row["origin"] or previous.get("origin"),
            automatic=previous.get("automatic", row["placement"] == "project"),
            imported=previous.get("imported", bool(row["imported"])),
            manual=previous.get("manual", row["placement"] in ("existing", "named")),
            dispatches=[*previous.get("dispatches", []), row["id"]]
        )

    result = []
    for sid, item in candidates.items():
        if sid in protected:
            continue
        if _assignment(root, item, include_manual):
            if roots is None:
                item.pop("manual")
                item.pop("imported")
            item.pop("dispatches")
            item.pop("automatic")
            result.append(item)

    if stats is not None:
        skipped = scoped - {item["session"] for item in result}
        stats.update(skipped=len(skipped))
        if roots is not None:
            busy = {r["sid"] for r in rows if r["status"] in ("pending", "running")}
            stats.update(busy=len(skipped & busy), unavailable=len(skipped - busy))
    return result
