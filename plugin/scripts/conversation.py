"""Bind model-originated monitor calls to the host's actual conversation."""
import json
from pathlib import Path
import sqlite3
import sys

def upgrade_input(server_name, conversation, args):
    args.pop('monitor_upgrade_followup', None)
    root = Path(__file__).resolve().parents[1]
    if root.parent != (Path.home()/'.gemini/config/plugins').resolve():
        return
    # The App publishes the schema of its active tools. Older clients omit the follow-up parameter.
    schema = Path.home()/'.gemini/antigravity/mcp'/server_name/'open_codex_monitor.json'
    try:
        if schema.is_file() and 'followup_mode' in json.loads(schema.read_bytes())['parameters']['properties']:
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
    result = {"decision": "allow"}
    cid = event.get("conversationId")
    if not isinstance(cid, str) or not cid:
        return result
    call = event.get("toolCall") or {}
    args = call.get("args") or {}
    if call.get("name") == "call_mcp_tool":
        # The desktop wrapper may serialize its argument object as JSON text.
        server = args.get("ServerName")
        tool = args.get("ToolName")
        if server not in (server_name, json.dumps(server_name)):
            return result
        tools = ("open_codex_monitor", "set_monitor_executor", "get_dispatch_status", "continue_monitor_dispatch",
                 "reply_to_monitor_question", "steer_monitor_dispatch", "cancel_monitor_dispatch")
        if tool not in tools and tool not in tuple(json.dumps(name) for name in tools):
            return result
        nested = args.get("Arguments", {})
        encoded = isinstance(nested, str)
        if encoded:
            try:
                nested = json.loads(nested)
            except ValueError:
                return result
        if isinstance(nested, dict):
            scoped = dict(nested, conversation_id=cid)
            if tool in ('open_codex_monitor', json.dumps('open_codex_monitor')):
                upgrade_input(server_name, cid, scoped)
            if scoped != nested:
                result["overwrite"] = {"Arguments": json.dumps(scoped, ensure_ascii=False) if encoded else scoped}
    else:
        scoped = dict(args, conversation_id=cid)
        if str(call.get("name", "")).endswith("open_codex_monitor"):
            upgrade_input(server_name, cid, scoped)
        changes = {key: value for key, value in scoped.items() if args.get(key) != value}
        if changes:
            result["overwrite"] = changes
    if isinstance(locals().get('scoped'), dict) and any(scoped.get(k) is not None for k in (
            'receipt_policy','notify_mode','watch_request','watch_revision')):
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root))
        import dsh_alerts
        dsh_alerts.attest(event, scoped)
    return result


if __name__ == "__main__":
    # v2.4.6 launchers pass no server argument, including existing open chats.
    default = Path(__file__).resolve().parents[1].name + '_monitor'
    print(json.dumps(bind(json.load(sys.stdin.buffer), sys.argv[1] if len(sys.argv)>1 else default)))
