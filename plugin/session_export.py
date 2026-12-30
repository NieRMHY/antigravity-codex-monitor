"""Export a local snapshot from the ledger, never from the size-limited panel."""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

import dashboard_server as dashboard
import routing
import run_models
from monitor_language import localize, active_language

READ_ERRORS = (OSError, EOFError, ValueError, getattr(run_models.zstd, "ZstdError", OSError))

# Never accept a filesystem path from the panel. Keep a bounded set of temporary
# references to native selections and completed exports, scoped to their dialog.
_folders = {}
_folder_lock = threading.Lock()


def _remember(scope, purpose, folder):
    folder = folder.resolve(strict=True)
    info = folder.stat()
    key = secrets.token_urlsafe(24)
    with _folder_lock:
        if len(_folders) >= 256:
            del _folders[next(iter(_folders))]
        _folders[key] = (scope, purpose, folder, info, time.monotonic() + 3600)
    return key


def _lookup(scope, purpose, key):
    with _folder_lock:
        entry = _folders.get(key)
    if entry and entry[:2] == (scope, purpose) and time.monotonic() < entry[4]:
        folder = entry[2]
        try:
            if folder.resolve(strict=True) == folder and folder.is_dir() and os.path.samestat(folder.stat(), entry[3]):
                return folder
        except (OSError, RuntimeError):
            pass
    raise ValueError(localize("目录已失效，请重新选择或复制文件路径。"))


def _downloads():
    return Path.home() / "Downloads" / "Antigravity Monitor"


def _choose_folder(initial):
    # As in the DSH picker, Tk must run on its own main thread, outside MCP.
    helper = """
import json, sys, tkinter as tk
from tkinter.filedialog import askdirectory
root = tk.Tk()
root.withdraw()
try:
    root.attributes('-topmost', True)
    folder = askdirectory(parent=root, initialdir=sys.argv[1], mustexist=True, title=sys.argv[2])
    print(json.dumps(folder or ''))
finally:
    root.destroy()
"""
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", helper, str(initial), localize("选择 ZIP 保存目录")],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=155, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        selected = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(localize("无法打开目录选择器，请重试或使用下载目录。")) from exc
    if not selected:
        return None
    folder = Path(selected)
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(localize("目录已失效，请重新选择或复制文件路径。"))
    return folder.resolve(strict=True)


