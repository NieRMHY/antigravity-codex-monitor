"""Run one claimed dispatch outside the lifetime of its MCP panel."""
if __name__ == "__main__":
    from pathlib import Path
    import runpy
    runpy.run_path(str(Path(__file__).resolve().with_name("monitor_source.py")))["use_source"]()

from monitor_language import localize
from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import re
import queue
import sqlite3
import subprocess
import sys
import tempfile
import time
import threading

from question_detect import detect_text_question
import dsh_control
import dsh_native
from executables import npm_dsh_command
from dsh_bridge import QuestionBridge, SteerBridge
from interaction_io import stdout_queue
import dispatch_log
import dispatch_notices
import dsh_file_changes
import dispatch_workspace
import workspace_names
import dsh_groups
import dsh_options
import routing
import run_models


CODEX_MODEL = os.environ.get("ANTIGRAVITY_MONITOR_CODEX_MODEL", "").strip()


def launch_model(job):
    # Use the dispatch snapshot even if the panel or environment has since changed.
    if "codex_model_source" in job.keys() and job["codex_model_source"]:
        return job["launch_codex_model"] if job["codex_model_source"] != "cli" else None
    # Older running jobs may predate model snapshots.
    return CODEX_MODEL


class EventJournal(list):
    """Keep the live view in order and write only appended or changed entries."""
    def __init__(self):
        super().__init__()
        self.saved_length = 0
        self.changed = set()

    def persist(self, db, job_id):
        if len(self) < self.saved_length:
            db.execute("DELETE FROM job_events WHERE job_id=? AND seq>=?", (job_id, len(self)))
        indices = self.changed | set(range(self.saved_length, len(self)))
        db.executemany("INSERT OR REPLACE INTO job_events VALUES (?,?,?)",
                       ((job_id, i, json.dumps(self[i], ensure_ascii=False)) for i in indices if i < len(self)))


def edit_event(events, index):
    if isinstance(events, EventJournal):
        events.changed.add(index)
    return events[index]


def save(job, trace, status="running", *, native_session=None):
    events = trace.get("events")
    if isinstance(events, EventJournal) and (events.changed or events.saved_length != len(events)):
        # In-place progress updates can share a sequence number and a millisecond.
        trace["activity_revision"] = trace.get("activity_revision", 0) + 1
    data = {k: v for k, v in trace.items() if k not in ("_text_question", "_ack_forwarded", "_report_due")}
    attempt = job["attempt_id"]
    stamp = routing.now_ms()
    if "batch_launch" in data:
        if trace.get("prompt_received"):
            data["batch_accepted_ms"] = trace.setdefault("batch_accepted_ms", stamp)
        data["batch_launch"] = "accepted" if trace.get("prompt_received") else "worker"
    unresolved = (status != "running" and trace.get("dsh_stop") in
                  ("unknown", "offline", "stopping", "unsupported"))
    if unresolved:
        status = "running"  # Keep session and workspace leases until reconciled.
    if "batch_launch" in data and status != "running":
        data["batch_launch"] = status
    compact = None
    if isinstance(events, EventJournal):
        data = {k: v for k, v in data.items() if k not in ("events", "pending_files", "files")}
        data["event_store"] = True
    with routing.connection(True) as db:
        # A stop request can race an already completed or failed turn.
        # Only the transport can report an actual interruption.
        saved = db.execute("""UPDATE jobs SET
            status=?,
            updated=?,ended_ms=?,trace=?,transport_kind=coalesce(?,transport_kind),
            native_turn_id=coalesce(?,native_turn_id),native_rollout_path=coalesce(?,native_rollout_path)
            WHERE id=? AND attempt_id IS ? AND status='running'""",
            (status, stamp, stamp if status != "running" else None,
             json.dumps(data, ensure_ascii=False), trace.get("transport_kind"), trace.get("native_turn_id"),
             trace.get("native_rollout_path"), job["id"], attempt))
        if not saved.rowcount:
            if native_session:
                raise Cancelled()
            return
        if unresolved:
            dsh_control.record_pending(db, job["id"], attempt, trace["dsh_stop"], stamp)
        if native_session:
            routing.clean_leases(db)
            routing.recover_legacy_leases(db, job["id"])
            routing.claim_session(db, job, native_session)
            db.execute("UPDATE jobs SET native_session_id=? WHERE id=?", (native_session, job["id"]))
        if trace.pop('_ack_forwarded', False):
            routing.update_forwarded_answer(db, job, delivered=True)
        if status != "running":
            stopped = db.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job["id"],)).fetchone()[0]
            routing.release_resources(db, job["id"], attempt)
            candidate = trace.get("_text_question") if status == "completed" else None
            if candidate:
                routing._record_question(db, job["conversation"], job["id"], None, attempt_id=attempt or "",
                    kind="text_question", source="text", source_event_key="final-text",
                    reply_route="continue_session", payload=[candidate])
            routing.finish_question_attempt(db, job["id"], attempt)
            if trace.get("dsh_request"):
                import dsh_context
                compact = dsh_context.take_queued(db, job["id"], "aborted" if stopped else status)
            elif trace.get("can_queue_compaction"):
                import manual_compaction
                compact = manual_compaction.take_queued(db, job["id"], attempt, trace)
        if isinstance(events, EventJournal):
            events.persist(db, job["id"])
        if trace.get("_report_due") and status == "running":
            import event_followup
            event_followup.checkpoint(db, job, trace["goal"])
    trace.pop("_report_due", None)
    if isinstance(events, EventJournal):
        events.saved_length = len(events)
        events.changed.clear()
    if compact:
        # The original app-server has closed and the job is committed before
        # the independent compaction turn starts. Its result cannot fail the job.
        if trace.get("dsh_request"):
            dsh_context.run(job["id"],compact)
        else:
            manual_compaction.run(job["id"], compact)


