"""Bounded local readers and explicit projections of public session events."""

from datetime import datetime
import json
import os
import re
import subprocess
import time

import rollout_compat
import run_models
from session_cursor import digest, encode

READ_ERRORS = (
    OSError,
    EOFError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    IndexError,
    RecursionError,
    OverflowError,
    getattr(run_models.zstd, "ZstdError", OSError),
)
LIMIT = 32 << 20
SECRET = re.compile(
    r"(?i)password|passwd|api[_-]?key|secret|authorization|cookie|token|proof|nonce|"
    r"encrypted_content|private[_ -]?key|approval[_-]?bridge|system[_-]?prompt|reasoning|密码|密钥"
)
CREDENTIALS = re.compile(
    r"(?is)-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?(?:-----END [^-\r\n]*PRIVATE KEY-----|\Z)"
    r"|\b(?:bearer|basic)\s+[\w./+=~-]+|\b(?:sk-|gh[pousr]_|github_pat_|AIza|proof\.|v1\.)[\w.-]{8,}"
    r"|https?://[^\s\"'<>]*[?@][^\s\"'<>]*"
    r"|(?:[\w-]{0,48}(?:password|passwd|secret|api[_-]?key|authorization|cookie|token|proof|nonce|密钥|密码))"
    r"""["']?\s*(?:[:=：]|\s)\s*(?:(?:bearer|basic)\s+)?(?:"[^"]*"|'[^']*'|[^\s,;}]+)"""
)
CONTEXT = (
    "<system",
    "<environment_context",
    "<permissions",
    "<user_instructions",
    "<app-context",
    "<developer",
    "<turn_aborted",
    "# agents.md instructions",
    "<subagent_notification",
)


