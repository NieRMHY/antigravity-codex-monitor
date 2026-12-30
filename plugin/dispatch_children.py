
"""Private dispatch child transcripts and target-bound user prompts.

No row in these tables can be consumed as a parent steer by a downgraded worker.
Only public text and bounded activity summaries are projected. The dispatch FK owns all retention.
"""
import argparse
import hashlib
import json
import re
import sqlite3

import routing
from monitor_language import active_language

_SECRET = re.compile(r"(?i)(?:sk-[\w-]{8,}|(?:password|api[_-]?key|access[_-]?token|token|密码|密钥|authorization)\s*[:=：]\s*\S+|bearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
_STATES = {"running", "idle", "completed", "failed", "interrupted", "unavailable", "external", "unknown"}


def _safe(text):
    return "[redacted]" if _SECRET.search(text) else text


_TOOL_SECRET = re.compile(
    r"(?i)\b(?:password|passwd|secret|(?:access[_-]?)?token|api[_-]?key|authorization|cookie|密钥|密码)\b"
    r"|-----BEGIN |\b(?:gh[pousr]_|github_pat_|AIza)[\w-]{8}|https?://[^\s]*[?@]")


def tool_preview(value):
    if not isinstance(value, str):
        return ""
    if _SECRET.search(value) or _TOOL_SECRET.search(value):
        return "[redacted]"
    # Older snapshots could truncate between the halves of a UTF-16 pair.
    text = " ".join(value.split()).encode("utf8","replace").decode("utf8")
    return text[:512] + ("…" if len(text) > 512 else "")


def _activity(item):
    """Store only the display fields, never native tool payloads or prompt tokens."""
    state = item.get("state")
    if state not in ("running", "completed", "failed", "interrupted", "unknown"):
        return None
    data = dict(state=state)
    duration = item.get("duration_ms")
    if type(duration) is int and duration >= 0:
        data["duration_ms"] = duration
    if item["role"] == "turn":
        if type(item.get("number")) is not int or item["number"] < 1:
            return None
        data["number"] = item["number"]
    else:
        data["name"] = tool_preview(item.get("name"))[:96] or "tool"
        data["detail"] = tool_preview(item.get("detail"))
        if type(item.get("exit_code")) is int:
            data["exit_code"] = item["exit_code"]
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _exists(db):
    return db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name='dispatch_children'").fetchone()


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dispatch_children(
        dispatch TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, attempt TEXT NOT NULL,
        sid TEXT NOT NULL, root TEXT NOT NULL, parent TEXT NOT NULL, created TEXT NOT NULL,
        name TEXT NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL, activity INTEGER NOT NULL,
        token TEXT NOT NULL, turn TEXT NOT NULL, PRIMARY KEY(dispatch,attempt,sid))""")
    db.execute("""CREATE TABLE IF NOT EXISTS child_messages(
        dispatch TEXT, attempt TEXT, sid TEXT, mid TEXT, role TEXT, body TEXT, stamp INTEGER,
        PRIMARY KEY(dispatch,attempt,sid,mid),
        FOREIGN KEY(dispatch,attempt,sid) REFERENCES dispatch_children ON DELETE CASCADE)""")
    db.execute("""CREATE TABLE IF NOT EXISTS child_prompts(
        id TEXT PRIMARY KEY, dispatch TEXT, attempt TEXT, sid TEXT, token TEXT, mode TEXT,
        message TEXT, state TEXT, stamp INTEGER, native TEXT, reason TEXT,
        FOREIGN KEY(dispatch,attempt,sid) REFERENCES dispatch_children ON DELETE CASCADE)""")
    db.execute("CREATE INDEX IF NOT EXISTS pending_child_prompts ON child_prompts(dispatch,attempt,state)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS close_child_prompts AFTER UPDATE OF status,attempt_id ON jobs
      WHEN OLD.status='running' AND (NEW.status!='running' OR OLD.attempt_id IS NOT NEW.attempt_id)
      BEGIN
        UPDATE child_prompts SET state=CASE WHEN state='claimed' THEN 'unknown' ELSE 'failed' END,
        reason='closed',message='' WHERE dispatch=OLD.id AND attempt=OLD.attempt_id AND state IN ('pending','claimed');
        UPDATE dispatch_children SET token='',state=CASE WHEN state='running' THEN 'interrupted' ELSE state END
        WHERE dispatch=OLD.id AND attempt=OLD.attempt_id;
      END""")


def _owner(db, conversation, dispatch):
    routing.identity(conversation)
    routing.identity(dispatch)
    row = db.execute("SELECT * FROM jobs WHERE conversation=? AND id=?", (conversation, dispatch)).fetchone() if db else None
    if row is None:
        raise ValueError("Dispatch not found in this conversation.")
    return row


