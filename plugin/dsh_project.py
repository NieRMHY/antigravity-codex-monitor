"""Panel-only DSH project changes. Preview has no filesystem or registry writes."""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid

import dispatch_log
import dispatch_workspace as ws
import dsh_groups
import dsh_history
import dsh_native
import dsh_options
import routing

BASE = ("AGENTS.md", "CLAUDE.md")
LOCAL = ("AGENTS.local.md", "CLAUDE.local.md")


def instruction_names(local=True):
    return BASE + (LOCAL if local else ())


def pick_folder(owner, cwd):
    """An explicit panel click is the only way to open a native dialog.
    Run Tk on a fresh main thread outside the MCP server and its event loop.
    """
    roots = dsh_options.project_folders(owner, cwd)
    if not owner or not roots:
        raise ValueError("Select a project before browsing.")
    helper = """
import json, sys, tkinter as tk
from tkinter.filedialog import askdirectory
root = tk.Tk()
root.withdraw()
try:
    root.attributes('-topmost', True)
    print(json.dumps(askdirectory(parent=root, initialdir=sys.argv[1], mustexist=True) or ''))
finally:
    root.destroy()
"""
    try:
        proc = subprocess.run([sys.executable, "-I", "-c", helper, str(roots[0])],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=155,
                              creationflags=dsh_native.FLAGS)
    except (OSError, subprocess.TimeoutExpired):
        return dict(unavailable=True)
    if proc.returncode:
        return dict(unavailable=True)
    selected = json.loads(proc.stdout)
    if not selected:
        return dict(cancelled=True)
    path = Path(selected)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Folder is no longer available.")
    return dict(path=str(path.resolve(strict=True)))


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _read(path):
    if path.is_symlink():
        raise ValueError(f"Cannot copy linked file: {path}")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 1048576:
        raise ValueError(f"Invalid instruction file: {path}")
    return path.read_bytes()


def files_to_copy(source, dest, names):
    if source == dest:
        raise ValueError("Select a different destination for copying instructions.")
    files = []
    for name in names:
        raw = _read(source / name)
        if raw is None:
            continue
        old = _read(dest / name)
        files.append(dict(name=name, source=_hash(raw), previous=None if old is None else _hash(old),
                          change="unchanged" if raw == old else "create" if old is None else "overwrite"))
    if not files:
        raise ValueError("No instruction files found in the project.")
    return files


def copy_files(source, dest, files):
    undo = []
    try:
        for item in files:
            path = dest / item["name"]
            if item["change"] == "unchanged":
                continue
            raw, old = _read(source / item["name"]), _read(path)
            if raw is None or _hash(raw) != item["source"] or (
                    None if old is None else _hash(old)) != item["previous"]:
                raise ValueError("Instructions changed. Preview again.")
            if old is None:
                # Publish a complete file only if no one else has created it.
                with tempfile.TemporaryDirectory(dir=dest, prefix=".monitor-copy-") as folder:
                    tmp = Path(folder) / path.name
                    with tmp.open("xb") as out:
                        if out.write(raw) != len(raw):
                            raise OSError("Incomplete instruction file")
                        out.flush()
                        os.fsync(out.fileno())
                    os.link(tmp, path)
                    undo.append((path, old, raw))
            else:
                dsh_groups.atomic_write(path, raw, expected=old)
                undo.append((path, old, raw))
    except Exception:
        undo_copy(undo)
        raise
    return undo


def undo_copy(undo):
    for path, old, raw in reversed(undo):
        if _read(path) == raw:
            if old is None:
                path.unlink()
            else:
                dsh_groups.atomic_write(path, old, expected=raw)


def _identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino]


