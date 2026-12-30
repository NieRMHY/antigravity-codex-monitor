if __name__ == "__main__":
    from pathlib import Path
    import runpy
    runpy.run_path(str(Path(__file__).resolve().with_name("monitor_source.py")))["use_source"]()

from monitor_language import active_language, localize, preferred_language, save_language, use_language
import conversation_delete
import manual_compaction
import codex_context
import routing
import updates
import cli_updates
import dispatch_workspace
import dispatch_log
import history_page
import dsh_control
import workspace_names
import legacy_dispatch
import run_models
from rollout_compat import is_user_context, legacy_item, message_text
from state_payload import _fit_state, history_previews, event_page, turn_text_page, MAX_PAYLOAD_BYTES

import argparse
import hashlib
from urllib.parse import parse_qs, urlsplit
import json
import uuid
import os
import pathlib
import re
import socket
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import cache, lru_cache
from itertools import islice
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple


CODEX_HOME = routing.codex_home()
STATE_DB = CODEX_HOME / "state_missing.sqlite"


def _sqlite_ro_uri(path):
    uri = path.as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri.removeprefix("file://")
    return f"{uri}?mode=ro"


def state_database():
    if STATE_DB.is_file():  # also supports an explicitly selected database
        return STATE_DB
    candidates = ((run_models.signature(p), p) for p in CODEX_HOME.glob("state_*.sqlite"))
    return max(((stamp[1], p) for stamp, p in candidates if stamp), default=(0, STATE_DB))[1]


SESSIONS_DIR = CODEX_HOME / "sessions"
DISPATCH_LOG = CODEX_HOME / "codex-worker-dispatches.json"
DEFAULT_PORT = 18423

_CLIENTS_LOCK = threading.Lock()
_ACTIVE_CLIENTS = 0
_SERVER_REF = None


def clean_path(p):
    if not p:
        return ""
    return str(dispatch_workspace.workspace_path(p)) if os.name == "nt" and str(p).startswith("\\\\?\\") else str(p)


def path_key(p):
    value = os.path.normpath(clean_path(p)) if p else ""
    return value.lower() if os.name == "nt" else value


def _resolve_repo_identity(cwd_str):
    cwd = clean_path(cwd_str)
    if not cwd:
        return "", "", "unknown", False

    directory = pathlib.Path(cwd)
    try:
        if directory.is_dir():
            directory = directory.resolve(strict=True)
            for root in (directory, *directory.parents[:31]):
                marker = root / ".git"
                if marker.is_dir():
                    return path_key(root), clean_path(root), root.name or "unknown", True
                if not marker.is_file():
                    continue
                with marker.open(encoding="utf-8", errors="surrogateescape") as gitfile:
                    line = gitfile.readline()
                gitdir_path = line.removeprefix("gitdir:").strip()
                if not line.startswith("gitdir:") or not gitdir_path:
                    break

                gitdir = (root / gitdir_path).resolve(strict=True)
                if not gitdir.is_dir():
                    break
                commondir = gitdir / "commondir"
                if commondir.is_file():
                    common_path = commondir.read_text(encoding="utf-8", errors="surrogateescape").strip()
                    common_gitdir = (gitdir / common_path).resolve(strict=True)
                    if path_key(common_gitdir.name) == ".git" and common_gitdir.is_dir():
                        root = common_gitdir.parent
                elif (path_key(gitdir.parent.name) == "worktrees"
                      and path_key(gitdir.parent.parent.name) == ".git"):
                    root = gitdir.parent.parent.parent
                return path_key(root), clean_path(root), root.name or "unknown", True
    except (OSError, RuntimeError, ValueError):
        pass

    return path_key(cwd), cwd, pathlib.Path(cwd).name or "unknown", False


def parse_dt(value):
    if not value:
        return None
    try:
        if isinstance(value, (int, float)):
            if value > 1e12:
                value /= 1000.0
            return datetime.fromtimestamp(value, tz=timezone.utc)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def fmt_ts(value):
    dt = parse_dt(value)
    if not dt:
        return "-"
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def to_epoch_ms(value):
    dt = parse_dt(value)
    return int(dt.timestamp() * 1000) if dt else None


def strip_discipline_footer(text):
    marker = "[EXECUTION DISCIPLINE]"
    idx = text.find(marker)
    return text[:idx].strip() if idx != -1 else text.strip()


def existing_rollout(path):
    """Codex keeps the logical .jsonl path in SQLite after cold-file compression."""
    plain = path.with_suffix("") if path.name.endswith(".jsonl.zst") else path
    if plain.is_file() or plain.suffix != ".jsonl":
        return plain
    compressed = plain.with_suffix(".jsonl.zst")
    return compressed if compressed.is_file() else plain


def rollout_files(directory):
    # DirEntry already carries size and write time on Windows. A compressed
    # shadow must not count twice while the original file still exists.
    try:
        with os.scandir(directory) as entries:
            files = {e.name: e for e in entries if e.name.startswith("rollout-")
                     and e.name.endswith((".jsonl", ".jsonl.zst"))}
    except OSError:
        return
    for name, entry in files.items():
        if name.endswith(".zst") and name[:-4] in files:
            continue
        try:
            yield directory / name, entry.stat()
        except OSError:
            continue


def open_rollout(path, *, binary=False):
    if path.name.endswith(".jsonl.zst"):
        if run_models.zstd is None:
            raise OSError("Zstandard support is unavailable")
        if binary:
            return run_models.zstd.open(path, "rb")
        return run_models.zstd.open(path, "rt", encoding="utf-8", errors="replace")
    if binary:
        return path.open("rb")
    return path.open(encoding="utf-8", errors="replace")


def parse_rate_limits(limits, ts):
    if not isinstance(limits, dict):
        return None

    def parse_window(window):
        if not isinstance(window, dict):
            return None
        used = window.get("used_percent")
        if type(used) not in (int, float) or not -float("inf") < used < float("inf"):
            return None
        minutes = window.get("window_minutes")
        resets = window.get("resets_at")
        # Keep Unix epoch zero so the panel can still classify it as expired.
        reset_ms = None
        if type(resets) in (int, float) and -8_640_000_000_000 <= resets <= 8_640_000_000_000:
            reset_ms = int(resets * 1000)
        return {
            "used_percent": used,
            "remaining_percent": float(max(0.0, min(100.0, 100 - used))),
            "window_minutes": minutes if type(minutes) is int and 0 < minutes < 2**53 else None,
            "resets_at_ms": reset_ms,
        }

    primary = parse_window(limits.get("primary"))
    secondary = parse_window(limits.get("secondary"))
    try:
        updated_ms = to_epoch_ms(ts)
    except (OSError, OverflowError, ValueError):
        return None
    if updated_ms is None or not (primary or secondary):
        return None
    limit_id, plan_type = limits.get("limit_id"), limits.get("plan_type")
    return {
        "limit_id": limit_id if isinstance(limit_id, str) and len(limit_id) <= 64 else None,
        "plan_type": (plan_type.strip()[:64] or None) if isinstance(plan_type, str) else None,
        "primary": primary,
        "secondary": secondary,
        "updated_ms": updated_ms,
    }


def newest_quota(*snapshots):
    return max((quota for quota in snapshots if quota), default=None,
               key=lambda quota: (quota["limit_id"] == "codex", quota["updated_ms"]))


_QUOTA_LOCK = threading.Lock()
_QUOTA_FILE_CACHE = OrderedDict()
_QUOTA_FILE_CACHE_MAX = 256
_QUOTA_SCAN_INTERVAL_SEC = 20.0
_QUOTA_CANDIDATE_LIMIT = 32
_QUOTA_HOT_PATH_LIMIT = 16
_QUOTA_CHECKPOINT_BYTES = 128
# Only event_msg/token_count carries rate limits. Match complete native type
# fields at the start, never a nested string. Other layouts take the usual path.
_QUOTA_NOOP = re.compile(
    rb'^\{"timestamp":"[^"\\]{1,48}",(?:"ordinal":\d+,)?"type":(?:'
    rb'"(?!event_msg")[a-z_]+"|"event_msg","payload":\{"type":"(?!token_count")[a-z_]+")')
_QUOTA_STATE = {
    "root": None, "scanned_at": None, "scan": None,
    "quota": None, "source_path": None, "source_stamp": None,
}


class _QuotaFile(NamedTuple):
    stamp: tuple[int, int]
    quota: dict | None
    identity: tuple[int, int] | None
    offset: int | None
    checkpoint: bytes | None


def _quota_root():
    # Call with _QUOTA_LOCK held.
    root = path_key(SESSIONS_DIR)
    if _QUOTA_STATE["root"] != root:
        _QUOTA_FILE_CACHE.clear()
        _QUOTA_STATE.update(root=root, scanned_at=None, scan=None,
                            quota=None, source_path=None, source_stamp=None)
    return root


def _read_rollout_quota(path, stamp, root):
    key = path_key(path)
    with _QUOTA_LOCK:
        if root != _quota_root():
            return None
        cached = _QUOTA_FILE_CACHE.get(key)
        if cached is not None and cached.stamp == stamp:
            _QUOTA_FILE_CACHE.move_to_end(key)
            return cached.quota
    # Reading the summary already visited all token_count records. Reuse
    # that exact generation of a compressed log instead of decompressing it
    # again on the first global poll. Active plain files need append offsets.
    if path.name.endswith(".jsonl.zst"):
        with _rollout_cache_lock:
            entry = _rollout_cache.get((path, True, active_language()))
        if entry and entry.stamp[:2] == stamp:
            quota = json.loads(entry.data)[1]
            with _QUOTA_LOCK:
                if root != _quota_root() or run_models.signature(path) != stamp:
                    return None
                _store_quota_file(key, _QuotaFile(stamp, quota, None, None, None))
            return quota
    quota = identity = offset = checkpoint = None
    try:
        with open_rollout(path, binary=True) as stream:
            if path.suffix == ".jsonl":
                stat = os.fstat(stream.fileno())
                if stat.st_ino:
                    identity = (stat.st_dev, stat.st_ino)
                    offset = 0
                # Plain active rollouts are appended. Verify the previous boundary
                # before resuming, so a rewrite or replacement starts from zero.
                if (cached and identity is not None and cached.identity == identity
                        and cached.offset is not None and stamp[0] > cached.stamp[0]):
                    length = min(cached.offset, _QUOTA_CHECKPOINT_BYTES)
                    stream.seek(cached.offset - length)
                    if hashlib.blake2s(stream.read(length)).digest() == cached.checkpoint:
                        offset, quota = cached.offset, cached.quota
                    else:
                        stream.seek(0)
            for line in stream:
                complete = line.endswith(b"\n")
                if offset is not None and complete:
                    offset += len(line)
                if len(line) > 1024 and _QUOTA_NOOP.match(line):
                    continue
                if b'"token_count"' not in line or b'"rate_limits"' not in line:
                    continue
                try:
                    entry = json.loads(line.decode("utf-8", errors="replace"))
                except ValueError:
                    continue  # The writer may still be appending the last record.
                if isinstance(entry, dict) and entry.get("type") == "event_msg":
                    payload = entry.get("payload")
                    if isinstance(payload, dict) and payload.get("type") == "token_count":
                        latest = newest_quota(parse_rate_limits(payload.get("rate_limits"), entry.get("timestamp")), quota)
                        if not complete and latest is not quota:
                            # Display valid unterminated records, but don't reuse a
                            # checkpoint with a snapshot from an unfinished line.
                            offset = None
                        quota = latest
            if offset is not None:
                length = min(offset, _QUOTA_CHECKPOINT_BYTES)
                stream.seek(offset - length)
                checkpoint = hashlib.blake2s(stream.read(length)).digest()
    except (OSError, EOFError, getattr(run_models.zstd, "ZstdError", OSError)):
        return None
    with _QUOTA_LOCK:
        if root != _quota_root() or run_models.signature(path) != stamp:
            return None
        _store_quota_file(key, _QuotaFile(stamp, quota, identity, offset, checkpoint))
    return quota


def _store_quota_file(key, entry):
    # Caller holds _QUOTA_LOCK and has rechecked both the root and file stamp.
    _QUOTA_FILE_CACHE[key] = entry
    _QUOTA_FILE_CACHE.move_to_end(key)
    while len(_QUOTA_FILE_CACHE) > _QUOTA_FILE_CACHE_MAX:
        _QUOTA_FILE_CACHE.popitem(last=False)


def _commit_quota(quota, path, stamp):
    # Call with _QUOTA_LOCK held, after verifying the signature.
    previous = _QUOTA_STATE["quota"]
    if quota is None or newest_quota(quota, previous) is not quota:
        return
    if previous and newest_quota(previous, quota) is previous:
        # Equal event timestamps across files must not make the winner depend on poll order.
        if (stamp[1], path_key(path)) < (_QUOTA_STATE["source_stamp"][1], path_key(_QUOTA_STATE["source_path"])):
            return
    _QUOTA_STATE.update(quota=quota, source_path=path, source_stamp=stamp)


def remember_codex_quota(quota, path, stamp):
    with _QUOTA_LOCK:
        _quota_root()
        if stamp is not None and run_models.signature(path) == stamp:
            _commit_quota(quota, path, stamp)


def _consider_quota(path, root):
    stamp = run_models.signature(path)
    if stamp is None:
        with _QUOTA_LOCK:
            if root == _quota_root() and run_models.signature(path) is None:
                _QUOTA_FILE_CACHE.pop(path_key(path), None)
        return
    quota = _read_rollout_quota(path, stamp, root)
    if quota is not None:
        with _QUOTA_LOCK:
            if root == _quota_root() and run_models.signature(path) == stamp:
                _commit_quota(quota, path, stamp)


