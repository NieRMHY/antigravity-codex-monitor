"""Codex child threads. Creation is always anchored by a native spawn receipt."""
from datetime import datetime
from pathlib import Path
import json
import sqlite3
import time
import uuid

import dispatch_children as store
import rollout_compat
import routing
import session_routes

_ERRORS = (KeyError, AttributeError, TypeError, ValueError, IndexError, OSError, sqlite3.Error)
_INTERNAL = ("<subagent_notification>", "<environment_context>", "<user_instructions>", "<permissions instructions>",
             "<system-reminder>", "<app-context>", "# AGENTS.md instructions")


def _input(node, item, text, stamp):
    if not text or text.lstrip().startswith(_INTERNAL):
        return
    if node.get("task") is None:
        if text.strip() != node["prompt"].strip():
            return
        node["task"] = item["id"]
        role = "task"
    elif text in node.get("inputs", ()):
        node["inputs"].remove(text)
        role = "user"
    else:
        # Agent-originated followups are not user prompts.
        role = "agent"
    node["messages"].append(dict(mid=item["id"], role=role, body=text, stamp=stamp))


def _node(parent, sid, mode, item):
    return dict(sid=sid, parent=parent, mode=mode, created=item["id"], name=sid, state="idle",
                activity=routing.now_ms(), messages=[], turn="", token="", prompt=item.get("prompt") or "", inputs=[])


def _stamp(data, key, fallback=0):
    value = data.get(key + "Ms")
    if type(value) is int:
        return value
    seconds = data.get(key)
    return int(seconds * 1000) if type(seconds) in (float, int) else fallback


def _duration(row, end, data):
    ms = data.get("durationMs", data.get("duration_ms"))
    native = data.get("duration")
    if isinstance(native, dict) and "secs" in native:
        ms = native["secs"] * 1000 + native.get("nanos", 0) // 1000000
    if type(ms) is int and ms >= 0:
        row["duration_ms"] = ms
    elif row["stamp"] and end >= row["stamp"]:
        row["duration_ms"] = end - row["stamp"]


def _begin(node, turn, stamp):
    if node["state"] == "running":
        _end(node, "interrupted", 0, {})
    number = node.get("marker", {}).get("number", 0) + 1
    marker = dict(mid="turn/"+turn, role="turn", number=number, stamp=stamp, state="running")
    node.update(turn=turn, state="running", tools={}, marker=marker)
    node["messages"].append(marker)


def _end(node, state, stamp, data):
    node.update(state=state, token="")
    marker = node["marker"]
    marker["state"] = state
    _duration(marker, stamp, data)
    node["messages"].append(marker)
    for tool in node["tools"].values():
        if tool["state"] == "running":
            tool["state"] = "interrupted"
            node["messages"].append(tool)


def _tool(node, item, done, stamp, started=0):
    """Share the app-server and rollout projection. Never copy raw inputs, diffs or output."""
    kind = item.get("type", "").lower()
    detail = ""
    if kind == "commandexecution":
        name = "shell"
        command = item.get("command")
        if isinstance(command, list):
            detail = command[2] if len(command) == 3 and command[1] in ("-Command", "-c", "-lc") else " ".join(command)
        else:
            detail = command
    elif kind == "filechange":
        name = "apply_patch"
        changes = item.get("changes") or []
        paths = list(changes) if isinstance(changes, dict) else [c.get("path") for c in changes]
        detail = ", ".join(path for path in paths if isinstance(path, str))
    elif kind in ("mcptoolcall", "dynamictoolcall", "collabagenttoolcall"):
        name = ".".join(s for s in (item.get("server"), item.get("tool")) if isinstance(s, str)) or "tool"
    elif kind in ("websearch", "imageview", "imagegeneration"):
        name = item["type"]
    else:
        return False
    mid = "tool/" + node["turn"] + "/" + item["id"]
    tool = node["tools"].get(mid)
    if tool is None:
        tool = dict(mid=mid, role="tool", name=store.tool_preview(name)[:96], state="running",
                    stamp=_stamp(item, "startedAt", started if done else stamp))
        node["tools"][mid] = tool
    elif tool["state"] != "running":
        return False
    if detail:
        tool["detail"] = store.tool_preview(detail)
    if done:
        code = item.get("exitCode", item.get("exit_code"))
        if type(code) is int:
            tool["exit_code"] = code
        status = str(item.get("status", "")).lower()
        if status in ("cancelled", "interrupted", "aborted"):
            tool["state"] = "interrupted"
        elif (status in ("failed", "declined", "error") or code not in (None, 0)
              or item.get("success") is False or item.get("error")):
            tool["state"] = "failed"
        else:
            tool["state"] = "completed"
        _duration(tool, _stamp(item, "completedAt", stamp), item)
    node["messages"].append(tool)
    return True