def _standalone(roots, workspaces, source, stats):
    """Find native sessions in the selected source, excluding known Monitor jobs."""
    if source:
        workspace = next((w for w in workspaces if w["id"] == source), None)
        if not workspace:
            raise ValueError("Source workspace changed. Review the selection again.")
        roots = [Path(workspace["path"]).resolve(strict=True)]
    result = dsh_native.query("workspace", operation="candidates", roots=list(map(str, roots)))
    stats["unavailable"] += result["unavailable"]
    stats["busy"] += result["busy"]
    with routing.connection() as db:
        known = set()
        if db is not None:
            for row in db.execute("""SELECT native_session_id, resume, json_extract(trace,'$.session_id')
                                     FROM jobs WHERE executor='dsh' """):
                known.update(row)
    for item in result["sessions"]:
        if item["session"] in known or Path(item["origin"]) not in roots:
            continue
        directory = Path(item["cwd"])
        if not directory.is_absolute() or not directory.is_dir():
            stats["unavailable"] += 1
            continue
        yield dict(item, standalone=True, imported=True, manual=False, conversation="", dispatch="",
                   identity=_identity(directory))


def _creation_receipt(owner, path):
    key = _hash(json.dumps([owner, str(Path(path).resolve()), str(dsh_groups.home().resolve())]).encode())
    return routing.database().parent / "monitor-workspace-retries" / (key + ".json")


def _plan(owner, cwd, draft):
    if not owner or not isinstance(draft, dict):
        raise ValueError("Select a project first.")
    for key in ("sync", "copy", "local", "manual", "imported", "native"):
        if not isinstance(draft.get(key, False), bool):
            raise ValueError("Invalid project option")
    roots = dsh_options.project_folders(owner, cwd, sync=draft.get("sync", False))
    if not roots:
        raise ValueError("No project folder for this conversation.")
    roots = [p.resolve(strict=True) for p in roots]
    choice = draft.get("choice")
    history = draft.get("history", "none")
    if history not in ("none", "memory", "move"):
        raise ValueError("Invalid history operation.")
    workspaces = dsh_options.groups()
    if choice == "existing":
        selected = next((w for w in workspaces if w["id"] == draft.get("target")), None)
        if not selected:
            raise ValueError("DSH workspace is no longer available.")
        path = Path(selected["path"])
    elif choice in ("project", "new"):
        path = roots[0] if choice == "project" else Path(str(draft.get("folder") or ""))
        resolved = path.resolve()
        matches = [w for w in workspaces if Path(w["path"]).resolve() == resolved]
        if len(matches) > 1:
            raise ValueError("Multiple DSH workspaces use this directory. Select one under existing workspaces.")
        selected = matches[0] if matches else None
        if choice == "new" and selected:
            # A previous registry create can outlive the local transaction.
            # Only offer to reuse that exact workspace, with a *new* preview.
            receipt = _creation_receipt(owner, path)
            if (not receipt.is_file() or receipt.is_symlink() or
                    json.loads(receipt.read_bytes()) != [selected["id"], selected["title"], _identity(path)]
                    or draft.get("title") != selected["title"]):
                raise ValueError("Workspace already exists. Select it under existing workspaces.")
    else:
        raise ValueError("Invalid workspace selection.")
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Select an existing absolute directory.")
    path = path.resolve(strict=True)
    title = draft.get("title")
    if not isinstance(title, str) or not 1 <= len(title.strip().encode("utf-16-le")) // 2 <= 80 or not title.strip().isprintable():
        raise ValueError("Enter a workspace title (1–80 characters).")
    local = draft.get("local", True)
    files = files_to_copy(roots[0], path, instruction_names(local)) if draft.get("copy") else []
    stats = dict(busy=0, unavailable=0, manual=0, imported=0)
    items = []
    if history != "none":
        host = dsh_native.descriptor()
        if host and dsh_native.needs_restart(host):
            raise ValueError("Restart DSH to load the updated workspace bridge.")
        if history == "move" and host and host.get("nativeMove") is False:
            raise ValueError("This DSH provider cannot move logs. Select instructions only.")
        rows = dsh_history.plan(owner, cwd, stats, include_manual=True, roots=roots)
        for row in rows:
            if row["imported"] and not draft.get("imported"):
                stats["imported"] += 1
                continue
            if row["manual"] and not row["imported"] and not draft.get("manual"):
                stats["manual"] += 1
                continue
            directory = Path(row["cwd"])
            try:
                if not directory.is_dir() or (
                        ws.checkout_parent(directory) and
                        (not row["source"] or
                         dsh_options.source_project(row["conversation"], directory, None) != Path(row["source"]))):
                    # Old sessions may predate identity bindings. A directory
                    # at the same path is insufficient proof of a checkout.
                    stats["unavailable"] += 1
                    continue
                row["identity"] = _identity(directory)
                file = dsh_groups.home() / "antigravity-monitor/bindings" / (row["session"] + ".json")
                raw = file.read_bytes() if file.is_file() else None
                row["binding"] = _hash(raw) if raw is not None else None
                saved = json.loads(raw) if raw is not None else {}
                if saved.get("nativeOrigin"):
                    row["origin"] = saved["nativeOrigin"]
            except (OSError, ValueError, AttributeError):
                stats["unavailable"] += 1
                continue
            items.append(row)
        if host and items:
            current = dsh_native.query("workspace", operation="headers",
                                       sessions=[row["session"] for row in items])["origins"]
            for row in items:
                row["origin"] = current.get(row["session"], row["origin"])
        if draft.get("native", bool(host)):
            items.extend(_standalone(roots, workspaces, draft.get("native_source"), stats))
    with routing.connection() as db:
        previous = [dsh_options.project_choice(db, root) for root in roots]
        preferences = dsh_options.preferences(db, owner)
    return dict(owner=owner, preferences=preferences, choice=choice, roots=list(map(str, roots)), previous=previous,
                directories=[_identity(root) for root in [*roots, path]], path=str(path), selected=selected,
                title=title.strip(), local=local, files=files, history=history, stats=stats, items=items)


