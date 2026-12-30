"""Read one routed dispatch without building the dashboard or returning its event log."""
from monitor_language import localize
import hashlib
import json
from contextlib import nullcontext

import dashboard_server
import routing
import run_models


def _job(conversation, dispatch_id, db=None, *, page=None):
    with (nullcontext(db) if db is not None else routing.connection()) as db:
        if db is not None:
            # Old installations can still have a pre-model-schema job table.
            version = db.execute("PRAGMA user_version").fetchone()[0]
            launch = "launch_codex_model" if version >= 3 else "NULL"
            attempt = "attempt_id" if version >= 6 else "NULL"
            lineage = routing.lineage_columns(version)
            registered = "native_session_id," if version >= 9 else ""
            interaction = "interaction_revision" if version >= 9 else "0"
            native_fields = "native_turn_id,native_rollout_path" if version >= 9 else "NULL AS native_turn_id,NULL AS native_rollout_path"
            page_sql = "substr(json_extract(trace,'$.final_message'),?,?)" if page else "NULL"
            row = db.execute(f"""SELECT executor,status,cwd,resume,started,updated,{native_fields},{lineage},{launch} AS launch_model,
                {attempt} AS attempt_id, json_extract(trace,'$.handoff_from') AS handoff_from,
                json_extract(trace,'$.workdir') AS workdir, json_extract(trace,'$.model') AS trace_model,
                json_extract(trace,'$.model_inherited') AS model_inherited,
                json_extract(trace,'$.goal') AS goal, json_extract(trace,'$.batch_launch') AS launch_state,
                json_extract(trace,'$.transport_kind') AS dsh_transport,
                json_extract(trace,'$.dsh_approval_policy') AS dsh_approval_policy,
                json_extract(trace,'$.dsh_read_only_hint') AS dsh_read_only_hint,
                json_extract(trace,'$.dsh_request') AS dsh_request,
                json_extract(trace,'$.dsh_stop') AS dsh_stop,
                json_extract(trace,'$.dsh_delivery') AS dsh_delivery,
                json_extract(trace,'$.dsh_wait') AS dsh_wait,
                {"cancel_requested" if version >= 6 else "0"} AS stopping,
                coalesce({registered}json_extract(trace,'$.session_id'),'') AS session_id,
                {interaction} AS interaction_revision,
                coalesce(json_extract(trace,'$.worker'), json_extract(trace,'$.launch_pid')) AS pid,
                substr(json_extract(trace,'$.final_message'),1,4001) AS reply,
                length(json_extract(trace,'$.final_message')) AS reply_length, {page_sql} AS reply_page,
                substr(json_extract(trace,'$.error_detail'),1,600) AS error_detail,
                substr(json_extract(trace,'$.events[#-1].text'),1,600) AS last_note,
                json_extract(trace,'$.event_store') AS journal
                FROM jobs WHERE id=? AND conversation=?""", (*(page or ()), dispatch_id, conversation)).fetchone()
            if row:
                job = dict(row)
                job.update(routing.interaction_snapshot(db, dispatch_id, job["attempt_id"], version))
                # An event may sit in the outbox while the host is busy. Never
                # present the grant expiry as a confirmed reply deadline.
                for question in job["pending_questions"]:
                    if question.get("answer_until"):
                        import dsh_approvals
                        if dsh_approvals.awaiting_delivery(db, question["question_id"]):
                            question["answer_grant_expires"] = question.pop("answer_until")
                if job["status"] == "failed" and job["journal"] and not job["error_detail"]:
                    note = db.execute("""SELECT substr(json_extract(event,'$.text'),1,600) FROM job_events
                        WHERE job_id=? AND json_extract(event,'$.kind')='commentary'
                        ORDER BY seq DESC LIMIT 1""", (dispatch_id,)).fetchone()
                    if note:
                        job["last_note"] = note[0]
                return job
    raise ValueError(localize("当前对话找不到这笔派单，请核对派单编号。"))


