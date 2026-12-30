"""Monitor loading preferences. Only public tools' eager flags belong to this policy."""
import copy
import json

if __package__:
    from .codex_paths import monitor_connection
    from .mcp_input import MODEL_TOOLS
else:
    from codex_paths import monitor_connection
    from mcp_input import MODEL_TOOLS

OPEN, CONTINUE = "open_codex_monitor", "continue_monitor_dispatch"
CORE = (OPEN, CONTINUE)
MODES = {"recommended": CORE, "open": (OPEN,), "continue": (CONTINUE,), "lazy": ()}
RECORD = ".monitor-tool-loading.json"
CONFIG = "mcp_config.json"
SERVER_SCRIPT = "${PLUGIN_ROOT}/server.py"
# Antigravity Desktop 2.43.1, v2.8.15 declarations. Preview estimates, never a gate.
_COSTS = {
    "open_codex_monitor_batch": (516, 9),
    OPEN: (915, 7), CONTINUE: (884, 9), "get_dispatch_status": (559, 7),
    "set_monitor_executor": (390, 8), "reply_to_monitor_question": (791, 9),
    "steer_monitor_dispatch": (562, 8), "cancel_monitor_dispatch": (773, 9),
    "list_dsh_models": (264, 6), "list_codex_models": (257, 7),
    "list_dsh_workspaces": (226, 7), "manage_dsh_workspace": (560, 8),
    "list_codex_sessions": (312, 7), "list_dsh_sessions": (332, 7),
    "read_session": (1193, 5), "notify_conversation": (614, 7),
    "respond_to_dsh_delegation": (376, 9),
}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key in Monitor configuration")
    return obj


def read(root, name=CONFIG):
    path = root / name
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("Redirected Monitor configuration: " + name)
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def parse(raw):
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        if not isinstance(value, dict):
            raise ValueError
        json.dumps(value, allow_nan=False)
        return value
    except (ValueError, RecursionError):
        raise ValueError("Invalid Monitor JSON or duplicate keys") from None


def connection(config, *, installed=False):
    servers = config.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("Invalid mcpServers")
    name = monitor_connection(config)
    owned = [key for key, value in servers.items() if isinstance(value, dict)
             and isinstance(value.get("args"), list) and SERVER_SCRIPT in value["args"]
             and (key == "monitor" or "--monitor-connection=" + key in value["args"])]
    if len(owned) > 1 or (installed and owned != [name]):
        raise ValueError("Cannot identify a unique Monitor registration")
    entry = servers.get(name, {})
    if (not isinstance(entry, dict) or not isinstance(entry.get("args", []), list)
            or not all(isinstance(a, str) for a in entry.get("args", []))
            or not isinstance(entry.get("command", ""), str)):
        raise ValueError("Invalid Monitor server entry")
    if (entry.get("serverUrl") or entry.get("url") or
            (entry.get("args") and SERVER_SCRIPT not in entry["args"])):
        raise ValueError("MCP service name already in use")
    if not isinstance(entry.get("env", {}), dict):
        raise ValueError("Invalid Monitor server environment")
    flags(entry)
    return name, entry


