"""Monitor-owned DSH desktop projections and native compaction reservations."""

import json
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


@lru_cache(maxsize=32)
def _load(path, stamp):
    return json.loads(path.read_bytes())


def live(owner, sid, *, requests=None):
    if not re.fullmatch(r"session-[\w-]{1,128}", sid or ""):
        return {}
    p = dsh_groups.home() / "antigravity-monitor/live" / (sid + ".json")
    try:
        data = _load(p, p.stat().st_mtime_ns)
        if not isinstance(data, dict) or data.get("conversation") != owner:
            return {}
        events = data.get("turns", [])
        if not isinstance(events, list) or not all(
            isinstance(e, dict)
            and type(e.get("time")) is int
            and type(e.get("seq")) is int
            and isinstance(e.get("request", ""), str)
            and all(isinstance(e.get(k, ""), str) for k in ("prompt", "reply", "status"))
            for e in events
        ):
            return {}
        if (
            not isinstance(data.get("pressure"), (dict, type(None)))
            or type(data.get("updated", 0)) is not int
        ):
            return {}
        if requests is not None:
            # Native snapshots can span several chats. An external message
            # following another chat's request belongs to that segment too.
            visible = []
            own = True
            for entry in events:
                rid = entry.get("request")
                if rid and (rid.startswith("monitor-") or rid in requests):
                    own = rid in requests
                if own:
                    visible.append(entry)
            return dict(data, turns=visible)
        return data
    except (OSError, ValueError):
        pass
    return {}


def external_boundary(snapshot, row, request_id):
    # Title changes and compaction also increment session.seq. Only a later
    # user turn should re-enable the button after a completed compaction.
    events = snapshot.get("turns")
    if not events or not request_id:
        return None
    entry = events[-1]
    if entry.get("request") == request_id or entry["time"] < (row["started"] or 0):
        return None
    end = entry.get("end")
    return end + 1 if type(end) is int and end >= entry["seq"] else None


def merge(group, sid, traces):
    did, row, turn = group[-1]
    seen = {traces[did].get("dsh_request") for did, _, _ in group}
    snapshot = live(row["conversation"], sid, requests=seen)
    # A late native receipt may repair a disconnected display, never trigger a second prompt.
    last = traces[did]
    events = snapshot.get("turns", [])
    action = turn.get("compact_action")
    if action and row["status"] != "running":
        boundary = external_boundary(snapshot, row, last.get("dsh_request"))
        if boundary:
            action["turn_id"] = last["dsh_request"] + "-" + str(boundary)
            previous = json.loads(row["context_action"] or "{}")
            if previous.get("afterSeq") != boundary and action["state"] in ("completed", "failed", "idle"):
                action.update(state="idle", error="")
    for entry in events:
        if entry.get("request") and entry["request"] in seen:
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
        if not parents:
            continue
        did, parent, target = parents[-1]
        if (
            not entry.get("request")
            and entry["time"] <= parent["updated"]
            and not traces[did].get("dsh_request")
        ):
            continue
        target.setdefault("dsh_external", []).append(entry)
    if events and events[-1].get("status") == "running" and turn.get("dsh_external"):
        turn["can_continue"] = False
        turn.pop("compact_action", None)
        turn["dsh_external_running"] = True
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
    for key in ("dsh_agent", "dsh_permission", "dsh_delivery", "dsh_context", "transport_kind"):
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