def _codex_turn(job, dispatch_id, db=None, *, summary_only=True):
    sid = job["session_id"]
    for thread in dashboard_server.collect_exec_threads(0, [sid], scan_sessions=False, owned={sid: job["native_rollout_path"]}):
        if thread["session_id"] != sid or not thread["rollout_path"]:
            continue
        turns = dashboard_server.parse_rollout(thread["rollout_path"], summary_only=summary_only)
        if job["native_turn_id"]:
            return next((t for t in turns if t["turn_id"] == job["native_turn_id"]), None)
        candidates = [t for t in turns if job["started"] <= (t.get("started_ms") or 0) <= job["updated"]
                      and (t["status"] not in ("completed", "aborted", "failed") or t["status"] == job["status"])]
        if not candidates:
            return None
        with (nullcontext(db) if db is not None else routing.connection()) as db:
            row = db.execute("SELECT prompt FROM jobs WHERE id=? AND started=?", (dispatch_id, job["started"])).fetchone() if db else None
            if not row:
                return None
            prompt = dashboard_server.strip_discipline_footer(row[0])
            matches = [t for t in candidates if not t["prompt"] or t["prompt"] == prompt]
            if len(matches) != 1:
                return None
            turn = matches[0]
            # Two workers can resume the same native session at once. A timestamp
            # alone (or an identical prompt) cannot attribute this turn to either one.
            registered = " OR native_session_id=:sid" if db.execute("PRAGMA user_version").fetchone()[0] >= 9 else ""
            peers = db.execute(f"""SELECT prompt FROM jobs WHERE id<>:dispatch AND executor='codex'
                AND started<=:start AND (updated>=:start OR status='running')
                AND (resume=:sid OR json_extract(trace,'$.session_id')=:sid{registered})""",
                {"dispatch": dispatch_id, "start": turn["started_ms"], "sid": sid})
            if any(not turn["prompt"] or dashboard_server.strip_discipline_footer(peer[0]) == prompt for peer in peers):
                return None
            return turn


def full_final_message(conversation, dispatch_id, *, db=None):
    routing.identity(conversation)
    routing.identity(dispatch_id)
    with (nullcontext(db) if db is not None else routing.connection()) as connection:
        row = (connection.execute("SELECT json_extract(trace,'$.final_message') FROM jobs WHERE id=? AND conversation=?",
                                  (dispatch_id, conversation)).fetchone() if connection is not None else None)
    if not row:
        raise ValueError(localize("当前对话找不到这笔派单，请核对派单编号。"))
    if row[0]:
        return str(row[0])
    job = _job(conversation, dispatch_id, db)
    if job["executor"] == "codex" and job["status"] in ("completed", "aborted", "failed") and job["session_id"] and job["started"]:
        turn = _codex_turn(job, dispatch_id, db)
        return (turn or {}).get("final_message") or ""
    return ""