def _bound(job, attempt, root):
    return (job["status"] == "running" and job["attempt_id"] == attempt and bool(attempt)
            and job["native_session_id"] == root and not job["cancel_requested"])


def _writable(db, job, row):
    if not row["token"] or row["mode"] not in ("continuable", "app-server") or not _bound(job, row["attempt"], row["root"]):
        return False
    try:
        if job["executor"] == "dsh":
            import dsh_automation
            with dsh_automation.ledger() as ledger:
                owner, version = routing.session_routes.current(db, "dsh", row["root"], ledger)
        else:
            owner, version = routing.session_routes.current(db, "codex", row["root"])
    except (ValueError, OSError, sqlite3.Error):
        return False
    return ((not owner or owner == job["conversation"])
            and version == json.loads(job["trace"]).get("owner_revision", version))


def record(job, root, branch):
    """Accept events only from this worker's root and a catalogued direct parent."""
    did, attempt = job["id"], job["attempt_id"]
    sid, parent = routing.identity(branch["sid"]), routing.identity(branch["parent"])
    mode = branch["mode"]
    if (mode not in ("continuable", "external", "one-shot", "unknown", "app-server", "exec")
            or root == sid or sid == parent or branch["state"] not in _STATES):
        return False
    creation = str(branch["created"])
    token = branch.get("token", "")
    if token and (not routing.is_identity(token) or branch["state"] != "running" or mode not in ("continuable", "app-server")):
        return False
    with routing.connection(True) as db:
        row = _owner(db, job["conversation"], did)
        if not _bound(row, attempt, root) or (row["executor"] == "codex") != (mode in ("app-server", "exec")):
            return False
        if not _exists(db):
            _schema(db)
        if parent != root and not db.execute("""SELECT 1 FROM dispatch_children
                WHERE dispatch=? AND attempt=? AND sid=? AND root=?""", (did, attempt, parent, root)).fetchone():
            return False
        key = (did, attempt, sid)
        fresh = not db.execute("SELECT 1 FROM dispatch_children WHERE dispatch=? AND attempt=? AND sid=?", key).fetchone()
        if not db.execute("""INSERT INTO dispatch_children VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(dispatch,attempt,sid) DO UPDATE SET state=excluded.state,token=excluded.token,
            turn=excluded.turn,activity=max(activity,excluded.activity)
            WHERE root=excluded.root AND parent=excluded.parent AND created=excluded.created AND mode=excluded.mode""",
            (*key, root, parent, creation, _safe(str(branch.get("name") or sid))[:160], mode, branch["state"],
             int(branch["activity"]), token, branch.get("turn", ""))).rowcount:
            return False
        if fresh:
            routing._touch_interaction(db, did)
        for item in branch.get("messages", ()):
            if mode == "external":
                continue
            if item["role"] in ("turn", "tool"):
                body = _activity(item)
                if body:
                    # Keep the start row in place when its result arrives, including
                    # repeated DSH snapshots. The rowid is also the pagination cursor.
                    db.execute("""INSERT INTO child_messages VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(dispatch,attempt,sid,mid) DO UPDATE SET body=excluded.body,stamp=excluded.stamp
                        WHERE role=excluded.role AND (body<>excluded.body OR stamp<>excluded.stamp)""",
                        (*key, str(item["mid"]), item["role"], body, int(item["stamp"])))
                continue
            if item["role"] not in ("task", "user", "agent", "assistant") or not item["body"]:
                continue
            db.execute("INSERT OR IGNORE INTO child_messages VALUES(?,?,?,?,?,?,?)",
                       (*key, str(item["mid"]), item["role"], _safe(item["body"]), int(item["stamp"])))
    return True


def _receipt(row):
    return {k: row[k] for k in ("id", "attempt", "sid", "mode", "state", "native", "reason", "stamp")}


def native_history(conversation, dispatch):
    """Cold DSH verification for older dispatches or an interrupted projection."""
    import dsh_native

    def binding(db):
        job = _owner(db, conversation, dispatch)
        trace = json.loads(job["trace"])
        root = job["native_session_id"]
        anchor = trace.get("dsh_request", "")
        if (job["executor"] != "dsh" or not root or not job["ended_ms"] or not job["attempt_id"]
                or job["status"] not in ("completed", "failed", "aborted")
                or not re.fullmatch(r"monitor-[a-f0-9]{32}", anchor) or not trace.get("prompt_received")):
            raise ValueError("No verified DSH dispatch anchor. Use the local child history.")
        return root, anchor, job["ended_ms"], job["attempt_id"]

    with routing.connection() as db:
        expected = binding(db)
    root, anchor, end, attempt = expected
    result = dsh_native.query("read", session=root, childRequest=anchor, until=end)
    with routing.connection() as db:
        if (binding(db) != expected or result.get("session_id") != root or result.get("childRequest") != anchor
                or not isinstance(result.get("branches"), list)):
            raise ValueError("Child history changed or unavailable.")
    return {"dispatch":dispatch, "attempt":attempt, "root":root, "children":result["branches"]}


