"""Monitor-owned DSH visible history and native compaction reservations."""

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
import re
import subprocess
import tempfile
import uuid
from functools import lru_cache

import codex_context
import dsh_groups
import dsh_native
import routing
from monitor_language import localize



def _root():
    return dsh_groups.home().resolve() / "antigravity-monitor"


def _index(write=False):
    path = _root() / "projections.sqlite"
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Invalid DSH history path")
    return closing(sqlite3.connect(path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=0.4))


def _id(sid):
    return isinstance(sid, str) and re.fullmatch(r"session-[\w-]{1,128}", sid, re.ASCII)


def _legacy(path):
    if path.is_symlink() or path.resolve() != path:
        return {}
    # Atomic replacement can retain both timestamp and size on Windows.
    data = json.loads(path.read_bytes())
    # v2 previews can be renamed just before a publication transaction rolls
    # back. Only a corresponding committed head makes them visible.
    return {} if isinstance(data,dict) and data.get("version") == 2 else data


def _decode_head(db, sid, raw):
    data = json.loads(raw)
    if data.get("total",0) > len(data["turns"]):
        data["counts"] = dict(db.execute("SELECT anchor,count(*) FROM turns WHERE sid=? GROUP BY anchor", (sid,)))
    return data


@lru_cache(maxsize=48)
def _committed(path, sid, rev):
    with _index() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT snapshot FROM heads WHERE sid=? AND rev=?", (sid,rev)).fetchone()
        if not row:
            return {}
        return _decode_head(db, sid, row[0])


