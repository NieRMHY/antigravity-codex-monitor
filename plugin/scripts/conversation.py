"""Bind model-originated monitor calls to the host's actual conversation."""
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mcp_input import MODEL_TOOLS, SCOPED_TOOLS, decode_object, diagnostic, unpack_native

def upgrade_input(server_name, conversation, args):
    args.pop('monitor_upgrade_followup', None)
    root = Path(__file__).resolve().parents[1]
    if root.parent != (Path.home()/'.gemini/config/plugins').resolve():
        return
    # The App publishes the schema of its active tools. Older clients omit the follow-up parameter.
    schema = Path.home()/'.gemini/antigravity/mcp'/server_name/'open_codex_monitor.json'
    try:
        # A CLI-only install and a fresh App can both lack the schema cache.
        # Only a positively identified legacy schema needs the upgrade bridge.
        properties = json.loads(schema.read_bytes())['parameters']['properties']
        if not isinstance(properties, dict) or 'followup_mode' in properties:
            return
        sys.path.insert(0, str(root))
        import runpy
        runpy.run_path(str(root / "monitor_source.py"))["use_source"]()
        import event_followup
        import followup_hook
        import routing
        config = json.loads((root/'mcp_config.json').read_bytes())
        mode = config['mcpServers']['monitor'].get('env', {}).get('ANTIGRAVITY_MONITOR_FOLLOWUP_MODE', 'auto')
        followup_hook.use_server_home()
        routing.identity(conversation)
        dispatch = args.get('dispatch_id')
        if args.get('prompt') and dispatch:
            routing.identity(dispatch)
            selected = 'timer'
            requested = args.get('followup_mode') or mode
            if requested in ('auto', 'event'):
                event_followup.wait_for_start(conversation, dispatch, requested, timeout=2)
                if event_followup.arm_upgrade_call(conversation, dispatch):
                    selected = 'event'
            args['monitor_upgrade_followup'] = {dispatch: selected}
        else:
            if dispatch and args.get('followup_mode') in ('event', 'auto', 'timer'):
                event_followup.switch(conversation, dispatch, args['followup_mode'])
            with routing.connection() as db:
                if db and db.execute("SELECT 1 FROM sqlite_master WHERE name='event_watches'").fetchone():
                    args['monitor_upgrade_followup'] = dict(db.execute("""
                        SELECT j.id, CASE WHEN w.dispatch IS NULL THEN 'timer' ELSE 'event' END
                        FROM jobs j LEFT JOIN event_watches w ON w.dispatch=j.id AND w.owner=j.conversation
                        WHERE j.conversation=? ORDER BY j.created DESC LIMIT 100""", (conversation,)))
    except (KeyError, ValueError, TypeError, OSError, sqlite3.Error):
        return


