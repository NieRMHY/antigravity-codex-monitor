"""Read per-dispatch model facts from the host transcript and DSH's native session log."""
import json
import os
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from codex_paths import dsh_home
from mcp_input import continuation_id, decode_object, unpack_native

try:
    from compression import zstd
except ImportError:
    try:
        from backports import zstd
    except ImportError:
        try:
            import zstandard as zstd
        except ImportError:
            zstd = None


EFFORT = re.compile(r"(?:-(?:tiered-)?|\s+\()(none|off|minimal|low|medium|high|xhigh|max|ultra|persistent|auto)\)?$", re.I)

# Built-in model catalog shipped by @deepseek-ai/dsh-llm-deepseek.
DSH_MODEL_NAMES = {"deepseek-flash": "DeepSeek-V4.1-Flash", "deepseek-v4-pro": "DeepSeek-V4-Pro"}


def split_model(model, effort=None):
    if not isinstance(model, str) or not model:
        return "", ""
    match = EFFORT.search(model)
    level = effort if isinstance(effort, str) else ""
    if match:
        level = level or match.group(1).lower()
        model = model[:match.start()]
    return model, level


def signature(path):
    try:
        st = path.stat()
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def _dispatch_ids(call, conversation=""):
    if not isinstance(call, dict) or not isinstance(call.get("args"), dict):
        return ()
    args = call["args"]
    name = call.get("name", "")
    tools = ("open_codex_monitor", "open_codex_monitor_batch", "continue_monitor_dispatch")
    try:
        if name == "call_mcp_tool":
            tool = str(args.get("ToolName", "")).strip('"')
            if tool not in tools or "codex-monitor" not in str(args.get("ServerName", "")).replace("_", "-"):
                return ()
            args = args.get("Arguments")
            if isinstance(args, str):
                args = decode_object(args)
        else:
            tool = next((t for t in tools if name == t or str(name).endswith("_"+t)), None)
            if not tool:
                return ()
            if "Arguments" in args:
                args = unpack_native({k: v for k, v in args.items() if k != "toolSummary"})
    except (ValueError, RecursionError):
        return ()
    if not isinstance(args, dict):
        return ()
    if tool == "continue_monitor_dispatch":
        if not args.get("reply") or not args.get("parent_dispatch_id") or args.get("origin") == "panel":
            return ()
        child = args.get("dispatch_id")
        if not child:
            import dsh_alerts
            try:
                alerts = dsh_alerts.options(args.get("receipt_policy"), args.get("notify_mode"))
                child = continuation_id({"conversation_id": conversation, **args}, alerts)
            except (ValueError, TypeError, RecursionError):
                return ()
        return (child,) if isinstance(child, str) and child != args["parent_dispatch_id"] else ()
    items = args.get("tasks") if tool == "open_codex_monitor_batch" else [args]
    if not isinstance(items, list) or len(items) > 50:
        return ()
    return tuple(t["dispatch_id"] for t in items if isinstance(t, dict) and t.get("prompt")
                 and isinstance(t.get("dispatch_id"), str))


def _dispatch_id(call):
    return next(iter(_dispatch_ids(call)), None)


@lru_cache(maxsize=24)
def _transcript(path, stamp):
    found = {}
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if "open_codex_monitor" not in line and "continue_monitor_dispatch" not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or not isinstance(rec.get("model"), str):
                    continue
                for call in rec.get("tool_calls") or ():
                    for did in _dispatch_ids(call, path.parents[2].name):
                        try:
                            ts = datetime.fromisoformat(rec["created_at"].replace("Z", "+00:00")).timestamp() * 1000
                        except (ValueError, KeyError, AttributeError, OSError, OverflowError):
                            ts = 0
                        found.setdefault(did, []).append((ts, split_model(rec["model"], rec.get("reasoning_effort"))))
    except (OSError, UnicodeError):
        pass
    return found


def transcript_paths(cid):
    if not re.fullmatch(r"[\w.-]+", cid) or cid in (".", ".."):
        return ()
    return tuple(root / cid / ".system_generated/logs" / filename for root in brain_roots()
                 for filename in ("transcript_full.jsonl", "transcript.jsonl"))


def brain_roots():
    base = Path.home() / ".gemini"
    return base / "antigravity/brain", base / "antigravity-cli/brain"


def dispatcher(job):
    for path in transcript_paths(job["conversation"]):
        stamp = signature(path)
        if stamp:
            matches = _transcript(path, stamp).get(job["id"])
            if matches:
                return min(matches, key=lambda item: abs(item[0] - job["created"]))[1]
    return "", ""