def _issues(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_issues'").fetchone():
        return dict(db.execute("SELECT sid,reason FROM sync_issues"))
    return {}


def catalog_heads(ids):
    """Read committed previews in one transaction. Keep per-owner filtering in live()."""
    ids = sorted({sid for sid in ids if _id(sid)})
    if len(ids) < 2:
        return {}
    heads = {}
    try:
        with _index() as db:
            db.execute("BEGIN")
            issues = _issues(db)
            for start in range(0, len(ids), 300):
                batch = ids[start:start+300]
                slots = ",".join("?" for _ in batch)
                for sid, raw in db.execute(f"""SELECT sid,snapshot FROM heads
                        WHERE sid IN ({slots}) AND NOT EXISTS
                        (SELECT 1 FROM removed WHERE removed.sid=heads.sid)""", batch):
                    data = _decode_head(db, sid, raw)
                    if not data.get("pending_history"):
                        heads[sid] = dict(data, sync_issue=issues[sid]) if issues.get(sid) else data
    except (OSError, ValueError, sqlite3.Error):
        return {}
    # Removed, missing and pending heads use the usual removal and legacy checks.
    return heads


def _snapshot(sid):
    folder = _root()
    if (folder / "projections.sqlite").exists():
        with _index() as db:
            if db.execute("SELECT 1 FROM removed WHERE sid=?", (sid,)).fetchone():
                return {}
            row = db.execute("SELECT rev FROM heads WHERE sid=?", (sid,)).fetchone()
            if row:
                data = _committed(folder, sid, row[0])
                if data.get("pending_history"):
                    # A failed first cold read must not hide a verified older preview.
                    try:
                        old = _legacy(folder / "live" / (sid + ".json"))
                        if isinstance(old,dict) and old.get("conversation") == data["conversation"]:
                            data = old
                    except (OSError, ValueError):
                        pass
                issue = _issues(db).get(sid)
                return dict(data,sync_issue=issue) if issue else data
    return _legacy(folder / "live" / (sid + ".json"))


def fingerprint(ids=None):
    """Include every committed revision even when the original dispatch is long finished."""
    folder = _root()
    snapshot = {}
    issues = {}
    try:
        if (folder / "projections.sqlite").exists():
            with _index() as db:
                snapshot = dict(db.execute("SELECT sid,rev FROM heads"))
                issues = _issues(db)
        if ids is None:
            ids = snapshot.keys() | {p.stem for p in (folder / "live").glob("session-*.json")}
        result = []
        for sid in sorted({s for s in ids if _id(s)}):
            rev = snapshot.get(sid)
            if not rev:
                try:
                    body = _legacy(folder / "live" / (sid + ".json"))
                    rev = hashlib.blake2s(json.dumps(body).encode(), digest_size=12).hexdigest()
                except (OSError, ValueError):
                    continue
            result.append((sid,rev,issues.get(sid)))
        return result
    except (OSError, ValueError, sqlite3.Error):
        return None


def recent_sessions(owner, limit):
    if not (_root() / "projections.sqlite").is_file():
        return set()
    try:
        with _index() as db:
            rows = db.execute("""SELECT sid FROM heads
                WHERE (?='' OR json_extract(snapshot,'$.conversation')=?)
                ORDER BY json_extract(snapshot,'$.turns[#-1].updated') DESC LIMIT ?""", (owner,owner,limit))
            return {sid for (sid,) in rows if _id(sid)}
    except (OSError, ValueError, sqlite3.Error):
        return set()


def _erase(db, sid):
    db.execute("INSERT OR IGNORE INTO removed VALUES(?)", (sid,))
    if sid in _issues(db):
        db.execute("DELETE FROM sync_issues WHERE sid=?", (sid,))
    db.execute("DELETE FROM heads WHERE sid=?", (sid,))
    db.execute("DELETE FROM turns WHERE sid=?", (sid,))
    path = _root() / "live" / (sid + ".json")
    if path.resolve() == path:
        path.unlink(missing_ok=True)


def forget_session(sid):
    if _id(sid) and (_root() / "projections.sqlite").exists():
        with _index(True) as db, db:
            _erase(db, sid)
        _committed.cache_clear()


def forget_owner(owner):
    if not (_root() / "projections.sqlite").exists():
        return
    with _index(True) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for sid, in db.execute("SELECT sid FROM heads WHERE json_extract(snapshot,'$.conversation')=?",
                               (owner,)).fetchall():
            if _id(sid):
                _erase(db, sid)
    _committed.cache_clear()


def live(owner, sid, *, requests=None, heads=None):
    if not _id(sid):
        return {}
    try:
        data = heads[sid] if heads and sid in heads else _snapshot(sid)
        if not isinstance(data, dict):
            return {}
        current = data.get("conversation") == owner
        if not current and not requests:
            return {}
        events = data.get("turns", [])
        if not isinstance(events, list) or not isinstance(data.get("pressure"), (dict, type(None))) or type(data.get("updated",0)) is not int:
            return {}
        visible = []
        own = True
        for entry in events:
            if not isinstance(entry,dict) or any(not isinstance(entry.get(k,""),str) for k in ("request","anchor")):
                own = False
                continue
            if entry.get("owner",data.get("conversation")) != owner:
                continue
            rid = entry.get("request","")
            if requests is not None:
                # The anchor was resolved before the bounded preview window.
                if "anchor" in entry:
                    own = entry["anchor"] in requests if entry["anchor"] else not any(requests)
                if rid.startswith("monitor-") or rid in requests:
                    own = rid in requests
            if (own and type(entry.get("time")) is int and type(entry.get("seq")) is int
                    and type(entry.get("updated",0)) is int
                    and all(isinstance(entry.get(k,""),str) for k in ("prompt","reply","status"))):
                visible.append(dict(entry))
        if not current:
            # Access to an older segment is anchored by this chat's dispatch.
            return dict(conversation=owner, turns=visible, revision=data.get("revision"),
                        counts={k:v for k,v in data.get("counts",{}).items() if k in requests},
                        updated=data.get("updated"))
        return dict(data,turns=visible)
    except (OSError, ValueError, sqlite3.Error):
        return {}


def _token(owner, sid, dispatch, anchor, revision):
    return hashlib.sha256(json.dumps([owner,sid,dispatch,anchor,revision]).encode()).hexdigest()


def history_page(turn, field, revision, start, max_bytes):
    """Return one page of filtered text, rechecking the dispatch segment and version."""
    import state_payload
    invalid = localize("任务文本已更新，请刷新后重试")
    match = re.fullmatch(r"dsh:(latest|[0-9]{1,16})", field)
    if not match or not revision or turn.get("dsh_history") != revision or type(start) is not int or start < 0:
        raise ValueError(invalid)
    owner, sid, did = turn["conversation_id"], turn["native_session_id"], turn["dispatch_id"]
    with routing.connection() as jobs:
        row = jobs and jobs.execute("""SELECT json_extract(trace,'$.dsh_request') FROM jobs
            WHERE executor='dsh' AND id=? AND conversation=? AND native_session_id=?""",(did,owner,sid)).fetchone()
        if not row or not row[0]:
            raise ValueError(invalid)
        anchor = row[0]
    with _index() as db:
        db.execute("BEGIN")
        head = db.execute("""SELECT rev FROM heads WHERE sid=? AND
            (json_extract(snapshot,'$.conversation')=? OR EXISTS(
                SELECT 1 FROM turns WHERE sid=? AND anchor=? AND json_extract(body,'$.owner')=?))""",
                          (sid,owner,sid,anchor,owner)).fetchone()
        if not head or _token(owner,sid,did,anchor,head[0]) != revision:
            raise ValueError(invalid)
        key = (sid,anchor)
        choose = match[1]
        sql = "SELECT body FROM turns WHERE sid=? AND anchor=?"
        if choose == "latest":
            row = db.execute(sql+" ORDER BY seq DESC LIMIT 1",key).fetchone()
        else:
            row = db.execute(sql+" AND seq=?", (*key,int(choose))).fetchone()
        if not row:
            raise ValueError(invalid)
        entry = json.loads(row[0])
        seq = entry["seq"]
        nav = db.execute("""SELECT max(CASE WHEN seq<? THEN seq END),min(CASE WHEN seq>? THEN seq END)
                           FROM turns WHERE sid=? AND anchor=?""",(seq,seq,*key)).fetchone()
        info = {k: entry[k] for k in ("seq","source","scheduled","host","time","status","plan_count") if k in entry}
        # Do not replace the original job reply or deliver a second receipt.
        text = "\n\n".join(entry[k] for k in ("prompt","earlier","reply") if entry.get(k))
        result = dict(entry=info,previous_seq=nav[0],next_seq=nav[1],length=len(text),start=start,
                      text="",next=len(text))
        count = min(4000,(max_bytes-state_payload._payload_size(result)-16)//6)
        if start > len(text) or count < 1:
            raise ValueError(invalid)
        end = min(start+count,len(text))
        result.update(text=text[start:end],next=end if end<len(text) else None)
        return result


def external_boundary(snapshot, row, request_id):
    # Title changes and compaction also increment session.seq. Only a later
    # user turn should re-enable the button after a completed compaction.
    events = snapshot.get("turns")
    if not events or not request_id:
        return None
    entry = events[-1]
    if (entry.get("request") == request_id or entry["time"] < (row["started"] or 0)
            or entry.get("anchor") not in (None, "", request_id)):
        return None
    end = entry.get("end")
    return end + 1 if type(end) is int and end >= entry["seq"] else None


def schedule_only(entry):
    # A user turn can include a reminder too. Only an autonomous schedule
    # can yield to the ordinary continuation's bounded idle wait.
    return entry.get("source") == "schedule" and not entry.get("request")


SCHEDULE_PREFIX = "schedule:"


def _schedule_token(snapshot, owner, sid, dispatch):
    control = snapshot.get("scheduleControl")
    turns = snapshot.get("turns")
    if (snapshot.get("conversation") != owner or snapshot.get("sync_issue") or not turns
            or not isinstance(control, dict) or control.get("role") not in ("desktop", "sdk")
            or not routing.is_identity(control.get("instance"))
            or not isinstance(control.get("key"), str) or not re.fullmatch("[0-9a-f]{64}", control["key"])):
        return None
    tail = turns[-1]
    if tail.get("status") != "running" or not schedule_only(tail) or tail.get("owner", owner) != owner:
        return None
    # Unlike a history revision, this stays stable as the assistant streams.
    binding = [owner, sid, dispatch, tail["seq"], control["role"], control["instance"], control["key"]]
    return SCHEDULE_PREFIX + hashlib.sha256(json.dumps(binding).encode()).hexdigest()


def stop_schedule_turn(dispatch, token, scope):
    """Stop exactly the projected native turn. Never start or switch schedulers."""
    import dsh_automation
    stale = localize("定时轮次已结束或已变化，请刷新面板")
    with routing.connection() as db:
        job = db and db.execute("SELECT * FROM jobs WHERE id=? AND executor='dsh'", (dispatch,)).fetchone()
        if not job or (scope and job["conversation"] != scope) or job["status"] not in ("completed","failed","aborted"):
            raise ValueError(stale)
        owner = job["conversation"]
        sid = routing.continuation_session("dsh", json.loads(job["trace"]),
            job["native_session_id"] if "native_session_id" in job.keys() else None, job["resume"])
        head = sid and routing.native_session_head(db, "dsh", sid)
        if not head or head["id"] != dispatch:
            raise ValueError(stale)
    snapshot = live(owner, sid)
    if _schedule_token(snapshot, owner, sid, dispatch) != token:
        raise ValueError(stale)
    control = snapshot["scheduleControl"]
    host = dsh_native.descriptor() if control["role"] == "desktop" else dsh_automation.sdk_descriptor()
    if (not host or host.get("role") != control["role"] or host.get("instance") != control["instance"]
            or host.get("scheduleStop") != 1):
        raise ValueError(localize("定时任务宿主已变化或不可用，请刷新面板"))
    request = dict(action="stopScheduleTurn", sid=sid, owner=owner, host=host,
                   instance=control["instance"], key=control["key"])
    try:
        rows = list(dsh_native.desktop_rows(request, timeout=5))
    except (ValueError, OSError, KeyError) as exc:
        raise ValueError(localize("未能确认定时轮次中止结果，请刷新面板核对")) from exc
    if (not rows or not rows[-1].get("ok") or
            not any(r.get("type") == "result" and r.get("data") == {"requested": True} for r in rows)):
        raise ValueError(stale)
    return {"requested": True}


def merge(group, sid, traces, *, heads=None):
    did, row, turn = group[-1]
    seen = {traces[did].get("dsh_request") for did, _, _ in group}
    snapshot = live(row["conversation"], sid, requests=seen, heads=heads)
    # A late native receipt may repair a disconnected display, never trigger a second prompt.
    last = traces[did]
    events = snapshot.get("turns", [])
    if snapshot.get("sync_issue"):
        turn["dsh_sync_issue"] = snapshot["sync_issue"]
        turn["dsh_synced_ms"] = snapshot.get("updated")
    action = turn.get("compact_action")
    if action and row["status"] != "running":
        boundary = external_boundary(snapshot, row, last.get("dsh_request"))
        if boundary:
            action["turn_id"] = last["dsh_request"] + "-" + str(boundary)
            previous = json.loads(row["context_action"] or "{}")
            if previous.get("afterSeq") != boundary and action["state"] in ("completed", "failed", "idle"):
                action.update(state="idle", error="")
    anchored = {traces[key].get("dsh_request"): (key, job, item) for key,job,item in group
                if traces[key].get("dsh_request")}
    if snapshot.get("revision"):
        visible = Counter(e.get("anchor") for e in events)
        for rid,(key,job,item) in anchored.items():
            total = snapshot.get("counts",{}).get(rid,visible[rid])
            if total:
                item["dsh_history"] = _token(row["conversation"], sid, key, rid, snapshot["revision"])
            if total > visible[rid]:
                item["dsh_earlier"] = True
    for entry in events:
        if entry.get("request") and entry["request"] in seen:
            if entry.get("scheduled"):
                anchored[entry["request"]][2]["dsh_scheduled"] = True
            if (
                entry["request"] == last.get("dsh_request")
                and last.get("dsh_delivery") not in (None, "finished")
                and row["status"] != "running"
            ):
                turn["dsh_delivery"] = "observed"
                turn["dsh_observed"] = entry
            continue
        # Legacy headless has no rpcId. Only display subsequent native entries.
        parents = [item for item in group if (item[1]["started"] or 0) <= entry["time"]]
        segment = anchored.get(entry.get("anchor"))
        if not parents and not segment:
            continue
        did, parent, target = segment or parents[-1]
        if (
            not entry.get("request")
            and entry["time"] <= parent["updated"]
            and not traces[did].get("dsh_request")
        ):
            continue
        target.setdefault("dsh_external", []).append(entry)
    if events and events[-1].get("status") == "running" and turn.get("status") != "running":
        if not schedule_only(events[-1]):
            turn["can_continue"] = False
        turn.pop("compact_action", None)
        turn["dsh_external_running"] = True
        turn["dsh_external_started_ms"] = events[-1].get("time")
        token = _schedule_token(snapshot, row["conversation"], sid, group[-1][0])
        if token:
            turn["dsh_schedule_token"] = token
    if (
        last.get("dsh_request")
        and last.get("dsh_delivery") in ("opened", "accepted", "prepared")
        and row["status"] != "running"
        and not turn.get("dsh_observed")
    ):
        turn["dsh_delivery"] = "unknown"
        # Never replay automatically. A deliberate new reply still goes through the
        # native busy/lease checks, even if a previous connection lost its receipt.
        turn.pop("compact_action", None)
    if snapshot.get("pressure") and snapshot.get("updated", 0) > (turn.get("dsh_context") or {}).get(
        "updated_ms", 0
    ):
        dsh_native.project(turn, dict(snapshot["pressure"], type="context"), snapshot["updated"])


def fields(target, row, trace):
    for key in ("dsh_agent", "dsh_permission", "dsh_approval_policy", "dsh_delivery", "dsh_context", "transport_kind"):
        if trace.get(key):
            target[key] = trace[key]
    if trace.get("dsh_delivery") == "rejected" or not trace.get("dsh_request") or not trace.get("session_id"):
        return
    item = json.loads(row["context_action"] or "{}")
    if item.get("state") == "running" and routing.now_ms() - item["updated_ms"] > codex_context.ACTION_TTL_MS:
        item = dict(state="failed", error=localize("压缩超时，请刷新会话后重试"))
    target["compact_action"] = dict(
        state=item.get("state", "idle"), turn_id=trace["dsh_request"], error=item.get("error", "")
    )
    if item.get("context"):
        target["dsh_context"] = item["context"]


def reserve(db, did, item):
    db.execute(
        "UPDATE jobs SET context_action=?, updated=? WHERE id=?",
        (json.dumps(item) if item else None, routing.now_ms(), did),
    )


def request(owner, did, sid, tid, action):
    for key in (owner, did, sid, tid):
        routing.identity(key)
    if action not in ("start", "queue", "cancel"):
        raise ValueError("Invalid DSH compaction action")
    with routing.connection(True) as db:
        row = db.execute(
            "SELECT * FROM jobs WHERE conversation=? AND id=? AND executor='dsh' AND native_session_id=?",
            (owner, did, sid),
        ).fetchone()
        head = routing.native_session_head(db, "dsh", sid)
        trace = json.loads(row["trace"]) if row else {}
        expected = trace.get("dsh_request")
        snapshot = live(owner, sid, requests={expected})
        boundary = external_boundary(snapshot, row, expected) if row and action == "start" else None
        if boundary:
            expected += "-" + str(boundary)
        if not row or not head or head["id"] != did or expected != tid:
            raise ValueError(localize("会话已更新，请在最新任务中压缩"))
        previous = json.loads(row["context_action"] or "{}")
        if action == "start" and snapshot.get("turns") and snapshot["turns"][-1].get("status") == "running":
            raise ValueError(localize("当前任务暂时无法压缩，请稍后重试"))
        if action == "cancel":
            if previous.get("state") != "queued":
                raise ValueError(localize("没有可取消的压缩请求"))
            reserve(db, did, None)
            return dict(state="idle")
        if db.execute("SELECT 1 FROM deleting_sessions WHERE executor='dsh' AND native=?", (sid,)).fetchone():
            raise ValueError(localize("正在删除这段原生会话，请等待删除完成"))
        codex_context.require_idle(db, sid, routing.now_ms())
        if previous.get("state") == "completed" and previous.get("afterSeq") == boundary:
            return dict(state="completed")
        if (row["status"] == "running") != (action == "queue") or row["cancel_requested"]:
            raise ValueError(localize("当前任务暂时无法压缩，请稍后重试"))
        item = dict(
            ticket=uuid.uuid4().hex,
            updated_ms=routing.now_ms(),
            state="queued" if action == "queue" else "running",
        )
        if boundary:
            item["afterSeq"] = boundary
        reserve(db, did, item)
    if action == "start":
        return run(did, item["ticket"])
    return dict(state="queued")


def take_queued(db, did, status):
    row = db.execute("SELECT context_action FROM jobs WHERE id=?", (did,)).fetchone()
    item = json.loads(row[0] or "{}")
    if item.get("state") != "queued":
        return
    if status != "completed":
        reserve(db, did, None)
        return
    item.update(state="running", updated_ms=routing.now_ms())
    reserve(db, did, item)
    return item["ticket"]


def run(did, ticket):
    with routing.connection() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=? AND executor='dsh'", (did,)).fetchone()
        item = json.loads(row["context_action"] or "{}") if row else {}
        if item.get("ticket") != ticket or item["state"] != "running":
            return dict(state="idle")
        sid = row["native_session_id"]
        head = routing.native_session_head(db, "dsh", sid)
        trace = json.loads(row["trace"])
    try:
        if row["status"] != "completed" or not head or head["id"] != did or not trace.get("dsh_end_seq"):
            raise ValueError(localize("会话已更新，请在最新任务中压缩"))
        job = dict(row)
        job.update(
            resume=sid,
            cwd=trace["workdir"],
            prompt="",
            dsh_options=dict(native_origin=trace.get("dsh_origin"), group="project"),
        )
        env = routing.codex_environment()
        with tempfile.TemporaryDirectory() as tmp:
            args, body = dsh_native.prepare(job, {}, tmp, env, action="compact")
            data = json.loads(body)
            # prepare() has already checked the latest binding, including a
            # completed migration that supersedes the historical trace.
            data["afterSeq"] = item.get("afterSeq", trace["dsh_end_seq"])
            proc = subprocess.run(
                args,
                cwd=job["cwd"],
                env=env,
                input=json.dumps(data).encode(),
                capture_output=True,
                creationflags=dsh_native.FLAGS,
                timeout=160,
            )
        done = None
        for line in proc.stdout.splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("type") == "error":
                raise ValueError(rec["message"])
            if rec.get("type") == "compacted":
                done = rec
            dsh_native.project(trace, rec, routing.now_ms())
        if not done or proc.returncode:
            raise ValueError(localize("压缩请求失败，请重试"))
        ctx = trace.get("dsh_context") or {}
        if done["changed"]:
            ctx = dict(ctx, updated_ms=routing.now_ms(), compactions=1)
        item.update(
            state="completed" if done["changed"] else "idle",
            context=ctx,
            error="" if done["changed"] else localize("暂无可压缩的历史记录。"),
        )
    except (ValueError, OSError, subprocess.TimeoutExpired, KeyError) as exc:
        item.update(state="failed", error=str(exc)[:500])
    with routing.connection(True) as db:
        db.execute(
            """UPDATE jobs SET context_action=?,updated=? WHERE id=?
            AND json_extract(context_action,'$.ticket')=?""",
            (json.dumps(item), routing.now_ms(), did, ticket),
        )
    return {k: v for k, v in item.items() if k in ("state", "error")}


def schedule_control(owner, dispatch, scope="inspect", *, ids=None, revision="", operation=""):
    """Use a scoped dispatch, never an arbitrary native session or another scheduler."""
    import dsh_automation
    routing.identity(owner)
    routing.identity(dispatch)
    if scope not in ("inspect","schedule_turn","pause_schedules","pause_and_stop"):
        raise ValueError("Invalid schedule operation.")
    if scope != "inspect":
        routing.identity(operation)
        if not isinstance(revision,str) or not re.fullmatch("[0-9a-f]{64}",revision):
            raise ValueError("Read the current schedule control revision first.")
        if (not isinstance(ids,list) or len(ids)>100 or any(not isinstance(k,str) or not 0<len(k)<=256 for k in ids)
                or len(set(ids))!=len(ids) or bool(ids)!=(scope!="schedule_turn")):
            raise ValueError("Specify the exact schedule IDs to pause.")
    with routing.connection() as db:
        job=db and db.execute("""SELECT * FROM jobs WHERE conversation=? AND id=? AND executor='dsh'
            AND status IN ('completed','aborted','failed')""",(owner,dispatch)).fetchone()
        if not job:
            raise ValueError("Select a finished DSH dispatch in this chat.")
        sid=routing.continuation_session("dsh",json.loads(job["trace"]),job["native_session_id"],job["resume"])
        head=sid and routing.native_session_head(db,"dsh",sid)
        if not head or head["id"]!=dispatch:
            raise ValueError("Use the latest dispatch for this session.")
    with dsh_automation.ledger() as db:
        binding=db and db.execute("SELECT host,generation FROM sessions WHERE sid=? AND owner=?",(sid,owner)).fetchone()
    if not binding or binding["host"] not in ("sdk","desktop"):
        raise ValueError("No schedules controlled by this chat.")
    host=dsh_native.descriptor() if binding["host"]=="desktop" else dsh_automation.sdk_descriptor()
    if (not host or host.get("role")!=binding["host"] or host.get("instance")!=binding["generation"]
            or host.get("scheduleControl")!=1):
        raise ValueError("Original scheduler offline or outdated. Refresh the original DSH host.")
    request=dict(action="scheduleControl",scope=scope,owner=owner,dispatch=dispatch,sid=sid,
                 ids=sorted(ids or []),revision=revision,operation=operation,instance=host["instance"],host=host)
    try:
        rows=list(dsh_native.desktop_rows(request,timeout=5 if scope=="inspect" else 15))
    except (OSError,ValueError,RuntimeError) as exc:
        raise ValueError("Schedule result unconfirmed. Check status with the same operation ID.") from exc
    if not rows or not rows[-1].get("ok"):
        error=next((str(r.get("message","")) for r in rows if r.get("type")=="error"),"")
        raise ValueError(error[:240] or "Schedule changed. Refresh before retrying.")
    for row in rows:
        if row.get("type")=="result" and isinstance(row.get("data"),dict):
            return row["data"]
    raise ValueError("Schedule result unavailable.")