def _commit(plan, options):
    """Commit the project and conversation together. Never leave a hidden chat-level override."""
    selected = plan["selected"]
    path, title = plan["path"], plan["title"]
    roots = list(map(Path, plan["roots"]))
    created = renamed = False
    undo = []
    try:
        if selected and selected["title"] != title:
            dsh_native.query("workspace", operation="rename", target=selected["id"],
                             previous=selected["title"], title=title)
            renamed = True
        elif not selected and (plan["choice"] != "project" or dsh_native.descriptor() or
                               title != roots[0].name or plan["history"] != "none" or len(roots) > 1):
            selected = dsh_native.query("workspace", operation="create", path=path, title=title)
            created = True
            if Path(selected["path"]).resolve(strict=True) != Path(path):
                raise ValueError("Unexpected DSH workspace directory")
        if selected and not any(w["id"] == selected["id"] and Path(w["path"]).resolve() == Path(path)
                                for w in dsh_options.groups()):
            raise ValueError("Workspace changed. Refresh DSH workspaces.")
        undo = copy_files(roots[0], Path(path), plan["files"])
        with routing.connection(True) as db:
            if dsh_options.preferences(db, plan["owner"]) != plan["preferences"]:
                raise ValueError("Conversation settings changed. Review the preview again.")
            if [dsh_options.project_choice(db, root) for root in roots] != plan["previous"]:
                raise ValueError("Project binding changed. Preview again.")
            dsh_options.save(db, plan["owner"], dict(options, group="project", target="", name=""))
            for root in roots:
                key = dsh_options.project_key(root)
                if plan["choice"] == "project" and root == roots[0]:
                    # Keep the project preference even when unlinking a workspace.
                    settings = dict(group="project", target="", name="", skip_local=not plan["local"])
                else:
                    settings = dict(group="existing", target=selected["id"], name="", skip_local=not plan["local"])
                db.execute("INSERT OR REPLACE INTO dsh_preferences VALUES (?,?)", (key, json.dumps(settings)))
    except Exception:
        undo_copy(undo)
        if created:
            # A registry operation has already committed outside SQLite. Never
            # remove a workspace that another client could have started using.
            from monitor_language import localize
            try:
                record = _creation_receipt(plan["owner"], path)
                record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                dsh_groups.atomic_write(record, json.dumps([selected["id"], title, _identity(Path(path))]).encode())
            except (OSError, KeyError, ValueError):
                raise ValueError(localize("工作区已创建，但绑定失败。请从已有工作区选择“{0}”重试。", title))
            raise ValueError(localize("工作区“{0}”已创建，但绑定失败。请重新预览后确认。", title))
        if renamed:
            dsh_native.query("workspace", operation="rename", target=selected["id"],
                             previous=title, title=selected["title"])
        raise
    if selected:
        try:
            _creation_receipt(plan["owner"], path).unlink(missing_ok=True)
        except OSError as error:
            print("Workspace linked, could not retire retry receipt:", error, file=sys.stderr)
    return selected