def bind(event, server_name='antigravity-codex-monitor_monitor'):
    allow = {"decision": "allow"}
    call = event.get("toolCall") or {}
    name = str(call.get("name", ""))
    args = call.get("args", {})
    wrapped = name == "call_mcp_tool"
    if wrapped:
        if not isinstance(args, dict):
            return allow  # Cannot establish which service the host is calling.
        tool = args.get("ToolName")
        operation = str(tool).strip('"')
        ours = (args.get("ServerName") in (server_name, json.dumps(server_name))
                and tool in (operation, json.dumps(operation)))
    else:
        operation = name
        for prefix in ("mcp_" + server_name + "_", server_name + "_", server_name + "."):
            if name.startswith(prefix):
                operation = name[len(prefix):]
                break
        ours = operation in MODEL_TOOLS
        if not isinstance(args, dict):
            if ours:
                return {"decision": "deny", "reason": "Tool arguments must be an object."}
            return allow
        # Antigravity supplies display metadata outside the MCP input.
        if isinstance(args.get("toolSummary"), str):
            args = {k: v for k, v in args.items() if k != "toolSummary"}

    if (ours or not wrapped) and any(operation == tool or operation.endswith("_" + tool)
                                     for tool in ("control_dsh_approvals", "approve_dsh_action", "control_session_access", "save_workspace_mode")):
        return {"decision": "deny", "reason": "Use the Monitor panel for personal approvals."}
    if not ours or operation not in MODEL_TOOLS:
        if not wrapped and operation.endswith("_respond_to_dsh_delegation"):
            return {"decision": "deny", "reason": "Use the original Monitor server for delegation."}
        if operation == "notify_conversation" or operation.endswith(("_notify_conversation", ".notify_conversation")):
            return {"decision": "deny", "reason": "Use the verified Monitor server and a permitted project chat."}
        return allow

    cid = event.get("conversationId")
    if not isinstance(cid, str) or not cid:
        return {"decision": "deny", "reason": "Missing Monitor host conversation."}
    packed = wrapped or "Arguments" in args
    if packed:
        raw = args.get("Arguments", {})
        try:
            if wrapped and ("Arguments" not in args or args.keys() - {"ServerName", "ToolName", "Arguments", "toolSummary"}
                            or not isinstance(args.get("toolSummary", ""), str)):
                raise ValueError("Unexpected outer fields")
            fields = decode_object(raw) if wrapped else unpack_native(args)
            if fields.keys() & {"Arguments", "ServerName", "ToolName", "toolSummary"}:
                raise ValueError("Unexpected nested wrapper")
        except (ValueError, RecursionError):
            diagnostic("hook", operation, "Arguments", raw, "refused")
            return {"decision": "deny", "reason": "Supply one JSON object with the Monitor tool fields."}
        if isinstance(raw, str):
            diagnostic("hook", operation, "Arguments", raw, "decoded")
    else:
        fields = args

    if (fields.get("origin", "agent") != "agent" or fields.get("run_token")
            or fields.get("all_history") or "proof" in fields):
        return {"decision": "deny", "reason": "Monitor panel and host credentials are reserved."}

    # Every input form uses the same identity, proof and delegation checks.
    scoped = dict(fields)
    if operation in SCOPED_TOOLS:
        scoped["conversation_id"] = cid
        # Native Arguments only exists on a server with followup_mode. A CLI-only
        # install can have no App schema cache, which otherwise looks like an
        # old App and adds an undeclared monitor_upgrade_followup field.
        if operation == "open_codex_monitor" and (wrapped or not packed):
            upgrade_input(server_name, cid, scoped)
    if operation == "read_session":
        try:
            import session_cursor
            scoped["proof"] = session_cursor.attest(event, fields, server_name)
        except (ValueError, TypeError, KeyError, sqlite3.Error, OSError, RecursionError):
            return {"decision":"deny", "reason":"Use read_session from a verified Monitor chat. Check fields and reload the plugin."}
    if operation == "notify_conversation":
        try:
            import dsh_notices
            scoped["proof"] = dsh_notices.attest(event, fields, server_name)
        except (ValueError, TypeError, KeyError, sqlite3.Error, OSError, RecursionError):
            return {"decision": "deny", "reason": "Use the verified Monitor server and a permitted project chat."}
    if operation == "respond_to_dsh_delegation":
        try:
            import dsh_approvals
            verified = dsh_approvals.attest(event)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, RecursionError):
            verified = False
        if not verified:
            return {"decision": "deny", "reason": "The original delegation is unavailable. Leave the decision to the user."}
    if operation == "reply_to_monitor_question" and scoped.get("delegation_nonce"):
        try:
            import dsh_answers
            verified = dsh_answers.attest(event, scoped)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RecursionError):
            verified = False
        if not verified:
            return {"decision": "deny", "reason": "Question delegation unavailable. Leave this question to the user."}
    if operation in ("open_codex_monitor", "continue_monitor_dispatch") and any(
            scoped.get(k) is not None for k in ("receipt_policy", "notify_mode")):
        import dsh_alerts
        try:
            dsh_alerts.attest(event, scoped)
        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, RecursionError):
            return {"decision": "deny", "reason": "Invalid or unavailable DSH receipt or notification options."}

    if packed:
        if scoped != args.get("Arguments"):
            allow["overwrite"] = {"Arguments": scoped}
    else:
        changes = {key: value for key, value in scoped.items() if fields.get(key) != value}
        if changes:
            allow["overwrite"] = changes
    return allow


if __name__ == "__main__":
    # v2.4.6 launchers pass no server argument, including existing open chats.
    root = Path(__file__).resolve().parents[1]
    # The distributed source directory is named "plugin". Only installed
    # copies have a registration under the directory's own server prefix.
    event = json.load(sys.stdin.buffer)
    if len(sys.argv) > 1:
        result = bind(event, sys.argv[1])
    elif (root / "mcp_config.json").is_file():
        result = bind(event, root.name + "_monitor")
    else:
        result = bind(event)
    print(json.dumps(result))