def clean(value):
    if isinstance(value, dict):
        return {clean(str(k)): ("[redacted]" if SECRET.search(str(k)) else clean(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(x) for x in value]
    if not isinstance(value, str):
        return value
    text = value.encode("utf8", "replace").decode()
    if text.lstrip().lower().startswith(CONTEXT):
        return "[internal context]"
    if re.search(
        r'(?i)(?:approval[_-]?bridge|encrypted_content|system[_-]?prompt|private[_-]?key|reasoning_content)\s*["\x27]?\s*[:=]',
        text,
    ):
        return "[redacted]"
    if not SECRET.search(text) and not re.search(
        r"(?i)sk-|bearer |basic |gh[pousr]_|github_pat_|AIza|proof\.|v1\.|https?://|-----BEGIN ", text
    ):
        return text
    return CREDENTIALS.sub("[redacted]", text)


def safe_text(value):
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    value = clean(value)
    return value if isinstance(value, str) else encode(value)


def stamp(value):
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("timezone required")
        return int(dt.timestamp() * 1000)
    return int(value) if type(value) in (int, float) else None


def trusted(path, root):
    """Reject redirects, including Windows directory junctions and hard links."""
    if not path.is_relative_to(root) or root.resolve() != root or path.resolve(strict=True) != path:
        return False
    return path.is_file() and path.stat().st_nlink == 1


def records(path, root, check, *, header=False):
    if not trusted(path, root):
        raise ValueError("untrusted log")
    before = path.stat()
    opener = run_models.zstd.open if path.suffix in (".zst", ".zstd") else open
    size = 0
    with path.open("rb") as raw:
        if not os.path.samestat(before, os.fstat(raw.fileno())):
            raise ValueError("changed log")
        with opener(raw, "rb") if opener is not open else raw as stream:
            while True:
                check()
                line = stream.readline((8 << 20) + 1)
                if not line:
                    break
                size += len(line)
                if len(line) > 8 << 20 or size > LIMIT:
                    raise ValueError("log too large")
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    if not line.endswith(b"\n"):
                        break
                    raise
                if not isinstance(record, dict):
                    raise ValueError("invalid record")
                yield record
                if header:
                    return
    after = path.stat()
    if (
        not os.path.samestat(before, after)
        or after.st_size != before.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise ValueError("unstable log")


def live(ids, check, children=False, discover=False, *, summaries=False):
    """One SDK request per query, never one process per dispatch."""
    import dsh_automation
    import dsh_native
    import routing

    host = dsh_native.descriptor() or dsh_automation.sdk_descriptor()
    body = dict(action="sessionEvents", sessions=ids, children=children, discover=discover, summaries=summaries)
    check()
    if host:
        if not host.get("sessionEvents"):
            return {}
        rows = dsh_native.desktop_rows(dict(body, host=host), timeout=3)
        try:
            for row in rows:
                check()
                if row.get("type") == "result":
                    return row["data"]
        finally:
            rows.close()
    elif ids or discover:
        env = routing.codex_environment()
        with subprocess.Popen(
            dsh_native.sdk_args(env, dsh_native.ROOT),
            cwd=dsh_native.ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=dsh_native.FLAGS,
        ) as proc:
            deadline = time.monotonic() + 4
            data = encode(body).encode()
            try:
                while time.monotonic() < deadline:
                    check()
                    try:
                        out, _ = proc.communicate(data, timeout=0.2)
                        for line in out.splitlines():
                            if line.startswith(b"{"):
                                row = json.loads(line)
                                if row.get("type") == "result":
                                    return row["data"]
                        break
                    except subprocess.TimeoutExpired:
                        data = None
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
    return {}


def blocks(content):
    if isinstance(content, str):
        return content
    return "\n".join(
        b["text"]
        for b in content or []
        if isinstance(b, dict)
        and b.get("type", "text") in ("text", "input_text", "output_text")
        and isinstance(b.get("text"), str)
    )


def match_exec(rows, jobs):
    """Exec doesn't publish a turn ID in thread.started. Require a unique
    native task boundary, exact original user input and the dispatch window."""
    missing = [j for j in jobs if not j["native_turn_id"] and j["match_prompt"] and j["started"]]
    if not missing:
        return
    tid = None
    candidates = {}
    for e in rows:
        p = e.get("payload") or {}
        if e.get("type") == "event_msg" and p.get("type") == "task_started":
            tid = p.get("turn_id")
            start = stamp(e.get("timestamp"))
            if tid and start:
                candidates[tid] = (start, set())
        elif e.get("type") == "event_msg" and p.get("type") in ("turn_aborted", "task_complete"):
            tid = None
        elif tid in candidates and e.get("type") == "response_item" and p.get("role") == "user":
            candidates[tid][1].add(blocks(p.get("content")).strip())
        elif tid in candidates and e.get("type") == "event_msg" and p.get("type") == "user_message":
            candidates[tid][1].add(str(p.get("message", "")).strip())
    for job in missing:
        matches = [
            t
            for t, (ts, prompts) in candidates.items()
            if job["started"] <= ts < job["until"]
            and (job["status"] == "running" or ts <= job["updated"])
            and job["match_prompt"].strip() in prompts
        ]
        if len(matches) == 1:
            job["native_turn_id"] = matches[0]


def child_turns(rows, root_turn):
    """Exclude inherited context and later child turns from other tasks."""
    active = False
    selected = []
    for e in rows:
        p = e.get("payload") or {}
        if e.get("type") == "event_msg" and p.get("type") == "task_started":
            active = bool(root_turn and p.get("root_turn_id") == root_turn)
        if active:
            selected.append(e)
        if e.get("type") == "event_msg" and p.get("type") in ("task_complete", "turn_aborted"):
            active = False
    if not selected:
        raise ValueError("missing child boundary")
    return selected


def public_summary(source, record):
    """Project only typed public summaries. Never fall back to a reasoning body."""
    def visible_item(item):
        return (isinstance(item, dict) and item.get("visibility", "public") in ("public", "user_visible")
                and item.get("user_visible", True) is True and item.get("hidden", False) is False
                and item.get("channel") in (None, "public", "final", "commentary"))

    if not visible_item(record):
        return ""
    kind = record.get("type")
    if source == "codex" and kind == "response_item":
        payload = record.get("payload")
        if not visible_item(payload) or payload.get("type") != "reasoning":
            return ""
        # Only the structured summary_text items are public in this format.
        parts = payload.get("summary")
        allowed = ("summary_text",)
    elif source == "dsh" and kind == "assistant/message":
        data = record.get("data")
        message = data.get("message") if visible_item(data) else None
        if not visible_item(message):
            return ""
        parts = message.get("content")
        allowed = ("thinking_summary", "reasoning_summary")
    elif source == "antigravity" and kind in ("PLANNER_RESPONSE", "assistant"):
        parts = record.get("content")
        allowed = ("thinking_summary", "reasoning_summary")
    else:
        return ""
    if not isinstance(parts, list):
        return ""
    texts = []
    for part in parts:
        if not visible_item(part) or part.get("type") not in allowed:
            continue
        if source != "codex" and not (part.get("visibility") in ("public", "user_visible")
                                      or part.get("user_visible") is True):
            continue
        text = part.get("text")
        if isinstance(text, str) and text.strip():
            text = safe_text(text)
            if text != "[internal context]":
                texts.append(text)
    return "\n".join(texts)


def visible(rows, source, sid, jobs, args, unrestricted, check, links):
    """Scope before formatting. Native turns are selected by identity, never by cwd."""
    result, calls, duplicates, aliases = [], {}, set(), set()
    turn = None
    model = None
    allowed = unrestricted or source == "antigravity"
    matched = allowed
    tids = {j["native_turn_id"] for j in jobs if j["native_turn_id"]}
    rpc = {j["request"] for j in jobs if j["request"]}
    seqs = {j["user_seq"] for j in jobs if j["user_seq"] is not None}
    start_times = [
        (j["started"], j["until"]) for j in jobs if j["started"] and not j["request"] and j["user_seq"] is None
    ]
    if source == "dsh" and not unrestricted and start_times:
        # A time window is only a fallback for one unambiguous legacy turn.
        starts = [stamp(e.get("time")) for e in rows if e.get("type") == "turn/start"]
        start_times = [
            (lo, hi) for lo, hi in start_times if sum(lo <= ts < hi for ts in starts if ts is not None) == 1
        ]
    if source == "codex" and not unrestricted and not tids:
        return [], None, "ambiguous_turn"
    if source == "codex":
        # Prefer response items for messages, and the richer execution records
        # for calls. Never combine identical messages from different turns.
        for e in rows:
            p = e.get("payload") or {}
            if e.get("type") == "event_msg" and p.get("type") in ("exec_command_begin", "exec_command_end"):
                aliases.add((p.get("call_id"), p["type"].endswith("end")))
    message_forms = {}
    for index, e in enumerate(rows):
        if index % 128 == 0:
            check()
        kind = e.get("type")
        data = e.get("data") or {}
        p = e.get("payload") or {}
        seq = e.get("seq", e.get("step_index", index))
        if type(seq) != int:
            seq = index
        ts = stamp(e.get("timestamp", e.get("created_at", e.get("time"))))
        if source == "codex":
            action = p.get("type")
            tid = (p.get("turn_attribution") or {}).get("turn_id") or p.get("turn_id")
            if kind == "turn_context" or (kind == "event_msg" and action == "task_started"):
                turn = tid
                allowed = unrestricted or bool(tid and tid in tids)
                if allowed:
                    model = p.get("model") or model
            if tid and tid != turn and not unrestricted:
                continue
            if kind == "event_msg" and action in ("task_complete", "turn_aborted"):
                allowed = unrestricted
                turn = None
                continue
        elif source == "dsh":
            if kind == "turn/start":
                turn = str(data.get("turn", seq))[:128]
                allowed = unrestricted or any(lo <= ts < hi for lo, hi in start_times if ts is not None)
            if (
                kind == "user/message"
                and (data.get("source") or {}).get("kind") == "user"
                and not unrestricted
            ):
                anchor = data["source"].get("rpcId")
                if rpc or seqs:
                    allowed = anchor in rpc or (not anchor and seq in seqs)
            if kind == "turn/end":
                allowed = unrestricted
                turn = None
                continue
            if kind == "request/context" and allowed:
                model = data.get("model") or model
        else:
            turn = e.get("turn_id")
            model = e.get("model") or model
        if not allowed:
            continue
        matched = True
        if source == "dsh" and kind == "subagent/catalog" and data.get("mode") != "external":
            links.append((data.get("childId"), data.get("childCreatedAt")))
        if (
            source == "codex"
            and kind == "event_msg"
            and action == "collab_agent_spawn_end"
            and p.get("new_thread_id")
        ):
            links.append((p["new_thread_id"], turn))
        if source == "codex" and kind == "event_msg" and action == "item_completed":
            item = p.get("item") or {}
            if (
                item.get("type") == "CollabAgentToolCall"
                and item.get("status") == "completed"
                and item.get("tool") == "spawn_agent"
                and item.get("sender_thread_id") == sid
            ):
                links.extend((branch, turn) for branch in item.get("receiver_thread_ids", []))

        def emit(what, content, **extra):
            if what not in ("user", "assistant", "thinking_summary") and args["detail"] == "messages":
                return
            if args["seq"] is not None and seq <= args["seq"]:
                return
            if any(
                bound is not None and (ts is None or (ts < bound if left else ts >= bound))
                for left, bound in ((True, args["since"]), (False, args["until"]))
            ):
                return
            text = safe_text(content)
            if what in ("user", "assistant"):
                if not text or text == "[internal context]":
                    return
                if source == "codex":
                    signature = (turn, what, text)
                    if message_forms.setdefault(signature, kind) != kind:
                        return
            key = extra.get("call_id") or seq
            identity = digest([source, sid, turn, what, key, seq if not extra.get("call_id") else None])
            if identity in duplicates:
                return
            duplicates.add(identity)
            result.append(
                dict(id=identity, type=what, seq=seq, time=ts, turn_id=clean(turn), content=text, **extra)
            )

        def tool(cid, name, value, *, output=False, code=None, failed=False, truncated=False):
            cid = clean(str(cid or f"event-{seq}"))[:160]
            name = clean(str(name or calls.get(cid) or "tool"))[:128]
            if not output:
                calls[cid] = name
            # A prior inspection is itself untrusted. Never recursively echo a
            # different caller's grants, cursor or results via a tool transcript.
            if name == "run_code" and not output and "read_session" in str(value):
                calls[cid] = "read_session"
            if (
                name.endswith(("read_session", "read_dsh_session", "control_session_access"))
                or calls.get(cid) == "read_session"
                or output
                and "next_cursor" in str(value)
                and "sessions" in str(value)
            ):
                value = "[session query]"
            if isinstance(value, str) and value.lstrip().startswith("{"):
                try:
                    decoded = json.loads(value)
                    if isinstance(decoded, dict):
                        value = decoded
                except ValueError:
                    pass
            if output:
                if isinstance(value, dict):
                    code = value.get("exit_code", value.get("exitCode", code))
                    failed = failed or bool(value.get("isError") or value.get("error"))
                if isinstance(value, str):
                    marker = re.search(r"\[exit code: (-?\d+)\]\s*$", value)
                    if marker:
                        code = int(marker[1])
                if type(code) != int:
                    code = None
                failed = failed or code not in (None, 0)
            elif isinstance(value, dict) and args["detail"] == "summary":
                value = {
                    k: v
                    for k, v in value.items()
                    if k in ("file_path", "path", "command", "cmd", "cwd", "query", "description", "url")
                }
            text = safe_text(value)
            source_truncated = bool(truncated)
            shortened = False
            if args["detail"] == "summary":
                if output and not failed:
                    text = ""
                elif len(text) > 512:
                    text = text[:250] + " … " + text[-250:] if output else text[:510] + "…"
                    shortened = True
            emit(
                "tool_result" if output else "tool_call",
                text,
                call_id=cid,
                tool=name,
                status=("failed" if failed else "completed") if output else "running",
                exit_code=code if output else None,
                source_truncated=source_truncated,
                summary_truncated=shortened,
            )

        if args["include_thinking"] and (summary := public_summary(source, e)):
            emit("thinking_summary", summary)

        if source == "antigravity":
            if kind in ("USER_INPUT", "PLANNER_RESPONSE", "user", "assistant") and not e.get("tool_result"):
                emit("user" if kind in ("USER_INPUT", "user") else "assistant", blocks(e.get("content")))
            if kind in ("PLANNER_RESPONSE", "assistant", "TOOL_CALL"):
                for n, c in enumerate(e.get("tool_calls") or []):
                    name = c.get("name")
                    value = c.get("args", {})
                    if name == "call_mcp_tool" and isinstance(value, dict):
                        name = str(value.get("ToolName", "")).strip('"')
                        value = value.get("Arguments", {})
                    tool(c.get("id") or c.get("call_id") or f"{seq}-{n}", name, value)
            if (
                kind in ("TOOL_RESULT", "MCP_TOOL", "MCP_TOOL_RESULT", "RUN_COMMAND", "TOOL_RESPONSE", "tool")
                and e.get("tool_result") is not None
            ):
                value = e["tool_result"]
                meta = value if isinstance(value, dict) else {}
                tool(
                    meta.get("call_id") or meta.get("tool_call_id") or e.get("tool_call_id"),
                    meta.get("name") or e.get("tool_name"),
                    meta.get("output", meta.get("content", meta.get("result", meta.get("error", ""))))
                    if meta
                    else value,
                    output=True,
                    failed=e.get("status") in ("ERROR", "FAILED") or bool(meta.get("is_error")),
                    code=meta.get("exit_code"),
                    truncated=meta.get("truncated"),
                )
        elif source == "dsh":
            msg = data.get("message") or {}
            if kind == "user/message" and (data.get("source") or {}).get("kind") == "user":
                emit("user", blocks(data.get("content")))
            elif kind == "assistant/message":
                emit("assistant", blocks(msg.get("content") or data.get("text")))
            elif kind == "tool/call":
                tool(data.get("callId"), data.get("name"), data.get("arguments", {}))
            elif kind == "tool/result":
                tool(
                    msg.get("toolCallId") or data.get("callId"),
                    msg.get("toolName"),
                    blocks(msg.get("content")) or data.get("output", ""),
                    output=True,
                    code=msg.get("exitCode", data.get("exitCode")),
                    failed=msg.get("isError"),
                    truncated=data.get("truncated") or msg.get("truncated"),
                )
        elif kind == "response_item":
            cid = p.get("call_id") or p.get("id")
            if (
                action == "message"
                and p.get("role") in ("user", "assistant")
                and p.get("channel") != "analysis"
            ):
                emit(p["role"], blocks(p.get("content")))
            elif (
                action in ("function_call", "custom_tool_call", "local_shell_call")
                and (cid, False) not in aliases
            ):
                tool(cid, p.get("name"), p.get("arguments", p.get("input", p.get("action", {}))))
            elif action in ("function_call_output", "custom_tool_call_output") and (cid, True) not in aliases:
                value = p.get("output", "")
                text, code = rollout_compat.shell_result(value)
                tool(
                    cid,
                    None,
                    text if text or not isinstance(value, dict) else value,
                    output=True,
                    code=code,
                    failed=p.get("is_error"),
                    truncated=p.get("truncated"),
                )
        elif kind == "event_msg":
            if action in ("agent_message", "user_message"):
                emit("assistant" if action == "agent_message" else "user", p.get("message", ""))
            elif action == "exec_command_begin":
                tool(p.get("call_id"), "shell", {"command": p.get("command"), "cwd": p.get("cwd")})
            elif action == "exec_command_end":
                tool(
                    p.get("call_id"),
                    "shell",
                    {k: p[k] for k in ("stdout", "stderr", "aggregated_output") if k in p},
                    output=True,
                    code=p.get("exit_code"),
                    failed=p.get("status") == "failed",
                    truncated=p.get("truncated"),
                )
            elif action == "error":
                emit("error", safe_text(p.get("message", ""))[:512])
    return (
        result,
        clean(model)[:128] if isinstance(model, str) else None,
        None if matched else "ambiguous_turn",
    )