def _recent_quota_candidates(limit=_QUOTA_CANDIDATE_LIMIT):
    indexed = {}
    recent = {}

    def add_candidate(candidates, raw_path):
        path = existing_rollout(pathlib.Path(clean_path(raw_path)))
        stamp = run_models.signature(path)
        if stamp is not None:
            candidates[path_key(path)] = (stamp[1], path)

    state_db = state_database()
    if state_db.is_file():
        try:
            with closing(sqlite3.connect(_sqlite_ro_uri(state_db), uri=True, timeout=0.1)) as con:
                rows = con.execute(
                    "SELECT rollout_path FROM threads WHERE rollout_path IS NOT NULL AND rollout_path != '' "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            for (path,) in rows:
                add_candidate(indexed, path)
        except sqlite3.Error:
            pass

    def date_dirs(directory, digits):
        return sorted((p for p in directory.iterdir()
                       if len(p.name) == digits and p.name.isdigit() and p.is_dir()), reverse=True)

    if SESSIONS_DIR.is_dir():
        try:
            days = (day for year in date_dirs(SESSIONS_DIR, 4) for month in date_dirs(year, 2)
                    for day in date_dirs(month, 2))
            for directory in (*islice(days, 3), SESSIONS_DIR):
                for path in directory.glob("rollout-*.jsonl*"):
                    if path.suffix == ".jsonl" or path.name.endswith(".jsonl.zst"):
                        add_candidate(recent, path)
        except OSError:
            pass
    # Cap the directory scan independently so indexed rollouts from older dates are retained.
    merged = {path_key(path): (mtime, path)
              for mtime, path in sorted(recent.values(), reverse=True)[:limit]}
    merged.update(indexed)
    return [path for _, path in sorted(merged.values(), reverse=True)]


def latest_codex_quota(extra_paths=(), *, force_scan=False):
    with _QUOTA_LOCK:
        root = _quota_root()
        source = _QUOTA_STATE["source_path"]
        source_stamp = _QUOTA_STATE["source_stamp"]

    fallback = []
    if source is not None:
        path = existing_rollout(source)
        stamp = run_models.signature(path)
        source_key = path_key(source)
        replaced = path_key(path) != source_key
        if replaced or stamp != source_stamp:
            quota = _read_rollout_quota(path, stamp, root) if stamp is not None else None
            with _QUOTA_LOCK:
                if (root == _quota_root() and
                        (_QUOTA_STATE["source_path"], _QUOTA_STATE["source_stamp"]) == (source, source_stamp) and
                        run_models.signature(path) == stamp):
                    previous = _QUOTA_STATE["quota"]
                    if stamp is None or replaced:
                        _QUOTA_FILE_CACHE.pop(source_key, None)
                    _QUOTA_STATE.update(quota=quota, source_path=path if quota else None,
                                        source_stamp=stamp if quota else None)
                    if newest_quota(quota, previous) is previous:
                        _QUOTA_STATE["scanned_at"] = None
                        # The file cache bounds recovery. Try its newest observations first.
                        fallback = [pathlib.Path(key) for key, cached in
                                    sorted(_QUOTA_FILE_CACHE.items(), key=lambda item: item[1].stamp[1], reverse=True)
                                    if cached.quota]

    paths = dict.fromkeys(existing_rollout(pathlib.Path(clean_path(raw)))
                          for raw in (*extra_paths, *fallback) if raw)
    for path in paths:
        _consider_quota(path, root)

    now = time.monotonic()
    scan = None
    with _QUOTA_LOCK:
        last = _QUOTA_STATE["scanned_at"]
        if (root == _quota_root() and _QUOTA_STATE["scan"] is None and
                (force_scan or last is None or now - last >= _QUOTA_SCAN_INTERVAL_SEC)):
            scan = object()
            _QUOTA_STATE.update(scan=scan, scanned_at=now)
    if scan is not None:
        try:
            for path in _recent_quota_candidates():
                if path not in paths:
                    _consider_quota(path, root)
        finally:
            with _QUOTA_LOCK:
                if _QUOTA_STATE["scan"] is scan:
                    _QUOTA_STATE["scan"] = None
    with _QUOTA_LOCK:
        return _QUOTA_STATE["quota"] if root == _quota_root() else None


def read_session_header(path):
    stamp = run_models.signature(path)
    if stamp is not None:
        return _session_header(path, stamp)


# On a cold read the wait for hundreds of independent file opens dominates
# decoding. Share one bounded pool across HTTP, MCP and panel discovery. Only
# the file header is read in workers. Ownership and ordering stay on the caller.
_header_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="monitor-header")
_header_lock = threading.Lock()
_header_cache = OrderedDict()


def _with_headers(records):
    """Resolve (record, path, stamp) in input order, including missing files."""
    stream = iter(records)
    while batch := list(islice(stream, 128)):
        pending = []
        inline = []
        with _header_lock:
            for row, path, stamp in batch:
                if stamp is None:
                    pending.append(None)
                    continue
                key = (path, stamp)
                future = _header_cache.get(key)
                if future is None:
                    # A concurrent scan of the same generation joins this read.
                    # Keep a single-file lookup independent of the worker queue.
                    if len(batch) > 1:
                        try:
                            future = _header_pool.submit(_read_header, path, stamp)
                        except RuntimeError:
                            pass  # Thread startup unavailable during shutdown.
                    if future is None:
                        future = Future()
                        inline.append((future, path, stamp))
                    _header_cache[key] = future
                    if len(_header_cache) > 4096:
                        _header_cache.popitem(last=False)
                else:
                    _header_cache.move_to_end(key)
                pending.append(future)
        # No file I/O or waits while holding the cache lock. Resolve all
        # inline work before yielding, even if the consumer stops early.
        for future, path, stamp in inline:
            future.set_result(_read_header(path, stamp))
        for (row, path, stamp), future in zip(batch, pending):
            yield row, path, stamp, future.result() if future is not None else None


def _session_header(path, stamp):
    return next(_with_headers([(None, path, stamp)]))[3]


def _read_header(path, stamp):
    try:
        with open_rollout(path, binary=True) as f:
            line = f.readline().decode("utf-8", errors="replace")
        if not line:
            return None
        obj = json.loads(line)
        if obj.get("type") != "session_meta":
            return None
        pl = obj.get("payload") or {}
        return {
            "session_id": pl.get("id") or pl.get("session_id") or "",
            "source": pl.get("source") or "",
            "cwd": clean_path(pl.get("cwd") or ""),
            "created_at": obj.get("timestamp"),
        }
    except Exception:
        return None


@lru_cache(maxsize=128)
def find_unindexed_rollout(directory, session_id, time_window, owned=False):
    # Native rollout filenames end in the session ID. Cache lookups briefly so
    # polling a selected job without a native session only walks history once.
    if not re.fullmatch(r"[\w-]{1,128}", session_id):
        return None
    for path in directory.glob(f"*/*/*/rollout-*{session_id}.jsonl*"):
        if path.suffix == ".jsonl" or path.name.endswith(".jsonl.zst"):
            actual = existing_rollout(path)
            header = read_session_header(actual)
            if header and header["session_id"] == session_id and (header["source"] == "exec" or owned and header["source"] == "vscode"):
                return actual
    return None


def owned_rollouts(launches):
    paths = {}
    for launch in launches:
        sid = launch.get("registered_sid")
        if routing.is_identity(sid) and (sid not in paths or launch.get("native_rollout_path")):
            paths[sid] = launch.get("native_rollout_path")
    return paths


def collect_exec_threads(limit=30, include_session_ids=(), scan_sessions=True, *, focus_session_id="", owned=None):
    threads, _ = _collect_exec_threads(limit, include_session_ids, scan_sessions, focus_session_id=focus_session_id, owned=owned)
    return threads