def _ledger_prefix():
    # Different Monitor profiles may use the same desktop. Never infer a
    # rollback from the absence of a receipt in another profile's database.
    return _hash(os.path.normcase(str(routing.database().resolve())).encode()) + ":"


def _committed(sid, tx):
    with routing.connection() as db:
        if db is None:
            raise ValueError("recovery")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dsh_move_commits'").fetchone():
            return False
        return bool(db.execute("SELECT 1 FROM dsh_move_commits WHERE session=? AND token=?", (sid, tx)).fetchone())


def _settle(sid, tx, commit):
    try:
        result = dsh_native.query("workspace", operation="settle", session=sid, transaction=tx, commit=commit)
        if result.get("session") != sid or result.get("transaction") != tx or not result.get("settled"):
            raise ValueError("verify")
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError("recovery") from exc


def recover_pending(session=None):
    """Resolve only prepared moves, never a transaction still owned by another Monitor."""
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1":
        return
    folder = dsh_groups.home() / "antigravity-monitor/moving"
    try:
        if not folder.is_dir() or not any(folder.glob("session-*.json")):
            return
        host = dsh_native.descriptor()
        if not host or dsh_native.needs_restart(host):
            return
        with dispatch_log.locked(folder / "ledger.lock", wait=False):
            for path in folder.glob("session-*.json"):
                sid = path.stem
                if (session and sid != session) or not re.fullmatch(r"session-[\w-]{1,128}", sid, re.ASCII):
                    continue
                try:
                    record = json.loads(path.read_bytes())
                    tx = record.get("transaction") if isinstance(record, dict) else None
                    if (isinstance(tx, str) and tx.startswith(_ledger_prefix()) and record.get("id") == sid
                            and record.get("ready") is True):
                        _settle(sid, tx, _committed(sid, tx))
                except (OSError, ValueError, sqlite3.Error):
                    # An unavailable ledger or desktop is not a negative decision.
                    # Keep the session guarded until the next recovery attempt.
                    continue
    except OSError:
        return