class CodexChildren:
    """The app-server's parent event, child thread and active turn must all agree."""

    def __init__(self, owner):
        self.owner = owner
        self.nodes = {}
        self.lookups = {}
        self.early_turns = {}
        self.sent = {}

    def _spawn(self, parent, item):
        if (item.get("type") != "collabAgentToolCall" or item.get("tool") != "spawnAgent"
                or item.get("senderThreadId") != parent or item.get("status") != "completed"):
            return
        for sid in item.get("receiverThreadIds") or []:
            if (not isinstance(sid, str) or sid == self.owner.thread or sid in self.nodes
                    or not session_routes.UUID.fullmatch(sid)):
                continue
            receipt = dict(id=item["id"], prompt=item.get("prompt"))
            if parent != self.owner.thread:
                # Wait for the parent proof and deduplicate live and snapshot receipts.
                self.nodes[parent].setdefault("spawns", {}).setdefault(sid, receipt)
            else:
                self._lookup(parent, sid, receipt)

    def _lookup(self, parent, sid, receipt):
        if sid not in self.nodes:
            node = self.nodes[sid] = _node(parent, sid, "app-server", receipt)
            # A fast child can start before its parent's spawn receipt. Keep
            # only the turn ID and start time until the parent identifies the child.
            early = self.early_turns.pop(sid, None)
            if early:
                _begin(node, *early)
            self.lookups[self.owner.call("thread/read", dict(threadId=sid, includeTurns=True))] = node

    def _save(self, node):
        if node.get("verified"):
            recorded = store.record(self.owner.job, self.owner.thread, node)
            node["messages"].clear()
            if recorded:
                for sid, receipt in node.pop("spawns", {}).items():
                    self._lookup(node["sid"], sid, receipt)

    def _recover_turn(self, node, thread):
        # Read only the turn belonging to this exact dispatch. The snapshot
        # can overlap live notifications, so never reopen a completed turn.
        for turn in reversed(thread.get("turns") or []):
            if (turn.get("rootTurnId") != self.owner.turn or not self.owner.turn
                    or (node["turn"] and turn.get("id") != node["turn"])):
                continue
            status = turn.get("status")
            if status not in ("inProgress", "completed", "interrupted", "failed"):
                continue
            if not node["turn"]:
                _begin(node, routing.identity(turn["id"]), _stamp(turn, "startedAt"))
            # Prefer live messages for overlapping IDs (including user
            # steers). A recovered task still has to match the spawn prompt.
            live = {m["mid"]:m for m in node["messages"]}
            node["messages"] = [live.pop(node["marker"]["mid"])]
            for item in turn.get("items") or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                self._spawn(node["sid"], item)
                if item["id"] in live:
                    node["messages"].append(live.pop(item["id"]))
                elif item.get("type") == "userMessage" and not node.get("task"):
                    _input(node, item, rollout_compat.message_text(item), node["activity"])
                elif item.get("type") == "agentMessage" and item.get("text"):
                    node["messages"].append(dict(mid=item["id"], role="assistant", body=item["text"], stamp=node["activity"]))
                else:
                    tool = live.pop("tool/"+node["turn"]+"/"+item["id"], None)
                    if tool:
                        node["messages"].append(tool)
                    done = item.get("status") not in ("inProgress", "pending") and (
                        status != "inProgress" or item.get("status") is not None or item.get("success") is not None)
                    _tool(node, item, done, 0)
            node["messages"].extend(live.values())
            if node["state"] == "running" and status != "inProgress":
                _end(node, status, _stamp(turn, "completedAt"), turn)
            break

    def _response(self, msg):
        node = self.lookups.pop(msg.get("id"), None)
        if node:
            if "error" in msg and not node.get("retried"):
                # A newly created thread may not have persisted its first turn.
                node["retried"] = True
                self.lookups[self.owner.call("thread/read", dict(threadId=node["sid"], includeTurns=False))] = node
                return
            thread = msg.get("result", {}).get("thread") or {}
            if (thread.get("id") == node["sid"] and thread.get("parentThreadId") == node["parent"]
                    and thread.get("threadSource") == "subagent"
                    and Path(thread["cwd"]).samefile(self.owner.job["cwd"])):
                node.update(verified=True, name=thread.get("agentNickname") or node["sid"],
                            interactive=thread.get("canAcceptDirectInput") is True)
                self._recover_turn(node, thread)
                if node["state"] == "running" and node["interactive"] and not self.owner.end:
                    node["token"] = uuid.uuid4().hex
                self._save(node)
            return
        entry = self.sent.pop(msg.get("id"), None)
        if entry:
            prompt, _ = entry
            if msg.get("result", {}).get("turnId") == prompt["turn"]:
                store.ack(prompt, "accepted", native=prompt["turn"])
            else:
                store.ack(prompt, "failed" if "error" in msg else "unknown", reason="turn")

    def observe(self, msg):
        try:
            if "method" not in msg:
                return self._response(msg)
            if "id" in msg:
                return  # Child approval requests never run through the root.
            p = msg.get("params", {})
            sid, method = p.get("threadId"), msg["method"]
            if sid == self.owner.thread:
                if method == "item/completed" and p.get("turnId") == self.owner.turn:
                    self._spawn(sid, p["item"])
                return
            node = self.nodes.get(sid)
            turn = p.get("turn") or {}
            started = (method == "turn/started" and self.owner.turn and turn.get("rootTurnId") == self.owner.turn
                       and turn.get("status") == "inProgress")
            if not node:
                if started and session_routes.UUID.fullmatch(sid) and len(self.early_turns) < 64:
                    self.early_turns[sid] = (routing.identity(turn["id"]), _stamp(turn, "startedAt", routing.now_ms()))
                elif method == "turn/completed" and sid in self.early_turns and self.early_turns[sid][0] == turn.get("id"):
                    self.early_turns.pop(sid, None)
                return
            now = routing.now_ms()
            if started:
                if node["turn"] == turn.get("id"):
                    return
                _begin(node, routing.identity(turn["id"]), _stamp(turn, "startedAt", now))
                node["token"] = uuid.uuid4().hex if node.get("interactive") else ""
            elif method == "turn/completed" and node["turn"] == turn.get("id"):
                state = turn["status"] if turn["status"] in ("completed","interrupted") else "failed"
                _end(node, state, _stamp(turn, "completedAt", now), turn)
            elif (method in ("item/started", "item/updated", "item/completed")
                  and node["turn"] and p.get("turnId") == node["turn"]):
                item = p["item"]
                done = method == "item/completed"
                recorded = _tool(node, item, done, now)
                if not done and not recorded:
                    return
                if done and item["type"] == "agentMessage":
                    node["messages"].append(dict(mid=item["id"], role="assistant",body=item["text"],stamp=now))
                elif done and item["type"] == "userMessage":
                    _input(node,item,rollout_compat.message_text(item),now)
                elif done:
                    self._spawn(sid,item)
            else:
                return
            node["activity"] = now
            self._save(node)
        except _ERRORS:
            # A malformed or unreadable child cannot break the root session.
            return

    def poll(self):
        for rid, (prompt, deadline) in list(self.sent.items()):
            if deadline <= time.monotonic():
                store.ack(prompt, "unknown")
                del self.sent[rid]
        if not self.nodes or self.owner.end:
            return
        prompt = store.claim(self.owner.job)
        if not prompt:
            return
        node = self.nodes.get(prompt["sid"])
        if (not node or not node.get("interactive") or not node.get("verified") or prompt["mode"] != "steer"
                or node["token"] != prompt["token"] or node["turn"] != prompt["turn"] or not node["turn"]):
            store.ack(prompt, "failed", reason="expired")
            return
        node["inputs"].append(prompt["message"])
        rid = self.owner.call("turn/steer",dict(threadId=node["sid"], expectedTurnId=node["turn"],
                    input=[dict(type="text",text=prompt["message"],text_elements=[])]))
        self.sent[rid] = (prompt, time.monotonic()+20)