def current_assistant_message(trace, record, item=None):
    for message in (record, item or {}):
        session = message.get("thread_id") or message.get("sessionId")
        if (session and trace.get("session_id") and session != trace["session_id"]
                or message.get("role", "assistant") != "assistant" or message.get("phase") not in (None, "final_answer", "final")
                or message.get("source") in ("history", "replay", "subagent", "tool", "stdout", "stderr")
                or any(message.get(k) for k in ("is_replay", "replayed", "historical", "parent_tool_use_id",
                                                "parent_agent_id", "subagent", "is_history"))):
            return False
    return True


def capture_final_question(trace, record, item=None):
    if not current_assistant_message(trace, record, item):
        return
    trace.pop("_text_question", None)
    question = detect_text_question(trace["final_message"])
    if question:
        trace["_text_question"] = question


def record_files(trace, changes):
    if not changes:
        return False
    trace["events"].append({"kind":"file_change","ts":"","changes":changes})
    trace.setdefault("files", []).extend({"path":row["path"],"kind":row["kind"]} for row in changes)
    return True


def bridge_files(trace, bridge):
    # Only the approving worker has verified the report or deletion on disk.
    changes, bridge.file_changes = bridge.file_changes, []
    for item in changes:
        item['path'] = dsh_file_changes.display_path(item['path'],trace.get('workdir'))
    return record_files(trace,changes)