def read(conversation, dispatch, *, sid="", attempt="", before=None, panel=False, watch=None, receipt_id=None):
    if before is not None and (type(before) is not int or before <= 0 or before >= 2**63):
        raise ValueError("Invalid history position.")
    if watch is not None and (not isinstance(watch,list) or len(watch)>128
                              or any(type(seq) is not int or not 0<seq<2**63 for seq in watch)):
        raise ValueError("Invalid activity positions.")
    if receipt_id is not None:
        routing.identity(receipt_id)
    result = dict(dispatch=dispatch, children=[], messages=[])
    with routing.connection() as db:
        job = _owner(db, conversation, dispatch)
        if not _exists(db):
            return result
        rows = db.execute("""SELECT * FROM dispatch_children WHERE dispatch=? ORDER BY rowid""", (dispatch,))
        for row in rows:
            child = {k: row[k] for k in ("attempt", "sid", "root", "parent", "name", "state", "activity", "mode")}
            key = dispatch, row["attempt"], row["sid"]
            task = db.execute("""SELECT substr(body,1,160) FROM child_messages
                WHERE dispatch=? AND attempt=? AND sid=? AND role='task' ORDER BY rowid LIMIT 1""", key).fetchone()
            child["task"] = task[0] if task else ""
            if panel and _writable(db, job, row):
                child["token"] = row["token"]
                child["delivery"] = ["steer", "followup"] if row["mode"] == "continuable" else ["steer"]
            result["children"].append(child)
            if (sid, attempt) != (row["sid"], row["attempt"]):
                continue
            result["selected"] = sid
            receipts = db.execute("""SELECT * FROM child_prompts WHERE dispatch=? AND attempt=? AND sid=?
                    ORDER BY rowid DESC LIMIT 10""", key)
            result["receipts"] = [_receipt(r) for r in receipts]
            if receipt_id and not any(r['id']==receipt_id for r in result['receipts']):
                outstanding = db.execute("""SELECT * FROM child_prompts
                    WHERE dispatch=? AND attempt=? AND sid=? AND id=?""",(*key,receipt_id)).fetchone()
                if outstanding:
                    result["receipts"].insert(0,_receipt(outstanding))
            items = db.execute("""SELECT rowid AS seq, mid,role,body,stamp FROM child_messages
                WHERE dispatch=? AND attempt=? AND sid=? AND rowid<? ORDER BY rowid DESC LIMIT 41""",
                (*key, before or 2**63-1))
            size, page = 0, []
            for item in items:
                if len(page) >= 40 or size >= 96000:
                    result["before"] = page[-1]["seq"]
                    break
                size += len(item["body"])
                page.append(item)
            # Include the enclosing turn even when a long turn spans several pages.
            if page and page[-1]["role"] != "turn" and result.get("before"):
                head = db.execute("""SELECT rowid AS seq, mid,role,body,stamp FROM child_messages
                    WHERE dispatch=? AND attempt=? AND sid=? AND role='turn' AND rowid<?
                    ORDER BY rowid DESC LIMIT 1""", (*key, page[-1]["seq"])).fetchone()
                if head:
                    page.append(head)
            # Completion updates the original row in place. Refresh only the
            # visible running rows without altering the history cursor.
            if watch and before is None:
                missing = set(watch).difference(item['seq'] for item in page)
                if missing:
                    slots = ','.join('?' for _ in missing)
                    page.extend(db.execute(f"""SELECT rowid AS seq,mid,role,body,stamp FROM child_messages
                        WHERE dispatch=? AND attempt=? AND sid=? AND role IN ('turn','tool')
                        AND rowid IN ({slots})""",(*key,*missing)))
                    page.sort(key=lambda item:item['seq'],reverse=True)
            for item in reversed(page):
                entry = dict(item)
                if item["role"] in ("turn", "tool"):
                    entry.update(json.loads(entry.pop("body")))
                    if entry["state"] == "running" and row["state"] != "running":
                        entry["state"] = "interrupted"
                    result.setdefault("events", []).append(entry)
                else:
                    result["messages"].append(entry)
        if sid and "selected" not in result:
            raise ValueError("Unknown child or attempt.")
    return result


