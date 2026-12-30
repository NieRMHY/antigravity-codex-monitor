"""Attempt-scoped DSH question files. Stdout is never a question or receipt channel."""
from monitor_language import localize
import json
import os
from pathlib import Path
import re
from urllib.parse import quote

import routing
import dispatch_children
import hashlib
import sqlite3
import time
import dsh_approvals
from interaction_io import answer_values


def read_record(path):
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


class QuestionBridge:
    def __init__(self, directory, job):
        self.dir = Path(directory)
        self.job = job
        self.forms = {}
        self.timed_questions = {}
        self.pending = {}
        self.seen = set()
        self.question_texts = set()
        self.approvals = {}
        self.reports = {}
        self.prepared = {}
        self.file_changes = []

    def keep_waiting(self, qid, attempt):
        """Renew only the native form's idle timer, never the user's grant."""
        if qid not in self.timed_questions or time.monotonic() < self.timed_questions[qid]:
            return
        import dsh_answers
        with routing.connection() as db:
            row = db.execute("""SELECT * FROM dsh_decisions WHERE qid=? AND dispatch=?
                AND attempt=? AND native='ordinary' AND nonce IS NOT NULL""",
                (qid,self.job['id'],attempt)).fetchone() if dsh_answers.available(db) else None
            if not row or not dsh_answers.current(db,row):
                self.timed_questions.pop(qid)
                return
        (self.dir / f'waiting-{qid}').touch()
        self.timed_questions[qid] = time.monotonic() + 30

    def file_checks(self, attempt, session):
        """Use the private attempt directory shared with the native tool hook."""
        for path in self.dir.glob("check-*.json"):
            token=path.stem[6:]
            if not re.fullmatch(r"[a-f0-9-]{36}",token):
                continue
            response=self.dir / f"checked-{token}.json"
            if response.exists():
                continue
            request=read_record(path)
            if (request.get('attempt_id')!=attempt or request.get('session_id')!=session
                    or not request.get('call_id')):
                continue
            blocked=False
            try:
                plan=dsh_approvals.prepare_file(self.job,request)
            except (OSError,KeyError,ValueError,TypeError,MemoryError,OverflowError):
                blocked=True
                plan=None
            if plan:
                self.prepared[token]=plan
            tmp=response.with_suffix('.tmp')
            tmp.write_text(json.dumps(dict(attempt_id=attempt,session_id=session,call_id=request['call_id'],blocked=blocked,
                action=dsh_approvals.report_writer.describe_file(plan) if plan else None)),encoding='utf8')
            os.replace(tmp,response)

    def native_results(self, attempt, session):
        for qid,native in list(self.approvals.items()):
            key = dict(question_id=qid, attempt_id=attempt, session_id=session, native_id=native.get("native_id"))
            def valid(row):
                return all(row.get(k)==v for k,v in key.items())
            result = read_record(self.dir / f"native-{qid}.json")
            if not valid(result):
                continue
            outcome = result.get("outcome")
            dsh_approvals.native_decision(qid,outcome,(self.dir / f"timeout-{qid}.json").exists())
            if outcome == "allowed-once" and (native.get("tool")=="create_text_report" or native.get('file_token')):
                request = read_record(self.dir / f"execute-{qid}.json")
                if not valid(request):
                    continue
                report = self.reports.pop(qid,None)
                def current_request():
                    return (read_record(self.dir / f"native-{qid}.json")==result
                            and read_record(self.dir / f"execute-{qid}.json")==request)
                message = (dsh_approvals.consume(qid,report,request,current_request=current_request)
                           if report else "Target unavailable.")
                tmp = self.dir / f"report-{qid}.tmp"
                value=None
                if report and message==dsh_approvals.completed(report) and report.get('operation') in (None,'delete'):
                    self.file_changes.append(dict(path=str(Path(report['directory'])/report['filename']),
                                                  kind='delete' if report.get('operation') else 'add',diff=''))
                if report and message.startswith("Verified file operation: ") and report.get('operation')!='delete':
                    value=dict(path=str(Path(report['directory'])/report['filename']),
                               before=report['before'],after=report['text'])
                    if report['tool']=='write':
                        value['operation']='create' if report['before'] is None else 'update'
                tmp.write_text(json.dumps(dict(key,result=message,value=value)),encoding='utf8')
                os.replace(tmp,self.dir / f"report-{qid}.json")
            self.reports.pop(qid,None)
            del self.approvals[qid]

    def poll(self, session, *, exiting=False):
        attempt = self.job.get("attempt_id")
        if not attempt or not session:
            return
        if not exiting:
            self.file_checks(attempt,session)
        for path in self.dir.glob("req-*.json"):
            qid = path.stem[4:]
            if qid in self.seen or not re.fullmatch(r"[a-f0-9-]{36}", qid):
                continue
            req = read_record(path)
            if (req.get("attempt_id") != attempt or req.get("question_id") != qid or
                    req.get("session_id") != session or not isinstance(req.get("questions"), list)):
                continue
            if req.get("approval") is True and isinstance(req.get("native"),dict):
                token=req['native'].get('file_token')
                prepared=self.prepared.pop(token,None) if token else None
                if token and not prepared:
                    continue
                self.reports[qid] = dsh_approvals.register(self.job, req, prepared)
                self.approvals[qid] = req["native"]
            else:
                routing.record_question(self.job["conversation"], self.job["id"], qid, attempt_id=attempt,
                    kind="approval" if req.get("approval") is True else "user_input", source="dsh_question", source_event_key="dsh:" + qid,
                    reply_route="dsh_bridge", native_session_id=session, is_blocking=True, payload=req)
                if req.get("timed") and not req.get("approval"):
                    self.timed_questions[qid] = 0
            self.forms[qid] = req["questions"]
            self.question_texts.update(str(q.get("question") or q.get("title") or "").strip() for q in req["questions"])
            self.seen.add(qid)

        for qid in list(self.forms):
            req_exists = (self.dir / f"req-{qid}.json").exists()
            if qid in self.pending:
                receipt = self.pending[qid]
                ack = self.dir / ("ack-" + quote(receipt["reply_id"], safe="") + ".json")
                if read_record(ack) == receipt:
                    routing.mark_reply_delivered(receipt["reply_id"])
                    del self.pending[qid]
                    del self.forms[qid]
                    continue
            if not req_exists:
                routing.resolve_native_question(self.job["id"], attempt, qid, localize("DSH 已撤回提问"))
                self.pending.pop(qid, None)
                self.timed_questions.pop(qid, None)
                del self.forms[qid]
                continue
            if qid in self.pending or exiting:
                continue
            if qid in self.approvals and self.approvals[qid].get("delegated_until"):
                dsh_approvals.consider(qid)
            reply = routing.claim_pending_reply(self.job["id"], attempt, qid)
            if not reply:
                self.keep_waiting(qid, attempt)
                continue
            self.timed_questions.pop(qid, None)
            form = self.forms[qid]
            values = answer_values(form, reply["answers"])
            answers = []
            for question in form:
                key = question["id"]
                labels = {opt["label"] for opt in question.get("options") or []}
                selected = [v for v in values[key] if v in labels]
                custom = [v for v in values[key] if v not in labels]
                answers.append(dict(id=key, selected=selected, **({"custom": custom[0]} if custom else {})))
            receipt = dict(question_id=qid, attempt_id=attempt, session_id=session, reply_id=reply["reply_id"])
            self.pending[qid] = receipt
            tmp = self.dir / f"ans-{qid}.tmp"
            tmp.write_text(json.dumps(dict(receipt, answers=answers), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.dir / f"ans-{qid}.json")
        if self.approvals:
            self.native_results(attempt,session)


def steer_key(value):
    # Keep legacy lowercase filenames. Mixed case and very long IDs need a
    # disjoint namespace on case-insensitive volumes.
    escaped = quote(value, safe="")
    if value != value.lower() or len(escaped) > 145:
        return "_" + hashlib.sha256(value.encode()).hexdigest()
    return escaped


class SteerBridge:
    def __init__(self, directory, job):
        self.dir = Path(directory)
        self.job = job
        self.pending = {}
        self.child_pending = {}
        self.branch_stamps = {}

    def children(self, session, attempt, exiting):
        # Catalog events can arrive in either filesystem order. Insert parents
        # first and retry unavailable branches independently on the next poll.
        updates = {}
        for path in self.dir.glob("branch-*.json"):
            try:
                stamp = path.stat().st_mtime_ns
                if not exiting and self.branch_stamps.get(path) == stamp:
                    continue
                branch = read_record(path)
                if (branch.get("root") == session and branch.get("attempt") == attempt
                        and routing.is_identity(branch.get("sid")) and routing.is_identity(branch.get("parent"))):
                    updates[branch["sid"]] = (path, stamp, branch)
            except (KeyError, TypeError, OSError):
                continue
        for _ in range(len(updates)):
            ready = [sid for sid, (_, _, b) in updates.items() if b.get("parent") not in updates]
            if not ready:
                break
            for sid in ready:
                path, stamp, branch = updates.pop(sid)
                try:
                    if dispatch_children.record(self.job, session, branch):
                        self.branch_stamps[path] = stamp
                except (KeyError, TypeError, ValueError, OverflowError, OSError, sqlite3.Error):
                    continue
        for key, (prompt, deadline) in list(self.child_pending.items()):
            ack = read_record(self.dir / f"child-out-{key}.json")
            if (all(ack.get(k) == prompt[k] for k in ("id","attempt","root","sid","token","mode"))
                    and ack.get("state") in ("accepted","failed","unknown")
                    and isinstance(ack.get("reason",""),str) and isinstance(ack.get("native",""),str)
                    and (ack["state"] != "accepted" or routing.is_identity(ack.get("native")))):
                dispatch_children.ack(prompt, ack["state"], native=ack.get("native",""), reason=ack.get("reason",""))
            elif exiting or time.monotonic() >= deadline:
                dispatch_children.ack(prompt, "unknown")
            else:
                continue
            del self.child_pending[key]
        if not exiting and self.branch_stamps:
            while len(self.child_pending) < 4:
                prompt = dispatch_children.claim(self.job)
                if not prompt:
                    break
                key = hashlib.sha256(prompt["id"].encode()).hexdigest()
                prompt["expires"] = routing.now_ms() + 20000
                self.child_pending[key] = (prompt, time.monotonic() + 20)
                tmp = self.dir / f"child-in-{key}.tmp"
                tmp.write_text(json.dumps(prompt), encoding="utf-8")
                os.replace(tmp, tmp.with_suffix(".json"))

    def poll(self, session, trace, *, exiting=False):
        attempt = self.job.get("attempt_id")
        if not attempt or not session:
            return False
        self.children(session, attempt, exiting)
        changed = False
        for steer_id in list(self.pending):
            steer = self.pending[steer_id]
            safe_id = steer_key(steer_id)
            ack_path = self.dir / ("sack-" + safe_id + ".json")
            ack = read_record(ack_path)
            if (ack.get("steer_id") == steer_id and ack.get("attempt_id") == attempt
                    and ack.get("session_id") == session):
                if steer.get("peer") and ack.get("state") not in (None, "accepted"):
                    reason = "peer_turn_ended" if ack.get("state") == "unavailable" else "unconfirmed_steer"
                    routing.mark_steer_failed(steer_id, reason)
                    del self.pending[steer_id]
                    continue
                routing.mark_steer_delivered(steer_id)
                preview = steer_id if steer.get("peer") else steer["message"].strip().replace("\n", " ")[:180]
                trace["events"].append(dict(kind="commentary", ts="",
                    text=localize("插队指令已送达：{0}", preview)))
                trace["last_event_ms"] = routing.now_ms()
                del self.pending[steer_id]
                changed = True
        if exiting:
            return changed
        while len(self.pending) < 4:
            steer = routing.claim_pending_steer(self.job["id"], attempt)
            if not steer:
                break
            steer_id = steer["steer_id"]
            safe_id = steer_key(steer_id)
            self.pending[steer_id] = steer
            payload = dict(steer_id=steer_id, attempt_id=attempt, session_id=session, sequence=steer["sequence"],
                           message=steer["message"], delivery_mode=steer["delivery_mode"])
            if re.fullmatch("peer-[a-f0-9]{64}", steer_id) and steer["fallback"] == "fail":
                payload["peer"] = steer["peer"] = True
            tmp = self.dir / f"steer-{safe_id}.tmp"
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.dir / f"steer-{safe_id}.json")
        return changed