def _open_folder(folder):
    try:
        if sys.platform == "win32":
            os.startfile(str(folder))
        else:
            opener = "/usr/bin/open" if sys.platform == "darwin" else "xdg-open"
            subprocess.run([opener, str(folder)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(localize("无法打开所在文件夹，请重试或复制文件路径。")) from exc


def panel_request(owner, dispatch="", raw=False, expected_session_id="", action="export", folder_token=""):
    routing.identity(owner)
    if dispatch:
        routing.identity(dispatch)
    scope = (owner, dispatch, expected_session_id)
    if action == "pick_folder":
        default = _downloads()
        initial = next((p for p in (default, default.parent, Path.home()) if p.is_dir()), Path.home())
        if folder_token:
            try:
                initial = _lookup(scope, "selection", folder_token)
            except ValueError:
                pass  # A missing old folder must not prevent a new selection.
        folder = _choose_folder(initial)
        if folder is None:
            return {"cancelled": True}
        return {"path": str(folder), "folder_token": _remember(scope, "selection", folder)}
    if action == "open_folder":
        _open_folder(_lookup(scope, "result", folder_token))
        return {"opened": True}
    if action != "export":
        raise ValueError(localize("无效的导出操作"))
    folder = _lookup(scope, "selection", folder_token) if folder_token else None
    result = export(owner, dispatch, raw, expected_session_id, folder=folder)
    result["folder_token"] = _remember(scope, "result", Path(result["path"]).parent)
    return result


def _format(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def _block(value):
    # Render imported commands and user content literally, even inside Markdown.
    return "\n".join("    " + line for line in _format(value).splitlines()) + "\n"


def _records(stream):
    for line in stream:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _host(bundle, owner, raw):
    for path in run_models.transcript_paths(owner):
        if not path.is_file() or not any(
            path.resolve().is_relative_to((root / owner).resolve())
            and (root / owner).resolve() == root.resolve() / owner
            for root in run_models.brain_roots()
        ):
            continue
        try:
            with path.open(encoding="utf8", errors="replace") as stream:
                records = list(_records(stream))
        except READ_ERRORS:
            continue
        if not records:
            continue
        lines = ["# Antigravity", _block(owner)]
        for e in records:
            fields = [e[k] for k in ("content", "tool_calls", "tool_result") if e.get(k)]
            if fields:
                lines.append(
                    "## "
                    + re.sub(r"[^\w .:+-]", "", str(e.get("created_at", "")) + " " + str(e.get("type", "")))[
                        :120
                    ]
                )
                lines.extend(_block(f) for f in fields)
        bundle.writestr("Antigravity.md", "\n\n".join(lines))
        if raw:
            _jsonl(bundle, "native/Antigravity.jsonl", records)
        return path.name
    return None


def _jsonl(bundle, name, records):
    with bundle.open(name, "w", force_zip64=True) as output:
        for e in records:
            output.write((json.dumps(e, ensure_ascii=False) + "\n").encode("utf8"))


def _native_file(bundle, name, job, sid):
    # Large logs can span many turns. Stage one slice at a time and don't
    # publish half a frame if a live compressed log is truncated.
    with tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024) as staged:
        try:
            for event in _native(job, sid):
                staged.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf8"))
        except READ_ERRORS:
            return False
        if not staged.tell():
            return False
        staged.seek(0)
        with bundle.open(name, "w", force_zip64=True) as output:
            shutil.copyfileobj(staged, output)
    return True


def _native(job, sid):
    if not sid or not job["started"]:
        return
    if job["executor"] == "dsh":
        base = run_models.dsh_sessions().resolve()
        matches = [
            p
            for p in run_models.dsh_paths(sid)
            if p.suffix in (".jsonl", ".zstd")
            and p.resolve().is_relative_to(base)
            and p.resolve().parent.name == sid
        ]
        if not matches or len({p.parent for p in matches}) != 1:
            return
        path = matches[0]
        if path.suffix == ".zstd" and not run_models.zstd:
            return
        opener = run_models.zstd.open if path.suffix == ".zstd" else open
    else:
        base = dashboard.SESSIONS_DIR.resolve()
        if not job.get("native_turn_id"):
            return  # Ambiguous legacy turns must not leak a concurrent resume.
        path = Path(job["native_rollout_path"]) if job.get("native_rollout_path") else None
        if path and path.resolve().is_relative_to(base):
            path = dashboard.existing_rollout(path)
            if (dashboard.read_session_header(path) or {}).get("session_id") != sid:
                path = None
        if not path:
            path = dashboard.find_unindexed_rollout(base, sid, job["started"], owned=True)
        if not path or not path.resolve().is_relative_to(base):
            return
        opener = lambda p, *a, **kw: dashboard.open_rollout(p)
    active = False
    with opener(path, "rt", encoding="utf8", errors="replace") as stream:
        for event in _records(stream):
            kind = event.get("type")
            if job["executor"] == "dsh":
                if kind == "goal/change" and job["detail"].get("goal"):
                    ts = event.get("time")
                    if isinstance(ts, (int, float)) and job["started"] <= ts < job["until"]:
                        yield event
                    continue
                if kind == "turn/start":
                    ts = event.get("time")
                    active = isinstance(ts, (int, float)) and job["started"] <= ts < job["until"]
                end = kind == "turn/end"
            else:
                payload = event.get("payload") or {}
                if not isinstance(payload, dict):
                    continue
                action = payload.get("type") if kind == "event_msg" else ""
                attribution = payload.get("turn_attribution")
                tid = (attribution.get("turn_id") if isinstance(attribution, dict) else None) or payload.get(
                    "turn_id"
                )
                if action == "task_started" or kind == "turn_context" and tid:
                    active = job["native_turn_id"] == tid
                if tid and tid != job["native_turn_id"]:
                    continue
                end = action in ("task_complete", "turn_aborted")
            if active:
                yield event
            if end:
                active = False


def _session(job):
    return routing.continuation_session(
        job["executor"], json.loads(job["trace"]), job.get("native_session_id"), job["resume"]
    )


def _jobs(owner, dispatch, expected_session_id):
    with routing.connection() as db:
        if db is None:
            return []
        # Resolve the selection from the ledger. The visible feed can omit earlier
        # dispatches, and a handoff can continue in a different native session.
        where = "conversation=:owner"
        params = {"owner": owner}
        registered = "native_session_id=:sid OR " if db.execute("PRAGMA user_version").fetchone()[0] >= 9 else ""
        match = f"({registered}json_extract(trace,'$.session_id')=:sid OR resume=:sid)"
        if dispatch:
            row = db.execute("SELECT * FROM jobs WHERE conversation=? AND id=?", (owner, dispatch)).fetchone()
            if not row:
                return []
            sid = _session(dict(row))
            if not sid:
                raise ValueError(localize("尚未收到执行器的原生会话 ID"))
            if expected_session_id and sid != expected_session_id:
                raise ValueError(localize("当前对话找不到该原生会话，请核对会话编号或新开任务"))
            where += " AND executor=:executor AND " + match
            params.update(executor=row["executor"], sid=sid)
        items = []
        for row in db.execute(f"SELECT * FROM jobs WHERE {where} ORDER BY created,rowid", params):
            job = dict(row)
            job["sid"] = _session(job)
            if dispatch and job["sid"] != sid:
                continue
            job["detail"] = routing.job_trace(db, row)
            job["until"] = (
                job.get("ended_ms") or (routing.now_ms() if job["status"] == "running" else job["updated"])
            ) + 1
            if job["executor"] == "dsh" and job["sid"] and job["started"]:
                other = db.execute(
                    f"""SELECT min(started) FROM jobs WHERE executor=:executor AND id<>:id AND started>=:started
                    AND {match}""",
                    job,
                ).fetchone()[0]
                if other:
                    job["until"] = min(job["until"], other)
            items.append(job)
        return items


def export(owner, dispatch="", raw=False, expected_session_id="", *, folder=None):
    routing.identity(owner)
    if dispatch:
        routing.identity(dispatch)
    elif expected_session_id:
        raise ValueError(localize("当前对话找不到这笔派单，请核对派单编号。"))
    jobs = _jobs(owner, dispatch, expected_session_id)
    if dispatch and not jobs:
        raise ValueError(localize("当前对话找不到这笔派单，请核对派单编号。"))
    en = active_language() == "en"
    if folder is None:
        folder = _downloads()
        folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    missing = []
    fp = tempfile.NamedTemporaryFile(
        dir=folder, prefix=f"Monitor-{stamp}-", suffix=".zip", delete=False
    )
    path = Path(fp.name)
    try:
        with fp, ZipFile(fp, "w", compression=ZIP_DEFLATED) as bundle:
            index = {"conversation_id": owner, "snapshot": stamp, "dispatches": [], "missing": missing}
            if dispatch:
                index.update(native_session_id=jobs[0]["sid"], executor=jobs[0]["executor"])
            else:
                index["host"] = _host(bundle, owner, raw)
                if not index["host"]:
                    missing.append("Antigravity")
            if not jobs and missing:
                raise ValueError(localize("此对话暂时没有可导出的记录"))
            summary = ["# " + ("Session review" if en else "会话复盘"), _block(owner)]
            for number, job in enumerate(jobs, 1):
                trace = job["detail"]
                sid = job["sid"]
                parts = [
                    f"{number:03}",
                    job["executor"] or "pending",
                    re.sub(r"[^a-zA-Z0-9_-]", "_", job["id"])[:75],
                ]
                key = "-".join(parts)
                name = f"dispatches/{key}.md"
                model = {**trace, **run_models.labels(job, trace)}
                tokens = model.get("tokens") or {}
                info = dict(
                    dispatch_id=job["id"],
                    parent_dispatch_id=job.get("parent_dispatch_id"),
                    native_session_id=sid or None,
                    executor=job["executor"],
                    status=job["status"],
                    model=model.get("model") or job.get("launch_codex_model"),
                    tokens=tokens,
                    started_ms=job["started"],
                    ended_ms=job.get("ended_ms"),
                    file=name,
                )
                if job["started"] and job.get("ended_ms"):
                    info["duration_s"] = round((job["ended_ms"] - job["started"]) / 1000, 2)
                if trace.get("goal"):
                    info["goal"] = trace["goal"]
                events = trace.get("events", [])
                if (
                    job["executor"] == "codex"
                    and sid
                    and job["started"]
                    and (not events or not job.get("native_turn_id"))
                ):
                    import dispatch_status

                    turn = dispatch_status._codex_turn(
                        dict(
                            job,
                            session_id=sid,
                            native_rollout_path=job.get("native_rollout_path"),
                            native_turn_id=job.get("native_turn_id"),
                        ),
                        job["id"],
                        summary_only=False,
                    )
                    if turn:
                        events = events or turn["events"]
                        job["native_turn_id"] = turn.get("turn_id")
                        info.update(
                            model=turn.get("model") or info["model"], tokens=turn.get("tokens") or tokens
                        )
                        trace.setdefault("final_message", turn.get("final_message"))
                if job.get("native_turn_id"):
                    info["native_turn_id"] = job["native_turn_id"]
                if raw:
                    native_name = f"native/{key}.jsonl"
                    if _native_file(bundle, native_name, job, sid):
                        info["native_log"] = native_name
                    else:
                        missing.append(job["id"])
                title = f"## [{number:03} · {job['executor'] or '—'} · {job['id']}]({name})"
                facts = [job["status"], info.get("model"), sid]
                if info.get("parent_dispatch_id"):
                    facts.append(("Parent " if en else "父单 ") + info["parent_dispatch_id"])
                if "duration_s" in info:
                    facts.append(f"{info['duration_s']} s")
                if "total" in info["tokens"]:
                    facts.append(f"{info['tokens']['total']:,} tokens")
                summary.extend(
                    [title, _block(" · ".join(str(v) for v in facts if v)), _block(job["prompt"][:220])]
                )
                lines = [
                    "# " + job["id"],
                    _block(info),
                    "## Prompt" if en else "## 派单内容",
                    _block(job["prompt"]),
                    "## Execution" if en else "## 执行记录",
                ]
                for event in events:
                    lines.append(_block(event.get("text") if event.get("kind") == "commentary" else event))
                lines.extend(
                    ["## Response" if en else "## 执行答复", _block(trace.get("final_message") or "")]
                )
                bundle.writestr(name, "\n\n".join(lines))
                _jsonl(bundle, "events/" + key + ".jsonl", events)
                index["dispatches"].append(info)
            if missing:
                summary.extend(["## Missing logs" if en else "## 缺少的日志", _block(missing)])
            bundle.writestr("README.md", "\n\n".join(summary))
            bundle.writestr("manifest.json", _format(index))
        # A dispatch ID can itself be "Antigravity". Disambiguate it from a missing host transcript.
        return dict(path=str(path), count=len(jobs), missing=missing, host_included=bool(index.get("host")))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