def _write_origin(db, item, origin, tx):
    sid = item["session"]
    if db.execute("""SELECT 1 FROM jobs WHERE executor='dsh' AND status IN ('pending','running')
                   AND (native_session_id=? OR resume=? OR json_extract(trace,'$.session_id')=?)""",
                  (sid, sid, sid)).fetchone():
        raise ValueError("busy")
    rows = db.execute("""SELECT id,conversation,json_extract(trace,'$.session_route.recipient') AS recipient
                       FROM jobs WHERE executor='dsh' AND (native_session_id=? OR json_extract(trace,'$.session_id')=?)
                       ORDER BY started,rowid""", (sid, sid)).fetchall()
    if (item["dispatch"] not in {r["id"] for r in rows} or rows[-1]["conversation"] != item["conversation"]
            or any(a["conversation"] != b["conversation"] and b["recipient"] != b["conversation"]
                   for a,b in zip(rows,rows[1:]))):
        raise ValueError("changed")
    updated = db.execute("""UPDATE jobs SET trace=json_set(coalesce(trace,'{}'),'$.dsh_origin',?)
                          WHERE executor='dsh' AND (native_session_id=? OR json_extract(trace,'$.session_id')=?)""",
                         (origin, sid, sid))
    if updated.rowcount != len(rows):
        raise ValueError("verify")
    db.execute("""UPDATE dsh_tasks SET config=json_set(coalesce(config,'{}'),'$.native_origin',?),
                  request=CASE WHEN json_extract(request,'$.native_origin') IS NOT NULL
                               THEN json_set(request,'$.native_origin',?) ELSE request END
                  WHERE id IN (SELECT id FROM jobs WHERE executor='dsh'
                    AND (native_session_id=? OR json_extract(trace,'$.session_id')=?))""",
               (origin, origin, sid, sid))
    if db.execute("""SELECT 1 FROM jobs j LEFT JOIN dsh_tasks t USING(id) WHERE j.executor='dsh'
                  AND (j.native_session_id=? OR json_extract(j.trace,'$.session_id')=?)
                  AND (json_extract(j.trace,'$.dsh_origin') IS NOT ? OR
                       (t.id IS NOT NULL AND json_extract(t.config,'$.native_origin') IS NOT ?) OR
                       (json_extract(t.request,'$.native_origin') IS NOT NULL AND
                        json_extract(t.request,'$.native_origin') IS NOT ?))""",
                  (sid, sid, origin, origin, origin)).fetchone():
        raise sqlite3.IntegrityError("DSH ledger verification failed")
    # One decision per session, committed atomically with both ledger updates.
    db.execute("CREATE TABLE IF NOT EXISTS dsh_move_commits(session TEXT PRIMARY KEY, token TEXT NOT NULL)")
    db.execute("INSERT OR REPLACE INTO dsh_move_commits VALUES (?,?)", (sid, tx))


def _transfer(item, plan, target):
    sid = item["session"]
    if _identity(Path(item["cwd"])) != item["identity"]:
        raise ValueError("directory")
    with routing.connection() as db:
        if db is not None and item.get("standalone") and db.execute(
                """SELECT 1 FROM jobs WHERE executor='dsh'
                   AND (native_session_id=? OR resume=? OR json_extract(trace,'$.session_id')=?)""",
                (sid, sid, sid)).fetchone():
            raise ValueError("changed")
        if db is not None and db.execute("""SELECT 1 FROM jobs WHERE executor='dsh' AND status IN ('pending','running')
                         AND (native_session_id=? OR resume=? OR json_extract(trace,'$.session_id')=?)""",
                      (sid, sid, sid)).fetchone():
            raise ValueError("busy")
    move = plan["history"] == "move"
    request = dict(operation="transfer", session=sid, target=target,
                   cwd=item["cwd"], path=plan["path"], origin=item["origin"] or item["cwd"],
                   previous=item["previous"], binding=item["binding"], localFiles=plan["local"],
                   move=move, conversation=item["conversation"], dispatch=item["dispatch"],
                   imported=item["imported"], standalone=item.get("standalone", False),
                   revision=item.get("revision"))

    def stage(**extra):
        result = dsh_native.query("workspace", **request, **extra)
        if (result.get("session") != sid or Path(result["workdir"]).resolve() != Path(item["cwd"]).resolve()
                or (move and Path(result["origin"]) != Path(plan["path"]))
                or result.get("transaction") != extra.get("transaction")):
            raise ValueError("verify")
        return result

    if not move or item.get("standalone"):
        return stage().get("backup")
    folder = dsh_groups.home() / "antigravity-monitor/moving"
    folder.mkdir(parents=True, exist_ok=True)
    journal = folder / (sid + ".json")
    tx = _ledger_prefix() + uuid.uuid4().hex
    # Serialize against crash recovery without holding the SQLite writer
    # lock while the desktop copies a potentially large history.
    with dispatch_log.locked(folder / "ledger.lock"):
        if journal.exists():
            raise ValueError("recovery")
        staged = committing = False
        try:
            result = stage(transaction=tx)
            staged = True
            with routing.connection(True) as db:
                _write_origin(db, item, result["origin"], tx)
                committing = True
        except Exception as error:
            # A lost acknowledgement after COMMIT must not undo a committed move.
            try:
                committed = committing and _committed(sid, tx)
            except (ValueError, OSError, sqlite3.Error) as unknown:
                raise ValueError("recovery") from unknown
            if not committed:
                if staged or journal.exists():
                    _settle(sid, tx, False)
                if staged and isinstance(error, sqlite3.Error):
                    raise ValueError("ledger_rollback") from error
                raise
        try:
            _settle(sid, tx, True)
        except ValueError:
            # The desktop may have removed the marker before the socket closed.
            if journal.exists():
                raise
        return result.get("backup")


