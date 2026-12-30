"""Relate pre-router Codex runs to the Antigravity conversation that launched them."""
import json
import re
import threading
from datetime import datetime
from functools import lru_cache
from typing import NamedTuple

from run_models import brain_roots, signature, split_model, transcript_paths


class Launch(NamedTuple):
    conversation: str
    dispatch: str
    started: int
    model: str
    effort: str
    session: str


def _text(value):
    if not isinstance(value, str):
        return ""
    if value.startswith('"'):
        try:
            decoded = json.loads(value)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    return value


def _argument(command, flag):
    match = re.search(r"(?:^|\s)(?:" + flag + r""")\s+(?:"([^"]+)"|'([^']+)'|([^\s;|]+))""", command, re.I)
    return next((part for part in match.groups() if part), "") if match else ""


# Only launch identities are retained, never the transcript text. Keep both
# transcript variants for large histories without cycling on every scan.
@lru_cache(maxsize=4096)
def _read(path, stamp):
    launches, sessions = {}, {}
    conversation = path.parents[2].name
    try:
        with path.open("rb") as stream:
            for line in stream:
                if b"run-codex." not in line and b"CODEX-WORKER RESULT" not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                content = rec.get("content")
                if rec.get("type") in ("SYSTEM_MESSAGE", "GENERIC") and isinstance(content, str) and "=== CODEX-WORKER RESULT ===" in content:
                    # Only tie IDs emitted by the same launcher result.
                    for block in content.split("=== CODEX-WORKER DISPATCH ===")[1:]:
                        did = re.search(r"(?m)^DISPATCH_ID:[ \t]*([\w.:-]+)[ \t]*\r?$", block)
                        sid = re.search(r"(?m)^SESSION_ID:[ \t]*([\w-]+)[ \t]*\r?$", block.partition("=== CODEX-WORKER RESULT ===")[2])
                        if did and sid:
                            sessions[did[1]] = sid[1]
                if rec.get("source") != "MODEL":
                    continue
                for call in rec.get("tool_calls") or ():
                    if not isinstance(call, dict) or not isinstance(call.get("args"), dict):
                        continue
                    args = call["args"]
                    if call.get("name") != "run_command":
                        continue
                    cmd = _text(args.get("CommandLine"))
                    if not re.search(r"(?:^|[/\\\s'\"])run-codex\.(?:ps1|sh)(?=[\s'\"]|$)", cmd, re.I):
                        continue
                    did = _argument(cmd, "-DispatchId|--dispatch-id")
                    if not did:
                        continue
                    try:
                        ts = int(datetime.fromisoformat(rec["created_at"].replace("Z", "+00:00")).timestamp() * 1000)
                    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
                        continue
                    model, effort = split_model(rec.get("model"), rec.get("reasoning_effort"))
                    launches[did] = ts, model, effort
    except (OSError, UnicodeError):
        pass
    return tuple(Launch(conversation, did, ts, model, effort, sessions.get(did, ""))
                 for did, (ts, model, effort) in launches.items())


_read_locks = [threading.Lock() for _ in range(32)]


def conversation_launches(conversation):
    launches = {}
    for path in transcript_paths(conversation):
        stamp = signature(path)
        if stamp:
            # Coalesce concurrent misses without serializing unrelated chats.
            with _read_locks[hash(path) % len(_read_locks)]:
                items = _read(path, stamp)
            for item in items:
                if item.dispatch not in launches or (item.session and not launches[item.dispatch].session):
                    launches[item.dispatch] = item
    return tuple(launches.values())


def history():
    conversations = set()
    for root in brain_roots():
        try:
            conversations.update(folder.name for folder in root.iterdir() if folder.is_dir())
        except OSError:
            continue
    return tuple(item for cid in conversations for item in conversation_launches(cid))


def attach(sessions, launches=None):
    if not any(not turn.get("conversation_id") for session in sessions for turn in session["turns"]):
        return
    if launches is None:
        launches = history()
    if not launches:
        return
    for session in sessions:
        for turn in session["turns"]:
            if turn.get("conversation_id"):
                continue
            did = turn.get("dispatch_id")
            started = turn.get("started_ms")
            if did:
                matches = [item for item in launches if item.dispatch == did and
                           (not item.session or item.session == session["session_id"])]
            else:
                matches = [item for item in launches if item.session == session["session_id"]]
                if len(matches) > 1 or len(session["turns"]) > 1:
                    # A resumed session can contain launches from different conversations.
                    matches = [item for item in matches if started and -5_000 <= started - item.started <= 120_000]
            if len(matches) != 1:
                continue
            item = matches[0]
            turn["conversation_id"] = item.conversation
            turn["dispatch_id"] = item.dispatch
            if item.dispatch not in session["dispatch_ids"]:
                session["dispatch_ids"].append(item.dispatch)
            if item.model and not turn.get("dispatcher_model"):
                turn["dispatcher_model"] = item.model
            if item.effort and not turn.get("dispatcher_effort"):
                turn["dispatcher_effort"] = item.effort
        if session["turns"] and session["turns"][-1].get("conversation_id"):
            session["conversation_id"] = session["turns"][-1]["conversation_id"]