def send(conversation, dispatch, *, sid, attempt, token, request, message, mode):
    import dsh_receipts
    for value in (sid, attempt, token, request):
        routing.identity(value)
    if (not isinstance(message, str) or not message.strip() or len(message) > 4000 or _SECRET.search(message)
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]",message)
            or mode not in ("steer", "followup")):
        raise ValueError("Check delivery, message length (1–4,000) and sensitive content.")

    def verify(db):
        job = _owner(db, conversation, dispatch)
        if not _exists(db):
            raise ValueError("Child unavailable.")
        prior = db.execute("SELECT * FROM child_prompts WHERE id=?", (request,)).fetchone()
        if prior:
            if tuple(prior[k] for k in ("dispatch", "attempt", "sid", "token", "mode")) != (dispatch, attempt, sid, token, mode):
                raise ValueError("Request belongs to another target.")
            if prior["message"] != (message if prior["state"] == "pending" else digest):
                raise ValueError("Request already used for different text.")
            return _receipt(prior)
        row = db.execute("""SELECT * FROM dispatch_children WHERE dispatch=? AND attempt=? AND sid=? AND token=?""",
                         (dispatch, attempt, sid, token)).fetchone()
        if not row or not _writable(db, job, row) or (row["mode"] != "continuable" and mode != "steer"):
            raise ValueError("Child offline, no longer authorized or unsupported delivery. Refresh the panel.")

    digest = hashlib.sha256(message.encode()).hexdigest()
    with routing.connection() as db:
        replay = verify(db)
        if replay:
            return replay
    # Panel visibility, a parent chat handle, or an LLM-supplied origin is not
    # proof that a local human authorized a user prompt for this child.
    if active_language() == "en":
        prompt = f"Send to this subagent?\nConversation {conversation}\nDispatch {dispatch}\nSubagent {sid}\n{mode}\n\n{message}"
    else:
        label = "当前回合" if mode == "steer" else "排队到下一回合"
        prompt = f"向这个子代理发送消息？\n对话 {conversation}\n派单 {dispatch}\n子代理 {sid}\n{label}\n\n{message}"
    dsh_receipts.confirm(prompt)
    with routing.connection(True) as db:
        replay = verify(db)
        if replay:
            return replay
        db.execute("INSERT INTO child_prompts VALUES(?,?,?,?,?,?,?,'pending',?,'','')",
                   (request, dispatch, attempt, sid, token, mode, message, routing.now_ms()))
        return _receipt(db.execute("SELECT * FROM child_prompts WHERE id=?", (request,)).fetchone())


def claim(job):
    args = job["id"], job["attempt_id"]
    query = "SELECT * FROM child_prompts WHERE dispatch=? AND attempt=? AND state='pending' ORDER BY rowid LIMIT 1"
    with routing.connection() as db:
        if not _exists(db) or not db.execute(query, args).fetchone():
            return
    with routing.connection(True) as db:
        prompt = db.execute(query, args).fetchone()
        if not prompt:
            return
        current = _owner(db, job["conversation"], args[0])
        row = db.execute("SELECT * FROM dispatch_children WHERE dispatch=? AND attempt=? AND sid=? AND token=?",
                         (*args, prompt["sid"], prompt["token"])).fetchone()
        valid = row and _writable(db, current, row)
        db.execute("UPDATE child_prompts SET state=?,reason=?,message=? WHERE id=?",
                   ("claimed" if valid else "failed", "" if valid else "expired",
                    hashlib.sha256(prompt["message"].encode()).hexdigest(), prompt["id"]))
        if valid:
            return dict(prompt, turn=row["turn"], root=row["root"])


def ack(prompt, state, *, native="", reason=""):
    if state not in ("accepted", "failed", "unknown") or (state == "accepted" and not native):
        raise ValueError("Missing native child acknowledgement.")
    with routing.connection(True) as db:
        db.execute("""UPDATE child_prompts SET state=?,native=?,reason=?
            WHERE id=? AND dispatch=? AND attempt=? AND sid=? AND token=? AND state='claimed'""",
            (state, native, reason, *(prompt[k] for k in ("id", "dispatch", "attempt", "sid", "token"))))


def panel(conversation, dispatch, action, data):
    try:
        if action == "read":
            return read(conversation, dispatch, panel=True, **data)
        if action == "send":
            return {"receipt": send(conversation, dispatch, **data)}
    except TypeError as exc:
        raise ValueError("Invalid child request.") from exc
    raise ValueError("Unknown child action.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Read one dispatch's public child messages.")
    parser.add_argument("conversation")
    parser.add_argument("dispatch")
    parser.add_argument("--sid", default="")
    parser.add_argument("--attempt", default="")
    parser.add_argument("--before", type=int)
    parser.add_argument("--native", action="store_true", help="Read the original DSH creation tree without activating it.")
    args = vars(parser.parse_args())
    if args.pop("native"):
        if args["sid"] or args["attempt"] or args["before"]:
            parser.error("--native reads an entire verified DSH dispatch.")
        result = native_history(args["conversation"], args["dispatch"])
    else:
        result = read(**args)
    print(json.dumps(result, ensure_ascii=False))
