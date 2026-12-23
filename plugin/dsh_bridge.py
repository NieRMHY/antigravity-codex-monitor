"""Attempt-scoped DSH question files. Stdout is never a question or receipt channel."""
from monitor_language import localize
import json
import os
from pathlib import Path
import re
from urllib.parse import quote

import routing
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
        self.pending = {}
        self.seen = set()
        self.question_texts = set()

    def poll(self, session, *, exiting=False):
        attempt = self.job.get("attempt_id")
        if not attempt or not session:
            return
        for path in self.dir.glob("req-*.json"):
            qid = path.stem[4:]
            if qid in self.seen or not re.fullmatch(r"[a-f0-9-]{36}", qid):
                continue
            req = read_record(path)
            if (req.get("attempt_id") != attempt or req.get("question_id") != qid or
                    req.get("session_id") != session or not isinstance(req.get("questions"), list)):
                continue
            routing.record_question(self.job["conversation"], self.job["id"], qid, attempt_id=attempt,
                kind="approval" if req.get("approval") is True else "user_input", source="dsh_question", source_event_key="dsh:" + qid,
                reply_route="dsh_bridge", native_session_id=session, is_blocking=True, payload=req)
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
                del self.forms[qid]
                continue
            if qid in self.pending or exiting:
                continue
            reply = routing.claim_pending_reply(self.job["id"], attempt, qid)
            if not reply:
                continue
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


def steer_key(value):
    # Keep legacy lowercase filenames. Mixed case and very long IDs need a
    # disjoint namespace on case-insensitive volumes.
    import hashlib
    escaped = quote(value, safe="")
    if value != value.lower() or len(escaped) > 145:
        return "_" + hashlib.sha256(value.encode()).hexdigest()
    return escaped


class SteerBridge:
    def __init__(self, directory, job):
        self.dir = Path(directory)
        self.job = job
        self.pending = {}

    def poll(self, session, trace, *, exiting=False):
        attempt = self.job.get("attempt_id")
        if not attempt or not session:
            return False
        changed = False
        for steer_id in list(self.pending):
            steer = self.pending[steer_id]
            safe_id = steer_key(steer_id)
            ack_path = self.dir / ("sack-" + safe_id + ".json")
            ack = read_record(ack_path)
            if (ack.get("steer_id") == steer_id and ack.get("attempt_id") == attempt
                    and ack.get("session_id") == session):
                routing.mark_steer_delivered(steer_id)
                preview = steer["message"].strip().replace("\n", " ")[:180]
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
            tmp = self.dir / f"steer-{safe_id}.tmp"
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.dir / f"steer-{safe_id}.json")
        return changed