def _log_stamp(row):
    payload = row["payload"]
    stamp = (payload.get("started_at_ms") if payload["type"] in ("task_started", "item_started")
             else payload.get("completed_at_ms"))
    if type(stamp) is int:
        return stamp
    try:
        return int(datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp() * 1000)
    except (KeyError, ValueError, AttributeError):
        return 0


class ExecChildren:
    """Exec lacks an independent child input channel. Only project verified logs."""

    def __init__(self, job):
        self.job = job
        self.root = ""
        self.pending = {}
        self.seen = set()

    def capture(self, root, item, root_turn=""):
        if (item.get("type") not in ("collab_tool_call","CollabAgentToolCall") or item.get("tool") != "spawn_agent"
                or item.get("sender_thread_id") != root or item.get("status") != "completed"):
            return
        for sid in item.get("receiver_thread_ids", []):
            if isinstance(sid,str) and session_routes.UUID.fullmatch(sid) and sid not in self.seen and sid != root:
                self.root = self.root or root
                self.seen.add(sid)
                self.pending[sid] = (_node(root, sid, "exec", item), root_turn)

    def finish(self):
        while self.pending:
            sid, (node, root_turn) = self.pending.popitem()
            try:
                paths = list(session_routes._files(sid))
                if len(paths) != 1:
                    continue
                with paths[0][1].open("rb") as log:
                    first = json.loads(log.readline(4 << 20))
                    meta = first["payload"]
                    if (first["type"] != "session_meta" or meta["id"] != sid
                            or meta["parent_thread_id"] != node["parent"]
                            or meta["source"]["subagent"]["thread_spawn"]["parent_thread_id"] != node["parent"]
                            or not Path(meta["cwd"]).samefile(self.job["cwd"])):
                        continue
                    node["name"] = meta.get("agent_nickname") or sid
                    for line in log:
                        row = json.loads(line)
                        if row["type"] != "event_msg":
                            continue
                        p = row["payload"]
                        if p["type"] == "task_started":
                            if root_turn and root_turn != p.get("root_turn_id"):
                                if node["state"] == "running":
                                    _end(node, "interrupted", 0, {})
                                node["turn"] = ""
                                continue
                            root_turn = p.get("root_turn_id")
                            _begin(node, p["turn_id"], _log_stamp(row))
                        elif not node["turn"] or p.get("turn_id") != node["turn"]:
                            continue
                        elif p["type"] in ("task_complete", "turn_aborted"):
                            state = ("interrupted" if p["type"] == "turn_aborted" or p.get("status") == "aborted"
                                     else "failed" if p.get("status") == "failed" else "completed")
                            _end(node, state, _log_stamp(row), p)
                        elif p["type"] in ("item_started", "item_completed") and p.get("thread_id") == sid:
                            item = p["item"]
                            stamp = _log_stamp(row)
                            done = p["type"] == "item_completed"
                            _tool(node, item, done, stamp, p.get("started_at_ms") or 0)
                            if not done:
                                continue
                            now = node["activity"] = stamp or routing.now_ms()
                            if item["type"] == "UserMessage":
                                _input(node,item,rollout_compat.message_text(item),now)
                            elif item["type"] == "AgentMessage":
                                node["messages"].append(dict(mid=item["id"],role="assistant",
                                    body=rollout_compat.message_text(item),stamp=now))
                            elif item["type"] == "CollabAgentToolCall":
                                self.capture(sid,item,root_turn)
                if node["state"] == "running":
                    _end(node, "interrupted", 0, {})
                store.record(self.job, self.root, node)
            except _ERRORS:
                continue