@lru_cache(maxsize=64)
def _dsh_turns(path, stamp):
    """Associate request headers with native turns, including an inherited header on resume."""
    turns = []
    model = effort = display = provider = ""
    fresh = False
    try:
        opener = zstd.open if path.suffix == ".zstd" else open
        with opener(path, "rt", encoding="utf-8") as stream:
            for line in stream:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                kind = rec.get("type")
                data = rec.get("data")
                if kind == "turn/start" and isinstance(rec.get("time"), (int, float)):
                    turns.append([rec["time"], model, effort, display, None, bool(model and not fresh)])
                    fresh = False
                elif kind in ("request/header", "model/selection") and isinstance(data, dict):
                    header = data.get("header") if kind == "request/header" else {"config": data}
                    config = header.get("config") if isinstance(header, dict) else None
                    if not isinstance(config, dict):
                        continue
                    provider = config.get("provider", "")
                    model, effort = config.get("model", ""), config.get("reasoningEffort", "")
                    display = config.get("modelDisplayName") or (
                        DSH_MODEL_NAMES.get(model, "") if config.get("provider") in ("deepseek-official", "deepseek-account") else "")
                    # A selection between turns belongs to the following request.
                    # A request header is authoritative for the current turn.
                    if kind == "model/selection" or not turns:
                        fresh = True
                    else:
                        turns[-1][1:4] = [model, effort, display]
                        turns[-1][5] = fresh = False
                elif kind == "request/context" and turns and isinstance(data, dict):
                    active = data.get("model") or model
                    if active != model or data.get("provider", provider) != provider:
                        model, provider = active, data.get("provider", "")
                        effort = display = ""
                        turns[-1][5] = False
                    if data.get("reasoningEffort"):
                        effort = data["reasoningEffort"]
                        turns[-1][5] = False
                    turns[-1][1:4] = [model, effort, display]
                elif kind == "assistant/message" and turns and isinstance(data, dict):
                    usage = data.get("usage")
                    if not isinstance(usage, dict):
                        continue
                    cached = usage.get("cacheReadTokens")
                    counts = [usage.get("inputTokens"), usage.get("outputTokens"), usage.get("cacheWriteTokens", 0)]
                    if not all(type(n) is int and n >= 0 for n in counts):
                        continue
                    uncached, output, written = counts
                    cache_known = type(cached) is int and cached >= 0
                    # DSH stores uncached input separately from cache reads and writes.
                    input_total = uncached + (cached if cache_known else 0) + written
                    total = usage.get("totalTokens", input_total + output)
                    if type(total) is not int or total < 0:
                        continue
                    if not cache_known and total >= input_total + output:
                        input_total = total - output
                    if turns[-1][4] is None:
                        turns[-1][4] = {"scope": "turn", "input": 0, "cached": 0, "output": 0, "total": 0}
                    accumulated = turns[-1][4]
                    if not cache_known:
                        accumulated.pop("cached", None)
                    elif "cached" in accumulated:
                        accumulated["cached"] += cached
                    for key, value in (("input", input_total), ("output", output), ("total", total)):
                        accumulated[key] += value
    except (OSError, EOFError, UnicodeError, KeyError, TypeError, AttributeError, ValueError, getattr(zstd, "ZstdError", OSError)):
        pass  # An active session may still be writing its last frame.
    return turns


def dsh_sessions():
    """Keep the Windows extended path local to log I/O, never pass it to DSH."""
    root = dsh_home() / "sessions"
    if os.name != "nt":
        return root
    name = str(root)
    if name.startswith(("\\\\?\\", "\\\\.\\")):
        return root
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name) if root.is_absolute() else root


def dsh_paths(sid):
    if not isinstance(sid, str) or not re.fullmatch(r"session-[\w-]+", sid):
        return ()
    return sorted(dsh_sessions().glob(f"*/{sid}/session.v*.jsonl*"), reverse=True)


def dsh(job, trace):
    return dsh_details(job, trace)[:4]


def dsh_details(job, trace):
    for path in dsh_paths(trace.get("session_id")):
        if path.suffix not in (".jsonl", ".zstd") or (path.suffix == ".zstd" and zstd is None):
            continue
        turns = _dsh_turns(path, signature(path))
        if not job["started"]:
            continue
        end = job["ended_ms"] if "ended_ms" in job.keys() else None
        matches = [row for row in turns if row[0] >= job["started"] and
                   (job["status"] == "running" or row[0] <= (end or job["updated"]))]
        if not matches:
            continue
        _, model, effort, display, usage, inherited = matches[0]
        if trace.get("goal"):
            # Count automatic rounds in this dispatch, excluding later resumes.
            counts = [row[4] for row in matches if row[4] is not None]
            if counts:
                usage = {"scope": "turn", **{
                    key: sum(item[key] for item in counts) for key in ("input", "cached", "output", "total")
                    if all(key in item for item in counts)}}
        return (*tuple(v if isinstance(v, str) else "" for v in (model, effort, display)), usage, inherited)
    return "", "", "", None, False


def labels(job, trace):
    model, effort = trace.get("dispatcher_model", ""), trace.get("dispatcher_effort", "")
    if not model or not effort:
        logged_model, logged_effort = dispatcher(job)
        model, effort = logged_model or model, logged_effort or effort
    result = {"dispatcher_model": model, "dispatcher_effort": effort}
    if job["executor"] == "dsh":
        model, effort = trace.get("model", ""), trace.get("effort", "")
        display = trace.get("model_display", "")
        logged_model, logged_effort, logged_display, usage, inherited = dsh_details(job, trace)
        if logged_model and not (inherited and model and not trace.get("model_inherited")):
            if logged_model != model or trace.get("model_inherited"):
                effort = display = ""
            model, effort = logged_model, logged_effort or effort
            display = logged_display or display
            if inherited:
                result["model_inherited"] = True
        elif trace.get("model_inherited"):
            result["model_inherited"] = True
        if usage is not None:
            result["tokens"] = usage
        result.update(model=model, model_display=display, effort=effort)
    return {key: value for key, value in result.items() if value}