def configure(owner, cwd, draft, options, *, action="preview", token="", exclude=(), native_selection=None):
    if action == "apply" and token:
        recover_pending()
    plan = _plan(owner, cwd, draft)
    proof = _hash(json.dumps([plan, options], ensure_ascii=False, sort_keys=True).encode())
    if action == "preview":
        previous_title = (plan["selected"] or {}).get("title")
        return dict(token=proof, reuse=bool(plan["choice"] == "new" and plan["selected"]), path=plan["path"], roots=plan["roots"], title=plan["title"],
                    rename=previous_title if previous_title != plan["title"] else None,
                    files=plan["files"], stats=plan["stats"], items=[
                        {k: item.get(k) for k in ("session", "cwd", "manual", "imported", "dispatch",
                                                  "standalone", "title", "origin")}
                        for item in plan["items"]])
    if action != "apply" or token != proof:
        raise ValueError("Project or history changed. Review the preview again.")
    candidates = {item["session"] for item in plan["items"] if item.get("standalone")}
    selected = candidates if native_selection is None else set(native_selection)
    if not selected.issubset(candidates):
        raise ValueError("Native session selection changed. Preview again.")
    if plan["history"] != "none" and not dsh_native.descriptor():
        raise ValueError("Open DSH Desktop and load the Monitor integration first.")
    if not isinstance(options, dict) or options.keys() - {"agent", "permission", "mode", "rounds", "minutes", "allow_workspace_override"}:
        raise ValueError("Invalid conversation settings.")
    if not isinstance(options.get("allow_workspace_override", False), bool):
        raise ValueError("Invalid workspace override option.")
    dsh_options.validate(options.get("mode"), options.get("rounds"), options.get("minutes"),
                         options.get("agent"), options.get("permission"))
    target = _commit(plan, options)
    skipped = plan["stats"]["busy"] + plan["stats"]["unavailable"]
    result = dict(saved=True, success=0, skipped=skipped, failed=0, results=[], path=plan["path"],
                  copied=[f["name"] for f in plan["files"] if f["change"] != "unchanged"])
    for item in plan["items"]:
        sid = item["session"]
        if sid in exclude or (item.get('standalone') and sid not in selected):
            result["skipped"] += 1
            continue
        try:
            backup = _transfer(item, plan, target["id"])
        except (OSError, ValueError, KeyError, sqlite3.Error) as error:
            reason = str(error).removeprefix("Error: ")
            result["skipped" if reason in ("busy", "directory", "changed", "unsupported", "remote") else "failed"] += 1
            result["results"].append(dict(session=sid, reason=reason[:240]))
        else:
            result["success"] += 1
            if backup:
                result["backup"] = str(Path(backup).parent)
    return result