def flags(entry):
    if type(entry.get("disabled", False)) is not bool:
        raise ValueError("Invalid Monitor disabled flag")
    tools = entry.get("tools", {})
    if not isinstance(tools, dict):
        raise ValueError("Invalid Monitor tools")
    out = {}
    for key in MODEL_TOOLS:
        item = tools.get(key, {})
        if not isinstance(item, dict) or ("eager" in item and type(item["eager"]) is not bool):
            raise ValueError("Invalid Monitor tools." + key + ".eager")
        out[key] = item.get("eager")
    for field in ("enabledTools", "disabledTools"):
        values = entry.get(field, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError("Invalid " + field)
    return out


def changes(entry, desired):
    old = flags(entry)
    tools = entry.get("tools", {})
    return {name: {"was": old[name], "now": val, "created": name not in tools}
            for name, val in desired.items() if old[name] is not val}


def merge(entry, edits, *, undo=False):
    tools = entry.setdefault("tools", {})
    conflicts = []
    for name, edit in edits.items():
        if undo and tools.get(name, {}).get("eager") is not edit["now"]:
            conflicts.append(name)
            continue
        val = edit["was" if undo else "now"]
        item = tools.setdefault(name, {})
        if val is None:
            item.pop("eager", None)
            if not item and edit["created"]:
                del tools[name]
        else:
            item["eager"] = val
    return conflicts


def defaults(entry, previous="", *, keep=False):
    # Preserve explicit opt-outs, allowlists and custom loading on rename.
    old_name, new_name = "read_dsh_session", "read_session"
    tools = entry.get("tools", {})
    if old_name in tools:
        prior = tools.pop(old_name)
        if not isinstance(prior,dict):
            raise ValueError("Invalid legacy session loading")
        tools[new_name] = {**prior, **tools.get(new_name,{})}
    for field in ("disabledTools","enabledTools"):
        if old_name in entry.get(field,[]):
            entry[field] = list(dict.fromkeys(new_name if v==old_name else v for v in entry[field]))
    old = flags(entry)
    legacy = (previous in ("2.8.13", "2.8.14") and not keep
              and entry.get("tools") in ({n: {"eager": True} for n in MODEL_TOOLS if n != "open_codex_monitor_batch"},
                                        {n: {"eager": True} for n in MODEL_TOOLS}))
    edits = changes(entry, {n: n in CORE for n in MODEL_TOOLS if legacy or old[n] is None})
    merge(entry, edits)
    return edits if legacy else {}


def summary(entry):
    values = flags(entry)
    enabled = entry.get("enabledTools", [])
    blocked = [n for n in MODEL_TOOLS if entry.get("disabled") is True or
               (enabled and n not in enabled) or n in entry.get("disabledTools", [])]
    eager = [n for n in MODEL_TOOLS if values[n] and n not in blocked]
    lazy = [n for n in MODEL_TOOLS if not values[n] and n not in blocked]
    mode = next((key for key, names in MODES.items() if set(eager) == set(names)), "custom")
    estimate = sum(_COSTS[n][0 if n in eager else 1] for n in eager + lazy)
    return dict(mode=mode, eager=eager, lazy=lazy, disabled=blocked, estimated_tokens=estimate)


def history(raw, entry):
    """Only loading deltas are stored. A prepared write may have stopped before replacement."""
    if raw is None:
        return []
    obj = parse(raw)
    rows = obj.get("undo")
    pending = obj.get("pending")
    if (obj.get("format") != 1 or not isinstance(rows, list) or len(rows) > 8
            or pending not in (None, "change", "undo") or (pending and not rows)):
        raise ValueError("Invalid Monitor loading history")
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"kind", "edits"} or row["kind"] not in ("migration", "change")
                or not isinstance(row["edits"], dict) or not row["edits"]):
            raise ValueError("Invalid Monitor loading record")
        if "read_dsh_session" in row["edits"]:
            legacy = row["edits"].pop("read_dsh_session")
            row["edits"].setdefault("read_session",legacy)
        for n, e in row["edits"].items():
            if (n not in MODEL_TOOLS or not isinstance(e, dict) or set(e) != {"was", "now", "created"}
                    or type(e.get("now")) is not bool or e["now"] is e["was"]
                    or type(e.get("created")) is not bool or "was" not in e
                    or (e["was"] is not None and type(e["was"]) is not bool)):
                raise ValueError("Invalid Monitor loading delta")
    # Only an interrupted transaction can be discarded automatically. Manual edits
    # to a committed change must never cause undo to target an older change.
    if pending:
        values = flags(entry)
        if not any(values[n] is e["now"] for n, e in rows[-1]["edits"].items()):
            rows.pop()
    return rows


def record(rows, *, pending=None):
    data = {"format": 1, "undo": rows[-8:]}
    if pending:
        data["pending"] = pending
    return (json.dumps(data, indent=2) + "\n").encode()


def preview(entry, rows, *, mode=None, enable=None, disable=None, undo=False):
    new = copy.deepcopy(entry)
    stack = list(rows)
    conflicts = []
    if undo:
        if not stack:
            raise ValueError("No saved loading change to undo")
        edits = stack.pop()["edits"]
        conflicts = merge(new, edits, undo=True)
    else:
        desired = {k: k in MODES[mode] for k in MODEL_TOOLS} if mode else {}
        if enable or disable:
            name = enable or disable
            if name not in MODEL_TOOLS:
                raise ValueError("Unknown Monitor model tool")
            desired[name] = bool(enable)
        edits = changes(new, desired)
        if edits:
            stack.append(dict(kind="change", edits=edits))
        merge(new, edits)
    before, after = summary(entry), summary(new)
    report = dict(before=before, after=after, changed=[n for n in edits if n not in conflicts],
                  conflicts=conflicts, estimated_token_delta=after["estimated_tokens"]-before["estimated_tokens"],
                  applied=False, reload_required=False)
    return new, stack, report


def local_status(root):
    try:
        raw = read(root)
        if raw is None:
            return {"status": "missing"}
        name, entry = connection(parse(raw), installed=True)
        rows = history(read(root, RECORD), entry)
        return dict(status="config_only", server=root.name+"_"+name, **summary(entry),
                    undo_available=bool(rows), migrated=any(r["kind"] == "migration" for r in rows))
    except (ValueError, OSError, RuntimeError):
        return {"status": "invalid"}