def summary(conversation, dispatch_id, *, db=None, reconcile=True, final_message_offset=None, final_message_limit=None):
    routing.identity(conversation)
    routing.identity(dispatch_id)
    paged = final_message_offset is not None or final_message_limit is not None
    final_message_offset = 0 if final_message_offset is None else final_message_offset
    final_message_limit = 4000 if final_message_limit is None else final_message_limit
    if type(final_message_offset) is not int or final_message_offset < 0:
        raise ValueError("final_message_offset must be a non-negative integer")
    if type(final_message_limit) is not int or not 1 <= final_message_limit <= 16000:
        raise ValueError("final_message_limit must be an integer between 1 and 16000")
    # SQLite uses signed 64-bit indices. An offset beyond that is beyond any stored text.
    page = (min(final_message_offset + 1, (1 << 63) - 1), final_message_limit) if paged else None
    job = _job(conversation, dispatch_id, db, page=page)
    if db is None and reconcile and job["status"] == "running" and routing.now_ms() - job["updated"] > 15000:
        routing.reap_interrupted()
        job = _job(conversation, dispatch_id, page=page)
    terminal = job["status"] in ("completed", "aborted", "failed")
    model = job["trace_model"] if job["executor"] == "dsh" else None
    source = ("inherited" if job["model_inherited"] else "recorded") if model else None
    reply = job["reply"] or ""
    if terminal and job["session_id"] and job["started"]:
        if job["executor"] == "codex":
            turn = _codex_turn(job, dispatch_id, db)
            if turn:
                model = turn.get("model") or None
                source = "recorded" if model else None
                reply = reply or turn.get("final_message") or ""
        elif job["executor"] == "dsh" and not model:
            details = run_models.dsh_details(job, {"session_id": job["session_id"]})
            model = details[0] or None
            source = ("inherited" if details[4] else "recorded") if model else None
    if not model and job["launch_model"] and job["executor"] == "codex":
        model, source = job["launch_model"], "launch"
    native = job["session_id"] or None
    if not native and terminal and job["resume"] and routing.is_identity(job["resume"]):
        if not (job["executor"] == "dsh" and job["handoff_from"] == job["resume"]):
            native = job["resume"]
    result = dict(dispatch_id=dispatch_id, conversation_id=conversation, status=job["status"], executor=job["executor"],
                  parent_dispatch_id=job["parent_dispatch_id"], origin=job["origin"],
                  attempt_id=job["attempt_id"], native_session_id=native, resume_session_id=native,
                  can_resume=bool(native), resume_unavailable_reason=None if native else localize("尚未收到执行器的原生会话 ID"),
                  handoff_from=job["handoff_from"] if native and native != job["handoff_from"] else None,
                  model=model, model_source=source, workdir=job["workdir"] or job["cwd"] or None,
                  updated_ms=job["updated"])
    if job["executor"] == "dsh":
        if job["launch_state"]:
            result["launch_state"] = job["launch_state"]
        if job["dsh_delivery"]:
            delivery = job["dsh_delivery"]
            if terminal and delivery in ("prepared","opened"):
                delivery = "unknown"
            result["dsh_delivery"] = delivery
        if job["dsh_stop"] or (job["stopping"] and not terminal):
            result["stop_state"] = job["dsh_stop"] or "stopping"
            if not terminal:
                result.update(can_resume=False, resume_unavailable_reason=localize("中止未确认，仍可能写入文件"))
        elif job["dsh_wait"] and not terminal:
            result["waiting_for_idle"] = json.loads(job["dsh_wait"])
    if job.get("dispatch_notices"):
        result["dispatch_notices"] = job["dispatch_notices"]
    with (nullcontext(db) if db is not None else routing.connection()) as workspace_db:
        if workspace := routing.workspace_details(workspace_db, dispatch_id):
            result.update(workspace=workspace, workdir=workspace["directory"])
    if native and job["executor"] == "dsh":
        import dsh_context
        turns = dsh_context.live(conversation, native, requests={job["dsh_request"]}).get("turns", [])
        # Keep the dispatch outcome stable. A native message is separate context.
        if turns:
            latest = turns[-1]
            if (latest["time"] >= (job["started"] or 0) and not latest.get("request", "").startswith("monitor-")
                    and (not latest.get("request") or latest["request"] != job["dsh_request"])):
                result["dsh_latest_turn"] = dict(seq=latest["seq"], time=latest["time"],
                    status=latest.get("status"), prompt=latest.get("prompt", "")[:2000],
                    reply=latest.get("reply", "")[:4000],
                    source=latest.get("source", "user"), host=latest.get("host"),
                    updated_ms=latest.get("updated",latest["time"]), scheduled=bool(latest.get("scheduled")),
                    plan_count=latest.get("plan_count"),
                    truncated=bool(latest.get("truncated") or latest.get("has_earlier") or
                                   len(latest.get("prompt", "")) > 2000 or len(latest.get("reply", "")) > 4000))
                if latest.get("status") == "running" and not (terminal and dsh_context.schedule_only(latest)):
                    result.update(can_resume=False, resume_unavailable_reason="DSH session busy")
    if job["executor"] == "dsh":
        if job["dsh_read_only_hint"]:
            result["dsh_read_only_hint"]=job["dsh_read_only_hint"]
        result.update(dsh_transport=job["dsh_transport"],dsh_approval_policy=job["dsh_approval_policy"] or "unknown")
        with (nullcontext(db) if db is not None else routing.connection()) as policy_db:
            result.update(routing.dsh_alerts.public(policy_db, dispatch_id))
    if job["goal"]:
        result["goal"] = json.loads(job["goal"])
    pending = job["pending_questions"]
    result.update(interaction_revision=job["interaction_revision"], interaction_state="awaiting_user" if pending else job["status"],
                  pending_questions=pending, pending_question=pending[0] if pending else None,
                  latest_question_reply=job["latest_question_reply"])
    if terminal:
        length = job["reply_length"] if job["reply"] else len(reply)
        result["final_message"] = reply[:4000]
        if length > 4000:
            result.update(truncated=True, final_message_length=length)
        if job["status"] == "failed" and (detail := job["error_detail"] or job["last_note"]):
            result["error_detail"] = detail
    # The optimistic lock covers the dispatch, not the particular page requested.
    result["revision"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    # Notification bookkeeping must not invalidate an optimistic continuation.
    if job.get("terminal_delivery"):
        result["terminal_delivery"] = job["terminal_delivery"]
        if db is None and reconcile and job["terminal_delivery"]["state"] in ("queued","confirming","staging"):
            import event_followup
            result["delivery_service"] = event_followup.listener_status()
    if terminal and paged:
        part = job["reply_page"] if job["reply"] else reply[final_message_offset:final_message_offset + final_message_limit]
        result.update(final_message=part, final_message_offset=final_message_offset,
                      final_message_length=length, has_more=final_message_offset + len(part) < length)
        if result["has_more"]:
            result["truncated"] = True
    return result


def schedule_revision(status):
    """Pin a panel reply to one scheduled turn, independent of its streaming output."""
    latest = status.get("dsh_latest_turn")
    if not latest or latest["source"] != "schedule" or not status["can_resume"]:
        return None
    lock = {k: v for k, v in status.items() if k not in ("revision","terminal_delivery","delivery_service")}
    lock["dsh_latest_turn"] = {k: latest[k] for k in ("source", "seq", "time")}
    return hashlib.sha256(json.dumps(lock, sort_keys=True).encode()).hexdigest()


def panel_revision(conversation, dispatch_id, db):
    status = summary(conversation, dispatch_id, db=db)
    if status.get("dsh_latest_turn", {}).get("status") == "running":
        return schedule_revision(status) or status["revision"]
    return status["revision"]