def _collect_exec_threads(limit, include_session_ids, scan_sessions=True, *, db_lookahead=0, focus_session_id="", owned=None,
                          retry=True, versions=None, catalog=False):
    if owned is None:
        launches = routing.native_launches("", "", limit)
        for sid in include_session_ids:
            launches.extend(routing.native_launches("", "", 1, session_id=sid))
        owned = owned_rollouts(launches)
    include_session_ids = set(include_session_ids)
    by_sid = {}
    latest_omitted_ms = float("-inf")

    state_db = state_database()
    if state_db.is_file():
        try:
            with closing(sqlite3.connect(_sqlite_ro_uri(state_db), uri=True)) as con:
                con.execute("BEGIN")  # Keep the index snapshot across the global and per-thread queries.
                query = """
                    SELECT id, rollout_path, cwd, created_at, updated_at, model, reasoning_effort, tokens_used, source
                    FROM threads
                """
                db_limit = limit + db_lookahead if limit >= 0 else -1
                rows = [] if not scan_sessions and not limit and not db_lookahead else con.execute(query + " WHERE source = 'exec' ORDER BY updated_at DESC LIMIT ?", (db_limit + 1 if db_limit >= 0 else -1,)).fetchall()
                if db_limit >= 0 and len(rows) > db_limit:
                    omitted_ms = to_epoch_ms(rows.pop()[4])
                    # SQLite's updated_at is stored in whole seconds.
                    latest_omitted_ms = omitted_ms + 999 if omitted_ms is not None else float("inf")
                # For explicit IDs use the primary key. Unary + keeps SQLite
                # from scanning every thread of a given source for each batch.
                if include_session_ids:
                    ids = tuple(include_session_ids)
                    for start in range(0, len(ids), 500):
                        batch = ids[start:start + 500]
                        placeholders = ",".join("?" for _ in batch)
                        rows += con.execute(query + f" WHERE +source = 'exec' AND id IN ({placeholders})", batch).fetchall()
                # The global query stays exec-only. Query a desktop thread only by its owned ID.
                ids = tuple(owned)
                for start in range(0, len(ids), 500):
                    batch = ids[start:start+500]
                    placeholders = ",".join("?" for _ in batch)
                    rows += con.execute(query + f" WHERE +source = 'vscode' AND id IN ({placeholders})", batch).fetchall()
            def indexed_files():
                for row in rows:
                    path = existing_rollout(pathlib.Path(clean_path(row[1]))) if row[1] else None
                    yield row, path, run_models.signature(path) if path else None

            for r, path, stamp, hdr in _with_headers(indexed_files()):
                rp = str(path) if path else ""
                if path:
                    if hdr and (hdr["session_id"] != r[0] or
                                not (hdr["source"] == "exec" or r[0] in owned and hdr["source"] == "vscode")):
                        continue
                    if (r[0] in owned or r[8] == "vscode") and not hdr:
                        continue
                if versions is not None:
                    versions[r[0]] = stamp
                mtime = stamp[1] / 1e9 if stamp else (r[4] or 0)
                by_sid[r[0]] = {
                    "session_id": r[0],
                    "rollout_path": rp,
                    "source": hdr["source"] if hdr else r[8],
                    "cwd": clean_path(r[2]),
                    "created_at": r[3],
                    "updated_at": mtime,
                    "model": r[5] or "",
                    "effort": r[6] or "",
                    "tokens_used": r[7] or 0,
                }
        except sqlite3.OperationalError as exc:
            # The last Codex writer may close its WAL as a panel poll opens it on Windows.
            if retry and str(exc) in ("disk I/O error", "database is locked"):
                time.sleep(.04)
                return _collect_exec_threads(limit, include_session_ids, scan_sessions, db_lookahead=db_lookahead,
                                             focus_session_id=focus_session_id, owned=owned, retry=False,
                                             versions=versions, catalog=catalog)
            if "no such table" not in str(exc) and "no such column" not in str(exc):
                raise

    pending = _preload_archives(by_sid, versions) if catalog and versions else ()
    # Scan recent sessions alongside the database; scan all dates when it is absent.
    now = datetime.now()
    if not scan_sessions:
        day_dirs = []
    elif state_db.is_file() and limit >= 0:
        day_dirs = [SESSIONS_DIR / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}" for day in (now - timedelta(days=delta) for delta in range(3))]
    else:
        day_dirs = [p for p in SESSIONS_DIR.glob("*/*/*") if p.is_dir()]
    def discovered_files():
        for sid, registered_path in owned.items():
            path = existing_rollout(pathlib.Path(registered_path)) if registered_path else None
            if (path is None or not path.is_file()) and sid not in by_sid:
                path = find_unindexed_rollout(SESSIONS_DIR, sid, int(time.monotonic() // 30), owned=True)
            if path:
                hdr = read_session_header(path)
                if hdr and hdr["session_id"] == sid:
                    yield path, None
        if not scan_sessions:
            for sid in sorted(include_session_ids - by_sid.keys() - owned.keys()):
                match = find_unindexed_rollout(SESSIONS_DIR, sid, int(time.monotonic() // 30))
                if match:
                    yield match, None
        for directory in day_dirs:
            yield from rollout_files(directory)
        if focus_session_id and focus_session_id not in by_sid and state_db.is_file() and limit >= 0:
            match = find_unindexed_rollout(SESSIONS_DIR, focus_session_id, int(time.monotonic() // 30))
            if match is not None:
                yield existing_rollout(match), None

    def scanned_files():
        for fp, st in discovered_files():
            try:
                st = st or fp.stat()
            except OSError:
                continue
            yield st, fp, (st.st_size, st.st_mtime_ns)

    for st, fp, stamp, hdr in _with_headers(scanned_files()):
        if not hdr or not (hdr["source"] == "exec" or hdr["source"] == "vscode" and hdr["session_id"] in owned):
            continue
        sid = hdr["session_id"]
        if not sid:
            continue
        if versions is not None and (sid not in by_sid or not by_sid[sid]["rollout_path"]
                                     or by_sid[sid]["rollout_path"] == str(fp)):
            versions[sid] = stamp
        if sid in by_sid:
            by_sid[sid]["updated_at"] = max(by_sid[sid]["updated_at"], st.st_mtime)
            if not by_sid[sid]["rollout_path"]:
                by_sid[sid]["rollout_path"] = str(fp)
        else:
            by_sid[sid] = {
                "session_id": sid,
                "rollout_path": str(fp),
                "source": hdr["source"],
                "cwd": hdr["cwd"],
                "created_at": hdr["created_at"],
                "updated_at": st.st_mtime,
                "model": "",
                "effort": "",
                "tokens_used": 0,
            }

    for future in pending:
        future.result()
    ordered = sorted(by_sid.values(), key=lambda x: float(x.get("updated_at") or 0), reverse=True)
    if limit < 0:
        return ordered, latest_omitted_ms
    overflow = ordered[limit:]
    first_omitted = next((th for th in overflow if th["session_id"] not in include_session_ids), None)
    if first_omitted is not None:
        omitted_ms = to_epoch_ms(first_omitted["updated_at"])
        latest_omitted_ms = max(latest_omitted_ms, omitted_ms if omitted_ms is not None else float("inf"))
    return ordered[:limit] + [th for th in overflow if th["session_id"] in include_session_ids], latest_omitted_ms


def recover_launchers():
    conversation_delete.recover_launcher_cleanup(DISPATCH_LOG)
    rows = dispatch_log.running(DISPATCH_LOG)
    if not rows:
        return
    historical = {}
    old = [row for row in rows if not row.get("run_token") and row.get("dispatch_id")]
    if old:
        with routing.connection() as db:
            if db is not None:
                for row in old:
                    job = db.execute("SELECT status FROM jobs WHERE id=? AND executor='codex'",
                                     (row["dispatch_id"],)).fetchone()
                    if job and job["status"] in ("aborted", "completed", "failed"):
                        historical[dispatch_log.record_key(row)] = job["status"]
    dispatch_log.recover(DISPATCH_LOG, historical=historical)


def load_dispatches():
    return dispatch_workspace.load_codex_dispatches(DISPATCH_LOG)


def _dispatch_log_stat():
    try:
        st = DISPATCH_LOG.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def format_cmd(item):
    parsed = item.get("parsed_cmd")
    if isinstance(parsed, list) and parsed:
        parts = [p.get("cmd", "") for p in parsed if isinstance(p, dict) and p.get("cmd")]
        if parts:
            return " && ".join(parts)
    cmd = item.get("command")
    if isinstance(cmd, list):
        if len(cmd) >= 3 and cmd[1] in ("-Command", "-c"):
            return str(cmd[2])
        return " ".join(str(x) for x in cmd)
    return str(cmd or "")


_SUMMARY_RECORD = re.compile(
    rb'"(?:turn_context|task_started|task_complete|turn_aborted|thread_settings_applied|'
    rb'UserMessage|AgentMessage|session_meta|user_message|agent_message|message|token_count|'
    rb'compacted|context_compacted|ContextCompaction|contextCompaction)"')

# The native writer places the record discriminator before the potentially
# large body. Only skip envelopes whose payload cannot change a turn summary.
# Different field order, legacy records and non-canonical JSON use the
# existing general filter. Avoid matching a quoted fragment inside a message.
_SUMMARY_NOOP = re.compile(
    rb'^\{"timestamp":"[^"\\]{1,48}",(?:"ordinal":\d+,)?"type":(?:'
    rb'"world_state"|"response_item","payload":\{"type":(?:'
    rb'"(?:additional_tools|function_call|function_call_output|local_shell_call|reasoning|custom_tool_call|custom_tool_call_output)"'
    rb'|"message",(?:"id":(?:null|"[^"\\]*"),)?"role":"(?:developer|system)"))')


def rollout_lines(stream, summary_only):
    for raw in stream:
        # Filter once on bytes before decoding large tool outputs and diffs.
        if summary_only and _SUMMARY_NOOP.match(raw):
            continue
        if not summary_only or _SUMMARY_RECORD.search(raw):
            yield raw.decode("utf-8", errors="replace")


class _ParseCheckpoint(NamedTuple):
    offset: int
    head: bytes
    tail: bytes
    state: bytes


class _CachedRollout(NamedTuple):
    stamp: tuple
    data: bytes
    checkpoint: _ParseCheckpoint | None
    preview: bytes | None

    def size(self):
        point = self.checkpoint
        return len(self.data) + len(self.preview or b"") + (len(point.state) + len(point.head) + len(point.tail) if point else 0)


def _boundary(stream, offset):
    # Keep bounded samples of both ends; a truncated/replaced file must start over.
    length = min(512, offset)
    stream.seek(0)
    head = stream.read(length)
    stream.seek(offset - length)
    return head, stream.read(length)


# Cache compact immutable JSON. Panel assembly annotates/mutates turns, so each
# caller needs its own copy. Bound both the bytes and the number of small keys.
_rollout_cache = OrderedDict()
_rollout_cache_size = 0
_rollout_cache_lock = threading.Lock()


class RolloutTurns(list):
    """Turn records with session-level quota, even if the file has zero turns."""
    def __init__(self, turns=(), quota=None):
        super().__init__(turns)
        self.quota = quota
        self.quota_source = None
        self.preview = False


# Share identical reads across panels without holding the cache lock during I/O.
_parse_locks = [threading.Lock() for _ in range(32)]
_summary_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="monitor-summary")
_warm_lock = threading.Lock()
_warm_started = False


def _warm_summaries():
    # Only fill file caches. Never build a panel, publish a quota, recover
    # launchers or cache a decision about who may view a particular turn.
    try:
        # A wall-clock timeout used to expire inside discovery during a
        # launch burst. That pushed *all* decoding onto the first page request.
        # Bound CPU work and file count, excluding scheduling and disk waits.
        deadline = time.thread_time() + 3
        with use_language(active_language()):
            threads = collect_exec_threads(-1)
            for thread in threads[:512]:
                if time.thread_time() >= deadline:
                    return
                if thread["rollout_path"]:
                    parse_rollout(thread["rollout_path"], summary_only=True)
            if threads and time.thread_time() < deadline:
                legacy_dispatch.history()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        # Normal reads retry missing data and retain their usual diagnostics.
        return


def warm_panel_history():
    """Share one bounded read between the panel and the embedded HTTP listener."""
    global _warm_started
    if os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") == "1" or not SESSIONS_DIR.is_dir():
        return
    with _warm_lock:
        if not _warm_started:
            threading.Thread(target=_warm_summaries, name="monitor-history", daemon=True).start()
            _warm_started = True


def warm_http_history():
    # Only the process serving the optional local dashboard schedules this.
    # A first direct request may already have populated the same caches.
    if routing.database().is_file():
        with _rollout_cache_lock:
            if _rollout_cache:
                return
        warm_panel_history()


def _preload_archives(indexed, versions):
    # Start with the largest known archives while discovery checks other logs.
    # Only seed the existing, versioned file cache. Ownership, quota publication
    # and ordering are resolved by the foreground reader as usual.
    candidates = []
    for sid, record in indexed.items():
        stamp = versions.get(sid)
        path = record["rollout_path"]
        if stamp and stamp[0] >= 64 * 1024 and path.endswith(".jsonl.zst"):
            candidates.append((stamp[0], pathlib.Path(path)))
    if not candidates:
        return ()
    language = active_language()

    def read(path):
        with use_language(language):
            parse_rollout(path, summary_only=True)

    pending = []
    for _, path in sorted(candidates, reverse=True)[:128]:
        with _rollout_cache_lock:
            # Don't churn a nearly full cache on a page flip.
            if _rollout_cache_size >= 8 * 1024 * 1024:
                break
            if (path, True, language) in _rollout_cache:
                continue
        try:
            pending.append(_summary_pool.submit(read, path))
        except RuntimeError:
            break
    return pending


def parse_rollout(path_str, *, summary_only=False, preview=False):
    path = existing_rollout(pathlib.Path(path_str))
    key = (path, summary_only, active_language())
    with _parse_locks[hash(key) % len(_parse_locks)]:
        return _read_cached_rollout(path, key, summary_only, preview)


def _read_cached_rollout(path, key, summary_only, preview):
    global _rollout_cache_size
    try:
        st = path.stat()
    except OSError:
        return RolloutTurns()
    stamp = (st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)
    with _rollout_cache_lock:
        cached = _rollout_cache.get(key)
        if cached and cached.stamp == stamp:
            _rollout_cache.move_to_end(key)
    if cached and cached.stamp == stamp:
        light = cached.preview if preview else None
        turns = RolloutTurns(*json.loads(light or cached.data))
        turns.preview = bool(light)
    else:
        point = cached.checkpoint if (cached and st.st_ino and stamp[2:] == cached.stamp[2:]
                                      and stamp[0] > cached.stamp[0]) else None
        try:
            with open_rollout(path, binary=True) as stream:
                reusable = path.suffix == ".jsonl" and bool(st.st_ino)
                if point and _boundary(stream, point.offset) == (point.head, point.tail):
                    stream.seek(point.offset)
                else:
                    point = None
                    if reusable:
                        stream.seek(0)
                turns = _parse_rollout(path, stream, summary_only=summary_only, checkpoint=point, reusable=reusable)
        except (OSError, EOFError, getattr(run_models.zstd, "ZstdError", OSError)):
            return RolloutTurns()
        if (turns or turns.quota) and run_models.signature(path) == stamp[:2]:
            encoded = json.dumps([turns, turns.quota], ensure_ascii=True, separators=(",", ":")).encode("ascii")
            if len(encoded) <= 2 * 1024 * 1024:
                light = None
                if not summary_only and len(encoded) >= 16_384 and all(t["status"] != "running" for t in turns):
                    # Preserve event identities, counts, times and command phases for
                    # merging launcher/worker records; omit large unopened log bodies.
                    records, quota = json.loads(encoded)
                    for record in records:
                        for event in record["events"]:
                            if "output" in event:
                                event["output"] = ""
                            for change in event.get("changes", ()):
                                change["diff"] = ""
                    projected = json.dumps([records, quota], separators=(",", ":")).encode("ascii")
                    if len(projected) < len(encoded) * .8:
                        light = projected
                entry = _CachedRollout(stamp, encoded, turns.checkpoint, light)
                with _rollout_cache_lock:
                    previous = _rollout_cache.pop(key, None)
                    _rollout_cache_size += entry.size() - (previous.size() if previous else 0)
                    _rollout_cache[key] = entry
                    # Hundreds of small summaries fit well inside the byte budget.
                    # A smaller entry cap evicted the next file on every rescan.
                    while len(_rollout_cache) > 2048 or _rollout_cache_size > 12 * 1024 * 1024:
                        _rollout_cache_size -= _rollout_cache.popitem(last=False)[1].size()
        del turns.checkpoint
    turns.quota_source = (path, stamp[:2])
    return turns


def _parse_rollout(path_str, stream, *, summary_only=False, checkpoint=None, reusable=False):
    turns = RolloutTurns()
    current = None
    thread_model = context_model = last_effort = last_cwd = ""
    next_tier = None
    paginated = anonymous_turn = False
    shell_calls = {}
    raw_messages = {}
    if checkpoint:
        (records, turns.quota, thread_model, context_model, last_effort, last_cwd, next_tier,
         paginated, anonymous_turn, shell_calls, raw_messages) = json.loads(checkpoint.state)
        turns.extend(records)
        current = turns[-1] if turns else None

    def ensure_turn(turn_id, ts, *, new=False):
        nonlocal current, next_tier, context_model, anonymous_turn
        if (turn_id and anonymous_turn and current["status"] == "running"
                and not (current["prompt"] or current["final_message"] or current["events"])):
            # The raw user input can precede the first record bearing the real ID.
            messages = raw_messages.pop(current["turn_id"], None)
            if messages:
                raw_messages[turn_id] = messages
            current["turn_id"] = turn_id
            anonymous_turn = False
        if current is None or new or (turn_id and current.get("turn_id") != turn_id):
            if current and current["status"] == "running":
                # Old rollouts can omit task_complete. A later user turn proves
                # the previous turn ended, but does not record its outcome.
                current["status"] = "unverified"
            anonymous_turn = not turn_id
            current = {
                "turn_id": turn_id or f"turn-{len(turns) + 1}",
                "started_at": ts,
                "ended_at": None,
                "status": "running",
                "model": thread_model,
                "effort": last_effort,
                "cwd": last_cwd,
                "prompt": "",
                "final_message": "",
                "events": [],
                "files": [],
                "cmd_count": 0,
                "tokens": None,
            }
            if next_tier:
                current["service_tier"] = next_tier
                next_tier = None
            context_model = ""
            turns.append(current)
        return current

    for raw in rollout_lines(stream, summary_only):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("payload"), dict):
            continue
        t = obj.get("type")
        ts = obj.get("timestamp")
        pl = obj["payload"]

        if t == "compacted":
            if current:
                codex_context.compaction(current, "replaced", to_epoch_ms(ts))
            continue

        if t == "session_meta":
            paginated = pl.get("history_mode") == "paginated"
            continue

        # Early Codex releases had no turn_id, and often did not persist
        # task_started/task_complete. Context and agent messages can repeat inside
        # one turn. A subsequent genuine user input starts the next one.
        if not paginated and t == "event_msg" and pl.get("type") == "user_message":
            text = pl.get("message")
            if (pl.get("kind") in ("environment_context", "user_instructions")
                    or not isinstance(text, str) or is_user_context(text)):
                continue
            if anonymous_turn and not pl.get("turn_id") and current["prompt"]:
                ensure_turn(None, ts, new=True)

        # Legacy files store raw tool calls and their outputs separately. The newer
        # paginated format includes those records too, alongside authoritative items.
        raw_shell = t == "response_item" and pl.get("type") in ("function_call", "local_shell_call", "function_call_output")
        if not paginated and t in ("response_item", "event_msg"):
            if t == "response_item" and pl.get("type") == "message":
                role = pl.get("role")
                if role in ("user", "assistant") and pl.get("phase") != "commentary":
                    text = message_text(pl)
                    if role == "user" and text and not is_user_context(text):
                        previous = raw_messages.get(current["turn_id"], {}) if current else {}
                        boundary = anonymous_turn and (
                            current["status"] != "running" or current["final_message"] or previous.get("assistant"))
                        ensure_turn(None, ts, new=bool(boundary))
                    elif role == "user":
                        continue
                    if text and current:
                        messages = raw_messages.setdefault(current["turn_id"], {})
                        if role == "assistant" or role not in messages:
                            messages[role] = text
                continue
            event = legacy_item(t, pl, shell_calls, summary_only)
            if event is not None:
                t, pl = "event_msg", event

        if t == "turn_context":
            last_effort = pl.get("effort") or last_effort
            last_cwd = clean_path(pl.get("cwd") or last_cwd)
            tid = pl.get("turn_id")
            tr = ensure_turn(tid, ts, new=anonymous_turn and not tid and current["status"] != "running")
            if isinstance(pl.get("model"), str) and pl["model"]:
                context_model = tr["model"] = pl["model"]
            if isinstance(pl.get("service_tier"), str):
                tr["service_tier"] = pl["service_tier"]
            tr["effort"] = last_effort
            tr["cwd"] = last_cwd

        elif t == "event_msg":
            sub = pl.get("type")
            if sub == "task_started":
                tid = (pl.get("turn_attribution") or {}).get("turn_id") or pl.get("turn_id")
                tr = ensure_turn(tid, ts, new=anonymous_turn and not tid and
                                 (current["status"] != "running" or bool(current["prompt"] and current["final_message"])))
                tr["started_at"] = ts
                codex_context.record_usage(tr, None, pl.get("model_context_window"), to_epoch_ms(ts))
            elif sub == "context_compacted" and current:
                codex_context.compaction(current, "legacy", to_epoch_ms(ts))
            elif sub == "thread_settings_applied":
                ts_obj = pl.get("thread_settings") or {}
                model = ts_obj.get("model")
                if isinstance(model, str) and model:
                    thread_model = model
                last_effort = ts_obj.get("reasoning_effort") or last_effort
                tier = ts_obj.get("service_tier")
                if isinstance(tier, str):
                    if current and current["status"] == "running":
                        current["service_tier"] = tier
                    else:
                        next_tier = tier
                if current and current["status"] == "running":
                    if not context_model:
                        current["model"] = thread_model
                    current["effort"] = last_effort
            elif sub in ("item_started", "item_completed"):
                item = pl.get("item") or {}
                if item.get("type") in ("ContextCompaction", "contextCompaction"):
                    if current and (not pl.get("turn_id") or pl.get("turn_id") == current["turn_id"]):
                        codex_context.compaction(current, "started" if sub == "item_started" else "completed",
                                                 to_epoch_ms(ts), item.get("id"))
                    continue
                if sub == "item_started" and (item.get("type") != "CommandExecution" or not item.get("id")):
                    continue
                tr = ensure_turn(pl.get("turn_id"), ts)
                itype = item.get("type")
                if itype == "UserMessage":
                    full = message_text(item)
                    if full and not tr["prompt"]:
                        tr["prompt"] = strip_discipline_footer(full)
                elif itype == "AgentMessage":
                    msg = message_text(item)
                    if msg:
                        if item.get("phase") == "commentary":
                            if summary_only:
                                continue
                            tr["events"].append({
                                "kind": "commentary",
                                "started_ms": to_epoch_ms(ts),
                                "ts": fmt_ts(ts),
                                "text": msg,
                            })
                        else:
                            tr["final_message"] = msg
                elif itype == "CommandExecution":
                    cmd_str = format_cmd(item)
                    dur_obj = item.get("duration") or {}
                    dur_s = None
                    if isinstance(dur_obj, dict) and "secs" in dur_obj:
                        dur_s = round(dur_obj.get("secs", 0) + dur_obj.get("nanos", 0) / 1e9, 2)
                    out = str(item.get("aggregated_output") or "")
                    if len(out) > 4000:
                        out = out[:4000] + "\n... (truncated)"
                    call_id = item.get("id")
                    command = next((e for e in reversed(tr["events"]) if call_id and e.get("call_id") == call_id), None)
                    if raw_shell and command and command.get("phase") != "waiting":
                        continue  # An exec_command_end already supplied the exit status and output.
                    if command is None:
                        command = dict(kind="command", call_id=call_id, is_shell=True, ts=fmt_ts(ts),
                                       started_ms=pl.get("started_at_ms") or to_epoch_ms(ts), cmd=cmd_str)
                        tr["events"].append(command)
                        tr["cmd_count"] += 1
                    code = item.get("exit_code")
                    status = str(item.get("status", "")).lower()
                    phase = ("waiting" if sub == "item_started" else
                             "interrupted" if status in ("cancelled", "interrupted", "aborted") else
                             "error" if status in ("failed", "declined") or code not in (0, None) else "returned")
                    command.update(phase=phase, exit_code=code, duration_s=dur_s, output=out)
                elif itype == "FileChange":
                    if item.get("status") in ("failed", "declined") or item.get("success") is False:
                        reason = localize("文件补丁被拒绝") if item.get("status") == "declined" else localize("文件补丁执行失败")
                        detail = str(item.get("stderr") or "").strip()[:4000]
                        tr["events"].append(dict(kind="commentary", started_ms=to_epoch_ms(ts), ts=fmt_ts(ts),
                                                 text=reason + ("\n" + detail if detail else "")))
                        continue
                    changes = item.get("changes") or {}
                    file_items = []
                    for fpath, meta in changes.items():
                        cpath = clean_path(fpath)
                        kind = meta.get("type", "edit") if isinstance(meta, dict) else "edit"
                        diff = ""
                        move_path = clean_path(meta["move_path"]) if isinstance(meta, dict) and meta.get("move_path") else ""
                        if move_path:
                            kind = "rename"
                        if isinstance(meta, dict):
                            if meta.get("unified_diff"):
                                diff = str(meta["unified_diff"])
                            elif meta.get("content"):
                                raw_lines = str(meta["content"]).splitlines()
                                marker = "-" if kind == "delete" else "+"
                                diff = "\n".join(marker + ln for ln in raw_lines[:180])
                                if len(raw_lines) > 180:
                                    diff += f"\n... (+{len(raw_lines) - 180} more lines)"
                        if len(diff) > 10000:
                            diff = diff[:10000] + "\n... (truncated)"
                        file = {"path": cpath, "kind": kind}
                        if move_path:
                            file["move_path"] = move_path
                        file_items.append(dict(file, diff=diff))
                        existing = next((x for x in tr["files"] if path_key(x["path"]) == path_key(cpath)
                                         and path_key(x.get("move_path", "")) == path_key(move_path)), None)
                        if existing is None:
                            tr["files"].append(file)
                        elif kind == "delete":
                            existing["kind"] = "delete"
                        elif existing["kind"] != "add":
                            existing["kind"] = kind
                    if file_items:
                        tr["events"].append({
                            "kind": "file_change",
                            "started_ms": to_epoch_ms(ts),
                            "ts": fmt_ts(ts),
                            "changes": file_items,
                        })
            elif sub == "token_count":
                turns.quota = newest_quota(parse_rate_limits(pl.get("rate_limits"), ts), turns.quota)
                info = pl.get("info") or {}
                usage = info.get("last_token_usage") or info.get("total_token_usage") or {}
                if current and usage:
                    inp = usage.get("input_tokens", 0) or 0
                    cached = usage.get("cached_input_tokens", 0) or 0
                    out = usage.get("output_tokens", 0) or 0
                    reas = usage.get("reasoning_output_tokens", 0) or 0
                    tot = usage.get("total_tokens")
                    if tot is None and type(usage.get("input_tokens")) is int and type(out) is int:
                        tot = inp + out
                    if info.get("last_token_usage"):
                        codex_context.record_usage(current, tot, info.get("model_context_window"), to_epoch_ms(ts))
                    current["tokens"] = {
                        "scope": "request" if info.get("last_token_usage") else "session",
                        "input": inp,
                        "cached": cached,
                        "output": out,
                        "reasoning": reas,
                        "total": tot if tot is not None else inp + out,
                    }
            elif sub in ("task_complete", "turn_aborted"):
                tid = (pl.get("turn_attribution") or {}).get("turn_id") or pl.get("turn_id")
                tr = ensure_turn(tid, ts)
                tr["ended_at"] = ts
                if sub == "turn_aborted" or pl.get("status") == "aborted":
                    tr["status"] = "aborted"
                elif tr["status"] != "aborted":
                    if pl.get("error") or pl.get("status") in ("error", "failed"):
                        tr["status"] = "failed"
                    elif tr["status"] == "running":
                        tr["status"] = "completed"
                if pl.get("last_agent_message"):
                    tr["final_message"] = pl["last_agent_message"]

    # Capture the parser before applying display fallbacks (such as incomplete
    # command status). A later append can still complete that command or turn.
    turns.checkpoint = None
    if reusable:
        offset = stream.tell()
        head, tail = _boundary(stream, offset)
        if tail.endswith(b"\n"):
            raw_state = json.dumps([turns, turns.quota, thread_model, context_model, last_effort,
                                    last_cwd, next_tier, paginated, anonymous_turn, shell_calls, raw_messages],
                                   separators=(",", ":")).encode("ascii")
            if len(raw_state) <= 2 * 1024 * 1024:
                turns.checkpoint = _ParseCheckpoint(offset, head, tail, raw_state)
        else:
            # Display a valid last record without a newline as before. Resume
            # from the previous complete boundary if the writer adds more bytes.
            turns.checkpoint = checkpoint

    for tr in turns:
        messages = raw_messages.get(tr["turn_id"], {})
        if not tr["prompt"] and messages.get("user"):
            tr["prompt"] = strip_discipline_footer(messages["user"])
        if not tr["final_message"] and messages.get("assistant"):
            tr["final_message"] = messages["assistant"]
        if tr["status"] != "running":
            for event in tr["events"]:
                if event.get("phase") == "waiting":
                    event["phase"] = "interrupted"
        s_dt = parse_dt(tr["started_at"])
        e_dt = parse_dt(tr["ended_at"])
        tr["duration_s"] = round((e_dt - s_dt).total_seconds(), 1) if (s_dt and e_dt) else None
        tr["started_ms"] = to_epoch_ms(tr["started_at"])
        tr["started_fmt"] = fmt_ts(tr["started_at"])
        tr["ended_fmt"] = fmt_ts(tr["ended_at"])
    return turns


def dispatch_windows(dispatches, sessions):
    """Include older and out-of-page dispatches when several runs share one native session."""
    windows = {}
    for dispatch in dispatches:
        did, sid = dispatch.get("dispatch_id"), dispatch.get("session_id")
        if sid not in sessions:
            continue
        session_windows = windows.setdefault(sid, {})
        started = to_epoch_ms(dispatch.get("started_at"))
        ended = to_epoch_ms(dispatch.get("ended_at"))
        if did and started and (ended is not None or dispatch.get("status") == "running"):
            session_windows[did] = (started, ended, strip_discipline_footer(dispatch.get("prompt_preview") or ""))
    active_job_sessions = set()
    last_job_end = {}
    if sessions:
        with routing.connection() as db:
            if db is not None:
                registered = "nullif(native_session_id,'')," if db.execute("PRAGMA user_version").fetchone()[0] >= 9 else ""
                rows = db.execute(f"""SELECT id,started,CASE WHEN status!='running' THEN updated END,substr(prompt,1,4000),
                    coalesce({registered}nullif(json_extract(trace,'$.session_id'),''),nullif(json_extract(trace,'$.resume_session_id'),''),resume) AS sid
                    FROM jobs WHERE executor='codex' AND started IS NOT NULL AND sid IN (SELECT value FROM json_each(?))""",
                    (json.dumps(list(sessions)),))
                for did, started, ended, prompt, sid in rows:
                    windows.setdefault(sid, {})[did] = (started, ended, strip_discipline_footer(prompt))
                    if ended is None:
                        active_job_sessions.add(sid)
                    else:
                        last_job_end[sid] = max(last_job_end.get(sid, 0), ended)
    return windows, active_job_sessions, last_job_end


def matches_preview(prompt, preview):
    return prompt == preview or len(preview) == 4000 and prompt.startswith(preview)


def match_launcher_turn(turns, dispatch, started_ms, claimed, windows, *, completed, scoped):
    """A successful exit belongs to one turn, even when the native session was resumed."""
    sid = dispatch.get("session_id")
    did = dispatch.get("dispatch_id")
    if dispatch.get("native_turn_id"):
        return next((t for t in turns if t["turn_id"] == dispatch["native_turn_id"]), None)
    own_window = windows.get(did)
    if not started_ms and not completed and not windows:
        return turns[-1] if turns else None
    preview = strip_discipline_footer(dispatch.get("prompt_preview") or "")
    end_ms = to_epoch_ms(dispatch.get("ended_at")) if completed else None
    if completed and not (started_ms or preview):
        return None
    candidates = []
    for turn in turns:
        native_start = turn["started_ms"]
        if native_start is None or (sid, turn["turn_id"]) in claimed:
            continue
        if own_window and (native_start < own_window[0] or (own_window[1] is not None and native_start > own_window[1])):
            continue
        if started_ms and (native_start < started_ms - 5000 or (to_epoch_ms(turn["ended_at"]) or started_ms) < started_ms):
            continue
        if end_ms is not None:
            if native_start > end_ms:
                continue
        elif started_ms and native_start - started_ms >= 120_000:
            continue
        candidates.append(turn)
    if preview:
        exact = [t for t in candidates if matches_preview(t["prompt"], preview)]
        if exact or scoped:
            candidates = exact
        elif completed or dispatch.get("from_job"):
            candidates = [t for t in candidates if started_ms and not t["prompt"]]
    if completed or dispatch.get("from_job"):
        turn = candidates[0] if len(candidates) == 1 else None
    else:
        turn = min(candidates, key=lambda t: (abs(t["started_ms"] - started_ms), t["started_ms"] < started_ms), default=None)
    if turn:
        stamp, prompt = turn["started_ms"], turn["prompt"]
        for other, (start, end, other_prompt) in windows.items():
            if other != did and start <= stamp and (end is None or stamp <= end):
                if not prompt or not other_prompt or matches_preview(prompt, other_prompt):
                    return None
    return turn


def dispatch_session_ids(dispatches, session_id, dispatch_id):
    ids = {session_id} if session_id else set()
    if dispatch_id:
        ids.add(dispatch_id)
        ids.update(d["session_id"] for d in dispatches if d.get("dispatch_id") == dispatch_id and d.get("session_id"))
    return ids


_state_reads = {}
_state_reads_lock = threading.Lock()


def build_state(limit=25, include_session_id="", include_dispatch_id="", *, conversation="", query="", selection=None, preview_history=False):
    if selection is not None:
        return _build_state(limit, include_session_id, include_dispatch_id, conversation, query, selection, preview_history)
    key = (CODEX_HOME, active_language(), limit, include_session_id, include_dispatch_id, conversation, query, preview_history)
    with _state_reads_lock:
        owner = key not in _state_reads
        if owner:
            _state_reads[key] = None
        else:
            future = _state_reads[key]
            if future is None:
                future = _state_reads[key] = Future()
    if not owner:
        return json.loads(future.result())
    try:
        state = _build_state(limit, include_session_id, include_dispatch_id, conversation, query, preview_history=preview_history)
    except BaseException as exc:
        with _state_reads_lock:
            waiting = _state_reads.pop(key)
        if waiting is not None:
            waiting.set_exception(exc)
        raise
    with _state_reads_lock:
        waiting = _state_reads.pop(key)
    if waiting is not None:
        # Downstream callers decorate or trim their own snapshot.
        try:
            waiting.set_result(json.dumps(state, separators=(",", ":")))
        except Exception as exc:
            waiting.set_exception(exc)
            raise
    return state


def session_detail(sid, did, executor, conversation="", *, max_bytes=MAX_PAYLOAD_BYTES):
    return _fit_state(_session_snapshot(sid, did, executor, conversation), max_bytes, sid, did)


def _session_snapshot(sid, did, executor, conversation="", *, catalog=False):
    """Hydrate one known row. Do not rebuild either the deck or search results."""
    if not routing.is_identity(sid) or executor not in ("codex", "dsh"):
        raise ValueError("Missing focused session")
    if conversation:
        routing.identity(conversation)
    if did:
        routing.identity(did)
    launches, threads = [], []
    if executor == "codex":
        recent = routing.native_launches(conversation, "", -1, session_id=sid)
        by_id = {d["dispatch_id"]: d for d in recent}
        # Retain the launcher token on active turns, but prefer the native binding.
        for item in _launcher_snapshot(DISPATCH_LOG, _dispatch_log_stat()):
            if (item.get("session_id") == sid or item.get("dispatch_id") in by_id
                    or item.get("dispatch_id") == sid
                    or (did and item.get("dispatch_id") == did and not item.get("session_id"))):
                entry = dict(item)
                native = by_id.get(item.get("dispatch_id"))
                if native:
                    entry.update({k: native[k] for k in ("session_id", "registered_sid", "native_turn_id") if native.get(k)})
                by_id[item.get("dispatch_id")] = entry
        launches = list(by_id.values())
        threads, _ = _collect_exec_threads(0, {sid}, scan_sessions=False, owned=owned_rollouts(recent))
    # A limit of zero asks merge_sessions to read only explicit identifiers and
    # siblings on that native session. Preserve the conversation filter on scoped reads.
    requested = {did or sid}
    if executor == "codex":
        requested.update(d["dispatch_id"] for d in launches if d.get("dispatch_id") and d.get("session_id") == sid)
    state = _build_state(1, sid, did, conversation, "", selection=(threads, requested, launches, 0),
                         detail=not catalog, catalog=catalog)
    if catalog:
        return state
    state["sessions"] = [s for s in state["sessions"] if s["session_id"] == sid
                         and (s.get("executor") or "codex") == executor
                         and (not did or did in s.get("dispatch_ids", []))]
    state["pending_questions"] = []
    state.update(detail_only=True, changed=True)
    return state


def text_snapshot(sid, did, conversation):
    # A DSH job owns its text directly. Native Codex text can differ from the
    # dispatch preview, so match only the requested rollout and its launchers.
    if did:
        with routing.connection() as db:
            if db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                native = "native_session_id" if version >= 9 else "NULL"
                row = db.execute(f"""SELECT executor,conversation,prompt,trace,resume,{native}
                    FROM jobs WHERE id=? AND (started IS NOT NULL
                    OR json_extract(trace,'$.batch_launch') IS NOT NULL)""", (did,)).fetchone()
                if row and conversation and row[1] != conversation:
                    raise ValueError("Wrong conversation")
                if row and row[0] == "dsh":
                    trace = json.loads(row[3])
                    if (routing.continuation_session("dsh", trace, row[5], row[4]) or did) != sid:
                        raise ValueError("Wrong session")
                    return {"sessions": [dict(session_id=sid, turns=[dict(turn_id=did, dispatch_id=did,
                        prompt=row[2], final_message=trace.get("final_message") or "")])]}
    return _session_snapshot(sid, did, "codex", conversation)


def page_stamp(files, changes=None):
    return history_page.source_stamp(files, routing.session_routes.title_stamp(), changes)


def task_page(**options):
    with use_language(active_language()):
        return history_page.read(_build_state, _session_snapshot, **options)


def _build_state(limit, include_session_id, include_dispatch_id, conversation, query, selection=None, preview_history=False, detail=False, catalog=False):
    if not detail:
        routing.reap_interrupted(conversation)
        recover_launchers()
    query = query.strip().casefold()[:240]
    dispatch_stat = _dispatch_log_stat()
    dispatches = list(selection[2]) if selection is not None else load_dispatches()
    # The launcher JSON is a rolling buffer. Keep the durable native ID for older jobs.
    job_limit = -1 if query or catalog else max(limit, 1)
    recent = [] if selection is not None else routing.native_launches(conversation, "", job_limit)
    if include_dispatch_id and selection is None:
        recent += routing.native_launches(conversation, include_dispatch_id, 1)
    if include_session_id and selection is None:
        recent += routing.native_launches(conversation, "", 1, session_id=include_session_id)
    known = {d["dispatch_id"]: d for d in dispatches if d.get("dispatch_id")}
    for record in recent:
        if record["dispatch_id"] not in known:
            known[record["dispatch_id"]] = record
            dispatches.append(record)
        else:
            entry = known[record["dispatch_id"]]
            if record.get("registered_sid") or not entry.get("session_id"):
                entry["session_id"] = record["session_id"]
            if record.get("registered_sid"):
                entry["registered_sid"] = record["registered_sid"]
            if record.get("native_turn_id"):
                entry["native_turn_id"] = record["native_turn_id"]
    target_sids = dispatch_session_ids(dispatches, include_session_id, include_dispatch_id)
    legacy = legacy_dispatch.conversation_launches(conversation) if conversation else None
    if conversation and not detail and (selection is None or not catalog):
        with routing.connection() as db:
            own_ids = {row[0] for row in db.execute("SELECT id FROM jobs WHERE conversation=?", (conversation,))} if db else set()
        own_ids.update(item.dispatch for item in legacy)
        target_sids.update(item.session for item in legacy if item.session)
        target_sids.update(d["session_id"] for d in dispatches if d.get("dispatch_id") in own_ids and d.get("session_id"))
    else:
        own_ids = set()
    if selection is not None:
        threads, latest_omitted_ms = selection[0], selection[3]
    else:
        native_limit = -1 if query else limit
        scoped = bool(conversation) and not any(not item.session for item in legacy)
        if scoped:
            native_limit = 0
        threads, latest_omitted_ms = _collect_exec_threads(native_limit, target_sids, scan_sessions=not scoped, db_lookahead=0 if scoped else 1,
                                                          focus_session_id=include_session_id, owned=owned_rollouts(recent))

    sessions = []
    by_sid = {}
    repo_identity = cache(_resolve_repo_identity)
    # The quota is part of the list, not the detail. Do not open other rollouts
    # while loading a single row, even on a cold cache.
    if not detail:
        latest_codex_quota()

    desktop_sessions = set()
    desktop_jobs = {(d["session_id"], d["dispatch_id"]) for d in dispatches if d.get("registered_sid")}

    def add_rollout_sessions(rollout_threads):
        for th in rollout_threads:
            if th.get("source") == "vscode":
                desktop_sessions.add(th["session_id"])
            if query or catalog:
                turns = parse_rollout(th["rollout_path"], summary_only=True)
            elif preview_history and include_session_id and not include_dispatch_id and th["session_id"] != include_session_id:
                turns = parse_rollout(th["rollout_path"], preview=True)
            else:
                turns = parse_rollout(th["rollout_path"])
            if turns.quota and turns.quota_source:
                remember_codex_quota(turns.quota, *turns.quota_source)
            if not turns:
                continue
            for tr in turns:
                tr["dispatcher_model"] = ""

            model = turns[-1]["model"] if turns else th["model"] or "unknown"
            effort = th["effort"] or next((t["effort"] for t in reversed(turns) if t["effort"]), "")
            project_key, project_root, project, _ = repo_identity(th["cwd"])
            item = {
                "session_id": th["session_id"],
                "dispatch_ids": [],
                "direction": "ag_to_codex",
                "cwd": th["cwd"],
                "project": project,
                "project_key": project_key,
                "project_root": project_root,
                "model": model,
                "effort": effort,
                "updated_fmt": fmt_ts(th["updated_at"]),
                "updated_ms": to_epoch_ms(th["updated_at"]),
                "tokens_used": th["tokens_used"],
                "status": turns[-1]["status"],
                "turns": turns,
            }
            if turns.preview:
                item["history_preview"] = True
            sessions.append(item)
            by_sid[th["session_id"]] = item

    add_rollout_sessions(threads)
    if selection is None and _dispatch_log_stat() != dispatch_stat:
        previous_sids = {d.get("session_id") for d in dispatches}
        fresh = {d["dispatch_id"]: d for d in load_dispatches() if d.get("dispatch_id")}
        dispatches = list((known | fresh).values())
        published_sids = {d["session_id"] for d in dispatches if d.get("session_id")} - previous_sids
        target_sids = dispatch_session_ids(dispatches, include_session_id, include_dispatch_id)
        missing_sids = (target_sids | published_sids) - by_sid.keys()
        if missing_sids:
            if conversation:
                missing_sids.intersection_update(d["session_id"] for d in dispatches
                                                 if d.get("dispatch_id") in own_ids and d.get("session_id"))
            added_threads = collect_exec_threads(limit=0, include_session_ids=missing_sids, scan_sessions=not conversation,
                                                 owned=owned_rollouts(recent) if conversation else None)
            add_rollout_sessions(added_threads)
            threads.extend(added_threads)

    matched_turns = set()
    completed_launchers = []
    pending = []
    restored_projects = set()
    historical_results = {}

    def attach(session, turn, dispatch, status):
        dispatch_id = dispatch.get("dispatch_id") or ""
        turn["direction"] = "ag_to_codex"
        turn["dispatch_id"] = dispatch_id
        if dispatch.get("model"):
            turn["launch_codex_model"] = dispatch["model"]
        if dispatch.get("codex_speed") in routing.CODEX_SPEEDS:
            turn["codex_speed"] = dispatch["codex_speed"]
        turn["dispatcher_model"], turn["dispatcher_effort"] = run_models.split_model(
            dispatch.get("dispatcher_model"), dispatch.get("dispatcher_effort"))
        if dispatch_id and dispatch_id not in session["dispatch_ids"]:
            session["dispatch_ids"].append(dispatch_id)
        if status == "running" and dispatch.get("run_token") and dispatch_log.active(DISPATCH_LOG, dispatch) is True:
            turn["cancel_token"] = dispatch["run_token"]
            turn["worker_running"] = True
        elif (status == "running" and not dispatch.get("run_token") and dispatch.get("session_id")
              and dispatch["session_id"] == session.get("session_id") and turn["status"] in ("completed", "failed", "aborted")):
            historical_results[dispatch_log.record_key(dispatch)] = turn["status"]
        if status in ("aborted", "failed"):
            if turn["status"] != "aborted":
                turn["status"] = status
            ended = dispatch.get("ended_at") or turn.get("ended_at")
            end_ms = to_epoch_ms(ended) or turn.get("last_event_ms") or turn.get("started_ms")
            routing.finish_turn(turn, end_ms, fmt_ts, ended_at=ended)

    dispatches.sort(key=lambda d: to_epoch_ms(d.get("started_at")) or 0, reverse=True)
    windows, active_sessions, last_job_end = dispatch_windows(dispatches, by_sid)
    for d in dispatches:
        status = d.get("status")
        try:
            if status != "aborted" and int(d.get("exit_code") or 0) != 0:
                status = "failed"
        except (TypeError, ValueError):
            pass
        sid = d.get("session_id") or ""
        d_ms = to_epoch_ms(d.get("started_at")) or 0
        session = by_sid.get(sid)
        if session:
            cwd = session["cwd"]
            root = clean_path(d.get("target_root"))
            if root and sid not in restored_projects and (not cwd or not pathlib.Path(cwd).exists()):
                key, project_root, project, is_git_repo = repo_identity(root)
                under_worktrees = pathlib.Path(path_key(cwd)).is_relative_to(path_key(CODEX_HOME / "worktrees"))
                same_name = path_key(pathlib.Path(cwd).name) == path_key(pathlib.Path(root).name)
                if is_git_repo or not cwd or (key != session["project_key"] and (under_worktrees or same_name)):
                    session.update(project_key=key, project_root=project_root, project=project)
                    restored_projects.add(sid)
            rollout_turns = session["turns"]
            completed = status == "completed" and not d.get("from_job")
            turn = match_launcher_turn(rollout_turns, d, d_ms, matched_turns, windows.get(sid, {}),
                                       completed=completed, scoped=bool(conversation))
            if turn is not None and (sid, turn["turn_id"]) not in matched_turns:
                matched_turns.add((sid, turn["turn_id"]))
                attach(session, turn, d, status)
                if completed and turn["status"] in ("running", "unverified"):
                    completed_launchers.append((session, turn, d.get("ended_at")))
                session["status"] = rollout_turns[-1]["status"]
                continue
        if status in ("running", "failed", "aborted") and not d.get("from_job"):
            pending.append((d, status, sid, d_ms))

    # Before thread.started, require a unique new rollout with the dispatch's prompt and project.
    known_sids = {d.get("session_id") for d in dispatches if d.get("session_id")}
    pending_matches = {}
    match_counts = {}
    for index, (d, status, sid, d_ms) in enumerate(pending):
        root = clean_path(d.get("target_root"))
        preview = strip_discipline_footer(d.get("prompt_preview") or "")
        if sid or status != "running" or not (d_ms and root and preview):
            continue
        target_key = repo_identity(root)[0]
        candidates = []
        for session in sessions:
            turn = session["turns"][0]
            if (session["session_id"] not in known_sids and session["project_key"] == target_key
                    and 0 <= (turn["started_ms"] or 0) - d_ms < 120_000
                    and (turn["prompt"] == preview or (len(preview) == 4000 and turn["prompt"].startswith(preview)))):
                candidates.append(session)
                candidate_sid = session["session_id"]
                match_counts[candidate_sid] = match_counts.get(candidate_sid, 0) + 1
        if len(candidates) == 1 and latest_omitted_ms < d_ms:
            pending_matches[index] = candidates[0]

    for index, (d, status, sid, d_ms) in enumerate(pending):
        match = pending_matches.get(index)
        if match and match_counts[match["session_id"]] == 1:
            attach(match, match["turns"][0], d, status)
            continue
        session = by_sid.get(sid)
        cwd = clean_path(d.get("target_root", ""))
        dispatcher_model, dispatcher_effort = run_models.split_model(d.get("dispatcher_model"), d.get("dispatcher_effort"))
        turn = {
            "turn_id": "pending-" + d["dispatch_id"] if session and d.get("dispatch_id") else "pending",
            "dispatch_id": d.get("dispatch_id") or "",
            "started_ms": d_ms,
            "started_fmt": fmt_ts(d.get("started_at")),
            "ended_fmt": "-",
            "duration_s": None,
            "status": status,
            "model": "",
            "launch_codex_model": d.get("model") or None,
            "dispatcher_model": dispatcher_model,
            "dispatcher_effort": dispatcher_effort,
            "effort": d.get("effort") or "",
            "codex_speed": d.get("codex_speed"),
            "cwd": cwd,
            "prompt": strip_discipline_footer(d.get("prompt_preview") or ""),
            "final_message": "",
            "events": [{"kind": "commentary", "ts": fmt_ts(d.get("started_at")), "text": localize("任务已派发，等待 Codex 启动并写入事件流...")}] if status == "running" else [],
            "files": [],
            "cmd_count": 0,
            "tokens": None,
        }
        if status == "running" and d.get("run_token") and dispatch_log.lease_path(DISPATCH_LOG, d):
            turn["cancel_token"] = d["run_token"]
        if d.get("ended_at") and status != "running":
            turn["ended_fmt"] = fmt_ts(d["ended_at"])
        if session:
            turns = session["turns"]
            turns.append(turn)
            turns.sort(key=lambda t: t.get("started_ms") or 0)
            attach(session, turn, d, status)
            if turns[-1] is turn and not (session["status"] == "aborted" and status == "running"):
                session.update(status=status, updated_fmt=turn["started_fmt"], updated_ms=d_ms)
            continue
        project_key, project_root, project, _ = repo_identity(cwd)
        session = {
            "session_id": sid or d.get("dispatch_id") or "pending",
            "dispatch_ids": [d["dispatch_id"]] if d.get("dispatch_id") else [],
            "direction": "ag_to_codex",
            "cwd": cwd,
            "project": project,
            "project_key": project_key,
            "project_root": project_root,
            "model": turn["model"],
            "effort": turn["effort"],
            "updated_fmt": turn["started_fmt"],
            "updated_ms": d_ms,
            "tokens_used": 0,
            "status": status,
            "turns": [turn],
        }
        sessions.insert(0, session)
        if sid:
            by_sid[sid] = session

    if historical_results and not detail:
        dispatch_log.recover(DISPATCH_LOG, historical=historical_results)
    if conversation:
        legacy_dispatch.attach(sessions, legacy)
    requested = ([*selection[1], include_dispatch_id] if selection is not None else (include_session_id, include_dispatch_id))
    routing.merge_sessions(sessions, 0 if selection is not None else job_limit, requested, repo_identity, fmt_ts,
                           conversation, summary_only=bool(query) or catalog, resolve_continuations=not query and not catalog,
                           catalog=catalog, search=bool(query),
                           preview_focus=include_session_id if preview_history and not include_dispatch_id and not query else "")
    # Native terminal events and durable job results take precedence over launcher exits.
    for session, turn, ended_at in completed_launchers:
        if turn["status"] not in ("running", "unverified"):
            continue
        turn["status"] = "completed"
        end_ms = to_epoch_ms(ended_at)
        routing.finish_turn(turn, end_ms, fmt_ts, ended_at=ended_at)
        if turn is session["turns"][-1]:
            session["status"] = "completed"
    if not conversation:
        legacy_dispatch.attach(sessions)
    if catalog or detail:
        sessions = history_page.native_rows(sessions, fmt_ts)
    old_running = {r.get("dispatch_id") for r in dispatches if r.get("status") == "running"
                   and not r.get("from_job") and not r.get("run_token")}
    if old_running:
        with routing.connection() as db:
            if db is not None:
                old_running.difference_update(row[0] for row in db.execute("SELECT id FROM jobs WHERE status='running'"))
    quiet_cutoff = routing.now_ms() - 15 * 60_000
    ended_launchers = {}
    for d in dispatches:
        sid = d.get("session_id")
        if d.get("status") == "running":
            if d.get("run_token") and dispatch_log.active(DISPATCH_LOG, d) is True:
                active_sessions.add(sid)
        else:
            ended_launchers.setdefault(sid, []).append(d)
    visible_sessions = []
    for session in sessions:
        turns = session["turns"]
        sid = session["session_id"]
        for turn in turns:
            turn.setdefault("awaiting_user", False)
            turn.setdefault("pending_questions", [])
            turn.setdefault("latest_question_reply", None)
            turn.setdefault("can_continue", False)
            turn.setdefault("parent_dispatch_id", None)
            turn.setdefault("origin", "agent")
            latest = max(turn.get("last_event_ms") or 0, turn.get("started_ms") or 0, session.get("updated_ms") or 0)
            did = turn.get("dispatch_id")
            stale = did in old_running and latest < quiet_cutoff
            if (turn.get("status") == "running" and "started_at" in turn and did not in old_running
                    and not turn.get("worker_running")
                    and sid not in active_sessions):
                # A fresh independent local turn can start after a prior dispatch exits.
                # An ambiguous ended dispatch is evidence to stop the clock, never to claim the turn.
                start = turn.get("started_ms") or 0
                stale = (last_job_end.get(sid, -1) >= start or latest < quiet_cutoff or any(
                    (to_epoch_ms(d.get("ended_at")) or float("inf")) >= start
                    and (not d.get("prompt_preview") or not turn.get("prompt")
                         or matches_preview(turn["prompt"], strip_discipline_footer(d["prompt_preview"])))
                    for d in ended_launchers.get(sid, ())))
            if turn.get("status") == "running" and stale:
                turn["status"] = "unverified"
                routing.finish_turn(turn, None, fmt_ts)
                if turn is turns[-1]:
                    session["status"] = "unverified"
            turn["direction"] = ("ag_to_" + (turn.get("executor") or "codex")
                                 if turn.get("dispatch_id") or turn.get("conversation_id") else turn.get("direction", "local_codex"))
        if conversation or sid in desktop_sessions:
            owned = [t for t in turns if t.get("conversation_id") and (not conversation or t["conversation_id"] == conversation)
                     and (sid not in desktop_sessions or t.get("native_session_id") == sid or (sid, t.get("dispatch_id")) in desktop_jobs)]
            if not owned:
                continue
            last = owned[-1]
            if len(owned) != len(turns):
                cwd = last.get("cwd") or ""
                key, root, project, _ = repo_identity(cwd)
                stamp = to_epoch_ms(last.get("ended_at")) or last.get("last_event_ms") or last.get("started_ms")
                session.update(cwd=cwd, project_key=key, project_root=root, project=project,
                               tokens_used=0, model=last.get("model", ""), effort=last.get("effort", ""),
                               updated_ms=stamp, updated_fmt=fmt_ts(stamp))
                # Native cumulative usage may also include the removed turns.
                for t in owned:
                    if (t.get("tokens") or {}).get("scope") == "session":
                        t["tokens"] = None
            session.update(turns=owned, conversation_id=last["conversation_id"],
                           status="running" if any(t.get("dsh_external_running") for t in owned) else last["status"],
                           dispatch_ids=[t["dispatch_id"] for t in owned if t.get("dispatch_id")])
        session["direction"] = session["turns"][-1]["direction"]
        if any(t.get("history_preview") for t in session["turns"]):
            for turn in session["turns"]:
                turn.pop("history_preview", None)
            session["history_preview"] = True
        # Preserve the historical conversation on every turn. The current
        # manager is a display key only, never a replacement for a write scope.
        last = session["turns"][-1]
        owner = last.get("session_owner") or last.get("conversation_id") or session.get("conversation_id")
        if owner:
            session["display_owner"] = owner
        session["model"] = next((t.get("model", "") for t in reversed(session["turns"]) if t.get("model")), "")
        visible_sessions.append(session)
    sessions = visible_sessions
    if query:
        workspace_names.apply_titles(sessions, sync=False)
        def matches(s):
            fields = [s.get(k) for k in ("session_id", "project", "display_title", "cwd", "model")]
            fields.extend(t.get(k) for t in s["turns"] for k in ("prompt", "final_message", "dispatch_id", "model", "launch_codex_model"))
            return any(query in str(v).casefold() for v in fields if v)
        if catalog:
            for s in sessions:
                s["_match"] = matches(s)
        else:
            sessions = [s for s in sessions if matches(s)]
    sessions.sort(key=history_page.order)
    visible = sessions if catalog or detail else sessions[:limit]
    for session in (() if catalog or detail else sessions[limit:]):
        if ((include_session_id and session["session_id"] == include_session_id) or
                (include_dispatch_id and (session["session_id"] == include_dispatch_id or
                                          include_dispatch_id in session["dispatch_ids"]))):
            visible.append(session)

    if query and visible and not catalog:
        # Only hydrate command output and diffs for the hits that will be shown.
        sids = {s["session_id"] for s in visible}
        dids = {did for s in visible for did in s["dispatch_ids"]}
        relevant = [d for d in dispatches if d.get("session_id") in sids or d.get("dispatch_id") in dids]
        # The full search can find old, unindexed files outside the normal scan window.
        hits = [thread for thread in threads if thread["session_id"] in sids]
        hydrated = build_state(limit, include_session_id, include_dispatch_id, conversation=conversation,
                               selection=(hits, dids, relevant, latest_omitted_ms), preview_history=preview_history)
        return hydrated
    quota = None if detail else latest_codex_quota()
    workspace_names.apply_titles(visible, sync=not catalog and not detail and os.environ.get("ANTIGRAVITY_MONITOR_VERIFY_READ_ONLY") != "1")
    return {
        "history_version": 3,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "server_time_ms": int(time.time() * 1000),
        "codex_quota": quota,
        "sessions": visible,
        "pending_questions": [] if detail else pending_question_notices(visible, conversation),
    }


def pending_question_notices(sessions, conversation=""):
    notices = []
    for session in sessions:
        for turn in session["turns"]:
            for q in turn.get("pending_questions", []):
                first = q["questions"][0]
                notices.append(dict(conversation_id=turn["conversation_id"], dispatch_id=turn["dispatch_id"],
                    session_id=session["session_id"], executor=turn["executor"], task_title=turn.get("prompt", "")[:120],
                    question_id=q["question_id"], source=q.get("source"), header=first.get("header", ""), question=first.get("question", ""),
                    notification_state=q["notification_state"]))
    visible = {(n["dispatch_id"], n["question_id"]) for n in notices}
    with routing.connection() as db:
        if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 9:
            return notices
        scope = " AND q.conversation_id=?" if conversation else ""
        for row in db.execute("""SELECT q.conversation_id,q.dispatch_id,q.question_id,q.executor,q.source,
                coalesce(j.native_session_id,q.native_session_id,q.dispatch_id) AS session_id,
                substr(j.prompt,1,120) AS task_title,n.state AS notification_state,
                coalesce(json_extract(q.payload_json,'$.questions[0]'),json_extract(q.payload_json,'$[0]')) AS item
                FROM questions q JOIN jobs j ON j.id=q.dispatch_id JOIN question_notifications n
                USING(conversation_id,dispatch_id,question_id) WHERE q.state='open'
                AND q.attempt_id=coalesce(j.attempt_id,'')""" + scope + " ORDER BY q.created_ms,q.rowid",
                (conversation,) if conversation else ()):
            if (row["dispatch_id"], row["question_id"]) not in visible:
                notice = dict(row)
                item = json.loads(notice.pop("item"))
                notices.append(dict(notice, header=item.get("header", ""), question=item.get("question") or item.get("title", "")))
    return notices


def page_history(state, page, limit, session_id="", dispatch_id=""):
    """Keep page membership separate from pinned detail and deck-only items."""
    rows = state["sessions"]
    start = page * limit
    end = start + limit
    visible = rows[start:end]
    state["history_page"] = page
    state["history_more"] = len(rows) > end
    state["history_keys"] = [(r.get("executor") or "codex", r.get("conversation_id") or "", r["session_id"])
                             for r in visible]
    state["history_session_ids"] = [r["session_id"] for r in visible]
    state["sessions"] = visible + [s for i, s in enumerate(rows) if not start <= i < end and
        ((session_id and s["session_id"] == session_id) or (dispatch_id and dispatch_id in s.get("dispatch_ids", ())))]


def add_conversation_tasks(state, conversation, limit, session_id="", dispatch_id="", *, preview_history=False):
    """Keep the history page in its original order and include the current conversation's cards."""
    rows = state["sessions"]
    def key(row):
        return (row.get("executor") or "codex", row.get("conversation_id") or "", row["session_id"])
    history = {key(row) for row in rows}
    if "history_keys" not in state:
        state["history_keys"] = [key(row) for row in rows[:limit]]
        state["history_session_ids"] = [row["session_id"] for row in rows[:limit]]
    scoped = build_state(max(limit, 50), session_id, dispatch_id, conversation=conversation, preview_history=preview_history)
    rows.extend(row for row in scoped["sessions"] if key(row) not in history)
    state["codex_quota"] = scoped["codex_quota"]
    state["pending_questions"] = list({(n["dispatch_id"], n["question_id"]): n for n in
        [*state.get("pending_questions", []), *scoped["pending_questions"]]}.values())


@lru_cache(maxsize=4)
def _launcher_snapshot(path, stamp):
    # Fingerprinting only reads these records. State assembly uses its own copy.
    return dispatch_workspace.load_codex_dispatches(path) if stamp else []


def _related_revisions(db, conversation=""):
    """Changes outside a chat's own job rows that affect its visible controls."""
    if db is None:
        return []
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    versions = []
    if "monitor_receipt_policy" in tables:
        scope = " WHERE j.conversation=?" if conversation else ""
        versions.append([tuple(r) for r in db.execute("SELECT p.dispatch,p.policy FROM monitor_receipt_policy p "
            "JOIN jobs j ON j.id=p.dispatch" + scope + " ORDER BY p.dispatch", (conversation,) if conversation else ())])
    if "event_archives" in tables:
        scope = " WHERE a.owner=?" if conversation else ""
        fields, joins = ["a.id", "a.batch", "a.quiet", "a.last_attempt", "a.attempts"], []
        for table, alias, columns in (("event_terminals", "t", ["t.batch","t.ready"]),
                                      ("event_outbox", "o", ["o.attempted_ms"]),
                                      ("event_confirmations", "c", ["c.id"])):
            if table in tables:
                joins.append(f" LEFT JOIN {table} {alias} ON a.id={alias}.id")
                fields.extend(columns)
        receipts = db.execute("SELECT "+",".join(fields)+" FROM event_archives a"+"".join(joins)
            + scope + " ORDER BY a.id", (conversation,) if conversation else ())
        # Hash only delivery metadata. Never include prompts in the poll key.
        digest = hashlib.sha256()
        for row in receipts:
            digest.update(json.dumps(tuple(row)).encode())
        versions.append(digest.hexdigest())
    if "dispatch_notices" in tables:
        scope = (" WHERE sender IN (SELECT id FROM jobs WHERE conversation=?)"
                 " OR target IN (SELECT id FROM jobs WHERE conversation=?)"
                 " OR child_dispatch_id IN (SELECT id FROM jobs WHERE conversation=?)"
                 " OR delivery IN (SELECT id FROM jobs WHERE conversation=?)") if conversation else ""
        versions.append([tuple(r) for r in db.execute(
            "SELECT state,count(*),max(updated_ms) FROM dispatch_notices"+scope+" GROUP BY state ORDER BY state",
            (conversation,)*4 if conversation else ())])
    if conversation:
        if "workspace_runs" in tables:
            versions.append([tuple(r) for r in db.execute("""SELECT j.id,j.attempt_id,j.workspace_checkout,l.access_mode,
                w.ready FROM resource_leases l JOIN jobs j ON j.id=l.dispatch_id AND j.attempt_id IS l.attempt_id
                LEFT JOIN workspace_runs w ON w.dispatch=j.id AND w.attempt IS j.attempt_id
                WHERE l.kind='workspace' AND j.status='running' AND j.workspace_source IN
                  (SELECT workspace_source FROM jobs WHERE conversation=? AND status='running') ORDER BY j.id""", (conversation,))])
        if "dispatch_children" in tables:
            versions.append(tuple(db.execute("""SELECT count(*),max(activity) FROM dispatch_children
                WHERE dispatch IN (SELECT id FROM jobs WHERE conversation=?)""", (conversation,)).fetchone()))
        # A handover may only append a job in the new owner's conversation.
        versions.append([tuple(r) for r in db.execute("""SELECT id,status,updated,attempt_id FROM jobs
            WHERE conversation!=? AND (executor,native_session_id) IN (
                SELECT executor,native_session_id FROM jobs WHERE conversation=? AND native_session_id IS NOT NULL)
            ORDER BY id""", (conversation,conversation))])
    import dsh_automation
    with dsh_automation.ledger() as ledger:
        # A panel handover can update a Goal or scheduler binding before a
        # replacement dispatch exists. Only include active-profile bindings.
        versions.append(sorted(routing.session_routes.bindings(ledger)))
    return versions


def conversation_fingerprint(conversation, session_id="", dispatch_id=""):
    # Keep global discovery for old records without a known native session.
    routing.reap_interrupted(conversation)
    legacy = legacy_dispatch.conversation_launches(conversation)
    if any(not item.session for item in legacy):
        return compute_fingerprint(session_id, dispatch_id)
    with routing.connection() as db:
        version = db.execute("PRAGMA user_version").fetchone()[0] if db is not None else 0
        if db is not None and version < 9:
            return compute_fingerprint(session_id, dispatch_id)
        related = _related_revisions(db, conversation)
        compact = "json_extract(context_action,'$.state')" if version >= 16 else "NULL"
        rows = db.execute(f"""SELECT id,executor,status,updated,attempt_id,cancel_requested,interaction_revision,
            native_rollout_path,coalesce(native_session_id,json_extract(trace,'$.session_id'),resume),native_turn_id,started,
            {routing.followup_mode_column(db)},{compact},json_extract(trace,'$.activity_revision')
            FROM jobs WHERE conversation=? ORDER BY id""", (conversation,)).fetchall() if db else []
    ids = {r[0] for r in rows} | {item.dispatch for item in legacy}
    sessions = {r[8] for r in rows if r[1] == "codex" and r[8]} | {item.session for item in legacy}
    ledger = _launcher_snapshot(DISPATCH_LOG, _dispatch_log_stat())
    sessions.update(r["session_id"] for r in ledger if r.get("dispatch_id") in ids and r.get("session_id"))
    launches = [r for r in ledger if r.get("dispatch_id") in ids or r.get("session_id") in sessions]
    summaries = workspace_names.summary_db()
    paths = {summaries, summaries.with_name(summaries.name + "-wal"),
             workspace_names.dsh_groups.home() / "storages/workspace.json",
             *run_models.transcript_paths(conversation)}
    registered = set()
    native_paths = {}
    for row in rows:
        if row[1] == "codex" and row[7]:
            path = existing_rollout(pathlib.Path(row[7]))
            paths.add(path)
            native_paths[row[0]] = path
            if path.is_file():
                registered.add(row[8])
        elif row[1] == "dsh" and (row[2] == "running" or row[3] > routing.now_ms() - 30_000):
            paths.update(run_models.dsh_paths(row[8]))
    missing = sessions - registered
    threads = []
    if missing:
        owned = {r[8]: None for r in rows if r[1] == "codex" and r[8] in missing}
        threads = collect_exec_threads(0, missing, scan_sessions=False, owned=owned)
        paths.update(pathlib.Path(th["rollout_path"]) for th in threads if th["rollout_path"])
    ordered = sorted((row for row in rows if row[0] in native_paths),
                     key=lambda row: (row[2] == "running", row[3] or 0), reverse=True)
    quota_paths = dict.fromkeys([
        *(native_paths[row[0]] for row in ordered),
        *(pathlib.Path(th["rollout_path"]) for th in threads if th["rollout_path"]),
    ])
    import dsh_context
    return (int(time.time() // 60), [tuple(row) for row in rows], launches, related,
            dsh_context.fingerprint({r[8] for r in rows if r[1] == "dsh"}),
            [(str(path), run_models.signature(path)) for path in sorted(paths)],
            latest_codex_quota(islice(quota_paths, _QUOTA_HOT_PATH_LIMIT)))


_discovery_lock = threading.Lock()
_discovery_watch = updates.DirectoryChanges()
_discovery = None


def _native_directory(catalog):
    """Reuse only a watched tree with an unchanged index and ownership set."""
    global _discovery
    versions = {}
    if os.name != "nt" or not SESSIONS_DIR.is_dir():
        return _collect_exec_threads(-1, (), versions=versions, catalog=catalog)[0], versions
    owned = owned_rollouts(routing.native_launches("", "", -1))
    def index_key():
        db = state_database()
        return db, run_models.signature(db), run_models.signature(db.with_name(db.name + "-wal"))
    with _discovery_lock:
        quiet = _discovery_watch.quiet(SESSIONS_DIR)
        key = (SESSIONS_DIR, index_key(), owned)
        now = time.monotonic()
        if quiet and not catalog and _discovery and _discovery[0] == key and now < _discovery[1]:
            return _discovery[2:]
        _discovery = None
        rows, _ = _collect_exec_threads(-1, (), versions=versions, catalog=catalog, owned=owned)
        # Index entries outside the watched directory must still be checked.
        if key[1] == index_key() and all(r["rollout_path"] and
                pathlib.Path(r["rollout_path"]).is_relative_to(SESSIONS_DIR) for r in rows):
            _discovery = key, now + 5, rows, versions
        return rows, versions


def compute_fingerprint(include_session_id="", include_dispatch_id="", *, catalog=False):
    # Quiet native sessions can cross the inactivity threshold without another file write.
    import dsh_context
    session_files = {}
    parts = [routing.fingerprint(session_files=session_files), int(time.time() // 60)]
    external = dsh_context.fingerprint()
    projections = {sid: rev for sid, rev, _ in external or ()}
    progress = {}
    live_sessions = set()
    quota_paths = {}
    recover_launchers()
    with routing.connection() as db:
        if db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 9:
            parts.append(_related_revisions(db))
            if (db.execute("PRAGMA user_version").fetchone()[0] == routing.SCHEMA_VERSION and
                    db.execute("SELECT 1 FROM jobs WHERE status='running' AND executor='dsh' LIMIT 1").fetchone()):
                # Only activity within an already bound DSH attempt can use
                # the narrow merge. Changes to other jobs invalidate its base.
                fixed = []
                for row in db.execute("""SELECT id,conversation,executor,status,attempt_id,cancel_requested,
                        interaction_revision,native_session_id,native_turn_id,started,resume,
                        CASE WHEN status='running' THEN json_extract(trace,'$.session_id') END,updated,
                        CASE WHEN status='running' THEN json_extract(trace,'$.activity_revision') END
                        FROM jobs ORDER BY id"""):
                    if row[2] == "dsh" and row[3] == "running" and row[7]:
                        fixed.append(tuple(row[:-2]))
                        live_sessions.add(row[7])
                        progress[row[0]] = (*row[-2:], projections.get(row[7]), session_files.get(row[7]))
                    else:
                        fixed.append(tuple(row))
                parts.append(fixed)
            for (registered,) in db.execute("""SELECT native_rollout_path FROM jobs
                    WHERE executor='codex' AND native_rollout_path IS NOT NULL GROUP BY native_rollout_path
                    ORDER BY MAX(status='running') DESC, MAX(updated) DESC, native_rollout_path"""):
                path = existing_rollout(pathlib.Path(registered))
                if len(quota_paths) < _QUOTA_HOT_PATH_LIMIT:
                    quota_paths[path] = None
    # Keep completed and unrelated sessions in the full invalidation key.
    parts.append({sid: files for sid, files in session_files.items() if sid not in live_sessions})
    parts.append(None if external is None else [
        (sid, None if sid in live_sessions else rev, issue) for sid, rev, issue in external])
    dispatch_stat = _dispatch_log_stat()
    parts.extend((run_models.signature(workspace_names.dsh_groups.home() / "storages/workspace.json"),
                  dispatch_stat))
    # Use the same eligibility rules as the directory, including old unindexed
    # exec logs and explicitly registered desktop sessions. A write to an
    # unrelated desktop log or to its SQLite WAL cannot change the task list.
    threads, versions = _native_directory(catalog)
    ledger = _launcher_snapshot(DISPATCH_LOG, dispatch_stat)
    focus = dispatch_session_ids(ledger, include_session_id, include_dispatch_id)
    native = {}
    for thread in sorted(threads, key=lambda t: t["session_id"]):
        sid = thread["session_id"]
        native[sid] = (thread, versions[sid])
        if sid in focus and thread["rollout_path"] and len(quota_paths) < _QUOTA_HOT_PATH_LIMIT:
            quota_paths[pathlib.Path(thread["rollout_path"])] = None
    # An unbound launcher can match a different session after a new prompt.
    # Re-evaluate all candidates together until the launcher has a native ID.
    pending = any(not d.get("session_id") and d.get("status") == "running" for d in ledger)
    return history_page.GlobalSources(parts, native, latest_codex_quota(quota_paths), pending, progress)



def stop_dispatch(dispatch_id, run_token="", scope="", *, reason=""):
    if not isinstance(dispatch_id, str) or not dispatch_id or not isinstance(run_token, str):
        raise ValueError(localize("请刷新面板后再中止当前任务"))
    import dsh_context
    if run_token.startswith(dsh_context.SCHEDULE_PREFIX):
        return dsh_context.stop_schedule_turn(dispatch_id, run_token, scope)
    note = str(reason or "").strip()[:500] or None
    with routing.connection() as db:
        job = None
        version = 0
        if db is not None:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            column = "attempt_id" if version >= 6 else "NULL"
            job = db.execute(f"""SELECT conversation,executor,status,{column} AS attempt_id,
                json_extract(trace,'$.dsh_control.run_token') AS control FROM jobs WHERE id=?""", (dispatch_id,)).fetchone()
    if job and scope and job["conversation"] != scope:
        raise ValueError(localize("当前范围内找不到这笔正在运行的任务"))
    if job and job["status"] == "pending":
        if not scope and not run_token:
            raise ValueError(localize("请刷新面板后再中止当前任务"))
        routing.cancel_pending(job["conversation"], dispatch_id, reason=note or "", source="panel")
        return {"requested": True, "status": "aborted"}
    if not run_token:
        if not job or not scope:
            raise ValueError(localize("请刷新面板后再中止当前任务"))
        if job["status"] != "running":
            raise ValueError(localize("这笔任务已结束或已重新启动"))
        run_token = job["attempt_id"] or job["control"] or ""
        if not run_token:
            raise ValueError(localize("这笔任务当前没有可确认的本机启动器"))
    attempt = job["attempt_id"] if job else None
    if attempt == run_token:
        with routing.connection(True) as db:
            reason_sql = ",cancel_reason=coalesce(?,cancel_reason)" if version >= 15 else ""
            params = (note, dispatch_id, job["conversation"], run_token) if version >= 15 else (dispatch_id, job["conversation"], run_token)
            changed = db.execute(f"""UPDATE jobs SET cancel_requested=1{reason_sql}
                WHERE id=? AND conversation=? AND attempt_id=? AND status='running' AND cancel_requested=0""",
                params).rowcount
            if not changed:
                # Panel and MCP can race on the same attempt. The worker also
                # observes this durable bit if the first caller loses its reply.
                if db.execute("""SELECT 1 FROM jobs WHERE id=? AND conversation=? AND attempt_id=?
                                  AND status='running' AND cancel_requested=1""",
                              (dispatch_id,job["conversation"],run_token)).fetchone():
                    return {"requested": True}
                raise ValueError(localize("这笔任务已结束或已重新启动"))
            routing.record_stop_request(db, dispatch_id, "panel")
            control = db.execute("SELECT json_extract(trace,'$.dsh_control.run_token') FROM jobs WHERE id=?",
                                 (dispatch_id,)).fetchone()[0]
        if job["executor"] == "codex":
            dispatch_log.request_stop(dispatch_id, path=DISPATCH_LOG, attempt_id=run_token)
        elif control:
            try:
                dsh_control.request_stop(control)
            except (FileNotFoundError, ValueError):
                pass  # Worker released its lease after our durable stop request.
        return {"requested": True}
    # Older workers and standalone launchers have only the supervisor's token.
    if not job and scope:
        snapshot = build_state(1, include_dispatch_id=dispatch_id, conversation=scope)
        if not any(t.get("dispatch_id") == dispatch_id and t.get("cancel_token") == run_token
                   for session in snapshot["sessions"] for t in session["turns"]):
            raise ValueError(localize("当前范围内找不到这笔正在运行的任务"))
    if job and job["executor"] == "dsh":
        if job["status"] != "running" or job["control"] != run_token:
            raise ValueError(localize("这笔任务已结束或已重新启动"))
        if version >= 15:
            with routing.connection(True) as db:
                changed = db.execute("""UPDATE jobs SET cancel_requested=1,cancel_reason=coalesce(?,cancel_reason)
                    WHERE id=? AND status='running' AND cancel_requested=0
                    AND json_extract(trace,'$.dsh_control.run_token')=?""",
                    (note, dispatch_id, run_token)).rowcount
                if not changed:
                    if db.execute("""SELECT 1 FROM jobs WHERE id=? AND status='running' AND cancel_requested=1
                                      AND json_extract(trace,'$.dsh_control.run_token')=?""",
                                  (dispatch_id,run_token)).fetchone():
                        return {"requested": True}
                    raise ValueError(localize("这笔任务已结束或已重新启动"))
                routing.record_stop_request(db, dispatch_id, "panel")
        dsh_control.request_stop(run_token)
    else:
        dispatch_log.request_stop(dispatch_id, run_token, DISPATCH_LOG, attempt_id=attempt)
    return {"requested": True}


class DashboardHandler(BaseHTTPRequestHandler):
    def parse_request(self):
        if not super().parse_request():
            return False
        port = self.server.server_address[1]
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self.send_error(403)
            return False
        return True

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def update_json(self, result, status=None):
        body = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.send_response(status or (400 if "error" in result else 200))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def finish_rejected_upload(self, size):
        # Windows may reset the socket if its receive buffer still contains the rejected body.
        try:
            self.connection.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + 0.5
            while size > 0 and (remaining := deadline - time.monotonic()) > 0:
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(size, 65536))
                if not chunk:
                    break
                size -= len(chunk)
        except OSError:
            pass

    def do_POST(self):
        action = {"/api/session-access":"session-access", "/api/dsh/schedules": "schedules", "/api/language": "language", "/api/conversation/delete": "delete", "/api/dispatch/stop": "stop",
                  "/api/dispatch/recipients": "recipients", "/api/dispatch/continue": "continue", "/api/dispatch/native":"native", "/api/dispatch/steer": "steer",
                  "/api/dispatch/question/reply": "question_reply", "/api/dispatch/compact": "compact",
                  "/api/update/install": "update", "/api/update/cli": "update", "/api/update/dismiss": "update"}.get(self.path)
        if self.path == "/api/dispatch/subagents":
            action = "subagents"
        reply_action = action in ("recipients", "session-access", "continue", "question_reply", "steer", "native", "subagents", "schedules")
        if not action:
            self.send_error(404)
            return
        if (self.headers.get("Origin") != "http://" + self.headers["Host"]
                or self.headers.get("X-Monitor-Action") != action
                or self.headers.get_content_type() != "application/json"):
            if reply_action:
                self.update_json({"error": localize("请求来源、动作或内容类型无效"), "code": "forbidden", "conflicts": []}, 403)
            else:
                self.send_error(403)
            try:
                self.finish_rejected_upload(int(self.headers.get("Content-Length", "0")))
            except ValueError:
                pass
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if reply_action and size > 262144:
                self.update_json({"error": localize("回复请求超过 256 KiB"), "code": "request_too_large", "conflicts": []}, 413)
                self.finish_rejected_upload(size)
                return
            if size <= 0 or (not reply_action and size > 1024):
                raise ValueError(localize("请求大小无效"))
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError(localize("无效的请求"))
            if action == "session-access":
                if self.headers["Host"].split(":")[0] not in ("127.0.0.1","localhost"):
                    raise ValueError("Invalid local address")
                import session_cursor
                result = session_cursor.settings(data)
            elif action == "language":
                result = save_language(data.get("language"))
            elif action == "compact":
                import dsh_context
                handler = dsh_context if data.get("executor")=="dsh" else manual_compaction
                result = handler.request(data.get("conversation_id"), data.get("dispatch_id"),
                    data.get("session_id"), data.get("turn_id"), data.get("action"))
            elif action == "question_reply":
                receipt = routing.submit_question_reply(data.get("conversation_id"), data.get("dispatch_id"),
                    data.get("question_id"), data.get("reply_id"), data.get("answers"), attempt_id=data.get("attempt_id", ""),
                    expected_question_revision=data.get("expected_question_revision"), origin="panel", dsh_approval=True)
                result = {"reply_receipt": receipt, "requested": True}
            elif action == "native":
                initiator = routing.session_routes.web_owner(data)
                with routing.connection() as db:
                    routing.session_routes.check_project(db, initiator, data.get("cwd") or "", require=True)
                result = routing.session_routes.discover(data.get("executor"),data["cwd"],data.get("offset",0),30)
            elif action == "recipients":
                import dsh_receipts
                sender = routing.session_routes.web_owner(data)
                result = {"recipients": dsh_receipts.reply_recipients(sender)}
            elif action == "continue":
                options = dict(ownership=data.get("ownership"),expected_owner_revision=data.get("expected_owner_revision"),
                               origin="panel")
                if data.get("resume_session_id"):
                    initiator = routing.session_routes.web_owner(data)
                    receipt = routing.prepare(initiator, data.get("dispatch_id"), data.get("reply"), "",
                                              resume=data["resume_session_id"], **options)
                else:
                    parent = routing.identity(data.get("parent_dispatch_id"))
                    with routing.connection() as db:
                        owner = db.execute("SELECT conversation FROM jobs WHERE id=?", (parent,)).fetchone() if db else None
                    if not owner:
                        raise ValueError(localize("当前对话找不到该父派单"))
                    initiator = data.get("conversation_id",owner[0])
                    if "receipt_policy" in data or "recipient" in data:
                        import dsh_receipts
                        initiator = routing.session_routes.web_owner(data)
                        fields = {k:v for k,v in data.items() if k not in ("conversation_id","chat_token","origin")}
                        options["alerts"] = dsh_receipts.confirm_reply(initiator, fields)
                    elif initiator != owner[0] or "chat_token" in data:
                        initiator = routing.session_routes.web_owner(data)
                    receipt = routing.continue_dispatch(initiator, parent, data.get("dispatch_id"), data.get("reply"),
                        expected_parent_revision=data.get("expected_parent_revision", ""), **options,
                        effort=data.get("effort"), codex_speed=data.get("codex_speed"), codex_model=data.get("codex_model"),
                        dsh_model=data.get("dsh_model"), dsh_allow_subagents=data.get("dsh_allow_subagents"))
                result = {"dispatch_receipt": receipt, "requested": True}
            elif action == "schedules":
                import dsh_automation
                owner = routing.session_routes.web_owner(data, allow_peer=False)
                if set(data) != {"conversation_id", "chat_token", "data"}:
                    raise ValueError("Invalid schedule request.")
                result = dsh_automation.web_schedules(owner, data["data"])
            elif action == "subagents":
                import dispatch_children
                owner = routing.session_routes.web_owner(data)
                result = dispatch_children.panel(owner, data.get("dispatch_id"), data.get("action"), data.get("data", {}))
            elif action == "steer":
                target = routing.identity(data.get("dispatch_id"))
                with routing.connection() as db:
                    owner = db.execute("SELECT conversation FROM jobs WHERE id=?", (target,)).fetchone() if db else None
                if not owner or data.get("conversation_id", owner[0]) != owner[0]:
                    raise ValueError(localize("当前对话找不到这笔派单，请核对派单编号。"))
                receipt = routing.submit_steer(owner[0], target, data.get("steer_id") or uuid.uuid4().hex,
                    data.get("message"), delivery_mode=data.get("delivery_mode", "steer"),
                    fallback=data.get("fallback", "continue"), origin="panel")
                result = {"steer_receipt": receipt, "requested": True}
            elif action == "stop":
                result = stop_dispatch(data.get("dispatch_id"), data.get("run_token"), "")
            elif action == "delete":
                result = conversation_delete.result(session_id=data.get("session_id"), dispatch_id=data.get("dispatch_id"),
                                                    all_history=True, confirmation=data.get("confirmation", ""))
            elif self.path == "/api/update/cli":
                result = updates.update_result(cli_updates.manage, data.get("action"), data.get("version", ""))
            elif self.path.endswith("/install"):
                result = updates.update_result(updates.monitor.install, data.get("version"))
            else:
                result = updates.update_result(updates.monitor.acknowledge, data.get("from_version"), data.get("to_version"))
        except (OSError, ValueError, sqlite3.Error) as exc:
            result = {"error": str(exc)}
            if reply_action:
                result.update(code=getattr(exc, "code", action + "_failed"), conflicts=getattr(exc, "conflicts", []))
        self.update_json(result)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/api/state":
            with routing.panel_database():
                return self._read_request(url)
        return self._read_request(url)

    def _read_request(self, url):
        if url.path == "/api/health":
            import event_followup
            status = dict(updates.monitor.runtime_state(poll=True))
            status.pop("tool_loading", None)
            self.update_json(dict(ok=not status.get("runtime_error"), pid=os.getpid(), **status,
                                  listener=event_followup.listener_status()))
            return
        if url.path == "/api/goal":
            import event_followup
            params = parse_qs(url.query)
            try:
                self.update_json(event_followup.checkpoint_page(params['conversation_id'][0],
                    params['dispatch_id'][0], int(params.get('before', ['0'])[0])))
            except (KeyError, ValueError):
                self.send_error(400)
            return
        if url.path == "/api/update":
            query = parse_qs(url.query)
            self.update_json(updates.update_result(cli_updates.check, query.get('manual') == ['1'],
                                                   query.get('target', ['both'])[0]))
            return
        if url.path in ("/api/state", "/api/history", "/api/text"):
            opts = parse_qs(url.query, keep_blank_values=True)
            get = lambda key: opts.get(key, [""])[0]
            query = get("query")[:240]
            sid, did = get("session_id")[:128], get("dispatch_id")[:128]
            scope = get("conversation_id") if get("scope") == "current" else ""
            if get("scope") == "current" and not routing.is_identity(scope):
                self.send_error(400)
                return
            if url.path == "/api/state" and get("detail") in ("codex", "dsh"):
                try:
                    data = session_detail(sid, did, get("detail"), conversation=scope)
                except ValueError:
                    self.send_error(400)
                    return
            elif url.path == "/api/text":
                try:
                    data = turn_text_page((text_snapshot(sid, did, scope) if get("field") in ("prompt", "final_message") else
                                           build_state(1, sid, did, conversation=scope)), sid, get("turn_id"), did, get("field"),
                                          get("revision"), int(get("start")), MAX_PAYLOAD_BYTES)
                except ValueError:
                    self.send_error(400)
                    return
            elif url.path == "/api/history":
                try:
                    before = int(get("before"))
                    data = event_page(build_state(1, sid, did, conversation=scope), sid, get("turn_id"), before, MAX_PAYLOAD_BYTES, did)
                except ValueError:
                    self.send_error(400)
                    return
            else:
                # An explicit empty ID selects standalone Codex history.
                selected = opts.get("conversation_id", [None])[0]
                language = preferred_language()
                preview = get("preview") == "1"
                limit = min(200, max(1, int(get("limit")))) if re.fullmatch(r"\d{1,3}", get("limit")) else 25
                page = int(get("page")) if re.fullmatch(r"\d{1,6}", get("page")) else None
                if selected and not routing.is_identity(selected):
                    self.send_error(400)
                    return
                deck_page = int(get("deck_page")) if re.fullmatch(r"\d{1,6}", get("deck_page")) else 0
                revision = get("list_revision")[:32]
                files = (conversation_fingerprint(scope, sid, did) if scope else
                         compute_fingerprint(sid, did, catalog=page is not None and not get("last_fingerprint")))
                changes = {}
                stamp = page_stamp(files, changes)
                fp = hashlib.sha256(json.dumps([language, query, sid, did, selected, preview, limit, page, scope,
                    deck_page, revision, get("focus_executor"), get("focus_owner"), get("anchor"), stamp]).encode()).hexdigest()
                if fp == get("last_fingerprint"):
                    data = {"language": language, "changed": False, "fingerprint": fp, "server_time_ms": routing.now_ms()}
                else:
                    if page is not None:
                        data = task_page(stamp=stamp, changes=changes, conversation=scope, deck=selected, query=query, page=page,
                                         limit=limit, sid=sid, did=did, deck_page=deck_page, list_revision=revision,
                                         focus_executor=get("focus_executor"), focus_owner=get("focus_owner"),
                                         anchor=get("anchor")[:512])
                        selected = data["deck_conversation"]
                    else:
                        data = build_state(limit, sid, did, conversation=scope, query=query, preview_history=preview)
                        if selected is None:
                            initial = build_state(25) if query.strip() else data
                            selected = next((r["conversation_id"] for r in initial["sessions"] if r.get("conversation_id")), "")
                        if selected and (not scope or query):
                            add_conversation_tasks(data, selected, limit, sid, did, preview_history=preview)
                    data.update(language=language, changed=True, fingerprint=fp, history_query=query, conversation_id=selected)
                    data["chat_tokens"] = routing.session_routes.web_chats(data)
                    data["chat_titles"] = routing.session_routes.chat_titles(data)
                    data["history_projects"] = routing.session_routes.history_projects(data)
                    data["supports_session_detail"] = True
                    data["supports_history_previews"] = True
                    if preview and not did and not data.get("supports_task_paging"):
                        history_previews(data, sid)
                    data["runtime"] = updates.monitor.runtime_state(poll=True)
                    data = _fit_state(data, MAX_PAYLOAD_BYTES, sid, did)
                if not data.get("changed"):
                    data["runtime"] = updates.monitor.runtime_state(poll=True)
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        elif self.path == "/":
            body = (pathlib.Path(__file__).parent / "ui" / "app.html").read_bytes()
            warm_panel_history()
            content_type = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), DashboardHandler).serve_forever()