def project_event(trace, record, stamp, *, detect_final=True):
    if (record.get("parent_agent_id") or record.get("source") == "subagent"
            or record.get("sessionId") and trace.get("session_id") and record["sessionId"] != trace["session_id"]):
        return False
    kind = record.get("type")
    if kind in ("context", "accepted", "rejected", "checkout_unchanged"):
        return dsh_native.project(trace,record,stamp)
    if kind == "session":
        trace["session_id"] = record.get("sessionId", "")
    elif kind == "tool_call":
        call_id = record.get("callId")
        if not call_id:
            return False
        args = record.get("input") or {}
        tool = str(record.get("tool", "tool"))
        args = args if isinstance(args, dict) else {}
        command = args.get("command")
        file_path = args.get("file_path")
        if tool in ("edit", "write", "apply_patch"):
            trace.setdefault("pending_files", {})[call_id] = {"input": args, "truncated": bool(record.get("truncated"))}
        trace["events"].append(dict(kind="command", call_id=call_id, tool=tool,
                                    cmd=command or (f"{tool} {file_path}" if file_path else tool), is_shell=isinstance(command, str), started_ms=stamp, phase="waiting",
                                    ts="", exit_code=None, duration_s=None, output=""))
    elif kind == "monitor_file_changes":
        pending = trace.get("pending_files", {}).get(record.get("callId"))
        if pending is not None and trace.get("session_id") == record.get("sessionId") and isinstance(record.get("changes"), list):
            pending["committed"] = record["changes"]
        return False  # Publish with the corresponding ordinary headless receipt.
    elif kind == "tool_result":
        events = trace["events"]
        event = next((edit_event(events, i) for i in range(len(events)-1, -1, -1)
                      if events[i].get("call_id") == record.get("callId") and events[i].get("phase") == "waiting"), None)
        if event is None:
            return False
        output = record.get("result") or ""
        if not isinstance(output, str):
            output = json.dumps(output, ensure_ascii=False)
        code = record.get("exit_code")
        if not isinstance(code, int) or isinstance(code, bool):
            marker = re.search(r"(?:^|\n)\[exit code: (-?\d+)\]\s*$", output)
            code = int(marker[1]) if marker else None
        failed = record.get("status") == "error"
        if trace.get("dsh_permission")=="read-only" and 'Read-only dispatch. After user authorization, re-dispatch with mode="write"' in output:
            trace["dsh_read_only_hint"] = 'Read-only dispatch. After user authorization, re-dispatch with mode="write".'
        event.update(output=output or str((record.get("error") or {}).get("code", "")), exit_code=code,
                     phase="error" if failed else "returned", duration_s=round((stamp-event["started_ms"])/1000, 1))
        pending = trace.get("pending_files", {}).pop(event["call_id"], None)
        if pending and not failed and code in (None, 0):
            changes = dsh_file_changes.confirmed(pending, event["tool"], output, trace.get("workdir"), record.get("truncated"))
            record_files(trace,changes)
    elif kind == "monitor_policy" and record.get("sessionId") == trace.get("session_id"):
        trace.update(dsh_approval_policy=record.get("approvalPolicy","unknown"),dsh_permission=record.get("permission"))
    elif kind == "monitor_goal" and record.get("sessionId") == trace.get("session_id"):
        goal = trace.setdefault("goal", {})
        goal.update({k: record.get(k) for k in ("id","phase","rounds","limit","reason")})
        if goal["reason"]:
            trace["events"].append(dict(kind="commentary", ts="", text=goal["reason"]))
    elif kind == "text" and record.get("text"):
        trace["events"].append(dict(kind="commentary", ts="", text=str(record["text"])))
    elif kind == "final":
        trace["final_message"] = record.get("text") or ""
        if detect_final:
            capture_final_question(trace, record)
        trace["reason"] = (record.get("reason") or {}).get("kind")
        if trace["events"] and trace["events"][-1].get("text") == trace["final_message"]:
            trace["events"].pop()
    elif kind == "error":
        detail = record.get("message") or localize("DSH 执行失败")
        if trace.get("dsh_wait") and not trace.get("prompt_received") and "No prompt submitted." in detail:
            trace["dsh_delivery"] = "rejected"
        trace["events"].append(dict(kind="commentary", ts="", text=detail))
    elif (kind == "status" and record.get("status") == "waiting_for_idle"
          and record.get("request") == trace.get("dsh_request") and trace.get("dsh_request")):
        trace["events"].append(dict(kind="commentary", ts="",
            text=(localize("DSH 有待处理消息，正在核对队列。") if record.get("reason") == "inbox" else
                  localize("DSH 会话正在执行其他回合，最多等待 {0} 秒，空闲后继续本单。",
                           max(1, int(record.get("waitMs",120000)) // 1000)))))
        trace["dsh_wait"] = dict(reason=record.get("reason","running"), since=stamp,
                                 limit_ms=record.get("waitMs",120000))
    elif kind != "status":
        return False
    # Opening a Session alone is not an execution step.
    if kind != "session":
        trace["last_event_ms"] = stamp
    return True


def publish_session(job, trace, session):
    # Publish the ID and its lease together. Keep the last accepted ID if this one conflicts.
    save(job, dict(trace, session_id=session), native_session=session)
    trace["session_id"] = session


def dsh_command(cwd, env):
    cli = routing.executable("dsh")
    if not cli:
        raise ValueError(localize("找不到 DSH 启动程序"))
    shim = Path(cli)
    if os.name == "nt" and shim.suffix.lower() in (".cmd", ".bat"):
        # Invoke the entry point of the bundled Windows shim without passing cwd through cmd.exe.
        if shim.as_posix().lower().endswith("/resources/runtime/cli/bin/dsh.cmd"):
            resources = shim.parents[3]
            electron = resources.parent / "DeepSeek Harness.exe"
            archive = resources / "app.asar"
            if electron.is_file() and archive.is_file():
                env["ELECTRON_RUN_AS_NODE"] = "1"
                entry = archive / "dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
                return [str(electron), "--expose-internals", str(entry)]
        if command := npm_dsh_command(cli, env):
            return command
        if str(cwd).startswith("\\\\"):
            raise ValueError(localize("当前 DSH 批处理启动器无法在 UNC 工作目录运行，请使用原生可执行文件"))
    return [cli]


def run_dsh(job, trace, diagnostics, control=None):
    cwd = dispatch_workspace.workspace_path(job["cwd"])
    env = {**routing.codex_environment(), "ANTIGRAVITY_MONITOR_DSH_EFFORT": job["effort"]}
    env["ANTIGRAVITY_MONITOR_DSH_MODEL_OVERRIDE"] = job.get("dsh_model") or ""
    env["ANTIGRAVITY_MONITOR_DSH_EFFORT_OVERRIDE"] = job.get("dsh_effort") or ""
    sandbox = routing.dispatch_sandbox(job["mode"])
    args = [*dsh_command(cwd, env), "headless"]
    if os.environ.get("ANTIGRAVITY_MONITOR_DSH_STORED_AUTH") == "1":
        args += ["--patch", str(routing.ROOT / "dsh-stored-auth.yml")]
    args += ["--patch", str(routing.ROOT / "dsh-effort.yml")]
    if job.get("dsh_allow_subagents") == 0:
        args += ["--patch", str(routing.ROOT / "dsh-no-subagent.yml")]
    args += ["--json", "--permission-mode",
             "danger-full-access" if sandbox == "full-access" else sandbox]
    if sandbox == "read-only":
        args += ["--approval-policy", "never"]
    if job["resume"]:
        args += ["--session-id", job["resume"]]
    with (tempfile.TemporaryFile() as task, tempfile.TemporaryDirectory(prefix="dsh-questions-") as private,
          (nullcontext(control) if control else dsh_control.live_run()) as (_, flag)):
        bridge = QuestionBridge(private, job)
        steer_bridge = SteerBridge(private, job)
        env.update(AGCM_DSH_QDIR=private, AGCM_DSH_STEER_DIR=private, AGCM_DSH_ATTEMPT=job.get("attempt_id") or "",
                   AGCM_DSH_SESSION=job["resume"] or "")
        # prepare() fills in the project binding, including for an empty
        # options object. Keep that same object for desktop registration.
        options = job.get("dsh_options") if job.get("dsh_options") is not None else {}
        goal_mode = options.get("mode") == "goal"
        if goal_mode:
            pos = args.index("--json")
            args[pos:pos] = ["--patch", str(routing.ROOT / "dsh-goal.yml")]
            import dsh_automation
            owner_ticket = dsh_automation.goal_route(job,trace)
            if owner_ticket:
                options["owner_ticket"] = owner_ticket
            env["AGCM_GOAL"] = json.dumps(dict(attempt=job.get("attempt_id"), rounds=options["rounds"],
                dir=private, resume_goal=options.get("resume_goal"),ownerTicket=owner_ticket))
            interval = options.get("minutes", 0) * 60
            next_report = time.monotonic() + interval
            control_sent = False
        native = dsh_native.prepare(job,trace,private,env) if job.get("dsh_options") is not None else None
        if native:
            args, body = native
        else:
            if job.get("dsh_allow_subagents") != 0:
                import dsh_subagent_models
                overlay = []
                dsh_subagent_models.apply(overlay, "headless", private, env)
                pos = args.index("--json")
                args[pos:pos] = overlay
            args += ["-"]
            env.update(AGCM_DSH_NORMAL="0" if goal_mode else "1", AGCM_DSH_READONLY="1" if sandbox=="read-only" else "0")
            trace["transport_kind"] = "dsh_headless_bridge"
            body = job["prompt"].encode("utf-8")
        def register_workspace(session):
            if job.get("conversation"):
                try:
                    names = workspace_names.WorkspaceNames([job["conversation"]])
                    title = names.for_dispatch(job["conversation"], cwd, job["prompt"])
                    group = "existing" if options.get("group") == "existing" else "project"
                    source = dsh_options.source_project(job["conversation"], cwd, job.get("workspace_source")) if group == "project" else None
                    if options.get("scratch"):
                        source = trace.get("dsh_origin")
                    dsh_groups.enqueue(session, cwd, title, group=group, source=str(source or ""),
                        target=options.get("target") if group == "existing" else None,
                        imported=bool(options.get("imported") or options.get("native_imported")),
                        automatic=bool(options.get("project_bound") or group == "project"),
                        skipLocal=options.get("skip_local"), scratch=options.get("scratch"),
                        conversation=job["conversation"], dispatch=job.get("id",""), resume=bool(job.get("resume")),
                        chat=str(names.titles.get(job["conversation"]) or "")[:100],
                        native_origin=trace.get("dsh_origin"),summary=workspace_names.prompt_title(re.sub(
                            r"(?i)(?:sk-[\w-]{8,}|(?:password|api[_-]?key|token|密码|密钥)\s*[:=：]\s*\S+)", "…", job["prompt"]))[:72])
                except OSError as error:
                    trace["events"].append(dict(kind="commentary", ts="", text=localize("DSH 工作区登记失败：{0}", error)))

        save(job, trace)
        task.write(body)
        task.seek(0)
        # The shared SDK may have taken up to a minute to become ready.
        # A cancelled waiter must not send its prompt or stop the other clients.
        def withdrawn():
            return flag.stat().st_size or (job.get("attempt_id") and routing.attempt_cancelled(job["id"], job["attempt_id"]))

        cancelled = withdrawn()
        if not cancelled:
            trace["sending_prompt"] = True
            save(job, trace)
        # Persisting the trace can block on another writer, including the
        # cancellation transaction. Check once more before spawning the client.
        if cancelled or withdrawn():
            trace.pop("sending_prompt", None)
            if trace.get("dsh_host") and trace.get("dsh_delivery") == "prepared":
                # A cancellation during cold startup never reaches the bridge,
                # so it cannot release this unsubmitted capability for us.
                import dsh_automation
                request = json.loads(body)
                token = request.get("automationToken")
                if token:
                    with dsh_automation.ledger(True) as db:
                        if db.execute("""DELETE FROM tickets WHERE token=? AND request=? AND owner=? AND instance=?""",
                                      (token,trace["dsh_request"],job["conversation"],trace["dsh_host"]["instance"])).rowcount:
                            db.execute("DELETE FROM metadata WHERE key=?", ("route-ticket/"+token,))
            return "aborted"
        bridged = bool(trace.get("dsh_host"))
        watcher = nullcontext(threading.Event()) if bridged else None
        # A resident already owns the task and cancellation protocol. Keep its
        # socket in this worker. Standalone CLIs still require tree supervision.
        stream = dsh_native.HostStream(body, withdrawn) if bridged else subprocess.Popen(
            dsh_control.command(args, flag), stdin=task, stdout=subprocess.PIPE, stderr=diagnostics, cwd=cwd,
            env=env, start_new_session=os.name != "nt", encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with stream as child, (watcher or dsh_control.watch(child, flag)) as stopped:
            lines = child.lines if bridged else stdout_queue(child.stdout)
            next_poll = rescan_at = 0
            control_stamp = None
            cancelled = False
            while True:
                now = time.monotonic()
                goal = trace.get("goal")
                if goal_mode and goal and goal["phase"] == "active":
                    if interval and now >= next_report:
                        changes = trace.get("files", [])
                        # Snapshot for direct status queries. Delivery reads the durable file
                        # events relative to the last successful report, not the last tick.
                        paths = list(dict.fromkeys(f["path"] for f in changes))
                        goal.update(report_ms=routing.now_ms(), changed_files=paths[:30], changed_count=len(paths))
                        trace["_report_due"] = True
                        save(job, trace)
                        next_report = now + interval
                if now >= next_poll:
                    next_poll = now + .12
                    session = trace.get("session_id")
                    # External SQLite commits and atomic bridge file publications wake
                    # the expensive checks. The deadline also covers in-place writes.
                    stamp = (session, routing.worker_change_stamp(), run_models.signature(bridge.dir))
                    if stamp != control_stamp or now >= rescan_at:
                        control_stamp, rescan_at = stamp, now + .8
                        if (job.get("attempt_id") and trace.get("dsh_stop") not in ("completed", "failed")
                                and (flag.stat().st_size or routing.attempt_cancelled(job["id"], job["attempt_id"]))):
                            if bridged:
                                state = dsh_control.verify_stop(job, trace)
                                if state not in ("completed", "failed"):
                                    cancelled = True
                                    child.stop()
                                    break
                            else:
                                cancelled = True
                                dsh_control.stop_tree(child)
                                break
                        if goal_mode and not control_sent and goal and goal["phase"] == "active" and job.get("id"):
                            with routing.connection() as db:
                                request = db.execute("""SELECT control FROM dsh_tasks JOIN jobs USING(id)
                                    WHERE id=? AND attempt_id=?""",(job["id"],job["attempt_id"])).fetchone() if db else None
                            if request and request[0]:
                                dsh_groups.atomic_write(Path(private) / "goal-control.json",
                                    json.dumps(dict(id=goal["id"],action=request[0])).encode())
                                control_sent = True
                        bridge.poll(session)
                        dispatch_notices.poll_dsh(private, job, session)
                        if next(Path(private).glob("read-in-*.json"),None):
                            import session_peers
                            session_peers.poll(private,job,session)
                        changed = bridge_files(trace,bridge)
                        if steer_bridge.poll(session, trace) or changed:
                            save(job, trace)
                try:
                    line = lines.get(timeout=.12)
                except queue.Empty:
                    continue
                if line is None:
                    break
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("type") == "session":
                    if record.get("parent_agent_id") or record.get("source") == "subagent":
                        continue
                    session = record.get("sessionId", "")
                    if not session or (job["resume"] and session != job["resume"]):
                        raise ValueError(localize("DSH 返回的原生会话与派单不符"))
                    if trace.get("session_id") and trace["session_id"] != session:
                        continue
                    trace.pop("dsh_wait", None)
                    actual = record.get("cwd")
                    try:
                        correct = isinstance(actual, str) and cwd.samefile(actual)
                    except OSError:
                        correct = False
                    if not correct:
                        raise ValueError(localize("DSH 启动目录与派单不符：期望 {0}，实际 {1}", cwd, actual))
                    if native:
                        trace.update(dsh_agent=record.get("agent"), dsh_permission=record.get("permission"),
                                     dsh_origin=record.get("origin"), dsh_delivery="opened")
                    trace["dsh_approval_policy"] = record.get("approvalPolicy", "unknown")
                    if record.get("permission"):
                        trace["dsh_permission"] = record["permission"]
                    publish_session(job, trace, session)
                    if not trace.get("session_route"):
                        register_workspace(session)
                elif native and record.get("type") == "final" and current_assistant_message(trace, record):
                    trace.update(dsh_delivery="finished", dsh_end_seq=record.get("seq"))
                    project_event(trace,record,routing.now_ms(),detect_final=not goal_mode)
                    save(job,trace)
                elif record.get("type") == "final" and not current_assistant_message(trace, record):
                    continue
                elif project_event(trace, record, routing.now_ms(), detect_final=not goal_mode):
                    if trace.get("session_route") and record.get("type") in ("accepted","monitor_goal","tool_call","text","final") and not trace.get("route_registered"):
                        if record.get("type") == "monitor_goal":
                            trace.update(prompt_received=True, dsh_delivery="accepted")
                        if trace.get("session_id") and (trace.get("prompt_received") or not native):
                            register_workspace(trace["session_id"])
                            trace["route_registered"] = True
                    if record.get("type") in ("text", "tool_call", "final") and not trace.get("prompt_received"):
                        trace.update(prompt_received=True, _ack_forwarded=True)
                    save(job, trace)
            code = child.wait()
            bridge.poll(trace.get("session_id"), exiting=True)
            changed = bridge_files(trace,bridge)
            if steer_bridge.poll(trace.get("session_id"), trace, exiting=True) or changed:
                save(job, trace)
            if (trace.get("_text_question") or {}).get("question", "").strip() in bridge.question_texts:
                trace.pop("_text_question", None)
            if job.get("attempt_id"):
                question = trace.pop("_text_question", None)
                if question:
                    routing.record_question(job["conversation"], job["id"], attempt_id=job["attempt_id"],
                        kind="text_question", source="text", source_event_key="final-text", reply_route="continue_session",
                        questions=[question], native_session_id=trace.get("session_id"))
                routing.close_open_questions_for_attempt(job["id"], job["attempt_id"], keep_text_for_continue=True)
    if bridged and job.get("attempt_id") and not trace.get("dsh_stop") and code != 0 and routing.attempt_cancelled(job["id"],job["attempt_id"]):
        state = dsh_control.verify_stop(job,trace)
        cancelled = state not in ("completed","failed")
    if cancelled and trace.get("dsh_stop") in ("withdrawn","aborted"):
        return "aborted"
    if goal_mode:
        phase = trace.get("goal", {}).get("phase")
        if phase in ("paused", "cleared"):
            return "aborted"
        if not cancelled and not stopped.is_set() and phase != "complete":
            return "failed"
    if code == 0 and trace.get("reason") == "completed":
        return "completed"
    if trace.get("reason") in ("failed", "error"):
        return "failed"
    if cancelled or stopped.is_set() or trace.get("reason") in ("aborted", "cancelled"):
        return "aborted"
    return "failed"


def project_codex_command(trace, record, stamp):
    kind = record.get("type")
    item = record.get("item") or {}
    if kind not in ("item.started", "item.updated", "item.completed") or not isinstance(item, dict) or item.get("type") != "command_execution":
        return False
    call_id = item.get("id")
    if not call_id:
        return False
    events = trace["events"]
    command = next((edit_event(events, i) for i in range(len(events)-1, -1, -1) if events[i].get("call_id") == call_id), None)
    saw_start = command is not None
    if command is None:
        command = dict(kind="command", call_id=call_id, is_shell=True, cmd=item.get("command") or "",
                       ts="", started_ms=stamp, phase="waiting", exit_code=None, duration_s=None, output="")
        events.append(command)
    elif command["phase"] != "waiting":
        return False
    output = str(item.get("aggregated_output") or "")
    if output:
        command["output"] = output[:4000] + ("\n... (truncated)" if len(output) > 4000 else "")
    if kind == "item.completed":
        code = item.get("exit_code")
        state = item.get("status")
        phase = ("interrupted" if state in ("cancelled", "interrupted", "aborted") else
                 "error" if state in ("failed", "declined") or code not in (0, None) else "returned")
        command.update(phase=phase, exit_code=code, duration_s=(stamp-command["started_ms"])/1000 if saw_start else None)
    return True


def exec_model(cli, cwd, requested, resume, env):
    """An omitted -m on exec resume may inherit the previous one-off model."""
    if requested or not resume:
        return requested
    import asyncio
    import model_catalog
    from executables import codex_command

    async def configured():
        async with model_catalog.native_requests(codex_command(cli), Path(cwd), env) as rpc:
            config = await rpc(2, "config/read", {"cwd":str(cwd), "includeLayers":False})
            model = model_catalog.effective_setting(config["config"], "model")
            if not model:
                page = await rpc(3, "model/list", {"limit":100, "includeHidden":False})
                model = next((m["model"] for m in page["data"] if m.get("isDefault")), None)
            if not model:
                raise ValueError(localize("无法读取 Codex 当前默认模型，请检查模型配置后再续跑"))
            return model
    return asyncio.run(asyncio.wait_for(configured(),model_catalog.TIMEOUT))


def run_codex(job, trace, diagnostics):
    cli = routing.executable("codex")
    if not cli:
        raise ValueError(localize("找不到 Codex 启动程序"))
    if os.environ.get(routing.TRANSPORT_ENV) != "exec":
        import codex_app_server
        return codex_app_server.run(cli, job, trace, diagnostics, sys.modules[__name__])
    import model_catalog
    if job["effort"] in model_catalog.ADVANCED_EFFORTS:
        import asyncio
        from executables import codex_command
        model = launch_model(job)
        catalog = asyncio.run(asyncio.wait_for(model_catalog.query(codex_command(cli), Path(job["cwd"])),
                                                model_catalog.TIMEOUT))
        for row in catalog["models"]:
            if (model and row["model"] == model) or (not model and row.get("configured")):
                model_catalog.check_effort(row["model"], job["effort"], row["efforts"])
                break
    windows = os.name == "nt"
    import codex_children
    children = codex_children.ExecChildren(job)
    script = routing.ROOT / "scripts" / ("run-codex.ps1" if windows else "run-codex.sh")
    args = (["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
            if windows else ["bash", str(script)])
    with tempfile.TemporaryDirectory() as folder:
        prompt = Path(folder)/"prompt.txt"
        prompt.write_text(job["prompt"], encoding="utf-8")
        for win, unix, value in [("-CodexPath", "--codex-path", cli),
                                 ("-DispatchId", "--dispatch-id", job["id"]), ("-TargetPath", "--target-path", job["cwd"]),
                                 ("-Model", "--model", exec_model(cli, job["cwd"], launch_model(job), job["resume"] if "codex_model_source" in job.keys() and job["codex_model_source"] == "cli" else "", routing.codex_environment())), ("-Speed", "--speed", job["codex_speed"]),
                                 ("-Sandbox", "--sandbox", routing.dispatch_sandbox(job["mode"])),
                                 ("-Mode", "--mode", job["mode"]), ("-Effort", "--effort", job["effort"]),
                                 ("-PromptFile", "--prompt-file", str(prompt)), ("-ResumeSessionId", "--resume", job["resume"])]:
            if value:
                args += [win if windows else unix, value]
        args.append("-InPlace" if windows else "--in-place")
        with dispatch_notices.codex_peer(job) as peer, subprocess.Popen(
                              args, cwd=job["cwd"], stdout=subprocess.PIPE, stderr=diagnostics,
                              env={**routing.codex_environment(), **peer, "ANTIGRAVITY_MONITOR_PYTHON": sys.executable,
                                   "AGCM_WORKER_PID": str(os.getpid()),
                                   "AGCM_ATTEMPT_ID": (job["attempt_id"] or "") if "attempt_id" in job.keys() else ""},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            forwarded = "parent_dispatch_id" in job.keys() and bool(job["parent_dispatch_id"])
            started = f"MONITOR_CLI_STARTED: {job['attempt_id']}".encode() if forwarded else None
            error_message = ""
            for line in child.stdout:
                if not line.startswith(b"{"):
                    if started and line.rstrip() == started:
                        trace["sending_prompt"] = True
                        save(job, trace)
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if forwarded and isinstance(record, dict) and record.get("type") == "turn.started":
                    trace["_ack_forwarded"] = True
                    trace["prompt_received"] = True
                    save(job, trace)
                if isinstance(record, dict) and record.get("type") in ("turn.failed", "error"):
                    error = record.get("error") or record
                    message = error.get("message") if isinstance(error, dict) else error
                    if isinstance(message, str) and message.strip():
                        error_message = message.strip()[-1600:]
                if isinstance(record, dict) and record.get("type") == "thread.started" and record.get("thread_id"):
                    try:
                        publish_session(job, trace, record["thread_id"])
                    except Exception:
                        dispatch_log.request_stop(job["id"], attempt_id=job["attempt_id"])
                        raise
                if isinstance(record, dict) and record.get("type") == "item.completed":
                    item = record.get("item")
                    if isinstance(item, dict) and trace.get("session_id"):
                        children.capture(trace["session_id"], item)
                    if (isinstance(item, dict) and item.get("type") == "agent_message"
                            and item.get("phase") != "commentary" and isinstance(item.get("text"), str) and item["text"]):
                        trace["final_message"] = item["text"]
                        capture_final_question(trace, record, item)
                        save(job, trace)
                stamp = routing.now_ms()
                if isinstance(record, dict) and project_codex_command(trace, record, stamp):
                    trace["last_event_ms"] = stamp
                    save(job, trace)
            code = child.wait()
            children.finish()
            if code:
                trace["events"].append(dict(kind="commentary", ts="",
                    text=error_message or localize("Codex CLI 退出，状态码 {0}。", code)))
                if error_message:
                    trace["error_detail"] = error_message[:600]
    if code in (130, 137, 143, -1073741510, 3221225786) or code < 0:
        return "aborted"
    return "completed" if code == 0 else "failed"


def dsh_handoff(job, trace):
    # DSH binds a native session to its original cwd. Start its writable successor in the
    # checkout with the conversation's prior prompts and answers, without editing DSH history.
    recent = []
    remaining = 64_000
    with routing.connection() as db:
        turns = db.execute("""SELECT prompt, json_extract(trace,'$.final_message') AS reply FROM jobs
            WHERE conversation=? AND executor='dsh' AND json_extract(trace,'$.session_id')=?
            ORDER BY started DESC, rowid DESC""", (job["conversation"], job["resume"]))
        for turn in turns:
            entry = f"任务\n{turn['prompt']}\n回复\n{turn['reply'] or ''}"
            if len(entry) > remaining:
                recent.append("（较早内容已省略）" + entry[len(entry) - remaining:])
                break
            recent.append(entry)
            remaining -= len(entry) + 2
            if remaining <= 0:
                break
    history = "\n\n".join(reversed(recent))
    trace["handoff_from"] = job["resume"]
    trace["events"].append(dict(kind="commentary", ts="", text=localize("已在 Git 工作副本新开 DSH 会话，接续原会话的任务和回复。")))
    prompt = f"以下是原会话记录。本轮在当前 Git 工作副本内工作，历史项目路径对应副本中的同一位置。\n{history}\n\n本轮任务\n{job['prompt']}"
    return dict(job, resume="", prompt=prompt)


class Cancelled(Exception):
    pass


def main(job_id, attempt=None, ticket=None):
    if ticket:
        import batch_dispatch
        if not batch_dispatch.ready(job_id, attempt, ticket):
            return
    with routing.connection(True) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        allow_col = "d.allow_subagents" if version >= 15 else "1"
        job = db.execute(f"""SELECT jobs.*,d.model AS dsh_model,d.effort AS dsh_effort,{allow_col} AS dsh_allow_subagents FROM jobs
            LEFT JOIN dsh_launch_settings d USING(id) WHERE jobs.id=? AND status='running'""", (job_id,)).fetchone()
        launch_pids = {os.getpid()}
        if os.name == "nt" and sys.prefix != sys.base_prefix:
            # The Windows venv redirector can be the process returned by Popen.
            launch_pids.add(os.getppid())
        if (not job or (attempt is not None and job["attempt_id"] != attempt)
                or json.loads(job["trace"]).get("launch_pid") not in launch_pids):
            return
        attempt = job["attempt_id"]
        config = db.execute("SELECT config FROM dsh_tasks WHERE id=?", (job_id,)).fetchone() if version>=20 else None
        if job["executor"] == "dsh" and config and config[0] and json.loads(config[0]).get("permission") == "read-only":
            job = dict(job, mode="read-only")
        launch = json.loads(job["trace"])
        planned = launch.get("workspace_plan")
        parent = launch.get("wait_for_parent")
        audit = routing.session_routes.trace_fields(launch)
        if ticket:
            if not batch_dispatch.claim(db, job_id, attempt, ticket):
                return
            audit["batch_launch"] = "worker"
        elif launch.get("batch_launch"):
            return
        if planned:
            audit["workspace_plan"] = planned
        db.execute("UPDATE jobs SET trace=? WHERE id=?", (json.dumps({**audit, "worker": os.getpid()}), job_id))
    def check_cancel():
        if routing.attempt_cancelled(job_id, attempt):
            raise Cancelled()

    trace = {**audit, "events": EventJournal(), "worker": os.getpid()}
    with tempfile.TemporaryFile() as diagnostics, ExitStack() as resources:
        try:
            if ticket and launch.get("batch_profile") != batch_dispatch.profile():
                raise ValueError("DSH profile changed. No prompt submitted.")
            delay = .25
            while parent:
                check_cancel()
                with routing.connection() as db:
                    active = db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'", (parent,)).fetchone()
                if not active:
                    break
                routing.reap_interrupted()
                time.sleep(delay)
                delay = min(1., delay * 2)
            check_cancel()
            if job["executor"] == "dsh":
                control = resources.enter_context(dsh_control.live_run())
                trace["dsh_control"] = control[0]
                save(job, trace)
            if ticket and planned:
                frozen = dispatch_workspace.WorkspacePlan.from_record(planned)
                dispatch_workspace.check_plan(frozen)
                if not frozen.target and not frozen.create and job["cwd"] and frozen.directory == Path(job["cwd"]):
                    current = dispatch_workspace.git_root(frozen.directory, writing=job["mode"]=="write")
                    if (frozen.repo or frozen.plain_folder) and current != frozen.repo:
                        raise ValueError("Workspace repository changed since batch reservation")
            with routing.connection(True) as db:
                if not db.execute("""SELECT 1 FROM jobs WHERE id=? AND attempt_id IS ?
                        AND status='running' AND cancel_requested=0""", (job_id, attempt)).fetchone():
                    raise Cancelled()
                plan = dispatch_workspace.WorkspacePlan.from_record(planned) if planned else None
                plan = routing.claim_job_resources(db, job, plan)
            # A source write queued while a checkout was copying local changes
            # may only start after those exact attempts have finished the snapshot.
            delay = .2
            while plan.wait_for:
                check_cancel()
                with routing.connection() as db:
                    copying = any(db.execute("""SELECT 1 FROM workspace_runs r JOIN jobs j
                        ON j.id=r.dispatch AND j.attempt_id IS r.attempt AND j.status='running'
                        WHERE r.dispatch=? AND r.attempt IS ? AND r.ready=0""", pair).fetchone()
                                  for pair in plan.wait_for)
                if not copying:
                    break
                routing.reap_interrupted()
                time.sleep(delay)
                delay = min(1., delay * 2)
            check_cancel()
            created = []
            workdir = str(dispatch_workspace.working_directory(job, plan=plan, created=created))
            check_cancel()
            with routing.connection(True) as db:
                dispatch_workspace.finish_preparation(db, job, plan, created)
                workspace = routing.workspace_details(db, job_id)
            if workspace["shared_with"]:
                trace["events"].append(dict(kind="commentary", ts="", text=localize(
                    "另有 {0} 笔原地写单。请分开编辑不同文件，同一文件的修改不会自动合并。", len(workspace["shared_with"]))))
            native_dir = plan.resume_source if job["mode"] == "write" else None
            trace["workdir"] = workdir
            if plan.parallel_source:
                trace["parallel_source"] = str(plan.parallel_source)
            check_cancel()
            if dispatch_workspace.checkout_parent(Path(workdir)):
                trace["workspace_kind"] = "worktree"
                if plan.committed_only:
                    trace["events"].append(dict(kind="commentary", ts="", text=localize(
                        "原仓库有任务正在写入。本单使用独立工作副本，未复制正在编辑的文件。")))
            elif plan.repo is not None and job["mode"] == "write":
                trace["workspace_kind"] = "in-place"
            if native_dir and native_dir != Path(workdir):
                trace["source_workdir"] = str(native_dir)
                if job["executor"] == "dsh":
                    if not (dsh_native.descriptor() or dsh_native.available()):
                        if config and config[0] and json.loads(config[0]).get("imported"):
                            raise ValueError("DSH native resume requires Desktop or SDK-Preset")
                        job = dsh_handoff(job, trace)
            save(job, trace)
            job = dict(job)
            if job["executor"] == "codex" and not job["resume"]:
                job["project_cwd"] = str(plan.repo / plan.relative) if plan.target else job["cwd"] or workdir
            job["cwd"] = workdir
            if config and config[0]:
                if plan.repo and not job.get("workspace_source"):
                    job["workspace_source"] = str(plan.repo)
                job["dsh_options"] = json.loads(config[0])
            check_cancel()
            if job["executor"] == "dsh":
                status = run_dsh(job, trace, diagnostics, control)
            else:
                status = run_codex(job, trace, diagnostics)
            if status == "failed":
                diagnostics.seek(max(0, diagnostics.seek(0, 2)-1600))
                message = diagnostics.read().decode("utf-8", errors="replace").strip()
                if message:
                    normalized = message.removeprefix("dsh: ").strip()
                    seen = {e.get("text", "").strip() for e in trace["events"] if e.get("kind") == "commentary"}
                    if message not in seen and not any(normalized and normalized in s for s in seen):
                        trace["events"].append(dict(kind="commentary", ts="", text=message))
                if job["executor"] == "dsh" and any(
                    "already owned by an active write handle" in text
                    for text in [message, *(e.get("text", "") for e in trace["events"] if e.get("kind") == "commentary")]
                ):
                    trace["events"].append(dict(kind="commentary", ts="", text=localize(
                        "该 DSH 会话正被 DeepSeek Harness 桌面端占用写锁，CLI 无法并发续写。请先关闭 DeepSeek Harness 桌面端后重试续跑，或直接在 DSH 桌面端内继续。")))
        except Cancelled:
            status = "aborted"
        except Exception as exc:
            if "workdir" not in trace:
                trace["failure_stage"] = "workspace"
                if planned:
                    trace["workspace_plan"] = planned
            trace["events"].append(dict(kind="commentary", ts="", text=str(exc)))
            status = "failed"
        for i, event in enumerate(trace["events"]):
            if event.get("phase") == "waiting":
                edit_event(trace["events"], i)["phase"] = "interrupted"
        if status == "aborted":
            with routing.connection() as db:
                if db is not None and db.execute("PRAGMA user_version").fetchone()[0] >= 15:
                    row = db.execute("SELECT cancel_reason FROM jobs WHERE id=?", (job_id,)).fetchone()
                    if row and row[0]:
                        trace["events"].append(dict(kind="commentary", ts="", text=localize("中止原因：{0}", row[0])))
        if trace.get("goal", {}).get("phase") == "active":
            trace["goal"]["phase"] = "interrupted"
        trace.pop("dsh_control", None)
        try:
            trace.update(run_models.labels(job, trace))
        finally:
            save(job, trace, status)


def _batch_worker(entry):
    # Each thread owns its DB connection, prompt, cancellation flag and lease.
    # The shared process ID cannot tell the reaper that this thread exited.
    with routing.worker_database():
        try:
            main(*entry)
        finally:
            # A stopped bridge may still need reconciliation after main returns.
            # Do not take a write lock on the ordinary terminal path.
            with routing.connection() as db:
                pending = db.execute("""SELECT 1 FROM jobs WHERE id=? AND attempt_id=? AND status='running'
                    AND json_extract(trace,'$.worker')=?""", (*entry[:2], os.getpid())).fetchone()
            if pending:
                with routing.connection(True) as db:
                    db.execute("""UPDATE jobs SET trace=json_set(trace,'$.worker_exited',1)
                        WHERE id=? AND attempt_id=? AND status='running'
                        AND json_extract(trace,'$.worker')=?""", (*entry[:2], os.getpid()))


if __name__ == "__main__":
    if len(sys.argv) > 4:
        from concurrent.futures import ThreadPoolExecutor
        if (len(sys.argv) - 1) % 3:
            raise ValueError("Incomplete batch launch ticket")
        entries = [sys.argv[i:i+3] for i in range(1, len(sys.argv), 3)]
        with ThreadPoolExecutor(max_workers=len(entries)) as pool:
            # Submit all siblings before observing errors. map() can cancel
            # unstarted siblings when an earlier future raises.
            futures = [pool.submit(_batch_worker, entry) for entry in entries]
            for future in futures:
                future.result()
    else:
        with routing.worker_database():
            main(*sys.argv[1:])
